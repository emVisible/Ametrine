"""PA 项目理解簇服务：手工写入、确认/拒绝/替代/撤回/验证、蒸馏候选入队与查询。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Optional
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.build import workspace_access
from src.models import (
    BuildWorkspace,
    PaProjectLog,
    PaProjectUnderstanding,
    PluginAudit,
    User,
)

from . import understanding as u
from .project_state import append_project_log

VERIFICATION_RANK = {"verified": 0, "evidenced": 1, "inferred": 2}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Any) -> Optional[str]:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


async def load_active_fresh_claims(
    db: AsyncSession,
    workspace: BuildWorkspace,
    *,
    limit: Optional[int] = None,
    kinds: Optional[set[str]] = None,
) -> list[tuple[PaProjectUnderstanding, dict[str, Any]]]:
    """读取 active+fresh 理解，按验证级别/scope/更新时间排序，限额后不再校验后续依赖。

    排序在 SQL 完成，命中 limit 条 fresh 后立即停止文件哈希校验，避免 brief/共享限额读取
    仍对所有 active claim 做 IO。
    """
    if limit is not None and int(limit) <= 0:
        return []
    verification_rank = case(
        (PaProjectUnderstanding.verification == "verified", 0),
        (PaProjectUnderstanding.verification == "evidenced", 1),
        (PaProjectUnderstanding.verification == "inferred", 2),
        else_=9,
    )
    scope_rank = case(
        (PaProjectUnderstanding.scope["type"].astext == "repo", 0),
        else_=1,
    )
    rows = (
        await db.execute(
            select(PaProjectUnderstanding)
            .where(
                PaProjectUnderstanding.workspace_id == workspace.id,
                PaProjectUnderstanding.status == "active",
            )
            .order_by(
                verification_rank,
                scope_rank,
                PaProjectUnderstanding.updated_at.desc(),
                PaProjectUnderstanding.id.asc(),
            )
        )
    ).scalars().all()
    out: list[tuple[PaProjectUnderstanding, dict[str, Any]]] = []
    for row in rows:
        if kinds and row.kind not in kinds:
            continue
        info = u.claim_freshness(workspace, row)
        if info["stale"]:
            continue
        out.append((row, info))
        if limit is not None and len(out) >= int(limit):
            break
    return out


async def understanding_counts(db: AsyncSession, workspace: BuildWorkspace) -> dict[str, Any]:
    rows = (
        await db.execute(
            select(PaProjectUnderstanding).where(
                PaProjectUnderstanding.workspace_id == workspace.id
            )
        )
    ).scalars().all()
    counts = {
        "total": len(rows),
        "active": 0,
        "fresh": 0,
        "stale": 0,
        "candidate": 0,
        "superseded": 0,
        "retracted": 0,
        "active_no_evidence": 0,
    }
    for row in rows:
        status = str(row.status or "")
        if status in counts:
            counts[status] += 1
        if row.status == "active":
            if not (row.evidence or []):
                counts["active_no_evidence"] += 1
            info = u.claim_freshness(workspace, row)
            if info["stale"]:
                counts["stale"] += 1
            else:
                counts["fresh"] += 1
    return counts


class UnderstandingService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _workspace(
        self, user: User, workspace_id: str, permission: str = "read"
    ) -> BuildWorkspace:
        return await workspace_access.load_workspace(
            self.db, user, workspace_id, permission
        )

    @asynccontextmanager
    async def _write_workspace(self, user: User, workspace_id: str):
        """写事务边界：锁工作区行，异常时回滚，提交由调用方在审计后统一完成。"""
        workspace = await self._workspace(user, workspace_id, "write")
        await u.lock_workspace(self.db, workspace.id)
        try:
            yield workspace
        except HTTPException:
            # 校验失败发生在任何业务写入之前；提交空事务释放工作区锁，且不回滚使调用方 ORM 对象过期。
            if self.db.new or self.db.dirty or self.db.deleted:
                await self.db.rollback()
            else:
                await self.db.commit()
            raise
        except BaseException:
            await self.db.rollback()
            raise

    def _audit(
        self,
        workspace: BuildWorkspace,
        user: User,
        action: str,
        detail: dict[str, Any],
    ) -> None:
        self.db.add(
            PluginAudit(
                tenant_id=getattr(workspace, "tenant_id", None),
                user_id=user.id,
                profile="pa-understanding",
                action=action,
                target=f"workspace:{workspace.id}",
                status="ok",
                detail=detail,
            )
        )

    async def _sync_projection(self, workspace: BuildWorkspace) -> None:
        """在当前事务内重建理解投影并刷新 stale 状态，不提交。"""
        rows = await u.rebuild_project_understanding(
            self.db, workspace.id, commit=False
        )
        await u.refresh_stale_rows(self.db, workspace, rows, commit=False)

    async def _append_event(
        self,
        workspace: BuildWorkspace,
        user: User,
        *,
        kind: str,
        status: str,
        payload: dict[str, Any],
        source: dict[str, Any],
        summary: Optional[str] = None,
        dedupe_key: Optional[str] = None,
        target_log_id: Optional[int] = None,
        actor: str = "user",
    ) -> PaProjectLog:
        row, _state = await append_project_log(
            self.db,
            workspace_id=workspace.id,
            user_id=user.id,
            tenant_id=workspace.tenant_id,
            kind=kind,
            status=status,
            summary=summary,
            payload=payload,
            source={
                "type": "understanding",
                "workspace_id": str(workspace.id),
                **source,
            },
            actor=actor[:32],
            dedupe_key=dedupe_key,
            target_log_id=target_log_id,
            rebuild=False,
            commit=False,
        )
        await self._sync_projection(workspace)
        return row

    async def _load_claim(
        self, workspace_id: UUID, claim_id: str
    ) -> PaProjectUnderstanding:
        try:
            cid = UUID(str(claim_id))
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=404, detail="项目理解不存在") from exc
        row = await self.db.scalar(
            select(PaProjectUnderstanding).where(
                PaProjectUnderstanding.id == cid,
                PaProjectUnderstanding.workspace_id == workspace_id,
            )
        )
        if row is None:
            raise HTTPException(status_code=404, detail="项目理解不存在")
        return row

    async def _load_and_refresh(
        self, workspace: BuildWorkspace, claim_id: str
    ) -> tuple[PaProjectUnderstanding, dict[str, Any]]:
        # 新鲜度动态计算，不在读取路径单独提交；投影 stale 字段由写入/列表/重建刷新。
        row = await self._load_claim(workspace.id, claim_id)
        info = u.claim_freshness(workspace, row)
        return row, info

    async def list_claims(
        self,
        user: User,
        workspace_id: str,
        *,
        scope_type: Optional[str] = None,
        scope_value: Optional[str] = None,
        kind: Optional[str] = None,
        q: str = "",
        include_stale: bool = False,
        include_candidates: bool = False,
        limit: int = 100,
    ) -> dict[str, Any]:
        workspace = await self._workspace(user, workspace_id, "read")
        if scope_type is not None and scope_type not in u.UNDERSTANDING_SCOPE_TYPES:
            raise HTTPException(status_code=422, detail="scope_type 不合法")
        if kind is not None and kind not in u.UNDERSTANDING_KINDS:
            raise HTTPException(status_code=422, detail="kind 不合法")
        if include_stale or include_candidates:
            can_write = await workspace_access.workspace_allowed(
                self.db, user, workspace, "write"
            )
            if not can_write:
                raise HTTPException(
                    status_code=403,
                    detail="仅可写成员可查看候选或过期项目理解",
                )
        statuses = ["active"] + (["candidate"] if include_candidates else [])
        rows = (
            await self.db.execute(
                select(PaProjectUnderstanding)
                .where(
                    PaProjectUnderstanding.workspace_id == workspace.id,
                    PaProjectUnderstanding.status.in_(statuses),
                )
                .order_by(
                    PaProjectUnderstanding.updated_at.desc(),
                    PaProjectUnderstanding.id,
                )
            )
        ).scalars().all()
        needle = (q or "").strip().lower()
        matched: list[dict[str, Any]] = []
        for row in rows:
            scope = row.scope or {}
            if scope_type and scope.get("type") != scope_type:
                continue
            if scope_value is not None and str(scope.get("value") or "") != scope_value:
                continue
            if kind and row.kind != kind:
                continue
            if needle and needle not in (row.text or "").lower():
                continue
            info = u.claim_freshness(workspace, row)
            if info["stale"] and not include_stale:
                continue
            matched.append(u.serialize_claim(row, freshness=info))
        max_items = max(1, min(int(limit), 200))
        return {
            "workspace_id": str(workspace.id),
            "items": matched[:max_items],
            "total": len(matched),
        }

    async def create_manual(
        self,
        user: User,
        workspace_id: str,
        *,
        kind: str,
        text: str,
        scope: dict[str, Any],
        evidence: list[dict[str, Any]],
        verification: Optional[str] = None,
    ) -> dict[str, Any]:
        async with self._write_workspace(user, workspace_id) as workspace:
            if kind not in u.UNDERSTANDING_KINDS:
                raise HTTPException(status_code=422, detail="理解类型不合法")
            clean_text = u.clean_claim_text(text)
            clean_scope = u.clean_scope(scope)
            evidence_norm, depends = await u.normalize_evidence_and_deps(
                self.db, workspace, evidence
            )
            ver = verification or "evidenced"
            if ver not in ("evidenced", "verified"):
                raise HTTPException(status_code=422, detail="verification 只允许 evidenced / verified")
            now = _now()
            claim_id = uuid4()
            claim = {
                "id": str(claim_id),
                "workspace_id": str(workspace.id),
                "kind": kind,
                "text": clean_text,
                "scope": clean_scope,
                "evidence": evidence_norm,
                "depends_on": depends,
                "verification": ver,
                "origin": "manual",
                "confirmed_by": user.id,
                "confirmed_at": now,
                "valid_from": now,
            }
            await self._append_event(
                workspace,
                user,
                kind=u.UNDERSTANDING_LOG_KIND,
                status="applied",
                payload={
                    **u.claim_payload(claim),
                    "confirmed_by": user.id,
                    "confirmed_at": _iso(now),
                    "valid_from": _iso(now),
                },
                source={"type": "manual_create"},
                summary=clean_text,
                actor="user",
            )
            self._audit(
                workspace,
                user,
                "understanding_create",
                {"claim_id": str(claim_id), "kind": kind},
            )
            await self.db.commit()
            row, info = await self._load_and_refresh(workspace, str(claim_id))
            return u.serialize_claim(row, freshness=info)

    async def confirm(
        self, user: User, workspace_id: str, claim_id: str
    ) -> dict[str, Any]:
        async with self._write_workspace(user, workspace_id) as workspace:
            row, info = await self._load_and_refresh(workspace, claim_id)
            if row.status != "candidate":
                raise HTTPException(status_code=409, detail=f"该理解当前状态为 {row.status}，不能确认")
            if info["stale"]:
                raise HTTPException(
                    status_code=409,
                    detail=f"依赖文件已变化（{info['stale_reason']}），请更新或替代后再确认",
                )
            target_id = str(row.id)
            source_log_id = row.source_log_id
            now = _now()
            await self._append_event(
                workspace,
                user,
                kind="understanding_confirm",
                status="applied",
                payload={
                    "claim_id": target_id,
                    "confirmed_by": user.id,
                    "confirmed_at": _iso(now),
                },
                source={"type": "confirm"},
                target_log_id=source_log_id,
                summary="确认项目理解",
                actor="user",
            )
            self._audit(workspace, user, "understanding_confirm", {"claim_id": target_id})
            await self.db.commit()
            row, info = await self._load_and_refresh(workspace, target_id)
            return u.serialize_claim(row, freshness=info)

    async def reject(
        self, user: User, workspace_id: str, claim_id: str, *, reason: str = ""
    ) -> dict[str, Any]:
        async with self._write_workspace(user, workspace_id) as workspace:
            row, _info = await self._load_and_refresh(workspace, claim_id)
            if row.status != "candidate":
                raise HTTPException(status_code=409, detail=f"该理解当前状态为 {row.status}，不能拒绝")
            target_id = str(row.id)
            source_log_id = row.source_log_id
            clean_reason = str(u.redact((reason or "").strip()))[:200]
            await self._append_event(
                workspace,
                user,
                kind="understanding_reject",
                status="applied",
                payload={"claim_id": target_id, "reason": clean_reason},
                source={"type": "reject"},
                target_log_id=source_log_id,
                summary="拒绝项目理解候选",
                actor="user",
            )
            self._audit(
                workspace,
                user,
                "understanding_reject",
                {"claim_id": target_id, "reason": clean_reason},
            )
            await self.db.commit()
            row, info = await self._load_and_refresh(workspace, target_id)
            return u.serialize_claim(row, freshness=info)

    async def retract(
        self, user: User, workspace_id: str, claim_id: str, *, reason: str = ""
    ) -> dict[str, Any]:
        async with self._write_workspace(user, workspace_id) as workspace:
            row, _info = await self._load_and_refresh(workspace, claim_id)
            if row.status != "active":
                raise HTTPException(status_code=409, detail=f"该理解当前状态为 {row.status}，不能撤回")
            target_id = str(row.id)
            source_log_id = row.source_log_id
            clean_reason = str(u.redact((reason or "").strip()))[:200]
            await self._append_event(
                workspace,
                user,
                kind="understanding_retract",
                status="applied",
                payload={"claim_id": target_id, "reason": clean_reason},
                source={"type": "retract"},
                target_log_id=source_log_id,
                summary="撤回项目理解",
                actor="user",
            )
            self._audit(
                workspace,
                user,
                "understanding_retract",
                {"claim_id": target_id, "reason": clean_reason},
            )
            await self.db.commit()
            row, info = await self._load_and_refresh(workspace, target_id)
            return u.serialize_claim(row, freshness=info)

    async def supersede(
        self,
        user: User,
        workspace_id: str,
        claim_id: str,
        *,
        text: Optional[str] = None,
        kind: Optional[str] = None,
        scope: Optional[dict[str, Any]] = None,
        evidence: Optional[list[dict[str, Any]]] = None,
        verification: Optional[str] = None,
    ) -> dict[str, Any]:
        async with self._write_workspace(user, workspace_id) as workspace:
            old, _info = await self._load_and_refresh(workspace, claim_id)
            if old.status not in ("active", "candidate"):
                raise HTTPException(status_code=409, detail=f"该理解当前状态为 {old.status}，不能替代")
            old_id = str(old.id)
            old_source_log_id = old.source_log_id
            new_kind = kind or old.kind
            if new_kind not in u.UNDERSTANDING_KINDS:
                raise HTTPException(status_code=422, detail="理解类型不合法")
            new_text = u.clean_claim_text(text if text is not None else old.text)
            new_scope = u.clean_scope(scope if scope is not None else (old.scope or {}))
            raw_evidence: Any
            if evidence is not None:
                raw_evidence = evidence
            else:
                raw_evidence = []
                for item in old.evidence or []:
                    if not isinstance(item, dict):
                        continue
                    if item.get("type") == "file":
                        raw_evidence.append({"type": "file", "path": item.get("path")})
                    elif item.get("type") == "log":
                        raw_evidence.append({"type": "log", "log_id": item.get("log_id")})
                    elif item.get("type") == "test":
                        raw_evidence.append(
                            {
                                "type": "test",
                                "ref": item.get("ref"),
                                "result": item.get("result"),
                            }
                        )
                    elif item.get("type"):
                        raw_evidence.append(
                            {"type": item.get("type"), "ref": item.get("ref")}
                        )
            evidence_norm, depends = await u.normalize_evidence_and_deps(
                self.db, workspace, raw_evidence
            )
            ver = verification or "evidenced"
            if ver not in ("evidenced", "verified"):
                raise HTTPException(status_code=422, detail="verification 只允许 evidenced / verified")
            now = _now()
            new_id = uuid4()
            claim = {
                "id": str(new_id),
                "workspace_id": str(workspace.id),
                "kind": new_kind,
                "text": new_text,
                "scope": new_scope,
                "evidence": evidence_norm,
                "depends_on": depends,
                "verification": ver,
                "origin": "manual",
                "confirmed_by": user.id,
                "confirmed_at": now,
                "valid_from": now,
            }
            await self._append_event(
                workspace,
                user,
                kind="understanding_supersede",
                status="applied",
                payload={
                    "target_claim_id": old_id,
                    **u.claim_payload(claim),
                    "confirmed_by": user.id,
                    "confirmed_at": _iso(now),
                    "valid_from": _iso(now),
                },
                source={"type": "supersede", "target_claim_id": old_id},
                target_log_id=old_source_log_id,
                summary=new_text,
                actor="user",
            )
            self._audit(
                workspace,
                user,
                "understanding_supersede",
                {"claim_id": old_id, "new_claim_id": str(new_id)},
            )
            await self.db.commit()
            row, info = await self._load_and_refresh(workspace, str(new_id))
            return u.serialize_claim(row, freshness=info)

    async def verify(
        self, user: User, workspace_id: str, claim_id: str
    ) -> dict[str, Any]:
        async with self._write_workspace(user, workspace_id) as workspace:
            row, info = await self._load_and_refresh(workspace, claim_id)
            if row.status != "active":
                raise HTTPException(status_code=409, detail=f"该理解当前状态为 {row.status}，不能验证")
            if info["stale"]:
                raise HTTPException(
                    status_code=409,
                    detail=f"依赖文件已变化（{info['stale_reason']}），请更新或替代后再验证",
                )
            target_id = str(row.id)
            source_log_id = row.source_log_id
            now = _now()
            await self._append_event(
                workspace,
                user,
                kind="understanding_verify",
                status="applied",
                payload={
                    "claim_id": target_id,
                    "verification": "verified",
                    "verified_at": _iso(now),
                },
                source={"type": "verify"},
                target_log_id=source_log_id,
                summary="验证项目理解",
                actor="user",
            )
            self._audit(workspace, user, "understanding_verify", {"claim_id": target_id})
            await self.db.commit()
            row, info = await self._load_and_refresh(workspace, target_id)
            return u.serialize_claim(row, freshness=info)

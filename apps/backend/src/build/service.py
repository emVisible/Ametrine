"""Build 的持久化与工作区管理。

dsh 拥有会话 JSONL 与 agent loop；Ametrine 拥有账号、工作区、可读事件投影、
审批/提问记录、产物索引与审计。两边通过 session id 对齐。
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat as stat_module
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from uuid import UUID, uuid4

import anyio
from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.activity import service as activity
from src.attachments import attachment_metadata
from src.client import async_session
from src.inference import bindings
from src.middleware.logger import config_logger
from src.models import (Artifact, ArtifactVersion, BuildEvent, BuildInput,
                        BuildInteraction, BuildRun, BuildSession, BuildWorkspace,
                        PluginAudit, User)
from src.user.auth.service import is_admin

from . import (
    artifact_versions,
    build_models,
    capabilities,
    files,
    lock,
    projects,
    root_policy,
    workspace_access,
)
from src.user.permissions.authz import AuthzService
from .notify import interaction_timeout_seconds  # noqa: F401

SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".dsh", ".plugin-manager"}

DEFAULT_BUILD_MAX_ACTIVE_RUNS = 2
DEFAULT_BUILD_MAX_SESSIONS = 10


def max_active_runs() -> int:
    raw = os.environ.get("AMETRINE_BUILD_MAX_ACTIVE_RUNS")
    if raw is None:
        return DEFAULT_BUILD_MAX_ACTIVE_RUNS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_BUILD_MAX_ACTIVE_RUNS
    return value if value > 0 else DEFAULT_BUILD_MAX_ACTIVE_RUNS


def max_sessions() -> int:
    raw = os.environ.get("AMETRINE_BUILD_MAX_SESSIONS")
    if raw is None:
        return DEFAULT_BUILD_MAX_SESSIONS
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_BUILD_MAX_SESSIONS
    return value if value > 0 else DEFAULT_BUILD_MAX_SESSIONS


def enforce_active_run_limit(user, active_runs: int, *, limit: int | None = None) -> None:
    if is_admin(user):
        return
    limit = limit if limit is not None else max_active_runs()
    if active_runs >= limit:
        raise HTTPException(
            status_code=429,
            detail=(
                f"构建并发运行数已达上限（{active_runs} / {limit}），"
                "请等待当前任务结束或取消后再试"
            ),
        )


def enforce_session_limit(user, session_count: int) -> None:
    if is_admin(user):
        return
    limit = max_sessions()
    if session_count >= limit:
        raise HTTPException(
            status_code=429,
            detail=(
                f"构建会话数已达上限（{session_count} / {limit}），"
                "请删除不再使用的会话后再新建"
            ),
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def default_session_title(kind: str = "build") -> str:
    prefix = "插件工坊" if kind == "creator" else "构建"
    return f"{prefix} · {_now().strftime('%m-%d %H:%M')}"


def summarize_prompt_title(prompt: str, *, limit: int = 48) -> str:
    """从首轮提示词提取可辨识的短标题；忽略空行与 markdown 标记。"""
    line = ""
    for raw in str(prompt or "").splitlines():
        cleaned = raw.strip().lstrip("#>*-+ ").strip()
        if cleaned:
            line = cleaned
            break
    line = " ".join(line.split())
    if not line:
        return ""
    if len(line) > limit:
        return line[: limit - 1].rstrip() + "…"
    return line


def _escape_like(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def running_background_job_ids(events: list[Any]) -> set[str]:
    """从 job/registered 与 job/settled 事件重建仍在运行的后台 jobId 集合。"""
    active: set[str] = set()
    for row in events:
        if isinstance(row, dict):
            event_type = str(row.get("type") or "")
            payload = row.get("payload")
            if payload is None and isinstance(row.get("data"), dict):
                data = row.get("data") or {}
            else:
                data = (payload or {}).get("data") if isinstance(payload, dict) else {}
        else:
            event_type = str(getattr(row, "type", "") or "")
            payload = getattr(row, "payload", None) or {}
            data = payload.get("data") if isinstance(payload, dict) else {}
        if not isinstance(data, dict):
            continue
        job_id = data.get("jobId") or data.get("job_id")
        if not job_id:
            continue
        if event_type == "job/registered":
            active.add(str(job_id))
        elif event_type == "job/settled":
            active.discard(str(job_id))
    return active


def reason_of(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {str(exc)[:400]}"


class BuildService:
    def __init__(self, relation_db: AsyncSession):
        self.relation_db = relation_db

    # ── 工作区 ──────────────────────────────────────────────────────────

    async def ensure_workspace(self, user: User) -> BuildWorkspace:
        stmt = select(BuildWorkspace).where(
            BuildWorkspace.user_id == user.id, BuildWorkspace.status == "active"
        )
        if user.tenant_id is not None:
            stmt = stmt.where(BuildWorkspace.tenant_id == user.tenant_id)
        rows = (
            await self.relation_db.execute(
                stmt.order_by(BuildWorkspace.created_at.asc())
            )
        ).scalars().all()
        # 内部 worktree 不能充当用户默认项目。
        visible = [
            row
            for row in rows
            if not projects.is_internal_workspace(row)
            and not projects.is_archived_workspace(row)
        ]
        if visible:
            return visible[0]
        path = lock.user_projects_root(user.id, user.tenant_id) / "default"
        path.mkdir(parents=True, exist_ok=True)
        row = BuildWorkspace(
            user_id=user.id,
            tenant_id=user.tenant_id,
            name="Build",
            path=str(path),
            root_path=str(path),
            slug="default",
            kind="project",
            capabilities=capabilities.default_capabilities(),
            meta={"created_by": "ametrine", "managed": True},
        )
        self.relation_db.add(row)
        await self.relation_db.commit()
        await self.relation_db.refresh(row)
        return row

    async def list_workspaces(self, user: User, *, include_archived: bool = False) -> list[dict]:
        rows = await projects.list_projects(
            self.relation_db, user, include_archived=include_archived
        )
        out = [
            self.serialize_workspace(row, access="owner", shared=False)
            for row in rows
        ]
        # 共享给我的工作区（活动租户内的显式 workspace relation）
        if user.tenant_id is not None:
            visible = await AuthzService(self.relation_db).visible_resource_ids(
                user_id=user.id,
                tenant_id=int(user.tenant_id),
                resource_type="workspace",
                permission="read",
            )
            if visible:
                ids: list[UUID] = []
                for rid in visible:
                    try:
                        ids.append(UUID(str(rid)))
                    except (TypeError, ValueError):
                        continue
                if ids:
                    shared_rows = (
                        await self.relation_db.execute(
                            select(BuildWorkspace).where(
                                BuildWorkspace.id.in_(ids),
                                BuildWorkspace.tenant_id == int(user.tenant_id),
                                BuildWorkspace.user_id != user.id,
                            )
                        )
                    ).scalars().all()
                    own_ids = {str(row.id) for row in rows}
                    for row in shared_rows:
                        if str(row.id) in own_ids or projects.is_internal_workspace(row):
                            continue
                        if not include_archived and projects.is_archived_workspace(row):
                            continue
                        role = await workspace_access.workspace_role(
                            self.relation_db, user, row
                        )
                        if role is None:
                            continue
                        out.append(
                            self.serialize_workspace(
                                row, access=role, shared=True
                            )
                        )
        return out

    async def get_workspace(
        self, user: User, workspace_id: str, *, permission: str = "read"
    ) -> BuildWorkspace:
        return await workspace_access.load_workspace(
            self.relation_db, user, workspace_id, permission
        )

    async def create_workspace(
        self,
        user: User,
        *,
        name: str = "",
        path: Optional[str] = None,
        slug: Optional[str] = None,
    ) -> BuildWorkspace:
        """新建项目：绑定白名单内的现有目录，或托管创建在 projects_root 下。"""
        display_name = (name or "").strip()[:120]
        raw_path = (path or "").strip()
        managed = not raw_path
        tenant_roots = await root_policy.tenant_allowed_roots(
            self.relation_db, user.tenant_id
        )
        if managed:
            chosen_slug = capabilities.normalize_slug(slug or display_name or "project")
            candidate = lock.user_projects_root(user.id, user.tenant_id) / chosen_slug
            # 同一用户同租户已有同名 slug 直接拒绝，避免把两个项目指向同一目录；
            # 不同租户各有独立托管命名空间，可复用 slug。
            slug_stmt = select(BuildWorkspace).where(
                BuildWorkspace.user_id == user.id,
                BuildWorkspace.slug == chosen_slug,
            )
            slug_stmt = (
                slug_stmt.where(BuildWorkspace.tenant_id == user.tenant_id)
                if user.tenant_id is not None
                else slug_stmt.where(BuildWorkspace.tenant_id.is_(None))
            )
            existing_slug = (
                await self.relation_db.execute(slug_stmt)
            ).scalar_one_or_none()
            if existing_slug is not None:
                raise HTTPException(status_code=409, detail=f"项目 slug 已存在：{chosen_slug}")
            if candidate.exists() and not candidate.is_dir():
                raise HTTPException(status_code=422, detail=f"托管项目路径不是目录：{candidate}")
            candidate.mkdir(parents=True, exist_ok=True)
            try:
                root = lock.validate_user_project_root(
                    candidate,
                    user_id=user.id,
                    must_exist=True,
                    tenant_id=user.tenant_id,
                    tenant_roots=tenant_roots,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
        else:
            try:
                root = lock.validate_user_project_root(
                    raw_path,
                    user_id=user.id,
                    must_exist=True,
                    tenant_id=user.tenant_id,
                    tenant_roots=tenant_roots,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            chosen_slug = capabilities.normalize_slug(slug or display_name or root.name)

        # 路径全库唯一（不按用户折叠）：任何账号都不能绑定已被他人占用的目录。
        duplicate = (
            await self.relation_db.execute(
                select(BuildWorkspace).where(BuildWorkspace.path == str(root))
            )
        ).scalar_one_or_none()
        if duplicate is not None:
            raise HTTPException(status_code=409, detail=f"该路径已是项目：{root}")
        if not display_name:
            display_name = root.name or chosen_slug
        row = BuildWorkspace(
            user_id=user.id,
            tenant_id=user.tenant_id,
            name=display_name,
            path=str(root),
            root_path=str(root),
            slug=chosen_slug,
            kind="project",
            capabilities=capabilities.default_capabilities(),
            meta={"created_by": "user", "managed": managed},
        )
        try:
            self.relation_db.add(row)
            await self.relation_db.commit()
            await self.relation_db.refresh(row)
        except Exception:
            await self.relation_db.rollback()
            raise
        await activity.record(
            user=user,
            kind="build",
            summary=f"新建构建项目：{row.name}",
            ref_id=str(row.id),
            payload={
                "action": "project_created",
                "root_path": row.root_path,
                "managed": managed,
            },
        )
        return row

    async def update_workspace(
        self,
        user: User,
        workspace_id: str,
        *,
        name: Optional[str] = None,
        capabilities_raw: Optional[dict] = None,
        archived: Optional[bool] = None,
        confirm: bool = False,
    ) -> BuildWorkspace:
        row = await self.get_workspace(user, workspace_id, permission="manage")
        if name is not None:
            cleaned = name.strip()[:120]
            if not cleaned:
                raise HTTPException(status_code=422, detail="项目名称不能为空")
            row.name = cleaned
        if archived is not None:
            if projects.is_internal_workspace(row):
                raise HTTPException(status_code=422, detail="内部 worktree 不能归档/恢复")
            if archived and not projects.is_archived_workspace(row):
                row.archived_at = _now()
                self.relation_db.add(
                    PluginAudit(
                        tenant_id=user.tenant_id,
                        user_id=user.id,
                        profile="build",
                        action="project_archived",
                        target=str(row.id),
                        status="ok",
                        detail={"confirm": bool(confirm)},
                    )
                )
                await activity.record(
                    user=user,
                    kind="build",
                    summary=f"归档构建项目：{row.name}",
                    ref_id=str(row.id),
                    payload={"action": "project_archived"},
                )
            elif not archived and projects.is_archived_workspace(row):
                row.archived_at = None
                self.relation_db.add(
                    PluginAudit(
                        tenant_id=user.tenant_id,
                        user_id=user.id,
                        profile="build",
                        action="project_restored",
                        target=str(row.id),
                        status="ok",
                        detail={"confirm": bool(confirm)},
                    )
                )
                await activity.record(
                    user=user,
                    kind="build",
                    summary=f"恢复构建项目：{row.name}",
                    ref_id=str(row.id),
                    payload={"action": "project_restored"},
                )
        if capabilities_raw is not None:
            if confirm is not True:
                raise HTTPException(
                    status_code=422, detail="修改项目权限需要 confirm=true 二次确认"
                )
            before = capabilities.normalize_capabilities(row.capabilities)
            try:
                after = capabilities.normalize_capabilities(capabilities_raw)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            row.capabilities = after
            self.relation_db.add(
                PluginAudit(
                    tenant_id=user.tenant_id,
                    user_id=user.id,
                    profile="build",
                    action="project_capabilities",
                    target=str(row.id),
                    status="ok",
                    detail={
                        "before": before,
                        "after": after,
                        "confirm": True,
                    },
                )
            )
            await activity.record(
                user=user,
                kind="build",
                summary=f"更新项目权限：{row.name}",
                ref_id=str(row.id),
                payload={
                    "action": "project_capabilities",
                    "permission": after.get("permission"),
                },
            )
        await self.relation_db.commit()
        await self.relation_db.refresh(row)
        return row

    async def workspace_session_ids(self, user: User, workspace_id: str) -> list[str]:
        row = await self.get_workspace(user, workspace_id, permission="owner")
        ids = (
            await self.relation_db.execute(
                select(BuildSession.id).where(BuildSession.workspace_id == row.id)
            )
        ).scalars().all()
        return [str(item) for item in ids]

    async def delete_workspace(
        self,
        user: User,
        workspace_id: str,
        *,
        confirm: bool = False,
        delete_files: bool = False,
    ) -> dict:
        """永久删除用户项目（需二次确认）；绑定项目不动磁盘，托管项目可选删文件。"""
        if confirm is not True:
            raise HTTPException(status_code=422, detail="删除项目需要 confirm=true 二次确认")
        row = await self.get_workspace(user, workspace_id, permission="owner")
        if projects.is_internal_workspace(row):
            raise HTTPException(status_code=422, detail="内部 worktree 不能作为项目删除")
        running = await self.relation_db.scalar(
            select(func.count())
            .select_from(BuildRun)
            .join(BuildSession, BuildSession.id == BuildRun.session_id)
            .where(
                BuildSession.workspace_id == row.id,
                BuildRun.status == "running",
            )
        )
        if int(running or 0) > 0:
            raise HTTPException(status_code=409, detail="项目有运行中的构建会话，请先取消或等待结束")
        deleted_files = False
        if delete_files:
            meta = row.meta or {}
            if not meta.get("managed"):
                raise HTTPException(
                    status_code=422,
                    detail="绑定项目不会删除原目录（只移除 Ametrine 项目记录）",
                )
            root = lock.user_projects_root(row.user_id).resolve()
            path = Path(row.root_path or row.path).expanduser().resolve(strict=False)
            if path == root or not path.is_relative_to(root):
                raise HTTPException(
                    status_code=422,
                    detail="托管项目路径不在当前用户托管目录内，拒绝删除文件",
                )
            if path.exists():
                if path.is_symlink() or not path.is_dir():
                    raise HTTPException(status_code=422, detail="项目路径不是可安全删除的目录")
                await anyio.to_thread.run_sync(shutil.rmtree, path)
                deleted_files = True
        title = row.name
        await self.relation_db.delete(row)
        await self.relation_db.commit()
        await activity.record(
            user=user,
            kind="build",
            summary=f"删除构建项目：{title}",
            ref_id=str(workspace_id),
            payload={"action": "project_deleted", "delete_files": deleted_files},
        )
        return {"ok": True, "id": str(workspace_id), "deleted_files": deleted_files}

    async def update_session_model(
        self,
        user: User,
        session_id: str,
        *,
        model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        variant: Optional[str] = None,
    ) -> tuple[BuildSession, bool]:
        session = await self.get_session(user, session_id)
        meta = dict(session.meta or {})
        current_model = session.model or ""
        new_model = current_model
        new_meta = dict(meta)
        changed = False
        if model is not None:
            cleaned = await self._validate_model_id(model)
            if cleaned != current_model:
                new_model = cleaned
                changed = True
                if variant is None and new_meta.get("variant", "") != "":
                    # 换模型后旧变体不再适用；显式传 variant 时由下面校验新值
                    new_meta["variant"] = ""
        if variant is not None:
            cleaned_variant = await self._validate_variant_id(new_model, variant)
            if new_meta.get("variant", "") != cleaned_variant:
                new_meta["variant"] = cleaned_variant
                changed = True
        if reasoning_effort is not None:
            effort = self._normalize_effort_input(reasoning_effort)
            if effort:
                if new_meta.get("reasoning_effort") != effort:
                    new_meta["reasoning_effort"] = effort
                    changed = True
            elif new_meta.get("reasoning_effort", "") != "":
                # 显式清空：存 "" 让网关知道要移除请求里的 reasoning_effort（而不是沿用旧值）。
                new_meta["reasoning_effort"] = ""
                changed = True
        if changed and session.status in ("running", "waiting"):
            raise HTTPException(
                status_code=409,
                detail="会话正在运行，请等待或取消后再切换模型/推理强度",
            )
        if changed:
            session.model = new_model
            session.meta = new_meta
            session.updated_at = _now()
            await self.relation_db.commit()
            await self.relation_db.refresh(session)
        return session, changed

    async def update_session_capabilities(
        self,
        user: User,
        session_id: str,
        capabilities_raw: dict,
        *,
        confirm: bool = False,
    ) -> BuildSession:
        session = await self.get_session(user, session_id)
        if confirm is not True:
            raise HTTPException(
                status_code=422, detail="修改会话能力需要 confirm=true 二次确认"
            )
        meta = dict(session.meta or {})
        existing_override = meta.get("capabilities") or {}
        cleared = not capabilities_raw
        if cleared:
            override = {}
            meta.pop("capabilities", None)
        else:
            try:
                override = capabilities.normalize_capabilities(
                    capabilities_raw,
                    base=capabilities.normalize_capabilities(existing_override, partial=True),
                    partial=True,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc))
            # 只存真正的权限覆盖；旧版 network/git 覆盖会归一为 {} 并丢弃。
            if override:
                meta["capabilities"] = override
            else:
                meta.pop("capabilities", None)
                cleared = True
        session.meta = meta
        self.relation_db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="build",
                action="session_capabilities",
                target=str(session.id),
                status="ok",
                detail={"capabilities": override, "cleared": cleared, "confirm": True},
            )
        )
        await activity.record(
            user=user,
            kind="build",
            summary=f"更新会话能力：{session.title}",
            session_id=str(session.id),
            ref_id=str(session.id),
            payload={"action": "session_capabilities"},
        )
        await self.relation_db.commit()
        await self.relation_db.refresh(session)
        return session

    @staticmethod
    def serialize_workspace(
        row: BuildWorkspace, *, access: str = "owner", shared: bool = False
    ) -> dict:
        try:
            caps = capabilities.normalize_capabilities(
                row.capabilities,
                allowed_project_roots=[
                    str(p)
                    for p in lock.allowed_roots_for_user(
                        row.user_id, tenant_id=getattr(row, "tenant_id", None)
                    )
                ],
                validate_paths=False,
            )
        except Exception:  # noqa: BLE001 旧/损坏数据也要能显示
            caps = capabilities.default_capabilities()
        meta = row.meta or {}
        root_path = row.root_path or row.path
        return {
            "id": str(row.id),
            "name": row.name,
            "path": row.path,
            "root_path": root_path,
            "slug": row.slug or "",
            "status": row.status,
            "tenant_id": row.tenant_id,
            "kind": getattr(row, "kind", "project") or "project",
            "archived": projects.is_archived_workspace(row),
            "archived_at": _iso(getattr(row, "archived_at", None)),
            "capabilities": caps,
            "managed": bool(meta.get("managed")),
            "access": access,
            "shared": bool(shared),
            "can_write": access in ("owner", "manage", "write"),
            "can_manage": access in ("owner", "manage"),
            "can_delete": access == "owner",
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    # ── 会话 ────────────────────────────────────────────────────────────

    async def _validate_variant_id(self, model: str, variant: str) -> str:
        cleaned = (variant or "").strip()
        if not cleaned:
            return ""
        info = await build_models.list_build_models(self.relation_db)
        option = next(
            (item for item in info.get("models") or [] if item.get("id") == model),
            None,
        )
        allowed = {
            str(item.get("id"))
            for item in (option or {}).get("variants") or []
            if isinstance(item, dict) and item.get("id")
        }
        if cleaned not in allowed:
            raise HTTPException(
                status_code=422,
                detail=f"模型「{model}」没有变体「{cleaned}」",
            )
        return cleaned

    async def _validate_model_id(self, model: str) -> str:
        cleaned = (model or "").strip()
        if not cleaned:
            raise HTTPException(status_code=422, detail="模型不能为空")
        info = await build_models.list_build_models(self.relation_db)
        if not info.get("bound"):
            raise HTTPException(
                status_code=422,
                detail="Build 专用模型尚未绑定：请管理员到管理台「模型推理」绑定 build 角色",
            )
        allowed = {str(item.get("id") or "") for item in info.get("models") or []}
        if cleaned not in allowed:
            raise HTTPException(
                status_code=422,
                detail=f"模型「{cleaned}」不在当前 Build 模型候选列表内",
            )
        return cleaned

    @staticmethod
    def _normalize_effort_input(raw: Optional[str]) -> Optional[str]:
        if raw is None:
            return None
        text = str(raw).strip().lower()
        if not text:
            return ""
        normalized = build_models.normalize_effort(text)
        if normalized is None:
            raise HTTPException(
                status_code=422,
                detail="推理强度只能是 minimal / low / medium / high（或留空表示默认）",
            )
        return normalized

    async def create_session(
        self,
        user: User,
        *,
        title: str = "",
        kind: str = "build",
        workspace_id: Optional[str] = None,
        model: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        variant: Optional[str] = None,
    ) -> BuildSession:
        if kind not in ("build", "creator"):
            raise HTTPException(status_code=422, detail="kind 只能是 build 或 creator")
        if kind == "creator" and not is_admin(user):
            raise HTTPException(status_code=403, detail="Creator 会话仅管理员可用")
        if workspace_id:
            workspace = await self.get_workspace(user, workspace_id, permission="write")
        else:
            workspace = await self.ensure_workspace(user)
        if projects.is_archived_workspace(workspace):
            raise HTTPException(status_code=409, detail="项目已归档，请先恢复后再新建会话")
        try:
            bound_model = bindings.current("build")
        except KeyError:
            bound_model = ""
        requested_model = (model or "").strip()
        if requested_model:
            chosen_model = await self._validate_model_id(requested_model)
        else:
            chosen_model = bound_model
        # 会话数上限与创建在同一事务里：先锁用户行，再计数、再插入。仅在 HTTP 层数一次
        # 会让并发新建同时看到 <limit 而超发。
        meta: dict[str, Any] = {}
        if reasoning_effort is not None:
            effort = self._normalize_effort_input(reasoning_effort)
            if effort:
                meta["reasoning_effort"] = effort
        if variant is not None:
            chosen_variant = await self._validate_variant_id(chosen_model, variant)
            if chosen_variant:
                meta["variant"] = chosen_variant
        explicit_title = (title or "").strip()
        try:
            await self._lock_user(user.id)
            enforce_session_limit(user, await self.count_sessions(user.id))
            row = BuildSession(
                workspace_id=workspace.id,
                tenant_id=user.tenant_id,
                user_id=user.id,
                title=explicit_title[:200] if explicit_title else default_session_title(kind),
                auto_title=not explicit_title,
                kind=kind,
                preset="cordis" if kind == "creator" else "standard",
                model=chosen_model,
                status="idle",
                meta=meta,
            )
            self.relation_db.add(row)
            # 最近使用的项目排在前面：与 PA/移动端默认工作区顺序保持一致。
            workspace.updated_at = _now()
            await self.relation_db.commit()
            await self.relation_db.refresh(row)
        except Exception:
            await self.relation_db.rollback()
            raise
        if kind == "creator":
            self._write_creator_guide(Path(workspace.path))
        await activity.record(
            user=user,
            kind="build",
            summary=f"新建{'插件工坊' if kind == 'creator' else '构建'}会话：{row.title}",
            session_id=str(row.id),
            ref_id=str(row.id),
            payload={
                "action": "session_created",
                "kind": kind,
                "workspace_id": str(workspace.id),
            },
        )
        return row

    async def list_sessions(
        self,
        user: User,
        *,
        limit: int = 50,
        offset: int = 0,
        workspace_id: Optional[str] = None,
        q: Optional[str] = None,
        archived: bool = False,
        pinned: Optional[bool] = None,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 200))
        offset = max(0, int(offset))
        from src.build.session_scope import not_hidden_session_clause  # noqa: PLC0415

        conds: list[Any] = [
            BuildSession.user_id == user.id,
            BuildSession.archived == bool(archived),
            not_hidden_session_clause(),
        ]
        if workspace_id:
            workspace = await self.get_workspace(user, workspace_id, permission="read")
            conds.append(BuildSession.workspace_id == workspace.id)
        if pinned is not None:
            conds.append(BuildSession.pinned.is_(bool(pinned)))
        needle = (q or "").strip()
        if needle:
            pattern = f"%{_escape_like(needle)}%"
            conds.append(
                or_(
                    BuildSession.title.ilike(pattern, escape="\\"),
                    func.coalesce(BuildSession.meta["last_prompt"].astext, "").ilike(
                        pattern, escape="\\"
                    ),
                    func.coalesce(BuildSession.meta["last_assistant"].astext, "").ilike(
                        pattern, escape="\\"
                    ),
                )
            )
        total = int(
            await self.relation_db.scalar(
                select(func.count()).select_from(BuildSession).where(*conds)
            )
            or 0
        )
        rows = (
            await self.relation_db.execute(
                select(BuildSession)
                .where(*conds)
                .order_by(
                    BuildSession.pinned.desc(),
                    BuildSession.updated_at.desc(),
                    BuildSession.created_at.desc(),
                )
                .offset(offset)
                .limit(limit)
            )
        ).scalars().all()
        return {
            "items": [self.serialize_session(row) for row in rows],
            "total": total,
            "has_more": offset + len(rows) < total,
            "limit": limit,
            "offset": offset,
        }

    async def update_session(
        self,
        user: User,
        session_id: str,
        *,
        title: Optional[str] = None,
        pinned: Optional[bool] = None,
        archived: Optional[bool] = None,
    ) -> BuildSession:
        session = await self.get_session(user, session_id)
        if title is not None:
            cleaned = title.strip()
            if not cleaned:
                raise HTTPException(status_code=422, detail="会话标题不能为空")
            session.title = cleaned[:200]
            session.auto_title = False
        if pinned is not None:
            session.pinned = bool(pinned)
        if archived is not None:
            session.archived = bool(archived)
        session.updated_at = _now()
        await self.relation_db.commit()
        await self.relation_db.refresh(session)
        return session

    async def get_session(self, user: User, session_id: str) -> BuildSession:
        try:
            parsed = UUID(str(session_id))
        except ValueError:
            raise HTTPException(status_code=404, detail="构建会话不存在")
        row = await self.relation_db.get(BuildSession, parsed)
        if row is None or row.user_id != user.id:
            raise HTTPException(status_code=404, detail="构建会话不存在")
        return row

    @staticmethod
    def serialize_session(row: BuildSession) -> dict:
        meta = row.meta or {}
        return {
            "id": str(row.id),
            "workspace_id": str(row.workspace_id),
            "title": row.title,
            "kind": row.kind,
            "preset": row.preset,
            "status": row.status,
            "task_id": str(row.task_id) if getattr(row, "task_id", None) else None,
            "model": row.model,
            "pinned": bool(getattr(row, "pinned", False)),
            "archived": bool(getattr(row, "archived", False)),
            "reasoning_effort": meta.get("reasoning_effort", ""),
            "variant": meta.get("variant", ""),
            "capabilities_override": (
                capabilities.normalize_capabilities(meta.get("capabilities") or {}, partial=True)
                if meta.get("capabilities")
                else {}
            ),
            "last_message": meta.get("last_assistant", ""),
            "last_prompt": meta.get("last_prompt", ""),
            "created_at": _iso(row.created_at),
            "updated_at": _iso(row.updated_at),
        }

    async def _event_page(
        self,
        session_id: UUID,
        *,
        before_seq: Optional[int] = None,
        after_seq: Optional[int] = None,
        limit: int = 100,
    ) -> dict[str, Any]:
        limit = max(1, min(int(limit), 500))
        if before_seq is not None and after_seq not in (None, 0):
            raise HTTPException(
                status_code=422, detail="before_seq 与 after_seq 不能同时使用"
            )
        stmt = select(BuildEvent).where(BuildEvent.session_id == session_id)
        if before_seq is not None:
            rows = list(
                (
                    await self.relation_db.execute(
                        stmt.where(BuildEvent.seq < int(before_seq))
                        .order_by(BuildEvent.seq.desc())
                        .limit(limit + 1)
                    )
                ).scalars().all()
            )
            has_more = len(rows) > limit
            rows = rows[:limit]
            rows.reverse()
        elif after_seq is not None and int(after_seq) > 0:
            rows = list(
                (
                    await self.relation_db.execute(
                        stmt.where(BuildEvent.seq > int(after_seq))
                        .order_by(BuildEvent.seq.asc())
                        .limit(limit + 1)
                    )
                ).scalars().all()
            )
            has_more = len(rows) > limit
            rows = rows[:limit]
        else:
            rows = list(
                (
                    await self.relation_db.execute(
                        stmt.order_by(BuildEvent.seq.desc()).limit(limit + 1)
                    )
                ).scalars().all()
            )
            has_more = len(rows) > limit
            rows = rows[:limit]
            rows.reverse()
        return {
            "events": [serialize_event(ev) for ev in rows],
            "has_more": has_more,
        }

    async def detail(
        self,
        user: User,
        session_id: str,
        *,
        before_seq: Optional[int] = None,
        after_seq: Optional[int] = None,
        limit: int = 100,
    ) -> dict:
        row = await self.get_session(user, session_id)
        page = await self._event_page(
            row.id, before_seq=before_seq, after_seq=after_seq, limit=limit
        )
        interactions = (
            await self.relation_db.execute(
                select(BuildInteraction)
                .where(BuildInteraction.session_id == row.id)
                .order_by(BuildInteraction.created_at.desc())
                .limit(50)
            )
        ).scalars().all()
        artifacts = list(
            (
                await self.relation_db.execute(
                    select(Artifact)
                    .where(
                        Artifact.session_id == row.id,
                        Artifact.deleted_at.is_(None),
                    )
                    .order_by(Artifact.created_at.desc())
                    .limit(200)
                )
            ).scalars().all()
        )
        trash = list(
            (
                await self.relation_db.execute(
                    select(Artifact)
                    .where(
                        Artifact.session_id == row.id,
                        Artifact.deleted_at.is_not(None),
                    )
                    .order_by(Artifact.deleted_at.desc())
                    .limit(100)
                )
            ).scalars().all()
        )
        runs = (
            await self.relation_db.execute(
                select(BuildRun)
                .where(BuildRun.session_id == row.id)
                .order_by(BuildRun.started_at.desc())
                .limit(20)
            )
        ).scalars().all()
        return {
            "session": self.serialize_session(row),
            "events": page["events"],
            "has_more": page["has_more"],
            "interactions": [serialize_interaction(row) for row in interactions],
            "artifacts": [serialize_artifact(row) for row in artifacts],
            "trash": [serialize_artifact(row) for row in trash],
            "runs": [serialize_run(row) for row in runs],
        }

    async def events(
        self,
        user: User,
        session_id: str,
        *,
        before_seq: Optional[int] = None,
        after_seq: Optional[int] = None,
        limit: int = 100,
    ) -> dict:
        row = await self.get_session(user, session_id)
        page = await self._event_page(
            row.id, before_seq=before_seq, after_seq=after_seq, limit=limit
        )
        pending = (
            await self.relation_db.execute(
                select(BuildInteraction)
                .where(
                    BuildInteraction.session_id == row.id,
                    BuildInteraction.status == "pending",
                )
                .order_by(BuildInteraction.created_at.asc())
            )
        ).scalars().all()
        return {
            "session": self.serialize_session(row),
            "events": page["events"],
            "has_more": page["has_more"],
            "pending": [serialize_interaction(row) for row in pending],
        }

    async def recover_interrupted(self, session_id: str, reason: str) -> bool:
        """把一个没有活 runtime 的 running/waiting 会话收尾。

        典型场景是后端重启：子进程随父进程消失，而数据库里的 run 还写着 running。
        不主动收尾，界面就会永远停在「运行中」，用户连输入框都点不了。
        """
        try:
            sid = UUID(str(session_id))
        except ValueError:
            return False
        session = await self.relation_db.get(BuildSession, sid)
        if session is None:
            return False
        runs = (
            await self.relation_db.execute(
                select(BuildRun).where(
                    BuildRun.session_id == sid, BuildRun.status == "running"
                )
            )
        ).scalars().all()
        pending = (
            await self.relation_db.execute(
                select(BuildInteraction).where(
                    BuildInteraction.session_id == sid,
                    BuildInteraction.status == "pending",
                )
            )
        ).scalars().all()
        active_inputs = (
            await self.relation_db.execute(
                select(BuildInput).where(
                    BuildInput.session_id == sid,
                    BuildInput.status.in_(("running", "delivered")),
                )
            )
        ).scalars().all()
        if (
            session.status not in ("running", "waiting")
            and not runs
            and not pending
            and not active_inputs
        ):
            return False
        for run in runs:
            run.status = "interrupted"
            run.finished_at = _now()
            run.error = reason
        for interaction in pending:
            interaction.status = "cancelled"
            interaction.answered_at = _now()
        for item in active_inputs:
            item.status = "interrupted"
            item.finished_at = _now()
            item.error = reason
        session.status = "interrupted"
        session.updated_at = _now()
        session.meta = {**(session.meta or {}), "last_error": reason}
        await self.relation_db.commit()
        await self.append_event(
            sid, None, "ametrine/interrupted", {"message": reason}
        )
        if getattr(session, "task_id", None):
            try:
                from src.pa import bridge as pa_bridge  # noqa: PLC0415

                await pa_bridge.on_session_interrupted(sid, reason)
            except Exception:  # noqa: BLE001 桥接失败不影响构建恢复
                pass
        return True

    async def delete_session(self, user: User, session_id: str) -> None:
        row = await self.get_session(user, session_id)
        title = row.title
        storage_keys: list[str] = []
        if hasattr(self.relation_db, "execute"):
            storage_keys = list(
                (
                    await self.relation_db.execute(
                        select(ArtifactVersion.storage_key)
                        .join(Artifact, Artifact.id == ArtifactVersion.artifact_id)
                        .where(Artifact.session_id == row.id)
                    )
                ).scalars().all()
            )
        await self.relation_db.delete(row)
        await self.relation_db.commit()
        if storage_keys:
            await anyio.to_thread.run_sync(
                artifact_versions.remove_storage_keys, storage_keys
            )
        # 工作区文件保留；只清掉 dsh 侧会话日志，避免残留不属于任何会话的数据。
        await anyio.to_thread.run_sync(
            lock.remove_session_logs, user.id, str(session_id)
        )
        await activity.record(
            user=user,
            kind="build",
            summary=f"删除构建会话：{title}",
            session_id=str(session_id),
            payload={"action": "session_deleted"},
        )

    # ── 事件与运行 ──────────────────────────────────────────────────────

    async def count_active_runs(self, user_id: int) -> int:
        total = await self.relation_db.scalar(
            select(func.count())
            .select_from(BuildRun)
            .join(BuildSession, BuildSession.id == BuildRun.session_id)
            .where(BuildSession.user_id == user_id, BuildRun.status == "running")
        )
        return int(total or 0)

    async def count_sessions(self, user_id: int) -> int:
        total = await self.relation_db.scalar(
            select(func.count())
            .select_from(BuildSession)
            .where(BuildSession.user_id == user_id)
        )
        return int(total or 0)

    async def _lock_user(self, user_id: int) -> None:
        """锁住用户行，让同一用户的 run/session 占位在 DB 事务内串行。

        Postgres 的行锁在 commit/rollback 时释放；并发请求在这里排队，后面的请求
        才会看到前面已提交的 running 行，而不是同时读到旧计数。
        """
        await self.relation_db.execute(
            select(User).where(User.id == user_id).with_for_update()
        )

    async def begin_run(
        self,
        user: User,
        session: BuildSession,
        prompt: str,
        attachments: list | None = None,
        context_refs: list[dict] | None = None,
    ) -> BuildRun:
        run = await self.reserve_run(user, session, prompt)
        await self.append_event(
            session.id,
            None,
            "ametrine/prompt",
            {
                "text": prompt,
                **({"attachments": attachment_metadata(attachments)} if attachments else {}),
                **({"context_refs": context_refs} if context_refs else {}),
            },
        )
        return run

    async def reserve_run(
        self, user: User, session: BuildSession, prompt: str
    ) -> BuildRun:
        """原子占位：锁用户行 -> 计数 -> 插入 running run。

        原先是 HTTP 层先 count 再 start_turn，两个并发会话请求会同时看到
        `active < limit` 从而一起启动。现在计数与插入包在同一个事务里，失败回滚，
        不会再出现超发。
        """
        try:
            await self._lock_user(user.id)
            human_priority = bool((session.meta or {}).get("pa_human_priority"))
            limit = max_active_runs() + (1 if human_priority else 0)
            enforce_active_run_limit(
                user, await self.count_active_runs(user.id), limit=limit
            )
            run = BuildRun(
                session_id=session.id,
                status="running",
                task_id=getattr(session, "task_id", None),
            )
            session.status = "running"
            meta = {**(session.meta or {}), "last_prompt": prompt[:400]}
            meta.pop("last_error", None)
            if bool(getattr(session, "auto_title", False)):
                generated = summarize_prompt_title(prompt)
                if generated:
                    session.title = generated[:200]
                    session.auto_title = False
            session.meta = meta
            self.relation_db.add(run)
            await self.relation_db.commit()
            await self.relation_db.refresh(run)
            await self._stage_pre_run_artifacts(run)
            return run
        except Exception:
            await self.relation_db.rollback()
            raise

    async def _stage_pre_run_artifacts(self, run: BuildRun) -> None:
        """run 开始前把已登记产物暂存起来；失败只记日志，不阻断运行。"""
        try:
            session = await self.relation_db.get(BuildSession, run.session_id)
            if session is None:
                return
            rows = list(
                (
                    await self.relation_db.execute(
                        select(Artifact).where(
                            Artifact.session_id == session.id,
                            Artifact.deleted_at.is_(None),
                        )
                    )
                ).scalars().all()
            )
            if not rows:
                return
            workspace = await self.relation_db.get(BuildWorkspace, session.workspace_id)
            if workspace is None:
                return
            manifest = await anyio.to_thread.run_sync(
                artifact_versions.stage_pre_run,
                str(run.id),
                workspace,
                [(str(row.id), row.path) for row in rows],
            )
            if manifest:
                run.meta = {**(run.meta or {}), "pre_artifacts": manifest}
                await self.relation_db.commit()
                await self.relation_db.refresh(run)
        except Exception as exc:  # noqa: BLE001
            try:
                await self.relation_db.rollback()
            except Exception:  # noqa: BLE001
                pass
            config_logger.warning(
                "stage artifacts before run failed run=%s: %s",
                getattr(run, "id", ""),
                exc,
            )

    async def append_event(
        self,
        session_id: UUID,
        run_id: UUID | None,
        event_type: str,
        payload: dict,
    ) -> BuildEvent:
        seq = int(
            (
                await self.relation_db.execute(
                    select(func.coalesce(func.max(BuildEvent.seq), 0)).where(
                        BuildEvent.session_id == session_id
                    )
                )
            ).scalar_one()
        ) + 1
        row = BuildEvent(
            session_id=session_id,
            run_id=run_id,
            seq=seq,
            type=event_type[:64],
            payload=payload,
        )
        self.relation_db.add(row)
        session = await self.relation_db.get(BuildSession, session_id)
        if session is not None:
            session.updated_at = _now()
            meta = dict(session.meta or {})
            if event_type == "assistant/message":
                text = _assistant_text(payload.get("data") or {})
                if text:
                    meta["last_assistant"] = text[:1200]
            if event_type == "turn/end":
                session.status = "idle"
            session.meta = meta
        await self.relation_db.commit()
        # Insert 在 commit 时已经完成，id/seq 等字段已就绪；commit 后的 refresh
        # 既多余又会在连接回收/取消的瞬间把已提交的事件报成 notification 失败。
        return row

    async def mark_input_delivered(self, input_id: UUID, run_id: UUID) -> None:
        row = await self.relation_db.get(BuildInput, input_id)
        if row is None:
            return
        row.status = "delivered"
        row.run_id = run_id
        row.delivered_at = _now()
        await self.relation_db.commit()

    async def finish_run(
        self,
        run_id: UUID,
        *,
        status: str = "done",
        error: str | None = None,
        usage: dict | None = None,
    ) -> None:
        run = await self.relation_db.get(BuildRun, run_id)
        if run is None:
            return
        run.status = status
        run.finished_at = _now()
        run.error = error
        run.usage = usage or run.usage or {}
        cleanup_run_id: str | None = None
        if (run.meta or {}).get("pre_artifacts"):
            run.meta = {
                k: v for k, v in (run.meta or {}).items() if k != "pre_artifacts"
            }
            cleanup_run_id = str(run.id)
        session = await self.relation_db.get(BuildSession, run.session_id)
        if session is not None:
            session.status = "idle" if status in ("done", "cancelled") else "failed"
            session.updated_at = _now()
        delivered = (
            await self.relation_db.execute(
                select(BuildInput).where(
                    BuildInput.run_id == run_id,
                    BuildInput.status.in_(("delivered", "running")),
                )
            )
        ).scalars().all()
        target_status = {
            "done": "done",
            "cancelled": "cancelled",
            "interrupted": "interrupted",
        }.get(status, "failed")
        for item in delivered:
            item.status = target_status
            item.finished_at = _now()
            if error:
                item.error = error
        await self.relation_db.commit()
        if cleanup_run_id:
            await anyio.to_thread.run_sync(
                artifact_versions.cleanup_staging, cleanup_run_id
            )

    # ── 审批与提问 ──────────────────────────────────────────────────────

    async def create_interaction(
        self,
        session_id: UUID,
        run_id: UUID | None,
        *,
        kind: str,
        request_id: str,
        payload: dict,
    ) -> BuildInteraction:
        existing = (
            await self.relation_db.execute(
                select(BuildInteraction).where(
                    BuildInteraction.session_id == session_id,
                    BuildInteraction.request_id == request_id,
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing
        row = BuildInteraction(
            session_id=session_id,
            run_id=run_id,
            kind=kind,
            request_id=request_id[:128],
            payload=payload,
            status="pending",
        )
        self.relation_db.add(row)
        session = await self.relation_db.get(BuildSession, session_id)
        if session is not None:
            session.status = "waiting"
            session.updated_at = _now()
        await self.relation_db.commit()
        await self.relation_db.refresh(row)
        return row

    async def get_interaction(self, user: User, session_id: str, interaction_id: str) -> tuple[BuildSession, BuildInteraction]:
        session = await self.get_session(user, session_id)
        try:
            parsed = UUID(str(interaction_id))
        except ValueError:
            raise HTTPException(status_code=404, detail="审批/提问不存在")
        row = await self.relation_db.get(BuildInteraction, parsed)
        if row is None or row.session_id != session.id:
            raise HTTPException(status_code=404, detail="审批/提问不存在")
        return session, row

    async def answer_interaction(self, row: BuildInteraction, response: dict) -> None:
        row.status = "answered"
        row.response = response
        row.answered_at = _now()
        session = await self.relation_db.get(BuildSession, row.session_id)
        if session is not None:
            session.status = "running"
            session.updated_at = _now()
        await self.relation_db.commit()

    async def timeout_interaction(self, row: BuildInteraction) -> None:
        row.status = "timed_out"
        row.response = {"timeout": True}
        row.answered_at = _now()
        session = await self.relation_db.get(BuildSession, row.session_id)
        if session is not None:
            session.status = "running"
            session.updated_at = _now()
        await self.relation_db.commit()

    # ── 持久化输入队列 ──────────────────────────────────────────────────

    async def create_input(
        self,
        session_id: UUID,
        *,
        text: str,
        attachments: list[dict] | None = None,
        mode: str = "queue",
        status: str = "pending",
        run_id: UUID | None = None,
        meta: dict | None = None,
    ) -> BuildInput:
        row = BuildInput(
            session_id=session_id,
            run_id=run_id,
            mode=(mode or "queue")[:16],
            status=status,
            text=text or "",
            attachments=list(attachments or []),
            meta=dict(meta or {}),
        )
        self.relation_db.add(row)
        await self.relation_db.commit()
        await self.relation_db.refresh(row)
        return row

    async def claim_next_pending_input(self, session_id: UUID) -> BuildInput | None:
        row = (
            await self.relation_db.execute(
                select(BuildInput)
                .where(
                    BuildInput.session_id == session_id,
                    BuildInput.status == "pending",
                )
                .order_by(BuildInput.created_at.asc(), BuildInput.id.asc())
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        row.status = "running"
        row.delivered_at = _now()
        await self.relation_db.commit()
        await self.relation_db.refresh(row)
        return row

    async def attach_input_run(self, input_id: UUID, run_id: UUID) -> None:
        row = await self.relation_db.get(BuildInput, input_id)
        if row is None:
            return
        row.run_id = run_id
        await self.relation_db.commit()

    async def finish_input(
        self,
        input_id: UUID,
        *,
        status: str = "done",
        run_id: UUID | None = None,
        error: str | None = None,
    ) -> None:
        row = await self.relation_db.get(BuildInput, input_id)
        if row is None:
            return
        row.status = status
        if run_id is not None:
            row.run_id = run_id
        row.error = error
        row.finished_at = _now()
        await self.relation_db.commit()

    async def cancel_pending_inputs(self, session_id: UUID, reason: str = "cancelled") -> int:
        rows = (
            await self.relation_db.execute(
                select(BuildInput).where(
                    BuildInput.session_id == session_id,
                    BuildInput.status == "pending",
                )
            )
        ).scalars().all()
        for row in rows:
            row.status = "cancelled"
            row.error = reason
            row.finished_at = _now()
        if rows:
            await self.relation_db.commit()
        return len(rows)

    async def has_running_background_jobs(self, session_id: UUID) -> bool:
        rows = (
            await self.relation_db.execute(
                select(BuildEvent)
                .where(
                    BuildEvent.session_id == session_id,
                    BuildEvent.type.in_(("job/registered", "job/settled")),
                )
                .order_by(BuildEvent.seq.asc())
            )
        ).scalars().all()
        return bool(running_background_job_ids(rows))

    async def running_job_owner(self, session_id: UUID, job_id: str) -> str | None:
        rows = (
            await self.relation_db.execute(
                select(BuildEvent)
                .where(
                    BuildEvent.session_id == session_id,
                    BuildEvent.type.in_(("job/registered", "job/settled")),
                )
                .order_by(BuildEvent.seq.asc())
            )
        ).scalars().all()
        owner: str | None = None
        active: set[str] = set()
        for row in rows:
            data = (row.payload or {}).get("data") or {}
            if not isinstance(data, dict):
                continue
            row_job = str(data.get("jobId") or data.get("job_id") or "")
            if not row_job:
                continue
            if row.type == "job/registered":
                active.add(row_job)
                if row_job == job_id and data.get("owner"):
                    owner = str(data.get("owner"))
            elif row.type == "job/settled":
                active.discard(row_job)
        return owner if job_id in active else None

    async def cancel_interactions(self, session_id: UUID) -> None:
        rows = (
            await self.relation_db.execute(
                select(BuildInteraction).where(
                    BuildInteraction.session_id == session_id,
                    BuildInteraction.status == "pending",
                )
            )
        ).scalars().all()
        for row in rows:
            row.status = "cancelled"
            row.answered_at = _now()
        await self.relation_db.commit()

    # ── 产物 ────────────────────────────────────────────────────────────

    async def _promote_staged_version(
        self,
        staged: dict[str, Any],
        row: Artifact,
        *,
        reason: str,
        created_by: int,
    ) -> None:
        moved = await anyio.to_thread.run_sync(
            artifact_versions.move_staged_blob,
            str(staged.get("staged") or ""),
            str(row.id),
        )
        if moved is None:
            return
        version_id, storage_key = moved
        self.relation_db.add(
            artifact_versions.build_version_row(
                row,
                staged,
                version_id=version_id,
                storage_key=storage_key,
                reason=reason,
                created_by=created_by,
            )
        )

    async def sync_artifacts(
        self,
        session: BuildSession,
        user: User,
        *,
        run_id: UUID | None = None,
    ) -> list[dict]:
        workspace = await self.relation_db.get(BuildWorkspace, session.workspace_id)
        if workspace is None:
            return []
        found = await anyio.to_thread.run_sync(_scan_workspace, Path(workspace.path))
        found_by_path = {item["path"]: item for item in found}
        rows = list(
            (
                await self.relation_db.execute(
                    select(Artifact).where(Artifact.session_id == session.id)
                )
            ).scalars().all()
        )
        existing = {row.path: row for row in rows}
        run: BuildRun | None = None
        if run_id is not None:
            run = await self.relation_db.get(BuildRun, run_id)
        else:
            run = (
                await self.relation_db.execute(
                    select(BuildRun)
                    .where(BuildRun.session_id == session.id)
                    .order_by(BuildRun.started_at.desc(), BuildRun.id.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
        manifest = list(((run.meta or {}) if run is not None else {}).get("pre_artifacts") or [])
        staged_by_artifact = {
            str(item.get("artifact_id")): item
            for item in manifest
            if item.get("artifact_id") and item.get("staged")
        }
        created: list[dict] = []
        now = _now()
        for row in rows:
            item = found_by_path.get(row.path)
            staged = staged_by_artifact.get(str(row.id))
            if item is not None:
                changed = (
                    item["sha256"] != row.sha256
                    or item["size"] != row.size
                    or row.deleted_at is not None
                )
                if changed:
                    if (
                        staged is not None
                        and staged.get("sha256")
                        and staged.get("sha256") != item["sha256"]
                    ):
                        await self._promote_staged_version(
                            staged, row, reason="pre_edit", created_by=user.id
                        )
                    row.title = item["title"]
                    row.kind = item["kind"]
                    row.size = item["size"]
                    row.sha256 = item["sha256"]
                    row.deleted_at = None
            else:
                if row.deleted_at is None:
                    if staged is not None:
                        await self._promote_staged_version(
                            staged, row, reason="pre_delete", created_by=user.id
                        )
                    row.deleted_at = now
        for item in found:
            if item["path"] in existing:
                continue
            row = Artifact(
                session_id=session.id,
                workspace_id=session.workspace_id,
                tenant_id=session.tenant_id,
                user_id=session.user_id,
                path=item["path"],
                title=item["title"],
                kind=item["kind"],
                size=item["size"],
                sha256=item["sha256"],
            )
            self.relation_db.add(row)
            created.append(item)
        run_cleanup_id: str | None = None
        if run is not None:
            run_cleanup_id = str(run.id)
            if manifest:
                run.meta = {
                    k: v
                    for k, v in (run.meta or {}).items()
                    if k != "pre_artifacts"
                }
        await self.relation_db.commit()
        if run_cleanup_id:
            await anyio.to_thread.run_sync(
                artifact_versions.cleanup_staging, run_cleanup_id
            )
        for item in created:
            await activity.record(
                user=user,
                kind="artifact",
                summary=f"构建产物：{item['path']}",
                session_id=str(session.id),
                ref_id=item["path"],
                payload={"size": item["size"], "kind": item["kind"]},
            )
        return created

    async def artifacts(self, user: User, session_id: str) -> list[dict]:
        session = await self.get_session(user, session_id)
        rows = (
            await self.relation_db.execute(
                select(Artifact)
                .where(
                    Artifact.session_id == session.id,
                    Artifact.deleted_at.is_(None),
                )
                .order_by(Artifact.created_at.desc())
            )
        ).scalars().all()
        return [serialize_artifact(row) for row in rows]

    async def _get_session_artifact(
        self, session: BuildSession, user: User, artifact_id: str
    ) -> Artifact:
        try:
            aid = UUID(str(artifact_id))
        except ValueError:
            raise HTTPException(status_code=404, detail="产物不存在")
        artifact = await self.relation_db.get(Artifact, aid)
        if (
            artifact is None
            or artifact.session_id != session.id
            or artifact.user_id != user.id
        ):
            raise HTTPException(status_code=404, detail="产物不存在")
        return artifact

    async def artifact_versions(
        self, user: User, session_id: str, artifact_id: str
    ) -> dict[str, Any]:
        session = await self.get_session(user, session_id)
        artifact = await self._get_session_artifact(session, user, artifact_id)
        rows = (
            await self.relation_db.execute(
                select(ArtifactVersion)
                .where(ArtifactVersion.artifact_id == artifact.id)
                .order_by(ArtifactVersion.created_at.desc(), ArtifactVersion.id.desc())
            )
        ).scalars().all()
        return {
            "artifact": serialize_artifact(artifact),
            "versions": [artifact_versions.serialize_version(row) for row in rows],
        }

    async def restore_artifact(
        self,
        user: User,
        session_id: str,
        artifact_id: str,
        *,
        version_id: Optional[str] = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        if confirm is not True:
            raise HTTPException(status_code=422, detail="恢复版本需要 confirm=true")
        session = await self.get_session(user, session_id)
        artifact = await self._get_session_artifact(session, user, artifact_id)
        if version_id:
            try:
                vid = UUID(str(version_id))
            except ValueError:
                raise HTTPException(status_code=404, detail="版本快照不存在")
            version = await self.relation_db.get(ArtifactVersion, vid)
            if version is None or version.artifact_id != artifact.id:
                raise HTTPException(status_code=404, detail="版本快照不存在")
        else:
            version = (
                await self.relation_db.execute(
                    select(ArtifactVersion)
                    .where(ArtifactVersion.artifact_id == artifact.id)
                    .order_by(
                        ArtifactVersion.created_at.desc(), ArtifactVersion.id.desc()
                    )
                    .limit(1)
                )
            ).scalar_one_or_none()
            if version is None:
                raise HTTPException(status_code=409, detail="该产物还没有可恢复的版本快照")
        workspace = await self.relation_db.get(BuildWorkspace, session.workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="项目不存在")
        data = await anyio.to_thread.run_sync(
            artifact_versions.read_version_bytes, version
        )
        current_data: Optional[bytes] = None
        try:
            target = await anyio.to_thread.run_sync(
                files.resolve_workspace_file, workspace, artifact.path
            )
            if target.stat().st_size <= artifact_versions.MAX_SNAPSHOT_BYTES:
                current_data = await anyio.to_thread.run_sync(target.read_bytes)
        except files.WorkspaceError as exc:
            if exc.status_code != 404:
                raise HTTPException(status_code=exc.status_code, detail=exc.detail)
        except OSError:
            current_data = None
        current_sha = (
            hashlib.sha256(current_data).hexdigest()
            if current_data is not None
            else None
        )
        was_trashed = artifact.deleted_at is not None
        pre_restore_version_id: Optional[str] = None
        if current_data is not None and current_sha != version.sha256:
            moved = await anyio.to_thread.run_sync(
                artifact_versions.write_new_version_blob, str(artifact.id), current_data
            )
            pre_vid, storage_key = moved
            pre_row = artifact_versions.build_version_row_from_bytes(
                artifact,
                current_data,
                version_id=pre_vid,
                storage_key=storage_key,
                reason="pre_restore",
                created_by=user.id,
            )
            self.relation_db.add(pre_row)
            pre_restore_version_id = str(pre_row.id)
        if current_sha != version.sha256:
            await anyio.to_thread.run_sync(
                files.restore_workspace_content, workspace, artifact.path, data
            )
        artifact.size = len(data)
        artifact.sha256 = version.sha256
        artifact.deleted_at = None
        self.relation_db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="build-artifact",
                action="restore",
                target=str(artifact.id)[:255],
                status="ok",
                detail={
                    "session_id": str(session.id),
                    "path": artifact.path,
                    "version_id": str(version.id),
                    "sha256": version.sha256,
                    "pre_restore_version_id": pre_restore_version_id,
                    "from_trash": was_trashed,
                },
            )
        )
        await self.relation_db.commit()
        await self.relation_db.refresh(artifact)
        return {
            "ok": True,
            "artifact": serialize_artifact(artifact),
            "restored_version": artifact_versions.serialize_version(version),
            "pre_restore_version_id": pre_restore_version_id,
        }

    async def purge_artifact(
        self,
        user: User,
        session_id: str,
        artifact_id: str,
        *,
        confirm: bool = False,
    ) -> dict[str, Any]:
        if confirm is not True:
            raise HTTPException(status_code=422, detail="彻底删除需要 confirm=true")
        session = await self.get_session(user, session_id)
        artifact = await self._get_session_artifact(session, user, artifact_id)
        if artifact.deleted_at is None:
            raise HTTPException(
                status_code=409,
                detail="只能彻底删除回收站中的产物；使用中的产物不会直接删除",
            )
        keys = list(
            (
                await self.relation_db.execute(
                    select(ArtifactVersion.storage_key).where(
                        ArtifactVersion.artifact_id == artifact.id
                    )
                )
            ).scalars().all()
        )
        aid = str(artifact.id)
        path = artifact.path
        sha = artifact.sha256
        self.relation_db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="build-artifact",
                action="purge",
                target=aid[:255],
                status="ok",
                detail={
                    "session_id": str(session.id),
                    "path": path,
                    "sha256": sha,
                    "versions": len(keys),
                },
            )
        )
        await self.relation_db.delete(artifact)
        await self.relation_db.commit()
        if keys:
            await anyio.to_thread.run_sync(
                artifact_versions.remove_storage_keys, keys
            )
        return {"ok": True, "artifact_id": aid, "deleted_versions": len(keys)}

    # ── 插件工坊说明 ────────────────────────────────────────────────────

    @staticmethod
    def _write_creator_guide(workspace: Path) -> None:
        workspace = Path(workspace)
        workspace.mkdir(parents=True, exist_ok=True)
        guide = workspace / "AMETRINE_PLUGIN_GUIDE.md"
        if guide.is_symlink():
            # 指向外部（或悬空）的软链不能被 write_text 跟随；换成本地文件。
            guide.unlink()
        elif guide.exists():
            return
        guide.write_text(
            "# Ametrine 插件工坊\n\n"
            "这个工作区属于 Ametrine Build 的 Creator preset（dsh `cordis`）。\n\n"
            "- 新插件用标准 dsh bundle：`package.json` 里声明 `dsh.bundle.patch`，"
            "并声明 `engines.dsh` 与 `peerDependencies`。\n"
            "- 先在 `plugins/<name>/` 下开发，用本会话里的 dsh 文档与 `cordis_inspect` 查 API。\n"
            "- 需要宿主能力时优先写 out-of-tree 插件，不要改 dsh 安装目录或 Ametrine 后端源码。\n"
            "- 完成并通过本地验证后，告诉用户到「构建 → 插件」里安装/启用；"
            "正式 profile 的变更需要用户确认。\n",
            encoding="utf-8",
        )


def _assistant_text(data: dict) -> str:
    message = data.get("message") if isinstance(data, dict) else None
    if not isinstance(message, dict):
        return ""
    parts: list[str] = []
    for block in message.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text") or ""))
    return "".join(parts)


def _scan_workspace(root: Path) -> list[dict]:
    out: list[dict] = []
    if not root.exists():
        return out
    root_resolved = root.resolve()
    count = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        kept_dirs: list[str] = []
        for dirname in dirnames:
            if dirname in SKIP_DIRS or dirname.startswith(".git"):
                continue
            candidate = Path(dirpath) / dirname
            if candidate.is_symlink():
                continue
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(root_resolved):
                continue
            kept_dirs.append(dirname)
        dirnames[:] = kept_dirs
        for name in filenames:
            if count >= 500:
                return out
            if name.startswith(".DS_Store"):
                continue
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            try:
                file_stat = path.lstat()
            except OSError:
                continue
            if not stat_module.S_ISREG(file_stat.st_mode):
                continue
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(root_resolved):
                continue
            if file_stat.st_size > 4 * 1024 * 1024:
                continue
            try:
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError:
                continue
            relative = str(path.relative_to(root))
            suffix = path.suffix.lower()
            kind = "markdown" if suffix in (".md", ".mdx") else (
                "code" if suffix in (".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".json", ".yml", ".yaml")
                else "file"
            )
            out.append(
                {
                    "path": relative,
                    "title": path.name,
                    "kind": kind,
                    "size": file_stat.st_size,
                    "sha256": digest,
                }
            )
            count += 1
    return out


def serialize_event(row: BuildEvent) -> dict:
    payload = row.payload or {}
    return {
        "seq": row.seq,
        "type": row.type,
        "data": payload.get("data") if "data" in payload else payload,
        "run_id": str(row.run_id) if row.run_id else None,
        "created_at": _iso(row.created_at),
    }


def serialize_interaction(row: BuildInteraction) -> dict:
    return {
        "id": str(row.id),
        "kind": row.kind,
        "request_id": row.request_id,
        "payload": row.payload or {},
        "status": row.status,
        "response": row.response,
        "created_at": _iso(row.created_at),
        "answered_at": _iso(row.answered_at),
    }


def serialize_artifact(row: Artifact) -> dict:
    return {
        "id": str(row.id),
        "path": row.path,
        "title": row.title,
        "kind": row.kind,
        "size": row.size,
        "sha256": row.sha256,
        "kb_document_id": str(row.kb_document_id) if getattr(row, "kb_document_id", None) else None,
        "deleted_at": _iso(getattr(row, "deleted_at", None)),
        "created_at": _iso(row.created_at),
    }


def serialize_run(row: BuildRun) -> dict:
    return {
        "id": str(row.id),
        "status": row.status,
        "task_id": str(row.task_id) if getattr(row, "task_id", None) else None,
        "started_at": _iso(row.started_at),
        "finished_at": _iso(row.finished_at),
        "error": row.error,
        "usage": row.usage or {},
    }


async def reconcile_orphaned_build_state(reason: str) -> int:
    """启动时收尾所有没有活 runtime 的构建会话；返回处理数量。"""
    from src.client import async_session  # noqa: PLC0415

    async with async_session() as db:
        service = BuildService(db)
        session_ids = set(
            (
                await db.execute(
                    select(BuildSession.id).where(
                        BuildSession.status.in_(("running", "waiting"))
                    )
                )
            ).scalars().all()
        )
        session_ids.update(
            (
                await db.execute(
                    select(BuildRun.session_id).where(BuildRun.status == "running")
                )
            ).scalars().all()
        )
        fixed = 0
        for sid in session_ids:
            if await service.recover_interrupted(str(sid), reason):
                fixed += 1
        return fixed


def get_build_service(relation_db: AsyncSession) -> BuildService:
    return BuildService(relation_db=relation_db)

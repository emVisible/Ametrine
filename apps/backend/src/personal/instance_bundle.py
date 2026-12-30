"""个人实例包：导出可携带事实（宪章/设置/陪伴/记忆/个人账本）并恢复到空实例。"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    PersonalCharterVersion,
    PersonalCompanion,
    PersonalLedger,
    PersonalMemoryItem,
    PluginAudit,
    User,
)

from .charter import (
    PersonalCharterService,
    charter_sha256,
    clean_charter_content,
)
from .companions import (
    COMPANION_COLORS,
    DEFAULT_COMPANION_ID,
    MAX_COMPANIONS,
    create_companion,
    ensure_companions,
    list_companions,
    normalize_companion_id,
    update_companion,
)
from .canonical import FIELDS, ZERO, line_hash, to_gmt8
from .dto import PersonalSettingsIn
from .instance import _public_preferences, build_instance_manifest
from .projection import MemoryProjection
from .service import PersonalService

INSTANCE_BUNDLE_FORMAT = "ametrine.instance.bundle.v1"
INSTANCE_BUNDLE_VERSION = 1
MAX_BUNDLE_LEDGER_ROWS = 50_000
MAX_BUNDLE_CHARTER_VERSIONS = 500


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


async def export_instance_bundle(
    service: PersonalService, user: User, tenant_id: int
) -> dict[str, Any]:
    db = service.relation_db
    manifest = await build_instance_manifest(db, user, tenant_id, service)
    charter_rows = (
        await db.execute(
            select(PersonalCharterVersion)
            .where(PersonalCharterVersion.tenant_id == int(tenant_id))
            .order_by(PersonalCharterVersion.revision.asc())
        )
    ).scalars().all()
    companions = await list_companions(db, tenant_id)
    memory = await MemoryProjection(db).export_data(tenant_id)
    ledger = await service.payloads(tenant_id)
    return {
        "format": INSTANCE_BUNDLE_FORMAT,
        "version": INSTANCE_BUNDLE_VERSION,
        "exported_at": manifest["generated_at"],
        "manifest": manifest,
        "charter": {
            "versions": [
                {
                    "revision": int(row.revision),
                    "content": row.content,
                    "sha256": row.sha256,
                    "note": row.note,
                    "is_active": bool(row.is_active),
                    "created_at": _iso(row.created_at),
                }
                for row in charter_rows
            ]
        },
        "settings": manifest["settings"],
        "preferences": manifest["preferences"],
        "companions": [
            {
                "id": row.companion_id,
                "name": row.name,
                "tagline": row.tagline or "",
                "color": row.color or "rose",
                "archived": row.archived_at is not None,
            }
            for row in companions
        ],
        "memory": memory,
        "ledger": ledger,
    }


def _validate_ledger(raw: Any, errors: list[str]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("ledger 必须是数组")
        return []
    if len(raw) > MAX_BUNDLE_LEDGER_ROWS:
        errors.append(f"ledger 行数超过上限 {MAX_BUNDLE_LEDGER_ROWS}")
        return []
    rows: list[dict[str, Any]] = []
    expected_seq = 1
    expected_prev = ZERO
    seen_ids: set[str] = set()
    for index, row in enumerate(raw):
        if not isinstance(row, dict):
            errors.append(f"ledger[{index}] 必须是对象")
            break
        missing = [key for key in FIELDS if key not in row]
        if missing:
            errors.append(f"ledger[{index}] 缺少字段：{', '.join(missing)}")
            break
        try:
            if line_hash(row) != row.get("hash"):
                errors.append(f"ledger[{index}] hash 与内容不一致")
                break
        except Exception:  # noqa: BLE001 非 canonical 字段类型直接判无效
            errors.append(f"ledger[{index}] 字段类型不合法")
            break
        if row.get("seq") != expected_seq or row.get("prev") != expected_prev:
            errors.append(f"ledger[{index}] 不在链上（期望 seq={expected_seq}）")
            break
        row_id = str(row.get("id") or "")
        if not row_id or row_id in seen_ids:
            errors.append(f"ledger[{index}] id 缺失或重复")
            break
        try:
            to_gmt8(str(row.get("occurred_at")))
            to_gmt8(str(row.get("recorded_at")))
            to_gmt8(str(row.get("valid_from")))
            if row.get("valid_until") is not None:
                to_gmt8(str(row.get("valid_until")))
        except Exception:  # noqa: BLE001
            errors.append(f"ledger[{index}] 时间字段不合法")
            break
        seen_ids.add(row_id)
        rows.append(row)
        expected_seq += 1
        expected_prev = str(row.get("hash"))
    return rows


def _validate_charter_versions(raw: Any, errors: list[str]) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, dict):
        errors.append("charter 必须是对象")
        return []
    rows = raw.get("versions")
    if rows is None:
        return []
    if not isinstance(rows, list):
        errors.append("charter.versions 必须是数组")
        return []
    if len(rows) > MAX_BUNDLE_CHARTER_VERSIONS:
        errors.append(f"宪章版本数超过上限 {MAX_BUNDLE_CHARTER_VERSIONS}")
        return []
    versions: list[dict[str, str]] = []
    previous_sha: str | None = None
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            errors.append(f"charter.versions[{index}] 必须是对象")
            continue
        try:
            content = clean_charter_content(str(row.get("content") or ""))
        except HTTPException as exc:
            errors.append(f"charter.versions[{index}]：{exc.detail}")
            continue
        digest = charter_sha256(content)
        if digest == previous_sha:
            continue
        note = str(row.get("note") or "").strip()[:200]
        versions.append({"content": content, "note": note})
        previous_sha = digest
    return versions


def _validate_settings(raw: Any, errors: list[str]) -> dict[str, str] | None:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        errors.append("settings 必须是对象")
        return None
    try:
        parsed = PersonalSettingsIn.model_validate(raw)
        ZoneInfo(parsed.timezone)
        return {"actor": parsed.actor.strip() or "哥哥", "timezone": parsed.timezone}
    except Exception:  # noqa: BLE001
        errors.append("settings 不合法")
        return None


def _validate_companions(raw: Any, errors: list[str]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errors.append("companions 必须是数组")
        return []
    if len(raw) > MAX_COMPANIONS:
        errors.append(f"companions 数量超过上限 {MAX_COMPANIONS}")
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            errors.append(f"companions[{index}] 必须是对象")
            continue
        try:
            cid = normalize_companion_id(str(item.get("id") or ""))
        except HTTPException as exc:
            errors.append(f"companions[{index}]：{exc.detail}")
            continue
        if cid in seen:
            errors.append(f"companions[{index}] id 重复：{cid}")
            continue
        name = " ".join(str(item.get("name") or "").split())
        if not name or len(name) > 50:
            errors.append(f"companions[{index}] 名字需要 1–50 个字符")
            continue
        color = str(item.get("color") or "rose").strip().lower()
        if color not in COMPANION_COLORS:
            errors.append(f"companions[{index}] 颜色不合法")
            continue
        archived = bool(item.get("archived"))
        if cid == DEFAULT_COMPANION_ID and archived:
            errors.append("默认陪伴 Amy 不可归档")
            continue
        seen.add(cid)
        out.append(
            {
                "id": cid,
                "name": name,
                "tagline": " ".join(str(item.get("tagline") or "").split())[:500],
                "color": color,
                "archived": archived,
            }
        )
    return out


async def _target_conflicts(db: AsyncSession, tenant_id: int) -> list[str]:
    tid = int(tenant_id)
    conflicts: list[str] = []
    ledger_count = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalLedger)
            .where(PersonalLedger.tenant_id == tid)
        )
        or 0
    )
    if ledger_count:
        conflicts.append("ledger_not_empty")
    memory_count = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalMemoryItem)
            .where(PersonalMemoryItem.tenant_id == tid)
        )
        or 0
    )
    if memory_count:
        conflicts.append("memory_not_empty")
    charter_count = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalCharterVersion)
            .where(PersonalCharterVersion.tenant_id == tid)
        )
        or 0
    )
    if charter_count:
        conflicts.append("charter_not_empty")
    custom_companions = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalCompanion)
            .where(
                PersonalCompanion.tenant_id == tid,
                PersonalCompanion.companion_id != DEFAULT_COMPANION_ID,
            )
        )
        or 0
    )
    if custom_companions:
        conflicts.append("custom_companions_present")
    return conflicts


async def _validate_bundle(
    db: AsyncSession, tenant_id: int, data: Any
) -> dict[str, Any]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return {
            "valid": False,
            "applicable": False,
            "conflicts": [],
            "errors": ["实例包必须是 JSON 对象"],
            "counts": {"ledger": 0, "memory": 0, "charter_versions": 0, "companions": 0},
            "_validated": None,
        }
    if data.get("format") != INSTANCE_BUNDLE_FORMAT:
        errors.append("实例包格式不支持")
    if int(data.get("version") or 0) != INSTANCE_BUNDLE_VERSION:
        errors.append("实例包版本不支持")
    ledger_rows = _validate_ledger(data.get("ledger"), errors)
    charter_versions = _validate_charter_versions(data.get("charter"), errors)
    settings = _validate_settings(data.get("settings"), errors)
    raw_preferences = data.get("preferences")
    if raw_preferences is None:
        raw_preferences = {}
    if not isinstance(raw_preferences, dict):
        errors.append("preferences 必须是对象")
        raw_preferences = {}
    preferences = _public_preferences(raw_preferences)
    if not isinstance(preferences, dict):
        preferences = {}
    companions = _validate_companions(data.get("companions"), errors)
    memory_data = data.get("memory")
    memory_items: list[Any] = []
    if memory_data is None:
        memory_data = {
            "format": "ametrine.memory.v1",
            "version": 1,
            "items": [],
        }
    if not isinstance(memory_data, dict):
        errors.append("memory 必须是对象")
    else:
        raw_items = memory_data.get("items")
        if isinstance(raw_items, list):
            memory_items = raw_items
        else:
            errors.append("memory.items 必须是数组")
        try:
            memory_preview = await MemoryProjection(db).import_data(
                int(tenant_id), memory_data, dry_run=True
            )
            if int(memory_preview.get("rejected") or 0) > 0:
                errors.extend(
                    [f"memory：{item}" for item in (memory_preview.get("errors") or [])[:5]]
                )
        except HTTPException as exc:
            errors.append(f"memory：{exc.detail}")
        except Exception:  # noqa: BLE001
            errors.append("memory 校验失败")
    conflicts = await _target_conflicts(db, tenant_id)
    valid = not errors
    return {
        "valid": valid,
        "applicable": bool(valid and not conflicts),
        "conflicts": conflicts,
        "errors": errors,
        "counts": {
            "ledger": len(ledger_rows),
            "memory": len(memory_items),
            "charter_versions": len(charter_versions),
            "companions": len(companions),
        },
        "_validated": {
            "ledger": ledger_rows,
            "charter_versions": charter_versions,
            "settings": settings or {"actor": "哥哥", "timezone": "Asia/Shanghai"},
            "preferences": preferences,
            "companions": companions,
            "memory": memory_data,
        },
    }


async def _cleanup_partial_import(
    db: AsyncSession,
    user_id: int,
    tenant_id: int,
    preferences_before: dict[str, Any],
    amy_before: dict[str, Any] | None,
    started_at: datetime,
) -> None:
    await db.rollback()
    tid = int(tenant_id)
    await db.execute(delete(PersonalLedger).where(PersonalLedger.tenant_id == tid))
    await db.execute(
        delete(PersonalMemoryItem).where(PersonalMemoryItem.tenant_id == tid)
    )
    await db.execute(
        delete(PersonalCharterVersion).where(PersonalCharterVersion.tenant_id == tid)
    )
    if amy_before is None:
        await db.execute(
            delete(PersonalCompanion).where(PersonalCompanion.tenant_id == tid)
        )
    else:
        await db.execute(
            delete(PersonalCompanion).where(
                PersonalCompanion.tenant_id == tid,
                PersonalCompanion.companion_id != DEFAULT_COMPANION_ID,
            )
        )
        row = await db.get(PersonalCompanion, (tid, DEFAULT_COMPANION_ID))
        if row is not None:
            row.name = amy_before["name"]
            row.tagline = amy_before["tagline"]
            row.color = amy_before["color"]
            row.archived_at = amy_before["archived_at"]
    await db.execute(
        delete(PluginAudit).where(
            PluginAudit.tenant_id == tid,
            PluginAudit.user_id == user_id,
            PluginAudit.created_at >= started_at,
            PluginAudit.profile.in_(("personal-charter", "personal-instance")),
        )
    )
    target = await db.get(User, int(user_id))
    if target is not None:
        target.preferences = copy.deepcopy(preferences_before)
    await db.commit()


async def import_instance_bundle(
    service: PersonalService,
    user: User,
    tenant_id: int,
    data: Any,
    *,
    dry_run: bool = True,
    confirm: bool = False,
) -> dict[str, Any]:
    db = service.relation_db
    report = await _validate_bundle(db, tenant_id, data)
    validated = report.pop("_validated")
    result = {"dry_run": bool(dry_run), **report}
    if dry_run:
        return result
    if not confirm:
        raise HTTPException(status_code=422, detail="导入实例需要 confirm=true")
    if not report["valid"]:
        detail = "；".join(report["errors"][:5]) or "实例包无效"
        raise HTTPException(status_code=422, detail=detail)
    if report["conflicts"]:
        raise HTTPException(
            status_code=409,
            detail="目标个人实例不是空实例：" + ", ".join(report["conflicts"]),
        )

    preferences_before = copy.deepcopy(dict(user.preferences or {}))
    amy_row = await db.get(PersonalCompanion, (int(tenant_id), DEFAULT_COMPANION_ID))
    amy_before = (
        {
            "name": amy_row.name,
            "tagline": amy_row.tagline,
            "color": amy_row.color,
            "archived_at": amy_row.archived_at,
        }
        if amy_row is not None
        else None
    )
    started_at = datetime.now(timezone.utc)
    try:
        if validated["ledger"]:
            await service.append_payloads(int(tenant_id), validated["ledger"])
        memory_result = await MemoryProjection(db).import_data(
            int(tenant_id),
            validated["memory"],
            actor="instance-import",
            dry_run=False,
        )
        if int(memory_result.get("rejected") or 0) > 0:
            raise HTTPException(
                status_code=422,
                detail=f"记忆导入被拒绝 {memory_result.get('rejected')} 条",
            )
        charter_versions = validated["charter_versions"]
        if charter_versions:
            charter_service = PersonalCharterService(db)
            revision = 0
            for item in charter_versions:
                created = await charter_service.create_version(
                    user,
                    int(tenant_id),
                    content=item["content"],
                    note=item["note"] or "从实例包导入",
                    base_revision=revision,
                )
                revision = int(created["revision"])
        if validated["companions"]:
            await ensure_companions(db, int(tenant_id))
        for item in validated["companions"]:
            if item["id"] == DEFAULT_COMPANION_ID:
                row = await db.get(
                    PersonalCompanion, (int(tenant_id), DEFAULT_COMPANION_ID)
                )
                if row is not None:
                    row.name = item["name"]
                    row.tagline = item["tagline"]
                    row.color = item["color"]
                    await db.commit()
            else:
                await create_companion(
                    db,
                    int(tenant_id),
                    name=item["name"],
                    companion_id=item["id"],
                    tagline=item["tagline"],
                    color=item["color"],
                )
                if item["archived"]:
                    await update_companion(
                        db, int(tenant_id), item["id"], archived=True
                    )
        target = await db.get(User, int(user.id))
        if target is not None:
            merged_prefs = copy.deepcopy(preferences_before)
            merged_prefs.update(validated["preferences"])
            merged_prefs["personal"] = {
                "actor": validated["settings"]["actor"],
                "timezone": validated["settings"]["timezone"],
            }
            target.preferences = merged_prefs
            await db.commit()
        db.add(
            PluginAudit(
                tenant_id=int(tenant_id),
                user_id=user.id,
                profile="personal-instance",
                action="instance_import",
                target=f"tenant:{tenant_id}",
                status="ok",
                detail={"counts": report["counts"]},
            )
        )
        await db.commit()
        return {
            **result,
            "imported": {
                "ledger": report["counts"]["ledger"],
                "memory": int(memory_result.get("imported") or 0),
                "charter_versions": len(charter_versions),
                "companions": len(validated["companions"]),
            },
        }
    except Exception as exc:  # noqa: BLE001 任何失败都回滚半成品
        await _cleanup_partial_import(
            db,
            int(user.id),
            int(tenant_id),
            preferences_before,
            amy_before,
            started_at,
        )
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(
            status_code=500, detail="实例导入失败，已清理本次写入"
        ) from exc

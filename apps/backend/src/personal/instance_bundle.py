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
from .typed import normalize_space, normalize_type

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


def _memory_fingerprint(raw: dict[str, Any]) -> tuple[str, str, str]:
    return (
        normalize_type(raw.get("memory_type")),
        normalize_space(raw.get("space") or "user_core"),
        str(raw.get("text") or "").strip(),
    )


async def _existing_memory_fingerprints(
    db: AsyncSession, tenant_id: int
) -> set[tuple[str, str, str]]:
    rows = (
        await db.execute(
            select(
                PersonalMemoryItem.memory_type,
                PersonalMemoryItem.space,
                PersonalMemoryItem.text,
            ).where(PersonalMemoryItem.tenant_id == int(tenant_id))
        )
    ).all()
    return {
        (
            str(row[0] or ""),
            str(row[1] or ""),
            str(row[2] or "").strip(),
        )
        for row in rows
    }


def _filtered_memory_data(
    memory: dict[str, Any], existing: set[tuple[str, str, str]]
) -> tuple[dict[str, Any], int]:
    kept: list[Any] = []
    seen: set[tuple[str, str, str]] = set()
    skipped = 0
    for raw in memory.get("items") or []:
        if not isinstance(raw, dict):
            continue
        fp = _memory_fingerprint(raw)
        if fp in existing or fp in seen:
            skipped += 1
            continue
        seen.add(fp)
        kept.append(raw)
    return {**memory, "items": kept}, skipped


async def _merge_plan(
    db: AsyncSession,
    user: User,
    tenant_id: int,
    validated: dict[str, Any],
) -> dict[str, Any]:
    tid = int(tenant_id)
    incoming_ledger = validated["ledger"]
    ledger_count = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalLedger)
            .where(PersonalLedger.tenant_id == tid)
        )
        or 0
    )
    if not incoming_ledger:
        ledger_plan = {"action": "skip", "rows": 0, "reason": "no_incoming_ledger"}
    elif ledger_count:
        ledger_plan = {
            "action": "skip",
            "rows": len(incoming_ledger),
            "reason": "non_empty_ledger",
        }
    else:
        ledger_plan = {"action": "import", "rows": len(incoming_ledger), "reason": ""}

    existing_memory = await _existing_memory_fingerprints(db, tid)
    kept_memory, duplicates = _filtered_memory_data(validated["memory"], existing_memory)
    candidates = len(kept_memory.get("items") or [])
    memory_plan = {
        "action": "import" if candidates > 0 else "skip",
        "candidates": candidates,
        "duplicates": duplicates,
        "existing": len(existing_memory),
    }

    charter_count = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalCharterVersion)
            .where(PersonalCharterVersion.tenant_id == tid)
        )
        or 0
    )
    incoming_versions = validated["charter_versions"]
    if not incoming_versions:
        charter_plan = {"action": "skip", "versions": 0, "reason": "no_incoming_charter"}
    elif charter_count:
        charter_plan = {
            "action": "skip",
            "versions": len(incoming_versions),
            "reason": "charter_exists",
        }
    else:
        charter_plan = {
            "action": "import",
            "versions": len(incoming_versions),
            "reason": "",
        }

    existing_companions = set(
        (
            await db.execute(
                select(PersonalCompanion.companion_id).where(
                    PersonalCompanion.tenant_id == tid
                )
            )
        ).scalars().all()
    )
    add_ids: list[str] = []
    skip_ids: list[str] = []
    for item in validated["companions"]:
        cid = item["id"]
        if cid == DEFAULT_COMPANION_ID or cid in existing_companions:
            skip_ids.append(cid)
        else:
            add_ids.append(cid)
    companions_plan = {
        "action": "import" if add_ids else "skip",
        "add": add_ids,
        "skip": skip_ids,
    }

    target_preferences = _public_preferences(user.preferences or {})
    if not isinstance(target_preferences, dict):
        target_preferences = {}
    incoming_preferences = {
        key: value
        for key, value in validated["preferences"].items()
        if key != "personal"
    }
    fill_keys = [
        key for key in incoming_preferences if key not in target_preferences
    ]
    skip_keys = [key for key in incoming_preferences if key in target_preferences]
    preferences_plan = {
        "action": "fill_missing" if fill_keys else "skip",
        "fill": fill_keys,
        "skip": skip_keys,
    }
    return {
        "ledger": ledger_plan,
        "memory": memory_plan,
        "charter": charter_plan,
        "companions": companions_plan,
        "preferences": preferences_plan,
        "settings": {"action": "skip", "reason": "preserve_local_settings"},
    }


async def _cleanup_partial_merge(
    db: AsyncSession,
    user_id: int,
    tenant_id: int,
    preferences_before: dict[str, Any],
    amy_before: dict[str, Any] | None,
    started_at: datetime,
    ledger_max_seq: int,
    memory_ids_before: set[Any],
    charter_count_before: int,
    companion_ids_before: set[str],
) -> None:
    await db.rollback()
    tid = int(tenant_id)
    if ledger_max_seq > 0:
        await db.execute(
            delete(PersonalLedger).where(
                PersonalLedger.tenant_id == tid,
                PersonalLedger.seq > ledger_max_seq,
            )
        )
    else:
        await db.execute(delete(PersonalLedger).where(PersonalLedger.tenant_id == tid))
    current_memory_ids = set(
        (
            await db.execute(
                select(PersonalMemoryItem.id).where(
                    PersonalMemoryItem.tenant_id == tid
                )
            )
        ).scalars().all()
    )
    new_memory_ids = list(current_memory_ids - memory_ids_before)
    if new_memory_ids:
        await db.execute(
            delete(PersonalMemoryItem).where(PersonalMemoryItem.id.in_(new_memory_ids))
        )
    if charter_count_before == 0:
        await db.execute(
            delete(PersonalCharterVersion).where(
                PersonalCharterVersion.tenant_id == tid
            )
        )
    current_companion_ids = set(
        (
            await db.execute(
                select(PersonalCompanion.companion_id).where(
                    PersonalCompanion.tenant_id == tid
                )
            )
        ).scalars().all()
    )
    new_companion_ids = list(current_companion_ids - companion_ids_before)
    if amy_before is None:
        await db.execute(
            delete(PersonalCompanion).where(PersonalCompanion.tenant_id == tid)
        )
    else:
        if new_companion_ids:
            await db.execute(
                delete(PersonalCompanion).where(
                    PersonalCompanion.tenant_id == tid,
                    PersonalCompanion.companion_id.in_(new_companion_ids),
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
    mode: str = "restore",
) -> dict[str, Any]:
    db = service.relation_db
    clean_mode = (mode or "restore").strip()
    if clean_mode not in ("restore", "merge"):
        raise HTTPException(status_code=422, detail="导入模式只允许 restore / merge")
    report = await _validate_bundle(db, tenant_id, data)
    validated = report.pop("_validated")
    if clean_mode == "merge":
        plan = (
            await _merge_plan(db, user, tenant_id, validated)
            if validated is not None
            else None
        )
        report["applicable"] = bool(report["valid"])
        report["merge_plan"] = plan
    else:
        plan = None
    result = {"dry_run": bool(dry_run), "mode": clean_mode, **report}
    if dry_run:
        return result
    if not confirm:
        raise HTTPException(status_code=422, detail="导入实例需要 confirm=true")
    if not report["valid"]:
        detail = "；".join(report["errors"][:5]) or "实例包无效"
        raise HTTPException(status_code=422, detail=detail)
    if clean_mode == "restore" and report["conflicts"]:
        raise HTTPException(
            status_code=409,
            detail="目标个人实例不是空实例：" + ", ".join(report["conflicts"]),
        )
    if clean_mode == "merge":
        return await _apply_merge_bundle(
            service, user, tenant_id, validated, plan or {}, report, result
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


async def _apply_merge_bundle(
    service: PersonalService,
    user: User,
    tenant_id: int,
    validated: dict[str, Any],
    plan: dict[str, Any],
    report: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    db = service.relation_db
    tid = int(tenant_id)
    preferences_before = copy.deepcopy(dict(user.preferences or {}))
    amy_row = await db.get(PersonalCompanion, (tid, DEFAULT_COMPANION_ID))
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
    ledger_max_seq = int(
        await db.scalar(
            select(func.max(PersonalLedger.seq)).where(PersonalLedger.tenant_id == tid)
        )
        or 0
    )
    memory_ids_before = set(
        (
            await db.execute(
                select(PersonalMemoryItem.id).where(
                    PersonalMemoryItem.tenant_id == tid
                )
            )
        ).scalars().all()
    )
    charter_count_before = int(
        await db.scalar(
            select(func.count())
            .select_from(PersonalCharterVersion)
            .where(PersonalCharterVersion.tenant_id == tid)
        )
        or 0
    )
    companion_ids_before = set(
        (
            await db.execute(
                select(PersonalCompanion.companion_id).where(
                    PersonalCompanion.tenant_id == tid
                )
            )
        ).scalars().all()
    )
    started_at = datetime.now(timezone.utc)
    imported = {
        "ledger": 0,
        "memory": 0,
        "charter_versions": 0,
        "companions": 0,
        "preferences": 0,
    }
    try:
        if plan.get("ledger", {}).get("action") == "import":
            ledger_result = await service.append_payloads(tid, validated["ledger"])
            imported["ledger"] = int(ledger_result.get("imported") or 0)
        existing_memory = await _existing_memory_fingerprints(db, tid)
        memory_data, _skipped = _filtered_memory_data(
            validated["memory"], existing_memory
        )
        if memory_data.get("items"):
            memory_result = await MemoryProjection(db).import_data(
                tid,
                memory_data,
                actor="instance-merge",
                dry_run=False,
            )
            if int(memory_result.get("rejected") or 0) > 0:
                raise HTTPException(
                    status_code=422,
                    detail=f"记忆合并被拒绝 {memory_result.get('rejected')} 条",
                )
            imported["memory"] = int(memory_result.get("imported") or 0)
        if plan.get("charter", {}).get("action") == "import":
            charter_service = PersonalCharterService(db)
            revision = 0
            for item in validated["charter_versions"]:
                created = await charter_service.create_version(
                    user,
                    tid,
                    content=item["content"],
                    note=item["note"] or "从实例包合并",
                    base_revision=revision,
                )
                revision = int(created["revision"])
                imported["charter_versions"] += 1
        await ensure_companions(db, tid)
        skip_companions = set(plan.get("companions", {}).get("skip") or [])
        for item in validated["companions"]:
            if item["id"] in skip_companions:
                continue
            await create_companion(
                db,
                tid,
                name=item["name"],
                companion_id=item["id"],
                tagline=item["tagline"],
                color=item["color"],
            )
            if item["archived"]:
                await update_companion(db, tid, item["id"], archived=True)
            imported["companions"] += 1
        fill_keys = list(plan.get("preferences", {}).get("fill") or [])
        if fill_keys:
            target = await db.get(User, int(user.id))
            if target is not None:
                merged_prefs = copy.deepcopy(preferences_before)
                incoming_prefs = validated["preferences"]
                for key in fill_keys:
                    merged_prefs[key] = copy.deepcopy(incoming_prefs.get(key))
                target.preferences = merged_prefs
                imported["preferences"] = len(fill_keys)
                await db.commit()
        db.add(
            PluginAudit(
                tenant_id=tid,
                user_id=user.id,
                profile="personal-instance",
                action="instance_merge",
                target=f"tenant:{tid}",
                status="ok",
                detail={
                    "counts": report["counts"],
                    "merge_plan": plan,
                    "imported": imported,
                },
            )
        )
        await db.commit()
        return {
            **result,
            "merge_plan": plan,
            "imported": imported,
        }
    except Exception as exc:  # noqa: BLE001
        await _cleanup_partial_merge(
            db,
            int(user.id),
            tid,
            preferences_before,
            amy_before,
            started_at,
            ledger_max_seq,
            memory_ids_before,
            charter_count_before,
            companion_ids_before,
        )
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(
            status_code=500, detail="实例合并失败，已清理本次写入"
        ) from exc

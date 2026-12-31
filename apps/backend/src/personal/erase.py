"""Manual physical erasure for a forgotten memory item.

Auto-forget stays logical (tombstone); physical scrubbing is always an explicit,
deterministic user action. It never calls an LLM, creates a pre-erase encrypted
backup first, scrubs live copies, appends a text-free erasure marker, and
re-seals the affected personal ledger hash chain.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models import (
    BuildEvent,
    BuildInput,
    BuildSession,
    PaTask,
    PaTaskInput,
    PaTaskEvent,
    PersonalLedger,
    PersonalMemoryFeedback,
    PersonalMemoryItem,
    PersonalMemoryJob,
    PluginAudit,
    Tenant,
    User,
)

from .canonical import GMT8, ZERO, iso, line_hash
from . import decisions as decision_mod
from .typed import (
    content_hash as compute_content_hash,
    item_id_for,
    normalized_text_hash,
)

PLACEHOLDER = "[已擦除]"
LEDGER_ERASED_TEXT = "[memory:erased]"


def _sensitive_strings(item: PersonalMemoryItem) -> list[str]:
    values: list[str] = [item.text, item.title, item.summary]
    for entry in item.evidence or []:
        if isinstance(entry, dict):
            for key in ("quote", "excerpt", "text"):
                if isinstance(entry.get(key), str):
                    values.append(entry[key])
    out: set[str] = set()
    for value in values:
        _add_sensitive_text(value, out)
    return sorted(out, key=len, reverse=True)


def _add_sensitive_text(value: Any, bucket: set[str]) -> None:
    clean = str(value or "").strip()
    if len(clean) < 2 or clean in ("[已忘记]", "[已擦除]", "[redacted]"):
        return
    bucket.add(clean)
    # Also cover truncated projections such as memory_snapshot.excerpt (160 chars).
    for limit in (160, 120, 80, 640):
        if 24 <= limit < len(clean):
            bucket.add(clean[:limit])


def _scrub_text(text: Any, sensitive: list[str]) -> Any:
    if not isinstance(text, str):
        return text
    out = text
    for needle in sensitive:
        if needle and needle in out:
            out = out.replace(needle, PLACEHOLDER)
    return out


def _scrub_json(value: Any, sensitive: list[str]) -> Any:
    if isinstance(value, str):
        return _scrub_text(value, sensitive)
    if isinstance(value, list):
        return [_scrub_json(item, sensitive) for item in value]
    if isinstance(value, dict):
        return {key: _scrub_json(val, sensitive) for key, val in value.items()}
    return value


def _filter_personal_refs(
    refs: list[Any], item_id: str, evidence_ids: set[str], sensitive: list[str]
) -> list[Any]:
    kept: list[Any] = []
    for ref in refs:
        if isinstance(ref, dict):
            ref_type = ref.get("type")
            ref_id = ""
            if ref_type == "personal_quote":
                ref_id = str(ref.get("event_id") or "")
            elif ref_type == "memory_item":
                ref_id = str(ref.get("memory_id") or "")
            label = str(ref.get("label") or "")
            if (ref_id and (ref_id == item_id or ref_id in evidence_ids)) or (
                ref_type in ("personal_quote", "memory_item")
                and any(needle in label for needle in sensitive)
            ):
                continue
        kept.append(_scrub_json(ref, sensitive))
    return kept


def _scrub_refs_recursive(
    value: Any, item_id: str, evidence_ids: set[str], sensitive: list[str]
) -> Any:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, val in value.items():
            if key == "context_refs" and isinstance(val, list):
                out[key] = _filter_personal_refs(val, item_id, evidence_ids, sensitive)
            else:
                out[key] = _scrub_refs_recursive(val, item_id, evidence_ids, sensitive)
        return out
    if isinstance(value, list):
        return [_scrub_refs_recursive(item, item_id, evidence_ids, sensitive) for item in value]
    return value


def _contains_sensitive(value: Any, sensitive: list[str]) -> bool:
    try:
        blob = json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    except (TypeError, ValueError):
        blob = str(value)
    return any(needle and needle in blob for needle in sensitive)


def _scrub_task(task: PaTask, item_id: str, evidence_ids: set[str], sensitive: list[str]) -> bool:
    before = json.dumps(
        {"meta": task.meta, "refs": task.context_refs, "text": task.context_text},
        ensure_ascii=False,
        default=str,
    )
    meta = dict(task.meta or {})
    snapshot = meta.get("memory_snapshot")
    if isinstance(snapshot, list):
        kept: list[Any] = []
        for entry in snapshot:
            if isinstance(entry, dict):
                event_id = str(entry.get("event_id") or "")
                memory_id = str(entry.get("memory_id") or "")
                excerpt = str(entry.get("excerpt") or "")
                if (
                    event_id == item_id
                    or memory_id == item_id
                    or event_id in evidence_ids
                    or memory_id in evidence_ids
                    or any(needle in excerpt for needle in sensitive)
                ):
                    continue
            kept.append(_scrub_json(entry, sensitive))
        if kept:
            meta["memory_snapshot"] = kept
        else:
            meta.pop("memory_snapshot", None)
    task.meta = _scrub_json(meta, sensitive)

    refs = task.context_refs if isinstance(task.context_refs, list) else []
    task.context_refs = _filter_personal_refs(refs, item_id, evidence_ids, sensitive)
    if task.context_text:
        scrubbed_text = _scrub_text(task.context_text, sensitive)
        if scrubbed_text.strip() in ("", PLACEHOLDER):
            scrubbed_text = ""
        task.context_text = scrubbed_text
    after = json.dumps(
        {"meta": task.meta, "refs": task.context_refs, "text": task.context_text},
        ensure_ascii=False,
        default=str,
    )
    return before != after


def _scrub_job_summary(summary: Any, item_id: str, sensitive: list[str]) -> Any:
    if not isinstance(summary, dict):
        return _scrub_json(summary, sensitive)
    out = _scrub_json(summary, sensitive)
    ingest = out.get("ingest")
    if isinstance(ingest, dict) and isinstance(ingest.get("items"), list):
        ingest["items"] = [
            item
            for item in ingest["items"]
            if not (isinstance(item, dict) and str(item.get("id") or "") == item_id)
        ]
    if isinstance(out.get("changes"), list):
        out["changes"] = [
            change
            for change in out["changes"]
            if not (isinstance(change, dict) and str(change.get("item_id") or "") == item_id)
        ]
    return out


def _sync_payload(row: PersonalLedger) -> dict[str, Any]:
    payload = dict(row.payload or {})
    payload["text"] = row.text
    payload["provenance"] = row.provenance
    payload["kind"] = row.kind
    return payload


async def erase_memory_item(
    db: AsyncSession,
    *,
    user: User,
    tenant_id: int,
    item_id: str,
    confirm: bool = False,
    reason: str = "",
    allow_non_retracted: bool = False,
    skip_backup: bool = False,
    extra_provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if confirm is not True:
        raise HTTPException(status_code=422, detail="彻底擦除需要 confirm=true")
    item = await db.scalar(
        select(PersonalMemoryItem).where(
            PersonalMemoryItem.id == str(item_id),
            PersonalMemoryItem.tenant_id == int(tenant_id),
        )
    )
    if item is None:
        raise HTTPException(status_code=404, detail="记忆不存在或已彻底擦除")
    if item.status != "retracted" and not allow_non_retracted:
        raise HTTPException(
            status_code=409, detail="只有已忘记的记忆才能彻底擦除；请先忘记该记忆"
        )
    target_id = str(item.id)
    actor_name = user.name or f"user:{user.id}"
    actor_id = int(user.id)
    content_hash = str(item.content_hash or "")
    item_memory_type = str(item.memory_type or "preference")
    sensitive = _sensitive_strings(item)
    evidence_ids = {
        str(entry.get("source_id"))
        for entry in (item.evidence or [])
        if isinstance(entry, dict) and entry.get("source_id")
    }
    evidence_ids.add(target_id)

    # 1) Mandatory pre-erase encrypted backup (local crypto only, no LLM).
    #    E2EE 迁移不生成服务端可解密的明文备份：客户端已持有密文保险库副本。
    backup: dict[str, Any] = {}
    if not skip_backup:
        from src.offline.backup import BackupService  # noqa: PLC0415

        backup = await BackupService(db).create(user, int(tenant_id))

    # 2) Lock tenant chain and rewrite rows in one transaction.
    await db.execute(
        select(Tenant.id).where(Tenant.id == int(tenant_id)).with_for_update()
    )
    rows = list(
        (
            await db.execute(
                select(PersonalLedger)
                .where(PersonalLedger.tenant_id == int(tenant_id))
                .order_by(PersonalLedger.seq.asc())
                .with_for_update()
            )
        ).scalars().all()
    )
    changed_indices: list[int] = []

    # Collect pre-forget hashes + old text/evidence from historical snapshots
    # and legacy sources, because the projection row is already redacted by forget().
    historic_hashes: list[str] = []
    historic_texts: set[str] = set()
    sensitive_set: set[str] = set(sensitive)
    legacy_note_ids: set[str] = set()
    payload_by_id = {str(r.id): dict(r.payload or {}) for r in rows}
    ledger_payloads = [dict(r.payload or {}) for r in rows]

    def _remember_source_legacy_id(source_id: str, text: str, mtype: str, salt_prefix: str) -> None:
        digest = compute_content_hash(text=text, memory_type=mtype, space="user_core")
        lid = item_id_for(
            tenant_id=int(tenant_id), content_hash_value=digest,
            salt=salt_prefix + source_id,
        )
        if lid == target_id:
            historic_hashes.append(digest)
            clean = str(text or "").strip()
            _add_sensitive_text(clean, sensitive_set)
            if clean:
                historic_texts.add(clean)

    for row in rows:
        prov = row.provenance or {}
        if row.kind == "note" and prov.get("amy_confirmed") is True and not prov.get("erased"):
            digest = compute_content_hash(text=str(row.text or ""), memory_type="preference", space="user_core")
            lid = item_id_for(
                tenant_id=int(tenant_id), content_hash_value=digest,
                salt="legacy-" + str(row.id),
            )
            if lid == target_id:
                legacy_note_ids.add(str(row.id))
                evidence_ids.add(str(row.id))
                _remember_source_legacy_id(
                    str(row.id), str(row.text or ""), "preference", "legacy-"
                )
        elif row.kind == "pref":
            source_id = str(prov.get("pref_of") or "")
            source_payload = payload_by_id.get(source_id)
            if source_payload:
                _remember_source_legacy_id(
                    source_id, str(source_payload.get("text") or ""),
                    "preference", "legacy-",
                )
                digest = compute_content_hash(
                    text=str(source_payload.get("text") or ""),
                    memory_type="preference", space="user_core",
                )
                if item_id_for(
                    tenant_id=int(tenant_id), content_hash_value=digest,
                    salt="legacy-" + source_id,
                ) == target_id:
                    evidence_ids.add(source_id)
                    if source_payload.get("kind") == "note":
                        legacy_note_ids.add(source_id)

    closed: dict[str, str] = {}
    for payload in ledger_payloads:
        prov = payload.get("provenance") or {}
        if payload.get("kind") == "retract" and prov.get("retract_of"):
            closed[str(prov["retract_of"])] = "retracted"
        if payload.get("kind") == "expiry" and prov.get("expiry_of"):
            closed.setdefault(str(prov["expiry_of"]), "expired")
    try:
        for lead in decision_mod.extract(ledger_payloads, closed):
            if lead.get("status") != "active":
                continue
            source_id = str(lead.get("event_id") or "")
            source = payload_by_id.get(source_id)
            if source is None:
                continue
            digest = compute_content_hash(
                text=str(lead.get("excerpt") or ""),
                memory_type="decision", space="user_core",
            )
            lid = item_id_for(
                tenant_id=int(tenant_id), content_hash_value=digest,
                salt="legacy-decision-" + source_id,
            )
            if lid == target_id:
                historic_hashes.append(digest)
                evidence_ids.add(source_id)
                for val in (lead.get("excerpt"), source.get("text")):
                    clean = str(val or "").strip()
                    _add_sensitive_text(clean, sensitive_set)
                    if clean:
                        historic_texts.add(clean)
                if source.get("kind") == "note":
                    legacy_note_ids.add(source_id)
    except Exception:  # noqa: BLE001 legacy decision parsing must not block erasure
        pass

    for row in rows:
        prov = (row.payload or {}).get("provenance") or row.provenance or {}
        if row.kind == "memory" and isinstance(prov, dict):
            snapshot = prov.get("snapshot")
            if isinstance(snapshot, dict) and (
                str(prov.get("memory_id") or "") == target_id
                or str(snapshot.get("id") or "") == target_id
            ):
                snap_hash = str(snapshot.get("content_hash") or "")
                if snap_hash and str(snapshot.get("text") or "") != "[已忘记]":
                    historic_hashes.append(snap_hash)
                for key in ("text", "title", "summary"):
                    val = str(snapshot.get(key) or "").strip()
                    _add_sensitive_text(val, sensitive_set)
                    if key == "text" and val and val not in ("[已忘记]", "[已擦除]"):
                        historic_texts.add(val)
                for entry in snapshot.get("evidence") or []:
                    if not isinstance(entry, dict):
                        continue
                    src = str(entry.get("source_id") or "").strip()
                    if src:
                        evidence_ids.add(src)
                    for key in ("quote", "excerpt", "text"):
                        val = str(entry.get(key) or "").strip()
                        _add_sensitive_text(val, sensitive_set)
        elif row.kind == "note" and (
            str(row.id) in evidence_ids
            or any(needle in (row.text or "") for needle in sensitive)
        ):
            val = str(row.text or "").strip()
            _add_sensitive_text(val, sensitive_set)
            if val:
                historic_texts.add(val)
            historic_hashes.append(
                compute_content_hash(
                    text=str(row.text or ""),
                    memory_type=item_memory_type,
                    space="user_core",
                )
            )
    sensitive = sorted(sensitive_set, key=len, reverse=True)
    primary_hash = historic_hashes[-1] if historic_hashes else content_hash

    erased_traces = 0
    for index, row in enumerate(rows):
        payload = dict(row.payload or {})
        prov = payload.get("provenance") or row.provenance or {}
        if row.kind == "memory":
            snapshot = prov.get("snapshot") if isinstance(prov, dict) else None
            is_target = (
                str(prov.get("memory_id") or "") == target_id
                or (
                    isinstance(snapshot, dict)
                    and str(snapshot.get("id") or "") == target_id
                )
            )
            if is_target:
                new_prov = {
                    "memory_op": "erased",
                    "memory_id": target_id,
                    "erased_at": iso(datetime.now(GMT8)),
                    "erased": True,
                }
                row.text = LEDGER_ERASED_TEXT
                row.provenance = new_prov
                payload["text"] = row.text
                payload["provenance"] = new_prov
                row.payload = payload
                changed_indices.append(index)
                erased_traces += 1
                continue
        if row.kind == "note":
            is_source = str(row.id) in legacy_note_ids or str(row.id) in evidence_ids
            if is_source:
                new_prov = _scrub_json(dict(row.provenance or {}), sensitive)
                if isinstance(new_prov, dict):
                    new_prov["amy_confirmed"] = False
                    new_prov["erased"] = True
                row.text = PLACEHOLDER
                row.provenance = new_prov
                payload["text"] = PLACEHOLDER
                payload["provenance"] = new_prov
                row.payload = payload
                changed_indices.append(index)
                continue
        if row.kind not in ("ask", "answer", "reply") and _contains_sensitive(payload, sensitive):
            # Defensive: no other non-chat ledger row may retain the erased text.
            scrubbed = _scrub_json(payload, sensitive)
            if isinstance(scrubbed, dict):
                row.payload = scrubbed
                if "text" in scrubbed:
                    row.text = str(scrubbed.get("text") or PLACEHOLDER)
                if isinstance(scrubbed.get("provenance"), dict):
                    row.provenance = scrubbed["provenance"]
                changed_indices.append(index)

    # Append a text-free erasure marker (no snapshot) so rebuild/restore know it was erased.
    seq = (int(rows[-1].seq) + 1) if rows else 1
    now = datetime.now(GMT8)
    stamp = iso(now)
    existing_ids = {str(r.id) for r in rows}
    marker_id = f"ev-{seq:06d}"
    if marker_id in existing_ids:
        marker_id = f"er-{uuid4().hex[:12]}"
    marker_prov = {
        "memory_op": "erase",
        "memory_id": target_id,
        "content_hash": primary_hash,
        "content_hashes": sorted(set(historic_hashes or ([content_hash] if content_hash else []))),
        "text_hashes": sorted({normalized_text_hash(text) for text in historic_texts if text}),
        "erased_at": stamp,
        "backup_name": backup.get("name"),
        "backup_key_version": backup.get("key_version"),
        "backup_sha256": backup.get("ciphertext_sha256"),
        "reason_hash": hashlib.sha256((reason or "").encode("utf-8")).hexdigest()[:16]
        if reason
        else "",
        "erased_traces": erased_traces,
        **({"e2ee_migration": extra_provenance} if extra_provenance else {}),
    }
    marker_text = f"[memory:erase] {target_id}"
    marker_row_dict = {
        "v": 1,
        "seq": seq,
        "id": marker_id,
        "occurred_at": stamp,
        "recorded_at": stamp,
        "actor": actor_name,
        "source": "memory_core",
        "kind": "memory",
        "text": marker_text,
        "valid_from": stamp,
        "valid_until": None,
        "provenance": marker_prov,
        "prev": rows[-1].hash if rows else ZERO,
        "hash": "",
    }
    marker = PersonalLedger(
        tenant_id=int(tenant_id),
        seq=seq,
        id=marker_id,
        prev=marker_row_dict["prev"],
        hash="",
        occurred_at=now,
        recorded_at=now,
        actor=marker_row_dict["actor"],
        source="memory_core",
        kind="memory",
        text=marker_text,
        valid_from=now,
        valid_until=None,
        provenance=marker_prov,
        payload=marker_row_dict,
    )
    db.add(marker)
    rows.append(marker)
    marker_index = len(rows) - 1
    changed_indices.append(marker_index)

    # 3) Scrub derived copies in live DB.
    await db.execute(
        delete(PersonalMemoryFeedback).where(
            PersonalMemoryFeedback.tenant_id == int(tenant_id),
            PersonalMemoryFeedback.item_id == target_id,
        )
    )
    job_rows = list(
        (
            await db.execute(
                select(PersonalMemoryJob).where(PersonalMemoryJob.tenant_id == int(tenant_id))
            )
        ).scalars().all()
    )
    scrubbed_jobs = 0
    scrubbed_inputs = 0
    for job in job_rows:
        summary = job.result_summary or {}
        if _contains_sensitive(summary, sensitive) or target_id in json.dumps(summary, ensure_ascii=False):
            new_summary = _scrub_job_summary(summary, target_id, sensitive)
            if json.dumps(new_summary, ensure_ascii=False, sort_keys=True) != json.dumps(
                summary, ensure_ascii=False, sort_keys=True
            ):
                job.result_summary = new_summary
                scrubbed_jobs += 1

    task_rows = list(
        (
            await db.execute(
                select(PaTask).where(PaTask.user_id == actor_id)
            )
        ).scalars().all()
    )
    scrubbed_tasks = 0
    for task in task_rows:
        if _scrub_task(task, target_id, evidence_ids, sensitive):
            scrubbed_tasks += 1
    task_ids: list[Any] = []
    if task_rows:
        task_ids = [task.id for task in task_rows]
        events = list(
            (
                await db.execute(
                    select(PaTaskEvent).where(PaTaskEvent.task_id.in_(task_ids))
                )
            ).scalars().all()
        )
        for event in events:
            payload = event.payload or {}
            if (
                _contains_sensitive(payload, sensitive)
                or target_id in json.dumps(payload, ensure_ascii=False)
                or any(eid in json.dumps(payload, ensure_ascii=False) for eid in evidence_ids)
            ):
                cleaned = _scrub_json(
                    _scrub_refs_recursive(payload, target_id, evidence_ids, sensitive),
                    sensitive,
                )
                event.payload = cleaned
        # PaTaskInput keeps a copy of resolved context_refs.
        task_inputs = list(
            (
                await db.execute(
                    select(PaTaskInput).where(PaTaskInput.task_id.in_(task_ids))
                )
            ).scalars().all()
        )
        for task_input in task_inputs:
            changed_input = False
            refs = task_input.context_refs if isinstance(task_input.context_refs, list) else []
            new_refs = _filter_personal_refs(refs, target_id, evidence_ids, sensitive)
            if new_refs != refs:
                task_input.context_refs = new_refs
                changed_input = True
            meta = task_input.meta or {}
            if _contains_sensitive(meta, sensitive) or target_id in json.dumps(meta, ensure_ascii=False):
                task_input.meta = _scrub_json(
                    _scrub_refs_recursive(meta, target_id, evidence_ids, sensitive),
                    sensitive,
                )
                changed_input = True
            if task_input.text and _contains_sensitive(task_input.text, sensitive):
                task_input.text = _scrub_text(task_input.text, sensitive)
                changed_input = True
            if changed_input:
                scrubbed_inputs += 1

    # Build inputs/events keep resolved context_text/context_refs for queued prompts.
    scrubbed_build_events = 0
    session_ids = list(
        (
            await db.execute(
                select(BuildSession.id).where(BuildSession.user_id == actor_id)
            )
        ).scalars().all()
    )
    if session_ids:
        build_inputs = list(
            (
                await db.execute(
                    select(BuildInput).where(BuildInput.session_id.in_(session_ids))
                )
            ).scalars().all()
        )
        for build_input in build_inputs:
            changed_build = False
            meta = dict(build_input.meta or {})
            context_text = meta.get("context_text")
            if isinstance(context_text, str) and context_text:
                if _contains_sensitive(context_text, sensitive):
                    cleaned_text = _scrub_text(context_text, sensitive)
                    if cleaned_text.strip() in ("", PLACEHOLDER):
                        cleaned_text = ""
                    if cleaned_text:
                        meta["context_text"] = cleaned_text
                    else:
                        meta.pop("context_text", None)
                    changed_build = True
            if "context_refs" in meta:
                refs = meta.get("context_refs") if isinstance(meta.get("context_refs"), list) else []
                new_refs = _filter_personal_refs(refs, target_id, evidence_ids, sensitive)
                if new_refs != refs:
                    meta["context_refs"] = new_refs
                    changed_build = True
            if _contains_sensitive(meta, sensitive) or target_id in json.dumps(meta, ensure_ascii=False):
                meta = _scrub_refs_recursive(meta, target_id, evidence_ids, sensitive)
                meta = _scrub_json(meta, sensitive)
                changed_build = True
            if changed_build:
                build_input.meta = meta
                scrubbed_inputs += 1
            if build_input.text and _contains_sensitive(build_input.text, sensitive):
                build_input.text = _scrub_text(build_input.text, sensitive)
                scrubbed_inputs += 1

        build_events = list(
            (
                await db.execute(
                    select(BuildEvent).where(
                        BuildEvent.session_id.in_(session_ids),
                        BuildEvent.type.in_(
                            ("ametrine/prompt", "user/message", "ametrine/command", "assistant/message")
                        ),
                    )
                )
            ).scalars().all()
        )
        for build_event in build_events:
            payload = build_event.payload or {}
            if (
                _contains_sensitive(payload, sensitive)
                or target_id in json.dumps(payload, ensure_ascii=False)
                or any(eid in json.dumps(payload, ensure_ascii=False) for eid in evidence_ids)
            ):
                build_event.payload = _scrub_json(
                    _scrub_refs_recursive(payload, target_id, evidence_ids, sensitive),
                    sensitive,
                )
                scrubbed_build_events += 1

    audit_rows = list(
        (
            await db.execute(
                select(PluginAudit).where(PluginAudit.tenant_id == int(tenant_id))
            )
        ).scalars().all()
    )
    scrubbed_audits = 0
    for audit in audit_rows:
        detail = audit.detail or {}
        if _contains_sensitive(detail, sensitive):
            audit.detail = _scrub_json(detail, sensitive)
            scrubbed_audits += 1

    # Remove projection row (FK cascades remaining feedback if any).
    await db.execute(
        delete(PersonalMemoryItem).where(
            PersonalMemoryItem.id == target_id,
            PersonalMemoryItem.tenant_id == int(tenant_id),
        )
    )

    # 4) Re-seal the hash chain from the earliest modified row onward.
    first_changed = min(changed_indices)
    prev_hash = rows[first_changed - 1].hash if first_changed > 0 else ZERO
    for index in range(first_changed, len(rows)):
        row = rows[index]
        payload = _sync_payload(row)
        payload["seq"] = int(row.seq)
        payload["prev"] = prev_hash
        payload.pop("hash", None)
        new_hash = line_hash(payload)
        payload["hash"] = new_hash
        row.prev = prev_hash
        row.hash = new_hash
        row.payload = payload
        prev_hash = new_hash

    # Verify the whole chain before commit; a mismatch aborts the scrub transaction.
    prev = ZERO
    for index, row in enumerate(rows, start=1):
        payload = row.payload
        if int(payload.get("seq") or 0) != index or payload.get("prev") != prev:
            await db.rollback()
            raise HTTPException(status_code=500, detail="账本重算校验失败，擦除已中止")
        if line_hash(payload) != payload.get("hash"):
            await db.rollback()
            raise HTTPException(status_code=500, detail="账本重算校验失败，擦除已中止")
        prev = payload["hash"]

    chain_rewritten_from = int(rows[first_changed].seq)
    db.add(
        PluginAudit(
            tenant_id=int(tenant_id),
            user_id=actor_id,
            profile="personal-memory",
            action="erase",
            target=target_id[:255],
            status="ok",
            detail={
                "item_id": target_id,
                "content_hash": primary_hash,
                "backup_name": backup.get("name"),
                "backup_key_version": backup.get("key_version"),
                "backup_sha256": backup.get("ciphertext_sha256"),
                "erased_traces": erased_traces,
                "scrubbed_jobs": scrubbed_jobs,
                "scrubbed_tasks": scrubbed_tasks,
                "scrubbed_inputs": scrubbed_inputs,
                "scrubbed_build_events": scrubbed_build_events,
                "scrubbed_audits": scrubbed_audits,
                "chain_rewritten_from": chain_rewritten_from,
            },
        )
    )
    await db.commit()
    return {
        "ok": True,
        "item_id": target_id,
        "backup": {
            "name": backup.get("name"),
            "key_version": backup.get("key_version"),
            "ciphertext_sha256": backup.get("ciphertext_sha256"),
        },
        "erased_traces": erased_traces,
        "scrubbed_jobs": scrubbed_jobs,
        "scrubbed_tasks": scrubbed_tasks,
        "scrubbed_inputs": scrubbed_inputs,
        "scrubbed_build_events": scrubbed_build_events,
        "chain_rewritten_from": chain_rewritten_from,
    }

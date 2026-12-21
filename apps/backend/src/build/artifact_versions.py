"""产物可逆版本的文件层：改前/删前/恢复前快照的暂存、落盘与清理。

* 快照根默认 `~/.ametrine/build/artifact-snapshots`，可用
  `AMETRINE_BUILD_ARTIFACT_SNAPSHOTS` 覆盖；测试与部署都走同一条路径来源。
* 仅在 run 开始前暂存**已登记且活动**的产物；同步后发现内容变化/删除才把暂存内容
  升级为不可变版本（`pre_edit` / `pre_delete`），未变化则直接清理暂存。
* 读/写工作区文件都走 `files.py` 的路径围栏；快照正文不超过 4MB。
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path
from typing import Any, Optional
from uuid import UUID, uuid4

from fastapi import HTTPException

from src.models import Artifact, ArtifactVersion

from . import files

MAX_SNAPSHOT_BYTES = 4 * 1024 * 1024


def snapshots_root() -> Path:
    raw = (os.environ.get("AMETRINE_BUILD_ARTIFACT_SNAPSHOTS") or "").strip()
    root = Path(os.path.expanduser(raw or "~/.ametrine/build/artifact-snapshots"))
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def _staging_dir(run_id: str) -> Path:
    return snapshots_root() / "staging" / str(run_id)


def _blob_path(storage_key: str) -> Path:
    root = snapshots_root()
    candidate = (root / storage_key).resolve()
    if not candidate.is_relative_to(root):
        raise HTTPException(status_code=409, detail="快照路径不合法")
    return candidate


def stage_pre_run(
    run_id: str,
    workspace: Any,
    artifacts: list[tuple[str, str]],
) -> list[dict[str, Any]]:
    """把 run 前的已登记产物字节写入 staging；返回可放进 run.meta 的 manifest。"""
    staging = _staging_dir(run_id)
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    manifest: list[dict[str, Any]] = []
    for artifact_id, path in artifacts:
        try:
            target = files.resolve_workspace_file(workspace, path)
            stat = target.stat()
            if stat.st_size > MAX_SNAPSHOT_BYTES:
                continue
            data = target.read_bytes()
        except Exception:  # noqa: BLE001 单个产物读不到不应阻断运行
            continue
        digest = hashlib.sha256(data).hexdigest()
        staged_rel = f"staging/{run_id}/{artifact_id}.blob"
        staged_path = snapshots_root() / staged_rel
        staged_path.parent.mkdir(parents=True, exist_ok=True)
        staged_path.write_bytes(data)
        manifest.append(
            {
                "artifact_id": str(artifact_id),
                "path": path,
                "size": len(data),
                "sha256": digest,
                "staged": staged_rel,
            }
        )
    return manifest


def cleanup_staging(run_id: Optional[str]) -> None:
    if not run_id:
        return
    staging = _staging_dir(str(run_id))
    shutil.rmtree(staging, ignore_errors=True)


def move_staged_blob(staged_rel: str, artifact_id: str) -> Optional[tuple[UUID, str]]:
    """把暂存 blob 移入 artifacts/<artifact_id>/ 成为不可变快照；源不存在返回 None。"""
    try:
        src = _blob_path(staged_rel)
    except HTTPException:
        return None
    if not src.exists() or not src.is_file():
        return None
    version_id = uuid4()
    storage_key = f"artifacts/{artifact_id}/{version_id}.blob"
    dest = snapshots_root() / storage_key
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    return version_id, storage_key


def build_version_row(
    artifact: Artifact,
    manifest_entry: dict[str, Any],
    *,
    version_id: UUID,
    storage_key: str,
    reason: str,
    created_by: Optional[int],
    note: str = "",
) -> ArtifactVersion:
    return ArtifactVersion(
        id=version_id,
        artifact_id=artifact.id,
        workspace_id=artifact.workspace_id,
        path=artifact.path,
        size=int(manifest_entry.get("size") or 0),
        sha256=str(manifest_entry.get("sha256") or ""),
        storage_key=storage_key,
        reason=reason[:32],
        note=note[:200],
        created_by=created_by,
    )


def write_new_version_blob(artifact_id: str, data: bytes) -> tuple[UUID, str]:
    version_id = uuid4()
    storage_key = f"artifacts/{artifact_id}/{version_id}.blob"
    dest = snapshots_root() / storage_key
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return version_id, storage_key


def build_version_row_from_bytes(
    artifact: Artifact,
    data: bytes,
    *,
    version_id: UUID,
    storage_key: str,
    reason: str,
    created_by: Optional[int],
    note: str = "",
) -> ArtifactVersion:
    return ArtifactVersion(
        id=version_id,
        artifact_id=artifact.id,
        workspace_id=artifact.workspace_id,
        path=artifact.path,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        storage_key=storage_key,
        reason=reason[:32],
        note=note[:200],
        created_by=created_by,
    )


def read_version_bytes(version: ArtifactVersion) -> bytes:
    path = _blob_path(version.storage_key)
    if not path.exists() or not path.is_file():
        raise HTTPException(status_code=409, detail="版本快照文件缺失，无法恢复")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != version.sha256:
        raise HTTPException(status_code=409, detail="版本快照文件校验失败，拒绝写回工作区")
    return data


def remove_storage_keys(storage_keys: list[str]) -> int:
    removed = 0
    for key in storage_keys:
        if not key:
            continue
        try:
            path = _blob_path(key)
        except HTTPException:
            continue
        try:
            path.unlink(missing_ok=True)
            removed += 1
        except OSError:
            pass
        parent = path.parent
        try:
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass
    return removed


def serialize_version(row: ArtifactVersion) -> dict[str, Any]:
    return {
        "id": str(row.id),
        "artifact_id": str(row.artifact_id),
        "path": row.path,
        "size": int(row.size or 0),
        "sha256": row.sha256 or "",
        "reason": row.reason,
        "note": row.note or "",
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }

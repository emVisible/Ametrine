"""只读本地资料夹：显式授权根、无符号链接路径围栏、按需列目录与文本/文档读取。

安全边界：
* 授权根由用户主动添加，服务端规范化为真实绝对路径；拒绝 `/`、用户主目录及
  其祖先、`~/.ametrine` 应用状态目录（避免把内部状态当资料读取）。
* 所有子路径都是授权根内的相对路径；逐段检查符号链接并在 `resolve` 后再次
  核对包含关系，不向用户目录写任何文件（无 sidecar、无索引、无缓存）。
* 目录只列一层元数据；文件仅按需读取现有附件支持的文本/文档扩展名，并限制
  大小与抽取字符数，交由 ContextResolver 做上下文预算截断与低权威资料包裹。
"""

from __future__ import annotations

import functools
import hashlib
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID

import anyio
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.attachments import DOC_EXTENSIONS, TEXT_EXTENSIONS
from src.llm.prompt import wrap_reference_material
from src.models import LocalReferenceRoot, PluginAudit, User
from src.vector.documents.loader import ParserUnavailable, load_document

MAX_LOCAL_ROOTS = 20
MAX_LIST_ENTRIES = 200
MAX_SCAN_ENTRIES = 2000
MAX_LOCAL_FILE_BYTES = 10 * 1024 * 1024
MAX_EXTRACTED_CHARS = 120_000
SUPPORTED_TEXT_EXTENSIONS = TEXT_EXTENSIONS | DOC_EXTENSIONS


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _iso_ts(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()


def is_supported_file(name: str) -> bool:
    return Path(name).suffix.lower() in SUPPORTED_TEXT_EXTENSIONS


def make_ref(kind: str, root_id: Any, root_name: str, rel: str) -> dict[str, Any]:
    rel_clean = (rel or "").strip("/")
    display = f"{root_name}/{rel_clean}" if rel_clean else root_name
    label = f"本地文件 {display}" if kind == "local_file" else f"本地文件夹 {display}"
    return {
        "type": kind,
        "root_id": str(root_id),
        "path": rel_clean,
        "label": label,
    }


def serialize_root(row: LocalReferenceRoot) -> dict[str, Any]:
    root_id = str(row.id)
    return {
        "id": root_id,
        "name": row.name,
        "path": row.path,
        "created_at": _iso(row.created_at),
        "ref": make_ref("local_dir", root_id, row.name, ""),
    }


def normalize_root_path(raw: str) -> Path:
    """校验并规范化待授权文件夹；拒绝过宽/内部路径，返回真实绝对目录。"""
    text = str(raw or "").strip()
    if not text:
        raise HTTPException(status_code=422, detail="文件夹路径不能为空")
    if len(text) > 1024:
        raise HTTPException(status_code=422, detail="文件夹路径过长")
    expanded = Path(os.path.expanduser(text))
    if not expanded.is_absolute():
        raise HTTPException(status_code=422, detail="请填写绝对路径（可用 ~ 开头）")
    try:
        resolved = expanded.resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=404, detail=f"文件夹不存在或无法访问：{text}") from exc
    if not resolved.is_dir():
        raise HTTPException(status_code=422, detail=f"路径不是文件夹：{resolved}")
    if resolved == Path(resolved.anchor):
        raise HTTPException(status_code=422, detail="不能授权磁盘根目录，请选择具体子文件夹")
    home = Path.home().resolve(strict=False)
    if resolved == home or home.is_relative_to(resolved):
        raise HTTPException(
            status_code=422,
            detail="不能授权用户主目录或其上级目录，请选择具体子文件夹",
        )
    app_home = (Path.home() / ".ametrine").resolve(strict=False)
    if resolved == app_home or resolved.is_relative_to(app_home):
        raise HTTPException(
            status_code=422,
            detail="不能授权 Ametrine 应用数据目录（~/.ametrine）",
        )
    return resolved


def _relative_parts(rel: str | None) -> list[str]:
    raw = "" if rel is None else str(rel)
    if "\x00" in raw:
        raise HTTPException(status_code=422, detail="路径不合法")
    raw = raw.replace("\\", "/")
    if raw.startswith("/") or raw.startswith("~"):
        raise HTTPException(status_code=422, detail="只接受授权文件夹内的相对路径")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise HTTPException(status_code=422, detail="路径不能越过授权文件夹")
        parts.append(part)
    return parts


def resolve_under_root(
    root: Path,
    rel: str | None,
    *,
    require_parts: bool = False,
) -> tuple[Path, list[str]]:
    if not root.is_dir():
        raise HTTPException(status_code=404, detail="授权文件夹不存在或已移动，请重新授权")
    parts = _relative_parts(rel)
    if require_parts and not parts:
        raise HTTPException(status_code=422, detail="需要文件夹内的相对路径")
    current = root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise HTTPException(status_code=422, detail="授权文件夹内不允许通过符号链接读取")
        if not current.exists():
            raise HTTPException(status_code=404, detail="文件或文件夹不存在")
    try:
        resolved = current.resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=404, detail="文件或文件夹不存在") from exc
    if not resolved.is_relative_to(root):
        raise HTTPException(status_code=422, detail="路径越过授权文件夹")
    return resolved, parts


def _rel_join(parts: list[str], name: str) -> str:
    return "/".join([*parts, name])


def list_dir_entries(
    root_id: str,
    root_name: str,
    root_path: str,
    rel: str = "",
    q: str = "",
) -> dict[str, Any]:
    root = Path(root_path)
    target, parts = resolve_under_root(root, rel)
    if not target.is_dir():
        raise HTTPException(status_code=422, detail="路径不是文件夹")
    current_rel = "/".join(parts)
    needle = (q or "").strip().casefold()[:100]
    entries: list[dict[str, Any]] = []
    truncated = False
    scanned = 0
    try:
        iterator = os.scandir(target)
    except OSError as exc:
        raise HTTPException(
            status_code=422, detail=f"无法读取文件夹：{exc.strerror or exc}"
        ) from exc
    with iterator:
        for entry in iterator:
            if scanned >= MAX_SCAN_ENTRIES:
                truncated = True
                break
            scanned += 1
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    kind = "dir"
                elif entry.is_file(follow_symlinks=False):
                    kind = "file"
                else:
                    continue
            except OSError:
                continue
            if needle and needle not in entry.name.casefold():
                continue
            stat = None
            try:
                stat = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            entry_rel = _rel_join(parts, entry.name)
            supported = kind == "dir" or is_supported_file(entry.name)
            entries.append(
                {
                    "name": entry.name,
                    "path": entry_rel,
                    "kind": kind,
                    "size": int(stat.st_size) if kind == "file" else None,
                    "mtime": _iso_ts(stat.st_mtime),
                    "supported": supported,
                    "ref": make_ref(
                        "local_file" if kind == "file" else "local_dir",
                        root_id,
                        root_name,
                        entry_rel,
                    ),
                }
            )
    entries.sort(key=lambda item: (item["kind"] != "dir", item["name"].casefold(), item["name"]))
    if len(entries) > MAX_LIST_ENTRIES:
        truncated = True
        entries = entries[:MAX_LIST_ENTRIES]
    return {
        "root_id": str(root_id),
        "path": current_rel,
        "entries": entries,
        "truncated": truncated,
        "current_ref": make_ref("local_dir", root_id, root_name, current_rel),
    }


def _extract_text(target: Path, ext: str, data: bytes) -> str:
    if ext in TEXT_EXTENSIONS:
        if b"\x00" in data[:4096]:
            raise HTTPException(status_code=422, detail="文件包含二进制内容，无法按文本读取")
        return data.decode("utf-8-sig", errors="replace")
    try:
        documents = load_document(str(target))
        return "\n\n".join(
            str(getattr(document, "page_content", "") or "") for document in documents
        )
    except ParserUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=422,
            detail=f"解析本地文件失败（{type(exc).__name__}）；扫描件或空文档可能没有可提取文本",
        ) from exc


def read_local_file(root_path: str, rel: str) -> dict[str, Any]:
    target, parts = resolve_under_root(Path(root_path), rel, require_parts=True)
    rel_posix = "/".join(parts)
    if not target.is_file():
        raise HTTPException(status_code=422, detail="路径不是文件")
    ext = target.suffix.lower()
    if ext not in SUPPORTED_TEXT_EXTENSIONS:
        raise HTTPException(
            status_code=422,
            detail="不支持读取该类型文件（仅支持文本与可解析文档；图片/媒体请用附件）",
        )
    try:
        stat = target.stat()
    except OSError as exc:
        raise HTTPException(status_code=422, detail=f"无法读取文件：{exc}") from exc
    if stat.st_size > MAX_LOCAL_FILE_BYTES:
        limit_mb = MAX_LOCAL_FILE_BYTES // (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"文件超过 {limit_mb} MB 上限，请改为附件上传或导入知识库",
        )
    try:
        data = target.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=422, detail=f"无法读取文件：{exc}") from exc
    digest = hashlib.sha256(data).hexdigest()
    text = _extract_text(target, ext, data).strip() if data else ""
    truncated = len(text) > MAX_EXTRACTED_CHARS
    if truncated:
        text = text[:MAX_EXTRACTED_CHARS]
    return {
        "rel": rel_posix,
        "text": text,
        "sha256": digest,
        "size": int(stat.st_size),
        "mtime": _iso_ts(stat.st_mtime),
        "truncated": truncated,
        "empty": not data,
    }


def file_context_payload(
    root_path: str,
    root_name: str,
    root_id: str,
    rel: str,
) -> tuple[str, str, str]:
    data = read_local_file(root_path, rel)
    ref = make_ref("local_file", root_id, root_name, data["rel"])
    header = (
        f"只读本地文件：{root_name}/{data['rel']}"
        f"（{data['size']} 字节，修改于 {data['mtime'] or '未知'}）"
    )
    body = data["text"] or "（空文件）"
    if data["truncated"]:
        body += f"\n…[仅提取前 {MAX_EXTRACTED_CHARS} 字符]"
    wrapped = wrap_reference_material([header, body])
    return str(ref["label"]), wrapped, str(data["sha256"])


def dir_context_payload(
    root_path: str,
    root_name: str,
    root_id: str,
    rel: str,
) -> tuple[str, str, str]:
    listing = list_dir_entries(root_id, root_name, root_path, rel, "")
    label = str(listing["current_ref"]["label"])
    display = f"{root_name}/{listing['path']}" if listing["path"] else root_name
    lines = [
        f"只读本地文件夹：{display}",
        "仅列出第一层条目（元数据，不读取文件正文）：",
    ]
    if not listing["entries"]:
        lines.append("- （空文件夹）")
    for item in listing["entries"]:
        if item["kind"] == "dir":
            lines.append(f"- [文件夹] {item['name']}/")
        else:
            size = item["size"] if item["size"] is not None else 0
            mtime = item["mtime"] or "未知"
            suffix = "" if item["supported"] else "（类型不可读）"
            lines.append(f"- [文件] {item['name']}（{size} 字节，修改于 {mtime}）{suffix}")
    if listing["truncated"]:
        lines.append("- …[条目过多，仅列出部分]")
    listing_text = "\n".join(lines)
    wrapped = wrap_reference_material([listing_text])
    digest = hashlib.sha256(listing_text.encode("utf-8")).hexdigest()
    return label, wrapped, digest


class LocalReferenceService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def list_roots(self, user: User) -> list[dict[str, Any]]:
        rows = (
            await self.db.execute(
                select(LocalReferenceRoot)
                .where(
                    LocalReferenceRoot.user_id == user.id,
                    LocalReferenceRoot.revoked_at.is_(None),
                )
                .order_by(LocalReferenceRoot.created_at.asc(), LocalReferenceRoot.id.asc())
            )
        ).scalars().all()
        return [serialize_root(row) for row in rows]

    async def add_root(self, user: User, raw_path: str) -> dict[str, Any]:
        resolved = await anyio.to_thread.run_sync(normalize_root_path, raw_path)
        count = await self.db.scalar(
            select(func.count())
            .select_from(LocalReferenceRoot)
            .where(
                LocalReferenceRoot.user_id == user.id,
                LocalReferenceRoot.revoked_at.is_(None),
            )
        )
        if int(count or 0) >= MAX_LOCAL_ROOTS:
            raise HTTPException(
                status_code=422,
                detail=f"最多授权 {MAX_LOCAL_ROOTS} 个本地文件夹，请先移除不用的授权",
            )
        existing = (
            await self.db.execute(
                select(LocalReferenceRoot).where(
                    LocalReferenceRoot.user_id == user.id,
                    LocalReferenceRoot.path == str(resolved),
                    LocalReferenceRoot.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise HTTPException(status_code=409, detail=f"该文件夹已授权：{resolved}")
        row = LocalReferenceRoot(
            user_id=user.id,
            tenant_id=user.tenant_id,
            path=str(resolved),
            name=(resolved.name or "本地资料夹")[:200],
        )
        self.db.add(row)
        try:
            await self.db.flush()
            self.db.add(
                PluginAudit(
                    tenant_id=user.tenant_id,
                    user_id=user.id,
                    profile="local-refs",
                    action="authorize",
                    target=str(row.id),
                    status="ok",
                    detail={"path": row.path, "name": row.name},
                )
            )
            await self.db.commit()
        except IntegrityError as exc:
            await self.db.rollback()
            raise HTTPException(status_code=409, detail=f"该文件夹已授权：{resolved}") from exc
        await self.db.refresh(row)
        return serialize_root(row)

    async def revoke_root(self, user: User, root_id: str) -> dict[str, Any]:
        try:
            uid = UUID(str(root_id))
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=404, detail="授权文件夹不存在或已撤销") from exc
        row = (
            await self.db.execute(
                select(LocalReferenceRoot).where(
                    LocalReferenceRoot.id == uid,
                    LocalReferenceRoot.user_id == user.id,
                    LocalReferenceRoot.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="授权文件夹不存在或已撤销")
        row.revoked_at = datetime.now(timezone.utc)
        self.db.add(
            PluginAudit(
                tenant_id=user.tenant_id,
                user_id=user.id,
                profile="local-refs",
                action="revoke",
                target=str(row.id),
                status="ok",
                detail={"path": row.path, "name": row.name},
            )
        )
        await self.db.commit()
        return {"ok": True, "id": str(row.id)}

    async def active_root(
        self,
        user: User,
        root_id: str | None,
        *,
        invalid_status: int = 422,
        missing_status: int = 403,
        missing_detail: str = "本地资料夹未授权或授权已移除",
    ) -> LocalReferenceRoot:
        if not root_id:
            raise HTTPException(status_code=422, detail="本地引用缺少 root_id")
        try:
            uid = UUID(str(root_id))
        except (ValueError, TypeError) as exc:
            raise HTTPException(status_code=invalid_status, detail="本地引用 root_id 不合法") from exc
        row = (
            await self.db.execute(
                select(LocalReferenceRoot).where(
                    LocalReferenceRoot.id == uid,
                    LocalReferenceRoot.user_id == user.id,
                    LocalReferenceRoot.revoked_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if row is None:
            raise HTTPException(status_code=missing_status, detail=missing_detail)
        return row

    async def list_entries(
        self,
        user: User,
        root_id: str,
        path: str = "",
        q: str = "",
    ) -> dict[str, Any]:
        row = await self.active_root(
            user,
            root_id,
            invalid_status=404,
            missing_status=404,
            missing_detail="授权文件夹不存在或已移除",
        )
        return await anyio.to_thread.run_sync(
            functools.partial(
                list_dir_entries,
                str(row.id),
                row.name,
                row.path,
                path,
                q,
            )
        )

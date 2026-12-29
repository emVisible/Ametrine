#!/usr/bin/env python3
"""Ametrine 备份、校验与临时库恢复验证。

用法：
    apps/backend/.venv/bin/python scripts/backup_ametrine.py backup [--out DIR] [--keep N]
    apps/backend/.venv/bin/python scripts/backup_ametrine.py verify BACKUP_DIR
    apps/backend/.venv/bin/python scripts/backup_ametrine.py restore BACKUP_DIR [--to-db NAME] [--keep]

备份内容（默认 `~/.ametrine/backups/ametrine-backup-<UTC时间>/`，目录 0700）：
  * database.dump        PostgreSQL custom-format dump（pg_dump -Fc，含 alembic_version）
  * files/               DOC_ADDR 中被文档引用的原文文件及逐文件 sha256
  * manifest.json        alembic 版本、每张表行数、配置/工作区/原文清单、sha256
  * config/backend.env   关键配置副本（0600，含密钥；不要提交或公开分享）
  * config/frontend.env
  * config/dsh-lock.json

`restore` 永远只还原到一个新建临时库，逐表比对行数与 alembic 版本后删掉临时库
（`--keep` 可保留排查）。不会覆盖正在使用的库；真实恢复步骤见 docs/compat/OPERATIONS.md。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "apps" / "backend"
sys.path.insert(0, str(BACKEND))

SCHEMA_VERSION = 1
BACKUP_PREFIX = "ametrine-backup-"
CONFIG_FILES = {
    "config/dsh-lock.json": "config/dsh-lock.json",
    "apps/backend/.env": "config/backend.env",
    "apps/frontend/.env": "config/frontend.env",
}
_DB_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _db_url():
    from sqlalchemy import make_url

    from src.config import postgre_addr

    return make_url(postgre_addr)


def _pq_args(url) -> list[str]:
    """把 SQLAlchemy URL 拆成 libpq 参数（口令只走 PGPASSWORD，不放 argv）。"""
    args = ["--host", url.host or "localhost"]
    if url.port:
        args += ["--port", str(url.port)]
    if url.username:
        args += ["--username", str(url.username)]
    if url.database:
        args += ["--dbname", str(url.database)]
    return args


def _pg_env(url) -> dict[str, str]:
    env = os.environ.copy()
    env["PGCONNECT_TIMEOUT"] = "10"
    if url.password:
        env["PGPASSWORD"] = str(url.password)
    return env


def _require_bin(name: str) -> str:
    found = shutil.which(name)
    if not found:
        parent = Path(sys.executable).parent
        for candidate in (parent / name, Path("/opt/homebrew/bin") / name, Path("/usr/local/bin") / name):
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
    if not found:
        raise RuntimeError(f"缺少 {name}（PostgreSQL 客户端工具）；macOS: brew install postgresql@17 或 libpq")
    return found


async def snapshot_db(dsn: str) -> dict[str, Any]:
    """读取 alembic 版本、全部 public 表的行数与 build_workspace 清单。"""
    from sqlalchemy import inspect, text
    from sqlalchemy.ext.asyncio import create_async_engine

    engine = create_async_engine(dsn)
    try:
        async with engine.connect() as conn:
            names = await conn.run_sync(lambda c: inspect(c).get_table_names())
            tables = sorted(names)
            alembic_version = None
            if "alembic_version" in tables:
                alembic_version = (
                    await conn.execute(text('SELECT version_num FROM "alembic_version"'))
                ).scalar()
            row_counts: dict[str, int] = {}
            for table in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                row_counts[table] = int(
                    (await conn.execute(text(f"SELECT count(*) FROM {quoted}"))).scalar_one()
                )
            documents: list[dict[str, Any]] = []
            if "document" in tables:
                doc_rows = (
                    await conn.execute(
                        text(
                            "SELECT id::text AS id, title, meta "
                            "FROM document ORDER BY created_at NULLS LAST, id"
                        )
                    )
                ).mappings().all()
                for row in doc_rows:
                    meta = row["meta"]
                    if isinstance(meta, str):
                        try:
                            meta = json.loads(meta)
                        except ValueError:
                            meta = {}
                    meta = meta or {}
                    documents.append(
                        {
                            "document_id": row["id"],
                            "title": row["title"],
                            "stored_path": meta.get("stored_path"),
                        }
                    )
            workspaces: list[dict[str, Any]] = []
            if "build_workspace" in tables:
                rows = (
                    await conn.execute(
                        text(
                            "SELECT id::text AS id, name, "
                            "COALESCE(NULLIF(root_path, ''), path) AS root_path, "
                            "slug, status, capabilities, meta "
                            "FROM build_workspace ORDER BY created_at"
                        )
                    )
                ).mappings().all()
                for row in rows:
                    caps = row["capabilities"]
                    if isinstance(caps, str):
                        try:
                            caps = json.loads(caps)
                        except ValueError:
                            caps = {}
                    meta = row["meta"]
                    if isinstance(meta, str):
                        try:
                            meta = json.loads(meta)
                        except ValueError:
                            meta = {}
                    workspaces.append(
                        {
                            "id": row["id"],
                            "name": row["name"],
                            "root_path": row["root_path"],
                            "slug": row["slug"] or "",
                            "status": row["status"],
                            "capabilities": caps or {},
                            "managed": bool((meta or {}).get("managed")),
                        }
                    )
            return {
                "alembic_version": alembic_version,
                "tables": tables,
                "row_counts": row_counts,
                "workspaces": workspaces,
                "documents": documents,
            }
    finally:
        await engine.dispose()


def _workspace_manifest(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for row in rows:
        root = Path(os.path.expanduser(str(row.get("root_path") or "")))
        out.append(
            {
                **row,
                "root_exists": bool(str(root) and root.is_dir()),
                "git_repo": bool(str(root) and (root / ".git").exists()),
            }
        )
    return out


def run_pg_dump(dump_path: Path) -> None:
    url = _db_url()
    cmd = [
        _require_bin("pg_dump"),
        "--format=custom",
        "--no-owner",
        "--no-privileges",
        "--no-password",
        "--file",
        str(dump_path),
        *_pq_args(url),
    ]
    result = subprocess.run(cmd, env=_pg_env(url), capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"pg_dump 失败（exit {result.returncode}）：{(result.stderr or '').strip()[:500]}")
    dump_path.chmod(0o600)


def _copy_configs(backup_dir: Path) -> list[dict[str, Any]]:
    configs: list[dict[str, Any]] = []
    for source_rel, dest_rel in CONFIG_FILES.items():
        source = ROOT / source_rel
        if not source.is_file():
            continue
        dest = backup_dir / dest_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        dest.chmod(0o600)
        configs.append(
            {
                "source": source_rel,
                "backup": dest_rel,
                "bytes": dest.stat().st_size,
                "sha256": sha256_file(dest),
            }
        )
    return configs


def _backup_documents(
    documents: list[dict[str, Any]], backup_dir: Path, doc_root: Path
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in documents or []:
        stored = str(item.get("stored_path") or "").strip()
        source: Path | None = None
        if stored:
            candidate = Path(stored)
            if not candidate.is_absolute():
                candidate = doc_root / candidate
            if candidate.is_file():
                source = candidate
            else:
                fallback = doc_root / candidate.name
                if fallback.is_file():
                    source = fallback
        doc_id = str(item.get("document_id") or "unknown")
        entry: dict[str, Any] = {
            "document_id": doc_id,
            "title": item.get("title") or "",
            "stored_path": stored,
            "missing": source is None,
        }
        if source is not None:
            relative = f"files/documents/{doc_id}-{source.name}"
            dest = backup_dir / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
            dest.chmod(0o600)
            entry.update(
                {
                    "backup": relative,
                    "bytes": dest.stat().st_size,
                    "sha256": sha256_file(dest),
                    "source_name": source.name,
                }
            )
        out.append(entry)
    return out


def create_backup(
    out_dir: Path | str | None = None,
    *,
    keep: int | None = None,
    snapshot_fn: Callable[[str], Any] = snapshot_db,
    dump_fn: Callable[[Path], None] = run_pg_dump,
    doc_root: Path | str | None = None,
) -> dict[str, Any]:
    from src.config import postgre_addr
    from src.version import APP_VERSION

    base = Path(os.path.expanduser(str(out_dir or os.environ.get("AMETRINE_BACKUP_DIR") or "~/.ametrine/backups")))
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup_dir = base / f"{BACKUP_PREFIX}{stamp}-{secrets.token_hex(2)}"
    backup_dir.mkdir(mode=0o700)
    try:
        snap = asyncio.run(snapshot_fn(postgre_addr))
        dump_path = backup_dir / "database.dump"
        dump_fn(dump_path)
        configs = _copy_configs(backup_dir)
        from src.config import doc_addr as configured_doc_addr

        documents = _backup_documents(
            snap.get("documents", []),
            backup_dir,
            Path(os.path.expanduser(str(doc_root or configured_doc_addr))),
        )
        lock_file = backup_dir / "config" / "dsh-lock.json"
        dsh_version = None
        if lock_file.is_file():
            try:
                dsh_version = json.loads(lock_file.read_text(encoding="utf-8")).get("version")
            except ValueError:
                dsh_version = None
        manifest = {
            "schema": SCHEMA_VERSION,
            "created_at": _utc_now(),
            "app_version": APP_VERSION,
            "source_database": _db_url().database,
            "alembic_version": snap.get("alembic_version"),
            "tables": snap.get("tables", []),
            "row_counts": snap.get("row_counts", {}),
            "workspaces": _workspace_manifest(snap.get("workspaces", [])),
            "documents": documents,
            "configs": configs,
            "dsh_lock_version": dsh_version,
            "frontend_dist_present": (ROOT / "apps" / "frontend" / "dist" / "index.html").is_file(),
            "database_dump": {
                "file": "database.dump",
                "bytes": dump_path.stat().st_size,
                "sha256": sha256_file(dump_path),
            },
        }
        manifest_path = backup_dir / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest_path.chmod(0o600)
    except Exception:
        shutil.rmtree(backup_dir, ignore_errors=True)
        raise

    if keep is not None and keep > 0:
        backups = sorted(
            (p for p in base.iterdir() if p.is_dir() and p.name.startswith(BACKUP_PREFIX)),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        for stale in backups[keep:]:
            shutil.rmtree(stale, ignore_errors=True)
    return {"backup_dir": str(backup_dir), "manifest": manifest}


def _load_manifest(backup_dir: Path) -> dict[str, Any]:
    manifest_path = backup_dir / "manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"备份目录缺少 manifest.json：{backup_dir}")
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def _verify_documents(
    root: Path, manifest: dict[str, Any], restore_to: Path | str | None = None
) -> tuple[list[str], int]:
    problems: list[str] = []
    verified = 0
    restore_root = Path(restore_to) if restore_to else None
    for item in manifest.get("documents") or []:
        rel = item.get("backup")
        if not rel:
            if not item.get("missing"):
                problems.append(f"原文清单缺少备份文件记录：{item.get('document_id')}")
            continue
        path = root / str(rel)
        if not path.is_file():
            problems.append(f"缺少原文备份：{rel}")
            continue
        actual = sha256_file(path)
        if actual != item.get("sha256"):
            problems.append(f"原文备份 sha256 不一致：{rel}")
            continue
        if item.get("bytes") is not None and path.stat().st_size != item.get("bytes"):
            problems.append(f"原文备份大小不一致：{rel}")
            continue
        if restore_root is not None:
            dest = restore_root / str(rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            if sha256_file(dest) != item.get("sha256"):
                problems.append(f"原文恢复副本 sha256 不一致：{rel}")
                continue
        verified += 1
    return problems, verified


def verify_backup_dir(backup_dir: Path | str) -> dict[str, Any]:
    """只读检查备份目录完整性：manifest、dump/config 文件存在与 sha256。"""
    root = Path(os.path.expanduser(str(backup_dir)))
    manifest = _load_manifest(root)
    problems: list[str] = []
    dump_info = manifest.get("database_dump") or {}
    dump_path = root / str(dump_info.get("file") or "database.dump")
    if not dump_path.is_file():
        problems.append(f"缺少数据库 dump：{dump_path.name}")
    else:
        actual = sha256_file(dump_path)
        if actual != dump_info.get("sha256"):
            problems.append("database.dump sha256 与 manifest 不一致")
        if dump_info.get("bytes") is not None and dump_path.stat().st_size != dump_info.get("bytes"):
            problems.append("database.dump 大小与 manifest 不一致")
    for item in manifest.get("configs") or []:
        path = root / str(item.get("backup") or "")
        if not path.is_file():
            problems.append(f"缺少配置副本：{item.get('backup')}")
            continue
        if sha256_file(path) != item.get("sha256"):
            problems.append(f"配置副本 sha256 不一致：{item.get('backup')}")
    doc_problems, verified = _verify_documents(root, manifest)
    problems.extend(doc_problems)
    return {
        "ok": not problems,
        "problems": problems,
        "manifest": manifest,
        "documents_verified": verified,
    }


def compare_snapshots(manifest: dict[str, Any], restored: dict[str, Any]) -> list[str]:
    """比较备份 manifest 与恢复库快照；返回可读差异列表（空 = 一致）。"""
    diffs: list[str] = []
    expected_version = manifest.get("alembic_version")
    actual_version = restored.get("alembic_version")
    if expected_version != actual_version:
        diffs.append(f"alembic_version 不一致：备份={expected_version!r} 恢复={actual_version!r}")
    expected_tables = sorted(manifest.get("tables") or [])
    actual_tables = sorted(restored.get("tables") or [])
    if expected_tables != actual_tables:
        missing = sorted(set(expected_tables) - set(actual_tables))
        extra = sorted(set(actual_tables) - set(expected_tables))
        diffs.append(f"表集合不一致：缺={missing or '无'} 多={extra or '无'}")
    expected_counts = manifest.get("row_counts") or {}
    actual_counts = restored.get("row_counts") or {}
    for table in expected_tables:
        if table not in actual_counts:
            continue
        if expected_counts.get(table) != actual_counts.get(table):
            diffs.append(
                f"表 {table} 行数不一致：备份={expected_counts.get(table)} 恢复={actual_counts.get(table)}"
            )
    return diffs


async def _create_database(target_db: str) -> None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    url = _db_url().set(database="postgres")
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'CREATE DATABASE "{target_db}"'))
    finally:
        await engine.dispose()


async def _drop_database(target_db: str) -> None:
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    url = _db_url().set(database="postgres")
    engine = create_async_engine(url, isolation_level="AUTOCOMMIT")
    try:
        async with engine.connect() as conn:
            await conn.execute(text(f'DROP DATABASE IF EXISTS "{target_db}" WITH (FORCE)'))
    finally:
        await engine.dispose()


def run_pg_restore(dump_path: Path, target_db: str) -> None:
    url = _db_url().set(database=target_db)
    cmd = [
        _require_bin("pg_restore"),
        "--no-owner",
        "--no-privileges",
        "--exit-on-error",
        "--no-password",
        "--dbname",
        target_db,
        *_pq_args(url.set(database=None)),
        str(dump_path),
    ]
    result = subprocess.run(cmd, env=_pg_env(url), capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"pg_restore 失败（exit {result.returncode}）：{(result.stderr or '').strip()[:500]}")


def restore_verify(
    backup_dir: Path | str,
    *,
    to_db: str | None = None,
    keep: bool = False,
    create_fn: Callable[[str], Any] = _create_database,
    drop_fn: Callable[[str], Any] = _drop_database,
    restore_fn: Callable[[Path, str], None] = run_pg_restore,
    snapshot_fn: Callable[[str], Any] = snapshot_db,
    files_to: Path | str | None = None,
) -> dict[str, Any]:
    root = Path(os.path.expanduser(str(backup_dir)))
    integrity = verify_backup_dir(root)
    if not integrity["ok"]:
        return {"ok": False, "problems": integrity["problems"], "source_db": None, "kept": False}
    manifest = integrity["manifest"]
    dump_path = root / str((manifest.get("database_dump") or {}).get("file") or "database.dump")
    target_db = to_db or f"ametrine_restore_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}_{secrets.token_hex(2)}"
    if not _DB_NAME_RE.match(target_db):
        raise RuntimeError(f"临时库名不合法：{target_db!r}（只允许字母/数字/下划线）")

    asyncio.run(create_fn(target_db))
    kept = False
    try:
        restore_fn(dump_path, target_db)
        restored_dsn = _db_url().set(database=target_db).render_as_string(hide_password=False)
        restored = asyncio.run(snapshot_fn(restored_dsn))
        diffs = compare_snapshots(manifest, restored)
        kept = keep
        documents_verified = 0
        if manifest.get("documents"):
            if files_to is not None or not any(
                item.get("backup") for item in manifest.get("documents") or []
            ):
                doc_problems, documents_verified = _verify_documents(
                    root, manifest, files_to
                )
            else:
                with tempfile.TemporaryDirectory(prefix="ametrine-restore-files-") as tmp:
                    doc_problems, documents_verified = _verify_documents(root, manifest, tmp)
            diffs.extend(doc_problems)
        return {
            "ok": not diffs,
            "problems": diffs,
            "source_db": _db_url().database,
            "restored_db": target_db,
            "alembic_version": restored.get("alembic_version"),
            "tables": len(restored.get("tables") or []),
            "rows": sum((restored.get("row_counts") or {}).values()),
            "documents_verified": documents_verified,
            "kept": kept,
        }
    finally:
        if not keep:
            asyncio.run(drop_fn(target_db))


def main() -> int:
    parser = argparse.ArgumentParser(description="Ametrine 备份/校验/临时库恢复验证")
    sub = parser.add_subparsers(dest="command", required=True)
    p_backup = sub.add_parser("backup", help="备份 PG dump + 配置/工作区清单")
    p_backup.add_argument("--out", default=None, help="备份根目录（默认 AMETRINE_BACKUP_DIR 或 ~/.ametrine/backups）")
    p_backup.add_argument("--keep", type=int, default=None, help="只保留最近 N 份备份")
    p_verify = sub.add_parser("verify", help="只读校验备份 manifest 与文件 sha256")
    p_verify.add_argument("backup_dir")
    p_restore = sub.add_parser("restore", help="恢复到新建临时库并校验版本/行数，随后删除临时库")
    p_restore.add_argument("backup_dir")
    p_restore.add_argument("--to-db", default=None, help="指定临时库名（默认自动生成）")
    p_restore.add_argument("--keep", action="store_true", help="校验后保留临时库供排查")
    p_restore.add_argument("--files-to", default=None, help="把备份原文恢复到指定目录并校验 sha256")
    args = parser.parse_args()

    try:
        if args.command == "backup":
            result = create_backup(args.out, keep=args.keep)
            manifest = result["manifest"]
            print(f"备份完成：{result['backup_dir']}")
            print(
                f"  alembic={manifest['alembic_version']} 表={len(manifest['tables'])} "
                f"行合计={sum(manifest['row_counts'].values())} "
                f"工作区={len(manifest['workspaces'])} 原文={len(manifest.get('documents') or [])} "
                f"配置={len(manifest['configs'])}"
            )
            print("  注意：config/backend.env 含密钥，备份目录权限 0700，请勿提交或公开分享。")
            return 0
        if args.command == "verify":
            result = verify_backup_dir(args.backup_dir)
            if result["ok"]:
                m = result["manifest"]
                print(f"OK：备份完整 alembic={m.get('alembic_version')} 表={len(m.get('tables') or [])}")
                return 0
            print("FAIL：备份校验失败")
            for problem in result["problems"]:
                print(f"  - {problem}")
            return 1
        if args.command == "restore":
            result = restore_verify(
                args.backup_dir, to_db=args.to_db, keep=args.keep, files_to=args.files_to
            )
            if result["ok"]:
                print(
                    f"OK：恢复校验通过（临时库 {result.get('restored_db')}，"
                    f"alembic={result['alembic_version']} 表={result['tables']} 行={result['rows']} "
                    f"原文={result.get('documents_verified', 0)}）"
                )
                if result.get("kept"):
                    print("  --keep：临时库保留，排查后请手动 dropdb。")
                return 0
            print("FAIL：恢复校验未通过")
            for problem in result["problems"]:
                print(f"  - {problem}")
            return 1
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

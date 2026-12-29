"""M4 S4-T2: 备份/恢复校验。"""

from __future__ import annotations

import importlib.util
import plistlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def _load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(f"script_{name.replace('.', '_')}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backup_manifest_verify_and_restore_compare(tmp_path):
    backup = _load_script("backup_ametrine.py")
    out = tmp_path / "backups"

    async def fake_snapshot(_dsn):
        return {
            "alembic_version": "head-rev",
            "tables": ["alembic_version", "build_workspace"],
            "row_counts": {"alembic_version": 1, "build_workspace": 1},
            "workspaces": [
                {
                    "id": "w1",
                    "name": "demo",
                    "root_path": str(tmp_path),
                    "slug": "demo",
                    "status": "active",
                    "capabilities": {"network": {"mode": "off", "hosts": []}},
                    "managed": False,
                }
            ],
        }

    def fake_dump(path: Path):
        path.write_bytes(b"FAKE-PG-DUMP")
        path.chmod(0o600)

    created = backup.create_backup(out, snapshot_fn=fake_snapshot, dump_fn=fake_dump)
    backup_dir = Path(created["backup_dir"])
    manifest = created["manifest"]
    assert manifest["alembic_version"] == "head-rev"
    assert manifest["row_counts"]["build_workspace"] == 1
    assert manifest["workspaces"][0]["root_exists"] is True
    assert manifest["database_dump"]["sha256"]
    assert backup.verify_backup_dir(backup_dir)["ok"] is True

    # 篡改 dump 后校验必须失败
    (backup_dir / "database.dump").write_bytes(b"TAMPERED")
    assert backup.verify_backup_dir(backup_dir)["ok"] is False

    assert backup.compare_snapshots(manifest, {
        "alembic_version": "head-rev",
        "tables": ["alembic_version", "build_workspace"],
        "row_counts": {"alembic_version": 1, "build_workspace": 1},
    }) == []
    diffs = backup.compare_snapshots(manifest, {
        "alembic_version": "old",
        "tables": ["alembic_version"],
        "row_counts": {"alembic_version": 1},
    })
    assert any("alembic_version" in d for d in diffs)
    assert any("表集合" in d for d in diffs)

    # restore_verify 流程：创建临时库→恢复→快照比对→清理
    created2 = backup.create_backup(out, snapshot_fn=fake_snapshot, dump_fn=fake_dump)
    good_dir = Path(created2["backup_dir"])
    created_dbs: list[str] = []
    dropped_dbs: list[str] = []

    async def fake_create(name):
        created_dbs.append(name)

    async def fake_drop(name):
        dropped_dbs.append(name)

    def fake_restore(_dump, _name):
        return None

    async def restored_snapshot(_dsn):
        return {
            "alembic_version": "head-rev",
            "tables": ["alembic_version", "build_workspace"],
            "row_counts": {"alembic_version": 1, "build_workspace": 1},
        }

    result = backup.restore_verify(
        good_dir,
        to_db="tmp_restore_test",
        create_fn=fake_create,
        drop_fn=fake_drop,
        restore_fn=fake_restore,
        snapshot_fn=restored_snapshot,
    )
    assert result["ok"] is True
    assert created_dbs == ["tmp_restore_test"]
    assert dropped_dbs == ["tmp_restore_test"]

    async def bad_snapshot(_dsn):
        return {
            "alembic_version": "head-rev",
            "tables": ["alembic_version", "build_workspace"],
            "row_counts": {"alembic_version": 1, "build_workspace": 2},
        }

    result_bad = backup.restore_verify(
        good_dir,
        to_db="tmp_restore_bad",
        create_fn=fake_create,
        drop_fn=fake_drop,
        restore_fn=fake_restore,
        snapshot_fn=bad_snapshot,
    )
    assert result_bad["ok"] is False
    assert any("row" in p or "行数" in p for p in result_bad["problems"])
    assert "tmp_restore_bad" in dropped_dbs


def test_backup_includes_doc_addr_originals_and_restore_verifies_files(tmp_path):
    backup = _load_script("backup_ametrine.py")
    doc_root = tmp_path / "docs"
    doc_root.mkdir()
    original = doc_root / "doc-1-guide.md"
    original.write_text("# Guide\n\nhello", encoding="utf-8")
    missing_path = "missing-file.pdf"

    async def fake_snapshot(_dsn):
        return {
            "alembic_version": "head-rev",
            "tables": ["document"],
            "row_counts": {"document": 2},
            "workspaces": [],
            "documents": [
                {
                    "document_id": "d1",
                    "title": "guide.md",
                    "stored_path": original.name,
                },
                {
                    "document_id": "d2",
                    "title": "missing.pdf",
                    "stored_path": missing_path,
                },
            ],
        }

    def fake_dump(path: Path):
        path.write_bytes(b"PGDUMP")

    created = backup.create_backup(
        tmp_path / "backups",
        snapshot_fn=fake_snapshot,
        dump_fn=fake_dump,
        doc_root=doc_root,
    )
    backup_dir = Path(created["backup_dir"])
    manifest = created["manifest"]
    assert len(manifest["documents"]) == 2
    present = manifest["documents"][0]
    assert present["backup"].startswith("files/documents/")
    assert present["sha256"] and present["missing"] is False
    assert (backup_dir / present["backup"]).read_bytes() == original.read_bytes()
    assert manifest["documents"][1]["missing"] is True

    verified = backup.verify_backup_dir(backup_dir)
    assert verified["ok"] is True and verified["documents_verified"] == 1

    # 篡改原文备份后 verify 必须失败
    (backup_dir / present["backup"]).write_bytes(b"tampered")
    assert backup.verify_backup_dir(backup_dir)["ok"] is False

    # 重新生成一份，restore 时恢复原文到临时目录并校验
    created2 = backup.create_backup(
        tmp_path / "backups2",
        snapshot_fn=fake_snapshot,
        dump_fn=fake_dump,
        doc_root=doc_root,
    )
    good_dir = Path(created2["backup_dir"])

    async def fake_create(_name):
        return None

    async def fake_drop(_name):
        return None

    async def restored_snapshot(_dsn):
        return {
            "alembic_version": "head-rev",
            "tables": ["document"],
            "row_counts": {"document": 2},
        }

    restored_files = tmp_path / "restored-originals"
    result = backup.restore_verify(
        good_dir,
        to_db="tmp_restore_docs",
        create_fn=fake_create,
        drop_fn=fake_drop,
        restore_fn=lambda _dump, _name: None,
        snapshot_fn=restored_snapshot,
        files_to=restored_files,
    )
    assert result["ok"] is True
    assert result["documents_verified"] == 1
    backup_file = restored_files / present["backup"]
    assert backup_file.read_bytes() == original.read_bytes()

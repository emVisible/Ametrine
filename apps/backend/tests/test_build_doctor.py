"""M4 S4-T2: doctor 的 alembic head 与 launchd plist 检查。"""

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


def test_doctor_alembic_head_and_plist_inspection(tmp_path):
    doctor = _load_script("doctor.py")
    assert doctor.alembic_head() == "s5b6c7d8e9f0"
    plist = tmp_path / "svc.plist"
    plist.write_bytes(plistlib.dumps({
        "Label": "com.example.x",
        "ProgramArguments": [
            sys.executable,
            str(ROOT / "scripts" / "production_runner.py"),
            "--host", "127.0.0.1", "--port", "3123",
        ],
        "EnvironmentVariables": {
            "AMETRINE_ENV": "production",
            "AMETRINE_SERVE_FRONTEND": "1",
        },
        "KeepAlive": True,
        "RunAtLoad": True,
    }))
    info = doctor._launchd_info(plist)
    assert info["port"] == "3123" and info["host"] == "127.0.0.1"
    assert info["has_reload"] is False and info["has_workers"] is False
    assert info["has_runner"] is True
    assert info["keep_alive"] is True and info["run_at_load"] is True
    plist.write_bytes(plistlib.dumps({"ProgramArguments": ["uvicorn", "main:app", "--reload", "--workers", "2"]}))
    bad = doctor._launchd_info(plist)
    assert bad["has_reload"] is True and bad["has_workers"] is True

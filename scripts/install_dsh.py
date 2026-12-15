#!/usr/bin/env python
"""按 config/dsh-lock.json 安装锁定的 dsh 运行时（幂等）。

用法：
    apps/backend/.venv/bin/python scripts/install_dsh.py
    apps/backend/.venv/bin/python scripts/install_dsh.py --force

安装目标：<runtime.root>/<version>，命令与实际版本不符时默认不覆盖；--force 重装。
这不是升级工具：升级要先改锁文件版本，再跑本脚本，最后跑 selfcheck_dsh.py。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = json.loads((ROOT / "config" / "dsh-lock.json").read_text(encoding="utf-8"))
VERSION = LOCK["version"]
PACKAGE = LOCK["package"]
TARGET = Path(os.path.expanduser(LOCK["runtime"]["root"])) / VERSION
BIN = TARGET / LOCK["runtime"]["bin"]


def current_version() -> str | None:
    if not BIN.exists():
        return None
    try:
        out = subprocess.run([str(BIN), "--version"], capture_output=True, text=True, timeout=20)
        return out.stdout.strip() or None
    except Exception:
        return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="即使版本已匹配也重装")
    args = parser.parse_args()
    found = current_version()
    if found == VERSION and not args.force:
        print(f"OK: dsh {VERSION} 已安装：{BIN}")
        return 0
    if found and found != VERSION and not args.force:
        print(
            f"REFUSE: {BIN} 报告 {found}，与锁文件 {VERSION} 不符。"
            "先确认锁文件，必要时显式 --force。",
            file=sys.stderr,
        )
        return 2
    TARGET.mkdir(parents=True, exist_ok=True)
    print(f"installing {PACKAGE}@{VERSION} -> {TARGET}")
    result = subprocess.run(
        ["npm", "install", "--no-audit", "--no-fund", "--loglevel=error", f"{PACKAGE}@{VERSION}"],
        cwd=TARGET,
    )
    if result.returncode != 0:
        return result.returncode
    found = current_version()
    if found != VERSION:
        print(f"ERROR: 安装后版本是 {found!r}，期望 {VERSION}", file=sys.stderr)
        return 1
    print(f"OK: dsh {VERSION} -> {BIN}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

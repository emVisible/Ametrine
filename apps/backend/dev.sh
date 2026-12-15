#!/bin/bash
# 单独启动后端（根 dev.sh 的 backend 窗口用的是同一条命令）
cd "$(dirname "$0")" || exit 1
[ -x .venv/bin/uvicorn ] || { echo "缺 apps/backend/.venv：先 uv sync" >&2; exit 1; }
exec .venv/bin/uvicorn main:app --host 127.0.0.1 --port 3000 --reload --timeout-graceful-shutdown 10

#!/bin/bash
# Ametrine 本机 macOS launchd 生产服务（单 worker、无 --reload、托管前端构建产物）。
#
# 用法：
#   bash scripts/launchd_ametrine.sh install [--port 3000] [--host 127.0.0.1] [--build] [--no-start]
#   bash scripts/launchd_ametrine.sh uninstall
#   bash scripts/launchd_ametrine.sh restart       # launchctl kickstart -k：优雅重启
#   bash scripts/launchd_ametrine.sh status        # launchd 状态 + /health + 生产页面
#   bash scripts/launchd_ametrine.sh logs [行数]
#   bash scripts/launchd_ametrine.sh plist-path
#
# 开发环境仍用 ./dev.sh（vite :8000 + uvicorn --reload）；生产服务与 dev 共用单 worker
# 锁，两者不能同时跑。日志轮转由 scripts/production_runner.py 负责。
#
# 可调环境变量：AMETRINE_LAUNCHD_LABEL / AMETRINE_LAUNCHD_DIR / AMETRINE_LAUNCHD_LOG_DIR
#   AMETRINE_BACKEND_PORT / AMETRINE_BACKEND_HOST / AMETRINE_LOG_MAX_BYTES / AMETRINE_LOG_BACKUPS
#   AMETRINE_FRONTEND_DIST / AMETRINE_BACKEND_PYTHON / AMETRINE_LAUNCHCTL / AMETRINE_CURL
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKEND_DIR="$ROOT/apps/backend"
FRONTEND_DIR="$ROOT/apps/frontend"
FRONTEND_DIST="${AMETRINE_FRONTEND_DIST:-$FRONTEND_DIR/dist}"
RUNNER="$ROOT/scripts/production_runner.py"
PYTHON_BIN="${AMETRINE_BACKEND_PYTHON:-$BACKEND_DIR/.venv/bin/python}"
UVICORN_BIN="${AMETRINE_UVICORN_BIN:-$BACKEND_DIR/.venv/bin/uvicorn}"
LABEL="${AMETRINE_LAUNCHD_LABEL:-com.ametrine.backend}"
LAUNCH_AGENTS_DIR="${AMETRINE_LAUNCHD_DIR:-$HOME/Library/LaunchAgents}"
LOG_DIR="${AMETRINE_LAUNCHD_LOG_DIR:-$HOME/Library/Logs/Ametrine}"
PORT="${AMETRINE_BACKEND_PORT:-3000}"
HOST="${AMETRINE_BACKEND_HOST:-127.0.0.1}"
MAX_BYTES="${AMETRINE_LOG_MAX_BYTES:-10485760}"
BACKUPS="${AMETRINE_LOG_BACKUPS:-5}"
LAUNCHCTL="${AMETRINE_LAUNCHCTL:-launchctl}"
CURL="${AMETRINE_CURL:-curl}"
DOMAIN="gui/$(id -u)"
PLIST="$LAUNCH_AGENTS_DIR/$LABEL.plist"
LOG_FILE="$LOG_DIR/backend.log"

say() { printf '%s\n' "$*"; }
die() { printf '✗ %s\n' "$*" >&2; exit 1; }

usage() {
    sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'
}

cmd_plist_path() {
    say "$PLIST"
}

write_plist() {
    mkdir -p "$LAUNCH_AGENTS_DIR" "$LOG_DIR"
    chmod 700 "$LOG_DIR" 2>/dev/null || true
    "$PYTHON_BIN" - "$PLIST" "$LABEL" "$PYTHON_BIN" "$RUNNER" "$HOST" "$PORT" \
        "$LOG_FILE" "$MAX_BYTES" "$BACKUPS" "$BACKEND_DIR" "$FRONTEND_DIST" "$ROOT" \
        "${AMETRINE_RUN_DIR:-}" "${AMETRINE_SINGLE_WORKER_LOCK:-}" <<'PY'
import plistlib
import sys
from pathlib import Path

(
    plist_path, label, python_bin, runner, host, port,
    log_file, max_bytes, backups, backend_dir, frontend_dist, root,
    run_dir, worker_lock,
) = sys.argv[1:]
gateway = f"http://{host}:{port}/api/build/gateway/v1"
env_vars = {
    "HOME": str(Path.home()),
    "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
    "LANG": "en_US.UTF-8",
    "PYTHONUNBUFFERED": "1",
    "AMETRINE_ENV": "production",
    "AMETRINE_SERVE_FRONTEND": "1",
    "AMETRINE_FRONTEND_DIST": frontend_dist,
    "AMETRINE_BUILD_GATEWAY_BASE": gateway,
}
if run_dir:
    env_vars["AMETRINE_RUN_DIR"] = run_dir
if worker_lock:
    env_vars["AMETRINE_SINGLE_WORKER_LOCK"] = worker_lock
data = {
    "Label": label,
    "ProgramArguments": [
        python_bin,
        runner,
        "--host", host,
        "--port", str(port),
        "--log-file", log_file,
        "--max-bytes", str(max_bytes),
        "--backups", str(backups),
    ],
    "WorkingDirectory": backend_dir,
    "EnvironmentVariables": env_vars,
    "RunAtLoad": True,
    "KeepAlive": True,
    "ThrottleInterval": 5,
    # production_runner.py 自己把子进程输出写进轮转日志；launchd 的 stdout/stderr
    # 不再另留一份不轮转的文件。
    "StandardOutPath": "/dev/null",
    "StandardErrorPath": "/dev/null",
}
out = Path(plist_path)
out.parent.mkdir(parents=True, exist_ok=True)
with out.open("wb") as fh:
    plistlib.dump(data, fh, sort_keys=False)
out.chmod(0o600)
PY
}

cmd_install() {
    local do_build=0 no_start=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --port) [ $# -ge 2 ] || die "--port 需要端口号"; PORT="$2"; shift 2 ;;
            --host) [ $# -ge 2 ] || die "--host 需要主机名"; HOST="$2"; shift 2 ;;
            --build) do_build=1; shift ;;
            --no-start) no_start=1; shift ;;
            -h|--help) usage; exit 0 ;;
            *) die "install 未知参数：$1" ;;
        esac
    done
    case "$PORT" in ''|*[!0-9]*) die "端口不合法：$PORT" ;; esac
    [ "$(uname -s)" = "Darwin" ] || die "launchd 生产服务只支持 macOS（当前 $(uname -s)；开发环境用 ./dev.sh）"
    [ -x "$PYTHON_BIN" ] || die "缺少后端 Python：${PYTHON_BIN}（先 cd apps/backend && uv sync）"
    [ -x "$UVICORN_BIN" ] || die "缺少 uvicorn：${UVICORN_BIN}（先 cd apps/backend && uv sync）"
    [ -f "$RUNNER" ] || die "缺少运行器：$RUNNER"
    if [ "$do_build" = "1" ] || [ ! -f "$FRONTEND_DIST/index.html" ]; then
        command -v pnpm >/dev/null 2>&1 || die "缺少 pnpm；先在 apps/frontend 安装依赖并 pnpm build"
        say "→ 构建前端生产产物：pnpm build"
        ( cd "$FRONTEND_DIR" && pnpm build )
    fi
    [ -f "$FRONTEND_DIST/index.html" ] || die "前端构建产物不存在：$FRONTEND_DIST/index.html；先 cd apps/frontend && pnpm build"
    write_plist
    say "→ 写入 $PLIST"
    "$LAUNCHCTL" bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
    if [ "$no_start" = "1" ]; then
        say "已安装（--no-start：尚未 bootstrap/启动）"
        return 0
    fi
    "$LAUNCHCTL" bootstrap "$DOMAIN" "$PLIST" || die "launchctl bootstrap 失败；检查：plutil -lint '$PLIST' 与 launchctl print '$DOMAIN/$LABEL'"
    "$LAUNCHCTL" enable "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
    "$LAUNCHCTL" kickstart -k "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
    say "已安装并启动：http://${HOST}:${PORT}/ （生产页面 + /api 同源；/health 200）"
    say "查看：bash scripts/launchd_ametrine.sh status ｜ 日志：bash scripts/launchd_ametrine.sh logs"
}

cmd_uninstall() {
    "$LAUNCHCTL" bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
    if [ -f "$PLIST" ]; then
        rm -f "$PLIST"
        say "已卸载并删除 ${PLIST}（日志保留在 ${LOG_DIR}）"
    else
        say "未安装（${PLIST} 不存在）；已尝试 bootout $DOMAIN/$LABEL"
    fi
}

cmd_restart() {
    [ -f "$PLIST" ] || die "尚未安装：bash scripts/launchd_ametrine.sh install --build"
    "$LAUNCHCTL" kickstart -k "$DOMAIN/$LABEL" || die "launchctl kickstart -k 失败；先看 bash scripts/launchd_ametrine.sh status"
    say "已请求优雅重启（kickstart -k）：${DOMAIN}/${LABEL}；稍后用 status 确认 /health"
}

cmd_status() {
    local rc=0
    if [ -f "$PLIST" ]; then
        say "plist: $PLIST"
    else
        say "plist: 未安装（${PLIST}）"; rc=1
    fi
    if "$LAUNCHCTL" print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
        say "launchd: 已加载 $DOMAIN/$LABEL"
    else
        say "launchd: 未加载 $DOMAIN/$LABEL"; rc=1
    fi
    local health code page
    health="$("$CURL" -fsS --max-time 5 "http://${HOST}:${PORT}/health" 2>/dev/null || true)"
    if [ -n "$health" ]; then
        say "health: $health"
    else
        say "health: 无法访问 http://${HOST}:${PORT}/health"; rc=1
    fi
    code="$("$CURL" -s -o /dev/null -w '%{http_code}' --max-time 5 "http://${HOST}:${PORT}/" 2>/dev/null || true)"
    if [ "$code" = "200" ]; then
        say "page: http://${HOST}:${PORT}/ → HTTP 200"
    else
        say "page: http://${HOST}:${PORT}/ → HTTP ${code:-000}"; rc=1
    fi
    return "$rc"
}

cmd_logs() {
    local lines="${1:-80}"
    [ -f "$LOG_FILE" ] || die "没有日志 $LOG_FILE"
    tail -n "$lines" -f "$LOG_FILE"
}

cmd="${1:-help}"
[ $# -gt 0 ] && shift
case "$cmd" in
    install) cmd_install "$@" ;;
    uninstall) cmd_uninstall "$@" ;;
    restart) cmd_restart "$@" ;;
    status) cmd_status "$@" ;;
    logs) cmd_logs "$@" ;;
    plist-path) cmd_plist_path "$@" ;;
    help|-h|--help) usage ;;
    *) die "未知命令：${cmd}（看 bash scripts/launchd_ametrine.sh help）" ;;
esac

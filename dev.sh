#!/bin/bash
# Ametrine 开发环境编排（macOS / Linux / WSL2 通用，兼容系统自带 bash 3.2）。
#
# 用法：
#   ./dev.sh                 启动开发环境（tmux：frontend / backend / database / xinference），已运行则附加上去
#   ./dev.sh up [--no-attach] [--no-browser]   启动；--no-attach 给脚本/无终端环境用
#   ./dev.sh status          查看会话、各服务健康状态、当前推理模式与地址
#   ./dev.sh logs <服务> [行数]   跟踪服务日志（.dev/logs/<服务>.log）：frontend/backend/database/xinference
#   ./dev.sh restart [服务...]    不带参数=重启整个会话；带服务名只重建对应窗口
#   ./dev.sh down            停掉 tmux 会话（数据库服务与容器保持运行，不误杀）
#   ./dev.sh attach          附加到会话
#   ./dev.sh help
#
# 与旧版的差别（都是实际开发里会踩的）：
#  1) 不在启动链里等模型：后端立即就绪，不再因为 Xinference 没装/没起被 wait_for_models 卡住十几分钟。
#     需要等模型时显式 AMETRINE_WAIT_MODELS=1；远端推理模式自动跳过模型等待。
#  2) 跨平台：找得到 macOS 的 open/lsof/sh（不再依赖 Linux 的 fnm/ss/wslview/xdg-open/bash4）。
#     启动会话时记录 dev.sh 指纹；git pull 后再次 ./dev.sh up 若发现脚本变了会自动重建会话，
#     ./dev.sh status 也会提示旧脚本会话。改脚本后不用手动记得 down/up。
#     前端优先用当前 PATH 上的 node/pnpm；仅当 AMETRINE_USE_FNM=1 时才 fnm env && fnm use。
#  3) 依赖按需安装：node_modules/.venv 缺失或锁文件更新时才 pnpm install / uv sync，不再每次启动都装。
#  4) 数据库按需/复用：本机已有 PostgreSQL/Redis/Milvus 就直接复用（不跟原生服务抢 5432/6379 端口）；
#     缺哪个才用 docker compose / docker-compose 起哪个。缺 Docker 时给明确原因，不让窗口干炸。
#  5) 端口预检：后端 :3000 / 前端 :8000 被占时直接指出 pid 与命令，不再让 Vite/uvicorn 抛一行
#     EADDRINUSE 然后窗口消失；Xinference :9997 已在运行时复用现有实例，不重复起第二个。
#  6) 失败可见 + 有日志：每个窗口 remain-on-exit，出错后窗口保留并显示 traceback；同时 tee 到
#     .dev/logs/<服务>.log，可直接 ./dev.sh logs backend 或给别的工具读。
#  7) 去掉 180s 阻塞的 browser 窗口：后台等前端/后端就绪后用 open/wslview/xdg-open 打开，Xinference 已就绪才开它的 UI；
#     AMETRINE_OPEN_BROWSER=0 可关掉。
#  8) 子命令齐全：status / logs / restart [服务] / down / attach / up --no-attach。
#
# 可调环境变量：
#   AMETRINE_DEV_SESSION        tmux 会话名（默认 dev）
#   AMETRINE_OPEN_BROWSER=0     不自动开浏览器
#   AMETRINE_WAIT_MODELS=1      后端启动前等待本地绑定模型就绪（默认不等）
#   AMETRINE_DEV_RELOAD=1       后端开启 uvicorn --reload（默认关闭：改代码不会打断 Build 运行）
#   AMETRINE_USE_FNM=1          前端用 fnm 切 Node（默认沿用 PATH 上的 node）
#   AMETRINE_DEV_DEFAULT_WINDOW attach 后选中的窗口（默认 backend）
#   AMETRINE_PG_PORT / AMETRINE_REDIS_PORT / AMETRINE_MILVUS_PORT   数据库探针端口覆盖
set -uo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
SELF="$ROOT/$(basename "$0")"
SCRIPT_DIR="$ROOT/scripts"
FRONTEND_DIR="$ROOT/apps/frontend"
BACKEND_DIR="$ROOT/apps/backend"
MILVUS_DIR="$ROOT/apps/database"
INFERENCE_DIR="$ROOT/apps/inference"
ENV_FILE="$BACKEND_DIR/.env"
SESSION="${AMETRINE_DEV_SESSION:-dev}"
LOG_DIR="$ROOT/.dev/logs"
PG_PORT="${AMETRINE_PG_PORT:-5432}"
REDIS_PORT="${AMETRINE_REDIS_PORT:-6379}"
MILVUS_PORT="${AMETRINE_MILVUS_PORT:-19530}"
XINFERENCE_PORT="${AMETRINE_XINFERENCE_PORT:-9997}"
BACKEND_PORT="${AMETRINE_BACKEND_PORT:-3000}"
FRONTEND_PORT="${AMETRINE_FRONTEND_PORT:-8000}"
# 子进程（vite 的 /api 代理、ucumber 等）按同一套端口约定走，避免改了端口后各说各话
export AMETRINE_BACKEND_PORT="$BACKEND_PORT" AMETRINE_FRONTEND_PORT="$FRONTEND_PORT"

# shellcheck source=scripts/inference_env.sh
source "$SCRIPT_DIR/inference_env.sh"

# ── 输出与颜色 ────────────────────────────────────────────────────────────
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ]; then
    C_RESET=$'\033[0m'; C_GREEN=$'\033[32m'; C_YELLOW=$'\033[33m'; C_RED=$'\033[31m'; C_DIM=$'\033[2m'; C_BOLD=$'\033[1m'
else
    C_RESET=""; C_GREEN=""; C_YELLOW=""; C_RED=""; C_DIM=""; C_BOLD=""
fi
say() { printf '%s\n' "$*"; }
ok()  { printf '%s✓%s %s\n' "$C_GREEN" "$C_RESET" "$*"; }
warn(){ printf '%s!%s %s\n' "$C_YELLOW" "$C_RESET" "$*"; }
err() { printf '%s✗%s %s\n' "$C_RED" "$C_RESET" "$*" >&2; }
die() { err "$*"; exit 1; }
dim() { printf '%s%s%s\n' "$C_DIM" "$*" "$C_RESET"; }
# 一次性信息窗口（database / 已复用或未安装的 xinference）打印完说明后留在这里，
# 避免 tmux remain-on-exit 把正常结束的窗口标成 dead、被 status 误报。
hold_pane() { while :; do sleep 3600; done; }

# ── 基础工具 ──────────────────────────────────────────────────────────────
usage() {
cat <<'EOF'
Ametrine 开发环境 dev.sh（macOS / Linux / WSL2 通用）

用法：
  ./dev.sh                                  启动开发环境（tmux：frontend / backend / database / xinference）
                                            会话已存在则直接附加
  ./dev.sh up [--no-attach] [--no-browser]  启动；--no-attach 给脚本/无终端环境用
  ./dev.sh status                           会话、各服务健康、当前推理模式与地址
  ./dev.sh logs <服务> [行数]               跟踪日志（frontend/backend/database/xinference）
  ./dev.sh restart [服务...]                不带参数重启整个会话；带服务名只重建对应窗口
  ./dev.sh down                             停掉 tmux 会话（数据库服务/容器保留）
  ./dev.sh attach                           附加到会话
  ./dev.sh help                             本帮助

环境变量：
  AMETRINE_DEV_SESSION=dev         tmux 会话名
  AMETRINE_OPEN_BROWSER=0          不自动开浏览器
  AMETRINE_WAIT_MODELS=1           后端启动前等本地绑定模型就绪（默认不等；远端模式自动跳过）
  AMETRINE_DEV_RELOAD=1            后端开启 --reload（默认关闭，避免 Build 改代码时重启打断会话）
  AMETRINE_USE_FNM=1               前端用 fnm 切 Node（默认用当前 PATH 的 node）
  AMETRINE_DEV_DEFAULT_WINDOW=backend  attach 后选中的窗口
  AMETRINE_PG_PORT / AMETRINE_REDIS_PORT / AMETRINE_MILVUS_PORT   探针端口
EOF
}

shquote() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }

# tcp_ready host port [timeout_s]：0 = 可连接
tcp_ready() {
    python3 -c 'import socket,sys
s=socket.socket(); s.settimeout(float(sys.argv[3]) if len(sys.argv)>3 else 0.8)
try:
    s.connect((sys.argv[1],int(sys.argv[2]))); s.close(); sys.exit(0)
except Exception:
    sys.exit(1)' "$1" "$2" "${3:-1}" 2>/dev/null
}

wait_tcp() {  # host port timeout_s
    local _i=0
    while [ "$_i" -lt "$3" ]; do
        tcp_ready "$1" "$2" && return 0
        sleep 1
        _i=$((_i + 1))
    done
    return 1
}

tmux_session_up() { tmux has-session -t "$SESSION" 2>/dev/null; }
script_hash() {
    if command -v python3 >/dev/null 2>&1; then
        python3 -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$SELF" 2>/dev/null
    elif command -v shasum >/dev/null 2>&1; then
        shasum -a 256 "$SELF" | awk '{print $1}'
    else
        echo unknown
    fi
}
session_script_hash() {
    tmux show-environment -t "$SESSION" AMETRINE_DEV_SCRIPT_HASH 2>/dev/null | sed -n 's/^AMETRINE_DEV_SCRIPT_HASH=//p'
}
require_tmux() { command -v tmux >/dev/null 2>&1 || die "需要安装 tmux（macOS: brew install tmux；Debian/Ubuntu: apt install tmux）"; }
require_python() { command -v python3 >/dev/null 2>&1 || die "需要 python3（健康探针与端口检查用）"; }

# ── 数据库：按需复用 / 拉起 ────────────────────────────────────────────────
compose_cmd() {
    if ! command -v docker >/dev/null 2>&1; then return 1; fi
    if ! docker info >/dev/null 2>&1; then return 1; fi
    if docker compose version >/dev/null 2>&1; then printf 'docker compose'; return 0; fi
    if command -v docker-compose >/dev/null 2>&1; then printf 'docker-compose'; return 0; fi
    return 1
}

ensure_database() {
    local _missing=""
    if tcp_ready 127.0.0.1 "$PG_PORT"; then ok "PostgreSQL 已在运行（127.0.0.1:${PG_PORT}，复用）"; else warn "PostgreSQL 未运行（:${PG_PORT}）"; _missing="$_missing postgres"; fi
    if tcp_ready 127.0.0.1 "$REDIS_PORT"; then ok "Redis 已在运行（127.0.0.1:${REDIS_PORT}，复用）"; else warn "Redis 未运行（:${REDIS_PORT}）"; _missing="$_missing redis"; fi
    if tcp_ready 127.0.0.1 "$MILVUS_PORT"; then ok "Milvus 已在运行（127.0.0.1:${MILVUS_PORT}，复用）"; else warn "Milvus 未运行（:${MILVUS_PORT}）"; _missing="$_missing milvus"; fi

    if [ -z "$_missing" ]; then
        dim "数据库全部就绪（没有启动任何容器）"
        return 0
    fi

    local _compose
    _compose=$(compose_cmd || true)
    if [ -z "$_compose" ]; then
        err "有数据库服务未运行，但 Docker 不可用（缺 docker、docker compose 或守护进程没起）。"
        if [ -d "/Applications/Docker.app" ]; then
            echo "  本机装了 Docker Desktop：先执行 open -a Docker 启动它，就绪后重试本窗口。" >&2
        fi
        if command -v colima >/dev/null 2>&1; then
            echo "  或用 colima：先执行 colima start，再重试本窗口。" >&2
        elif [ ! -d "/Applications/Docker.app" ]; then
            echo "  装 Docker Desktop / colima 后重试；或手动起本机 PostgreSQL/Redis/Milvus。" >&2
        fi
        echo "  缺失：$_missing" >&2
        return 1
    fi

    say "→ 用 $_compose 启动缺失服务：$_missing"
    # shellcheck disable=SC2086
    ( cd "$MILVUS_DIR" && $_compose up -d $_missing )
    local _rc=$?
    if [ "$_rc" -ne 0 ]; then
        err "docker compose 启动失败（退出码 ${_rc}）。"
        echo "  常见原因：5432/6379 被别的实例占用；或仓库 compose 里的镜像拉不到（例如 minio 镜像）。" >&2
        echo "  也可以只起缺失且没冲突的服务，例如：cd apps/database && $_compose up -d milvus" >&2
        return 1
    fi

    local _waited=0
    local _need
    for _need in $_missing; do
        case "$_need" in
            postgres) wait_tcp 127.0.0.1 "$PG_PORT" 60 || { err "PostgreSQL 60s 内没起来"; return 1; } ;;
            redis)    wait_tcp 127.0.0.1 "$REDIS_PORT" 30 || { err "Redis 30s 内没起来"; return 1; } ;;
            milvus)   wait_tcp 127.0.0.1 "$MILVUS_PORT" 90 || { err "Milvus 90s 内没起来"; return 1; } ;;
        esac
        _waited=$((_waited + 1))
    done
    ok "数据库已就绪"
}

# ── 服务运行函数（由 tmux 窗口里的 `dev.sh _run <service>` 调用）────────────
run_frontend() {
    cd "$FRONTEND_DIR" || exit 1
    if [ "${AMETRINE_USE_FNM:-0}" = "1" ] && command -v fnm >/dev/null 2>&1; then
        eval "$(fnm env 2>/dev/null)" || true
        fnm use "${AMETRINE_NODE_VERSION:-25}" || true
    fi
    command -v node >/dev/null 2>&1 || { err "找不到 node（需要 Node ≥20）；或 AMETRINE_USE_FNM=1 用 fnm"; exit 1; }
    command -v pnpm >/dev/null 2>&1 || { err "找不到 pnpm（Node ≥20 自带 corepack enable 或 npm i -g pnpm）"; exit 1; }
    local _stamp="node_modules/.modules.yaml"
    if [ ! -d node_modules ] || [ ! -f "$_stamp" ] || [ pnpm-lock.yaml -nt "$_stamp" ] || [ package.json -nt "$_stamp" ]; then
        say "→ 前端依赖安装/更新：pnpm install"
        pnpm install || { err "pnpm install 失败"; exit 1; }
    fi
    say "→ 前端 dev http://127.0.0.1:$FRONTEND_PORT （/api 代理到 :${BACKEND_PORT}）"
    FORCE_COLOR=1 exec pnpm exec vite --port "$FRONTEND_PORT" --host 127.0.0.1
}

run_backend() {
    cd "$BACKEND_DIR" || exit 1
    [ -f .env ] || { err "缺少 apps/backend/.env：先 cp apps/backend/.env.example apps/backend/.env 并按说明填值"; exit 1; }
    if [ ! -x .venv/bin/uvicorn ]; then
        command -v uv >/dev/null 2>&1 || { err "缺 apps/backend/.venv 且找不到 uv：先 cd apps/backend && uv sync"; exit 1; }
        say "→ 首次启动：uv sync"
        uv sync || { err "uv sync 失败"; exit 1; }
    fi
    if ! wait_tcp 127.0.0.1 "$PG_PORT" 25; then
        warn "PostgreSQL :$PG_PORT 还没就绪（database 窗口在启动它），后端先启动；/health 会显示真实状态"
    fi
    if [ "${AMETRINE_WAIT_MODELS:-0}" = "1" ]; then
        if bash "$SCRIPT_DIR/wait_for_models.sh"; then
            ok "本地模型已就绪"
        else
            warn "模型未全部就绪，后端仍会启动；/api/chat 等推理接口会报 503"
        fi
    fi
    if [ "${AMETRINE_DEV_RELOAD:-0}" = "1" ]; then
        say "→ 后端 http://127.0.0.1:$BACKEND_PORT （文档 /docs；自动 reload）"
        PYTHONUNBUFFERED=1 exec .venv/bin/uvicorn main:app \
            --host 127.0.0.1 --port "$BACKEND_PORT" \
            --reload --timeout-graceful-shutdown 10
    else
        say "→ 后端 http://127.0.0.1:$BACKEND_PORT （文档 /docs；无自动 reload，改后端后执行 ./dev.sh restart backend；AMETRINE_DEV_RELOAD=1 可开启）"
        PYTHONUNBUFFERED=1 exec .venv/bin/uvicorn main:app \
            --host 127.0.0.1 --port "$BACKEND_PORT" \
            --timeout-graceful-shutdown 10
    fi
}

run_database() {
    ensure_database || true
    echo
    say "PostgreSQL :$PG_PORT   Redis :$REDIS_PORT   Milvus :$MILVUS_PORT"
    dim "本窗口只负责把数据库拉起来并报告状态；数据库不会随 dev.sh down 停止。"
    dim "改了数据库配置后：./dev.sh restart database"
    hold_pane
}

run_xinference() {
    local _code _mode=""
    if [ -x "$BACKEND_DIR/.venv/bin/python" ]; then
        _mode=$("$BACKEND_DIR/.venv/bin/python" "$SCRIPT_DIR/bound_models.py" --mode 2>/dev/null | tail -1)
    fi
    if [ "$_mode" = "remote" ]; then
        ok "当前推理模式为远端（remote），不启动本地 Xinference"
        dim "切回本地模式后执行：./dev.sh restart xinference"
        hold_pane
        return 0
    fi
    _code=$(http_code "http://127.0.0.1:$XINFERENCE_PORT/")
    if [ "$_code" != "000" ] && [ "$_code" -lt 500 ] 2>/dev/null; then
        ok "Xinference 已在运行 http://127.0.0.1:${XINFERENCE_PORT}（复用现有实例，未重复启动）"
        dim "要重启它：先停掉现有进程，再 ./dev.sh restart xinference"
        hold_pane
        return 0
    fi
    if [ -x "$INFERENCE_DIR/.venv/bin/xinference-local" ]; then
        say "→ 启动 Xinference（独立推理环境 apps/inference/.venv）"
        bash "$SCRIPT_DIR/start_inference.sh"
        return $?
    fi
    warn "本机还没有 Xinference 独立推理环境（apps/inference/.venv 不存在）。"
    echo "  要用本地模型：先跑一次 bash scripts/setup_inference_env.sh，再 ./dev.sh restart xinference"
    echo "  暂时不用本地模型：在管理台 → 模型推理 → 远端模式 接 OpenAI 兼容 Provider；前端/后端不受影响。"
    dim "这个窗口保留说明；装好后按 ./dev.sh restart xinference 重新检查。"
    hold_pane
    return 0
}

run_service() {
    case "$1" in
        frontend)   run_frontend ;;
        backend)    run_backend ;;
        database)   run_database ;;
        xinference) run_xinference ;;
        *) err "未知服务：$1"; return 2 ;;
    esac
}

_run() {
    local _service="${1:-}"
    mkdir -p "$LOG_DIR"
    local _log="$LOG_DIR/$_service.log"
    printf '===== %s · %s =====\n' "$_service" "$(date '+%Y-%m-%d %H:%M:%S')" > "$_log"
    set -o pipefail
    run_service "$_service" 2>&1 | tee -a "$_log"
    exit $?
}

# ── 预检 ──────────────────────────────────────────────────────────────────
preflight() {
    require_tmux
    require_python
    local _f
    for _f in inference_env.sh start_inference.sh wait_for_models.sh wait_for_service.sh bound_models.py; do
        [ -e "$SCRIPT_DIR/$_f" ] || die "缺少 $SCRIPT_DIR/$_f —— 它是启动链的一环；如果本地存在但不在这里：git add scripts/$_f"
    done
    [ -f "$ENV_FILE" ] || die "缺少 apps/backend/.env：先 cp apps/backend/.env.example apps/backend/.env，并按里面的说明填 SECRET_KEY / POSTGRE_ADDR / 模型 id"
    command -v node >/dev/null 2>&1 || die "找不到 node（需要 Node ≥20；或设置 AMETRINE_USE_FNM=1 使用 fnm）"
    command -v pnpm >/dev/null 2>&1 || die "找不到 pnpm（Node ≥20；先安装 pnpm 或 corepack enable && corepack prepare pnpm@latest --activate）"
    if [ ! -x "$BACKEND_DIR/.venv/bin/uvicorn" ] && ! command -v uv >/dev/null 2>&1; then
        die "缺 apps/backend/.venv 且找不到 uv：先 cd apps/backend && uv sync"
    fi
}

check_port_free() {  # port label
    local _port="$1" _label="$2" _holder _hp
    if tcp_ready 127.0.0.1 "$_port"; then
        _holder=$(port_holder "$_port")
        _hp=$(printf '%s' "$_holder" | sed -nE 's/.*pid=([0-9]+).*/\1/p')
        err "$_label 端口 $_port 已被占用：${_holder:-未知进程}"
        if [ -n "$_hp" ]; then
            echo "  先停掉占用它的进程（pid ${_hp}），再执行 ./dev.sh up" >&2
        else
            echo "  先停掉占用它的进程，再执行 ./dev.sh up" >&2
        fi
        exit 1
    fi
}

preflight_ports() {
    check_port_free "$BACKEND_PORT" "后端"
    check_port_free "$FRONTEND_PORT" "前端"
}

# ── tmux 窗口 ─────────────────────────────────────────────────────────────
send_window_cmd() {  # window service dir
    local _win="$1" _svc="$2" _dir="$3" _cmd
    _cmd="cd $(shquote "$_dir") && bash $(shquote "$SELF") _run $_svc"
    tmux send-keys -t "$SESSION:$_win" -l "$_cmd"
    tmux send-keys -t "$SESSION:$_win" Enter
}

start_window() {  # window service dir
    local _win="$1" _svc="$2" _dir="$3"
    tmux new-window -d -t "$SESSION" -n "$_win"
    tmux set-option -w -t "$SESSION:$_win" remain-on-exit on >/dev/null 2>&1 || true
    send_window_cmd "$_win" "$_svc" "$_dir"
}

print_banner() {
    echo
    printf '%sAmetrine 开发环境已启动%s（tmux 会话：%s）\n' "$C_BOLD" "$C_RESET" "$SESSION"
    printf '  前端      http://127.0.0.1:%s\n' "$FRONTEND_PORT"
    printf '  后端文档  http://127.0.0.1:%s/docs\n' "$BACKEND_PORT"
    printf '  模型管理  http://127.0.0.1:%s/admin/inference\n' "$FRONTEND_PORT"
    printf '  窗口      %s\n' "$(tmux list-windows -t "$SESSION" -F '#{window_name}' 2>/dev/null | tr '\n' ' ')"
    printf '  日志      .dev/logs/<服务>.log   （./dev.sh logs backend）\n'
    dim "子命令：./dev.sh status | logs <服务> | restart [服务] | down | attach"
    echo
}

open_browser_async() {
    [ "${AMETRINE_OPEN_BROWSER:-1}" = "0" ] && return 0
    local _opener=""
    if command -v open >/dev/null 2>&1; then _opener="open"
    elif command -v wslview >/dev/null 2>&1; then _opener="wslview"
    elif command -v xdg-open >/dev/null 2>&1; then _opener="xdg-open"
    fi
    if [ -z "$_opener" ]; then
        dim "未找到浏览器打开命令（open/wslview/xdg-open），请手动打开上面的地址。"
        return 0
    fi
    (
        _i=0
        while [ "$_i" -lt 60 ]; do
            _b=$(http_code "http://127.0.0.1:$BACKEND_PORT/health")
            _f=$(http_code "http://127.0.0.1:$FRONTEND_PORT/")
            if [ "$_b" != "000" ] && [ "$_f" != "000" ]; then break; fi
            _i=$((_i + 1)); sleep 1
        done
        "$_opener" "http://127.0.0.1:$FRONTEND_PORT/" >/dev/null 2>&1 || true
        "$_opener" "http://127.0.0.1:$BACKEND_PORT/docs" >/dev/null 2>&1 || true
        _x=$(http_code "http://127.0.0.1:$XINFERENCE_PORT/")
        if [ "$_x" != "000" ] && [ "$_x" -lt 500 ] 2>/dev/null; then
            "$_opener" "http://127.0.0.1:$XINFERENCE_PORT/ui/" >/dev/null 2>&1 || true
        fi
    ) >/dev/null 2>&1 &
}

# ── 子命令 ────────────────────────────────────────────────────────────────
cmd_up() {
    local _attach=1
    while [ $# -gt 0 ]; do
        case "$1" in
            --no-attach|-d) _attach=0 ;;
            --no-browser) export AMETRINE_OPEN_BROWSER=0 ;;
            -h|--help) usage; exit 0 ;;
            *) err "up 未知参数：$1"; usage; exit 2 ;;
        esac
        shift
    done
    require_tmux
    if tmux_session_up; then
        if [ "$(session_script_hash)" != "$(script_hash)" ]; then
            warn "dev.sh 已更新，运行中的会话仍使用旧脚本；正在重启会话加载最新脚本…"
            tmux kill-session -t "$SESSION"
        else
            say "tmux 会话 '$SESSION' 已在运行。"
            cmd_status || true
            if [ "$_attach" = "1" ]; then tmux attach -t "$SESSION"; fi
            return 0
        fi
    fi
    preflight
    preflight_ports
    mkdir -p "$LOG_DIR"

    tmux new-session -d -s "$SESSION" -n frontend
    # 记录启动时的脚本指纹：git pull 后再次运行 ./dev.sh up 会检测到变化并自动重建会话。
    tmux set-environment -t "$SESSION" AMETRINE_DEV_SCRIPT_HASH "$(script_hash)" >/dev/null 2>&1 || true
    tmux set-option -w -t "$SESSION:frontend" remain-on-exit on >/dev/null 2>&1 || true
    send_window_cmd frontend frontend "$FRONTEND_DIR"
    start_window backend backend "$BACKEND_DIR"
    start_window database database "$ROOT"
    start_window xinference xinference "$ROOT"
    tmux select-window -t "$SESSION:${AMETRINE_DEV_DEFAULT_WINDOW:-backend}" >/dev/null 2>&1 || true

    print_banner
    if [ "$_attach" = "1" ]; then
        open_browser_async
        tmux attach -t "$SESSION"
    else
        say "已启动（未附加）。附加：tmux attach -t $SESSION"
    fi
}

cmd_attach() {
    require_tmux
    tmux_session_up || die "tmux 会话 '$SESSION' 没在运行；先 ./dev.sh up"
    tmux attach -t "$SESSION"
}

cmd_down() {
    require_tmux
    if ! tmux_session_up; then
        say "tmux 会话 '$SESSION' 本来就没在运行。"
        return 0
    fi
    tmux kill-session -t "$SESSION"
    ok "已停止 tmux 会话 '$SESSION'（数据库服务/容器保持运行）"
}

cmd_restart() {
    require_tmux
    if ! tmux_session_up; then
        say "会话不存在，直接启动。"
        cmd_up
        return 0
    fi
    if [ $# -eq 0 ]; then
        tmux kill-session -t "$SESSION"
        say "已停止旧会话，重新启动…"
        cmd_up
        return 0
    fi
    local _svc _win _dir _run _rc=0
    for _svc in "$@"; do
        case "$_svc" in
            frontend) _win=frontend; _run=frontend; _dir="$FRONTEND_DIR" ;;
            backend)  _win=backend;  _run=backend;  _dir="$BACKEND_DIR" ;;
            database|db) _win=database; _run=database; _dir="$ROOT" ;;
            xinference) _win=xinference; _run=xinference; _dir="$ROOT" ;;
            *) err "未知服务：${_svc}（可选 frontend | backend | database | xinference）"; _rc=2; continue ;;
        esac
        tmux kill-window -t "$SESSION:$_win" 2>/dev/null || true
        start_window "$_win" "$_run" "$_dir"
        ok "已重启 ${_svc}（./dev.sh logs $_svc 查看）"
    done
    return $_rc
}

status_row() {  # state(ok|bad|dim) label detail
    case "$1" in
        ok)  printf '  %s✓%s %-12s %s\n' "$C_GREEN" "$C_RESET" "$2" "$3" ;;
        bad) printf '  %s✗%s %-12s %s\n' "$C_RED" "$C_RESET" "$2" "$3" ;;
        *)   printf '  %s·%s %-12s %s\n' "$C_DIM" "$C_RESET" "$2" "$3" ;;
    esac
}

cmd_status() {
    local _rc=0
    echo "${C_BOLD}== 会话 ==${C_RESET}"
    if tmux_session_up; then
        local _wins _dead="" _line _name _deadflag
        _wins=$(tmux list-windows -t "$SESSION" -F '#{window_name}:#{pane_dead}' 2>/dev/null)
        while IFS= read -r _line; do
            [ -z "$_line" ] && continue
            _name=${_line%%:*}; _deadflag=${_line##*:}
            [ "$_deadflag" = "1" ] && _dead="$_dead $_name"
        done <<EOF
$_wins
EOF
        status_row ok "tmux" "会话 '$SESSION' 运行中（窗口：$(printf '%s' "$_wins" | cut -d: -f1 | tr '\n' ' ')）"
        if [ "$(session_script_hash)" != "$(script_hash)" ]; then
            warn "dev.sh 已更新：运行中的窗口仍使用旧脚本，执行 ./dev.sh up 或 ./dev.sh restart 加载最新脚本"
            _rc=1
        fi
        if [ -n "$_dead" ]; then
            warn "有窗口进程已退出：$_dead —— ./dev.sh logs <服务> 或 ./dev.sh restart <服务>"
            _rc=1
        fi
    else
        status_row bad "tmux" "会话 '$SESSION' 未运行（./dev.sh up 启动）"
        _rc=1
    fi

    echo "${C_BOLD}== 服务 ==${C_RESET}"
    if tcp_ready 127.0.0.1 "$PG_PORT"; then status_row ok "PostgreSQL" "127.0.0.1:$PG_PORT"; else status_row bad "PostgreSQL" "未运行（:${PG_PORT}）"; _rc=1; fi
    if tcp_ready 127.0.0.1 "$REDIS_PORT"; then status_row ok "Redis" "127.0.0.1:$REDIS_PORT"; else status_row bad "Redis" "未运行（:${REDIS_PORT}）"; _rc=1; fi
    if tcp_ready 127.0.0.1 "$MILVUS_PORT"; then status_row ok "Milvus" "127.0.0.1:$MILVUS_PORT （UI :9091）"; else status_row bad "Milvus" "未运行（:${MILVUS_PORT}）"; _rc=1; fi

    local _code
    _code=$(http_code "http://127.0.0.1:$BACKEND_PORT/health")
    if [ "$_code" = "200" ]; then
        status_row ok "后端" "http://127.0.0.1:$BACKEND_PORT/health → 200"
    elif [ "$_code" = "000" ]; then
        status_row bad "后端" "无应答（:${BACKEND_PORT}）"; _rc=1
    else
        status_row bad "后端" "http://127.0.0.1:$BACKEND_PORT/health → HTTP $_code"; _rc=1
    fi
    _code=$(http_code "http://127.0.0.1:$FRONTEND_PORT/")
    if [ "$_code" != "000" ] && [ "$_code" -lt 500 ] 2>/dev/null; then
        status_row ok "前端" "http://127.0.0.1:$FRONTEND_PORT/ → HTTP $_code"
    else
        status_row bad "前端" "http://127.0.0.1:$FRONTEND_PORT/ → HTTP $_code"; _rc=1
    fi
    local _py="$BACKEND_DIR/.venv/bin/python" _mode=""
    if [ -x "$_py" ] && tcp_ready 127.0.0.1 "$PG_PORT"; then
        _mode=$("$_py" "$SCRIPT_DIR/bound_models.py" --mode 2>/dev/null | tail -1)
    fi

    _code=$(http_code "http://127.0.0.1:$XINFERENCE_PORT/")
    if [ "$_code" != "000" ] && [ "$_code" -lt 500 ] 2>/dev/null; then
        status_row ok "Xinference" "http://127.0.0.1:$XINFERENCE_PORT/ → HTTP $_code"
    elif [ "$_mode" = "remote" ]; then
        status_row dim "Xinference" "远端模式不启动本地 Xinference（切回本地后 ./dev.sh restart xinference）"
    else
        status_row dim "Xinference" "未运行（可选：bash scripts/setup_inference_env.sh；或使用远端推理模式）"
    fi

    if [ -x "$_py" ] && tcp_ready 127.0.0.1 "$PG_PORT"; then
        if [ -n "$_mode" ]; then
            say "  推理模式：${_mode}（local=本地 Xinference，remote=远端 Provider）"
        else
            say "  推理模式：未知（PostgreSQL 未就绪，或后端依赖尚未就绪）"
        fi
    fi
    echo
    say "  前端 http://127.0.0.1:$FRONTEND_PORT · 文档 http://127.0.0.1:$BACKEND_PORT/docs · 模型管理 http://127.0.0.1:$FRONTEND_PORT/admin/inference"
    return $_rc
}

cmd_logs() {
    local _svc="${1:-}" _lines="${2:-80}"
    case "$_svc" in
        db) _svc=database ;;
        xi) _svc=xinference ;;
    esac
    if [ -z "$_svc" ] || [ "$_svc" = "list" ]; then
        say "可跟踪的服务：frontend | backend | database | xinference"
        if [ -d "$LOG_DIR" ]; then
            say "已有日志（${LOG_DIR}）："
            ls -1 "$LOG_DIR" 2>/dev/null | sed 's/\.log$//' | sed 's/^/  /'
        fi
        return 0
    fi
    local _file="$LOG_DIR/$_svc.log"
    [ -f "$_file" ] || die "没有日志 ${_file}（服务还没启动过，或名字不对；./dev.sh logs 看列表）"
    tail -n "$_lines" -f "$_file"
}

# ── 入口 ──────────────────────────────────────────────────────────────────
_cmd="${1:-up}"
[ $# -gt 0 ] && shift
case "$_cmd" in
    up|start)      cmd_up "$@" ;;
    down|stop)     cmd_down "$@" ;;
    restart)       cmd_restart "$@" ;;
    status|st)     cmd_status "$@" ;;
    logs|log)      cmd_logs "$@" ;;
    attach|a)      cmd_attach "$@" ;;
    help|-h|--help) usage ;;
    _run)          _run "$@" ;;
    *)             err "未知命令：$_cmd"; echo; usage; exit 2 ;;
esac

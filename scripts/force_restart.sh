#!/bin/bash
# 强制清理 + 启动 (解决 PID 文件失活 + 端口占着起不来的状态)
#
# ⚠️ **只杀「像自己人」的进程** (2026-11-16 复查):
#   原来这里是 `ps -ef | grep uvicorn | ... | sudo kill -9` ⇒
#   **机器上任何一个 uvicorn 进程都被 kill -9 掉** —— 别人的服务、别的项目
#   的服务, 一律陪葬 ⇒ 误杀比服务起不来更贵。
#   跟 start.sh 的 `kill_port_holder` 一个规矩 (2026-11-11 立的那条):
#   端口上占着的**不是本服务** ⇒ **不杀**, 如实报出来让人看。
#   认得出来的判据: cmdline 里有 `server.main` / `uvicorn`, 且
#   (路径里带本仓库, 或者就是本仓库起的那一个)。
#
# ⚠️ **先软后硬**: 先 SIGTERM 给它机会自己退, 还不退才 SIGKILL
#   ⇒ 少一半「半路被杀 ⇒ SQLite 写坏」的场面。

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_ROOT"

PORT="${PORT:-8000}"
PID_FILE="$PROJECT_ROOT/logs/server.pid"

log()  { echo "==> $*"; }
warn() { echo "⚠️  $*" >&2; }
die()  { echo "✗ $*" >&2; exit 1; }

# 是不是「像自己人」的服务进程?
#   ① cmdline 里有 uvicorn / server.main;
#   ② 而且 cmdline 或 cwd 指着**本仓库** ⇒ 别人的 uvicorn 一律不算。
is_our_server() {
    local pid=$1 cl cwd
    [ -r "/proc/$pid/cmdline" ] || return 1
    cl="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
    case "$cl" in
        *uvicorn*|*server.main*) ;;
        *) return 1 ;;
    esac
    case "$cl" in
        *"$PROJECT_ROOT"*) return 0 ;;
    esac
    cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
    case "$cwd" in
        "$PROJECT_ROOT"*) return 0 ;;
    esac
    return 1
}

# 软杀 → 等 → 硬杀
kill_pids() {
    local p
    for p in $1; do
        [ -n "$p" ] || continue
        [ "$p" = "$$" ] && continue
        if ! kill -0 "$p" 2>/dev/null; then
            continue
        fi
        if ! is_our_server "$p"; then
            warn "   PID $p 不是本服务 ⇒ **不杀** (cmdline: $(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | cut -c1-120))"
            continue
        fi
        echo "   停 $p (SIGTERM) ..."
        kill "$p" 2>/dev/null || true
        for _ in 1 2 3 4 5 6 7 8 9 10; do
            kill -0 "$p" 2>/dev/null || break
            sleep 0.5
        done
        if kill -0 "$p" 2>/dev/null; then
            warn "   $p 没退 ⇒ SIGKILL"
            kill -9 "$p" 2>/dev/null || true
        fi
        echo "   killed $p"
    done
}

port_holder_pid() {
    ss -tlnp 2>/dev/null | grep ":$PORT " | grep -oP 'pid=\K[0-9]+' | head -1
}

echo "==> 1. 找本服务的 uvicorn 进程"
PIDS=$(pgrep -f "uvicorn" 2>/dev/null | tr '\n' ' ' || true)
OURS=""
for p in $PIDS; do
    if is_our_server "$p"; then
        OURS="$OURS $p"
    fi
done
echo "   本服务的 PID:${OURS:- （无）}"
if [ -n "$OURS" ]; then
    for p in $PIDS; do
        is_our_server "$p" || echo "   (PID $p 也是 uvicorn, 但不是本服务 ⇒ 不动它)"
    done
fi

echo ""
echo "==> 2. 停掉它们"
[ -n "$OURS" ] && kill_pids "$OURS" || echo "   没有要停的"
sleep 1

echo ""
echo "==> 3. 端口 $PORT 上还有谁?"
HOLDER="$(port_holder_pid || true)"
if [ -n "$HOLDER" ]; then
    if is_our_server "$HOLDER"; then
        warn "   端口 $PORT 被本服务的旧进程 $HOLDER 占着 ⇒ 杀掉"
        kill_pids "$HOLDER"
    else
        warn "   ✗ 端口 $PORT 被 PID $HOLDER 占着, 但**不是本服务** ⇒ 不杀"
        warn "     (cmdline: $(tr '\0' ' ' < "/proc/$HOLDER/cmdline" 2>/dev/null | cut -c1-120))"
        warn "     ⇒ 请先处理占用者(或者 PORT=<别的端口>), 再起服务。"
        exit 1
    fi
fi
sleep 1

echo ""
echo "==> 4. 清 PID 文件 + 复查端口"
if [ -f "$PID_FILE" ]; then
    mv -f "$PID_FILE" "$PID_FILE.stale-$(date +%Y%m%d-%H%M%S)" 2>/dev/null \
        || rm -f "$PID_FILE" 2>/dev/null || true
    echo "   旧 PID 文件挪走了 (没删 —— 留着备查)"
fi
HOLDER="$(port_holder_pid || true)"
if [ -n "$HOLDER" ]; then
    echo "   ✗ 端口 $PORT 还被占: $HOLDER"
    ps -p "$HOLDER" -o pid,cmd 2>/dev/null | head -3 || true
    exit 1
fi
echo "   ✓ 端口 $PORT 干净"

echo ""
echo "==> 5. 启动新服务"
PORT="$PORT" bash start.sh start

echo ""
echo "==> 6. 验证"
sleep 2
curl -s --noproxy '*' "http://127.0.0.1:$PORT/api/health" || echo "   (健康检查没通 —— 看 logs/)"
echo ""

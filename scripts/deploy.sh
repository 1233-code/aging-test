#!/bin/bash
# 工厂部署脚本 - 在被测设备 (全志 A527) 上一次到位
# 用法: sudo bash scripts/deploy.sh
#       sudo bash scripts/deploy.sh --offline   # 不联网(板子没外网时用)
#
# 流程:
#   1. apt 装系统工具 (stress-ng, glmark2-es2-wayland, fio, ...)
#   2. 建 Python venv + 装 requirements
#   3. 装桌面图标到 ~/Desktop/ (gsettings 单击启动)
#   4. 健康检查 (Python 依赖导入 + 服务可达)

set -e
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"
cd "$PROJECT_ROOT"

OFFLINE=0
for arg in "$@"; do
    case "$arg" in
        --offline) OFFLINE=1 ;;
        *) echo "未知参数: $arg" >&2; exit 2 ;;
    esac
done

if [ "$EUID" -ne 0 ]; then
    echo "请用 root 跑: sudo bash $0"
    exit 1
fi

log() { echo "==> $*"; }
warn() { echo "⚠  $*"; }
ok()   { echo "✓  $*"; }
# ⚠️ **die 必须有**(2026-11-16 复查): 下面有四处 `die "…"` 用来在关键步骤
#   失败时**停下来并说清楚为什么** —— 但这个脚本**从来没定义过 die**!
#   ⇒ bash 报 `die: command not found`(退出码 127) ⇒ **真正的原因整条丢失**:
#     现场只看到「部署脚本本身坏了」, 排查方向直接被带偏
#     (wheel 仓不全 / pip 装不上 / Python 依赖导入失败, 全都长一个样)。
#   ⇒ 定义它: 打一行到 stderr, 然后以非 0 退出。
die() { echo "✗ $*" >&2; exit 1; }

# ─── 1. 系统依赖 ───
log "1/4 系统依赖"
if [ "$OFFLINE" = "1" ]; then
    warn "--offline: 不联网装 —— 下面只**检查**缺什么"
else
    # ⚠️ **apt 的失败不许被管道吞掉** (2026-11-16 复查):
    #   原来 `apt-get install ... 2>&1 | tail -3` ⇒ 管道的退出码是 **tail 的**
    #   ⇒ apt 装失败(断网 / 源不通 / 包名不存在)也一样打印「apt 装好」⇒
    #   后面才发现工具缺了, 已经晚了。
    # 现在: 输出落日志, 退出码单独看。
    APT_LOG=/tmp/aging-deploy-apt.log
    if ! apt-get update -qq > "$APT_LOG" 2>&1; then
        warn "apt-get update 失败 —— 板子可能没外网"
        warn "  详细: $APT_LOG (最后几行)"
        tail -3 "$APT_LOG" || true
        warn "  ⇒ 没外网就用 --offline (只装已有镜像里带的东西)"
        exit 1
    fi
    if ! apt-get install -y \
        python3 python3-pip python3-venv \
        stress-ng \
        glmark2-es2-wayland \
        fio \
        memtester \
        ethtool \
        iputils-ping \
        busybox \
        usbutils \
        iw rfkill wireless-tools wpasupplicant \
        network-manager \
        libgpiod-tools \
        x11-xserver-utils \
        fonts-wqy-zenhei \
        alsa-utils \
        pciutils \
        curl \
        xdg-utils \
        > "$APT_LOG" 2>&1; then
        warn "apt-get install 失败 —— 看 $APT_LOG"
        tail -5 "$APT_LOG" || true
        exit 1
    fi
    tail -3 "$APT_LOG" || true
    ok "apt 装好"
fi

# ─── 1b. chromium: **不装 chromium-browser** ───
#
# ⚠️ Ubuntu 20.04 的 `chromium-browser` 是个 **snap 空壳** —— apt 装它会
#   拉进 snapd, 而 snapd 在产线板子上装不了真 chromium ⇒ 结果是「装上了」
#   但**没有能用的 chromium** ⇒ 报告 PDF 导不出来。
#   ⇒ 打包脚本从来不碰它; 出货镜像**自带** chromium (2026-11-05 实测过)。
#   这里只**查**, 查不到就把后果说清楚 (别让人以为报告能出)。
CHROME=""
for c in chromium chromium-browser google-chrome google-chrome-stable; do
    if command -v "$c" >/dev/null 2>&1; then CHROME="$(command -v "$c")"; break; fi
done
if [ -n "$CHROME" ]; then
    ok "chromium 就位: $CHROME (报告 PDF 靠它导出)"
else
    warn "⚠️  没找到 chromium —— **报告 PDF 导不出来**(测试本身照常能跑)"
    warn "    出货镜像自带 chromium ⇒ 请确认这台板子用的是出货镜像"
    warn "    (别装 focal 的 chromium-browser: 那是 snap 空壳, 装了也用不了)"
fi

# ─── 2. Python venv + 依赖 ───
log "2/4 Python venv + pip"
if [ ! -d ".venv" ]; then
    python3 -m venv .venv
fi
if [ "$OFFLINE" = "1" ]; then
    # ⚠️ 离线 ⇒ **不许**去 pip 源上拉 (§11.7 产线不许依赖公网)。
    #   有 wheel 仓就用它; 没有就说清楚「缺什么」, 别装一半。
    WHEELHOUSE=""
    for d in "$PROJECT_ROOT/build/wheels" "$PROJECT_ROOT/wheels"; do
        [ -d "$d" ] && { WHEELHOUSE="$d"; break; }
    done
    if [ -n "$WHEELHOUSE" ]; then
        .venv/bin/pip install -q --no-index --find-links="$WHEELHOUSE" \
            -r requirements.txt \
            || die "离线装依赖失败 —— wheel 仓 $WHEELHOUSE 不全"
        ok "Python 依赖就位 (离线, 来自 $WHEELHOUSE)"
    else
        warn "⚠️  --offline 且本机没有 wheel 仓 ⇒ **没法装 python 依赖**"
        warn "    (板子上必须已有 .venv, 或者把 wheel 仓拷过来再跑一次)"
        die "缺 wheel 仓: 期望 build/wheels/ 或 wheels/"
    fi
else
    .venv/bin/pip install -q --upgrade pip
    .venv/bin/pip install -q -r requirements.txt \
        || die "pip 装依赖失败 —— 看上面的报错"
    ok "Python 依赖就位"
fi

# ─── 3. 桌面图标 ───
log "3/4 桌面图标"
# ⚠️ **Exec 要改写成本机路径** (2026-11-16 复查):
#   仓库里那份 .desktop 的 Exec 写的是**开发机上的绝对路径**
#   (/home/User/.claude/aging-test/start.sh) ⇒ 原样拷到板子上 ⇒ 工人点图标
#   **一点反应都没有**(那个路径在板子上不存在)。
#   ⇒ 装的时候按本机的 start.sh 路径改写 Exec。
DESKTOP_SRC="$PROJECT_ROOT/openclaw-aging-test.desktop"
DESKTOP_DIR=$(xdg-user-dir DESKTOP 2>/dev/null || echo "/root/Desktop")
mkdir -p "$DESKTOP_DIR"
sed "s|^Exec=.*|Exec=$PROJECT_ROOT/start.sh start|" "$DESKTOP_SRC" \
    > "$DESKTOP_DIR/openclaw-aging-test.desktop"
chmod +x "$DESKTOP_DIR/openclaw-aging-test.desktop"

APPS_DIR="$HOME/.local/share/applications"
mkdir -p "$APPS_DIR"
sed "s|^Exec=.*|Exec=$PROJECT_ROOT/start.sh start|" "$DESKTOP_SRC" \
    > "$APPS_DIR/openclaw-aging-test.desktop"
chmod +x "$APPS_DIR/openclaw-aging-test.desktop"

if command -v gio > /dev/null; then
    gio set "$DESKTOP_DIR/openclaw-aging-test.desktop" \
        "metadata::trusted" true 2>/dev/null || true
    ok "桌面图标已注册 ($DESKTOP_DIR/)"
else
    ok "桌面图标已复制 (无 gio, 可能需要手动确认)"
fi

# 应用菜单刷新
if command -v update-desktop-database > /dev/null; then
    update-desktop-database "$APPS_DIR" 2>/dev/null || true
fi

# 单击启动设置 (可选, gsettings 全局设置, 不只本图标)
if [ "${ENABLE_SINGLE_CLICK:-0}" = "1" ] && command -v gsettings > /dev/null; then
    gsettings set org.gnome.desktop.interface gtk-single-click true 2>/dev/null || true
    ok "已启用单击启动 (gsettings)"
fi

# ─── 4. 试用服务 (sanity check) ───
log "4/4 健康检查"
# ⚠️ 依赖没装齐 ⇒ 服务**起不来** ⇒ 工人看到的是「点了没反应」。
#   原来这里只 warn 一句就往下走 ⇒ 部署「成功」了, 板子上却用不了。
#   现在: 说清缺哪个, 并且**不**把这次部署当成成功。
if .venv/bin/python -c "import fastapi, uvicorn, aiosqlite, yaml, jinja2, pydantic" 2>/dev/null; then
    ok "Python 依赖导入 OK"
else
    MISSING="$(.venv/bin/python - <<'PY' 2>/dev/null
mods = ["fastapi", "uvicorn", "aiosqlite", "yaml", "jinja2", "pydantic"]
miss = []
for m in mods:
    try:
        __import__(m)
    except Exception:
        miss.append(m)
print(" ".join(miss))
PY
)"
    die "Python 依赖导入失败 (缺: ${MISSING:-?}) ⇒ **服务起不来**
   ⇒ 联网时重跑本脚本; 离线时用 --offline 并准备好 wheel 仓"
fi

echo ""
echo "=========================================="
echo "  部署完成 ✓"
echo "=========================================="
echo ""
echo "  操作:"
echo "    1. 桌面单击「工厂老化测试」图标 (或双击)"
echo "    2. 浏览器自动打开 http://localhost:8000"
echo "    3. 勾选测试项 → 点「开始测试」"
echo ""
echo "  CLI 控制:"
echo "    bash start.sh {start|stop|restart|status}"
echo ""
if [ "${ENABLE_SINGLE_CLICK:-0}" != "1" ]; then
    echo "  提示: 想启用单击启动, 重跑: sudo ENABLE_SINGLE_CLICK=1 bash scripts/deploy.sh"
fi

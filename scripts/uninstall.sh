#!/bin/bash
# 卸载老化测试 —— **删掉应用, 留下报告** (2026-11-13)
#
# 用法:
#   sudo /usr/local/sbin/aging-test-uninstall            # 交互确认 (有 tty 时, 按 y 就行)
#   sudo /usr/local/sbin/aging-test-uninstall --check    # **只检查, 什么都不删**
#   sudo /usr/local/sbin/aging-test-uninstall --yes      # 不问, 直接删
#
# 干什么:
#   ① 停服务 (只停**自己**的那个进程 —— 认 pid 文件 + 核对命令行)
#   ② dpkg --purge aging-test (代码 / wheels / deps / 桌面图标 / 配置 /
#      **自己铺出去的 27 个工具包的文件** —— 后者由 postrm 按「两条证据」收)
#   ③ 收尾: .venv 残留 / 数据目录里除 reports/ 以外的一切 / 每个用户的
#      桌面图标 / 自己那条 sudoers 规则 / 脚本自己
#
# **留下什么**: <数据根>/reports/ 整个目录 —— history.db + 所有报告 PDF
#   (+ 每轮的原始证据 cpu_evidence_*.txt / item_marker_*.txt 挪进
#    reports/evidence/)。⚠️ 报告是这台板子过没过货的**证据**, 不许删。
#
# ⚠️ **两条硬规矩**:
#   ① **只删点名的路径** —— 不删「除 reports 以外的一切」这种整目录,
#      只删下面逐条列出来的那些; 数据目录里**只**动 logs/ 与那两个
#      .installed-tools* 文件, 其余不认识的文件一律**留着**。
#   ② **沙箱里能真跑** —— 认 DESTDIR 前缀(照 postrm 的惯例) ⇒ 回归测试
#      能在临时目录里把整套流程跑一遍, 一个字节都不碰真机。
#
# ⚠️ **sudoers**: postinst **只打印**一行建议 (工人用户该配哪条 NOPASSWD
#   规则), **不写盘** —— 本包不自动发提权 (产线的 sudoers 白名单是厂里配的)。
#   ⇒ 没放行时, 界面上那个「删除应用」按钮会失败并说清该加哪一行。
#   ⚠️ 本脚本**会**把那条 sudoers 规则删掉 (如果它在) —— 留着就是一条指向
#   不存在的脚本的提权规则, 比没有更糟。
set -u

#: 假根前缀(测试用; 正常装机恒为空)
DESTDIR="${DESTDIR:-}"
#: 数据根(报告 + 历史库 + 日志)
DATA_DIR="${AGING_TEST_DATA_DIR:-/var/lib/aging-test}"
#: 代码根(deb 装出来的那一份)
PREFIX="${AGING_TEST_PREFIX:-/usr/lib/aging-test}"
#: 命令行入口(本脚本自己)
SELF="${AGING_TEST_SELF:-/usr/local/sbin/aging-test-uninstall}"
#: postinst 写的那条 sudoers 规则
SUDOERS_FILE="${AGING_TEST_SUDOERS_FILE:-/etc/sudoers.d/aging-test-uninstall}"
#: 本脚本装到机器上的位置(装的时候要跟这里一致)
INSTALL_PATH="/usr/local/sbin/aging-test-uninstall"

MODE="run"
for arg in "$@"; do
    case "$arg" in
        --check) MODE="check" ;;
        --yes)   MODE="yes" ;;
        *) echo "未知参数: $arg" >&2; exit 2 ;;
    esac
done

log()  { echo "[aging-test-uninstall] $*"; }
warn() { echo "[aging-test-uninstall] ⚠ $*" >&2; }
die()  { echo "[aging-test-uninstall] ✗ $*" >&2; exit 1; }

# ── 0. 必须 root ─────────────────────────────────────────────
# ⚠️ **沙箱模式(有 DESTDIR)不要求 root** —— 回归测试的假根里全是测试自己
#    造的普通文件, 权限本来就够; 而测试机上多半不是 root ⇒ 不放开这条,
#    这套流程就没法在沙箱里真跑一遍。
#    ⚠️ 放开只发生在**显式给了 DESTDIR**的时候 ⇒ 所有路径都在假根底下,
#    非 root 也删不到假根以外的东西(rm 没权限就是删不掉)。
if [ "$(id -u)" != "0" ] && [ -z "$DESTDIR" ]; then
    die "要 root 才能删这些文件 (sudo -n /usr/local/sbin/aging-test-uninstall)"
fi

# ── 1. 确认 ─────────────────────────────────────────────────
# 没有 --yes 且没有 tty ⇒ **拒绝**: 免得被一条没头没尾的命令悄悄带走。
if [ "$MODE" != "yes" ]; then
    if [ "$MODE" = "check" ]; then
        # ⚠️ 检查模式**不要 tty** —— 它什么都不删, 后端就是这么调它的
        #    (没有 tty 的服务进程调检查, 不该被拒)。
        log "检查模式 —— 什么都不删"
    elif [ ! -t 0 ]; then
        die "没有交互终端, 请加 --yes (界面上的按钮会自动带上)"
    else
        echo ""
        echo "⚠️  即将删除老化测试应用(代码 / python 环境 / 测试工具 / 配置 / 日志)。"
        echo "    ✅ **报告保留**: $DATA_DIR/reports/"
        # ⚠️ 2026-11-20 (§8.2.6 / B1): 这两块**也留着** —— 卸载只删 logs/ 与
        #   两个清单文件 ⇒ 数据根里其余东西本来就活着 ⇒ 这里只是**说明白**
        #   (D23), 让人知道「删了应用, 还没传出去的报告也还在」。
        echo "    ✅ **还没传出去的报告也在里面**: $DATA_DIR/upload_queue/"
        echo "    ✅ **上传状态记录也在里面**: $DATA_DIR/upload_state/"
        echo ""
        # ⚠️ **按一下键就行, 不用打字**(2026-11-13 用户原话: 「不用额外输入
        #    文字, 太费时间了」)⇒ 读**一个字符**、不等回车。
        printf "确认删除请按 y (其它键=取消): "
        read -r -s -n 1 ans || ans=""
        echo ""
        case "$ans" in
            y|Y) : ;;
            *) die "没确认, 什么都没删" ;;
        esac
    fi
fi

# ── 2. 停服务(只停自己那个) ─────────────────────────────────
stop_service() {
    # ⚠️ **路径必须认 DESTDIR**(2026-11-16 修): 沙箱模式下 $DATA_DIR 指向
    #    真实的 /var/lib/aging-test, 而假根是 $DESTDIR ⇒ 少了前缀就会去读
    #    **真机**的 pid 文件, 还会 kill 真机上的服务、删真机的 pid 文件
    #    ⇒ 跟 2026-11-11「回归套件把产线服务 SIGTERM 掉」是同一类事故。
    local pid_file="$DESTDIR$DATA_DIR/logs/server.pid"
    [ -f "$pid_file" ] || { log "服务没在跑 (没有 $pid_file)"; return 0; }
    local pid; pid="$(cat "$pid_file" 2>/dev/null)"
    if [ -z "$pid" ] || [ ! -d "/proc/$pid" ]; then
        log "pid 文件是陈的 ($pid) —— 清掉"
        rm -f "$pid_file"
        return 0
    fi
    local cmd; cmd="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null)"
    case "$cmd" in
        *aging-test*|*uvicorn*|*server.main*)
            log "停服务 (pid $pid)"
            kill -TERM "$pid" 2>/dev/null || true
            for _ in 1 2 3 4 5 6 7 8 9 10; do
                [ -d "/proc/$pid" ] || break
                sleep 0.5
            done
            [ -d "/proc/$pid" ] && warn "服务没退干净 —— 继续 (不强杀, 免得打断正在写的报告)"
            ;;
        *)
            warn "pid $pid 不是老化测试的服务 (不动它): $cmd"
            ;;
    esac
    rm -f "$pid_file"
}

# ── 3. 收尾清单(要删的 / 要留的) ────────────────────────────
report_count() {
    local d="$DESTDIR$DATA_DIR/reports/pdf"
    [ -d "$d" ] || { echo 0; return; }
    find "$d" -maxdepth 1 -type f -name '*.pdf' 2>/dev/null | wc -l | tr -d ' '
}

# 把每轮的**原始证据**挪进 reports/evidence/ —— 报告里的结论(板子死在哪
# 一项)靠它们复核; 挪进报告目录 = 「报告连同它的原始证据」一起留下。
move_evidence() {
    local src="$DESTDIR$DATA_DIR/logs" dst="$DESTDIR$DATA_DIR/reports/evidence"
    [ -d "$src" ] || return 0
    mkdir -p "$dst"
    local f base n=0
    for f in "$src"/cpu_evidence_run*.txt "$src"/item_marker_run*.txt \
             "$src"/clock_skew_run*.txt; do
        [ -f "$f" ] || continue
        base="$(basename "$f")"
        if [ -e "$dst/$base" ]; then
            continue
        fi
        mv "$f" "$dst/$base" && n=$((n+1))
    done
    [ "$n" -gt 0 ] && log "原始证据挪进 reports/evidence/ ($n 个)"
    return 0
}

delete_everything() {
    log "① 停服务"
    stop_service

    log "② dpkg --purge aging-test"
    # ⚠️ **沙箱里不许碰 dpkg 的数据库** —— DESTDIR 非空说明这是回归测试的
    #    假根, 里面根本没有这个包, 真 purge 反而会动到**真机**上装着的包。
    if [ -n "$DESTDIR" ]; then
        warn "沙箱模式(有 DESTDIR)—— 不碰 dpkg 的数据库, 接着手工收尾"
    elif command -v dpkg >/dev/null 2>&1; then
        # purge 会跑 prerm(停服务) + postrm(收回自己铺出去的工具文件)。
        # ⚠️ **不许因为 purge 失败就不做后面的手工收尾** —— 手工收尾才是
        #    「删干净」的关键(purge 不管 .venv 与数据目录)。
        if ! dpkg --purge aging-test; then
            warn "dpkg --purge 失败 —— 接着手工收尾"
        fi
    else
        warn "没有 dpkg —— 接着手工收尾"
    fi

    log "③ 收尾"
    # 代码根(含 .venv —— ⚠️ 它**不在 deb 的文件清单里**, purge 不会删它)
    [ -n "$PREFIX" ] || die "PREFIX 是空的 —— 拒绝删 (这是脚本自己的 bug)"
    if [ -d "$DESTDIR$PREFIX" ]; then
        rm -rf "$DESTDIR$PREFIX"
        log "   删掉 $PREFIX (含 .venv)"
    fi
    rm -f "$DESTDIR/usr/bin/aging-test"
    rm -f "$DESTDIR/usr/share/applications/aging-test.desktop"
    rm -f "$DESTDIR/etc/default/aging-test"
    # ⚠️ 这个目录里还有 config 等文件 ⇒ **rmdir 会失败**(非空)⇒ 用 rm -rf
    #    (路径是点名的, 不是「除什么以外全删」)
    rm -rf "$DESTDIR/etc/aging-test"

    # 数据目录: **只**动 logs/ 与两个清单文件 —— 其余不认识的文件一律留着
    # (不许「除 reports 以外全删」这种整目录删除)
    if [ -d "$DESTDIR$DATA_DIR" ]; then
        move_evidence
        rm -rf "$DESTDIR$DATA_DIR/logs"
        rm -f "$DESTDIR$DATA_DIR/.installed-tools"
        rm -f "$DESTDIR$DATA_DIR/.installed-tools.files"
        log "   数据目录保留: $DATA_DIR/reports/ (历史库 + 报告 PDF) + upload_queue/ (待传队列) + upload_state/ (上传状态)"
    fi

    # 每个用户的桌面图标
    local uid home
    uid="$(awk -F: '$3>=1000 && $3<65534 {print $3; exit}' /etc/passwd)"
    while [ -n "$uid" ]; do
        home="$(getent passwd "$uid" 2>/dev/null | cut -d: -f6)"
        if [ -n "$home" ]; then
            # ⚠️ 路径**也要认 DESTDIR** —— 沙箱测试里不能碰真人的桌面目录
            rm -f "$DESTDIR$home/Desktop/aging-test.desktop"
            rm -f "$DESTDIR$home/.local/share/applications/aging-test.desktop"
        fi
        uid="$(awk -F: -v u="$uid" '$3>u && $3>=1000 && $3<65534 {print $3; exit}' /etc/passwd)"
    done
    command -v update-desktop-database >/dev/null 2>&1 \
        && update-desktop-database "$DESTDIR/usr/share/applications" >/dev/null 2>&1 || true
    command -v fc-cache >/dev/null 2>&1 && fc-cache -f >/dev/null 2>&1 || true

    # 自己那条 sudoers 规则(留着就是一条指向不存在文件的规则 —— 但删干净更好)
    if [ -f "$DESTDIR$SUDOERS_FILE" ]; then
        rm -f "$DESTDIR$SUDOERS_FILE"
        log "   删掉 sudoers 规则 $SUDOERS_FILE"
    fi

    # 小结 —— 服务都没了, 界面看不到, 得留张纸
    local summary="$DESTDIR$DATA_DIR/reports/卸载结果.txt"
    mkdir -p "$(dirname "$summary")" 2>/dev/null || true
    {
        echo "老化测试已卸载 (2026-11-13)"
        echo "时间: $(date '+%Y-%m-%d %H:%M:%S')"
        echo "保留: $DATA_DIR/reports/ (历史库 history.db + 报告 PDF)"
        echo "保留: $DATA_DIR/upload_queue/ (还没传出去的报告副本)"
        echo "保留: $DATA_DIR/upload_state/ (每一轮传没传过)"
        echo "注意: 上传服务器的地址和 token 要重填一次(卸载时配置一起删了)"
    } > "$summary" 2>/dev/null || true
}

# ── 4. 检查模式: 只报状态, 什么都不删 ────────────────────────
if [ "$MODE" = "check" ]; then
    ok=1
    if [ -d "$DESTDIR$PREFIX" ]; then
        log "代码根: $PREFIX (在)"
    else
        warn "代码根 $PREFIX 不在"; ok=0
    fi
    if [ -d "$DESTDIR$DATA_DIR/reports" ]; then
        log "报告目录: $DATA_DIR/reports/ (在, $(report_count) 份 PDF)"
    else
        warn "报告目录 $DATA_DIR/reports 不在"; ok=0
    fi
    if command -v dpkg >/dev/null 2>&1; then
        log "dpkg: 有"
    else
        warn "没有 dpkg"; ok=0
    fi
    if [ "$ok" = "1" ]; then
        log "可以卸载"
        exit 0
    fi
    exit 1
fi

# ── 5. 真删 ─────────────────────────────────────────────────
delete_everything

# ── 6. 删自己(最后一步) ─────────────────────────────────────
# 脚本在跑的时候删自己是允许的(文件已经打开); 留着一条指向不存在文件的
# sudoers 规则更糟 —— 万一以后又装回来, 那条规则会**复活**。
if [ "$SELF" = "$INSTALL_PATH" ] && [ "$DESTDIR" = "" ]; then
    rm -f "$SELF"
    log "已删除 $SELF"
fi

log "✓ 卸载完成 —— 报告保留在 $DATA_DIR/reports/ (待传队列 upload_queue/ 也还在)"
exit 0

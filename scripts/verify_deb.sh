#!/bin/bash
# 校验打好的 deb —— 出货前的最后一道闸
#
# 用法: bash scripts/verify_deb.sh <包路径>
#
# 查三件事:
#   ① **禁入**: 打包时绝不能混进去的东西 (产线数据、开发垃圾、panic 脚本);
#   ② **必入**: 少了就装完跑不起来的文件 (代码、测试项、离线仓、配置);
#   ③ **元数据**: Depends 对不对、chromium 有没有混进依赖。
#
# 为什么要有这道闸: §11.7 说过"缺一拒绝出货"。而"多带"同样是事故 ——
# 带进去一份 history.db, 别的板子装上就看到这台开发机的产线记录。
set -eu
# ⚠️ 2026-11-16 复查 (F): **加上 pipefail** —— 没有它, 管道的退出码只看
#    **最后一段**, 前面几段失败(比如 `dpkg-deb -c` 没列全)会被静默吞掉 ⇒
#    「校验通过」但包里其实缺东西(出货前最后一道闸失效)。
#    ⇒ 同时把下面几处 `paths | grep` 改成「先取到变量、再 grep」——
#    `grep -q` 命中就退出 ⇒ 上游会吃 SIGPIPE(141) ⇒ pipefail 下会被当成
#    「没找到」⇒ 好包被判成缺文件。
set -o pipefail

DEB="${1:-}"
if [ -z "$DEB" ] || [ ! -f "$DEB" ]; then
    echo "用法: bash $0 <包路径>" >&2
    exit 2
fi

FAIL=0
ok()   { echo "    ✓ $1"; }
bad()  { echo "    ✗ $1"; FAIL=1; }

WORK="$(mktemp -d /tmp/aging-verify-XXXXXX)"
LIST="$WORK/files.txt"

dpkg-deb -c "$DEB" > "$LIST" 2>/dev/null || { echo "读不了包: $DEB" >&2; exit 2; }
# 文件清单里每行: <权限> <属主/属组> <大小> <日期> <时间> <路径> [-> 链接目标]
#   ⚠️ 路径是**第 6 个**字段 —— 权限和属主是分开两列, 别数成第 5 个。
paths() { awk '{print $6}' "$LIST" | sed 's|^\./||' | sort -u; }
# ⚠️ **清单只取一次**(2026-11-16): 每次问一次 paths 就是重跑一遍
#    dpkg-deb -c 的输出管道; 而 `paths | grep -q` 这种写法在 pipefail 下有
#    SIGPIPE 坑(见上面那段说明)⇒ 一律用变量 + here-string。
ALL_PATHS="$(paths)"

echo "==> ① 禁入清单 (这些混进包里就是事故)"
# 产线数据 —— 绝不能带走
for pat in "history.db" "reports/pdf/" "*.pdf" "logs/server.log" "logs/server.pid"; do
    hits="$(grep -E "$pat" <<<"$ALL_PATHS" || true)"
    if [ -n "$hits" ]; then
        bad "混进了产线数据 [$pat]: $(echo "$hits" | head -3 | tr '\n' ' ')"
    else
        ok "没有产线数据 [$pat]"
    fi
done
# 开发垃圾
for pat in "__pycache__" "\.pyc$" "^usr/lib/aging-test/\.venv/" "^usr/lib/aging-test/docs/" \
           "^usr/lib/aging-test/tests/" "imageio_ffmpeg" "chromium"; do
    hits="$(grep -E "$pat" <<<"$ALL_PATHS" || true)"
    if [ -n "$hits" ]; then
        bad "混进了开发垃圾 [$pat]: $(echo "$hits" | head -3 | tr '\n' ' ')"
    else
        ok "没有开发垃圾 [$pat]"
    fi
done
# 写 GPIO 节点的探针 —— 随包走等于给工人埋一颗 kernel panic
hits="$(grep -E "probe_rp_gpio_write" <<<"$ALL_PATHS" || true)"
if [ -n "$hits" ]; then
    bad "混进了会写 GPIO 的探针 (会 kernel panic): $hits"
else
    ok "没有 GPIO 写探针"
fi

echo ""
echo "==> ② 必入清单 (少了装完就跑不起来)"
need() {   # $1=路径
    if grep -qx "$1" <<<"$ALL_PATHS"; then ok "$1"; else bad "少了 $1"; fi
}
need "usr/lib/aging-test/server/main.py"
need "usr/lib/aging-test/server/config.py"
need "usr/lib/aging-test/server/db.py"
need "usr/lib/aging-test/server/report.py"
need "usr/lib/aging-test/server/runner.py"
need "usr/lib/aging-test/server/identity.py"
# ⚠️ 这两个是 2026-10-30 新加的 —— main.py / report.py 都 import 它,
# 少了它**服务根本起不来**(连报错都看不到, 直接 ImportError 退出)。
need "usr/lib/aging-test/server/boot_evidence.py"
# ⚠️ server/clock.py 同理 —— db.py / report.py / runner.py / main.py 都 import
# 它(§9.3.4 统一时间源), 少了它一样是 ImportError 起不来。
need "usr/lib/aging-test/server/clock.py"
# ⚠️ server/disk_space.py(2026-11-13) —— main.py import 它, 少了它
#   **服务根本起不来**(跟 boot_evidence.py / clock.py 一个死法)。
need "usr/lib/aging-test/server/disk_space.py"
# ⚠️ server/cleanup.py(2026-11-13) —— 同理: main.py import 它,
#   少了它也是 ImportError 起不来。
need "usr/lib/aging-test/server/cleanup.py"
# ⚠️ server/item_marker.py(2026-11-16 补) —— runner.py import 它
#   (「板子死在哪一项上」的现场记录)。少了它一样是 ImportError 起不来。
need "usr/lib/aging-test/server/item_marker.py"
# ⚠️ server/usb_export.py(2026-11-16 补) —— runner.py / main.py import 它
#   (§8.2.3 报告自动存 U 盘)。少了它 ⇒ ImportError 起不来。
need "usr/lib/aging-test/server/usb_export.py"
# ⚠️ server/storage.py(2026-11-16 补) —— usb_export.py import 它
#   (按**文件系统 UUID**认盘, 见 §8.2.3)。少了它 ⇒ 一样起不来。
need "usr/lib/aging-test/server/storage.py"
# ⚠️ server/eta.py(2026-11-17 补) —— main.py import 它(「这一轮大概要跑
#   多久」的接口)。少了它 ⇒ ImportError 起不来。
need "usr/lib/aging-test/server/eta.py"
# ⚠️ server/upload.py(2026-11-18 补) —— main.py import 它(§8.2.6 报告
#   上传到厂里的服务器)。少了它 ⇒ ImportError 起不来。
need "usr/lib/aging-test/server/upload.py"
# ⚠️ server/retest_gate.py(2026-11-23 补) —— runner.py / main.py import 它
#   (§7.7「断电维修 ⇒ 必须全测」那道闸门的唯一口径)。少了它 ⇒ ImportError
#   起不来 —— 跟 boot_evidence.py / clock.py 一个死法。
need "usr/lib/aging-test/server/retest_gate.py"
need "usr/lib/aging-test/server/templates/report.html.j2"
need "usr/lib/aging-test/static/index.html"
need "usr/lib/aging-test/static/app.js"
need "usr/lib/aging-test/static/style.css"
# ⚠️ static/vue.global.prod.js(2026-11-16 补) —— index.html **本地**引它
#   (Vue 3.5.45, MIT; 界面**不许**从公网取, 产线网络取不到 ⇒ 界面压根
#   挂不起来, 2026-11-05 实测过)。少了它 ⇒ 装完点开是**一片空白**,
#   而这个脚本原先**不查**它 ⇒ 这种包照样「校验通过」。
need "usr/lib/aging-test/static/vue.global.prod.js"
need "usr/lib/aging-test/start.sh"
need "usr/lib/aging-test/config.yaml"
need "usr/lib/aging-test/requirements.txt"
need "usr/lib/aging-test/scripts/check_deps.sh"
# ⚠️ uninstall.sh(2026-11-13) —— 装机时装到 /usr/local/sbin,
#   界面上那个「删除应用」按钮靠它。少了它 = 按钮点了没反应。
need "usr/lib/aging-test/scripts/uninstall.sh"
# ⚠️ clock_sync.sh(2026-11-18 补) —— 装机时装到 /usr/local/sbin, 服务靠它
#   **校系统时钟**(救 GNU `timeout` 走墙钟那个坑)。少了它 = 系统时钟校不了
#   (轮内时间线照样兜着, 但 timeout 提前收尾那个洞还在)。
need "usr/lib/aging-test/scripts/clock_sync.sh"
need "etc/aging-test/config.yaml"
need "etc/default/aging-test"
need "usr/share/applications/aging-test.desktop"
need "usr/bin/aging-test"

echo "    -- 11 个测试项 --"
for t in cpu gpu wifi bluetooth usb ethernet hdmi fan tfcard memory emmc; do
    need "usr/lib/aging-test/server/tests/$t.py"
done
need "usr/lib/aging-test/server/tests/base.py"
need "usr/lib/aging-test/server/tests/registry.py"
need "usr/lib/aging-test/server/tests/gpu_benchmarks.py"
need "usr/lib/aging-test/server/tests/_tools.py"

echo ""
echo "==> ③ 离线仓 (装机时不许联网, 东西必须随包带走)"
# 工具 .deb: 17 个, 逐个点名
EXPECT_TOOLS="stress-ng fio memtester ethtool iw rfkill busybox util-linux iproute2 usbutils iputils-ping x11-xserver-utils xdg-utils fonts-wqy-zenhei glmark2-es2 glmark2-es2-wayland glmark2-data"
for t in $EXPECT_TOOLS; do
    if grep -qE "^usr/lib/aging-test/deps/${t}_.*\.deb$" <<<"$ALL_PATHS"; then
        ok "deps: $t"
    else
        bad "deps 里没有 $t"
    fi
done

# 运行时共享库: 10 个 —— 工具是 dpkg-deb -x 解过去的, 不走 dpkg 依赖解析,
# 所以「工具 NEEDED 的那些 .so 在目标机上有没有」得自己保证。
# fio 缺 librbd.so.1 就是这么翻车的: eMMC / TF卡 / USB 三项全废。
EXPECT_RUNTIME="librbd1 librados2 libtirpc3 libboost-iostreams1.71.0 libgfapi0 libgfrpc0 libgfxdr0 libglusterfs0 librdmacm1 libatm1"
for t in $EXPECT_RUNTIME; do
    if grep -qE "^usr/lib/aging-test/deps/${t}_.*\.deb$" <<<"$ALL_PATHS"; then
        ok "deps(运行库): $t"
    else
        bad "deps 里没有运行库 $t —— 工具装上也跑不起来"
    fi
done

# 核心库绝对不能随包带 —— 解过去会覆盖目标机的 libc/stdc++
for t in libc6 libstdc++6 libgcc-s1 zlib1g libcrypt1 dpkg; do
    if grep -qE "^usr/lib/aging-test/deps/${t}_.*\.deb$" <<<"$ALL_PATHS"; then
        bad "deps 里居然有核心库 $t —— 解过去会覆盖目标机的核心库"
    else
        ok "deps 里没有核心库 $t"
    fi
done

n_deb=$(grep -c "^usr/lib/aging-test/deps/.*\.deb$" <<<"$ALL_PATHS" || true)
echo "    (deps 里共 $n_deb 个 .deb)"

# wheel: 至少要能装齐 requirements.txt, 且**必须都是 cp38 能用的**
n_whl=$(grep -c "^usr/lib/aging-test/wheels/.*\.whl$" <<<"$ALL_PATHS" || true)
if [ "$n_whl" -ge 7 ]; then
    ok "wheels: $n_whl 个"
else
    bad "wheels 只有 $n_whl 个 —— 装机的 python 依赖会缺"
fi
bad_tag="$(grep "^usr/lib/aging-test/wheels/" <<<"$ALL_PATHS" | grep -E "cp3[9]|cp310|py3\.[9]|py3\.1[0-9]" || true)"
if [ -n "$bad_tag" ]; then
    bad "有给别的 python 版本编的 wheel: $bad_tag"
else
    ok "wheel 全是 cp38/abi3/纯 python 能用的"
fi
# 关键依赖必须在
for w in fastapi uvicorn pydantic PyYAML aiosqlite jinja2 python_multipart; do
    if grep -qE "^usr/lib/aging-test/wheels/${w}-" <<<"$ALL_PATHS"; then
        ok "wheels: $w"
    else
        bad "wheels 里没有 $w"
    fi
done

echo ""
echo "==> ④ 元数据"
PKG="$(dpkg-deb -f "$DEB" Package 2>/dev/null)"
VER="$(dpkg-deb -f "$DEB" Version 2>/dev/null)"
ARCH="$(dpkg-deb -f "$DEB" Architecture 2>/dev/null)"
DEP="$(dpkg-deb -f "$DEB" Depends 2>/dev/null)"
echo "    包名 $PKG  版本 $VER  架构 $ARCH"
[ "$PKG" = "aging-test" ] && ok "包名对" || bad "包名不对: $PKG"
[ "$ARCH" = "arm64" ] && ok "架构对" || bad "架构不对: $ARCH"
case "$DEP" in
    *python3*) ok "Depends 里有 python3: $DEP" ;;
    *) bad "Depends 里没有 python3: $DEP" ;;
esac
case "$DEP" in
    *chromium*) bad "Depends 里出现了 chromium —— 出货镜像自带, 别动它" ;;
    *) ok "Depends 里没有 chromium ✓" ;;
esac
# 维护脚本
dpkg-deb -e "$DEB" "$WORK/DEBIAN" 2>/dev/null || bad "读不出包的维护脚本(DEBIAN/)"
for m in control conffiles postinst prerm postrm; do
    if [ -f "$WORK/DEBIAN/$m" ]; then ok "DEBIAN/$m"; else bad "少了 DEBIAN/$m"; fi
done
for m in postinst prerm postrm; do
    if [ -f "$WORK/DEBIAN/$m" ] && [ ! -x "$WORK/DEBIAN/$m" ]; then
        bad "DEBIAN/$m 没有可执行权限 —— 装机时不会跑"
    fi
done
if [ -f "$WORK/DEBIAN/conffiles" ]; then
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        case "$line" in
            /etc/aging-test/*|/etc/default/aging-test*) ok "conffile: $line" ;;
            *) bad "conffile 里有不该管的路径: $line" ;;
        esac
    done < "$WORK/DEBIAN/conffiles"
fi

echo ""
echo "==> 包内容概览"
# ⚠️ 末尾的 `|| true`: `head -20` 命中就退出 ⇒ 上游 `sort` 会吃 SIGPIPE
#    (退出码 141)⇒ pipefail 下这一整条会被当成失败 ⇒ 脚本在最后一步
#    莫名中止(看着像「校验脚本自己崩了」)。这一段只是**概览**, 不参与判定。
paths | awk -F/ '{ if ($1=="usr" && $2=="lib" && $3=="aging-test" && NF>4) print "usr/lib/aging-test/" $4; else print $1"/"$2 }' \
    | sort | uniq -c | sort -rn | head -20 | sed 's/^/    /' || true
echo "    总大小: $(du -h "$DEB" | cut -f1)  文件数: $(paths | wc -l)"

rm -rf "$WORK"
echo ""
if [ "$FAIL" = "1" ]; then
    echo "==> ✗ 校验没过 —— 别发这个包 (§11.7 缺一拒绝出货)"
    exit 1
fi
echo "==> ✓ 校验通过"
exit 0

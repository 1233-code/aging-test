#!/bin/bash
# 打「U 盘版应用」镜像 —— 整个老化测试工具装在一根 U 盘上。
#
# 用法:
#   bash scripts/build_usb_image.sh --out <目录>
#   bash scripts/build_usb_image.sh --out <目录> --wheels <目录> --no-venv
#
# ⚠️ **烧盘得手工来** (本脚本只出镜像目录, 不碰盘):
#   sudo /sbin/mkfs.ext4 -L AGING /dev/sdX
#   sudo mount /dev/sdX /mnt/aging
#   sudo cp -a <镜像目录>/. /mnt/aging/
#   sudo chmod a+rwx /mnt/aging        ← 挂载点本身也要可写 (U 盘模式数据根 = 挂载点)
#
# 出来的镜像长这样 (挂到板子上就是 /mnt/aging):
#   /mnt/aging/
#     AGING_USB_MODE          ← 标记 (start.sh 看到它就进 U 盘模式)
#     双击打开老化测试          ← **工人双击的就是它** (原生二进制, 见 §⑦b)
#                               (2026-11-16 改名: 原来叫「启动老化测试」——
#                                工人不一定知道点它干嘛, 名字要自己说明自己)
#     start.sh                ← 服务启动脚本 (启动器内部调它)
#     config.yaml  requirements.txt
#     server/  static/  docs/
#     scripts/                ← **只有「运行时 + 诊断」那几类**(其余排除, 见 §③)
#     wheels/                 ← 离线 python wheel 仓
#     venv/                   ← 离线建好的 venv (不联网)
#     tools/
#       bin/                  ← wrapper (fio / glmark2-es2 / glmark2-es2-wayland)
#       libexec/              ← 真二进制
#       share/glmark2/        ← glmark2 的场景数据
#       root/                 ← 解包出来的 sysroot (那 14 个 deb)
#
# ⚠️ **为什么 U 盘必须是 ext4** (docs/部署方式对比.md §12.2):
#   venv 的 bin/python 是**符号链接**(FAT 不支持) ⇒ 建不起来;
#   console script 靠**执行位**(FAT 没有 unix 权限位) ⇒ 全变成 0644 不能执行;
#   还有 10 个 C 扩展(编译件)。⇒ 产线要用专用 ext4 U 盘 + 烧录工序。
#
# ⚠️ **镜像必须在同款板子上打** (aarch64 + focal + python3.8):
#   wheels 是 **cp38 aarch64** 的编译件 —— 在 x86 开发机上装不上。
#   本脚本会检查, 不对就**直接拒绝**(别打出一个装不上的镜像)。
#   `--no-venv` 可以在别的机器上先把目录树打好, 到板子上再补 venv。
#
# 【本脚本不碰什么】
#   · 不写系统任何目录 (只写 --out 指的那个目录);
#   · 不动 dpkg 数据库 (工具是 dpkg-deb -x 解出来的, 不注册);
#   · 不联网 (wheels 必须已经备好);
#   · 不 rm -rf (输出目录必须不存在或为空 —— 免得误删上一次的结果)。
set -eu
# ⚠️ 2026-11-16 复查 (F): **加上 pipefail** —— 没有它, 管道的退出码只看
#    **最后一段** ⇒ 前面几段失败会被静默吞掉。这个脚本最怕这个:
#    `find ... | while read` 里 find 要是中途报错(权限 / 目录没了),
#    文件就**少拷了几个**, 而打包照样报「成功」⇒ 出来的镜像缺文件 ⇒
#    换台设备就起不来(§4.1「镜像可搬迁」那条老坑)。
#    ⇒ 同时把几处「末尾是 head / grep -q」的管道补上 `|| true`
#      (它们命中就提前退出 ⇒ 上游吃 SIGPIPE(141) ⇒ pipefail 下会被当成
#       「这一步失败」⇒ 打包在最后一步莫名中止)。
set -o pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# ⚠️ **一键启动器的文件名**(2026-11-16 用户定的): 原来叫「启动老化测试」——
#   工人点开文件管理器, 看到这个名字**不知道点它会发生什么**(「启动」两个字
#   像是某个服务, 不像是「打开这个应用」)⇒ 改成**自己把话说清楚**的名字:
#   「双击打开老化测试」—— 文件管理器里一眼就知道该点哪个。
#   ⚠️ **只有这一个地方定义它** —— 别在别处再抄一遍名字(抄第二份 = 迟早不一致)。
LAUNCHER_NAME="双击打开老化测试"

OUT_DIR=""
DEPS_DIR=""
WHEELS_DIR=""
DEVICE=""
NO_VENV=0
SELF_CHECK=1
TS="$(date +%Y%m%d-%H%M%S)"

log()  { printf '\033[1;34m[USB-IMG]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[USB-IMG] ⚠\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31m[USB-IMG] ✗\033[0m %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
    case "$1" in
        --out)       OUT_DIR="$2"; shift 2 ;;
        --deps-dir)  DEPS_DIR="$2"; shift 2 ;;
        --wheels)    WHEELS_DIR="$2"; shift 2 ;;
        --device)    DEVICE="$2"; shift 2
                      warn "--device 只是占位: 本脚本**不写盘**, 烧盘请手工做(见脚本开头)" ;;
        --no-venv)   NO_VENV=1; shift ;;
        --no-self-check) SELF_CHECK=0; shift ;;
        -h|--help)   sed -n '2,40p' "$0"; exit 0 ;;
        *) die "看不懂的参数: $1" ;;
    esac
done

[ -n "$OUT_DIR" ] || die "得给 --out <目录>"
[ -d "$DEPS_DIR" ] || DEPS_DIR="$PROJECT_ROOT/build/deps"
[ -d "$WHEELS_DIR" ] || WHEELS_DIR=""

# ───────────────────────── ① 环境自检 ─────────────────────────
#
# wheels 是 cp38 aarch64 的编译件 ⇒ 架构 / python 版本对不上, 打出来的镜像
# 在板子上装不上 venv。**在这里就拒掉**, 别等到产线上才发现。
ARCH="$(uname -m)"
PYV="$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])' 2>/dev/null || echo '?')"
log "① 环境: 架构=$ARCH python=$PYV"

if [ "$NO_VENV" = "0" ]; then
    if [ "$ARCH" != "aarch64" ]; then
        die "当前架构是 $ARCH, 不是 aarch64
   ⇒ **镜像必须在同款板子上打** —— wheels 是 cp38 aarch64 的编译件。
   想在别的机器上只打个目录树, 加 --no-venv, 到板子上再补 venv。"
    fi
    case "$PYV" in
        3.8|3.8.*) : ;;
        *) die "当前 python 是 $PYV, 不是 3.8
   ⇒ wheels 是 cp38 编译件, 换版本就装不上。用板子上的 python3.8 跑本脚本。" ;;
    esac
fi

# ───────────────────────── ② 输出目录 ─────────────────────────
#
# ⚠️ **不用 rm -rf 清目录** —— 输出目录必须不存在或是空的。
#    免得一条手滑的参数把上一次打好的镜像删了(那个镜像可能是产线在用的)。
if [ -e "$OUT_DIR" ]; then
    if [ -n "$(ls -A "$OUT_DIR" 2>/dev/null)" ]; then
        die "输出目录不是空的: $OUT_DIR
   本脚本**不删东西** —— 请换个新目录 (例如加个时间戳)。"
    fi
else
    mkdir -p "$OUT_DIR"
fi
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
log "② 输出目录: $OUT_DIR"

# ───────────────────────── ③ 拷应用代码 ─────────────────────────
log "③ 拷应用代码"
copy_tree() {   # $1=源目录 $2=目标目录
    local src="$1" dst="$2"
    [ -d "$src" ] || return 0
    ( cd "$src" && find . -name '__pycache__' -prune -o -name '*.pyc' -prune \
        -o -name '.git' -prune -o -type f -print ) \
    | while IFS= read -r f; do
        mkdir -p "$dst/$(dirname "$f")"
        cp -p "$src/$f" "$dst/$f"
    done
}

for d in server static docs; do
    copy_tree "$PROJECT_ROOT/$d" "$OUT_DIR/$d"
done
# ⚠️⚠️ **2026-11-10 改: `scripts/` 不再整目录全拷**(「打包/部署类」不上盘)
#
#   以前这里是 `for d in server static docs scripts` ⇒ 整个 scripts/ 原样
#   上盘 ⇒ 2026-11-10 从产线盘上清掉的那 8 个「打包/部署类」脚本
#   (build_deb.sh / build_usb_image.sh / verify_deb.sh / deploy.sh /
#   install_desktop_icon.sh / prepare_for_firmware.sh / find_pi5_label.py /
#   **install_deps.sh**)下次打包**又全都回盘上** ⇒
#   「产线盘只带运行时 + 诊断脚本」这件事**没有被构建脚本保证** ——
#   只是靠那一次手工清理 ⇒ 清完的盘跟下一根打出来的盘**长得不一样**。
#
#   尤其 **`install_deps.sh` 不能带**: 缺工具时页面/报错会**按形态**给办法
#   —— U 盘版那句话说「盘上没带齐 ⇒ 改用设备版(deb)」⇒ 要是盘上**偏偏
#   躺着那个脚本**, 工人照着 `sudo bash scripts/install_deps.sh` 跑:
#     ① 产线网络取不到公网 ⇒ 装不上;
#     ② 装上了也是装在**板子**上 ⇒ 拔盘就走 ⇒ 白装;
#   ⇒ 摆在盘上只会**引着工人去试一条死路**。
#
#   ⇒ 保留的是**运行时 + 诊断**那几类(自检、网口诊断、加压对照实验…),
#     排除的是**打包/部署**那几类(产线上一个都用不上)。
#   ⚠️ `probe_rp_gpio_write.py` 也排除 —— 开发期探针, 跟 deb 版
#     (build_deb.sh 的白名单)保持一致。
#   ⚠️ **`uninstall.sh` 也排除**(2026-11-16 复查) —— 它是「把应用删干净」
#     的脚本(只有 deb 装出来的那份才有这个能力, 见 server/cleanup.py)。
#     U 盘版的「应用」就是**这根盘** ⇒ 盘上**永远不该有**删除能力:
#     工人(或误操作)跑一下, 连应用带盘上的历史一起没了。
#     ⇒ 排除名单、手册那份名单、tests/test_usb_image_anchors.py 的
#       NOT_ON_STICK —— **三处必须一致**(那个测试逐个对账)。
#   ⚠️ `check_deps.sh` **必须带** —— `start.sh` 启动时会跑它做自检。
copy_tree_except() {   # $1=源目录 $2=目标目录 $3...=要**排除**的文件名
    local src="$1" dst="$2"
    shift 2
    [ -d "$src" ] || return 0
    ( cd "$src" && find . -name '__pycache__' -prune -o -name '*.pyc' -prune \
        -o -name '.git' -prune -o -type f -print ) \
    | while IFS= read -r f; do
        local base skip=0
        base="$(basename "$f")"
        for x in "$@"; do
            if [ "$base" = "$x" ]; then
                skip=1
            fi
        done
        if [ "$skip" = "1" ]; then
            continue
        fi
        mkdir -p "$dst/$(dirname "$f")"
        cp -p "$src/$f" "$dst/$f"
    done
}
# ⚠️ **`calibrate_gpu_benchmarks.py` 也不上盘**(2026-11-16 复查): 它是
#   **开发期标定工具** —— `--write` 会**直接重写** `server/tests/gpu_benchmarks.py`
#   里的判定阈值 ⇒ 盘上带着它 = 产线上跑一次就能把**所有板子**的 GPU 判定
#   标准换掉(好板可能判不合格、坏板可能判合格)⇒ 返修/放行两个方向都可能被
#   带偏。⇒ 它属于「开发期」, 不属于「运行时 + 诊断」。
# ⚠️ **`clock_sync.sh` 也不上盘**(2026-11-18) —— 它是「按 NTP 把**系统时钟**
#   拨准」的 root 脚本, 服务只认**绝对路径** `/usr/local/sbin/aging-test-clock-sync`
#   (那是**设备版 deb 装机**时 postinst 装到**包外面**的)⇒ 盘上这一份**永远
#   用不上**, 却是一份「能改系统时钟」的东西躺在可拔可插的介质上 ⇒ 不带。
#   ⇒ U 盘版照样有第一/第二道防线(开跑前只读问 NTP + 轮内时间线),
#     只是「拨系统时钟」这一步在 U 盘版上没有 —— 详见 §9.3.4.2。
copy_tree_except "$PROJECT_ROOT/scripts" "$OUT_DIR/scripts" \
    build_deb.sh build_usb_image.sh verify_deb.sh deploy.sh \
    install_desktop_icon.sh prepare_for_firmware.sh find_pi5_label.py \
    install_deps.sh probe_rp_gpio_write.py \
    uninstall.sh \
    calibrate_gpu_benchmarks.py \
    clock_sync.sh
for f in start.sh config.yaml requirements.txt; do
    [ -f "$PROJECT_ROOT/$f" ] && cp -p "$PROJECT_ROOT/$f" "$OUT_DIR/$f"
done
chmod +x "$OUT_DIR/start.sh" 2>/dev/null || true
log "   代码就位"

# ───────────────────────── ④ wheels (离线仓) ─────────────────────────
log "④ wheels 离线仓"
if [ -z "$WHEELS_DIR" ]; then
    # 兜底: 从已经打好的 deb 里把 wheels 掏出来 (离线, 不用联网)
    newest_deb="$(ls -t "$PROJECT_ROOT"/dist/aging-test_*_arm64.deb 2>/dev/null | head -1 || true)"
    if [ -n "$newest_deb" ]; then
        WHEELS_DIR="$OUT_DIR/wheels"
        mkdir -p "$WHEELS_DIR"
        log "   从 $newest_deb 里取 wheels"
        dpkg-deb --fsys-tarfile "$newest_deb" 2>/dev/null \
            | tar -x -C "$WHEELS_DIR" --strip-components=5 ./usr/lib/aging-test/wheels 2>/dev/null \
            || warn "   从 deb 里取 wheels 失败, 请用 --wheels <目录> 指定"
        # strip 后目录里可能套了一层 wheels/
        if [ -d "$WHEELS_DIR/wheels" ]; then
            ( cd "$WHEELS_DIR/wheels" && mv ./*.whl "$WHEELS_DIR/" 2>/dev/null || true )
            rmdir "$WHEELS_DIR/wheels" 2>/dev/null || true
        fi
    fi
else
    mkdir -p "$OUT_DIR/wheels"
    cp -p "$WHEELS_DIR"/*.whl "$OUT_DIR/wheels/" 2>/dev/null || true
fi
n_whl="$(ls "$OUT_DIR"/wheels/*.whl 2>/dev/null | wc -l || true)"
log "   wheel: $n_whl 个"
if [ "$n_whl" -eq 0 ] && [ "$NO_VENV" = "0" ]; then
    die "一个 wheel 都没有 —— venv 建不起来
   请用 --wheels <目录> 指定离线仓 (或先打一个 deb, 里面带着 wheels)。"
fi

# ───────────────────────── ⑤ 离线建 venv ─────────────────────────
log "⑤ 离线建 venv"
if [ "$NO_VENV" = "1" ]; then
    warn "   --no-venv: 这次不建 venv —— 到板子上跑 start.sh 会自己建 (要联网就完了)"
    warn "   ⇒ 在板子上补建:  python3 -m venv venv && venv/bin/pip install -q --no-index --find-links=wheels -r requirements.txt"
else
    python3 -m venv "$OUT_DIR/venv"
    "$OUT_DIR/venv/bin/pip" install -q --no-index --find-links="$OUT_DIR/wheels" \
        -r "$OUT_DIR/requirements.txt"
    log "   venv 就位: $("$OUT_DIR/venv/bin/python" -V 2>&1)"
fi

# ───────────────────────── ⑥ 解 14 个 deb 到 tools/root ─────────────────────────
#
# 只有 **fio / glmark2 / glmark2-data + 那 10 个运行时共享库** 要搬。
# 其余工具(stress-ng / memtester / ethtool / iw …) 出厂镜像自带, 不搬。
#
# ⚠️ **dpkg-deb -x 不走 dpkg 依赖解析** —— 「这个工具在目标机上能不能起来」
#    没人替我们保证。搬完之后 §⑥ 的自检会真跑一遍 fio --version 验。
log "⑥ 解包系统工具 → tools/root"
TOOLS="$OUT_DIR/tools"
SYSROOT="$TOOLS/root"
mkdir -p "$SYSROOT" "$TOOLS/bin" "$TOOLS/libexec" "$TOOLS/share"

USB_PKGS="fio glmark2-es2 glmark2-es2-wayland glmark2-data
          librbd1 librados2 libtirpc3 libboost-iostreams1.71.0
          libgfapi0 libgfrpc0 libgfxdr0 libglusterfs0 librdmacm1 libatm1"

n_deb=0
for p in $USB_PKGS; do
    deb="$(ls "$DEPS_DIR"/${p}_*.deb 2>/dev/null | head -1 || true)"
    if [ -z "$deb" ]; then
        warn "   缺 $p 的 .deb —— 跳过 (这个工具在 U 盘版里就没有)"
        continue
    fi
    dpkg-deb -x "$deb" "$SYSROOT"
    n_deb=$((n_deb + 1))
done
log "   解了 $n_deb 个包"

# 场景数据: /usr/share/glmark2 → tools/share/glmark2
if [ -d "$SYSROOT/usr/share/glmark2" ]; then
    cp -a "$SYSROOT/usr/share/glmark2" "$TOOLS/share/glmark2"
    log "   glmark2 场景数据就位"
fi

# 真二进制搬到 libexec/, 名字加 .bin (免得跟 wrapper 重名)
for b in fio glmark2-es2 glmark2-es2-wayland; do
    src=""
    for cand in "$SYSROOT/usr/bin/$b" "$SYSROOT/bin/$b"; do
        [ -f "$cand" ] && { src="$cand"; break; }
    done
    [ -n "$src" ] || { warn "   没找到 $b 的可执行文件"; continue; }
    cp -p "$src" "$TOOLS/libexec/$b.bin"
    chmod +x "$TOOLS/libexec/$b.bin"
    log "   $b → tools/libexec/$b.bin"
done

# ───────────────────────── ⑦ 生成 wrapper ─────────────────────────
#
# 那 10 个运行时共享库在 U 盘上, 不在系统路径里 ⇒ 链接器找不到 ⇒
# 「error while loading shared libraries」(当初 fio 就是这么翻车的)。
#
# wrapper 在 exec 真二进制**之前**把 LD_LIBRARY_PATH 指好。
# ⚠️ **sudo 默认 env_reset 会清掉 LD_LIBRARY_PATH** ⇒ 调用方式是
#    `sudo -n <wrapper>`, 不是 `sudo -n env LD_LIBRARY_PATH=… <真二进制>`。
log "⑦ 生成 wrapper"
#
# ⚠️ **模板只有一份**: `scripts/usb_wrapper.sh.tpl` ——
#    「构建新镜像」和「给现成的盘打补丁」都从它生成 ⇒ 两边**不会**对不上。
#    (2026-11-06: 盘上的 wrapper 少列了库的**子目录** ⇒ 换个板子 fio 就
#     起不来 ⇒ 好板子被返修。而构建脚本里那另一份拷贝迟早漂。)
WRAPPER_TPL="$PROJECT_ROOT/scripts/usb_wrapper.sh.tpl"
[ -f "$WRAPPER_TPL" ] || die "找不到 wrapper 模板: $WRAPPER_TPL"
gen_wrapper() {   # $1=工具名 $2=真二进制名
    local name="$1" real="$2"
    sed -e "s|@REAL@|$real|g" "$WRAPPER_TPL" > "$TOOLS/bin/$name"
    chmod +x "$TOOLS/bin/$name"
    if grep -q '@[A-Z_]*@' "$TOOLS/bin/$name"; then
        die "wrapper 里有没替换掉的占位符: $TOOLS/bin/$name"
    fi
    log "   wrapper: tools/bin/$name"
}
gen_wrapper fio fio.bin
gen_wrapper glmark2-es2 glmark2-es2.bin
gen_wrapper glmark2-es2-wayland glmark2-es2-wayland.bin

# ───────────────────────── ⑦b 一键启动器 (原生二进制) ─────────────────────────
#
# 工人**双击**盘里的启动器就能用 —— 不开终端、不改任何设备设置。
#
# 为什么不能直接双击 start.sh: 文件管理器(Nautilus)对**可执行的文本文件**
# 默认是「显示」而不是「运行」(executable-text-activation 默认 'display'),
# 这板子也没给 application/x-shellscript 注册默认程序 ⇒ 双击只会用文本
# 编辑器把源码显示出来。想让它跑, 要么改**每台设备每个用户**的 dconf 设置,
# 要么每次右键「以程序方式运行」—— 产线上都不现实。
# 而 Nautilus 对**原生可执行文件**默认就是「运行」⇒ 这个小二进制双击就跑。
#
# 它只做一件事: 找到自己所在目录 → exec bash <目录>/start.sh。
# 应用逻辑一行没动(还在 start.sh 里)。
#
# ⚠️ **静态链接**(-static): 目标板子的 libc 版本不一定跟构建机一样 ⇒
#    静态链接的启动器换台设备照样能跑。
log "⑦b 打一键启动器"
if command -v gcc >/dev/null 2>&1; then
    if gcc -O2 -static -Wall -o "$OUT_DIR/$LAUNCHER_NAME" \
              "$PROJECT_ROOT/scripts/usb_launcher.c" 2>"$OUT_DIR/.gcc.log"; then
        chmod 755 "$OUT_DIR/$LAUNCHER_NAME"
        log "   $LAUNCHER_NAME ✓ ($(file -b "$OUT_DIR/$LAUNCHER_NAME" 2>/dev/null | cut -c1-40))"
    else
        warn "   编不出来 —— 看 $OUT_DIR/.gcc.log"
        warn "   ⇒ 工人双击 start.sh 会变成「显示源码」, 得用终端 bash start.sh"
    fi
    rm -f "$OUT_DIR/.gcc.log"
else
    warn "   没有 gcc —— 编不出启动器"
    warn "   ⇒ 工人双击 start.sh 会变成「显示源码」, 得用终端 bash start.sh"
fi

# ───────────────────────── ⑧ 安全检查: 别把核心库搬上去 ─────────────────────────
#
# LD_LIBRARY_PATH 排在系统路径**前面** ⇒ 盘上那份会盖住系统那份。
# 要是 core 库( libc / libstdc++ / ld-linux )也搬上来了, 动态链接器会拿
# 盘上那份去启动所有程序 —— 那是在拿整台机器赌。**发现就停手**。
log "⑧ 核心库检查"
core_bad=""
for so in "$SYSROOT"/usr/lib/*/libc.so.6 "$SYSROOT"/usr/lib/*/libstdc++.so.6 \
          "$SYSROOT"/usr/lib/*/libm.so.6 "$SYSROOT"/usr/lib/*/libpthread.so.0 \
          "$SYSROOT"/usr/lib/*/ld-linux-aarch64.so.1 \
          "$SYSROOT"/usr/lib/*/*/libc.so.6 "$SYSROOT"/usr/lib/*/*/libstdc++.so.6 \
          "$SYSROOT"/usr/lib/*/*/libm.so.6 "$SYSROOT"/usr/lib/*/*/libpthread.so.0 \
          "$SYSROOT"/usr/lib/*/*/ld-linux-aarch64.so.1; do
    [ -e "$so" ] && core_bad="$core_bad $so"
done
[ -z "$core_bad" ] || die "sysroot 里有核心库:$core_bad
   ⇒ LD_LIBRARY_PATH 会拿盘上那份盖住系统的 ⇒ 不能出这个镜像。
   (检查一下解包时混进了什么包 —— core 库一律不许搬。
    ⚠️ 子目录也扫: 2026-11-06 加 —— 有的包把库放在子目录里
       (usr/lib/aarch64-linux-gnu/ceph/), 只扫顶层会漏。)"
log "   没有核心库 ✓"

# ───────────────────────── ⑨ 标记 + 工人入口 ─────────────────────────
log "⑨ 写标记 + 工人入口"
cat > "$OUT_DIR/AGING_USB_MODE" <<EOF
U 盘版应用 —— 由 scripts/build_usb_image.sh 生成
构建时间: $(date '+%Y-%m-%d %H:%M:%S')
应用版本: $(sed -n 's/^Version: *//p' "$PROJECT_ROOT/deb/control" 2>/dev/null || echo unknown)
构建主机: $(uname -m) / python $PYV
EOF

# ── 读出厂参数(核数 / 旋钮上下界) ────────────────────────────────────
#   这一段只做一件事: 把**出厂闸门要用的那几个数**从镜像里读出来
#   (出厂默认核数 / 代码硬上限 / 旋钮 max / 旋钮 min / 前端夹子 / 兜底在不在)。
#
#   ⚠️ **2026-11-16: 原来这里还会生成「版本.txt」**(给产线认盘用的版本戳) ——
#     **用户定了: 盘上那几个 txt 不需要, 用户知道怎么用就行, 不用管版本问题**
#     ⇒ 版本戳**去掉了** ⇒ 镜像里不再有「版本.txt」。
#     ⇒ 下面这些读取**一根都没删** —— 它们是**出厂闸门的输入**, 不是版本信息。
#   ⚠️ **这里只读文本**, 不执行镜像里的任何东西。
# ⚠️ **2026-11-10: 「出厂默认」必须从 `defaults.cpu` 段里读** —— 以前是
#   「文件里第一条 `threads:`」(grep -m1)⇒ 哪天别的段里也出现一个
#   `threads:`, 读到的就**不是 cpu 的那个** ⇒ 而这个数要拿去做**交叉校验**
#   (见下面「title 里的默认核数」那道闸门)⇒ 读错 = 误拦好镜像。
#   ⇒ 用 awk 顺着 `defaults:` → `cpu:` 找, **认段落不认先后**。
# ⚠️⚠️ **2026-11-10 修: 「段落隔离」原来根本没生效**
#   规则顺序踩了坑 —— 「清零」那条(`in_cpu && /^  [a-zA-Z_]+:/`)写在
#   **后**面, 而前一条(`in_def && /^  [a-zA-Z_]+:/`)**先 `next` 掉了**
#   ⇒ **清零那条永远轮不到** ⇒ 离开 `cpu:` 段(比如走到 `gpu:`)时
#   `in_cpu` **不会**清掉 ⇒ 万一 `defaults.cpu` 里没有 `threads:` 而
#   **别的段**有同名键, 读出来的就是**别的段的数** ⇒ 出厂默认算错 +
#   下面那道闸门拿错的数对账(误拦好镜像)。
#   ⇒ 现在**一个规则里**就把话说全: 2 空格键是 `cpu:` 才进, 否则**出**。
_cfg_threads="$(awk '
    /^defaults:[[:space:]]*$/ { in_def = 1; next }
    /^[^[:space:]#]/            { in_def = 0; in_cpu = 0; next }
    in_def && /^  [a-zA-Z_]+:/  {
        if ($0 ~ /^  cpu:[[:space:]]*$/) in_cpu = 1; else in_cpu = 0;
        next
    }
    in_cpu && /^[[:space:]]+threads:/ {
        sub(/#.*/, "")
        gsub(/[^0-9]/, "")
        print
        exit
    }
' "$OUT_DIR/config.yaml" 2>/dev/null || true)"
# ⚠️ 末尾的 `|| true`: 读不到**不是**致命错(下面那句 `_code_cap="${_code_cap:-0}"`
#    就是为「读不到」准备的 ⇒ 读不到按 0 处理, 后面那道闸门会拦住)⇒
#    但 pipefail 下 `grep` 没命中(退出码 1)会让**整条管道**失败 ⇒
#    打包在读参数这一步就中止 ⇒ 明明只是「读不到一个数」。
_code_cap="$(grep -m1 -E '^MAX_STRESS_THREADS[[:space:]]*=' "$OUT_DIR/server/tests/cpu.py" 2>/dev/null \
                | sed -e 's/[^0-9]*\([0-9]\+\).*/\1/' || true)"
_cfg_threads="${_cfg_threads:-0}"
_code_cap="${_code_cap:-0}"
# 旋钮能拧到几核 = 页面上那个输入框的 max(从镜像里的 index.html 读)
# ⚠️ **2026-11-09 晚(更晚)加的**: 默认值从 8 改成 4 之后, 「满核警告」如果
#   继续看**出厂默认**就永远触发不了(默认是 4)⇒ 而旋钮**照样能拧到 8**
#   ⇒ 警告必须看**用户拧得到几核**(= min(旋钮 max, 代码硬上限))。
_knob_max="$(grep -m1 -oE 'tests\[t\.name\]\.threads[^>]*max="[0-9]+"' \
            "$OUT_DIR/static/index.html" 2>/dev/null \
            | grep -oE 'max="[0-9]+"' | grep -oE '[0-9]+' || true)"
_knob_max="${_knob_max:-0}"
# ⚠️ **2026-11-10 新加: 旋钮的「下界」也要读出来** —— 用户点名:
#   「cpu核数控制在最低是1,最高是8」
#   ⇒ 页面上那个输入框的 `min` **必须是 1**。
#   下界是 0 的旋钮 = 「0 = 自动 = 按核数 = 满核」那条路**还开着** ⇒ 那正是
#   2026-11-04 实测**会把板子压死**的那一档 ⇒ 这样的盘不许打出来。
# ⚠️ **读不到也算不合格**(值 = 0)—— 宁可拦住, 也不放一个「下界不明」的盘
#   出去(那个输入框的写法一变, 正则就可能读空)。
_knob_min="$(grep -m1 -oE 'tests\[t\.name\]\.threads[^>]*min="[0-9]+"' \
            "$OUT_DIR/static/index.html" 2>/dev/null \
            | grep -oE 'min="[0-9]+"' | grep -oE '[0-9]+' || true)"
_knob_min="${_knob_min:-0}"
# ⚠️⚠️ **2026-11-10 新加: 前端那道夹子的常量也得读出来** ——
#   「范围 1~8」这个事实**散在三处**:
#     ① `static/index.html` 的 min/max(旋钮本身)
#     ② `static/app.js` 的 THREADS_MIN / THREADS_MAX(提交前的那道夹子)
#     ③ `server/tests/cpu.py` 的 MAX_STRESS_THREADS(后端硬上限)
#   ⇒ **只查 ① 是不够的**: ② 被改坏(比如放宽成 0..999)⇒ 打包闸门**放行**
#   ⇒ 镜像带着一道**失效的夹子**出厂 ⇒ 「填 0 就回到满核」那条路又回来了
#   (2026-11-04 实测会把板子压死的那一档)⇒ 闸门必须**两边都读、都比对**。
_app_min="$(grep -m1 -oE 'THREADS_MIN = [0-9]+' "$OUT_DIR/static/app.js" 2>/dev/null \
            | grep -oE '[0-9]+' || true)"
_app_max="$(grep -m1 -oE 'THREADS_MAX = [0-9]+' "$OUT_DIR/static/app.js" 2>/dev/null \
            | grep -oE '[0-9]+' || true)"
_app_min="${_app_min:-0}"
_app_max="${_app_max:-0}"
# ⚠️ **2026-11-10 新加: 旋钮 title 里写着的「默认 N 核」也要读出来** ——
#   那是 `config.yaml` 的 `defaults.cpu.threads` 的**第二份拷贝**(人看的
#   那一份)⇒ 改了一处忘了另一处 ⇒ **工人看到的提示就是错的**(框上写
#   「默认 4 核」, 实际默认是 6 核)⇒ 这跟「界面跟报告对不上」是同一类毛病。
#   ⇒ 下面那道闸门拿它跟 `_cfg_threads` 对账。
_knob_def="$(grep -m1 -oE 'tests\[t\.name\]\.threads[^>]*' "$OUT_DIR/static/index.html" 2>/dev/null \
            | grep -oE 'title="默认 [0-9]+ 核' | grep -oE '[0-9]+' || true)"
_knob_def="${_knob_def:-0}"
_eff=99                        # 出厂默认(受硬上限夹住); 99 = 不设限
if [ "$_cfg_threads" -gt 0 ] 2>/dev/null; then _eff=$_cfg_threads; fi
if [ "$_code_cap" -gt 0 ] 2>/dev/null && [ "$_code_cap" -lt "$_eff" ]; then _eff=$_code_cap; fi
_reach=99                      # 用户拧得到的上限(旋钮 max ∧ 代码硬上限)
if [ "$_knob_max" -gt 0 ] 2>/dev/null; then _reach=$_knob_max; fi
if [ "$_code_cap" -gt 0 ] 2>/dev/null && [ "$_code_cap" -lt "$_reach" ]; then _reach=$_code_cap; fi

# ── 出厂断言: 这根盘**不许**能压到**超过核数** ──────────────────────
#
#   ⚠️ **2026-11-09 晚: 这条断言的口径改了(用户授权)** —— 原来是「不许能
#   压到 7 核以上」(那时上限是 6 核, 满核 8 线程 = 过应力 ⇒ 板子成批硬
#   复位, 「宁可打不出来, 也不打出一根满核 8 线程的盘」)。现在上限放回
#   **8 核 = 满核**(用户决定: 「既然降到 5 核都还是会重启, 那就直接改回
#   八核默认, 我可以手动降低核心 …… 我先找到一个平衡点再来修改默认
#   参数」)⇒ 断言改成「**不许超过核数**」—— 它守的是「别做出一个能让
#   板子压到比核数还多的盘」(那种是配置写坏了), 不再代替「不许满核」。
#
#   ⚠️ **满核 = 过应力这件事没消失** ⇒ 满核时**必须警告**, 让产线知道
#   「开跑前先在页面上把『线程数』调低」。
if [ "$_eff" -gt 8 ] 2>/dev/null; then
    die "这镜像的出厂默认是 $_eff 核(>8 = 比核数还多 ⇒ 配置写坏了)
     ⇒ 修法: ① config.yaml 的 cpu.threads 改成 ≤ 8(出厂默认建议 4)
              ② 或在 server/tests/cpu.py 里保留 MAX_STRESS_THREADS = 8 这个硬上限"
fi
if [ "$_code_cap" -gt 8 ] 2>/dev/null; then
    die "代码里的硬上限是 $_code_cap 核(>8 = 比核数还多 ⇒ 代码写坏了)
     ⇒ 修法: server/tests/cpu.py 的 MAX_STRESS_THREADS 改回 8"
fi
if [ "$_code_cap" -eq 0 ] 2>/dev/null; then
    warn "代码里没有 MAX_STRESS_THREADS 硬上限 —— 只靠 config.yaml 兜着
     ⇒ 页面「线程数」旋钮一改就能压到 8 核 ⇒ 建议把硬上限加回去"
fi
# ⚠️⚠️ **2026-11-10 新加的闸门 ⑦: 出厂默认**读不到** ⇒ 拦下**
#   `defaults.cpu.threads` 读不出来就是 0。两种可能, **都不能放行**:
#     · 配置里**没这个键** ⇒ 出厂默认不明 ⇒ 应用那边会按「没配 ⇒ 0 ⇒
#       被下限 1 核夹住」跑(只压 1 核), 而闸门会以为默认是硬上限(8)
#       ⇒ **界面说 8、实际压 1** ⇒ 正是这套系统栽过的「对不上」;
#     · 配置里写的是 **0** ⇒ 0 从 2026-11-10 起**不是合法值**(被夹到下限 1)。
#   ⇒ 一律**读不出一个可信的出厂默认** ⇒ 宁可拦住, 不出这种盘。
#   ⇒ 放在「出厂默认 > 8」那道**之后**: 那种配置(0 或没配 + 没有硬上限)
#     先由那道报「比核数还多」, 说法更贴近它真正的毛病。
if [ "$_cfg_threads" -eq 0 ] 2>/dev/null; then
    die "读不到 config.yaml 里 defaults.cpu.threads(读到的是 0)
     ⇒ 出厂默认不明 ⇒ 应用那边会按「下限 1 核」跑, 而这里会以为默认是硬上限
     ⇒ **界面跟实际对不上**
     ⇒ 修法: config.yaml 的 defaults.cpu.threads 写成一个 1~8 的整数"
fi
# ⚠️⚠️ **2026-11-10 新加的闸门: 旋钮下界必须是 1**
#   (用户点名授权: 「cpu核数控制在最低是1,最高是8」+「加(推荐)」
#    —— 在「打包脚本加不加『页面旋钮下界必须是 1』的闸门」这一问里选的「加」)
#   ⇒ 下界 0 的旋钮 = 「0 = 自动 = 按核数 = **满核 8**」那条路还开着 ⇒ 那正是
#     2026-11-04 实测**会把板子压死**的那一档 ⇒ 这样的镜像**不许打出来**。
#   ⇒ **读不到 `min` 也拦**(值 = 0): 宁可拦住, 也不放一个「下界不明」的盘
#     出去(那个输入框的写法一变, 正则就可能读空)。
if [ "$_knob_min" -ne 1 ] 2>/dev/null; then
    die "页面上「线程数」旋钮的下界是 $_knob_min(必须 = 1)
     ⇒ 修法: static/index.html 那个输入框写成 min=\"1\" max=\"8\"
     ⇒ 下界 0 = 「0 = 自动 = 按核数 = 满核」那条路还开着(2026-11-04 实测
       会把板子压死); 下界读不到 = 那个输入框的写法变了, 也要一起改"
fi
# ⚠️⚠️ **2026-11-10 新加的闸门 ④: 前端那道夹子的常量必须跟旋钮一致**
#   —— 「范围」这个事实散在 ①index.html(旋钮) / ②app.js(夹子) /
#   ③cpu.py(后端硬上限) 三处, 闸门**三处都要看**。
#   ⇒ 只查 ① 的话, ② 被拆了(改成 0..999)闸门**照样放行**⇒ 出厂的镜像
#     里带着一道**失效的夹子** ⇒ 「填 0 = 满核」那条路又回来了。
if [ "$_app_min" -ne "$_knob_min" ] 2>/dev/null || [ "$_app_max" -ne "$_knob_max" ] 2>/dev/null; then
    die "前端夹子的范围(app.js: THREADS_MIN=$_app_min, THREADS_MAX=$_app_max)
     与页面旋钮的范围(index.html: min=$_knob_min, max=$_knob_max)**对不上**
     ⇒ 修法: static/app.js 那道夹子的常量必须跟 static/index.html 的
       min/max 一致(下限 1 / 上限 8)
     ⇒ 两处对不上 = 有一处被改坏了(常见的: 只改了旋钮, 忘了夹子)
     ⇒ 读不到 = 那道夹子被拆了或写法变了 ⇒ 宁可拦住, 不放一个
       「填 0 就回到满核」的盘出去"
fi
# ⚠️⚠️ **2026-11-10 新加的闸门 ⑤: 旋钮不许超过代码里的硬上限**
#   —— 旋钮 max=8 而 `MAX_STRESS_THREADS`=4 时, 工人填 8、**实际只压 4** ⇒
#   **界面显示的核数 ≠ 实际压的核数** ⇒ 这正是这套系统栽过的跟头
#   (「界面跟报告对不上」)⇒ 宁可拦住, 也不出这种盘。
if [ "$_code_cap" -gt 0 ] 2>/dev/null && [ "$_knob_max" -gt "$_code_cap" ] 2>/dev/null; then
    die "页面旋钮能拧到 $_knob_max 核, 但代码里的硬上限只有 $_code_cap 核
     ⇒ 工人填 $_knob_max、实际只压 $_code_cap 核 ⇒ **界面跟实际对不上**
     ⇒ 修法: static/index.html 那个输入框的 max 必须 ≤ server/tests/cpu.py
       里的 MAX_STRESS_THREADS(现在是 8; 默认值 ≠ 上限, 别把上限一起降了)"
fi
# ⚠️ **2026-11-10 新加的闸门 ⑥: 旋钮 title 里的「默认 N 核」必须等于
#   config.yaml 的 `defaults.cpu.threads`** —— 那是同一个数的**两份拷贝**
#   (人看的那一份在 title 里)⇒ 改一处忘了另一处 ⇒ 工人看到的提示就是错的。
if [ "$_cfg_threads" -gt 0 ] 2>/dev/null && [ "$_knob_def" -gt 0 ] 2>/dev/null \
   && [ "$_knob_def" -ne "$_cfg_threads" ] 2>/dev/null; then
    die "旋钮提示里写「默认 $_knob_def 核」, 但 config.yaml 的 defaults.cpu.threads
     是 $_cfg_threads 核 ⇒ **同一件事两份拷贝, 对不上** ⇒ 工人的提示是错的
     ⇒ 修法: static/index.html 那个输入框的 title 改成「默认 $_cfg_threads 核(…)」"
fi
# ⚠️ **2026-11-09 晚(更晚): 默认值定在 4 核, 上限仍是 8**(用户点名授权:
#   「确定了, 默认四核, 但是像现在这样支持用户自己选择核数, 四核比较保险」)
#   ⇒ **默认这一档现在是保险档**(4 核 + 应用自己的背景 ≈ 5.7 核, 离
#     「整板 ≈ 7 核」的天花板有余量);
#   ⇒ 但**旋钮照样能拧到 8** ⇒ 这条「满核 = 过应力」的警告**必须跟着
#     「用户拧得到几核」走**(`$_reach` = min(旋钮 max, 代码硬上限)),
#     **不能跟着出厂默认走** —— 默认改成 4 之后, 若还看 `$_eff`(那是 4),
#     这条警告就**永远不会触发**了, 产线就收不到「别往上调」的提醒
#     ⇒ **这条改动是让警告多触发, 不是让它少触发**。
if [ "$_reach" -ge 8 ] 2>/dev/null; then
    warn "这镜像的旋钮能拧到**满核 $_reach 线程**(出厂默认是 $_eff 核)
     ⇒ 满核是过应力那一档(2026-11-04 实测会硬复位)
     ⇒ **开跑前请确认页面上 CPU 的「线程数」**, 别往上调(拧到 8 = 满核)"
fi
log "   出厂断言: 出厂默认 $_eff 核 / 旋钮上限 $_reach 核(≤8) / 旋钮下限 $_knob_min 核✓"

_dead_guard="无"
if grep -rq 'cpu_evidence_cut_short' "$OUT_DIR/server/" 2>/dev/null; then _dead_guard="有"; fi
# ⚠️ **不再生成「版本.txt」**(2026-11-16 用户定的): 「盘上那几个 txt 文件不需要,
#   用户知道怎么用就行了, 不用管这些版本问题」⇒ 镜像里**不再带版本戳**。
#   ⇒ 原来那套「怎么确认手上这根盘是哪一版」的三条 grep 也就没了 —— 它本来
#     就是给产线查旧盘用的, 现在不用查了。
#   ⚠️ **下面这几行仍然要在** —— 它们是**出厂闸门**(核数默认/上限/旋钮上下界
#     和「死在加压途中 ⇒ 判 failed」的兜底有没有带上), 不是版本戳:
#     ① $_cfg_threads / $_code_cap / $_reach / $_knob_min 的断言在上面;
#     ② $_dead_guard 只用来**校验兜底在不在**。
#   ⇒ 「怎么启动」那份说明(`怎么启动.txt`)**也不写了**(同一天, 用户: 「那个
#     文档也不需要」)⇒ 镜像里**一个 txt 都不带**(只有 `requirements.txt`,
#     那是 pip 用的, 不是给人看的说明)。
if [ "$_dead_guard" != "有" ]; then
    # ⚠️ **只是提醒, 不是拦**(跟去掉版本戳之前一样 —— 原来这个信息只写在
    #   版本戳里给人看, 没有当过闸门)。要不要升成硬闸门, 由用户定。
    warn "⚠️  代码里找不到 cpu_evidence_cut_short ⇒ 「死在加压途中 ⇒ 判 failed
   不放行」这条兜底**没带上**(原本只是印在版本戳里的信息, 现在印在这儿)"
fi
log "   出厂兜底: 「死在加压途中 ⇒ 判 failed 不放行」$_dead_guard"

# ⚠️ **不再生成「怎么启动.txt」**(2026-11-16 用户定的): 「盘上那几个 txt
#   文件不需要, 用户知道怎么用就行了」⇒ **用法说明也不写**。
#   ⇒ 工人怎么用: 双击盘里的「双击打开老化测试」(原生二进制, §⑦b) ——
#     文件名自己把话说完了。
#   ⚠️ **下面几行不是「说明」, 是出厂闸门的输出, 一根都没删** ——
#     ① 核数出厂断言(上面那段);
#     ② 「死在加压途中 ⇒ 判 failed 不放行」那条兜底在不在(上面那段)。

# ───────────────────────── ⑩ 自检 ─────────────────────────
#
# ⚠️ **这一步会执行刚解包出来的二进制**(fio / glmark2)。那是从 .deb 里来的
#    外部代码 —— 构建脚本默认就执行它, 等于「构建时替产线跑一遍陌生代码」。
#    所以它**可以关掉**(`--no-self-check`), 关掉时只做静态检查。
#    要跑自检的场景: 在板子上构建(那台机器上的二进制是可信的)。
log "⑩ 自检"
if [ "$SELF_CHECK" = "0" ]; then
    warn "   --no-self-check: 不执行刚解出来的二进制 (只做静态检查)"
else
    if [ -x "$TOOLS/bin/fio" ]; then
        if out="$("$TOOLS/bin/fio" --version 2>&1)"; then
            log "   fio 能起来 ✓ ($(echo "$out" | head -1))"
        else
            warn "   fio 起不来: $(echo "$out" | head -3)"
            warn "   ⇒ 这镜像在板子上 fio 项会判 error。检查 sysroot 里 .so 齐不齐。"
        fi
    fi
    if [ -x "$TOOLS/bin/glmark2-es2" ]; then
        if out="$("$TOOLS/bin/glmark2-es2" --help 2>&1)"; then
            # ⚠️ 用 here-string 不用管道: `grep -q` 命中就退出 ⇒ 上游
            #    `echo` 会吃 SIGPIPE(141) ⇒ pipefail 下被当成「没找到」。
            if grep -q -- "--data-path" <<<"$out"; then
                log "   glmark2 支持 --data-path ✓"
            else
                warn "   glmark2 的 --help 里没有 --data-path —— wrapper 加的参数它不认"
                warn "   ⇒ GPU 项会起不来。glmark2 版本不对?"
            fi
        else
            warn "   glmark2 起不来: $(echo "$out" | head -3)"
        fi
    fi
fi
[ -x "$OUT_DIR/venv/bin/python" ] && log "   venv ✓"
[ -f "$OUT_DIR/AGING_USB_MODE" ] && log "   标记 ✓"

# ───────────────────────── ⑩b 「换台板子还能用吗」检查 ─────────────────────────
#
# ⚠️ **这一步是静态的**(只解析 ELF 头, **不执行**盘里的任何二进制) ——
#    所以就算加了 `--no-self-check` 它也照跑。
#
#    它问的是: 每个依赖库, 到了**别的板子**上还找得到吗?
#    链接器的找法: RPATH → LD_LIBRARY_PATH(wrapper 给的) → RUNPATH
#                 → ld.so.cache → 标准目录
#    ⇒ 「**只能靠库里写死的绝对路径(RUNPATH)找到**」= 危险: 那个路径是
#      **目标板子**的 ⇒ 换个没这目录的板子就 rc=127「起不来」
#      (2026-11-06 实测: libceph-common.so.2 ⇒ eMMC 项 error ⇒
#       **好板子被当成坏板子返修**)
#
# ⚠️ 搜索路径**必须**跟 §⑦ wrapper 里那份一致(两边都写着同一串 glob)
#    ⇒ `tests/test_usb_image_anchors.py` 会静态比对这两份, 不一致就红。
log "⑩b 检查「换台板子还能用吗」(静态解析 ELF, 不执行盘里的二进制)"
#
# ⚠️ **这一关的判据前提**(2026-11-11 补): 「出厂镜像提供」那一档要拿
#    **出货镜像基线**(`deb/image-baseline.txt`)对账 —— 提供这个库的**包**
#    在基线里才算「出厂镜像提供」。
#    ⇒ 拿「这台构建机的 /lib 里有没有」当判据 = **假绿**(开发期
#      `apt install fio` 拖进来的 ceph/gluster 那一族根本不在出厂镜像里
#      ⇒ 换台没装 ceph 的板子 fio rc=127 ⇒ **好板子被返修**;
#      2026-11-06 实测就是这个坑)。
#    ⇒ **基线读不到 ⇒ 这一关「判不了」⇒ 停手**, 绝不能出一个
#      「没判过」的镜像(判据缺一半 = 假绿 = 坏镜像出厂)。
USB_BASELINE="$PROJECT_ROOT/deb/image-baseline.txt"
if [ ! -f "$USB_BASELINE" ]; then
    die "找不到出货镜像基线 $USB_BASELINE ⇒ 「这个库在别的板子上还找得到吗」
     这一关**判不了**⇒ 不能出这个镜像。
     修法: 生成基线(deb/gen_image_baseline.py)或把它放进仓库。"
fi
if [ -f "$PROJECT_ROOT/scripts/check_usb_selfcontained.py" ]; then
    _rc=0
    python3 "$PROJECT_ROOT/scripts/check_usb_selfcontained.py" "$TOOLS" || _rc=$?
    # ⚠️ 退出码有**三档**(见那个脚本的说明):
    #   0 = 每个库在别的板子上都找得到
    #   1 = **真问题**(靠写死的路径 / 镜像里没有 / 缺)
    #   3 = **下不了结论**(判据不全: 读不到基线 / 认不出归属包)⇒ **不是**「板子坏了」
    if [ "$_rc" = "3" ]; then
        die "「换台板子还能用吗」这一关**下不了结论**(判据不全)⇒ 不能出这个镜像。
     查: ① 上面那行有没有说「读不到基线 / 认不出归属包」
         ② 这台构建机上有没有 dpkg 的 files-list(/var/lib/dpkg/info/*.list)
         ③ $USB_BASELINE 在不在(上面已经查过)"
    elif [ "$_rc" != "0" ]; then
        die "这根盘在**别的板子**上起不来(见上面)⇒ 不能出这个镜像。
   修法: ① wrapper 的搜索路径带上库所在的**子目录**(§⑦)
        ② 或者把缺的 .deb 也解进 tools/root(§⑥ USB_PKGS)
        ③ 「⚠ **镜像里没有**」那一档 ⇒ 提供这些库的 .deb 也解进 tools/root"
    fi
else
    die "找不到 scripts/check_usb_selfcontained.py ⇒ 「换台板子」这一关
     **压根没跑**⇒ 不能出这个镜像(以前是 warn ⇒ 坏镜像照样出厂)。"
fi

# ⭐⭐⭐ **可搬迁自检** —— 把镜像**整个挪到另一个目录**再跑一遍。
#
#   为什么必须做: 镜像是在**临时构建目录**里打的(形如 /tmp/aging-usb-image),
#   venv 里那些 console script(uvicorn/pip/fastapi…)的第一行因此**写死了
#   构建路径**(`#!/tmp/aging-usb-image/venv/bin/python3`)⇒ 盘插到**别的设备**
#   上那个路径根本不存在 ⇒ 内核 "bad interpreter" ⇒ 服务起不来 ⇒
#   而桌面双击**没有终端** ⇒ 工人只看到「点了没反应」(2026-11-05 实测:
#   本机能起来纯粹是因为构建目录还没被删掉)。
#
#   ⇒ 这里直接把镜像挪走再跑: 挪之前能跑、挪之后跑不了 = 里面有写死的路径。
#   ⇒ 挪完再挪回来; 中途要是 die 了, 镜像留在 <OUT_DIR>-reloc-check,
#     报错里写清楚了在哪儿。
log "   可搬迁自检 (挪到别的路径再跑一遍)"
RELOC_DIR="${OUT_DIR}-reloc-check"
if [ -e "$RELOC_DIR" ]; then
    warn "   (自检目录已存在, 跳过挪动: $RELOC_DIR)"
else
    mv "$OUT_DIR" "$RELOC_DIR"
    if "$RELOC_DIR/venv/bin/python3" -m uvicorn --version >/dev/null 2>&1; then
        log "   ✓ 挪走后 venv 照样能跑 (可搬迁)"
        mv "$RELOC_DIR" "$OUT_DIR"
    else
        die "挪到 $RELOC_DIR 之后 venv 起不来 ⇒ 镜像里有写死的绝对路径
     ⇒ 盘插到别的设备上必然失败(新设备上双击「双击打开老化测试」没反应)。
     ⇒ 应用侧的正确做法: 用 <venv>/bin/python3 -m uvicorn, 别调 console script。
     ⇒ 镜像现在留在: $RELOC_DIR"
    fi
fi

# 应用**不许**调 venv 里的 console script —— 它们的 shebang 写死构建路径。
# (start.sh 已改成 `python3 -m uvicorn` / `python3 -m pip`; 这里防回退)
#
# ⚠️ **判据不能写成 `if grep ... | head -5; then`** (2026-11-09 修):
#    管道的退出码取自**最后一个命令(head)**, 它**永远成功** ⇒
#    **没匹配也会进 then 分支** ⇒ 这道闸门**恒为真** ⇒
#    每次打包都在最后一步 die 掉(而镜像是好的、start.sh 是干净的)⇒
#    **新镜像出不来 ⇒ 产线一直用旧盘 ⇒ 板子成批硬复位**。
#    ⇒ 必须**先把匹配结果存进变量, 再判非空**。
# ⚠️ 末尾的 `|| true`: **没匹配是好事**(这道闸门要的就是「没有」)⇒
#    grep 退出码 1; 而 `head -5` 命中就退出 ⇒ 上游吃 SIGPIPE(141) ⇒
#    pipefail 下这一整条会被当成失败 ⇒ 打包在最后一步莫名中止
#    (而镜像其实是好的)。⇒ 这里明确告诉 shell「这一条失败也没关系」。
_bad="$(sed -e 's/#.*//' "$OUT_DIR/start.sh" 2>/dev/null \
        | grep -nE '\$VENV_DIR"?/bin/' \
        | grep -v '/bin/python' | head -5 || true)"
if [ -n "$_bad" ]; then
    printf '%s\n' "$_bad"
    die "start.sh 里还在直接调 venv 的 console script ⇒ 换台设备必坏
     ⇒ 一律改成 \"\$VENV_DIR\"/bin/python3 -m <模块>"
fi
log "   start.sh 不调 console script ✓"

log ""
log "✅ 镜像打好了: $OUT_DIR"
log ""
log "下一步:"
log "  1. 烧到 U 盘 (ext4!):"
log "       sudo /sbin/mkfs.ext4 -L AGING /dev/sdX"
log "       sudo mkdir -p /mnt/aging && sudo mount /dev/sdX /mnt/aging"
log "       sudo cp -a $OUT_DIR/. /mnt/aging/"
log "       sudo chmod a+rwx /mnt/aging   # 挂载点本身也要可写"
log "  2. 在板子上插好盘, 在文件管理器里点一下这个盘(会挂上), 双击盘里的「双击打开老化测试」"
log ""
log "⚠️ sudoers **不用改**: 应用让 sudo 跑的是 /usr/bin/timeout(或 /usr/bin/env),"
log "   盘上的 fio/glmark2 只是它的参数 ⇒ 产线现有的白名单继续有效。"

"""回归测试: **打包/产物这一组不许再漂**(2026-11-16 全项目复查的 E 组)。

这一组毛病的共同点是: **坏东西悄悄进了产线**。
  ① 同版本号重打包 ⇒ `dist/` 里的同名包被**静默覆盖**;
  ② 打包中途失败 / 校验没过 ⇒ `dist/` 里躺着一个**半个包**或**没过闸的包**;
  ③ `deb/control` 的版本号**没跟上代码** ⇒ 每次重打都是同一个文件名;
  ④ `scripts/deploy.sh` 里 `apt-get install ... | tail` ⇒ **apt 失败被管道吞掉**,
     照样打印「装好」;
  ⑤ `deploy.sh` 装 focal 的 `chromium-browser` ⇒ 那是 **snap 空壳**, 装了也
     没有能用的 chromium ⇒ 报告 PDF 导不出来;
  ⑥ 桌面图标里的 `Exec` 写死**开发机路径** ⇒ 装到别的机器上点了没反应;
  ⑦ `scripts/force_restart.sh` 一把 `kill -9` **机器上所有 uvicorn** ⇒
     别人的服务陪葬;
  ⑧ `deb/postinst` 把 `chown` 失败 **`|| true` 静默吞掉** ⇒ 数据目录没改成
     工人所有 ⇒ 工人存不进历史记录, 而没人知道为什么。

**全部是静态检查 —— 不打包、不解包、不跑包里的任何东西、不动 dist/。**
跑法: .venv/bin/python -m tests.test_packaging_artifacts
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

FAILS = []
CHECKS = 0


def check(cond, msg, extra=""):
    global CHECKS
    CHECKS += 1
    if cond:
        print("    ✓ " + msg)
    else:
        FAILS.append(msg)
        print("    ✗ " + msg + ("  → " + str(extra) if extra else ""))


def section(title):
    print("\n" + title)



def deb_source_files():
    """**进 deb 包的那些源文件**(相对仓库根) —— 改了它们就等于改了包的内容。

    ⚠️ 名单照着 `scripts/build_deb.sh` 的拷贝清单抄:
      · `server/` 整个树、`static/` 整个树;
      · `scripts/` 里那几个(check_deps.sh / install_deps.sh /
        install_desktop_icon.sh / uninstall.sh);
      · `config.yaml` / `requirements.txt` / `start.sh`;
      · `deb/` 里的 control / conffiles / postinst / prerm / postrm /
        aging-test.desktop。
    ⇒ **不在这个名单里的改动不算「包过期了」** —— 比如
      `scripts/build_usb_image.sh`(那是 U 盘镜像的脚本, 不进 deb)。
    """
    out = []
    for top in ("server", "static"):
        for root, dirs, files in os.walk(os.path.join(REPO, top)):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in files:
                if fn.endswith(".pyc"):
                    continue
                out.append(os.path.join(root, fn))
    for fn in ("check_deps.sh", "install_deps.sh", "install_desktop_icon.sh",
               "uninstall.sh", "clock_sync.sh",
               "config.yaml", "requirements.txt", "start.sh"):
        p = os.path.join(REPO, "scripts", fn)
        if not os.path.exists(p):
            p = os.path.join(REPO, fn)
        if os.path.exists(p):
            out.append(p)
    for fn in ("control", "conffiles", "postinst", "prerm", "postrm",
               "aging-test.desktop"):
        p = os.path.join(REPO, "deb", fn)
        if os.path.exists(p):
            out.append(p)
    return out


def newest_source_mtime():
    """进包的那些源文件里, 最新的修改时间。"""
    return max((os.path.getmtime(p) for p in deb_source_files()
                if os.path.exists(p)), default=0)


def read(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as fh:
        return fh.read()


def strip_comments(text):
    """去掉 shell 的 # 注释行 (行尾注释也去掉) —— 注释里的话不算数。"""
    out = []
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            continue
        # 行尾注释: 不在引号里的 # 之前的内容
        line = re.sub(r"(?<![\"'])[#][^\"']*$", "", line)
        out.append(line)
    return "\n".join(out)


build_deb = read("scripts", "build_deb.sh")
build_deb_live = strip_comments(build_deb)
deploy = read("scripts", "deploy.sh")
deploy_live = strip_comments(deploy)
icon = read("scripts", "install_desktop_icon.sh")
icon_live = strip_comments(icon)
restart = read("scripts", "force_restart.sh")
restart_live = strip_comments(restart)
postinst = read("deb", "postinst")
postinst_live = strip_comments(postinst)
control = read("deb", "control")

# ══════════════════════════════════════════════════════════════════════
section("【1】build_deb.sh: 同版本号不许静默覆盖 dist/ 里的同名包")

check('[ -e "$DEB_FILE" ]' in build_deb_live,
      "打包前查了同名包存不存在",
      "没有这道闸 ⇒ 同名包被静默覆盖")
# 闸后面必须跟着「停下来」, 不能只是警告
m = re.search(r'if \[ -e "\$DEB_FILE" \]; then(.*?)\nfi', build_deb_live, re.S)
check(bool(m) and "die" in m.group(1),
      "同名包已存在 ⇒ 停下来 (die), 不是只打一句警告",
      (m.group(1)[:120] if m else "没找到这道闸"))
# 闸的位置必须在真正 build **之前**
i_gate = build_deb_live.find('[ -e "$DEB_FILE" ]')
i_build = build_deb_live.find("dpkg-deb --root-owner-group --build")
check(0 < i_gate < i_build,
      "闸在 build 之前 (不是打完才发现同名)", (i_gate, i_build))

section("【2】build_deb.sh: 半成品 / 没过闸的包不进 dist/")

# 直接把包打进 dist/ 的写法已经不许有了
check('dpkg-deb --root-owner-group --build "$STAGING" "$DEB_FILE"' not in build_deb_live,
      "不再直接把包打进 dist/ (会留下半个包)", None)
check('TMP_DEB=' in build_deb_live,
      "包先打在 build/ 下的临时文件里", None)
check(re.search(r'mv\s+"\$TMP_DEB"\s+"\$DEB_FILE"', build_deb_live) is not None,
      "临时文件才搬进 dist/", None)

# 顺序: **先校验, 后进 dist/**
i_verify = build_deb_live.find("verify_deb.sh")
i_mv = build_deb_live.find('mv "$TMP_DEB" "$DEB_FILE"')
check(0 < i_verify < i_mv,
      "⚠️ 校验在「进 dist/」之前 (校验不过的包压根不该进 dist/)",
      (i_verify, i_mv))
# 校验失败那条路必须把临时包挪走, 且不能留在 dist/
m_fail = re.search(r"if ! bash .*verify_deb\.sh.*?then(.*?)\nfi", build_deb_live, re.S)
check(bool(m_fail) and ("mv" in m_fail.group(1)),
      "校验没过 ⇒ 临时包被挪走(不是留在 dist/)",
      (m_fail.group(1)[:160] if m_fail else "没找到"))

section("【3】deb/control 的版本号不许跟 dist/ 里已有的包撞")

m = re.search(r"^Version:\s*(\S+)", control, re.M)
ver = m.group(1) if m else ""
pkg = re.search(r"^Package:\s*(\S+)", control, re.M)
pkg = pkg.group(1) if pkg else "aging-test"
check(bool(ver), "deb/control 里有版本号", None)
dist = os.path.join(REPO, "dist")
existing = []
if os.path.isdir(dist):
    existing = sorted(f for f in os.listdir(dist) if f.endswith(".deb"))
# 包名带架构: 产出名 = <pkg>_<ver>_<arch>.deb
collision = [f for f in existing
             if f.startswith("%s_%s_" % (pkg, ver))]
# ⚠️ **2026-11-16 改口径**: 原来这条是「同名包不许存在」⇒ 但**打完包之后
#   它必然存在**(同名包正是刚打出来那个)⇒ 包一打出来这条就永远红, 是个
#   **假闸门**。
#   ⇒ 真正要守的是**「版本号跟着代码走」**: 如果 `dist/` 里已经有当前版本的包,
#     那它**必须是现在这份代码打的**(内容对得上)⇒ 对不上就是「改了代码却
#     没重打包」, 那才是真毛病(产线装上去跑的是旧代码)。
#     对得上 ⇒ 一切正常(包在, 代码也在包里)。
if not collision:
    check(True, "版本 %s 还没打过包(dist/ 里没有同名包) —— 正常(还没出包)" % ver)
else:
    newest = max(collision,
                 key=lambda f: os.path.getmtime(os.path.join(dist, f)))
    deb_mtime = os.path.getmtime(os.path.join(dist, newest))
    src_mtime = newest_source_mtime()
    stale = []
    if src_mtime > deb_mtime:
        for p in deb_source_files():
            if os.path.exists(p) and os.path.getmtime(p) > deb_mtime:
                stale.append(os.path.relpath(p, REPO))
    check(not stale,
          "版本 %s 已经打过包, 而且包里的代码**就是现在这份**(改了代码记得重打)" % ver,
          stale)

section("【4】deploy.sh: apt 的失败不许被管道吞掉")

# apt-get install / update 后面不许直接跟管道
for cmd in ("apt-get install", "apt-get update"):
    for mm in re.finditer(re.escape(cmd), deploy_live):
        tail = deploy_live[mm.end():mm.end() + 400]
        # 找这一条命令结束 (换行 + 非续行)
        line_end = tail.find("\n")
        seg = tail[:line_end if line_end > 0 else 400]
        check("|" not in seg,
              "%s 的失败不会被管道吞掉" % cmd, seg.strip()[:90])

check("--offline" in deploy_live,
      "deploy.sh 支持 --offline (板子没外网时不至于卡在 apt 上)", None)

section("【5】deploy.sh: 不许装 focal 的 chromium-browser (snap 空壳)")

# 只看 apt 安装清单那一段
m = re.search(r"apt-get install -y(.*?)(?:\n\s*>|\n\s*fi)", deploy_live, re.S)
check(bool(m), "找得到 apt 安装清单", None)
if m:
    apt_list = m.group(1)
    check("chromium-browser" not in apt_list,
          "⚠️ apt 清单里没有 chromium-browser (那是 snap 空壳, 装了也没用)",
          apt_list[:200])
check("command -v" in deploy_live and "chromium" in deploy_live,
      "改成**查** chromium 在不在", None)
check("报告 PDF" in deploy,
      "查不到 chromium 时把后果说清楚(报告导不出来)", None)

section("【6】桌面图标: Exec 不许写死开发机路径")

for name, txt in (("install_desktop_icon.sh", icon), ("deploy.sh", deploy)):
    check("Exec=" in txt and re.search(r"sed .*Exec=", txt) is not None,
          "%s 装的时候改写 Exec= (写死的开发机路径在别的机器上点了没反应)" % name,
          None)

section("【7】force_restart.sh: 不许一刀切 kill -9 所有 uvicorn")

check(re.search(r"kill -9\s+.*\$\{?PIDS", restart_live) is None,
      "没有「把所有 uvicorn 一把 kill -9」的写法", None)
check("is_our_server" in restart_live,
      "有「像自己人」的判据", None)
check(re.search(r"kill\s+\"\$p\"", restart_live) is not None,
      "先 SIGTERM, 再考虑 SIGKILL (少一半写坏库的机会)", None)
# 端口上不是自己人 ⇒ 不杀
check("不是本服务" in restart,
      "端口被别人的进程占着 ⇒ 不杀, 如实报出来", None)

section("【8】deb/postinst: chown 失败不许静默吞掉")

bad = [ln.strip() for ln in postinst_live.splitlines()
       if re.search(r"chown\b.*\|\|\s*true", ln)]
check(not bad,
      "⚠️ 没有「chown 失败就当没事」的写法 (数据目录没改成工人所有 ⇒ 工人存不进历史记录)",
      bad)
check("chown -R" in postinst_live,
      "数据目录确实改成工人所有", None)
check(postinst_live.count("warn") >= 1,
      "改不动的时候会说出来", None)

print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
for f in FAILS:
    print("  ✗ " + f)
sys.exit(0 if not FAILS else 1)

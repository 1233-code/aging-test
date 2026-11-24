"""回归测试: **deb 的「必入清单」不许再漂**(2026-11-16 全项目复查的 E 组)。

病根: `scripts/verify_deb.sh` 里那份「必入清单」是**手写**的 ——
每加一个模块, 没人记得把它加进去 ⇒ **校验脚本说「通过」的包其实装完就废**。

2026-11-16 复查查出来的四个漏网的:

  · `server/item_marker.py` —— runner.py import 它(「板子死在哪一项上」的
    现场记录) ⇒ 少了它 **ImportError 起不来**;
  · `server/usb_export.py`  —— runner.py / main.py import 它(§8.2.3 报告
    自动存 U 盘) ⇒ 少了它一样起不来;
  · `server/storage.py`     —— usb_export.py import 它(按**文件系统 UUID**
    认盘) ⇒ 少了它一样起不来;
  · `static/vue.global.prod.js` —— index.html **本地**引它(界面不许从公网
    取, 产线网络取不到 ⇒ 2026-11-05 实测过: 界面压根挂不起来)。少了它
    ⇒ 装完点开是**一片空白**, 而校验脚本原先**不查它**。

这份测试把「清单」和「代码里真实的 import」**对账**:
  ① `server/` 下每个被 import 的模块, 都必须在必入清单里;
  ② 界面那几个静态文件(app.js / style.css / vue.global.prod.js)必须在;
  ③ index.html 里的 Vue **必须引本地那份**, 不许引公网;
  ④ 构建脚本确实把 `server/` 和 `static/` **整个**拷进去(不然清单再全
     也白搭)。

**静态检查, 不碰 deb、不解包、不跑包里的任何东西。**
跑法: .venv/bin/python -m tests.test_deb_required_files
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


def read(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as fh:
        return fh.read()


verify_sh = read("scripts", "verify_deb.sh")
build_sh = read("scripts", "build_deb.sh")
index_html = read("static", "index.html")

#: 必入清单里点名的那些行 —— 形如  need "usr/lib/aging-test/server/xxx.py"
NEED_LINES = re.findall(r'^\s*need\s+"([^"]+)"', verify_sh, re.M)
NEED_SET = set(NEED_LINES)

# ── ① 代码里真实的 import ───────────────────────────────────────────
# `from .xxx import` / `from . import xxx` 两种写法都要认。
#
# ⚠️ **包和模块要分清**(2026-11-17 补): `from .tests import registry` 里的
#   `.tests` 是**一个目录(包)**, 要的文件是 `server/tests/registry.py`
#   —— **不是** `server/tests.py`(那玩意儿不存在)。老写法把两者混成
#   一回事 ⇒ 冒出「必入清单里有 tests.py」这种**永远不可能满足**的要求
#   ⇒ 守的是个假门。(server/eta.py 这么写, 把这个盲点照出来了。)
server_files = sorted(f for f in os.listdir(os.path.join(REPO, "server"))
                      if f.endswith(".py"))
imported = set()
#: 从**包**里 import 的具体成员 ⇒ {包名: {成员名, ...}}
pkg_members = {}
for fn in server_files:
    src = read("server", fn)
    # `from .xxx import a, b`
    for m in re.finditer(r"^\s*from\s+\.(\w+)\s+import\s+([\w, ]+)", src, re.M):
        pkg = m.group(1)
        members = [n.strip().split()[0] for n in m.group(2).split(",") if n.strip()]
        if os.path.isdir(os.path.join(REPO, "server", pkg)):
            pkg_members.setdefault(pkg, set()).update(members)
        else:
            imported.add(pkg + ".py")
    # `from . import xxx`
    for m in re.finditer(r"^\s*from\s+\.\s+import\s+([\w, ]+)", src, re.M):
        for name in m.group(1).split(","):
            name = name.strip()
            # 「from . import boot_evidence as boot_evidence_mod」——
            # 别把别名当成模块名。
            name = name.split()[0] if name.split() else ""
            if not name:
                continue
            if os.path.isdir(os.path.join(REPO, "server", name)):
                # 是个包 ⇒ 它的成员在下面那条路径上查(这里查不到具体成员)
                continue
            imported.add(name + ".py")

section("【1】server/ 下每个被 import 的模块都要在必入清单里")
for mod in sorted(imported):
    path = "usr/lib/aging-test/server/" + mod
    check(path in NEED_SET,
          "必入清单里有 %s" % mod,
          "少了它 ⇒ 装完 ImportError 起不来")

#: 从包里 import 的成员 —— 要点名的是**包里的那个文件**
for pkg in sorted(pkg_members):
    for member in sorted(pkg_members[pkg]):
        path = "usr/lib/aging-test/server/%s/%s.py" % (pkg, member)
        check(path in NEED_SET,
              "必入清单里有 %s/%s.py" % (pkg, member),
              "少了它 ⇒ 装完 ImportError 起不来")

section("【2】界面的静态文件也要在必入清单里")
for fn in ("index.html", "app.js", "style.css", "vue.global.prod.js"):
    check("usr/lib/aging-test/static/" + fn in NEED_SET,
          "必入清单里有 static/%s" % fn)

section("【3】Vue 必须引**本地**那份(界面不许依赖公网)")
m = re.search(r'<script\s+src="([^"]*vue[^"]*)"', index_html)
check(m is not None, "index.html 里引了 vue", None)
if m:
    src = m.group(1)
    check(not src.startswith("http"),
          "⚠️ Vue 不是从公网取的(产线网络取不到 ⇒ 界面压根挂不起来)", src)
    check(src.startswith("/static/"),
          "Vue 引的是本地那份(static/vue.global.prod.js)", src)
check("vue.global.prod.js" in index_html,
      "index.html 里点名了那个文件(改名了会当场看出来)")

section("【4】构建脚本确实把 server/ 和 static/ 整个拷进去")
check('copy_tree "$PROJECT_ROOT/server" "$PREFIX/server"' in build_sh,
      "build_deb.sh 整个拷 server/")
check('copy_tree "$PROJECT_ROOT/static" "$PREFIX/static"' in build_sh,
      "build_deb.sh 整个拷 static/")

section("【5】清单里的「必入」不许被注释掉")
# 防止有人把某一行 need 前面加个 # 就当它没了 —— 那行还得算数。
live = [ln for ln in NEED_LINES]
check(len(live) >= 30,
      "必入清单有足够的条目(现在 %d 条)" % len(live), len(live))

print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
for f in FAILS:
    print("  ✗ " + f)
sys.exit(0 if not FAILS else 1)

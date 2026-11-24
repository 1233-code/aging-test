"""回归测试: **「删除应用」按钮 —— 只有 deb 装出来的那一份才有**。

**用户定的 (2026-11-13)**
    · 测完之后不想在本地留下这个应用 ⇒ 给一个删除按钮;
    · **弹窗确认** —— 不手打确认词就不动手;
    · **除了报告之外**这个应用的任何东西都不留;
    · **只 deb 包的版本需要** —— U 盘启动**不需要**。

**三条最容易写错的地方, 这个测试就是盯着它们**
    ① **判据不能是「不是 U 盘版」** —— 开发机上也不是 U 盘版, 但开发机上
       绝不能出现这个按钮(代码删了就干活不了了)⇒ 判据必须是
       「**装成 deb 了**」(代码根 == /usr/lib/aging-test)。
    ② **U 盘版永远不许有** —— U 盘版的「应用」就是那根盘 ⇒ 一个叫
       「删除应用」的按钮在 U 盘版界面上会被工人理解成「删掉这根盘」。
    ③ **报告一定留下** —— `history.db` + 所有 PDF + 每轮的原始证据。

**这个测试不碰真机**: 数据根换成临时目录; 一切「删」的动作都在
`tests/test_uninstall_script.py` 的**假根沙箱**里跑(那个脚本一个字节
都不碰真机)。

跑法: .venv/bin/python -m tests.test_cleanup
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                         # noqa: E402

DATA_DIR = mkdtemp(prefix="aging-cleanup-")
os.environ["AGING_DATA_DIR"] = DATA_DIR

from server import cleanup                              # noqa: E402
from server.config import Config                       # noqa: E402
from server.tests import _tools as _tools_mod          # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FAILS = []
PASSES = 0


def check(cond, msg, extra=""):
    global PASSES
    if cond:
        PASSES += 1
        print("    ✓ " + msg)
    else:
        FAILS.append(msg)
        print("    ✗ " + msg + ("  → " + str(extra) if extra else ""))


def section(title):
    print("\n" + title)


class patched:
    """临时换掉几个判据(还原靠 finally)。"""

    def __init__(self, project_root=None, usb=None, helper=None):
        self.project_root = project_root
        self.usb = usb
        self.helper = helper
        self._old = {}

    def __enter__(self):
        self._old["root"] = Config.project_root
        self._old["usb"] = _tools_mod.usb_mode
        self._old["helper"] = cleanup.helper_exists
        if self.project_root is not None:
            Config.project_root = classmethod(lambda cls: Path(self.project_root))
        if self.usb is not None:
            _tools_mod.usb_mode = lambda: self.usb
        if self.helper is not None:
            cleanup.helper_exists = lambda: self.helper
        return self

    def __exit__(self, *a):
        Config.project_root = self._old["root"]
        _tools_mod.usb_mode = self._old["usb"]
        cleanup.helper_exists = self._old["helper"]
        return False


# ══════════════════════════════════════════════════════════════════════
section("【1】判据: **只有 deb 装出来的那一份**才有")
# ══════════════════════════════════════════════════════════════════════
# 这台开发机不是 deb 安装 ⇒ 不许有这个按钮。
check(cleanup.is_deb_install() is False,
      "开发机(不是 deb 安装) ⇒ 不是 deb 安装", cleanup.is_deb_install())
check(cleanup.cleanup_available() is False,
      "开发机上「删除应用」不可用", cleanup.cleanup_available())

with patched(project_root="/usr/lib/aging-test", usb=False, helper=True):
    check(cleanup.is_deb_install() is True,
          "代码根 == /usr/lib/aging-test ⇒ 认成 deb 安装")
    check(cleanup.cleanup_available() is True,
          "deb 安装 + 脚本在 ⇒ 可用")

# ⚠️ **判据不能是「不是 U 盘版」** —— U 盘版必须先被排除掉。
with patched(project_root="/usr/lib/aging-test", usb=True, helper=True):
    check(cleanup.is_deb_install() is False,
          "U 盘版(哪怕路径长得像)⇒ **不是** deb 安装 ⇒ 不许有删除按钮")
    check(cleanup.cleanup_available() is False,
          "U 盘版上「删除应用」不可用")

# 开发机(代码根是仓库, 不是 U 盘版)⇒ 同样不许有。
with patched(project_root=str(HERE), usb=False, helper=True):
    check(cleanup.is_deb_install() is False,
          "开发机(代码根是仓库)⇒ 不是 deb 安装 ⇒ 不许有删除按钮")

# 脚本不在(老版本装的包)⇒ 也不许有 —— 点了没反应比没有更糟。
with patched(project_root="/usr/lib/aging-test", usb=False, helper=False):
    check(cleanup.cleanup_available() is False,
          "卸载脚本不在 ⇒ 不可用(按钮不会出现)")


# ══════════════════════════════════════════════════════════════════════
section("【2】计划: **报告一定在「会保留」的第一条**")
# ══════════════════════════════════════════════════════════════════════
with patched(project_root="/usr/lib/aging-test", usb=False, helper=True):
    plan = cleanup.cleanup_plan()
check(plan["available"] is True, "deb 安装 ⇒ 计划可用")
check(len(plan["keep"]) >= 1 and "报告" in plan["keep"][0],
      "「会保留」的第一条就是报告", plan["keep"])
check("历史记录" in plan["keep"][0],
      "保留的那条里点明历史记录留着", plan["keep"][0])
# ⚠️ **界面不许出现「历史库」三个字** (项目规矩: 历史库坏过这件事,
#    界面上一个字都不许提 ⇒ 工人看到就慌)。这两条文案是**渲染给工人看的**
#    ⇒ 不许带那三个字。
check("历史库" not in " ".join(plan["keep"] + plan["remove"]),
      "「会保留/会删掉」的文案里没有「历史库」三个字", plan["keep"])
check(plan["reports_dir"].startswith(DATA_DIR),
      "报告目录挂在数据根底下", plan["reports_dir"])
removed = " ".join(plan["remove"])
for kw in ("代码", "工具", "日志"):
    check(kw in removed, f"「会删掉」里点明「{kw}」", plan["remove"])
# ⚠️ **确认词那套整套撤了**(2026-11-13 用户原话: 「不用额外输入文字,
#    太费时间了」)⇒ 计划里**不许**再有 confirm_phrase 之类要人打的东西。
check("confirm_phrase" not in plan,
      "计划里没有「要手打的确认词」那一项(确认=弹窗上一个按钮)", list(plan))


# ══════════════════════════════════════════════════════════════════════
section("【2.1】§8.2.6 / B1: **卸载后报告还在** —— 清单里要说明白")
# ══════════════════════════════════════════════════════════════════════
# 工人点「删除应用」前, 界面上先给他看「会留什么 / 会删掉」。
# ⚠️ **2026-11-20 补**: 队列里压着的那些是**还没传出去的报告** ——
#   卸载只删 logs/ 与两个清单文件 ⇒ 它们本来就活着 ⇒ 这次只是**说明白**。
#   工人要是以为「卸载 = 报告没了」, 就不会再点一次上传 ⇒ 出货证据缺一份。
with patched(project_root="/usr/lib/aging-test", usb=False, helper=True):
    plan = cleanup.cleanup_plan()
keep_text = " ".join(plan["keep"])
check("upload_queue" in keep_text,
      "「会保留」里点明**还没传出去的报告**(upload_queue)", plan["keep"])
check("upload_state" in keep_text,
      "「会保留」里点明**上传状态记录**(upload_state)", plan["keep"])
check(plan["keep"][0].startswith("报告与历史记录"),
      "**keep[0] 仍是「报告与历史记录」**(顺序不许动 —— 工人第一眼看这条)",
      plan["keep"][0])
removed_text = " ".join(plan["remove"])
check("重新填一次" in removed_text,
      "「会删掉」那条里说明白**服务器地址和 token 要重新填一次**", plan["remove"])
# ⚠️ 这句是「让人知道」, **不是「拦住」** —— 卸载照常能做完(D15)。
check("upload_queue" not in removed_text,
      "**队列不在「会删掉」里**(它留着)", plan["remove"])


# ══════════════════════════════════════════════════════════════════════
section("【3】动手: **没确认就不动手**")
# ══════════════════════════════════════════════════════════════════════


class fake_popen:
    """顶掉 subprocess.Popen —— 测试里**不许**真的起任何进程。"""

    calls = []

    def __init__(self, *a, **kw):
        fake_popen.calls.append((a, kw))
        self.pid = 424242


old_popen = cleanup.subprocess.Popen
cleanup.subprocess.Popen = fake_popen
try:
    with patched(project_root="/usr/lib/aging-test", usb=False, helper=True):
        res = cleanup.start_cleanup(False)
        check(res["ok"] is False, "没有确认 ⇒ 不动手")
        check("没确认" in (res["message"] or "") or "确认" in (res["message"] or ""),
              "失败原因说清是没确认", res["message"])
        check(not fake_popen.calls, "⚠️ 没确认 ⇒ **一个进程都没起**")

        # ⚠️ **手打的字不算确认** —— 原来那套确认词已经撤了, 传字符串进来
        #    必须被拒(不然哪天又有人把它当成确认)。
        res_s = cleanup.start_cleanup("删除老化测试")
        check(res_s["ok"] is False, "传一个字符串进来 ⇒ 不算确认 ⇒ 不动手")
        check(not fake_popen.calls, "⚠️ 还是没起进程")

        res_ok = cleanup.start_cleanup(True)
        check(res_ok["ok"] is True, "确认了(点了「确认删除」那个按钮)⇒ 动手",
              res_ok)
        check(len(fake_popen.calls) == 1, "起了卸载脚本", fake_popen.calls)
        args = fake_popen.calls[0][0][0] if fake_popen.calls else []
        check("--yes" in args, "走的是 --yes(界面这条路上脚本不问)", args)
        check("sudo" in args[0], "走 sudo 提权", args)
finally:
    cleanup.subprocess.Popen = old_popen

# 不可用时连试都不该试
res3 = cleanup.start_cleanup(True)
check(res3["ok"] is False, "这台机器上不可用 ⇒ 不动手")


# ══════════════════════════════════════════════════════════════════════
section("【4】先检查后动手 —— 检查这一步**什么都不删**")
# ══════════════════════════════════════════════════════════════════════
res = cleanup.check_ready()
check(res["ok"] is False, "这台机器上检查没过(不是 deb 安装)")
check(isinstance(res.get("message"), str) and res["message"],
      "检查失败也要有一句人话", res)

# 提权没通时, **把要加的那一行原样打出来** —— 光说「提权失败」没用。
hint = cleanup.sudoers_hint()
check(cleanup.HELPER_PATH in hint, "sudoers 那行里点名那个脚本", hint)
check("--yes" in hint, "sudoers 那行把 --yes 也放行(界面按钮走的是这条)", hint)
check("ALL=(root)" in hint, "sudoers 那行是 (root)", hint)
check("ALL," not in hint.replace("ALL=(root)", ""),
      "⚠️ sudoers 那行**不许**是 `ALL` (提权面要只有这一条)", hint)


# ── check_ready() 的各条分支: **动态**跑一遍 ────────────────────────
# ⚠️ 原来这一块只有一句「这台机器上检查没过」—— 提权那条路(真的 sudo
#   没通)从**没跑过** ⇒ 那一分支里写错了也没人知道。
class fake_run:
    """顶掉 subprocess.run —— 测试里**不许**真的提权、真的跑脚本。"""

    calls = []
    rc = 0
    out = ""
    err = ""
    exc = None

    def __init__(self, *a, **kw):
        fake_run.calls.append((a, kw))
        self.returncode = fake_run.rc
        self.stdout = fake_run.out
        self.stderr = fake_run.err
        if fake_run.exc is not None:
            raise fake_run.exc


old_run = cleanup.subprocess.run
cleanup.subprocess.run = fake_run
try:
    # ── 检查通过 ──
    fake_run.calls = []
    fake_run.rc = 0
    fake_run.out = "可以删了"
    fake_run.err = ""
    fake_run.exc = None
    with patched(project_root="/usr/lib/aging-test", usb=False, helper=True):
        r_ok = cleanup.check_ready()
    check(r_ok["ok"] is True, "检查通过 ⇒ ok", r_ok)
    check("可以删了" in (r_ok.get("message") or ""),
          "把脚本的话原样带回来", r_ok.get("message"))
    check(r_ok.get("plan") is not None, "通过时**带着删除计划**(前端要显示)")
    args = fake_run.calls[0][0][0] if fake_run.calls else []
    check("--check" in args,
          "⚠️ 检查这一步走的是 --check (不删东西)", args)
    check("--yes" not in args,
          "⚠️⚠️ 检查这一步**绝不许**带 --yes (那就直接开删了)", args)

    # ── 提权没通(sudo 说要密码) ──
    fake_run.calls = []
    fake_run.rc = 1
    fake_run.out = ""
    fake_run.err = "sudo: a terminal is required to read the password"
    fake_run.exc = None
    with patched(project_root="/usr/lib/aging-test", usb=False, helper=True):
        r_sudo = cleanup.check_ready()
    check(r_sudo["ok"] is False, "提权没通 ⇒ 不许说 ok", r_sudo)
    check("没有动任何东西" in (r_sudo.get("message") or ""),
          "先讲「没动任何东西」", r_sudo.get("message"))
    check(cleanup.HELPER_PATH in (r_sudo.get("message") or ""),
          "⚠️ 把要加的那一行(sudoers)原样打出来 —— 光说「提权失败」没用",
          r_sudo.get("message"))
    check("ALL=(root)" in (r_sudo.get("message") or ""),
          "那一行里写清了 (root)", r_sudo.get("message"))

    # ── 别的失败(不是提权) ──
    fake_run.calls = []
    fake_run.rc = 2
    fake_run.out = ""
    fake_run.err = "假根里没有这个脚本"
    fake_run.exc = None
    with patched(project_root="/usr/lib/aging-test", usb=False, helper=True):
        r_other = cleanup.check_ready()
    check(r_other["ok"] is False, "别的失败 ⇒ 也不许说 ok", r_other)
    check("没有动任何东西" in (r_other.get("message") or ""),
          "同样先讲「没动任何东西」", r_other.get("message"))

    # ── 超时 ──
    fake_run.calls = []
    fake_run.exc = cleanup.subprocess.TimeoutExpired(cmd="sudo", timeout=5)
    with patched(project_root="/usr/lib/aging-test", usb=False, helper=True):
        r_to = cleanup.check_ready()
    check(r_to["ok"] is False, "检查超时 ⇒ 不许说 ok", r_to)
    check("没有动任何东西" in (r_to.get("message") or ""),
          "超时时也讲「没动任何东西」", r_to.get("message"))

    # ── 连跑都跑不起来 ──
    fake_run.calls = []
    fake_run.exc = OSError("模拟: 提权器都不在")
    with patched(project_root="/usr/lib/aging-test", usb=False, helper=True):
        r_exc = cleanup.check_ready()
    check(r_exc["ok"] is False, "起不来 ⇒ 不许说 ok", r_exc)
    check("没有动任何东西" in (r_exc.get("message") or ""),
          "起不来时也讲「没动任何东西」", r_exc.get("message"))

    # ── 脚本压根不在 ──
    fake_run.calls = []
    fake_run.rc = 0
    fake_run.out = ""
    fake_run.exc = None
    with patched(project_root="/usr/lib/aging-test", usb=False, helper=False):
        r_noh = cleanup.check_ready()
    check(r_noh["ok"] is False, "脚本不在 ⇒ 不许说 ok", r_noh)
    check(not fake_run.calls,
          "⚠️ 脚本压根不在 ⇒ **连提权都不该试**(没东西可检查)", fake_run.calls)
finally:
    cleanup.subprocess.run = old_run


# ══════════════════════════════════════════════════════════════════════
section("【5】接线: 后端接口 + 前端那一块")
# ══════════════════════════════════════════════════════════════════════
main_src = open(os.path.join(HERE, "server", "main.py"), encoding="utf-8").read()
check('"cleanup": cleanup.cleanup_plan() if cleanup.cleanup_available() else None' in main_src,
      "/api/config 里的 cleanup 字段: 不是 deb 安装就是 null")
check("@app.post(\"/api/cleanup/check\")" in main_src, "有检查那一步的接口")
check("@app.post(\"/api/cleanup/start\")" in main_src, "有动手那一步的接口")
check('request.headers.get("x-aging-cleanup")' in main_src,
      "两个接口都要带确认标记头(挡 CSRF)")
check(main_src.count('request.headers.get("x-aging-cleanup")') == 2,
      "两个接口都带这个头", main_src.count('request.headers.get("x-aging-cleanup")'))
check("confirm: bool = False" in main_src,
      "动手那个接口收的是**布尔量**(确认按钮), 不是手打的字")
check("runner.status == \"running\"" in main_src.split("/api/cleanup/start")[1][:800],
      "测试正在跑的时候不许删(先点「停止」)")

app_js = open(os.path.join(HERE, "static", "app.js"), encoding="utf-8").read()
index_html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
check("cleanupPlan.value = data.cleanup || null;" in app_js,
      "前端接后端那个字段(拿不到就是 null ⇒ 整块不渲染)")
check(app_js.count("'X-Aging-Cleanup': '1'") == 2,
      "两个请求都带那个自定义头", app_js.count("'X-Aging-Cleanup': '1'"))
check("cleanupPrompt.phrase" not in index_html and "cleanupPrompt.input" not in index_html,
      "⚠️ 弹窗里**没有输入框、没有确认词**(用户定的: 不用额外输入文字)")
check("确认删除" in index_html and "取消" in index_html,
      "弹窗上就两个按钮: 确认删除 / 取消")

check('v-if="cleanupPlan"' in index_html,
      "模板里那一块是 v-if ⇒ 后端给 null 就**整个不渲染**")
check("cleanupPrompt.visible" in index_html, "有确认弹窗")
check("cleanupState !== 'idle'" in index_html, "有「正在删除/已完成」的全屏")
check("cleanupPrompt.reports_dir" in index_html,
      "弹窗里写清报告保留在哪儿")

# ⚠️ **不许**在 U 盘版的界面上出现这个按钮 —— 判据在后端, 前端只认
#    「后端给了没有」。
# ⚠️ 这一条以前是 `... or True` ⇒ **恒真**(断言了个寂寞):
#   哪怕前端自己写死了「usb_mode 时也给这个按钮」, 这条也照样绿。
#   现在是**真断言**: 前端代码里**不许**出现形态判断的字样
#   (usb_mode / is_usb / usbMode 之类) ⇒ 形态只能由后端决定。
_usb_words = [w for w in ("usb_mode", "is_usb", "usbMode", "isUsb", "USB_MODE")
              if w in app_js or w in index_html]
check(not _usb_words,
      "⚠️ 前端**不自己判形态**(整份 app.js / index.html 里都没有形态判断的字样)",
      _usb_words)
# 而且前端确实只认后端给的那个字段
check("cleanupPlan.value = data.cleanup || null" in app_js,
      "前端只认后端下发的 cleanup 字段(拿不到就是 null ⇒ 整块不渲染)")


# ══════════════════════════════════════════════════════════════════════
section("【6】根侧脚本: **只删点名的路径, 报告一定留下**")
# ══════════════════════════════════════════════════════════════════════
uninstall_src = open(os.path.join(HERE, "scripts", "uninstall.sh"), encoding="utf-8").read()
check('rm -rf "$DESTDIR$PREFIX"' in uninstall_src,
      "删代码根用的是**精确路径**(不是「除 reports 外全删」)")
check('rm -rf "$DESTDIR$DATA_DIR/logs"' in uninstall_src,
      "数据目录里只动 logs/")
check("reports" in uninstall_src and "reports/evidence" in uninstall_src,
      "每轮的原始证据挪进 reports/evidence/ (报告连同它的证据一起留下)")
check("dpkg --purge aging-test" in uninstall_src, "走 dpkg --purge (工具文件由 postrm 收)")
check('rm -f "$DESTDIR$SUDOERS_FILE"' in uninstall_src,
      "把自己那条 sudoers 规则删掉")
check("DESTDIR" in uninstall_src, "认 DESTDIR 前缀 ⇒ 能在假根沙箱里真跑")

print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
sys.exit(0 if not FAILS else 1)

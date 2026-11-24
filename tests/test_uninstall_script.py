"""回归测试: `scripts/uninstall.sh` —— **在假根沙箱里真跑一遍**。

**为什么要有这个测试**
    「删除应用」是**唯一一个会把机器上的东西删掉**的功能 ⇒ 光看代码不够,
    必须在真 shell 里跑一遍, 看它到底删了什么、留下了什么。

**怎么保证不碰真机**
    脚本认 `DESTDIR` 前缀(照 postrm 的惯例) ⇒ 本测试把整套目录造在
    临时目录里, 所有路径都在这个前缀底下:
      · 代码根      $DESTDIR/usr/lib/aging-test
      · 数据根      $DESTDIR/var/lib/aging-test
      · 桌面图标    $DESTDIR/home/<用户>/Desktop/
    并且:
      · 沙箱模式下**不碰 dpkg 的数据库**(脚本里已判);
      · 沙箱模式下**不要求 root**;
      · 用户桌面图标的路径**也认 DESTDIR** ⇒ 连真人桌面都碰不到。
    ⇒ **真机上的 /usr/lib/aging-test、/var/lib/aging-test、~/Desktop 一个
    字节都不会被改。**

**这个测试盯的判据**
    ① **报告一定留下** —— history.db + 所有 PDF;
    ② **每轮的原始证据跟着报告一起留下**(挪进 reports/evidence/);
    ③ **只删点名的那些** —— 不认识的文件一律留着;
    ④ 检查模式(`--check`)**一个字节都不删**;
    ⑤ 没有 tty 又不给 `--yes` ⇒ **拒绝动手**(宁可不动, 也不闷头删)。

跑法: .venv/bin/python -m tests.test_uninstall_script
"""
import os
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                         # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(HERE, "scripts", "uninstall.sh")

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


# ── 真机「动手前」的指纹 ────────────────────────────────────────────
# ⚠️ 以前这一节是**恒真断言**(`... or True` / `check(True, ...)`) ⇒
#   断言了个寂寞: 沙箱就算真把**真机**的东西删了, 这条也照样绿。
#   现在改成**真对账**: 动手前拍一张指纹, 全部跑完再拍一张, 逐项比。
#
# 拍什么:
#   · 文件 ⇒ 内容 sha256 + 大小 (代码/配置这类**不该被动**的东西);
#   · 目录 ⇒ 只记**在不在**(目录里的东西会随服务跑而变, 比内容会误报);
#   · pid 文件 ⇒ 只记在不在(服务重启就会换它)。
REAL_PATHS = [
    "/usr/lib/aging-test",                       # 目录
    "/var/lib/aging-test",                       # 目录
    "/usr/local/sbin/aging-test-uninstall",       # 文件(自己)
    "/usr/bin/aging-test",                       # 文件(入口)
    "/usr/share/applications/aging-test.desktop",  # 文件(桌面图标)
    "/etc/default/aging-test",                   # 文件(配置)
    "/etc/aging-test/config.yaml",               # 文件(配置)
    "/etc/sudoers.d/aging-test-uninstall",       # 文件(权限)
    "~/Desktop/aging-test.desktop",              # 文件(工人桌面)
    "~/.local/share/applications/aging-test.desktop",
    "/var/lib/aging-test/logs/server.pid",       # 只看在不在
]


def fingerprint(path):
    """拍一张指纹: 文件看内容, 目录/易变文件只看在不在。"""
    p = os.path.expanduser(path)
    if path.endswith(".pid"):
        return ("present",) if os.path.exists(p) else ("absent",)
    if os.path.isdir(p):
        return ("dir",)
    if os.path.isfile(p):
        import hashlib
        with open(p, "rb") as fh:
            h = hashlib.sha256(fh.read()).hexdigest()
        return ("file", h, os.path.getsize(p))
    return ("absent",)


def snapshot():
    return {p: fingerprint(p) for p in REAL_PATHS}


# 动手前先拍一张 —— 必须在本测试跑任何沙箱之前拍
BEFORE = snapshot()


def touch(path, content="x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)


def make_fake_root():
    """造一套假的机器 —— 布局跟真机一样。"""
    root = mkdtemp(prefix="aging-uninstall-fakeroot-")
    P = root + "/usr/lib/aging-test"
    D = root + "/var/lib/aging-test"
    # 代码 + 装机时现建的 python 环境
    touch(P + "/server/main.py")
    touch(P + "/.venv/bin/python")
    # 命令行入口 / 桌面图标 / 配置
    touch(root + "/usr/bin/aging-test", "#!/bin/sh\n")
    touch(root + "/usr/share/applications/aging-test.desktop")
    touch(root + "/etc/default/aging-test", "PORT=8000\n")
    touch(root + "/etc/aging-test/config", "x")
    # 报告: 历史库 + PDF
    touch(D + "/reports/history.db", "sqlite")
    touch(D + "/reports/pdf/board001.pdf", "%PDF")
    touch(D + "/reports/pdf/board002.pdf", "%PDF")
    # 日志 + 每轮的原始证据
    touch(D + "/logs/server.log", "log")
    touch(D + "/logs/cpu_evidence_run1.txt", "cpu")
    touch(D + "/logs/item_marker_run2.txt", "marker")
    # 工具清单(两个文件)
    touch(D + "/.installed-tools", "fio")
    touch(D + "/.installed-tools.files", "fio /usr/bin/fio")
    # ⚠️ **不认识的文件** —— 必须留下(不许「除 reports 外全删」)
    touch(D + "/别的不认识的文件.txt", "keep me")
    # §8.2.6 / B1: 还没传出去的报告(队列) + 每一轮传没传过(状态)
    touch(D + "/upload_queue/7.json", "{}")
    touch(D + "/upload_queue/7.pdf", "%PDF")
    touch(D + "/upload_state/7.json", "{}")
    # sudoers 规则
    touch(root + "/etc/sudoers.d/aging-test-uninstall", "worker ALL=(root) NOPASSWD: ...\n")
    # 每个用户的桌面图标
    uid_home = None
    try:
        import pwd
        for p in pwd.getpwall():
            if 1000 <= p.pw_uid < 65534:
                uid_home = p.pw_dir
                break
    except Exception:
        pass
    if uid_home:
        touch(root + uid_home + "/Desktop/aging-test.desktop", "[Desktop Entry]\n")
    return root, uid_home


def run_script(root, args, env_extra=None, stdin=None):
    env = dict(os.environ)
    env.update({
        "DESTDIR": root,
        "AGING_TEST_DATA_DIR": "/var/lib/aging-test",
        "AGING_TEST_PREFIX": "/usr/lib/aging-test",
        "AGING_TEST_SUDOERS_FILE": "/etc/sudoers.d/aging-test-uninstall",
        "AGING_TEST_SELF": "/usr/local/sbin/aging-test-uninstall",
    })
    if env_extra:
        env.update(env_extra)
    p = subprocess.run(
        ["bash", SCRIPT] + args,
        capture_output=True, text=True, env=env,
        stdin=stdin if stdin is not None else subprocess.DEVNULL,
        timeout=120,
    )
    return p


# ══════════════════════════════════════════════════════════════════════
section("【1】检查模式: **一个字节都不删**")
# ══════════════════════════════════════════════════════════════════════
root, uid_home = make_fake_root()
before = sorted(os.path.relpath(os.path.join(dp, f), root)
                for dp, dn, fn in os.walk(root) for f in fn)

p = run_script(root, ["--check"])
check(p.returncode == 0, "检查模式返回 0", p.stdout + p.stderr)
check("可以卸载" in p.stdout, "检查模式说「可以卸载」", p.stdout)
check("2" in p.stdout, "检查模式报了两份 PDF", p.stdout)

after = sorted(os.path.relpath(os.path.join(dp, f), root)
               for dp, dn, fn in os.walk(root) for f in fn)
check(before == after, "⚠️ 检查模式**一个文件都没删**",
      set(before) - set(after))


# ══════════════════════════════════════════════════════════════════════
section("【2】没有 tty 又不给 --yes ⇒ **拒绝动手**")
# ══════════════════════════════════════════════════════════════════════
root, uid_home = make_fake_root()
p = run_script(root, [], stdin=subprocess.DEVNULL)
check(p.returncode != 0, "没确认 ⇒ 退出码非 0", p.returncode)
check("交互终端" in (p.stdout + p.stderr), "说的是「没有交互终端」",
      p.stdout + p.stderr)
check(os.path.isdir(root + "/usr/lib/aging-test"),
      "⚠️ 代码根还在(什么都没删)")
check(os.path.isdir(root + "/var/lib/aging-test/reports"),
      "报告还在")


# ══════════════════════════════════════════════════════════════════════
section("【3】终端里那条路: **按一下键就行, 不用打字**")
# ══════════════════════════════════════════════════════════════════════
# 2026-11-13 用户原话: 「不用额外输入文字, 太费时间了」⇒ 交互确认从
# 「输入 DELETE」改成「按 y」。
def run_interactive(root, key):
    """给脚本一个**真终端**(pty), 然后按一个键。"""
    import pty
    env = dict(os.environ)
    env.update({
        "DESTDIR": root,
        "AGING_TEST_DATA_DIR": "/var/lib/aging-test",
        "AGING_TEST_PREFIX": "/usr/lib/aging-test",
        "AGING_TEST_SUDOERS_FILE": "/etc/sudoers.d/aging-test-uninstall",
        "AGING_TEST_SELF": "/usr/local/sbin/aging-test-uninstall",
    })
    master, slave = pty.openpty()
    try:
        proc = subprocess.Popen(["bash", SCRIPT], stdin=slave,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=env)
        os.close(slave)
        slave = None
        time.sleep(0.3)
        os.write(master, key)
        out, _ = proc.communicate(timeout=120)
        return proc.returncode, (out or b"").decode("utf-8", "replace")
    finally:
        if slave is not None:
            os.close(slave)
        os.close(master)


root, _ = make_fake_root()
code, out = run_interactive(root, b"y")
check(code == 0, "按 y ⇒ 确认 ⇒ 动手", out[-400:])
check(not os.path.exists(root + "/usr/lib/aging-test"), "按 y ⇒ 代码根删掉了")
check(os.path.isdir(root + "/var/lib/aging-test/reports"), "按 y ⇒ 报告留着")
# ⚠️ 交互确认那块也要**说明白**队列留着(§8.2.6 / B1)—— 工人看的就是这一屏。
check("upload_queue" in out,
      "交互确认那一屏里点明**还没传出去的报告也留着**(upload_queue)", out[-600:])

root, _ = make_fake_root()
code, out = run_interactive(root, b"n")
check(code != 0, "按别的键 ⇒ 不确认 ⇒ 不动手", out[-400:])
check(os.path.isdir(root + "/usr/lib/aging-test"),
      "⚠️ 按别的键 ⇒ 代码根还在(什么都没删)")


# ══════════════════════════════════════════════════════════════════════
section("【4】真删: **删什么 / 留什么**")
# ══════════════════════════════════════════════════════════════════════
root, uid_home = make_fake_root()
p = run_script(root, ["--yes"])
check(p.returncode == 0, "卸载脚本返回 0", p.stdout + p.stderr)

# ── 删掉的 ──
check(not os.path.exists(root + "/usr/lib/aging-test"),
      "代码根删掉了(含 .venv)")
check(not os.path.exists(root + "/usr/bin/aging-test"), "命令行入口删掉了")
check(not os.path.exists(root + "/usr/share/applications/aging-test.desktop"),
      "系统桌面图标删掉了")
check(not os.path.exists(root + "/etc/default/aging-test"), "配置删掉了")
check(not os.path.exists(root + "/etc/aging-test"), "配置目录删掉了")
check(not os.path.exists(root + "/var/lib/aging-test/logs"), "日志删掉了")
check(not os.path.exists(root + "/var/lib/aging-test/.installed-tools"),
      "工具清单删掉了")
check(not os.path.exists(root + "/var/lib/aging-test/.installed-tools.files"),
      "工具清单(文件版)删掉了")
check(not os.path.exists(root + "/etc/sudoers.d/aging-test-uninstall"),
      "自己那条 sudoers 规则删掉了")
if uid_home:
    check(not os.path.exists(root + uid_home + "/Desktop/aging-test.desktop"),
          "用户的桌面图标删掉了")

# ── 留下的(报告!) ──
check(os.path.isdir(root + "/var/lib/aging-test/reports"),
      "⚠️ 报告目录留着")
check(os.path.exists(root + "/var/lib/aging-test/reports/history.db"),
      "⚠️ 历史库留着")
check(os.path.exists(root + "/var/lib/aging-test/reports/pdf/board001.pdf"),
      "⚠️ 报告 PDF 留着")
check(os.path.exists(root + "/var/lib/aging-test/reports/pdf/board002.pdf"),
      "⚠️ 报告 PDF 留着")
check(os.path.exists(root + "/var/lib/aging-test/reports/evidence/cpu_evidence_run1.txt"),
      "⚠️ 每轮的原始证据挪进 reports/evidence/ 了")
check(os.path.exists(root + "/var/lib/aging-test/reports/evidence/item_marker_run2.txt"),
      "⚠️ 原始证据(另一种)也挪进去了")
check(os.path.exists(root + "/var/lib/aging-test/别的不认识的文件.txt"),
      "⚠️ 不认识的文件留着(不许「除 reports 外全删」)")
check(os.path.exists(root + "/var/lib/aging-test/reports/卸载结果.txt"),
      "留了一张纸(卸载结果)")

# ── §8.2.6 / B1: **还没传出去的报告**也得留下 ──
check(os.path.exists(root + "/var/lib/aging-test/upload_queue/7.pdf"),
      "⚠️ **还没传出去的报告(队列)留着** —— 删了它, 那一轮就再也传不上去了")
check(os.path.exists(root + "/var/lib/aging-test/upload_state/7.json"),
      "⚠️ **上传状态记录留着**(每一轮传没传过)")
try:
    _txt = open(root + "/var/lib/aging-test/reports/卸载结果.txt",
                encoding="utf-8").read()
except OSError:
    _txt = ""
check("报告" in _txt and "保留" in _txt,
      "卸载结果.txt 里写明**报告保留**", _txt)
check("token" in _txt and "重填" in _txt,
      "卸载结果.txt 里写明**服务器地址和 token 要重填一次**"
      "(不然重装完工人不知道要重新填)", _txt)
check("upload_queue" in _txt,
      "卸载结果.txt 里写明**还没传出去的报告也留着**(upload_queue)", _txt)

# ── 真机一个字节都没碰 ──
# (下面第 5 节拿「动手前的指纹」逐项对账 —— 这里只提示一下)
check(os.path.exists("/usr/local/sbin/aging-test-uninstall")
      == (BEFORE["/usr/local/sbin/aging-test-uninstall"][0] == "file"),
      "(本机的卸载入口跟动手前一样 —— 第 5 节逐项对账)")


# ══════════════════════════════════════════════════════════════════════
section("【5】沙箱没越界: **真机上的东西一个都没动**")
# ══════════════════════════════════════════════════════════════════════
# ⚠️ 这一节以前是**恒真断言**(`check(True, ...)`) ⇒ 沙箱越界了也照样绿。
#   现在逐项对账「动手前 / 动手后」的指纹。
AFTER = snapshot()
for p_ in REAL_PATHS:
    check(BEFORE[p_] == AFTER[p_],
          "⚠️ 真机 %s 一个字节都没变" % p_,
          "动手前=%s 动手后=%s" % (BEFORE[p_], AFTER[p_]))

print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
sys.exit(0 if not FAILS else 1)

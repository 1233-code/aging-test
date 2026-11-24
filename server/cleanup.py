"""「卸载老化测试」的后端 —— **只有 deb 装出来的那一份才有**(2026-11-13)

**为什么要有它**
    工人测完一台设备, **不希望在板子上留下这个应用** —— 只留报告。
    ⇒ 界面(配置页最下面)上给一个按钮: 删掉代码 / python 环境 / 测试工具 /
    配置 / 日志 / 桌面图标, **报告与历史记录留着**。

**规矩(用户定的, 一条都不许违反)**
    · **只有 deb 版有** —— U 盘版**永远不出现**这个按钮。
      ⚠️ U 盘版的「应用」**就是那根盘**: 一个叫「删除应用」的按钮摆在
      U 盘版的界面上, 工人会理解成「删掉这根盘」⇒ 绝对不许出现。
      判据不是「不是 U 盘版」(开发机上也不是 U 盘版, 但开发机不该有),
      而是**「是不是装成 deb 了」**(代码根 == /usr/lib/aging-test)。
    · **弹窗确认** —— 弹窗上两个按钮:「确认删除」/「取消」, 点一下就完。
      ⚠️ **不许再让人手打什么字**(2026-11-13 用户原话: 「不用额外输入文字,
      太费时间了」)⇒ 打字确认那一整套(确认词 / 输入框 / 打错就没反应)都撤了;
      但**必须确认过才动手** —— 不确认就一步都不走。
    · **提醒, 不拦截** —— 别的按钮照常能用; 这一项只管它自己。
    · **报告一定留下** —— `history.db` + 所有报告 PDF + 每轮的原始证据。

**它删什么 / 留什么**
    真正的动作在 root 侧的 `scripts/uninstall.sh`(装机时装到
    `/usr/local/sbin/aging-test-uninstall`)—— 本模块只负责
    ① 回答「这台机器上能不能删」 ② 把「会删什么 / 会留什么」列清楚
    ③ 起那个脚本。

**失败原因走唯一口径**: `server/tests/_tools.py` 的 `tool_exit_reason` /
`tool_missing_reason` —— 不许自己编一句(项目已定的规矩, §9.3.5)。
"""
import os
import subprocess
from pathlib import Path
from typing import Optional

from .config import Config
from .tests._tools import tool_exit_reason, tool_missing_reason

#: deb 装出来的那一份的代码根 —— 判据就认这个
DEB_PREFIX = "/usr/lib/aging-test"

#: root 侧的收尾脚本(postinst 装到这儿; 装在**包外面** ⇒ purge 不会把它删掉,
#: 它才能活到最后把剩下的事做完)
HELPER_PATH = "/usr/local/sbin/aging-test-uninstall"

#: 检查(不删东西)那一步的超时
CHECK_TIMEOUT_SEC = 30


def _usb_mode() -> bool:
    """跑的是不是 U 盘版 —— 判据跟 shell 脚本是同一个。"""
    try:
        from .tests._tools import usb_mode
        return bool(usb_mode())
    except Exception:
        return False


def is_deb_install() -> bool:
    """这一份是不是**装成 deb** 的(代码根 == /usr/lib/aging-test)。

    ⚠️ **不能用「不是 U 盘版」当判据** —— 开发机上也不是 U 盘版, 但开发机
       根本没有「删掉应用」这回事(代码删了就干活不了了)。
    ⚠️ U 盘版**必须**先排除掉: 它的代码根在盘上, 删了就是「删掉这根盘」。
    """
    if _usb_mode():
        return False
    try:
        root = os.path.realpath(str(Config.project_root()))
    except Exception:
        return False
    return root == DEB_PREFIX or root.startswith(DEB_PREFIX + os.sep)


def helper_exists() -> bool:
    """root 侧那个收尾脚本在不在(老版本装的包没有它)。"""
    return os.path.isfile(HELPER_PATH) and os.access(HELPER_PATH, os.X_OK)


def cleanup_available() -> bool:
    """这台机器上能不能按这个按钮。"""
    return is_deb_install() and helper_exists()


def _reports_dir() -> Path:
    return Config.data_root() / "reports"


def _count_pdfs(limit: int = 5000) -> int:
    """报告目录里有多少份 PDF —— 只数个数, 不读内容。"""
    d = _reports_dir() / "pdf"
    n = 0
    try:
        with os.scandir(d) as it:
            for e in it:
                if e.is_file() and e.name.lower().endswith(".pdf"):
                    n += 1
                    if n >= limit:
                        break
    except OSError:
        return 0
    return n


def cleanup_plan() -> dict:
    """「会删什么 / 会留什么」—— 界面上原样列出来, 不藏。

    ⚠️ 报告那份**永远在「会留什么」里**, 而且放在第一条 —— 工人看这一屏
       的第一眼就该知道「报告不会没」。
    """
    rep = _reports_dir()
    return {
        "available": cleanup_available(),
        "keep": [
            f"报告与历史记录: {rep} (报告 PDF + 每轮的原始证据)",
            # ⚠️ 2026-11-20 (§8.2.6 / B1): 下面两条也**留着** ——
            #   卸载**只删** logs/ 与两个清单文件 ⇒ 数据根里其余东西本来就活着
            #   ⇒ 这次只是**把话说明白**(D23), 让人知道「删了应用, 报告还在」。
            # ⚠️ 队列里压着的那些是**还没传出去的报告副本** —— 工人要是以为
            #   「卸载 = 报告没了」, 就不会再点一次上传 ⇒ 出货证据就缺了一份。
            f"还没传出去的报告: {Config.data_root() / 'upload_queue'} "
            f"(排队中的报告副本; 报告正本也在上面那条里)",
            f"上传状态记录: {Config.data_root() / 'upload_state'} "
            f"(每一轮传没传过)",
        ],
        "remove": [
            f"应用代码与 python 环境: {DEB_PREFIX} (含 .venv, 装机时现建的那份)",
            "随包带过去的测试工具: fio / glmark2 / memtester / ethtool / iw / "
            "rfkill / busybox 等 (⚠️ 目标机上**本来就正式装过**的那些不删)",
            "配置与启动命令: /etc/aging-test/ /etc/default/aging-test / "
            "/usr/bin/aging-test"
            "  ⚠️ 里面有上传服务器的地址和 token —— 删了之后重装应用要重新填一次",
            "桌面图标: 每个用户的 ~/Desktop/aging-test.desktop",
            "日志与临时文件: <数据根>/logs/ (服务日志、时钟锚点)",
        ],
        "reports_dir": str(rep),
        "reports_count": _count_pdfs(),
    }


def _sudo_prefix() -> list:
    return ["sudo", "-n", HELPER_PATH]


def sudoers_hint() -> str:
    """sudoers 里要放行的那一行 —— 原样打给工人/管理员。

    ⚠️ **本包不自动发提权**(产线的 sudoers 白名单是厂里配的)⇒ 没放行时
       就把这一行原样打出来, 别让工人对着「提权失败」干瞪眼。
    """
    try:
        user = os.environ.get("SUDO_USER") or os.environ.get("USER") \
            or os.environ.get("LOGNAME") or "工人用户"
    except Exception:
        user = "工人用户"
    return (f"{user} ALL=(root) NOPASSWD: {HELPER_PATH}, {HELPER_PATH} --yes")


def check_ready() -> dict:
    """**先检查再动手** —— 这一步不删任何东西。

    为什么要单独一步: 提权(产线的 sudoers 白名单)可能没配、脚本可能
    没装 ⇒ 这些**必须**在动手之前就查出来, 变成一句人话给工人看;
    等到删到一半才发现就没意义了。
    """
    if not is_deb_install():
        return {
            "ok": False,
            "message": "这台机器上跑的**不是 deb 装出来的那一份** ⇒ "
                       "没有「删除应用」这个功能 (U 盘版的「应用」就是那根盘, "
                       "删不得)。",
        }
    if not helper_exists():
        return {
            "ok": False,
            "message": tool_missing_reason(
                tools="卸载脚本 " + HELPER_PATH,
                hint="重新装一次 deb (装机时会装上这个脚本): "
                     "sudo dpkg -i aging-test_*.deb",
                note="这个包是旧版本, 还没有这个脚本",
            ),
        }
    try:
        p = subprocess.run(
            _sudo_prefix() + ["--check"],
            capture_output=True, text=True, timeout=CHECK_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "message": tool_exit_reason(
            124, tool="卸载脚本的检查", stage="提权检查",
            extra="检查这一步超时了 —— 没有动任何东西。")}
    except Exception as e:
        return {"ok": False, "message": tool_exit_reason(
            1, tool="卸载脚本的检查", stage="提权检查",
            extra="没能把检查跑起来 —— 没有动任何东西。",
            log_tail=repr(e))}

    if p.returncode == 0:
        return {"ok": True, "message": (p.stdout or "").strip(),
                "plan": cleanup_plan()}
    out = ((p.stdout or "") + (p.stderr or "")).strip()
    # 提权没通 ⇒ **把要加的那一行原样打出来** —— 光说「提权失败」没用。
    extra = "**没有动任何东西** —— 提权没通或检查没过。"
    if "sudo" in out.lower():
        extra += ("请管理员在 sudoers 里放行这一条(精确到那一个脚本, "
                  "提权面就这一条):\n" + sudoers_hint())
    return {"ok": False, "message": tool_exit_reason(
        p.returncode, tool="卸载脚本的检查", stage="提权检查",
        extra=extra, log_tail=out)}


def start_cleanup(confirm) -> dict:
    """动手 —— 前提是 `check_ready()` 刚才是 ok 的, 而且人在弹窗上点了「确认删除」。

    ⚠️ `confirm` 就是**弹窗上那个「确认删除」按钮**带来的一个布尔量 ——
    **不许再让人手打什么字**(2026-11-13 用户原话: 「不用额外输入文字,
    太费时间了」)⇒ 确认就是**一个按钮**, 打字的那一套整套撤掉。
    ⚠️ 但**必须确认过才动手** —— 不确认就一步都不走。

    ⚠️ 脚本会把**服务自己停掉** ⇒ 这个 HTTP 响应**回不到浏览器** ⇒
    所以脚本是**脱离**本进程起的(新会话), 界面靠「服务没应答了」判断做完。
    """
    if not cleanup_available():
        return {"ok": False,
                "message": "这台机器上没有「删除应用」这个功能。"}
    if confirm is not True:
        return {"ok": False,
                "message": "没有确认 —— 什么都没删。"}
    log_path = str(Config.data_root() / "logs" / "uninstall.log")
    try:
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
    except OSError:
        log_path = "/tmp/aging-uninstall.log"
    try:
        with open(log_path, "ab", buffering=0) as lf:
            # start_new_session=True ⇒ 脚本**不受本服务被 TERM 的影响**
            p = subprocess.Popen(
                _sudo_prefix() + ["--yes"],
                stdout=lf, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
    except Exception as e:
        return {"ok": False, "message": tool_exit_reason(
            1, tool="卸载脚本", stage="启动",
            extra="没能把卸载脚本起起来 —— **什么都没删**。",
            log_tail=repr(e))}
    return {
        "ok": True,
        "started": True,
        "pid": p.pid,
        "reports_dir": str(_reports_dir()),
        "log_path": log_path,
        "message": "已开始删除。**服务马上会停**(这个页面随即失效)。",
    }


__all__ = [
    "DEB_PREFIX", "HELPER_PATH",
    "is_deb_install", "helper_exists", "cleanup_available",
    "cleanup_plan", "check_ready", "start_cleanup",
]

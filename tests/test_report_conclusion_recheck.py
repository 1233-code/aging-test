"""回归测试: 报告的整轮结论**必须跟逐项结果对得上**(2026-11-16 复查出来的洞)。

两个洞, 都跟「纸面归档」有关:

**① 结论不复核**
    整轮状态是**跑完那一刻**算出来存进库的。后来重测合并、手工重导、
    中途崩了 ⇒ 库里那个 status 就可能跟**逐项结果**对不上
    ⇒ 报告顶上印「整体通过」, 下面逐项却有红的 ⇒ **纸上自己打架**
    ⇒ 收货/质检的人**只看结论那一句** ⇒ 假通过比误杀还难查。

    ⇒ 修法: 按逐项结果用**同一个** `db.decide_run_status` 重算一遍,
      **只往严的一边改**(passed→partial/stopped/failed 改;
      failed→passed **不改** —— 静默的「通过」比明确的「失败」危害大得多)。

**② 报告上印着两颗星号**
    报告是 **HTML**, **不跑 markdown** ⇒ 我们自己写的说明里写 `**强调**`,
    纸面上就是**两颗星号**(2026-11-16 复查发现的)。

跑法: .venv/bin/python -m tests.test_report_conclusion_recheck
"""
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import boot_evidence as be
from server import clock
from server import report as report_mod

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


def row(status, name="cpu"):
    return {"test_name": name, "status": status, "log": "日志",
            "metrics": None, "error": None}


def make_run(status="passed", **over):
    run = {
        "id": 900,
        "sn": "SN-TEST-9001",
        "operator": "产线甲",
        "status": status,
        "started_at": 1000,
        "finished_at": 2000,
        "summary": {"total": 3, "passed": 3, "failed": 0, "error": 0,
                    "skipped": 0, "not_run": 0, "planned": 3},
        "config": {"tests": {}},
    }
    run.update(over)
    return run


def main():
    section("① 复核: 只往严的一边改")
    cases = [
        # (库里存的状态, 逐项结果, 期望, 为什么)
        ("passed", [row("passed"), row("passed")], "passed", "都过了 ⇒ 不变"),
        ("passed", [row("passed"), row("failed")], "failed",
         "有一项失败 ⇒ 库里那个「passed」是假的 ⇒ 改成 failed"),
        ("passed", [row("passed"), row("error")], "failed",
         "有一项没测成 ⇒ 整轮不是「通过」"),
        ("passed", [row("passed"), row("skipped")], "partial",
         "有未测项 ⇒ 不许写「整体通过」(2026-11-13 用户提的)"),
        ("passed", [row("passed"), row("stopped")], "stopped",
         "有没跑到的项 ⇒ 整轮没跑完"),
        ("failed", [row("passed"), row("passed")], "failed",
         "库里是 failed 而重算出来 passed ⇒ **不改**"
         "(静默的「通过」比明确的「失败」危害大得多)"),
        ("partial", [row("passed"), row("passed")], "partial",
         "库里是 partial 而重算出来 passed ⇒ **不改**"
         "(「有未测项」这件事不能被抹掉)"),
        ("stopped", [row("passed"), row("passed")], "stopped",
         "库里是 stopped 而重算出来 passed ⇒ **不改**"),
    ]
    for stored, results, want, why in cases:
        got = report_mod.recheck_run_status(make_run(stored), results)
        check(got == want, "库里「%s」+ 逐项 %s ⇒ 「%s」" % (
            stored, [r["status"] for r in results], want), f"实际「{got}」· {why}")

    section("② 报告上印的结论跟逐项对得上")
    html = report_mod.render_html(
        make_run("passed"), [row("passed"), row("failed")],
        "SN-TEST-9001.pdf")
    i = html.find("整体结论")
    row_html = html[i:i + 400] if i >= 0 else ""
    check("failed" in row_html,
          "逐项有失败时, 报告的「整体结论」那一行不是 passed", row_html[:200])
    check("st-passed" not in row_html,
          "那个状态标签也不是 passed 样式", row_html[:200])

    section("③ 报告上**不许**出现 markdown 星号")
    html = report_mod.render_html(
        make_run("passed"), [row("passed")], "SN-TEST-9001.pdf",
        clock_skew="归档顺序可信, 但**不能当准点用**。")
    check("**" not in html.split("</body>")[0].split("clock-skew")[-1][:600],
          "时钟横幅那段里没有星号",
          html.split("clock-skew")[-1][:300] if "clock-skew" in html else "")

    # 旁挂文件里本来就带着星号(老盘上写的) ⇒ 渲染时也要去掉
    html2 = report_mod.render_html(
        make_run("passed"), [row("passed")], "SN-TEST-9001.pdf",
        clock_skew="归档顺序可信, 但**不能当准点用**。")
    check("**不能当准点用**" not in html2,
          "老文件里的星号也被去掉了(渲染边界统一处理)")

    section("④ 内核日志那段: 我们的说明不带星号, **日志原样不动**")
    kind, why = be.classify_reboot(
        "systemd-shutdown[120]: Stopping systemd\n"
        "systemd[1]: Reached target Shutdown.\n")
    check("**" not in why, "「软重启」的说明里没有星号", why[:200])
    check("完整的关机序列" in why, "说明内容还在", why[:200])

    kind2, why2 = be.classify_reboot("Kernel panic - not syncing: oops\n")
    check("**" not in why2, "「硬复位」的说明里没有星号", why2[:200])
    check("reboot -f" in why2, "说明内容还在", why2[:200])

    # 日志正文里的星号**不许**被我们改掉(那是证据)
    raw = "Kernel panic - not syncing: **BAD** oops\n"
    kind3, why3 = be.classify_reboot(raw)
    check("**BAD**" in why3,
          "内核日志里的内容**原样保留**(那是证据, 不许我们改)", why3[:200])

    section("⑤ 时钟旁挂文件写出来的时候就不带星号")
    tmp = tempfile.mkdtemp(prefix="aging-skew-")
    old = os.environ.get("AGING_DATA_DIR")
    os.environ["AGING_DATA_DIR"] = tmp
    # ⚠️ 时钟模块是**进程级状态** ⇒ 改之前先存, 改完还原(别的测试还在用)。
    saved = (clock._mode, clock._skew_sec, clock._ref_wall,
             clock._initialized, clock._anchor_writes)
    try:
        # 摆成「推算模式」—— 否则 write_run_skew 直接不写(没这回事就不写)。
        clock._initialized = True
        clock._mode = "estimated"
        clock._skew_sec = 3600.0
        clock._ref_wall = time.time()
        clock.enable_anchor(True)
        p = clock.write_run_skew(1)
        text = p.read_text(encoding="utf-8") if p else ""
        check(p is not None, "旁挂文件写出来了", p)
        check("不能当准点用" in text, "旁挂文件里说了「不能当准点用」", text[:200])
        check("**" not in text, "而且**不带星号**(它会原样印在报告上)", text[:200])
    finally:
        (clock._mode, clock._skew_sec, clock._ref_wall,
         clock._initialized, clock._anchor_writes) = saved
        if old is None:
            os.environ.pop("AGING_DATA_DIR", None)
        else:
            os.environ["AGING_DATA_DIR"] = old

    print("\n" + "=" * 60)
    if FAILS:
        print("✗ %d 项失败 / 共 %d 项" % (len(FAILS), PASSES + len(FAILS)))
        for f in FAILS:
            print("   · " + f)
        return 1
    print("✓ 全部通过 (%d 项)" % PASSES)
    return 0


if __name__ == "__main__":
    sys.exit(main())

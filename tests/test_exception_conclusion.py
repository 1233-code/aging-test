"""回归测试: **异常路径要落结论**(2026-11-16 全项目复查的 C 组)。

「异常路径不落结论」这一组毛病, 共同点是: **事情出了, 但没人说得清**。
一件都不许悄悄过去 —— 该让工人知道的必须让他知道, 该记进纸面的必须
记进纸面。

这一批盯六件事:

  ① **整轮异常终止 ⇒ 原因落进库**(`runs.error`)
     病根: `finish_run()` 没传 `error` ⇒ 那一列永远是 NULL ⇒
     报告里那个「系统级错误」块(`{% if run.error %}`)**永远不成立**
     ⇒ **纸面上看不出这一轮为什么崩**。
  ② **异常终止 ⇒ summary 要带数字**
     病根: summary 只有 `{"reason": ...}` ⇒ 报告写「共勾选了 0 项」
     —— 工人明明勾了 9 项 ⇒ 纸上跟「压根没勾」一模一样, 读者没法判断
     这一轮**测到哪儿了**。
  ③ **写库失败不许牵连父轮**
     病根: mini 行跟父轮行在**同一个 try** 里 ⇒ mini 行写失败时,
     **父轮那一行压根没写** ⇒ 父轮的结论停在首测那一版(「failed」)
     ⇒ 重测其实已经过了, 父轮永远判不合格 ⇒ **好板子被误判返修**。
  ④ **写库失败要报出来, 但不改判定**
     写库失败不是板子的锅(误杀好板 > 漏判边缘板) ⇒ 只报不改:
     界面一条横幅 + summary 里留痕(存进库 ⇒ 历史页重开也看得见)。
  ⑤ **WS 队列满不许静默丢事件**
     病根: `except QueueFull: pass` ⇒ 事件凭空消失, 界面停在旧状态上,
     而日志里一个字都没有 ⇒ 事后没人查得出「那条事件发出去没有」。
     ⇒ 记一笔 + 把积压换成一条「重新对表」(快照里带着每一项的结论)。
  ⑥ **chromium 异常不许留孤儿进程 / 半成品不许留在盘上**
     病根: 只有**超时**那条路杀进程 ⇒ 别的异常把 chromium 扔在那儿跑;
     导出失败时那个 `.staging-*.pdf` 也一直留着 ⇒ 盘慢慢被占满。

用**真库**(临时 SQLite 文件) + **假 report**: 逐项结果行是真的写进库里的,
报告导出在这里挡掉, 不往生产的 reports/pdf/ 里丢假报告。
跑法: .venv/bin/python -m tests.test_exception_conclusion
"""
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import db as DB
from server import report as report_mod
from server import runner as R
from server.db import Database
from server.tests.base import TestCase, TestResult
from tests._tmp import mkdtemp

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


class FakeReport:
    """§8.2 报告导出必须在这里挡掉 —— 真跑会往生产的 reports/pdf/ 丢假报告。"""

    @classmethod
    async def export_pdf(cls, run, results, *a, **kw):
        return "/fake/report.pdf"

    @staticmethod
    def find_chromium():
        return "/fake/chromium"

    @staticmethod
    def output_dir():
        return None


R.report = FakeReport
R.INTERVAL_BETWEEN_TESTS_SEC = 0


# ────────────────────────────── 假测试项 ──────────────────────────────

def mk(name, status="passed", error=None):
    class T(TestCase):
        def __init__(self):
            self.display_name = f"假测试项-{name}"

        async def run(self, ctx):
            return TestResult(status=status, error=error)

    T.name = name
    T.display_name = f"假测试项-{name}"
    return T


async def fetch_run(rid):
    async with DB.aiosqlite.connect(DB.DB_PATH) as db:
        cur = await db.execute(
            "SELECT status, summary_json, error FROM runs WHERE id=?", (rid,))
        return await cur.fetchone()


async def fetch_items(rid):
    async with DB.aiosqlite.connect(DB.DB_PATH) as db:
        cur = await db.execute(
            "SELECT test_name, status FROM results WHERE run_id=? ORDER BY id",
            (rid,))
        return await cur.fetchall()


# ══════════════════════════════════════════════════════════════════════
async def case1():
    """① + ②: 整轮异常终止 ⇒ 原因落进库, summary 带数字。"""
    section("【1】整轮异常终止: 原因要落进库, summary 要带数字")

    # 让**写库**在「开跑标记」那一步就炸 —— 那一步在 _run_one 的 try 之外,
    # 正是注释里点名的「最常见的死法」(U 盘满了 / SQLite 文件坏了)。
    orig_upsert = Database.upsert_result

    async def boom(*a, **kw):
        raise RuntimeError("模拟: 盘满了, 这一行写不进去")

    Database.upsert_result = staticmethod(boom)
    try:
        rn = R.TestRunner()
        cfg = {"tests": {"a": {"enabled": True}}, "project_root": ""}
        enabled = [("a", mk("a"))]
        rn.run_id = await Database.create_run(cfg, {"sn": "SN-CRASH-0001"})
        rn.status = "running"
        events = []
        orig_broadcast = rn._broadcast

        async def spy(ev):
            events.append(ev)
            await orig_broadcast(ev)

        rn._broadcast = spy
        await rn._run_tests(enabled, cfg, write_to_parent=False)
    finally:
        Database.upsert_result = orig_upsert

    fin = [e for e in events if e.get("type") == "run_finished"]
    check(len(fin) == 1, "异常终止也发出了 run_finished(界面不会冻住)", len(fin))
    if not fin:
        return
    ev = fin[0]
    check(ev.get("status") == "error", "整轮判 error", ev.get("status"))
    check("模拟: 盘满了" in (ev.get("error") or ""),
          "run_finished 带着异常原因(界面上看得见)", ev.get("error"))

    summary = ev.get("summary") or {}
    check(summary.get("planned") == 1,
          "⚠️ summary 带着 planned(不再是「共勾选了 0 项」)", summary)
    check("total" in summary and "passed" in summary,
          "⚠️ summary 带着全套计数(报告能对账)", summary)
    check(summary.get("reason"), "summary 记着崩在哪儿", summary.get("reason"))

    # 库里的那一行
    row = await fetch_run(rn.run_id)
    check(row is not None, "库里那一行还在", row)
    if row:
        st, summary_json, err = row
        check(st == "error", "库里 status = error", st)
        check(err and "模拟: 盘满了" in err,
              "⚠️ runs.error 落进库了(报告的「系统级错误」块成立)", err)
        s = json.loads(summary_json or "{}")
        check(s.get("planned") == 1,
              "⚠️ 库里的 summary 也带 planned", s)


# ══════════════════════════════════════════════════════════════════════
async def case2():
    """③: mini 行写失败 ⇒ 父轮那一行**照样**更新。"""
    section("【2】写库失败不许牵连父轮 (mini 行失败 → 父轮仍更新)")

    # 先造一个父轮, 那一项判 failed(首测的结论)。
    cfg = {"tests": {"a": {"enabled": True}}, "project_root": ""}
    parent_id = await Database.create_run(cfg, {"sn": "SN-PARENT-0001"})
    await Database.upsert_result(parent_id, "a", status="failed",
                                 error="首测失败", log="首测日志")

    orig_upsert = Database.upsert_result

    async def boom_for_mini(run_id, test_name, **fields):
        # 只让 **mini 轮**的**结论行**写失败; 父轮那一行照常写。
        # (「running」那个开跑标记照常写 —— 那是另一处, 跟这里要验的不是
        #  一回事。)
        if run_id != parent_id and fields.get("status") != "running":
            raise RuntimeError("模拟: mini 行写不进去")
        return await orig_upsert(run_id, test_name, **fields)

    Database.upsert_result = staticmethod(boom_for_mini)
    try:
        rn = R.TestRunner()
        rn.run_id = await Database.create_run(cfg, {"sn": "SN-MINI-0001"})
        rn.parent_run_id = parent_id
        rn.mode = "mini"
        rn.status = "running"
        enabled = [("a", mk("a", status="passed"))]
        await rn._run_tests_body(enabled, cfg, write_to_parent=True)
    finally:
        Database.upsert_result = orig_upsert

    items = {n: st for n, st in await fetch_items(parent_id)}
    check(items.get("a") == "passed",
          "⚠️ mini 行写失败, 父轮那一行**照样**更新成 passed", items)
    check(rn._db_write_failures,
          "写库失败被记下来了", rn._db_write_failures)


# ══════════════════════════════════════════════════════════════════════
async def case3():
    """④: 写库失败要报出来(WS 事件 + summary 留痕), 但**不改判定**。"""
    section("【3】写库失败: 报出来, 但不改这一轮的判定")

    orig_upsert = Database.upsert_result
    seen = []

    async def boom(run_id, test_name, **fields):
        if fields.get("status") == "running":
            return await orig_upsert(run_id, test_name, **fields)
        raise RuntimeError("模拟: 写不进去")

    Database.upsert_result = staticmethod(boom)
    try:
        rn = R.TestRunner()
        cfg = {"tests": {"a": {"enabled": True}}, "project_root": ""}
        rn.run_id = await Database.create_run(cfg, {"sn": "SN-FAILWRITE-01"})
        rn.status = "running"
        events = []
        orig_broadcast = rn._broadcast

        async def spy(ev):
            events.append(ev)
            await orig_broadcast(ev)

        rn._broadcast = spy
        enabled = [("a", mk("a"))]
        await rn._run_tests_body(enabled, cfg, write_to_parent=False)
    finally:
        Database.upsert_result = orig_upsert

    warns = [e for e in events if e.get("type") == "db_write_failed"]
    check(len(warns) == 1,
          "⚠️ 界面上有一条 db_write_failed 事件(工人看得见)", len(warns))
    if warns:
        check(warns[0].get("name") == "a", "事件指明了是哪一项", warns[0])

    row = await fetch_run(rn.run_id)
    check(row is not None, "这一轮照样落了库", row)
    if row:
        st, summary_json, err = row
        s = json.loads(summary_json or "{}")
        check(s.get("db_write_failures"),
              "⚠️ summary 里留了痕(存进库 ⇒ 历史页重开也看得见)", s)
        check(st in ("passed", "partial", "failed", "stopped", "skipped", "error"),
              "判定还是六档里的某一档", st)
        check(st != "failed",
              "⚠️ 写库失败**没有**把这一轮判成不合格(误杀好板 > 漏判边缘板)",
              st)


# ══════════════════════════════════════════════════════════════════════
async def case4():
    """⑤: WS 队列满 ⇒ 记一笔 + 改发「重新对表」。"""
    section("【4】WS 队列满: 不许静默丢事件")

    rn = R.TestRunner()
    q = rn.subscribe()
    # 把队列塞满(200 是 maxsize)。
    for i in range(200):
        q.put_nowait({"type": "log", "line": str(i)})

    events = []
    orig_broadcast = rn._broadcast

    async def spy(ev):
        events.append(ev)
        await orig_broadcast(ev)

    rn._broadcast = spy
    await rn._broadcast({"type": "test_finished", "name": "a"})

    check(rn._dropped_events == 1,
          "⚠️ 丢的事件被记了数(不是静默 pass)", rn._dropped_events)

    got = []
    while True:
        try:
            got.append(q.get_nowait())
        except asyncio.QueueEmpty:
            break
    check(any(g.get("type") == "resync" for g in got),
          "⚠️ 改发了一条「重新对表」", [g.get("type") for g in got[:3]])
    resync = next((g for g in got if g.get("type") == "resync"), None)
    if resync:
        snap = resync.get("snapshot") or {}
        check("results" in snap and "test_queue" in snap,
              "「重新对表」带着完整快照(每一项的结论都在里面)", list(snap)[:6])


# ══════════════════════════════════════════════════════════════════════
async def case5():
    """⑥: chromium 异常 ⇒ 杀掉它, 不留孤儿进程。"""
    section("【5】chromium 异常: 杀掉它, 不留孤儿进程")

    killed = []

    class FakeProc:
        returncode = 0

        async def communicate(self):
            raise RuntimeError("模拟: 事件循环出事了")

        def kill(self):
            killed.append(True)

    orig_exec = asyncio.create_subprocess_exec

    async def fake_exec(*a, **kw):
        return FakeProc()

    asyncio.create_subprocess_exec = fake_exec
    try:
        raised = None
        try:
            await report_mod._print_pdf("/fake/chromium",
                                         Path("/tmp/x.html"),
                                         Path("/tmp/x.pdf"))
        except Exception as e:
            raised = e
        check(raised is not None, "异常照常往上抛(不吞)", raised)
        check(bool(killed),
              "⚠️ chromium 被杀了(以前只有超时那条路才杀 ⇒ 留一堆孤儿进程)",
              killed)
    finally:
        asyncio.create_subprocess_exec = orig_exec


# ══════════════════════════════════════════════════════════════════════
async def case6():
    """⑥: 导出失败 ⇒ 自己刚建的半成品删掉(且只删这一个)。"""
    section("【6】导出失败: 半成品 staging 删掉, 别的不碰")

    tmp = Path(mkdtemp(prefix="aging_staging_"))
    orig_dir = report_mod.output_dir
    orig_print = report_mod._print_pdf
    orig_chromium = report_mod.find_chromium

    report_mod.output_dir = lambda: tmp

    async def boom(chromium, html_path, pdf_path, *a, **kw):
        # 造一个半成品(模拟 chromium 落了半个文件), 然后报错。
        # ⚠️ 文件名要用**传进来的那个** staging 路径 —— 导出函数只认得
        #   自己建的那一个。
        Path(pdf_path).write_bytes(b"%PDF-1.4 half")
        raise report_mod.ReportError("模拟: chromium 挂了")

    report_mod._print_pdf = boom
    report_mod.find_chromium = lambda: "/fake/chromium"
    try:
        run = {
            "id": 999, "sn": "SN-STAGING-001", "operator": "甲",
            "status": "passed", "started_at": 1000, "finished_at": 2000,
            "summary": {"total": 1, "passed": 1, "failed": 0, "error": 0,
                        "skipped": 0, "not_run": 0, "planned": 1},
            "config": {"tests": {}},
        }
        raised = None
        try:
            await report_mod.export_pdf(run, [])
        except Exception as e:
            raised = e
        check(raised is not None, "导出失败照常抛(调用方负责降级)", raised)

        left = sorted(p.name for p in tmp.iterdir())
        check(not [n for n in left if n.startswith(".staging-")],
              "⚠️ 半成品被删了(盘就那么大, 每失败一次留一个垃圾受不了)", left)
    finally:
        report_mod.output_dir = orig_dir
        report_mod._print_pdf = orig_print
        report_mod.find_chromium = orig_chromium

    # 「只删自己那一个」这条规矩: 正式报告碰都不许碰。
    keep = tmp / "SN-TEST_20260101_000000.pdf"
    keep.write_bytes(b"%PDF-1.4 real")
    report_mod._discard_staging(keep)
    check(keep.exists(),
          "⚠️ 正式报告删不掉(名字不是 .staging-*.pdf ⇒ 直接跳过)", keep)


async def case7():
    """闭环: 异常原因要**印在纸上**(报告模板)。"""
    section("【7】异常原因要印在报告上(纸面上也看得见)")

    run = {
        "id": 555, "sn": "SN-CRASH-0002", "operator": "甲",
        "status": "error", "started_at": 1000, "finished_at": 2000,
        # 异常终止那一轮: 原因在 error 列里, summary 带着数字
        "error": "RuntimeError('模拟: 盘满了, 这一行写不进去')",
        "summary": {"total": 3, "passed": 3, "failed": 0, "error": 0,
                    "skipped": 0, "not_run": 0, "planned": 9,
                    "reason": "模拟: 盘满了"},
        "config": {"tests": {}},
    }
    html = report_mod.render_html(run, [], "SN-CRASH-0002_20261116_120000.pdf")
    check("系统级错误" in html,
          "⚠️ 报告上有「系统级错误」这一块", html[:0])
    check("模拟: 盘满了" in html,
          "⚠️ 异常原因**印在纸上**了", None)

    # 写库失败的那一块
    run2 = dict(run)
    run2["error"] = None
    run2["summary"] = dict(run["summary"])
    run2["summary"]["db_write_failures"] = [
        {"name": "WiFi 无线", "where": "本轮", "reason": "盘满了"}]
    html2 = report_mod.render_html(run2, [], "SN-CRASH-0002_20261116_120000.pdf")
    check("没存进历史记录" in html2,
          "⚠️ 报告上说清了「有几项没存进历史记录」", None)
    check("仍然有效" in html2,
          "⚠️ 那一块先讲「结论仍然有效」", None)


async def main():
    tmp = mkdtemp(prefix="aging_excconcl_")
    DB.DB_PATH = Path(tmp) / "t.db"
    await Database.init()

    for c in (case1, case2, case3, case4, case5, case6, case7):
        await c()

    print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
    for f in FAILS:
        print("  ✗ " + f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

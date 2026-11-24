"""§7.6 回归测试: 快照里那几个**新字段**是不是真的在快照上。

前端那套「靠快照恢复」的逻辑 (tests/test_frontend_snapshot.js) 是靠这几个
字段撑起来的:

    test_queue —— 这一轮**计划**跑哪几项、按什么顺序 (含还没跑到的)
    pdf_path   —— 这一轮导出的 PDF 在哪 (§8.2 按钮二选一)
    sn         —— 这一轮测的是哪台机器
    error      —— 整轮异常终止的原因

少一个, 前端就有一条恢复路径是瞎的: 比如少了 test_queue, 页面刷新后
「还没跑到的那几项」会整个消失 —— 进度条分母不对, 总结页也少几行, 而
界面上一点异常都看不出来。

这个测试只碰内存里的假 Database / 假 report —— 不写生产库、不写
reports/pdf/ 归档目录、不碰真硬件。
跑法: .venv/bin/python -m tests.test_snapshot_fields
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# ⚠️ **把数据根指到临时目录**(2026-11-20 第四轮复查补上)——
#   这个文件以前**没设 `AGING_DATA_DIR`** ⇒ 它的数据根 = **仓库根**
#   ⇒ 「不写生产库」这件事**全靠假库假导出撑着** ⇒ 将来 `_run_tests_body`
#   里新增任何一条写路径(哪怕是 `clock` 的某个开关被打开), 第一个落地点
#   就是**仓库自己的 `reports/history.db` / `reports/pdf/`**。
#   ⇒ 改成「靠隔离」, 不只靠假件。
from tests._tmp import mkdtemp

os.environ["AGING_DATA_DIR"] = mkdtemp(prefix="aging-snapshot-")

from server import runner as R
from server.boot_evidence import current_boot_id as _current_boot_id  # noqa: E402
_BOOT_ID = _current_boot_id()
from server.tests.base import TestCase, TestResult, TEST_REGISTRY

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


class FakeDb:
    @staticmethod
    async def create_run(config, meta=None): return 1

    @staticmethod
    async def create_mini_run(pid, config, meta=None): return 99

    @staticmethod
    async def get_run(rid): return None

    @staticmethod
    async def upsert_result(*a, **k): pass

    @staticmethod
    async def finish_run(*a, **k): pass

    @staticmethod
    async def set_pdf_path(*a, **k): pass

    # ⚠️ **这个方法以前是缺的**(2026-11-20 第四轮复查补上)——
    #   runner 在**重测合并**那条路上会调它 ⇒ 假库没这个方法 ⇒ 打印一行
    #   `AttributeError: type object 'FakeDb2' has no attribute
    #   'get_result_attempts'` ⇒ **噪音** ⇒ 让人分不清「这个文件本来就红」。
    @staticmethod
    async def get_result_attempts(*a, **k): return {}

    # ⚠️ **这个方法也是缺的**(2026-11-24 第七轮复核补上)——
    #   补测那道闸要问「这是不是当轮」(库里最近跑的那一轮是谁)⇒ 假库
    #   没这个方法 ⇒ 闸门 **fail-closed**(拦住补测)⇒ 这个测试(测的是
    #   「mini 队列只含重测的那几项」)会被**误伤**。
    @staticmethod
    async def latest_root_run_id(*a, **k): return 120


class FakeReport:
    """挡住真导出 —— 真导出会往生产归档目录 reports/pdf/ 里写文件。"""

    calls = 0

    @classmethod
    async def export_pdf(cls, run, results):
        cls.calls += 1
        return "/fake/report.pdf"

    @staticmethod
    def find_chromium(): return "/fake/chromium"

    @staticmethod
    def output_dir(): return None


R.Database = FakeDb
R.report = FakeReport
R.INTERVAL_BETWEEN_TESTS_SEC = 0


def mk(name, display):
    """造一个假测试项 —— 只为占住队列, 不会真的跑。"""

    class T(TestCase):
        pass

    T.name, T.display_name = name, display

    async def run(self, ctx):
        return TestResult(status="passed")

    T.run = run
    return T


def install(*pairs):
    for n, d in pairs:
        TEST_REGISTRY[n] = mk(n, d)


def _snapshot(rn):
    """取快照 —— **崩了也要说人话, 不许把整个文件带崩**。

    ⚠️ **为什么要有这个**(2026-11-20 第四轮复查)—— 原来这里直接
       `rn.snapshot()` ⇒ 变异把 runner 的 `summary` 属性整个去掉时,
       它抛 `AttributeError` ⇒ **本文件从这一行往后全部不跑** ⇒
       前面①~⑥的断言虽然打过, 后面的证据**全丢了**。
       ⇒ 现在包一层: 抛了就记一条失败, 后面**继续跑**。
    """
    try:
        return rn.snapshot()
    except Exception as e:                # noqa: BLE001
        check(False, "snapshot() 不许抛异常(界面整个挂不起来)", e)
        return {}


async def main():
    # ⚠️ **先探一下「开跑前取快照」** —— 万一 runner 少了哪个属性, 这里
    #   抛异常的话, 后面每一个断言都跑不到 ⇒ 回归脚本会「崩了」而不是
    #   「变红」⇒ 那样就看不出是**哪一条**被改坏了(2026-11-20 复查)。
    try:
        _s0 = R.TestRunner().snapshot()
        check(isinstance(_s0, dict),
              "开跑前取快照得出一个字典(界面连页面都起不来)")
    except Exception as e:                # noqa: BLE001
        check(False, "开跑前取快照不许抛异常(界面整个挂不起来)", e)

    print("【1】snapshot() 必须带齐 test_queue / pdf_path / sn / error")
    install(("memory", "内存"), ("emmc", "EMMC"), ("cpu", "CPU"))

    rn = R.TestRunner()
    rn.run_id = 120
    rn.status = "running"
    rn.sn = "SN-TEST-0001"
    rn.test_queue = ["memory", "emmc", "cpu"]
    rn.pdf_path = "/reports/pdf/SN-TEST-0001_20261026_092509.pdf"
    rn.run_error = "KeyError('x')"

    s = _snapshot(rn)
    for f in ("test_queue", "pdf_path", "sn", "error"):
        check(f in s, f"snapshot 里有 {f}")
    check(s["test_queue"] == ["memory", "emmc", "cpu"],
          "test_queue 原样带出来", s.get("test_queue"))
    check(s["pdf_path"] == rn.pdf_path, "pdf_path 原样带出来")
    check(s["sn"] == "SN-TEST-0001", "sn 原样带出来")
    check(s["error"] == "KeyError('x')", "error 原样带出来")

    # 队列得是**副本** —— 快照返回后 runner 还会往队列里加东西的话,
    # 已经发出去的快照会被偷偷改掉(前端拿到的列表会跟别的连接看到的不一样)。
    s2 = _snapshot(rn)
    s2["test_queue"].append("篡改")
    check(rn.test_queue == ["memory", "emmc", "cpu"],
          "test_queue 是副本, 改快照改不到 runner", rn.test_queue)

    print("\n【2】start(): 队列必须跟**真正要跑的**列表一模一样")
    rn2 = R.TestRunner()
    ran = {}

    async def fake_run_tests(enabled_tests, config, write_to_parent=False):
        ran["names"] = [n for n, _ in enabled_tests]
        ran["order"] = [n for n, _ in enabled_tests]

    rn2._run_tests = fake_run_tests

    cfg = {
        "tests": {
            "memory": {"enabled": True}, "emmc": {"enabled": True},
            "cpu": {"enabled": True}, "hdmi": {"enabled": False},
        },
        "order": None,
        "project_root": "",
    }
    await rn2.start(cfg)
    await asyncio.sleep(0.01)          # 让 start() 里建的那个 task 跑起来
    check("names" in ran, "确实开跑了", ran)
    check(rn2.test_queue == ran["names"],
          "队列 == 实际跑的列表 (顺序也一样)",
          f"{rn2.test_queue} vs {ran.get('names')}")
    check("hdmi" not in rn2.test_queue, "没勾的项不在队列里")
    check(len(rn2.test_queue) == 3, "队列长度 = 3", len(rn2.test_queue))

    print("\n【3】start_mini(): 队列只含**重测的那几项**")
    rn3 = R.TestRunner()
    ran3 = {}

    async def fake_run_tests3(enabled_tests, config, write_to_parent=False):
        ran3["names"] = [n for n, _ in enabled_tests]

    rn3._run_tests = fake_run_tests3

    class FakeDb2(FakeDb):
        @staticmethod
        async def get_run(rid):
            return {
                "id": rid, "sn": "SN-PARENT",
                "operator": "产线甲", "batch": "B1",
                "config": {
                    "tests": {
                        "memory": {"enabled": True}, "emmc": {"enabled": True},
                        "cpu": {"enabled": True},
                    },
                    "project_root": "",
                    # ⚠️ **开机 ID**(2026-11-23): 父轮带上开机 ID ⇒ 补测
                    #   闸门认得出「板子没重启过」⇒ 不会按「老记录」拦住。
                    "boot_id": _BOOT_ID,
                },
            }

    R.Database = FakeDb2
    await rn3.start_mini(120, ["emmc", "cpu"])
    await asyncio.sleep(0.01)
    check(rn3.test_queue == ["emmc", "cpu"],
          "mini 队列 = 只重测的两项", rn3.test_queue)
    check(rn3.test_queue == ran3.get("names"),
          "mini 队列 == 实际跑的列表", f"{rn3.test_queue} vs {ran3.get('names')}")
    check(rn3.sn == "SN-PARENT", "mini 沿用父轮的 SN", rn3.sn)
    check(rn3.operator == "产线甲", "mini 沿用父轮的测试人员", rn3.operator)
    R.Database = FakeDb

    print("\n【4】run_finished 事件要带上 sn / finished_at / error")
    rn4 = R.TestRunner()
    q = rn4.subscribe()
    rn4.run_id = 120
    rn4.sn = "SN-TEST-0001"
    rn4.status = "passed"
    rn4.finished_at = 12345.0
    rn4.run_error = None
    rn4.run_config = {}
    await rn4._broadcast({
        "type": "run_finished", "status": "passed", "summary": {},
        "mode": "full", "parent_run_id": None,
        "sn": rn4.sn, "finished_at": rn4.finished_at, "error": rn4.run_error,
    })
    ev = q.get_nowait()
    check(ev["type"] == "run_finished", "收到 run_finished")
    check(ev.get("sn") == "SN-TEST-0001", "事件里有 sn", ev.get("sn"))
    check(ev.get("finished_at") == 12345.0, "事件里有 finished_at")
    check("error" in ev, "事件里有 error 这个键(哪怕是 None)")

    print("\n【5】导出完 PDF 之后, 快照里的 pdf_path 要有值 (§8.2 按钮二选一)")
    rn5 = R.TestRunner()
    rn5.run_id = 120
    rn5.run_config = {}
    await rn5._export_pdf({"passed": 1, "failed": 0})
    check(rn5.pdf_path == "/fake/report.pdf", "runner 上记下了导出路径", rn5.pdf_path)
    check(_snapshot(rn5)["pdf_path"] == "/fake/report.pdf",
          "快照里带上了 pdf_path")
    check(FakeReport.calls == 1, "确实调了一次导出")

    print("\n【6】导出失败**不能**掀翻整轮 (§8.2 硬规则)")
    class BrokenReport(FakeReport):
        @classmethod
        async def export_pdf(cls, run, results):
            raise OSError("磁盘满了")

    R.report = BrokenReport
    rn6 = R.TestRunner()
    rn6.run_id = 121
    rn6.run_config = {}
    q6 = rn6.subscribe()
    await rn6._export_pdf({"passed": 1, "failed": 0})
    check(rn6.pdf_path is None, "导出失败 → pdf_path 保持 None", rn6.pdf_path)
    evs = []
    while not q6.empty():
        evs.append(q6.get_nowait())
    check(any(e["type"] == "report_failed" for e in evs),
          "推了一条 report_failed", [e["type"] for e in evs])
    R.report = FakeReport

    print("\n【7】快照必须带着这一轮的 summary(界面那句「未测 N 项」靠它)")
    # 病根: runSummary 以前**只在 run_finished 那条 WS 消息里赋值** ⇒
    # 工人一按 F5 / 一重连, 「这一轮未测了 N 项」就没了 ⇒ 而 D16 恰恰
    # 是要操作者「看着未测了几项」再决定传哪一份 ⇒ 刷新一下就把这个
    # 提示弄丢, 正是它要防的事。修法: 快照里带上 summary。
    rn7 = R.TestRunner()
    check("summary" in _snapshot(rn7),
          "快照里**有这个键**(哪怕还没跑完)")
    check(_snapshot(rn7)["summary"] is None,
          "还没开跑 ⇒ summary 是 None(不是空字典 —— 空字典会被前端当成"
          "「有数据但全是 0」)", _snapshot(rn7)["summary"])

    # 异常收尾(没勾任何项)—— 这一条最容易漏: 异常路径也得让快照带着 summary
    rn8 = R.TestRunner()
    rn8.run_id = 130
    await rn8._run_tests_body([], {"tests": {}}, False)
    check(rn8.summary is not None,
          "异常收尾之后 runner 上记住了 summary", rn8.summary)
    check(_snapshot(rn8).get("summary") is not None,
          "异常收尾之后快照里带着 summary")
    check(_snapshot(rn8)["summary"].get("planned") == 0,
          "summary 里的数字是这一轮真算出来的", _snapshot(rn8)["summary"])

    # 正常收尾: **真跑一遍**收尾路径(全假: 假库 / 假导出)⇒ 验证
    # 「summary 记在 runner 上 ⇒ 快照带得出去」这一整条链。
    # ⚠️ 跑的是 `_run_tests_body`(不经过 `_run_tests` 那层护栏)⇒
    #    不会去建 ItemMarker(那个要往盘上写现场记录)⇒ 不碰生产盘。
    class T2(TestCase):
        pass
    T2.name, T2.display_name = "memory", "内存"

    async def _run_ok(self, ctx):
        return TestResult(status="passed")
    T2.run = _run_ok

    rn9 = R.TestRunner()
    rn9.run_id = 131
    rn9.sn = "SN-TEST-0001"
    rn9.run_config = {"tests": {"memory": {"enabled": True}}, "project_root": ""}
    cfg9 = {"tests": {"memory": {"enabled": True}}, "project_root": "", "order": None}
    await rn9._run_tests_body([("memory", T2)], cfg9, False)
    check(rn9.summary is not None,
          "正常收尾之后 runner 上记住了 summary", rn9.summary)
    check((rn9.summary or {}).get("passed") == 1,
          "记住的是**这一轮真算出来的** summary", rn9.summary)
    s9 = _snapshot(rn9)
    check(s9.get("summary") == rn9.summary,
          "快照里带的就是这一轮那个 summary", s9.get("summary"))

    # ⚠️ **把条数一起打出来** —— 文档里写着「本文件 N 项」⇒ 数字要能
    #   **自动核对**(别的测试文件都是这个格式)⇒ 少一个数字, 文档就慢慢对不上。
    print("\n" + ("全部通过 (%d 项)" % PASSES if not FAILS
                  else f"有失败项 ({len(FAILS)}) / 共 {PASSES + len(FAILS)} 项"))
    if FAILS:
        for f in FAILS:
            print("   · " + f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

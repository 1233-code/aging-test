"""回归测试: §7.7「断电维修 ⇒ 必须全测」(`server/retest_gate.py`)。

用户原话(2026-11-23):
    「现在我想把历史记录里面的重测去掉, 就是如果出现断电维修的情况,
      要让用户必须全测, 只有在当轮测试失败或者跳过的测试项目可在测试结束后
      重测, 排除环境因素, 因为重测只测试失败项和未测项目嘛」

**为什么这条必须硬**:
    补测**只跑失败项 + 没测到的项** ⇒ 原来「过了」的那几项**不会再跑一遍**。
    板子一旦**断电 / 被拆开修过**(拔插过、换过件、重新上电), 之前那几项
    「过了」的结论**已经不能代表现在这台板子** ⇒ 只补测失败项, 最后那份
    报告会写成「全部通过」⇒ **放行一块状态未知的板子**。
    ⇒ 板子重启过 ⇒ 这一轮作废 ⇒ **重跑整轮**。

**判据 = 开机 ID**(`/proc/sys/kernel/random/boot_id`, 每次开机换一次,
跟墙钟无关 —— 这台板子的时钟会倒退几十天, 比时间戳不可靠):
    每轮开跑时把自己的开机 ID 记进这一轮的 config ⇒ 以后比两个字符串。

这个测试盯住三处:
    ① **纯函数** `retest_gate.evaluate()`: 同一/不同/没有/读不到 四种情形;
    ② **后端那道硬闸** `runner.start_mini()`: 板子重启过 ⇒ **不开跑**
       (连重测轮都不许建 ⇒ 不许「先跑起来再说」);
    ③ **接口** `/api/test/retest-gate`: 界面问的就是它 ⇒ 跟 ①② 同一口径。

⚠️ **不碰产线资源**: 真库建在临时目录(`DB.DB_PATH` 指过去), 假测试项,
   假 report —— reports/history.db 与 reports/pdf/ 一个都不碰。

跑法: .venv/bin/python -m tests.test_retest_gate
"""
import asyncio
import os
import pathlib
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp

# ⚠️ **数据根也得挪走**(2026-11-23 自查补) —— 只把 `DB.DB_PATH` 指到临时
#   目录**不够**: runner 开跑时还会写「板子死在哪一项上」的现场记录
#   (`server/item_marker.py` ⇒ `Config.data_root()/logs/item_marker_runN.txt`)
#   ⇒ **轮次号跟产线是同一套自增序列** ⇒ 在 U 盘上跑一次回归, 就会把盘上
#   3 号轮 / 4 号轮的**现场证据覆盖掉**(那正是「板子死在哪一项上」那条通道,
#   §9.3 唯一的证据来源)。⇒ 这里把 `AGING_DATA_DIR` 指到临时目录 ⇒
#   **所有**走数据根的写入(现场记录 / 时钟锚点 / 日志)全落在临时目录里。
os.environ["AGING_DATA_DIR"] = mkdtemp(prefix="aging_retest_gate_")

from server import db as DB
from server import retest_gate
from server import runner as R
from server.boot_evidence import current_boot_id
from server.db import Database
from server.tests.base import TestCase, TestResult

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


# ──────────────────────── 假测试项 (不碰真硬件) ────────────────────────


def make_test(name):
    class T(TestCase):
        def __init__(self):
            self.name = name
            self.display_name = "假测试项-" + name

        async def run(self, ctx):
            return TestResult(status="passed", error=None)

    T.name = name
    T.display_name = "假测试项-" + name
    return T


for _n in ("fx_gate", "fx_gate2", "fx_gate3"):
    R.TEST_REGISTRY[_n] = make_test(_n)


class FakeReport:
    """假 report: 只把「导了什么」记下来, 不生成任何文件。"""

    CALLS = []

    class ReportError(RuntimeError):
        pass

    @classmethod
    async def export_pdf(cls, run, results, retest_runs=None):
        cls.CALLS.append({"run_id": run.get("id")})
        return "/tmp/fake-report-%s.pdf" % run.get("id")

    @staticmethod
    def find_chromium():
        return "/fake/chromium"

    @staticmethod
    def output_dir():
        return None


# ──────────────────────── 建轮次的工具 ────────────────────────


async def make_parent(boot_id=None, status="failed", sn="TESTSN0001"):
    """建一条父轮。

    `boot_id` —— 这一轮开跑时的开机 ID(存进 config)。None = 不写
    (老记录: 本功能上线之前跑的轮次, 库里没有这个键)。
    """
    config = {"tests": {"fx_gate": {"enabled": True}}}
    if boot_id is not None:
        config[retest_gate.BOOT_ID_KEY] = boot_id
    rid = await Database.create_run(
        config, {"sn": sn, "operator": "产线甲", "batch": "B1"})
    await Database.upsert_result(
        rid, "fx_gate", status="failed", duration_sec=1.0, metrics={},
        log="日志", error="失败原因",
    )
    await Database.finish_run(rid, status, {
        "total": 1, "passed": 0, "failed": 1, "error": 0,
        "skipped": 0, "not_run": 0, "planned": 1,
    })
    return rid


async def make_parent_multi(boot_id=None, names=("fx_gate",), sn="TESTSN0001",
                            results=None):
    """建一条**多项**的父轮。

    `results` —— `{"项名": "状态"}`; 没给的项就**只进计划、不进结果**
    (⇒ 模拟「压根没测到」)。
    `boot_id` —— None = 不写(老记录)。
    """
    config = {"tests": {n: {"enabled": True} for n in names}}
    if boot_id is not None:
        config[retest_gate.BOOT_ID_KEY] = boot_id
    rid = await Database.create_run(config, {"sn": sn, "operator": "产线甲",
                                             "batch": "B1"})
    for name, st in (results or {}).items():
        await Database.upsert_result(
            rid, name, status=st, duration_sec=1.0, metrics={},
            log="日志", error="原因" if st != "passed" else None,
        )
    await Database.finish_run(rid, "failed", {
        "total": len(names), "passed": 0, "failed": 1, "error": 0,
        "skipped": 0, "not_run": 0, "planned": len(names),
    })
    return rid


async def count_mini_runs(parent_id):
    """父轮底下有几轮重测。"""
    runs = await Database.get_retest_runs(parent_id)
    return len(runs)


def make_request(host="127.0.0.1", path="/api/test/retest-gate", method="GET"):
    """造一个 Request —— 只用到 client.host。"""
    from starlette.requests import Request
    scope = {
        "type": "http", "http_version": "1.1", "method": method,
        "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "scheme": "http",
        "server": ("127.0.0.1", 8000),
        "client": (host, 51234) if host else None,
        "headers": [],
    }
    return Request(scope)


# ──────────────────────── ① 纯函数 ────────────────────────


def case_evaluate_pure():
    section("【1】闸门口径: 只有「板子重启过」才拦")

    same = retest_gate.evaluate(
        {"config": {"boot_id": "BOOT-A"}}, now_boot_id="BOOT-A")
    check(same["allowed"] is True,
          "同一个开机 ID ⇒ 可以只补测失败项", same)
    check(same["reason"] == "",
          "放行的时候不留话(免得界面摆一句多余的解释)", same)

    diff = retest_gate.evaluate(
        {"config": {"boot_id": "BOOT-A"}}, now_boot_id="BOOT-B")
    check(diff["allowed"] is False,
          "开机 ID 变了(板子重启过)⇒ **必须全测**", diff)
    check(diff["reason_code"] == retest_gate.REASON_BOARD_REBOOTED,
          "原因码说得清楚是「板子重启过」", diff)
    check("重跑整轮" in diff["reason"],
          "话里说了下一步怎么办(重跑整轮)", diff["reason"])
    check("失败" not in diff["reason"],
          "⚠️ 话里不许出现「失败」(这一轮不是不合格, 是结论作废)", diff["reason"])

    old = retest_gate.evaluate({"config": {"tests": {}}},
                               now_boot_id="BOOT-B")
    # ⚠️ **老记录 ⇒ 拦**(fail-closed), 不是放行(2026-11-23 第二轮复核):
    #   补测**只跑失败项** ⇒ 拿「上一轮过了的那几项」去凑「全部通过」
    #   ⇒ 那几项的结论到底属不属于现在这台板子, **说不准** ⇒
    #   没有「环境没变」的证据, 就不许只补测几项。
    check(old["allowed"] is False,
          "老记录(没有开机 ID)⇒ 没有「环境没变」的证据 ⇒ 拦(必须全测)", old)
    check(old["reason_code"] == retest_gate.REASON_UNKNOWN_BOOT_ID,
          "老记录的原因码说得清楚是「判不出重启过」", old)
    check("重跑整轮" in old["reason"],
          "老记录的话里也说了下一步(重跑整轮)", old["reason"])

    unknown = retest_gate.evaluate(
        {"config": {"boot_id": "BOOT-A"}}, now_boot_id="")
    check(unknown["allowed"] is True,
          "现在的开机 ID 读不到 ⇒ 判不出来 ⇒ 放行(不把按钮弄没了)", unknown)
    check(unknown["reason_code"] == retest_gate.REASON_BOOT_ID_UNREADABLE,
          "⚠️ 「现在的开机 ID 读不到」跟「查过了没问题」是**两个码**", unknown)

    ok = retest_gate.evaluate(
        {"config": {"boot_id": "BOOT-A"}}, now_boot_id="BOOT-A")
    check(ok["reason_code"] == retest_gate.REASON_ALLOWED,
          "真的允许补测时, 原因码是 ok(别跟「判不出来」混成一个)", ok)

    norun = retest_gate.evaluate(None)
    check(norun["allowed"] is False,
          "根本没有这一轮 ⇒ 不许重测", norun)

    check(retest_gate.run_boot_id({"config": {"boot_id": "BOOT-A"}}) == "BOOT-A",
          "开机 ID 从这一轮的 config 里取")
    check(retest_gate.run_boot_id({}) == ""
          and retest_gate.run_boot_id({"config": None}) == ""
          and retest_gate.run_boot_id(None) == "",
          "取不到就是空串(别把 None 当成「某个 ID」)")


# ──────────────────────── ② 后端那道硬闸 ────────────────────────


async def case_backend_gate():
    section("【2】后端硬闸: 板子重启过 ⇒ **不开跑**(连重测轮都不许建)")

    # 断电维修过: 这一轮是上一次开机时跑的
    old_parent = await make_parent(boot_id="BOOT-OLD")
    rn = R.TestRunner()
    res = await rn.start_mini(old_parent, ["fx_gate"])
    check(res.get("ok") is False,
          "开跑被拒了", res)
    check(res.get("need_full_test") is True,
          "回执里带 need_full_test(界面据此把按钮藏起来)", res)
    check("重跑整轮" in (res.get("error") or ""),
          "回执里的话说了下一步(重跑整轮)", res)
    check(await count_mini_runs(old_parent) == 0,
          "**库里没有多出重测轮**(不许「先跑起来再说」)")
    check(rn.status != "running",
          "runner 没有被留在 running(不然后面什么都开不了)", rn.status)

    # 同一块板子、没重启过 ⇒ 照旧能补测
    cur = current_boot_id()
    ok_parent = await make_parent(boot_id=cur)
    rn2 = R.TestRunner()
    res2 = await rn2.start_mini(ok_parent, ["fx_gate"])
    check(res2.get("ok") is True,
          "同一个开机 ID ⇒ 照旧能补测(功能没被这次改动打死)", res2)
    if res2.get("ok"):
        await rn2._task
        mini_id = res2.get("run_id")
        mini = await Database.get_run(mini_id)
        check(mini.get("config", {}).get(retest_gate.BOOT_ID_KEY) == cur,
              "重测轮自己**也**记了开机 ID(它也是一轮)", mini.get("config"))
        check(await count_mini_runs(ok_parent) == 1,
              "确实建了一轮重测")

    # ⚠️ **整轮**也要记 —— 判据是「这一轮开跑时的开机 ID」, 整轮才是
    #   工人看总结页的那一轮(重测轮是过程)。
    rn3 = R.TestRunner()
    res3 = await rn3.start({"tests": {"fx_gate": {"enabled": True}}})
    check(res3.get("ok") is True, "整轮开跑了", res3)
    if res3.get("ok"):
        await rn3._task
        full = await Database.get_run(res3.get("run_id"))
        check(full.get("config", {}).get(retest_gate.BOOT_ID_KEY) == cur,
              "整轮也记了开机 ID", full.get("config"))
        gate3 = retest_gate.evaluate(full)
        check(gate3.get("allowed") is True,
              "刚跑完的这一轮 ⇒ 闸门放行(按钮该出现)", gate3)


# ──────────────────────── ③ 接口 ────────────────────────


async def case_endpoint():
    section("【3】接口 /api/test/retest-gate: 界面问的就是它")
    from server import main as main_mod

    # 老记录 / 同一开机 ID ⇒ 放行
    same_parent = await make_parent(boot_id=current_boot_id())
    data = await main_mod.test_retest_gate(run_id=same_parent, request=make_request())
    check(data.get("allowed") is True,
          "同一开机 ID ⇒ allowed=true", data)

    # 板子重启过 ⇒ 拦住
    old_parent = await make_parent(boot_id="BOOT-OLD")
    data2 = await main_mod.test_retest_gate(run_id=old_parent, request=make_request())
    check(data2.get("allowed") is False,
          "板子重启过 ⇒ allowed=false", data2)
    check(data2.get("reason_code") == retest_gate.REASON_BOARD_REBOOTED,
          "原因码跟纯函数一致(同一口径)", data2)

    # mini-run 往上找根轮 —— 判的是**最初那一轮**(归档对象)
    mini_parent = await make_parent(boot_id="BOOT-OLD")
    mini_id = await Database.create_mini_run(
        mini_parent, {"tests": {"fx_gate": {"enabled": True}}},
        {"sn": "TESTSN0001", "operator": "产线甲", "batch": "B1"})
    data3 = await main_mod.test_retest_gate(run_id=mini_id, request=make_request())
    check(data3.get("allowed") is False,
          "问重测轮 ⇒ 判的是**根轮**(根轮在旧开机上 ⇒ 拦住)", data3)
    # ⚠️ **要连原因码一起断** —— 只断「拦住了」不够: 判成「不是当轮」也是
    #   「拦住」⇒ 那条「往上找根轮」的规则坏了, 这条断言照样成立(2026-11-23
    #   复核撞到过: 变异脚本里那条「不往上找根轮」因此**变绿**了)。
    check(data3.get("reason_code") == retest_gate.REASON_BOARD_REBOOTED,
          "理由码是「板子重启过」(⇒ 判的确实是**根轮**)", data3)


# ──────────────────────── ④ 路由契约 + 回归不碰产线资源 ────────────────────────


async def case_route_contract():
    section("【4】路由契约 + 回归不碰产线资源")

    from server import main as main_mod

    # 4a: **前后端的名字对得上** —— 前端 fetch 的是 `/api/test/retest-gate`,
    #   这个路由必须真的注册在 FastAPI 上。
    #   ⚠️ 之前只**直接调函数**(`main_mod.test_retest_gate(...)`)⇒ 路由要是
    #   改名了/删了, 后端测试照样绿, 可前端会 404 ⇒ 闸门问不到 ⇒ 按钮照样
    #   摆着(硬闸还在, 不至放行坏板子, 但「按钮自己藏起来」这条静默失效)。
    paths = []
    for r in main_mod.app.routes:
        p = getattr(r, "path", "")
        methods = getattr(r, "methods", set()) or set()
        paths.append((p, methods))
    hit = [(p, m) for p, m in paths if p == "/api/test/retest-gate"]
    check(bool(hit),
          "FastAPI 里注册了 /api/test/retest-gate(前端 fetch 的就是它)",
          [p for p, _ in paths if "retest" in p])
    check(any("GET" in m for _, m in hit),
          "这个路由支持 GET", hit)

    # 4b: **回归不许写产线数据根** —— 「板子死在哪一项上」的现场记录
    #   (`logs/item_marker_runN.txt`)的轮次号跟产线是同一套自增序列 ⇒
    #   落在产线日志目录里 = 覆盖掉真轮次的现场证据。
    from server.config import Config
    from server import item_marker
    repo = pathlib.Path(__file__).resolve().parent.parent
    marker = item_marker.marker_path(3)
    check(repo not in marker.parents,
          "现场记录**不**落在仓库/产线的 logs/ 里", str(marker))
    check(str(marker).startswith(str(Config.data_root())),
          "现场记录落在数据根底下(测试把数据根指到临时目录了)", str(marker))


# ──────────────────────── ⑤ 补测只对「当轮」开放 ────────────────────────


async def case_current_round_only():
    section("【5】补测只对**当轮**开放(更早的轮次一律不许补测)")

    # 用户原话:「现在我想把历史记录里面的重测去掉」⇒ 界面那个入口撤了,
    # **后端也不许对旧轮次开补测** —— 补测只跑失败项 + 没测到的项 ⇒ 拿旧
    # 轮次里「过了」的那几项去凑「全部通过」⇒ 对不上现在这台板子。
    older = await make_parent(boot_id=current_boot_id())
    newer = await make_parent(boot_id=current_boot_id())

    rn = R.TestRunner()
    res = await rn.start_mini(older, ["fx_gate"])
    check(res.get("ok") is False,
          "对**更早**的那一轮补测 ⇒ 被拒(补测只对当轮开放)", res)
    check(res.get("reason_code") == retest_gate.REASON_NOT_CURRENT_RUN,
          "理由码说得清楚是「不是当轮」", res)
    check("重跑整轮" in (res.get("error") or ""),
          "话里说了下一步(重跑整轮)", res)
    check(await count_mini_runs(older) == 0,
          "**库里没有多出重测轮**(不许「先跑起来再说」)")
    check(rn.status != "running",
          "runner 没有被留在 running", rn.status)

    # 当轮本身 ⇒ 照旧能补测(功能没被这条规则打死)
    rn2 = R.TestRunner()
    res2 = await rn2.start_mini(newer, ["fx_gate"])
    check(res2.get("ok") is True,
          "当轮照旧能补测", res2)
    if res2.get("ok"):
        await rn2._task

    # 接口是同一口径(界面问的就是它)
    from server import main as main_mod
    data = await main_mod.test_retest_gate(run_id=older, request=make_request())
    check(data.get("allowed") is False,
          "接口也说不行(跟后端那道硬闸同一口径)", data)
    check(data.get("reason_code") == retest_gate.REASON_NOT_CURRENT_RUN,
          "接口给的原因码也一样", data)
    check("失败" not in (data.get("reason") or ""),
          "话里不许出现「失败」", data.get("reason"))


# ──────────────────────── ⑥ 整轮也归这道闸管 ────────────────────────


async def case_new_round_must_be_full():
    section("【6】**整轮**也归这道闸管: 板子重启过 ⇒ 下一轮必须全测")

    # 病根(2026-11-23 第二轮复核): 补测那条路有硬闸 ⇒ 拦得住。但
    # **另开一轮**这条路原来没有闸 ⇒ 工人修完板子后在配置页只勾 1 项
    # ⇒ 这一轮跑完判「通过」⇒ 修过的板子拿着「通过」被放行。
    #
    # ⇒ 「必须全测」这三个字得**落到行为上**。
    #
    # ⚠️ **「上一轮」是从库里读的**(库里最近那一轮)⇒ 每换一个情形,
    #   **得先造那一轮** —— 否则拿到的还是上一次的 ⇒ 断的不是想断的那条。

    async def check_with_prev(prev_kwargs, tests, now_boot_id, current_sn,
                              available_names):
        """造一条「上一轮」, 然后立刻问一次闸门(库里最近的那轮就是它)。"""
        await make_parent_multi(**prev_kwargs)
        return await retest_gate.check_new_round_is_full(
            tests, now_boot_id=now_boot_id, current_sn=current_sn,
            available_names=available_names)

    # ⑥a: 板子重启过(开机 ID 变了)⇒ 只勾 1 项 ⇒ 拦
    gate = await check_with_prev(
        dict(boot_id="BOOT-OLD", names=("fx_gate", "fx_gate2"),
             results={"fx_gate": "failed", "fx_gate2": "passed"}),
        {"fx_gate": {"enabled": True}},
        "BOOT-NEW", "TESTSN0001", {"fx_gate", "fx_gate2", "fx_gate3"})
    check(gate.get("allowed") is False,
          "⑥a 板子重启过 + 只勾了 1 项 ⇒ 拦住(必须全测)", gate)
    check(gate.get("reason_code") == retest_gate.REASON_BOARD_REBOOTED,
          "⑥a 原因码跟补测那道闸一样(同一口径)", gate)
    check(gate.get("missing") == ["fx_gate2"],
          "⑥a 少勾了哪几项, 说得出来", gate.get("missing"))
    check("失败" not in (gate.get("reason") or ""),
          "⑥a 话里不许出现「失败」", gate.get("reason"))

    # ⑥b: 全勾上了 ⇒ 放行
    gate2 = await check_with_prev(
        dict(boot_id="BOOT-OLD", names=("fx_gate", "fx_gate2"),
             results={"fx_gate": "failed", "fx_gate2": "passed"}),
        {"fx_gate": {"enabled": True}, "fx_gate2": {"enabled": True}},
        "BOOT-NEW", "TESTSN0001", {"fx_gate", "fx_gate2", "fx_gate3"})
    check(gate2.get("allowed") is True,
          "⑥b 上一轮要跑的项都勾上了 ⇒ 放行", gate2)

    # ⑥c: 板子**没重启过** ⇒ 平时想测几项测几项(别把正常用法堵死)
    gate3 = await check_with_prev(
        dict(boot_id="BOOT-OLD", names=("fx_gate", "fx_gate2"),
             results={"fx_gate": "failed", "fx_gate2": "passed"}),
        {"fx_gate": {"enabled": True}},
        "BOOT-OLD", "TESTSN0001", {"fx_gate", "fx_gate2", "fx_gate3"})
    check(gate3.get("allowed") is True,
          "⑥c 板子没重启过 ⇒ 不拦(平时想测几项测几项)", gate3)

    # ⑥d: 上一轮是**老记录**(没有开机 ID)⇒ 判不出重启过 ⇒ **拦**
    #     ⚠️ **2026-11-24 复核(第七轮): 口径改了**(用户点名授权)——
    #     原先这里是「不拦」, 理由是「免得升级之后第一轮就开不了」。
    #     **那个理由不成立**: 拦下来不是「开不了」, 只是「这一轮必须把上一轮
    #     要跑的那几项全勾上」—— 而那本来就是工人平时跑的那几项。
    #     ⇒ 而放行的代价: **升级之后、还没跑过新一轮的那段时间里, 库里最后
    #     一轮就是一条老记录** ⇒ 这道闸形同虚设 ⇒ 工人修完板子(断过电)只
    #     勾 1 项就开跑 ⇒ 这一轮判「通过」⇒ **修过的板子被放行**。
    #     ⇒ 现在跟补测那道闸**同一个口径**(拦)。
    gate4 = await check_with_prev(
        dict(boot_id=None, names=("fx_gate",), results={"fx_gate": "failed"}),
        {}, "BOOT-NEW", "TESTSN0001", {"fx_gate", "fx_gate2"})
    check(gate4.get("allowed") is False,
          "⑥d 上一轮是老记录 ⇒ 判不出重启过 ⇒ **拦**(跟补测那道闸同口径)",
          gate4)
    check(gate4.get("reason_code") == retest_gate.REASON_PREV_BOOT_ID_UNKNOWN,
          "⑥d 原因码是「上一轮没有开机 ID」(跟「板子重启过」分开)", gate4)
    check(gate4.get("missing") == ["fx_gate"],
          "⑥d 少勾了哪几项, 说得出来(界面能替你勾上)", gate4.get("missing"))
    check("失败" not in (gate4.get("reason") or ""),
          "⑥d 话里不许出现「失败」", gate4.get("reason"))
    check("断电" in (gate4.get("reason") or "") or "重启" in (gate4.get("reason") or ""),
          "⑥d 话里讲得清「为什么」", gate4.get("reason"))

    # ⑥d-2: 老记录 + **上一轮要跑的项全勾上了** ⇒ 放行
    #     (否则「必须全测」就变成了「永远开不了跑」⇒ 产线停摆)
    gate4b = await check_with_prev(
        dict(boot_id=None, names=("fx_gate",), results={"fx_gate": "failed"}),
        {"fx_gate": {"enabled": True}}, "BOOT-NEW", "TESTSN0001",
        {"fx_gate", "fx_gate2"})
    check(gate4b.get("allowed") is True,
          "⑥d-2 老记录, 但上一轮要跑的项都勾上了 ⇒ 放行(别把产线卡死)",
          gate4b)

    # ⑥d-3: 老记录 + 上一轮要跑的项**已经不在注册表里** ⇒ 不拦
    #     (那一项永远补不上来 ⇒ 每一轮都被拦 ⇒ 产线停摆)
    gate4c = await check_with_prev(
        dict(boot_id=None, names=("fx_gate",), results={"fx_gate": "failed"}),
        {}, "BOOT-NEW", "TESTSN0001", {"fx_gate2"})
    check(gate4c.get("allowed") is True,
          "⑥d-3 老记录, 但上一轮那项已经不在册了 ⇒ 不拿它卡着(产线能跑)",
          gate4c)

    # ⑥e: 上一轮跟**这台板子**不是同一台(SN 对不上)⇒ 不拦
    #     (一根盘在开发阶段流转过 ⇒ 盘上混着好几块板子的记录)
    gate5 = await check_with_prev(
        dict(boot_id="BOOT-OLD", names=("fx_gate", "fx_gate2"),
             results={"fx_gate": "failed"}),
        {}, "BOOT-NEW", "OTHERBOARD999", {"fx_gate", "fx_gate2"})
    check(gate5.get("allowed") is True,
          "⑥e 上一轮是别的板子跑的 ⇒ 不拦", gate5)

    # ⑥f: ⚠️ **SN 读不到 ⇒ 不许当成「不一样」** ——
    #     读不到 = 判不出是不是同一台 ⇒ 照常拦(fail-closed)。
    #     宁可多跑一轮, 也别放过一块修过的板子。
    gate6 = await check_with_prev(
        dict(boot_id="BOOT-OLD", names=("fx_gate", "fx_gate2"),
             results={"fx_gate": "failed"}),
        {}, "BOOT-NEW", "unknown", {"fx_gate", "fx_gate2"})
    check(gate6.get("allowed") is False,
          "⑥f SN 读不到 ⇒ 照常拦(判不出同一台就当同一台)", gate6)

    # ⑥g: ⚠️ **上一轮计划里有、现在已经被删掉的项 ⇒ 不能算进去** ——
    #     否则那一项永远补不上来 ⇒ 每一轮都被拦住 ⇒ **产线直接停摆**。
    gate7 = await check_with_prev(
        dict(boot_id="BOOT-OLD", names=("fx_gate", "fx_gate2"),
             results={"fx_gate": "failed"}),
        {"fx_gate": {"enabled": True}},
        "BOOT-NEW", "TESTSN0001", {"fx_gate"})   # fx_gate2 已从注册表删了
    check(gate7.get("allowed") is True,
          "⑥g 上一轮有个项已经不在册了 ⇒ 不拿它卡着(产线不能停摆)", gate7)

    # ⑥i: **库里一条记录都没有** ⇒ 第一次跑 ⇒ 不拦。
    #     (用假 db_cls 造这个情形 —— 真库已经被上面的用例填满了。)
    class _EmptyDB:
        @staticmethod
        async def latest_root_run_id():
            return None

        @staticmethod
        async def get_run(rid):
            return None

    gate8 = await retest_gate.check_new_round_is_full(
        {"fx_gate": {"enabled": True}}, db_cls=_EmptyDB,
        now_boot_id="BOOT-NEW", current_sn="TESTSN0001",
        available_names={"fx_gate"})
    check(gate8.get("allowed") is True,
          "⑥i 库里一条记录都没有(第一次跑)⇒ 不拦", gate8)

    # ⑥j: 上一轮**一台板子都没有过**(SN 两个都读不到)⇒ 照常拦。
    #     ⚠️ 这跟 ⑥f 是一回事但从另一头进(⑥f 是「当前读不到」,
    #     这里是「上一轮也没记下」)⇒ 两条都断, 免得只改了一头。
    gate9 = await check_with_prev(
        dict(boot_id="BOOT-OLD", names=("fx_gate", "fx_gate2"),
             results={"fx_gate": "failed"}, sn="unknown"),
        {"fx_gate": {"enabled": True}},
        "BOOT-NEW", "unknown", {"fx_gate", "fx_gate2"})
    check(gate9.get("allowed") is False,
          "⑥j 两边的 SN 都读不到 ⇒ 照常拦(判不出同一台就当同一台)", gate9)

    # ⑥h: 后端那个接口真的拒了吗(不是只有纯函数拒)
    from server import main as main_mod
    from server import identity
    # ⚠️ **上一轮得记着「这台机器」的 SN** —— 闸门会拿上一轮的 SN 跟**当前
    #   这台**比 ⇒ 对不上就当成「别的板子跑的」⇒ 不拦(见 ⑥e)。
    await make_parent_multi(
        boot_id="BOOT-OLD", names=("fx_gate", "fx_gate2"),
        results={"fx_gate": "failed", "fx_gate2": "passed"},
        sn=identity.get_sn())
    saved = main_mod.runner.start
    called = []

    async def fake_start(cfg):
        called.append(cfg)
        return {"ok": True, "run_id": 999}

    main_mod.runner.start = fake_start
    try:
        res = await main_mod.test_start(
            main_mod.StartRequest(tests={"fx_gate": {"enabled": True}},
                                   order=None, tester_name=""),
            make_request(path="/api/test/start", method="POST"))
    finally:
        main_mod.runner.start = saved
    check(res.get("ok") is False,
          "⑥h POST /api/test/start 拒了(板子重启过 + 没勾全)", res)
    check(res.get("need_full_test") is True,
          "⑥h 回执里带 need_full_test(界面据此把缺的项勾上)", res)
    check(res.get("missing") == ["fx_gate2"],
          "⑥h 回执里说得出少勾了哪几项", res.get("missing"))
    check(len(called) == 0,
          "⑥h **runner 压根没被调**(不许「先跑起来再说」)", len(called))
    check("失败" not in (res.get("error") or ""),
          "⑥h 话里不许出现「失败」", res.get("error"))


# ──────────────────────── ⑦ 补测只补失败/未测项 ────────────────────────


async def case_mini_only_failed_items():
    section("【7】补测**只**补失败/出错/跳过/没跑到的那几项(后端自己核)")

    # 用户原话:「重测只测试失败项和未测项目嘛」
    # ⇒ 前端那份 `retestableItemNames` 只是给工人看的, **后端才是闸门** ——
    #   拿 curl 直接 POST 一个 `passed` 的项名就能绕过去 ⇒
    #   那一项会被重跑一遍, 还会把父轮的 summary / results 改掉。
    parent = await make_parent_multi(
        boot_id=current_boot_id(), names=("fx_gate", "fx_gate2", "fx_gate3"),
        results={"fx_gate": "failed", "fx_gate2": "passed"})
    # fx_gate3 在计划里、**没有结果行** ⇒ 压根没测到 ⇒ 可以补测

    run = await Database.get_run(parent)
    names = retest_gate.parent_retestable_names(run)
    check(names == {"fx_gate", "fx_gate3"},
          "⑦a 父轮里可补测的 = 失败的那项 + 压根没测到的那项", sorted(names))
    check("fx_gate2" not in names,
          "⑦a **已经 passed 的项不许补测**(过了就别白跑)", sorted(names))

    # ⑦b: 只 POST 一个 passed 的项 ⇒ 被拒
    rn = R.TestRunner()
    res = await rn.start_mini(parent, ["fx_gate2"])
    check(res.get("ok") is False,
          "⑦b 只补测一个「已经过了」的项 ⇒ 被拒", res)
    check(res.get("reason_code") == "nothing_retestable",
          "⑦b 理由码说得清楚是「没有可以补测的项」", res)
    check("fx_gate2" in (res.get("not_retestable") or []),
          "⑦b 回执里说得出哪几项不许补测", res.get("not_retestable"))
    check(await count_mini_runs(parent) == 0,
          "⑦b **库里没有多出重测轮**")

    # ⑦c: 混着来 ⇒ **只跑该跑的那几项**, 并把不许补测的说出来
    rn2 = R.TestRunner()
    res2 = await rn2.start_mini(parent, ["fx_gate", "fx_gate2", "fx_gate3"])
    check(res2.get("ok") is True,
          "⑦c 混着点名 ⇒ 照旧能开跑(该跑的照跑)", res2)
    if res2.get("ok"):
        await rn2._task
        check(sorted(res2.get("tests") or []) == ["fx_gate", "fx_gate3"],
              "⑦c **只跑失败项 + 没测到的项**", res2.get("tests"))
        check(res2.get("not_retestable") == ["fx_gate2"],
              "⑦c 「已经过了」的那项被单独报出来", res2.get("not_retestable"))


# ──────────────────────── ⑧ GET 那个接口也要走来源判据 ────────────────


async def case_get_route_source_guard():
    section("【8】GET /api/test/retest-gate 也走**来源**判据")

    from server import main as main_mod
    from server.config import Config
    from fastapi import HTTPException

    # 8a: 静态 —— 函数体里必须写着 `_require_source`
    import ast
    src_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "server", "main.py")
    with open(src_path, encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    body = ""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call) or not dec.args:
                continue
            try:
                path = dec.args[0].value
            except AttributeError:
                continue
            if path == "/api/test/retest-gate":
                body = ast.get_source_segment(src, node) or ""
    check("_require_source" in body,
          "8a 这个 GET 的函数体里写着 `_require_source`", body[:120])

    # 8b: 行为 —— 配置成「只许本机」时, 远程调用 ⇒ 403
    orig_get = Config.get.__func__ if hasattr(Config.get, "__func__") else Config.get

    def fake_get(cls, key, default=None):
        if key == "service":
            return {"allow_remote_test_control": False}
        return orig_get(cls, key, default)

    Config.get = classmethod(fake_get)
    try:
        rid = await make_parent(boot_id=current_boot_id())
        code = None
        try:
            await main_mod.test_retest_gate(run_id=rid,
                                            request=make_request(host="10.0.0.9"))
        except HTTPException as e:
            code = e.status_code
        check(code == 403,
              "8b 远程调用 ⇒ 403(跟 POST 那几道同一道闸)", code)
        # 本机 ⇒ 放行
        ok = await main_mod.test_retest_gate(run_id=rid,
                                             request=make_request(host="127.0.0.1"))
        check(ok.get("allowed") is True,
              "8b 本机调用 ⇒ 放行", ok)
    finally:
        Config.get = classmethod(orig_get)


async def make_parent_raw(test_configs, boot_id=None, results=None,
                          sn="TESTSN0001"):
    """造一条父轮, config 里的 tests **原样**给(可以没有 `enabled` 键)。

    ⚠️ 为什么要有这个(2026-11-24 复核, 第七轮): 「这一轮要跑什么」这个
    口径, `server/db.py` 认的是「**enabled 或 实际跑过**」, 而闸门原来
    只认 `enabled` ⇒ 两边定义不一样 ⇒ 断电之后「必须全测」会漏掉
    「老版本写法下跑过、但配置里没有 enabled 键」的那一项。
    ⇒ 用这个助手造出那种轮次, 才能把那条洞盯住。
    """
    config = {"tests": dict(test_configs)}
    if boot_id is not None:
        config[retest_gate.BOOT_ID_KEY] = boot_id
    rid = await Database.create_run(config, {"sn": sn, "operator": "产线甲",
                                             "batch": "B1"})
    for name, st in (results or {}).items():
        await Database.upsert_result(
            rid, name, status=st, duration_sec=1.0, metrics={},
            log="日志", error="原因" if st != "passed" else None,
        )
    await Database.finish_run(rid, "failed", {
        "total": len(results or {}), "passed": 0, "failed": 1, "error": 0,
        "skipped": 0, "not_run": 0, "planned": len(test_configs),
    })
    return rid


class _BoomDB:
    """读库就会炸的假库(模拟那个溢出页断链 ⇒ 有的查询炸、有的不炸)。"""

    @staticmethod
    async def latest_root_run_id():
        raise RuntimeError("database malformed: 溢出页断链")

    @staticmethod
    async def get_run(rid):
        raise RuntimeError("database malformed: 溢出页断链")


# ──────────────────────── ⑨ 「判不出来」的三种情形 ────────────────────


async def case_cannot_tell():
    section("【9】**判不出来**的三种情形(闸门不许静默, 也不许一律放行)")

    # ⚠️ **2026-11-24 复核(第七轮)查出来的**: 原先这三处**全是「放行」,
    #   而且一声不吭** —— 码跟「查过了没问题」一样, 日志里一个字都没有 ⇒
    #   现场分不清「查过了没问题」和「压根没查成」。
    # ⇒ 现在: ① 码分开; ② 该拦的拦; ③ 不该拦的**别把产线卡死**。

    # ⑨a: **补测**那道闸: 查不到「当轮」⇒ **拦**(fail-closed)
    #     理由: 补测的结果是**合并进那一轮**的 ⇒ 认错了轮次 = 改了一条
    #     **归档记录**的结论 ⇒ 用户明确要求撤掉的那条路又开了。
    gate = await retest_gate.is_current_round(123, db_cls=_BoomDB)
    check(gate.get("allowed") is False,
          "⑨a 历史库读不出来 ⇒ **不许补测**(认错了轮次 = 改归档记录的结论)",
          gate)
    check(gate.get("reason_code") == retest_gate.REASON_CURRENT_ROUND_UNKNOWN,
          "⑨a 原因码是「查不到当轮」(跟「不是当轮」分开)", gate)
    check("失败" not in (gate.get("reason") or ""),
          "⑨a 话里不许出现「失败」", gate.get("reason"))
    check("全测" in (gate.get("reason") or ""),
          "⑨a 话里说得出下一步(重跑整轮)", gate.get("reason"))

    # ⑨b: 「不是当轮」还是那个码(不许跟「压根没查成」混成一个)
    gate_b = await retest_gate.is_current_round(123, db_cls=_EmptyLatest(999))
    check(gate_b.get("allowed") is False,
          "⑨b 不是当轮 ⇒ 拦", gate_b)
    check(gate_b.get("reason_code") == retest_gate.REASON_NOT_CURRENT_RUN,
          "⑨b 原因码是「不是当轮」(跟「查不到当轮」分开)", gate_b)

    # ⑨c: 库里**一条记录都没有** ⇒ 没有「更早的轮次」⇒ 不拦
    gate_c = await retest_gate.is_current_round(123, db_cls=_EmptyLatest(None))
    check(gate_c.get("allowed") is True,
          "⑨c 库里一条记录都没有 ⇒ 不拦(第一次跑)", gate_c)

    # ⑨d: **整轮**那道闸: 读库失败 ⇒ **不拦**(免得整个产线卡死),
    #     但**码不许跟「查过了没问题」一样**, 而且不是静默。
    gate_d = await retest_gate.check_new_round_is_full(
        {"fx_gate": {"enabled": True}}, db_cls=_BoomDB,
        now_boot_id="BOOT-NEW", current_sn="TESTSN0001",
        available_names={"fx_gate"})
    check(gate_d.get("allowed") is True,
          "⑨d 整轮闸读库失败 ⇒ 不拦(不能因为库的毛病把产线卡死)", gate_d)
    check(gate_d.get("reason_code") == retest_gate.REASON_GATE_DB_UNREADABLE,
          "⑨d 码是「闸门没查成」(跟「查过了没问题」分开 ⇒ 现场看得见)",
          gate_d)
    check(gate_d.get("reason_code") != retest_gate.REASON_ALLOWED,
          "⑨d **不许**跟「查过了没问题」用同一个码", gate_d)

    # ⑨e: **现在的开机 ID 读不到** ⇒ 不拦(基础设施的毛病), 但码要分开
    #     ⚠️ **得先有「上一轮」** —— 没有上一轮时闸门压根不会往下走
    #     (库里一条记录都没有 ⇒ 直接放行)⇒ 这里真造一条出来。
    await make_parent_multi(boot_id="BOOT-OLD", names=("fx_gate",),
                            results={"fx_gate": "failed"})
    gate_e = await retest_gate.check_new_round_is_full(
        {"fx_gate": {"enabled": True}},
        now_boot_id="", current_sn="TESTSN0001",
        available_names={"fx_gate"})
    check(gate_e.get("allowed") is True,
          "⑨e 现在的开机 ID 读不到 ⇒ 不拦", gate_e)
    check(gate_e.get("reason_code") == retest_gate.REASON_BOOT_ID_UNREADABLE,
          "⑨e 码是「开机 ID 读不到」(跟「查过了没问题」分开)", gate_e)


class _EmptyLatest:
    """假库: `latest_root_run_id()` 固定返回一个值(不炸)。"""

    def __init__(self, latest):
        self._latest = latest

    async def latest_root_run_id(self):
        return self._latest

    async def get_run(self, rid):
        return None


# ──────────────────────── ⑩ 「全测」的基准跟 db.py 对齐 ─────────────────


async def case_full_test_baseline_matches_db():
    section("【10】「必须全测」的基准**跟 db.py 同一口径**"
            "(enabled 或 实际跑过)")

    # ⚠️ **2026-11-24 复核(第七轮)查出来的**: 闸门的「这一轮要跑什么」只认
    #   `enabled`, 而 `server/db.py` 的 `recompute_run()` 认的是
    #   「**enabled 或 实际跑过**」⇒ 两边对同一个问题的答案不一样 ⇒
    #   老版本写法(`{"cpu": {"duration_sec": 60}}`, 没有 enabled 键)下,
    #   那一项 db.py 算「计划内、跑过了」, 闸门算「压根不在计划里」⇒
    #   断电之后那一项**不必重测** ⇒ 沿用修之前的结论 ⇒ 「必须全测」漏一项。
    await make_parent_raw(
        {"fx_gate": {"enabled": True}, "fx_gate2": {"duration_sec": 60}},
        boot_id="BOOT-OLD",
        results={"fx_gate": "passed", "fx_gate2": "passed"})
    prev = await Database.get_run(await Database.latest_root_run_id())
    planned = retest_gate.planned_items(prev)
    check("fx_gate2" in planned,
          "⑩a 实际跑过(哪怕配置里没有 enabled 键)⇒ 也算「这一轮要跑的」",
          sorted(planned))
    check("fx_gate" in planned, "⑩a enabled 的那项当然算", sorted(planned))

    # ⑩b: db.py 那边的口径也一样(两边对账, 不是各算各的)
    recomputed = await Database.recompute_run(prev["id"])
    summary = recomputed.get("summary") or {}
    check(summary.get("planned") == 2,
          "⑩b db.py 算的「共勾选」也是 2 项(两边口径一致)", summary)

    # ⑩c: 断电之后, **少勾那一项** ⇒ 闸门要拦(它也算在「全测」里)
    gate = await retest_gate.check_new_round_is_full(
        {"fx_gate": {"enabled": True}}, now_boot_id="BOOT-NEW",
        current_sn="TESTSN0001", available_names={"fx_gate", "fx_gate2"})
    check(gate.get("allowed") is False,
          "⑩c 断电 + 少勾「跑过但配置里没有 enabled 键」那一项 ⇒ 拦", gate)
    check(gate.get("missing") == ["fx_gate2"],
          "⑩c 缺口里点名是那一项", gate.get("missing"))


# ──────────────────────── ⑪ 文档口径 == 实现口径 ──────────────────────


async def case_docs_match_impl():
    section("【11】闸门的**说明文字**不许跟**实现**打架")

    # ⚠️ **2026-11-24 复核(第七轮)查出来的**: `parent_retestable_names()`
    #   的 docstring 写的是「父轮**计划里根本没有**的项 ⇒ 不许补测」, 而
    #   **实现**是「有结果行且状态是没测成的 ⇒ 可以补测」⇒ 文档跟实现说的
    #   不是一回事 ⇒ 以后照着文档改实现 / 照着实现改文档, 都会改错。
    # ⇒ 现在按实现改文档(实现是对的) ⇒ 断言把「不许再写回去」钉住。
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for rel in ("server/retest_gate.py", "server/runner.py"):
        with open(os.path.join(repo, rel), encoding="utf-8") as f:
            text = f.read()
        check("计划里根本没有" not in text,
              f"⑪a {rel} 里不许再写「计划里根本没有的项 ⇒ 不许补测」"
              f"(跟实现打架)", rel)

    # ⑪b: 文档里要写清**真正**的口径
    with open(os.path.join(repo, "server/retest_gate.py"), encoding="utf-8") as f:
        text = f.read()
    check("既没有结果行、也不在父轮的计划里" in text,
          "⑪b 真正的口径写进说明了(既没有结果行、也不在计划里 ⇒ 不许补测)")

    # ⑪c: 实现跟说明说的是同一件事 —— 一条「有结果行、不在计划里、状态是
    #     failed」的项 ⇒ **可以**补测(说明里写的那个口径)。
    parent = {"config": {"tests": {}},
              "results": [{"test_name": "fx_gate", "status": "failed"}]}
    names = retest_gate.parent_retestable_names(parent)
    check(names == {"fx_gate"},
          "⑪c 有结果行 + 没测成 ⇒ 可以补测(跟说明一致)", sorted(names))


# ──────────────────────── ⑫ 闸门自己炸了 ⇒ 说人话 ────────────────────


async def case_gate_error_is_spoken():
    section("【12】闸门自己抛异常 ⇒ **说人话**, 不抛 HTTP 500")

    # ⚠️ **2026-11-24 复核(第七轮)**: `retest_gate.evaluate()` 那一行原来
    #   **没有** try/except ⇒ 闸门一出错就变成 HTTP 500 ⇒ 前端拿到的 body
    #   不是 JSON ⇒ 界面上只写「启动失败 (HTTP 500)」⇒ 工人**完全不知道**
    #   是闸门判的, 服务日志里也没有指向闸门的线索。
    parent = await make_parent_multi(
        boot_id=current_boot_id(), names=("fx_gate",),
        results={"fx_gate": "failed"})
    saved = retest_gate.evaluate

    def boom(*a, **kw):
        raise RuntimeError("闸门自己炸了")

    retest_gate.evaluate = boom
    try:
        rn = R.TestRunner()
        # ⚠️ **异常不许跑出接口** —— 跑出去就是 HTTP 500 ⇒ 界面上只写
        #   「启动失败 (HTTP 500)」⇒ 工人不知道是闸门判的。
        #   ⇒ 这里**接住它**, 记成「抛出来了」⇒ 断言能看见(否则测试自己
        #   崩掉, 变异脚本会判「崩了不算抓住」—— 那不算证据)。
        try:
            res = await rn.start_mini(parent, ["fx_gate"])
        except Exception as e:
            res = {"ok": None, "error": f"异常跑出来了: {e!r}"}
    finally:
        retest_gate.evaluate = saved
    check(isinstance(res, dict) and res.get("ok") is False,
          "⑫a 闸门炸了 ⇒ 拒(**不是放行**, 也不是把异常甩给工人)", res)
    check(res.get("need_full_test") is True,
          "⑫a 回执带 need_full_test(界面据此说「请重跑整轮」)", res)
    check(bool(res.get("error")) and "500" not in (res.get("error") or ""),
          "⑫a 说得出人话(不是「启动失败 (HTTP 500)」)", res.get("error"))
    check("失败" not in (res.get("error") or ""),
          "⑫a 话里不许出现「失败」", res.get("error"))
    check(await count_mini_runs(parent) == 0,
          "⑫a **库里没有多出重测轮**(炸了就别建轮)")


async def main():
    tmp = mkdtemp(prefix="aging_retest_gate_")
    DB.DB_PATH = pathlib.Path(tmp) / "history.db"
    await Database.init()
    R.report = FakeReport
    R.INTERVAL_BETWEEN_TESTS_SEC = 0

    case_evaluate_pure()
    await case_backend_gate()
    await case_endpoint()
    await case_route_contract()
    await case_current_round_only()
    await case_new_round_must_be_full()
    await case_mini_only_failed_items()
    await case_get_route_source_guard()
    await case_cannot_tell()
    await case_full_test_baseline_matches_db()
    await case_docs_match_impl()
    await case_gate_error_is_spoken()

    print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
    for f in FAILS:
        print("  ✗ " + f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

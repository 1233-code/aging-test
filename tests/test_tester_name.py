"""§8.2 回归测试: 「本轮测试人员」这条链, 从前端输入框一路走到报告头。

这个功能出过一类**特别难查**的 bug: 工人明明在界面上填了姓名, 报告头
却写着「未填写」, 而且**日志上一点异常都没有** —— 因为代码走的是
「取不到就用默认值」那条静默兜底路, 从来没报错。所以这里测的不是
「有没有这个字段」, 而是**优先级到底按什么顺序生效**:

    前端手填  >  config.yaml 的 report.operator  >  报告头「未填写」

各环节分别测:
  ① 后端合并: `test_start()` 把手填的 tester_name 写进本轮 config
  ② 合并时机: 必须在 `config.update()` **之后**, 否则被静默冲掉
  ③ runner 认账: `start()` 读的是**本轮 config**, 不是全局 yaml
  ④ 落库:     meta.operator 是这一轮的名字
  ⑤ 重测轮:   mini-run 沿用父轮的测试人员
  ⑥ 报告头:   印出来的确实是这一轮的那个名字
  ⑦ 空名字:   **不拦停**, 照样起跑(产线不能因为没人写名字就做不出判定)

只把 Database / Config 换成内存里的假实现, **不碰真库、不碰真硬件、
不往生产归档目录 reports/pdf/ 里写任何东西**。
跑法: .venv/bin/python -m tests.test_tester_name
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server.db as db  # noqa: E402
from server import runner as R
from server.boot_evidence import current_boot_id as _current_boot_id  # noqa: E402
_BOOT_ID = _current_boot_id()

# ── 临时库(不碰生产) ─────────────────────────────────────────────────
# ⚠️ **2026-11-24 第七轮复核补的**: ① 这一节打的是 `/api/test/start`
#   ⇒ 那条路上有 §7.7「板子重启过 ⇒ 必须全测」那道闸 ⇒ 闸门**要读历史库**。
#   不把库指到临时目录 ⇒ 它读的是**这台机器上那本库**(产线在用的那份!)
#   ⇒ ① 测试结果取决于机器上碰巧存着什么记录(刚才就红了: 那本库里最后
#     一轮是**老记录** ⇒ 闸门 fail-closed ⇒ 开跑被拦 ⇒ 跟「姓名优先级」
#     一点关系都没有); ② 违背「回归不许碰产线资源」。
#   ⇒ 这里把库指到临时目录 + 建一份**空** schema ⇒ 闸门看到「库里没有
#     上一轮」⇒ 放行(那道闸自己有专门的测试: tests/test_retest_gate.py)。
_TMP_DIR = tempfile.mkdtemp(prefix="aging-tester-name-")
db.DB_PATH = Path(_TMP_DIR) / "history.db"

# ══════════════════════════════════════════════════════════════
# 假实现: 全局 yaml 里的 report.operator 固定是「配置里的人」
# ══════════════════════════════════════════════════════════════
GLOBAL_OPERATOR = "配置里的人"
PARENT_OPERATOR = "父轮的人"

# 全局 yaml 的假内容。Config.get 是**按 key 取**的, 所以这里得像个查表,
# 不能一律返回 {} —— 那样 /api/config 就取不到 report.operator 了。
FAKE_YAML = {
    "report": {"operator": GLOBAL_OPERATOR, "batch": "B-1"},
    "defaults": {},
    "interfaces": {},
}
R.Config.get = staticmethod(lambda key, default=None: FAKE_YAML.get(key, default))
# ⚠️ 这里必须是**普通函数**, 不能是 staticmethod —— Python 3.8 的模块属性
#    查找不走描述符协议, `R._report_cfg` 会原样拿到 staticmethod 对象,
#    runner 里那个 `_report_cfg()` 直接 TypeError: 'staticmethod' object is
#    not callable。(3.10 之后 staticmethod 才自带 __call__。)
R._report_cfg = lambda: {"operator": GLOBAL_OPERATOR, "batch": ""}


class FakeDb:
    """记下 create_run / create_mini_run 收到的 meta, 供断言用。"""

    last_meta = None
    last_mini_meta = None

    @staticmethod
    async def create_run(config, meta=None):
        FakeDb.last_meta = meta
        return 1

    @staticmethod
    async def create_mini_run(pid, config, meta=None):
        FakeDb.last_mini_meta = meta
        return 99

    @staticmethod
    async def get_run(rid):
        # start_mini() 要拿父轮: 配置 / SN / 测试人员都从这儿来。
        return {
            "id": rid,
            # ⚠️ **开机 ID**(2026-11-23): 父轮得像真跑过那样带上开机 ID
            #   ⇒ 补测闸门才认得出「板子没重启过」⇒ 不会把它当成
            #   「老记录」而拦住(fail-closed)。见 server/retest_gate.py。
            "config": {"tests": {"cpu": {"enabled": True}}, "project_root": "",
                       "boot_id": _BOOT_ID},
            "sn": "SN-PARENT",
            "operator": PARENT_OPERATOR,
            "batch": "B-1",
        }

    @staticmethod
    async def upsert_result(*a, **k): pass

    @staticmethod
    async def latest_root_run_id():
        """库里**最近**跑的那一轮是谁(补测那道闸要问「这是不是当轮」)。

        ⚠️ **2026-11-24 第七轮复核后**: 查不到「当轮」⇒ 闸门
           **fail-closed**(拦住补测)⇒ 假库不答 ⇒ 这个测试会被**误伤**
           ⇒ 假库得照实答: 这里父轮就是 1。
        """
        return 1

    @staticmethod
    async def finish_run(*a, **k): pass

    @staticmethod
    async def set_pdf_path(*a, **k): pass


R.Database = FakeDb


# runner 会起后台任务真的跑测试 —— 那是真硬件, 这里一律换成挂着的空任务。
async def _never_run(self, *a, **k):
    await asyncio.sleep(3600)


R.TestRunner._run_all = _never_run
R.TestRunner._run_tests = _never_run
R.TestRunner._build_test_list = lambda self, *a, **k: []


def check(cond, msg):
    print(("    ✓ " if cond else "    ✗ ") + msg)
    return bool(cond)


def local_request(path="/api/test/start"):
    """造一个**本机来源**的 Request。

    ⚠️ 2026-11-16: `/api/test/start` 现在带 `request: Request`(接口收口:
    按来源限本机)⇒ 直接调端点函数时得自己造一个, 否则报
    「test_start() missing 1 required positional argument: 'request'」。
    本机来源在任何 service: 开关配置下都放行 ⇒ 用例不会因配置而飘。
    """
    from starlette.requests import Request
    scope = {
        "type": "http", "http_version": "1.1", "method": "POST",
        "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "scheme": "http",
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 51234),
        "headers": [],
    }
    return Request(scope)


async def main():
    ok = True

    # ⚠️ 建一份**空** schema —— 闸门要问「库里最近跑的那一轮是谁」,
    #   表都没有 ⇒ 查询炸 ⇒ 闸门按「读库失败」放行(能过, 但那是**读炸了**
    #   才过的, 不是「查过了没问题」)⇒ 把表建好, 让它真的答「没有」。
    await db.init()

    # ── ① 后端合并: 手填的 tester_name 进到本轮 config ──────────
    print("【1】POST /api/test/start: 手填的 tester_name 要进到本轮 config")
    from server import main as M

    captured = {}

    async def fake_start(config):
        captured["config"] = config
        return {"ok": True, "run_id": 1}

    M.runner.start = fake_start
    M.Config.all = staticmethod(lambda: {"report": {"operator": GLOBAL_OPERATOR,
                                                     "batch": "B-1"},
                                         "tests": {}})

    await M.test_start(M.StartRequest(tests={}, order=None,
                                      tester_name="  手填的人  "),
                       local_request())
    rep = captured["config"].get("report") or {}
    print(f"    config['report'] = {rep}")
    ok &= check(rep.get("operator") == "手填的人",
                "手填的姓名进了 config['report']['operator']")
    ok &= check(rep.get("batch") == "B-1",
                "同段的 batch 没被合并顺手冲掉")

    # ── ② 合并时机: 提前写会被 update() 静默冲掉 ───────────────
    print("\n【2】合并必须发生在 config.update() 之后")
    # 复现那个「静默冲掉」的机制: 如果代码在 update() **之前**写
    # config["report"]["operator"], update() 会用 yaml 里的整个 report 段
    # 盖掉它, 于是手填的值消失, 报告里退回全局 yaml 的名字。
    cfg = {"tests": {}}
    cfg["report"] = {"operator": "提前写的"}
    cfg.update({"report": {"operator": GLOBAL_OPERATOR, "batch": "B-1"}})
    print(f"    提前写 → update() 之后 = {cfg['report']}")
    ok &= check(cfg["report"]["operator"] == GLOBAL_OPERATOR,
                "证实: 提前写确实会被静默冲掉(所以顺序不能反)")

    # ── ③ runner 认账 ───────────────────────────────────────────
    print("\n【3】runner.start(): 本轮 config 的值必须压过全局 yaml")
    rn = R.TestRunner()
    await rn.start({"tests": {}, "report": {"operator": "手填的人"}})
    print(f"    runner.operator = {rn.operator!r}")
    ok &= check(rn.operator == "手填的人",
                "手填的姓名被 runner 认下了(没退回全局 yaml 的值)")

    print("\n【4】runner.start(): 本轮没填 → 回落全局 yaml")
    rn = R.TestRunner()
    await rn.start({"tests": {}, "report": {}})
    print(f"    runner.operator = {rn.operator!r}")
    ok &= check(rn.operator == GLOBAL_OPERATOR,
                "没手填时回落到 config.yaml 的 report.operator")

    print("\n【5】runner.start(): 本轮和全局都没有 → 留空(None)")
    saved = R._report_cfg
    R._report_cfg = lambda: {"operator": "", "batch": ""}
    try:
        rn = R.TestRunner()
        await rn.start({"tests": {}, "report": {}})
        print(f"    runner.operator = {rn.operator!r}")
        ok &= check(rn.operator is None,
                    "两处都没值时留 None(报告头印「未填写」)")
    finally:
        R._report_cfg = saved

    # ── ④ 落库: meta 里带的是这一轮的名字 ──────────────────────
    print("\n【6】落库的 meta.operator 得是这一轮的那个名字")
    FakeDb.last_meta = None
    rn = R.TestRunner()
    await rn.start({"tests": {}, "report": {"operator": "手填的人"}})
    print(f"    create_run 的 meta = {FakeDb.last_meta}")
    ok &= check((FakeDb.last_meta or {}).get("operator") == "手填的人",
                "DB 行里记的是手填的姓名")

    # ── ⑤ 重测轮沿用父轮 ────────────────────────────────────────
    print("\n【7】重测轮(mini-run)沿用父轮的测试人员")
    FakeDb.last_mini_meta = None
    rn = R.TestRunner()
    await rn.start_mini(1, ["cpu"])
    print(f"    mini meta = {FakeDb.last_mini_meta}")
    ok &= check((FakeDb.last_mini_meta or {}).get("operator") == PARENT_OPERATOR,
                "重测轮记的是父轮那个人的名字")

    # ── ⑥ 报告头: 印出来的是这一轮的名字 ────────────────────────
    print("\n【8】报告头: 印的是这一轮的名字")
    from server import report as report_mod
    html = report_mod.render_html(
        {"id": 1, "started_at": 0, "finished_at": 1, "status": "passed",
         "sn": "SN-X", "operator": "手填的人", "batch": "B-1",
         "mini_of": None, "error": None,
         "summary": {"total": 1, "passed": 1, "failed": 0, "error": 0,
                     "skipped": 0},
         "config": {"tests": {}}},
        [{"test_name": "hdmi", "status": "passed", "duration_sec": 0.1,
          "metrics": {}, "log": "", "error": None}],
        "t.pdf")
    for line in html.split("\n"):
        if "测试人员" in line:
            print("    " + line.strip()[:100])
    ok &= check("<td>手填的人</td>" in html, "报告头印出了这一轮的名字")
    ok &= check("工位号" not in html, "报告头里没有「工位号」了")

    # 没填名字的那一轮: 占位符必须是「未填写」(不是 `unknown` 也不是 `—`)。
    # ⚠️ 得**另渲染一份**空的来查 —— 上一份是有名字的, 里面根本不会出现
    #    占位符, 拿它断言「没填时是未填写」永远是假的。
    html_empty = report_mod.render_html(
        {"id": 2, "started_at": 0, "finished_at": 1, "status": "passed",
         "sn": "SN-X", "operator": None, "batch": None,
         "mini_of": None, "error": None,
         "summary": {"total": 1, "passed": 1, "failed": 0, "error": 0,
                     "skipped": 0},
         "config": {"tests": {}}},
        [{"test_name": "hdmi", "status": "passed", "duration_sec": 0.1,
          "metrics": {}, "log": "", "error": None}],
        "t.pdf")
    for line in html_empty.split("\n"):
        if "测试人员" in line:
            print("    (没填名字的那一轮) " + line.strip()[:100])
    ok &= check("<td>未填写</td>" in html_empty,
                "没填时占位符是「未填写」")

    # ── ⑦ 空名字不拦停 ──────────────────────────────────────────
    print("\n【9】空名字不拦停: 照样能起跑")
    captured.clear()
    res = await M.test_start(M.StartRequest(tests={}, order=None,
                                            tester_name="   "),
                             local_request())
    rep = captured["config"].get("report") or {}
    print(f"    tester_name='   ' → config['report'] = {rep}")
    ok &= check(res.get("ok") is True, "空名字照样起跑, 没被拦下")
    ok &= check(rep.get("operator") == GLOBAL_OPERATOR,
                "空名字回落到全局 yaml 的值(而不是写成空)")

    # ── ⑧ 前端预填: /api/config 要把默认姓名下发下去 ────────────
    print("\n【10】GET /api/config: 要把默认姓名下发给前端预填")
    cfg_api = await M.get_config()
    rep_api = cfg_api.get("report") or {}
    print(f"    /api/config 的 report = {rep_api}")
    ok &= check(rep_api.get("operator") == GLOBAL_OPERATOR,
                "默认姓名随 /api/config 下发(前端拿它预填输入框)")
    ok &= check("operator" in rep_api,
                "report 段里确实有 operator 这个键(前端读的就是它)")

    print("\n" + ("全部通过" if ok else "有失败项"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

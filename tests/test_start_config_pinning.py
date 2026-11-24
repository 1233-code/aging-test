"""回归测试: 「开跑」时**工人勾的东西不许被全局配置冲掉**(2026-11-16 复查出的洞)

**病根(改之前的样子)**
    `server/main.py` 的 `/api/test/start` 是这么拼配置的:

        config = {"tests": req.tests, "order": req.order, ...}
        config.update(Config.all())        # ← 把整个 yaml 灌进来

    `Config.all()` 灌的是 **yaml 的顶层键**。而 yaml 里只要出现了一个
    `tests:` 段(或 `order:`), 上面那行 update 就会把**工人刚勾的那几项**
    顶掉 —— 表现是「界面上勾了 3 项, 机器上跑了整套 12 项」, 而且
    **静默**: 日志上连一句异常都没有。

    mini-run 那条路径**早就有护栏**(`server/runner.py` 里 update 之后又
    `config["tests"] = retest_tests_config`), 唯独整轮开跑这条路径没有
    ⇒ 两条路径口径不一致。

    ⚠️ 今天 `config.yaml` 里**还没有** `tests:` 顶层段(所以现场看不到),
       这是个**埋着的雷**: 哪天有人往 yaml 里加一段 `tests:`, 产线上就会
       「勾三项跑十二项」, 而且查起来极难(界面显示的跟机器跑的对不上)。

**这个测试盯的**: 在「yaml 顶层**有** `tests:`/`order:`」的前提下,
    整轮开跑传给 runner 的配置里, `tests`/`order` 仍然是**工人这次勾的**,
    而不是 yaml 里的; 另外顺手盯住 §8.2 那个「手填姓名不许被冲掉」。

只动内存里的 Config/runner —— 不碰真库、不碰真硬件、不写产物。
跑法: .venv/bin/python -m tests.test_start_config_pinning
"""
import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from starlette.exceptions import HTTPException
from starlette.requests import Request

import server.db as db
import server.main as M
from server.config import Config

# ── 临时库(不碰生产) ─────────────────────────────────────────────────
# ⚠️ **2026-11-24 第七轮复核补的**: 这个测试打的是 `/api/test/start`
#   ⇒ 那条路上有 §7.7「板子重启过 ⇒ 必须全测」那道闸 ⇒ 闸门**要读历史库**。
#   不把库指到临时目录 ⇒ 它读的是**这台机器上那本库**(产线在用的那份!)
#   ⇒ ① 测试结果取决于机器上碰巧存着什么记录(刚才就红了: 那本库里最后
#     一轮是**老记录** ⇒ 闸门 fail-closed ⇒ 开跑被拦 ⇒ 跟这个测试要盯的
#     「勾的东西不许被冲掉」一点关系都没有); ② 违背「回归不许碰产线资源」。
#   ⇒ 这里把库指到临时目录 + 建一份**空** schema ⇒ 闸门看到「库里没有
#     上一轮」⇒ 放行(那道闸自己有专门的测试: tests/test_retest_gate.py)。
_TMP_DIR = tempfile.mkdtemp(prefix="aging-start-pin-")
db.DB_PATH = Path(_TMP_DIR) / "history.db"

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


def make_request(path="/api/test/start"):
    scope = {
        "type": "http", "http_version": "1.1", "method": "POST",
        "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "scheme": "http",
        "server": ("127.0.0.1", 8000),
        "client": ("127.0.0.1", 51234),
        "headers": [],
    }
    return Request(scope)


def with_yaml_tests(yaml_tests):
    """假装 yaml 的顶层有一个 `tests:` 段(以及可选的 `order:`)。

    ⚠️ 只改 `Config.all()` 返回的**副本** —— 真 yaml 不动(不动也不该动:
       产线在跑的那份 config.yaml 不归测试改)。"""
    orig_all = Config.all.__func__

    def fake_all(cls):
        data = dict(orig_all(cls) or {})
        data["tests"] = dict(yaml_tests)
        data["order"] = ["yaml-整轮"]
        return data

    return orig_all, fake_all


async def call_test_start(tests, order=None, tester_name="", yaml_tests=None):
    """打 /api/test/start —— 把真正的开跑换成假动作, 把它收到的配置抓回来。"""
    saved_start = M.runner.start
    calls = []

    async def fake_start(cfg):
        calls.append(cfg)
        return {"ok": True, "run_id": 999}

    M.runner.start = fake_start
    orig_all = fake_all = None
    if yaml_tests is not None:
        orig_all, fake_all = with_yaml_tests(yaml_tests)
        Config.all = classmethod(fake_all)
    try:
        req = make_request()
        body = M.StartRequest(tests=tests, order=order, tester_name=tester_name)
        try:
            res = await M.test_start(body, req)
            return 200, res, calls
        except HTTPException as e:
            return e.status_code, None, calls
    finally:
        M.runner.start = saved_start
        if orig_all is not None:
            Config.all = classmethod(orig_all)


async def main():
    # ⚠️ 建一份**空** schema —— 闸门要问「库里最近跑的那一轮是谁」,
    #   表都没有 ⇒ 查询炸 ⇒ 闸门按「读库失败」放行(能过, 但那是**读炸了**
    #   才过的, 不是「查过了没问题」)⇒ 把表建好, 让它真的答「没有」。
    await db.init()

    # ══════════════════════════════════════════════════════════
    section("【1】yaml 顶层**有** `tests:` 段时, 工人勾的项不许被冲掉")
    # ══════════════════════════════════════════════════════════
    worker = {"cpu": {"enabled": True, "duration_sec": 30},
              "memory": {"enabled": True, "duration_sec": 60}}
    yaml_tests = {"cpu": {"enabled": True, "duration_sec": 999},
                  "disk": {"enabled": True, "duration_sec": 999}}

    code, _, calls = await call_test_start(worker, order=["cpu", "memory"],
                                           yaml_tests=yaml_tests)
    check(code == 200, "开跑接口本身没被挡", code)
    check(len(calls) == 1, "runner 真的被调了一次", calls)
    if calls:
        got = calls[0].get("tests")
        check(got == worker,
              "传给 runner 的 `tests` 是**工人这次勾的**(不是 yaml 里的)",
              got)
        check(got.get("disk") is None,
              "yaml 里那项工人**没勾**的, 不许被塞进来", got)
        check(got.get("cpu", {}).get("duration_sec") == 30,
              "时长也是工人填的那个", got.get("cpu"))
        check(calls[0].get("order") == ["cpu", "memory"],
              "执行顺序还是工人拖的那个(不是 yaml 里的)",
              calls[0].get("order"))

    # ══════════════════════════════════════════════════════════
    section("【2】yaml 没有 `tests:` 段时, 行为不变(别把这条改坏了)")
    # ══════════════════════════════════════════════════════════
    code, _, calls = await call_test_start(worker, order=["cpu", "memory"])
    check(code == 200, "开跑接口没被挡", code)
    if calls:
        check(calls[0].get("tests") == worker,
              "tests 还是工人那一份", calls[0].get("tests"))
        check(calls[0].get("order") == ["cpu", "memory"],
              "order 还是工人那一份", calls[0].get("order"))

    # ══════════════════════════════════════════════════════════
    section("【3】§8.2 手填姓名仍然优先(这次别被改坏)")
    # ══════════════════════════════════════════════════════════
    code, _, calls = await call_test_start(worker, tester_name="张三",
                                           yaml_tests=yaml_tests)
    check(code == 200, "开跑接口没被挡", code)
    if calls:
        rep = calls[0].get("report") or {}
        check(rep.get("operator") == "张三",
              "手填的姓名传下去了", rep.get("operator"))

    # ══════════════════════════════════════════════════════════
    section("【4】mini-run 那条路径的护栏还在(别把它改没了)")
    # ══════════════════════════════════════════════════════════
    src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "server", "runner.py"),
        encoding="utf-8").read()
    check('config["tests"] = retest_tests_config' in src,
          "runner.py 里 mini-run 的 `config[tests]` 护栏还在")
    main_src = open(os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "server", "main.py"),
        encoding="utf-8").read()
    check('config["tests"] = req.tests' in main_src,
          "main.py 里整轮开跑的 `config[tests]` 护栏在")

    print("\n" + "─" * 60)
    if FAILS:
        print(f"✗ {len(FAILS)} 项失败:")
        for f in FAILS:
            print("   - " + f)
        sys.exit(1)
    print(f"✓ 全部通过 ({PASSES} 项)")


if __name__ == "__main__":
    asyncio.run(main())

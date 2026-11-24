"""回归测试: **接口的来源收口**(2026-11-16 复查出来的洞)

**病根(改之前的样子)**
    服务绑在 0.0.0.0 ⇒ 同网段任何设备都能打到任何接口。
    而收口是**挑着做的**: 「关闭服务」限死了本机(allow_remote_shutdown),
    可「**删除应用**」(把整台机器上的应用连根拔掉) 和
    「**开跑一轮加压测试**」完全敞开 ⇒ **保护强度跟危险度倒挂**。

**新规矩**
    ① 每个会「动手」的接口都带一个 **config.yaml 的 service: 开关**,
       默认值**写死在 config.yaml 里**(不是「忘了写就敞开」):
         · allow_remote_cleanup      —— 删除应用 ⇒ **默认只许本机**
         · allow_remote_test_control —— 开跑/停止/下一项 ⇒ 默认允许远程
           (产线用平板开这个界面, 收死会直接停产) ⇒ 但它是**显式**的默认值,
           且开机日志会列出「同网段开放了什么」;
         · allow_remote_shutdown     —— 关闭服务 ⇒ 既有, 只许本机;
    ② 判来源看的是 **TCP 连接的来源地址**(request.client.host),
       **不是** X-Forwarded-For ⇒ 伪造不了(本服务不跑在反代后面);
    ③ 403 的报错里要说清三件事: **从哪儿来的 / 要干什么 / 改哪个键**。

**这个测试盯的**: 三个接口在「本机 / 远端」两种来源下的行为 + 开关默认值
+ 报错文案里有没有说清「改哪个键」。

跑法: .venv/bin/python -m tests.test_api_guard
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
# ⚠️ **2026-11-24 第七轮复核补的**: 这个测试会打 `/api/test/start`
#   ⇒ 那条路上有 §7.7「板子重启过 ⇒ 必须全测」那道闸 ⇒ 闸门**要读历史库**。
#   不把库指到临时目录 ⇒ 它读的是**这台机器上那本库**(产线在用的那份!)
#   ⇒ ① 测试结果取决于机器上碰巧存着什么记录(刚才就红了: 那本库里最后
#     一轮是**老记录** ⇒ 闸门 fail-closed ⇒ 开跑被拦 ⇒ 这个跟「来源收口」
#     一点关系都没有的断言也红了); ② 违背「回归不许碰产线资源」。
#   ⇒ 这里把库指到临时目录 + 建一份**空** schema ⇒ 闸门看到「库里没有
#     上一轮」⇒ 放行(这才是这个测试要的: 它测**来源收口**, 不测那道闸)。
_TMP_DIR = tempfile.mkdtemp(prefix="aging-api-guard-")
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


def make_request(host, path="/api/cleanup/start", headers=None):
    """造一个 Request —— 只用到 client.host 和 headers。"""
    hdrs = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {
        "type": "http", "http_version": "1.1", "method": "POST",
        "path": path, "raw_path": path.encode(), "query_string": b"",
        "root_path": "", "scheme": "http",
        "server": ("127.0.0.1", 8000),
        "client": (host, 51234) if host else None,
        "headers": hdrs,
    }
    return Request(scope)


def with_service(**overrides):
    """临时改 Config 的 service 段 —— 改完必须还原。"""
    orig_get = Config.get.__func__ if hasattr(Config.get, "__func__") else Config.get

    def fake_get(cls, key, default=None):
        if key == "service":
            base = dict(orig_get(cls, "service", {}) or {})
            base.update(overrides)
            return base
        return orig_get(cls, key, default)

    return orig_get, fake_get


async def call_cleanup_start(host):
    """打 /api/cleanup/start —— 把「这台机器上没这个功能」那段绕开。"""
    saved_avail = M.cleanup.cleanup_available
    saved_start = M.cleanup.start_cleanup
    calls = []

    def fake_start(confirm):
        calls.append(confirm)
        return {"ok": True, "message": "干掉了(假动作)"}

    M.cleanup.cleanup_available = lambda: True
    M.cleanup.start_cleanup = fake_start
    try:
        req = make_request(host, "/api/cleanup/start",
                           {"X-Aging-Cleanup": "1"})
        body = M.CleanupStartRequest(confirm=True)
        try:
            res = await M.cleanup_start_ep(body, req)
            return 200, res, calls
        except HTTPException as e:
            return e.status_code, None, calls
    finally:
        M.cleanup.cleanup_available = saved_avail
        M.cleanup.start_cleanup = saved_start


async def call_test_start(host, service=None):
    """打 /api/test/start —— 把真正的开跑换成假动作。"""
    saved_start = M.runner.start
    calls = []

    async def fake_start(cfg):
        calls.append(cfg)
        return {"ok": True, "run_id": 999}

    M.runner.start = fake_start
    orig_get, fake_get = with_service(**(service or {}))
    Config.get = classmethod(fake_get)
    try:
        req = make_request(host, "/api/test/start")
        body = M.StartRequest(tests={}, order=None, tester_name="")
        try:
            res = await M.test_start(body, req)
            return 200, res, calls
        except HTTPException as e:
            return e.status_code, None, calls
    finally:
        M.runner.start = saved_start
        Config.get = classmethod(orig_get)


async def call_test_operator(host, service=None):
    """打 /api/test/operator —— 把真正的「唤醒」换成假动作。"""
    saved = M.runner.answer_operator
    calls = []

    def fake_answer(decision):
        calls.append(decision)
        return {"ok": True}

    M.runner.answer_operator = fake_answer
    orig_get, fake_get = with_service(**(service or {}))
    Config.get = classmethod(fake_get)
    try:
        req = make_request(host, "/api/test/operator")
        body = M.OperatorAnswer(decision="skip")
        try:
            res = await M.test_operator(body, req)
            return 200, res, calls
        except HTTPException as e:
            return e.status_code, None, calls
    finally:
        M.runner.answer_operator = saved
        Config.get = classmethod(orig_get)


async def call_test_retest(host, service=None):
    """打 /api/test/retest —— 把真正的「开 mini 轮」换成假动作。"""
    saved = M.runner.start_mini
    calls = []

    async def fake_mini(run_id, names):
        calls.append((run_id, list(names)))
        return {"ok": True, "run_id": 999}

    M.runner.start_mini = fake_mini
    orig_get, fake_get = with_service(**(service or {}))
    Config.get = classmethod(fake_get)
    try:
        req = make_request(host, "/api/test/retest")
        body = M.RetestRequest(run_id=1, test_names=["usb"])
        try:
            res = await M.test_retest(body, req)
            return 200, res, calls
        except HTTPException as e:
            return e.status_code, None, calls
    finally:
        M.runner.start_mini = saved
        Config.get = classmethod(orig_get)


async def call_shutdown(host, service=None):
    """打 /api/shutdown —— 把「真的把自己关掉」换成假动作。

    ⚠️ 一定要换掉 `_exit_soon`: 它 sleep 一秒就 os._exit ⇒ 测试进程
       会被自己杀掉(测出来的是「测试自己没了」, 不是「接口的行为」)。
    """
    saved_exit = M._exit_soon
    called = []

    async def fake_exit(delay=1.0):
        called.append(delay)

    M._exit_soon = fake_exit
    orig_get, fake_get = with_service(**(service or {}))
    Config.get = classmethod(fake_get)
    try:
        req = make_request(host, "/api/shutdown")
        try:
            res = await M.shutdown(req)
            return 200, res, called
        except HTTPException as e:
            return e.status_code, None, called
    finally:
        M._exit_soon = saved_exit
        Config.get = classmethod(orig_get)


class FakeWS:
    """只带 client.host 的假 WebSocket —— 来源判据就用到这一个属性。"""

    def __init__(self, host):
        self.client = None if host is None else type(
            "C", (), {"host": host})()


async def main():
    # ⚠️ 建一份**空** schema —— 闸门要问「库里最近跑的那一轮是谁」,
    #   表都没有 ⇒ 查询炸 ⇒ 闸门按「读库失败」放行(能过, 但那是**读炸了**
    #   才过的, 不是「查过了没问题」)⇒ 把表建好, 让它真的答「没有」。
    await db.init()

    # ══════════════════════════════════════════════════════════
    section("【1】「删除应用」默认**只许本机**")
    # ══════════════════════════════════════════════════════════
    code, _, calls = await call_cleanup_start("10.0.0.5")
    check(code == 403, "远端调用「删除应用」⇒ 403", code)
    check(not calls, "远端那一次**根本没进删除逻辑**", calls)

    code, _, calls = await call_cleanup_start("127.0.0.1")
    check(code == 200, "本机调用「删除应用」⇒ 放行", code)
    check(len(calls) == 1, "本机那一次真的调到了删除逻辑", calls)

    code, _, _ = await call_cleanup_start("::ffff:127.0.0.1")
    check(code == 200, "IPv4 映射写法(::ffff:127.0.0.1)也算本机", code)

    # 开关拧开 ⇒ 远端放行
    orig_get, fake_get = with_service(allow_remote_cleanup=True)
    Config.get = classmethod(fake_get)
    try:
        code, _, calls = await call_cleanup_start("10.0.0.5")
        check(code == 200, "开了 allow_remote_cleanup ⇒ 远端放行", code)
        check(len(calls) == 1, "开了之后远端那一次真的动了手", calls)
    finally:
        Config.get = classmethod(orig_get)

    # ══════════════════════════════════════════════════════════
    section("【2】开关的**默认值写死在 config.yaml 里**")
    # ══════════════════════════════════════════════════════════
    cfg = Config.get("service", {}) or {}
    check("allow_remote_cleanup" in cfg,
          "config.yaml 里写着 allow_remote_cleanup(不是靠代码兜底)")
    check(cfg.get("allow_remote_cleanup") is False,
          "allow_remote_cleanup 默认 **false**(删除应用只许本机)",
          cfg.get("allow_remote_cleanup"))
    check("allow_remote_test_control" in cfg,
          "config.yaml 里写着 allow_remote_test_control")
    check(cfg.get("allow_remote_test_control") is True,
          "allow_remote_test_control 默认 **true**(产线用平板开跑)",
          cfg.get("allow_remote_test_control"))

    # ══════════════════════════════════════════════════════════
    section("【3】「开跑/停止/下一项」默认允许远程, 收死时只许本机")
    # ══════════════════════════════════════════════════════════
    code, _, calls = await call_test_start("10.0.0.5")
    check(code == 200, "默认: 远端可以开跑(平板用法)", code)
    check(len(calls) == 1, "远端那一次真的开跑了(假动作)", calls)

    code, _, calls = await call_test_start("10.0.0.5",
                                           service={"allow_remote_test_control": False})
    check(code == 403, "把开关关掉后: 远端开跑 ⇒ 403", code)
    check(not calls, "403 那一次**没有开跑**", calls)

    code, _, calls = await call_test_start("127.0.0.1",
                                           service={"allow_remote_test_control": False})
    check(code == 200, "把开关关掉后: 本机照样能开跑", code)

    # ══════════════════════════════════════════════════════════
    section("【4】403 的报错要说清: 从哪儿来 / 干什么 / 改哪个键")
    # ══════════════════════════════════════════════════════════
    orig_get, fake_get = with_service()
    Config.get = classmethod(fake_get)
    saved_avail = M.cleanup.cleanup_available
    saved_start = M.cleanup.start_cleanup
    M.cleanup.cleanup_available = lambda: True
    M.cleanup.start_cleanup = lambda confirm: {"ok": True}
    try:
        req = make_request("10.0.0.5", "/api/cleanup/start",
                           {"X-Aging-Cleanup": "1"})
        try:
            await M.cleanup_start_ep(M.CleanupStartRequest(confirm=True), req)
            msg = ""
        except HTTPException as e:
            msg = str(e.detail)
    finally:
        M.cleanup.cleanup_available = saved_avail
        M.cleanup.start_cleanup = saved_start
        Config.get = classmethod(orig_get)
    check("10.0.0.5" in msg, "报错里写出来源地址", msg)
    check("allow_remote_cleanup" in msg, "报错里写清楚改哪个键", msg)
    check("删除应用" in msg, "报错里说清要干什么", msg)

    # ══════════════════════════════════════════════════════════
    section("【5】别把「关服务」的既有收口弄松了")
    # ══════════════════════════════════════════════════════════
    check(cfg.get("allow_remote_shutdown") is False,
          "allow_remote_shutdown 仍然默认 false", cfg.get("allow_remote_shutdown"))

    # ══════════════════════════════════════════════════════════
    section("【6】**所有能驱动测试的入口都得过同一道闸**(2026-11-16 补)")
    #   以前闸只盖了 start/stop/next ⇒ 漏了:
    #     · /api/test/operator —— 能把卡住的一轮**放行**(重测/跳过)
    #     · /api/test/retest  —— 能**真的开一轮**(mini-run)
    #     · WebSocket 的 stop 帧 —— 能**停掉正在跑的测试**
    #   ⇒ 「界面上所有收口都齐了」看着对, 实际漏了三个口子。

    # ① operator
    code, _, calls = await call_test_operator("10.0.0.5")
    check(code == 200, "默认: 远端可以回「已插好/跳过」(平板用法)", code)
    check(len(calls) == 1, "远端那一次真的叫醒了后端", calls)

    code, _, calls = await call_test_operator(
        "10.0.0.5", service={"allow_remote_test_control": False})
    check(code == 403, "把开关关掉后: 远端回「跳过」⇒ 403", code)
    check(not calls, "403 那一次**没有唤醒后端**", calls)

    code, _, calls = await call_test_operator(
        "127.0.0.1", service={"allow_remote_test_control": False})
    check(code == 200, "把开关关掉后: 本机照样能回", code)

    # ② retest
    code, _, calls = await call_test_retest("10.0.0.5")
    check(code == 200, "默认: 远端可以重测", code)
    check(len(calls) == 1, "远端那一次真的开了 mini 轮(假动作)", calls)

    code, _, calls = await call_test_retest(
        "10.0.0.5", service={"allow_remote_test_control": False})
    check(code == 403, "把开关关掉后: 远端重测 ⇒ 403", code)
    check(not calls, "403 那一次**没有开轮子**", calls)

    code, _, calls = await call_test_retest(
        "127.0.0.1", service={"allow_remote_test_control": False})
    check(code == 200, "把开关关掉后: 本机照样能重测", code)

    # ③ WebSocket 上的 stop 帧
    orig_get, fake_get = with_service()
    Config.get = classmethod(fake_get)
    try:
        check(M._ws_source_allowed(FakeWS("10.0.0.5")),
              "默认: 远端的 WS stop 帧放行(平板用法)")
        check(M._ws_source_allowed(FakeWS("127.0.0.1")),
              "本机的 WS stop 帧放行")
        check(M._ws_source_allowed(FakeWS("::ffff:127.0.0.1")),
              "IPv4 映射写法也算本机")
    finally:
        Config.get = classmethod(orig_get)

    orig_get, fake_get = with_service(allow_remote_test_control=False)
    Config.get = classmethod(fake_get)
    try:
        check(not M._ws_source_allowed(FakeWS("10.0.0.5")),
              "把开关关掉后: 远端的 WS stop 帧**不许停测试**")
        check(M._ws_source_allowed(FakeWS("127.0.0.1")),
              "把开关关掉后: 本机的 WS stop 帧照样能停")
    finally:
        Config.get = classmethod(orig_get)

    # ══════════════════════════════════════════════════════════
    section("【6b】「关闭服务」跟别处用**同一份**本机判据")
    code, _, calls = await call_shutdown("10.0.0.5")
    check(code == 403, "远端「关闭服务」⇒ 403(默认只许本机)", code)
    check(not calls, "403 那一次**没有真的去关服务**", calls)

    code, _, calls = await call_shutdown("::ffff:127.0.0.1")
    check(code == 200,
          "IPv4 映射写法(::ffff:127.0.0.1)也算本机 ⇒ 放行",
          code)

    code, _, calls = await call_shutdown("127.0.0.1")
    check(code == 200, "本机「关闭服务」⇒ 放行", code)

    code, _, calls = await call_shutdown(
        "10.0.0.5", service={"allow_remote_shutdown": True})
    check(code == 200, "开了 allow_remote_shutdown ⇒ 远端放行", code)

    # ══════════════════════════════════════════════════════════
    section("【7】**静态**: 每个「能驱动测试」的接口都得写着闸")
    #   光测行为不够 —— 以后有人新加一个接口又忘了写闸, 行为测试不知道
    #   该测谁 ⇒ 这里按 AST 扫 main.py: 凡是下面这些接口, 函数体里
    #   **必须**出现 `_require_source`。
    import ast
    import re as _re

    src_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "server", "main.py")
    with open(src_path, encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src)
    driving = {"/api/test/start", "/api/test/stop", "/api/test/next",
               "/api/test/operator", "/api/test/retest"}
    found = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef)):
            continue
        for dec in node.decorator_list:
            # @app.post("路径")
            if not isinstance(dec, ast.Call) or not dec.args:
                continue
            try:
                path = dec.args[0].value
            except AttributeError:
                continue
            fname = getattr(dec.func, "attr", "")
            if fname != "post" or path not in driving:
                continue
            body = ast.get_source_segment(src, node) or ""
            found[path] = ("_require_source" in body)
    for path in sorted(driving):
        check(found.get(path) is True,
              "接口 %s 的函数体里写着 `_require_source`" % path,
              "没写 ⇒ 这个接口谁都能从同网段调 ⇒ 收口是漏的")
    check(len(found) == len(driving),
          "上面这几个接口都找到了(别是路径写错了才「通过」)",
          "找到的: %s" % sorted(found))

    print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

"""回归测试: GPU 前置检查里, **探测工具自己崩了**不许判板子不合格 (B5)。

**病根 (2026-11-16 全项目复查查出来的)**
    `server/tests/gpu.py` 的 `_probe_x11()` 探 X 会话时, 如果 **xdpyinfo 这个
    探测工具自己抛了异常**, 原来的代码是:

        except Exception as e:
            return False, f"{tool} 这个**探测工具自己报错**了 —— …"

    ⇒ 前置检查判「不满足」⇒ 整项记 `error` ⇒ **轮级仍是 failed**。

    而那句话自己写着「**判不了不等于板子不合格**」—— 项里说不是板子的锅,
    轮级却判了不合格 ⇒ **自相矛盾**, 而且**冤枉好板子**(坏的明明是探测
    工具, 不是板子)。

**修法**
    ① 「工具崩了」跟「连不上」是**两件事** ⇒ 工具崩了抛 `_ProbeToolCrashed`,
       不许再冒充「连不上」;
    ② 前置检查多一个状态 **None = 判不了**;
    ③ 整项遇到「判不了」⇒ 记 **skipped**(这一项没测成)⇒ 轮级 partial
       (不放行, 但**不把好板子送去返修**);
    ④ 「前置条件**确实**不满足」(真连不上 / 没显示器 / 没 DRM 节点)⇒ 仍然
       error —— 口径只放松了「判不了」那一格, 别的没动。

这个测试**一条真命令都不跑** —— 探测工具、命令执行器、上下文全是假的。
跑法: .venv/bin/python -m tests.test_gpu_probe_crash
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.tests import gpu as gpu_mod          # noqa: E402
from server.tests.base import TestContext        # noqa: E402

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


class EnvGuard:
    """把 os.environ 的改动**原样还回去** —— 测试不该污染后面的用例。"""

    def __init__(self, **kw):
        self.new = kw
        self.old = {}

    def __enter__(self):
        for k, v in self.new.items():
            self.old[k] = os.environ.get(k)
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return self

    def __exit__(self, *a):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        return False


def fake_auth(path=None, server_found=False, server_has_auth=False):
    """造一个假的 cookie 探测结果。"""
    return gpu_mod._XAuth(
        path=path, source="测试造的", server_found=server_found,
        server_has_auth=server_has_auth, server_display=None, tried=[])


class FakeCtx:
    """够用的 TestContext 替身。"""

    def __init__(self, test_config=None):
        self.config = {}
        self.test_config = test_config or {}
        self.logs = []

    async def on_progress(self, pct, msg):
        pass

    async def on_log(self, line):
        self.logs.append(line)

    async def on_metric(self, k, v):
        pass

    async def on_alert(self, text, level="", seconds=0):
        pass

    async def is_cancelled(self):
        return False


# ══════════════════════════════════════════════════════════════════
section("【1】探测工具自己崩了 ⇒ 抛 _ProbeToolCrashed(不是「连不上」)")
# ══════════════════════════════════════════════════════════════════

_old_find, _old_run, _old_sudo = (gpu_mod.find_tool, gpu_mod.run_cmd,
                                  gpu_mod.with_sudo)
try:
    gpu_mod.with_sudo = lambda cmd, env=None, timeout_sec=None: list(cmd)
    gpu_mod.find_tool = lambda name: ("/usr/bin/xdpyinfo"
                                      if name == "xdpyinfo" else None)

    async def _boom(cmd, timeout=5.0, input_data=None):
        raise RuntimeError("xdpyinfo 自己炸了(测试这一项)")

    gpu_mod.run_cmd = _boom
    try:
        asyncio.run(gpu_mod._probe_x11(":0.0", {}))
        raised = None
    except gpu_mod._ProbeToolCrashed as e:
        raised = e
    check(isinstance(raised, gpu_mod._ProbeToolCrashed),
          "探测工具崩了 ⇒ 抛 _ProbeToolCrashed(**不是**返回 False)", raised)
    check("探测工具自己报错" in str(raised or ""),
          "异常里说清了是「探测工具自己报错」", raised)
    check("不等于" in str(raised or "") and "板子不合格" in str(raised or ""),
          "异常里写明「判不了不等于板子不合格」", raised)
finally:
    gpu_mod.find_tool, gpu_mod.run_cmd, gpu_mod.with_sudo = (_old_find,
                                                              _old_run,
                                                              _old_sudo)


# ══════════════════════════════════════════════════════════════════
section("【2】前置检查: 工具崩了 + 静态判据也说不准 ⇒ **判不了**(None)")
# ══════════════════════════════════════════════════════════════════

_old_probe = gpu_mod._probe_x11
_old_discover = gpu_mod._discover_xauth


async def _crashing_probe(display, env):
    raise gpu_mod._ProbeToolCrashed("xdpyinfo 这个**探测工具自己报错**了")


try:
    gpu_mod._probe_x11 = _crashing_probe
    gpu_mod._discover_xauth = lambda display=None: fake_auth(
        path=None, server_found=True, server_has_auth=True)
    with EnvGuard(DISPLAY=":0.0", XAUTHORITY=None):
        ok, detail = asyncio.run(gpu_mod._precheck_x11())
    check(ok is None, "判不了(None) —— **不是** False(不是板子不合格)", ok)
    check("判不了" in detail, "详情里写明「判不了」", detail)
    check("探测工具自己报错" in detail, "详情里带出探测工具的原话", detail)
finally:
    gpu_mod._probe_x11 = _old_probe
    gpu_mod._discover_xauth = _old_discover


# ══════════════════════════════════════════════════════════════════
section("【3】前置检查: 工具崩了 + 静态判据说会话能用 ⇒ 放行(说清是静态判的)")
# ══════════════════════════════════════════════════════════════════

try:
    gpu_mod._probe_x11 = _crashing_probe
    gpu_mod._discover_xauth = lambda display=None: fake_auth(
        path="/run/user/1000/gdm/Xauthority")
    with EnvGuard(DISPLAY=":0.0", XAUTHORITY=None):
        ok, detail = asyncio.run(gpu_mod._precheck_x11())
    check(ok is True, "放行 —— 静态判据说 cookie 在, 会话大概率能用", ok)
    check("静态判断" in detail, "但说清这一步是**静态判断**的(不是实连)", detail)
finally:
    gpu_mod._probe_x11 = _old_probe
    gpu_mod._discover_xauth = _old_discover


# ══════════════════════════════════════════════════════════════════
section("【4】前置检查: **真的连不上**(工具没崩)⇒ 仍然 False")
# ══════════════════════════════════════════════════════════════════

try:
    gpu_mod._probe_x11 = _crashing_probe
    gpu_mod._discover_xauth = lambda display=None: fake_auth(
        path=None, server_found=True, server_has_auth=True)

    async def _refused_probe(display, env):
        return False, "xdpyinfo 连不上 :0.0: No protocol specified"

    gpu_mod._probe_x11 = _refused_probe
    with EnvGuard(DISPLAY=":0.0", XAUTHORITY=None):
        ok, detail = asyncio.run(gpu_mod._precheck_x11())
    check(ok is False, "真连不上 ⇒ 判不过(口径没被放松)", ok)
    check("实连失败" in detail, "说清是实连失败", detail)
finally:
    gpu_mod._probe_x11 = _old_probe
    gpu_mod._discover_xauth = _old_discover


# ══════════════════════════════════════════════════════════════════
section("【5】整项: 前置「判不了」⇒ 这一项判 **skipped**(不是 error/failed)")
# ══════════════════════════════════════════════════════════════════


async def _unknown_checker():
    return None, "xdpyinfo 这个**探测工具自己报错**了 —— 判不了"


def run_gpu_with_prechecks(checks):
    """把 GPU 项的前置检查换成假的, 跑一遍整项。"""
    _f, _s, _p = (gpu_mod.find_tool, gpu_mod.sudo_hint_if_unavailable,
                  gpu_mod._build_prechecks)
    _v = gpu_mod._pick_variant
    try:
        gpu_mod.find_tool = lambda name: ("/usr/bin/glmark2-es2"
                                           if name.startswith("glmark2")
                                           else None)
        gpu_mod.sudo_hint_if_unavailable = lambda result, name: True
        gpu_mod._pick_variant = lambda pref="auto": (
            "x11", "/usr/bin/glmark2-es2", "测试造的")
        gpu_mod._build_prechecks = lambda variant: tuple(checks)
        ctx = FakeCtx({"variant": "x11"})
        return asyncio.run(gpu_mod.GPUTest().run(ctx)), ctx
    finally:
        gpu_mod.find_tool, gpu_mod.sudo_hint_if_unavailable = _f, _s
        gpu_mod._build_prechecks, gpu_mod._pick_variant = _p, _v


result, ctx = run_gpu_with_prechecks(
    (("precheck_session", "X11 会话 (DISPLAY)", _unknown_checker),))
check(result.status == "skipped",
      "判 skipped —— 判不了 ≠ 不合格(这一项没测成)", result.status)
check(result.metrics.get("skipped_reason") == "precheck_unknown",
      "跳过原因码单开一格", result.metrics.get("skipped_reason"))
check("没测成" in (result.error or ""),
      "原因第一句就讲「这一项没测成」", result.error)
check("不是板子不合格" in (result.error or ""),
      "原因里说清不是板子的锅", result.error)
check(result.metrics.get("precheck_session") == "unknown",
      "指标里记的是 unknown(不是 False)", result.metrics.get("precheck_session"))


# ══════════════════════════════════════════════════════════════════
section("【6】整项: 前置**确实不满足**⇒ 仍然 error(口径只放松了「判不了」)")
# ══════════════════════════════════════════════════════════════════


async def _failed_checker():
    return False, "DISPLAY 为空 —— 没有 X11 会话"


result2, ctx2 = run_gpu_with_prechecks(
    (("precheck_session", "X11 会话 (DISPLAY)", _failed_checker),))
check(result2.status == "error",
      "真·前置不满足 ⇒ 仍判 error(没有一起放松)", result2.status)
check("前置条件不满足" in (result2.error or ""),
      "原因还是老口径那一句", result2.error)


print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
for x in FAILS:
    print("  ✗ " + x)
sys.exit(0 if not FAILS else 1)

"""回归测试: 「这一轮大概要跑多久」(server/eta.py) + 历史列表的「人员」列。

这两个是一起做的(2026-11-17), 因为它们服务同一件事: **让工人在归档/排期
时找得到人、算得出时间**。

**为什么「预计总时长」不是一个前端公式**:
    每项的时长语义都不一样 —— eMMC/TF 的 `duration_sec` 是**每个阶段**的
    时长(写一遍 + 读一遍 = 2 倍), USB 是 轮数 × 单轮, CPU 是 轮数 × 单轮,
    GPU 是 轮数 × (场景数 × 每场景 + 每轮固定开销)⇒ 前端抄一份公式, 改
    配置时准漏掉一处 ⇒ 界面上写「预计 60s」而实际跑了 120s, 工人按这个
    时间安排下一批板子就全乱了。
    ⇒ 唯一的事实来源是**拥有这段时长逻辑的那个测试类**自己
      (`TestCase.expected_seconds`)⇒ `server/eta.py` 只**问**它们。

**为什么「算不出来」必须明说**:
    WiFi / 网口 / 风扇 的时长由驱动和环境决定, 算不出来 ⇒ 返回里单列
    `unknown` ⇒ 界面照实说「这几项的时长看设备」。
    ⚠️ **不许编一个数字糊上去** —— 「显示一个编出来的秒数比不显示更糟」
    (server/tests/base.py 里的原话)⇒ 本测试把这条钉住。

跑法: .venv/bin/python -m tests.test_eta
"""
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import db as DB
from server import eta
from server.db import Database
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


# ──────────────────────── ① 每一项的秒数问对了 ────────────────────────


def case_item_estimates():
    section("【1】每一项的秒数 = 那个测试项自己算的(前端一个公式都不许抄)")
    # CPU: 次数 × 每轮时长
    r = eta.estimate(["cpu"], {"cpu": {"enabled": True, "times": 2, "duration_sec": 60}})
    check(r["total_sec"] == 120, "CPU 跑 2 轮 × 60s = 120s", r)

    # USB: 也是 次数 × 每轮时长(但**语义跟 CPU 不同**, 所以必须问它自己)
    r = eta.estimate(["usb"], {"usb": {"enabled": True, "times": 3, "duration_sec": 18}})
    check(r["total_sec"] == 54, "USB 跑 3 轮 × 18s = 54s", r)

    # eMMC / TF 卡: duration_sec 是**每个阶段**的时长 ⇒ 一轮 = ×2
    r = eta.estimate(["emmc"], {"emmc": {"enabled": True, "times": 1, "duration_sec": 30}})
    check(r["total_sec"] == 60, "eMMC 一轮 = 写 30s + 读 30s = 60s(不是 30)", r)
    r = eta.estimate(["tfcard"], {"tfcard": {"enabled": True, "times": 2, "duration_sec": 30}})
    check(r["total_sec"] == 120, "TF 卡 2 轮 = 2 × 60s = 120s", r)

    # 内存: 用的是 timeout_sec(超时上限), **不是** duration_sec
    r = eta.estimate(["memory"], {"memory": {"enabled": True, "times": 2, "timeout_sec": 60}})
    check(r["total_sec"] == 120, "内存 2 轮 × 60s = 120s", r)

    # GPU: 公式里有「场景数」这种内部常量 ⇒ 不写死数字, 只验「有值且 > 0」
    r = eta.estimate(["gpu"], {"gpu": {"enabled": True, "rounds": 1, "scene_sec": 3}})
    check(r["total_sec"] > 0, "GPU 估得出一个正数", r)

    # HDMI: 只有**开了断开→恢复那一轮**才算得出来
    r = eta.estimate(["hdmi"], {"hdmi": {"enabled": True}})
    check(r["total_sec"] == 0 and r["unknown"] == ["hdmi"],
          "HDMI 没开那一轮 ⇒ 算不出来(不许编)", r)
    r = eta.estimate(["hdmi"], {"hdmi": {"enabled": True, "replug_check": True}})
    check(r["total_sec"] > 0 and not r["unknown"],
          "HDMI 开了那一轮 ⇒ 估得出来", r)


def case_unknown_items():
    section("【2】算不出来的项: 明说算不出来, 不编数字")
    r = eta.estimate(["cpu", "wifi", "ethernet", "fan"],
                     {"cpu": {"enabled": True, "times": 1, "duration_sec": 60}})
    check(r["total_sec"] == 60, "总秒数只算估得出来的那几项", r)
    check(sorted(r["unknown"]) == ["ethernet", "fan", "wifi"],
          "算不出来的那几项被点名了", r["unknown"])
    check(r["known_count"] == 1 and r["count"] == 4,
          "几项估得出 / 一共几项, 说清楚了", r)
    for it in r["items"]:
        if it["name"] == "wifi":
            check(it["sec"] is None, "wifi 那项的秒数是 None(不是 0, 也不是猜的)", it)


def case_bogus_name():
    section("【3】不认识的项名不许把整个估算搞崩")
    r = eta.estimate(["cpu", "压根没这个项"], {"cpu": {"enabled": True, "duration_sec": 30}})
    check(r["total_sec"] == 30, "认识的项照常估出来", r)
    check("压根没这个项" in r["unknown"], "不认识的项进 unknown(不抛异常)", r)


def case_empty():
    section("【4】一项都没选 ⇒ 没有「这一轮」可言")
    r = eta.estimate([], {})
    check(r["total_sec"] == 0 and r["count"] == 0, "空的输入给出空的结论", r)
    r = eta.estimate(["cpu"], {})
    check(r["total_sec"] > 0, "没给配置 ⇒ 用这一项自己的默认值", r)


# ──────────────────────── ② 历史列表带出「测试人员」 ────────────────────────


async def case_operator_column():
    section("【5】历史列表带出「测试人员」(原来只在展开详情里才有)")
    await Database.create_run({}, {"sn": "SN-ETA-1", "operator": "张三"})
    await Database.create_run({}, {"sn": "SN-ETA-2"})
    rows = await Database.list_runs(50)
    by_sn = {r["sn"]: r for r in rows}
    check("SN-ETA-1" in by_sn, "刚写的那一轮在列表里", list(by_sn.keys()))
    check(by_sn.get("SN-ETA-1", {}).get("operator") == "张三",
          "「测试人员」带出来了(归档的人第一眼要看的就是谁测的)",
          by_sn.get("SN-ETA-1"))
    check(by_sn.get("SN-ETA-2", {}).get("operator") == "",
          "没记人员的那一轮 ⇒ 空字符串(不是 None, 免得前端判空判出两套)",
          by_sn.get("SN-ETA-2"))
    # 详情里本来就有 ⇒ 两处**同一个来源**, 不许一个有一个没有
    detail = await Database.get_run(by_sn["SN-ETA-1"]["id"])
    check(detail.get("operator") == "张三",
          "详情里的「测试人员」跟列表里的是同一个值", detail.get("operator"))


# ──────────────────────── ③ 接口本身 ────────────────────────


def case_endpoint_shape():
    section("【6】接口 /api/tests/eta")
    import inspect
    from server import main as main_mod
    src = inspect.getsource(main_mod)
    check('"/api/tests/eta"' in src, "接口在 main.py 里")
    check("eta.estimate(" in src, "接口真的去问 server/eta.py(不是自己算一遍)")
    # ⚠️ **不许自己写公式** —— 那个公式在测试项自己身上
    check("total_sec =" not in src.split('"/api/tests/eta"')[1][:1200],
          "接口里没有一个自己算的公式(抄一份必然漏一处)")


async def case_endpoint_calls():
    section("【7】接口真的能答(直接调它, 不只是看源码)")
    from server import main as main_mod

    # 只勾了 cpu(2 轮 × 60s) 和 usb(3 轮 × 18s) ⇒ 120 + 54 = 174
    req = main_mod.EtaRequest(tests={
        "cpu": {"enabled": True, "times": 2, "duration_sec": 60},
        "usb": {"enabled": True, "times": 3, "duration_sec": 18},
        "wifi": {"enabled": False},
    })
    data = await main_mod.tests_eta(req)
    check(data["total_sec"] == 174, "接口给的总数对", data)
    check("wifi" not in (data["unknown"] or []),
          "**没勾的项不算进去**(也不该被当成「算不出来」)", data["unknown"])
    check(data["count"] == 2 and data["known_count"] == 2,
          "只算勾上的那几项", data)

    # 一个都不勾 ⇒ 空
    data = await main_mod.tests_eta(main_mod.EtaRequest(tests={"cpu": {"enabled": False}}))
    check(data["count"] == 0 and data["total_sec"] == 0, "没勾就是没有", data)


async def main():
    tmp = mkdtemp(prefix="aging_eta_")
    DB.DB_PATH = __import__("pathlib").Path(tmp) / "history.db"
    await Database.init()

    case_item_estimates()
    case_unknown_items()
    case_bogus_name()
    case_empty()
    await case_operator_column()
    case_endpoint_shape()
    await case_endpoint_calls()

    print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
    for f in FAILS:
        print("  ✗ " + f)
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

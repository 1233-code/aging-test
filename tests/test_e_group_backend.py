"""回归测试: 2026-11-16 全项目复查的 **E/F 组「后端 + 脚本」那几条**。

这一份只覆盖**后端和 shell 脚本**那几项(界面那几项在
`tests/test_frontend_action_errors.js` 里):

  ① **F: 超时值不许直接 `int()`** —— `int(0.5)` = **0** ⇒ `ping -W 0` =
     **永远等下去**(ping 的 -W 0 就是「不超时」)⇒ 那一项会**挂住整轮
     测试**, 工人看到界面卡死, 只能拔盘。同类还有 `int("abc")` 直接把
     整个测试项炸掉(ValueError)。
     ⇒ 新增 `server/tests/_tools.py::timeout_sec(value, default, lo=)`:
     **下限 1 秒**、非法值回落 default、取整**四舍五入**不截断。
     ⇒ 网口项的两个超时(ping 的 -W、udhcpc 的 timeout)都改用它。

  ② **F: 风扇「还原电平」不许说假话** —— 原来不管写成功没成功, 都写
     `restored_level = initial` ⇒ 风扇还转着(GPIO 停在高电平), 指标却说
     「已还原成起始值」⇒ 报告上写的是「还原了」, 实际上**风扇还在转**
     ⇒ 下一轮的起始状态跟上一轮不一样 ⇒ 测出来的结论不可比。
     ⇒ 写成功才写 `restored_level`; 失败写 `restore_failed=true` +
     `restored_level = None`。

  ③ **F: 打包/校验脚本要 `set -o pipefail`** —— 没有它, 管道的退出码只看
     **最后一段**, 前面几段失败会被静默吞掉 ⇒ 「校验通过」但包里其实缺
     东西(出货前最后一道闸失效)。
     ⇒ `build_deb.sh` / `build_usb_image.sh` / `verify_deb.sh` 三个都要有。

  ④ **F: `check_service.sh` 不许把端口写死 + 不许让本机请求走代理** ——
     端口写死 8000 时, 工位上服务跑在别的端口 ⇒ 报「服务不健康」而服务
     好好的; `http_proxy` 配着时 `curl localhost` 会被**交给代理** ⇒ 代理
     不认识本机 ⇒ 同样报「服务不健康」。
     ⇒ 端口取 `PORT` 环境变量(默认 8000); 探健康用 `--noproxy '*'` +
     `127.0.0.1`; 没装 curl 的机器上退回 python 探针。

**不碰真硬件、不碰产线资源**: GPIO 的读写换成假的; 脚本只**读文件内容**
做静态检查(不执行打包脚本 —— 那要点名授权)。

跑法: .venv/bin/python -m tests.test_e_group_backend
"""
import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.tests import _tools as T              # noqa: E402
from server.tests import fan as F                 # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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


def read(rel):
    with open(os.path.join(HERE, rel), encoding="utf-8") as f:
        return f.read()


# ══════════════════════════════════════════════════════════════════════
section("【1】F: timeout_sec —— 超时秒数的唯一口径(下限 1 秒 + 非法值回落)")
# ══════════════════════════════════════════════════════════════════════
check(T.timeout_sec(0.5) == 1,
      "0.5 秒 → 1 秒(不是 0!)", T.timeout_sec(0.5))
check(T.timeout_sec(0) == 2,
      "0 → 回落默认值 2(0 = 永远等下去, 最危险的那个)", T.timeout_sec(0))
check(T.timeout_sec(-5) == 2,
      "负数 → 回落默认值 2", T.timeout_sec(-5))
check(T.timeout_sec("abc") == 2,
      "非数字 → 回落默认值 2(不抛 ValueError 把整个测试项炸掉)",
      T.timeout_sec("abc"))
check(T.timeout_sec(None) == 2,
      "None → 回落默认值 2", T.timeout_sec(None))
check(T.timeout_sec(float("nan")) == 2,
      "NaN → 回落默认值 2", T.timeout_sec(float("nan")))
check(T.timeout_sec(float("inf")) == 2,
      "inf → 回落默认值 2", T.timeout_sec(float("inf")))
check(T.timeout_sec(2) == 2, "整数 2 → 2", T.timeout_sec(2))
check(T.timeout_sec(10.5) == 11,
      "10.5 → 11(四舍五入, 不截断)", T.timeout_sec(10.5))
check(T.timeout_sec(1) == 1, "1 秒 → 1", T.timeout_sec(1))
check(T.timeout_sec(0.1, lo=1) == 1,
      "lo=1 时 0.1 秒 → 1(下限生效)", T.timeout_sec(0.1, lo=1))
check(T.timeout_sec(3, 2, lo=1) == 3, "合法值不受 default 影响",
      T.timeout_sec(3, 2, lo=1))
# 关键: **任何输入都不得返回 0** —— 0 = 永远等下去
bad_zeros = []
for v in (0, 0.5, 0.1, -1, "abc", None, float("nan"), float("inf"), "", "0"):
    for lo in (1, 0):
        r = T.timeout_sec(v, 2, lo=lo)
        if lo == 1 and r < 1:
            bad_zeros.append((v, r))
check(not bad_zeros, "任何输入在 lo=1 时都不返回 0(0 = 永远等下去)", bad_zeros)

# ══════════════════════════════════════════════════════════════════════
section("【2】F: 网口项的两个超时都走 timeout_sec(不许再直接 int())")
# ══════════════════════════════════════════════════════════════════════
eth_src = read("server/tests/ethernet.py")
check("timeout_sec" in eth_src, "网口项引了 timeout_sec")
check('timeout_sec(eth_cfg.get("ping_timeout_sec", 2), 2, lo=1)' in eth_src,
      "ping 的 -W 用 timeout_sec(下限 1 秒)")
check('timeout_sec(eth_cfg.get("dhcp_timeout_sec", 10), 10, lo=1)' in eth_src,
      "udhcpc 的 timeout 用 timeout_sec(下限 1 秒)")
# 不许再有「直接 int(某个 timeout 配置)」的写法
import re                                              # noqa: E402
bad_int = re.findall(r"int\([^)]*timeout[^)]*\)", eth_src)
check(not bad_int,
      "网口项里没有「直接 int(timeout)」的老写法(会被截成 0)",
      bad_int)

# ══════════════════════════════════════════════════════════════════════
section("【3】F: 风扇还原电平失败 ⇒ 指标不许说「已还原」")


class FakeCtx:
    def __init__(self, config, test_config):
        self.config = config
        self.test_config = test_config
        self.logs = []

    async def on_log(self, line):
        self.logs.append(line)

    async def on_progress(self, pct, msg):
        pass

    async def on_metric(self, k, v):
        pass

    async def is_cancelled(self):
        return False


class FakeGpio:
    """假的 GPIO —— 写成功前 `fail_writes_from` 次, 之后全失败。

    `fail_writes_from=None` ⇒ 一直成功(正常那一条路)。
    """

    def __init__(self, fail_writes_from=None):
        self.level = 0
        self.n = 0
        self.fail_writes_from = fail_writes_from
        self.writes = []

    def read(self, path):
        return self.level

    def write(self, path, level):
        self.n += 1
        if (self.fail_writes_from is not None
                and self.n >= self.fail_writes_from):
            return False
        self.writes.append(level)
        self.level = level
        return True


async def run_fan(gpio, cycles=1):
    old_read, old_write = F._read_level, F._write_level
    F._read_level = gpio.read
    F._write_level = gpio.write
    try:
        with tempfile.NamedTemporaryFile(prefix="fake_pi5_",
                                         delete=True) as tf:
            path = tf.name
            ctx = FakeCtx(
                config={"fan": {
                    "procfs_path": path,
                    "drive": True,
                    "active_level": "high",
                    "drive_settle_sec": 0.01,
                    "sample_gap_sec": 0.01,
                }},
                test_config={"cycles": cycles},
            )
            r = await F.FanTest().run(ctx)
        return r, ctx
    finally:
        F._read_level, F._write_level = old_read, old_write


async def case_fan_restore():
    # 正常: 还原成功 ⇒ restored_level = 起始值, 没有 restore_failed
    gpio = FakeGpio()
    r, ctx = await run_fan(gpio, cycles=1)
    check(r.metrics.get("restored_level") == 0,
          "还原成功 ⇒ restored_level = 起始电平 0", r.metrics.get("restored_level"))
    check(not r.metrics.get("restore_failed"),
          "还原成功 ⇒ 没有 restore_failed 标记", r.metrics.get("restore_failed"))

    # 还原失败: 前面几相写得进去, **最后一次(还原那次)写失败**
    gpio2 = FakeGpio(fail_writes_from=3)
    r2, ctx2 = await run_fan(gpio2, cycles=1)
    check(r2.metrics.get("restored_level") is None,
          "还原失败 ⇒ restored_level 是 None(不许说假话「已还原」)",
          r2.metrics.get("restored_level"))
    check(r2.metrics.get("restore_failed") is True,
          "还原失败 ⇒ restore_failed = True", r2.metrics.get("restore_failed"))
    check(any("还原" in l and ("失败" in l or "⚠" in l) for l in ctx2.logs),
          "还原失败在日志里留了一行(让人知道风扇可能还在转)", ctx2.logs[-3:])
    # 收尾不许把原来的异常盖掉 ⇒ 状态还是原来那个(不是崩掉)
    check(r2.status in ("passed", "error", "failed", "skipped"),
          "还原失败不会把这一项的状态搞成异常值", r2.status)


asyncio.run(case_fan_restore())

# ══════════════════════════════════════════════════════════════════════
section("【4】F: 打包/校验脚本要 set -o pipefail")
# ══════════════════════════════════════════════════════════════════════
for rel in ("scripts/build_deb.sh", "scripts/build_usb_image.sh",
            "scripts/verify_deb.sh"):
    src = read(rel)
    # ⚠️ **按「行」查**, 不按「文件里有没有这个字符串」查 ——
    #   注释里写着「加上 pipefail」也算有那个字符串 ⇒ 把那行注释掉
    #   这个测试照样是绿的 ⇒ 变异根本没被守住。
    #   ⇒ 只认「这一行就是 `set -o pipefail`」。
    lines = [l.strip() for l in src.splitlines()]
    check("set -o pipefail" in lines,
          f"{rel} 有一行就是 set -o pipefail(管道的退出码不能只看最后一段)")

# ══════════════════════════════════════════════════════════════════════
section("【5】F: check_service.sh —— 端口取 PORT + 探健康禁代理")
# ══════════════════════════════════════════════════════════════════════
cs = read("scripts/check_service.sh")
cs_lines = [l.strip() for l in cs.splitlines()]
check("PORT=${PORT:-8000}" in cs_lines,
      "端口取 PORT 环境变量(默认 8000), 不许写死")
# ⚠️ 同样**按行查** —— 注释里写着 `--noproxy` 不算数, 得是**真命令**。
curl_lines = [l for l in cs_lines if l.startswith("curl ")]
check(len(curl_lines) == 1 and "--noproxy" in curl_lines[0],
      "curl 探健康那条命令里带 --noproxy(本机请求别交给代理)", curl_lines)
base_lines = [l for l in cs_lines if l.startswith("BASE=")]
check(len(base_lines) == 1 and "127.0.0.1" in base_lines[0],
      "健康检查的地址是 127.0.0.1(不用 localhost —— localhost 可能解析成 ::1)",
      base_lines)
check(len(base_lines) == 1 and "$PORT" in base_lines[0],
      "健康检查的地址里带的是那个端口", base_lines)
check("ProxyHandler({})" in cs,
      "没装 curl 的机器上, python 探针也显式绕开代理")
check("/api/health" in cs, "探的是 /api/health")

print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
sys.exit(0 if not FAILS else 1)

"""回归测试: 设备身份 = **SN**(§8.2.6 / §21.2)。

⚠️ **为什么现在才补这个**: `server/identity.py` 的 SN 提取**一直有**,
   但**至今没有专门的回归测试**(`tests/` 里搜不到 `snum=`)⇒
   那个模块是**裸奔**的 —— 改坏了没人知道。
   ⚠️ **SN 就是设备身份**(D6/D20): 上传的幂等键 = `(sn, run_id)` ⇒
   SN 提错 ⇒ 两台设备的报告会**互相覆盖**(出货证据没了)。
   ⇒ **这些用例全是「已经在代码里就有的行为」** —— 这次只是**补测试守住它**,
   **不改逻辑**。

⚠️ **不许碰生产**: 这个模块只读 `/proc/cmdline` ⇒ 纯函数, 不碰任何盘。

跑法: .venv/bin/python -m tests.test_device_identity
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import identity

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


section("① SN 提取: 优先级 = snum= → androidboot.serialno=")
check(identity.extract_sn("snum=AAA androidboot.serialno=BBB") == "AAA",
      "两个源都在 ⇒ 取 **snum=**(主源)",
      identity.extract_sn("snum=AAA androidboot.serialno=BBB"))
check(identity.extract_sn("androidboot.serialno=BBB") == "BBB",
      "只有回落源 ⇒ 取 androidboot.serialno=",
      identity.extract_sn("androidboot.serialno=BBB"))
check(identity.extract_sn("snum= AAA") == identity.UNKNOWN,
      "**键和值被空格隔开 ⇒ 提不到**(内核给的是 NUL 分隔 ⇒ 现实中不会发生;"
      " 这里记下来, 免得以后有人当 bug 去改)",
      identity.extract_sn("snum= AAA"))
check(identity.extract_sn("snum= androidboot.serialno=BBB") == "BBB",
      "**snum= 是空值 ⇒ 跳过它**, 继续找下一个源",
      identity.extract_sn("snum= androidboot.serialno=BBB"))

section("② 不许命中「前缀相近的别的键」")
check(identity.extract_sn("xsnum=ZZZ") == identity.UNKNOWN,
      "xsnum= ⇒ **不许命中**(只认完整 token 前缀)",
      identity.extract_sn("xsnum=ZZZ"))
check(identity.extract_sn("mysnum=ZZZ") == identity.UNKNOWN,
      "mysnum= ⇒ 也不许命中",
      identity.extract_sn("mysnum=ZZZ"))
check(identity.extract_sn("snum=ZZZ") == "ZZZ",
      "但 snum= 本身就是完整的 token ⇒ 命中",
      identity.extract_sn("snum=ZZZ"))

section("③ 什么都没有 ⇒ 哨兵值 unknown(不是空串)")
check(identity.extract_sn("") == identity.UNKNOWN,
      "空 cmdline ⇒ unknown", identity.extract_sn(""))
check(identity.extract_sn("root=/dev/mmcblk0 rootwait") == identity.UNKNOWN,
      "没有 SN 的 cmdline ⇒ unknown",
      identity.extract_sn("root=/dev/mmcblk0 rootwait"))
check(identity.UNKNOWN == "unknown",
      "哨兵值是 'unknown' —— 它会出现在报告和文件名里 ⇒ 必须是能打印的",
      identity.UNKNOWN)
check(identity.extract_sn("snum=   ") == identity.UNKNOWN,
      "snum= 后面全是空白 ⇒ 当作没有 ⇒ unknown",
      identity.extract_sn("snum=   "))

section("④ NUL 分隔的 argv ⇒ 先归一化成空格再解析")
check(identity.extract_sn("snum=AAA\x00androidboot.serialno=BBB") == "AAA",
      "NUL 分隔 ⇒ 照样取到 snum= 的值",
      identity.extract_sn("snum=AAA\x00androidboot.serialno=BBB"))
check(identity.extract_sn("snum=AAA\x00androidboot.serialno=BBB")
      == "AAA",
      "NUL 分隔时**不许把整串当成一个值**"
      "(以前这里提出来的是 'AAA\\x00androidboot.serialno=BBB')")
check(identity.extract_sn("root=/x\x00snum=CCC") == "CCC",
      "NUL 分隔、SN 在中间 ⇒ 也取得到",
      identity.extract_sn("root=/x\x00snum=CCC"))

section("⑤ 常驻读取: 读不到也不阻断")
_saved = identity._sn
try:
    identity._sn = None
    got = identity.get_sn()
    check(isinstance(got, str) and got != "",
          "get_sn() 拿不到也**回一个字符串**(不是 None、不是空串)", got)
    check(got == identity.extract_sn(),
          "get_sn() 的值跟 extract_sn() 一致", (got, identity.extract_sn()))
finally:
    identity._sn = _saved

print("\n" + "─" * 60)
if FAILS:
    print("✗ %d 项失败 / 共 %d 项" % (len(FAILS), PASSES + len(FAILS)))
    for f in FAILS:
        print("   · " + f)
    sys.exit(1)
else:
    print("✓ 全部通过 (%d 项)" % PASSES)

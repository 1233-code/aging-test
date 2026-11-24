# 变异测试: 故意把 2026-11-16 全项目复查的 **F 组(后端 + 脚本)**那几条改坏,
# 看 `tests/test_e_group_backend.py` 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是:
#   F1 `timeout_sec`: 超时值不许直接 `int()`(`int(0.5)` = 0 ⇒ `ping -W 0`
#      = **永远等下去** ⇒ 那一项挂住整轮测试)⇒ 必须有「下限 1 秒」+
#      非法值回落 default + 四舍五入不截断;
#   F2 网口项的两个超时必须走 `timeout_sec`;
#   F3 风扇「还原电平」失败 ⇒ 指标不许说「已还原」(restored_level=None +
#      restore_failed=True);
#   F4 打包/校验脚本必须 `set -o pipefail`(不然出货前最后一道闸会静默失效);
#   F5 `check_service.sh` 必须取 PORT + 禁代理 + 127.0.0.1。
#
# ⚠️ **这些改动全部只发生在临时副本里** —— 仓库里的文件一个字都不动。
#   副本跑完就扔, 不用还原。
#
# 跑法: .venv/bin/python tests/_mutate_e_group_backend.py
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")
TEST = "tests.test_e_group_backend"

# 每个变异: (改哪个文件, from, to, 说明, 类别)
#   类别 "server" ⇒ 改 server/ 下的;  "script" ⇒ 改 scripts/ 下的。
# ⚠️ 前四个元素必须是**字面量** —— tests/_sweep_anchors.py 要静态查锚点。
MUTATIONS = [
    # ── F1: timeout_sec 的三个语义 ──
    (
        "server/tests/_tools.py",
        "    return max(int(lo), int(math.floor(v + 0.5)))",
        "    return int(v)",
        "F1 timeout_sec 退回「直接 int()」(截断 + 没有下限)"
        "(⇒ 0.5 秒变 0 秒 ⇒ `ping -W 0` = 永远等下去 ⇒ 整轮卡死)",
        "server",
    ),
    (
        "server/tests/_tools.py",
        "    if not math.isfinite(v) or v <= 0:\n"
        "        v = float(default)\n",
        "    if False:\n"
        "        v = float(default)\n",
        "F1 非法值不再回落 default(0/负数/NaN 直接落成 0)"
        "(⇒ 超时 0 = 永远等下去 ⇒ 整轮卡死)",
        "server",
    ),
    # ── F2: 网口项的两个超时 ──
    (
        "server/tests/ethernet.py",
        '        ping_timeout = timeout_sec(eth_cfg.get("ping_timeout_sec", 2), 2, lo=1)',
        '        ping_timeout = int(eth_cfg.get("ping_timeout_sec", 2))',
        "F2 网口项的 ping 超时退回直接 int()"
        "(⇒ 0.5 秒被截成 0 ⇒ ping 永远等下去 ⇒ 整轮卡死)",
        "server",
    ),
    (
        "server/tests/ethernet.py",
        '        dhcp_timeout = timeout_sec(eth_cfg.get("dhcp_timeout_sec", 10), 10, lo=1)',
        '        dhcp_timeout = int(eth_cfg.get("dhcp_timeout_sec", 10))',
        "F2 网口项的 udhcpc 超时退回直接 int()"
        "(⇒ 超时 0 = 永远等下去 ⇒ 整轮卡死)",
        "server",
    ),
    # ── F3: 风扇还原电平不许说假话 ──
    (
        "server/tests/fan.py",
        "            restored = _write_level(path, initial)",
        "            restored = True",
        "F3 风扇还原电平失败也写成「已还原」"
        "(⇒ 风扇还转着, 指标/报告却说还原了 ⇒ 下一轮起始状态跟上一轮不一样)",
        "server",
    ),
    # ── F4: 三个打包/校验脚本的 pipefail ──
    (
        "scripts/build_deb.sh",
        "set -o pipefail",
        "# set -o pipefail",
        "F4 build_deb.sh 去掉 pipefail"
        "(⇒ 管道的退出码只看最后一段 ⇒ 前几段失败被静默吞掉)",
        "script",
    ),
    (
        "scripts/build_usb_image.sh",
        "set -o pipefail",
        "# set -o pipefail",
        "F4 build_usb_image.sh 去掉 pipefail",
        "script",
    ),
    (
        "scripts/verify_deb.sh",
        "set -o pipefail",
        "# set -o pipefail",
        "F4 verify_deb.sh 去掉 pipefail"
        "(⇒ 出货前最后一道闸静默失效: 包里缺东西也照样「校验通过」)",
        "script",
    ),
    # ── F5: check_service.sh 的端口 + 代理 ──
    (
        "scripts/check_service.sh",
        "PORT=${PORT:-8000}",
        "PORT=8000",
        "F5 check_service.sh 把端口写死成 8000"
        "(⇒ 工位上服务跑在别的端口 ⇒ 报「服务不健康」而服务好好的)",
        "script",
    ),
    (
        "scripts/check_service.sh",
        "curl -s --noproxy '*' --max-time 5",
        "curl -s --max-time 5",
        "F5 check_service.sh 的 curl 不禁代理"
        "(⇒ 机器上配了 http_proxy ⇒ 本机请求交给代理 ⇒ 报「服务不健康」)",
        "script",
    ),
    (
        "scripts/check_service.sh",
        'BASE="http://127.0.0.1:$PORT"',
        'BASE="http://localhost:$PORT"',
        "F5 check_service.sh 用 localhost 而不是 127.0.0.1"
        "(⇒ localhost 可能解析成 ::1 ⇒ 服务只听 0.0.0.0 时探不到)",
        "script",
    ),
]


def build_copy(dst, rel, new_text):
    """把 server/ + tests/ + scripts/ 复制到 dst, 被变异的那个写成变异后的内容。

    每个文件**只写一次** —— 被变异的那个根本不复制进来, 直接写变异后的
    内容。全程不覆写任何已存在的文件, 所以跑完不需要还原。
    """
    src = os.path.join(REPO, "server")
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        relroot = os.path.relpath(root, src)
        outroot = os.path.join(dst, "server", relroot)
        os.makedirs(outroot, exist_ok=True)
        for fn in files:
            relfile = os.path.normpath(os.path.join(relroot, fn))
            if os.path.join("server", relfile) == rel:
                continue          # 这个下面单独写
            shutil.copy2(os.path.join(root, fn), os.path.join(outroot, fn))

    # ⚠️ **tests/ 整个复制** —— 测试模块之间有依赖(公共帮手 tests/_tmp.py
    #   等), 少复制一个就会「崩」而不是「被断言咬住」。
    tsrc = os.path.join(REPO, "tests")
    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    for fn in os.listdir(tsrc):
        if fn.endswith(".py"):
            shutil.copy2(os.path.join(tsrc, fn), os.path.join(dst, "tests", fn))

    # scripts/ 也要复制 —— 回归里有几条断言是**读脚本内容**的
    #   (pipefail / PORT / --noproxy), 不复制就没东西可读。
    ssrc = os.path.join(REPO, "scripts")
    os.makedirs(os.path.join(dst, "scripts"), exist_ok=True)
    for fn in os.listdir(ssrc):
        if fn.endswith(".sh"):
            shutil.copy2(os.path.join(ssrc, fn), os.path.join(dst, "scripts", fn))

    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))
    shutil.copytree(os.path.join(REPO, "static"), os.path.join(dst, "static"))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def main():
    root = mkdtemp(prefix="mut_egroup_")
    print(f"副本都在 {root} 下面\n")

    bad = 0
    for i, (rel, frm, to, desc, _kind) in enumerate(MUTATIONS):
        srcp = os.path.join(REPO, rel)
        with open(srcp, encoding="utf-8") as f:
            orig = f.read()
        if frm not in orig:
            print(f"\n✗ {desc}\n   → 变异点没找到(源文件变了?): {frm[:60]!r}")
            bad += 1
            continue
        if orig.count(frm) != 1:
            print(f"\n✗ {desc}\n   → 变异点**不唯一**({orig.count(frm)} 处) "
                  f"⇒ 证据不成立: {frm[:60]!r}")
            bad += 1
            continue

        work = os.path.join(root, f"m{i:02d}")
        os.makedirs(work, exist_ok=True)
        build_copy(work, rel, orig.replace(frm, to))

        env = dict(os.environ)
        env["PYTHONPATH"] = work
        proc = subprocess.run(
            [PY, "-m", TEST],
            cwd=work, env=env, capture_output=True, text=True, timeout=600,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        fails = out.count("✗")
        if proc.returncode != 0 and fails == 0:
            print(f"\n✗ {desc}\n   → 红了, 但一个 ✗ 都没有 (exit={proc.returncode}) —— "
                  f"这是**崩了**, 不是被断言咬住的, 不算数:\n{out[-800:]}")
            bad += 1
        elif proc.returncode != 0:
            print(f"\n✓ {desc}\n   → 测试变红 (exit={proc.returncode}, "
                  f"{fails} 项失败) —— 咬得动")
        else:
            print(f"\n✗ {desc}\n   → 测试还是绿的! 这个变异没被守住")
            bad += 1

    print("\n" + ("全部变异都被抓住了 ✓" if bad == 0
                  else f"有 {bad} 个变异没被抓住 ✗"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

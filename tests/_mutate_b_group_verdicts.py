# 变异测试: 故意把 B 组(「误杀好板」那几条)的判定改坏, 看对应的回归测试
# 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-16 全项目复查里 B 组那几条(都是「**误杀好板**」):
#   B3 CPU: 工人按了「停止」且这一片冲到收手线 ⇒ 不许记成 failed「散热不合格」
#   B4 CPU: 起跑前就超温(没加压)⇒ 判 skipped(没测成), 不是 failed
#   B5 GPU: 探测工具自己崩了 ⇒ 判 skipped(没测成), 不是 error/failed
#   B6 eMMC: 「寿命读不到」不许盖掉已经测出来的真缺陷(读速不达标)
#   B7 网口: 静态兜底 + 三级 ping 全败 ⇒ 判 skipped, 不是 failed
#   B8 WiFi: `iw scan` 失败要归因(NM 托管/busy/超时)⇒ skipped, 不是 failed
#
# ⚠️ **这些改动全部只发生在临时副本里** —— 仓库里的文件一个字都不动。
#   副本跑完就扔, 不用还原。
#
# 跑法: .venv/bin/python tests/_mutate_b_group_verdicts.py
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")

# 每个变异: (文件, from, to, 说明, 跑哪个测试模块)
MUTATIONS = [
    # ── B4: 起跑前超温 ⇒ 判 skipped ──
    (
        "server/tests/cpu.py",
        '                result.status = "skipped"\n'
        '                result.metrics["skipped_reason"] = "start_temp_over_abort"\n',
        '                result.status = "failed"\n'
        '                result.metrics["skipped_reason"] = "start_temp_over_abort"\n',
        "B4 起跑前超温又判成 failed(散热不合格)"
        "(⇒ 板子是我们自己 3 秒前烤热的, 却被判去返修)",
        "tests.test_cpu_thermal_guard",
    ),
    # ── B3: 先看取消、再看温度 ──
    (
        "server/tests/cpu.py",
        '                if out["killed"] or result.status == "stopped":\n',
        '                if out["killed"] and result.status == "stopped":\n',
        "B3 「是不是被取消了」的判断被改坏(永远不成立)"
        "(⇒ 又变成先看温度: 工人按了停止 + 这一片 97℃ ⇒ 记成 failed 散热不合格)",
        "tests.test_cpu_thermal_guard",
    ),
    # ── B5: 探测工具自己崩了 ⇒ 判不了(不是「连不上」) ──
    (
        "server/tests/gpu.py",
        '        return None, (f"{detail}, {why} —— 这一项**判不了**(不是板子不合格): "\n',
        '        return False, (f"{detail}, {why} —— 这一项**判不了**(不是板子不合格): "\n',
        "B5 探测工具自己崩了又当成「连不上」"
        "(⇒ 前置不满足 ⇒ 整项 error ⇒ 轮级 failed ⇒ 坏的是工具, 罚的是板子)",
        "tests.test_gpu_probe_crash",
    ),
    # ── B6: 寿命读不到不许盖掉真缺陷 ──
    (
        "server/tests/emmc.py",
        "            if not all_passed:\n"
        "                # 已经测出真缺陷了(读速度低于阈值)⇒ **别把它换成 error**\n",
        "            if False:\n"
        "                # 已经测出真缺陷了(读速度低于阈值)⇒ **别把它换成 error**\n",
        "B6 「寿命读不到」又无条件把结论换成 error"
        "(⇒ 盖掉了「读速度低于阈值」这个真缺陷 ⇒ 好板子被送去修软件)",
        "tests.test_emmc_life_time",
    ),
    # ── B7: 静态兜底 + ping 全败 ⇒ 判 skipped ──
    (
        "server/tests/ethernet.py",
        '            result.status = "skipped"\n'
        '            result.metrics["skipped_reason"] = "static_no_egress"\n',
        '            result.status = "failed"\n'
        '            result.metrics["skipped_reason"] = "static_no_egress"\n',
        "B7 静态兜底 + 三级 ping 全败又判成 failed"
        "(⇒ 兜底方式本身的毛病算到板子头上 ⇒ 冤枉好板子)",
        "tests.test_ethernet_static_fallback",
    ),
    # ── B8: 扫描失败要归因 ──
    (
        "server/tests/wifi.py",
        "            if radio_busy_err or timed_out or nm_managed:\n",
        "            if radio_busy_err or timed_out:\n",
        "B8 归因里把「NM 托管」这一条去掉"
        "(⇒ NM 托管的接口扫描失败 ⇒ 判 failed ⇒ 板子被冤枉)",
        "tests.test_wifi_radio_cycle",
    ),
    (
        "server/tests/wifi.py",
        "            if radio_busy_err or timed_out or nm_managed:\n",
        "            if False:\n",
        "B8 整个归因被摘掉 ⇒ `iw scan` 任何非 0 退出码一律 failed"
        "(⇒ `Device or resource busy (-16)` ⇒ 每轮都误杀好板子)",
        "tests.test_wifi_radio_cycle",
    ),
]


def build_copy(dst, rel, new_text):
    """把 server/ + tests/ 复制到 dst, 被变异的那个写成变异后的内容。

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

    # ⚠️ **tests/ 整个复制** —— 测试模块之间有依赖(测试套件的公共帮手
    #   tests/_tmp.py 等), 少复制一个就会「崩」而不是「被断言咬住」。
    tsrc = os.path.join(REPO, "tests")
    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    for fn in os.listdir(tsrc):
        if fn.endswith(".py"):
            shutil.copy2(os.path.join(tsrc, fn), os.path.join(dst, "tests", fn))
    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))
    # main.py 在 import 时就 mount static/ —— 少这一份会 RuntimeError
    shutil.copytree(os.path.join(REPO, "static"), os.path.join(dst, "static"))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def main():
    root = mkdtemp(prefix="mut_bgroup_")
    print(f"副本都在 {root} 下面\n")

    bad = 0
    for i, (rel, frm, to, desc, module) in enumerate(MUTATIONS):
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
            [PY, "-m", module],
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

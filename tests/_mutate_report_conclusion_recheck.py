# 变异测试: 故意把「报告结论复核」和「报告上不许有星号」改坏, 看
# tests/test_report_conclusion_recheck.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-16 复查出来的两个洞:
#   ① 整轮状态是**跑完那一刻**算的, 后来逐项结果变了(重测合并/手工重导)
#      ⇒ 报告顶上写「整体通过」而下面有红的 ⇒ 纸上自己打架;
#      ⇒ 修法: 按逐项结果用**同一个** decide_run_status 重算, 只往严改;
#   ② 报告是 HTML **不跑 markdown** ⇒ 我们自己写的说明里的 `**强调**`
#      在纸面上就是**两颗星号**。
#
# ⚠️ **这些改动全部只发生在临时副本里** —— 仓库里的文件一个字都不动。
#   副本跑完就扔, 不用还原。
#
# 跑法: .venv/bin/python tests/_mutate_report_conclusion_recheck.py
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")

# 每个变异: (文件, from, to, 说明)
MUTATIONS = [
    # ── ① 复核这一步被摘掉(回到「只信库里那个状态」) ──
    (
        "server/report.py",
        "    stored = ((run or {}).get(\"status\") or \"\").strip()\n"
        "    if not results:\n"
        "        return stored\n",
        "    stored = ((run or {}).get(\"status\") or \"\").strip()\n"
        "    return stored\n",
        "复核这一步被摘掉"
        "(⇒ 库里写 passed 就是 passed ⇒ 逐项有红的也照样写「整体通过」)",
    ),
    # ── ② 复核**往松的一边也改**(failed 被改成 passed) ──
    (
        "server/report.py",
        "    if _STATUS_SEVERITY.get(recomputed, -1) > _STATUS_SEVERITY.get(stored, -1):\n"
        "        return recomputed\n"
        "    return stored\n",
        "    return recomputed\n",
        "复核**往松的一边也改**"
        "(⇒ 库里 failed 而重算 passed 时, 报告把失败改成「通过」"
        "⇒ 静默的假通过)",
    ),
    # ── ③ 「有未测项」不升级成 partial ──
    (
        "server/report.py",
        "    \"partial\": 2,\n",
        "    \"partial\": 1,\n",
        "「有未测项」(partial)的严重程度跟 passed 一样"
        "(⇒ 2026-11-13 用户提的那条「有未测项就不许写整体通过」又破了)",
    ),
    # ── ④ 复核出来的状态**没有**用到报告里(只算不用) ──
    (
        "server/report.py",
        "    if run_status != stored_status:\n"
        "        print(f\"[report] ⚠ 整轮状态跟逐项结果对不上: 库里「{stored_status}」\"\n"
        "              f\"⇒ 报告按「{run_status}」印(只往严的一边改)\", flush=True)\n"
        "        run = dict(run)\n"
        "        run[\"status\"] = run_status\n",
        "    if run_status != stored_status:\n"
        "        print(f\"[report] ⚠ 整轮状态跟逐项结果对不上: 库里「{stored_status}」\"\n"
        "              f\"⇒ 报告按「{run_status}」印(只往严的一边改)\", flush=True)\n",
        "复核出来的状态**没真的用**到报告上"
        "(⇒ 日志里说了「按 failed 印」, 纸上还是写着 passed)",
    ),
    # ── ⑤ 时钟横幅不再去星号 ──
    (
        "server/report.py",
        "        clock_skew=_plain(clock_skew),\n",
        "        clock_skew=clock_skew,\n",
        "时钟横幅不再去 markdown 星号"
        "(⇒ 纸面上印着「但**不能当准点用**」两颗星号)",
    ),
    # ── ⑥ 内核日志那段说明又带上了星号 ──
    (
        "server/boot_evidence.py",
        '                "上一次启动的日志里有完整的关机序列 ⇒ 板子是被软件重启的"\n',
        '                "上一次启动的日志里有**完整的关机序列** ⇒ 板子是**被软件重启**的"\n',
        "「软重启」的说明又带上了 markdown 星号(纸面上是两颗星号)",
    ),
    # ── ⑦ 时钟旁挂文件又写上了星号 ──
    (
        "server/clock.py",
        '            "※ 归档顺序可信(时间戳单调不减), 但不能当准点用。\\n",\n',
        '            "※ 归档顺序可信(时间戳单调不减), 但**不能当准点用**。\\n",\n',
        "时钟旁挂文件又写上了 markdown 星号(它会原样印在报告上)",
    ),
]


def build_copy(dst, rel, new_text):
    """把 server/ + 测试文件复制到 dst, 被变异的那个写成变异后的内容。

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

    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    for fn in ("test_report_conclusion_recheck.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", fn),
                     os.path.join(dst, "tests", fn))
    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))
    shutil.copytree(os.path.join(REPO, "static"),
                    os.path.join(dst, "static"))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def main():
    root = mkdtemp(prefix="mut_report_recheck_")
    print(f"副本都在 {root} 下面\n")

    bad = 0
    for i, (rel, frm, to, desc) in enumerate(MUTATIONS):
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
            [PY, "-m", "tests.test_report_conclusion_recheck"],
            cwd=work, env=env, capture_output=True, text=True, timeout=300,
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

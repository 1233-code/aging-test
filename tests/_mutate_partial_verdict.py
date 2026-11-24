# 变异测试: 故意把「有未测项 ⇒ 不许判整体通过」这条规矩改坏, 看
# tests/test_partial_verdict.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-13 用户提的规矩:
#   ① 有未测项 ⇒ 轮级判 `partial`, **不许**判 `passed`
#      (「已测的项都过了」≠「所有项目都测过了」);
#   ② 但也**不许**判 `failed` —— 跳过多半是环境原因, 不是板子的锅
#      (误杀好板比漏判边缘板更贵);
#   ③ 严重程度排序: failed → stopped → partial → passed;
#   ④ 报告和界面上, partial 的说法里**不许**出现「整体通过」;
#   ⑤ partial 的颜色**不许**是绿色(绿色 = 「全过」的颜色, 工人一眼扫过去
#      就当成了「全都测过了」)。
#
# ⚠️ **这些改动全部只发生在临时副本里** —— 仓库里的文件一个字都不动。
#   副本跑完就扔, 不用还原。
#
# 跑法: .venv/bin/python tests/_mutate_partial_verdict.py
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")

# 每个变异: (文件, from, to, 说明, 跑哪个测试)。
MUTATIONS = [
    (
        "server/db.py",
        "    if (summary.get(\"skipped\", 0) or 0) > 0:\n"
        "        # ⚠️ **有未测项 ⇒ 整轮不能叫「整体通过」**(2026-11-13 用户提的):\n"
        "        #    「测过的都过了」≠「所有项目都测过了」—— 收货的人只看结论那一句。\n"
        "        return \"partial\"\n",
        "",
        "有未测项也不降级(整轮还是判 passed)"
        "(⇒ 「9 项测过都过了 + 2 项压根没测」又变成「整体通过」—— "
        "收货的人以为所有项目都测过了)",
        "py",
    ),
    (
        "server/db.py",
        "    if (summary.get(\"skipped\", 0) or 0) > 0:\n",
        "    if (summary.get(\"skipped\", 0) or 0) > 100:\n",
        "未测项要多到 100 个才降级(实际上永远不触发)",
        "py",
    ),
    (
        "server/db.py",
        "    if failed or error:\n        return \"failed\"\n",
        "    if False:\n        return \"failed\"\n",
        "有失败项也不判 failed(被「有未测项」盖住)",
        "py",
    ),
    (
        "server/db.py",
        "    if not_run > 0 or aborted > 0:\n        return \"stopped\"\n",
        "    if False:\n        return \"stopped\"\n",
        "中止/没跑到也不判 stopped(工人按了停止也算「有未测项」)",
        "py",
    ),
    (
        "server/report.py",
        '    "partial": "⚠ 有未测项 —— 已测的项都通过了, 但不能说所有项目都测过了;"\n'
        '               "需重测这些未测项",\n',
        "",
        "结论表里没有 partial 这一条(报告上只印一个英文词)",
        "py",
    ),
    (
        "server/report.py",
        '    "partial": "⚠ 有未测项 —— 已测的项都通过了, 但不能说所有项目都测过了;"\n'
        '               "需重测这些未测项",\n',
        '    "partial": "✅ 整体通过",\n',
        "partial 的结论写成「整体通过」(⇒ 又回到误导人的那句话)",
        "py",
    ),
    (
        "server/report.py",
        '               "需重测这些未测项",\n',
        '               "需人工确认未测项是否放行",\n',
        "partial 的结论又改回「需人工确认是否放行」"
        "(⇒ 工人没有放行的权限, 他能做的就是**再测一遍** —— 2026-11-13 用户改的)",
        "py",
    ),
    (
        "server/templates/report.html.j2",
        "请重测这些未测项",
        "请人工确认这些未测项是否放行",
        "报告顶上那句话又改回「请人工确认是否放行」",
        "py",
    ),
    (
        "static/app.js",
        "            partial: '有未测项 —— 请重测这些未测项',\n",
        "            partial: '有未测项(不是所有项目都测过了)',\n",
        "界面上的大结论块不再指向「重测」",
        "py",
    ),
    (
        "server/templates/report.html.j2",
        '{% if run.status == "partial" %}\n',
        '{% if false %}\n',
        "报告顶上不再有「有未测项」那条横幅",
        "py",
    ),
    (
        "server/templates/report.html.j2",
        ".st-partial   { background: #ef6c00; }\n",
        ".st-partial   { background: #2e7d32; }\n",
        "partial 的色块改成绿色(绿色 = 「全过」的颜色, 工人一眼就略过了)",
        "py",
    ),
    (
        "static/app.js",
        "            partial: '有未测项 —— 请重测这些未测项',\n",
        "            partial: '整体通过',\n",
        "界面上的大结论块又写「整体通过」",
        "py",
    ),
    (
        "static/style.css",
        ".summary-status.partial { background: #fff3e0; color: #ef6c00; }\n",
        ".summary-status.partial { background: #e8f5e9; color: #2e7d32; }\n",
        "界面上的 partial 块改成绿色",
        "py",
    ),
    # ── 2026-11-13: 「请重测」这个信号要**一眼看得见** ──
    (
        "static/index.html",
        '                    <div class="untested-banner" v-if="notTestedItems.length">\n',
        '                    <div class="env-banner warn" v-if="notTestedItems.length">\n',
        "界面上那块未测卡片退回成**一行小字**(⇒ 又变成「扫一眼就略过」)",
        "py",
    ),
    (
        "static/index.html",
        "                        <div class=\"untested-banner-names\">{{ notTestedText }}</div>\n",
        "",
        "卡片里不再单独列出**哪几项**没测(工人只知道有几项, 不知道补哪几项)",
        "py",
    ),
    (
        "static/index.html",
        '                                <span class="row-tag-untested"\n',
        '                                <span class="row-tag-untested-removed"\n',
        "逐项的「未测」牌被摘了(只剩一个颜色图标 ⇒ 扫过去太快)",
        "py",
    ),
    (
        "static/style.css",
        "    background: #ef6c00;\n    color: #fff;\n    font-size: 12px;\n    font-weight: 600;\n    vertical-align: middle;\n}",
        "    background: #2e7d32;\n    color: #fff;\n    font-size: 12px;\n    font-weight: 600;\n    vertical-align: middle;\n}",
        "「未测」牌改成绿色(绿色 = 「过了」的颜色, 工人一眼就略过了)",
        "py",
    ),
    (
        "server/templates/report.html.j2",
        '    <div class="untested-names">\n',
        '    <div class="untested-names-removed">\n',
        "报告横幅里不再单独列出「没测的项目」",
        "py",
    ),
    (
        "server/templates/report.html.j2",
        '                            <span class="untested-tag">未测</span>\n',
        "",
        "报告逐项段里不再打「未测」牌",
        "py",
    ),
]


def build_copy(dst, rel, new_text):
    """把 server/ + static/ + config.yaml + 测试文件复制到 dst, 并把 rel 写成 new_text。

    每个文件**只写一次** —— 被变异的那个根本不复制进来, 直接写变异后的
    内容。全程不覆写任何已存在的文件, 所以跑完不需要还原。
    """
    for top in ("server", "static"):
        src = os.path.join(REPO, top)
        for root, dirs, files in os.walk(src):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            relroot = os.path.relpath(root, src)
            outroot = os.path.join(dst, top, relroot)
            os.makedirs(outroot, exist_ok=True)
            for fn in files:
                relfile = os.path.normpath(os.path.join(relroot, fn))
                if os.path.join(top, relfile) == rel:
                    continue          # 这个下面单独写
                shutil.copy2(os.path.join(root, fn), os.path.join(outroot, fn))

    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))
    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    # ⚠️ **必须把测试依赖的模块一起复制** —— 少了 `tests/_tmp.py`,
    #    变异跑起来直接 ImportError ⇒ 一条都验不到(2026-11-09 踩过)。
    for fn in ("test_partial_verdict.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", fn),
                     os.path.join(dst, "tests", fn))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def run_one(work, kind):
    env = dict(os.environ)
    env["PYTHONPATH"] = work
    cmd = [PY, "-m", "tests.test_partial_verdict"]
    proc = subprocess.run(
        cmd, cwd=work, env=env, capture_output=True, text=True, timeout=300,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    root = mkdtemp(prefix="mut_partial_")
    print(f"副本都在 {root} 下面\n")

    bad = 0
    for i, (rel, frm, to, desc, kind) in enumerate(MUTATIONS):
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

        code, out = run_one(work, kind)
        fails = out.count("✗")
        if code != 0 and fails == 0:
            # ⚠️ **红了但一个 ✗ 都没有** —— 那多半不是断言把它咬住的, 而是
            #   测试自己崩了(语法错/导入错/异常)。这不算「咬得动」。
            print(f"\n✗ {desc}\n   → 红了, 但一个 ✗ 都没有 (exit={code}) —— "
                  f"这是**崩了**, 不是被断言咬住的, 不算数:\n{out[-800:]}")
            bad += 1
        elif code != 0:
            print(f"\n✓ {desc}\n   → 测试变红 (exit={code}, {fails} 项失败) —— 咬得动")
        else:
            print(f"\n✗ {desc}\n   → 测试还是绿的! 这个变异没被守住")
            bad += 1

    print("\n" + ("全部变异都被抓住了 ✓" if bad == 0
                  else f"有 {bad} 个变异没被抓住 ✗"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

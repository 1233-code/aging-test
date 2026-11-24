# 变异测试: 故意把「没通过 ⇒ 一眼看得见 + 点名是哪几项」这条规矩改坏, 看
# tests/test_failed_signal.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-13 用户提的规矩:
#   ① 界面顶部一块**红色卡片**「本次有 N 项未通过 —— 请检查这 N 项」
#      + **单独列出是哪几项**;
#   ② 每个没通过的项那一行打一个红色「未通过」小牌;
#   ③ 报告顶上同样一块红色横幅 + 逐项「未通过」牌;
#   ④ **红色(没通过) 与 橙色(未测) 两种颜色不许串**;
#   ⑤ failed **和** error 都要挑出来(error = 这一项没测成, 同样没过);
#   ⑥ 判定口径一个字没动。
#
# ⚠️ **这些改动全部只发生在临时副本里** —— 仓库里的文件一个字都不动。
#   副本跑完就扔, 不用还原。
#
# 跑法: .venv/bin/python tests/_mutate_failed_signal.py
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")

# 每个变异: (文件, from, to, 说明)。
MUTATIONS = [
    (
        "static/index.html",
        '                    <div class="failed-banner" v-if="notPassedItems.length">\n',
        '                    <div class="failed-banner-removed" v-if="notPassedItems.length">\n',
        "界面上那块「未通过」卡片没了(⇒ 又变成混在明细里找不到)",
    ),
    (
        "static/index.html",
        '                        <div class="failed-banner-names">{{ notPassedText }}</div>\n',
        "",
        "卡片里不再列出**是哪几项**(工人没法「挑出来检查」)",
    ),
    (
        "static/index.html",
        '                                <span class="row-tag-failed"\n',
        '                                <span class="row-tag-failed-removed"\n',
        "行内的「未通过」牌被摘了(只剩一个红色左边条 ⇒ 扫过去太快)",
    ),
    (
        "static/app.js",
        "                .filter(r => r.status === 'failed' || r.status === 'error')\n",
        "                .filter(r => r.status === 'failed')\n",
        "只挑 failed, 把 error(这一项没测成)漏掉了",
    ),
    (
        "static/style.css",
        "    background: #c62828;\n    color: #fff;\n    font-size: 12px;\n    font-weight: 600;\n    vertical-align: middle;\n}",
        "    background: #ef6c00;\n    color: #fff;\n    font-size: 12px;\n    font-weight: 600;\n    vertical-align: middle;\n}",
        "「未通过」牌改成橙色(⇒ 跟「未测」混成一种, 分不清是没过还是没测)",
    ),
    (
        "static/style.css",
        "    background: #ffebee;\n    border: 1px solid #c62828;\n",
        "    background: #fff3e0;\n    border: 1px solid #ef6c00;\n",
        "「未通过」卡片改成橙色(红色才是真故障的颜色)",
    ),
    (
        "server/report.py",
        '    failed_cases = [c for c in cases if c["status"] in ("failed", "error")]\n',
        '    failed_cases = [c for c in cases if c["status"] == "failed"]\n',
        "report.py 里 failed_cases 不收 error 了",
    ),
    (
        "server/report.py",
        "        failed_cases=failed_cases,\n",
        "",
        "failed_cases **没传进模板**(⇒ 模板里那个 for 拿不到东西, 横幅是空的)",
    ),
    (
        "server/templates/report.html.j2",
        '    <div class="failed-names">\n',
        '    <div class="failed-names-removed">\n',
        "报告横幅里不再单独列出「没通过的项目」",
    ),
    (
        "server/templates/report.html.j2",
        '                            <span class="failed-tag">未通过</span>\n',
        "",
        "报告逐项段里不再打「未通过」牌",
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
    for fn in ("test_failed_signal.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", fn),
                     os.path.join(dst, "tests", fn))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def run_one(work):
    env = dict(os.environ)
    env["PYTHONPATH"] = work
    cmd = [PY, "-m", "tests.test_failed_signal"]
    proc = subprocess.run(
        cmd, cwd=work, env=env, capture_output=True, text=True, timeout=300,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    root = mkdtemp(prefix="mut_failed_signal_")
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

        code, out = run_one(work)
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

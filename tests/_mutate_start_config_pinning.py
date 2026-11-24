# 变异测试: 故意把「工人勾的项被全局配置冲掉」放回去, 看
# tests/test_start_config_pinning.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-16 复查出来的雷:
#   `/api/test/start` 把整个 yaml 灌进配置(config.update(Config.all())),
#   而 yaml 的顶层一旦出现 `tests:` 段, 工人刚勾的那几项就被顶掉 ⇒
#   「界面上勾了 3 项, 机器上跑了整套 12 项」, 而且**静默**。
#   mini-run 那条路径早就有护栏, 整轮开跑这条路径没有 ⇒ 两条路径口径不一致。
#
# 做法: **每个变异单开一个全新目录**, 把 server/ + config.yaml + 那个测试
# 文件复制进去, 在**副本**上做一处改动, 在副本目录里跑测试。
# 被改的那个文件从头到尾**只写一次** —— 全程不覆写任何已存在的文件。
#
# 跑法: .venv/bin/python tests/_mutate_start_config_pinning.py
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")
TEST = "tests.test_start_config_pinning"

# 每个变异: (文件, from, to, 说明)。from 必须在源文件里**找得到且唯一**。
MUTATIONS = [
    (
        "server/main.py",
        '    config["tests"] = req.tests\n'
        '    config["order"] = req.order\n',
        '',
        "MAIN: 整轮开跑**不再把工人勾的 tests/order 定死** ⇒ yaml 里只要有 "
        "`tests:` 段, 工人勾的就顶掉(静默跑整套)",
    ),
    (
        "server/main.py",
        '    config["tests"] = req.tests\n'
        '    config["order"] = req.order\n',
        '    config["tests"] = Config.all().get("tests", {})\n'
        '    config["order"] = Config.all().get("order")\n',
        "MAIN: 定死的那份**取自 yaml 而不是工人这次填的** ⇒ 一样被冲掉",
    ),
    (
        "server/main.py",
        '    config["tests"] = req.tests\n'
        '    config["order"] = req.order\n',
        '    config["tests"] = req.tests\n',
        "MAIN: 只定死 tests, **order 漏了** ⇒ yaml 里的顺序会盖掉工人拖的",
    ),
    (
        "server/runner.py",
        '        config["tests"] = retest_tests_config\n',
        '',
        "RUNNER: mini-run 那条路径的护栏**被删了** ⇒ 重测轮会把整套再跑一遍",
    ),
]


def build_copy(dst, rel, new_text):
    """把 server/ + config.yaml + 那个测试文件复制到 dst。

    被变异的那个文件**只写一次** —— 根本不复制进来, 直接写变异后的内容。
    """
    src = os.path.join(REPO, "server")
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        relroot = os.path.relpath(root, src)
        outroot = (os.path.join(dst, "server") if relroot == "."
                   else os.path.join(dst, "server", relroot))
        os.makedirs(outroot, exist_ok=True)
        for fn in files:
            relfile = os.path.normpath(os.path.join(relroot, fn))
            if relfile == rel:
                continue
            shutil.copy2(os.path.join(root, fn), os.path.join(outroot, fn))

    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))
    # ⚠️ static/ **也得复制**: `server/main.py` 导入时就要挂载它
    #    (app.mount("/static", StaticFiles(...))) ⇒ 少了它, 副本里的测试
    #    直接在 import 阶段就崩了 —— 那是「崩了」, 不是「被断言咬住」,
    #    按规矩**不算数**。
    shutil.copytree(os.path.join(REPO, "static"),
                    os.path.join(dst, "static"), dirs_exist_ok=True)
    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    for extra in ("test_start_config_pinning.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", extra),
                     os.path.join(dst, "tests", extra))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def main():
    root = mkdtemp(prefix="mut_startpin_")
    print(f"副本都在 {root} 下面\n")

    bad = 0
    for i, (rel, frm, to, desc) in enumerate(MUTATIONS):
        srcp = os.path.join(REPO, rel)
        with open(srcp, encoding="utf-8") as f:
            orig = f.read()
        if orig.count(frm) != 1:
            print(f"\n✗ {desc}\n   → 锚点出现 {orig.count(frm)} 次(要恰好 1 次): "
                  f"{frm[:70]!r}")
            bad += 1
            continue

        work = os.path.join(root, f"m{i:02d}")
        os.makedirs(work, exist_ok=True)
        build_copy(work, rel, orig.replace(frm, to))

        env = dict(os.environ)
        env["PYTHONPATH"] = work
        proc = subprocess.run([PY, "-m", TEST], cwd=work, env=env,
                              capture_output=True, text=True, timeout=300)
        out = (proc.stdout or "") + (proc.stderr or "")
        fails = out.count("✗")
        if proc.returncode != 0 and fails == 0:
            print(f"\n✗ {desc}\n   → 红了, 但一个 ✗ 都没有 (exit="
                  f"{proc.returncode}) —— 这是**崩了**, 不算数:\n{out[-600:]}")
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

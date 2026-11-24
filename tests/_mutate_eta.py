# 变异测试(后端): 故意把「这一轮大概要跑多久」和「历史列表的测试人员列」
# 改坏, 看 tests/test_eta.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是:
#   ① 每一项的秒数**问那个测试项自己**(前端一个公式都不许抄);
#   ② 算不出来的项**明说算不出来**(不编一个数字糊上去);
#   ③ 估的时候**用工人当前填的那些数**(不是后端的默认值);
#   ④ 历史列表**带得出「测试人员」**。
#
# 做法: 把 server/ + config.yaml + 那两个测试文件复制一份到临时目录, 在
# **副本**上做一处改动, 在副本目录里跑测试。每个变异跑完把副本还原。
#
# ⚠️ 只在**副本**上改 —— 仓库里 server/ 是产线在跑的那份。
#
# 跑法: .venv/bin/python tests/_mutate_eta.py
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")
TEST = "tests.test_eta"

# 每个变异: (文件, from, to, 说明)。from 必须在副本里**找得到**, 否则算失败。
MUTATIONS = [
    (
        "server/eta.py",
        "            total += sec",
        "            total += 0",
        "ETA: 总秒数永远是 0 (界面上一句话都没有)",
    ),
    (
        "server/eta.py",
        "            unknown.append(name)",
        "            pass  # 算不出来的那几项被吞了",
        "ETA: 「算不出来」的项被吞掉 (界面装作全都估得出来 = 编了一个数字)",
    ),
    (
        "server/eta.py",
        "                    sec = float(raw)",
        "                    sec = 1.0",
        "ETA: 每项都当 1 秒 (数字是编的)",
    ),
    (
        "server/eta.py",
        '                raw = instance.expected_seconds(cfg.get(name, {}) or {})',
        "                raw = instance.expected_seconds({})",
        "ETA: 不看工人当前填的那些数 (估的不是他要跑的那一轮)",
    ),
    (
        "server/eta.py",
        "                if raw is not None:",
        "                if False:",
        "ETA: 所有项都算不出来 (一句话都不显示)",
    ),
    (
        "server/eta.py",
        "                instance = cls()",
        "                instance = None",
        "ETA: 不问那个测试项自己 (前端/后端自己编一个数)",
    ),
    (
        "server/db.py",
        '                    "operator": r[8] or "",',
        '                    "operator": "",',
        "DB: 历史列表不带「测试人员」(归档的人看不见谁测的)",
    ),
    (
        "server/main.py",
        "    names = [n for n, c in cfg.items() if isinstance(c, dict) and c.get(\"enabled\")]",
        "    names = list(cfg.keys())",
        "API: 没勾的项也算进去 (估的不是他要跑的那一轮)",
    ),
    (
        "server/main.py",
        "    return eta.estimate(names, cfg)",
        '    return {"total_sec": 0, "items": [], "unknown": [], '
        '"count": 0, "known_count": 0}',
        "API: 接口自己编了一个空的答案(不去问 server/eta.py)",
    ),
]


def run_one(tmp):
    env = dict(os.environ)
    env["PYTHONPATH"] = tmp
    env["AGING_TOOL_DIR"] = ""
    proc = subprocess.run(
        [PY, "-m", TEST],
        cwd=tmp, env=env, capture_output=True, text=True, timeout=300,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    tmp = tempfile.mkdtemp(prefix="mut_eta_")
    shutil.copytree(os.path.join(REPO, "server"), os.path.join(tmp, "server"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(tmp, "config.yaml"))
    # ⚠️ server/main.py 挂载 `PROJECT_ROOT/static` ⇒ 副本里没有 static/
    #    的话, **import main 就 RuntimeError** ⇒ 基线本来就是红的 ⇒
    #    每条变异都报「崩了」⇒ 证据链是空的(踩过: 第一次跑就撞上这个)。
    shutil.copytree(os.path.join(REPO, "static"), os.path.join(tmp, "static"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    os.makedirs(os.path.join(tmp, "tests"), exist_ok=True)
    shutil.copy2(os.path.join(REPO, "tests", "test_eta.py"),
                 os.path.join(tmp, "tests", "test_eta.py"))
    # ⚠️ 测试文件 `from tests._tmp import mkdtemp` ⇒ 副本里**必须**有
    #    tests/_tmp.py, 否则副本**一启动就 ModuleNotFoundError** ⇒ 基线
    #    本来就红 ⇒ 每条变异都报「咬得动」⇒ **证据链整条是空的**。
    shutil.copy2(os.path.join(REPO, "tests", "_tmp.py"),
                 os.path.join(tmp, "tests", "_tmp.py"))
    print(f"副本在 {tmp}\n")

    # ⚠️ **先跑一遍基线** —— 不改任何东西, 它必须是绿的。
    #    基线一红, 后面每条变异都分不清是「被断言咬住」还是「本来就崩了」。
    code, out = run_one(tmp)
    if code != 0:
        print("✗ 基线就是红的 —— 证据不算数, 先把基线修好:")
        print(out[-1500:])
        return 1
    print("基线绿 ✓\n")

    bad = 0
    for rel, frm, to, desc in MUTATIONS:
        p = os.path.join(tmp, rel)
        with open(p, encoding="utf-8") as f:
            orig = f.read()
        if frm not in orig:
            print(f"\n✗ {desc}\n   → 变异点没找到(源文件变了?): {frm[:60]!r}")
            bad += 1
            continue
        with open(p, "w", encoding="utf-8") as f:
            f.write(orig.replace(frm, to))
        code, out = run_one(tmp)
        fails = out.count("✗")
        if code != 0 and fails == 0:
            print(f"\n✗ {desc}\n   → 红了, 但一个 ✗ 都没有 (exit={code}) —— "
                  f"这是**崩了**, 不是被断言咬住的, 不算数:\n{out[-600:]}")
            bad += 1
        elif code != 0:
            print(f"\n✓ {desc}\n   → 测试变红 (exit={code}, {fails} 项失败) —— 咬得动")
        else:
            print(f"\n✗ {desc}\n   → 测试还是绿的! 这个变异没被守住")
            bad += 1
        with open(p, "w", encoding="utf-8") as f:
            f.write(orig)      # 还原

    print("\n" + ("全部变异都被抓住了 ✓" if bad == 0
                  else f"有 {bad} 个变异没被抓住 ✗"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

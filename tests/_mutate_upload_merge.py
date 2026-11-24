# 变异测试(后端): 故意把「父轮被合并 ⇒ 那一轮的上传状态作废」改坏,
# 看 tests/test_upload_merge.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 §21.5(D27 / 坑 17):
#   · 工人先传了一份 failed 的报告, 之后重测通过 ⇒ 父轮被合并
#     ⇒ 那一轮的「已上传」必须**作废**(否则服务器上留着旧的那份 failed
#       ⇒ 收货的人按服务器那份判 ⇒ **好板子被当成坏板**);
#   · 队列里压着的那份副本必须**摘掉**(后台重试不许把旧版传上去);
#   · 别的轮次**不许被波及**;
#   · db.py / runner.py 里**不许出现 upload 字样**(不许反向依赖 / 不许自动传);
#   · 观察者自己出错 ⇒ **不许把合并搞挂**。
#
# 做法: **每个变异单开一个全新目录**, 把本仓库自己的 server/ + config.yaml
# + 那两个测试文件复制进去(源就是**这个仓库**, 不是任何外部下载的东西),
# 在**副本**上做一处改动, 在副本目录里跑测试。
# 被改的那个文件是从头到尾**只写一次**(直接写变异后的内容), 别的文件原样
# 复制 —— 所以整个过程不覆写任何已存在的文件, 跑完也不用还原。
#
# ⚠️ 只在**副本**上改 —— 仓库里 server/ 是产线在跑的那份, 改坏了没人知道。
#
# 跑法: .venv/bin/python tests/_mutate_upload_merge.py
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")

MERGE_TEST = "tests.test_upload_merge"

# 每个变异: (文件, from, to, 说明, 跑哪个测试)。
# from 必须在源文件里**找得到**, 且**只出现一次**。
MUTATIONS = [
    (
        "server/db.py",
        "            _notify_merge(run_id)\n",
        "            pass  # 变异: 合并完不通知任何人\n",
        "合并完**不通知观察者** ⇒ 那一轮的「已上传」永远留着 ⇒ "
        "服务器上留着重测前那份 failed ⇒ 好板子被当成坏板",
        MERGE_TEST,
    ),
    (
        "server/db.py",
        "    try:\n"
        "        fn(run_id)\n"
        "    except Exception as e:                       # noqa: BLE001\n"
        "        print(\"[db] 合并观察者出错(不影响合并结果): %r\" % (e,))\n",
        "    fn(run_id)\n",
        "观察者出错**不再接住** ⇒ 附加产物作废失败会**把合并一起搞挂**"
        "(合并才是正事)",
        MERGE_TEST,
    ),
    (
        "server/upload.py",
        "    try:\n"
        "        _remove_state(run_id)\n",
        "    try:\n"
        "        pass  # 变异: 不作废上传状态\n",
        "合并后**只摘队列、不作废「已上传」状态** ⇒ 界面仍显示「已上传」",
        MERGE_TEST,
    ),
    (
        "server/upload.py",
        "    try:\n"
        "        dropped = _drop_from_queue(run_id)\n",
        "    try:\n"
        "        dropped = False  # 变异: 不摘队列里的那份\n",
        "合并后**队列里那份副本还压着** ⇒ 后台重试会把**旧版**传上去",
        MERGE_TEST,
    ),
    (
        "server/main.py",
        "        db.set_merge_observer(upload.invalidate_run)\n",
        "        pass  # 变异: 启动时不挂钩子\n",
        "**启动时不挂钩子** ⇒ 合并永远不触发作废(钩子写了也白写)",
        MERGE_TEST,
    ),
    (
        "server/db.py",
        "#:   (回归里有一道「扫本文件源码」的自查): 一来\n",
        "#:   (回归里有一道「扫本文件源码」的自查): upload 相关: 一来\n",
        "db.py 里**出现 upload 字样** ⇒ 破了「库层不许知道具体功能」"
        "那道看护(也容易成环)",
        MERGE_TEST,
    ),
]


def build_copy(dst, rel, new_text):
    """把本仓库的 server/ + config.yaml + 那两个测试文件复制到 dst。

    被变异的那个文件**只写一次** —— 根本不复制进来, 直接写变异后的内容。
    目标目录 `dst` 是**这个变异专属的新目录**(外面套着 mkdtemp), 里面
    每个文件都只写一次 —— 全程不覆写任何已存在的文件, 跑完不用还原。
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
                continue          # 这个下面单独写
            shutil.copy2(os.path.join(root, fn), os.path.join(outroot, fn))

    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))
    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    for t in ("test_upload_merge.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", t),
                     os.path.join(dst, "tests", t))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def run_one(work, test_mod):
    env = dict(os.environ)
    env["PYTHONPATH"] = work
    proc = subprocess.run(
        [PY, "-m", test_mod],
        cwd=work, env=env, capture_output=True, text=True, timeout=300,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    root = tempfile.mkdtemp(prefix="mut_upload_merge_")
    print(f"副本都在 {root} 下面\n")

    bad = 0
    for i, (rel, frm, to, desc, test_mod) in enumerate(MUTATIONS):
        srcp = os.path.join(REPO, rel)
        with open(srcp, encoding="utf-8") as f:
            orig = f.read()
        if frm not in orig:
            print(f"\n✗ {desc}\n   → 变异点没找到(源文件变了?): {frm[:60]!r}")
            bad += 1
            continue
        if orig.count(frm) != 1:
            print(f"\n✗ {desc}\n   → 变异点在源文件里出现 {orig.count(frm)} 次, "
                  f"不唯一 —— 这个变异脚本自己写错了")
            bad += 1
            continue

        work = os.path.join(root, f"m{i:02d}")
        os.makedirs(work, exist_ok=True)
        build_copy(work, rel, orig.replace(frm, to))

        code, out = run_one(work, test_mod)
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

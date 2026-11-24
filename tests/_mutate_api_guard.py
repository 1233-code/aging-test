# 变异测试: 故意把「接口的来源收口」改坏, 看 tests/test_api_guard.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-16 复查出来的洞:
#   服务绑在 0.0.0.0 ⇒ 同网段任何设备都能打到任何接口。收口是**挑着做的**
#   ⇒ 「删除应用」「开跑测试」这类**危险度最高**的接口反而最敞。
#   ⇒ 规矩: 每个会「动手」的接口都得带一道 `service:` 开关的闸
#     (`_require_source`), 而且**判来源看的是 TCP 来源地址**, 伪造不了。
#
# ⚠️ **这些改动全部只发生在临时副本里** —— 仓库里的文件一个字都不动。
#   副本跑完就扔, 不用还原。
#
# 跑法: .venv/bin/python tests/_mutate_api_guard.py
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
    # ── ① 「唤醒等操作员」那个接口: 闸被摘掉 ──
    (
        "server/main.py",
        '    _require_source(request, "allow_remote_test_control", True,\n'
        '                    "唤醒等操作员的那一轮", "allow_remote_test_control")\n',
        "",
        "「唤醒等操作员」(重测/跳过)那个接口**没有闸**"
        "(⇒ 同网段谁都能把卡住的一轮放行)",
    ),
    # ── ② 「重测」那个接口: 闸被摘掉 ──
    (
        "server/main.py",
        '    _require_source(request, "allow_remote_test_control", True,\n'
        '                    "重测指定的项", "allow_remote_test_control")\n',
        "",
        "「重测指定的项」那个接口**没有闸**"
        "(⇒ 同网段谁都能开一轮测试)",
    ),
    # ── ③ WebSocket 的来源判据: 一律放行 ──
    (
        "server/main.py",
        "    allow_remote = bool(svc.get(\"allow_remote_test_control\", True))\n"
        "    return allow_remote or _ws_peer_is_local(ws)\n",
        "    return True\n",
        "WS 上的 stop 帧**一律放行**(⇒ 收死开关拧了也没用)",
    ),
    # ── ④ WebSocket 的来源判据: 一律拒绝(把平板用法也弄坏) ──
    (
        "server/main.py",
        "    allow_remote = bool(svc.get(\"allow_remote_test_control\", True))\n"
        "    return allow_remote or _ws_peer_is_local(ws)\n",
        "    return False\n",
        "WS 上的 stop 帧**一律拒绝**(⇒ 平板上的「停止」按钮没反应)",
    ),
    # ── ⑤ 「关服务」的闸换成自己抄的一份(又漏了 ::ffff:127.0.0.1) ──
    (
        "server/main.py",
        '    _require_source(request, "allow_remote_shutdown", False,\n'
        '                    "关闭服务", "allow_remote_shutdown")\n',
        '    peer = request.client.host if request.client else ""\n'
        '    if not (peer.startswith("127.") or peer in ("::1", "localhost")):\n'
        '        raise HTTPException(403, "「关闭服务」只允许从本机操作")\n',
        "「关服务」又抄了一份自己的本机判据"
        "(⇒ 跟别处的判据不是一回事 ⇒ 同一台机器有的地址能关有的不能)",
    ),
    # ── ⑥ 来源判据: 改成看 X-Forwarded-For(伪造得了) ──
    (
        "server/main.py",
        '    peer = request.client.host if request.client else ""\n'
        "    # ::ffff:127.0.0.1 = IPv4 映射写法, 一样算本机\n",
        '    peer = request.headers.get("x-forwarded-for", "") or ""\n'
        "    # ::ffff:127.0.0.1 = IPv4 映射写法, 一样算本机\n",
        "来源判据改成看 X-Forwarded-For 头"
        "(⇒ 任何人加个请求头就能伪装成本机)",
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
    # ⚠️ **必须把测试依赖的模块一起复制** —— 少了 `tests/_tmp.py`,
    #    变异跑起来直接 ImportError ⇒ 一条都验不到(2026-11-09 踩过)。
    for fn in ("test_api_guard.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", fn),
                     os.path.join(dst, "tests", fn))
    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))
    # ⚠️ main.py 在 import 时要挂 static/ ⇒ 少了它, 副本直接 RuntimeError
    #    起不来 ⇒ 所有变异都「红了但一个 ✗ 都没有」⇒ 证据不成立。
    shutil.copytree(os.path.join(REPO, "static"),
                    os.path.join(dst, "static"))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def main():
    root = mkdtemp(prefix="mut_api_guard_")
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
            [PY, "-m", "tests.test_api_guard"],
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

# 变异测试: 故意把「删除应用」这个功能改坏, 看 tests/test_cleanup.py /
# tests/test_frontend_cleanup.js / tests/test_uninstall_script.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-13 用户定的规矩:
#   ① **只有 deb 版有**这个按钮 —— 开发机上不许有(代码删了就干活不了了),
#      U 盘版更不许有(它的「应用」就是那根盘);
#   ② **弹窗确认** —— 确认词不对就不动手;
#   ③ **除了报告之外**什么都不留 —— history.db / 报告 PDF / 每轮原始证据;
#   ④ 只删**点名的**那些路径 —— 不认识的文件一律留着;
#   ⑤ 检查那一步**什么都不删**。
#
# ⚠️ **这些改动全部只发生在临时副本里** —— 仓库里的文件一个字都不动。
#   副本跑完就扔, 不用还原。
#
# 跑法: .venv/bin/python tests/_mutate_cleanup.py
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")

# 每个变异: (文件, from, to, 说明, 跑哪个测试)。
#   kind == "py" → 跑 tests.test_cleanup
#   kind == "js" → 跑 node tests/test_frontend_cleanup.js
#   kind == "sh" → 跑 tests.test_uninstall_script (假根沙箱, 不碰真机)
MUTATIONS = [
    # ── 后端: 判据 ──
    (
        "server/cleanup.py",
        "    if _usb_mode():\n        return False\n",
        "    if False:\n        return False\n",
        "U 盘版也被当成 deb 安装"
        "(⇒ U 盘版的界面上出现「删除应用」按钮 —— 工人会理解成「删掉这根盘」)",
        "py",
    ),
    (
        "server/cleanup.py",
        '    return root == DEB_PREFIX or root.startswith(DEB_PREFIX + os.sep)\n',
        "    return True\n",
        "什么机器都当成 deb 安装"
        "(⇒ 开发机上也会冒出这个按钮 —— 代码删了就干活不了了)",
        "py",
    ),
    (
        "server/cleanup.py",
        "    return is_deb_install() and helper_exists()\n",
        "    return is_deb_install()\n",
        "脚本不在也算「可以删」(点了没反应比没有更糟)",
        "py",
    ),
    # ── 后端: 确认词 ──
    (
        "server/cleanup.py",
        "    if confirm is not True:\n",
        "    if False:\n",
        "没有确认也照样动手"
        "(⇒ 弹窗确认这一条就白做了 —— 不点也能删)",
        "py",
    ),
    (
        "server/cleanup.py",
        "    if confirm is not True:\n",
        "    if confirm is None:\n",
        "只认 True, 别的都不认 —— 但如果以后前端传了字符串, 就当没确认"
        "(⇒ 宁可不动, 也不闷头删)",
        "py",
    ),
    # ── 后端: 留什么 ──
    (
        "server/cleanup.py",
        '            f"报告与历史记录: {rep} (报告 PDF + 每轮的原始证据)",\n',
        '            f"库: {rep}",\n',
        "「会保留」里不再点明报告(history.db / PDF / 原始证据)",
        "py",
    ),
    # ── 后端: §8.2.6 / B1(卸载保留清单)──────────────────────────
    (
        "server/cleanup.py",
        '            f"还没传出去的报告: {Config.data_root() / \'upload_queue\'} "\n'
        '            f"(排队中的报告副本; 报告正本也在上面那条里)",\n',
        "",
        "「会保留」里**不再点明还没传出去的报告**(upload_queue)"
        "(⇒ 工人以为卸载 = 报告没了 ⇒ 那一轮就再也传不上去了)",
        "py",
    ),
    (
        "server/cleanup.py",
        '            "/usr/bin/aging-test"\n'
        '            "  ⚠️ 里面有上传服务器的地址和 token —— 删了之后重装应用要重新填一次",\n',
        '            "/usr/bin/aging-test",\n',
        "「会删掉」那条里**不再说明白地址和 token 要重新填一次**"
        "(⇒ 重装完工人不知道要重新填 ⇒ 传不上去)",
        "py",
    ),
    # ── 根侧脚本: §8.2.6 / B1 ────────────────────────────────────
    (
        "scripts/uninstall.sh",
        '        echo "保留: $DATA_DIR/upload_queue/ (还没传出去的报告副本)"\n',
        "",
        "卸载结果.txt 里**不再写明待传队列留着**(工人以为报告没了)",
        "sh",
    ),
    (
        "scripts/uninstall.sh",
        '        rm -rf "$DESTDIR$DATA_DIR/logs"\n',
        '        rm -rf "$DESTDIR$DATA_DIR/logs"\n'
        '        rm -rf "$DESTDIR$DATA_DIR/upload_queue"\n',
        "卸载时**把待传队列也删了**(⇒ 还没传出去的那一份报告永远丢了)",
        "sh",
    ),
    (
        "server/cleanup.py",
        '    return (f"{user} ALL=(root) NOPASSWD: {HELPER_PATH}, {HELPER_PATH} --yes")\n',
        '    return (f"{user} ALL=(root) NOPASSWD: ALL")\n',
        "sudoers 那行放行成 ALL(提权面从「一个脚本」放大到「全部」)",
        "py",
    ),
    # ── 后端: 接口接线 ──
    (
        "server/main.py",
        '        "cleanup": cleanup.cleanup_plan() if cleanup.cleanup_available() else None,\n',
        '        "cleanup": cleanup.cleanup_plan(),\n',
        "/api/config 无条件下发 cleanup ⇒ 不是 deb 安装的机器上也冒出按钮",
        "py",
    ),
    # ── 前端 ──
    (
        "static/app.js",
        "                const r = await fetch('/api/cleanup/check', {\n"
        "                    method: 'POST',\n"
        "                    headers: { 'X-Aging-Cleanup': '1' },\n"
        "                });\n",
        "                const r = await fetch('/api/cleanup/check', {\n"
        "                    method: 'POST',\n"
        "                    headers: {},\n"
        "                });\n",
        "检查请求不带那个自定义头(CSRF 防线没了)",
        "js",
    ),
    (
        "static/app.js",
        "                cleanupPrompt.value.visible = false;\n"
        "                cleanupState.value = 'running';\n",
        "                cleanupPrompt.value.visible = false;\n",
        "动手之后不切到「正在删除」(界面看着像什么都没发生)",
        "js",
    ),
    (
        "static/app.js",
        "                    body: JSON.stringify({ confirm: true }),\n",
        "                    body: JSON.stringify({ confirm: false }),\n",
        "前端发出去的是「没确认」⇒ 后端不会动手(按钮点了像没反应)",
        "js",
    ),
    (
        "static/app.js",
        "        const cleanupPlan = ref(null);\n",
        "        const cleanupPlan = ref({ confirm_phrase: '删除老化测试', "
        "keep: [], remove: [], reports_dir: '' });\n",
        "前端自己造一份计划(⇒ 后端不给也照样显示 —— 判据跑到前端来了)",
        "js",
    ),
    (
        "static/index.html",
        '            <section v-if="cleanupPlan" class="cleanup-panel">\n',
        '            <section v-if="true" class="cleanup-panel">\n',
        "模板不再按「后端给了没有」来渲染 ⇒ 不是 deb 装的机器上也摆这个块",
        "js",
    ),
    (
        "static/index.html",
        '                    <button class="btn-danger" @click="confirmCleanup"\n'
        '                            :disabled="cleanupPrompt.busy || !cleanupPrompt.ready">\n',
        '                    <button class="btn-danger" @click="confirmCleanup"\n'
        '                            :disabled="cleanupPrompt.busy">\n',
        "「确认删除」按钮不再跟着「检查没过」禁用(检查没过时也能点)",
        "js",
    ),
    # ── 根侧脚本 ──
    (
        "scripts/uninstall.sh",
        '        rm -rf "$DESTDIR$PREFIX"\n',
        '        rm -rf "$DESTDIR$PREFIX/reports"\n',
        "代码根没删掉(只删了里面的 reports)",
        "sh",
    ),
    (
        "scripts/uninstall.sh",
        '        rm -rf "$DESTDIR$DATA_DIR/logs"\n',
        '        rm -rf "$DESTDIR$DATA_DIR"\n',
        "数据目录整个删掉(⇒ 报告/history.db 一起没了 —— 这条最要命)",
        "sh",
    ),
    (
        "scripts/uninstall.sh",
        '        mv "$f" "$dst/$base" && n=$((n+1))\n',
        "        :\n",
        "每轮的原始证据不挪进 reports/evidence/(⇒ 报告没了它的原始证据)",
        "sh",
    ),
    (
        "scripts/uninstall.sh",
        '        rm -f "$DESTDIR$SUDOERS_FILE"\n',
        "        :\n",
        "自己那条 sudoers 规则留着(⇒ 以后再装一次, 那条规则会复活)",
        "sh",
    ),
    (
        "scripts/uninstall.sh",
        '            y|Y) : ;;\n',
        '            *) : ;;\n',
        "按**任何**键都算数(⇒ 不确认也删 —— 敲错一个键就完了)",
        "sh",
    ),
]


def build_copy(dst, rel, new_text):
    """把 server/ + static/ + scripts/ + config.yaml + 测试文件复制到 dst,
    并把 rel 写成 new_text。

    每个文件**只写一次** —— 被变异的那个根本不复制进来, 直接写变异后的
    内容。全程不覆写任何已存在的文件, 所以跑完不需要还原。
    """
    for top in ("server", "static", "scripts"):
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
    for fn in ("test_cleanup.py", "test_frontend_cleanup.js",
               "test_uninstall_script.py", "_vue_harness.js", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", fn),
                     os.path.join(dst, "tests", fn))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def run_one(work, kind):
    env = dict(os.environ)
    env["PYTHONPATH"] = work
    if kind == "py":
        cmd = [PY, "-m", "tests.test_cleanup"]
    elif kind == "sh":
        cmd = [PY, "-m", "tests.test_uninstall_script"]
    else:
        env["AGING_STATIC_DIR"] = os.path.join(work, "static")
        env["AGING_APP_JS"] = os.path.join(work, "static", "app.js")
        env["AGING_INDEX_HTML"] = os.path.join(work, "static", "index.html")
        cmd = ["node", os.path.join(work, "tests", "test_frontend_cleanup.js")]
    proc = subprocess.run(
        cmd, cwd=work, env=env, capture_output=True, text=True, timeout=300,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    root = mkdtemp(prefix="mut_cleanup_")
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

# 变异测试: 故意把「测试中途时钟被校正」这摊改坏, 看
# tests/test_clock_timeline.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-18 工人反馈换来的规矩:
#   「测试中途连上网络同步时间, 时间差距就会很大, 记录的时间就乱了」
#   ⇒ ① 轮内的时间戳/总耗时**不受墙钟跳变影响**(走「起跑锚点 + 单调钟」);
#   ② 墙钟跳变**记一笔、说得清楚**, 但**不平移**(不平移 = 悄悄改数据);
#   ③ 开跑前**体检**: 没网不许失败, 有网就把 NTP 的权威时间认下来;
#   ④ 认下真时间之后**不许**被 `init()` 又推翻回去;
#   ⑤ NTP 查询**只读**(`ntpdate -q`): 不改系统时钟、不要 root;
#   ⑥ 报告/界面上的说明是**中性**的 —— 不许用告警样式吓人;
#   ⑦ 校系统时钟的 helper**只干这一件事**(参数校验不许松)。
#
# 做法: **每个变异单开一个全新目录**, 把 server/ + static/ + scripts/ + deb/
# + config.yaml + 那个测试文件复制进去, 在**副本**上做一处改动, 在副本目录
# 里跑测试。被改的那个文件是从头到尾**只写一次**(直接写变异后的内容),
# 别的文件原样复制 —— 所以整个过程不覆写任何已存在的文件, 跑完也不用还原。
# ⚠️ 仓库里 server/ 是产线在跑的那份, **只在副本上改**。
#
# 临时目录用 `tests._tmp.mkdtemp` —— 进程退出时自动删掉, 不在 /tmp 里留残骸。
#
# 跑法: .venv/bin/python tests/_mutate_clock_timeline.py
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")
TEST = "tests.test_clock_timeline"

# 每个变异: (文件, from, to, 说明)。from 必须在源文件里**找得到**, 否则算失败。
MUTATIONS = [
    (
        "server/clock.py",
        '    def at(self) -> float:\n'
        '        """这一轮语境下的「现在」= 起跑锚点 + 单调钟增量。"""\n'
        '        return self._base + (time.monotonic() - self._mono0)',
        '    def at(self) -> float:\n'
        '        """这一轮语境下的「现在」= 起跑锚点 + 单调钟增量。"""\n'
        '        return time.time()',
        "CLOCK: 轮内时间线改回看**墙钟** ⇒ 中途 NTP 一拨, 记录的时间就乱"
        "(工人 2026-11-18 反馈的那个坑)",
    ),
    (
        "server/clock.py",
        '        if abs(jump) <= WALL_JUMP_TOLERANCE_SEC:\n'
        '            return None',
        '        if True:\n'
        '            return None',
        "CLOCK: 跳变**从来不记** ⇒ 报告/界面上什么都不说(悄悄乱着)",
    ),
    (
        "server/clock.py",
        '        rec = {"at": round(self.at(), 3), "delta": round(jump, 3),\n'
        '               "direction": "前" if jump > 0 else "后"}\n'
        '        self.jumps.append(rec)',
        '        rec = {"at": round(self.at(), 3), "delta": round(jump, 3),\n'
        '               "direction": "前" if jump > 0 else "后"}\n'
        '        self._base += jump\n'
        '        self.jumps.append(rec)',
        "CLOCK: 跳变之后**平移**时间线 ⇒ 悄悄改数据(用户定的口径是「不平移, "
        "只记一笔」)",
    ),
    (
        "server/clock.py",
        '    if _mode in ("estimated", "synced"):',
        '    if _mode == "estimated":',
        "CLOCK: `synced` 模式不看墙钟的保证没了 ⇒ 认下 NTP 时间之后, "
        "系统时钟再跳一下照样乱",
    ),
    (
        "server/clock.py",
        '    _mode = "synced"\n'
        '    _last_observed = ts',
        '    _mode = "wall"\n'
        '    _last_observed = ts',
        "CLOCK: 认下权威时间却不进 synced 模式 ⇒ 时间线还是跟着歪墙钟走",
    ),
    (
        "server/clock.py",
        '    _initialized = True\n'
        '    # ⚠️ 显式写 `ts` —— 跟 `note_wall_clock()` 同理',
        '    # ⚠️ 显式写 `ts` —— 跟 `note_wall_clock()` 同理',
        "CLOCK: 认下真时间后 `_initialized` 没置上 ⇒ `now()` 又去调 `init()` "
        "⇒ 刚认下的真时间被推翻回去(认了个寂寞)",
    ),
    (
        "server/clock.py",
        '            res["calibrated"] = calibrate(time.time() + off)',
        '            res["calibrated"] = False',
        "CLOCK: 问到 NTP 也不认下 ⇒ 「有网络就能矫正」这句没兑现",
    ),
    (
        "server/clock.py",
        '        if age < ttl:\n'
        '            return dict(cached)',
        '        if False:\n'
        '            return dict(cached)',
        "CLOCK: 体检结果**不缓存** ⇒ 工人每点一次开跑都要干等一遍 NTP 超时",
    ),
    (
        "server/clock.py",
        '            exe, "-q", server,',
        '            exe, server,',
        "CLOCK: NTP 查询**不带 -q** ⇒ 那就不是「只问不改」了(会去改系统"
        "时钟, 而且不要 root 就该失败)",
    ),
    (
        "server/runner.py",
        "        self.started_at = self._now()\n"
        "        self.finished_at = 0\n"
        "        self.status = \"running\"\n"
        "        self.mode = \"full\"",
        "        self.started_at = clock.now()\n"
        "        self.finished_at = 0\n"
        "        self.status = \"running\"\n"
        "        self.mode = \"full\"",
        "RUNNER: 轮次起点又直接取墙钟 ⇒ 轮内时间线被绕开",
    ),
    (
        "server/runner.py",
        "        await self._clock_preflight()\n"
        "        # ⚠️ **本轮的时间线**(起跑锚点 + 单调钟增量)⇒ 墙钟中途被 NTP",
        "        # ⚠️ **本轮的时间线**(起跑锚点 + 单调钟增量)⇒ 墙钟中途被 NTP",
        "RUNNER: 开跑前**不做时钟体检** ⇒ 「测试前矫正一下时间」没了",
    ),
    (
        "server/runner.py",
        '            summary["clock_note"] = self._timeline.summary()',
        '            summary["clock_note"] = ""',
        "RUNNER: summary 里不带那句说明 ⇒ 报告/界面上什么都不说",
    ),
    (
        "server/report.py",
        '        clock_note=_plain(summary.get("clock_note") or ""),\n'
        '        has_clock_note=bool(summary.get("clock_note")),',
        '        clock_note="",\n'
        '        has_clock_note=False,',
        "REPORT: 报告上不印那句中性说明(读者不知道这一轮中途时钟被拨过)",
    ),
    (
        "server/templates/report.html.j2",
        "{% if has_clock_note %}",
        "{% if false %}",
        "REPORT: 报告上不出现这一节(改了也是白改)",
    ),
    (
        "server/templates/report.html.j2",
        '<div class="info-box clock-note">',
        '<div class="warn-box clock-note">',
        "REPORT: 中性说明套上了**告警**样式(橙底红字)⇒ 工人读成「这轮出事了」",
    ),
    (
        "static/index.html",
        '<div v-if="clockNote" class="env-banner info">',
        '<div v-if="clockNote" class="env-banner warn">',
        "前端: 中性说明用了**橙底**(warn)⇒ 跟「有项没测成」一个颜色, 吓人",
    ),
    (
        "scripts/clock_sync.sh",
        'case "$SERVER" in\n'
        '    -*)\n'
        '        echo "参数不合法: 不接受以 \'-\' 开头的参数" >&2\n'
        '        exit 2\n'
        '        ;;\n'
        'esac',
        'true',
        "HELPER: 参数校验被拆掉 ⇒ sudoers 放行的那条命令什么参数都收"
        "(能拿它去传 ntpdate 的选项)",
    ),
]


def build_copy(dst, rel, new_text):
    """把 server/ + static/ + scripts/ + deb/ + config.yaml + 那个测试文件
    复制到 dst, 并把 rel 写成 new_text。

    每个文件**只写一次** —— 被变异的那个根本不复制进来, 直接写变异后的
    内容。全程不覆写任何已存在的文件, 所以跑完不需要还原。

    ⚠️ **依赖的模块也得复制**(2026-11-09 踩过): 少复制 `tests/_tmp.py`
       ⇒ 那 6 条变异一条都没验到(测试自己 import 就炸了, 脚本把「崩了」
       当成「没抓住」还是「抓住了」, 全是糊的)。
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

    # 静态资源: 测试要读 static/app.js、static/index.html、static/style.css
    os.makedirs(os.path.join(dst, "static"), exist_ok=True)
    for fn in ("app.js", "index.html", "style.css"):
        shutil.copy2(os.path.join(REPO, "static", fn),
                     os.path.join(dst, "static", fn))

    # 脚本: 校时钟的 helper + 打包/校验脚本(测试要读它们)
    os.makedirs(os.path.join(dst, "scripts"), exist_ok=True)
    for fn in ("clock_sync.sh", "build_deb.sh", "verify_deb.sh"):
        shutil.copy2(os.path.join(REPO, "scripts", fn),
                     os.path.join(dst, "scripts", fn))

    # deb/postinst: 测试要读它(装机那一步的说明)
    os.makedirs(os.path.join(dst, "deb"), exist_ok=True)
    shutil.copy2(os.path.join(REPO, "deb", "postinst"),
                 os.path.join(dst, "deb", "postinst"))

    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))
    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    for extra in ("test_clock_timeline.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", extra),
                     os.path.join(dst, "tests", extra))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def run_one(work):
    env = dict(os.environ)
    env["PYTHONPATH"] = work
    proc = subprocess.run(
        [PY, "-m", TEST],
        cwd=work, env=env, capture_output=True, text=True, timeout=300,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    root = mkdtemp(prefix="mut_clock_tl_")
    print(f"副本都在 {root} 下面(进程退出时自动删掉)\n")

    bad = 0
    for i, (rel, frm, to, desc) in enumerate(MUTATIONS):
        srcp = os.path.join(REPO, rel)
        with open(srcp, encoding="utf-8") as f:
            orig = f.read()
        if frm not in orig:
            print(f"\n✗ {desc}\n   → 变异点没找到(源文件变了?): {frm[:60]!r}")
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

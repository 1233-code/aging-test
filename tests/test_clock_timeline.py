"""回归测试: **测试中途系统时钟被校正**(2026-11-18 工人反馈)。

**工人原话**
    「当前版本那个时间记录, 如果我在测试中途连上网络同步时间, 时间差距就会很大,
      这个时候记录的时间就乱了, 跟实际不符了」
    「能不能这样, 在测试之前, 不管是打开的时候也好, 或者是测试前矫正一下时间,
      有网络就能矫正, 没网络再按其他方式处理」

**病根(两条, 分开治)**
    ① **轮内的时间戳取自系统时钟** ⇒ 中途 NTP 往前拨一下, 那一轮的
       「结束 − 开始」凭空多出几天 ⇒ 报告上的总耗时是假的、归档顺序也乱。
       ⇒ 治法: **轮内时间线**(`clock.Timeline`)—— 起跑锚点 + 单调钟增量,
         墙钟怎么跳都不影响。
    ② **GNU `timeout` 走 CLOCK_REALTIME(墙钟)** ⇒ 墙钟往前拨, timeout
       **提前**到点 ⇒ 那一项只跑了几秒就被掐断, 而旧代码把那当成「跑满
       挂钟」⇒ **静默的假通过**。
       ⇒ 治法: **开跑前做一次「时钟体检 + 校正」**(`clock.preflight()`)——
         有网就把 NTP 的权威时间认下来(时间线从此不看系统时钟),
         有 root helper 就**连系统时钟一起校**。

**这个测试盯住的保证**
    ① 轮内时间戳/总耗时**不受墙钟跳变影响**;
    ② 墙钟跳变**记一笔、说得清楚**, 但**不平移**(不平移 = 悄悄改数据);
    ③ 开跑前体检: 没网**不许失败**, 有网就把权威时间认下来;
    ④ 报告/界面上的说明是**中性**的(不许用告警样式吓人)。

**这个测试不碰真库、不碰真硬件、不联网**: 数据目录换成临时目录,
墙钟/单调钟/NTP 查询全是假的。
跑法: .venv/bin/python tests/test_clock_timeline.py
"""
import asyncio
import json
import os
import re
import sys
import time
import unittest.mock as mock
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import clock as clock_mod                  # noqa: E402
from server import report as report_mod                # noqa: E402
from tests._tmp import mkdtemp                         # noqa: E402

FAILS = []
PASSES = 0


def check(cond, msg, extra=""):
    global PASSES
    if cond:
        PASSES += 1
        print("    ✓ " + msg)
    else:
        FAILS.append(msg)
        print("    ✗ " + msg + ("  → " + str(extra) if extra else ""))


def section(title):
    print("\n" + title)


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 数据目录换成临时目录 —— 绝不能把锚点/旁挂文件写进仓库, 更不能碰真数据
DATA_DIR = mkdtemp(prefix="aging-clock-tl-")
os.environ["AGING_DATA_DIR"] = DATA_DIR

DAY = 86400.0
REAL_WALL = time.time()


def _reset_clock():
    """拨回「刚开机、什么都没判定」的状态。"""
    clock_mod._mode = "wall"
    clock_mod._last_observed = 0.0
    clock_mod._ref_wall = 0.0
    clock_mod._ref_mono = 0.0
    clock_mod._skew_sec = 0.0
    clock_mod._initialized = False


def _restore_clock(saved):
    for k, v in saved.items():
        setattr(clock_mod, k, v)


_SAVED = {k: getattr(clock_mod, k) for k in
          ("_mode", "_last_observed", "_ref_wall", "_ref_mono",
           "_skew_sec", "_initialized", "_anchor_writes")}
_SAVED_CACHE = dict(clock_mod._preflight_cache)


class FakeTime:
    """假的墙钟/单调钟 —— 让测试能精确地制造「时钟被校正」。

    只替换 `clock` 模块看到的 `time` —— 别处(报告格式化等)用真 time。
    """

    def __init__(self, wall, mono=1000.0):
        self.wall = wall
        self.mono = mono

    def time(self):
        return self.wall

    def monotonic(self):
        return self.mono

    def localtime(self, ts):
        return time.localtime(ts)

    def strftime(self, fmt, t=None):
        return time.strftime(fmt, t if t is not None else time.localtime(self.wall))


# ══════════════════════════════════════════════════════════════════════
section("【1】轮内时间线: 墙钟往前跳 51 天, 轮内的时间戳不动")
# ══════════════════════════════════════════════════════════════════════
#
# 这一段是**整件事的核心** —— 工人说的「时间差距就会很大」就是这个。
_reset_clock()
fake = FakeTime(wall=REAL_WALL, mono=1000.0)
with mock.patch.object(clock_mod, "time", fake):
    tl = clock_mod.Timeline()
    started = tl.at()
    # 过了 300 秒(单调钟走了 300, 墙钟也走了 300 —— 正常)
    fake.mono += 300.0
    fake.wall += 300.0
    mid = tl.at()
    # ⚠️ **NTP 这时候把墙钟往前拨了 51 天**(单调钟当然不动)
    fake.wall += 51 * DAY
    after = tl.at()

    # ── 跳变**要记一笔** ─────────────────────────────────────────
    rec = tl.check()
    check(rec is not None, "墙钟跳了 ⇒ 记一笔(不许悄悄丢)")
    check(rec and abs(rec["delta"] - 51 * DAY) < 5,
          "记的这一笔说的是「往前跳了多少」", rec)
    check(rec and rec["direction"] == "前", "方向也记了(往前)", rec)
    check(len(tl.jumps) == 1, "跳变清单里就这一笔", tl.jumps)

    # ── 再核一次: 墙钟没再跳 ⇒ 不该再记 ─────────────────────────
    check(tl.check() is None, "墙钟没再跳 ⇒ 不重复记")
    check(len(tl.jumps) == 1, "跳变清单还是一笔", tl.jumps)

    # ── **不许平移**: 跳完之后时间线还在原来那条线上 ───────────────
    fake.mono += 60.0
    fake.wall += 60.0
    check(abs((tl.at() - started) - 360.0) < 1.0,
          "跳变**不平移**时间线(不平移 = 不悄悄改数据)", tl.at() - started)

check(abs((mid - started) - 300.0) < 1.0,
      "没跳之前, 时间线跟真实流逝一致(300 秒)", mid - started)
check(abs((after - mid) - 0.0) < 1.0,
      "墙钟往前跳了 51 天, **轮内的时间戳一步没动**", after - mid)
check(abs((after - started) - 300.0) < 1.0,
      "整轮的时间戳只反映真实流逝 ⇒ 报告上的「结束 − 开始」是对的",
      after - started)

# ── 往回跳也一样 ────────────────────────────────────────────────
_reset_clock()
fake = FakeTime(wall=REAL_WALL, mono=2000.0)
with mock.patch.object(clock_mod, "time", fake):
    tl2 = clock_mod.Timeline()
    fake.mono += 10.0
    fake.wall -= 3600.0        # 墙钟被拨回去一小时
    rec2 = tl2.check()
check(rec2 is not None and rec2["direction"] == "后",
      "墙钟往回跳也记一笔(方向: 后)", rec2)
# ⚠️ 记的是「墙钟比**真实流逝**差了多少」: 墙钟退了 3600 秒, 而这期间
#   单调钟其实走了 10 秒 ⇒ 差 = -(3600 + 10)。
check(rec2 and abs(rec2["delta"] + 3610.0) < 5,
      "往回跳的量也记对了(墙钟退 3600, 真实走了 10 ⇒ 差 3610)", rec2)
check(len(tl2.jumps) == 1, "往回跳也只记一笔", tl2.jumps)

# ── 小幅微调**不算跳**(NTP 的 slew / 闰秒) ───────────────────────
_reset_clock()
fake = FakeTime(wall=REAL_WALL, mono=3000.0)
with mock.patch.object(clock_mod, "time", fake):
    tl3 = clock_mod.Timeline()
    fake.mono += 10.0
    fake.wall += 10.3            # 0.3 秒的微调
    rec3 = tl3.check()
check(rec3 is None, "零点几秒的微调**不算跳**(否则每次校时都留一笔)",
      rec3)
check(not tl3.jumps, "微调不进跳变清单", tl3.jumps)

# ── 摘要是一句**中性**的话 ───────────────────────────────────────
_reset_clock()
fake = FakeTime(wall=REAL_WALL, mono=4000.0)
with mock.patch.object(clock_mod, "time", fake):
    tl4 = clock_mod.Timeline()
    fake.wall += 3600.0
    tl4.check()
    text = tl4.summary()
check("不受影响" in text, "摘要里说清了「不受影响」", text)
check("校正" in text, "摘要里说清了「时钟被校正过」", text)
check("报���" not in text and "失败" not in text,
      "摘要**中性** —— 不许出现「失败/报废」这种吓人的字", text)


# ══════════════════════════════════════════════════════════════════════
section("【2】开跑前体检: 没网不许失败 / 有网就把权威时间认下来")
# ══════════════════════════════════════════════════════════════════════
#
# 「有网络就能矫正, 没网络再按其他方式处理」—— 用户原话。

# ── 2a. 板子上没有 NTP 配置 ──────────────────────────────────────
_reset_clock()
clock_mod._preflight_cache = {"at": 0.0, "result": None}
with mock.patch.object(clock_mod, "ntp_servers", return_value=[]):
    res = asyncio.get_event_loop().run_until_complete(clock_mod.preflight())
check(isinstance(res, dict), "体检返回一个字典(给界面/日志用)", type(res))
check(res["ntp"]["ok"] is False, "没有 NTP 配置 ⇒ 没校成(不是失败)", res)
check(res["calibrated"] is False, "没校成 ⇒ 没认下任何时间", res)
check(res["note"], "有一句话说明(中性)", res)

# ── 2b. 问不到 NTP(没网) ─────────────────────────────────────────
_reset_clock()
clock_mod._preflight_cache = {"at": 0.0, "result": None}
with mock.patch.object(clock_mod, "ntp_servers", return_value=["pool.ntp.org"]), \
        mock.patch.object(clock_mod, "ntp_offset",
                          new=mock.AsyncMock(return_value=None)):
    res = asyncio.get_event_loop().run_until_complete(clock_mod.preflight())
check(res["ntp"]["ok"] is False, "问不到 NTP ⇒ 没校成", res)
check(res["calibrated"] is False, "问不到 ⇒ 没认下时间", res)
check("没连上" in res["note"] or "没网" in res["note"] or "问不到" in res["note"],
      "有一句人话说明", res["note"])

# ── 2c. 问到了 ⇒ 把权威时间认下来(时钟进入 synced 模式) ─────────
_reset_clock()
clock_mod._preflight_cache = {"at": 0.0, "result": None}
with mock.patch.object(clock_mod, "ntp_servers", return_value=["pool.ntp.org"]), \
        mock.patch.object(clock_mod, "ntp_offset",
                          new=mock.AsyncMock(return_value=-3.5)), \
        mock.patch.object(clock_mod, "sync_system_clock",
                          new=mock.AsyncMock(return_value="unavailable")):
    res = asyncio.get_event_loop().run_until_complete(clock_mod.preflight())
check(res["ntp"]["ok"] is True, "问到 NTP ⇒ ok", res)
check(res["calibrated"] is True, "问到 ⇒ 认下了权威时间", res)
check(clock_mod._mode == "synced",
      "时钟进入 `synced` 模式(时间线从此不看系统时钟)", clock_mod._mode)
check(clock_mod.is_estimated() is False,
      "认下真时间之后**不是推算值** ⇒ 报告不打黄条", clock_mod.status())

# ── 2d. synced 模式下, 系统时钟再跳也不影响「现在」 ─────────────
_reset_clock()
clock_mod._preflight_cache = {"at": 0.0, "result": None}
fake = FakeTime(wall=REAL_WALL, mono=5000.0)
with mock.patch.object(clock_mod, "time", fake):
    with mock.patch.object(clock_mod, "ntp_servers",
                           return_value=["pool.ntp.org"]), \
            mock.patch.object(clock_mod, "ntp_offset",
                              new=mock.AsyncMock(return_value=0.0)), \
            mock.patch.object(clock_mod, "sync_system_clock",
                              new=mock.AsyncMock(return_value="unavailable")):
        asyncio.get_event_loop().run_until_complete(clock_mod.preflight())
    t0 = clock_mod.now()
    fake.mono += 120.0
    fake.wall += 51 * DAY        # 系统时钟被 NTP 拨了 51 天
    t1 = clock_mod.now()
check(abs((t1 - t0) - 120.0) < 1.0,
      "`synced` 模式下, 系统时钟跳 51 天 ⇒ 「现在」只走了真实的 120 秒",
      t1 - t0)

# ── 2e. 体检有保鲜期(别每轮都去等 NTP 超时) ─────────────────────
_reset_clock()
clock_mod._preflight_cache = {"at": 0.0, "result": None}
calls = []


async def _fake_offset(server, timeout=3.0):
    calls.append(server)
    return 0.25


with mock.patch.object(clock_mod, "ntp_servers", return_value=["pool.ntp.org"]), \
        mock.patch.object(clock_mod, "ntp_offset", new=_fake_offset), \
        mock.patch.object(clock_mod, "sync_system_clock",
                          new=mock.AsyncMock(return_value="unavailable")):
    asyncio.get_event_loop().run_until_complete(clock_mod.preflight())
    asyncio.get_event_loop().run_until_complete(clock_mod.preflight())
check(len(calls) == 1, "刚体检过 ⇒ 不重复问 NTP(工人点了开跑不用干等)",
      calls)


# ══════════════════════════════════════════════════════════════════════
section("【3】认下权威时间: 方向不限(系统时钟快 51 天也是它对)")
# ══════════════════════════════════════════════════════════════════════
_reset_clock()
clock_mod._last_observed = REAL_WALL
clock_mod._initialized = True
ok = clock_mod.calibrate(REAL_WALL - 51 * DAY)
check(ok, "认下了一个**比已知值还早**的权威时间(NTP 说系统时钟快了 51 天)", ok)
check(clock_mod._mode == "synced", "认下之后是 synced 模式", clock_mod._mode)
check(clock_mod._skew_sec == 0.0, "认下真时间 ⇒ 不算「倒退」", clock_mod._skew_sec)
check(clock_mod.is_estimated() is False, "也不是推算值(报告不打黄条)")


# ══════════════════════════════════════════════════════════════════════
section("【4】runner: 轮次/逐项的时间戳都走时间线")
# ══════════════════════════════════════════════════════════════════════
runner_src = open(os.path.join(ROOT, "server", "runner.py"), encoding="utf-8").read()

# ── 4a. 源码层面: 不许再直接用 clock.now() 记时间戳 ───────────────
# 允许 `_now()` 自己那处兜底(还没开跑时) —— 那是**唯一**该留的
# `clock.now()`; 别的落时间戳的地方一律不许直接用。
_now_body = runner_src.split("def _now(self)")[1].split("def ")[0]
# 扫描时**把 `_now()` 整个拿掉** —— 它的 docstring 里会提到 clock.now(),
# 那不是落时间戳的地方。
_src_wo_now = runner_src.replace("def _now(self)" + _now_body, "")
stamp_lines = []
for ln in _src_wo_now.splitlines():
    if "clock.now()" not in ln:
        continue
    if ln.strip().startswith("#") or ln.strip().startswith('"'):
        continue
    if ln.strip() == "return clock.now()":
        continue        # ← `_now()` 里的兜底, 允许
    stamp_lines.append(ln)
check(not stamp_lines,
      "runner 里没有直接 `clock.now()` 的落时间戳的地方(全走时间线)",
      stamp_lines)
check("return clock.now()" in _now_body,
      "唯一的 `clock.now()` 在 `_now()` 里(没开跑时的兜底)")
check("self._timeline = clock.Timeline()" in runner_src,
      "开跑时建了一条时间线")
check(runner_src.count("await self._clock_preflight()") == 2,
      "开跑前做了一次时钟体检(**主轮 + 重测轮**两条开跑路都要有)",
      runner_src.count("await self._clock_preflight()"))
check("def _now(self)" in runner_src, "有 `_now()` 这个入口")
check("self._check_clock()" in runner_src, "有跳变的核对点")

# ── 4b. 动态验一把: 墙钟跳了, runner 的时间戳不动 ────────────────
from server import runner as runner_mod                # noqa: E402

_reset_clock()
r = runner_mod.TestRunner()
fake = FakeTime(wall=REAL_WALL, mono=6000.0)
with mock.patch.object(clock_mod, "time", fake):
    r._timeline = clock_mod.Timeline()
    t0 = r._now()
    fake.mono += 42.0
    fake.wall += 30 * DAY
    t1 = r._now()
check(abs((t1 - t0) - 42.0) < 1.0,
      "runner 的时间戳不受墙钟跳变影响(墙钟跳了 30 天, 只走了真实的 42 秒)",
      t1 - t0)

# ── 4c. 跳变进 summary ⇒ 报告/历史页都看得见 ─────────────────────
check('summary["clock_jumps"]' in runner_src,
      "跳变记进 summary(⇒ 存进库 ⇒ 历史页/重导报告都看得见)")
check('summary["clock_note"] = self._timeline.summary()' in runner_src,
      "summary 里带一句**中性**说明(取自时间线)")
check('summary["clock_jumps"] = list(self._timeline.jumps)' in runner_src,
      "summary 里带上跳变明细")


# ══════════════════════════════════════════════════════════════════════
section("【5】报告上那句说明是**中性**的(不许吓人)")
# ══════════════════════════════════════════════════════════════════════
run = {
    "id": 1, "sn": "TEST123", "started_at": REAL_WALL, "finished_at": REAL_WALL + 60,
    "summary": {"total": 1, "passed": 1, "clock_note":
                "系统时钟在测试中途被校正了(墙钟前跳了 3600 秒) —— "
                "本轮的时间戳按起跑锚点推算, 不受影响"},
    "config": {}, "results": [],
}
html = report_mod.render_html(run, [], "x.pdf", clock_skew="")
check("中途被校正" in html, "报告上写明了「中途时钟被校正过」")
check("不受影响" in html, "报告上写明了「不受影响」")
check("warn-box clock-skew" not in html,
      "**没**挂推算值那个告警框(这轮不是推算值)")
check("info-box" in html, "用的是中性框(info-box)", )
check('class="info-box clock-note"' in html, "中性框挂在 clock-note 上")

# 没有跳变 ⇒ 报告上不许出现这一节
html_clean = report_mod.render_html(
    {"id": 2, "sn": "T", "started_at": REAL_WALL,
     "finished_at": REAL_WALL + 60, "summary": {}, "config": {}, "results": []},
    [], "x.pdf", clock_skew="")
check("clock-note" not in html_clean,
      "没跳过 ⇒ 报告上不出现这一节(别给正常轮次也挂一条)")
check("中途被校正" not in html_clean, "没跳过 ⇒ 没有那句话")

# ⚠️ 推算值那一节**不受影响**(那是另一回事, 仍然是告警)
html_skew = report_mod.render_html(
    {"id": 3, "sn": "T", "started_at": REAL_WALL, "finished_at": REAL_WALL + 60,
     "summary": {}, "config": {}, "results": []},
    [], "x.pdf", clock_skew="本轮时间戳是推算值")
check("warn-box clock-skew" in html_skew,
      "推算值横幅**照旧**是告警框(那一节没被改)")


# ══════════════════════════════════════════════════════════════════════
section("【6】界面: 中性说明 + 中性色")
# ══════════════════════════════════════════════════════════════════════
app_src = open(os.path.join(ROOT, "static", "app.js"), encoding="utf-8").read()
html_src = open(os.path.join(ROOT, "static", "index.html"), encoding="utf-8").read()
css_src = open(os.path.join(ROOT, "static", "style.css"), encoding="utf-8").read()

check("clockNote" in app_src, "前端记着这一轮的时钟说明")
check("clock_note" in app_src, "前端从 summary 里取那一句")
check("clockNote" in html_src, "总结页上摆着这一句")
check("env-banner info" in html_src, "用的是**中性**样式(info)", )
check(".env-banner.info" in css_src, "样式里有中性那条(info)")
# ⚠️ 中性说明**不许**用红/橙那两套
m = re.search(r'<div v-if="clockNote"[^>]*class="([^"]+)"', html_src)
check(m is not None and "info" in m.group(1) and "warn" not in m.group(1),
      "时钟说明那条**没有**用 warn(橙)样式", m.group(1) if m else None)


# ══════════════════════════════════════════════════════════════════════
section("【7】校系统时钟的 helper: 只干「校时钟」这一件事")
# ══════════════════════════════════════════════════════════════════════
helper = os.path.join(ROOT, "scripts", "clock_sync.sh")
check(os.path.isfile(helper), "scripts/clock_sync.sh 在(装机时装到 /usr/local/sbin)")
helper_src = open(helper, encoding="utf-8").read()
check("ntpdate" in helper_src, "helper 调的是 ntpdate")
exec_lines = [ln.strip() for ln in helper_src.splitlines()
              if ln.strip().startswith("exec ")]
check(exec_lines and all("-q" not in ln for ln in exec_lines),
      "helper **不加 -q**(-q 是只问不改, 这里要的是改)", exec_lines)
check("set -e" in helper_src, "helper 有 `set -e`")
# 参数校验: 以 '-' 开头的、带空格的都该被拒
import subprocess                                  # noqa: E402
for bad_args, why, want in [([], "没参数", "用法"),
                            (["-x"], "以 '-' 开头", "参数不合法"),
                            (["a b"], "带空格", "参数不合法"),
                            (["a;rm"], "带分号", "参数不合法")]:
    p = subprocess.run(["sh", helper] + bad_args, capture_output=True)
    err = (p.stderr or b"").decode("utf-8", "replace")
    # ⚠️ **光看退出码 2 不够** —— ntpdate 自己撞上非法参数也是退出码 2
    #   ⇒ 那样等于「校验其实没了, 只是 ntpdate 报错」⇒ 断言必须看
    #   **脚本自己说的话**。
    check(p.returncode == 2 and want in err,
          f"参数{why} ⇒ **脚本自己**拒收(退出码 2 + 「{want}」)",
          (p.returncode, err.strip()[:80]))

postinst = open(os.path.join(ROOT, "deb", "postinst"), encoding="utf-8").read()
check("clock_sync.sh" in postinst, "postinst 装这个 helper")
check("aging-test-clock-sync" in postinst, "装到 /usr/local/sbin(包外面)")
check("sudoers.d/aging-test-clock-sync" in postinst,
      "postinst 把 sudoers 那一行**打出来**(不自动发提权)")

build_deb = open(os.path.join(ROOT, "scripts", "build_deb.sh"), encoding="utf-8").read()
check("clock_sync.sh" in build_deb, "打包脚本把 helper 一起打进包")
verify_deb = open(os.path.join(ROOT, "scripts", "verify_deb.sh"), encoding="utf-8").read()
check("scripts/clock_sync.sh" in verify_deb, "校验脚本的必入清单里有它")


# ══════════════════════════════════════════════════════════════════════
section("【8】NTP 只读查询: 不改系统时钟、不需要 root")
# ══════════════════════════════════════════════════════════════════════
conf = os.path.join(DATA_DIR, "ntp.conf")
open(conf, "w", encoding="utf-8").write(
    "# 注释行不算\n"
    "pool ntp1.example.org\n"
    "server ntp2.example.org iburst\n"
    "driftfile /var/lib/ntp/ntp.drift\n"
    "restrict -4 default kod notrap nomodify nopeer noquery\n")
servers = clock_mod.ntp_servers(conf)
check(servers == ["ntp1.example.org", "ntp2.example.org"],
      "只读 pool / server 两行(别的行不是服务器)", servers)
check("driftfile" not in servers and "restrict" not in servers,
      "driftfile / restrict 不被当成服务器", servers)

# `ntpdate -q` 的输出能解析出偏差
sample = ("server 1.2.3.4, stratum 2, offset -0.002145, delay 0.03245\n"
          "26 Nov 12:00:00 ntp version 4.2.8p6")
m = clock_mod._NTP_OFFSET_RE.search(sample)
check(m is not None and abs(float(m.group(1)) + 0.002145) < 1e-6,
      "能解析出 `ntpdate -q` 的 offset", m.group(1) if m else None)


# ── 真的跑一遍 ntp_offset(子进程是假的) ───────────────────────────
class _FakeProc:
    def __init__(self, out, rc=0):
        self._out = out
        self.returncode = rc

    async def communicate(self):
        return self._out, b""


captured = []


async def _fake_exec(*args, **kw):
    captured.append(list(args))
    return _FakeProc(sample.encode("utf-8"))


with mock.patch.object(clock_mod.asyncio, "create_subprocess_exec", _fake_exec):
    off = asyncio.get_event_loop().run_until_complete(
        clock_mod.ntp_offset("pool.ntp.org"))
check(off is not None and abs(off + 0.002145) < 1e-6,
      "ntp_offset 解析出了偏差", off)
check(captured and "-q" in captured[0],
      "用的是 `ntpdate -q`(**只问不改**, 不要 root、没有副作用)", captured)
check(captured and "pool.ntp.org" in captured[0],
      "问的是指定的那个服务器", captured)

# 问不到(退出码非 0) ⇒ None
captured.clear()


async def _fake_exec_rc(*args, **kw):
    captured.append(list(args))
    return _FakeProc(b"", rc=1)


with mock.patch.object(clock_mod.asyncio, "create_subprocess_exec", _fake_exec_rc):
    off2 = asyncio.get_event_loop().run_until_complete(
        clock_mod.ntp_offset("pool.ntp.org"))
check(off2 is None, "问不到(退出码非 0)⇒ 返回 None, 不瞎猜", off2)


# ══════════════════════════════════════════════════════════════════════
# 收尾: 把模块状态还原, 别影响后面跑的用例
_restore_clock(_SAVED)
clock_mod._preflight_cache = dict(_SAVED_CACHE)

print("\n" + "─" * 60)
if FAILS:
    print(f"✗ {len(FAILS)} 个失败 / 共 {PASSES + len(FAILS)} 个:")
    for f in FAILS:
        print("   - " + f)
    sys.exit(1)
print(f"✓ 全部通过 ({PASSES} 个)")

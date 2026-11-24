"""回归测试: **有未测项 ⇒ 整轮不能叫「整体通过」**(2026-11-13 用户提的)

**用户提的原话**: 「我觉得有跳过项的严重等级要高一点, 因为报告显示是整体通过,
很容易误导以为所有项目都通过了, 其实是有项目压根没测。」

**病根(改之前的样子)**
    轮级判定只看 failed / error / 「工人中止过」/「一项都没跑」四件事 ——
    **不看「因为环境原因跳过的项」**。于是:
        9 项测过都过了 + 2 项压根没测(TF 卡没插 / 网线没插 / 这板子没风扇)
        ⇒ 判 **passed** ⇒ 报告上印「✅ 已测项目全部通过」⇒
        收货的人以为**所有项目都测过了**。
    ⇒ 「已测的项都过了」被当成了「所有项目都测过了」。

**新规矩**
    ① 有未测项(环境原因跳过的) ⇒ 轮级判 **`partial`**, **不许**判 `passed`;
    ② 但也**不许**判 `failed` —— 跳过多半是**环境原因**(卡没插), 不是板子的
       锅 ⇒ 不拿它判板子不合格(**误杀好板**比漏判边缘板更贵);
    ③ 严重程度排序不变: **failed 最重** → **stopped**(中止/没跑到) →
       **partial**(有未测项) → passed;
    ④ **通过率不变** —— 未测项仍然不计入分母(§9.2 没动)⇒ 这次只动**结论**;
    ⑤ 报告和界面上, `partial` 的说法里**不许出现「整体通过」**。

**这个测试盯的**: 判定口径(唯一口径 `db.decide_run_status`) + 整轮跑一遍
(runner → 落库 → 轮级状态) + 报告/界面上的**措辞**。

跑法: .venv/bin/python -m tests.test_partial_verdict
"""
import asyncio
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import runner as R
from server.db import decide_run_status
from server.report import STATUS_CONCLUSION
from server.tests.base import TestCase, TestResult

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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


# ───────────────────────── 假库 / 假报告 ─────────────────────────
FINISHED = []


class FakeDb:
    @staticmethod
    async def create_run(config, meta=None): return 1

    @staticmethod
    async def create_mini_run(pid, config, meta=None): return 99

    @staticmethod
    async def get_run(rid): return None

    @staticmethod
    async def upsert_result(run_id, test_name, **fields): pass

    @staticmethod
    async def get_result_log(run_id, test_name): return None

    @staticmethod
    async def finish_run(run_id, status, summary, error=None):
        FINISHED.append((run_id, status, summary))

    @staticmethod
    async def set_pdf_path(*a, **k): pass


class FakeReport:
    @classmethod
    async def export_pdf(cls, run, results): return "/fake/report.pdf"

    @staticmethod
    def find_chromium(): return "/fake/chromium"

    @staticmethod
    def output_dir(): return None


R.Database = FakeDb
R.report = FakeReport
R.INTERVAL_BETWEEN_TESTS_SEC = 0


def make_test(name, status, error=None):
    class T(TestCase):
        def __init__(self):
            self.name = name
            self.display_name = f"假测试项-{name}"

        async def run(self, ctx):
            return TestResult(status=status, error=error)

    T.name = name
    T.display_name = f"假测试项-{name}"
    return T


async def run_round(specs):
    """跑一轮(假库), 返回 (轮级状态, summary)。"""
    FINISHED.clear()
    runner = R.TestRunner()
    enabled = [(sp["name"], make_test(sp["name"], sp["status"], sp.get("error")))
               for sp in specs]
    cfg = {"tests": {n: {"enabled": True} for n, _ in enabled},
           "project_root": ""}
    runner.run_id = await R.Database.create_run(cfg, {"sn": "TESTSN0001"})
    runner.status = "running"
    await runner._run_tests_body(enabled, cfg, write_to_parent=False)
    return FINISHED[-1][1], FINISHED[-1][2]


# ══════════════════════════════════════════════════════════════════════
section("【1】判定口径: **有未测项 ⇒ partial, 不是 passed**")
# ══════════════════════════════════════════════════════════════════════
# 核心那一条: 9 项过了 + 1 项压根没测(环境原因)
s = {"total": 9, "passed": 9, "failed": 0, "error": 0,
     "skipped": 1, "not_run": 0, "aborted": 0, "planned": 10}
check(decide_run_status(s) == "partial",
      "9 项过了 + 1 项没测 ⇒ partial(不是 passed)", decide_run_status(s))

check(decide_run_status({"total": 9, "passed": 9, "failed": 0, "error": 0,
                          "skipped": 0, "not_run": 0, "aborted": 0}) == "passed",
      "全测过且都过了 ⇒ 还是 passed(别把话说重了)")

check(decide_run_status({"total": 8, "passed": 8, "failed": 1, "error": 0,
                          "skipped": 1, "not_run": 0, "aborted": 0}) == "failed",
      "⚠️ 失败排在最前(有失败就不许被「有未测项」盖住)")

check(decide_run_status({"total": 9, "passed": 9, "failed": 0, "error": 0,
                          "skipped": 1, "not_run": 0, "aborted": 1}) == "stopped",
      "⚠️ 工人中止过 ⇒ stopped(比「有未测项」重 —— 整轮压根没跑完)")

check(decide_run_status({"total": 9, "passed": 9, "failed": 0, "error": 0,
                          "skipped": 0, "not_run": 1, "aborted": 0}) == "stopped",
      "有没跑到的项 ⇒ stopped(不是 partial)")

check(decide_run_status({"total": 0, "passed": 0, "failed": 0, "error": 0,
                          "skipped": 3, "not_run": 0, "aborted": 0}) == "skipped",
      "一项都没跑 ⇒ skipped(老规矩不变)")


# ══════════════════════════════════════════════════════════════════════
section("【2】整轮真跑一遍: runner → 落库 → 轮级状态")
# ══════════════════════════════════════════════════════════════════════
async def case2():
    status, summary = await run_round([
        {"name": "p_a", "status": "passed"},
        {"name": "p_b", "status": "passed"},
        {"name": "s_c", "status": "skipped", "error": "卡槽是空的"},
    ])
    check(status == "partial",
          "2 项过了 + 1 项没测 ⇒ 整轮判 partial", status)
    check(summary.get("skipped") == 1, "summary 里 skipped = 1", summary)
    check(summary.get("total") == 2,
          "⚠️ 通过率口径**没动**: total 仍然只数实际跑过的两项", summary)
    check(summary.get("planned") == 3, "planned = 3(勾选数)", summary)

    # 全都过了 ⇒ 还是 passed
    status2, _ = await run_round([
        {"name": "p_a", "status": "passed"},
        {"name": "p_b", "status": "passed"},
    ])
    check(status2 == "passed", "全都测过且都过了 ⇒ passed", status2)

    # 有失败 ⇒ 失败(不受未测项影响)
    status3, _ = await run_round([
        {"name": "p_a", "status": "passed"},
        {"name": "f_b", "status": "failed", "error": "读不到"},
        {"name": "s_c", "status": "skipped", "error": "卡槽是空的"},
    ])
    check(status3 == "failed", "有失败 ⇒ failed", status3)


# ══════════════════════════════════════════════════════════════════════
section("【3】报告: **结论那句话不许出现「整体通过」**")
# ══════════════════════════════════════════════════════════════════════
check("partial" in STATUS_CONCLUSION, "结论表里有 partial 这一条")
partial_text = STATUS_CONCLUSION.get("partial", "")
check(partial_text != "", "partial 有一句中文结论")
check("整体通过" not in partial_text and "全部通过" not in partial_text,
      "⚠️ partial 的结论里**不许**出现「整体通过/全部通过」", partial_text)
check("未测" in partial_text,
      "结论里点明「未测」这两个字", partial_text)
# ⚠️ 2026-11-13 用户改的措辞: **不许**说「需人工确认是否放行」——
#    工人**没有**「放行」的权限, 他能做的就是**再测一遍** ⇒ 提示词必须
#    指向一个**工人做得到的动作**: 「请重测这些未测项」。
check("重测" in partial_text,
      "⚠️ partial 的结论要指向「重测」这个工人做得到的动作", partial_text)
check("放行" not in partial_text,
      "⚠️ partial 的结论里**不许**说「放行」(工人没那个权限)", partial_text)
check(STATUS_CONCLUSION.get("passed", "").find("已测项目全部通过") >= 0,
      "passed 的结论没被改坏(全测过的时候还是要说通过)")

tpl = open(os.path.join(HERE, "server", "templates", "report.html.j2"),
           encoding="utf-8").read()
# ⚠️ 只看**印出来的字** —— 模板里 `{# … #}` 是给我们自己看的注释
#    (那里说「明确这轮能不能放行」是**结论语义**的说明, 不是给工人看的提示词)
#    ⇒ 判「不许出现放行」时得先把注释剥掉, 否则这条断言钉的是注释。
tpl_visible = re.sub(r"\{#[\s\S]*?#\}", "", tpl)
check('run.status == "partial"' in tpl,
      "报告模板里有 partial 的专门一段")
check("压根没测" in tpl,
      "⚠️ 报告顶上那句话里点明「压根没测」")
check("不是「整体通过」" in tpl or "不是「整体通过」" in tpl.replace(" ", ""),
      "报告顶上那句话明说「不是整体通过」")
# ⚠️ 措辞(2026-11-13 用户改的): 报告要叫工人**去重测**, 不是问他「放不放行」
check("请重测这些未测项" in tpl,
      "⚠️ 报告顶上那句话要请工人「重测这些未测项」")
check("放行" not in tpl_visible,
      "⚠️ 报告**印出来的字**里**不许**出现「放行」",
      [l for l in tpl_visible.splitlines() if "放行" in l][:3])
check("需重测" in tpl,
      "「未测项明细」那一节的标题也改成了「需重测」")
# 颜色: partial **不许**是绿色(绿色 = 「全过」)
m = re.search(r"\.st-partial\s*\{[^}]*\}", tpl)
check(m is not None, "报告模板里有 .st-partial 的样式")
check(m is not None and "2e7d32" not in m.group(0),
      "⚠️ partial 的色块**不是绿色**(绿色是「全过」的颜色)", m.group(0) if m else "")
check(m is not None and ("ef6c00" in m.group(0) or "f57c00" in m.group(0)),
      "partial 的色块是橙色(警告色)", m.group(0) if m else "")


# ══════════════════════════════════════════════════════════════════════
section("【4】界面: **那个大结论块不许再写「整体通过」**")
# ══════════════════════════════════════════════════════════════════════
app_js = open(os.path.join(HERE, "static", "app.js"), encoding="utf-8").read()
css = open(os.path.join(HERE, "static", "style.css"), encoding="utf-8").read()
m = re.search(r"const SUMMARY_STATUS_TEXT = \{(.*?)\};", app_js, re.S)
check(m is not None, "找到 SUMMARY_STATUS_TEXT")
block = m.group(1) if m else ""
pm = re.search(r"partial:\s*'([^']*)'", block)
check(pm is not None, "SUMMARY_STATUS_TEXT 里有 partial")
check(pm is not None and "整体通过" not in pm.group(1),
      "⚠️ partial 的界面文字里**不许**出现「整体通过」", pm.group(1) if pm else "")
check(pm is not None and "未测" in pm.group(1),
      "界面文字点明「未测」", pm.group(1) if pm else "")
check(pm is not None and "重测" in pm.group(1),
      "⚠️ 界面文字要指向「重测」(工人做得到的动作)", pm.group(1) if pm else "")
check(pm is not None and "放行" not in pm.group(1),
      "⚠️ 界面文字里**不许**说「放行」", pm.group(1) if pm else "")
# 界面上那条未测横幅(env-note)也是同一套措辞
index_html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
check("请重测这" in index_html,
      "界面那块未测卡片写着「请重测这 N 项」(点名**哪几项**要补测)")
check("放行" not in index_html,
      "⚠️ 整个界面里**不许**出现「放行」",
      [l.strip() for l in index_html.splitlines() if "放行" in l][:3])
mc = re.search(r"\.summary-status\.partial\s*\{[^}]*\}", css)
check(mc is not None, "style.css 里有 .summary-status.partial")
check(mc is not None and "2e7d32" not in mc.group(0),
      "⚠️ 界面上的 partial **不是绿色**", mc.group(0) if mc else "")

# 界面上的「整体通过」只许出现在 passed 分支
seg = app_js[app_js.find("const SUMMARY_STATUS_TEXT"):]
seg = seg[:seg.find("};")]
passed_seg = seg[seg.find("passed:"):seg.find("failed:")]
check("整体通过" in passed_seg,
      "「整体通过」四个字只出现在 passed 那一行")
for other in ("partial:", "failed:", "skipped:", "stopped:", "error:"):
    i = seg.find(other)
    line = seg[i:seg.find("\n", i)]
    check("整体通过" not in line,
          f"{other} 那一行里没有「整体通过」", line)


# ══════════════════════════════════════════════════════════════════════
section("【5】口径没被顺手改坏: **通过率分母仍然是「已测项」**")
# ══════════════════════════════════════════════════════════════════════
# ⚠️ 这一条以前是 `... if summary else True` ⇒ summary 永远是 None ⇒
#   **恒真**(断言了个寂寞)。现在**真跑一轮**拿真 summary 来对账。
_st, _summ = asyncio.run(run_round([
    {"name": "p_a", "status": "passed"},
    {"name": "p_b", "status": "passed"},
    {"name": "s_c", "status": "skipped", "error": "卡槽是空的"},
]))
check(_st == "partial", "2 项过了 + 1 项没测 ⇒ 整轮判 partial", _st)
check(_summ.get("total") == 2,
      "⚠️ 分母(total)只数**已测项** —— 没测的那项不计入(§9.2 的规矩没动)",
      _summ)
_den = (_summ.get("passed", 0) + _summ.get("failed", 0)
        + _summ.get("error", 0))
check(_den == _summ.get("total"),
      "⚠️ 通过率分母 = passed + failed + error(= total)",
      (_den, _summ.get("total")))
check(_summ.get("skipped") == 1,
      "未测项**单独**记在 skipped 里(不混进分母, 但也不丢)", _summ)
check("未测项不计入" in tpl or "不计入通过率" in tpl,
      "报告里仍然写明「未测项不计入通过率」")

# ══════════════════════════════════════════════════════════════════════
section("【6】「请重测」这个信号要**一眼看得见**(2026-11-13 用户提的)")
# 用户原话: 「我总感觉那个让工人重测的信号不是太明显」
# 病根: 未测的提示原来只是**标题下面一行小字** ⇒ 工人扫一眼就略过了。
# ⇒ 界面: 一整块橙色卡片(标题大字 + 哪几项没测 + 口径);
#   报告: 顶上横幅加大标题 + 单独列出「没测的项目」;
#   两边: 每一个没测的项**当场**打个「未测」牌(不能只靠一个颜色图标)。
# ══════════════════════════════════════════════════════════════════════

# ── 界面 ──
# ⚠️ 认的是**完整的 class 名** —— 只写 "untested-banner" 的话,
#    "untested-banner-t" / "-names" / "-note" 三个子元素都算命中 ⇒
#    把整块卡片退回一行小字了也照样绿。
check('class="untested-banner"' in index_html,
      "⚠️ 界面上有一整块「未测」卡片(.untested-banner), 不是一行小字")
check("untested-banner-t" in index_html and "请重测这" in index_html,
      "卡片标题里写着「请重测这 N 项」")
check('class="untested-banner-names"' in index_html,
      "卡片里**单独列出**没测的是哪几项(工人要知道补哪几项)")
check('class="row-tag-untested"' in index_html,
      "每一个没测的项那一行打个「未测」牌")
check("本轮结论不是「整体通过」" in index_html,
      "卡片里写明本轮结论不是「整体通过」")
# ⚠️ 不许是绿色 —— 绿色 = 「过了」的颜色, 工人一眼扫过去就略过了
css = open(os.path.join(HERE, "static", "style.css"), encoding="utf-8").read()
mb = re.search(r"\.untested-banner\s*\{[^}]*\}", css)
check(mb is not None, "style.css 里有 .untested-banner")
check(mb is not None and "2e7d32" not in mb.group(0),
      "⚠️ 未测卡片**不是绿色**", mb.group(0) if mb else "")
mr = re.search(r"\.row-tag-untested\s*\{[^}]*\}", css)
check(mr is not None, "style.css 里有 .row-tag-untested")
check(mr is not None and "2e7d32" not in mr.group(0),
      "⚠️ 「未测」牌**不是绿色**", mr.group(0) if mr else "")
check(mr is not None and "ef6c00" in mr.group(0),
      "「未测」牌是橙色(警告色, 跟 failed 的红区分开)", mr.group(0) if mr else "")

# ── 报告 ──
check("warn-strong" in tpl, "报告顶上那块横幅是醒目版(.warn-strong)")
check("请重测这 {{ summary.skipped }} 项" in tpl,
      "⚠️ 报告横幅的大标题写「请重测这 N 项」")
check('class="untested-names"' in tpl, "报告横幅里单独列出「没测的项目」")
# ⚠️ **两处**表头都要打(有指标的项 / 没指标的项) —— 少一处就有项没牌
check(tpl.count('class="untested-tag"') >= 2,
      "报告逐项段里给没测的项打「未测」牌(有指标/没指标两处都要)",
      tpl.count('class="untested-tag"'))
mt = re.search(r"\.untested-tag\s*\{[^}]*\}", tpl)
check(mt is not None and "2e7d32" not in (mt.group(0) if mt else ""),
      "⚠️ 报告里的「未测」牌**不是绿色**", mt.group(0) if mt else "")
mw = re.search(r"\.warn-box\.warn-strong\s*\{[^}]*\}", tpl)
check(mw is not None, "报告里有 .warn-box.warn-strong 的样式")

# 整轮那一步是 async —— 跑完再汇总
asyncio.run(case2())

print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
sys.exit(0 if not FAILS else 1)

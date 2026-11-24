"""回归测试: **报告要真的渲染出来看**(2026-11-16 全项目复查的 G 组)。

病根: 到今天为止, 关于报告的断言**全是 grep 源码** —— 「模板里有这句
就行」⇒ 模板里那句话在**什么条件下**才渲染、渲染出来长什么样, **没人
真的看过**。于是有过这种事:
  · 源码里写了 `**强调**` ⇒ 模板是 HTML, **不跑 markdown** ⇒ 纸上就印出
    两颗星号(U 盘 INDEX.csv 那边是纯文本, 同样原样印);
  · 结论那句「有未测项」在 `{% if run.status == "partial" %}` 里 ⇒ 别的
    状态根本不渲染;
  · 「没通过」里 failed 和 error 用同一句提示词 ⇒ 把「这一项没测成」也说
    成「设备没过」⇒ **误杀好板**。

这一份测试**真的把模板渲染出来**, 一档一档地看纸上到底写了什么:
  ① failed  档  ⇒ 结论说「不合格, 需返修」, 点名是哪几项;
  ② 只有 error 档 ⇒ 结论**不许**说「需返修」(那是误杀好板);
  ③ partial 档 ⇒ 说「请重测这 N 项」, 点名没测的是哪几项;
  ④ skipped 档 ⇒ 「不构成合格判定」;
  ⑤ **渲染出来的纸面上不许出现 markdown 星号**;
  ⑥ 每一档的「整体结论」那一行都要有中文结论(不能只剩一个英文状态词)。

**不碰生产**: 只渲染, 不导出 PDF, 不写 reports/pdf/, 不碰 history.db。
跑法: .venv/bin/python -m tests.test_report_rendering
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import report as report_mod                      # noqa: E402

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


def mk_run(status, summary, results=None, **kw):
    run = {
        "id": 4242, "sn": "SN-RENDER-0001", "operator": "甲",
        "status": status, "started_at": 1000, "finished_at": 2000,
        "summary": summary,
        "config": {"tests": {}},
    }
    run.update(kw)
    return run


def render(run, results=None):
    # clock_skew="" ⇒ 明确说「这一轮没有旁挂」(不去读盘上的时钟锚点文件)
    return report_mod.render_html(run, results or [], "SN-RENDER-0001.pdf",
                                  clock_skew="")


def conclusion_row(html):
    """抽出「整体结论」那一行 —— 只看它, 免得别处的字混进来。"""
    m = re.search(r"<tr><td>整体结论</td><td>(.*?)</td></tr>", html, re.S)
    return m.group(1) if m else ""


# ══════════════════════════════════════════════════════════════════════
section("【1】failed 档: 结论说「不合格, 需返修」, 并且点名是哪几项")
# ══════════════════════════════════════════════════════════════════════
html = render(mk_run("failed", {
    "total": 2, "passed": 1, "failed": 1, "error": 0,
    "skipped": 0, "not_run": 0, "planned": 2,
}), [{"test_name": "cpu", "status": "failed",
      "error": "压测第 3 分钟温度到 112 度, 板子自己重启了"}])
row = conclusion_row(html)
check(bool(row), "「整体结论」那一行渲染出来了", html[:0])
check("存在失败项" in row, "结论说「存在失败项」", row)
check("不合格" in row and "返修" in row, "结论说「不合格, 需返修」", row)
check("⚠ 本轮有 1 项未通过" in html,
      "顶上那块红色横幅点名「有 1 项未通过」", None)
check("CPU 压力" in html, "横幅里**点名**是哪一项", None)
check("压测第 3 分钟温度到 112 度" in html,
      "失败原因印在纸上(工人能照着查)", None)

# ══════════════════════════════════════════════════════════════════════
section("【2】**只有「没测成」的那一档**: 不许说「需返修」(误杀好板)")
# ══════════════════════════════════════════════════════════════════════
html2 = render(mk_run("failed", {
    "total": 1, "passed": 0, "failed": 0, "error": 1,
    "skipped": 0, "not_run": 0, "planned": 1,
}), [{"test_name": "gpu", "status": "error",
      "error": "glmark2 不在 —— 这一项没测成"}])
row2 = conclusion_row(html2)
check("测不成不作数" in row2,
      "结论说「测不成不作数」", row2)
check("不代表板子不合格" in row2,
      "⚠️ 结论点明「不代表板子不合格」(工具缺失不是板子的锅)", row2)
check("需返修" not in row2,
      "⚠️⚠️ 结论里**不许**出现「需返修」(那会把好板子送去返修)", row2)
check("这一项没测成" in html2,
      "顶上的横幅把「没测成」和「设备没过」分开说", None)

# ══════════════════════════════════════════════════════════════════════
section("【3】partial 档: 说「请重测这 N 项」, 点名没测的是哪几项")
# ══════════════════════════════════════════════════════════════════════
html3 = render(mk_run("partial", {
    "total": 2, "passed": 2, "failed": 0, "error": 0,
    "skipped": 1, "not_run": 0, "planned": 3,
}), [{"test_name": "cpu", "status": "passed"},
     {"test_name": "usb", "status": "passed"},
     {"test_name": "tfcard", "status": "skipped",
      "error": "卡槽是空的, 插了卡再测"}])
row3 = conclusion_row(html3)
check("有未测项" in row3, "结论说「有未测项」", row3)
check("整体通过" not in row3,
      "⚠️ 结论那一行**不许**出现「整体通过」", row3)
check("请重测这 1 项" in html3, "顶上横幅写「请重测这 1 项」", None)
check("TF 卡" in html3, "横幅里点名没测的是哪一项", None)
check("卡槽是空的" in html3, "没测的原因印在纸上", None)
check("未测项不计入通过率" in html3, "口径写明了(未测项不计入通过率)", None)

# ══════════════════════════════════════════════════════════════════════
section("【4】skipped 档: 不许看起来像「通过了」")
# ══════════════════════════════════════════════════════════════════════
html4 = render(mk_run("skipped", {
    "total": 0, "passed": 0, "failed": 0, "error": 0,
    "skipped": 3, "not_run": 0, "planned": 3,
}), [])
row4 = conclusion_row(html4)
check("不构成合格判定" in row4, "结论说「不构成合格判定」", row4)
check("全部通过" not in row4 and "整体通过" not in row4,
      "⚠️ 这一档里**不许**出现「全部通过/整体通过」", row4)
check("本次未实际执行任何测试项" in html4,
      "顶上说明「一项都没实际执行」", None)

# ══════════════════════════════════════════════════════════════════════
section("【5】**纸上不许出现 markdown 星号**(模板是 HTML, 不跑 markdown)")
# ══════════════════════════════════════════════════════════════════════
# ⚠️ 只看**纸上真看得见的字** —— <style> 里的 CSS 注释不进纸面
#    (模板里那些 CSS 注释满是 `**`, 它们是源码注释, 不是印出来的字)。
#    ⇒ 先把 <style> 整块去掉, 再把标签剥掉, 剩下的才是纸面上的文字。
def visible_text(h):
    h = re.sub(r"<style\b.*?</style>", " ", h, flags=re.S | re.I)
    h = re.sub(r"<!--.*?-->", " ", h, flags=re.S)
    h = re.sub(r"<[^>]+>", " ", h)
    return h


for name, h in (("failed", html), ("error", html2),
                ("partial", html3), ("skipped", html4)):
    stars = visible_text(h).count("**")
    check(stars == 0,
          "⚠️ %s 档渲染出来的**纸面文字**里没有 `**` (两颗星号会原样印出来)" % name,
          stars)

# ══════════════════════════════════════════════════════════════════════
section("【6】每一档都要有**中文结论**(不能只剩一个英文状态词)")
# ══════════════════════════════════════════════════════════════════════
for name, h in (("failed", html), ("error", html2),
                ("partial", html3), ("skipped", html4)):
    row = conclusion_row(h)
    # 状态词(st-failed 之类)+ 后面那句中文
    body = re.sub(r"<[^>]+>", " ", row)
    body = re.sub(r"\s+", " ", body).strip()
    check(len(body) > 12,
          "%s 档的「整体结论」那一行有中文结论(不只是状态词)" % name,
          body)

print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
for f in FAILS:
    print("  ✗ " + f)
sys.exit(0 if not FAILS else 1)

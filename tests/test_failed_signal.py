"""回归测试: **「没通过」的信号也要一眼看得见**(2026-11-13 用户提的)

**用户原话**: 「有失败项的时候也需要这样提醒没通过, 让工人检查挑出来检查一下。」

**病根(改之前的样子)**
    界面上: 只有标题那一句「8 通过 / 1 失败 / 0 跳过」+ 下面明细里那一行
    失败原因 ⇒ 失败的项**混在**一长串测试项里, 工人得自己从头扫到尾找
    「哪几项没过」; 报告上: 只有「整体结论」那一行「❌ 存在失败/错误项 ——
    不合格, 需返修」, **看不出是哪几项**。
    ⇒ 「挑出来检查」这件事没法做。

**新规矩**
    ① 界面顶部多一块**红色卡片**: 「⚠ 本次有 N 项未通过 —— 请检查这 N 项」
       + **单独列出是哪几项** + 一句「请逐项检查设备」;
    ② 每个没通过的项那一行打一个红色「**未通过**」小牌;
    ③ 报告顶上多一块**红色横幅**(同样的三样), 逐项段也打「未通过」牌;
    ④ **红色是「没通过」(设备不合格), 橙色是「未测」(要补测)** —— 两种颜色
       **必须分开**: 混在一起就成了吓人(§8.2: 红色只给真故障);
    ⑤ **failed 和 error 都算「没通过」** —— error 是这一项**没测成**(工具缺失
       之类), 但它同样**没过**, 同样要工人去查 ⇒ 一并挑出来;
    ⑥ ⚠️ **判定口径一个字没动** —— 还是 failed 优先于 partial, 通过率分母不变。

**这个测试盯的**: 界面卡片与行内牌 + 报告横幅与逐项牌 + 前端挑项口径
(failed+error) + 两块卡片的颜色不许串。

跑法: .venv/bin/python -m tests.test_failed_signal
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server.db import decide_run_status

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


app_js = open(os.path.join(HERE, "static", "app.js"), encoding="utf-8").read()
index_html = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
css = open(os.path.join(HERE, "static", "style.css"), encoding="utf-8").read()
tpl = open(os.path.join(HERE, "server", "templates", "report.html.j2"),
           encoding="utf-8").read()


# ══════════════════════════════════════════════════════════════════════
section("【1】判定口径**一个字没动**(failed 还是最重的那一档)")
# ══════════════════════════════════════════════════════════════════════
check(decide_run_status({"total": 3, "passed": 1, "failed": 1, "error": 1,
                          "skipped": 0, "not_run": 0, "aborted": 0}) == "failed",
      "有失败项 ⇒ failed(没被「有未测项」盖住)")
check(decide_run_status({"total": 3, "passed": 2, "failed": 0, "error": 0,
                          "skipped": 1, "not_run": 0, "aborted": 0}) == "partial",
      "只有未测项 ⇒ partial(不受这次改动影响)")


# ══════════════════════════════════════════════════════════════════════
section("【2】界面: 顶部一块**红色卡片**, 点名是哪几项")
# ══════════════════════════════════════════════════════════════════════
check('class="failed-banner"' in index_html,
      "⚠️ 界面上有一块「未通过」卡片(.failed-banner)")
check('class="failed-banner-t"' in index_html and "请检查这" in index_html,
      "卡片标题写着「请检查这 N 项」")
check('class="failed-banner-names"' in index_html,
      "卡片里**单独列出**没通过的是哪几项(工人要「挑出来检查」)")
check("逐项检查" in index_html,
      "卡片里写明「请逐项检查设备」")
check('class="row-tag-failed"' in index_html,
      "每个没通过的项那一行打个「未通过」牌")
check("未通过</span>" in index_html,
      "牌子上写的是「未通过」三个字")

mb = re.search(r"\.failed-banner\s*\{[^}]*\}", css)
check(mb is not None, "style.css 里有 .failed-banner")
# ⚠️ 认的是**底色**和**左边条的颜色** —— 只认 "c62828" 的话, 别人把底色
#    换成橙色(留着边框的红色)照样绿。
check(mb is not None and "background: #ffebee" in mb.group(0),
      "⚠️ 未通过卡片是**红底**(设备不合格)", mb.group(0) if mb else "")
check(mb is not None and "border-left: 6px solid #c62828" in mb.group(0),
      "未通过卡片左边是**粗红条**", mb.group(0) if mb else "")
check(mb is not None and "#fff3e0" not in mb.group(0),
      "⚠️ 未通过卡片**不是橙底**(那是「未测」的底色)", mb.group(0) if mb else "")
mr = re.search(r"\.row-tag-failed\s*\{[^}]*\}", css)
check(mr is not None, "style.css 里有 .row-tag-failed")
check(mr is not None and "c62828" in mr.group(0),
      "「未通过」牌是红色", mr.group(0) if mr else "")
check(mr is not None and "2e7d32" not in mr.group(0),
      "⚠️ 「未通过」牌**不是绿色**(绿色 = 「过了」的颜色)", mr.group(0) if mr else "")

# ⚠️ 红色(没通过) 与 橙色(未测) 必须**分开** —— 混了就成了吓人
mu = re.search(r"\.untested-banner\s*\{[^}]*\}", css)
check(mu is not None and "c62828" not in mu.group(0),
      "⚠️ 未测那块**不是红色**(「要补测」不是「设备不合格」)",
      mu.group(0) if mu else "")
check(mu is not None and "ef6c00" in mu.group(0),
      "未测那块还是橙色", mu.group(0) if mu else "")
muf = re.search(r"\.row-tag-untested\s*\{[^}]*\}", css)
check(muf is not None and "c62828" not in muf.group(0),
      "⚠️ 「未测」牌**不是红色**", muf.group(0) if muf else "")


# ══════════════════════════════════════════════════════════════════════
section("【3】前端挑项口径: **failed 和 error 都算「没通过」**")
# ══════════════════════════════════════════════════════════════════════
m = re.search(r"const notPassedItems = computed\(\(\) =>(.*?)\);", app_js, re.S)
check(m is not None, "找到 notPassedItems")
block = m.group(1) if m else ""
check("failed" in block and "error" in block,
      "⚠️ failed **和** error 都要挑出来(error = 这一项没测成, 同样没过)",
      block.strip()[:120])
m2 = re.search(r"const notPassedText = computed\(\(\) =>(.*?)\);", app_js, re.S)
check(m2 is not None and "notPassedItems" in m2.group(1),
      "notPassedText 把挑出来的项名拼起来")
check("notPassedItems, notPassedText" in app_js,
      "两个 computed 都导出给模板用了")


# ══════════════════════════════════════════════════════════════════════
section("【4】报告: 顶上**红色横幅** + 逐项「未通过」牌")
# ══════════════════════════════════════════════════════════════════════
check("fail-strong" in tpl, "报告里有 .warn-box.fail-strong")
check("项未通过 —— 请检查这" in tpl,
      "⚠️ 报告横幅的大标题写「请检查这 N 项」")
check('class="failed-names"' in tpl, "报告横幅里单独列出「没通过的项目」")
check('class="failed-tag"' in tpl, "报告逐项段里给没通过的项打「未通过」牌")
# ⚠️ **两处**表头都要打(有指标的项 / 没指标的项)
check(tpl.count('class="failed-tag"') >= 2,
      "逐项段两处表头都打了牌", tpl.count('class="failed-tag"'))
mf = re.search(r"\.failed-tag\s*\{[^}]*\}", tpl)
check(mf is not None and "c62828" in (mf.group(0) if mf else ""),
      "报告里的「未通过」牌是红色", mf.group(0) if mf else "")
check(mf is not None and "2e7d32" not in (mf.group(0) if mf else ""),
      "⚠️ 报告里的「未通过」牌**不是绿色**", mf.group(0) if mf else "")
mfs = re.search(r"\.warn-box\.fail-strong\s*\{[^}]*\}", tpl)
check(mfs is not None, "报告里有 .warn-box.fail-strong 的样式")
# 后端得把 failed/error 那几项交给模板
report_py = open(os.path.join(HERE, "server", "report.py"), encoding="utf-8").read()
check("failed_cases" in report_py,
      "report.py 里算出了 failed_cases(failed + error)")
check(re.search(r'failed_cases\s*=\s*\[c for c in cases if c\["status"\] in \("failed", "error"\)\]',
                 report_py) is not None,
      "⚠️ failed_cases 收的是 failed **和** error")
check("failed_cases=failed_cases" in report_py,
      "failed_cases 传进模板了(不然模板里那个 for 拿不到东西)")


print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
sys.exit(0 if not FAILS else 1)

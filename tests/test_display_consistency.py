"""回归测试: **展示面跟上后端**(2026-11-16 全项目复查)。

这一批查的是「**印出来/显示出来的东西**」本身 —— 前面那份
`tests/test_frontend_display.js` 查的是**行为**(动态跑一遍前端的逻辑),
这份查的是**文本和模板**。

**为什么要单独查文本**: 有一类毛病**行为测试抓不到** ——
  · markdown 的 `**` 漏到纸上(报告模板是 HTML, **不跑 markdown** ⇒
    `**强调**` 就是纸上**两颗星号**; U 盘上的 INDEX.csv 是纯文本, 同理);
  · 措辞里出现了**工人做得到的动作之外**的要求(「需人工确认放行」——
    工人**没有**放行的权限, 他能做的就是**再测一遍**);
  · 措辞里出现了**读不懂的数**(「缺失 0 个关键工具」—— 「0 个」比不说还吓人);
  · 颜色分家(红色 = 没通过 / 橙色 = 未测 / 绿色 = 全过)被弄混。

跑法: .venv/bin/python -m tests.test_display_consistency
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

FAILS = []
CHECKS = 0


def check(cond, msg, extra=""):
    global CHECKS
    CHECKS += 1
    if cond:
        print("    ✓ " + msg)
    else:
        FAILS.append(msg)
        print("    ✗ " + msg + ("  → " + str(extra) if extra else ""))


def section(title):
    print("\n" + title)


def read(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as fh:
        return fh.read()


index_html = read("static", "index.html")
app_js = read("static", "app.js")
css = read("static", "style.css")
tpl = read("server", "templates", "report.html.j2")
report_py = read("server", "report.py")
wifi_py = read("server", "tests", "wifi.py")


def strip_html_comments(s):
    return re.sub(r"<!--[\s\S]*?-->", "", s)


def strip_jinja_comments(s):
    return re.sub(r"\{#[\s\S]*?#\}", "", s)


def strip_css_comments(s):
    return re.sub(r"/\*[\s\S]*?\*/", "", s)


def strip_py_comments(s):
    """把 Python 的 `#` 注释去掉 —— 只留**真正会印给工人看**的字。

    (用 tokenize 而不是正则: 正则会把字符串里的 `#` 也当成注释起点。)
    """
    import io
    import tokenize
    out = []
    try:
        for tok in tokenize.generate_tokens(io.StringIO(s).readline):
            if tok.type == tokenize.COMMENT:
                continue
            out.append(tok.string)
    except tokenize.TokenError:
        return s
    return " ".join(out)


# ══════════════════════════════════════════════════════════════════════
section("【1】**markdown 星号不许漏到纸上/屏幕上**")
# ══════════════════════════════════════════════════════════════════════
# 报告模板是 HTML(不跑 markdown), U 盘 INDEX.csv 是纯文本 ⇒ 两边都原样印。
# 界面同理(浏览器不跑 markdown)。

tpl_visible = strip_css_comments(strip_jinja_comments(tpl))
# ⚠️ index.html 里有一整块 <style> ⇒ 里面的 CSS 注释也得剥掉
html_visible = strip_css_comments(strip_html_comments(index_html))
# app.js 里只查**字符串字面量**(注释里写 `**` 没关系)
app_strings = re.findall(r"'([^'\n]*)'", app_js) + re.findall(r'"([^"\n]*)"', app_js)
# WiFi 那个模块的**代码**(去掉注释)—— 注释里可以说「以前写的是…」
wifi_code = strip_py_comments(wifi_py)

for name, text in (("报告模板", tpl_visible), ("界面模板", html_visible)):
    bad = [l.strip() for l in text.splitlines() if "**" in l]
    check(not bad, f"{name}的可见文字里没有 `**`", bad[:3])

bad_app = [s for s in app_strings if "**" in s]
check(not bad_app, "app.js 的字符串里没有 `**`", bad_app[:3])

# report.py 的结论句是**原样**进 PDF 和 INDEX.csv 的
for key in ("passed", "partial", "failed", "error", "skipped", "stopped"):
    m = re.search(r'"%s":\s*"([^"]*)"' % key, report_py)
    check(m is not None and "**" not in m.group(1),
          f"结论表里 {key} 那一句没有 `**`", m.group(1) if m else "(没找到)")


# ══════════════════════════════════════════════════════════════════════
section("【2】措辞: **提示词要指向工人做得到的动作**")
# ══════════════════════════════════════════════════════════════════════
# 工人**没有**「放行」的权限(那是质检的事) ⇒ 不许把话说到那里去。
check("需人工确认放行" not in wifi_code,
      "WiFi 跳过原因里没有「需人工确认放行」")
check("放行" not in wifi_code,
      "WiFi 那一整个模块的**代码**里没有「放行」",
      [l.strip() for l in wifi_code.splitlines() if "放行" in l][:3])
check("请重测这一项" in wifi_code,
      "WiFi 跳过原因指向「重测这一项」(工人做得到的动作)")
check("手打确认词" not in index_html,
      "⚠️ 界面没有「要手打确认词」那句(实现里根本没有确认词)")
check("放行" not in html_visible,
      "⚠️ 整个界面里没有「放行」",
      [l.strip() for l in html_visible.splitlines() if "放行" in l][:3])


# ══════════════════════════════════════════════════════════════════════
section("【3】**没测成 ≠ 设备不合格**(提示词要分两拨)")
# ══════════════════════════════════════════════════════════════════════
# error = 这一项**没测成**(工具/环境问题) ⇒ 对它说「检查设备」= 把跟板子
# 无关的问题算到板子头上 ⇒ 好板子被误判不合格(误杀好板 > 漏判边缘板)。

check("failed_measure_only" in report_py,
      "结论表里有「只有没测成的项」这一档(跟「有真失败」分开说)")
m = re.search(r"def status_conclusion\(status[^)]*failed[^)]*error[^)]*\)",
              report_py)
check(m is not None,
      "status_conclusion 收 failed / error 两个计数(分得开两拨)")
check("failed_only_cases" in report_py and "error_only_cases" in report_py,
      "report.py 把两拨分开算了")
check("failed_only_cases=failed_only_cases" in report_py,
      "两拨都传进模板了")
check("failed_only_cases" in tpl and "error_only_cases" in tpl,
      "报告横幅按两拨分开写提示词")
check("这一项没测成" in tpl,
      "⚠️ 报告里说清了「没测成」不是板子的锅")
check("这一项没测成" in index_html,
      "⚠️ 界面上也说清了「没测成」不是板子的锅")

check("notPassedFailedItems" in app_js and "notPassedErrorItems" in app_js,
      "前端把 failed / error 分成两个 computed")
check("notPassedFailedItems" in index_html and "notPassedErrorItems" in index_html,
      "红卡片按两拨分开写")


# ══════════════════════════════════════════════════════════════════════
section("【4】**颜色分家**: 红=没通过 / 橙=未测 / 绿=全过")
# ══════════════════════════════════════════════════════════════════════
# ⚠️ 2026-11-16 复查发现: 历史列表那一列是 `status-' + h.status` ⇒
# 「有未测项」(partial) 原来**根本没有颜色** ⇒ 渲染成默认的黑,
# 跟绿色的「整体通过」长得一模一样。

for cls, want, why in ((".status-partial", "#ef6c00", "有未测项 ⇒ 橙色(要补测)"),
                        (".status-skipped", "#607d8b", "一项都没测 ⇒ 灰蓝"),
                        (".status-failed", "#c62828", "没通过 ⇒ 红色"),
                        (".status-passed", "#2e7d32", "全过 ⇒ 绿色")):
    m = re.search(re.escape(cls) + r"\s*\{[^}]*\}", css)
    check(m is not None and want in m.group(0),
          f"{cls} 是 {want} ({why})", m.group(0) if m else "(没找到)")
m = re.search(r"\.status-partial\s*\{[^}]*\}", css)
check(m is not None and "2e7d32" not in m.group(0),
      "⚠️ partial **不是绿色**(绿色=全过)", m.group(0) if m else "")
m = re.search(r"\.status-skipped\s*\{[^}]*\}", css)
check(m is not None and "c62828" not in m.group(0),
      "⚠️ skipped **不是红色**(红色=没通过)", m.group(0) if m else "")

# 药丸那一份
for cls in (".status-pill.partial", ".status-pill.stopped"):
    m = re.search(re.escape(cls) + r"\s*\{[^}]*\}", css)
    check(m is not None, f"有 {cls} 的样式(不然渲染成裸文字)", m.group(0) if m else "")


# ══════════════════════════════════════════════════════════════════════
section("【5】汇总标题的口径**跟那两块卡片对齐**")
# ══════════════════════════════════════════════════════════════════════
# 以前: 「N 通过 / M 失败 / K 跳过」
#   · 「失败」跟红卡片上的「未通过」是**两套词**;
#   · 「跳过」只数 skipped ⇒ **中途停止没跑到的那批不见了**。
m = re.search(r'<h1 class="summary-title">(.*?)</h1>', html_visible, re.S)
check(m is not None, "找得到汇总标题")
title = m.group(1) if m else ""
check("未通过" in title and "未测" in title,
      "标题用的是「未通过」「未测」", title.strip()[:200])
check("notPassedItems.length" in title,
      "「未通过」= failed + error(跟红卡片同一个桶)", title.strip()[:200])
check("notTestedItems.length" in title,
      "「未测」= skipped + stopped(中途停止那批也算)", title.strip()[:200])
check("跳过" not in title and "失败 /" not in title,
      "⚠️ 标题里不再有「跳过」「失败」那两套旧词", title.strip()[:200])


# ══════════════════════════════════════════════════════════════════════
section("【6】依赖 banner 不许印「缺失 0 个关键工具」")
# ══════════════════════════════════════════════════════════════════════
check("depsBannerTitle" in index_html,
      "标题改用算出来的 depsBannerTitle")
check("depsBannerTitle" in app_js, "app.js 里算出了 depsBannerTitle")
check("depsOtherMissing" in index_html and "depsOtherMissing" in app_js,
      "非关键工具没就绪的那些也列出来")
m = re.search(r"const depsBannerTitle = computed\(\(\) =>(.*?)\n        \}\);", app_js, re.S)
block = m.group(1) if m else ""
check("critical_missing" in block and "critical_broken" in block,
      "标题按关键工具那两张表来判", block.strip()[:160])
check("0 个" not in html_visible,
      "⚠️ 界面里没有「0 个」那种读不懂的说法",
      [l.strip() for l in html_visible.splitlines() if "0 个" in l][:3])


# ══════════════════════════════════════════════════════════════════════
section("【7】弹窗外面**不许**等于「跳过」")
# ══════════════════════════════════════════════════════════════════════
check('@click.self="tfSkip"' not in index_html,
      "TF 卡弹窗: 点外面不跳过")
check('@click.self="ethSkip"' not in index_html,
      "网口弹窗: 点外面不跳过")
check('@click.self=' not in html_visible or
      all(x not in html_visible for x in ('@click.self="tfSkip"', '@click.self="ethSkip"')),
      "⚠️ 没有「点外面就丢一项结论」的那种绑定")


# ══════════════════════════════════════════════════════════════════════
section("【8】几个「点不动」的承诺, 实现里得真的点不动")
# ══════════════════════════════════════════════════════════════════════
check(':disabled="!hasAnyEnabled || starting"' in index_html,
      "「开始测试」: 一项没勾 **或** 请求在飞 ⇒ 按不动")
check(":disabled=\"cleanupPrompt.busy || !cleanupPrompt.ready\"" in index_html,
      "「确认删除」: 检查没过 ⇒ 按不动")
check("ready" in app_js and "cleanupPrompt.value.ready = true" in app_js,
      "检查真的过了才把 ready 置上")
check("if (!cleanupPrompt.value.ready) return;" in app_js,
      "⚠️ 动手那一道再挡一次(按钮的禁用表达式哪天改坏了还有这道)")


# ══════════════════════════════════════════════════════════════════════
section("【9】导出报错**按记录**分, 不许一个全局串")
# ══════════════════════════════════════════════════════════════════════
check("exportErrors" in app_js, "app.js 用的是按 id 记的那张表")
check("exportErrors[historyDetail.id]" in index_html,
      "历史页那条报错取的是**当前这条记录**的")
check("const exportError = ref(" not in app_js,
      "⚠️ 那个全局串已经拿掉了")


# ══════════════════════════════════════════════════════════════════════
section("【10】计时起点**不许**用本机墙钟兜底")
# ══════════════════════════════════════════════════════════════════════
# 板子的系统时钟被硬复位后退回 51.8 天前 ⇒ 用它当起点、终点却是后端
# 时间 ⇒ 读秒不是冻住就是多算两小时(2026-11-06 实测过的指纹)。
check("msg.started_at || clockNow.value" in app_js,
      "兜底改用后端基准(clockNow)")
check("msg.started_at || (Date.now() / 1000)" not in app_js,
      "⚠️ 那个本机墙钟兜底已经拿掉了")


print("\n" + ("全部通过" if not FAILS else f"有失败项 ({len(FAILS)})"))
sys.exit(0 if not FAILS else 1)

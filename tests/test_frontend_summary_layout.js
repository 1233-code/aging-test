/* 回归测试: **总结页(测试结果界面)的版式** —— 按钮排必须在**所有测试项上面**,
 * 也就是 **SN 那行下面**。
 *
 * 起因 (2026-11-13, 用户提的): 「测试结果界面, 需要把按钮都放到上面来,
 * 所有测试项上面, sn码下面位置, 不然工人可能会不知道下面有按钮。」
 *
 * 病根: 按钮排在**最后**(测试项列表下面) ⇒ 一轮十几项, 那一长串测试项
 * 就把它顶到**屏幕外** ⇒ 工人打开总结页只看到一屏测试项, **不知道下面还有
 * 按钮** ⇒「重测没测成的项」「导出 PDF 报告」「历史记录」全找不着 ⇒
 * 只能以为这一轮跑完就完了。
 *
 * 守的是 **HTML 结构**(顺序), 不是 CSS 视觉效果 —— 别的前端测试走
 * `_vue_harness` 跑 app.js 的逻辑, 碰不到 index.html; 版式得直接读文件。
 *
 * 跑法: node tests/test_frontend_summary_layout.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const { makeChecker } = require('./_vue_harness');

const { check, section, finish } = makeChecker();

/* AGING_INDEX_HTML: 指到别处就能对着**副本**跑 —— 用来验证「这个测试真的会红」:
 * 把页面改回旧版式, 断言必须失败, 否则这个测试是个摆设。 */
const INDEX_HTML = process.env.AGING_INDEX_HTML
    || path.join(__dirname, '..', 'static', 'index.html');
const src = fs.readFileSync(INDEX_HTML, 'utf8');

/* 只看总结页那一块 —— 别拿整个页面的顺序说事(配置页/历史页里也有按钮)。 */
function summaryPanel() {
    const open = src.indexOf('<section class="summary-panel">');
    if (open < 0) return null;
    let depth = 0;
    let i = open;
    while (i < src.length) {
        const nextOpen = src.indexOf('<section', i + 1);
        const nextClose = src.indexOf('</section>', i + 1);
        if (nextClose < 0) return null;
        if (nextOpen >= 0 && nextOpen < nextClose) {
            depth++;
            i = nextOpen;
        } else {
            if (depth === 0) return src.slice(open, nextClose + '</section>'.length);
            depth--;
            i = nextClose;
        }
    }
    return null;
}

const panel = summaryPanel();

section('【0】总结页能被找到');
check(panel !== null, '找到 <section class="summary-panel">');
if (!panel) { finish(); process.exit(1); }

const iActions = panel.indexOf('class="summary-actions"');
const iList = panel.indexOf('class="summary-list"');
const iHeader = panel.indexOf('class="summary-header"');
const iMeta = panel.indexOf('class="summary-run-meta"');   // SN 那行
const iReportErr = panel.indexOf('class="report-inline-note"');

section('【1】按钮排在**所有测试项上面** (这是这一版改动的正身)');
check(iActions >= 0, '总结页里有 .summary-actions');
check(iList >= 0, '总结页里有 .summary-list (逐项明细)');
check(iActions >= 0 && iList >= 0 && iActions < iList,
      '⚠️ .summary-actions 排在 .summary-list **前面** —— 工人一打开就看得见按钮',
      { iActions, iList });

section('【2】按钮排在 **SN 那行下面** (结论区正下方)');
check(iHeader >= 0, '总结页里有 .summary-header (结论区)');
check(iMeta >= 0, '总结页里有 .summary-run-meta (SN + 时间 + 耗时那一行)');
check(iHeader >= 0 && iActions > iHeader,
      '按钮排在结论区(.summary-header)下面', { iHeader, iActions });
check(iMeta >= 0 && iActions > iMeta,
      '按钮排在 SN 那行下面', { iMeta, iActions });

section('【3】按钮本身一个都不能少 (搬位置不是删东西)');
/* ⚠️ 认的是**按钮本体**, 不是「这几个字出现过」——
 * 「历史记录」这四个字在合并横幅里也有一处(「历史记录里那条现在排在最上面」)
 * ⇒ 只认字会把「按钮被删了」放过。 */
const buttons = [
    ['重新测试', /<button class="btn-primary" @click="goConfig">🔁 重新测试<\/button>/],
    ['重测失败/跳过/没跑到', /<button[\s\S]{0,200}?@click="retestNotPassed"[\s\S]{0,200}?重测失败\/跳过\/没跑到/],
    ['导出 PDF 报告 / 打开 PDF 报告', /导出 PDF 报告|打开 PDF 报告/],
    ['历史记录', /<button class="btn-secondary" @click="goHistory">📋 历史记录<\/button>/],
];
for (const [name, re] of buttons) {
    check(re.test(panel), `按钮还在: ${name}`);
}
/* 重测入口是「有未测项」时唯一的补救手段 —— 它必须在(而且要显眼) */
check(/@click="retestNotPassed"/.test(panel),
      '「重测失败/跳过/没跑到」还绑着 retestNotPassed');

section('【4】导出失败的那条说明**跟着按钮排一起搬上来了**');
check(iReportErr >= 0, '有 .report-inline-note (导出失败的原因)');
check(iReportErr >= 0 && iReportErr > iActions,
      '它在按钮排**下面**(紧贴着 —— 它解释的就是上面那个按钮)', { iActions, iReportErr });
check(iReportErr >= 0 && iReportErr < iList,
      '它也在测试项列表**上面** —— 隔着整屏测试项就成两块不相干的信息了',
      { iReportErr, iList });

section('【5】别把按钮排搬回列表末尾 (钉住这个版式)');
/* 旧版式: 按钮排在 .summary-list **后面**。这里显式说一句, 免得下一个人
 * 觉得「摆下面更整齐」就给挪回去了。 */
check(!(iActions >= 0 && iList >= 0 && iActions > iList),
      '按钮排**不在**测试项列表下面(旧版式)');
check(/summary-actions/.test(panel) && panel.indexOf('summary-actions') < panel.indexOf('summary-list'),
      '顺序: summary-actions → summary-list');

process.exit(finish());

/* 回归测试: **展示面跟上后端**(2026-11-16 全项目复查出来的那些洞)。
 *
 * 这一批全是「**界面上说的跟后端做的对不上**」的毛病 ——
 * 每一件单看都不致命, 凑在一起就是「工人看着屏幕做的决定是错的」。
 *
 * ① **上一轮的提示挂到下一轮**(runError / usbReportNote 从来不复位)
 *    症状: 一轮出过一次异常, 下一轮跑得好好的, 总结页顶上还挂着
 *    「本轮异常终止 —— 结果不作数」⇒ 工人以为这一轮也废了;
 *    「报告已存到 U 盘」同理 —— 那是**上一轮**的收尾结果。
 *
 * ② **「开始测试」连点会开两轮** + 失败弹**原生 alert**
 *    原生框会打断人, 连点两次就叠两个框 ⇒ 工人不知道刚才那下点没点着。
 *
 * ③ **导出的报错只有一个全局串** ⇒ 给 #7 补导失败, 那句报错会挂在
 *    当前展开的 #9 底下 ⇒ 工人对着 #9 的明细看 #7 的错。
 *
 * ④ **进度条是「当前是第几项」不是「做完了多少」**
 *    ⇒ 跑第 1 项时条上是 0%, 跑最后一项时永远到不了 100%。
 *
 * ⑤ **「没通过」里 failed 和 error 混成一句提示词**
 *    ⇒ 对「这一项没测成」的项也说「请逐项检查设备」⇒ 把跟板子无关的
 *    问题算到板子头上 ⇒ 好板子被误判不合格。
 *
 * ⑥ **「检查没过」但「确认删除」还能点** —— 文档写着按不动, 实现里不是。
 *
 * 跑法: node tests/test_frontend_display.js
 */
'use strict';

const fs = require('fs');
const path = require('path');

const STATIC_DIR = process.env.AGING_STATIC_DIR
    || path.join(__dirname, '..', 'static');
process.env.AGING_APP_JS = process.env.AGING_APP_JS
    || path.join(STATIC_DIR, 'app.js');

const { loadApp, makeChecker } = require('./_vue_harness');

const { check, section, finish } = makeChecker();

const INDEX_HTML = path.join(STATIC_DIR, 'index.html');

const tick = (ms) => new Promise(r => setTimeout(r, ms || 5));

const TEST_LIST = [
    { name: 'cpu', display_name: 'CPU 压力' },
    { name: 'usb', display_name: 'USB 接口' },
];

/* 可控的后端:
 *   · startMode: 'ok' | 'fail' | 'hang'
 *   · pdfFail:  补导 PDF 那一圈返回 500
 */
function makeFetch(state) {
    return function fetchStub(url, init) {
        const u = String(url);
        if (u === '/api/config') {
            return Promise.resolve({
                ok: true, status: 200,
                json: () => Promise.resolve({
                    sn: 'SN-TEST-0001',
                    tests: TEST_LIST,
                    defaults: {},
                    recommended_order: TEST_LIST.map(t => t.name),
                    report: {},
                }),
            });
        }
        if (u === '/api/test/start') {
            state.startCalls.push({ init: init || {} });
            if (state.startMode === 'hang') {
                return new Promise(() => {});      // 永远不回来
            }
            if (state.startMode === 'fail') {
                return Promise.resolve({
                    ok: true, status: 200,
                    json: () => Promise.resolve({ ok: false, error: '后端正在收尾, 稍后再试' }),
                });
            }
            return Promise.resolve({
                ok: true, status: 200,
                json: () => Promise.resolve({ ok: true, run_id: 42 }),
            });
        }
        if (u.indexOf('/api/history/') >= 0 && u.indexOf('/pdf') >= 0) {
            if (state.pdfFail) {
                return Promise.resolve({
                    ok: false, status: 500,
                    json: () => Promise.resolve({ detail: 'PDF 里没有中文字形' }),
                });
            }
            return Promise.resolve({
                ok: true, status: 200,
                json: () => Promise.resolve({ ok: true, path: '/var/lib/aging-test/reports/pdf/SN_1.pdf' }),
            });
        }
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
    };
}

async function makeApp(state) {
    state = state || {};
    state.startCalls = state.startCalls || [];
    const a = loadApp({ mount: true, fetch: makeFetch(state) });
    a.__state = state;
    await tick(20);
    return a;
}

/** 往 WS 里喂一条事件 */
async function push(a, msg) {
    const ws = a.__sockets[a.__sockets.length - 1];
    ws.onmessage({ data: JSON.stringify(msg) });
    await tick(10);
}

/** 造一份逐项结果(直接写 resultList, 免得跑真测试) */
function setResults(a, list) {
    a.resultList.value = list.map(r => ({
        name: r.name,
        display_name: r.name,
        status: r.status,
        pct: r.pct || 0,
        metrics: {},
        error: null,
    }));
}

async function main() {
    // ══════════════════════════════════════════════════════════
    section('【1】上一轮的提示**不许**挂到下一轮');
    // ══════════════════════════════════════════════════════════
    {
        const a = await makeApp();
        await push(a, {
            type: 'run_finished', run_id: 1, status: 'error',
            started_at: 1000, finished_at: 2000, sn: 'SN-1',
            error: '服务重启, 这一轮中途夭折',
        });
        check(a.runError.value.indexOf('中途夭折') >= 0,
              '这一轮出异常 ⇒ 顶上有提示', a.runError.value);

        await push(a, {
            type: 'usb_report_saved', run_id: 1,
            path: '/media/user/USB/AGING-REPORTS',
            message: '报告已存到 U 盘: /media/user/USB/AGING-REPORTS',
        });
        check(a.usbReportNote.value.indexOf('已存到 U 盘') >= 0,
              '这一轮的报告提示也挂着', a.usbReportNote.value);

        /* ⚠️ **下一轮一开始**就得清掉 —— 否则工人以为新一轮也出事了 */
        await push(a, {
            type: 'run_started', run_id: 2, mode: 'full',
            started_at: 3000, server_now: 3000,
        });
        check(a.runError.value === '',
              '⚠️ 新一轮 ⇒ 上一轮的「本轮异常终止」清掉了',
              a.runError.value);
        check(a.usbReportNote.value === '',
              '⚠️ 新一轮 ⇒ 上一轮的「报告已存到 U 盘」也清掉了',
              a.usbReportNote.value);
    }
    {
        /* 走 startTest 那条路(请求成功)也一样要清 */
        const a = await makeApp({ startMode: 'ok' });
        await push(a, {
            type: 'run_finished', run_id: 1, status: 'error',
            started_at: 1000, finished_at: 2000, sn: 'SN-1',
            error: '服务重启, 这一轮中途夭折',
        });
        check(a.runError.value !== '', '先确认有残留', a.runError.value);
        await a.startTest();
        await tick(20);
        check(a.runError.value === '',
              '⚠️ 开跑新的一轮 ⇒ 残留的异常提示清掉了',
              a.runError.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【2】「开始测试」连点**不许**开两轮, 失败**不弹**原生框');
    // ══════════════════════════════════════════════════════════
    {
        const a = await makeApp({ startMode: 'hang' });
        /* ⚠️ **不要 await** —— 那个请求永远不回来, await 就会把测试挂死 */
        a.startTest();                       // 第一个: 请求永远不回来
        await tick(20);
        check(a.starting.value === true,
              '开跑请求在飞 ⇒ starting 置位(按钮按不动)', a.starting.value);
        a.startTest();                       // 第二个: 必须被挡住
        await tick(20);
        check(a.__state.startCalls.length === 1,
              '⚠️ 连点两下只发了**一个**开跑请求',
              a.__state.startCalls.length);
        check(a.__alerts.length === 0,
              '⚠️ 没弹原生框', a.__alerts);
    }
    {
        const a = await makeApp({ startMode: 'fail' });
        await a.startTest();
        await tick(20);
        check(a.__alerts.length === 0,
              '⚠️ 开跑失败**不弹**原生 alert(会打断人, 连点会叠两个框)',
              a.__alerts);
        check(a.startError.value.indexOf('后端正在收尾') >= 0,
              '失败原因写进界面里那一行', a.startError.value);
        check(a.starting.value === false,
              '请求回来 ⇒ starting 复位(按钮又能点了)', a.starting.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【3】导出的报错**按记录**分开');
    // ══════════════════════════════════════════════════════════
    {
        const a = await makeApp({ pdfFail: true });
        await a.exportPdf(7);
        await tick(20);
        check(a.exportErrors.value[7] &&
              a.exportErrors.value[7].indexOf('中文字形') >= 0,
              '给 #7 补导失败 ⇒ 报错记在 #7 名下',
              JSON.stringify(a.exportErrors.value));
        check(!a.exportErrors.value[9],
              '⚠️ #9 名下**没有** #7 的报错(以前是一个全局串, 到处乱挂)',
              JSON.stringify(a.exportErrors.value));
        /* 汇总页那个按钮的失败也得看得见 —— 以前一句提示都没有 */
        a.runId.value = 7;
        await a.exportPdf(7);
        await tick(20);
        check(a.reportError.value.indexOf('中文字形') >= 0,
              '汇总页那个按钮的失败也说得出来(以前是「点了没反应」)',
              a.reportError.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【4】进度条 = **做完了多少**, 不是「当前是第几项」');
    // ══════════════════════════════════════════════════════════
    {
        const a = await makeApp();
        setResults(a, [
            { name: 'A', status: 'passed' },
            { name: 'B', status: 'running', pct: 50 },
            { name: 'C', status: 'pending' },
            { name: 'D', status: 'pending' },
        ]);
        /* 一项跑完(1) + 当前项一半(0.5) = 1.5/4 = 37.5% → 38 */
        check(a.overallProgress.value === 38,
              '跑完 1 项 + 当前项 50% ⇒ 38%',
              a.overallProgress.value);
        setResults(a, [
            { name: 'A', status: 'passed' },
            { name: 'B', status: 'passed' },
            { name: 'C', status: 'passed' },
            { name: 'D', status: 'passed' },
        ]);
        check(a.overallProgress.value === 100,
              '⚠️ 全跑完 ⇒ 100%(以前永远停在 91%, 骗人)',
              a.overallProgress.value);
        setResults(a, [
            { name: 'A', status: 'pending' },
            { name: 'B', status: 'pending' },
        ]);
        check(a.overallProgress.value === 0, '还没开跑 ⇒ 0%', a.overallProgress.value);
        setResults(a, [{ name: 'A', status: 'running', pct: 100 }]);
        check(a.overallProgress.value === 100,
              '最后一项跑到 100% ⇒ 整条 100%', a.overallProgress.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【5】「没通过」里 failed / error 分开');
    // ══════════════════════════════════════════════════════════
    {
        const a = await makeApp();
        setResults(a, [
            { name: 'CPU 压力', status: 'failed' },
            { name: 'WiFi 无线', status: 'error' },
            { name: 'USB 接口', status: 'passed' },
            { name: 'TF 卡', status: 'skipped' },
        ]);
        check(a.notPassedItems.value.length === 2,
              'failed + error 都算「没通过」', a.notPassedItems.value.length);
        check(a.notPassedFailedItems.value.length === 1 &&
              a.notPassedFailedItems.value[0].name === 'CPU 压力',
              '设备没过的那一项单列',
              JSON.stringify(a.notPassedFailedItems.value));
        check(a.notPassedErrorItems.value.length === 1 &&
              a.notPassedErrorItems.value[0].name === 'WiFi 无线',
              '没测成的那一项单列(提示词不一样)',
              JSON.stringify(a.notPassedErrorItems.value));
    }

    // ══════════════════════════════════════════════════════════
    section('【6】「检查没过」⇒「确认删除」按不动');
    // ══════════════════════════════════════════════════════════
    {
        const a = await makeApp();
        a.cleanupPlan.value = { available: true, keep: [], remove: [], reports_dir: '/x' };
        /* 模拟「检查没过」之后的状态: ready 还是 false */
        a.cleanupPrompt.value = {
            visible: true, error: '要 root 才能删', busy: false,
            ready: false, reports_dir: '/x',
        };
        check(a.cleanupPrompt.value.ready === false,
              '检查没过 ⇒ ready 是 false(按钮禁用)');
        await a.confirmCleanup();
        await tick(20);
        check(a.cleanupState.value === 'idle',
              '⚠️ 检查没过 ⇒ 点了也不会动手', a.cleanupState.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【7】页面上得真有这些东西(不是只在 JS 里)');
    // ══════════════════════════════════════════════════════════
    {
        const html = fs.readFileSync(INDEX_HTML, 'utf8');
        check(html.indexOf(':disabled="!hasAnyEnabled || starting"') >= 0,
              '「开始测试」按钮在请求在飞的时候是禁用的');
        check(html.indexOf('startError') >= 0, '开跑失败有地方显示');
        check(html.indexOf('!cleanupPrompt.ready') >= 0,
              '「确认删除」按 cleanupPrompt.ready 禁用');
        check(html.indexOf('@click.self="tfSkip"') < 0 &&
              html.indexOf('@click.self="ethSkip"') < 0,
              '⚠️ 点弹窗外面**不再**等于「跳过这一项」');
        check(html.indexOf('notPassedFailedItems') >= 0 &&
              html.indexOf('notPassedErrorItems') >= 0,
              '红卡片里 failed / error 分开说');
        check(html.indexOf('exportErrors[historyDetail.id]') >= 0,
              '导出报错按记录取');
        check(html.indexOf('dbWriteWarn') >= 0,
              '「有几项没存进历史库」在页面上有地方显示');
    }

    // ══════════════════════════════════════════════════════════
    section('【8】写库失败 ⇒ 界面上要说清楚「结论仍然有效」');
    // ══════════════════════════════════════════════════════════
    // 病根: 写库失败只在**后端日志**里 ⇒ 界面显示「跑完了」, 而历史页里
    // 缺那一行 ⇒ 工人回头查历史会以为结果丢了。
    {
        const a = await makeApp();
        await push(a, {
            type: 'db_write_failed', name: 'WiFi 无线',
            where: '本轮', reason: "RuntimeError('盘满了')",
        });
        check(a.dbWriteWarn.value.length === 1,
              '写库失败被记下来了', JSON.stringify(a.dbWriteWarn.value));
        check(a.dbWriteWarn.value[0].name === 'WiFi 无线',
              '记的是哪一项', JSON.stringify(a.dbWriteWarn.value));

        const html = fs.readFileSync(INDEX_HTML, 'utf8');
        const i = html.indexOf('dbWriteWarn');
        const block = html.slice(i, i + 700);
        check(block.indexOf('仍然有效') >= 0,
              '⚠️ 横幅先讲「现在能不能用」(结论仍然有效)', block.slice(0, 300));
        check(block.indexOf('env-banner warn') >= 0,
              '⚠️ 用橙底不用红底(红的那个是「设备没通过」)', block.slice(0, 200));
    }
    {
        /* 新的一轮 ⇒ 上一轮的提示清掉 */
        const a = await makeApp();
        await push(a, {
            type: 'db_write_failed', name: 'WiFi 无线',
            where: '本轮', reason: "RuntimeError('盘满了')",
        });
        check(a.dbWriteWarn.value.length === 1, '先确认有残留');
        await push(a, {
            type: 'run_started', run_id: 2, mode: 'full',
            started_at: 3000, server_now: 3000,
        });
        check(a.dbWriteWarn.value.length === 0,
              '⚠️ 新一轮 ⇒ 上一轮的「没存进历史库」清掉了',
              JSON.stringify(a.dbWriteWarn.value));
    }

    // ══════════════════════════════════════════════════════════
    section('【9】WS 队列满 ⇒ 「重新对表」能把界面补齐');
    // ══════════════════════════════════════════════════════════
    // 病根: 后端队列满了 ⇒ 事件被丢掉 ⇒ 界面停在**旧状态**上
    // (工人看着过期的结论做决定)。⇒ 后端丢之前会把积压换成一条
    // 「重新对表」(快照在消息里)⇒ 前端补一次 applySnapshot。
    {
        const a = await makeApp();
        setResults(a, [{ name: 'A', status: 'pending' }]);
        await push(a, {
            type: 'resync',
            snapshot: {
                run_id: 42, status: 'running', server_now: 5000,
                test_queue: ['A', 'B'],
                results: {
                    A: { status: 'passed', duration_sec: 1, metrics: {}, error: null },
                    B: { status: 'failed', duration_sec: 2, metrics: {}, error: '坏了' },
                },
            },
        });
        check(a.resultList.value.length === 2,
              '「重新对表」把这一轮的项补齐了', a.resultList.value.length);
        const byName = {};
        a.resultList.value.forEach(r => { byName[r.name] = r.status; });
        check(byName.A === 'passed' && byName.B === 'failed',
              '⚠️ 每一项的结论都补上了(界面不再停在旧状态上)',
              JSON.stringify(byName));
    }

    return finish();
}

main().then(code => process.exit(code)).catch(e => {
    console.error(e);
    process.exit(1);
});

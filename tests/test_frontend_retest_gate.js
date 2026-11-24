/* 回归测试: §7.7「断电维修 ⇒ 必须全测」的前端这一半。
 *
 * 用户原话(2026-11-23):
 *   「现在我想把历史记录里面的重测去掉, 就是如果出现断电维修的情况,
 *     要让用户必须全测, 只有在当轮测试失败或者跳过的测试项目可在测试结束后
 *     重测, 排除环境因素, 因为重测只测试失败项和未测项目嘛」
 *
 * 拆成界面上的三件事:
 *   ① **历史记录里的重测入口撤掉** —— 补测只在本轮结束之后能做;
 *   ② **总结页那个重测按钮受闸门管着** —— 板子这一轮之后重启过 ⇒
 *      按钮不出现, 旁边摆一句「请重跑整轮」;
 *   ③ **闸门是后端说了算** —— 界面只负责把后端的话摆出来, 不自己另算一套。
 *
 * 跑法: node tests/test_frontend_retest_gate.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const Module = require('module');

/* 同 test_frontend_logarea.js: 给 AGING_* 换个路径就能对着别的副本跑 ——
 * 用来验证「这个测试真的会红」: 把代码改坏, 断言必须失败。 */
const STATIC_DIR = process.env.AGING_STATIC_DIR
    || path.join(__dirname, '..', 'static');
process.env.AGING_APP_JS = process.env.AGING_APP_JS
    || path.join(STATIC_DIR, 'app.js');

const { loadApp, makeChecker } = require('./_vue_harness');

const { check, section, finish } = makeChecker();

const INDEX_HTML = path.join(STATIC_DIR, 'index.html');
const TOOLS_DIR = process.env.VUE_TOOLS_DIR || '/home/User/.claude/vue-tools';

function tick(n = 10) {
    return new Promise(r => setTimeout(r, n));
}

/** 一个好用的 fetch 桩: 记录所有请求, 行为可配。 */
function makeFetch(opts = {}) {
    const calls = [];
    const stub = (url, init) => {
        calls.push({ url, init, body: init && init.body ? JSON.parse(init.body) : null });
        if (url === '/api/config') {
            return Promise.resolve({
                json: () => Promise.resolve({
                    tests: [], recommended_order: [], defaults: {},
                    report: { operator: '产线甲' },
                }),
            });
        }
        if (url === '/api/deps/check') {
            return Promise.resolve({ json: () => Promise.resolve({ ok: true }) });
        }
        if (url === '/api/history' || url === '/api/history?limit=200') {
            return Promise.resolve({ json: () => Promise.resolve([]) });
        }
        // ⚠️ 闸门接口 —— 界面问「这一轮能不能只补测失败项」。
        if (/^\/api\/test\/retest-gate\?run_id=\d+$/.test(url)) {
            const id = Number(url.split('run_id=')[1]);
            const g = (opts.gates || {})[id];
            return Promise.resolve({
                json: () => Promise.resolve(g || { allowed: true, reason: '', reason_code: '' }),
            });
        }
        // 开跑之后前端会问一次「跑到哪儿了」⇒ 不给它就报一句错(噪音)
        if (url === '/api/test/status') {
            return Promise.resolve({
                json: () => Promise.resolve({ running: false, current: '', done: [] }),
            });
        }
        if (url === '/api/test/retest') {
            return Promise.resolve({
                json: () => Promise.resolve(opts.retestResp || { ok: true, run_id: 900 }),
            });
        }
        return Promise.reject(new Error('不该请求 ' + url));
    };
    stub.calls = calls;
    return stub;
}

async function main() {
    // ══════════════════════════════════════════════════════════
    section('【1】历史记录里的重测入口**撤了**');
    {
        const a = loadApp({ fetch: makeFetch() });
        check(a.historyRetestableNames === undefined,
              'app.js 不再导出 historyRetestableNames(那个函数整个没了)');
        check(a.retestHistoryRun === undefined,
              'app.js 不再导出 retestHistoryRun(历史页那条路整个没了)');

        const appSrc = fs.readFileSync(path.join(STATIC_DIR, 'app.js'), 'utf8');
        check(!/const\s+retestHistoryRun\s*=/.test(appSrc),
              '源码里没有 retestHistoryRun 的定义');
        check(!/const\s+historyRetestableNames\s*=/.test(appSrc),
              '源码里没有 historyRetestableNames 的定义');

        const html = fs.readFileSync(INDEX_HTML, 'utf8');
        check(!html.includes('historyRetestableNames'),
              '模板里也不再引用 historyRetestableNames');
        check(!html.includes('retestHistoryRun'),
              '模板里也不再引用 retestHistoryRun');
        check(!html.includes('{{ historyRetestableNames('),
              '历史页那个按钮上的数字也没了');
    }

    // ══════════════════════════════════════════════════════════
    section('【2】总结页的重测按钮**受闸门管着**');
    {
        const html = fs.readFileSync(INDEX_HTML, 'utf8');

        // 模板结构用真 Vue 编译器在 AST 上断 (同 test_frontend_template.js)
        const origResolve = Module._resolveFilename;
        Module._resolveFilename = function (request, ...rest) {
            if (request === '@vue/compiler-dom') {
                try {
                    return origResolve.call(this, request, ...rest);
                } catch (e) {
                    return origResolve.call(this,
                        path.join(TOOLS_DIR, 'node_modules', request), ...rest);
                }
            }
            return origResolve.call(this, request, ...rest);
        };
        let compiler = null;
        try {
            compiler = require('@vue/compiler-dom');
        } catch (e) {
            compiler = null;
        }
        Module._resolveFilename = origResolve;

        // ⚠️ **拿不到就是「判不了」, 不是「跳过」** —— 模板结构断言全在
        //   下面 ⇒ 编译器拿不到时那些断言根本跑不了 ⇒ 这一整节等于**没测**
        //   而「没测」在这套规矩里是要判红的(不许假装绿)。
        check(!!compiler, '拿得到 Vue 模板编译器(拿不到 ⇒ 模板结构判不了, 直接判红)');
        if (compiler) {
            const ast = compiler.parse(html, { onError() {} });
            const all = [];
            (function walk(node) {
                if (!node || typeof node !== 'object') return;
                if (Array.isArray(node)) { node.forEach(walk); return; }
                if (node.type === 1) all.push(node);
                (node.children || []).forEach(walk);
                (node.branches || []).forEach(walk);
            })(ast);

            const dirText = (node, name, arg) => {
                for (const p of (node.props || [])) {
                    if (p.type !== 7 || p.name !== name) continue;
                    if (arg !== undefined && (!p.arg || p.arg.content !== arg)) continue;
                    return p.exp ? String(p.exp.content || '') : null;
                }
                return null;
            };
            const hasClass = (node, cls) => {
                const c = (node.props || []).find(
                    p => p.type === 6 && p.name === 'class');
                if (!c || !c.value) return false;
                return String(c.value.content || '').split(/\s+/).includes(cls);
            };

            // 总结页那个「🔂 重测…」按钮 —— 全文里**只应有一个**。
            const retestBtns = all.filter(n =>
                n.type === 1 && n.tag === 'button'
                && (dirText(n, 'on', 'click') || '').includes('retestNotPassed'));
            check(retestBtns.length === 1,
                  '全文只有一个「重测」按钮(总结页那个)', retestBtns.length);
            if (retestBtns.length === 1) {
                const vIf = dirText(retestBtns[0], 'if');
                check(!!vIf && vIf.includes('hasRetestableItems'),
                      '守卫里有 hasRetestableItems(有可重测的项才出现)', String(vIf));
                check(!!vIf && vIf.includes('retestBlocked'),
                      '守卫里有 retestBlocked(断电维修 ⇒ 按钮不出现)', String(vIf));
            }

            // 闸门拦下来时的那块提示
            const banners = all.filter(n =>
                n.type === 1 && hasClass(n, 'env-banner')
                && (dirText(n, 'if') || '').includes('retestBlocked'));
            check(banners.length === 1,
                  '有一块提示(闸门拦下来时告诉工人怎么办)', banners.length);
            if (banners.length === 1) {
                const text = JSON.stringify(banners[1 - 1].children || []);
                check(text.includes('retestGate'),
                      '提示里摆的是后端给的那句话(不自己另写一套)', text);
                check(text.includes('重新测试'),
                      '提示里指了「重新测试」这个动作', text);
                // ⚠️ **不许出现「失败」两个字**(我们自己的规矩, §D11):
                //   这一轮不是「不合格」, 是「结论作废 / 现在不能只补测几项」。
                check(!text.includes('失败'),
                      '提示的静态文案里不许出现「失败」', text);
                // 样式: 用「有项没测成」那档(橙), **不是**「设备不合格」那档(红)
                //   —— 红色在产线上意味着「这块板子要送修」。
                check(hasClass(banners[1 - 1], 'warn'),
                      '用的是「有项没测成」那档(warn), 不是「设备不合格」那档',
                      banners[1 - 1].props);
            }

            // ⚠️ **历史记录那一整块里不许再出现「补测」**(2026-11-23 用户定的
            //   「历史记录里面的重测去掉」)—— **不靠函数名来判**: 就算有人用
            //   别的名字把入口写回来(`@click="retestRun(detail.id, ...)"`),
            //   这一条也得红 ⇒ 守住的是**行为**, 不是某几个标识符。
            const historyBlocks = all.filter(n =>
                n.type === 1 && (dirText(n, 'else-if') || '').includes("'history'"));
            check(historyBlocks.length === 1,
                  '找得到历史记录那一块', historyBlocks.length);
            if (historyBlocks.length === 1) {
                const inside = [];
                (function walk(node) {
                    if (!node || typeof node !== 'object') return;
                    if (Array.isArray(node)) { node.forEach(walk); return; }
                    if (node.type === 1) inside.push(node);
                    (node.children || []).forEach(walk);
                    (node.branches || []).forEach(walk);
                })(historyBlocks[0]);
                const hits = [];
                const wholeRound = [];
                for (const n of inside) {
                    for (const p of (n.props || [])) {
                        if (p.type !== 7) continue;
                        const exp = p.exp ? String(p.exp.content || '') : '';
                        // ① **点一下就会去补测**的入口 —— 一个都不许有
                        //    (函数名不许带 retest / 中文也不许写「重测」);
                        // ② 那两个补测函数**在哪儿都不许被引用**。
                        //    ⚠️ 只读的那些展示(`h.retest_count` / `retest_runs`)
                        //    是**归档信息**(§7.7.4: 哪一轮被重测过几次),
                        //    不是入口 ⇒ 不算。
                        //
                        // ⚠️ 2026-11-23 用户定的第二句: 「历史界面**不允许任何
                        //   情况下**的只测异常项, **只能全部重新测试**」⇒
                        //   历史页**可以**有一个「重跑整轮」的入口 ⇒ 放行**那
                        //   一个**, 但**只**放行它 —— 别的补测入口一律红。
                        const isHandler = (p.name === 'on');
                        if (isHandler && /startFullRoundFromHistory/.test(exp)) {
                            wholeRound.push(exp);
                        } else if (isHandler && /retest|重测/i.test(exp)) {
                            hits.push(`${p.name}: ${exp}`);
                        }
                        if (/retestRun|retestNotPassed/.test(exp)) {
                            hits.push(`${p.name}: ${exp}`);
                        }
                    }
                }
                check(hits.length === 0,
                      '历史记录那一块里**没有**补测入口(只有「重跑整轮」那一个)',
                      hits);
                check(wholeRound.length === 1,
                      '历史记录那一块里**只有一个**入口 —— 「重新测试这一轮(全测)」',
                      wholeRound);
            }
        }
    }

    // ══════════════════════════════════════════════════════════
    section('【3】闸门是**后端**说了算(界面只负责把话摆出来)');
    {
        // 板子重启过 ⇒ 后端说不行
        const f = makeFetch({
            gates: { 88: { allowed: false, reason_code: 'board_rebooted',
                            reason: '这一轮之后板子重启过(断电 / 维修) —— 请重跑整轮(全测)' } },
        });
        const a = loadApp({ fetch: f });
        await a.refreshRetestGate(88);
        const call = f.calls.find(c => c.url.indexOf('/api/test/retest-gate') === 0);
        check(!!call, '问了后端', f.calls.map(c => c.url));
        check(!!call && call.url === '/api/test/retest-gate?run_id=88',
              '问的是**这一轮**(run_id)', call && call.url);
        check(a.retestBlocked.value === true,
              '闸门拦下来 ⇒ 按钮不该出现', a.retestGate.value);
        check(a.retestGate.value && a.retestGate.value.reason.includes('重跑整轮'),
              '后端那句话原样留着', a.retestGate.value);

        // 后端说行 ⇒ 按钮照常出现
        const f2 = makeFetch({ gates: { 88: { allowed: true, reason: '', reason_code: '' } } });
        const b = loadApp({ fetch: f2 });
        await b.refreshRetestGate(88);
        check(b.retestBlocked.value === false,
              '后端说行 ⇒ 不拦', b.retestGate.value);

        // 拉不到 ⇒ 不拦(别因为网线/服务的毛病把按钮弄没了)
        const f3 = makeFetch();
        f3.calls.length = 0;
        const c = loadApp({
            fetch: (url, init) => {
                if (String(url).indexOf('/api/test/retest-gate') === 0) {
                    return Promise.reject(new Error('网络断了'));
                }
                return f3(url, init);
            },
        });
        await c.refreshRetestGate(88);
        check(c.retestBlocked.value === false,
              '问不到后端 ⇒ 不拦(真拦住的地方在 POST 那道硬闸)', c.retestGate.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【4】板子重启后(服务重连推一份空快照)⇒ 界面重新问一遍闸门');
    {
        const f = makeFetch({
            gates: { 88: { allowed: false, reason_code: 'board_rebooted',
                            reason: '这一轮之后板子重启过(断电 / 维修) —— 请重跑整轮(全测)' } },
        });
        const a = loadApp({ fetch: f, mount: true });
        await tick(10);
        check(a.__sockets.length === 1, 'WS 连上了', a.__sockets.length);
        // 页面还摆着**上一轮**的结果(板子重启前跑的那一轮)
        a.runId.value = 88;

        // 板子重启 ⇒ 服务重连 ⇒ 推一份**空快照**(idle, 没有 run_id)
        await a.__sockets[0].onmessage({
            data: JSON.stringify({ type: 'snapshot', status: 'idle', run_id: null }),
        });
        await tick(20);
        const gateCalls = f.calls.filter(
            c => c.url.indexOf('/api/test/retest-gate') === 0);
        check(gateCalls.length >= 1,
              '收到快照就重新问一遍闸门', f.calls.map(c => c.url));
        check(a.retestBlocked.value === true,
              '问完知道板子重启过 ⇒ 按钮藏起来', a.retestGate.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【5】后端那道硬闸拒了 ⇒ 界面把话摆出来, 按钮藏起来');
    {
        const reason = '这一轮之后板子重启过(断电 / 维修 / 换过零件) —— 环境已经变了, '
            + '只补测没测成的几项不算数, 这一轮的结论要作废, 请重跑整轮(全测)';
        const f = makeFetch({
            retestResp: { ok: false, need_full_test: true, reason_code: 'board_rebooted',
                           error: reason },
        });
        const a = loadApp({ fetch: f });
        a.runId.value = 88;
        a.resultList.value = [
            { name: 'cpu', status: 'passed' },
            { name: 'ethernet', status: 'failed' },
        ];
        await a.retestNotPassed();
        check(a.globalError.value.includes('重跑整轮'),
              '界面上写明了「请重跑整轮」', a.globalError.value);
        check(!a.globalError.value.includes('重测启动失败'),
              '⚠️ 这不是「重测启动失败」(那会让人以为是工具坏了)', a.globalError.value);
        check(a.retestBlocked.value === true,
              '闸门状态记下来了 ⇒ 那个按钮自己藏起来', a.retestGate.value);
        check(a.isRunning.value === false,
              '界面解锁了(不然会永远卡在「运行中」)', a.isRunning.value);
        check(a.__alerts.length === 0,
              '没有弹原生框', a.__alerts);
    }

    // ══════════════════════════════════════════════════════════
    section('【6】重测流程本身没坏(共享的那一半)');
    {
        // 6a: 有测试在跑 ⇒ 不许插队
        const f = makeFetch();
        const a = loadApp({ fetch: f });
        a.runId.value = 88;
        a.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        a.isRunning.value = true;
        await a.retestNotPassed();
        check(!f.calls.find(c => c.url === '/api/test/retest'),
              '6a 没有发请求', f.calls.map(c => c.url));
        check(a.globalError.value.includes('有测试在运行'),
              '6a 界面里写明了为什么不能重测', a.globalError.value);
        check(a.__alerts.length === 0, '6a 没有弹原生框', a.__alerts);

        // 6b: 工人点了「取消」⇒ 不发请求
        const f2 = makeFetch();
        const b = loadApp({ fetch: f2, confirm: () => false });
        b.runId.value = 88;
        b.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        await b.retestNotPassed();
        check(!f2.calls.find(c => c.url === '/api/test/retest'),
              '6b 没发请求', f2.calls.map(c => c.url));
        check(b.isRunning.value === false, '6b 也没把界面标成「运行中」');

        // 6c: 启动失败(不是「必须全测」那种)⇒ 说「重测启动失败」
        const f3 = makeFetch({ retestResp: { ok: false, error: '已有测试在运行' } });
        const c = loadApp({ fetch: f3 });
        c.runId.value = 88;
        c.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        await c.retestNotPassed();
        check(c.globalError.value.includes('重测启动失败'),
              '6c 界面里写了失败原因', c.globalError.value);
        check(c.isRunning.value === false, '6c isRunning 复位了', c.isRunning.value);
        check(c.retestBlocked.value === false,
              '6c 不是「必须全测」⇒ 不动闸门状态', c.retestGate.value);

        // 6d: 有项已不在册 ⇒ 要说出来
        const f4 = makeFetch({ retestResp: { ok: true, dropped_tests: ['old_test'] } });
        const d = loadApp({ fetch: f4 });
        d.runId.value = 88;
        d.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        await d.retestNotPassed();
        check(d.globalError.value.includes('old_test'),
              '6d 被跳过的项报出来了', d.globalError.value);
        check(d.isRunning.value === true,
              '6d 启动成功了 → 保持「运行中」(等 WS 事件来解锁)');

        // 6e: 重测过程要铺进向导页
        const f5 = makeFetch();
        const e = loadApp({ fetch: f5 });
        e.runId.value = 88;
        e.resultList.value = [
            { name: 'cpu', status: 'passed' },
            { name: 'ethernet', status: 'failed' },
            { name: 'wifi', status: 'skipped' },
        ];
        await e.retestNotPassed();
        const call = f5.calls.find(c => c.url === '/api/test/retest');
        check(!!call, '6e 发了 /api/test/retest', f5.calls.map(c => c.url));
        if (call) {
            check(call.body.run_id === 88, '6e 目标是当前这一轮', call.body.run_id);
            check(JSON.stringify(call.body.test_names)
                  === JSON.stringify(['ethernet', 'wifi']),
                  '6e 只重测失败 + 跳过的那几项', JSON.stringify(call.body.test_names));
        }
        check(e.view.value === 'wizard', '6e 切到向导页看重测过程', e.view.value);
        const eth = e.resultList.value.find(x => x.name === 'ethernet');
        check(eth && eth.status === 'pending', '6e 要重测的那项摆成「等待」',
              eth && eth.status);
    }

    // ══════════════════════════════════════════════════════════
    section('【7】后端把这一轮判死时 ⇒ 界面得**还原**(这一轮其实一项都没跑)');
    {
        // 7a: 后端说「必须全测」⇒ 那几项还原回原来的样子, 回到总结页
        const reason = '这一轮之后板子重启过(断电 / 维修 / 换过零件) —— 环境已经变了, '
            + '只补测没测成的几项不算数, 这一轮的结论要作废, 请重跑整轮(全测)';
        const f = makeFetch({
            retestResp: { ok: false, need_full_test: true, reason_code: 'board_rebooted',
                           error: reason },
        });
        const a = loadApp({ fetch: f });
        a.runId.value = 88;
        a.view.value = 'summary';
        a.resultList.value = [
            { name: 'cpu', status: 'passed' },
            { name: 'ethernet', status: 'failed', pct: 42, error: 'ethtool 没找到网卡',
              metrics: { link: 'no' } },
            { name: 'wifi', status: 'skipped', pct: 0, error: '没插天线' },
        ];
        await a.retestNotPassed();
        const eth = a.resultList.value.find(x => x.name === 'ethernet');
        const wifi = a.resultList.value.find(x => x.name === 'wifi');
        check(eth && eth.status === 'failed',
              '7a 被拒之后, 那项还原回「失败」(不是一直停在「等待」)', eth && eth.status);
        check(eth && eth.pct === 42, '7a 进度也还原了', eth && eth.pct);
        check(eth && eth.error === 'ethtool 没找到网卡', '7a 失败原因还原了', eth && eth.error);
        check(eth && eth.metrics && eth.metrics.link === 'no', '7a 数据还原了', eth && eth.metrics);
        check(wifi && wifi.status === 'skipped',
              '7a 跳过的那项也还原了', wifi && wifi.status);
        check(a.view.value === 'summary',
              '7a 回到总结页(那儿摆着「请重跑整轮」那句话)', a.view.value);
        check(a.isRunning.value === false, '7a 界面解锁了', a.isRunning.value);

        // 7b: 请求压根没发出去(网络断了)⇒ 同样还原
        const f2 = makeFetch();
        const b = loadApp({
            fetch: (url, init) => {
                if (String(url) === '/api/test/retest') {
                    return Promise.reject(new Error('连接断了'));
                }
                return f2(url, init);
            },
        });
        b.runId.value = 88;
        b.view.value = 'summary';
        b.resultList.value = [
            { name: 'ethernet', status: 'failed', pct: 42, error: 'ethtool 没找到网卡' },
        ];
        await b.retestNotPassed();
        const eth2 = b.resultList.value.find(x => x.name === 'ethernet');
        check(eth2 && eth2.status === 'failed',
              '7b 请求没发出去 ⇒ 那项还原回「失败」', eth2 && eth2.status);
        check(eth2 && eth2.pct === 42, '7b 进度还原了', eth2 && eth2.pct);
        check(b.view.value === 'summary', '7b 回到总结页', b.view.value);
        check(b.isRunning.value === false, '7b 界面解锁了', b.isRunning.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【8】闸门**不只**认「板子重启过」这一种理由');
    {
        // 后端还有第二种拦法: 「这一轮不是最近跑的那一轮」(§7.7「补测只对
        // 当轮开放」)⇒ 界面**不许**只认 reason_code === 'board_rebooted',
        // 否则这一种拦不住 ⇒ 按钮照样摆着。
        const f = makeFetch({
            gates: { 88: { allowed: false, reason_code: 'not_current_run',
                            reason: '只能重测刚跑完的这一轮 —— 更早的轮次已经归档了' } },
        });
        const a = loadApp({ fetch: f });
        await a.refreshRetestGate(88);
        check(a.retestBlocked.value === true,
              '「不是当轮」也拦得住(按钮藏起来)', a.retestGate.value);
        check(a.retestGate.value && a.retestGate.value.reason_code === 'not_current_run',
              '原因码原样留着(界面不自己另判)', a.retestGate.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【9】上一轮的话**不许挂到下一轮**(2026-11-23 复核)');
    {
        // 病根: `globalError` 挂在**所有屏的顶上**(view switch 之外)⇒
        // 新一轮正在跑, 顶上却挂着上一轮那句「这一轮之后板子重启过…
        // 请重跑整轮」⇒ 工人以为**新一轮也作废**。
        // 同样的毛病还有 `retestGate`: 工人从被拦下的那一轮回配置页,
        // 闸门还挂着 true ⇒ **新一轮**跑完后的总结页上, 「🔂 重测」那个
        // 按钮一直出不来 ⇒ 新一轮明明可以补测, 却点不着。
        const startFetch = () => {
            const f = makeFetch();
            const stub = (url, init) => {
                if (url === '/api/test/start') {
                    return Promise.resolve({
                        ok: true, status: 200,
                        json: () => Promise.resolve({ ok: true, run_id: 7 }),
                    });
                }
                if (url === '/api/test/status') {
                    return Promise.resolve({
                        ok: true, status: 200,
                        json: () => Promise.resolve({ status: 'idle', run_id: null }),
                    });
                }
                return f(url, init);
            };
            stub.calls = f.calls;
            return stub;
        };

        // 9a: 开新一轮(POST 成功)⇒ 上一轮的提示条清掉
        const a = loadApp({ fetch: startFetch() });
        a.globalError.value = '这一轮之后板子重启过(断电 / 维修) —— 请重跑整轮(全测)';
        a.runError.value = '上一轮异常终止';
        await a.doStartTest();
        check(a.globalError.value === '',
              '9a 开新一轮 ⇒ 上一轮的全局提示条清掉了', a.globalError.value);
        check(a.runError.value === '',
              '9a 上一轮的「异常终止」也清了(同一批)', a.runError.value);

        // 9b: run_started 那条事件 ⇒ 同样清一遍(那条先到还是 9a 先到没保证)
        const b = loadApp({ fetch: makeFetch() });
        b.globalError.value = '这一轮之后板子重启过 —— 请重跑整轮(全测)';
        b.handleEvent({ type: 'run_started', run_id: 8, mode: 'full', started_at: 1 });
        check(b.globalError.value === '',
              '9b run_started ⇒ 上一轮的全局提示条也清掉了', b.globalError.value);

        // 9c: 回配置页 ⇒ 上一轮的闸门状态清掉
        const c = loadApp({ fetch: makeFetch() });
        c.retestGate.value = { allowed: false, reason: '板子重启过', reason_code: 'board_rebooted' };
        check(c.retestBlocked.value === true, '9c 先确认闸门是拦着的');
        c.goConfig();
        check(c.retestGate.value === null,
              '9c 回配置页 ⇒ 闸门状态清掉了', c.retestGate.value);
        check(c.retestBlocked.value === false,
              '9c 闸门不再拦着', c.retestBlocked.value);

        // 9d: 闸门拦着的时候进配置页 ⇒ **所有项勾上**(「必须全测」要落地)
        const d = loadApp({ fetch: makeFetch() });
        d.retestGate.value = { allowed: false, reason: '板子重启过', reason_code: 'board_rebooted' };
        d.tests.cpu = { enabled: false, threads: 4 };
        d.tests.ethernet = { enabled: false };
        d.goConfig();
        check(d.forceFullNext.value === true,
              '9d 闸门拦着 ⇒ 记下「这一轮要整轮重测」', d.forceFullNext.value);
        check(d.tests.cpu.enabled === true && d.tests.ethernet.enabled === true,
              '9d 所有测试项都勾上了(那才是「全测」)', JSON.stringify(d.tests));
    }

    // ══════════════════════════════════════════════════════════
    section('【10】后端说的话**不许被丢掉** / 不许白点一次确认框');
    {
        // 10a: 后端那道「只允许从本机操作」的闸抛的是 HTTPException ⇒
        //   响应体是 `{"detail": "..."}` ⇒ 以前只读 `data.error` ⇒
        //   屏幕上出现「后端没说明原因」, 后端那句人话**整个丢了**。
        const f = makeFetch({
            retestResp: { detail: '「重测指定的项」只允许从本机操作 (当前来源 10.0.0.9)' },
        });
        const a = loadApp({ fetch: f });
        a.runId.value = 88;
        a.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        await a.retestNotPassed();
        check(a.globalError.value.includes('只允许从本机操作'),
              '10a 后端给的那句人话原样摆出来(读 data.detail)', a.globalError.value);
        check(!a.globalError.value.includes('后端没说明原因'),
              '10a 不再是一句「后端没说明原因」', a.globalError.value);

        // 10b: 已经知道这一轮不能只补测 ⇒ **别再弹确认框**
        //   (确认框里承诺「结果会合并回这一轮」—— 随后被拒 = 白点一次 +
        //    被告知一件不会发生的事)
        const f2 = makeFetch();
        const b = loadApp({ fetch: f2, confirm: () => true });
        b.retestGate.value = { allowed: false, reason: '板子重启过', reason_code: 'board_rebooted' };
        b.runId.value = 88;
        b.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        let confirmed = 0;
        b.__confirm = () => { confirmed++; return true; };
        await b.retestNotPassed();
        check(!f2.calls.find(c => c.url === '/api/test/retest'),
              '10b 闸门拦着 ⇒ 压根不发起补测', f2.calls.map(c => c.url));
        check(b.globalError.value.includes('重跑整轮'),
              '10b 界面上说清了要怎么办', b.globalError.value);
        check(b.isRunning.value === false, '10b 界面没被标成「运行中」', b.isRunning.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【11】不许**点了没反应**(静默 return)');
    {
        const f = makeFetch();
        const a = loadApp({ fetch: f });
        a.runId.value = null;          // 快照没带 run_id 的情形
        a.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        await a.retestNotPassed();
        check(a.globalError.value.length > 0,
              '11a 没找到这一轮 ⇒ 界面上说了一句话(不是静默返回)',
              a.globalError.value);
        check(a.globalError.value.includes('重跑整轮'),
              '11a 顺带告诉工人下一步怎么办', a.globalError.value);
    }

    // ══════════════════════════════════════════════════════════
    section('【12】提示块与那两张卡片的话**不许互相打架**(静态)');
    {
        const html = fs.readFileSync(INDEX_HTML, 'utf8');

        // 12a: 提示块里说「点**上面的**『🔁 重新测试』」—— 可那个按钮
        //      排在提示块的**下面**(index.html 的模板顺序)⇒ 工人往上找
        //      找不到。⇒ 不许写方位词。
        const bannerIdx = html.indexOf('retestBlocked" class="env-banner warn"');
        check(bannerIdx > 0, '找得到闸门那块提示', bannerIdx);
        if (bannerIdx > 0) {
            const chunk = html.slice(bannerIdx, bannerIdx + 600);
            check(!chunk.includes('上面的'),
                  '12a 提示里不写「上面的」(那个按钮其实在提示块下面)', chunk);
            check(chunk.includes('重新测试'),
                  '12a 提示里还是指了「重新测试」这个动作', chunk);
            // 12b: 无障碍 —— 这块是异步才出现的 ⇒ 读屏软件得念出来
            check(chunk.includes('role="status"'),
                  '12b 提示块有 role="status"(异步出现的东西要念出来)', chunk);
        }

        // 12c: 闸门拦下来时, 「🔂 重测」按钮不出现 ⇒ 那两张卡片里
        //      不许再叫工人「请重测这 N 项」(入口没了)⇒ 改说「整轮重测」。
        const untested = html.slice(html.indexOf('untested-banner-t'));
        check(untested.length > 0, '找得到未测那张卡片');
        const untestedChunk = untested.slice(0, 900);
        check(untestedChunk.includes('retestBlocked'),
              '12c 未测卡片会看闸门状态(拦下来时改说「整轮重测」)',
              untestedChunk.slice(0, 200));
        check(untestedChunk.includes('整轮重测'),
              '12c 未测卡片里写着「整轮重测」', untestedChunk.slice(0, 300));

        // 12d: 配置页上要有一行说明「这一轮要整轮重测」
        //      (不然「怎么突然全勾上了」没人解释)
        check(html.includes('forceFullNext'),
              '12d 配置页上摆着「这一轮要整轮重测」那条说明');
        check(html.includes('这一轮要整轮重测'),
              '12d 那条说明里写明了「整轮重测」');
    }

    // ══════════════════════════════════════════════════════════
    section('【13】后端**少测了**哪几项, 界面要说出来');
    {
        // 病根: 后端自己核了一遍「哪些项可以补测」(父轮里已经 passed 的项
        //   ⇒ 过了就不重测)⇒ 前端那份清单跟后端可能对不上 ⇒ 后端**少测了**
        //   哪几项, 工人会以为「我点了 3 项怎么只测了 1 项」⇒ 必须说出来。
        const f = makeFetch({
            retestResp: { ok: true, run_id: 900, not_retestable: ['cpu'] },
        });
        const a = loadApp({ fetch: f });
        a.runId.value = 88;
        a.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        await a.retestNotPassed();
        check(a.globalError.value.includes('cpu'),
              '13a 后端说「这几项没跑」⇒ 界面上点得出是哪几项',
              a.globalError.value);
        check(a.globalError.value.includes('已经过了'),
              '13a 说清楚了原因(这一轮已经过了, 不用重测)', a.globalError.value);
        check(a.globalError.value.includes('没跑'),
              '13a 说清楚了「本次没跑」(不是「跑了但没结果」)',
              a.globalError.value);
        check(a.__alerts.length === 0,
              '13a 没有弹原生框', a.__alerts);
    }

    // ══════════════════════════════════════════════════════════
    section('【14】开新一轮被拒(必须全测)⇒ **把缺的项勾上**, 说清楚');
    {
        // 病根: 后端拦住「板子重启过 ⇒ 这一轮必须全测」⇒ 原来界面只显示
        //   一句「请把那 N 项全勾上」⇒ 工人得自己数哪几项、自己找、自己勾
        //   ⇒ 大概率勾漏 ⇒ 再点一次又被拦 ⇒ 反复几轮就放弃了。
        // ⇒ 界面**直接把缺的项勾上**, 并说「已经替你勾上了」。
        const reason = '板子重启过(断电 / 维修时断过电 / 换过零件) —— 上一轮的'
            + '结论已经作废, 这一轮必须**全测**: 上一轮要跑的是 3 项, '
            + '这一轮只勾了 1 项(少了: ethernet、wifi)—— 请把那 3 项全勾上再开跑';
        const f = makeFetch();
        const stub = (url, init) => {
            if (url === '/api/test/start') {
                return Promise.resolve({
                    ok: false, status: 200,
                    json: () => Promise.resolve({
                        ok: false, need_full_test: true,
                        reason_code: 'board_rebooted',
                        error: reason,
                        missing: ['ethernet', 'wifi'],
                    }),
                });
            }
            return f(url, init);
        };
        stub.calls = f.calls;

        const a = loadApp({ fetch: stub });
        a.tests.cpu = { enabled: true };
        a.tests.ethernet = { enabled: false };
        a.tests.wifi = { enabled: false };
        await a.doStartTest();

        check(a.tests.ethernet.enabled === true,
              '14a 缺的项被**勾上了**(工人不用自己数、自己找)',
              JSON.stringify(a.tests));
        check(a.tests.wifi.enabled === true,
              '14a 缺的项都勾上了', JSON.stringify(a.tests));
        // ⚠️ **不许只查「已经」两个字** —— 后端那句人话里本来就有
        //   「上一轮的结论已经作废」⇒ 查「已经」分不清是界面说的还是后端说的。
        //   ⇒ 查界面自己那句特有的说法:「勾上了」。
        check(a.startError.value.includes('勾上了'),
              '14a 界面上说「已经替你勾上了」(不然工人以为界面坏了)',
              a.startError.value);
        check(a.startError.value.includes('再点一次'),
              '14a 说清楚下一步(再点一次「开始测试」就行)', a.startError.value);
        check(a.startError.value.includes(reason.slice(0, 20)),
              '14a 后端那句人话原样摆出来(不自己另写一套)',
              a.startError.value);
        check(a.runId.value === null || a.runId.value === undefined,
              '14a 这一轮**没有**开跑(没拿到 run_id)', a.runId.value);
    }


    // ══════════════════════════════════════════════════════════
    section('【15】历史页那个「重新测试这一轮」= **重跑整轮**, 不是补测');
    {
        // 用户原话(2026-11-23 第二句): 「历史界面不允许任何情况下的只测
        //   异常项, **只能全部重新测试**」。
        // ⇒ 历史页给的入口只做一件事: 把**这一轮要跑的那几项**全勾上,
        //   回配置页, 让工人点「开始测试」⇒ 整轮重跑(含原来过了的那几项)。
        // ⇒ **不许**调 /api/test/retest(那是补测, 只在结论界面有)。

        // 15a: 这一轮要跑的是 cpu + ethernet(ethernet 原来是**过了**的)
        //      ⇒ 两个都要勾上 —— 这才是「全部重新测试」。
        const f = makeFetch();
        const a = loadApp({ fetch: f });
        a.tests.cpu = { enabled: true };
        a.tests.ethernet = { enabled: false };
        a.tests.gpu = { enabled: true };      // 这一轮**没**跑 gpu
        a.historyDetail.value = {
            id: 42,
            config: { tests: { cpu: { enabled: true }, ethernet: { enabled: true } } },
        };
        // ⚠️ **先把界面摆成「历史页」** —— 默认那屏是配置页(main)⇒ 不摆的话,
        //   「有没有回配置页」那条断言就是空的(怎么都绿)。
        a.view.value = 'history';
        await a.startFullRoundFromHistory();
        await tick();

        check(a.view.value === 'main',
              '15a 点完回到**配置页**(工人能看见要跑哪几项、能改)',
              a.view.value);
        check(a.tests.cpu.enabled === true,
              '15a 这一轮要的项(cpu)勾上了', JSON.stringify(a.tests));
        check(a.tests.ethernet.enabled === true,
              '15a **原来过了的那项也勾上了** ethernet(这就是「全部重新测试」)',
              JSON.stringify(a.tests));
        check(a.tests.gpu.enabled === false,
              '15a 这一轮没跑的项(gpu)不勾(不是把注册表全勾上)',
              JSON.stringify(a.tests));
        check(!f.calls.some(c => c.url === '/api/test/retest'),
              '15a **没有**调补测接口(历史页不许只测异常项)',
              JSON.stringify(f.calls.map(c => c.url)));
        check(a.historyRetestNote.value.includes('42'),
              '15a 界面上说清楚是哪一轮', a.historyRetestNote.value);
        check(a.historyRetestNote.value.includes('全勾上了'),
              '15a 说清楚「已经全勾上了」', a.historyRetestNote.value);
        check(a.historyRetestNote.value.includes('重跑整轮'),
              '15a 说清楚这是「重跑整轮」(不是补测)', a.historyRetestNote.value);
        check(a.globalError.value === '',
              '15a 没报错', a.globalError.value);

        // 15b: 没点开历史记录就点 ⇒ **不许静默返回**(点了没反应比报错更
        //      让人怀疑按钮坏了)。
        {
            const f2 = makeFetch();
            const b = loadApp({ fetch: f2 });
            b.historyDetail.value = null;
            await b.startFullRoundFromHistory();
            await tick();
            check(b.globalError.value.length > 0,
                  '15b 没点开记录就点 ⇒ 界面上说了一句话(不是静默返回)',
                  b.globalError.value);
            check(b.globalError.value.includes('先点开'),
                  '15b 说清楚下一步(先点开一条历史记录)', b.globalError.value);
        }

        // 15c: 这一轮压根没有记录要跑的项 ⇒ 也不许静默返回。
        {
            const f3 = makeFetch();
            const c = loadApp({ fetch: f3 });
            c.historyDetail.value = { id: 7, config: { tests: {} } };
            await c.startFullRoundFromHistory();
            await tick();
            check(c.globalError.value.length > 0,
                  '15c 这一轮没记录要跑的项 ⇒ 界面上说了一句话',
                  c.globalError.value);
        }

        // 15d: 开跑时那句说明要清掉 —— 免得上一轮的话挂到下一轮头上。
        {
            const f4 = makeFetch();
            const d = loadApp({ fetch: f4 });
            d.historyRetestNote.value = '上一轮的话';
            d.tests.cpu = { enabled: true };
            d.historyDetail.value = { id: 8, config: { tests: { cpu: { enabled: true } } } };
            await d.startFullRoundFromHistory();
            await tick();
            // ⚠️ 编号用「报告 #8」—— 数据库 id 跨板子、跨补测轮递增,
            //   「第 8 轮」会让人以为「第 8 次测试」(2026-11-24 复核改的)。
            check(d.historyRetestNote.value.includes('报告 #8'),
                  '15d 说明里写的是这一轮(报告 #8)', d.historyRetestNote.value);
        }
    }

    // ══════════════════════════════════════════════════════════
    section('【16】几处「口头约定」也得有人盯着(2026-11-24 复核补的)');
    {
        // 这几条上一版**写在代码里了, 但没人盯着** ⇒ 哪天有人改回去,
        //   测试还是全绿(那几个坑就是这么溜过去的)。⇒ 现在一条条钉住。
        const html = fs.readFileSync(INDEX_HTML, 'utf8');

        // ── 16a 未通过那张卡上要有一句「不能只补测几项, 要整轮重测」 ──
        const origResolve = Module._resolveFilename;
        Module._resolveFilename = function (request, ...rest) {
            if (request === '@vue/compiler-dom') {
                try {
                    return origResolve.call(this, request, ...rest);
                } catch (e) {
                    return origResolve.call(this,
                        path.join(TOOLS_DIR, 'node_modules', request), ...rest);
                }
            }
            return origResolve.call(this, request, ...rest);
        };
        let compiler = null;
        try {
            compiler = require('@vue/compiler-dom');
        } catch (e) {
            compiler = null;
        }
        Module._resolveFilename = origResolve;

        if (!compiler) {
            check(false, '16a 拿得到 Vue 模板编译器(拿不到就判不了模板结构)');
        } else {
            const ast = compiler.parse(html, { onError() {} });
            const all = [];
            (function walk(node) {
                if (!node || typeof node !== 'object') return;
                if (Array.isArray(node)) { node.forEach(walk); return; }
                if (node.type === 1) all.push(node);
                (node.children || []).forEach(walk);
                (node.branches || []).forEach(walk);
            })(ast);
            const dirText = (node, name, arg) => {
                for (const p of (node.props || [])) {
                    if (p.type !== 7 || p.name !== name) continue;
                    if (arg !== undefined && (!p.arg || p.arg.content !== arg)) continue;
                    return p.exp ? String(p.exp.content || '') : null;
                }
                return null;
            };
            const hasClass = (node, cls) => {
                const c = (node.props || []).find(
                    p => p.type === 6 && p.name === 'class');
                if (!c || !c.value) return false;
                return String(c.value.content || '').split(/\s+/).includes(cls);
            };

            // 16a —— 「未通过」那张卡上, 闸门拦着时的那句提示
            const cardHints = all.filter(n =>
                n.type === 1 && !hasClass(n, 'env-banner')
                && (dirText(n, 'if') || '').includes('retestBlocked'));
            check(cardHints.length >= 1,
                  '16a 未通过那张卡上有一句「不能只补测几项」的提示',
                  cardHints.length);
            const cardText = JSON.stringify(
                cardHints.map(n => n.children || []));
            check(cardText.includes('不能只补测几项'),
                  '16a 那句提示说清了「不能只补测几项」', cardText.slice(0, 200));
            check(cardText.includes('整轮重测'),
                  '16a 那句提示指了下一步「整轮重测」', cardText.slice(0, 200));

            // 16e —— 「已经全勾上了」那条说明: 样式是 **info**(中性)
            const noteBanner = all.filter(n =>
                n.type === 1 && (dirText(n, 'if') || '').includes('historyRetestNote'));
            check(noteBanner.length === 1,
                  '16e 配置页上那条「已经全勾上了」说明只有一块', noteBanner.length);
            if (noteBanner.length === 1) {
                check(hasClass(noteBanner[0], 'info'),
                      '16e 那条说明用的是 info(中性说明)', noteBanner[0].props);
                check(!hasClass(noteBanner[0], 'warn'),
                      '16e 那条说明**不是** warn(有项没测成那档)',
                      noteBanner[0].props);
                check(!hasClass(noteBanner[0], 'error')
                      && !hasClass(noteBanner[0], 'danger')
                      && !hasClass(noteBanner[0], 'alert'),
                      '16e 那条说明**不是**红/告警那档(设备不合格那档)',
                      noteBanner[0].props);
                const t = JSON.stringify(noteBanner[0].children || []);
                check(!t.includes('失败') && !t.includes('放行'),
                      '16f 那条说明里不许出现「失败」/「放行」', t.slice(0, 200));
                check(!t.includes('**'),
                      '16f 那条说明里不许有 markdown 的 ** (界面上会露出星号)',
                      t.slice(0, 200));
            }
        }

        // ── 16b 闸门拦着时: 说一句短话, 不弹确认框, 不调补测接口 ──
        {
            let confirms = 0;
            const f = makeFetch();
            const a = loadApp({
                fetch: f,
                confirm: () => { confirms += 1; return true; },
            });
            a.runId.value = 88;
            a.resultList.value = [{ name: 'cpu', status: 'failed' }];
            a.retestGate.value = {
                allowed: false,
                reason: '板子重启过(断电 / 维修时断过电)',
                reason_code: 'board_rebooted',
            };
            await a.retestNotPassed();
            check(a.globalError.value.includes('请重跑整轮'),
                  '16b 闸门拦着 ⇒ 说清楚下一步「请重跑整轮」',
                  a.globalError.value);
            check(a.globalError.value.includes('不能只补测几项'),
                  '16b 说清楚「不能只补测几项」', a.globalError.value);
            check(!a.globalError.value.includes('失败'),
                  '16b 那句话里不许出现「失败」', a.globalError.value);
            check(!f.calls.some(c => c.url === '/api/test/retest'),
                  '16b 闸门拦着 ⇒ **不调**补测接口(后端那道硬闸才是真的)',
                  JSON.stringify(f.calls.map(c => c.url)));
            check(confirms === 0,
                  '16b 闸门拦着 ⇒ 不弹确认框(别让工人白点一次)', confirms);
        }

        // ── 16c 后端判死(need_full_test)时也摆同一句短话 ──
        {
            const f2 = makeFetch({
                retestResp: {
                    ok: false, need_full_test: true,
                    reason_code: 'board_rebooted',
                    error: '板子重启过(断电 / 维修时断过电) —— 这一轮必须全测',
                },
            });
            const b = loadApp({ fetch: f2 });
            b.runId.value = 88;
            b.resultList.value = [{ name: 'cpu', status: 'failed' }];
            await b.retestNotPassed();
            check(b.globalError.value.includes('请重跑整轮'),
                  '16c 后端判死 ⇒ 也摆同一句「请重跑整轮」',
                  b.globalError.value);
            check(b.retestGate.value && b.retestGate.value.allowed === false,
                  '16c 后端判死 ⇒ 闸门状态记下来了(按钮自己会藏起来)',
                  JSON.stringify(b.retestGate.value));
        }

        // ── 16d 开跑时: 上一轮的话(提示条 / 说明 / 提醒)全清掉 ──
        {
            const f3 = makeFetch();
            const stub = (url, init) => {
                if (url === '/api/test/start') {
                    return Promise.resolve({
                        ok: true, status: 200,
                        json: () => Promise.resolve({ ok: true, run_id: 321 }),
                    });
                }
                return f3(url, init);
            };
            stub.calls = f3.calls;
            const c = loadApp({ fetch: stub });
            c.tests.cpu = { enabled: true };
            c.globalError.value = '上一轮的话';
            c.historyRetestNote.value = '上一轮的话';
            c.forceFullNext.value = true;
            await c.doStartTest();
            check(c.globalError.value === '',
                  '16d 开跑后: 上一轮的全局提示条清掉了(不然新一轮被误判作废)',
                  c.globalError.value);
            check(c.historyRetestNote.value === '',
                  '16d 开跑后: 「已经全勾上了」那句清掉了',
                  c.historyRetestNote.value);
            check(c.forceFullNext.value === false,
                  '16d 开跑后: 「这一轮要整轮重测」那条提醒清掉了',
                  String(c.forceFullNext.value));
        }
    }

    // ══════════════════════════════════════════════════════════
    section('【17】2026-11-24 只读复核查出来的几条(前端那一半)');
    {
        // 这一节盯的是「重跑整轮」这条路的**语义**, 不只是「点了有没有反应」:
        //   ① **旋钮值也要按那一轮回填** —— 只回填 enabled ⇒ 一轮在 8 核 /
        //      300 秒下失败的板子, 用 4 核 / 60 秒「重跑」就通过 ⇒ **假通过**;
        //   ② **老记录没有 enabled 旗标** ⇒ 只认 enabled ⇒ 计划集算成空 ⇒
        //      那个唯一的「整轮重跑」入口对老记录直接不work;
        //   ③ **配置还没回来就点** ⇒ 刚勾上的项被 `loadConfig()` 整个冲掉;
        //   ④ **横幅上的数字要跟着实际勾选走**(后端又替工人补勾时);
        //   ⑤ 编号口径 / 新开一轮 / 不在册的项名 / SN 都要说清楚;
        //   ⑥ 上一轮的报错不许挂在下一轮上。

        const mk = (cfg, extra = {}) => ({
            id: 42,
            sn: 'SN-REC',
            config: { tests: cfg },
            ...extra,
        });

        // 17a —— 旋钮值回填
        {
            const f = makeFetch();
            const a = loadApp({ fetch: f });
            a.tests.cpu = { enabled: false, threads: 4, duration_sec: 60, times: 1 };
            a.tests.ethernet = { enabled: true, threads: 4, duration_sec: 60, times: 1 };
            a.historyDetail.value = mk({
                cpu: { enabled: true, threads: 8, duration_sec: 300, times: 2 },
            });
            a.view.value = 'history';
            await a.startFullRoundFromHistory();
            await tick();
            check(a.tests.cpu.threads === 8,
                  '17a **核数**按那一轮填回去了(不是现在的默认值)',
                  JSON.stringify(a.tests.cpu));
            check(a.tests.cpu.duration_sec === 300,
                  '17a **时长**按那一轮填回去了', JSON.stringify(a.tests.cpu));
            check(a.tests.cpu.times === 2,
                  '17a **次数**按那一轮填回去了', JSON.stringify(a.tests.cpu));
            check(a.historyRetestNote.value.includes('旋钮'),
                  '17a 界面上说清楚了「旋钮值也按那一轮填回去了」',
                  a.historyRetestNote.value);
        }

        // 17b —— 老记录(没有 enabled 旗标)也要算「这一轮要跑的项」
        {
            const f = makeFetch();
            const a = loadApp({ fetch: f });
            a.tests.cpu = { enabled: false };
            a.tests.ethernet = { enabled: false };
            a.tests.gpu = { enabled: false };
            // 计划里**没有 enabled**(老记录), 但这两项**实际跑过**
            a.historyDetail.value = mk(
                { cpu: {} },
                { results: [
                    { test_name: 'cpu', status: 'passed' },
                    { test_name: 'ethernet', status: 'passed' },
                ] });
            a.view.value = 'history';
            await a.startFullRoundFromHistory();
            await tick();
            check(a.tests.cpu.enabled === true,
                  '17b 老记录(没有 enabled 旗标)里**跑过**的项也算要跑',
                  JSON.stringify(a.tests));
            check(a.tests.ethernet.enabled === true,
                  '17b 有结果行的项也算要跑', JSON.stringify(a.tests));
            check(a.tests.gpu.enabled === false,
                  '17b 这一轮压根没跑的项不勾', JSON.stringify(a.tests));
        }

        // 17c —— 配置还没回来 ⇒ 先等它回来(别把刚勾上的冲掉)
        {
            const f = makeFetch();
            const a = loadApp({ fetch: f });
            a.tests.cpu = { enabled: false };
            a.historyDetail.value = mk({ cpu: { enabled: true } });
            a.view.value = 'history';
            await a.startFullRoundFromHistory();
            await tick();
            check(a.configLoaded.value === true,
                  '17c 配置没加载好 ⇒ 先把它等回来', a.configLoaded.value);
            check(a.tests.cpu.enabled === true,
                  '17c 等回来之后勾选还在(没被默认值冲掉)',
                  JSON.stringify(a.tests));
        }

        // 17d —— 后端拒开跑(自动补勾)之后, 横幅要改成**实数**
        {
            const f = makeFetch();
            const stub = (url, init) => {
                if (url === '/api/test/start') {
                    return Promise.resolve({
                        ok: false, status: 200,
                        json: () => Promise.resolve({
                            ok: false, need_full_test: true,
                            reason_code: 'board_rebooted',
                            error: '板子重启过 —— 这一轮必须全测',
                            missing: ['wifi'],
                        }),
                    });
                }
                return f(url, init);
            };
            stub.calls = f.calls;
            const a = loadApp({ fetch: stub });
            a.tests.cpu = { enabled: false };
            a.tests.wifi = { enabled: false };
            a.historyDetail.value = mk({ cpu: { enabled: true } });
            a.view.value = 'history';
            await a.startFullRoundFromHistory();
            await tick();
            const before = a.historyRetestNote.value;
            await a.doStartTest();
            check(a.tests.wifi.enabled === true,
                  '17d 后端要求全测 ⇒ 缺的项被勾上了', JSON.stringify(a.tests));
            check(a.historyRetestNote.value !== before
                  && a.historyRetestNote.value.includes('补勾了'),
                  '17d 横幅跟着改了(数字不能过期)', a.historyRetestNote.value);
            check(a.historyRetestNote.value.includes('一共勾着'),
                  '17d 横幅说的是**实数**', a.historyRetestNote.value);
        }

        // 17e —— 编号口径 / 新开一轮 / 不在册的项名 / SN
        {
            const f = makeFetch();
            const a = loadApp({ fetch: f });
            a.tests.cpu = { enabled: false };
            a.historyDetail.value = mk({
                cpu: { enabled: true },
                gpu: { enabled: true },       // 这一项**不在册**
            });
            a.view.value = 'history';
            await a.startFullRoundFromHistory();
            await tick();
            check(a.historyRetestNote.value.includes('报告 #42'),
                  '17e 编号用「报告 #42」(跟界面别处一致)',
                  a.historyRetestNote.value);
            check(!/第\s*42\s*轮/.test(a.historyRetestNote.value),
                  '17e 不写「第 42 轮」(id 跨板子递增, 会让人数错)',
                  a.historyRetestNote.value);
            check(a.historyRetestNote.value.includes('新开一轮'),
                  '17e 说清楚「会新开一轮」', a.historyRetestNote.value);
            check(a.historyRetestNote.value.includes('不会被改'),
                  '17e 说清楚「原来那条的结论不会被改」', a.historyRetestNote.value);
            check(a.historyRetestNote.value.includes('gpu'),
                  '17e 不在册的项**报名字**, 不只报个数',
                  a.historyRetestNote.value);
        }

        // 17f —— SN 不一样 ⇒ 横幅里点破(一根盘的���史混着别的板子)
        {
            const f = makeFetch();
            const stub = (url, init) => {
                if (url === '/api/config') {
                    return Promise.resolve({
                        json: () => Promise.resolve({
                            tests: [], recommended_order: [], defaults: {},
                            sn: 'SN-CUR',
                            report: { operator: '产线甲' },
                        }),
                    });
                }
                return f(url, init);
            };
            stub.calls = f.calls;
            const a = loadApp({ fetch: stub });
            await a.loadConfig();
            a.tests.cpu = { enabled: false };
            a.historyDetail.value = mk({ cpu: { enabled: true } });
            a.view.value = 'history';
            await a.startFullRoundFromHistory();
            await tick();
            check(a.historyRetestNote.value.includes('SN-REC'),
                  '17f 这条记录是别的板子 ⇒ 横幅里点破它的 SN',
                  a.historyRetestNote.value);
        }

        // 17g —— 一项都勾不上时, 不许写「已经全勾上了」
        {
            const f = makeFetch();
            const a = loadApp({ fetch: f });
            a.historyDetail.value = mk({ gpu: { enabled: true } });  // 不在册
            a.view.value = 'history';
            await a.startFullRoundFromHistory();
            await tick();
            check(a.historyRetestNote.value === '',
                  '17g 一项都勾不上 ⇒ 不写「已经全勾上了」',
                  a.historyRetestNote.value);
            check(a.globalError.value.includes('不在册'),
                  '17g 一项都勾不上 ⇒ 说人话', a.globalError.value);
        }

        // 17h —— 换屏时把上一轮的报错清掉
        {
            const f = makeFetch();
            const a = loadApp({ fetch: f });
            a.startError.value = '上一轮开跑失败的那句';
            await a.goConfig();
            check(a.startError.value === '',
                  '17h 回配置页 ⇒ 上一轮那句报错清掉了', a.startError.value);
        }

        // 17i —— 模板: role="status" / 关闭按钮 / 键盘能展开
        {
            const html = fs.readFileSync(INDEX_HTML, 'utf8');
            check(/v-if="historyRetestNote"[^>]*role="status"/.test(html),
                  '17i 那条说明带 role="status"(读屏软件要念出来)');
            check(/class="start-error"[^>]*role="alert"/.test(html)
                  || /role="alert"[^>]*class="start-error"/.test(html),
                  '17i 开跑失败那块带 role="alert"');
            check(/start-error-close/.test(html),
                  '17i 开跑失败那块有「知道了」按钮(上一轮的报错能关掉)');
            check(/history-row[^>]*tabindex="0"/.test(html),
                  '17i 历史那一行键盘能聚焦(tabindex)');
            check(/history-row[^>]*role="button"/.test(html),
                  '17i 历史那一行有 role="button"');
            check(/keydown\.enter/.test(html) && /keydown\.space/.test(html),
                  '17i 历史那一行 Enter / 空格也能展开');
        }
    }

    process.exit(finish());
}

main().catch(e => { console.error(e); process.exit(1); });

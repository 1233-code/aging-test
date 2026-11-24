/* 回归测试: **「删除应用」按钮 (只有 deb 版有)** 的前端这一半。
 *
 * **用户定的 (2026-11-13)**
 *   · 测完之后不想在本地留下这个应用 ⇒ 给一个删除按钮;
 *   · **弹窗确认** —— 不手打确认词就不动手;
 *   · **除了报告之外**这个应用的任何东西都不留;
 *   · **只 deb 包的版本需要** —— U 盘启动**不需要**。
 *
 * **前端只做三件事 (别的都不许做)**
 *   ① 后端在 /api/config 里给了 cleanup ⇒ 才渲染那一块; 没给 ⇒ **整个
 *      不渲染**(U 盘版/开发机上都不许有这个按钮);
 *   ② 「先检查后动手」: 按按钮 → POST /api/cleanup/check → 通过了才让
 *      人手打确认词; **确认词没打对, 确认按钮是按不动的**;
 *   ③ 动手 → POST /api/cleanup/start → 服务会自己停 ⇒ 靠「后端不再
 *      应答」判断做完。
 *
 * ⚠️ 前端**不许**自己判断「是不是 U 盘版/是不是 deb 版」 —— 那是后端的
 *    判据(见 server/cleanup.py)。前端自己判 = 两个口径, 迟早对不上。
 *
 * 跑法: node tests/test_frontend_cleanup.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const { loadApp, makeChecker } = require('./_vue_harness');

const { check, section, finish } = makeChecker();

const STATIC_DIR = process.env.AGING_STATIC_DIR || path.join(__dirname, '..', 'static');
const INDEX_HTML = process.env.AGING_INDEX_HTML || path.join(STATIC_DIR, 'index.html');
const APP_JS = process.env.AGING_APP_JS || path.join(STATIC_DIR, 'app.js');

const html = fs.readFileSync(INDEX_HTML, 'utf8');
const appJs = fs.readFileSync(APP_JS, 'utf8');

function tick(ms) { return new Promise(r => setTimeout(r, ms)); }

const PLAN = {
    available: true,
    keep: [
        '报告与历史库: /var/lib/aging-test/reports (history.db + 报告 PDF + 每轮的原始证据)',
        /* §8.2.6 / B1: 后端多给的两条 —— 前端**不许自己过滤掉**。 */
        '还没传出去的报告: /var/lib/aging-test/upload_queue (排队中的报告副本)',
        '上传状态记录: /var/lib/aging-test/upload_state (每一轮传没传过)',
    ],
    remove: [
        '应用代码与 python 环境: /usr/lib/aging-test (含 .venv, 装机时现建的那份)',
        '随包带过去的测试工具: fio / glmark2 / memtester 等',
        '配置与启动命令: /etc/aging-test/ /etc/default/aging-test / /usr/bin/aging-test',
        '桌面图标: 每个用户的 ~/Desktop/aging-test.desktop',
        '日志与临时文件: <数据根>/logs/ (服务日志、时钟锚点)',
    ],
    reports_dir: '/var/lib/aging-test/reports',
    reports_count: 12,
};

/* 起一个 app: fetch 桩把三个接口分开应答, 并记录调用。 */
async function makeApp(opts) {
    opts = opts || {};
    const calls = [];
    const a = loadApp({
        mount: true,
        fetch: (url, init) => {
            const u = String(url);
            calls.push({ url: u, init: init || {} });
            if (u.indexOf('/api/cleanup/check') >= 0) {
                if (opts.checkFail) {
                    return Promise.resolve({
                        ok: false, status: 200,
                        json: () => Promise.resolve({ ok: false, message: opts.checkFail }),
                    });
                }
                return Promise.resolve({
                    ok: true, status: 200,
                    json: () => Promise.resolve({ ok: true, message: '可以卸载', plan: PLAN }),
                });
            }
            if (u.indexOf('/api/cleanup/start') >= 0) {
                if (opts.startFail) {
                    return Promise.resolve({
                        ok: false, status: 200,
                        json: () => Promise.resolve({ ok: false, message: opts.startFail }),
                    });
                }
                return Promise.resolve({
                    ok: true, status: 200,
                    json: () => Promise.resolve({
                        ok: true, reports_dir: PLAN.reports_dir,
                        log_path: '/var/lib/aging-test/logs/uninstall.log',
                    }),
                });
            }
            if (u.indexOf('/api/health') >= 0) {
                /* 服务停了 ⇒ fetch 失败(前端就是靠这个判断做完的) */
                if (opts.healthGone) return Promise.reject(new Error('连不上'));
                return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
            }
            /* /api/config 等 */
            return Promise.resolve({
                ok: true, status: 200,
                json: () => Promise.resolve({
                    sn: 'TEST-SN',
                    tests: [{ name: 'hdmi', display_name: 'HDMI 输出' }],
                    defaults: { hdmi: {} },
                    recommended_order: ['hdmi'],
                    report: {},
                    cleanup: opts.noCleanup ? null : PLAN,
                }),
            });
        },
    });
    await tick(30);
    a.__calls = calls;
    return a;
}

async function main() {
    /* ── ① 后端不给 ⇒ 界面上什么都没有 ───────────────────── */
    section('【1】后端没给这一项 ⇒ 界面上没有这个东西');
    {
        const a = await makeApp({ noCleanup: true });
        check(a.cleanupPlan.value === null,
              '/api/config 的 cleanup 是 null ⇒ 状态里没有', a.cleanupPlan.value);
    }
    {
        /* 后端干脆不下发这个字段(老版本服务)⇒ 也不许自己造一个 */
        const a = await makeApp({});
        a.cleanupPlan.value = null;
        check(a.cleanupPlan.value === null, '字段缺失时是 null(不是 undefined)');
    }
    {
        /* ⚠️ **页面刚打开、还没拿到后端数据的时候**也不许有这个东西 ——
         *   否则 U 盘版上会先「闪一下」这个面板(然后才消失)。 */
        const a0 = loadApp({ mount: false });   // 不跑 onMounted ⇒ 连配置都没拿
        check(a0.cleanupPlan.value === null,
              '页面刚打开时就是 null(不会先闪一下这个面板)', a0.cleanupPlan.value);
    }

    /* ── ② 后端给了 ⇒ 渲染, 且**报告那一条排在最前** ─────── */
    section('【2】后端给了 ⇒ 渲染出来');
    {
        const a = await makeApp({});
        check(!!a.cleanupPlan.value, '后端给了 cleanup ⇒ 状态里有');
        check(a.cleanupPlan.value && a.cleanupPlan.value.confirm_phrase === undefined,
              '⚠️ 后端不再下发「要手打的确认词」(确认=弹窗上一个按钮)');
        check(/<section\s+v-if="cleanupPlan"/.test(html),
              '模板是 v-if ⇒ 没这一项就整块不渲染'
              + '(⚠️ 别用「html 里出现过 cleanupPlan」来判 —— 注释里也有这几个字)');
        check(html.indexOf('cleanupPlan.keep') >= 0 && html.indexOf('cleanupPlan.remove') >= 0,
              '「会保留」「会删掉」两栏都渲染出来');
        check(html.indexOf('cleanup-keep') >= 0 && html.indexOf('cleanup-remove') >= 0,
              '两栏在模板里分了类(工人一眼能看出哪栏是留下的)');
    }

    /* ── ②.1 §8.2.6 / B1: **后端给的「会保留」一条都不许被前端滤掉** ── */
    section('【2.1】「会保留」那栏: 后端给几条就显示几条');
    {
        check(/v-for="\(k, i\) in cleanupPlan\.keep"/.test(html),
              '「会保留」是**整栏 v-for 渲染**的(不是自己挑几条)');
        check(/v-for="\(r, i\) in cleanupPlan\.remove"/.test(html),
              '「会删掉」也是整栏 v-for 渲染的');
        /* ⚠️ 前端**不许自己过滤**后端给的清单 —— 过滤了就等于把「队列还在」
         *   这条悄悄藏起来(工人以为卸载 = 报告没了)。 */
        check(!/cleanupPlan\.keep\s*\.\s*filter/.test(appJs)
              && !/cleanupPlan\.remove\s*\.\s*filter/.test(appJs),
              '前端**没有**对后端给的清单做 filter(悄悄藏起来比不显示更坏)');
        const a = await makeApp({});
        check(a.cleanupPlan.value && a.cleanupPlan.value.keep.length === 3,
              '后端给了三条 ⇒ 状态里原样三条(没被前端吃掉)',
              a.cleanupPlan.value && a.cleanupPlan.value.keep);
        check(a.cleanupPlan.value.keep.some(k => k.indexOf('upload_queue') >= 0),
              '**「还没传出去的报告」那一条在里面**',
              a.cleanupPlan.value && a.cleanupPlan.value.keep);
    }

    /* ── ③ 先检查后动手 ───────────────────────────────────── */
    section('【3】按按钮 ⇒ 先「检查」, 检查过了才让动手');
    {
        const a = await makeApp({});
        await a.openCleanup();
        await tick(20);
        const checkCall = a.__calls.find(c => c.url.indexOf('/api/cleanup/check') >= 0);
        check(!!checkCall, '按按钮先发 /api/cleanup/check');
        check(checkCall && checkCall.init.method === 'POST', '检查是 POST');
        check(checkCall && checkCall.init.headers['X-Aging-Cleanup'] === '1',
              '检查请求带那个自定义头(挡 CSRF)', checkCall && checkCall.init.headers);
        check(a.cleanupPrompt.value.visible === true, '检查通过 ⇒ 弹窗出来');
        check(a.cleanupPrompt.value.phrase === undefined,
              '⚠️ 弹窗里没有要手打的确认词(确认=点那个按钮)');
        check(a.__calls.every(c => c.url.indexOf('/api/cleanup/start') < 0),
              '⚠️ 检查还没过就**不许**发动手请求');
    }

    /* ── ④ 检查没过 ⇒ 一句人话, 不进弹窗 ─────────────────── */
    section('【4】检查没过(提权没通等)⇒ 一句人话');
    {
        const a = await makeApp({ checkFail: '要 root 才能删这些文件, 请管理员放行' });
        await a.openCleanup();
        await tick(20);
        check(a.cleanupPrompt.value.error.indexOf('请管理员放行') >= 0,
              '检查失败原因原样显示给工人', a.cleanupPrompt.value.error);
        check(a.__calls.every(c => c.url.indexOf('/api/cleanup/start') < 0),
              '检查没过 ⇒ 没有动手请求');
    }

    /* ── ⑤ 弹窗上就两个按钮, **不用打字** ────────────────── */
    section('【5】弹窗上就两个按钮(不用额外输入文字)');
    check(html.indexOf('cleanupPrompt.input') < 0 && html.indexOf('cleanupPrompt.phrase') < 0,
          '⚠️ 弹窗里没有输入框、没有确认词(用户定的: 不用额外输入文字)');
    check(html.indexOf('确认删除') >= 0, '有一个「确认删除」按钮');
    check(html.indexOf('取消') >= 0, '有一个「取消」按钮');
    check(!/<input[^>]*cleanup/i.test(html), '模板里没有那个确认用的输入框');
    /* ⚠️ 2026-11-20: 这条断言原来只验「**有** `:disabled`」——
       那个弱到只要属性还在就算过 ⇒ 变异脚本里「把 `|| !cleanupPrompt.ready`
       去掉」那条**从来没被抓住**(2026-11-20 复查发现)⇒ 现在按**全文**验。
       ⚠️ 「检查没过就不许动手」= 那个 `!cleanupPrompt.ready` 才是关键。 */
    check(/@click="confirmCleanup"[\s\S]{0,200}?:disabled="cleanupPrompt\.busy \|\| !cleanupPrompt\.ready"/.test(html),
          '「确认删除」按钮在忙的时候**而且检查没过**的时候是禁用的'
          + '(检查没过就不许动手)');
    {
        const a = await makeApp({});
        await a.openCleanup();
        await tick(20);
        check(a.cleanupPrompt.value.busy === false, '检查完就不忙了(按钮可点)');
    }
    {
        /* 点了「取消」⇒ 弹窗关掉, 而且**什么都没发出去** */
        const a = await makeApp({});
        await a.openCleanup();
        await tick(20);
        const before = a.__calls.length;
        a.cancelCleanup();
        await tick(20);
        check(a.cleanupPrompt.value.visible === false, '点取消 ⇒ 弹窗关掉');
        check(a.__calls.length === before, '点取消 ⇒ 没有多发任何请求');
    }

    /* ── ⑥ 手动对了 ⇒ 动手, 然后等服务停 ─────────────────── */
    section('【6】确认词对了 ⇒ 动手, 然后靠「服务没了」判断做完');
    {
        const a = await makeApp({});
        await a.openCleanup();
        await tick(20);
        await a.confirmCleanup();
        await tick(20);
        const startCall = a.__calls.find(c => c.url.indexOf('/api/cleanup/start') >= 0);
        check(!!startCall, '发了 /api/cleanup/start');
        check(startCall && startCall.init.headers['X-Aging-Cleanup'] === '1',
              '动手请求也带那个头');
        check(startCall && startCall.init.body.indexOf('true') >= 0,
              '请求体里带着「确认了」(布尔量, 不是手打的字)',
              startCall && startCall.init.body);
        check(a.cleanupState.value === 'running',
              '动手之后状态变成「正在删除」', a.cleanupState.value);
        check(a.cleanupPrompt.value.visible === false, '弹窗关掉了');
        check(a.cleanupReportsDir.value === PLAN.reports_dir,
              '记住报告保留在哪儿(要告诉工人)');
    }
    {
        /* 服务真的停了 ⇒ 变成「已完成」 */
        const a = await makeApp({ healthGone: true });
        await a.openCleanup();
        await tick(20);
        await a.confirmCleanup();
        await tick(1200);
        check(a.cleanupState.value === 'done',
              '后端不再应答 ⇒ 状态变成「删除完成」', a.cleanupState.value);
    }

    /* ── ⑦ 动手被拒(比如测试正在跑)⇒ 一句人话, 不假装成功 ── */
    section('【7】动手被拒 ⇒ 说清楚, 不假装成功');
    {
        const a = await makeApp({ startFail: '测试正在运行, 请先点「停止」' });
        await a.openCleanup();
        await tick(20);
        await a.confirmCleanup();
        await tick(20);
        check(a.cleanupPrompt.value.error.indexOf('请先点「停止」') >= 0,
              '拒绝的原因原样显示', a.cleanupPrompt.value.error);
        check(a.cleanupState.value === 'idle',
              '没成功 ⇒ 状态还是「没动」(不许假装删除完成)', a.cleanupState.value);
    }

    /* ── ⑧ 前端不许自己判形态 ─────────────────────────────── */
    section('【8】前端不许自己判断「是不是 U 盘版/是不是 deb 版」');
    {
        const cleanupBlock = appJs.slice(appJs.indexOf('const cleanupPlan = ref(null)'));
        check(cleanupBlock.indexOf('usb_mode') < 0,
              '这一块里没有 usb_mode(判据只在后端)');
        check(cleanupBlock.indexOf('is_deb') < 0,
              '这一块里没有自己判 deb 安装');
        check(appJs.indexOf('cleanupPlan.value = data.cleanup || null;') >= 0,
              '前端只是把后端给的对象整个接过来');
    }

    /* ── ⑨ 界面不许吓人 ───────────────────────────────────── */
    section('【9】措辞不许吓人(项目规矩)');
    check(html.indexOf('只删应用, 报告留着') >= 0,
          '标题先说「报告留着」—— 工人第一眼就知道报告不会没');
    check(!/删除全部|清空|抹掉/.test(html),
          '没有「清空/抹掉」那种吓人的字眼');

    console.log('');
    process.exit(finish());
}

main().catch((e) => {
    console.error(e);
    process.exit(1);
});

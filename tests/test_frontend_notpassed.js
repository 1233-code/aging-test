/* 回归测试: **「没通过」这一档要分清楚**(2026-11-16 全项目复查的 G 组)。
 *
 * 病根: 「没通过」里其实混着**两种完全不同的东西**:
 *   · failed = 设备**真的没过**   ⇒ 查设备(或者查工位/接线) ⇒ 板子要返修;
 *   · error  = 这一项**压根没测成**(工具缺失/环境问题)
 *             ⇒ 查工具, 处理完重测 ⇒ **板子并没有不合格**。
 * 以前提示词一律写「请逐项检查设备」⇒ 对「没测成」的项也说查设备
 * ⇒ 把**跟板子无关**的问题算到板子头上 ⇒ **好板子被误判返修**
 * (项目规矩: 误杀好板 > 漏判边缘板)。
 *
 * ⚠️ 到今天为止这些断言**全是 grep 源码** ⇒ 「computed 写对了没有」
 * 没人验过: 数组算错、skipped 混进来、提示词对不上, 都不会红。
 * 这一份**真的把 app.js 跑起来**(用 tests/_vue_harness.js 的假 Vue),
 * 拿合成的逐项结果驱动那些 computed, 看它们**算出来**是什么。
 *
 * 跑法: node tests/test_frontend_notpassed.js
 */
'use strict';

const path = require('path');

const STATIC_DIR = process.env.AGING_STATIC_DIR
    || path.join(__dirname, '..', 'static');
process.env.AGING_APP_JS = process.env.AGING_APP_JS
    || path.join(STATIC_DIR, 'app.js');

const { loadApp, makeChecker } = require('./_vue_harness');

const { check, section, finish } = makeChecker();

const tick = (ms) => new Promise(r => setTimeout(r, ms || 5));

const TEST_LIST = [
    { name: 'cpu', display_name: 'CPU 压力' },
    { name: 'gpu', display_name: 'GPU 渲染' },
    { name: 'usb', display_name: 'USB 接口' },
    { name: 'tfcard', display_name: 'TF 卡' },
];

function makeFetch() {
    return function fetchStub(url) {
        if (String(url) === '/api/config') {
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
        return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve({}) });
    };
}

async function makeApp() {
    const a = loadApp({ mount: true, fetch: makeFetch() });
    await tick(20);
    return a;
}

/** 造一份逐项结果(直接写 resultList, 免得跑真测试) */
function setResults(a, list) {
    a.resultList.value = list.map(r => ({
        name: r.name,
        display_name: r.display_name || r.name,
        status: r.status,
        pct: 0,
        metrics: {},
        error: r.error || null,
    }));
}

async function main() {
    // ══════════════════════════════════════════════════════════
    section('【1】四档结果一起上: 「没通过」= failed + error');
    // ══════════════════════════════════════════════════════════
    const a = await makeApp();
    setResults(a, [
        { name: 'cpu', display_name: 'CPU 压力', status: 'passed' },
        { name: 'gpu', display_name: 'GPU 渲染', status: 'failed', error: '压测中途温度到 112 度' },
        { name: 'usb', display_name: 'USB 接口', status: 'error', error: 'glmark2 不在, 这一项没测成' },
        { name: 'tfcard', display_name: 'TF 卡', status: 'skipped', error: '卡槽是空的' },
    ]);

    const notPassed = a.notPassedItems.value;
    check(Array.isArray(notPassed), 'notPassedItems 是个数组', notPassed);
    check(notPassed.length === 2,
        '「没通过」= 2 项(failed + error)', notPassed.map(x => x.name + ':' + x.status));
    check(notPassed.every(x => x.status === 'failed' || x.status === 'error'),
        '⚠️ 「没通过」里只有 failed 和 error', notPassed);
    check(!notPassed.some(x => x.status === 'skipped'),
        '⚠️ 未测(skipped)**不算**「没通过」—— 两回事', notPassed);
    check(!notPassed.some(x => x.status === 'passed'),
        '⚠️ 过了的更不算「没通过」', notPassed);

    check(a.notPassedText.value === 'GPU 渲染、USB 接口',
        '未通过的项按名字列出来(工人要照着查)', a.notPassedText.value);

    // ══════════════════════════════════════════════════════════
    section('【2】failed 和 error **分成两拨**(提示词不一样)');
    // ══════════════════════════════════════════════════════════
    const failedOnly = a.notPassedFailedItems.value;
    const errorOnly = a.notPassedErrorItems.value;
    check(failedOnly.length === 1 && failedOnly[0].name === 'GPU 渲染',
        '「设备没过」那一拨 = failed', failedOnly);
    check(errorOnly.length === 1 && errorOnly[0].name === 'USB 接口',
        '「这一项没测成」那一拨 = error', errorOnly);
    check(!errorOnly.some(x => x.status === 'failed'),
        '⚠️ 失败项不许混进「没测成」那一拨(那会把好板子判不合格)', errorOnly);
    check(!failedOnly.some(x => x.status === 'error'),
        '⚠️ 「没测成」不许混进「设备没过」那一拨', failedOnly);

    // ══════════════════════════════════════════════════════════
    section('【3】只剩 error 时: 「没通过」那一档说清楚是「没测成」');
    // ══════════════════════════════════════════════════════════
    const b = await makeApp();
    setResults(b, [
        { name: 'cpu', display_name: 'CPU 压力', status: 'passed' },
        { name: 'usb', display_name: 'USB 接口', status: 'error', error: '工具不在' },
    ]);
    check(b.notPassedItems.value.length === 1, '有一项没通过', b.notPassedItems.value);
    check(b.notPassedFailedItems.value.length === 0,
        '⚠️ 没有「设备没过」的项', b.notPassedFailedItems.value);
    check(b.notPassedErrorItems.value.length === 1,
        '有一项是「这一项没测成」', b.notPassedErrorItems.value);

    // ══════════════════════════════════════════════════════════
    section('【4】全都过了 / 全都没测: 「没通过」必须是空的');
    // ══════════════════════════════════════════════════════════
    const c = await makeApp();
    setResults(c, [
        { name: 'cpu', display_name: 'CPU 压力', status: 'passed' },
        { name: 'usb', display_name: 'USB 接口', status: 'passed' },
    ]);
    check(c.notPassedItems.value.length === 0,
        '都过了 ⇒ 「没通过」为空', c.notPassedItems.value);
    check(c.notPassedText.value === '', '都过了 ⇒ 提示词是空的', c.notPassedText.value);

    const d = await makeApp();
    setResults(d, [
        { name: 'cpu', display_name: 'CPU 压力', status: 'skipped', error: '卡槽空' },
    ]);
    check(d.notPassedItems.value.length === 0,
        '⚠️ 全是未测 ⇒ 「没通过」也是空的(未测走「未测」那一档)',
        d.notPassedItems.value);
    check(d.notTestedItems.value.length === 1,
        '它们在「未测」那一档里', d.notTestedItems.value);

    process.exit(finish());
}

main().catch(e => {
    console.error(e);
    process.exit(1);
});

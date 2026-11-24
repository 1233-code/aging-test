/* 回归测试: 界面上的三件「不许吓人 / 不许静默」的事 (2026-11-16 E 组复查)。
 *
 * ① **E3: 「停止」/「下一项」/「开始测试」的请求失败时, 界面上必须有一句话**
 *    病根: `fetch` 在**网络层**就失败(服务在重启 / 网线松了 / 设备被断电)
 *    时是 **reject**, 不是返回 500 ⇒ 原来的 async 函数整个 reject ⇒
 *    **界面上一个字都没有** ⇒ 工人以为按钮坏了, 又按一次(而请求其实
 *    已经发出去了)⇒ 要么连开两轮, 要么以为板子没反应。
 *    ⇒ 现在接住 reject, 写一行字(还是**界面里的一行字**, 不弹原生框 ——
 *      原生框会打断人, 连点两次就叠两个框)。
 *
 * ② **E4: 历史列表里的「总耗时」必须跟报告里那个数一个写法**
 *    病根: 历史列表用的是 `formatDuration(start, end)` = "1h5m3s",
 *    而报告里(`_fmt_dur` / 前端 `fmtDur`)是 "1m05s" ⇒ 工人把历史列表
 *    和报告对一眼, 两个写法不一样 ⇒ 他会以为其中一个是错的。
 *    ⇒ 历史列表改用 `fmtDur`。
 *
 * ③ **E1: 「这一项没测成」/「已合并」那两条横幅不许用红底**
 *    病根: `.env-banner` 的默认样式是**红底**(产线上那是「设备不合格」
 *    的颜色), 而「跳过/没测成」和「已合并」都是**中性说明** ⇒ 工人
 *    扫一眼红色 ⇒ 以为板子不合格 ⇒ 白送一台好板子去返修。
 *    ⇒ 这两处改成 `.env-banner warn`(橙底)。
 *
 * 这个测试**一条真命令都不跑** —— fetch / confirm / alert 全是假的,
 * 只读仓库里的 static/ 三个文件 + 跑一遍 app.js 的 setup()。
 * 跑法: node tests/test_frontend_action_errors.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const { loadApp, makeChecker } = require('./_vue_harness');

const { check, section, finish } = makeChecker();

/* 默认读仓库里的文件; 给环境变量换个路径就能对着别的副本跑 ——
 * 用来验证「这个测试真的会红」: 把改动改坏, 断言必须失败。 */
const STATIC_DIR = process.env.AGING_STATIC_DIR || path.join(__dirname, '..', 'static');
const INDEX_HTML = process.env.AGING_INDEX_HTML || path.join(STATIC_DIR, 'index.html');
const APP_JS = process.env.AGING_APP_JS || path.join(STATIC_DIR, 'app.js');
const STYLE_CSS = process.env.AGING_STYLE_CSS || path.join(STATIC_DIR, 'style.css');

const html = fs.readFileSync(INDEX_HTML, 'utf8');
const css = fs.readFileSync(STYLE_CSS, 'utf8');

function tick(ms) {
    return new Promise(r => setTimeout(r, ms));
}

/* fetch 桩: 全部**网络层失败**(reject)—— 这正是 E3 要治的那个病。 */
function makeApp() {
    return loadApp({
        fetch: () => Promise.reject(new Error('连接被拒绝(测试里模拟服务重启)')),
        confirm: () => true,
    });
}

/* 调一个可能 reject 的方法, **接住那个 reject** ——
 * ⚠️ 为什么: 病根本身就是「fetch 一 reject, 整个 async 函数就 reject 了,
 *   界面上一个字都没有」。如果不接住, 测试自己会先崩 ⇒ 报的是
 *   「测试崩了」而不是「界面上没有提示」⇒ 断言根本没机会咬住这个缺陷。
 *   ⇒ 这里接住, 然后**照样断言界面上有没有那行字**。 */
async function call(fn) {
    try {
        await fn();
    } catch (e) {
        return e;
    }
    return null;
}

async function main() {
    /* ── ① E3: 网络层失败 ⇒ 界面上有一句话 ──────────────────── */
    section('【1】E3: 「开始测试」的网络层失败 ⇒ 界面上一行字(不是一片空白)');
    {
        const a = makeApp();
        await call(() => a.startTest());
        await tick(20);
        check(typeof a.startError.value === 'string' && a.startError.value.length > 0,
              '开跑请求失败 ⇒ startError 有内容', a.startError.value);
        check(a.startError.value && a.startError.value.includes('连不上'),
              '那句话讲得清是「连不上服务」', a.startError.value);
        check(a.startError.value && a.startError.value.includes('再点一次'),
              '还告诉工人「改完再点一次」(下一步做什么)', a.startError.value);
        check(a.starting.value === false,
              '请求在飞的那个门闩已经松开(否则再也点不动)', a.starting.value);
        check(!a.isRunning.value,
              '没开跑 ⇒ 界面不假装在跑', a.isRunning.value);
    }

    section('【2】E3: 「停止」/「下一项」的网络层失败 ⇒ 界面上一行字');
    {
        const a = makeApp();
        await call(() => a.stopTest());
        await tick(20);
        check(typeof a.actionError.value === 'string' && a.actionError.value.length > 0,
              '停止请求失败 ⇒ actionError 有内容', a.actionError.value);
        check(a.actionError.value && a.actionError.value.includes('还在跑'),
              '说清「这一轮还在跑」(工人该知道板子没被停掉)', a.actionError.value);
        check(a.__alerts.length === 0,
              '**没弹原生 alert**(会打断人, 连点两次就叠两个框)', a.__alerts);
    }
    {
        const a = makeApp();
        await call(() => a.nextTest());
        await tick(20);
        check(typeof a.actionError.value === 'string' && a.actionError.value.length > 0,
              '「下一项」请求失败 ⇒ actionError 有内容', a.actionError.value);
        check(a.actionError.value && a.actionError.value.includes('还在跑'),
              '说清「当前这一项还在跑」', a.actionError.value);
        check(a.__alerts.length === 0,
              '**没弹原生 alert**', a.__alerts);
    }

    section('【3】E3: 请求成功 ⇒ 不留错误提示(别把上一轮的错一直挂着)');
    {
        const a = loadApp({
            fetch: (url) => {
                if (String(url).indexOf('/api/test/stop') >= 0) {
                    return Promise.resolve({
                        ok: true, json: () => Promise.resolve({ ok: true }),
                    });
                }
                if (String(url).indexOf('/api/test/next') >= 0) {
                    return Promise.resolve({
                        ok: true, json: () => Promise.resolve({ ok: true }),
                    });
                }
                return Promise.reject(new Error('不该走到这里'));
            },
            confirm: () => true,
        });
        await call(() => a.stopTest());
        await tick(20);
        check(a.actionError.value === '' || a.actionError.value == null,
              '停止成功 ⇒ actionError 是空的', a.actionError.value);
        await call(() => a.nextTest());
        await tick(20);
        check(a.actionError.value === '' || a.actionError.value == null,
              '「下一项」成功 ⇒ actionError 是空的', a.actionError.value);
    }

    /* ── ② E4: 历史列表的耗时写法跟报告一致 ─────────────────── */
    section('【4】E4: 历史列表的「总耗时」用 fmtDur(跟报告里那个数一个写法)');
    {
        const a = makeApp();
        // 报告那边 (_fmt_dur): <60 秒 → "12.3s"; ≥60 秒 → "1m05s"
        check(a.formatDuration(1000, 1012.3) === '12.3s',
              '12.3 秒 → "12.3s"(跟报告一样)', a.formatDuration(1000, 1012.3));
        check(a.formatDuration(1000, 1065.4) === '1m05s',
              '65.4 秒 → "1m05s"(秒数补零, 跟报告一样)',
              a.formatDuration(1000, 1065.4));
        check(a.formatDuration(null, null) === '—',
              '缺时间 ⇒ "—"(不是 "-", 跟报告一样)', a.formatDuration(null, null));
        check(!/h\$\{|\dh\b/.test(String(a.formatDuration(1000, 1000 + 3600))),
              '不再出现 "1h0m" 那种写法', a.formatDuration(1000, 1000 + 3600));
    }

    /* ── ③ E1: 中性说明不许用红底 ───────────────────────────── */
    section('【5】E1: 「跳过/没测成」和「已合并」那两条横幅用橙底(.warn)');
    {
        const skipIdx = html.indexOf('skipped_reason');
        const skipBlock = html.slice(skipIdx, skipIdx + 400);
        check(/class="env-banner warn"/.test(skipBlock),
              '跳过原因那条横幅是 env-banner warn(橙底)', skipBlock.slice(0, 160));
        const mergeIdx = html.indexOf('mergedParent');
        const mergeBlock = html.slice(mergeIdx, mergeIdx + 200);
        check(/class="env-banner warn"/.test(mergeBlock),
              '「已合并到记录 #N」那条也是橙底', mergeBlock.slice(0, 160));
        check(/\.env-banner\.warn\s*\{/.test(css),
              '样式里确实有 .env-banner.warn(橙底)这个类');
        // 红底那个类还在, 但**只**留给真故障 —— 不许把它套在中性说明上
        const redUses = (html.match(/class="env-banner"/g) || []).length;
        check(redUses === 0,
              '模板里已经没有裸的 class="env-banner"(红底)了', redUses);
    }

    console.log('');
    process.exit(finish());
}

main().catch((e) => {
    console.error(e);
    process.exit(1);
});

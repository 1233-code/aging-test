/* 变异测试: 故意把 §7.7「断电维修 ⇒ 必须全测」改坏, 看
 * tests/test_frontend_retest_gate.js 会不会红。
 *
 * 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
 * 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
 * 就是亲手把代码改坏, 看它是不是真的红。
 *
 * 做法: 把 static/ 复制一份到临时目录, 在副本上做一处改动, 用
 * AGING_STATIC_DIR 指过去跑测试。每个变异跑完把副本还原。
 *
 * ⚠️ **锚点必须唯一** —— `String.replace` 只换第一处, 锚点不唯一的话
 *   变异「比说明里窄」⇒ 证据不成立(自己会先查一遍, 报出来)。
 *
 * 跑法: node tests/_mutate_retest_gate.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const os = require('os');
const { execFileSync } = require('child_process');

const REPO = path.join(__dirname, '..');
const SRC = path.join(REPO, 'static');
const TEST = path.join(__dirname, 'test_frontend_retest_gate.js');
/* 总结页那套断言(可重测清单 / 通过率口径 / 按钮文案)住在另一个测试文件里。
 * 带 `summary: true` 的变异**两个测试都跑** —— 任意一个变红就算守住了。
 * (路径是写死的常量, 不从变异表里取 —— 不给「跑任意文件」留口子。) */
const TEST_SUMMARY = path.join(__dirname, 'test_frontend_summary.js');

/* 每个变异: 把某个文件里的 from 换成 to, 测试必须变红。 */
const MUTATIONS = [
    // ── 闸门: 界面这一半 ───────────────────────────────────────────
    {
        name: 'JS: retestBlocked 永远是 false (闸门形同虚设)',
        file: 'app.js',
        from: `        const retestBlocked = computed(() =>
            !!(retestGate.value && retestGate.value.allowed === false));`,
        to: `        const retestBlocked = computed(() => false);`,
    },
    {
        name: 'JS: refreshRetestGate 不问后端 (自己拍脑袋说「能」)',
        file: 'app.js',
        from: `                const r = await fetch('/api/test/retest-gate?run_id=' + rid);`,
        to: `                const r = await fetch('/api/test/retest-gate?run_id=' + 999999);`,
    },
    {
        name: 'JS: refreshRetestGate 问的是别的轮次 (问错了对象)',
        file: 'app.js',
        from: `                const r = await fetch('/api/test/retest-gate?run_id=' + rid);`,
        to: `                const r = await fetch('/api/test/retest-gate?run_id=' + (rid + 1));`,
    },
    {
        name: 'JS: refreshRetestGate 拿到了结果也不记 (永远不拦)',
        file: 'app.js',
        from: `                retestGate.value = (data && typeof data.allowed === 'boolean')
                    ? data : null;`,
        to: `                retestGate.value = null;`,
    },
    {
        name: 'JS: 问不到后端时也拦 (网线一断就把按钮弄没了)',
        file: 'app.js',
        from: `            } catch (e) {
                retestGate.value = null;
            }`,
        to: `            } catch (e) {
                retestGate.value = { allowed: false, reason: '问不到后端', reason_code: 'x' };
            }`,
    },
    {
        name: 'JS: 板子重启后不重新问闸门 (旧页面一直摆着「重测」按钮)',
        file: 'app.js',
        from: `            if (!isRunning.value && runId.value) {
                refreshRetestGate(runId.value);
            }`,
        to: `            /* 不问了 */`,
    },
    {
        name: 'JS: 后端拒了(必须全测)时界面不记闸门状态 (按钮还摆着)',
        file: 'app.js',
        from: `                        retestGate.value = {
                            allowed: false,
                            reason: data.error || data.detail || '',
                            reason_code: data.reason_code || '',
                        };`,
        to: `                        /* 不记 */`,
    },
    {
        name: 'JS: 后端拒了(必须全测)时说的是「重测启动失败」(工人以为是工具坏了)',
        file: 'app.js',
        from: `                        globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';`,
        to: `                        globalError.value = '重测启动失败: ' + (data.error || '');`,
    },
    {
        name: 'JS: 后端拒了之后界面不解锁 (永远卡在「运行中」)',
        file: 'app.js',
        from: `                        globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';
                    } else {`,
        to: `                        globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';
                        return;
                    } else {`,
    },

    // ── 历史页那个入口: 不许回来 ───────────────────────────────────
    {
        name: 'JS: 把历史页的重测入口又加回来 (工人还能补测上一轮)',
        file: 'app.js',
        from: `        const retestNotPassed = async () => {
            await retestRun(runId.value, retestableItemNames.value, '这一轮');
        };`,
        to: `        const retestNotPassed = async () => {
            await retestRun(runId.value, retestableItemNames.value, '这一轮');
        };
        const historyRetestableNames = (detail) => (detail && detail.results || [])
            .filter(r => r.status === 'failed')
            .map(r => r.test_name);
        const retestHistoryRun = async (detail) => {
            await retestRun(detail.id, historyRetestableNames(detail), '那条记录');
        };`,
    },
    {
        name: 'HTML: 历史页那个「重测」按钮又回来了',
        file: 'index.html',
        from: `                                            <div class="history-detail-actions">`,
        to: `                                            <div class="history-detail-actions">
                                                <button v-if="historyRetestableNames(historyDetail).length"
                                                        class="btn-warning"
                                                        @click="retestHistoryRun(historyDetail)">
                                                    🔂 重测失败/跳过/没跑到 ({{ historyRetestableNames(historyDetail).length }})
                                                </button>`,
    },
    {
        // ⚠️ **换个名字的入口** —— 前面那几条断言盯的是
        //   `historyRetestableNames` / `retestHistoryRun` 这两个**标识符**;
        //   要是有人用**别的名字**把入口写回来(`doRetest`), 它们一条都不红。
        //   ⇒ 这条变异证明「历史记录那一块里不许有补测入口」那条**行为级**
        //   断言真的咬得住。
        name: 'HTML: 历史页用**别的名字**把补测入口写回来(前面那几条断言看不见)',
        file: 'index.html',
        from: `                                            <div class="history-detail-actions">`,
        to: `                                            <div class="history-detail-actions">
                                                <button class="btn-warning"
                                                        @click="doRetest(historyDetail)">
                                                    🔂 再测一次
                                                </button>`,
    },

    // ── 模板: 闸门管着按钮 ─────────────────────────────────────────
    {
        name: 'HTML: 总结页的重测按钮不看闸门 (断电维修了也摆着)',
        file: 'index.html',
        from: `                        v-if="hasRetestableItems && !retestBlocked"`,
        to: `                        v-if="hasRetestableItems"`,
    },
    {
        name: 'HTML: 闸门拦下来时的那块提示没了 (工人不知道要重跑整轮)',
        file: 'index.html',
        from: `                <div v-if="retestBlocked" class="env-banner warn" role="status">`,
        to: `                <div v-if="false" class="env-banner warn" role="status">`,
    },
    {
        name: 'HTML: 那块提示不摆后端给的话 (界面自己另写一套)',
        file: 'index.html',
        from: `                    ⚠ <b>这一轮现在不能只补测几项</b> —— {{ retestGate.reason }}`,
        to: `                    ⚠ <b>这一轮现在不能只补测几项</b> —— 请重跑整轮(全测)`,
    },

    // ── 共享的那一半: 重测流程本身别被改坏 ─────────────────────────
    {
        name: 'JS: 重测时不检查「有没有别的测试在跑」(允许插队)',
        file: 'app.js',
        from: `            if (isRunning.value) {
                // ⚠️ 2026-11-17: 原生 alert → 全局提示条。
                globalError.value = '当前有测试在运行, 结束后才能重测。';
                return;
            }`,
        to: `            /* 不检查了 */`,
    },
    {
        name: 'JS: 启动失败时不解锁界面 (永久卡在「运行中」)',
        file: 'app.js',
        from: `                        globalError.value = '重测启动失败: '
                            + (data.detail || data.error || '后端没说明原因');
                    }
                    isRunning.value = false;
                    window._retesting = false;`,
        to: `                        globalError.value = '重测启动失败: '
                            + (data.detail || data.error || '后端没说明原因');
                    }`,
    },
    {
        name: 'JS: 重测时不把要重测的项摆成「等待」(向导页看着还是旧状态)',
        file: 'app.js',
        from: `            for (const name of names) {
                const r = resultList.value.find(x => x.name === name);
                if (r) {
                    r.status = 'pending';
                    r.pct = 0;
                    r.metrics = {};
                    r.error = null;
                }
            }`,
        to: `            /* 不铺了 */`,
    },

    // ── 后端把这一轮判死 ⇒ 界面得还原(这一轮其实一项都没跑) ────────
    {
        name: 'JS: 后端拒了之后不还原那几项 (一直停在「等待」, 看着像在跑)',
        file: 'app.js',
        from: `            const restorePrev = () => {
                for (const p of prevState) {
                    if (!p) continue;
                    p.row.status = p.status;
                    p.row.pct = p.pct;
                    p.row.metrics = p.metrics;
                    p.row.error = p.error;
                }
            };`,
        to: `            const restorePrev = () => { /* 不还原 */ };`,
    },
    {
        name: 'JS: 还原时不还原状态(只还原了视图, 那几项还是「等待」)',
        file: 'app.js',
        from: `                    p.row.status = p.status;`,
        to: `                    p.row.status = 'pending';`,
    },
    {
        name: 'JS: 被拒之后不回到总结页 (工人停在向导页, 看不懂为什么)',
        file: 'app.js',
        from: `                    restorePrev();
                    currentTestIndex.value = prevIdx;
                    view.value = prevView;
                } else if (data.dropped_tests && data.dropped_tests.length) {`,
        to: `                    restorePrev();
                    currentTestIndex.value = prevIdx;
                    view.value = 'wizard';
                } else if (data.dropped_tests && data.dropped_tests.length) {`,
    },
    {
        name: 'JS: 请求没发出去时不还原(界面留着「等待」, 像在跑)',
        file: 'app.js',
        from: `                restorePrev();
                currentTestIndex.value = prevIdx;
                view.value = prevView;
            }
        };`,
        to: `                /* 不还原 */
            }
        };`,
    },

    // ── 闸门不只认「板子重启过」这一种理由 + 提示的措辞/样式 ─────────
    {
        name: 'JS: 闸门只认「板子重启过」这一种理由(「不是当轮」拦不住)',
        file: 'app.js',
        from: `        const retestBlocked = computed(() =>
            !!(retestGate.value && retestGate.value.allowed === false));`,
        to: `        const retestBlocked = computed(() =>
            !!(retestGate.value && retestGate.value.reason_code === 'board_rebooted'));`,
    },
    {
        name: 'HTML: 提示里又出现「失败」两个字(这一轮不是不合格, 是不能只补测)',
        file: 'index.html',
        from: `                    ⚠ <b>这一轮现在不能只补测几项</b> —— {{ retestGate.reason }}`,
        to: `                    ⚠ <b>这一轮不能只补测失败项</b> —— {{ retestGate.reason }}`,
    },
    {
        name: 'HTML: 提示不用「有项没测成」那档(挂成红色 = 板子要送修)',
        file: 'index.html',
        from: `                <div v-if="retestBlocked" class="env-banner warn" role="status">`,
        to: `                <div v-if="retestBlocked" class="env-banner" role="status">`,
    },

    // ── 2026-11-23 复核收进来的那批 ─────────────────────────────────
    // 症状: 上一轮的话挂到下一轮 / 后端说的话被丢掉 / 点了没反应 /
    //       「全测」只是嘴上说说 / 提示块指错方向。
    {
        name: 'JS: 开新一轮时不清上一轮的全局提示条 (新一轮被说成「也作废」)',
        file: 'app.js',
        from: `            globalError.value = '';
            // 「这一轮要整轮重测」那条提醒是**配置页上**的话 ⇒ 一旦开跑,
            // 就不是配置页了 ⇒ 清掉(下一轮进配置页重新按闸门状态决定)。
            forceFullNext.value = false;`,
        to: `            /* 不清 */
            // 「这一轮要整轮重测」那条提醒是**配置页上**的话 ⇒ 一旦开跑,
            // 就不是配置页了 ⇒ 清掉(下一轮进配置页重新按闸门状态决定)。
            forceFullNext.value = false;`,
    },
    {
        name: 'JS: run_started 那条事件里不清上一轮的全局提示条',
        file: 'app.js',
        from: `                    // ⚠️ **上一轮的全局提示条也一并清掉**(2026-11-23 复核):
                    //   它挂在所有屏的顶上 ⇒ 不清的话, 新一轮正在跑, 顶上却挂着
                    //   上一轮那句「请重跑整轮」⇒ 工人以为**新一轮也作废**。
                    globalError.value = '';`,
        to: `                    // ⚠️ **上一轮的全局提示条也一并清掉**(2026-11-23 复核):
                    //   它挂在所有屏的顶上 ⇒ 不清的话, 新一轮正在跑, 顶上却挂着
                    //   上一轮那句「请重跑整轮」⇒ 工人以为**新一轮也作废**。`,
    },
    {
        name: 'JS: 回配置页时不清闸门状态 (新一轮的「重测」按钮一直藏着)',
        file: 'app.js',
        from: `            const wasRetestBlocked = retestBlocked.value;
            retestGate.value = null;`,
        to: `            const wasRetestBlocked = retestBlocked.value;`,
    },
    {
        name: 'JS: 进配置页时不把测试项全勾上 (「全测」只是嘴上说说)',
        file: 'app.js',
        from: `                forceFullNext.value = true;
                for (const name in tests) {
                    if (tests[name]) tests[name].enabled = true;
                }`,
        to: `                forceFullNext.value = true;`,
    },
    {
        name: 'JS: 不读后端返回的 data.detail (那句人话整个丢掉)',
        file: 'app.js',
        from: `                            + (data.detail || data.error || '后端没说明原因');`,
        to: `                            + (data.error || '后端没说明原因');`,
    },
    {
        name: 'JS: 已经知道不能补测了还是弹确认框 (工人白点一次)',
        file: 'app.js',
        from: `            if (retestBlocked.value) {
                globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';
                return;
            }`,
        to: `            /* 不拦 */`,
    },
    {
        name: 'JS: 没找到这一轮时静默返回 (点了按钮什么都没发生)',
        file: 'app.js',
        from: `                globalError.value = '这一轮没法只补测几项(没找到这一轮的编号或没挑出项)'
                    + '—— 请重跑整轮(全测)';
                return;`,
        to: `                return;`,
    },
    {
        name: 'HTML: 提示里写「点上面的」(那个按钮其实在提示块**下面**)',
        file: 'index.html',
        from: `                    <span class="env-note">要继续测这一轮, 请点「🔁 重新测试」重跑整轮(全测)</span>`,
        to: `                    <span class="env-note">要继续测这一轮, 请点上面的「🔁 重新测试」重跑整轮(全测)</span>`,
    },
    {
        name: 'HTML: 提示块没有 role="status" (读屏软件不会念出来)',
        file: 'index.html',
        from: `                <div v-if="retestBlocked" class="env-banner warn" role="status">`,
        to: `                <div v-if="retestBlocked" class="env-banner warn">`,
    },
    {
        name: 'HTML: 未测那张卡片不看闸门 (入口没了还叫工人「请重测这 N 项」)',
        file: 'index.html',
        from: `                                <template v-if="retestBlocked">这一轮要<b>整轮重测</b>(见上面那块提示)</template>`,
        to: `                                <template v-if="false">这一轮要<b>整轮重测</b>(见上面那块提示)</template>`,
    },
    {
        name: 'HTML: 配置页上不摆「这一轮要整轮重测」那句说明',
        file: 'index.html',
        from: `                <div v-if="forceFullNext" class="env-banner warn">`,
        to: `                <div v-if="false" class="env-banner warn">`,
    },

    // ── 2026-11-23 第三轮: 后端自己核完清单之后, 界面那两条新路 ──────
    {
        name: 'JS: 后端说「这几项没跑」时界面不说 (工人以为只跑了自己点的那些)',
        file: 'app.js',
        from: `                } else if (data.not_retestable && data.not_retestable.length) {`,
        to: `                } else if (false) {`,
    },
    {
        name: 'JS: 后端说「这几项没跑」时只说个数, 不说是哪几项',
        file: 'app.js',
        from: `                    globalError.value = \`以下项这一轮已经过了(不用重测), 本次没跑: \${data.not_retestable.join(', ')}\`;`,
        to: `                    globalError.value = \`以下项这一轮已经过了(不用重测), 本次没跑: \${data.not_retestable.length} 项\`;`,
    },
    {
        name: 'JS: 开新一轮被拒时**不把缺的项勾上** (工人得自己数、自己勾)',
        file: 'app.js',
        from: `                    const miss = Array.isArray(data.missing) ? data.missing : [];
                    for (const name of miss) {
                        if (tests[name]) tests[name].enabled = true;
                    }`,
        to: `                    const miss = Array.isArray(data.missing) ? data.missing : [];
                    /* 不勾 */`,
    },
    {
        name: 'JS: 开新一轮被拒时不说「已经替你勾上了」(工人以为界面坏了)',
        file: 'app.js',
        from: `                        + (miss.length
                            ? ' —— 已经把缺的项给你勾上了, 直接再点一次「开始测试」就行'
                            : '');`,
        to: `                        + '';`,
    },
    {
        name: 'JS: 开新一轮被拒时把后端那句人话丢了 (界面上只剩半句)',
        file: 'app.js',
        from: `                    startError.value = (data.error || '这一轮必须全测')`,
        to: `                    startError.value = '这一轮必须全测'`,
    },

    // ── 2026-11-23 第四轮: 历史页那个「重新测试这一轮」= **重跑整轮** ──
    //  用户第二句: 「历史界面不允许任何情况下的只测异常项, **只能全部重新测试**」。
    {
        name: 'JS: 历史页重测时**不先全取消**(这一轮没跑的那几项也留着勾)',
        file: 'app.js',
        from: `            for (const n in tests) {
                if (tests[n]) tests[n].enabled = false;
            }`,
        to: `            /* 不取消 */`,
    },
    {
        name: 'JS: 历史页重测时**只勾「这一轮要跑的」以外的**(等于一项都不勾)',
        file: 'app.js',
        from: `                if (on || ran.has(n)) names.push(n);`,
        to: `                if (!on) names.push(n);`,
    },
    {
        name: 'JS: 历史页重测**不回配置页**(工人不知道要跑哪几项)',
        file: 'app.js',
        from: `            goConfig();
            if (view.value !== 'main') {`,
        to: `            if (view.value !== 'main') {`,
    },
    {
        name: 'JS: 历史页重测**不摆那句说明**(工人以为还是补测)',
        file: 'app.js',
        from: `            historyRetestNote.value = '报告 #' + d.id + ' 要跑的 ' + n_ok
                + ' 项已经全勾上了 —— 点「开始测试」就是重跑整轮'`,
        to: `            historyRetestNote.value = '报告 #' + d.id + ' 要跑的 ' + n_ok
                + ' 项已经勾上了'`,
    },
    {
        name: 'JS: 历史页重测时**静默返回**(没点开记录就点 ⇒ 点了没反应)',
        file: 'app.js',
        from: `                globalError.value = '先点开一条历史记录 —— 再点「重新测试这一轮」';
                return;`,
        to: `                return;`,
    },
    {
        name: 'JS: 这一轮没记录要跑的项时**静默返回**(点了没反应)',
        file: 'app.js',
        from: `                globalError.value = '这一轮没有记录要跑的项 —— 请自己选要测哪几项';
                return;`,
        to: `                return;`,
    },
    {
        name: 'HTML: 历史页那个「重新测试这一轮」按钮**没了**(工人没路可走)',
        file: 'index.html',
        from: `                                                <button class="btn-secondary" @click="startFullRoundFromHistory()">
                                                    🔁 重新测试这一轮(全测)
                                                </button>`,
        to: `                                                <!-- 按钮没了 -->`,
    },
    {
        name: 'HTML: 历史页那个按钮**改成走补测**(又变回「只测异常项」)',
        file: 'index.html',
        from: `                                                <button class="btn-secondary" @click="startFullRoundFromHistory()">`,
        to: `                                                <button class="btn-secondary" @click="retestNotPassed()">`,
    },

    // ── 总结页那套口径(另一个测试文件盯着的) ───────────────────────
    {
        name: 'JS: 总结页的可重测清单里没有「跳过」的项',
        file: 'app.js',
        summary: true,
        from: `        const retestableItemNames = computed(() =>
            resultList.value
                .filter(r => r.status === 'failed' || r.status === 'error'
                         || r.status === 'skipped' || r.status === 'stopped')
                .map(r => r.name)
        );`,
        to: `        const retestableItemNames = computed(() =>
            resultList.value
                .filter(r => r.status === 'failed' || r.status === 'error')
                .map(r => r.name)
        );`,
    },
    // ── 2026-11-24: 【16】那几条「口头约定」也得有人盯着 ────────────
    //  上一版这几处**写在代码里了, 但没人盯着** ⇒ 改回去测试照样全绿。
    {
        name: 'JS: 开跑时**不清**上一轮的全局提示条(新一轮被误判作废)',
        file: 'app.js',
        from: `            globalError.value = '';
            // 「这一轮要整轮重测」那条提醒是**配置页上**的话`,
        to: `            /* 忘了清 */
            // 「这一轮要整轮重测」那条提醒是**配置页上**的话`,
    },
    {
        name: 'JS: 开跑时**不清**「这一轮要整轮重测」那条提醒',
        file: 'app.js',
        from: `            forceFullNext.value = false;
            // ⚠️ 「已经给你勾上了哪几项」那句也一样`,
        to: `            /* 忘了清 */
            // ⚠️ 「已经给你勾上了哪几项」那句也一样`,
    },
    {
        name: 'JS: 开跑时**不清**「已经全勾上了」那句说明',
        file: 'app.js',
        from: `            historyRetestNote.value = '';`,
        to: `            /* 忘了清 */`,
    },
    {
        name: 'JS: 闸门拦着时**静默返回**(工人点了没反应)',
        file: 'app.js',
        from: `                globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';
                return;`,
        to: `                return;`,
    },
    {
        name: 'JS: 闸门拦着时**照样往下走**(去调补测接口 + 弹确认框)',
        file: 'app.js',
        from: `            if (retestBlocked.value) {
                globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';`,
        to: `            if (false) {
                globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';`,
    },
    {
        name: 'JS: 后端判死时**不摆那句短话**(屏幕上什么都不说)',
        file: 'app.js',
        from: `                        globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';`,
        to: `                        globalError.value = '';`,
    },
    {
        name: 'HTML: 未通过那张卡上「不能只补测几项」那句**没了**',
        file: 'index.html',
        from: `                            <span v-if="retestBlocked">—— 但这一轮<b>不能只补测几项</b>(见上面那块提示), 要<b>整轮重测</b></span>
`,
        to: ``,
    },
    {
        name: 'HTML: 「已经全勾上了」那条说明改成 **warn**(橙=有项没测成)',
        file: 'index.html',
        from: `<div v-if="historyRetestNote" class="env-banner info" role="status">`,
        to: `<div v-if="historyRetestNote" class="env-banner warn" role="status">`,
    },
    {
        name: 'HTML: 「已经全勾上了」那条说明改成**告警那档**(红=设备不合格)',
        file: 'index.html',
        from: `<div v-if="historyRetestNote" class="env-banner info" role="status">`,
        to: `<div v-if="historyRetestNote" class="env-banner error" role="status">`,
    },
    {
        name: 'HTML: 「已经全勾上了」那条说明里出现「**失败**」二字',
        file: 'index.html',
        from: `<span class="env-note">这里不是补测: 原来过了的那几项也重跑一遍。要测别的, 自己改勾选。</span>`,
        to: `<span class="env-note">这里不是补测: 原来失败的那几项也重跑一遍。要测别的, 自己改勾选。</span>`,
    },
    {
        name: 'HTML: 「已经全勾上了」那条说明里露出 markdown 的 ** ',
        file: 'index.html',
        from: `<span class="env-note">这里不是补测: 原来过了的那几项也重跑一遍。要测别的, 自己改勾选。</span>`,
        to: `<span class="env-note">这里**不是**补测: 原来过了的那几项也重跑一遍。要测别的, 自己改勾选。</span>`,
    },

    // ── 2026-11-24: 只读复核查出来的几条(前端那一半) ────────────────
    {
        name: 'JS: 历史重跑**不回填旋钮值**(拿现在的默认值去跑 ⇒ 假通过)',
        file: 'app.js',
        from: `                const c = plan[n];
                if (c && typeof c === 'object') {
                    const keep = tests[n];
                    for (const k in c) {
                        if (k !== 'enabled') keep[k] = c[k];
                    }
                }`,
        to: `                const c = plan[n];`,
    },
    {
        name: 'JS: 历史重跑**只认 enabled**(老记录没有这个旗标 ⇒ 入口不work)',
        file: 'app.js',
        from: `                if (on || ran.has(n)) names.push(n);
            }
            for (const n of ran) {
                if (names.indexOf(n) < 0) names.push(n);
            }`,
        to: `                if (on) names.push(n);
            }`,
    },
    {
        name: 'JS: 配置还没加载好时**不等它**(刚勾上的项被默认值冲掉)',
        file: 'app.js',
        from: `            if (!configLoaded.value) {
                await loadConfig();`,
        to: `            if (false) {
                await loadConfig();`,
    },
    {
        name: 'JS: 一项都勾不上时**也写「已经全勾上了」**(叫他点按不动的按钮)',
        file: 'app.js',
        from: `            if (!applicable.length) {`,
        to: `            if (false) {`,
    },
    {
        name: 'JS: 横幅**不说「会新开一轮」**(工人以为那条记录被重测过了)',
        file: 'app.js',
        from: `+ '。会新开一轮(历史里会多一条新记录), 原来那条 #' + d.id`,
        to: `+ ''`,
    },
    {
        name: 'JS: 不在册的项**只报个数不报名字**',
        file: 'app.js',
        from: `+ missing.join('、')`,
        to: `+ ''`,
    },
    {
        name: 'JS: 后端自动补勾之后**不改横幅**(上面的数字当场过期)',
        file: 'app.js',
        from: `                    if (historyRetestNote.value) {`,
        to: `                    if (false) {`,
    },
    {
        name: 'JS: 回配置页时**不清上一轮的报错**',
        file: 'app.js',
        from: `            startError.value = '';
            // 跑测期间**不许**回配置页`,
        to: `            // 跑测期间**不许**回配置页`,
    },
    {
        name: 'JS: 横幅用「第 N 轮」(id 跨板子递增 ⇒ 工人会数错)',
        file: 'app.js',
        from: `'报告 #' + d.id + ' 要跑的 ' + n_ok`,
        to: `'第 ' + d.id + ' 轮要跑的 ' + n_ok`,
    },
    {
        name: 'JS: 记录是**别的板子**的**不点破**',
        file: 'app.js',
        from: `            const snNote = (d.sn && !snUnknown.value && d.sn !== sn.value)
                ? '。注意: 这条记录是另一台板子(SN ' + d.sn + ')的'
                : '';`,
        to: `            const snNote = '';`,
    },
    {
        name: 'HTML: 那条说明**去掉 role="status"**(读屏软件不念)',
        file: 'index.html',
        from: `<div v-if="historyRetestNote" class="env-banner info" role="status">`,
        to: `<div v-if="historyRetestNote" class="env-banner info">`,
    },
    {
        name: 'HTML: 开跑失败那块**没有「知道了」按钮**(上一轮的报错关不掉)',
        file: 'index.html',
        from: `                    <button class="btn-secondary start-error-close"
                            @click="startError = ''"
                            title="关掉这一条">知道了</button>
`,
        to: ``,
    },
    {
        name: 'HTML: 历史那一行**键盘展开不了**(键盘用户够不到那个按钮)',
        file: 'index.html',
        from: `                                tabindex="0" role="button"
                                @click="toggleHistoryDetail(h.id)"
                                @keydown.enter="toggleHistoryDetail(h.id)"
                                @keydown.space.prevent="toggleHistoryDetail(h.id)">`,
        to: `                                @click="toggleHistoryDetail(h.id)">`,
    },

    {
        name: 'HTML: 总结页按钮上的数字写死 (跳过项没算进去)',
        file: 'index.html',
        summary: true,
        from: `>🔂 重测失败/跳过/没跑到 ({{ retestableCount }})</button>`,
        to: `>🔂 重测失败/跳过/没跑到 ({{ failedCount }})</button>`,
    },
];

/* 每次跑用全新的临时目录(mkdtemp), 不删任何东西 —— 免得误删。 */
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'mut_retest_gate_'));
for (const f of ['index.html', 'style.css', 'app.js']) {
    fs.copyFileSync(path.join(SRC, f), path.join(TMP, f));
}
console.log(`副本在 ${TMP}\n`);

let bad = 0;

/* ⚠️ **先跑一遍「原样」的副本** —— 基线必须**全绿**, 否则后面每一条变异报
 *   「咬得动」都可能是**副本本身就红**(缺文件/基线坏了)⇒ 证据全空。
 *   (2026-11-23 复核提出来的洞: 以前这条自检没有, 基线绿是人肉验的。) */
{
    let bcode = 0, bout = '';
    try {
        bout = execFileSync('node', [TEST], {
            env: { ...process.env, AGING_STATIC_DIR: TMP },
            encoding: 'utf8',
            stdio: ['ignore', 'pipe', 'pipe'],
        });
    } catch (e) {
        bcode = e.status === undefined ? -1 : e.status;
        bout += (e.stdout || '') + (e.stderr || '');
    }
    const bfails = (bout.match(/✗/g) || []).length;
    if (bcode !== 0 || bfails) {
        console.log(`\n✗ **基线就不绿**(exit=${bcode}, ${bfails} 项失败) —— `
            + `副本本身有问题 ⇒ 后面每条变异的证据都不算数:\n${bout.slice(-1500)}`);
        process.exit(1);
    }
    console.log('基线: 原样副本跑测试 —— 全绿 ✓ (下面每条变异才可信)\n');
}

for (const mut of MUTATIONS) {
    const p = path.join(TMP, mut.file);
    const orig = fs.readFileSync(p, 'utf8');
    const hits = orig.split(mut.from).length - 1;
    if (hits !== 1) {
        console.log(`\n✗ ${mut.name}\n   → 锚点命中 ${hits} 次(要 1 次; `
            + `命中多次 ⇒ 变异比说明里窄, 证据不成立): ${mut.from.slice(0, 60)}...`);
        bad++;
        continue;
    }
    fs.writeFileSync(p, orig.replace(mut.from, mut.to));
    let code = 0, out = '';
    /* 带 summary 标记的变异: 重测那套断言盯不到通过率口径, 两个测试都跑,
     * 任意一个变红就算守住了。 */
    const tests = mut.summary ? [TEST, TEST_SUMMARY] : [TEST];
    for (const t of tests) {
        try {
            const o = execFileSync('node', [t], {
                env: { ...process.env, AGING_STATIC_DIR: TMP },
                encoding: 'utf8',
                stdio: ['ignore', 'pipe', 'pipe'],
            });
            out += o;
        } catch (e) {
            code = e.status === undefined ? -1 : e.status;
            out += (e.stdout || '') + (e.stderr || '');
        }
    }
    const fails = (out.match(/✗/g) || []).length;
    if (code !== 0 && fails === 0) {
        /* ⚠️ **红了但一个 ✗ 都没有** ⇒ 那是**崩了**(基线本来就红),
         *    不是被断言咬住的 ⇒ 不算数。 */
        console.log(`\n✗ ${mut.name}\n   → 红了, 但一个 ✗ 都没有 (exit=${code}) —— `
            + `这是**崩了**, 不是被断言咬住的, 不算数:\n${out.slice(-800)}`);
        bad++;
    } else if (code !== 0) {
        console.log(`\n✓ ${mut.name}\n   → 测试变红 (exit=${code}, ${fails} 项失败) —— 咬得动`);
    } else {
        console.log(`\n✗ ${mut.name}\n   → 测试还是绿的! 这个变异没被守住`);
        bad++;
    }
    fs.writeFileSync(p, orig);   // 还原
}

console.log(bad === 0
    ? '\n全部变异都被抓住了 ✓'
    : `\n有 ${bad} 个变异没被抓住 ✗`);
process.exit(bad === 0 ? 0 : 1);

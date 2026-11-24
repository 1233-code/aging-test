/* 变异测试: 故意把 2026-11-17 那轮前端优化改坏, 看
 * tests/test_frontend_polish.js 会不会红。
 *
 * 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
 * 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
 * 就是亲手把代码改坏, 看它是不是真的红。
 *
 * 这一份守的是:
 *   ① 错误提示不许回到原生 `alert()`(原生框会打断人)—— 全走全局提示条;
 *      且提示条**不许是红底**(红底 = 「设备不合格」的颜色, 而这些全是
 *      工具自己的问题 ⇒ 挂红色会被工人读成板子坏了);
 *   ② 操作员的答复没送到时, 弹窗要**留着**(工人能再点一次);
 *   ③ Esc **不许等同于「跳过」**(会悄悄丢一项结论);
 *   ④ 向导页要看得见整轮哪些项过了(项状态带);
 *   ⑤ 历史页**不许再有搜索框**(2026-11-17 撤 —— 一台设备不会测很多次 ⇒
 *      历史表本来就不长, 扫一眼就行 ⇒ 输入框白占一行屏幕);
 *      ⚠️ 但历史表里**「SN」这一列要留着**(好看 + 追溯锚点)⇒ **只有
 *      「按 SN 搜」是多余的**(按手册「一根盘配一块板」⇒ 表里每行的 SN 都一样);
 *      ⚠️ ⚠️ **2026-11-17 补充**: 「一根盘配一块板」**只是产线新盘的用法** ——
 *      开发盘在多块板之间流转过时(实测这根盘混了**三个** SN), 表里每行的 SN
 *      **就不一样了** ⇒ 「按 SN 搜」在那种盘上其实有用 ⇒ 撤搜索框是**界面取舍**
 *      而不是「技术上搜不到」, 想加回来随时能加;
 *   ⑥ 日志别逐行重排(一批行只排一次);
 *   ⑦ 弹窗要有 role="dialog" / aria-modal, 键盘焦点要看得见。
 *
 * 做法: 把 static/ 复制一份到临时目录, 在副本上做一处改动, 用
 * AGING_STATIC_DIR (和 AGING_APP_JS 等) 指过去跑测试。
 *
 * ⚠️ 只在**副本**上改 —— 仓库里 static/ 是产线在跑的那份, 改坏了没人知道。
 *
 * 跑法: node tests/_mutate_frontend_polish.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const os = require('os');
const { execFileSync } = require('child_process');

const REPO = path.join(__dirname, '..');
const SRC = path.join(REPO, 'static');
const TEST = path.join(__dirname, 'test_frontend_polish.js');

/* 每个变异: 把某个文件里的 from 换成 to, 测试必须变红。
 * `steps` 是**多步**的(每步一个 from/to, 按顺序做)。 */
const MUTATIONS = [
    /* ── ① 错误提示不许回到原生框 ────────────────────────────── */
    {
        name: 'JS: 「关服务时正在跑」又弹原生框(打断人)',
        file: 'app.js',
        from: `                globalError.value = '测试正在运行, 请先点「停止」, 等测试结束后再关闭服务。';`,
        to: `                alert('测试正在运行, 请先点「停止」, 等测试结束后再关闭服务。');`,
    },
    {
        name: 'JS: 「重测启动失败」又弹原生框',
        file: 'app.js',
        from: `                        globalError.value = '重测启动失败: '
                            + (data.detail || data.error || '后端没说明原因');`,
        to: `                        alert('重测启动失败: '
                            + (data.detail || data.error || '后端没说明原因'));`,
    },
    /* ⚠️ 提示条不许是红底 —— 红底在这个项目里是「设备不合格」的颜色 */
    {
        name: 'CSS: 全局提示条改成红底(工人读成板子不合格)',
        file: 'style.css',
        from: `    border-left: 4px solid #f9a825;
    border-radius: 4px;
    background: #fff8e1;
    color: #7a5800;`,
        to: `    border-left: 4px solid #c62828;
    border-radius: 4px;
    background: #ffebee;
    color: #b71c1c;`,
    },
    {
        name: 'HTML: 整条全局提示条被删了(界面上一句话都没有)',
        file: 'index.html',
        from: `        <div v-if="globalError" class="global-error" role="alert">
            <span class="global-error-icon">⚠️</span>
            <span class="global-error-text">{{ globalError }}</span>
            <button class="btn-text global-error-close" @click="globalError = ''"
                    title="关掉这条提示">知道了</button>
        </div>`,
        to: `        <!-- 全局提示条被删掉了 -->`,
    },
    /* ── ② 答复没送到 ⇒ 弹窗要留着 ──────────────────────────── */
    {
        name: 'JS: 答复没送到时把弹窗收掉了(工人没法再点一次, 后端还在等)',
        file: 'app.js',
        from: `                if (tfPrompt.value.visible) {
                    tfPrompt.value.error = msg;`,
        to: `                tfPrompt.value.visible = false;
                ethPrompt.value.visible = false;
                if (tfPrompt.value.visible) {
                    tfPrompt.value.error = msg;`,
    },
    /* ── ③ Esc 不许等同于「跳过」 ────────────────────────────── */
    {
        name: 'JS: Esc 把 TF 卡弹窗关了(等于悄悄跳过这一项)',
        file: 'app.js',
        from: `            if (tfPrompt.value.visible || ethPrompt.value.visible) return;`,
        to: `            if (tfPrompt.value.visible) { tfPrompt.value.visible = false; return; }
            if (ethPrompt.value.visible) { ethPrompt.value.visible = false; return; }`,
    },
    /* ── ④ 向导页的项状态带 ─────────────────────────────────── */
    {
        name: 'JS: 状态带里不再标当前项(工人看不出跑到哪儿了)',
        file: 'app.js',
        from: `                is_current: i === currentTestIndex.value,`,
        to: `                is_current: false,`,
    },
    {
        name: 'HTML: 状态带不遍历 wizardStrip 了(退化成空壳)',
        file: 'index.html',
        from: `                    <div v-for="w in wizardStrip" :key="w.name"`,
        to: `                    <div v-for="w in []" :key="w.name"`,
    },
    /* ── ⑤ 历史页筛选 ───────────────────────────────────────── */
    /* ── ⑥ 日志别逐行重排 ───────────────────────────────────── */
    {
        name: 'JS: 日志又逐行 await nextTick(每行一次重排)',
        file: 'app.js',
        from: `                    scheduleLogScroll();`,
        to: `                    await nextTick();
                    if (logEl.value) logEl.value.scrollTop = logEl.value.scrollHeight;`,
    },
    /* ── ⑧ 焦点陷阱 (2026-11-17 加) ─────────────────────────── */
    {
        name: 'JS: Tab 不绕圈了(焦点跑到弹窗外面去 → 外面那些键被盲按)',
        file: 'app.js',
        from: `            if (cur === want) {`,
        to: `            if (cur === undefined) {`,
    },
    {
        name: 'JS: 弹窗里一个键都没有时, 焦点被放出去跑',
        file: 'app.js',
        from: `                if (e && typeof e.preventDefault === 'function') e.preventDefault();
                return false;
            }`,
        to: `                return false;
            }`,
    },
    {
        name: 'JS: 弹窗打开后焦点不进去(还停在外面)',
        file: 'app.js',
        from: `            const target = items.length ? items[0] : container;`,
        to: `            const target = container;`,
    },
    {
        name: 'HTML: 弹窗的 id 没了(焦点陷阱找不着元素)',
        file: 'index.html',
        from: `id="tf-modal"`,
        to: `id="tf-modal-x"`,
    },
    /* ── ⑨ 预计总时长 (2026-11-17 加) ───────────────────────── */
    {
        name: 'JS: 「算不出来的那几项」被说成全都估得出来(编了一个数字)',
        file: 'app.js',
        from: `                s += '（' + e.known_count + ' 项有估值, 另 ' + unknown + ' 项的时长看设备）';`,
        to: `                s += '（' + e.count + ' 项）';`,
    },
    {
        name: 'JS: 估的时候不把工人当前填的数发过去(估的不是他要跑的那一轮)',
        file: 'app.js',
        from: `                if (c && c.enabled) body[name] = c;`,
        to: `                if (false) body[name] = c;`,
    },
    /* ── ⑩ 人员列 (2026-11-17 加) ───────────────────────────── */
    {
        name: 'HTML: 展开行的 colspan 没跟着列数(表格错位)',
        file: 'index.html',
        from: `<td colspan="9">`,
        to: `<td colspan="7">`,
    },
    /* ── ⑪ 撤掉历史表里的 SN 列 (2026-11-17) ─────────────────── */
    {
        name: 'HTML: 历史表里「SN」这一列又没了(列留着好看 + 是这一轮的追溯锚点)',
        file: 'index.html',
        from: `                            <th>SN</th>
`,
        to: ``,
    },
    {
        name: 'HTML: 每一行又不显示 SN 了(同上)',
        file: 'index.html',
        from: `                                <td :class="['sn-cell', { 'sn-unknown': !h.sn }]"
                                    :title="h.sn || '这一轮没记到 SN —— 归档前请人工核对设备'">
                                    {{ h.sn || 'unknown' }}
                                </td>
`,
        to: ``,
    },
    /* ── ⑫ 搜索框整个撤了 (2026-11-17) ──────────────────────── */
    {
        name: 'HTML: 历史页那个搜索框又回来了(一台设备不会测很多次 ⇒ 白占一行屏幕)',
        file: 'index.html',
        from: `                <table class="history-table" v-if="history.length">`,
        to: `                <div class="history-search">
                    <input id="history-filter" type="search" v-model="historyFilter"
                           placeholder="按 记录号 / 状态 / 测试人员 筛">
                </div>
                <table class="history-table" v-if="history.length">`,
    },
    {
        name: 'HTML: 表格又只遍历「筛过的那份」(filteredHistory)',
        file: 'index.html',
        from: `<template v-for="h in history" :key="h.id">`,
        to: `<template v-for="h in filteredHistory" :key="h.id">`,
    },
    {
        name: 'HTML: 「筛出 N / M 条」那个提示又回来了',
        file: 'index.html',
        from: `                <table class="history-table" v-if="history.length">`,
        to: `                <span class="hint-tag">筛出 {{ history.length }} / {{ history.length }} 条</span>
                <table class="history-table" v-if="history.length">`,
    },
    {
        name: 'HTML: 「没有匹配…」那句空结果文案又回来了',
        file: 'index.html',
        from: `                <p v-if="!history.length" class="empty">暂无历史记录</p>`,
        to: `                <p v-if="!history.length" class="empty">暂无历史记录</p>
                <p v-else class="empty">没有匹配「x」的记录</p>`,
    },
    {
        name: 'JS: app.js 里又留了一段筛选逻辑(historyFilter 又回来了)',
        file: 'app.js',
        from: `        const history = ref([]);`,
        to: `        const history = ref([]);
        const historyFilter = ref('');`,
    },
    /* ── ⑦ 无障碍 ───────────────────────────────────────────── */
    {
        name: 'HTML: TF 卡弹窗不标 role="dialog" / aria-modal 了',
        file: 'index.html',
        from: `            <div id="tf-modal" class="modal" role="dialog" aria-modal="true" aria-labelledby="tf-modal-title">`,
        to: `            <div id="tf-modal" class="modal">`,
    },
    {
        name: 'CSS: 键盘焦点圈被删了(键盘操作看不出焦点在哪)',
        file: 'style.css',
        from: `:focus-visible {
    outline: 2px solid #1976d2;
    outline-offset: 2px;
}`,
        to: `/* 键盘焦点圈被删掉了 */`,
    },
];

/* 每次跑用全新的临时目录(mkdtemp), 不删任何东西 —— 免得误删。 */
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'mut_polish_'));
for (const f of ['index.html', 'style.css', 'app.js']) {
    fs.copyFileSync(path.join(SRC, f), path.join(TMP, f));
}
console.log(`副本在 ${TMP}\n`);

let bad = 0;
for (const mut of MUTATIONS) {
    const p = path.join(TMP, mut.file);
    const orig = fs.readFileSync(p, 'utf8');
    const steps = mut.steps || [{ from: mut.from, to: mut.to }];
    let missing = null;
    let text = orig;
    for (const st of steps) {
        /* ⚠️ **锚点必须唯一** —— JS 的 `String.replace` 只换**第一处**,
         * 所以锚点不唯一时, 变异比说明里写的**窄**(只坏了一处)⇒
         * 「测试红了」可能是因为别的原因 ⇒ 证据不成立。 */
        const n = text.split(st.from).length - 1;
        if (n === 0) { missing = st.from; break; }
        if (n > 1) { missing = st.from + `  (出现 ${n} 处, 不唯一)`; break; }
        text = text.replace(st.from, st.to);
    }
    if (missing !== null) {
        console.log(`\n✗ ${mut.name}\n   → 变异点没找到/不唯一: ${missing.slice(0, 80)}...`);
        bad++;
        continue;
    }
    fs.writeFileSync(p, text);
    let code = 0, out = '';
    try {
        out = execFileSync('node', [TEST], {
            env: {
                ...process.env,
                AGING_STATIC_DIR: TMP,
                AGING_INDEX_HTML: path.join(TMP, 'index.html'),
                AGING_APP_JS: path.join(TMP, 'app.js'),
                AGING_STYLE_CSS: path.join(TMP, 'style.css'),
            },
            encoding: 'utf8',
            stdio: ['ignore', 'pipe', 'pipe'],
        });
    } catch (e) {
        code = e.status === undefined ? -1 : e.status;
        out = (e.stdout || '') + (e.stderr || '');
    }
    const fails = (out.match(/✗/g) || []).length;
    if (code !== 0 && fails === 0) {
        // ⚠️ **红了但一个 ✗ 都没有** —— 那多半不是断言把它咬住的, 而是
        //   测试自己崩了(app.js 语法错 → 加载不起来)。这种红是**假的**。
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

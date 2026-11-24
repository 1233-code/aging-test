/* 变异测试: 故意把 static/ 里「§8.2.6 上传报告」那一块改坏, 看
 * tests/test_frontend_upload.js 会不会红。
 *
 * 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
 * 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
 * 就是亲手把代码改坏, 看它是不是真的红。
 *
 * 做法: 把 static/ 复制一份到临时目录, 在副本上做一处改动, 用
 * AGING_STATIC_DIR 指过去跑测试。
 *
 * ⚠️ **锚点必须唯一** —— JS 的 `replace` 只换第一处, 锚点不唯一的话这个
 *   变异只改了一处, 证据就不成立(2026-11-09 吃过这个亏: 有几条变异从来没
 *   被验过)。所以下面每条都先数一遍出现次数, 不唯一就**直接报错**。
 *
 * 跑法: node tests/_mutate_frontend_upload.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const os = require('os');
const { execFileSync } = require('child_process');

const REPO = path.join(__dirname, '..');
const SRC = path.join(REPO, 'static');
const TEST = path.join(__dirname, 'test_frontend_upload.js');

const HTML_SRC = fs.readFileSync(path.join(SRC, 'index.html'), 'utf8');

/* 现从 index.html 里切出「历史页那个上传按钮」——
 * 手抄一大段 HTML 迟早抄错(一个空格变了, 变异点就找不到, 还会以为
 * 「变异没被抓住」)。切出来的字符串跟源文件逐字一致。 */
function sliceBetween(text, from, to, fromAfter) {
    const i = text.indexOf(from, fromAfter || 0);
    if (i < 0) throw new Error(`切不出这段: ${from.slice(0, 40)}`);
    const j = text.indexOf(to, i);
    if (j < 0) throw new Error(`切不出这段: ${to.slice(0, 40)}`);
    return text.slice(i, j + to.length);
}

const HIST_BTN = sliceBetween(
    HTML_SRC,
    '<button v-if="uploadConfigured && uploadUsable && historyDetail.pdf_path"',
    '</button>');

/* 每个变异: 把某个文件里的 from 换成 to, 测试必须变红。 */
const MUTATIONS = [
    {
        name: 'HTML: 汇总页那个上传按钮**不挂在 v-if 上**(没配地址也会出现)',
        file: 'index.html',
        from: `                    <button
                        v-if="uploadConfigured && uploadUsable && reportPath"`,
        to: `                    <button
                        v-if="reportPath"`,
    },
    {
        name: 'HTML: 历史页那个上传按钮整个删掉(历史里的那一轮传不了)',
        file: 'index.html',
        from: HIST_BTN,
        to: '',
    },
    {
        name: 'HTML: 历史页那行的小状态牌删掉(传没传出去看不见)',
        file: 'index.html',
        from: `                                                <span class="upload-state"
                                                      v-if="uploadConfigured && uploadUsable && historyDetail.pdf_path && uploadStates[historyDetail.id]">
                                                    {{ uploadStateText(uploadStates[historyDetail.id]) }}
                                                </span>`,
        to: '',
    },
    {
        name: 'JS: 不看后端说没配 —— 一律当「配好了」(没配的机器上也冒出按钮)',
        file: 'app.js',
        from: `        uploadConfigured.value = !!(data.upload && data.upload.configured);`,
        to: `        uploadConfigured.value = true;`,
    },
    {
        name: 'JS: 打开页面就**自动上传**(用户拍板的是「工人手动触发」)',
        file: 'app.js',
        /* ⚠️ **锚点放在 `uploadUsable` 赋值之后** —— uploadRun() 开头有一道
         *   「不能用就不许发」的闸(B12)⇒ 把自动上传插在**配置还没读出来**
         *   的时候, 会被那道闸拦住 ⇒ 变异等于没做(咬不动)。
         *   ⇒ 插在配置读出来之后, 才真的模拟得出「自动上传」。 */
        from: `            uploadUsable.value = !!data.upload && data.upload.configured
                && data.upload.usable !== false;`,
        to: `            uploadUsable.value = !!data.upload && data.upload.configured
                && data.upload.usable !== false;
            uploadRun(1);   // 变异: 自动上传`,
    },
    {
        name: 'JS: 成功提示里不说「已上传」(工人不知道到底传没传)',
        file: 'app.js',
        from: `                    uploadNote.value = '报告已上传到服务器';`,
        to: `                    uploadNote.value = '上传失败';`,
    },
    {
        name: 'JS: 失败后的状态写成「failed」(把工具的事说成板子不合格)',
        file: 'app.js',
        from: `                        [id]: { status: 'queued', message: body.message || '' },`,
        to: `                        [id]: { status: 'failed', message: body.message || '' },`,
    },
    {
        name: 'JS: 失败提示里不说「不影响测试结果」(工人以为这一轮白跑了)',
        file: 'app.js',
        from: "                    uploadNote.value = `${body.message || '这次没传上去'} —— 已排队待传, 不影响测试结果`;",
        to: "                    uploadNote.value = `${body.message || '这次没传上去'} —— 已排队待传`;",
    },
    {
        name: 'JS: 状态措辞用「失败」(产线上「失败」= 这一项不合格)',
        file: 'app.js',
        from: `            if (st.status === 'queued') return '待传';`,
        to: `            if (st.status === 'queued') return '失败';`,
    },
    {
        name: 'CSS: 上传提示改成红底(产线上红底 = 设备不合格)',
        file: 'style.css',
        from: `    background: #eceff1; border: 1px solid #90a4ae; color: #37474f;`,
        to: `    background: #ffebee; border: 1px solid #c62828; color: #c62828;`,
    },
    {
        name: 'CSS: 历史页那行的小牌改成橙底(产线上橙底 = 有项没测成)',
        file: 'style.css',
        from: `    background: #eceff1; border: 1px solid #90a4ae; color: #455a64;`,
        to: `    background: #fff3e0; border: 1px solid #f9a825; color: #e65100;`,
    },
    /* ── 坑 27(B6)───────────────────────────────────────────────── */
    {
        name: 'JS: 后端回 4xx/5xx 时**又承诺「有网时会自动重传」**(坑 27 —— '
            + '那一轮压根没排上队, 重试器里没有它)',
        file: 'app.js',
        from: "                    uploadNote.value = `${msg} —— 这一轮没排上队, 报告还在本地, 不影响测试结果`;",
        to: "                    uploadNote.value = `${msg} —— 不影响测试结果, 有网时会自动重传`;",
    },
    {
        name: 'JS: 后端回 4xx/5xx 时把状态写成「待传」(其实压根没排上队)',
        file: 'app.js',
        from: "                        [id]: { status: 'not_uploaded', message: msg },",
        to: "                        [id]: { status: 'queued', message: msg },",
    },
    {
        name: 'JS: 500 的兜底文案里又出现「失败」两个字(D11)',
        file: 'app.js',
        from: "                    const msg = body.detail || `上传请求没被接收 (HTTP ${r.status})`;",
        to: "                    const msg = body.detail || `上传请求失败 (HTTP ${r.status})`;",
    },
    /* ── 坑 33(2026-11-20 复查)─────────────────────────────────── */
    {
        name: 'JS: 刷新历史失败就把刚才那条上传提示冲掉(坑 33 —— 「刷新失败」'
            + '跟「上传请求没发出去」是两回事 ⇒ 混起来就是骗人)',
        file: 'app.js',
        from: `                    // ⚠️ **刷新失败不许把上面那条提示改掉**(坑 33)⇒ 用安静版。
                    await refreshHistoryQuietly();`,
        to: `                    await loadHistory();`,
    },
    {
        name: 'JS: 刷新历史失败就把「已上传」那条冲掉(坑 33)',
        file: 'app.js',
        from: `                // ⚠️ 同上(坑 33)—— 刷新历史失败不许改掉「报告已上传到服务器」。
                await refreshHistoryQuietly();`,
        to: `                await loadHistory();`,
    },
    /* ── D17 / B4(2026-11-20)────────────────────────────────────── */
    {
        name: 'JS: 「未测 N」只算 skipped(漏了 not_run)⇒ 数字偏小',
        file: 'app.js',
        from: `            const notRun = Number(summary.not_run) || 0;`,
        to: `            const notRun = 0;   // 变异: 漏掉 not_run`,
    },
    {
        name: 'JS: 「未测 N」把 aborted 也加上(它是 skipped 的子集 ⇒ 同一项数两遍)',
        file: 'app.js',
        from: `            const notRun = Number(summary.not_run) || 0;
            return skipped + notRun;`,
        to: `            const notRun = Number(summary.not_run) || 0;
            const aborted = Number(summary.aborted) || 0;   // 变异: 多加一遍
            return skipped + notRun + aborted;`,
    },
    {
        name: 'CSS: 「未测」那一句改成红色(产线上红底/红字 = 设备不合格)',
        file: 'style.css',
        from: `.not-tested-note {
    margin-left: 10px; color: #455a64; font-size: 13px; white-space: nowrap;
}`,
        to: `.not-tested-note {
    margin-left: 10px; color: #c62828; font-size: 13px; white-space: nowrap;
}`,
    },
    {
        name: 'CSS: 「未测」那一格改成橙底(产线上橙底 = 有项没测成)',
        file: 'style.css',
        from: `.not-tested-cell {
    color: #455a64; font-size: 13px; white-space: nowrap;
}`,
        to: `.not-tested-cell {
    background: #fff3e0; color: #e65100; font-size: 13px; white-space: nowrap;
}`,
    },
    /* ── 2026-11-20 复查第三轮: 快照恢复 summary ────────────────── */
    {
        name: 'JS: 快照里带着 summary 也不恢复(刷新一下, 「未测 N 项」就没了)',
        file: 'app.js',
        from: `            if (msg.summary) runSummary.value = msg.summary;`,
        to: `            // 变异: 快照里的 summary 不用`,
    },
    /* ── B12(2026-11-20 复查第四轮): 「配了」≠「能用」───────────── */
    {
        name: 'HTML: 汇总页那个按钮**不看能不能用**(配错了也摆着 ⇒ 一点就撞 400)',
        file: 'index.html',
        from: `                        v-if="uploadConfigured && uploadUsable && reportPath"`,
        to: `                        v-if="uploadConfigured && reportPath"`,
    },
    {
        name: 'HTML: 历史页那个按钮**不看能不能用**(同上)',
        file: 'index.html',
        from: `                                                <button v-if="uploadConfigured && uploadUsable && historyDetail.pdf_path"`,
        to: `                                                <button v-if="uploadConfigured && historyDetail.pdf_path"`,
    },
    {
        name: 'JS: `usable` **一律当能用**(后端说用不了, 界面照样摆按钮)',
        file: 'app.js',
        from: `            uploadUsable.value = !!data.upload && data.upload.configured
                && data.upload.usable !== false;`,
        to: `            uploadUsable.value = !!data.upload && data.upload.configured;`,
    },
    {
        name: 'JS: 用不了的时候**一句话都不说**(工人只知道按钮不见了)',
        file: 'app.js',
        from: `            uploadConfigNote.value = (uploadConfigured.value && !uploadUsable.value)`,
        to: `            uploadConfigNote.value = (false && uploadConfigured.value && !uploadUsable.value)`,
    },
    {
        name: 'JS: 那句话里出现「失败」两个字(D11 —— 产线上「失败」= 不合格)',
        file: 'app.js',
        from: `                ? \`上传现在用不了 —— 上传服务器的地址还没配对: \``,
        to: `                ? \`上传失败 —— 上传服务器的地址还没配对: \``,
    },
    {
        name: 'JS: 用不了的时候**照发上传请求**(按钮收起来了, 代码还是发)',
        file: 'app.js',
        from: `            if (!uploadUsable.value) return;        // 配了但**配得不对** ⇒ 按钮不摆出来
                                                  // (B12: 免得工人一点就撞 400)`,
        to: `            // 变异: 这道口子没了`,
    },
];/* 每次跑用全新的临时目录(mkdtemp), 不删任何东西 —— 免得误删。 */
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'mut_frontend_upload_'));
for (const f of ['index.html', 'style.css', 'app.js']) {
    fs.copyFileSync(path.join(SRC, f), path.join(TMP, f));
}
console.log(`副本在 ${TMP}\n`);

let bad = 0;
for (const mut of MUTATIONS) {
    const p = path.join(TMP, mut.file);
    const orig = fs.readFileSync(p, 'utf8');
    if (!orig.includes(mut.from)) {
        console.log(`\n✗ ${mut.name}\n   → 变异点没找到(源文件变了?): ${mut.from.slice(0, 60)}...`);
        bad++;
        continue;
    }
    /* ⚠️ **锚点必须唯一** —— JS 的 replace 只换第一处, 不唯一的话这个变异
     * 只改了一处 ⇒ 证据不成立。 */
    const n = orig.split(mut.from).length - 1;
    if (n !== 1) {
        console.log(`\n✗ ${mut.name}\n   → 锚点在源文件里出现 ${n} 次, 不唯一 —— `
            + `这个变异脚本自己写错了`);
        bad++;
        continue;
    }
    fs.writeFileSync(p, orig.replace(mut.from, mut.to));
    let code = 0, out = '';
    try {
        out = execFileSync('node', [TEST], {
            env: { ...process.env, AGING_STATIC_DIR: TMP },
            encoding: 'utf8',
            stdio: ['ignore', 'pipe', 'pipe'],
        });
    } catch (e) {
        code = e.status === undefined ? -1 : e.status;
        out += (e.stdout || '') + (e.stderr || '');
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

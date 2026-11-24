/* 变异测试: 故意把「总结页的按钮排在所有测试项**上面**」这个版式改坏,
 * 看 tests/test_frontend_summary_layout.js 会不会红。
 *
 * 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
 * 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
 * 就是亲手把页面改坏, 看它是不是真的红。
 *
 * 这一份守的是 2026-11-13 用户提的版式改动:
 *   「测试结果界面, 需要把按钮都放到上面来, 所有测试项上面, sn码下面位置,
 *    不然工人可能会不知道下面有按钮。」
 *
 * 纯版式改动**最容易被人顺手改回去**(下一个人觉得「摆下面更整齐」就给
 * 挪回去了), 所以得用测试钉住。
 *
 * 做法: **每个变异单开一个全新目录**, 把 static/ 的文件复制进去, 在**副本**
 * 上做一处改动, 用 AGING_INDEX_HTML 指过去跑测试。仓库里 static/ 是产线在跑
 * 的那份 —— 只在副本上改, 副本也不删(留在 /tmp 里可查)。
 *
 * 跑法: node tests/_mutate_summary_layout.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const os = require('os');
const { execFileSync } = require('child_process');

const REPO = path.join(__dirname, '..');
const SRC = path.join(REPO, 'static');
const TEST = path.join(__dirname, 'test_frontend_summary_layout.js');

/* 把总结页里三块东西切出来: 按钮排 / 导出失败说明 / 测试项列表。
 * 用标记配对找边界, 不写死行号 —— 行号一改这个脚本就假报警。 */
function splitBlocks(html) {
    const aStart = html.indexOf('                <div class="summary-actions">');
    const rStart = html.indexOf('                <!-- 导出失败的原因紧贴在按钮排**下面**');
    const lStart = html.indexOf('                <div class="summary-list">');
    const lEnd = html.indexOf('                <!-- §8.2.3 报告存 U 盘的结果');
    if (aStart < 0 || rStart < 0 || lStart < 0 || lEnd < 0) return null;
    return {
        actions: html.slice(aStart, rStart),
        note: html.slice(rStart, lStart),
        list: html.slice(lStart, lEnd),
        head: html.slice(0, aStart),
        tail: html.slice(lEnd),
    };
}

function rebuild(b) {
    return b.head + b.actions + b.note + b.list + b.tail;
}

/* 每个变异: 在 index.html 的副本上做一处改动, 测试必须变红。 */
const MUTATIONS = [
    {
        name: 'HTML: 按钮排被搬回**测试项列表下面**(旧版式 ⇒ 工人不知道下面还有按钮)',
        mutate: (html) => {
            const b = splitBlocks(html);
            if (!b) return null;
            return b.head + b.list + b.actions + b.note + b.tail;
        },
    },
    {
        name: 'HTML: 按钮排搬到 **SN 那行上面**(摆到结论区之前 ⇒ 也不是工人要的位置)',
        mutate: (html) => {
            const b = splitBlocks(html);
            if (!b) return null;
            /* 塞到 summary-header 前面 —— 即整块总结页最开头 */
            const hIdx = b.head.indexOf('        <main v-else-if="view === \'summary\'">');
            if (hIdx < 0) return null;
            const head2 = b.head.slice(0, hIdx)
                + b.actions + b.note
                + b.head.slice(hIdx);
            return head2 + b.list + b.tail;
        },
    },
    {
        name: 'HTML: 「导出失败」的说明被留在**测试项列表下面**(跟按钮排隔开了)',
        mutate: (html) => {
            const b = splitBlocks(html);
            if (!b) return null;
            return b.head + b.actions + b.list + b.note + b.tail;
        },
    },
    {
        name: 'HTML: 「📋 历史记录」按钮被删了(搬位置 ≠ 删东西)',
        mutate: (html) => html.replace(
            '                    <button class="btn-secondary" @click="goHistory">📋 历史记录</button>\n',
            ''),
    },
    {
        name: 'HTML: 「重测失败/跳过/没跑到」的绑定被摘了(有未测项时唯一的补救入口)',
        mutate: (html) => html.replace('@click="retestNotPassed"', '@click="noopRemoved"'),
    },
];

function copyStatic(dst) {
    fs.mkdirSync(dst, { recursive: true });
    for (const fn of fs.readdirSync(SRC)) {
        const from = path.join(SRC, fn);
        if (fs.statSync(from).isFile()) {
            fs.copyFileSync(from, path.join(dst, fn));
        }
    }
}

let bad = 0;
const root = fs.mkdtempSync(path.join(os.tmpdir(), 'mut_summary_layout_'));
console.log(`副本都在 ${root} 下面\n`);

MUTATIONS.forEach((m, i) => {
    const dir = path.join(root, `m${String(i).padStart(2, '0')}`);
    copyStatic(dir);
    const idxPath = path.join(dir, 'index.html');
    const orig = fs.readFileSync(idxPath, 'utf8');
    const changed = m.mutate(orig);
    if (changed === null || changed === orig) {
        console.log(`\n✗ ${m.name}\n   → 变异点没找到(页面变了?): 脚本没改到东西`);
        bad += 1;
        return;
    }
    fs.writeFileSync(idxPath, changed, 'utf8');

    let code = 0;
    let out = '';
    try {
        out = execFileSync(process.execPath, [TEST], {
            env: { ...process.env, AGING_INDEX_HTML: idxPath },
            encoding: 'utf8',
            stdio: ['ignore', 'pipe', 'pipe'],
        });
    } catch (e) {
        code = e.status === undefined ? 1 : e.status;
        out = (e.stdout || '') + (e.stderr || '');
    }
    const fails = (out.match(/✗/g) || []).length;
    if (code !== 0 && fails === 0) {
        console.log(`\n✗ ${m.name}\n   → 红了, 但一个 ✗ 都没有 (exit=${code}) —— 这是**崩了**, `
            + `不是被断言咬住的, 不算数:\n${out.slice(-600)}`);
        bad += 1;
    } else if (code !== 0) {
        console.log(`\n✓ ${m.name}\n   → 测试变红 (exit=${code}, ${fails} 项失败) —— 咬得动`);
    } else {
        console.log(`\n✗ ${m.name}\n   → 测试还是绿的! 这个变异没被守住`);
        bad += 1;
    }
});

console.log('\n' + (bad === 0 ? '全部变异都被抓住了 ✓' : `有 ${bad} 个变异没被抓住 ✗`));
process.exit(bad === 0 ? 0 : 1);

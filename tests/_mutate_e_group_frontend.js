/* 变异测试: 故意把 static/ 改坏, 看 tests/test_frontend_action_errors.js
 * 会不会红。
 *
 * 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
 * 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
 * 就是亲手把代码改坏, 看它是不是真的红。
 *
 * 这一份守的是 2026-11-16 全项目复查的 **E 组(界面那几条)**:
 *   E1 「这一项没测成」/「已合并」那两条横幅不许用红底(那是「设备不合格」
 *      的颜色 ⇒ 工人扫一眼红色 ⇒ 白送一台好板子去返修)
 *   E3 「开始测试」/「停止」/「下一项」的请求在**网络层**失败时, 界面上
 *      必须有一句话(原来 fetch 一 reject, 整个 async 函数 reject ⇒
 *      界面上一个字都没有 ⇒ 工人以为按钮坏了)
 *   E4 历史列表里的「总耗时」必须跟报告里那个数一个写法(原来一个写
 *      "1h5m3s"、一个写 "1m05s" ⇒ 工人对一眼以为其中一个是错的)
 *
 * 做法: 把 static/ 复制一份到临时目录, 在副本上做一处改动, 用
 * AGING_STATIC_DIR (和 AGING_APP_JS) 指过去跑测试。
 *
 * ⚠️ 只在**副本**上改 —— 仓库里 static/ 是产线在跑的那份, 改坏了没人知道。
 *
 * 跑法: node tests/_mutate_e_group_frontend.js
 */
'use strict';

const fs = require('fs');
const path = require('path');
const os = require('os');
const { execFileSync } = require('child_process');

const REPO = path.join(__dirname, '..');
const SRC = path.join(REPO, 'static');
const TEST = path.join(__dirname, 'test_frontend_action_errors.js');

/* 每个变异: 把某个文件里的 from 换成 to, 测试必须变红。
 * `steps` 是**多步**的(每步一个 from/to, 按顺序做)。 */
const MUTATIONS = [
    /* ── E3: 「开始测试」的网络层失败没人接 ──────────────────── */
    {
        name: 'JS: 「开始测试」的 fetch 不接 reject(界面上一个字都没有)',
        file: 'app.js',
        from: `            }).catch((e) => {
                // ⚠️ 2026-11-16 (E3): 网络层就失败(服务没起来 / 连接被断)
                //   时 fetch **reject** ⇒ 原来这里整个 async 函数 reject
                //   ⇒ 界面上**一个字都没有** ⇒ 工人以为按钮坏了。
                //   ⇒ 接住, 写一行字。
                startError.value = '连不上后台服务 —— ' + (e && e.message ? e.message : '网络错误')
                    + '(服务是不是正在重启? 改完再点一次「开始测试」就行)';
                return null;
            });`,
        to: `            });`,
    },
    {
        name: 'JS: 「开始测试」接住了 reject 但不写提示(界面上还是空白的)',
        file: 'app.js',
        from: `                startError.value = '连不上后台服务 —— ' + (e && e.message ? e.message : '网络错误')
                    + '(服务是不是正在重启? 改完再点一次「开始测试」就行)';`,
        to: `                /* 什么都不写 */`,
    },
    /* ── E3: 「停止」/「下一项」的请求失败没人接 ───────────────── */
    {
        name: 'JS: 「停止」不接 reject(工人以为停掉了, 其实还在跑)',
        file: 'app.js',
        from: `            const r = await fetch('/api/test/stop', { method: 'POST' }).catch((e) => {
                actionError.value = '停止请求没送到 —— ' + (e && e.message ? e.message : '网络错误')
                    + '(这一轮还在跑; 服务恢复了再点一次「停止」)';
                return null;
            });`,
        to: `            const r = await fetch('/api/test/stop', { method: 'POST' });`,
    },
    {
        name: 'JS: 「下一项」不接 reject(工人以为跳过了, 其实还在跑)',
        file: 'app.js',
        from: `            const r = await fetch('/api/test/next', { method: 'POST' }).catch((e) => {
                actionError.value = '「下一项」请求没送到 —— ' + (e && e.message ? e.message : '网络错误')
                    + '(当前这一项还在跑; 服务恢复了再点一次)';
                return null;
            });`,
        to: `            const r = await fetch('/api/test/next', { method: 'POST' });`,
    },
    /* ── E4: 历史列表的耗时又跟报告对不上 ────────────────────── */
    {
        name: 'JS: 历史列表的「总耗时」退回 "1h5m3s" 那种写法(跟报告不一样)',
        file: 'app.js',
        from: `        const formatDuration = (start, end) => {
            if (!start || !end) return '—';
            return fmtDur(end - start);
        };`,
        to: `        const formatDuration = (start, end) => {
            if (!start || !end) return '—';
            const s = Math.max(0, Math.floor((end - start) / 1000));
            return \`\${Math.floor(s / 3600)}h\${String(Math.floor((s % 3600) / 60)).padStart(2, '0')}m\${String(s % 60).padStart(2, '0')}s\`;
        };`,
    },
    /* ── E1: 中性说明又挂上红底 ───────────────────────────────── */
    {
        name: 'HTML: 「已合并到记录」那条横幅退回红底(工人读成设备不合格)',
        file: 'index.html',
        from: `<div v-if="mergedParent" class="env-banner warn">`,
        to: `<div v-if="mergedParent" class="env-banner">`,
    },
    {
        name: 'CSS: 删掉 .env-banner.warn(橙底没了 ⇒ 中性说明没自己的样式)',
        file: 'style.css',
        from: `.env-banner.warn {
    border-left-color: #f9a825;
    background: #fff8e1;
    color: #7a5800;
}`,
        to: `/* .env-banner.warn 被删掉了 */`,
    },
];

/* 每次跑用全新的临时目录(mkdtemp), 不删任何东西 —— 免得误删。 */
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'mut_egroup_'));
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

/* 回归测试: 2026-11-17 的前端优化 (五件事, 挨个钉住)。
 *
 * 这个测试守的是「界面别打断人 / 别让工人干等 / 别让人找不着」这几条:
 *
 *   ① **不许再有原生 `alert()`** —— 2026-11-16 已经把「开始测试」失败从
 *      原生框改成了界面上的一行字, 理由是**原生框会打断人**(连点两次叠
 *      两个框 ⇒ 工人不知道自己那下点没点着)。但关服务失败 / 重测失败 /
 *      操作员的答复没送到这几处**还在弹原生框** ⇒ 同一个口径问题只修了一半。
 *      ⇒ 现在全部收进页面顶部那一条**全局提示条**(`globalError`)。
 *      ⚠️ 提示条是**橙底**不是红底 —— 红底在这个项目里是「设备不合格」的
 *      颜色, 而这些全是**工具自己**的问题 ⇒ 挂红色会被工人读成板子坏了。
 *
 *   ② **操作员的答复没送到 ⇒ 弹窗要留着** —— 原来是把弹窗收掉再弹原生框
 *      ⇒ 工人既看不到「刚才那下没生效」, 也**没法再点一次**(而后端还在
 *      等他, 最多 300s)⇒ 整轮就这么挂着。
 *
 *   ③ **Esc 键不许等同于「跳过」** —— TF 卡 / 网口那两个弹窗里唯一能点的
 *      是「跳过此项」(会**丢一项结论**)⇒ Esc 什么都不做(连弹窗都不关:
 *      关了工人就不知道后端还在等他)。「删除应用」那个弹窗 Esc = 取消。
 *
 *   ④ **向导页要看得见整轮哪些项过了** —— 原来只有「当前项」+「上一项」,
 *      哪几项已经测完全要等跑完看总结页 ⇒ 加一条「项状态带」。
 *
 *   ⑤ **历史页要能按 记录号 / 状态 / 测试人员 筛** + **日志别逐行重排**。
 *      ⚠️ **原来还能按 SN 筛, 2026-11-17 撤了** —— SN 是那台板子的编号,
 *      而历史库在数据根(U 盘版 = 那根盘), 部署「U 盘 → 板子 一对一」⇒
 *      这张表里每行的 SN 都一样 ⇒ 筛它等于「全中」或「全不中」。
 *
 * 这个测试**一条真命令都不跑** —— fetch / confirm / alert 全是假的,
 * 只读仓库里的 static/ 三个文件 + 跑一遍 app.js 的 setup()。
 * 跑法: node tests/test_frontend_polish.js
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

/* 一个「什么都失败」的 fetch 桩 —— 网络层就断(服务在重启 / 网线松了)。 */
const rejectFetch = () => Promise.reject(new Error('连接被拒绝(测试里模拟服务重启)'));

/* 一个「后端答得上来」的 fetch 桩: 按 url 决定回什么。 */
function makeFetch(routes) {
    const calls = [];
    const f = (url, opts) => {
        calls.push({ url, opts, body: opts && opts.body });
        const key = Object.keys(routes).find(k => url === k || url.startsWith(k));
        if (!key) return Promise.reject(new Error('不该请求 ' + url));
        const r = routes[key];
        return typeof r === 'function' ? r(url, opts) : Promise.resolve({
            ok: r.ok !== false,
            status: r.status || 200,
            json: () => Promise.resolve(r.json || {}),
        });
    };
    f.calls = calls;
    return f;
}

async function main() {
    /* ══════════════════════════════════════════════════════════
     * ① 原生 alert 一个都不许剩 —— 全走全局提示条
     * ══════════════════════════════════════════════════════════ */
    section('【1】① 错误提示走「界面里的一行字」, 不弹原生框');
    {
        /* 1a: 关闭服务时测试正在跑 */
        const a = loadApp({ fetch: rejectFetch });
        a.isRunning.value = true;
        await a.shutdownService();
        check(a.globalError.value.includes('测试正在运行'),
              '1a 关服务(正在跑) ⇒ 界面上写明了为什么', a.globalError.value);
        check(a.__alerts.length === 0, '1a 没有弹原生框', a.__alerts);

        /* 1b: 关闭服务失败(HTTP 500) */
        const f1b = makeFetch({
            '/api/shutdown': { ok: false, status: 500, json: { detail: '端口被占' } },
        });
        const b = loadApp({ fetch: f1b });
        await b.shutdownService();
        check(b.globalError.value.includes('端口被占'),
              '1b 关服务失败 ⇒ 原因透出来了', b.globalError.value);
        check(b.__alerts.length === 0, '1b 没有弹原生框', b.__alerts);

        /* 1c: 重测时已有测试在跑
         * ⚠️ 2026-11-23: 重测只从**总结页**发起(历史记录里那个入口撤了)
         *   ⇒ 这里改成调 `retestNotPassed()`(目标 = 当前这一轮)。 */
        const c = loadApp({ fetch: rejectFetch });
        c.runId.value = 7;
        c.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        c.isRunning.value = true;
        await c.retestNotPassed();
        check(c.globalError.value.includes('有测试在运行'),
              '1c 重测插队 ⇒ 界面上写明了为什么', c.globalError.value);
        check(c.__alerts.length === 0, '1c 没有弹原生框', c.__alerts);

        /* 1d: 重测启动失败 */
        const f1d = makeFetch({
            '/api/test/retest': { ok: true, json: { ok: false, error: '这一轮还没结束' } },
        });
        const d = loadApp({ fetch: f1d });
        d.runId.value = 7;
        d.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        await d.retestNotPassed();
        check(d.globalError.value.includes('重测启动失败'),
              '1d 重测启动失败 ⇒ 界面上有话', d.globalError.value);
        check(d.globalError.value.includes('这一轮还没结束'),
              '1d 后端给的原因透出来了', d.globalError.value);
        check(d.__alerts.length === 0, '1d 没有弹原生框', d.__alerts);

        /* 1e: 重测请求根本没发出去(网络层失败) */
        const e = loadApp({ fetch: rejectFetch });
        e.runId.value = 7;
        e.resultList.value = [{ name: 'ethernet', status: 'failed' }];
        await e.retestNotPassed();
        check(e.globalError.value.includes('重测请求没发出去'),
              '1e 重测请求没发出去 ⇒ 界面上有话', e.globalError.value);
        check(e.__alerts.length === 0, '1e 没有弹原生框', e.__alerts);

        /* 1f: 全文件里一个 alert( 都别剩 —— 静态扫一遍(注释里的不算) */
        const appSrc = fs.readFileSync(APP_JS, 'utf8')
            .replace(/\/\*[\s\S]*?\*\//g, '')      // 注释
            .replace(/^\s*\/\/.*$/gm, '');          // 行注释
        const alerts = (appSrc.match(/\balert\s*\(/g) || []);
        check(alerts.length === 0,
              '1f app.js 里已经没有原生 alert( 了', alerts.join(','));
    }

    /* ══════════════════════════════════════════════════════════
     * ② 操作员的答复没送到 ⇒ 弹窗留着, 原因写在弹窗里
     * ══════════════════════════════════════════════════════════ */
    section('【2】② 答复没送到 ⇒ 弹窗留着 + 弹窗里写明原因(工人能再点一次)');
    {
        const a = loadApp({ fetch: rejectFetch });
        a.tfPrompt.value = { visible: true, testName: 'tfcard', reason: '卡槽是空的', error: '' };
        await a.tfSkip();
        check(a.tfPrompt.value.visible === true,
              '2a 没送到 ⇒ 弹窗还开着(工人能再点一次)', a.tfPrompt.value.visible);
        check(String(a.tfPrompt.value.error || '').length > 0,
              '2b 弹窗里写明了为什么', a.tfPrompt.value.error);
        check(a.__alerts.length === 0, '2c 没有弹原生框', a.__alerts);

        /* 后端说「不在等」(超时自动往下走了) ⇒ 弹窗收掉, 改用全局提示条 */
        const f = makeFetch({
            '/api/test/operator': { ok: true, json: { ok: false, error: '后端不在等' } },
        });
        const b = loadApp({ fetch: f });
        b.tfPrompt.value = { visible: true, testName: 'tfcard', reason: '卡槽是空的', error: '' };
        await b.tfSkip();
        check(b.tfPrompt.value.visible === false,
              '2d 后端不在等 ⇒ 弹窗收掉(留着会挡住画面)', b.tfPrompt.value.visible);
        check(b.globalError.value.includes('后端已经不在等'),
              '2e 改用全局提示条说一句', b.globalError.value);
    }

    /* ══════════════════════════════════════════════════════════
     * ③ Esc 键
     * ══════════════════════════════════════════════════════════ */
    section('【3】③ Esc 不许等同于「跳过」(TF 卡/网口弹窗里什么都不做)');
    {
        const a = loadApp({ fetch: rejectFetch });
        a.tfPrompt.value = { visible: true, testName: 'tfcard', reason: '', error: '' };
        a.ethPrompt.value = { visible: false, testName: '', reason: '', error: '' };
        a.onKeydown({ key: 'Escape' });
        check(a.tfPrompt.value.visible === true,
              '3a TF 卡弹窗开着 ⇒ Esc 之后还开着(不许悄悄跳过这一项)');
        check(a.ethPrompt.value.visible === false,
              '3b 另一个弹窗不受影响');

        const b = loadApp({ fetch: rejectFetch });
        b.ethPrompt.value = { visible: true, testName: 'ethernet', reason: '', error: '' };
        b.onKeydown({ key: 'Escape' });
        check(b.ethPrompt.value.visible === true,
              '3c 网口弹窗开着 ⇒ Esc 之后还开着');

        /* 「删除应用」那个弹窗: Esc = 取消(取消不丢任何结论) */
        const c = loadApp({ fetch: rejectFetch });
        c.cleanupPrompt.value = {
            visible: true, error: '', busy: false, ready: true, reports_dir: '/x',
        };
        c.onKeydown({ key: 'Escape' });
        check(c.cleanupPrompt.value.visible === false,
              '3d 删除弹窗 ⇒ Esc = 取消');

        /* 别的键不许有反应 */
        const d = loadApp({ fetch: rejectFetch });
        d.cleanupPrompt.value = {
            visible: true, error: '', busy: false, ready: true, reports_dir: '/x',
        };
        d.onKeydown({ key: 'Enter' });
        check(d.cleanupPrompt.value.visible === true,
              '3e 别的键不碰弹窗');
    }

    /* ══════════════════════════════════════════════════════════
     * ④ 向导页的「整轮项状态带」
     * ══════════════════════════════════════════════════════════ */
    section('【4】④ 向导页要看得见整轮哪些项已经过了');
    {
        const a = loadApp({ fetch: rejectFetch });
        a.resultList.value = [
            { name: 'cpu', display_name: 'CPU 压力', status: 'passed' },
            { name: 'gpu', display_name: 'GPU 渲染', status: 'running' },
            { name: 'usb', display_name: 'USB 读写', status: 'pending' },
        ];
        a.currentTestIndex.value = 1;
        const strip = a.wizardStrip.value;
        check(strip.length === 3, '4a 状态带跟了这一轮的三项', strip.length);
        check(strip[0].status === 'passed' && strip[2].status === 'pending',
              '4b 每项都带着自己的状态', JSON.stringify(strip));
        check(strip[1].is_current === true && strip[0].is_current === false,
              '4c 当前项标出来了(只标一个)', JSON.stringify(strip.map(s => s.is_current)));

        /* 版面上真有这条带子 */
        check(html.includes('wizard-strip'), '4d 模板里有状态带');
        check(html.includes('w in wizardStrip'), '4e 模板遍历的是 wizardStrip');
        check(html.includes('is-current'), '4f 当前项有高亮类名');
        check(css.includes('.wizard-strip'), '4g 样式里有状态带');
        check(css.includes('.wizard-strip-item.passed'),
              '4h 状态色区分开了(过 / 没过 / 没测成不是同一个色)');
    }

    /* ══════════════════════════════════════════════════════════
     * ⑤ 历史页筛选 + 日志别逐行重排
     * ══════════════════════════════════════════════════════════ */
    section('【5】⑤ 历史页**没有搜索框**(一台设备不会测很多次 ⇒ 表本来就不长)');
    {
        /* ⚠️ 2026-11-17: 原来这里有一个「按 SN / 记录号 / 状态 / 测试人员筛」
           的输入框 + 一段 `filteredHistory` 过滤逻辑, **现在撤了**。
           病根: **一台设备不会测很多次**(一轮十几分钟, 一天也就那么几轮)
           ⇒ 历史表本来就不长, 找一条记录**扫一眼**就行 ⇒ 输入框是白占一行
           屏幕; 就算要筛, **SN 也没得筛**(一根盘配一块板 ⇒ 每行 SN 一样)。
           ⇒ 历史页现在就是**一张表**: 最近的在最上面, 记录多就往下滚。 */
        const a = loadApp({ fetch: rejectFetch });
        a.history.value = [
            { id: 1, sn: 'A10000000000010', status: 'passed' },
            { id: 2, sn: 'B20000000000020', status: 'failed' },
            { id: 3, sn: 'A10000000000030', status: 'partial' },
        ];
        check(a.history.value.length === 3, '5a 历史都在');

        check(!html.includes('history-filter'), '5b 模板里没有那个搜索框了');
        check(!html.includes('v-model="historyFilter"'), '5c 也没有绑它的输入框');
        check(!html.includes('filteredHistory'),
              '5d 表格遍历的是全部历史, 不是「筛过的那份」');
        check(html.includes('h in history'), '5e v-for 走的是 history');
        /* 筛选逻辑也一起撤干净 —— 留着就是一段没人用的死代码
           (而且它会让人以为界面还能筛)。
           ⚠️ **只看代码行, 不看注释** —— 注释里要讲「原来有过这么一段」,
           免得后人以为筛选功能从没存在过。 */
        const appCode = fs.readFileSync(APP_JS, 'utf8')
            .split('\n')
            .filter(l => !/^\s*(\/\/|\*|\/\*)/.test(l))
            .join('\n');
        check(!appCode.includes('historyFilter'),
              '5f app.js 的**代码**里没有 historyFilter 了(筛选框撤了, 逻辑也撤干净)');
        check(!appCode.includes('filteredHistory'),
              '5g app.js 的**代码**里没有 filteredHistory 了');
        check(!html.includes('筛出 {{'), '5h 那个「筛出 N / M 条」的提示也没了');
        check(!html.includes('没有匹配'), '5i 「没有匹配…」那句空结果文案也没了');

        /* 空表还是要有话说(不是一片空白) */
        check(html.includes('暂无历史记录'), '5j 还没有记录时给一句话');

        /* ⚠️ 2026-11-17: **「SN」这一列又加回来了** —— 撤过一次(理由是
           「一根盘配一块板 ⇒ 每行的 SN 都一样」), 但用户说「列表还是留着 SN
           好看一点」⇒ **列留着, 撤的只是「按 SN 搜」**。而且这一列是这一轮的
           追溯锚点(返修换过主板时, 这一行的**旧** SN 与顶部的当前 SN 对不上
           ⇒ 一眼就看出来)。 */
        check(html.includes('<th>SN</th>'),
              '5k 历史表里「SN」这一列在(好看 + 追溯锚点)');
        check(html.includes('sn-cell'),
              '5l 那一格用的是 sn-cell(等宽字体, 序列号里的 0/O 要分得清)');
        check(html.includes('h.sn'),
              '5m 那一格取的就是这一轮的 SN');
        check(html.includes('historyDetail.sn'),
              '5n 展开的详情里也有那一轮的 SN');
        check(html.includes('SN: {{ snDisplay }}'),
              '5o 顶部的当前板 SN 照旧常驻');
    }

    section('【6】⑥ 日志别逐行重排(一批日志行只排一次滚动)');
    {
        const a = loadApp({ fetch: rejectFetch });
        const before = a.__nextTickCount();
        for (let i = 0; i < 20; i++) {
            await a.handleEvent({ type: 'log', name: 'cpu', line: '第 ' + i + ' 行' });
        }
        const after = a.__nextTickCount();
        check(after - before <= 1,
              '6a 20 行日志只排了 ≤1 次重排(原来是 20 次)',
              (after - before) + ' 次');
        check(a.logs.value.length === 20, '6b 日志一条没丢', a.logs.value.length);
    }

    /* ══════════════════════════════════════════════════════════
     * ⑦ 模板与样式的基本约定
     * ══════════════════════════════════════════════════════════ */
    section('【7】⑦ 全局提示条 / 弹窗无障碍');
    {
        check(html.includes('globalError'), '7a 模板里有全局提示条');
        check(html.includes('class="global-error"'), '7b 提示条有自己的类名');
        check(css.includes('.global-error'), '7c 样式里有全局提示条');
        /* ⚠️ **橙底, 不是红底** —— 红底是「设备不合格」的颜色 */
        const ge = css.slice(css.indexOf('.global-error {'));
        const geBlock = ge.slice(0, ge.indexOf('}'));
        check(!geBlock.includes('#ffebee') && !geBlock.includes('c62828')
              && !geBlock.includes('#f44336'),
              '7d 提示条**不是红底**(工具自己的问题 ≠ 板子不合格)', geBlock);
        check(geBlock.includes('fff8e1') || geBlock.includes('f9a825'),
              '7e 提示条是橙底', geBlock);

        /* 三个弹窗都要有 role="dialog" + aria-modal */
        const dialogs = (html.match(/role="dialog"/g) || []).length;
        check(dialogs >= 3, '7f 三个弹窗都标了 role="dialog"', dialogs);
        const ariaModal = (html.match(/aria-modal="true"/g) || []).length;
        check(ariaModal >= 3, '7g 三个弹窗都标了 aria-modal', ariaModal);

        /* 键盘焦点看得见 */
        /* ⚠️ 查的是**规则本身**, 不是「文件里出现过这个词」——
         *   注释里写着「:focus-visible 被删掉了」也算命中 ⇒ 那样这条断言
         *   就是个摆设(项目里踩过好几次这种「grep 到注释里」的坑)。 */
        check(/:focus-visible\s*\{/.test(css), '7h 有 :focus-visible 焦点圈');
    }

    /* ══════════════════════════════════════════════════════════
     * ⑧ 焦点陷阱: 弹窗开着的时候, 键盘焦点不许跑到弹窗外面去
     * ══════════════════════════════════════════════════════════ */
    section('【8】⑧ 焦点陷阱(弹窗里 Tab 绕圈, 不许跑到外面去)');
    {
        const a = loadApp({ fetch: rejectFetch });

        const mkEl = () => ({ focused: false, focus() { this.focused = true; } });
        const items = [mkEl(), mkEl(), mkEl()];
        const container = { querySelectorAll: () => items };

        /* 正向 Tab: 在最后一个键上 ⇒ 回到第一个(不然焦点就跑到弹窗外面了) */
        let pd = false;
        const e = {
            key: 'Tab', target: items[2],
            preventDefault() { pd = true; },
        };
        const handled = a.wrapModalTab(container, e);
        check(handled === true, '8a Tab 到底了 ⇒ 绕回第一个键', handled);
        check(items[0].focused === true, '8b 焦点真的落在第一个键上',
              items.map(i => i.focused));
        check(pd === true, '8c 默认行为被拦住(不然浏览器把焦点带出弹窗)', pd);

        /* 反向 Shift+Tab: 在第一个键上 ⇒ 回到底 */
        const items2 = [mkEl(), mkEl(), mkEl()];
        const c2 = { querySelectorAll: () => items2 };
        a.wrapModalTab(c2, {
            key: 'Tab', shiftKey: true, target: items2[0],
            preventDefault() {},
        });
        check(items2[2].focused === true, '8d Shift+Tab 到头了 ⇒ 绕回最后一个键',
              items2.map(i => i.focused));

        /* 中间那个键不用管(浏览器自己会按顺序走) */
        const items3 = [mkEl(), mkEl(), mkEl()];
        const c3 = { querySelectorAll: () => items3 };
        const h3 = a.wrapModalTab(c3, {
            key: 'Tab', target: items3[1], preventDefault() {},
        });
        check(h3 === false && items3.every(i => !i.focused),
              '8e 中间的键不插手(不抢浏览器的自然顺序)');

        /* 弹窗一打开, 焦点要进去 */
        const items4 = [mkEl(), mkEl()];
        const c4 = { querySelectorAll: () => items4 };
        check(a.focusModalFirst(c4) === true && items4[0].focused === true,
              '8f 弹窗打开 ⇒ 焦点落在它里面(不是还停在外面)', items4.map(i => i.focused));

        /* 一个能点的键都没有 ⇒ 别让焦点跑出去 */
        let pd2 = false;
        const empty = { querySelectorAll: () => [] };
        a.wrapModalTab(empty, { key: 'Tab', preventDefault() { pd2 = true; } });
        check(pd2 === true, '8g 弹窗里一个键都没有 ⇒ 焦点不许跑出去', pd2);

        /* 哪个弹窗开着? */
        a.tfPrompt.value = { visible: true, testName: 'tfcard', reason: '', error: '' };
        check(a.visibleModalId() === 'tf-modal', '8h TF 卡弹窗开着 ⇒ 认得出来',
              a.visibleModalId());
        a.tfPrompt.value = { visible: false, testName: '', reason: '', error: '' };
        a.cleanupPrompt.value = {
            visible: true, error: '', busy: false, ready: true, reports_dir: '/x',
        };
        check(a.visibleModalId() === 'cleanup-modal', '8i 删除弹窗开着 ⇒ 认得出来',
              a.visibleModalId());
        a.cleanupPrompt.value = {
            visible: false, error: '', busy: false, ready: true, reports_dir: '/x',
        };
        check(a.visibleModalId() === '', '8j 都没开 ⇒ 没有弹窗', a.visibleModalId());

        /* 模板里三个弹窗都得有 id(焦点陷阱要靠它找元素) */
        check(html.includes('id="tf-modal"'), '8k TF 卡弹窗有 id');
        check(html.includes('id="eth-modal"'), '8l 网口弹窗有 id');
        check(html.includes('id="cleanup-modal"'), '8m 删除弹窗有 id');
    }

    /* ══════════════════════════════════════════════════════════
     * ⑨ 这一轮大概要跑多久
     * ══════════════════════════════════════════════════════════ */
    section('【9】⑨ 「这一轮大概要跑多久」(数字由后端算, 前端不自己编)');
    {
        const f = makeFetch({
            '/api/tests/eta': {
                ok: true,
                json: {
                    total_sec: 120, count: 2, known_count: 1,
                    unknown: ['wifi'],
                    items: [{ name: 'cpu', sec: 120 }, { name: 'wifi', sec: null }],
                },
            },
        });
        const a = loadApp({ fetch: f });
        a.tests.cpu = { enabled: true, times: 2, duration_sec: 60 };
        a.tests.wifi = { enabled: false };
        await a.loadEta();
        check(a.eta.value && a.eta.value.total_sec === 120,
              '9a 估出来了(后端给 120s)', a.eta.value);
        check(a.etaLabel.value.includes('2 分钟'),
              '9b 界面上是人话(「2 分钟」, 不是「120.0」)', a.etaLabel.value);
        check(a.etaLabel.value.includes('看设备'),
              '9c 算不出来的那几项**照实说**(不编一个数字糊上去)', a.etaLabel.value);

        /* 一项都没选 ⇒ 没有「这一轮」可言 */
        const b = loadApp({ fetch: f });
        await b.loadEta();
        check(b.eta.value === null, '9d 一项都没选 ⇒ 不显示', b.eta.value);
        check(b.etaLabel.value === '', '9e 没数字就没有那句话', b.etaLabel.value);

        /* 估不出来 ⇒ 宁可没有, 也不显示一个编的 */
        const c = loadApp({ fetch: rejectFetch });
        c.tests.cpu = { enabled: true, duration_sec: 60 };
        await c.loadEta();
        check(c.eta.value === null, '9f 问不到后端 ⇒ 不显示(不是显示 0)', c.eta.value);

        /* 模板 */
        check(html.includes('eta-line'), '9g 模板里有那一句');
        check(html.includes('etaLabel'), '9h 模板用的是 etaLabel');
        check(html.includes('@change="loadEta"'), '9i 勾选变了 ⇒ 重算');
    }

    /* ══════════════════════════════════════════════════════════
     * ⑩ 历史表: 「测试人员」这一列
     * ══════════════════════════════════════════════════════════ */
    section('【10】⑩ 历史表有「人员」这一列');
    {
        /* ⚠️ 2026-11-17: **「能按人筛」这条撤了** —— 筛选框整个撤了
           (一台设备不会测很多次 ⇒ 表本来就不长, 扫一眼就行)⇒ 现在验的是
           **那一列还在** —— 「谁测的」一眼能看见, 这才是归档要的东西。 */
        check(html.includes('<th>人员</th>'), '10a 表头有「人员」');
        check(html.includes('operator-cell'), '10b 单元格有自己的类名');
        check(html.includes('h.operator'), '10c 那一格取的就是 operator');
        check(html.includes("h.operator || '—'"),
              '10d 没记人员的那一轮显示一个占位符(不是空白格)');
        /* ⚠️ 展开行的 colspan = **9**(# / SN / 人员 / 开始时间 / 耗时 / 状态 /
           通过·已测 / 未测 / PDF)—— 2026-11-17 加「人员」列(+1)、「SN」列撤了
           又加回来 ⇒ 8; 2026-11-20 又加「未测」列(§8.2.6 / D17)⇒ 9。 */
        check(html.includes('colspan="9"'), '10e 展开行的 colspan 跟着列数(别错位)');
    }

    process.exit(finish());
}

main().catch((e) => {
    console.error('测试自己崩了:', e);
    process.exit(1);
});

/* 回归测试: §8.2.6「报告上传到厂里的服务器」的前端那一半。
 *
 * 守的是四件事:
 *   ① **没配上传地址 ⇒ 一个字都不显示** —— 按钮、提示、历史页那一块
 *      全部不渲染(不是「点了报错」, 是根本不出现)。这是 §8.2.6 的红线,
 *      也是「磁盘空间提醒」那条老规矩。
 *   ② **上传是工人手动触发的** —— 点一下才发请求; 没点就**一个请求都不发**。
 *   ③ **传失败不许吓人** —— 提示一律**中性色**(灰蓝), 绝不用橙底/红底
 *      (产线上那两种 = 「有项没测成」/「设备不合格」); 而且**绝不改写
 *      本轮判定**、不弹框。
 *   ④ **没配的时候不许悄悄发请求** —— 那个按钮压根不存在。
 *
 * 跑法: node tests/test_frontend_upload.js
 */
'use strict';

const fs = require('fs');
const path = require('path');

const STATIC_DIR = process.env.AGING_STATIC_DIR
    || path.join(__dirname, '..', 'static');
process.env.AGING_APP_JS = process.env.AGING_APP_JS
    || path.join(STATIC_DIR, 'app.js');

const { loadApp, makeChecker } = require('./_vue_harness');

const { check, section, finish } = makeChecker();

const INDEX_HTML = path.join(STATIC_DIR, 'index.html');
const STYLE_CSS = path.join(STATIC_DIR, 'style.css');

const tick = (ms) => new Promise(r => setTimeout(r, ms || 5));

const TEST_LIST = [
    { name: 'cpu', display_name: 'CPU 压力' },
    { name: 'usb', display_name: 'USB 接口' },
];

/* 记录**发出去的请求** —— 「没点就不许发」这条只能这么验。 */
let requests = [];
/* 上传接口回什么(测试里切换)。 */
let uploadReply = { ok: true, message: '已上传到服务器' };
/* ⚠️ **上传接口回错误**(测试里切换)—— 坑 27: 以前这个 fetchStub 对
 *   `/api/upload/run/` **一律回 ok:true** ⇒ 前端 `!r.ok` 那条分支
 *   **从来没被测过** ⇒ 这里要能造三种:
 *     null      ⇒ 正常回 uploadReply(200)
 *     {status}  ⇒ 回一个 HTTP 错误(400/403/500)
 *     'reject'  ⇒ fetch 自己抛(网络层压根没发出去) */
let uploadHttp = null;
/* ⚠️ **刷新历史失败**(测试里切换)—— 坑 33: 上传完之后前端要去刷新历史,
 *   那一步失败**不许把刚才那条上传提示改掉**(「刷新失败」跟「上传请求
 *   没发出去」是两回事)。 */
let historyFails = false;

function fetchStub(url, opts) {
    requests.push({ url: url, method: (opts && opts.method) || 'GET' });
    if (url === '/api/config') {
        return Promise.resolve({
            ok: true,
            json: () => Promise.resolve({
                sn: 'SN-TEST-0001',
                tests: TEST_LIST,
                defaults: {},
                recommended_order: TEST_LIST.map(t => t.name),
                report: {},
                upload: { configured: true },
            }),
        });
    }
    if (url.indexOf('/api/upload/run/') >= 0) {
        if (uploadHttp === 'reject') {
            return Promise.reject(new Error('network down'));
        }
        if (uploadHttp) {
            return Promise.resolve({
                ok: false,
                status: uploadHttp.status,
                /* ⚠️ 500 的正文是**纯文本**(不是 JSON)⇒ 这里要如实造出
                 *   「json() 解析不了」的样子 ⇒ 前端拿到的是空 detail。 */
                json: () => (uploadHttp.body
                    ? Promise.resolve(uploadHttp.body)
                    : Promise.reject(new Error('not json'))),
            });
        }
        return Promise.resolve({
            ok: true,
            status: 200,
            json: () => Promise.resolve(uploadReply),
        });
    }
    if (url.indexOf('/api/history') >= 0) {
        if (historyFails) {
            return Promise.reject(new Error('history down'));
        }
        return Promise.resolve({
            ok: true,
            json: () => Promise.resolve([
                { id: 7, sn: 'SN-TEST-0001', status: 'passed', summary: { passed: 2, total: 2 },
                  pdf_path: 'reports/pdf/a.pdf', upload: { status: 'uploaded', message: '' } },
            ]),
        });
    }
    return Promise.resolve({ ok: true, json: () => Promise.resolve({}) });
}

async function makeApp() {
    requests = [];
    uploadHttp = null;
    historyFails = false;
    const a = loadApp({ mount: true, fetch: fetchStub });
    await tick(20);
    return a;
}

async function main() {
    section('【1】没配上传地址 ⇒ 界面上一个字都不显示');
    {
        const html = fs.readFileSync(INDEX_HTML, 'utf8');
        // 汇总页那个上传按钮 + 历史页那个上传按钮, 都得挂在 v-if 上。
        const btnIdx = html.indexOf('☁️ 上传报告');
        check(btnIdx > 0, '汇总页有「上传报告」按钮');
        const before = html.lastIndexOf('v-if="uploadConfigured', btnIdx);
        check(before > 0 && html.slice(before, btnIdx).indexOf('v-if=') >= 0,
              '汇总页那个按钮挂在 v-if="uploadConfigured..." 上(没配 ⇒ 不出现)');
        check(html.indexOf('☁️ 上传这一轮') > 0, '历史页有「上传这一轮」按钮');
        const b2 = html.indexOf('☁️ 上传这一轮');
        const before2 = html.lastIndexOf('v-if="uploadConfigured', b2);
        check(before2 > 0, '历史页那个按钮也挂在 v-if="uploadConfigured..." 上');
        // 历史页那一行还得**看得见**传没传出去(一个小牌, 不是新的一列)
        check(html.indexOf('class="upload-state"') > 0,
              '历史页那一行有个上传状态的小牌');
        check(html.indexOf('uploadStateText(uploadStates[historyDetail.id])') > 0,
              '那个小牌说的是「已上传/待传/未传」');
    }
    {
        // 后端说没配 ⇒ uploadConfigured 必须是 false
        const a = loadApp({
            mount: true,
            fetch: (url, opts) => {
                requests.push({ url: url, method: (opts && opts.method) || 'GET' });
                if (url === '/api/config') {
                    return Promise.resolve({
                        ok: true,
                        json: () => Promise.resolve({
                            sn: 'X', tests: TEST_LIST, defaults: {},
                            recommended_order: ['cpu'],
                            report: {},
                            upload: { configured: false },
                        }),
                    });
                }
                return Promise.resolve({ ok: true, json: () => Promise.resolve([]) });
            },
        });
        await tick(20);
        check(a.uploadConfigured.value === false,
              '后端说没配 ⇒ uploadConfigured = false(界面那一块不渲染)');
    }

    section('【2】上传是**手动**触发: 没点就一个请求都不发');
    {
        const a = await makeApp();
        const before = requests.filter(r => r.url.indexOf('/api/upload/') >= 0).length;
        check(before === 0, '打开页面/跑完一轮 ⇒ **一个上传请求都没有**',
              requests.filter(r => r.url.indexOf('/api/upload/') >= 0));
        check(a.uploadConfigured.value === true, '配了地址 ⇒ uploadConfigured = true');
    }

    section('【3】点一下 ⇒ 发一次请求, 成功给出中性提示');
    {
        const a = await makeApp();
        uploadReply = { ok: true, message: '已上传到服务器' };
        await a.uploadRun(7);
        await tick(10);
        const ups = requests.filter(r => r.url.indexOf('/api/upload/run/') >= 0);
        check(ups.length === 1, '点一下 ⇒ 恰好发一次上传请求', ups.length);
        check(ups[0].method === 'POST', '上传用的是 POST');
        check(ups[0].url.indexOf('/api/upload/run/7') >= 0,
              '请求打在**这一轮**上', ups[0].url);
        check(a.uploadNote.value.indexOf('已上传') >= 0,
              '成功后有一条中性提示', a.uploadNote.value);
        check(a.uploadStates.value[7] && a.uploadStates.value[7].status === 'uploaded',
              '这一轮的状态记成「已上传」', a.uploadStates.value[7]);
    }

    section('【4】传失败: 如实说 + 中性提示 + **不改本轮判定**');
    {
        const a = await makeApp();
        uploadReply = { ok: false, message: '连不上上传服务器(拒绝连接)' };
        // 用 id=8 —— 历史里只有 id=7, 免得 loadHistory 带回来的旧状态
        // 把「刚排队的待传」盖掉(那正好也是要验的: 后端说的状态才是准的)。
        await a.uploadRun(8);
        await tick(10);
        check(a.uploadNote.value.indexOf('不影响测试结果') >= 0,
              '失败提示里明说「不影响测试结果」', a.uploadNote.value);
        check(a.uploadNote.value.indexOf('排队') >= 0,
              '失败提示里明说「已排队待传」(不是悄悄丢掉)', a.uploadNote.value);
        check(a.uploadStates.value[8] && a.uploadStates.value[8].status === 'queued',
              '失败后状态是「待传」, 不是「失败」', a.uploadStates.value[8]);
        // 本轮判定不许被改
        check(a.resultList.value.every(r => r.status !== 'failed'),
              '上传失败没有把任何一项变成 failed');
    }

    section('【5】历史列表带回来的上传状态要显示出来');
    {
        const a = await makeApp();
        await a.loadHistory();
        await tick(10);
        check(a.uploadStates.value[7] && a.uploadStates.value[7].status === 'uploaded',
              '历史列表那一行的上传状态被收进来了', a.uploadStates.value[7]);
        check(a.uploadStateText({ status: 'uploaded' }) === '已上传',
              '状态措辞: 已上传');
        check(a.uploadStateText({ status: 'queued' }) === '待传',
              '状态措辞: 待传(不是「失败」—— 那是板子的词, 不是工具的)');
        check(a.uploadStateText({ status: 'not_uploaded' }) === '未传',
              '状态措辞: 未传');
    }

    section('【6】样式: 一律中性色, **不许橙底/红底**');
    {
        const css = fs.readFileSync(STYLE_CSS, 'utf8');
        check(css.indexOf('.upload-note') > 0, '有专门的样式类 .upload-note');
        const i = css.indexOf('.upload-note {');
        check(i > 0, '.upload-note 有样式定义');
        const block = css.slice(i, css.indexOf('}', i));
        check(block.indexOf('#ffebee') < 0 && block.indexOf('#c62828') < 0
              && block.indexOf('#fff8e1') < 0 && block.indexOf('#f9a825') < 0,
              '上传提示**不是红底也不是橙底**(产线上那两种 = 不合格/没测成)', block);
        const j = css.indexOf('.upload-state {');
        check(j > 0, '.upload-state 有样式定义');
        const block2 = css.slice(j, css.indexOf('}', j));
        check(block2.indexOf('#ffebee') < 0 && block2.indexOf('#c62828') < 0
              && block2.indexOf('#fff3e0') < 0,
              '历史页那个小牌也不是红/橙', block2);
    }

    section('【7】不弹框打断工人');
    {
        const html = fs.readFileSync(INDEX_HTML, 'utf8');
        const i = html.indexOf('uploadNote');
        check(i > 0, '上传提示是页面上的一个块(不是弹窗)');
        const seg = html.slice(Math.max(0, i - 400), i + 200);
        check(seg.indexOf('alert(') < 0, '没用原生 alert 打断工人');
        const a = await makeApp();
        uploadReply = { ok: false, message: '连不上' };
        await a.uploadRun(7);
        await tick(10);
        check((a.__alerts || []).length === 0, '上传失败不弹原生框',
              a.__alerts);
    }

    section('【8】后端回 4xx/5xx: **不许承诺做不到的重试**(坑 27)');
    {
        /* ⚠️ 用**不在历史列表里的 id** —— 历史里只有 id=7, 而
         * `loadHistory()` 带回的服务器真状态会**盖掉**本地写的那个
         * (坑 9)⇒ 用 7 测会测不出本地写对了没有。 */
        const a = await makeApp();
        uploadHttp = { status: 400, body: { detail: '本地磁盘写不动 —— 这一轮没排上队' } };
        await a.uploadRun(9);
        await tick(10);
        check(a.uploadNote.value.indexOf('会自动重传') < 0,
              '后端回 400 ⇒ 提示里**没有**「会自动重传」(那一轮压根没排上队)',
              a.uploadNote.value);
        check(a.uploadNote.value.indexOf('没排上队') >= 0,
              '后端回 400 ⇒ 如实说「这一轮没排上队」', a.uploadNote.value);
        check(a.uploadNote.value.indexOf('报告还在本地') >= 0,
              '后端回 400 ⇒ 说清「报告还在本地」(正本没丢)', a.uploadNote.value);
        check(a.uploadStates.value[9] && a.uploadStates.value[9].status === 'not_uploaded',
              '后端回 400 ⇒ 状态牌是「未传」(不是「待传」)', a.uploadStates.value[9]);
        check(a.uploadStates.value[9].status !== 'queued',
              '后端回 400 ⇒ **不许**标成「待传」(重试器里压根没有这一项)',
              a.uploadStates.value[9]);
    }
    {
        const a = await makeApp();
        uploadHttp = { status: 500, body: null };   // 500 的正文是纯文本 ⇒ detail 读不到
        await a.uploadRun(10);
        await tick(10);
        check(a.uploadNote.value.indexOf('失败') < 0,
              '后端回 500 ⇒ 兜底文案里**没有「失败」两个字**(D11)',
              a.uploadNote.value);
        check(a.uploadNote.value.indexOf('会自动重传') < 0,
              '后端回 500 ⇒ 提示里**没有**「会自动重传」', a.uploadNote.value);
        check(a.uploadStates.value[10] && a.uploadStates.value[10].status === 'not_uploaded',
              '后端回 500 ⇒ 状态牌是「未传」', a.uploadStates.value[10]);
    }
    {
        const a = await makeApp();
        uploadHttp = 'reject';                     // fetch 自己抛 ⇒ 请求压根没发出去
        await a.uploadRun(11);
        await tick(10);
        check(a.uploadNote.value.indexOf('会自动重传') < 0,
              '请求压根没发出去 ⇒ 提示里**没有**「会自动重传」(后端压根没排过队)',
              a.uploadNote.value);
        check(a.uploadNote.value.indexOf('报告还在本地') >= 0,
              '请求压根没发出去 ⇒ 说清「报告还在本地, 可以再点一次」',
              a.uploadNote.value);
        check(a.uploadNote.value.indexOf('没排上队') < 0,
              '请求压根没发出去 ⇒ 措辞**不许说死**「没排上队」(可能是回包丢了)',
              a.uploadNote.value);
    }

    section('【9】刷新历史失败: **不许改掉**刚才那条上传提示(坑 33)');
    {
        const a = await makeApp();
        historyFails = true;
        uploadHttp = { status: 400, body: { detail: '本地磁盘写不动 —— 这一轮没排上队' } };
        await a.uploadRun(12);
        await tick(10);
        check(a.uploadNote.value.indexOf('没排上队') >= 0,
              '刷新历史失败 ⇒ **刚才那条提示还在**(没被冲掉)',
              a.uploadNote.value);
        check(a.uploadNote.value.indexOf('没发出去') < 0,
              '刷新历史失败 ⇒ 提示**没有**变成「上传请求没发出去」(那是在骗人)',
              a.uploadNote.value);
        historyFails = false;
    }
    {
        const a = await makeApp();
        historyFails = true;
        uploadReply = { ok: true, message: '已上传到服务器' };
        await a.uploadRun(13);
        await tick(10);
        check(a.uploadNote.value.indexOf('已上传') >= 0,
              '刷新历史失败 ⇒ 「已上传」那条提示也还在(不是「没发出去」)',
              a.uploadNote.value);
        check(a.uploadNote.value.indexOf('没发出去') < 0,
              '刷新历史失败 ⇒ 成功的那条也不许被改成「没发出去」',
              a.uploadNote.value);
        historyFails = false;
    }

    section('【10】D17: 「未测几项」—— 数字口径 + 中性色(B4 / §21.9)');
    {
        /* ① 历史表**渲染出**「未测」那一列/那一格 */
        const html = fs.readFileSync(INDEX_HTML, 'utf8');
        check(html.indexOf('<th>未测</th>') > 0, '历史表有一列「未测」');
        check(html.indexOf('notTestedCellText(h.summary)') > 0,
              '那一格用的是**统一口径**的那个函数(别在模板里各写各的)');
        check(html.indexOf('summaryNotTestedText') > 0,
              '汇总页上传按钮旁也有一句「这一轮未测了 N 项」');
    }
    {
        /* ② 数字 = skipped + not_run(**不加 aborted**、缺键按 0) */
        const a = await makeApp();
        check(a.notTestedCount({ skipped: 2, not_run: 3 }) === 5,
              '未测 N = **skipped + not_run**', a.notTestedCount({ skipped: 2, not_run: 3 }));
        check(a.notTestedCount({ skipped: 2 }) === 2,
              '老轮次缺 `not_run` 键 ⇒ 按 0 算(**不许 NaN**)');
        check(a.notTestedCount({ skipped: 2, not_run: 0, aborted: 2 }) === 2,
              '**aborted 是 skipped 的子集 ⇒ 不许再加一遍**'
              + '(加一遍 = 同一项数两遍 ⇒ 界面说 3 项、报告写 2 项)');
        check(a.notTestedCount(null) === null, '没有 summary ⇒ null');
        check(a.notTestedCellText(null) === '—', '没有 summary ⇒ 显示「—」(跟旁边那列一致)');
        check(a.notTestedCellText({ skipped: 0, not_run: 0 }) === '',
              'N = 0 ⇒ 这一格**留空**(不显示「未测 0 项」—— 那反而像有毛病)');
        check(a.notTestedCellText({ skipped: 1, not_run: 2 }) === '未测 3 项',
              '那一格写「未测 3 项」', a.notTestedCellText({ skipped: 1, not_run: 2 }));
        a.runSummary.value = { skipped: 1, not_run: 2 };
        check(a.summaryNotTestedText.value === '这一轮未测了 3 项',
              '汇总页那句: 「这一轮未测了 3 项」', a.summaryNotTestedText.value);
        a.runSummary.value = { skipped: 0, not_run: 0 };
        check(a.summaryNotTestedText.value === '',
              'N = 0 ⇒ 汇总页那句**不出现**', a.summaryNotTestedText.value);
    }
    {
        /* ③ 样式是中性色 —— **不许红底/橙底** */
        const css = fs.readFileSync(STYLE_CSS, 'utf8');
        const bad = ['#ffebee', '#c62828', '#fff8e1', '#f9a825', '#fff3e0', '#e65100'];
        for (const cls of ['.not-tested-note', '.not-tested-cell']) {
            const i = css.indexOf(cls + ' {');
            check(i > 0, `有专门的样式类 ${cls}`);
            const block = css.slice(i, css.indexOf('}', i));
            check(!bad.some(c => block.indexOf(c) >= 0),
                  `${cls} **不是红底也不是橙底**`
                  + '(产线上那两种 = 不合格/没测成 ⇒ 会被读成「板子有问题」)', block);
        }
    }

    section('【11】D17 提示要经得起**刷新**(快照恢复 summary)');
    {
        /* 病根: runSummary 以前**只在 run_finished 那条 WS 消息里赋值** ⇒
         * 工人一按 F5 / 一重连, 「这一轮未测了 N 项」就没了 ⇒
         * 而 D16 恰恰是要操作者「看着未测了几项」再决定传哪一份 ⇒
         * 刷新一下就把这个提示弄丢, 正是它要防的事。
         * 修法: 快照里带上 summary, applySnapshot() 拿它恢复。 */
        const a = await makeApp();
        a.applySnapshot({
            run_id: 7, status: 'passed', mode: 'full', parent_run_id: null,
            test_queue: ['memory', 'emmc'], results: {},
            summary: { skipped: 1, not_run: 2, aborted: 1 },
        });
        check(a.runSummary.value && a.runSummary.value.skipped === 1,
              '快照里带着 summary ⇒ 刷新后 runSummary 恢复了',
              JSON.stringify(a.runSummary.value));
        check(a.summaryNotTestedText.value === '这一轮未测了 3 项',
              '刷新后那句「这一轮未测了 N 项」还在',
              a.summaryNotTestedText.value);
        check(a.notTestedCount(a.runSummary.value) === 3,
              '口径还是 skipped + not_run (aborted 不再加一遍)',
              a.notTestedCount(a.runSummary.value));

        /* 快照里**没有** summary 时不许把已有的冲掉(跟 pdf_path / error 一个道理) */
        a.applySnapshot({
            run_id: 7, status: 'passed', mode: 'full', parent_run_id: null,
            test_queue: ['memory', 'emmc'], results: {},
        });
        check(a.runSummary.value && a.runSummary.value.skipped === 1,
              '快照里没有 summary ⇒ **不许**把已有的冲掉',
              JSON.stringify(a.runSummary.value));
    }

    section('【12】B12: 「配了」≠「能用」—— 用不了就把按钮收起来, 说一句人话');
    {
        /* 病根: 以前界面只看「配没配地址」⇒ 地址写错了(不是 http / 带了
         *   路径 / `pdf_path` 里没有 `{upload_id}`)时, **上传按钮照样摆着**
         *   ⇒ 工人一点就撞 400 ⇒ 白折腾一趟, 而且每次都撞 ⇒ 工人会
         *   以为板子坏了。
         * 修法: 后端把「能不能用」一起下发 ⇒ 按钮收起来, 换一句人话。 */
        const html = fs.readFileSync(INDEX_HTML, 'utf8');
        check(html.indexOf('uploadConfigured && uploadUsable && reportPath') > 0,
              '汇总页那个按钮挂在「配了 **且** 能用」上');
        check(html.indexOf('<button v-if="uploadConfigured && uploadUsable && historyDetail.pdf_path"') > 0,
              '历史页那个按钮也挂在「配了 **且** 能用」上');
        check(html.indexOf('uploadConfigNote') > 0,
              '有一句「现在能不能用」的话摆在那儿');
    }
    {
        /* 后端说「配了, 但用不了」 */
        const a = loadApp({
            mount: true,
            fetch: (url, opts) => {
                requests.push({ url: url, method: (opts && opts.method) || 'GET' });
                if (url === '/api/config') {
                    return Promise.resolve({
                        ok: true,
                        json: () => Promise.resolve({
                            sn: 'X', tests: TEST_LIST, defaults: {},
                            recommended_order: ['cpu'],
                            report: {},
                            upload: {
                                configured: true, usable: false,
                                blocking: ['base_url 带了路径 —— 只能是主机根地址'],
                            },
                        }),
                    });
                }
                return Promise.resolve({ ok: true, json: () => Promise.resolve([]) });
            },
        });
        await tick(20);
        check(a.uploadConfigured.value === true, '后端说配了 ⇒ configured = true');
        check(a.uploadUsable.value === false, '后端说用不了 ⇒ usable = false');
        check(a.uploadConfigNote.value.length > 0,
              '用不了 ⇒ **有一句人话**(不是按钮摆在那儿让人撞)', a.uploadConfigNote.value);
        check(a.uploadConfigNote.value.indexOf('用不了') >= 0,
              '第一句先说「现在能不能用」', a.uploadConfigNote.value);
        check(a.uploadConfigNote.value.indexOf('base_url') >= 0,
              '再说缺什么', a.uploadConfigNote.value);
        check(a.uploadConfigNote.value.indexOf('失败') < 0,
              '**不许出现「失败」两个字**(D11)', a.uploadConfigNote.value);
        check(a.uploadConfigNote.value.indexOf('测试结果不受影响') >= 0,
              '说明白「不影响测试结果」(免得工人以为这轮白跑了)',
              a.uploadConfigNote.value);
        /* 按钮收起来了 ⇒ 就算代码被调到, 也不该发请求 */
        await a.uploadRun(7);
        await tick(10);
        check(requests.filter(r => r.url.indexOf('/api/upload/') >= 0).length === 0,
              '用不了 ⇒ **一个上传请求都不发**',
              requests.filter(r => r.url.indexOf('/api/upload/') >= 0));
    }
    {
        /* 老后端(还没这个字段)⇒ 界面不许变成空的 */
        const a = await makeApp();
        check(a.uploadUsable.value === true,
              '老后端没给 usable ⇒ 当作能用(前后端版本不一致时界面也不空)');
        check(a.uploadConfigNote.value === '',
              '能用 ⇒ **不多嘴**(界面不多显示一句废话)', a.uploadConfigNote.value);
    }

    return finish();
}

main().then(code => process.exit(code)).catch(e => {
    console.error(e);
    process.exit(1);
});

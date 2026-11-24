const { createApp, reactive, ref, computed, onMounted, watch, nextTick } = Vue;

createApp({
    setup() {
        // ========== 视图状态 ==========
        // 'main' = 配置页
        // 'wizard' = 测试中, 一测试一屏, 跑完自动跳下一项
        // 'summary' = 跑测完毕总结报告
        // 'history' = 历史记录浏览
        const view = ref('main');

        // ========== 数据 ==========
        const config = ref(null);
        const testList = ref([]);
        const tests = reactive({});
        const testOrder = ref([]);
        const isRunning = ref(false);
        const resultList = ref([]);
        const logs = ref([]);
        const logEl = ref(null);
        // 日志框能显示多少行 —— 按框的**实际高度**算, 不写死。
        // §10.2 原来写「屏幕上只显示最后 30 行」, 那是按 180px 高的小框定的;
        // 框拉高到贴屏幕底(2026-10-27)之后, 30 行只占一半, 下面一片空白。
        //
        // 往多了算(×1.4 再 +5): 行会换行时一行可能占两行, 宁可多渲染几条让
        // 框里滚 —— 框空着比框滚着难看。
        const LOG_LINE_PX = 18;          // 12px 字 × line-height 1.5
        const LOG_MIN_LINES = 30;
        const logVisibleLines = ref(LOG_MIN_LINES);

        // 框高(px) → 能显示多少行。单独拎出来是为了能直接测它 ——
        // 这条算式的值错了, 症状是「日志框下面空一大截」或者「滚不到头」,
        // 光看截图很难看出是差 5 行还是差 50 行。
        const computeLogLines = (h) => {
            if (!h || h <= 0) return LOG_MIN_LINES;   // 还没量到, 先用下限
            return Math.max(LOG_MIN_LINES, Math.ceil(h / LOG_LINE_PX * 1.4) + 5);
        };

        const measureLogLines = () => {
            const el = logEl.value;
            if (!el) return;
            const h = el.clientHeight;
            if (h <= 0) return;          // 还没布局好, 下次再量
            const lines = computeLogLines(h);
            if (lines !== logVisibleLines.value) logVisibleLines.value = lines;
        };

        // 日志框高度变了 → 能显示多少行得跟着变。
        // 用 ResizeObserver 盯着**框本身**, 而不是只听 window.resize ——
        // 框高不只受窗口影响: 向导页顶部的「当前测试」标题一换行, 框就矮了,
        // 而窗口一动没动。少了这个观察者, 换行那一刻框底会空出一截。
        //
        // 框是 flex 撑出来的(flex: 1 = basis 0% + grow, 高度全由 flex 分配),
        // 内容增减**不会**改变它的高度 —— 所以观察到的每次变化都是真高度变化,
        // 不会因为来一行日志就重算一遍(那会让每条日志都触发一次重排)。
        let logResizeObserver = null;
        watch(logEl, (el) => {
            if (logResizeObserver) { logResizeObserver.disconnect(); logResizeObserver = null; }
            if (!el) return;                       // 不是向导页, 日志框不存在
            measureLogLines();
            if (typeof ResizeObserver !== 'undefined') {
                logResizeObserver = new ResizeObserver(() => measureLogLines());
                logResizeObserver.observe(el);
            }
        });
        // 日志往**底部**滚 —— **合批**做, 不逐行做 (2026-11-17)。
        //
        // 病根: 原来每收到一条日志就 `await nextTick()` 一次、再设一次
        // scrollTop ⇒ 每行日志触发一次列表重渲染 + 一次布局。产线板子的 CPU
        // 弱, 跑 CPU 项时前端跟 stress-ng 抢 CPU ⇒ 界面卡、日志掉行。
        //
        // ⇒ 改成「**这一帧只滚一次**」: 收到日志只置一个待办标志, 真正的
        //   滚动推到下一帧(rAF)里做; 一帧里来多少行都只滚一次。
        //   没有 rAF 的环境(老浏览器 / Node 测试)退回 nextTick, 一样只排一次。
        let logScrollPending = false;
        const scheduleLogScroll = () => {
            if (logScrollPending) return;
            logScrollPending = true;
            const doScroll = () => {
                logScrollPending = false;
                if (logEl.value) logEl.value.scrollTop = logEl.value.scrollHeight;
            };
            if (typeof requestAnimationFrame === 'function') {
                requestAnimationFrame(doScroll);
            } else {
                nextTick(doScroll);
            }
        };

        // ⚠️ **大横幅** (2026-10-28) —— 「屏幕马上要黑了」这类**必须让工人
        // 看见**的事, 不能只写进日志框。
        //
        // 为什么日志不够: 马上要黑屏的那一块, 就是工人正盯着的那一块; 而
        // 日志框在屏幕最下面, 工人此刻的视线在**进度条**上。所以提示得摆在
        // 进度条底下, 大字 + 重底色 + 倒计时, 才抢得到那一眼。
        //
        // 后端推 alert 事件 → setAlert(); text 为空串 = **收起**横幅
        // (倒计时走完、后端开始真操作了 —— 那会儿屏已经是黑的, 挂着没意义)。
        const alertBanner = ref(null);
        // ⚠️ **盘上空间提醒** (2026-11-13) —— **只在空间不够的时候才有值**。
        //
        //   空间够 ⇒ null ⇒ 界面上**一个字都不显示**。这是用户定的规矩:
        //   「只在U盘空间不足的时候显示, 其他时候任何地方不显示提醒」。
        //   ⇒ **不许**挂「剩余 54 GB」那种仪表盘 —— 工人不看, 看了也只会
        //   麻木(狼来了 ⇒ 真出事那天他就不当回事了)。
        //
        //   不够 ⇒ 页面上挂一条提醒, 但**不拦开跑** —— 盘真满了还拦着不让
        //   测, 那是另一种事故: 板子白烧一轮, 数据一样没存下来。
        //
        //   ⚠️ 这条**不是**「磁盘已满, 请勿使用」那种吓人的说法 ——
        //   **第一句先讲「现在还能不能测」** (见 server/disk_space.py 的文案)。
        const diskWarning = ref(null);
        let alertTimer = null;
        const setAlert = (text, level, seconds) => {
            if (alertTimer) { clearInterval(alertTimer); alertTimer = null; }
            if (!text) { alertBanner.value = null; return; }
            const total = Math.max(0, Math.ceil(Number(seconds) || 0));
            alertBanner.value = { text, level: level || 'warn', countdown: total };
            if (total <= 0) return;
            // 倒计时每秒减 1。减到 0 **横幅不撤** —— 撤不撤由后端说了算
            // (它知道黑屏那一刻到了); 这里只把数字藏掉。
            alertTimer = setInterval(() => {
                const b = alertBanner.value;
                if (!b) { clearInterval(alertTimer); alertTimer = null; return; }
                if (b.countdown > 0) b.countdown -= 1;
            }, 1000);
            // Node 里 (测试用) 让这个定时器别吊着进程 —— 浏览器里没这方法。
            if (alertTimer && typeof alertTimer.unref === 'function') {
                alertTimer.unref();
            }
        };

        const history = ref([]);
        const historyDetail = ref(null);
        // ⚠️ §7.7.7(2026-11-23 用户定的): 「历史界面**不允许任何情况下**的
        //   只测异常项, **只能全部重新测试**」⇒ 历史页给的是**重跑整轮**,
        //   不是补测。这个提示摆的是「已经给你勾上了哪几项」。
        const historyRetestNote = ref('');
        // ⚠️ **配置加载好了没**(2026-11-24 复核) —— 见 `loadConfig()` 那段。
        const configLoaded = ref(false);
        // 历史页当前**就地展开**的那一条(存 run id, 不是下标 —— 下标会随
        // 列表刷新而错位, 刷新完就张冠李戴了)。null = 全部收起。
        //
        // 同时只展开一条: 展开两处的话, 视线要在两个地方来回跳, 而且分不清
        // 哪块详情是刚点的 —— 那个更糟。
        const expandedId = ref(null);
        // §8.2 PDF 重导状态。导出是异步的, 没有这两个 ref 就只能给个
        // 「点了没反应」的黑洞按钮 —— 工人不知道是没点上还是正在跑。
        const exportingId = ref(null);
        // ⚠️ **导出失败的原因要按「哪一轮」分开记**(2026-11-16 复查):
        //   以前是一个**全局字符串** ⇒ 在历史页给**记录 #7** 补导失败, 那句
        //   报错会挂在**当前展开的那一条**(可能是 #9)底下 ⇒ 工人看着 #9 的
        //   明细, 上面写的是 #7 的错 ⇒ 越查越乱。
        // ⇒ 改成一张表: {run_id: 报错}。
        const exportErrors = ref({});
        // ⚠️ **没存进历史库的结果**(2026-11-16 复查) —— 一条一条记着。
        //   病根: 写库失败只在**后端日志**里 ⇒ 界面显示「跑完了」, 而
        //   历史页里缺那一行 ⇒ 工人回头查历史只看到「跑完了」却看不到明细,
        //   会以为工具把结果弄丢了。
        // ⇒ 这里记下来, 总结页顶上挂一条横幅: **结论仍然有效**, 只是
        //   历史里缺行。
        const dbWriteWarn = ref([]);
        // ⚠️ 2026-11-18: **这一轮中途系统时钟被校正过**(比如中途连上网络,
        //   NTP 把时钟拨了一下)。**这是中性信息, 不是告警** ——
        //   轮内的时间戳和总耗时按「起跑锚点 + 单调钟」算, **不受影响**;
        //   报告上也有一句同样的中性说明。
        //   ⇒ 界面上用**中性色**(info), 别用红/橙 —— 那两种颜色在产线上
        //     分别代表「设备不合格」和「有项没测成」, 挂中性说明只会吓人。
        const clockNote = ref('');
        // 本轮收尾导出的结果。run_finished 之后才到, 所以单列一组状态,
        // 不跟 isRunning / lastStatus 混用 —— 混用会让人以为报告导出不过
        // 就是测试没过。
        const reportPath = ref('');
        const reportError = ref('');
        // §8.2.3 报告有没有存到 U 盘上, 存在哪儿。
        //
        // **只是条提示, 不弹窗** —— 产线上一个工人守着几十台机器, 弹窗只会
        // 挡路。存成了告诉他存哪儿(拔盘走人时知道东西在盘上), 没存成告诉他
        // 「报告还在本机」, 但**绝不影响**这一轮的判定。
        const usbReportNote = ref('');
        // §8.2.6 报告上传到厂里的服务器 —— **工人手动触发**。
        //
        // ⚠️ **没配上传地址 ⇒ 这一块一个字都不显示**(同「磁盘空间提醒」那条
        //   规矩): `uploadConfigured` 为假 ⇒ 按钮、提示、历史页那一块
        //   **全部不渲染**。不是「点了报错」, 是**根本不出现**。
        const uploadConfigured = ref(false);
        // ⚠️ **「配了」≠「能用」**(2026-11-20 B12 复查)——
        //   以前界面只看「配没配地址」⇒ 地址写错了(不是 http / 带了路径 /
        //   `pdf_path` 里没有 `{upload_id}`)时, **上传按钮照样摆在那儿**,
        //   工人一点就撞 400 ⇒ 白折腾一趟, 而且**每次都撞** ⇒ 工人会
        //   以为板子坏了。
        //   ⇒ 后端把「能不能用」一起下发 ⇒ 用不了就**把按钮收起来**,
        //   改说一句话(中性色, 不许出现「失败」两个字)。
        const uploadUsable = ref(false);
        const uploadConfigNote = ref('');
        // 上传结果/状态的一条**中性**提示(汇总页)。⚠️ **不许红底** ——
        //   上传是**工具自己的事**, 不是板子的锅(红底在产线上=设备不合格)。
        const uploadNote = ref('');
        // 正在传哪一轮(防连点; 跟 exportingId 一样是全局锁)
        const uploadingId = ref(null);
        // 每一轮的上传状态 {runId: {status, message}} —— 历史页那一块看它
        const uploadStates = ref({});
        // ⚠️ **不能用 `runId` 拼下载链接** —— `runId` 在 mini-run(重测失败项)
        // 时是**故意指向父轮**的(见 run_started 处理), 而刚导出的 PDF 属于
        // mini-run 自己那一份。不另记一份 id 的话, 重测完点「打开 PDF 报告」
        // 会下到父轮(更早那轮)的报告 —— 一份内容对不上的纸质件进了归档。
        const reportRunId = ref(null);
        const runId = ref(null);
        const depsInfo = ref(null);  // /api/deps/check 结果
        // ⚠️ 依赖 banner 的标题/明细 (2026-11-16 复查)
        //
        // 病根: `all_ok` 是**所有**工具**一起**的判定, 而标题只看**关键工具**
        //       那两张表 ⇒ 只有一个**非关键**工具没就绪时, 标题会印
        //       「缺失 **0** 个关键工具」—— 「0 个」比不说还吓人(工人会
        //       以为检查脚本自己坏了)。
        // ⇒ 标题按实际有什么问题来; 非关键的那几个另列一行。
        const depsOtherMissing = computed(() => {
            const info = depsInfo.value;
            if (!info || !info.items) return [];
            const crit = new Set([
                ...(info.critical_missing || []),
                ...(info.critical_broken || []),
            ]);
            return info.items
                .filter(i => !i.ok && !crit.has(i.name))
                .map(i => i.name);
        });
        const depsBannerTitle = computed(() => {
            const info = depsInfo.value;
            if (!info) return '';
            if (info.critical_broken && info.critical_broken.length) {
                return `${info.critical_broken.length} 个关键工具起不来`;
            }
            if (info.critical_missing && info.critical_missing.length) {
                return `缺失 ${info.critical_missing.length} 个关键工具`;
            }
            return '有工具没就绪(关键工具都在)';
        });
        // ── 「开始测试」的开跑中状态 (2026-11-16 复查) ──
        //
        // 病根: 以前连点两下「▶ 开始测试」会**开两轮**, 而且第二次那个
        // `alert('启动失败: ...')` 是**原生弹窗** —— 会打断人, 而且两次
        // 弹窗叠着, 工人不知道自己刚才那下点没点着。
        // ⇒ ① 开跑请求**在飞**的时候按钮按不动(`starting`); ② 失败改成
        //   **界面里的一行字**(`startError`), 不弹原生框。
        const starting = ref(false);
        const startError = ref('');
        // ⚠️ 2026-11-16 复查 (E3): 「停止」/「下一项」这两个键的失败提示 ——
        //   病根: `fetch` **网络层就失败**(服务重启了 / 网线松了)时, fetch
        //   直接 reject ⇒ async 函数整个 reject ⇒ **界面上一句话都没有** ⇒
        //   工人以为按钮按坏了, 只好再按一次(而请求其实已经发出去了)。
        //   ⇒ 接住 reject, 写一行字; 跟「开始测试」那个 `startError` 同一个
        //   口径(界面里的一行字, 不弹原生框 —— 原生框会打断人)。
        const actionError = ref('');
        // ⚠️ 2026-11-17: **全局提示条** —— 替代剩下的原生 `alert()`。
        //
        // 病根: 2026-11-16 那轮已经把「开始测试」失败从原生框改成了界面上
        // 的一行字(startError), 理由是**原生框会打断人**(连点两次叠两个框,
        // 工人不知道自己刚才那下点没点着)。但同一个毛病在另外几处还在:
        // 关服务失败 / 重测启动失败 / 重测时已有测试在跑 / 操作员的答复没送到
        // ⇒ 那些地方**依然是原生 alert** ⇒ 同一个口径问题只修了一半。
        //
        // ⇒ 统一收进这一条通道: 页面顶部一条**橙底**的提示条(不是红底 ——
        //   红底在这个项目里是「设备不合格」的颜色, 而这些全是**工具自己**
        //   的问题 ⇒ 挂红色会被工人读成板子坏了)。
        const globalError = ref('');
        // §2.2 被测设备 SN, 由 /api/config 一起下发; 取不到是 'unknown'
        const sn = ref('');
        // §8.2 本轮测试人员**姓名** —— 每轮手输, 因为同一工位会轮班, 报告上
        // 得写当班的人。初始值是 config.yaml 的 report.operator (后端预填),
        // 工人不改就直接用。空着也能跑 —— 报告里显示「未填写」, 但**不拦停**。
        const testerName = ref('');

        // 向导专用
        const currentTestIndex = ref(0);
        const userStopped = ref(false);   // 用户点过停止, 下次到 test_finished 加快进 summary

        // 保留兼容 (summary 用)
        const lastStatus = ref('');
        // §7.2 总结页要标出「这一轮测的是哪台机器、什么时候跑的」——
        // 快照恢复出来的总结页尤其需要: 它可能是**上一轮**的结果, 不标出来
        // 工人会以为刚刚又测了一遍。
        const runSn = ref('');
        const runFinishedAt = ref(0);
        // §8.2.6 / D17: 这一轮的 summary 计数(未测几项就靠它算)——
        // 由 WS 的 `run_finished` 事件带过来(后端给的是这一轮的计数)。
        // ⚠️ **不是 resultList 现算的**(那个口径是 skipped + stopped, 跟
        //    历史表那一列对不上 ⇒ 坑 23)⇒ 这里存后端给的 summary 原样。
        const runSummary = ref(null);
        // 「工人是从哪一轮**主动走开**的」—— 记下来, 好让**那一轮**后来才到的
        // 快照别把他拽回去(2026-11-11 查出来的):
        //   工人跑完一轮 → 点「← 返回配置」回到配置页, 准备测**下一台** ⇒
        //   这时 WS 抖一下重连, 服务端补推一帧**上一轮**的快照 ⇒
        //   applySnapshot 看见「整轮已结束 + 有 run_id」⇒ 把界面拽到**上一轮**
        //   的总结页 ⇒ 工人正填下一台的 SN, 界面却跳到上一轮的「全部通过」
        //   ⇒ **可能把上一轮的结论当成这一轮的** ⇒ 放过坏板子。
        // ⇒ 走开的那一轮(id)记在这儿 ⇒ 它的快照**整条丢掉**。
        //   (工人**没**走开的那一轮 —— 比如他压根没看见结果 —— 快照照常把
        //    总结页摆出来, §7.6「运行态必须能靠快照恢复」不受影响。)
        const leftRunId = ref(null);
        // ── §10.5 本轮总耗时 ──
        //
        // 口径跟报告里的「总耗时」**完全一致**: finished_at - started_at,
        // 两个数都是**后端**记的 —— 工人中途刷新页面, 计时照样接着走
        // (§7.6: 界面状态不能只挂在事件上)。
        //
        // ⚠️ 为什么不用前端自己记起点: 前端记的是「浏览器说它什么时候开始」,
        // 而报告印的是「后端说它什么时候开始」 —— 两个数差几秒, 工人对着
        // 屏幕和对着纸面会看出两回事。用后端的时间戳, 界面跟报告永远对得上。
        const runStartedAt = ref(0);
        // 「现在」—— **后端的时钟**, 不是浏览器的墙钟。
        //
        // ⚠️ (2026-11-06 实测, 症状: 顶栏读秒整轮是 00:00:00, 校正之后又
        //     跳成「2 个多小时」, 而报告里的「总耗时」是对的):
        //     产线板子的系统时钟常常是**歪的**(硬复位后退回 51.8 天前),
        //     后端因此用「锚点 + 单调钟」**推算**时间戳 ⇒ 报告上印的是推算
        //     时间。前端要是拿 `Date.now()`(系统时钟)去减后端给的
        //     `started_at`(推算时间), 那是**跨时间尺度相减**:
        //       · 系统时钟慢 ⇒ 差值是负数 ⇒ 被 clamp 成 00:00:00(整轮冻住);
        //       · 系统时钟被校正(前跳 51.8 天)之后 ⇒ 差值变成几十天;
        //       · 锚点要是停在几小时前(见 clock.save_anchor 的坑)⇒ 差值
        //         正好是那几小时 ⇒ 「2 个多小时」(实测 2 小时 28 分)。
        //     ⇒ 一律用后端下发的 `server_now` 打底, 再用**浏览器的单调钟**
        //     (`performance.now()`)往前推 —— 单调钟不受系统时钟跳变影响。
        const serverNow = ref(0);        // 后端时钟(与报告同一个时间尺度)
        const serverNowPerf = ref(0);    // 收到它那一刻的 performance.now()
        const clockNow = ref(0);
        let clockTimer = null;
        // 浏览器单调钟(毫秒) —— 墙钟跳变(NTP 校时/手动改时间)不影响它。
        const perfNow = () => (
            (typeof performance !== 'undefined' && typeof performance.now === 'function')
                ? performance.now()
                : Date.now()
        );
        // 收到后端的时间戳 ⇒ 重新打基准(WS 每条消息 / 快照都调)。
        const syncServerClock = (v) => {
            const n = Number(v);
            if (!Number.isFinite(n) || n <= 0) return false;
            serverNow.value = n;
            serverNowPerf.value = perfNow();
            clockNow.value = n;
            return true;
        };
        const startClock = () => {
            if (clockTimer) return;
            clockTimer = setInterval(() => {
                // 有后端基准 ⇒ 用它 + 单调钟往前推(不受系统时钟跳变影响);
                // 没有(老后端 / 还没连上) ⇒ 兜底用本机墙钟。
                clockNow.value = serverNow.value
                    ? serverNow.value + (perfNow() - serverNowPerf.value) / 1000
                    : Date.now() / 1000;
            }, 1000);
            // Node 里(测试用)让这个定时器别吊着进程 —— 浏览器里没这方法。
            if (clockTimer && typeof clockTimer.unref === 'function') {
                clockTimer.unref();
            }
        };
        // ⚠️ **这里曾经有一个「⚠ 时钟 推算值 · 差 51.8 天」的小标签**
        // (§9.3.4), 2026-11-06 **按工人要求撤掉了** —— 顶栏只留读秒。
        // 撤掉的是**提示**, 不是**修法**: 时钟本身照样走「后端基准 +
        // 浏览器单调钟」(见下面 serverNow / perfNow), 所以顶栏读秒、
        // 总结页「总耗时」、报告头表「总耗时」三个数**仍然是同一个数**;
        // 「系统时钟倒退过」这件事由**报告正文里的黄条**说明(那儿本来就有)。
        const stopClock = () => {
            if (clockTimer) { clearInterval(clockTimer); clockTimer = null; }
        };
        // 秒 → 「HH:MM:SS」。给顶栏那个读秒用。
        const fmtHms = (sec) => {
            const s = Math.max(0, Math.floor(Number(sec) || 0));
            const h = Math.floor(s / 3600);
            const m = Math.floor((s % 3600) / 60);
            const ss = s % 60;
            const p2 = (n) => String(n).padStart(2, '0');
            return `${p2(h)}:${p2(m)}:${p2(ss)}`;
        };
        // 秒 → 「2m00s」/「58.2s」。
        //
        // ⚠️ **必须跟报告里的 `_fmt_dur` 一个格式** —— 工人盯着屏幕上的总耗时,
        //    又翻报告对一眼, 两个写法不一样的话他会以为其中一个是错的。
        const fmtDur = (sec) => {
            const s = Number(sec);
            if (!isFinite(s) || s < 0) return '—';
            return s < 60 ? `${s.toFixed(1)}s` : `${Math.floor(s / 60)}m${String(Math.floor(s % 60)).padStart(2, '0')}s`;
        };
        // §7.6 整轮异常终止的原因(status=error)。没有它, 总结页上只有
        // 「0 通过 / 0 失败 / 0 跳过」, 工人根本看不出出了什么事。
        const runError = ref('');
        // §7.7 合并重测: 刚才这一轮是「记录 #N 的重测轮」, 结果已经并回
        // 那条记录了。记着这个 id, 总结页才能说清「你现在看到的是合并后
        // 的结果」, 而不是让人以为刚才只测了重测的那几项。
        const mergedParent = ref(null);

        // TF 卡 prompt
        // ⚠️ 2026-11-17: 多了 `error` —— 答复**没送到**时, 弹窗留着 + 这一行
        //   写明为什么(工人再点一次就行); 原来是把弹窗收掉再弹原生框。
        const tfPrompt = ref({ visible: false, testName: '', reason: '', error: '' });
        // §6.6 网口未插线 —— 与 TF 卡同构的交互 prompt
        const ethPrompt = ref({ visible: false, testName: '', reason: '', error: '' });

        // ========== Computed ==========
        const hasAnyEnabled = computed(() =>
            Object.values(tests).some(t => t.enabled)
        );

        // 总结页顶部的结论词。
        //
        // ⚠️ 以前只有 passed / failed 两个分支, 剩下的**一律**显示
        //    「已完成 (部分跳过)」—— 停止(stopped)和异常(error)也这么说。
        //    「异常终止」被说成「部分跳过」, 工人会以为只是跳过了几项,
        //    拿着一个根本没跑完的结果去出货。两种状态必须分开说。
        // §9.2 行 1585-1589: total=0(一项都没实际执行)→ 整轮判 **skipped**,
        // 不判 passed —— 否则工人把所有项都选「跳过」就能拿到一份
        // 「100% 通过」的空报告。这个 run 级状态以前后端根本不会产生,
        // 这里把它补上(样式见 style.css 的 .summary-status.skipped)。
        const SUMMARY_EMOJI = {
            passed: '✅', failed: '❌', skipped: '⏭', stopped: '🛑', error: '⚠️',
            // ⚠️ partial = 「有未测项」(2026-11-13 用户提的)——
            //    「测过的都过了」不等于「所有项目都测过了」, 所以这个块
            //    **不许**是绿的, 也不许写「整体通过」。
            partial: '⚠️',
        };
        const SUMMARY_STATUS_TEXT = {
            passed: '整体通过',
            failed: '存在失败项',
            skipped: '本次未实际执行任何测试项',
            stopped: '已停止',
            error: '本轮出错',
            partial: '有未测项 —— 请重测这些未测项',
        };
        const summaryEmoji = computed(() => SUMMARY_EMOJI[lastStatus.value] || '❌');
        const summaryStatusText = computed(
            () => SUMMARY_STATUS_TEXT[lastStatus.value] || '已完成');

        // ── SN 展示 (§7.2) ──
        // **整串原样显示, 不截断。** 原来截成前 8 位 + 省略号, 靠 title 悬停
        // 才看得到全串 —— 那是产线反馈「往左边挪一点, 看清全貌」后改的: SN 是
        // 工人要**照着念**去核对机器的编号, 藏在悬停提示里的那一半没有任何用处。
        // 挪到标题旁边单独占一段就放得下了(见 index.html 的 .header-left)。
        // 真遇上超长 SN(某些板子塞了完整序列号) 由 CSS 的 ellipsis 兜底, 不在
        // 这里按长度截 —— JS 截断是无声的, 截到第几位没人说得清。
        const snUnknown = computed(() => !sn.value || sn.value === 'unknown');
        const snDisplay = computed(() => snUnknown.value ? 'unknown' : sn.value);
        const snTitle = computed(() => {
            if (snUnknown.value) {
                return '未能从 /proc/cmdline 读到设备 SN —— 本轮报告将记为 unknown, '
                     + '出货前请人工核对设备';
            }
            return `被测设备 SN: ${sn.value}`;
        });

        // ── §7.7 「没测出通过结果」的项都能重测 ──
        //
        // failed + error + **skipped** + **stopped**:
        //   · failed / error —— 测出了问题;
        //   · skipped —— **没测成**(未接显示器 / 网口没插 / TF 卡槽是空的);
        //   · stopped  —— 也是**没测成**, 而且是**最该重测**的那一种:
        //     工人中途按了暂停(多半就是那一项卡住了), 或者上一轮服务中途夭折
        //     (卡挂死把事件循环冻死 / 被 kill / 断电 —— 见 §6.9.1)。
        //     两种都是「结论没拿到」, 补上料、把板子复位之后**就该再测一次**
        //     才知道合不合格。
        //
        // ⚠️ 旧规则把 stopped 排除在外, 理由是「工人主动叫停的, 不该由这个入口
        //   接管」—— 那条只对「工人不想再测这一轮」成立; 而工人按暂停恰恰是
        //   **因为那一项坏了**, 按完他要的就是「再测一次这张卡」。
        //   更要命的是: 重测轮开跑会把父轮对应项先写成 `running`, 而 `running`
        //   从来不在重测集合里 ⇒ **重测那一轮没跑完, 父轮那一项就永远重测不了**,
        //   按钮直接消失(2026-10-28 TF 卡挂死那次就是这样)。收尾逻辑把 running
        //   收成 stopped 之后, 按钮还得在 —— 所以 stopped 必须进这个集合。
        //
        // passed 不进(过了就别白跑); pending / running 也不进(那是「还没测」,
        // 不是「没测成」—— 那一轮还在跑, 按钮本来就是灰的)。
        const retestableItemNames = computed(() =>
            resultList.value
                .filter(r => r.status === 'failed' || r.status === 'error'
                         || r.status === 'skipped' || r.status === 'stopped')
                .map(r => r.name)
        );
        const hasRetestableItems = computed(() => retestableItemNames.value.length > 0);
        const retestableCount = computed(() => retestableItemNames.value.length);

        // ── §7.7「这一轮能不能只补测失败项」—— **后端说了算** ──
        //
        // 用户原话(2026-11-23):「如果出现断电维修的情况, 要让用户必须全测,
        //   只有在当轮测试失败或者跳过的测试项目可在测试结束后重测, 排除环境因素,
        //   因为重测只测试失败项和未测项目嘛」。
        //
        // 病根: 补测**只跑失败项 + 没测到的项** ⇒ 原来「过了」的那几项
        // **不会再跑一遍**。板子一旦**断电 / 被拆开修过**, 之前那几项「过了」
        // 的结论**已经不能代表现在这台板子** ⇒ 只补测失败项, 最后那份报告会
        // 写成「全部通过」⇒ **把一块状态未知的板子当成合格的**。
        //
        // ⇒ 判据 = **板子这一轮之后有没有重启过**(开机 ID, 跟墙钟无关)⇒
        //   重启过 ⇒ 这一轮作废 ⇒ **必须全测**。
        //   后端那一份是 `server/retest_gate.py`(唯一口径)⇒
        //   界面只是把它的话摆出来, **不自己另算一套**。
        const retestGate = ref(null);
        const retestBlocked = computed(() =>
            !!(retestGate.value && retestGate.value.allowed === false));
        // ⚠️ **「必须全测」这三个字得落到实际行为上**(2026-11-23 复核):
        //   闸门判死(板子重启过 ⇒ 那一轮作废)时, 提示块叫工人点
        //   「🔁 重新测试」**重跑整轮(全测)**。可那一排的勾选状态是
        //   **上一轮**的 —— 工人顺手取消几个, 这一轮又变成「只测一部分」⇒
        //   闸门想堵的「拿旧结论冒充新结论」照样能发生(只是这次会判成
        //   「有未测项」而不是假通过 ⇒ 没那么坏, 但也不是「全测」)。
        //   ⇒ 闸门拦着的时候进配置页 ⇒ **所有项勾上** + 摆一句提醒。
        const forceFullNext = ref(false);
        // 拉不到就当「能」—— 网线/服务的毛病不该把按钮弄没了
        // (真拦住的地方在 POST /api/test/retest 那道硬闸, 那儿是后端说了算)。
        const refreshRetestGate = async (targetRunId) => {
            const rid = targetRunId || runId.value;
            if (!rid) { retestGate.value = null; return; }
            try {
                const r = await fetch('/api/test/retest-gate?run_id=' + rid);
                const data = await r.json();
                retestGate.value = (data && typeof data.allowed === 'boolean')
                    ? data : null;
            } catch (e) {
                retestGate.value = null;
            }
        };

        // ⚠️ `failedCount` **只数 failed**。
        //
        // 以前这个 computed 数的是「failed + error」(它本来是给重测按钮用的),
        // 而汇总标题写的是 `failedCount + errorCount`、通过率写的是
        // `passed + failedCount + errorCount` —— 于是**每个出错的项被数了两遍**:
        // 1 个 failed + 1 个 error 的轮次, 界面上会显示「3 失败」「1/4 通过」。
        // §9.2 的口径是 total = passed + failed + error, 每一项只该数一次。
        const failedCount = computed(() =>
            resultList.value.filter(r => r.status === 'failed').length
        );
        const hasFailedItems = computed(() =>
            resultList.value.some(r => r.status === 'failed' || r.status === 'error')
        );
        const passedCount = computed(() =>
            resultList.value.filter(r => r.status === 'passed').length
        );
        const errorCount = computed(() =>
            resultList.value.filter(r => r.status === 'error').length
        );
        const skippedCount = computed(() =>
            resultList.value.filter(r => r.status === 'skipped').length
        );

        // ── §9.2 的通过率口径 ──
        //
        // total = 实际执行并出结论的项数(passed+failed+error);
        // **skipped / stopped 都不计入** —— 没跑的项不该拉低通过率。
        //
        // 光有「8 通过 / 0 失败 / 0 跳过」是不够的: 屏幕上分不清
        // 「勾了 8 项全测过」和「勾了 11 项只测了 8 项、3 项没测」。
        // 所以把通过率、(已测 M / 共勾选 K) 和未测项名一起摆出来。
        const executedCount = computed(() =>
            passedCount.value + failedCount.value + errorCount.value
        );
        const plannedCount = computed(() => resultList.value.length);
        const passRateText = computed(() => {
            if (!executedCount.value) return '—';
            return `${passedCount.value}/${executedCount.value}`;
        });
        // 未测 = skipped(用户主动跳 / 环境原因) + stopped(中途停止没跑到)
        const notTestedItems = computed(() =>
            resultList.value
                .filter(r => r.status === 'skipped' || r.status === 'stopped')
                .map(r => ({ name: r.display_name, status: r.status }))
        );
        const notTestedText = computed(() =>
            notTestedItems.value.map(x => x.name).join('、')
        );

        // ── §8.2.6 / D17: 「这一轮未测了几项」—— **唯一口径**(坑 16) ──
        //
        //     未测 N = summary.skipped + summary.not_run
        //
        // ⚠️ **aborted 是 skipped 的子集** ⇒ **不许再加一遍**(加一遍 = 同一项
        //    被数了两遍 ⇒ 界面说 3 项、报告写 2 项, 两头对不上)。
        // ⚠️ **老轮次的 `summary` 可能缺 `not_run` 键**(2026-10-27 之前)⇒
        //    一律按 0 算 ⇒ 缺键不许变成 `NaN`。
        // ⚠️ **`summary` 整个都没有的行** ⇒ 显示「—」(跟旁边那列一致)。
        // ⚠️ **不要拿总结页顶上那个横幅当模板**(坑 23)—— 那个是 `partial`
        //    轮次专有的, 口径只有 `skipped`, 跟这里的不是一回事。
        const notTestedCount = (summary) => {
            if (!summary) return null;
            const skipped = Number(summary.skipped) || 0;
            const notRun = Number(summary.not_run) || 0;
            return skipped + notRun;
        };
        // 历史表那一格: 没 summary → 「—」; N = 0 → **留空**(没东西要说)。
        // ⚠️ 名字叫 `notTestedCellText` —— 上面那个 `notTestedText` 是
        //    **未测项的名字清单**(另一个东西, 口径也不同), 别混。
        const notTestedCellText = (summary) => {
            const n = notTestedCount(summary);
            if (n === null) return '—';
            if (!n) return '';
            return `未测 ${n} 项`;
        };
        // 汇总页上传按钮旁那一句 —— **跟历史表同一个口径** ⇒ 两处数字永远一致。
        // ⚠️ **N = 0 就不显示**(显示「未测 0 项」反而像有毛病)。
        const summaryNotTestedText = computed(() => {
            const n = notTestedCount(runSummary.value);
            if (!n) return '';
            return `这一轮未测了 ${n} 项`;
        });

        // ── 2026-11-13: 「没通过」的项也要**点名挑出来** ──
        //
        // 用户原话: 「有失败项的时候也需要这样提醒没通过, 让工人检查挑出来
        // 检查一下」⇒ 跟未测那块**同一个做法**(一整块卡片 + 列出是哪几项)。
        //
        // ⚠️ **failed 和 error 都算「没通过」** —— error 是这一项**没测成**
        // (工具缺失之类), 但它同样**没通过**, 同样要工人去查 ⇒ 一并挑出来。
        const notPassedItems = computed(() =>
            resultList.value
                .filter(r => r.status === 'failed' || r.status === 'error')
                .map(r => ({ name: r.display_name, status: r.status }))
        );
        const notPassedText = computed(() =>
            notPassedItems.value.map(x => x.name).join('、')
        );
        // ⚠️ **「没通过」这一档里其实有两种东西**(2026-11-16 复查):
        //   · failed = 设备**真的没过** ⇒ 让工人查设备(还是工位/接线);
        //   · error  = 这一项**没测成**(工具缺失/环境问题) ⇒ 查工具, 重测。
        // 以前提示词一律说「请逐项检查设备」⇒ 对「没测成」的项也说查设备
        // ⇒ 把**跟板子无关**的问题算到板子头上 ⇒ 好板子被误判不合格
        // (项目规矩: 误杀好板 > 漏判边缘板)。
        // ⇒ 两拨分开算, 提示词分开写(报告那边同款, 口径一样)。
        const notPassedFailedItems = computed(() =>
            notPassedItems.value.filter(x => x.status === 'failed')
        );
        const notPassedErrorItems = computed(() =>
            notPassedItems.value.filter(x => x.status === 'error')
        );

        // ── §10.5 本轮总耗时 ──
        //
        // 「已经过了多少秒」—— 还没结束就用本机时钟兜底, 结束了就锁死在
        // 后端记的 finished_at 上(那才是报告里印的那个数)。
        const elapsedSec = computed(() => {
            if (!runStartedAt.value) return 0;
            const end = runFinishedAt.value || clockNow.value;
            return Math.max(0, Math.floor(end - runStartedAt.value));
        });
        // 顶栏那个读秒: 「00:12:34」
        const elapsedText = computed(() => fmtHms(elapsedSec.value));
        // 总结页上的「总耗时」: 「12m34s」—— **跟报告里那个数同一个格式**。
        const totalDurationText = computed(() => {
            if (!runStartedAt.value) return '';
            const end = runFinishedAt.value || clockNow.value;
            return fmtDur(Math.max(0, end - runStartedAt.value));
        });

        // 当前向导显示的测试
        const currentTest = computed(() =>
            resultList.value[currentTestIndex.value] || null
        );
        const previousTest = computed(() => {
            if (currentTestIndex.value <= 0) return null;
            return resultList.value[currentTestIndex.value - 1] || null;
        });
        // ── 2026-11-17: **整轮的项状态带** ──
        //
        // 病根: 向导页上只有「当前项」+「上一项」+ 一根总进度条 ⇒ 一轮要跑
        // 十几分钟, 而**哪几项已经测完、结果是什么**, 全要等跑完看总结页。
        // ⇒ 加一条**紧凑的状态带**: 一行一个药丸(名称 + 状态色), 当前项高亮。
        //
        // ⚠️ **只是显示**, 不许做成能点的 —— 后端没有「跳到第 N 项」这个动作
        //   (只能「下一项」/「停止」), 做成能点的会让人以为能点。
        const wizardStrip = computed(() =>
            resultList.value.map((r, i) => ({
                name: r.name,
                display_name: r.display_name,
                status: r.status,
                is_current: i === currentTestIndex.value,
            }))
        );
        // 整轮的进度条。
        //
        // ⚠️ **以前是 `currentTestIndex / 总数`**(2026-11-16 复查): 那是
        //   「**当前是第几项**」, 不是「**做完了多少**」⇒ 两个毛病:
        //   ① 跑第 1 项时条上是 0% —— 明明已经开工了;
        //   ② 跑最后一项时条上是 (n-1)/n —— 永远到不了 100%, 跑完了还在
        //      骗人(工人会以为卡在 91%)。
        // ⇒ 改成「**已出结论的项数 + 当前项它自己报的 pct**」:
        //   每一项跑完就 +1, 当前项按 pct 慢慢长 ⇒ 条是连续的, 收尾是 100%。
        const overallProgress = computed(() => {
            const total = resultList.value.length;
            if (!total) return 0;
            let done = 0;
            let runningFrac = 0;
            for (const r of resultList.value) {
                if (r.status === 'pending') continue;
                if (r.status === 'running') {
                    const p = Number(r.pct);
                    runningFrac = Math.max(runningFrac,
                        Number.isFinite(p) ? Math.min(100, Math.max(0, p)) : 0);
                    continue;
                }
                // passed / failed / error / skipped / stopped —— 都算「这一项
                // 已经有结论了」(跳过的也是结论: 它被明确跳过了)。
                done += 1;
            }
            const pct = (done + runningFrac / 100) / total * 100;
            return Math.min(100, Math.max(0, Math.round(pct)));
        });

        // ---- 本项计时: 2026-10-23 移除 ----
        // 原来是 nowMs / startTicking / timing computed 三件套, 支撑界面上那块
        // 「本项预计 / 已过 / 剩余」方块。已按产线要求移除 —— 理由见
        // docs/需求设计.md §7.5: 方块里的秒数是按挂钟估的, 与后端报的 pct 是
        // 两套数, 并排显示时两个百分比常常对不上。
        // 页面上现存一根进度条, 数据源是 pct。
        //
        // 后端 TestCase.expected_seconds() 与 test_started.expected_sec 仍在,
        // 那是接口上的机器可读估值 (排障、接口调用方用), 与本文件无关。

        const orderedTests = computed(() => {
            const map = new Map(testList.value.map(t => [t.name, t]));
            return testOrder.value.map(name => map.get(name)).filter(Boolean);
        });

        // ========== 工具函数 ==========
        const statusText = (s) => ({
            pending: '⏳ 等待',
            running: '▶ 运行中',
            passed: '✓ 通过',
            failed: '✗ 失败',
            skipped: '⏭ 跳过',
            error: '⚠ 错误',
            stopped: '🛑 停止',
            partial: '⚠ 有未测项',
            idle: '空闲',
        }[s] || s);

        const formatTime = (ts) => {
            if (!ts) return '-';
            return new Date(ts * 1000).toLocaleString('zh-CN');
        };

        // ⚠️ 2026-11-16 复查 (E4): 历史列表里的「总耗时」**必须跟报告里
        //   的总耗时一个写法** —— 工人翻历史列表对一眼报告, 两个写法不一样
        //   他会以为其中一个是错的。
        //   报告那边是 `_fmt_dur` (server/report.py): < 60 秒 → "12.3s";
        //   ≥ 60 秒 → "1m05s"; 前端 `fmtDur` 跟它**一个字不差**
        //   (见 fmtDur 那条注释)。⇒ 这里直接复用 `fmtDur`,
        //   **不要**另写一套 ("1h5m3s" 那种)。
        const formatDuration = (start, end) => {
            if (!start || !end) return '—';
            return fmtDur(end - start);
        };

        const displayNameOf = (name) => {
            const t = testList.value.find(x => x.name === name);
            return t ? t.display_name : name;
        };

        // ========== 加载 ==========
        const loadConfig = async () => {
            const r = await fetch('/api/config');
            const data = await r.json();
            config.value = data;
            sn.value = data.sn || 'unknown';
            // §8.2 预填本轮测试人员: 后端把 config.yaml 的 report.operator
            // 一并发下来当默认值。工人可以直接改 (轮班换人), 改了才发。
            //
            // ⚠️ loadConfig() 只在挂载时调一次, goConfig() **不重载** ——
            //    所以这里预填的值不会把工人已经改好的名字冲掉。
            testerName.value = (data.report && data.report.operator) || '';
            // 盘上空间 (2026-11-13) —— **够 ⇒ null ⇒ 界面上一个字都不显示**。
            diskWarning.value = data.disk || null;
            // 「删除应用」(2026-11-13) —— **只有 deb 装出来的那一份才有**;
            //   U 盘版/开发机上后端给的是 null ⇒ 这一块**整个不渲染**。
            cleanupPlan.value = data.cleanup || null;
            // §8.2.6 上传功能有没有配地址 —— **没配 ⇒ 界面上一个字都不显示**
            // (按钮/提示/历史页那一块全部不渲染)。
            uploadConfigured.value = !!(data.upload && data.upload.configured);
            // ⚠️ **「能不能用」跟「配没配」是两回事**(2026-11-20 B12)——
            //   `usable` 是后端给的**致命问题**判据(跟它拦不拦排队是同一份
            //   清单)⇒ 两边不会打架。
            //   ⚠️ **老后端没这个字段** ⇒ 当作能用(按钮摆着, 点了照样拿到
            //   后端那句人话)⇒ 前后端版本不一致时也不会把界面弄成空的。
            uploadUsable.value = !!data.upload && data.upload.configured
                && data.upload.usable !== false;
            // ⚠️ **第一句先说「现在能不能用」**(界面规矩)⇒ 再说缺什么。
            //   ⚠️ **中性色 + 不许出现「失败」两个字** —— 上传是工具自己的
            //   事, 不是板子的锅。
            uploadConfigNote.value = (uploadConfigured.value && !uploadUsable.value)
                ? `上传现在用不了 —— 上传服务器的地址还没配对: `
                  + `${((data.upload && data.upload.blocking) || []).join('; ')}。`
                  + `报告还留在本地, 测试结果不受影响。`
                : '';
            // 历史库坏过没有 —— **前端不留这一项**(2026-11-10 用户定:
            // 界面一个字都不许提, 只在 logs/ 和文档里说)。留着它就等于
            // 给「哪天又手痒加个提示」留了个口子 ⇒ 在这儿就掐掉。
            // 要查就 curl /api/config(那儿的字段还在, 是给机器看的)。
            delete data.history_db;
            testList.value = data.tests;
            testOrder.value = data.recommended_order && data.recommended_order.length
                ? [...data.recommended_order]
                : data.tests.map(t => t.name);
            for (const t of data.tests) {
                const def = data.defaults[t.name] || {};
                tests[t.name] = { ...def };
            }
            // ⚠️ **配置加载好了没**(2026-11-24 复核): `loadConfig()` 是
            //   `tests[t.name] = {...def}` **整体覆盖** ⇒ 配置没回来之前,
            //   任何「回填勾选」的动作都会被它**冲掉** ⇒ 那个动作必须
            //   **等配置回来再做**(见 `startFullRoundFromHistory`)。
            //   ⇒ 这个标志放在**最后**: 前面那几行还没做完时, 它还该是 false。
            configLoaded.value = true;
            // 这一轮大概要跑多久(2026-11-17) —— 配置页顶上那一句。
            loadEta();
        };

        const loadDeps = async () => {
            try {
                const r = await fetch('/api/deps/check');
                depsInfo.value = await r.json();
            } catch (e) {
                console.error('deps check failed:', e);
            }
        };

        // ── 2026-11-17: **这一轮大概要跑多久** ──
        //
        // 工人手上有几十台板子 ⇒ 配完旋钮不知道要等多久 ⇒ 排不出下一批。
        // ⚠️ **数字是后端算的, 前端一个公式都不自己写** —— 每项的时长语义
        //   都不一样(eMMC/TF 的 `duration_sec` 是**每个阶段**的时长, USB 是
        //   轮数 × 单轮, CPU 是 轮数 × 单轮)⇒ 前端抄一份公式, 改配置时准
        //   漏掉一处 ⇒ 界面上写「预计 60s」而实际跑了 120s。
        // ⚠️ **算不出来的项不许编一个数糊上去** —— 后端把「算不出来」的项
        //   单列出来, 界面照实说「这几项的时长看设备」
        //   (「显示一个编出来的秒数比不显示更糟」—— server/tests/base.py)。
        const eta = ref(null);
        const etaLabel = computed(() => {
            const e = eta.value;
            if (!e || !e.count) return '';
            const secs = Number(e.total_sec) || 0;
            const time = secs >= 60
                ? Math.round(secs / 60) + ' 分钟'
                : Math.round(secs) + ' 秒';
            const unknown = (e.unknown && e.unknown.length) ? e.unknown.length : 0;
            let s = '这一轮预计约 ' + time;
            if (unknown) {
                s += '（' + e.known_count + ' 项有估值, 另 ' + unknown + ' 项的时长看设备）';
            } else {
                s += '（' + e.count + ' 项）';
            }
            return s;
        });
        const loadEta = async () => {
            // ⚠️ **必须把工人当前填的那些数发过去** —— 时长是各测试项**自己**
            //   算的(它看的是配置里的「次数 × 每轮时长」)⇒ 拿默认值去估,
            //   估的就不是他要跑的那一轮。
            const body = {};
            for (const name in tests) {
                const c = tests[name];
                if (c && c.enabled) body[name] = c;
            }
            if (!Object.keys(body).length) {
                eta.value = null;      // 一项都没选 ⇒ 没有「这一轮」可言
                return;
            }
            try {
                const r = await fetch('/api/tests/eta', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ tests: body }),
                });
                const data = await r.json().catch(() => ({}));
                eta.value = (data && typeof data.total_sec === 'number') ? data : null;
            } catch (e) {
                // 估不出来就**不显示** —— 显示一个编出来的数比不显示更糟。
                eta.value = null;
            }
        };

        // 2026-10-27: 拖拽排序和「↺ 重置顺序」一起去掉了 —— 11 项的顺序
        // 固定成后端下发的推荐顺序(§7.6), 工人拖不动也不需要复位。
        // `testOrder` 留着: 它是**这一轮的执行顺序**的唯一来源, 开始测试
        // 时原样发给后端, 后端按它跑。

        // ========== 测试运行 ==========
        const selectAll = (val) => {
            for (const name in tests) tests[name].enabled = val;
            // 勾的东西变了 ⇒ 预计时长也变了(2026-11-17)。
            loadEta();
        };

        const startTest = async () => {
            // ⚠️ **在飞的时候不许再点**(2026-11-16 复查): 以前连点两下会
            //   **开两轮**(后端第二轮把第一轮顶掉, 工人还以为在跑), 剩下
            //   那个原生 `alert` 还会打断人。⇒ 开门闩, 请求在飞就按不动。
            if (starting.value) return;
            starting.value = true;
            startError.value = '';
            try {
                await doStartTest();
            } finally {
                starting.value = false;
            }
        };

        const doStartTest = async () => {
            // 2026-11-10: 线程数夹到 **1~8**(用户: 「cpu核数控制在最低是1,
            // 最高是8」)。以前下界是 0, 而 **0 = 「自动」= 按核数 = 满核 8**
            // —— 那正是会把板子压死的那一档 ⇒ 现在 0 填不进来。
            // ⚠️ **夹完要写回框里**(不静默改) —— 否则工人看见框里是 0、这一
            //   轮实际压的是 1 核, 界面上就「对不上」了(这套系统栽过这种
            //   「界面跟报告对不上」的跟头)。
            // ⚠️ 后端也夹一道(`server/tests/cpu.py` 的 `_requested_threads`),
            //   这里只负责让**看得见的那个框**先对上; 两边的 1 和 8 是同一
            //   个数的两份拷贝(页面旋钮的 min/max ↔ 后端硬上限),
            //   `scripts/build_usb_image.sh` 那道闸门会比对它们。
            const THREADS_MIN = 1, THREADS_MAX = 8;
            for (const name in tests) {
                const cfg = tests[name];
                if (!cfg || !('threads' in cfg)) continue;
                const n = Math.round(Number(cfg.threads));
                const v = Number.isFinite(n)
                    ? Math.min(THREADS_MAX, Math.max(THREADS_MIN, n))
                    : THREADS_MIN;
                if (v !== cfg.threads) cfg.threads = v;
            }

            // §8.2 本轮测试人员姓名随请求带上; 空字符串 = 后端回落到
            // config.yaml 的 report.operator, 再没有才在报告里写「未填写」。
            const req = {
                tests: { ...tests },
                order: testOrder.value,
                tester_name: String(testerName.value || '').trim(),
            };

            const r = await fetch('/api/test/start', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(req),
            }).catch((e) => {
                // ⚠️ 2026-11-16 (E3): 网络层就失败(服务没起来 / 连接被断)
                //   时 fetch **reject** ⇒ 原来这里整个 async 函数 reject
                //   ⇒ 界面上**一个字都没有** ⇒ 工人以为按钮坏了。
                //   ⇒ 接住, 写一行字。
                startError.value = '连不上后台服务 —— ' + (e && e.message ? e.message : '网络错误')
                    + '(服务是不是正在重启? 改完再点一次「开始测试」就行)';
                return null;
            });
            if (!r) return;
            const data = await r.json().catch(() => ({}));
            if (!r.ok || !data.ok) {
                // ⚠️ **不弹原生 alert**(2026-11-16): 原生框会打断人, 连点两次
                //   就叠两个框 ⇒ 工人不知道自己刚才那下点没点着。改成界面上
                //   一行字(见 index.html 的 `.start-error`)。
                startError.value = data.error
                    || ('启动失败 (HTTP ' + r.status + ')');
                // ⚠️ §7.7「断电维修 ⇒ 必须全测」(2026-11-23)——
                //   后端把这一轮判死了(板子重启过 ⇒ 上一轮的结论作废 ⇒
                //   下一轮**必须把上一轮要跑的那几项全勾上**)。
                //   ⇒ 光说「不许开跑」不够 ⇒ **直接把缺的项勾上**,
                //     工人再点一次就能开跑(不用自己数哪几项)。
                if (data.need_full_test) {
                    const miss = Array.isArray(data.missing) ? data.missing : [];
                    for (const name of miss) {
                        if (tests[name]) tests[name].enabled = true;
                    }
                    // ⚠️ **横幅上的数字当场过期了**(2026-11-24 复核): 刚才那条
                    //   「报告 #N 要跑的 M 项已经全勾上了」—— 后端又替工人补勾了
                    //   几项(它的基准是**库里最新那一轮**, 跟工人点的那条记录
                    //   可能不是同一轮)⇒ 横幅跟实际勾选对不上, 而且跟下面那句
                    //   报错**打架**(工人不知道该信哪句)⇒ 改成**实数**。
                    if (historyRetestNote.value) {
                        const n_on = Object.keys(tests)
                            .filter(n => tests[n] && tests[n].enabled).length;
                        historyRetestNote.value = historyRetestNote.value
                            + '。另外替你补勾了 ' + miss.length
                            + ' 项(后端要求全测), 现在一共勾着 ' + n_on + ' 项';
                    }
                    // ⚠️ **说清楚「已经替你勾上了」** —— 后端那句「请把那 N 项
                    //   全勾上再开跑」是**在缺口之前**说的; 我们已经勾上了 ⇒
                    //   工人再点一次就能开跑 ⇒ 不说清楚, 他会以为还得自己找
                    //   「哪几项」, 然后发现已经全勾上了, 反而怀疑界面坏了。
                    startError.value = (data.error || '这一轮必须全测')
                        + (miss.length
                            ? ' —— 已经把缺的项给你勾上了, 直接再点一次「开始测试」就行'
                            : '');
                }
                return;
            }
            runId.value = data.run_id;
            // 盘上空间 —— **开跑这一刻再查一次**(页面加载时那份是快照;
            // 页面开着不动几小时是常事 ⇒ 到真开跑的时候可能早写满了)。
            // 够 ⇒ null ⇒ 不显示; 不够 ⇒ 挂一条提醒(**不拦**开跑)。
            diskWarning.value = data.disk || null;
            isRunning.value = true;
            logs.value = [];
            window._retesting = false;
            // ⚠️ **新一轮 ⇒ 把上一轮留下的提示清掉**(2026-11-16 复查):
            //   上一轮的「本轮异常终止 —— 结果不作数」和「报告已存到 U 盘」
            //   是**上一轮**的事, 挂在新一轮的总结页上 ⇒ 工人以为这一轮也
            //   出问题了 / 这一轮的报告已经存盘了 ⇒ 两句都是假话。
            //   (run_started 那条事件里也清一遍 —— 那条先到还是这条先到
            //    不一定, 两头都清才不会漏。)
            runError.value = '';
            usbReportNote.value = '';
            // 上一轮的「已上传到服务器」也是**上一轮**的事(2026-11-18)⇒ 清掉。
            uploadNote.value = '';
            // 上一轮的「有 N 项没存进历史库」也是上一轮的事 ⇒ 一并清掉。
            dbWriteWarn.value = [];
            // 上一轮的「时钟被校正过」也是上一轮的事(2026-11-18)⇒ 一并清掉。
            clockNote.value = '';
            // ⚠️ **上一轮的全局提示条也是上一轮的事**(2026-11-23 复核):
            //   `globalError` 挂在**所有屏的顶上**(view switch 之外)⇒ 不清的话,
            //   新一轮正在跑, 顶上却挂着上一轮那句「这一轮之后板子重启过…
            //   请重跑整轮」⇒ 工人以为**新一轮也作废**。
            //   (run_started 那条事件里也清一遍 —— 那条先到还是这条先到
            //    不一定, 两头都清才不会漏。)
            globalError.value = '';
            // 「这一轮要整轮重测」那条提醒是**配置页上**的话 ⇒ 一旦开跑,
            // 就不是配置页了 ⇒ 清掉(下一轮进配置页重新按闸门状态决定)。
            forceFullNext.value = false;
            // ⚠️ 「已经给你勾上了哪几项」那句也一样: 它是**配置页上**的话
            //   ⇒ 一旦开跑就不是配置页了 ⇒ 清掉(下一轮重新按闸门状态决定)。
            historyRetestNote.value = '';

            // 初始化 resultList - 按执行顺序 (testOrder, 恒等于后端下发的
            // 推荐顺序 §7.6; 2026-10-27 起 UI 上不可拖动)
            const enabled = testOrder.value.filter(n => tests[n] && tests[n].enabled);
            resultList.value = enabled.map(name => {
                const t = testList.value.find(x => x.name === name);
                return {
                    name,
                    display_name: t ? t.display_name : name,
                    status: 'pending',
                    pct: 0,
                    metrics: {},
                    error: null,
                };
            });

            // 切到向导视图
            currentTestIndex.value = 0;
            view.value = 'wizard';

            // ---- 补一次状态同步 (关键, 别删) ----
            //
            // 为什么必须主动拉一次, 不能光靠 WS:
            //   `POST /api/test/start` 里 runner.start() 是 `create_task` 之后
            //   **立刻 return**, 测试任务下一轮事件循环就跑起来并广播
            //   `test_started`。而上面那段建 resultList 的代码, 要等 fetch 的
            //   响应**回到浏览器**才执行。
            //   两条消息走的是**两条不同的 TCP 连接** (HTTP 响应 vs WebSocket),
            //   谁先到没有任何保证 —— 于是 test_started 有可能先到, 那时
            //   resultList 还是空的, findIndex 返回 -1, 事件被静默丢掉。
            //
            // 症状: 单项测试时唯一那条 test_started 丢了 → 屏幕不推进、pct 不
            // 更新、计时条也不出现 (它们全都挂在 test_started 上)。全测时
            // 只有第一项受影响, 后面几项事件都赶得上, 所以「全测才有进度条」。
            //
            // 这里主动查一次当前状态, 把窗口期里漏掉的事件补回来。
            await syncStatus();
        };

        // 按快照**重建**「这一轮有哪几项」的列表。
        //
        // 以前 applySnapshot 里是「往已有的 resultList 上贴」—— 可**刷新页面
        // 或 WS 断线重连时 resultList 是空的**, 贴了个寂寞: 前面已经跑完的
        // 几项一个都没恢复, 整页全是「等待」。注释里说的「刷新恢复只补了
        // 一半」, 补的就是这一半 —— 恢复的**数据**有了, 缺的是**列表本身**。
        //
        // 现在改成以快照为准重建:
        //   · 顺序取 msg.test_queue —— 这一轮**开跑时**定下的队列, 含还没跑
        //     到的那些。只靠 results 的话, 还没跑的项会整个消失, 进度条的分母
        //     也不对。
        //   · 每一项的状态/指标/耗时取 msg.results[name]
        //   · 快照里还没结果的 → pending
        // 已经在列表里的项**就地更新**而不重建 —— 保住 pct / 间隔提示这些
        // 快照里没有的瞬时值。
        const rebuildResultList = (msg) => {
            const results = msg.results || {};
            const queue = (msg.test_queue && msg.test_queue.length)
                ? msg.test_queue
                : Object.keys(results);
            if (!queue.length) return;

            const byName = new Map(resultList.value.map(r => [r.name, r]));
            const next = [];
            for (const name of queue) {
                const snap = results[name];
                const cur = byName.get(name);
                if (cur) {
                    if (snap) {
                        cur.status = snap.status || cur.status;
                        cur.metrics = snap.metrics || cur.metrics;
                        cur.error = snap.error ?? cur.error;
                        if (snap.duration_sec !== undefined) {
                            cur.duration_sec = snap.duration_sec;
                        }
                    }
                    next.push(cur);
                } else {
                    next.push({
                        name,
                        display_name: displayNameOf(name),
                        status: (snap && snap.status) || 'pending',
                        pct: 0,
                        metrics: (snap && snap.metrics) || {},
                        error: (snap && snap.error) || null,
                        duration_sec: snap ? snap.duration_sec : undefined,
                    });
                }
            }
            resultList.value = next;
        };

        // 把后端的运行快照套到界面上。
        // WS 的 `snapshot` 和启动后的补查都走这里 —— 同一套恢复逻辑, 不写两份。
        const applySnapshot = (msg) => {
            if (!msg) return;
            // 快照里带着后端自己的「现在」⇒ 对表(WS 那条路在 onmessage 里
            // 已经对过一次, 这里再对一次是为了覆盖「页面刚打开 / 刷新后
            // 主动补查」这条路 —— 那条路没有 WS 消息经过)。
            if (msg.server_now) syncServerClock(msg.server_now);
            // ⚠️ **快照必须是「当前这一轮」的** —— 晚到的旧快照会把界面
            //    拽回上一轮(2026-11-11 查出来的):
            //    工人开了**第二轮**, 第一轮的快照(排队中的 / 重连补查的)
            //    这时才到 ⇒ 界面把第二轮的进度抹掉、换成第一轮的结果 ⇒
            //    工人眼前是**上一轮**的结论 ⇒ 可能拿上一轮的「全部通过」
            //    当这一轮的结论 ⇒ **放过坏板子**。
            //
            //    判据 = **轮次号**: 轮次号是自增的 ⇒ 快照的轮次号比当前小
            //    ⇒ 它是**更早那一轮**的 ⇒ 整条丢掉(连 run_id 都不许改,
            //    免得把当前这一轮的编号也换掉)。
            //
            //    · 比当前**大** ⇒ 是**更新的一轮**(比如服务重启后接着跑)
            //      ⇒ 照常采用(顺手把 runId 更新过去);
            //    · **一样** ⇒ 就是当前这一轮 ⇒ 照常采用;
            //    · 认不出来(不是数字) ⇒ 保守起见**丢掉**。
            const snapRunId = (msg.mode === 'mini' && msg.parent_run_id)
                ? msg.parent_run_id : msg.run_id;
            if (runId.value && snapRunId && snapRunId !== runId.value) {
                const cur = Number(runId.value);
                const snap = Number(snapRunId);
                const stale = (Number.isFinite(cur) && Number.isFinite(snap))
                    ? (snap < cur) : true;
                if (stale) {
                    // 旧快照 ⇒ **整条丢掉**, 界面一个字都不改。
                    return;
                }
            }
            // ⚠️ **工人已经从这一轮走开了** ⇒ 它的收尾快照(WS 重连补推的)
            //    **不许**把界面拽回上一轮的总结页(见 leftRunId 的注释)。
            //    判据用 **父轮号**(mini-run 按父轮算), 跟上面同一个口径。
            if (leftRunId.value !== null && snapRunId
                && Number(snapRunId) === Number(leftRunId.value)) {
                return;
            }
            // mini-run 时 runId 仍指向父轮 —— 跟 run_started 的约定一致。
            // 以前这里是无条件 runId = msg.run_id, mini-run 时会跟那条约定
            // 打架(一会儿指父轮一会儿指自己), 顺手改掉。
            if (msg.run_id) {
                runId.value = (msg.mode === 'mini' && msg.parent_run_id)
                    ? msg.parent_run_id
                    : msg.run_id;
            }
            // isRunning 跟着快照走, **两个方向都要跟**。
            //
            // ⚠️ 以前只写 `if (status === 'running') isRunning = true` —— 只进
            //    不出。isRunning 的另两个出口是 `run_finished` 事件和「返回配置」,
            //    两条路**都要求 WS 活着**。于是 WS 一断, run_finished 收不到,
            //    isRunning 就永远卡在 true: 「关闭服务」按钮灰着点不了, 页面也
            //    不跳结果页 —— 同一个根因的两个症状。
            //
            //    快照说「已经跑完了」就必须能把它掰回来: 重连后服务端推的
            //    snapshot 里 status 已经是 passed/failed/stopped, 照着走就行。
            //    (status 只有 idle/running/passed/failed/stopped/error 六种)
            if (msg.status) isRunning.value = (msg.status === 'running');
            // 这一轮的身份 —— 总结页顶部要印 (§7.2)
            if (msg.sn) runSn.value = msg.sn;
            if (msg.finished_at) runFinishedAt.value = msg.finished_at;
            // §10.5 计时起点 —— 快照是**权威**: 刷新页面/WS 断线重连之后,
            // 计时照样从后端记的那个起点接着走(§7.6 同一条规矩)。
            if (msg.started_at) runStartedAt.value = msg.started_at;
            // ⚠️ **刷新页面也得把表走起来** —— run_started 事件只在开跑那一刻
            // 广播一次, 工人跑到一半按 F5, 这条事件不会再来。不在这里起表,
            // 顶栏的读秒就停在「页面刚打开那一刻」, 一直不走。
            if (msg.status === 'running') startClock();
            // 整轮异常终止的原因 (status=error)。快照里没带就不动它 ——
            // 跟 pdf_path 一个道理, 别拿一个空值把已有的原因冲掉。
            if (msg.error) runError.value = msg.error;
            // ⚠️ 2026-11-20: **恢复这一轮的 summary** —— 界面那句
            //    「这一轮未测了 N 项」(D17)是拿它算的 ⇒ 以前只在
            //    `run_finished` 那条 WS 消息里赋值 ⇒ **工人一按 F5 /
            //    一重连, 那句话就没了** ⇒ 而 D16 恰恰是要操作者
            //    「看着未测了几项」再决定传哪一份 ⇒ 刷新一下就把这个
            //    提示弄丢了, 正是它要防的事。
            //    ⚠️ **只在快照里确实带着 summary 时才覆盖** —— 空的
            //    不许把已有的冲掉(跟 pdf_path / error 一个道理)。
            if (msg.summary) runSummary.value = msg.summary;

            // 逐项结果: **以快照为准重建**(见 rebuildResultList 的注释)。
            // pct 不恢复 —— 那是瞬时值, 下一条 progress 就覆盖了, 硬塞一个
            // 陈旧数字反而会让人以为卡在某个百分比上。
            rebuildResultList(msg);

            // 当前项 (§7.6 快照恢复)。**不能漏这一步** —— 单项测试时唯一那条
            // test_started 往往早于启动接口的响应到达(两条 TCP 连接无顺序保证),
            // 少了这里, 单项测试就没有当前项、没有进度条。
            //
            // ⚠️ 这里**无条件**设索引(以前是 `if (view === 'wizard')` 才设):
            //    刷新页面时页面在配置页上, 条件不成立 → 索引留在 0 → 就算
            //    切到向导页, 显示的也是**第一项**而不是正在跑的那一项。
            if (msg.status === 'running' && msg.current_test) {
                const ri = resultList.value.findIndex(x => x.name === msg.current_test);
                if (ri >= 0) {
                    currentTestIndex.value = ri;
                    resultList.value[ri].status = 'running';
                }
            }

            if (msg.waiting_operator) {
                const w = msg.waiting_operator;
                if (w.name === 'tfcard') {
                    tfPrompt.value = { visible: true, testName: w.name, reason: w.text, error: '' };
                    // 焦点进弹窗(2026-11-17): 键盘操作的人不该停在弹窗外面。
                    focusOpenModal('tf-modal');
                } else if (w.name === 'ethernet') {
                    ethPrompt.value = { visible: true, testName: w.name, reason: w.text, error: '' };
                    focusOpenModal('eth-modal');
                }
            }

            // §8.2 报告状态。快照带 pdf_path —— 重连后才知道按钮该显示
            // 「打开 PDF 报告」还是「导出 PDF 报告」(§8.2 规定二选一)。
            //
            // ⚠️ **只在有路径时写**, 不能因为快照没带就把已有的清掉: 导出是
            //    run_finished **之后**才做的, 重连完全可能赶在导出完成之前,
            //    那时快照里 pdf_path 还是 null, 而 report_ready 事件随后才来。
            //    无脑清空会把刚出的报告按钮又变回「导出」。
            if (msg.pdf_path) {
                reportPath.value = msg.pdf_path;
                reportRunId.value = msg.run_id ?? runId.value;
            }

            // 整轮已经结束 → 直接出总结。
            // run_finished 同样是 WS 推的, 和这条 HTTP 查询不在一条连接上,
            // 短测试可能在上面那个窗口期里就把整轮跑完并把事件推完了 ——
            // 那时 resultList 还没建好, 总结页就再也不会出现。
            //
            // ⚠️ 以前这里还带一个 `resultList.length > 0` 的条件, 用来挡
            //    「从没跑过」的空总结页。现在 resultList 由快照重建, 条件改成
            //    「**这一轮真的存在**」(run_id 有值) —— 空的快照(从没跑过)
            //    照样不跳, 但跑完的轮次**一定**能跳出总结页: 哪怕 WS 断过、
            //    哪怕页面刷新过。
            const ended = msg.status && msg.status !== 'idle' && msg.status !== 'running';
            if (ended && msg.run_id) {
                // 工人正在翻历史记录时**别把他拽走** —— 那是他在主动看别的东西。
                if (view.value !== 'history') {
                    tfPrompt.value.visible = false;
                    ethPrompt.value.visible = false;
                    userStopped.value = false;
                    lastStatus.value = msg.status;
                    view.value = 'summary';
                    window._retesting = false;
                }
            } else if (msg.status === 'running' && view.value === 'main') {
                // 跑着, 而页面还停在配置页 → 把在跑的这一轮摆出来。
                // 工人刷新一下页面就以为「没在跑」是最糟的: 他会以为可以再点
                // 一次开始, 然后被后端一句「已有测试在运行」顶回来, 而界面上
                // 一个「在跑」的迹象都没有。§7.6「运行态必须能靠快照恢复」。
                view.value = 'wizard';
            }

            // ⚠️ §7.7「断电维修 ⇒ 必须全测」—— 问后端: 这一轮能不能只补测
            //   失败项(板子这一轮之后重启过 ⇒ 不能, 必须全测)。
            //   ⚠️ **每收到一份快照就问一遍** —— 板子重启之后, 服务会重连、
            //   推一份**空快照**(idle / run_id 为空)过来 ⇒ 页面还摆着上一轮
            //   的结果 ⇒ 不问的话, 那个「重测」按钮会一直摆着 ⇒
            //   工人一点就撞后端那道硬闸(虽然撞得住, 但那是事后才知道)。
            //   跑着的时候不问(那一轮还没结束, 问的是上一轮, 没意义)。
            if (!isRunning.value && runId.value) {
                refreshRetestGate(runId.value);
            }
        };

        const syncStatus = async () => {
            try {
                const r = await fetch('/api/test/status');
                applySnapshot(await r.json());
            } catch (e) {
                // 拉不到就靠 WS 推 —— 这只是补漏, 失败不该打断启动流程
                console.warn('同步测试状态失败, 交给 WS:', e);
            }
        };

        // ── 两个键 (2026-10-29): 「停止」和「下一项」 ──
        //
        // · 「停止」  = 中止**整轮**: 当前项和后面所有项都记「跳过」,
        //   收尾后直接跳到结果页;
        // · 「下一项」= 只跳**当前这一项**(记「跳过」), 接着测下一项。
        //
        // 两个都弹确认框 —— 「停止」是不可逆的(这一轮剩下的项都不测了),
        // 「下一项」虽然可逆(那一项能重测), 但按错了也白按掉一项。
        const stopTest = async () => {
            if (!confirm(
                '确定停止整轮测试?\n\n' +
                '· 当前这一项和后面所有项都会记为「跳过」(没测成)\n' +
                '· 收尾后直接跳到结果页\n' +
                '· 已经测出来的通过/失败不会被抹掉'
            )) return;
            userStopped.value = true;  // 标记用户主动停
            // ⚠️ 2026-11-16 (E3): 接住网络层的失败(见 `actionError` 那段
            //   说明)—— 原来这里 fetch 一 reject, 整个函数就 reject 了,
            //   **界面上一句话都没有**。
            const r = await fetch('/api/test/stop', { method: 'POST' }).catch((e) => {
                actionError.value = '停止请求没送到 —— ' + (e && e.message ? e.message : '网络错误')
                    + '(这一轮还在跑; 服务恢复了再点一次「停止」)';
                return null;
            });
            if (!r) return;
            const data = await r.json().catch(() => ({}));
            if (!r.ok || data.ok === false) {
                // 不弹原生框(会打断人)⇒ 界面里一行字。
                actionError.value = '停止失败: ' + (data.error || ('HTTP ' + r.status))
                    + '(这一轮还在跑; 重试一次, 或者等它自己跑完)';
            } else {
                actionError.value = '';
            }
        };

        const nextTest = async () => {
            if (!confirm(
                '跳过当前这一项, 直接测下一项?\n\n' +
                '· 当前项会记为「跳过」(没测成, 不计入通过率, 之后能重测)\n' +
                '· 后面各项照常测'
            )) return;
            const r = await fetch('/api/test/next', { method: 'POST' }).catch((e) => {
                actionError.value = '「下一项」请求没送到 —— ' + (e && e.message ? e.message : '网络错误')
                    + '(当前这一项还在跑; 服务恢复了再点一次)';
                return null;
            });
            if (!r) return;
            const data = await r.json().catch(() => ({}));
            if (!r.ok || data.ok === false) {
                actionError.value = '「下一项」失败: ' + (data.error || ('HTTP ' + r.status))
                    + '(当前这一项还在跑; 重试一次)';
            } else {
                actionError.value = '';
            }
        };

        // ========== 删除本机上的应用 (只有 deb 版有) ==========
        //
        // ⚠️ **只有 deb 装出来的那一份才可能有这一块** —— 后端在
        //    /api/config 里给 cleanup 字段; 不是 deb 安装就是 null ⇒
        //    模板的 `v-if="cleanupPlan"` 整个不渲染。
        //    (U 盘版的「应用」就是那根盘, 删不得; 开发机上代码删了就
        //     干活不了了 —— 两种形态都不许有这个按钮。)
        const cleanupPlan = ref(null);
        // idle | running | done
        const cleanupState = ref('idle');
        const cleanupReportsDir = ref('');
        const cleanupLogPath = ref('');
        // ⚠️ **没有输入框、没有确认词** —— 弹窗上就两个按钮:
        //    「确认删除」/「取消」(2026-11-13 用户原话: 「不用额外输入文字,
        //    太费时间了」)⇒ 打字确认那一整套撤了。
        const cleanupPrompt = ref({
            visible: false, error: '', busy: false,
            // ⚠️ **「检查过了吗」**(2026-11-16 复查): 以前检查失败之后
            //   `finally { busy = false }` ⇒ 按钮**恢复可点** ⇒ 工人明明
            //   看到「检查没过」, 却还能点「确认删除」⇒ 文档里写着「检查没过
            //   按钮按不动」, 实现里不是这样。
            // ⇒ 单独一个 `ready` 标志: **只有检查真的过了**才让它可点。
            ready: false,
            reports_dir: '',
        });

        const openCleanup = async () => {
            cleanupPrompt.value = {
                visible: true,
                error: '', busy: true, ready: false,
                reports_dir: cleanupPlan.value ? cleanupPlan.value.reports_dir : '',
            };
            // 焦点进弹窗(2026-11-17): 这个弹窗里两个键是「确认删除」
            // 和「取消」⇒ 焦点停在外面 = 盲按一下就删了。
            focusOpenModal('cleanup-modal');
            // ⚠️ **先检查后动手** —— 提权通不通、脚本在不在, 都在动手之前
            //    查出来, 变成一句人话; 等删到一半才发现就没意义了。
            try {
                const r = await fetch('/api/cleanup/check', {
                    method: 'POST',
                    headers: { 'X-Aging-Cleanup': '1' },
                });
                const data = await r.json().catch(() => ({}));
                if (!r.ok || !data.ok) {
                    cleanupPrompt.value.error =
                        (data.detail || data.message) || ('检查没过 (HTTP ' + r.status + ')');
                } else if (data.plan) {
                    cleanupPlan.value = data.plan;
                    cleanupPrompt.value.reports_dir = data.plan.reports_dir || '';
                    cleanupPrompt.value.ready = true;   // ← 检查过了, 才让动手
                } else {
                    cleanupPrompt.value.error = '检查没过 (后端没给删除计划)';
                }
            } catch (e) {
                cleanupPrompt.value.error = '没能连上后端: ' + e;
            } finally {
                cleanupPrompt.value.busy = false;
            }
        };

        const cancelCleanup = () => {
            cleanupPrompt.value.visible = false;
        };

        const confirmCleanup = async () => {
            // ⚠️ **检查没过 ⇒ 不许动手**(2026-11-16): 按钮是禁用的, 但这里
            //   再挡一道 —— 万一按钮的禁用表达式哪天改坏了, 这一行还在。
            if (!cleanupPrompt.value.ready) return;
            cleanupPrompt.value.busy = true;
            cleanupPrompt.value.error = '';
            try {
                const r = await fetch('/api/cleanup/start', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-Aging-Cleanup': '1',
                    },
                    body: JSON.stringify({ confirm: true }),
                });
                const data = await r.json().catch(() => ({}));
                if (!r.ok || !data.ok) {
                    cleanupPrompt.value.error =
                        (data.detail || data.message) || ('HTTP ' + r.status);
                    cleanupPrompt.value.busy = false;
                    return;
                }
                cleanupReportsDir.value = data.reports_dir || '';
                cleanupLogPath.value = data.log_path || '';
                cleanupPrompt.value.visible = false;
                cleanupState.value = 'running';
                waitForGone();
            } catch (e) {
                cleanupPrompt.value.error = '没能把删除请求发出去: ' + e;
                cleanupPrompt.value.busy = false;
            }
        };

        // 服务停了 ⇒ 这个页面随即失效 ⇒ 靠「后端不再应答」判断做完。
        const waitForGone = async () => {
            for (let i = 0; i < 600; i++) {
                await new Promise(r => setTimeout(r, 1000));
                try {
                    await fetch('/api/health', { cache: 'no-store' });
                } catch (e) {
                    cleanupState.value = 'done';
                    return;
                }
            }
        };

        // ========== 关闭服务 ==========
        // 工人 / 非专业用户不会去敲 `bash start.sh stop` —— 界面上必须有
        // 一个能关服务的按钮, 否则服务一直占着 8000 端口, 下次点桌面图标
        // 就打不开。
        const shuttingDown = ref(false);
        const shutdownService = async () => {
            if (isRunning.value) {
                // ⚠️ 2026-11-17: 原生 alert → **界面里的一行字**(全局提示条)。
                //   原生框会打断人, 连点两次就叠两个框 ⇒ 工人不知道自己刚才
                //   那下点没点着(见 globalError 那段说明)。
                globalError.value = '测试正在运行, 请先点「停止」, 等测试结束后再关闭服务。';
                return;
            }
            if (!confirm(
                '确定关闭服务?\n\n' +
                '· 服务会立刻退出, 本页面随之失效, 之后可以关掉浏览器了\n' +
                '· 本次测试结果已保存, 重启后仍可在「历史记录」里查看\n' +
                '· 要再测, 双击桌面「工厂老化测试」图标即可重新启动'
            )) return;
            shuttingDown.value = true;
            try {
                const r = await fetch('/api/shutdown', { method: 'POST' });
                if (!r.ok) {
                    const data = await r.json().catch(() => ({}));
                    shuttingDown.value = false;
                    // ⚠️ 2026-11-17: 原生 alert → 全局提示条(理由同 globalError)。
                    globalError.value = '关闭服务失败: '
                        + (data.detail || ('HTTP ' + r.status))
                        + '(服务还在跑, 可以再点一次「关闭服务」)';
                }
            } catch (e) {
                // fetch 抛异常说明连接断了 = 服务大概率已经退了, 就算成功,
                // 保持 shuttingDown 让用户看到告别页而不是一条红色报错。
            }
        };

        // 向导 → 总结 / 重测
        const goConfig = () => {
            // ⚠️ **上一轮的报错不许挂到下一轮**(2026-11-24 复核):
            //   `startError` 原来只在「下一次点开始测试」时清 ⇒ 工人从历史页
            //   回配置页, 上一轮开跑失败那句还摆在新的勾选下面 ⇒ 看着像
            //   **这一轮**起不来。那块还没有关闭按钮 ⇒ 工人只能干瞪眼。
            startError.value = '';
            // 跑测期间**不许**回配置页 —— §7.1 的状态机里本来就没有
            // 「运行中 → 配置」这条转移。
            //
            // 以前这一下把 resultList 整个清空, 后端却照跑不误: 等
            // run_finished 到达时, 总结页就是一张「✅ 整体通过 / 0 通过 /
            // 0 失败 / 0 跳过」的空页 —— 工人会以为机器一项都没测。
            // 按钮已经 disable 了, 这里再挡一道(按钮 disable 只挡点击,
            // 挡不住代码里别处调 goConfig)。
            if (isRunning.value) return;
            // ⚠️ 记住「我们是从哪一轮走开的」—— 这一轮**后来才到的**快照
            //    (WS 重连补推的)不许再把工人拽回它的总结页(见 leftRunId)。
            if (runId.value !== null && runId.value !== undefined) {
                leftRunId.value = runId.value;
            }
            view.value = 'main';
            isRunning.value = false;
            resultList.value = [];
            logs.value = [];
            tfPrompt.value.visible = false;
            ethPrompt.value.visible = false;
            lastStatus.value = '';
            // 离开历史页时把展开的详情收掉 —— 回来时列表是新的, 留着旧的
            // 展开位会让人以为那条记录还在原地。
            expandedId.value = null;
            historyDetail.value = null;
            // ⚠️ **上一轮的闸门状态跟下一轮无关**(2026-11-23 复核):
            //   `retestBlocked` 不清的话, 工人从被拦下的那一轮回配置页,
            //   闸门还挂着 true ⇒ 那个「🔂 重测」按钮(在总结页)一直藏着,
            //   而**新一轮**跑完后的总结页上, 按钮也出不来 ⇒ 新一轮明明
            //   可以补测, 却点不着。
            //
            //   ⚠️ **先把「刚才是不是被拦着」记下来再清** —— `retestBlocked`
            //   是从 `retestGate` 算出来的, 一清就永远是 false 了。
            const wasRetestBlocked = retestBlocked.value;
            retestGate.value = null;
            // ⚠️ **闸门判死的那一轮 ⇒ 进配置页时把所有项勾上**(必须全测,
            //   见上面 `forceFullNext` 的说明)。只勾上、不提醒, 工人会以为
            //   「怎么突然全勾上了」⇒ 配一行字说明为什么。
            if (wasRetestBlocked) {
                forceFullNext.value = true;
                for (const name in tests) {
                    if (tests[name]) tests[name].enabled = true;
                }
                loadEta();
            }
        };
        const goHistory = async () => {
            view.value = 'history';
            expandedId.value = null;
            historyDetail.value = null;
            // 等列表真的拉回来再返回 —— 之前是「发射后不管」, 调用方没法知道
            // 什么时候能看。测试里要「进历史页 → 立刻点某一行」, 不等的话
            // 那时列表还是空的, 点的根本不是屏幕上那一行。
            await loadHistory();
        };

        // ========== 重测没测成的项 (§7.7) ==========
        //
        // ⚠️ **只剩总结页这一条路**(2026-11-23 用户定的: 历史记录里的重测
        //   撤掉)⇒ 目标**永远是当前这一轮** ⇒ 合并回的就是这一轮,
        //   那一份报告也跟着更新。
        //
        // **重测哪些项**: failed + error + skipped + stopped(见上面
        // retestableItemNames)。跳过、没跑到的那几项也是**没测成**(没接显示器 /
        // 没插网线 / 卡槽是空的 / 中途停了) —— 补上料、补上环境之后就该能重测,
        // 所以跟失败项走同一个入口。
        //
        // ⚠️ **能不能重测, 由后端说了算**(断电维修 ⇒ 必须全测):
        //   `server/retest_gate.py` ⇒ 按钮该不该出现见 `retestBlocked`,
        //   真开跑时后端那道硬闸还会再拦一次(见下面的 need_full_test)。
        //
        // ⚠️ **历史页那个入口撤了** ⇒ 现在只有**总结页**这一条路 ⇒
        //   「铺结果列表」那一步也不需要了(那是历史页的空列表要填)。
        const retestRun = async (targetRunId, names, sourceLabel) => {
            if (!targetRunId || !names || !names.length) {
                // ⚠️ 2026-11-23 复核: 以前这里是**静默 return** ⇒ 工人点了
                //   按钮**什么都没发生**(快照没带 run_id 的时候就会这样)
                //   ⇒ 他只会以为按钮坏了。⇒ 说一句人话。
                globalError.value = '这一轮没法只补测几项(没找到这一轮的编号或没挑出项)'
                    + '—— 请重跑整轮(全测)';
                return;
            }
            // runner 是**单例** —— 一次只能跑一轮。别的测试正跑着的时候不能
            // 插队重测: 那会把正在跑的那一轮的状态搅乱(当前项、结果、日志
            // 全是同一份)。
            if (isRunning.value) {
                // ⚠️ 2026-11-17: 原生 alert → 全局提示条。
                globalError.value = '当前有测试在运行, 结束后才能重测。';
                return;
            }
            // ⚠️ **已经知道这一轮不能只补测 ⇒ 别再弹确认框**(2026-11-23 复核):
            //   确认框里那句话说「结果会合并回这一轮, 并更新那一份报告」——
            //   要是后端随后判死(板子重启过), 工人**白点一次**还**被告知了
            //   一件不会发生的事**。⇒ 先看闸门, 拦着就直接说人话, 不弹框。
            //   (真拦人的地方还是后端那道硬闸 —— 这只是不让人白点。)
            if (retestBlocked.value) {
                globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';
                return;
            }
            if (!confirm(
                `将重新测试 ${names.length} 项(失败/出错/跳过/没跑到):\n${names.join(', ')}\n\n` +
                `结果会合并回${sourceLabel}, 并更新那一份报告。\n继续?`
            )) {
                return;
            }
            isRunning.value = true;
            window._retesting = true;
            // ⚠️ 2026-11-23: **先把「原来长什么样」记下来** ——
            //   后端那道闸门(断电维修 ⇒ 必须全测)可能在**开跑之前**就把这一轮
            //   判死 ⇒ 那时下面已经把好几项翻成「等待」了 ⇒ 界面会停在
            //   向导页、那几项一直显示「等待」, 可实际上**一项都没跑**。
            //   ⇒ 失败时按这份快照**原样还原**(状态/进度/数据/原因),
            //     再回到总结页 —— 工人看到的得是「这一轮没动过」。
            const prevState = names.map(name => {
                const r = resultList.value.find(x => x.name === name);
                return r ? {
                    row: r,
                    status: r.status,
                    pct: r.pct,
                    metrics: r.metrics,
                    error: r.error,
                } : null;
            });
            const restorePrev = () => {
                for (const p of prevState) {
                    if (!p) continue;
                    p.row.status = p.status;
                    p.row.pct = p.pct;
                    p.row.metrics = p.metrics;
                    p.row.error = p.error;
                }
            };
            for (const name of names) {
                const r = resultList.value.find(x => x.name === name);
                if (r) {
                    r.status = 'pending';
                    r.pct = 0;
                    r.metrics = {};
                    r.error = null;
                }
            }
            // 切回 wizard 显示重测过程
            const firstRetestIdx = resultList.value.findIndex(x => names.includes(x.name));
            const prevView = view.value;
            const prevIdx = currentTestIndex.value;
            if (firstRetestIdx >= 0) {
                currentTestIndex.value = firstRetestIdx;
                view.value = 'wizard';
            }
            try {
                const resp = await fetch('/api/test/retest', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ run_id: targetRunId, test_names: names }),
                });
                const data = await resp.json();
                if (!data.ok) {
                    // ⚠️ 2026-11-17: 原生 alert → 全局提示条。
                    if (data.need_full_test) {
                        // §7.7「断电维修 ⇒ 必须全测」—— 后端把这一轮判死了
                        // (板子重启过 ⇒ 环境变了 ⇒ 补测失败项不算数)⇒
                        // ① 把闸门状态记下来 ⇒ 那个按钮**自己藏起来**,
                        //    旁边摆一句「请重跑整轮」;
                        // ② 提示条里说一句**短话** —— 详细那句(为什么)由
                        //    总结页上那块提示块摆(两处摆同一段话 = 同一句
                        //    话在屏上出现两遍, 「下一步」也说两遍)。
                        retestGate.value = {
                            allowed: false,
                            reason: data.error || data.detail || '',
                            reason_code: data.reason_code || '',
                        };
                        globalError.value = '这一轮现在不能只补测几项, 请重跑整轮(全测)';
                    } else {
                        // ⚠️ **`data.detail` 也要读**(2026-11-23 复核):
                        //   后端那道「只允许从本机操作」的闸抛的是
                        //   `HTTPException` ⇒ 响应体是 `{"detail": "..."}`
                        //   ⇒ 以前只读 `data.error` ⇒ 读到 undefined ⇒ 屏幕上
                        //   出现「后端没说明原因」, 后端那句人话**整个丢了**。
                        globalError.value = '重测启动失败: '
                            + (data.detail || data.error || '后端没说明原因');
                    }
                    isRunning.value = false;
                    window._retesting = false;
                    // ⚠️ 2026-11-23: 后端拒了 ⇒ **这一轮没动过** ⇒ 把那几项
                    //   还原回原来的样子, 并回到总结页(那儿摆着闸门的解释)。
                    restorePrev();
                    currentTestIndex.value = prevIdx;
                    view.value = prevView;
                } else if (data.dropped_tests && data.dropped_tests.length) {
                    // 注册表里已经没了的项(后来被删掉的测试项)没法重测 ——
                    // 说出来, 别让工人以为「说好的 3 项怎么只测了 2 项」。
                    // ⚠️ 2026-11-17: 原生 alert → 全局提示条(这不是错误, 是
                    //   一条**说明** ⇒ 措辞里说清楚「本次跳过的是哪几项」)。
                    globalError.value = `以下测试项已不在册, 本次跳过: ${data.dropped_tests.join(', ')}`;
                } else if (data.not_retestable && data.not_retestable.length) {
                    // ⚠️ 2026-11-23 复核: 后端**自己**核了一遍「哪些项可以补测」
                    //   (父轮里已经 passed 的项 ⇒ 过了就不重测)。前端那份
                    //   `retestableItemNames` 只是给工人看的, 后端才是闸门 ⇒
                    //   两边可能对不上(比如这一轮的结果跟库里的父轮不一致)。
                    //   ⇒ 后端**少测了**哪几项, 说出来 —— 别让工人以为
                    //   「我点了 3 项怎么只测了 1 项」。
                    globalError.value = `以下项这一轮已经过了(不用重测), 本次没跑: ${data.not_retestable.join(', ')}`;
                }
            } catch (e) {
                // ⚠️ 2026-11-17: 原生 alert → 全局提示条。
                globalError.value = '重测请求没发出去: ' + (e && e.message ? e.message : '网络错误')
                    + '(这一轮还没开始, 服务恢复了再点一次)';
                isRunning.value = false;
                window._retesting = false;
                // ⚠️ 2026-11-23: 请求没发出去 ⇒ 后端压根没收到 ⇒ 这一轮
                //   同样**没动过** ⇒ 一样还原回原来的样子 + 回到总结页。
                restorePrev();
                currentTestIndex.value = prevIdx;
                view.value = prevView;
            }
        };

        // 总结页的「重测没测成的项」—— 目标就是当前这一轮
        const retestNotPassed = async () => {
            await retestRun(runId.value, retestableItemNames.value, '这一轮');
        };

        // ========== 历史页: 「重新测试这一轮」(全测) ==========
        //
        // ⚠️ **用户定的口径**(2026-11-23 第二句): 「历史界面**不允许任何
        //   情况下**的只测异常项, **只能全部重新测试**」。
        // ⇒ 历史页**没有**「只补测失败 / 未测项」的入口(那条当天就撤了);
        //   历史页给的是**重跑整轮** —— 把**这一轮要跑的那几项**全勾上,
        //   点「开始测试」就整轮重跑, **原来「过了」的那几项也重跑一遍**。
        //   (断电维修过的板子尤其要这样: 修之前的结论早就作废了。)
        //
        // ⚠️ **为什么不去历史页就开跑**: 去**配置页**, 工人能看见要跑哪几项、
        //   能改 ⇒ 不会「点一下就跑了半天」还不知道跑了什么。
        //
        // ⚠️ **为什么不是把注册表里所有项都勾上**: 「全部」= **这一轮要跑的
        //   那几项**(跟 §7.7.7「断电维修 ⇒ 必须全测」的基准**同一个**)。
        //   注册表里有的项不一定适用于这台板子(比如没有 HDMI 口的那台)
        //   ⇒ 全勾上会把不适用的项也跑一遍。
        const startFullRoundFromHistory = async () => {
            const d = historyDetail.value;
            if (!d || !d.id) {
                // ⚠️ **不许静默返回**(§7.7.6 第 9 条): 点了没反应比报错
                //   更让人怀疑按钮坏了。
                globalError.value = '先点开一条历史记录 —— 再点「重新测试这一轮」';
                return;
            }
            // ⚠️ **配置还没回来就点 ⇒ 刚勾上的项会被整个冲掉**(2026-11-24 复核):
            //   `loadConfig()` 是 `tests[t.name] = {...def}` **整体覆盖**,
            //   而它在首屏渲染**之后**才回来 ⇒ 工人手快 / 板子慢, 先点了
            //   这个按钮 ⇒ 勾上的几项被 yaml 默认值替换(默认只有 cpu)⇒
            //   横幅还说「N 项已经全勾上了」, 而「开始测试」只跑得起来一项
            //   ⇒ 一次「整轮重跑」只跑一项 ⇒ **假通过**。
            //   ⇒ 先把配置等回来, 再回填勾选。
            if (!configLoaded.value) {
                await loadConfig();
                if (!configLoaded.value) {
                    globalError.value = '配置还没加载好 —— 请稍等一下再点「重新测试这一轮」';
                    return;
                }
            }
            const plan = (d.config || {}).tests || {};
            // ⚠️ **这一轮要跑哪些项, 要跟库里自己的口径一样**(2026-11-24 复核):
            //   `server/db.py` 里的 `planned_names` = **enabled 或这一项实际
            //   跑过** —— 因为**老记录压根没有 enabled 旗标**(那时候按
            //   `cfg.get("enabled", False)` 判)⇒ 只认 enabled ⇒ 一条明明写着
            //   「通过 / 已测 8/8」的老记录, 计划集算出来是**空** ⇒ 那个唯一
            //   的「整轮重跑」入口对老记录**直接不work**。
            const ran = new Set(((d.results || []) || [])
                .map(r => r && r.test_name).filter(Boolean));
            const names = [];
            for (const n in plan) {
                const c = plan[n];
                const on = (c && typeof c === 'object') ? !!c.enabled : !!c;
                if (on || ran.has(n)) names.push(n);
            }
            for (const n of ran) {
                if (names.indexOf(n) < 0) names.push(n);
            }
            if (!names.length) {
                // ⚠️ **不许带方位词**(界面规矩: 消息里不写「上面的 / 回配置页」)
                //   —— 这句话就摆在他眼前, 而他可能**已经**在配置页上了。
                globalError.value = '这一轮没有记录要跑的项 —— 请自己选要测哪几项';
                return;
            }
            // ⚠️ **一项都勾不上时, 别把工人原来的勾选也清了**(2026-11-24 复核):
            //   这一轮要的项**全都不在册了**(注册表里删掉了)⇒ 说人话 + 什么
            //   都别动 —— 免得他一进配置页发现自己的勾选被清空了。
            const applicable = names.filter(n => tests[n]);
            if (!applicable.length) {
                globalError.value = '那一轮要的项现在都不在册了 —— 请自己选要测哪几项';
                return;
            }
            // 回配置页。⚠️ **走 goConfig()**: 它管着「跑测期间不许回配置页」
            //   这条规矩, 也把闸门状态清干净(上一轮的话不许挂到下一轮头上)。
            goConfig();
            if (view.value !== 'main') {
                // goConfig() 在「正在跑」的时候直接返回 ⇒ 界面还在历史页。
                globalError.value = '当前有测试在跑 —— 等它跑完再重测';
                return;
            }
            // ⚠️ **闸门判死的那一轮 ⇒ goConfig() 会把**所有项**都勾上**
            //   (`forceFullNext`)⇒ 那不是我们要的(我们要的是**这一轮**那
            //   几项)⇒ 把它撤掉, 免得横幅跟实际勾选对不上。
            forceFullNext.value = false;
            // 先全取消, 再把**这一轮要跑的那几项**勾上 ⇒ 重跑的是**这一轮**
            // (全部), **不是**只补测其中没过的那几项(历史页不许只测异常项)。
            for (const n in tests) {
                if (tests[n]) tests[n].enabled = false;
            }
            let n_ok = 0;
            const missing = [];
            for (const n of names) {
                if (!tests[n]) { missing.push(n); continue; }
                // ⚠️ **旋钮值也要按那一轮回填**(2026-11-24 复核, 严重):
                //   原来只把 `enabled` 设成 true, 其余(CPU 核数 / 时长 / 次数)
                //   **一个不碰** ⇒ 工人点完按钮回到配置页, 看见的是
                //   「CPU 4 核 60 秒」而不是那一轮真正跑过的强度 ⇒ 一轮在
                //   8 核 / 300 秒下失败的板子, 用 4 核 / 60 秒「重跑」就通过
                //   ⇒ **假通过**(正是这条政策要防的那类事)。
                //   ⇒ 把那一轮**存下来的旋钮值原样写回**。
                const c = plan[n];
                if (c && typeof c === 'object') {
                    const keep = tests[n];
                    for (const k in c) {
                        if (k !== 'enabled') keep[k] = c[k];
                    }
                }
                tests[n].enabled = true;
                n_ok++;
            }
            // 原来「过了」的那几项**也勾上了** —— 这正是「全部重新测试」。
            // (上面已经保证**至少有一项勾得上** ⇒ 这里 `n_ok >= 1` ⇒ 不会写出
            //  「0 项已经全勾上了」那种叫工人点按不动的按钮的话。)
            // ⚠️ **编号用「报告 #N」**(界面别处就是这么叫的)—— 数据库 id 跨
            //   板子、跨补测轮递增, 「第 42 轮」会让人以为「第 42 次测试」。
            const snNote = (d.sn && !snUnknown.value && d.sn !== sn.value)
                ? '。注意: 这条记录是另一台板子(SN ' + d.sn + ')的'
                : '';
            historyRetestNote.value = '报告 #' + d.id + ' 要跑的 ' + n_ok
                + ' 项已经全勾上了 —— 点「开始测试」就是重跑整轮'
                + '(原来过了的那几项也重跑一遍; 这里不补测、不只测没过的那几项)'
                + '。这一轮的旋钮值(CPU 核数 / 时长 / 次数)也按那一轮填回去了'
                + '(不按现在的默认值跑)'
                + '。会新开一轮(历史里会多一条新记录), 原来那条 #' + d.id
                + ' 的结论不会被改'
                + (missing.length
                    ? '。有 ' + missing.length + ' 项现在不在册了(测不了): '
                      + missing.join('、')
                    : '')
                + snNote;
            loadEta();
        };

        // ⚠️ **历史页那个「重测」入口已经撤掉了**(2026-11-23 用户定的):
        //   「现在我想把历史记录里面的重测去掉」。
        //   病根: 补测**只跑失败项 + 没测到的项** ⇒ 原来「过了」的那几项
        //   **不会再跑一遍**。而历史记录里的那一轮往往是**上一轮**——
        //   板子在这中间**断电修过 / 拆过 / 换过件**太正常了 ⇒
        //   补测完那份报告会写成「全部通过」⇒ **把一块状态未知的板子当成合格的**。
        //   ⇒ 补测只留在**本轮结束之后**; 板子重启过 ⇒ **必须全测**
        //     (`server/retest_gate.py` 判, 界面只负责把话摆出来)。

        const ENV_REASON_TEXT = {
            unplugged: '未插网线 —— PHY 层无链路 (ethtool Link detected: no)',
            no_ip: 'DHCP 与静态兜底均取不到 IP —— 工位网络环境不具备条件',
            no_egress: '链路与 DHCP 正常, 但网关/DNS/公网全不通 —— 上游网络问题',
            // ⚠️ 2026-11-16 (B7): 走的是静态兜底 —— 兜底只加地址不设路由,
            //    且地址可能跟工位网段不搭界 ⇒ ping 不通是必然, 不是板子的锅。
            static_no_egress: '静态兜底已配上, 但网关/DNS/公网全不通 —— 兜底方式本身的毛病, 不等于板子不合格',
            // ⚠️ 2026-11-16 (B4): 起跑前就超温 ⇒ 压根没加压 ⇒ 测不出散热能力。
            start_temp_over_abort: 'CPU 起跑前就已经超温 —— 压根没加压, 测不出散热能力(不等于板子不合格)',
            // ⚠️ 2026-11-16 (B5): 探测工具自己崩了 ⇒ 判不了前置条件。
            precheck_unknown: 'GPU 前置探测工具自己崩了 —— 这一项判不了(不等于板子不合格)',
            // ⚠️ 2026-11-16 (B8): 扫描失败要先归因 —— 环境占着射频不算板子不合格。
            scan_busy: '有人正占着这块射频(NetworkManager 或别的进程在扫) —— 工位/环境的事',
            scan_timeout: 'WiFi 扫描超时 —— 工位射频忙或驱动慢, 这一项没测成',
            nm_managed_scan: '这个接口由 NetworkManager 托管 —— 扫描由它说了算, 失败多半不是板子的锅',
            no_card: '未检测到 TF 卡 —— 卡槽是空的',
            no_ap: '未扫描到任何 WiFi 热点 —— 环境无 AP',
            dhcp_failed: 'WiFi 关联成功但 DHCP 未拿到地址 —— 地址池耗尽或 AP 侧限制',
            no_route: '关联成功但无默认路由 —— 网络配置异常',
            aborted_by_user: '工人中止了整轮测试 —— 本项未执行',
            skipped_by_user: '工人跳过此项, 直接测了下一项',
        };
        const envReasonText = (code) => ENV_REASON_TEXT[code] || code;

        // 跳过原因**分两类**(2026-10-29): 「环境原因」(料没到位/工位环境不行)
        // 和「用户主动」(按了「停止」/「下一项」)—— 提示语不能混, 否则工人
        // 看到「建议处理工位环境」会去查网线, 而实际上是他自己按的按钮。
        const SKIP_REASON_LABEL = {
            aborted_by_user: '用户中止整轮',
            skipped_by_user: '用户跳过此项',
        };
        // ⚠️ 2026-11-16 (B4/B5/B7/B8): 新增的几条跳过原因, 归因**不是**
        //   「工位环境」就是「我们自己没测成」⇒ 一律说「建议处理工位环境」
        //   会把工人引到错的方向(比如 B4 让工人去查散热, 而实际上是我们
        //   3 秒前刚烤完这块板子)。
        const SKIP_REASON_LABEL_EXTRA = {
            start_temp_over_abort: '这一项没测成',
            precheck_unknown: '这一项没测成',
            static_no_egress: '环境原因跳过',
            scan_busy: '环境原因跳过',
            scan_timeout: '环境原因跳过',
            nm_managed_scan: '环境原因跳过',
        };
        const SKIP_REASON_NOTE_EXTRA = {
            start_temp_over_abort: '不计入通过率 —— 让板子凉透(冷板大约 45℃)后重测这一项',
            precheck_unknown: '不计入通过率 —— 重测这一项(探测工具自己崩了, 不是板子不合格)',
        };
        const skipReasonLabel = (code) => SKIP_REASON_LABEL[code]
            || SKIP_REASON_LABEL_EXTRA[code] || '环境原因跳过';
        const skipReasonNote = (code) => SKIP_REASON_LABEL[code]
            ? '不计入通过率, 需要的话可以重测这一项'
            : (SKIP_REASON_NOTE_EXTRA[code]
               || '不计入通过率, 建议处理工位环境后复测');

        // 指标值怎么显示在界面上。
        //
        // ⚠️ **列表型的指标不能把 JSON 糊在界面上** —— Vue 默认把数组渲染成
        // `JSON.stringify(v, null, 2)`, 十几行缩进 JSON 挤在一个小方块里,
        // 工人既看不清、也没法一眼比分数。`rounds_detail`(每轮一条明细)就是
        // 这种形状: 这里压成**一行摘要**(几条 + 分数), 完整明细在报告(PDF)
        // 里有一张每轮一行的子表(§8.2.2)。
        //
        // 只动**显示**, 不动数据 —— 少一个字段、或者把值算错, 那都是
        // §9.3 点名的最危险失效模式(静默的「通过」)。
        const fmtMetricValue = (v) => {
            if (typeof v === 'number') return v.toFixed(1);
            if (Array.isArray(v)) {
                if (!v.length) return '0 条';
                const rows = v.filter((x) => x && typeof x === 'object' && !Array.isArray(x));
                if (rows.length !== v.length) return v.length + ' 项';
                const scores = rows.map((x) => x.score)
                    .filter((x) => typeof x === 'number');
                const head = rows.length + ' 条';
                if (!scores.length) return head;
                return head + ' · 分数 ' + scores.map((s) => Math.round(s)).join(' / ');
            }
            if (v && typeof v === 'object') {
                const kv = Object.entries(v).map(([k, x]) => k + '=' + x);
                return kv.length ? kv.join(' ') : '{}';
            }
            return v;
        };

        // ========== 交互 prompt (TF 卡 / 网口) ==========
        // 两者同构: 工人处理完物理动作后二选一 —— 重测该项 / 跳过该项。
        //
        // ⚠️ 这里**不做任何界面跳转**, 只把决定告诉后端。
        //    画面由后端下一条 `test_started` 决定:
        //      · 选「已插好」→ 后端原地重跑同一项 → 又发一次同名 test_started
        //        → 索引不变, 屏幕停在原地, 正是想要的
        //      · 选「跳过」  → 后端立刻开下一项 → test_started(下一项)
        //        → 屏幕跟着切过去
        //    以前这里是 setTimeout(advanceTest, 500) 自己在前端推索引, 而后端
        //    同时也在往下跑 —— 两套进度各走各的, 于是「跳过 TF 卡」看到的却是
        //    USB 的界面 (HDMI 已经在前 5 秒里跑完了), 日志和画面对不上。
        const answerOperator = async (decision) => {
            // ⚠️ 2026-11-17: **弹窗不再一上来就收掉**。
            //   病根: 原来先把弹窗藏了再去发请求 ⇒ 请求失败(网络层)时, 弹窗
            //   已经没了, 工人既看不到「刚才那下没生效」, 也**没法再点一次**
            //   (而后端还在等他 ⇒ 整轮就这么挂着)。
            // ⇒ 现在按「失败在哪儿」分开处理:
            //   · 请求**没送到**(网络层失败) ⇒ 后端还在等 ⇒ **弹窗留着**,
            //     在弹窗里写明原因, 工人再点一次就行;
            //   · 后端说「不在等」(超时自动往下走了) ⇒ 流程已经往前了 ⇒
            //     弹窗收掉, 改用**全局提示条**说一句(留着弹窗会挡住画面)。
            try {
                const resp = await fetch('/api/test/operator', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ decision: decision }),
                });
                const data = await resp.json();
                if (!data.ok) {
                    tfPrompt.value.visible = false;
                    ethPrompt.value.visible = false;
                    // 后端不在等待 (超时自动往下走了, 或页面刷新丢了一次点击)。
                    // 这不是致命错误 —— 界面会在下一条 test_started 时自己对上,
                    // 但要让工人知道刚才那一下没生效, 别以为按了没用。
                    // ⚠️ 2026-11-17: 原生 alert → 全局提示条。
                    globalError.value = '刚才那一下没生效(后端已经不在等这个操作了): '
                        + (data.error || '未知原因');
                } else {
                    tfPrompt.value.visible = false;
                    ethPrompt.value.visible = false;
                    tfPrompt.value.error = '';
                    ethPrompt.value.error = '';
                }
            } catch (e) {
                // ⚠️ 2026-11-17: **弹窗留着** —— 后端还在等, 工人再点一次即可。
                const msg = '操作没送到后台服务 —— '
                    + (e && e.message ? e.message : '网络错误')
                    + '(后端还在等, 请再点一次)';
                if (tfPrompt.value.visible) {
                    tfPrompt.value.error = msg;
                } else if (ethPrompt.value.visible) {
                    ethPrompt.value.error = msg;
                } else {
                    globalError.value = msg;
                }
            }
        };

        const tfInserted = () => answerOperator('retest');
        const tfSkip = () => answerOperator('skip');
        const ethPlugged = () => answerOperator('retest');
        const ethSkip = () => answerOperator('skip');

        // ── 2026-11-17: **Esc 键** ──
        //
        // ⚠️ **TF 卡 / 网口那两个弹窗: Esc 什么都不做** ——
        //   ① 它唯一能点的两个键是「跳过此项」(会**丢一项结论**)和
        //      「已插好 · 重测」(要真的去插卡)⇒ Esc **不许**等同于跳过;
        //   ② 关掉弹窗也不行 —— 后端还在等工人(最多 300s), 弹窗一收,
        //      工人就不知道还有人在等他 ⇒ 只能干等到超时。
        //   ⇒ 跟「点弹窗外面」一个待遇(那一处 2026-11-16 已经改成不响应)。
        //
        // 「删除应用」那个弹窗: Esc = 取消(它本来就是「取消/确认」两个键,
        //   取消不丢任何结论 ⇒ Esc 取消是安全的)。
        // ── 2026-11-17: **焦点陷阱** ──
        //
        // 病根: 弹窗(TF 卡 / 网口 / 删除应用)开着的时候, 键盘 Tab 还能跑到
        // 弹窗**外面**去 ⇒ 外面那些按钮会被「盲按」到。弹窗里的按钮是
        // 「跳过此项」「删除应用」这类**不可逆 / 丢结论**的动作 ⇒ 焦点在
        // 外面乱窜 = 误触的入口。
        // ⇒ Tab 在弹窗里绕圈(到底回到头、到头回到底), Shift+Tab 反着绕。
        //
        // ⚠️ **只处理 Tab** —— Esc 的语义是另一回事(不许等同于「跳过」,
        //   见下面的 onKeydown)。
        const FOCUSABLE_SEL = 'button:not([disabled]), [href], input:not([disabled]), '
            + 'select, textarea, [tabindex]:not([tabindex="-1"])';
        const focusablesOf = (container) => {
            if (!container || typeof container.querySelectorAll !== 'function') return [];
            try {
                return Array.prototype.slice.call(container.querySelectorAll(FOCUSABLE_SEL));
            } catch (e) {
                return [];
            }
        };
        // 弹窗一打开, 焦点就落在它里面(第一个能点的键上)。
        const focusModalFirst = (container) => {
            const items = focusablesOf(container);
            const target = items.length ? items[0] : container;
            if (target && typeof target.focus === 'function') {
                target.focus();
                return true;
            }
            return false;
        };
        // Tab 绕圈: 到底了回到头, 到头了回到底。中间那个不用管(浏览器
        // 自己会按顺序走)。
        const wrapModalTab = (container, e) => {
            const items = focusablesOf(container);
            if (!items.length) {
                // 一个能点的键都没有 ⇒ 别让焦点跑出去(外面按一下就是误触)。
                if (e && typeof e.preventDefault === 'function') e.preventDefault();
                return false;
            }
            const first = items[0];
            const last = items[items.length - 1];
            const cur = e && e.target;
            const want = (e && e.shiftKey) ? first : last;
            if (cur === want) {
                const other = (e && e.shiftKey) ? last : first;
                if (other && typeof other.focus === 'function') other.focus();
                if (e && typeof e.preventDefault === 'function') e.preventDefault();
                return true;
            }
            return false;
        };
        // 现在开着的是哪个弹窗?(元素要等 Vue 渲染出来才有)
        const visibleModalId = () => {
            if (tfPrompt.value && tfPrompt.value.visible) return 'tf-modal';
            if (ethPrompt.value && ethPrompt.value.visible) return 'eth-modal';
            if (cleanupPrompt.value && cleanupPrompt.value.visible) return 'cleanup-modal';
            return '';
        };
        const modalEl = (id) => {
            if (!id) return null;
            if (typeof document === 'undefined' || typeof document.getElementById !== 'function') {
                return null;
            }
            try {
                return document.getElementById(id);
            } catch (e) {
                return null;
            }
        };
        // 弹窗打开后把焦点请进去(Vue 是异步渲染的 ⇒ 等 nextTick)。
        const focusOpenModal = async (id) => {
            try {
                await nextTick();
            } catch (e) { /* nextTick 失败不该影响弹窗本身 */ }
            const el = modalEl(id);
            if (el) focusModalFirst(el);
        };

        const onKeydown = (e) => {
            if (!e) return;
            if (e.key === 'Tab') {
                // 弹窗开着 ⇒ 焦点不许跑出去。
                const id = visibleModalId();
                if (!id) return;
                const el = modalEl(id);
                if (el) wrapModalTab(el, e);
                return;
            }
            if (e.key !== 'Escape' && e.key !== 'Esc') return;
            if (tfPrompt.value.visible || ethPrompt.value.visible) return;
            if (cleanupPrompt.value.visible) {
                cancelCleanup();
            }
        };

        // ========== 历史 ==========
        // ── 2026-11-17: **搜索框撤了** ──
        //
        // 原来这里有「按 SN / 编号 / 状态 / 测试人员筛」的输入框 + 一段
        // `filteredHistory` 过滤逻辑。**现在没有了** —— 病根:
        //   · **一台设备不会测很多次**(一轮十几分钟, 一天也就那么几轮)
        //     ⇒ 历史表本来就不长, 找一条记录**扫一眼**就行 ⇒ 输入框是白占
        //       一行屏幕;
        //   · 就算要筛, **SN 也没得筛** —— SN 是**跑测试的那台板子**的编号
        //     (`server/identity.py` 从 /proc/cmdline 读 snum=), 而历史库在
        //     **数据根**(U 盘版 = 那根盘), 部署是「U 盘 → 板子 一对一」⇒
        //     这根盘的历史里 **SN 每行都是同一个值** ⇒ 筛它 = 「全中」或
        //     「全不中」, 筛不出任何东西。
        // ⇒ 历史页现在就是**一张表**: 最近的在最上面(按 updated_at 倒序),
        //   记录多到一屏放不下就往下滚。SN 的追溯没丢: 顶部常驻显示当前板
        //   SN, 展开某条记录的详情里也有那一轮的 SN。
        const loadHistory = async () => {
            // ⚠️ 2026-11-17: 后端默认只给 50 条 ⇒ 工人上个月的板子根本查不到。
            //   多要一点(前端自己筛, 后端不用改接口)。
            const r = await fetch('/api/history?limit=200');
            const rows = await r.json();
            // §7.2: 历史列表**一行 = 一条归档记录** —— 重测轮(mini-run)是
            // **过程**, 不是归档对象, 不单独占一行(它的信息在它那一轮的
            // 详情里)。后端也过滤了, 这里**再滤一道**: 后端没重启时这一道
            // 照样管用 —— 前端是热路径, 刷新页面就生效, 不用等产线安排重启。
            // (不滤的话: 工人重测两次, 列表里就出现四条带「重测」的行,
            //  实际只重测过两条 —— 工人原话:「我都有点看不懂」。)
            history.value = (Array.isArray(rows) ? rows : [])
                .filter(x => x && !x.mini_of);
            // §8.2.6 每一行的上传状态(后端挂上来的)⇒ 收进 uploadStates,
            // 历史页那一块直接读它。⚠️ **后端没配上传地址时压根不带这个
            // 字段** ⇒ 这里也就什么都不显示(没配 ⇒ 一个字都不显示)。
            const states = {};
            for (const x of history.value) {
                if (x && x.upload) states[x.id] = x.upload;
            }
            if (Object.keys(states).length) {
                uploadStates.value = { ...uploadStates.value, ...states };
            }
        };
        // ⚠️ **刷新历史失败不许改写刚才那条上传提示**(坑 33)——
        //   「刷新失败」跟「上传请求没发出去」是**两回事** ⇒ 混在一起就是骗人:
        //   后端明明回了 400/500(请求**到了**), 界面却说「没发出去」。
        //   ⇒ 刷新历史单独包一层, 失败只记一笔, **一个字都不改**。
        const refreshHistoryQuietly = async () => {
            try {
                await loadHistory();
            } catch (e) {
                console.warn('[upload] 刷新历史失败(不影响刚才那条上传提示):', e);
            }
        };
        const loadHistoryDetail = async (id) => {
            const r = await fetch('/api/history/' + id);
            const data = await r.json();
            // ⚠️ 竞态: 请求是异步的, 期间用户可能已经点了别的行。迟到的
            //    响应不能盖掉当前展开的那一条 —— 否则展开的是 A 行, 显示的
            //    却是 B 行的结果(而且**界面上完全看不出错**: 详情块跟着
            //    展开的行走, 内容却是另一轮的)。
            if (expandedId.value !== id) return;
            historyDetail.value = data;
        };
        // 点一行 → 就地展开它的详情; 再点同一条 → 收起来。
        const toggleHistoryDetail = async (id) => {
            if (expandedId.value === id) {
                expandedId.value = null;
                historyDetail.value = null;
                return;
            }
            expandedId.value = id;
            historyDetail.value = null;      // 清掉上一条的内容, 别闪现
            await loadHistoryDetail(id);
        };

        // §8.2 手动重导 PDF。**只在这一轮上补导**, 不重跑测试 —— 自动导出失败
        // (缺 chromium / 字体装晚了 / 当时磁盘满) 时, 工人装完依赖就能补上,
        // 不用把整轮老化重新来一遍。
        const exportPdf = async (id) => {
            if (exportingId.value !== null) return;      // 别让连点排出 N 个 chromium
            exportingId.value = id;
            // ⚠️ 报错**按 id 记**(2026-11-16): 以前是一个全局字符串 ⇒ 在
            //   历史页给 #7 补导失败, 那句报错会挂在**当前展开的那条**底下
            //   (可能是 #9)⇒ 工人对着 #9 的明细看 #7 的错 ⇒ 越查越乱。
            exportErrors.value = { ...exportErrors.value, [id]: '' };
            try {
                const r = await fetch(`/api/history/${id}/pdf`, { method: 'POST' });
                const body = await r.json().catch(() => ({}));
                if (!r.ok) {
                    // 后端 500 的 detail 里带着"PDF 里没有中文字形"这类真正有用的
                    // 原因, 原样透出来 —— 换成一句笼统的"导出失败"等于把刚查了
                    // 半天的诊断信息又丢了。
                    const msg = body.detail || `导出失败 (HTTP ${r.status})`;
                    exportErrors.value = { ...exportErrors.value, [id]: msg };
                    // ⚠️ **汇总页那个按钮的报错, 以前没人看得到**(2026-11-16):
                    //   `exportError` 那个全局串**只挂在历史页的明细底下** ⇒
                    //   在汇总页点「导出 PDF 报告」失败 ⇒ **一句提示都没有**,
                    //   按钮也不变 ⇒ 工人看到的是「点了没反应」。
                    // ⇒ 汇总页用 `reportError` 那条橙条(它本来就在按钮排下面),
                    //   这里把同一句也递过去。
                    if (id === runId.value || id === reportRunId.value) {
                        reportError.value = msg;
                    }
                    return;
                }
                // 汇总页那个按钮是靠 reportPath 决定显示「打开 PDF 报告」还是
                // 「导出 PDF 报告」的。不在这里回填, 手动补导成功了按钮还是老样子
                // —— 工人点了没反应, 只能靠猜。id 对不上(在历史页给别的轮次补导)
                // 就别动汇总页的状态。
                if (id === runId.value || id === reportRunId.value) {
                    reportPath.value = body.path || '';
                    reportRunId.value = id;
                }
                // §8.2.3 手动补导的也会同步到 U 盘 —— 提示一下存没存成。
                if (body.usb && body.usb.message) {
                    usbReportNote.value = body.usb.message;
                }
                await loadHistoryDetail(id);
                await loadHistory();
            } catch (e) {
                const msg = `导出请求没发出去: ${e.message}`;
                exportErrors.value = { ...exportErrors.value, [id]: msg };
                if (id === runId.value || id === reportRunId.value) {
                    reportError.value = msg;
                }
            } finally {
                exportingId.value = null;
            }
        };

        // §8.2.6 上传状态的措辞 —— **中性**, 不出现「失败」两个字
        // (上传是工具自己的事, 不是这一轮的问题)。
        const uploadStateText = (st) => {
            if (!st) return '';
            if (st.status === 'uploaded') return '已上传';
            if (st.status === 'queued') return '待传';
            return '未传';
        };

        // ========== §8.2.6 上传报告到服务器(工人手动触发) ==========
        //
        // ⚠️ **上传是手动的** —— 服务**不会**在每轮跑完时自动往厂里传
        //   (自动 = 默认把厂内数据送出去, 不该默认打开)。工人点一下才传。
        // ⚠️ **传失败不是「设备不合格」** —— 上传是工具自己的事 ⇒ 提示一律
        //   **中性色**, **绝不改写本轮判定**, 不弹框打断工人。
        const uploadRun = async (id) => {
            if (!uploadConfigured.value) return;    // 没配 ⇒ 界面上根本没这个按钮
            if (!uploadUsable.value) return;        // 配了但**配得不对** ⇒ 按钮不摆出来
                                                  // (B12: 免得工人一点就撞 400)
            if (uploadingId.value !== null) return;  // 别让连点排出 N 个请求
            uploadingId.value = id;
            uploadNote.value = '';
            try {
                const r = await fetch(`/api/upload/run/${id}`, { method: 'POST' });
                const body = await r.json().catch(() => ({}));
                if (!r.ok) {
                    // ⚠️ **后端自己回了 4xx/5xx ⇒ 它确实没排上队** ⇒
                    //   「有网时会自动重传」是**假的**(重试器里压根没有这一项)
                    //   ⇒ **界面不许承诺做不到的事**(坑 27)。
                    // ⚠️ 500 的正文是**纯文本**(不是 JSON)⇒ `body.detail` 是
                    //   undefined ⇒ 下面那句兜底**天天用得上** ⇒ 不许出现
                    //   「失败」两个字(D11: 产线上「失败」= 这一项不合格)。
                    const msg = body.detail || `上传请求没被接收 (HTTP ${r.status})`;
                    uploadNote.value = `${msg} —— 这一轮没排上队, 报告还在本地, 不影响测试结果`;
                    uploadStates.value = {
                        ...uploadStates.value,
                        [id]: { status: 'not_uploaded', message: msg },
                    };
                    // ⚠️ **小牌别编, 要以服务器为准**(坑 9)—— 本地刚写的只是
                    //   「保守说法」(这一轮以前可能传过)⇒ 让服务器的状态盖它。
                    // ⚠️ **刷新失败不许把上面那条提示改掉**(坑 33)⇒ 用安静版。
                    await refreshHistoryQuietly();
                    return;
                }
                if (body.ok) {
                    uploadNote.value = '报告已上传到服务器';
                    uploadStates.value = {
                        ...uploadStates.value,
                        [id]: { status: 'uploaded', message: body.message || '' },
                    };
                } else {
                    // 后端如实说「这次没传上去」⇒ 报告**留在队列里**, 后台会重试
                    uploadNote.value = `${body.message || '这次没传上去'} —— 已排队待传, 不影响测试结果`;
                    uploadStates.value = {
                        ...uploadStates.value,
                        [id]: { status: 'queued', message: body.message || '' },
                    };
                }
                // ⚠️ 同上(坑 33)—— 刷新历史失败不许改掉「报告已上传到服务器」。
                await refreshHistoryQuietly();
            } catch (e) {
                // ⚠️ **请求压根没送到后端**(服务没起 / 网线松)⇒ 后端**没排过队**
                //   ⇒ 没有「自动重传」这回事 ⇒ **不许承诺**。
                // ⚠️ 「fetch 断了」有两种来路(压根没发出去 / 发出去了回包丢了)
                //   ⇒ 前端**分不清** ⇒ 措辞**不许说死** ⇒「可以再点一次」两种
                //   情况下都对(点一次就排上队; 再点是覆盖同一份, 幂等)。
                // ⚠️ **小牌一个字都不动**(坑 9)—— 这次请求服务器压根没收到
                //   ⇒ 服务器那边的状态一个字都没变 ⇒ 本地也不该编一个出来。
                const msg = `上传请求没发出去: ${e.message}`;
                uploadNote.value = `${msg} —— 报告还在本地, 可以再点一次, 不影响测试结果`;
            } finally {
                uploadingId.value = null;
            }
        };

        // ========== WebSocket ==========
        const connectWS = () => {
            const proto = location.protocol === 'https:' ? 'wss' : 'ws';
            const ws = new WebSocket(`${proto}://${location.host}/ws`);

            ws.onmessage = async (ev) => {
                const msg = JSON.parse(ev.data);
                // ⚠️ **每条消息都重新对一次表** —— 后端在每条事件里都带
                //    `server_now`(它自己的时钟, 跟报告同一个时间尺度)。
                //    不对表的话, 顶栏读秒就退回用浏览器自己的系统时钟算 ⇒
                //    板子的系统时钟歪着(硬复位后退回 51.8 天前)时读秒会
                //    整轮冻在 00:00:00, 校正之后又跳成「2 个多小时」。
                if (msg && msg.server_now) syncServerClock(msg.server_now);
                await handleEvent(msg);
            };
            ws.onclose = () => setTimeout(connectWS, 2000);
            ws.onerror = () => ws.close();
            window._agingTestWS = ws;
            // 心跳: 页面每 20s 报个到, 服务据此判断「人还开着页面」。
            // 后台标签页最坏被 Chrome 节流到 1min 一次, 对 10 分钟的空闲
            // 窗口来说够用。服务端只在**没有测试在跑**时才会因为静默而退出。
            clearInterval(window._hbTimer);
            window._hbTimer = setInterval(window._hbSend, 20000);
        };

        // 单独抽出来, 因为「从 bfcache 恢复」时 onMounted 不会重跑, setInterval
        // 可能已经没了 —— 那种情况下靠 visibilitychange 立刻补一个心跳。
        window._hbSend = () => {
            const ws = window._agingTestWS;
            if (ws && ws.readyState === WebSocket.OPEN) {
                ws.send(JSON.stringify({ type: 'ping' }));
            }
        };

        const handleEvent = async (msg) => {
            switch (msg.type) {
                case 'snapshot':
                    // 刷新/重连后把「正在等操作员」这件事重新显示出来。
                    // 不恢复的话: 后端还在等 (最多 300s), 工人刷新一下页面,
                    // 界面上却什么提示都没有, 只能干等 —— 最后超时自动往下走,
                    // 工人还以为测试挂了。
                    //
                    // 逻辑与启动后的补查 (syncStatus) 完全共用 applySnapshot ——
                    // 两处各写一份的年代, 刷新恢复只补了一半: 逐项结果没恢复,
                    // 于是工人刷新一次, 前面跑完的几项全变成「等待」。
                    applySnapshot(msg);
                    break;
                case 'resync':
                    // ⚠️ 2026-11-16: 后端的 WS 队列满了 ⇒ 那条事件被丢掉 ⇒
                    // 界面会**停在旧状态上**(工人看着过期的结论做决定)。
                    // ⇒ 后端丢之前会把积压换成**这一条**(快照在消息里)⇒
                    //   这里补一次 applySnapshot, 界面就**追上了**。
                    // 快照里带着每一项的结论 ⇒ 补齐之后判定不会错;
                    // 丢掉的只是中间的日志行。
                    if (msg.snapshot) applySnapshot(msg.snapshot);
                    break;
                case 'db_write_failed': {
                    // ⚠️ 2026-11-16: 这一项的结果**没存进历史库**。
                    // 结论照样有效(报告里是齐的), 但历史页里会缺这一行 ⇒
                    // 工人回头查历史会以为结果丢了 ⇒ 顶上挂一条横幅说清楚。
                    dbWriteWarn.value = dbWriteWarn.value.concat([{
                        name: msg.name || '?',
                        where: msg.where || '',
                        reason: msg.reason || '',
                    }]);
                    break;
                }
                case 'run_started':
                    // mini-run 时 runId 仍指向父 run
                    runId.value = msg.mode === 'mini' && msg.parent_run_id
                        ? msg.parent_run_id
                        : msg.run_id;
                    // ⚠️ **每开一轮必须清掉上一轮的报告状态** —— 漏清的话,
                    // 连着跑两轮时, 第二轮的汇总页会挂着第一轮的
                    // 「打开 PDF 报告」按钮, 而那按钮下的是上一轮的报告。
                    // 导出是收尾才做的, 新一轮刚开始必然还没有报告。
                    reportPath.value = '';
                    reportRunId.value = null;
                    reportError.value = '';
                    // ⚠️ **上一轮的两句提示也要清掉**(2026-11-16 复查):
                    //   · 「本轮异常终止 —— 结果不作数」是**上一轮**的事;
                    //   · 「报告已存到 U 盘」也是**上一轮**的收尾结果。
                    //   留着它们 ⇒ 新一轮的总结页上挂着**别人的**结论 ⇒
                    //   工人以为这一轮也出问题了。(startTest 里也清一遍 ——
                    //   这条事件和那个请求谁先到没保证, 两头都清才不漏。)
                    runError.value = '';
                    usbReportNote.value = '';
                    // 上一轮的「已上传到服务器」也是上一轮的事(2026-11-18)⇒ 清掉。
                    uploadNote.value = '';
                    // 上一轮的「有 N 项没存进历史库」也一并清掉(同上)。
                    dbWriteWarn.value = [];
                    clockNote.value = '';
                    // 上一轮的「已合并到记录 #N」也一并清掉 —— 新的一轮跟它
                    // 没关系了, 挂着那条提示只会让人以为这一轮也是重测。
                    mergedParent.value = null;
                    // ⚠️ **上一轮的全局提示条也一并清掉**(2026-11-23 复核):
                    //   它挂在所有屏的顶上 ⇒ 不清的话, 新一轮正在跑, 顶上却挂着
                    //   上一轮那句「请重跑整轮」⇒ 工人以为**新一轮也作废**。
                    globalError.value = '';
                    // §10.5 计时: 新的一轮从 0 开始。
                    //
                    // ⚠️ **结束时间必须清掉, 起点不能清** —— 起点清掉的话,
                    //    万一 startTest 里的那次补查(syncStatus)比这条事件
                    //    **先**到(两条 TCP 连接, 谁先到没保证), 补查带来的
                    //    起点就会被这里抹掉, 顶栏的读秒会空着不动。
                    //    起点用「有值才写」: 后端给的优先(它才是报告用的那个
                    //    数)。
                    // ⚠️ **兜底不许用本机墙钟**(2026-11-16 复查): 板子的系统
                    //    时钟被硬复位后退回 51.8 天前 ⇒ 用它当起点、而终点是
                    //    后端时间 ⇒ 读秒不是冻住就是多算两小时(2026-11-06
                    //    实测过的那个指纹)。兜底改用**后端基准**
                    //    (clockNow = server_now + 浏览器单调钟), 实在拿不到
                    //    就留 0 —— 宁可空着, 也不要一个**看着像真的**假数。
                    runFinishedAt.value = 0;
                    runStartedAt.value = msg.started_at || clockNow.value || 0;
                    startClock();
                    break;
                case 'test_started': {
                    // 换了一项 → 上一项可能挂着的横幅(比如「马上要黑屏」)
                    // 必须收掉, 否则它会一直杵在下一项的界面上。
                    setAlert('', 'warn', 0);
                    // **画面只由这一条事件推动。**
                    // 后端说「现在开始跑 X」, 界面就显示 X —— 不再用
                    // `当前索引 + 1` 自己猜下一项是谁。原来那种前端自增的写法,
                    // 只要有一处没对齐 (提示框、停止、超时), 画面就会跑到后端
                    // 前面去, 而日志仍在写真正在跑的那一项。
                    // §7.3 的原地重测会再发一次**同名**事件, 索引不变, 屏幕
                    // 自然停在原地。
                    const idx = resultList.value.findIndex(x => x.name === msg.name);
                    if (idx >= 0 && view.value === 'wizard') {
                        currentTestIndex.value = idx;
                    }
                    const r = resultList.value.find(x => x.name === msg.name);
                    if (r) {
                        r.status = 'running';
                        r.pct = 0;
                        r.interval_pending = false;
                        r.interval_remaining = 0;
                    }
                    break;
                }
                case 'test_finished': {
                    const r = resultList.value.find(x => x.name === msg.name);
                    if (r) {
                        r.status = msg.result.status;
                        r.metrics = msg.result.metrics || {};
                        r.error = msg.result.error;
                        if (msg.result.duration_sec !== undefined) {
                            r.duration_sec = msg.result.duration_sec;
                        }
                    }
                    // **这里不跳转, 也不弹框。**
                    // 结果怎么呈现 (进下一项 / 停下来问人) 由后端随后发的事件
                    // 决定: 要停就发 `waiting_operator`, 要继续就发下一条的
                    // `test_started`。前端在这里自作主张跳一次, 就会和后端的
                    // 进度形成两套独立推进 —— 那正是「画面是 USB、日志在写
                    // HDMI」的根源。
                    break;
                }
                case 'waiting_operator': {
                    // §7.3 后端**真的停住了**。弹框只是把这件既成事实告诉工人。
                    const why = msg.text || '需要人工介入';
                    if (msg.name === 'tfcard') {
                        tfPrompt.value = { visible: true, testName: msg.name, reason: why, error: '' };
                        focusOpenModal('tf-modal');
                    } else if (msg.name === 'ethernet') {
                        ethPrompt.value = { visible: true, testName: msg.name, reason: why, error: '' };
                        focusOpenModal('eth-modal');
                    }
                    // 别的项将来也可能声明要等操作员 —— 一律记进日志, 别静默吞掉
                    if (msg.name !== 'tfcard' && msg.name !== 'ethernet') {
                        logs.value.push(`[${msg.name}] ⏸ 等待人工处理: ${why}`);
                    }
                    break;
                }
                case 'operator_wait_timeout': {
                    tfPrompt.value.visible = false;
                    ethPrompt.value.visible = false;
                    logs.value.push(
                        `[${msg.name}] ⚠ 等了 ${msg.timeout_sec}s 没人处理, 自动继续下一项`
                    );
                    break;
                }
                case 'test_retesting': {
                    const r = resultList.value.find(x => x.name === msg.name);
                    if (r) {
                        r.status = 'running';
                        r.pct = 0;
                    }
                    logs.value.push(
                        `[${msg.name}] ↻ 操作员已处理, 重测 (第 ${msg.attempt}/${msg.max_retest} 次)`
                    );
                    break;
                }
                case 'progress': {
                    const r = resultList.value.find(x => x.name === msg.name);
                    if (r) {
                        r.pct = msg.pct;
                        r.progress_msg = msg.msg;
                    }
                    break;
                }
                case 'alert': {
                    // ⚠️ 大横幅 (见上面 setAlert 的说明): 空 text = 收起。
                    setAlert(msg.text || '', msg.level || 'warn', msg.seconds || 0);
                    break;
                }
                case 'log': {
                    logs.value.push(`[${msg.name}] ${msg.line}`);
                    if (logs.value.length > 500) logs.value = logs.value.slice(-500);
                    // ⚠️ 2026-11-17: **不再逐行 await nextTick()** ——
                    //   逐行等一次渲染 ⇒ 每行日志一次重排(见 scheduleLogScroll)。
                    //   这里只排一次「滚到底」, 真正的滚动在下一帧里做。
                    scheduleLogScroll();
                    break;
                }
                case 'metric': {
                    const r = resultList.value.find(x => x.name === msg.name);
                    if (r) {
                        r.metrics = r.metrics || {};
                        r.metrics[msg.key] = msg.value;
                    }
                    break;
                }
                case 'between_tests': {
                    const r = resultList.value.find(x => x.name === msg.next);
                    if (r) {
                        r.interval_pending = true;
                        r.interval_remaining = msg.duration_sec;
                    }
                    break;
                }
                case 'run_finished': {
                    isRunning.value = false;
                    userStopped.value = false;
                    tfPrompt.value.visible = false;
                    ethPrompt.value.visible = false;
                    // 整轮跑完了 → 横幅(比如「马上要黑屏」)一律收掉,
                    // 别让它跟着总结页一起杵在那儿。
                    setAlert('', 'warn', 0);

                    // 这里**只出总结**。§7.3 的中途重测不走 mini-run 了 ——
                    // 插卡重测是在主循环里原地重跑, 不会产生 run_finished,
                    // 所以这个事件只可能意味着整轮真的全部跑完了。
                    // §7.7「失败项重测」是另一种 mini-run, 发生在整轮之后,
                    // 也该出总结。
                    //
                    // ⚠️ 这里原来还写着 `hasResult.value = true`, 而 hasResult
                    //    **全文件根本没声明过** —— 一执行就 ReferenceError,
                    //    下面两行 (lastStatus / view='summary') 永远轮不到。
                    //    症状: 跑完了停在向导页, 永远不跳结果页; 而 WS 本身
                    //    没断, 后面照常收消息, 所以别的地方看着都正常, 极难查。
                    //    index.html 也从来没读过它, 属于纯死代码, 直接删。
                    lastStatus.value = msg.status;
                    // 时钟被校正过的中性说明(2026-11-18)—— summary 里带着。
                    clockNote.value = (msg.summary && msg.summary.clock_note) || '';
                    // §8.2.6 / D17: 这一轮的 summary 计数 —— 汇总页上传按钮旁
                    // 那句「这一轮未测了 N 项」靠它算(跟历史表同一口径)。
                    runSummary.value = msg.summary || null;
                    // 这一轮的身份 —— 总结页顶部要印 (§7.2)
                    if (msg.sn) runSn.value = msg.sn;
                    if (msg.finished_at) runFinishedAt.value = msg.finished_at;
                    // §10.5 计时到点 —— 停表, 顶栏那个读秒锁死在总耗时上。
                    //
                    // ⚠️ **起点也在这里写**, 因为后端给的 `started_at` 跟
                    //    `finished_at` 是**同一轮**的两个数 —— 合并重测(§7.7)
                    //    时后端已经把 runner 切到父轮了, 两个数都是父轮的,
                    //    界面上的总耗时跟报告里印的那个**必然一致**。
                    //
                    //    ⚠️ 早先这里是**不写**起点的(想着「交给后面那次
                    //    syncStatus 的快照来定」)—— 那就错位了: `finished_at`
                    //    这里写的是**父轮**的结束时间, 起点却还是**重测轮**的
                    //    开始时间 ⇒ 界面上那个数是「父轮的结束 − 重测轮的开始」,
                    //    大得离谱, 要等后面那次快照来纠正。工人要是刚好在
                    //    这中间抬头看一眼, 看到的就是一个假数。
                    if (msg.started_at) runStartedAt.value = msg.started_at;
                    stopClock();
                    // 整轮异常终止的原因 (§7.6)
                    if (msg.error) runError.value = msg.error;
                    view.value = 'summary';
                    window._retesting = false;
                    // 逐项结果**以快照为准重建** ——
                    //
                    // run_finished 事件本身**不带**逐项结果, 只带一个 summary
                    // 计数。以前那份列表是 test_started 事件一路攒出来的, 所以
                    // 工人中途点了「← 返回配置」(goConfig 会清空 resultList)
                    // 的话, 这里就凑不出列表了 → 总结页变成一张
                    // 「✅ 整体通过 / 0 通过 / 0 失败 / 0 跳过」的空页,
                    // 工人会以为机器一项都没测。
                    //
                    // 补一次拉取: 快照里有 test_queue + results(含中途停止时
                    // 补上的 stopped 行), 列表就有内容了。
                    syncStatus();
                    break;
                }
                // §7.7 合并重测完成 —— 被重测的那条记录现在是「通过」了,
                // 报告也换成了合并后的那一版。
                //
                // 这个事件在 run_finished **之前**到(后端先合并再广播收尾),
                // 所以这里把报告指向**合并后**的那一份 —— 重测轮自己那份
                // (只含被重测的那几项)留在库里当过程记录, 但工人要归档的
                // 是合并版, 报告按钮必须指对。
                case 'parent_merged': {
                    const pid = msg.parent_run_id;
                    mergedParent.value = pid;
                    reportRunId.value = pid;
                    reportPath.value = msg.pdf_path || '';
                    // 历史列表刷新 —— 合并过的那条记录会跳到最上面
                    // (它刚刚才动过, 是列表里最新的状态)。
                    await loadHistory();
                    // 正展开着它的话, 详情也要跟着刷新(逐项状态/计数/角标)。
                    if (expandedId.value === pid) {
                        await loadHistoryDetail(pid);
                    }
                    break;
                }
                // §8.2 收尾导出。run_finished 之后**还会**来这两个事件之一 ——
                // 导出是 finish_run 之后才做的, 慢一拍。所以 UI 不能在 run_finished
                // 就把报告状态定死, 得留着口子等它。
                case 'report_ready': {
                    reportPath.value = msg.path;
                    // 记**这份 PDF 自己的** run id, 不是 runId.value ——
                    // mini-run 时后者指向父轮(见上面 reportRunId 的注释)。
                    reportRunId.value = msg.run_id ?? runId.value;
                    reportError.value = '';
                    break;
                }
                case 'report_failed': {
                    reportPath.value = '';
                    reportRunId.value = null;
                    // ⚠️ **绝不改成"本轮测试失败"** —— §8.2 硬规则。测试结果早
                    // 就写完库了, 这里只是附加产物没导出来。汇总页照常显示通过/
                    // 失败数, 按钮排里那个按钮保持「导出 PDF 报告」, 底下补一条
                    // 说明原因 —— 让工人知道是没生成, 而不是设备不合格。
                    reportError.value = msg.reason || '未知原因';
                    break;
                }
                // §8.2.3 报告存 U 盘的结果 —— **只是条提示**, 不弹窗。
                // 两种都**不改**本轮判定(测试结果早写完库了)。
                case 'usb_report_saved': {
                    usbReportNote.value = msg.message || '报告已存到 U 盘';
                    break;
                }
                case 'usb_report_missing': {
                    usbReportNote.value = msg.message || '未检测到 U 盘 —— 报告仍在本机';
                    break;
                }
            }
        };

        // ========== 启动 ==========
        onMounted(async () => {
            // 关窗告别: 让服务走快通道 (goodbye_grace_sec 内退), 不用干等满
            // 10 分钟。用 pagehide 而不是 beforeunload —— 前者在移动端/标签页
            // 被回收时也准, 且不挡 bfcache。
            // 注意**刷新页面同样会触发**它, 所以服务端只是把宽限期缩短, 判断
            // 「人还在不在」的依据仍然是心跳, 刷新误触发不会把服务弄死。
            window.addEventListener('pagehide', () => {
                if (navigator.sendBeacon) {
                    navigator.sendBeacon('/api/goodbye');
                }
            });
            await loadConfig();
            await loadDeps();
            connectWS();
            // 补心跳的两个场景, 都因为「定时器可能已经不在了」而必须手动补一发:
            //   · 标签页从 bfcache 恢复 —— onMounted 不会重跑, interval 也没了
            //   · 息屏 / 锁屏很久后回来 —— 定时器被浏览器节流到近乎停摆
            // 不补的话, 页面明明在眼前开着, 服务却会因为「静默」把自己关掉。
            document.addEventListener('visibilitychange', () => {
                if (document.visibilityState === 'visible') {
                    window._hbSend && window._hbSend();
                }
            });
            // 窗口尺寸变了 → 日志框高度变了 → 能显示的行数也得跟着变。
            // 产线的屏是固定的 1920×1080, 但工人偶尔会拖一下窗口。
            window.addEventListener('resize', measureLogLines);
            // Esc 键 (2026-11-17) —— 见 onKeydown 那段说明。
            document.addEventListener('keydown', onKeydown);
        });

        watch(view, (v) => {
            if (v === 'history') loadHistory();
            // 切到跑测试这一屏 → 量一次日志框高度, 算出能显示多少行。
            // nextTick: 得等 DOM 更新完, logEl 才存在、clientHeight 才准。
            if (v === 'wizard') nextTick(measureLogLines);
        });

        return {
            // state
            view, config, testList, tests, testOrder,
            isRunning, resultList, logs, logEl, logVisibleLines, computeLogLines,
            scheduleLogScroll,
            alertBanner, setAlert,
            diskWarning,
            starting, startError, actionError, globalError,
            cleanupPlan, cleanupState, cleanupReportsDir, cleanupLogPath,
            cleanupPrompt, openCleanup, cancelCleanup, confirmCleanup,
            history, historyDetail, runId, expandedId,
            // §7.7.7: 历史页那条「重跑整轮」的入口 + 它在配置页上摆的那句话
            historyRetestNote, startFullRoundFromHistory, configLoaded,
            // 2026-11-17: 这一轮大概要跑多久(数字由后端算, 见 etaLabel 那段)。
            eta, etaLabel, loadEta, tests,
            exportingId, exportErrors, dbWriteWarn, clockNote,
            reportPath, reportError, reportRunId,
            usbReportNote,
            // §8.2.6 上传(工人手动触发)—— 没配地址时这一块不渲染。
            uploadConfigured, uploadUsable, uploadConfigNote,
            uploadNote, uploadingId, uploadStates, uploadRun,
            uploadStateText,
            tfPrompt, ethPrompt, currentTestIndex, lastStatus,
            depsInfo, depsOtherMissing, depsBannerTitle, shuttingDown,
            runSn, runFinishedAt, runError, mergedParent, leftRunId,
            runStartedAt, clockNow, startClock, stopClock, fmtHms, fmtDur,
            serverNow, syncServerClock, perfNow,
            // computed
            snUnknown, snDisplay, snTitle,
            hasAnyEnabled, hasFailedItems, failedCount,
            hasRetestableItems, retestableCount, retestableItemNames,
            // §7.7「断电维修 ⇒ 必须全测」—— 按钮该不该出现, 后端说了算
            retestGate, retestBlocked, refreshRetestGate, forceFullNext,
            passedCount, errorCount, skippedCount,
            executedCount, plannedCount, passRateText, notTestedItems, notTestedText,
            // §8.2.6 / D17: 「未测 N 项」(唯一口径 = skipped + not_run)
            runSummary, notTestedCount, notTestedCellText, summaryNotTestedText,
            notPassedItems, notPassedText,
            notPassedFailedItems, notPassedErrorItems,
            elapsedSec, elapsedText, totalDurationText,
            currentTest, previousTest, overallProgress, wizardStrip,
            orderedTests,
            testerName,
            summaryEmoji, summaryStatusText,
            // methods
            statusText, formatTime, formatDuration, displayNameOf, envReasonText,
            skipReasonLabel, skipReasonNote,
            fmtMetricValue,
            selectAll, startTest, doStartTest, stopTest, nextTest, shutdownService,
            goConfig, goHistory, retestNotPassed,
            toggleHistoryDetail,
            tfInserted, tfSkip, ethPlugged, ethSkip, onKeydown,
            // 2026-11-17: 焦点陷阱的零件 —— **导出是为了可测**
            // (tests/test_frontend_polish.js 里直接拿假元素喂它们)。
            focusablesOf, focusModalFirst, wrapModalTab,
            visibleModalId, modalEl, focusOpenModal,
            loadConfig, loadDeps, loadHistory, loadHistoryDetail, exportPdf,
            // handleEvent 导出是为了**可测** —— 「日志逐行重排」那条要数
            // nextTick 被调了几次, 就得能直接喂事件进去。
            handleEvent,
            // 导出 applySnapshot 是为了**可测** —— §7.6 的「靠快照恢复」这条
            // 规则要能自动验证, 就得能在测试里直接调它 (tests/test_frontend_snapshot.js)。
            // 它不是给模板用的, 模板里读的都是上面那些 state。
            applySnapshot,
        };
    }
}).mount('#app');

// 界面确实挂起来了 —— 告诉页面里的看门狗「别再显示『界面没能加载出来』」。
// ⚠️ 放**最后一行**: 上面任何一步抛错, 这行就不执行 ⇒ 看门狗会**如实**说
//    界面没起来(而不是装作一切正常, 让工人对着白屏发呆)。
window.__AGING_BOOTED__ = true;

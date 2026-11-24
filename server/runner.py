"""测试运行器 - 状态机 + WebSocket 推送 + mini-run 支持"""
import asyncio
import json
import time
import traceback
from typing import Any, Dict, List, Optional, Tuple, Type

from .tests.base import (
    TestCase, TestContext, TestResult, TEST_REGISTRY, TestCancelled,
)
from .tests.registry import get_all_tests
from .tests._tools import (is_sudo_not_allowed_error, is_sudo_password_error,
                           sudo_not_allowed_hint, sudo_nopasswd_hint,
                           humanize_exception)
from .db import Database, decide_run_status
from .config import Config
from . import identity, report
from . import clock
from . import usb_export
from . import retest_gate
from .item_marker import ItemMarker


def _report_cfg() -> dict:
    # `or {}` 不是多余的: config.yaml 里写 `report:`(下面全注释掉)时 yaml 解析出
    # 的是 None 而不是 {}, 而 Config.get 的默认值只在 key **不存在**时才生效。
    return Config.get("report") or {}


# §7.6 推荐执行顺序 - 4 阶段逐级加载,避免热累积污染轻量项
#
# ⚠️ 2026-11-04: **射频项(WiFi)从整轮最后挪回 GPU 之前**(用户定的):
#   「wifi 还是放到 GPU 测试之前, 然后蓝牙放 wifi 后面」
#   ⇒ 四阶段: 轻量 → 接口 → **射频** → 重载。
#   ⇒ 蓝牙项就紧跟在 WiFi 后面(§6.4.1, 2026-11-04 实现)⇒ 两者一起在重载之前。
#     蓝牙那一项是**只读探测**, 判定反过来(蓝牙不工作 = 合格)。
#
#   📌 **这不是新决定, 是「回到打包前那个位置」** —— HEAD(445986d, 打包前)
#      本来就是 `..., fan, wifi, gpu, cpu`, 注释写的是
#      「③ 射频 (**避免被 CPU/GPU 抖动干扰**)」; 打包后(2026-10-30)才被挪到
#      最后(理由见下面)。⇒ 用户 2026-11-04 把位置摆回去了。
#
#   ⚠️ **代价明说(别把这条当成「无害的挪动」)**:
#   2026-10-30 把射频项挪到**最后**, 理由是实打实的 —— 射频是**唯一一项会动
#   整机全局状态**的(它要关掉再打开这块射频硬件), 而当时那块新板**两次都在
#   射频项结束后 3~5 秒当场重启**(日志里没有 panic、没有 thermal 消息 ——
#   板子是空载被硬复位的)⇒ 那时的想法是「万一它把板子带崩, 崩的也是最后
#   一步, 内存/存储/CPU 压力这些真正的老化负载**早就跑完并落库了**」。
#   ⇒ 挪到 GPU 之前 = **这个保护没有了**: 万一射频项把板子带崩, 后面
#     GPU / CPU 这两项重载**一次都跑不到**, 这一轮就没有老化结论。
#   ⇒ 这个取舍是用户 2026-11-04 认下的(板子在这块产线上的实际表现, 由用户
#     判断为准)。**写在这儿是为了以后别把「挪到最后」当成默认再改回去。**
#
#   反过来, 有两条旧代价**反而变小**了:
#     ① 射频项原先跑在板子最热的时候(温度高, 射频扫描会慢一点 —— 扫描有
#        15s 超时 + 2 次重试)⇒ 现在挪到重载之前, 板子还凉着, 扫描更快更稳;
#     ② 打包前那句「避免被 CPU/GPU 抖动干扰」重新成立 —— 射频项不再跑在
#        满载抖动的后面。
RECOMMENDED_ORDER: List[str] = [
    # ① 轻量优先 (内存 + 存储)
    "memory", "emmc", "tfcard",
    # ② 接口与外设
    "hdmi", "usb", "ethernet", "fan",
    # ③ 射频 (排在 GPU 之前 —— 2026-11-04)
    #    wifi      —— **唯一会动整机全局状态的一项**(开关射频)
    #    bluetooth —— **只读探测**(§6.4.1): 判定反过来, 蓝牙**不工作**才算
    #                 合格。它排在 wifi 后面, 才看得到「WiFi 动完射频之后
    #                 蓝牙还是不是关着的」这个**最终状态**。
    "wifi", "bluetooth",
    # ④ 重载收尾 (产热最高)
    "gpu", "cpu",
]
# §7.6 静默期硬规则 - 每项结束后留 N 秒, 再开下一项。
#
# 2026-10-26: 5s → 3s(产线: 「五秒有点长了」)。这一段是**纯等待**, 不产出
# 任何测试结论, 它的唯一作用是让 CPU / 温度 / 调度器复位一下 —— 3 秒够
# 复位, 不够"让工人读完上一项结果"(要读结果有的是地方: 总结页、报告)。
# 11 项 10 个间隔 = 整轮省 20 秒。
INTERVAL_BETWEEN_TESTS_SEC: int = 3

# §7.3 等操作员: 卡槽空 / 网线没插 这类「料没到位」的结果, 整轮要**真停住**。
# 超时后自动往下走 —— 操作员可能去拿卡了、页面可能被他关掉, 不设上限的话
# 一次误操作就能把整轮老化挂到天亮, 剩下的项目一个都不跑, 报告还缺一大半。
OPERATOR_WAIT_DEFAULT_SEC: int = 300
# 同一个位置最多让工人重测几次 —— 插了三次都没认出来, 多半是卡本身的问题,
# 再点一百次也只是在耗老化时长。
OPERATOR_MAX_RETEST: int = 3

# 单项日志的行数上限。
#
# ⚠️ 这是**兜底**, 不是"截断策略" —— 正常跑一轮的日志是几百行, 远够不着。
# 它存在只为挡住一种情况: 某个测试进了死循环疯狂打日志, 把内存吃光 / 把
# PDF 撑成几百兆。真要撞上了, 报告会**明写**「日志过长, 只保留了末尾 N 行」,
# 绝不悄悄少一段 —— 少了一段还看不出来, 那比超长糟糕得多。
LOG_MAX_LINES: int = 10000

# ──────────────── §7.7「结论只能被结论替换」 ────────────────
#
# 「结论」= 这一项测过了, **对被测设备有话可说**:
#   passed(合格) / failed(不合格) / error(这一项没测成 —— 那也是一条记录)
# 「真结论」= 只有关于**设备本身好坏**的判定: passed / failed
# 「没测成」= skipped(用户主动跳) / stopped(中途没跑到) ——
#   关于设备**没有任何**结论, 一句好话一句坏话都说不上。
#
# 合并重测(§7.7)时: 父轮那一项**已经有结论**的, 只许被另一个**真结论**
# 换掉。重测那一轮要是「没测成」(skipped/stopped)或者「工具自己崩了」
# (error), 父轮原来的结论**原样保留** —— 首测那条 failed 是**真证据**
# (卡真的挂死过), 把它洗成「没测成」= 父轮不再有失败项 ⇒ 整轮判 passed ⇒
# **假通过**: 坏板子被当合格品放行(§9.3: 静默的「通过」比明确的「失败」有害得多)。
CONCLUSION_STATUSES = ("passed", "failed", "error")
MEASURED_STATUSES = ("passed", "failed")


class TestRunner:
    """单例 - 全局只有一个测试运行实例"""

    def __init__(self):
        self.run_id: Optional[int] = None
        self.cancelled = False
        # ⚠️ 2026-11-20: **这一轮的 summary** —— 快照要带着它(界面那句
        #   「这一轮未测了 N 项」靠它算)。开跑前是 None。
        self.summary = None
        # 「下一项」(2026-10-29): 工人要求**跳过当前这一项**、直接进下一项。
        #
        # 与 `self.cancelled` 分开: cancelled = **整轮**中止(「停止」键),
        # _skip_current = 只中止**当前这一项**。对**正在跑的这一项**来说两者
        # 的动作一样(立刻停下), 区别在这一项**结束之后**: 「停止」整轮就
        # 收尾, 「下一项」接着跑下一项。
        self._skip_current: bool = False
        self.current_test: Optional[str] = None
        self.results: Dict[str, TestResult] = {}
        # 每一项的**完整**日志 (行列表) —— 报告「日志附录」的数据源。
        #
        # 为什么在这儿抓, 而不是让各项自己写 result.log: 抓点只有一个 ——
        # _on_log() 是各项推日志的**唯一出口**, 每一行都从这里过。而各项
        # 自己写的那份是**残缺**的: 十项里七项压根不写(实测产线那份报告里
        # USB 那一项的日志附录是"(无日志)"), 写了的那几项还是截断过的
        # 末尾 N 行(GPU 20 行 / 内存 200 行 / CPU 400 行)。
        #
        # 残缺的日志比没有日志**更糟** —— 读的人会以为那就是全部, 于是照着
        # 一份缺了头的日志去判断机器有没有问题。
        self._logs: Dict[str, List[str]] = {}
        # 被上限截断过的项 —— 截断了就**必须说出来**, 不许悄悄少一段。
        self._log_truncated: Dict[str, int] = {}
        # mini-run 写父轮时, 父轮那一项**原本**的日志 (第一次写之前抓下来)。
        # 有了它, 重试时每次重写「基准 + 全部尝试」而不是一次次往后接 ——
        # 不然头一次尝试的日志会在父轮里出现两遍。
        # 父轮逐项已经试过几次 (§7.7「第 N 次测试通过」)。
        # 重测每写回父轮一次就 +1 —— 父轮那一项的 attempt 因此是**累计**的:
        # 首测 = 1, 第一次重测 = 2, 第二次重测 = 3。
        self._parent_attempt: Dict[str, int] = {}
        self.subscribers: List[asyncio.Queue] = []
        self.started_at: float = 0
        self.finished_at: float = 0
        self.status: str = "idle"   # idle / running / passed / failed / stopped / error
        # 「**正在开跑**(还没进 running)」的同步占位 ——
        # 闸门(`status == "running"`)和真正把 status 设成 "running" 之间
        # **隔着 await**(建库记录、取父轮配置…)⇒ 那段时间里 status 还是旧的
        # ⇒ 第二个 start()/start_mini() 会**同时**挤进来。
        # ⇒ 用这个**同步**占位把那段窗口关上(见 start()/start_mini())。
        self._starting: bool = False
        self._task: Optional[asyncio.Task] = None
        # 正在跑的那一项的**真实实例** —— stop() 要靠它 kill 子进程。
        # 不能用 `cls().cancel()`: 那是新建一个空实例, self.proc 是 None,
        # 什么也杀不掉 (而且 cancel 是协程, 不 await 等于什么都没发生)。
        self._current_instance: Optional[object] = None
        # §7.3 等操作员拍板时的槽位。非 None = 当前**真的停住了**, 正在
        # 等 /api/test/operator 的决定; 里面 event 一 set, _wait_for_operator
        # 就醒过来继续往下走。
        self._operator_wait: Optional[dict] = None
        # 当前正在跑的这一项: 预计多少秒 + 从什么时候开始 (§7.5)。
        # 存在 self 上而不是局部变量, 是为了让 snapshot() 能带上它们 ——
        # 工人跑到一半刷新了页面, 重连后计时条要接着走, 而不是消失。
        self._current_expected_sec: Optional[float] = None
        self._current_started_at: Optional[float] = None
        # 「板子死在哪一项上」的现场记录(写) —— 见 server/item_marker.py。
        # 每一项**起跑**时写一行, **跑完**时写一行, 立刻 fsync ⇒ 板子挂死
        # 时记录还在 ⇒ 收尾时能说出「板子死在 GPU 这一项上」⇒ 那一项判
        # failed(被测设备不合格), 而不是 `stopped`(放行坏板子)。
        self._marker: Optional[ItemMarker] = None

        # ⚠️ **本轮的时间线**(2026-11-18 新增) —— 墙钟中途被 NTP 拨一下,
        #   记录的时间就乱了(工人 2026-11-18 反馈)。⇒ 轮内的轮次/逐项
        #   时间戳**一律走这条线**(起跑锚点 + 单调钟增量)⇒ 墙钟怎么跳
        #   都不影响; 跳了**只记一笔**, 不平移(不平移 = 悄悄改数据)。
        #   没有它(还没开跑)时退回 `clock.now()`。
        self._timeline: Optional[clock.Timeline] = None

        # Mini-run 模式
        self.mode: str = "full"               # 'full' | 'mini'
        self.parent_run_id: Optional[int] = None  # mini-run 模式下指向父 run id

        # §2.2 / §8.2 报告身份。SN 从 /proc/cmdline 读一次就固定下来 —— 不能在
        # 收尾时再读, 那时万一有人重启了机器, 报告会挂到错误的 SN 上, 而这种
        # 错配在纸质归档里是查不出来的。
        self.sn: str = identity.UNKNOWN
        self.operator: Optional[str] = None
        self.batch: Optional[str] = None
        # 本轮导出的 PDF 路径 (None = 没导出/导出失败, 见 _export_pdf)
        self.pdf_path: Optional[str] = None
        # 本轮 config 快照 / 系统级错误 —— 报告的配置快照段和「系统级错误」块要用
        self.run_config: Optional[dict] = None
        self.run_error: Optional[str] = None
        # ⚠️ **结果没写进历史库的项**(2026-11-16 复查) ——
        # 写库失败时, 这一轮的**结论仍然成立**(报告是按内存里的结果渲染的,
        # 纸面上是齐的), 但**历史页里会缺这一行** ⇒ 工人回头查历史时只看到
        # 「跑完了」却看不到那一项的明细, 会以为工具把结果弄丢了。
        # ⇒ 记下来、报出去(界面横幅 + 报告里的一块 + summary 里留痕),
        #   **但绝不许改这一轮的判定**(误杀好板 > 漏判边缘板)。
        self._db_write_failures: List[dict] = []
        # WS 事件被丢掉的条数(队列满)。只用来记日志 + 让现场可查。
        self._dropped_events: int = 0
        # §7.6 本轮的测试队列 (执行顺序, 含**还没跑到**的那些)。
        #
        # 为什么光有 results 不够: results 只装**已经跑出结果**的项。页面刷新
        # 或 WS 重连时, 靠 results 重建列表, 前面还没跑的项会整个消失 ——
        # 进度条的分母不对, 总结页也少几行。队列是「这一轮要跑哪些、按什么
        # 顺序」, 是这一轮**开始时**就定下来的, 不随跑到哪儿而变。
        self.test_queue: List[str] = []

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.subscribers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue):
        if q in self.subscribers:
            self.subscribers.remove(q)

    def _now(self) -> float:
        """**本轮语境下的「现在」** —— 轮次/逐项的时间戳都走这里。

        开跑之后走「轮内时间线」(起跑锚点 + 单调钟增量)⇒ **系统时钟
        中途被 NTP 拨一下, 轮内的时间戳不受影响**(2026-11-18 工人反馈
        「测试中途同步时间, 记录的时间就乱了」)。没开跑就退回 `clock.now()`。
        """
        if self._timeline is not None:
            return self._timeline.at()
        return clock.now()

    def _check_clock(self) -> Optional[dict]:
        """核一次系统时钟有没有跳 —— **记一笔, 不平移**。

        跳了就在日志里说一句(中性话, 不吓人), 并把这一笔收进本轮的
        summary ⇒ 报告上能看见「这一轮中途时钟被校正过」。
        """
        if self._timeline is None:
            return None
        rec = self._timeline.check()
        if rec:
            print(f"[runner] {self._timeline.summary()}", flush=True)
        return rec

    async def _clock_preflight(self) -> None:
        """开跑前做一次「时钟体检 + 校正」—— **失败不许影响开跑**。

        有网 ⇒ 把权威时间(NTP)认下来(时钟模块进入 `synced` 模式)⇒
        轮内时间线不看系统时钟 ⇒ **中途再被校时也不影响记录**;
        没网 ⇒ 问不到就问不到, 照常跑(轮内一致性由时间线兜底)。

        ⚠️ 这件事**绝不许**把开跑搞挂 —— 产线十有八九没外网, 那时它
        只是「没校成」而已。
        """
        try:
            res = await clock.preflight()
        except Exception:
            traceback.print_exc()
            return
        try:
            note = (res or {}).get("note") or ""
            if not note:
                return
            print(f"[runner] 时钟体检: {note}", flush=True)
        except Exception:
            pass

    async def _broadcast(self, event: dict):
        # ⚠️ **每条事件都带上后端自己的「现在」** (2026-11-06 实测):
        #     前端的顶栏读秒要跟报告里的「总耗时」对得上, 就必须用**后端的
        #     时间尺度**(推算模式下 = 锚点往后推的时间)。以前前端拿浏览器
        #     的 `Date.now()`(系统时钟)去减后端的 `started_at` —— 跨时间
        #     尺度相减, 板子的系统时钟歪着(硬复位后退回 51.8 天前)时结果
        #     是负数 ⇒ 被 clamp 成 00:00:00(整轮冻住); 系统时钟被校正之后
        #     又会跳成「2 个多小时」(实测)。
        #     ⇒ 后端把 `server_now` 一起发下去, 前端拿它当基准、用**浏览器的
        #     单调钟**往前推 ⇒ 不受系统时钟跳变影响。
        event.setdefault("server_now", self._now())
        for q in self.subscribers:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                # ⚠️ **不许静默丢**(2026-11-16 复查) —— 队列满 = 那个页面
                # 读得太慢(网络卡 / 页面挂着不动 / 工人开着好几个标签页)。
                # 以前这里是 `pass` ⇒ 事件**凭空消失**, 界面停在旧状态上,
                # 而日志里**一个字都没有** ⇒ 事后没人查得出「那条事件到底
                # 发出去没有」。
                # ⇒ ① 记一笔(丢了哪条事件、累计丢了几条);
                #   ② **把堆积的旧事件换成一条「重新对表」** ——
                #      快照里带着**每一项的结论**(见 snapshot())⇒ 前端补一次
                #      就能追上; 丢的只是中间的日志行。
                #      ⚠️ 换掉而不是丢掉: 丢掉的话界面永远停在旧状态,
                #      而「界面停在旧状态」= 工人看着**过期**的结论做决定。
                self._dropped_events += 1
                dropped = self._resync_queue(q)
                print(f"[runner] ⚠ WS 队列满(订阅者 {len(self.subscribers)} 个)—— "
                      f"丢掉一条事件 {event.get('type')!r}, 清掉积压 {dropped} 条, "
                      f"改发「重新对表」; 累计丢 {self._dropped_events} 条",
                      flush=True)

    def _resync_queue(self, q: asyncio.Queue) -> int:
        """队列满了 ⇒ 清掉积压的旧事件, 换一条「重新对表」。

        返回清掉了几条。

        为什么换而不是丢: 快照(`snapshot()`)里带着**每一项的结论**、
        当前项、轮次号 ⇒ 前端拿到就能把界面**一次补齐**; 而积压里的
        那些中间事件(逐项日志、进度)补齐之后也不影响判定。
        ⇒ 丢掉的只是日志行, 不是结论。
        """
        dropped = 0
        while True:
            try:
                q.get_nowait()
                dropped += 1
            except asyncio.QueueEmpty:
                break
        try:
            q.put_nowait({"type": "resync", "snapshot": self.snapshot(),
                          "server_now": self._now()})
        except asyncio.QueueFull:      # pragma: no cover —— 刚清空过, 不会满
            pass
        return dropped

    async def _note_db_write_failure(self, name: str, exc: Exception,
                                     where: str = "本轮"):
        """记一笔「这一项的结果没写进历史库」, 并报出去。

        ⚠️ **只报不改判**(2026-11-16 复查): 写库失败**不是**板子的毛病 ——
        这一项的结论本身照样成立(报告是按内存里的结果渲染的, 纸面上是齐的),
        只是**历史页里会缺这一行**。⇒ 报出去让人知道, 但**绝不许**把整轮
        判成不合格(误杀好板 > 漏判边缘板)。

        三个去处:
          ① WS 事件 `db_write_failed` ⇒ 界面上挂一条横幅(工人当场看得见);
          ② 日志行 ⇒ 事后查得到;
          ③ `self._db_write_failures` ⇒ 收尾时进 summary(存进库)、
             报告里印一块 ⇒ **历史页重开、手动重导报告**时也还看得见。
        """
        reason = repr(exc)
        self._db_write_failures.append(
            {"name": name, "where": where, "reason": reason})
        print(f"[runner] ⚠ 结果写库失败 ({where}, {name}): {reason}", flush=True)
        await self._broadcast({
            "type": "log",
            "name": name,
            "line": f"⚠ 结果写库失败 ({where}) (该项不会出现在历史里): {reason}",
        })
        await self._broadcast({
            "type": "db_write_failed",
            "name": name,
            "where": where,
            "reason": reason,
        })

    def snapshot(self) -> dict:
        w = self._operator_wait
        snap = {
            "run_id": self.run_id,
            # ⚠️ **快照也要带后端自己的「现在」** —— 页面刷新/WS 重连之后,
            #     前端是从快照恢复计时的。没有它, 刷新一下读秒就又退回用
            #     浏览器自己的系统时钟算 ⇒ 板子的时钟歪着时照样是 00:00:00
            #     或「2 个多小时」(跟 `_broadcast` 里那条同一个道理)。
            "server_now": self._now(),
            "status": self.status,
            "current_test": self.current_test,
            # §7.5: 让刷新/重连后的页面把「本项计时」接上。不带这两个值的话,
            # 工人跑到一半刷新, 界面就退回成没有预计时长的样子, 得一直等到
            # 这一项跑完才知道它到底要多久。
            "current_expected_sec": self._current_expected_sec,
            "current_started_at": self._current_started_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "mode": self.mode,
            "parent_run_id": self.parent_run_id,
            # §7.6 本轮的测试队列(执行顺序, 含还没跑到的)。前端靠它重建
            # 完整的逐项列表 —— 只靠 results 的话, 还没跑的项会整个消失。
            "test_queue": list(self.test_queue),
            # §8.2 这一轮有没有导出过 PDF。前端靠它决定按钮排里显示
            # 「打开 PDF 报告」还是「导出 PDF 报告」(§8.2 规定二选一,
            # 不同时出现)。重连后靠这个恢复, 否则重连完按钮会退化成
            # 「导出」, 工人以为这轮没出过报告。
            "pdf_path": self.pdf_path,
            # 这一轮记的 SN。⚠️ **不是**当前板子的 SN —— 重连时前端要显示的
            # 是「这一轮测的是哪台机器」, 那是这一轮开始时记下的值。
            "sn": self.sn,
            # 整轮异常终止的原因 (status=error 时有)。总结页要显示它 ——
            # 光看「0 通过 / 0 失败 / 0 跳过」没人知道出了什么事。
            "error": self.run_error,
            # §7.3: 页面刷新/重连后靠这一项把弹框重新显示出来。
            # 不带它的话, 工人刷一下页面, 后端还在等, 界面上却什么提示都没有,
            # 只能干看着「运行中」等到超时。
            "waiting_operator": (
                {
                    "name": w["name"],
                    "text": w["text"],
                    "attempt": w["attempt"],
                    "timeout_sec": w["timeout_sec"],
                } if w else None
            ),
            # ⚠️ 2026-11-20: **快照带上这一轮的 summary** —— 界面那句
            #   「这一轮未测了 N 项」(D17)是拿它算的 ⇒ 不带的话,
            #   工人**一按 F5 / 一重连**, 那句话就消失 ⇒ 而 D16 恰恰是
            #   要操作者「看着未测了几项」再决定传哪一份 ⇒ 刷新一下把
            #   这个提示弄丢了, 正是它要防的事。
            "summary": self.summary,
            "results": {
                name: {
                    "status": r.status,
                    "duration_sec": r.duration_sec,
                    "metrics": r.metrics,
                    "error": r.error,
                }
                for name, r in self.results.items()
            },
        }
        return snap

    async def start(self, config: dict):
        """启动一次完整测试运行 —— 真正的活儿在 `_start_body()` 里。

        这里只干两件事:
          ① **同步占位**(`self._starting = True`)—— 见 `start_mini()` 里的
             说明: 「闸门过了」和「真的开跑了」之间隔着 await ⇒ 那段时间里
             第二个 start()/start_mini() 会**同时**挤进来 ⇒ 两轮一起跑
             (后一个把前一个的 `self._task` 顶掉 ⇒ 前一轮的结果写不回去)。
          ② 把活儿交给 `_start_body()`; 它抛异常 ⇒ 占位自动放掉(不会把
             runner 永久卡成「开不了跑」)。
        """
        if self.status == "running" or self._starting:
            return {"ok": False, "error": "已有测试在运行"}
        self._starting = True
        try:
            return await self._start_body(config)
        finally:
            self._starting = False

    async def _start_body(self, config: dict) -> dict:
        """开跑前的准备(原来 start() 的正文)。

        config 格式:
        {
          "tests": {"cpu": {"enabled": true, "duration_sec": 60}, ... },
          "project_root": "...",
          ...
        }
        """
        self.cancelled = False
        self.results = {}
        self._logs = {}          # 新的一轮, 日志留档从头开始
        self._log_truncated = {}
        self.current_test = None
        # ⚠️ **开跑前先做一次「时钟体检 + 校正」**(2026-11-18)——
        #   有网 ⇒ 把权威时间(NTP)认下来 ⇒ 轮内时间线从此不看系统时钟;
        #   没网 ⇒ 照常跑(轮内一致性由时间线兜底)⇒ **体检失败不许影响开跑**。
        await self._clock_preflight()
        # ⚠️ **本轮的时间线**(起跑锚点 + 单调钟增量)⇒ 墙钟中途被 NTP
        #   拨一下, 轮内的时间戳/总耗时**不受影响**(2026-11-18 工人反馈)。
        self._timeline = clock.Timeline()
        self.started_at = self._now()
        self.finished_at = 0
        self.status = "running"
        self.mode = "full"
        self.parent_run_id = None
        # 每轮重新读一次 SN —— 产线上一台机器可能连着测很多轮, 上一轮的 SN
        # 不能想当然沿用。读不到就是 unknown, 报告里会打黄条提醒人工核对。
        self.sn = identity.get_sn()
        # §8.2 测试人员 / 批次: **本轮 config 里的优先**(前端每轮手填的姓名),
        # 没有才回落到全局 config.yaml 的 report 段。
        #
        # ⚠️ 不能只读 _report_cfg() —— 那是**全局 yaml**, 拿不到本轮手输的值。
        # 只读全局的话, 工人明明填了姓名, 报告里还是「未填写」, 而且日志上
        # 一点异常都没有(静默走默认值那条路)。
        _rep = config.get("report") or {}
        self.operator = _rep.get("operator") or _report_cfg().get("operator") or None
        self.batch = _rep.get("batch") or _report_cfg().get("batch") or None
        # ⚠️ §7.7「断电维修 ⇒ 必须全测」: 把这一轮的**开机 ID** 记进这一轮
        #   的 config ⇒ 以后比一下「这一轮的开机 ID」跟「现在的开机 ID」,
        #   就知道板子在这一轮之后有没有重启过 ⇒ 补测失败项还是必须全测。
        #   (开机 ID 跟墙钟无关 —— 这台板子的时钟会倒退几十天, 比时间戳不可靠。)
        config = dict(config)
        config[retest_gate.BOOT_ID_KEY] = retest_gate.current_boot_id()
        self.run_config = config
        self.run_error = None
        self.pdf_path = None
        # ⚠️ 2026-11-20: **这一轮的 summary 留在内存里** —— 页面刷新/重连
        #   之后, 界面那句「这一轮未测了 N 项」(D17)是从它算的 ⇒
        #   快照里不带 summary ⇒ **工人一按 F5, 那句话就没了**
        #   (而 D16 恰恰是要操作者「看着未测几项决定传哪一份」)⇒
        #   刷新一下就把这个提示弄丢了 ⇒ 快照必须带上它。
        self.summary = None
        # §7.6 队列**在开跑前**就定下来 —— 页面刷新/重连时靠它知道这一轮
        # 一共要跑几项、什么顺序(§7.6「运行态必须能靠快照恢复」)。
        self.test_queue = [
            n for n, _ in self._build_test_list(
                config.get("tests") or {}, config.get("order"))
        ]

        # 创建 DB 记录
        # ⚠️ **建库失败不许把 runner 卡在 running**(2026-11-16 复查):
        #   上面已经把 `self.status` 置成 "running" 了 ⇒ 这里一抛异常, 状态
        #   就**永远**停在 running ⇒ 之后每次开跑都被闸门挡住, 返回
        #   「已有测试在运行」⇒ **必须重启服务才能恢复** —— 工人看到的只是
        #   「点了没反应」, 日志上也没有一句能指路的。
        #   ⇒ 失败 ⇒ 状态复位成 error + 把真实原因原样报出去。
        #   (产线上真会发生: history.db 损坏 / 盘写满 / 盘被拔了一下。)
        try:
            self.run_id = await Database.create_run(config, self._run_meta())
        except Exception as e:
            traceback.print_exc()
            self.status = "error"
            self.run_id = None
            self.finished_at = self._now()
            self.run_error = (
                f"开跑失败: 历史库写不进去(库损坏 / 盘满 / 盘被拔了) —— {e!r}"
            )
            raise RuntimeError(
                "开跑失败 —— 历史库写不进去(库损坏 / 盘满 / 盘被拔了)。"
                f"这一轮**没有开始**, 板子没有受压。技术原因: {e!r}。"
                "请检查 U 盘和数据目录后重试。"
            ) from e
        # §9.3.4: 时钟是推算值时, 留一份**按轮**的旁挂文件 —— 报告据此打横幅。
        # (时钟正常时这里什么都不写。)
        clock.write_run_skew(self.run_id)
        await self._broadcast({"type": "run_started", "run_id": self.run_id,
                               "started_at": self.started_at})

        self._task = asyncio.create_task(self._run_all(config))
        return {"ok": True, "run_id": self.run_id}

    async def start_mini(self, parent_run_id: int, test_names: List[str]) -> dict:
        """启动 mini-run: 仅重跑指定 test_names (§7.7).

        - 创建新 run 记录, mini_of 指向 parent_run_id
        - 按父 run 的配置跑指定测试
        - 每个测试完成后, 结果**就地更新**回 parent run 的对应行
        - mini-run 自己也有独立 summary

        ⚠️ **闸门要「同步占位」**(2026-11-11 查出来的竞态):
           下面 `_start_mini_body()` 里, 从「取父轮配置」到「把 status 设成
           running」中间**隔着好几个 await**(取父轮、取父轮已试次数、
           建 mini 轮记录)⇒ 这段时间里 status 还是旧的 ⇒
           工人**连点两下「重测」**(或前端重复发请求)⇒ 两个 mini **都过了
           闸门** ⇒ 两轮重测一起跑, 第二个把第一个的 `self._task` 顶掉 ⇒
           第一轮的结果写不回父轮、轮次记录也乱了。
           ⇒ 占位必须**同步**做: 占位和放位之间一行 await 都没有 ⇒
           不可能有第二个 start_mini 插进来。
        """
        if self.status == "running" or self._starting:
            return {"ok": False, "error": "已有测试在运行"}

        if not test_names:
            return {"ok": False, "error": "test_names 不能为空"}

        # 校验 test_names 都已注册
        valid_names = [n for n in test_names if n in TEST_REGISTRY]
        if not valid_names:
            return {"ok": False, "error": f"未知测试项: {test_names}"}
        # 注册表里已经没有的项(后来被删掉的测试项)不能重测 —— 但**不能**因此
        # 把整次重测打回: 其余项照测, 把丢掉的项告诉前端, 由它显示出来。
        dropped_names = [n for n in test_names if n not in TEST_REGISTRY]

        self._starting = True
        try:
            return await self._start_mini_body(parent_run_id, valid_names,
                                                dropped_names)
        finally:
            self._starting = False

    async def _start_mini_body(self, parent_run_id: int,
                               valid_names: List[str],
                               dropped_names: List[str]) -> dict:
        # 拿父 run 配置 (用于复用 defaults 等)
        parent = await Database.get_run(parent_run_id)
        if not parent:
            return {"ok": False, "error": f"父 run id={parent_run_id} 不存在"}

        # 目标轮次本身可能是一轮重测(mini) —— 那就往上找到**最初那一轮**。
        # 合并永远回到最初那轮: 中间那轮重测轮只是过程, 不是归档对象。
        # (界面上本来就不给 mini 轮摆「重测」按钮, 这里是后端的兜底。)
        root_id = parent_run_id
        seen = {parent_run_id}
        while parent.get("mini_of"):
            up = parent["mini_of"]
            if up in seen:
                break
            seen.add(up)
            up_parent = await Database.get_run(up)
            if not up_parent:
                break
            parent = up_parent
            root_id = up

        # ⚠️ §7.7「断电维修 ⇒ 必须全测」(2026-11-23 用户定的)——
        #   **补测只跑失败项 + 没测到的项** ⇒ 原来「过了」的那几项**不会再跑**。
        #   而板子一旦**断电 / 被拆开修过**, 之前那几项「过了」的结论
        #   **已经不能代表现在这台板子**(环境变了)⇒ 只补测失败项, 最后那份
        #   报告会写成「全部通过」⇒ **把一块状态未知的板子当成合格的**。
        #   ⇒ 板子重启过(开机 ID 变了)⇒ 这一轮作废 ⇒ **必须全测**。
        #   (判据见 `server/retest_gate.py`; 界面那一半在 static/index.html。)
        # ⚠️ **闸门自己抛异常 ⇒ 说人话, 不抛 500**(2026-11-24 复核, 第七轮):
        #   原来这行**没有** try/except ⇒ 闸门一出错就变成 HTTP 500 ⇒
        #   前端只看得见「启动失败 (HTTP 500)」⇒ 工人**完全不知道**是闸门
        #   判的 ⇒ 服务日志里也没有指向闸门的线索。
        #   ⇒ 接住它 ⇒ 变成一次正常的「不能只补测几项」(fail-closed:
        #   判不出来时**不许**去动那一轮的结论)。
        try:
            gate = retest_gate.evaluate(parent)
        except Exception as e:
            print(f"[runner] ⚠ 补测闸门判不了 ({e!r}) —— "
                  f"这一轮不能只补几项, 请重跑整轮(全测)", flush=True)
            return {
                "ok": False,
                "error": ("现在判断不了这一轮能不能只补测几项 —— "
                          "请重跑整轮(全测)"),
                "reason_code": "gate_error",
                "need_full_test": True,
            }
        if not gate.get("allowed"):
            return {
                "ok": False,
                "error": gate.get("reason") or "这一轮现在不能只补测几项",
                "reason_code": gate.get("reason_code") or "",
                # ⚠️ **这个标志前端要用**: 它决定「总结页那个重测按钮」是
                #   藏起来, 还是摆一句「请重跑整轮」。
                "need_full_test": True,
            }

        # ⚠️ §7.7「补测只对**当轮**开放」(2026-11-23 用户定的:「现在我想把
        #   历史记录里面的重测去掉」)—— 界面那个入口撤了, **后端也不许对
        #   更早的轮次开补测**: 补测**只跑失败项 + 没测到的项** ⇒ 拿旧轮次里
        #   「过了」的那几项去凑「全部通过」⇒ 那一轮的结论根本不是现在这台
        #   板子现在的状态。
        #
        # ⚠️ **2026-11-24 复核(第七轮)**: 「判不出来」(历史库读不出来)
        #   现在**也拦** ⇒ 返回的是**结构化结果**, 码跟「不是当轮」**分开**
        #   ⇒ 现场能分清是「你点的是更早的一轮」还是「压根没查成」。
        cur_gate = await retest_gate.is_current_round(root_id, db_cls=Database)
        if not cur_gate.get("allowed"):
            return {
                "ok": False,
                "error": cur_gate.get("reason")
                         or retest_gate.REASON_NOT_CURRENT_RUN_TEXT,
                "reason_code": cur_gate.get("reason_code")
                               or retest_gate.REASON_NOT_CURRENT_RUN,
                "need_full_test": True,
            }

        # ⚠️ §7.7「重测只测试失败项和未测项目」(2026-11-23 用户原话)——
        #   **后端也要自己核一遍**, 不能只靠前端挑。
        #   前端那份 `retestableItemNames` 只是**方便工人**, 拿 curl 直接 POST
        #   一个 `passed` 的项名就能绕过去 ⇒ 那一项会被重跑一遍, 而且会把
        #   父轮的 summary / results 改掉(往这一轮里塞一条**来路不明**的结论)。
        #   ⇒ 判据跟前端**同一份口径**(`server/retest_gate.py`)。
        #
        #   父轮里:
        #     · failed / error / skipped / stopped ⇒ 没测成 ⇒ **可以**补测;
        #     · passed ⇒ 过了 ⇒ **不许**补测(白跑, 而且浪费产线时间);
        #     · 压根没有结果行、但在父轮的计划里 ⇒ 压根没测到 ⇒ **可以**补测;
        #     · 既没有结果行、也不在父轮的计划里 ⇒ 别的轮次的项 ⇒ **不许**补测。
        #     (⚠️ **2026-11-24 复核**: 原来这里写的是「父轮压根没有这一项 ⇒
        #      不许补测」, 跟 `retest_gate.parent_retestable_names()` 的**实现**
        #      对不上(实现是「有结果行且状态是没测成的 ⇒ 可以补测」)⇒ 已按
        #      实现改过来; 实现是对的 —— 那一项确实跑过、确实有结论。)
        retestable = retest_gate.parent_retestable_names(parent)
        # 注册表里已经没有的项(后来被删掉的测试项)同样不许补测。
        runnable = [n for n in valid_names if n in retestable]
        not_retestable = [n for n in valid_names if n not in retestable]
        if not runnable:
            return {
                "ok": False,
                "error": (
                    "这一轮没有可以补测的项 —— 只能补测「没测成」的项"
                    "(失败 / 出错 / 跳过 / 没跑到)。"
                    "要继续测, 请重跑整轮(全测)"
                ),
                "reason_code": "nothing_retestable",
                "not_retestable": not_retestable,
                "need_full_test": True,
            }

        parent_config = parent.get("config") or {}
        parent_tests = parent_config.get("tests", {})

        # 用父 run 中这些 test 的配置, 但**一律置 enabled=True**。
        #
        # 为什么不能照抄父轮那份 `enabled`: 那份 enabled 说的是「**首测那一轮**
        # 勾没勾这一项」, 而重测的挑项是**工人当场点名**的 —— 照抄的话,
        # 父轮那份配置里没有这一项(老库 / 配置结构变过)或者写着
        # enabled=false 时, 这一项会被 _build_test_list **悄悄滤掉** ⇒
        # 重测一轮**什么都没跑** ⇒ 没有任何结果合并回父轮 ⇒ 界面永远停在
        # 「⏳ 等待」。**静默地什么都不做比报错糟糕得多** —— 工人以为在重测,
        # 其实机器上什么都没发生。
        retest_tests_config = {}
        for n in runnable:
            pc = parent_tests.get(n)
            if not isinstance(pc, dict):
                pc = {}
            retest_tests_config[n] = {**pc, "enabled": True}

        self.cancelled = False
        self.results = {}
        self._logs = {}          # 新的一轮, 日志留档从头开始
        self._log_truncated = {}
        # 父轮逐项已经试过几次 —— 重测写回时 +1, 得到「第 N 次测试」。
        self._parent_attempt = {}
        try:
            self._parent_attempt = await Database.get_result_attempts(root_id)
        except Exception:
            traceback.print_exc()
            self._parent_attempt = {}
        self.current_test = None
        # 同主轮: 重测轮**也**走自己的时间线(墙钟中途被校时同样会乱)。
        await self._clock_preflight()
        self._timeline = clock.Timeline()
        self.started_at = self._now()
        self.finished_at = 0
        self.status = "running"
        self.mode = "mini"
        self.parent_run_id = root_id

        config = {
            "tests": retest_tests_config,
            "project_root": parent_config.get("project_root", ""),
        }
        config.update(Config.all())
        # ⚠️ 顺序要紧: 全局 config 要是也有 `tests:` 段, 上面这行 update 会把
        # 父轮那几项冲掉 —— mini-run 就变成「把整套再跑一遍」, §7.7 那个
        # 「重测失败项」的意义全没了(而且是**静默**的: 界面上只显示重测了 2 项, 机器上却
        # 跑了 12 项)。所以 tests 必须在 update **之后**再定死。
        config["tests"] = retest_tests_config

        # 重测轮的 SN **沿用父轮记录的**, 不重新读 /proc/cmdline —— 父轮才是
        # "当时测的是哪台机器"的权威记录。父轮没有(老库/当时没读到)才回读。
        self.sn = parent.get("sn") or identity.get_sn()
        # 测试人员同理**沿用父轮**: 重测的是同一轮里的失败项, 还是同一个
        # 人在测 —— 换成人反而会让「这一轮谁负责」对不上(父轮是这一轮)。
        self.operator = (parent.get("operator")
                         or _report_cfg().get("operator") or None)
        self.batch = (parent.get("batch")
                      or _report_cfg().get("batch") or None)
        # 重测轮自己也是一轮 ⇒ 同样记下**它**的开机 ID(跟父轮一般同一个)。
        # ⚠️ **闸门判的不是这一个** —— 闸门判的是**最初那一轮**(根轮)的开机 ID
        #   (根轮才是归档对象; 合并也永远回根轮)。这一份只是**留痕**:
        #   将来查「这一轮重测的时候板子是什么状态」用得上。
        config[retest_gate.BOOT_ID_KEY] = retest_gate.current_boot_id()
        self.run_config = config
        self.run_error = None
        self.pdf_path = None
        # ⚠️ 2026-11-20: **这一轮的 summary 留在内存里** —— 页面刷新/重连
        #   之后, 界面那句「这一轮未测了 N 项」(D17)是从它算的 ⇒
        #   快照里不带 summary ⇒ **工人一按 F5, 那句话就没了**
        #   (而 D16 恰恰是要操作者「看着未测几项决定传哪一份」)⇒
        #   刷新一下就把这个提示弄丢了 ⇒ 快照必须带上它。
        self.summary = None

        # ⚠️ **建库失败不许把 runner 卡在 running**(同 `_start_body` 那条):
        #   status 在上面已经置成 "running" ⇒ 这里一抛异常, 状态永远停在
        #   running ⇒ 之后连「重测」都开不了, 必须重启服务。
        try:
            self.run_id = await Database.create_mini_run(root_id, config,
                                                        self._run_meta())
        except Exception as e:
            traceback.print_exc()
            self.status = "error"
            self.run_id = None
            self.finished_at = self._now()
            self.run_error = (
                f"重测开跑失败: 历史库写不进去(库损坏 / 盘满 / 盘被拔了) —— {e!r}"
            )
            raise RuntimeError(
                "重测开跑失败 —— 历史库写不进去(库损坏 / 盘满 / 盘被拔了)。"
                f"这一轮**没有开始**, 板子没有受压。技术原因: {e!r}。"
            ) from e
        await self._broadcast({
            "type": "run_started",
            "run_id": self.run_id,
            "mode": "mini",
            "parent_run_id": root_id,
            # §10.5 计时起点 —— 前端顶栏那个读秒要用它(它跟报告里的
            # 「总耗时」是同一个数)。
            "started_at": self.started_at,
        })

        # mini-run 也按推荐顺序跑
        enabled_tests = self._build_test_list(
            config["tests"], explicit_order=config.get("order")
        )
        # §7.6 队列照样记下来 —— mini-run 重连后也得能重建出「只重测了哪几项」。
        self.test_queue = [n for n, _ in enabled_tests]
        self._task = asyncio.create_task(self._run_tests(enabled_tests, config, write_to_parent=True))
        return {
            "ok": True,
            "run_id": self.run_id,
            "parent_run_id": root_id,
            "tests": runnable,
            # 注册表里已经没了的项 —— 前端要显示出来, 别让工人以为
            # 「说好的 3 项怎么只测了 2 项」。
            "dropped_tests": dropped_names,
            # 父轮里**已经过了**的项 —— 这次**没**重测它们(用户原话: 「重测
            # 只测试失败项和未测项目」)。前端要显示出来, 别让工人以为
            # 「我点了 3 项怎么只测了 1 项」。
            "not_retestable": not_retestable,
        }

    async def _run_all(self, config: dict):
        tests_config = config.get("tests", {})
        enabled_tests = self._build_test_list(
            tests_config, explicit_order=config.get("order")
        )
        await self._run_tests(enabled_tests, config, write_to_parent=False)

    @staticmethod
    def _build_test_list(tests_config: dict, explicit_order: Optional[List[str]] = None) -> List[Tuple[str, Type[TestCase]]]:
        """根据推荐顺序或工人拖动后的顺序构建测试队列.

        §7.6 推荐顺序默认生效, 工人在 UI 拖动重排后用 explicit_order 覆盖.
        """
        enabled: List[str] = [
            n for n, cfg in tests_config.items()
            if cfg.get("enabled", False) and n in TEST_REGISTRY
        ]
        if explicit_order:
            # 用户拖动顺序: 仅保留 enabled 中存在的项
            names = [n for n in explicit_order if n in enabled]
            # 末尾补上推荐序但 explicit_order 漏掉的项
            for n in enabled:
                if n not in names:
                    names.append(n)
            return [(n, TEST_REGISTRY[n]) for n in names if n in TEST_REGISTRY]
        # 默认按 RECOMMENDED_ORDER
        names = [n for n in RECOMMENDED_ORDER if n in enabled]
        # 未知/新增测试项排在最后
        for n in enabled:
            if n not in names:
                names.append(n)
        return [(n, TEST_REGISTRY[n]) for n in names if n in TEST_REGISTRY]

    async def _inter_test_interval(self, next_name: str, total_sec: int) -> bool:
        """§7.6 静默期 + 取消感知.

        返回 True = 间隔正常完成(可以进下一项), False = 用户在静默期中止
        整轮. 前端监听 'between_tests' 事件后可显示「等待下一项...」提示.

        ⚠️ 静默期里两个键的含义**不一样**(2026-10-29):
          · 「停止」  = 整轮中止 → 返回 False, 后面所有项都跳过;
          · 「下一项」= 别等了, 直接进下一项 → 返回 True。
        ⚠️ 这里**不能**用 `self._is_cancelled()`: 它把「下一项」也算进去,
        而「下一项」在这里的意思是「快进」, 不是「停」—— 用错了会让工人
        按一下「下一项」把**整轮**停掉。
        """
        await self._broadcast({
            "type": "between_tests",
            "next": next_name,
            "duration_sec": total_sec,
        })
        for _ in range(total_sec):
            if self.cancelled:
                return False
            if self._skip_current:
                return True       # 「下一项」→ 不用等了
            await asyncio.sleep(1)
        return True

    def _global_attempt(self, name: str, attempt: int) -> int:
        """§7.7: 这一项是第几次尝试(累计口径)。

        首测 = 1, 第一次重测 = 2, 第二次重测 = 3。
        §7.3 的操作员原地重试(插卡 / 插网线)也算一次 —— 它确确实实又试了
        一遍, 计数不能假装没发生。

        base = 父轮那一项**之前**累计试过几次(重测轮从父轮已存的 attempt
        里取, 见 start_mini), 加上本轮试了几次(attempt) = 全局次数。
        base 不随写入变化 —— 所以同一轮里的第 2、3 次尝试写回去分别是
        base+2、base+3, 不会每次都从 base+1 重新数。

        完整轮次(不是重测轮)时 parent_run_id 是 None, base 取 0 ——
        这一轮里 §7.3 重试了几次就是第几次。
        """
        base = self._parent_attempt.get(name, 1) if self.parent_run_id else 0
        return base + attempt

    async def _run_one(
        self,
        name: str,
        cls: Type[TestCase],
        config: dict,
        write_to_parent: bool,
        attempt: int = 1,
    ) -> Tuple[TestResult, Optional[TestCase]]:
        """跑**一遍** name 这一项, 返回 (结果, 实例)。

        拆出来是因为 §7.3 要能原地重跑同一项 —— 「插上卡了, 再试一次」
        走的是同一个实例的第二次 run(), 而不是开一个 mini-run。
        返回实例是因为只有它才知道这个结果要不要问操作员。

        attempt: 第几次尝试 (§7.3 的重试)。**不是 1 就往已有日志后面接** ——
        头一次为什么不行(卡槽空的 / 网线没插), 恰恰是复盘时最要看的东西,
        只留最后一次就等于把前几次的证据扔了。
        """
        self.current_test = name
        # 「下一项」的请求标志在这里清零 —— 它只对**当前这一项**有效:
        # 下一项开跑时不能还留着上一个的「跳过」, 否则新的一项刚开跑就被
        # 判成跳过。
        self._skip_current = False
        # 实例先建出来: 要问它「本项预计多少秒」(见 TestCase.expected_seconds)。
        # 放在 try 外面是有意的 —— 没有子类定义 __init__, 构造不会抛。
        instance: Optional[TestCase] = cls()
        test_cfg = config["tests"].get(name, {})
        try:
            expected_sec = instance.expected_seconds(test_cfg)
        except Exception:
            # 预计时长只是个「安慰性数字」, 算不出来绝不能影响测试本身
            traceback.print_exc()
            expected_sec = None
        self._current_expected_sec = expected_sec
        self._current_started_at = self._now()
        await self._broadcast({
            "type": "test_started",
            "name": name,
            # None = 这一项没有可预期的时长 (WiFi / GPU / 网口 / HDMI / 风扇,
            # 时长由驱动和环境决定)。前端据此决定**不显示**计时条 ——
            # 显示一个编出来的秒数比不显示更糟。
            "expected_sec": expected_sec,
        })
        # ⚠️ **这一处写不进去 ⇒ 整轮就此夭折**(2026-11-16 复查时改过一次,
        #   又改回来了 —— 理由写在这里, 别再顺手改):
        #   这里写的是「这一项开始跑了」的标记, 是这一轮**第一次**落库。
        #   它写不进去 ⇒ **这一轮的结果一条都存不下来**(盘满 / 库锁 /
        #   库损坏) ⇒ 继续跑下去 = 白烧一整轮(有的项目是 8 小时), 最后
        #   界面上还显示「全部通过」, 而历史里**什么都没有**
        #   ⇒ **静默的假通过** —— 这比误杀更坏(§9.3: 静默的「通过」
        #   比明确的「失败」有害得多)。
        #   ⇒ 所以这里**让它抛**: 整轮的兜底会把这一轮判成 `error`,
        #     把原因「历史库写不进去」写进 `runs.error` ⇒ 界面看得见、
        #     报告上也有(§8.2「系统级错误」那块)⇒ 工人知道这轮不算数。
        #
        #   ⚠️ **跟下面「结论行」的写法不一样是有意的**:
        #     · 结论行写失败 ⇒ **只报不改判**(那一项的结论是**测出来的**
        #       真证据, 不能因为存不进去就改; 收尾那次写 run 行还有机会);
        #     · 这一行(开跑标记)写失败 ⇒ **整轮夭折**(整轮都存不下来,
        #       没有任何证据可以留)。
        await Database.upsert_result(
            self.run_id, name,
            status="running",
            started_at=self._now()
        )
        # mini-run 模式下, 父轮那一行也跟着动 —— 但**不许**把父轮原来的
        # **结论**抹成 running(§7.7「结论只能被结论替换」)。
        #
        # 为什么: 父轮那一项判过 failed, 那是**真证据**(卡真的挂死过);
        # 把它写成 running = 首测的结论当场蒸发, 而重测那一轮又完全可能
        # 没测出结论(工人按了暂停 / 卡槽是空的 / 操作员超时没接话) ⇒
        # 父轮那一项最后既不是 failed、也不是「没测成」, 整轮被判 passed ——
        # **假通过**, 坏板子被当合格品放行。
        #
        # 所以: 父轮那一行**有结论时原样留着**(界面显示的是「最后一次结论」,
        # 结论要等重测真的测出结论才换); 只在它本来就没有结论(没跑过/没跑到)
        # 时才写 running —— 那时界面显示旧状态本来也没意义。
        parent_prev_status = None
        if write_to_parent and self.parent_run_id:
            # ⚠️ 同上: 读父轮那一行也**不许**掀掉整轮 —— 读不到就当
            #   「父轮没有结论」(None 不在 CONCLUSION_STATUSES 里 ⇒ 走
            #   「写 running」那条路), 那一路本身也已经有 try 兜着。
            try:
                parent_prev_status = await Database.get_result_status(
                    self.parent_run_id, name
                )
            except Exception as e:
                traceback.print_exc()
                await self._note_db_write_failure(name, e, "父轮(读上一轮结论)")
                parent_prev_status = None
            if parent_prev_status not in CONCLUSION_STATUSES:
                try:
                    await Database.upsert_result(
                        self.parent_run_id, name,
                        status="running",
                        started_at=self._now()
                    )
                except Exception as e:
                    traceback.print_exc()
                    await self._note_db_write_failure(name, e, "父轮(开始标记)")

        ctx = TestContext(
            run_id=self.run_id,
            config=config,
            test_config=config["tests"].get(name, {}),
            on_progress=lambda pct, msg, n=name: self._on_progress(n, pct, msg),
            on_log=lambda line, n=name: self._on_log(n, line),
            is_cancelled=self._is_cancelled,
            on_metric=lambda k, v, n=name: self._on_metric(n, k, v),
            on_alert=lambda text, level="warn", seconds=0, n=name:
                self._on_alert(n, text, level, seconds),
        )

        # §7.3 的重试: 头一次的日志**接在后面**, 不是冲掉 —— 头一次为什么
        # 不行(卡槽空的 / 网线没插), 恰恰是复盘时最要看的东西。
        # (缓冲本身在 _run_tests_body 里, 进入这一轮 attempt 循环前清空。)
        if attempt > 1 and self._logs.get(name):
            self._logs[name].append(f"───── 第 {attempt} 次尝试 ─────")

        try:
            self._current_instance = instance   # 供 stop() 拿到真实实例去 kill 子进程
            self.results[name] = TestResult(status="running")
            # 「板子死在哪一项上」—— **起跑**就记一行(立刻 fsync)。
            # ⚠️ 记在**跑起来之前** —— 板子死在半路时, 后面那些行压根没机会写。
            if self._marker is not None:
                self._marker.start(name)
            t0 = time.monotonic()   # §9.3.4: 时长用单调钟, 墙钟跳变算不出负数
            result = await instance.run(ctx)
            result.duration_sec = time.monotonic() - t0
            self.results[name] = result
        except TestCancelled as e:
            # 用户中途按了「停止」→ 这一项记 **stopped**(§9.3), 不是 error。
            # 没跑完 ≠ 不合格: 记成 error 会把整轮判成 failed(2026-10-28)。
            result = TestResult(status="stopped", error=str(e) or "用户中途停止")
            self.results[name] = result
        except Exception as e:
            # ⚠️ **2026-11-12**: 以前是 `f"异常: {e!r}"` —— 报告上就一句
            #   `异常: RuntimeError('炸了')` ⇒ **普通工人看不懂**, 只能去翻
            #   日志。现在翻成人话, 并把原始信息留在最后。
            result = TestResult(
                status="error",
                error=humanize_exception(e, item=f"「{name}」这一项"))
            self.results[name] = result
        finally:
            self._current_instance = None
            # 这一项**跑完了**(不管结论是什么)—— 记一行「结束」。
            # ⚠️ 这一行**只在正常跑完时才写** ⇒ 「最后一行是『起跑』」就说明
            #    这一项没跑完 ⇒ 板子死在这一项上(收尾时据此判不合格)。
            if self._marker is not None:
                self._marker.done(name)

        # ── 工人主动打断了这一项 → 记 **skipped**(2026-10-29 新口径) ──
        #
        # 「停止」(整轮中止)和「下一项」(只跳当前项)在这一项上**结果一样**:
        # 这一项没跑完、关于被测设备没有任何结论 ⇒ 记 skipped(没测成)。
        # ⚠️ 但**已经测出来的结论不许改**: passed / failed 是**真证据**
        # (§9.3: 静默的「通过」比明确的「失败」有害得多) —— 工人点按钮的
        # 那一瞬间这一项刚好跑完了, 它的结论必须原样留着。
        if self.cancelled or self._skip_current:
            if result.status not in ("passed", "failed"):
                by_stop = self.cancelled
                result.status = "skipped"
                # 标记**为什么**跳的 —— 整轮判「已停止」就靠它
                # (db.decide_run_status 的 aborted 口径): skipped 也可能是
                # 「TF 卡没插」那种环境原因, 那种**不该**把整轮判成 stopped。
                result.metrics["skipped_reason"] = (
                    "aborted_by_user" if by_stop else "skipped_by_user")
                result.error = ("用户中止整轮测试, 本项未执行" if by_stop
                                else "用户跳过此项, 直接进入下一项")
                self.results[name] = result

        # ── **兜底**: 「没跑完 / 没测」但**一个字的原因都没有** ──
        #
        # ⚠️ 报告的「未测项明细」表对没写原因的项会印「(未记录原因)」⇒
        #   工人看到的是一句没头没尾的「已停止 / 未测」⇒ 不知道是自己按了
        #   停止, 还是这一项卡住了、还是**根本没去测**。
        # ⇒ 这里**统一补一句**。各测试项自己写好的原因**不会被覆盖**
        #   (这一段只补空的)。
        if result.status in ("stopped", "skipped") and not result.error:
            result.error = (
                "这一项**没跑完 / 没测成** —— 关于被测设备**还没有任何结论**。"
                "没跑完 ≠ 不合格: 补上料 / 复位之后可以重测这一项。"
            )
            self.results[name] = result

        # 日志以**runner 留档的这份**为准。
        #
        # 各项自己写的 result.log 是残缺的(七项不写, 写了的是截断过的末尾
        # N 行), 而 runner 留档的是**每一行**经过 on_log 的原文 —— 跟工人
        # 屏幕上一模一样。报告要能当证据用, 就得是这份。
        captured = self._logs.get(name) or []
        if captured:
            result.log = "\n".join(captured)
        # ⚠️ **核一次系统时钟有没有跳**(2026-11-18)—— 跳了**只记一笔**,
        #   不平移时间线(不平移 = 悄悄改数据)。这一笔最后进 summary ⇒
        #   报告上写一句中性的话, 让人知道「这一轮中途时钟被校正过」。
        self._check_clock()
        # 截断过就在指标里留个痕 —— 报告会把这句话印在那一项的日志后面。
        # 悄悄少一段 = 报告看起来是全的, 实际不是, 那比超长糟糕得多。
        if self._log_truncated.get(name):
            result.metrics["log_truncated"] = "是"
            result.metrics["log_kept_lines"] = LOG_MAX_LINES
            result.metrics["log_dropped_lines"] = self._log_truncated[name]

        # ── §11.2: sudo 没配免密 → 这一项判 **error**, 不是 failed ──
        #
        # 兜底。各测试项开头都有 `sudo_hint_if_unavailable` 先探一次(它现在
        # 真跑 `sudo -n true`), 所以这条路径平时走不到; 但万一某一项漏了那个
        # 预检, 运行期 `sudo -n` 要密码就会以 failed 收场 —— 工人看到「失败」
        # 会认定板子坏了, 送去返修; 实际是产线的权限配置没做好。
        # 报错口径不能混: failed = 设备不合格, error = 这一项没测成。
        if result.status == "failed" and is_sudo_password_error(
            (result.error or "") + "\n" + (result.log or "")
        ):
            result.status = "error"
            result.error = sudo_nopasswd_hint(result.error or result.log or "")

        # ── §11.2 补充: sudo **拒绝执行这一条命令** (白名单里没这条) ──
        # 跟上面那条是两回事: 免密是配了的, 但 sudoers 的命令白名单没覆盖到
        # 这一条。症状一样是 failed, 根因不同 ⇒ 文案也得不同, 否则工人会把
        # 「权限配置没覆盖到」算成「板子坏了」。
        # ⚠️ 别以为「U 盘版应用」会在这里翻车 —— 不会 (2026-11-05 实测):
        #   with_sudo() 一律先包一层 timeout, 而 sudo **只认最外层那条命令**
        #   (盘上的 fio 只是它的参数) ⇒ 设备版和 U 盘版**被授权的命令完全一样**
        #   ⇒ 产线现有的 sudoers 白名单继续有效, 不用为 U 盘版加任何东西。
        #   详见 server/tests/_tools.py 里那同一段说明(两处别再写岔)。
        if result.status == "failed" and is_sudo_not_allowed_error(
            (result.error or "") + "\n" + (result.log or "")
        ):
            result.status = "error"
            result.error = sudo_not_allowed_hint(result.error or result.log or "")

        common_fields = {
            "status": result.status,
            "finished_at": self._now(),
            "duration_sec": result.duration_sec,
            "metrics": result.metrics,
            "log": result.log,
            "error": result.error,
            # §7.7「第 N 次测试通过」—— 这一项是第几次尝试。
            # 累计口径与算法见 _global_attempt()。
            "attempt": self._global_attempt(name, attempt),
        }

        # 写 mini-run 自己的行。
        # **写库失败不许掀掉整轮** —— 结果照样广播给前端 (界面照样往下走),
        # 只是这一项没进历史。报告少一行远好过整个界面冻住: 工人看到的是
        # 「跑完了不出结果」, 什么线索都没有, 连是哪个测试出问题都无从判断。
        #
        # ⚠️ 2026-11-16 复查: 原来 mini 行跟父轮行在**同一个 try** 里 ⇒
        #   mini 行写失败时, **父轮那一行压根没写** —— 父轮的结论停在首测
        #   那一版(「failed」), 而重测其实已经过了 ⇒ 父轮永远判不合格,
        #   **好板子被误判返修**。⇒ 两行**各自一个 try**, 谁也不牵连谁。
        try:
            await Database.upsert_result(self.run_id, name, **common_fields)
        except Exception as e:
            traceback.print_exc()
            await self._note_db_write_failure(name, e, "本轮")

        # mini-run 模式下就地更新 parent run 的对应行
        if write_to_parent and self.parent_run_id:
            # ⚠️ 父轮那一行的 **`log` 一个字都不许动** —— 它是**首测的
            # 原始日志**, 是返修时最要看的证据(「当初为什么失败」)。
            # 重测的日志留在**重测轮自己的行**里(上面那句 upsert_result
            # 写的就是它), 报告要印的时候从那边读 —— 报告里也**单独一节**
            # 印重测日志, 不去改前面的「日志附录」(§7.7)。
            #
            # 所以这里**不能**把 log 一起写进父轮: 写了就是覆盖, 原始
            # 失败原因当场蒸发。父轮只更新「结论」那几个字段。
            parent_fields = {k: v for k, v in common_fields.items()
                             if k != "log"}
            # ⚠️ 而且: 重测这一轮**没测出结论**(skipped/stopped = 没测成)
            #    或者**工具自己崩了**(error)时, **不许**拿它覆盖父轮原来
            #    的结论 —— §7.7「结论只能被结论替换」。
            #    父轮那一项判过 failed(卡真的挂死过), 重测时卡槽是空的
            #    (操作员超时没接话 → 按跳过)就把 failed 洗成 skipped ⇒
            #    父轮不再有失败项 ⇒ 整轮判 passed ⇒ **假通过**。
            #    这种情况下父轮那一行**一个字都不改**: 状态/原因/日志/
            #    次数全部原样留着; 「重测没测成」这件事记在**重测轮自己
            #    那一行**里, 报告的「重测日志附录」里也印得出来。
            if (parent_prev_status in CONCLUSION_STATUSES
                    and result.status not in MEASURED_STATUSES):
                print(f"[runner] ⚠ 重测的 {name} 没测出结论({result.status}) —— "
                      f"父轮那一项的结论({parent_prev_status})原样保留",
                      flush=True)
            else:
                try:
                    await Database.upsert_result(
                        self.parent_run_id, name, **parent_fields
                    )
                except Exception as e:
                    traceback.print_exc()
                    await self._note_db_write_failure(name, e, "父轮")

        await self._broadcast({
            "type": "test_finished",
            "name": name,
            "result": {
                "status": result.status,
                "duration_sec": result.duration_sec,
                "metrics": result.metrics,
                "error": result.error,
            }
        })

        # 注意: 失败**不在这里**就定案 —— §7.3 允许原地重试,
        # 这一遍没过不代表最终没过。轮级判定统一在收尾时按 summary 算
        # (db.decide_run_status —— 唯一口径)。
        return result, instance

    async def _wait_for_operator(
        self, name: str, prompt: dict, attempt: int
    ) -> str:
        """§7.3 **真的停在原地**等操作员拍板。

        返回: "retest" / "skip" / "stop" / "timeout"。

        这是整个多项目流程里唯一一处「后端主动等」。之前没有它, 后端
        test_finished → 静默 3s → 下一项 test_started 一路跑到底, 工人
        还在弹框前犹豫, 后面两项已经跑完了 —— 于是屏幕停在 USB 上, 而
        HDMI 的结果早就写进库了, 日志和画面自然对不上。

        超时是必须的: 没人操作时自动往下走, 不能把整轮挂死。

        ⚠️ **等多久由提示自己说了算**(2026-11-09 工人要求):
          · `prompt["wait_sec"]` 有值 → **用这一条自己的**(卡槽空 /
            网线没插 = 30s: 工人 30 秒内插好就重测, 没插就**直接跳过**,
            不占着整轮等 5 分钟);
          · 没有 → 用全局 `flow.operator_wait_sec`(默认 300s, 给那些
            **真的需要人跑一趟**的项兜底)。
        ⚠️ **别用 int** —— 见下面那行注释(历史上 `int(0.5)` 被截成 0,
        「停下来等」直接失效, 症状和没写这个功能一模一样)。
        """
        flow_cfg = Config.get("flow", {}) or {}
        # **用 float, 不要 int** —— int(0.5) 是 0, 超时一旦被截成 0,
        # wait_for 会立刻抛 TimeoutError, 这个「停下来等」就等于没写,
        # 而且症状和原来的 bug 一模一样 (界面自己往下跑), 极难联想到配置。
        own = prompt.get("wait_sec")
        if own is None:
            timeout = float(flow_cfg.get("operator_wait_sec", OPERATOR_WAIT_DEFAULT_SEC))
        else:
            # 提示自己声明的等待上限 —— **只认正数**(0/负数当成没写,
            # 免得一个手滑把「等操作员」变成「不等」)。
            try:
                own_f = float(own)
            except (TypeError, ValueError):
                own_f = 0.0
            timeout = own_f if own_f > 0 else float(
                flow_cfg.get("operator_wait_sec", OPERATOR_WAIT_DEFAULT_SEC)
            )

        event = asyncio.Event()
        # 局部持有这个槽位对象的引用: finally 里会把 self._operator_wait
        # 清成 None, 但 decision 要在清空**之前**读出来。
        slot = {
            "name": name,
            "text": prompt.get("text", ""),
            "attempt": attempt,
            "timeout_sec": int(timeout),
            "event": event,
            "decision": None,
        }
        self._operator_wait = slot
        await self._broadcast({
            "type": "waiting_operator",
            "name": name,
            "text": prompt.get("text", ""),
            "attempt": attempt,
            "max_retest": OPERATOR_MAX_RETEST,
            "timeout_sec": int(timeout),
        })

        decision = "skip"
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            decision = slot["decision"] or "skip"
        except asyncio.TimeoutError:
            decision = "timeout"
            await self._broadcast({
                "type": "operator_wait_timeout",
                "name": name,
                "timeout_sec": int(timeout),
            })
        finally:
            self._operator_wait = None

        if self.cancelled:
            return "stop"
        return decision

    def answer_operator(self, decision: str) -> dict:
        """前端弹框上那两个按钮的落点: "retest" (已插好) / "skip" (跳过)。

        只是**唤醒**等待, 真正跑不跑下一项由 _run_tests 的主循环决定 ——
        决定只有这一个出口, 才不会出现「前端跳了、后端还在跑」那种错位。
        """
        w = self._operator_wait
        if w is None:
            return {"ok": False, "error": "当前没有在等操作员选择"}
        if decision not in ("retest", "skip"):
            return {"ok": False, "error": "decision 只能是 retest 或 skip"}
        if w.get("decision") is not None:
            # 已经拍过板了 (双击按钮 / 两个页签同时点)
            return {"ok": False, "error": "已经选择过了"}
        w["decision"] = decision
        w["event"].set()
        return {"ok": True, "decision": decision, "test": w["name"]}

    def _crash_summary(self, reason: str, enabled_tests=None) -> dict:
        """异常终止时给这一轮攒的 summary。

        ⚠️ 2026-11-16: 以前这里只写 `{"reason": ...}` ⇒ 报告里
        「已测 0 项 / 共勾选 0 项」—— 而工人明明勾了 9 项 ⇒ 纸上写着
        「共勾选了 0 项」, 读者会以为**压根没勾** ⇒ 跟事实差得远,
        也没法判断这一轮**测到哪儿了**。
        ⇒ 数字按**跑到哪儿**如实写: 跑出结论的几项算已测, 勾选的几项算共勾选,
           还没跑到的算「没跑到」。
        """
        executed = [r for r in self.results.values()
                    if r.status in ("passed", "failed", "error")]
        # 勾选数: 优先用**这一轮开跑的队列**(它就是勾选数), 没有就用
        # 传进来的 enabled_tests ⇒ 兜底是「跑到哪儿算哪儿」。
        planned = len(self.test_queue)
        if not planned and enabled_tests is not None:
            planned = len(enabled_tests)
        if not planned:
            planned = len(self.results)
        return {
            "total": len(executed),
            "passed": sum(1 for r in executed if r.status == "passed"),
            "failed": sum(1 for r in executed if r.status == "failed"),
            "error": sum(1 for r in executed if r.status == "error"),
            "skipped": sum(1 for r in self.results.values()
                           if r.status == "skipped"),
            "not_run": sum(1 for r in self.results.values()
                           if r.status == "stopped"),
            "planned": planned,
            "reason": reason,
        }

    async def _run_tests(self, enabled_tests, config: dict, write_to_parent: bool):
        """外层护栏: 保证**一定会**发出 run_finished。

        没有这层时, 内部任何一处没接住的异常都会让整个任务静默死掉 —— 最常见
        的就是写库失败(比如某项的 metrics 里混进一个 json 序列化不了的对象),
        它发生在 `_run_one` 的 try 之外, 一抛就把 `_run_tests` 整个掀掉。

        后果是: 前端永远收不到 run_finished, 界面就停在最后一个测试的画面上
        不动, 工人看着像卡死; 而后端日志里**什么都没有** —— 任务是
        `create_task()` 起的, 没人 await 它, 异常对象直接被 GC 掉, 连
        "Task exception was never retrieved" 都不一定打出来。

        这一层把异常兜住、记进日志、并以 status=error 正常收尾, 让操作员
        至少能看到「这一轮出问题了」和原因, 而不是面对一个冻住的界面。
        """
        # 「板子死在哪一项上」的现场记录 —— 开跑前就建好(头里记开机 ID)。
        # ⚠️ 建不出来也不能影响测试(那只是「加分项」) ⇒ 写端自己兜住异常。
        self._marker = ItemMarker(self.run_id)
        try:
            await self._run_tests_body(enabled_tests, config, write_to_parent)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            traceback.print_exc()
            print(f"[runner] 测试轮次异常终止: {e!r}", flush=True)
            self.status = "error"
            self.finished_at = self._now()
            self.current_test = None
            self.run_error = repr(e)
            # ⚠️ 2026-11-16: ① 异常原因**要落进库**(以前 finish_run 没传
            #    error ⇒ runs.error 是 NULL ⇒ 报告里那个「系统级错误」块
            #    永远不成立 ⇒ **纸面上看不出这一轮为什么崩**);
            #    ② summary **要带上数字**(以前只有 {"reason": ...} ⇒ 报告写
            #    「共勾选了 0 项」—— 工人明明勾了 9 项 ⇒ 纸上跟「压根没勾」
            #    一模一样 ⇒ 读者没法判断这一轮测到哪儿了)。
            summary = self._crash_summary(repr(e), enabled_tests)
            # ⚠️ 2026-11-20: 异常收尾**也**要记住 summary —— 快照里带着它,
            #   工人刷新页面照样看得到「这一轮测到哪儿了」(跟正常收尾一个道理)。
            self.summary = summary
            try:
                await Database.finish_run(
                    self.run_id, "error", summary, error=self.run_error
                )
            except Exception:
                pass
            await self._broadcast({
                "type": "run_finished",
                "status": "error",
                "summary": summary,
                "mode": self.mode,
                "parent_run_id": self.parent_run_id,
                # 总结页要显示「哪台机器、什么时候、出的什么事」(§7.2/§7.6)
                "sn": self.sn,
                # 起点也得带上 —— 界面上的总耗时是「结束 − 起点」算的,
                # 只给结束时间的话前端配不上起点(见下面正常收尾那条的说明)。
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "error": self.run_error,
            })
        finally:
            # 「板子死在哪一项上」的现场记录 —— 落文件、逐行 fsync,
            # 板子挂死时它还在(U 盘上)。收尾时靠它判断「板子死在哪一项上」
            # ⇒ 那一项判 failed(被测设备不合格), 而不是放行。
            # 详见 server/item_marker.py。
            if self._marker is not None:
                self._marker.close()

    async def _run_tests_body(self, enabled_tests, config: dict, write_to_parent: bool):
        if not enabled_tests:
            self.status = "error"
            self.finished_at = self._now()
            self.run_error = "未选择任何测试"
            # ⚠️ 2026-11-16: 原因**要落进库**(以前没传 error ⇒ runs.error
            #    是 NULL ⇒ 报告上那个「系统级错误」块永远不成立);
            #    summary 也要带数字(planned=0 ⇒ 报告写「共勾选了 0 项」
            #    —— 这次是**真的**没勾, 数字对得上)。
            summary = self._crash_summary(self.run_error, enabled_tests)
            # ⚠️ 2026-11-20: 同上 —— 异常收尾也要让快照带着 summary。
            self.summary = summary
            await Database.finish_run(
                self.run_id, "error", summary, error=self.run_error
            )
            await self._broadcast({
                "type": "run_finished",
                "status": "error",
                "summary": summary,
                "mode": self.mode,
                "parent_run_id": self.parent_run_id,
                "sn": self.sn,
                "started_at": self.started_at,
                "finished_at": self.finished_at,
                "error": "未选择任何测试",
            })
            return

        await self._broadcast({
            "type": "tests_planned",
            "tests": [{"name": n, "display_name": c.display_name} for n, c in enabled_tests]
        })

        # 操作员刚在弹框上拍过板 → 下一项**立刻**开始, 不再等静默期。
        # 静默期是给「结果出来没来得及看」的工人留的; 他已经看着结果点过
        # 「跳过」了, 再闷 5 秒正是「点了跳过却像没反应」的那种卡顿。
        immediate_next = False

        for i, (name, cls) in enumerate(enabled_tests):
            # §7.6 静默期: 第一项前不需要, 其余每项跑完后等 N 秒
            if i > 0 and not immediate_next:
                ok = await self._inter_test_interval(
                    enabled_tests[i][0], INTERVAL_BETWEEN_TESTS_SEC
                )
                if not ok:
                    # 用户在静默期中止, 后面所有项 skipped
                    break
            immediate_next = False

            # ── §7.3: 本项可能被要求重测若干次 (插卡 / 插网线) ──
            attempt = 1
            final_status = "pending"
            # 本项的日志留档从零开始 —— 几次尝试的日志会连着留 (见 _run_one),
            # 但**不能**把上一项的日志带过来。
            self._logs[name] = []
            self._log_truncated.pop(name, None)
            while True:
                result, instance = await self._run_one(
                    name, cls, config, write_to_parent, attempt=attempt
                )
                final_status = result.status

                # 「下一项」: 工人明确说了「下一项」→ **不等静默期**
                # (§7.6 的静默期是给「结果出来没来得及看」的人留的; 他已经
                #  说了「下一项」, 再闷 5 秒正是「点了像没反应」的那种卡顿)。
                if self._skip_current:
                    immediate_next = True

                # 这一步要不要停下来问人?
                prompt = None
                if instance is not None:
                    try:
                        prompt = instance.operator_prompt(result)
                    except Exception:
                        prompt = None

                # 达到重测上限 → 不再问了, 按当前结果往下走
                if not prompt or attempt > OPERATOR_MAX_RETEST:
                    if prompt and attempt > OPERATOR_MAX_RETEST:
                        await self._broadcast({
                            "type": "log",
                            "name": name,
                            "line": (
                                f"[{cls.display_name}] 已重测 {OPERATOR_MAX_RETEST} 次仍"
                                f"未就位, 不再等待, 按 skipped 计"
                            ),
                        })
                    break

                decision = await self._wait_for_operator(name, prompt, attempt)
                if decision != "retest":
                    immediate_next = True    # skip / timeout / stop → 马上进下一项
                    break

                attempt += 1
                await self._broadcast({
                    "type": "test_retesting",
                    "name": name,
                    "attempt": attempt,
                    "max_retest": OPERATOR_MAX_RETEST,
                })

            if self.cancelled:
                break

        # ── §9.3 行 1607: 中途停止时, 队列里**没跑**的项也要有状态 ──
        #
        # 「用户中途停止 → 已完成的项各按自身判定; 当前正在进行这项 stopped,
        #  其余未跑的项**也** stopped(区别于 skipped, 后者是用户主动跳)」。
        #
        # 以前这些项在 results 表里**连行都没有** —— 于是纸面上完全看不见:
        #   · 报告逐项段里没有它们 → 看报告的人不知道这轮到底测了什么
        #   · summary 的 total 却是勾选数 → 「合计 10 / 通过 2 / 其余全 0」,
        #     四个数加起来只有 2, 纸面报告对不上账
        # 现在给它们补 stopped 行: 进报告、进未测项清单、也能在界面上看到。
        if self.cancelled:
            await self._mark_remaining_skipped(enabled_tests)

        # ⚠️ **收尾前再核一次时钟**(2026-11-18) —— 整轮跑完这一刻也可能
        #   正好撞上一次校时 ⇒ 记下来(必须**在汇总之前**核, 否则这一笔
        #   就进不了 summary, 报告上也就看不见了)。
        self._check_clock()

        # ── 汇总 ──
        #
        # §9.2 的 total 精确口径: passed / failed / error 计入 total;
        # **skipped 与 stopped 都不计入**(没跑的项不该拉低通过率)。
        #
        # 以前 total 直接取 len(enabled_tests)(= 勾选数), 带来两个后果:
        #   ① 一轮全跳过 → total=10 而各状态计数加起来=0, 数字对不上
        #   ② 全跳过时判定落到「没有失败项」那一档 → 整轮判 **passed** ——
        #      一项都没测却给出「整体通过」的空报告, 而 §9.2 行 1587 明令
        #      「total=0 不得判 passed」。这是**假通过**, 比报错严重得多。
        # 现在 total = 实际执行并出结论的项数; 一项都没执行 → 整轮判 skipped。
        executed = [r for r in self.results.values()
                    if r.status in ("passed", "failed", "error")]
        # 「因用户中止整轮而跳过」的项数 (2026-10-29)。
        #
        # 为什么单独数: skipped 也可能是「TF 卡没插」「网线没插」那种**环境
        # 原因** —— 那种跳过**不该**把整轮判成「已停止」(那一项本来就没法测,
        # 别的项测完了就是测完了)。而工人按「停止」时跳掉的那些项, 是**整轮
        # 没跑完** —— 那些项**根本没测**, 不能因为别的项过了就宣布整体通过
        # (§9.3: 静默的「通过」比明确的「失败」有害得多)。
        aborted = sum(
            1 for r in self.results.values()
            if r.status == "skipped"
            and (r.metrics or {}).get("skipped_reason") == "aborted_by_user"
        )
        summary = {
            "total": len(executed),
            "passed": sum(1 for r in self.results.values() if r.status == "passed"),
            "failed": sum(1 for r in self.results.values() if r.status == "failed"),
            "error": sum(1 for r in self.results.values() if r.status == "error"),
            "skipped": sum(1 for r in self.results.values() if r.status == "skipped"),
            # 「没跑到」(中途停止时队列里剩下的)—— 单列, 不混进 skipped:
            # skipped 是**用户主动跳**的, stopped 是**没跑完**的, 两者含义
            # 不同(§9.3 行 1607 专门区分过)。
            "not_run": sum(1 for r in self.results.values() if r.status == "stopped"),
            # 「用户中止整轮」而跳掉的项数 (2026-10-29) —— 整轮判「已停止」
            # 靠它 (db.decide_run_status)。它是 skipped 的**子集**, 不是
            # 另一个桶: 数字对账 (各状态加起来 == 勾选数) 仍然成立。
            "aborted": aborted,
            # 勾选总数 —— 供界面/PDF 印「已测 M / 共勾选 K」(§9.2 行 1595)
            "planned": len(enabled_tests),
        }
        # ⚠️ 2026-11-16: **写库失败的项**记进 summary ⇒ 存进库(summary_json)
        #    ⇒ 历史页重开、手动重导报告时**也还看得见**这一条。
        #    ⚠️ 这**不改判定** —— 写库失败不是板子的锅(误杀好板 > 漏判边缘板);
        #    它只是告诉读者「历史里会缺这一行」。
        if self._db_write_failures:
            summary["db_write_failures"] = list(self._db_write_failures)
        # ⚠️ **这一轮中途时钟被校正过**(2026-11-18)—— 记进 summary ⇒
        #   存进库 ⇒ 历史页重开、手动重导报告时**也还看得见**。
        #   ⚠️ **只记, 不改判** —— 时钟跳变不是板子的锅(误杀好板 > 漏判边缘板);
        #   轮内的时间戳/总耗时本来就不受它影响(时间线那一层兜着)。
        if self._timeline is not None and self._timeline.jumps:
            summary["clock_jumps"] = list(self._timeline.jumps)
            summary["clock_note"] = self._timeline.summary()

        # 状态判定要在 summary 之后 —— 「一项都没执行」这件事只有算完
        # summary 才知道(total == 0)。
        #
        # ⚠️ 口径**只有一处**: `db.decide_run_status()` —— 跟重测合并
        # 时重算父轮用的是**同一个函数**(§7.7.2 第 2 条)。以前这里是**另写
        # 的一份**, 两份迟早走歪: 走歪的后果是「这一轮判 stopped, 重测合并
        # 时又被重算成 passed」—— 界面和报告当场打架。
        #
        # 「工人中途按了停止」也在这个口径里: 队列里没跑到的项都记 `stopped`
        # ⇒ not_run > 0 ⇒ 判 `stopped` ✓(§9.3)。
        #
        # ⚠️ 而「已经测出来的 failed/error」排在**最前面**(口径里的 ①):
        # 工人按了暂停**不许**把已经测出来的失败抹掉 —— 抹掉 = 坏板子被当成
        # 「没失败」放行(§9.3: 静默的「通过」比明确的「失败」有害得多)。
        # 2026-10-28 修: 以前 `self.cancelled` 排在最前面, 于是「测出失败
        # 之后工人按了暂停」那一轮判的是 stopped —— 板子真不合格的结论被
        # 工具的死盖住了。
        self.status = decide_run_status(summary)
        # ⚠️ 2026-11-20: **记住这一轮的 summary** —— 页面刷新/重连之后
        #   界面那句「这一轮未测了 N 项」(D17)要靠它(快照里带着它)。
        self.summary = summary

        self.finished_at = self._now()
        self.current_test = None
        # ⚠️ 2026-11-16: **把异常原因一起落库** —— 以前这里不传 error ⇒
        #    runs.error 永远是 NULL ⇒ 报告里那个「系统级错误」块
        #    (`{% if run.error %}`) 永远不成立 ⇒ **纸面上看不出这一轮出过事**。
        #    正常轮次 self.run_error 是 None ⇒ 行为不变。
        await Database.finish_run(self.run_id, self.status, summary,
                                  error=self.run_error)
        # §9.3.4: 收尾再落一次 —— 这一轮**从头到尾**用的都是推算值。
        clock.write_run_skew(self.run_id)

        # §8.2 收尾导出。**放在 finish_run 之后**: 万一导出卡住/失败, 库里
        # 这一轮已经是完整的 finished 状态, 历史页随时能看, 不受影响。
        await self._export_pdf(summary)

        # ── §7.7 合并: 重测轮跑完 → 结果并回被重测的那一轮 ──
        #
        # 顺序要紧:
        #   ① 在**这一轮自己的 PDF 导出之后** —— 合并会把 runner 的当前状态
        #      切到父轮, 切过去之后 self.results / self.pdf_path 都是父轮的,
        #      这一轮自己的报告就导不出来了。
        #   ② 在**广播 run_finished 之前** —— 广播出去的状态必须是**合并后**
        #      的(「5 通过 / 0 失败」), 不是重测轮自己那 2 项。
        merged_info = None
        if self.mode == "mini" and self.parent_run_id:
            merged_info = await self._merge_into_parent()

        event_status = self.status
        event_summary = summary
        event_run_id = self.run_id
        if merged_info:
            # 合并过: 工人看到的应该是**合并后**那条记录。只报重测轮自己的
            # 「2 通过」会让人以为这台机器只测了 2 项 —— 明明 5 项都测过了。
            event_status = merged_info["status"]
            event_summary = merged_info["summary"]
            event_run_id = merged_info["run_id"]

        await self._broadcast({
            "type": "run_finished",
            "status": event_status,
            "summary": event_summary,
            "mode": self.mode,
            "parent_run_id": self.parent_run_id,
            "run_id": event_run_id,
            # 总结页顶部要印「哪台机器、什么时候跑的」(§7.2)。快照恢复出来
            # 的总结页尤其需要这个 —— 那个总结页可能是**上一轮**的结果, 不标
            # 出来工人会以为刚刚又测了一遍。
            "sn": self.sn,
            # ⚠️ **起点也得带上** —— 界面上的总耗时是「结束 − 起点」算出来的,
            #    只给结束时间的话, 前端只能拿**上一条**事件里留下的起点来配 ——
            #    而合并重测(§7.7)时上一条是 `run_started`(重测轮的起点),
            #    这里却是父轮的结束时间 ⇒ 界面上那个数大得离谱。
            #    两个数一起发, 前端拿到的才是**同一轮**的一对。
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.run_error,
        })

        # 重置 mini-run 标志
        if self.mode == "mini":
            self.mode = "full"
            self.parent_run_id = None

    async def _mark_remaining_skipped(self, enabled_tests):
        """把队列里**没跑**的项标成 **skipped**, 并补上结果行。

        2026-10-29 新口径: 工人按「停止」时, **当前项和后面所有项都记跳过**
        (skipped = 用户主动让它别测)。以前这里记的是 stopped —— 现在
        「用户主动叫停」统一记 skipped; `stopped` 只留给「服务中途夭折、
        那一项没跑完」(§9.3)。

        为什么非补不可: 这些项以前在 results 表里**连行都没有**, 于是
          · 报告逐项段里没有它们 → 纸面看不出这轮到底测了什么
          · 界面把它们显示成「⏳ 等待」→ 工人以为还在排队
        补上之后, 它们既进报告的逐项段, 也进「未测项明细」清单。

        ⚠️ 每行都带 `metrics.skipped_reason = "aborted_by_user"` ——
        整轮判「已停止」就靠这个标记 (db.decide_run_status 的 aborted 口径):
        skipped 也可能是「TF 卡没插」那种环境原因, 那种**不**该把整轮判成
        stopped。

        ⚠️ 只在**用户主动停止**时补 —— 正常跑完的轮次, 每一项都跑过了,
        这里一个都不会动。
        """
        done = set(self.results)
        for name, cls in enabled_tests:
            if name in done:
                continue
            r = TestResult(status="skipped", error="用户中止整轮测试, 本项未执行")
            r.metrics["skipped_reason"] = "aborted_by_user"
            self.results[name] = r
            try:
                await Database.upsert_result(
                    self.run_id, name,
                    status="skipped",
                    started_at=self._now(),
                    finished_at=self._now(),
                    duration_sec=0.0,
                    metrics={"skipped_reason": "aborted_by_user"},
                    log="",
                    error=r.error,
                )
            except Exception:
                # 补行失败不该掀翻整轮 —— 收尾照常走, 只是少一行。
                traceback.print_exc()

    async def _merge_into_parent(self) -> Optional[dict]:
        """把 mini-run 的结果**合并回父轮** (§7.7)。

        mini-run 只把**逐项结果**就地写回了父轮 —— 父轮自己的 status /
        summary_json 还停在重测前那一份(「失败 3/5」), 它的 PDF 也还是失败
        那版。于是界面上逐项写着「通过」、汇总却写着「失败」, 报告更是直接错。

        这里把父轮按 §9.2 重算一遍, 并**重导它自己的 PDF**: 新报告 = 原来
        通过的项 + 这次新通过的项(逐项结果本来就在父轮的行里, 重导即是合并)。

        父轮的 PDF **原地覆盖**(文件名按父轮结束时间, 和原来那份同名) ——
        不另存新文件, 否则 reports/pdf/ 里会多出一份「失败版」旧报告,
        归档脚本可能捡走错的那一份。

        返回合并后的父轮信息; 失败返回 None。
        """
        parent_id = self.parent_run_id
        if not parent_id:
            return None

        # ① 父轮里残留的 running 行(中途被停的那一项) → stopped。
        #    不清掉的话, §9.2 的计数会凭空少一项(那行不算任何一档)。
        try:
            await Database.fix_stale_running(parent_id)
        except Exception:
            traceback.print_exc()

        # ② 按 §9.2 重算父轮的 status + summary
        merged = await Database.recompute_run(parent_id)
        if not merged:
            print(f"[runner] ⚠ 合并失败: 父轮 id={parent_id} 不存在", flush=True)
            return None
        status, summary = merged["status"], merged["summary"]

        # ③ 写回父轮(刷 updated_at → 历史列表里跳到最上面; 记一次重测)
        try:
            retest_count = await Database.apply_merge(parent_id, status, summary)
        except Exception:
            traceback.print_exc()
            retest_count = 1

        # ④ 重导父轮的 PDF(合并版)
        parent_run = None
        parent_results = []
        pdf_path = None
        try:
            parent_run = await Database.get_run(parent_id)
            if parent_run:
                parent_results = parent_run.get("results") or []
                run_for_pdf = dict(parent_run)
                run_for_pdf.pop("results", None)   # 逐项结果单独传
                run_for_pdf.pop("retest_runs", None)  # 重测轮单独传(下面)
                # §7.7: 重测轮的日志**不在**父轮的行里(父轮的 log 是首测的
                # 原始日志, 原封不动), 从重测轮自己那边读 —— 报告里**单独
                # 一节**印在「日志附录」后面, 不动前面那一节。
                # get_run 已经带上了这一轮底下的全部重测轮, 不用再查一遍。
                retest_runs = parent_run.get("retest_runs") or []
                pdf_path = await report.export_pdf(run_for_pdf, parent_results,
                                                  retest_runs=retest_runs)
                await Database.set_pdf_path(parent_id, pdf_path)
                print(f"[runner] 父轮 #{parent_id} 报告已合并重导: {pdf_path}",
                      flush=True)
                # §8.2.3 父轮这一份**也要**同步到 U 盘 —— 不然盘上留着的是
                # 重测**之前**那份(判 failed 的旧版), 而库里已经是合并后的
                # passed ⇒ 盘上那份跟库里那份对不上, 工人对着看会以为有一份
                # 是错的。父轮的 finished_at 没变 ⇒ 文件名一样 ⇒ **原地覆盖**,
                # INDEX.csv 里那一行也按「SN+开始时间」替换掉。
                await self._export_to_usb(pdf_path, run_for_pdf)
        except Exception as e:
            # §8.2 硬规则: 报告导出失败**不阻断**结果 —— 状态已经更新了,
            # 报告可以在历史页手动重导。绝不能因为导不出 PDF 就把整个合并掀翻。
            print(f"[runner] ⚠ 父轮 PDF 重导失败 (不影响合并结果): {e}",
                  flush=True)
            await self._broadcast({
                "type": "report_failed",
                "reason": str(e),
                "run_id": parent_id,
            })

        # ⑤ 把 runner 的「当前这一轮」切到父轮。
        #
        # 为什么要切: 合并之后, 工人看到的应该是**合并后**的那条记录 ——
        # 完整的逐项结果、合并后的计数、合并后的报告。切过去之后快照
        # (刷新页面 / WS 重连都靠它) 天然就是合并后的状态, 前端一行特判
        # 都不用写; 总结页也自动显示「5 通过 / 0 失败」而不是重测那 2 项。
        if parent_run:
            self.run_id = parent_id
            self.status = status
            self.started_at = parent_run.get("started_at") or self.started_at
            self.finished_at = parent_run.get("finished_at") or self.finished_at
            self.results = {
                r.get("test_name"): TestResult(
                    status=r.get("status") or "pending",
                    duration_sec=r.get("duration_sec") or 0.0,
                    metrics=r.get("metrics") or {},
                    log=r.get("log") or "",
                    error=r.get("error"),
                )
                for r in parent_results if r.get("test_name")
            }
            self.test_queue = [r.get("test_name") for r in parent_results
                               if r.get("test_name")]
            self.pdf_path = pdf_path
            self.sn = parent_run.get("sn") or self.sn
            self.operator = parent_run.get("operator") or self.operator
            self.batch = parent_run.get("batch") or self.batch
            # 配置快照也跟着切到父轮的 —— 这一轮(重测轮)的 config 里只有
            # 被重测的那几项, 留着它的话, 之后任何一次按当前状态导报告都会
            # 只印得出那几项的参数。
            self.run_config = parent_run.get("config") or self.run_config
            # ⚠️ **summary 也要切到父轮**(2026-11-20 复查)—— 上面把
            #   `results` / `test_queue` 全切成了**父轮**的, 而 `summary`
            #   还留着**重测轮自己**的(只测了那两项)⇒ 快照里「逐项结果」
            #   是父轮的 5 项、「summary」却是重测轮的 2 项 ⇒ 界面那句
            #   「这一轮未测了 N 项」算出来是 **0**, 而正确答案是父轮里
            #   真正没测成的项数 ⇒ **同一个页面上两处数字自相矛盾**,
            #   而操作者正是靠这个数字决定传哪一份(D16/D17)。
            #   ⇒ 合并完就把 summary 换成合并后的那份。
            self.summary = summary
            # 父轮那一列「系统级错误」在这一轮合并完就**过期**了 ——
            # 最常见的来源是收尾逻辑写的「服务重启, 这一轮中途夭折(没跑完)」。
            # 合并之后这一轮的结论已经重新判过(没测成的项补测了), 那句话
            # 不再成立; 留着的话, 总结页会「✅ 整体通过」和「⚠ 本轮异常终止」
            # **同时**摆出来 —— 同一屏上自相矛盾, 工人不知道该信哪个。
            # (库里那一列留着不动 —— 那是「这一轮确实被中断过」的历史事实;
            #  报告里也照样按「未被重测过」处理, 见 report.html.j2。)
            self.run_error = None

        # ⑥ 通知前端: 历史列表刷新(父轮跳到最上面)、展开的详情刷新
        await self._broadcast({
            "type": "parent_merged",
            "parent_run_id": parent_id,
            "run_id": parent_id,
            "status": status,
            "summary": summary,
            "pdf_path": pdf_path,
            "retest_count": retest_count,
        })

        return {
            "run_id": parent_id,
            "status": status,
            "summary": summary,
            "pdf_path": pdf_path,
            "retest_count": retest_count,
        }

    def _run_meta(self) -> dict:
        """create_run / create_mini_run 共用的身份字段。"""
        return {"sn": self.sn, "operator": self.operator, "batch": self.batch}

    def _report_dict(self, summary: dict) -> dict:
        """喂给 report.export_pdf 的 run 结构 —— 字段名和 db.get_run 对齐。"""
        return {
            "id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status,
            "sn": self.sn,
            "operator": self.operator,
            "batch": self.batch,
            "mini_of": self.parent_run_id,
            "error": self.run_error,
            "summary": summary,
            "config": self.run_config,
        }

    def _results_as_dicts(self) -> list:
        return [
            {
                "test_name": name,
                "status": r.status,
                "duration_sec": r.duration_sec,
                "metrics": r.metrics,
                "log": r.log,
                "error": r.error,
            }
            for name, r in self.results.items()
        ]

    async def _export_pdf(self, summary: dict):
        """§8.2 收尾自动导出 PDF。

        **本方法不抛异常** —— §8.2 硬规则: 报告导出失败**不阻断**测试结果。
        结果早在 `_run_tests_body` 里就写完库了, 报告只是附加产物; 失败就
        记日志 + 推一条 warning, 让工人知道"这轮没生成报告", 历史页还能
        手动重导。绝不能因为导出失败就把已跑完的一轮标成 error。
        """
        try:
            path = await report.export_pdf(
                self._report_dict(summary), self._results_as_dicts()
            )
        except Exception as e:
            # 兜 Exception 而不是只 catch report.ReportError: 渲染模板时的
            # KeyError / 磁盘满 / 权限问题同样不该掀翻收尾流程。
            self.pdf_path = None
            print(f"[runner] ⚠ PDF 导出失败 (不影响测试结果): {e}", flush=True)
            await self._broadcast({
                "type": "report_failed",
                "reason": str(e),
                "run_id": self.run_id,
            })
            return
        self.pdf_path = path
        try:
            await Database.set_pdf_path(self.run_id, path)
        except Exception as e:
            # 报告文件已经在磁盘上了, 只是没记进 DB。**这不算导出失败** ——
            # 别去删已经生成的文件, 论文档靠文件系统还能找到。
            print(f"[runner] ⚠ PDF 已生成但回写 DB 失败: {e}  ({path})", flush=True)
        print(f"[runner] PDF 报告: {path}", flush=True)
        await self._broadcast({
            "type": "report_ready",
            "path": path,
            "run_id": self.run_id,
        })
        # §8.2.3 报告自动存 U 盘 —— **在 PDF 导出成功之后**。
        # 插了 U 盘就自动放进去, 不问工人。
        await self._export_to_usb(path, self._report_dict(summary))

    async def _export_to_usb(self, pdf_path: str, run: dict):
        """§8.2.3 把报告拷到 U 盘(插了的话), 并更新盘上的 INDEX.csv。

        **绝不抛异常** —— 拷贝失败只记一条 warning + 推一条事件给界面。
        §8.2 的硬规则: 报告是**附加产物**, 它出问题**不许**改写测试结论。
        """
        try:
            res = await usb_export.export_report_to_usb(
                pdf_path, run,
                log=lambda m: print(f"[runner] {m}", flush=True),
            )
        except Exception as e:
            # usb_export 自己已经兜住了, 这是最后一道保险 —— 收尾流程
            # (已经入库、已经广播)绝不能被「拷 U 盘」这件事掀翻。
            print(f"[runner] ⚠ 存 U 盘失败 (不影响测试结果): {e}", flush=True)
            return
        if res.ok:
            print(f"[runner] {res.message}", flush=True)
        else:
            print(f"[runner] ⚠ {res.message} (不影响测试结果)", flush=True)
        await self._broadcast({
            "type": "usb_report_saved" if res.ok else "usb_report_missing",
            "path": res.directory,
            "filename": res.filename,
            "message": res.message,
            "run_id": self.run_id,
        })

    async def _on_progress(self, name: str, pct: float, msg: str):
        await self._broadcast({"type": "progress", "name": name, "pct": pct, "msg": msg})

    async def _on_log(self, name: str, line: str):
        # **完整留档** —— 报告的「日志附录」要的就是这个 (§8.2: 全量测试日志)。
        # 界面上看到的每一行, 报告里都得有 —— 屏幕上是全的、纸面上是半截的,
        # 那纸面这份就不能当证据用。
        buf = self._logs.setdefault(name, [])
        if len(buf) >= LOG_MAX_LINES:
            del buf[0]                       # 挤掉最早的一行, 保住最新的
            self._log_truncated[name] = self._log_truncated.get(name, 0) + 1
        buf.append(line)
        await self._broadcast({"type": "log", "name": name, "line": line})

    async def _on_metric(self, name: str, key: str, value):
        await self._broadcast({"type": "metric", "name": name, "key": key, "value": value})

    async def _on_alert(self, name: str, text: str, level: str = "warn",
                        seconds: float = 0):
        """界面上那条**显眼的大横幅**(不是日志行)。

        为什么日志不够: 屏幕马上要黑掉的时候, 工人的注意力在**屏上**,
        不在下面那框日志里 —— 而这一屏正是马上要变黑的那一块, 提示得
        出现在**进度条底下**、字号大、颜色重, 才抢得到那一眼。

        text 为空串 = **收起**横幅(倒计时走完、开始操作了)。
        seconds = 横幅上的倒计时秒数(0 = 不倒计时, 一直挂着直到被收起)。
        """
        await self._broadcast({
            "type": "alert", "name": name, "text": text,
            "level": level or "warn", "seconds": seconds,
        })

    async def stop(self):
        """「停止」: **中止整轮** —— 当前项和后面所有项都不跑了。

        2026-10-29 新口径: 当前项和后面所有项都记 **skipped**(用户主动让它
        别测), 整轮收尾后直接跳结果页。已经测出来的 passed / failed
        **原样保留**(真证据不许被「按了停止」盖掉, §9.3)。
        """
        if self.status != "running":
            return {"ok": False, "error": "没有正在运行的测试"}
        self.cancelled = True
        # §7.3: 正卡在「等操作员」时, 没有子进程可杀, 唤醒它的只有这一下。
        # 不唤醒的话「停止」会一直等到超时才生效, 工人看着什么都没发生,
        # 只好再点一次 —— 而第二次同样没反应。
        w = self._operator_wait
        if w is not None:
            w["decision"] = "stop"
            w["event"].set()
        # 通知当前正在跑的那一项 —— 靠真实实例, 子进程才会真被 kill 掉。
        # 取消标志本身通过 ctx.is_cancelled() 让各项自己检查退出点;
        # 这里是补刀: 让各项**立刻**停下, 而不是等它跑到下一个检查点。
        inst = self._current_instance
        if inst is not None:
            try:
                await inst.cancel()
            except Exception:
                pass
        return {"ok": True}

    async def skip_current(self):
        """「下一项」: 中止**当前这一项**, 记 skipped, 然后接着测下一项。

        2026-10-29 新增(与「停止」分开):
          · 「停止」  = 整轮中止 —— 当前项 + 后面所有项都不跑, 跳结果页;
          · 「下一项」= 只跳当前这一项 —— 后面**照常跑**。

        两种情况下**当前这一项**都记 skipped(没测成, 关于设备没有任何结论),
        区别只在后面那些项。

        两种现场:
          ① 正卡在「等操作员」(弹框问「插好了吗」)→ 那就是「跳过此项」
             这个决定本身(§7.3 的 skip), 唤醒等待即可;
          ② 有一项正在跑 → 打断它(杀子进程), 它自己会停下来。
        """
        if self.status != "running":
            return {"ok": False, "error": "没有正在运行的测试"}
        # ① 等操作员: 「跳过此项」= 进下一项 —— 跟弹框上那个按钮是一回事
        w = self._operator_wait
        if w is not None:
            if w.get("decision") is not None:
                return {"ok": False, "error": "已经选择过了"}
            w["decision"] = "skip"
            w["event"].set()
            return {"ok": True, "mode": "operator_skip"}
        # ② 有一项正在跑 → 打断它
        inst = self._current_instance
        if inst is None:
            # 没有正在跑的项 —— 多半是卡在两项之间的**静默期**。
            # 这时按「下一项」= 「别等了, 直接进下一项」: 记下标志,
            # 静默期会立刻结束 (见 _inter_test_interval)。
            self._skip_current = True
            return {"ok": True, "mode": "skip_wait"}
        self._skip_current = True
        try:
            await inst.cancel()
        except Exception:
            pass
        return {"ok": True, "mode": "skip_current"}

    async def _is_cancelled(self) -> bool:
        """当前这一项要不要停下来。

        ⚠️ 两个来源: 「停止」(整轮中止) 和「下一项」(只跳当前项) ——
        对**正在跑的这项**来说两者的动作是一样的(立刻停下)。区别在这一项
        **结束之后**: 「停止」整轮收尾, 「下一项」接着跑下一项。
        """
        return self.cancelled or self._skip_current


# 单例
runner = TestRunner()

"""统一时间源 —— **板子时钟不可信时, 归档也不能乱**。

**为什么要有这个模块** (2026-10-30)
    产线板子**开机时的系统时钟是假的**。同型号板子上实测出来的机制:
      · 开机时真正在设时钟的是 `fake-hwclock`(`/sbin/fake-hwclock load`)——
        它读 `/etc/fake-hwclock.data`, 把系统时钟设成那个时刻;
      · **那个文件只在「干净关机」时写**(service 的 ExecStop = `fake-hwclock save`)
        —— **硬复位 / 掉电根本走不到关机流程**;
      · ⇒ 板子每硬复位一次, 下次开机就回到「上次干净关机」那一刻
        (新板实测: **倒跳 42 天**);
      · 唯一能把它扳回来的是 `ntp.service` —— **产线网要是通不了外网,
        就没人扳了**。
    ⇒ **报告上的时间是错的** —— 归档按时间排序会倒挂, 纸质追溯对不上,
    SPC 拿这批数据算出来的过程能力全是废数。

**这个模块保证什么**(三条, **都不依赖 root、不依赖网络**)
    ① **时间戳单调不减** —— 就算墙钟是错的, 归档序列也不倒挂;
    ② **哪一轮的时间不可信, 说得清楚** —— 报告上明写「推算值」,
       不让人拿错时间去签字;
    ③ **时长永远是对的** —— 时长用单调钟算, 墙钟中途跳变不会算出**负数时长**。

**怎么做到的**
    维护一个**锚点**(`<数据目录>/logs/clock_anchor.json`): 存「此刻最可信
    的墙钟」。服务运行期间**每分钟存一次** ⇒ 硬复位最多丢掉「关机前
    一分钟内」那点时间, 而不是 42 天。下次开机发现墙钟比锚点还早 ⇒
    判定「时钟倒退了」, 之后所有时间戳用 `锚点 + (单调钟 − 锚点时的单调钟)`
    往后推 ⇒ 单调不减。

    ⚠️ **锚点必须存「现在」**(2026-11-06 实测): 存「最后一次有人问时间」
       的话, 服务空转的那段时间锚点会**冻着** ⇒ 下一轮服务的推算基准就
       停在几小时前 ⇒ 整个应用的时间比真实时间慢一大截(实测 2 小时 28 分)
       ⇒ 界面读秒直接变成「2 个多小时」。

**不做什么**(边界, 别越界)
    · **不改系统时钟** —— 那是 root 的事(`hwclock --hctosys` / NTP),
      要单独授权, 不该由一个报告模块偷偷干;
    · **不猜「真实时间」** —— 推算值只保证「不倒退」; 板子**关机那段时间**
      到底是多久**猜不出来**。所以报告上明写「推算值」, 不让人拿它当准点。
"""
import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Optional

from .config import Config
from .tests._tools import find_tool


#: **允许的时钟倒退容差**(秒) —— 小于这个就算「没倒退」。
#:
#: 为什么要有容差: NTP 校时偶尔会把时钟往回拨零点几秒(频率微调/闰秒),
#: 那种不该触发「倒退 42 天」那套推算 —— 否则每次校时都会把报告打成
#: 「推算值」, 反而把真时间标成了不可信。
SKEW_TOLERANCE_SEC = 300.0

#: 锚点文件里的格式版本 —— 以后改结构时好认。
ANCHOR_VERSION = 1

#: `fake-hwclock` 的路径 —— 板子用它**存/取**时间(见 `save_hwclock`)。
FAKE_HWCLOCK = "/sbin/fake-hwclock"

#: NTP 查询用的工具 —— `ntpdate -q` **只问不改**, 不需要 root。
#:
#: 为什么用 `ntpdate` 而不是 `chronyc`/`ntpq`: `ntpdate` 在 Ubuntu 20.04
#: 出货镜像里**自带**(`/sbin/ntpdate`), 而 `chronyc` 默认没装 ⇒ 用它才
#: 不必往产线镜像里塞新东西。
NTPDATE = "/sbin/ntpdate"

#: NTP 服务器的配置文件 —— 从里面读 `pool` / `server` 行。
NTP_CONF = "/etc/ntp.conf"

#: 校**系统时钟**用的 helper(root 拥有, 靠一条 sudoers 规则调用)。
#:
#: ⚠️ **这个文件由 postinst 装到包外面**(跟「删除应用」那个卸载脚本一个
#:    道理)—— 它得能被单独调用, 又不能是工人能改的(root:root 0755)。
#:    sudoers 那条规则**不由本包自动发**(发提权是厂里的事), 没放行时
#:    这一步只是「没校成」, 不影响任何结论。
CLOCK_SYNC_HELPER = "/usr/local/sbin/aging-test-clock-sync"

#: `ntpdate -q` 输出里要抓的那一段:
#:   `server 1.2.3.4, stratum 2, offset -0.002145, delay 0.03245`
_NTP_OFFSET_RE = re.compile(
    r"offset\s+(-?\d+(?:\.\d+)?)\s*,\s*delay\s+(\d+(?:\.\d+)?)")

#: **体检结果的保鲜期**(秒) —— 刚体检过就不重复问 NTP。
#:
#: 成功 ⇒ 300 秒(5 分钟): 网络通了之后, 5 分钟内下一轮就会重新校。
#: 失败 ⇒ 60 秒: 没网的时候别每轮都去等一遍超时(那会让工人以为「点了没反应」)。
PREFLIGHT_TTL_OK = 300.0
PREFLIGHT_TTL_FAIL = 60.0

#: 体检结果缓存(模块级) —— 上一次体检的时间和结果。
_preflight_cache: dict = {"at": 0.0, "result": None}

# ──────────────────── 模块状态 ────────────────────
#
# 「服务级别」的状态 —— **一次开机一份**。板子重启 = 服务重启 = 重新判定,
# 所以「这一轮跑的时候时钟歪没歪」这个结论, 天然就是开机级别的。
_mode = "wall"           # "wall"(系统时钟可信) | "estimated"(推算) | "synced"(按权威时间对齐)
_last_observed = 0.0     # 见过/产出过的**最大**墙钟 —— 永不回退
_ref_wall = 0.0          # 判定为「倒退」那一刻的参考墙钟
_ref_mono = 0.0          # 判定那一刻的单调钟
_skew_sec = 0.0          # 倒退了多久(秒)
_initialized = False

#: **要不要由这个进程维护锚点** —— 默认**关**。
#:
#: 为什么默认关: 锚点是**服务**的运行时状态(每分钟存一次), 不是库该随手
#: 写的东西。开发时数据根 = 代码根 ⇒ 「服务开着跑一轮」和「跑一次回归
#: 测试」会往**仓库里**落一个 `logs/clock_anchor.json` —— 仓库不是存放
#: 运行时数据的地方(实测 19 个回归用例都会落一个)。所以**只有服务进程
#: 明确开了它**才写; 读永远可以(读不写)。
#:
#: ⇒ 回归测试跑完, 仓库里一个文件都不多。
_anchor_writes = False


# ==================== 锚点文件 ====================
def anchor_path() -> Path:
    """锚点文件位置 —— 数据目录下的 `logs/`(和证据文件同处)。"""
    return Config.data_root() / "logs" / "clock_anchor.json"


def _read_anchor() -> Optional[float]:
    """读锚点里的「最后墙钟」—— 读不到就当没有(返回 None)。"""
    try:
        data = json.loads(anchor_path().read_text(encoding="utf-8"))
    except Exception:
        return None
    try:
        v = float(data.get("last_wall"))
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def enable_anchor(writes: bool = True) -> None:
    """让这个进程**负责维护锚点**(服务启动时开)。

    开了之后: 每分钟存一次 ⇒ 硬复位最多丢「关机前一分钟」那点时间。
    不开: 只读不写 —— 回归测试跑完, 仓库里一个文件都不多。
    """
    global _anchor_writes
    _anchor_writes = bool(writes)


def anchor_writes_enabled() -> bool:
    return _anchor_writes


def save_anchor(cur: Optional[float] = None) -> bool:
    """把「最近一次见到的墙钟」写进锚点文件。

    **每分钟存一次** —— 硬复位最多丢掉「关机前一分钟」那点时间, 而不是
    「上次干净关机」那 42 天。

    `cur` = **显式指定**要记的值(不给就算「此刻」)。`note_wall_clock()`
    喂进来一个「已知正确」的时间时用它 —— 那条路上**不能**再走 `now()`
    (它会拿板子自己的墙钟去比, 判定「时钟又倒退了」⇒ 把刚认下的真时间
    又推翻回去 ⇒ 推算模式永远结束不了)。

    写不进去就当没有(返回 False) —— 锚点只是保险, 写不进去**绝不能**
    把整个服务搞挂。
    """
    if not _anchor_writes:
        return False        # 没开维护 ⇒ 只读不写(见上面的 _anchor_writes)
    # ⚠️ **U 盘跟丢了 ⇒ 别往设备上写** —— 这正是「挂载点漂移」的**成因**:
    #   盘拔了以后服务照着旧路径往挂载点目录里写 ⇒ 那个目录永远非空 ⇒
    #   udisks2 下次插盘就往后排(AGING → AGING1)⇒ 漂移**自我强化**。
    #   ⇒ 跟丢的时候宁可不写(锚点只是保险), 也不能在设备上留东西。
    if Config.storage_lost():
        return False
    p = anchor_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        # ⚠️ **存「此刻的可信墙钟」, 不是「最后一次有人问时间」**
        #     (2026-11-06 实测, 症状: 界面读秒变成「2 个多小时」):
        #     `_last_observed` 只在有人调 `now()` 时才往前走 ⇒ 服务空转的
        #     那段时间它就**冻着** ⇒ 每分钟写一次的锚点也跟着冻着。
        #     实测: 服务 11:44 起, 跑完最后一轮是 11:56, 之后没再跑过测试
        #     ⇒ 锚点停在 `11:56:21` ⇒ 下一轮服务(14:24 起)拿这个当基准
        #     ⇒ **整个应用的时间比真实时间慢了 2 小时 28 分** ⇒ 顶栏读秒
        #     (浏览器自己的墙钟 − 后端的推算起点) 直接显示「2 个多小时」。
        #     ⇒ 锚点必须记「现在」: 推算模式下就是 `锚点 + 单调钟推出来的值`
        #     (它才是此刻最可信的墙钟), 墙钟模式下就是系统时钟本身。
        #
        # ⚠️ **模块还没判定过时**(`_initialized` 还是 False)⇒ 「可信墙钟」
        #     这个概念还不存在 ⇒ 用**原始墙钟**顶上。
        #     ⚠️ 之所以不直接调 `now()`: `now()` 在没判定过时会去调 `init()`,
        #     而 `init()` 是**读锚点**判时钟的 —— 「写锚点」去触发「读锚点」
        #     会绕成: 写锚点 → 读锚点 → 判成倒退 → 写锚点 ⇒ 存进去的值
        #     取决于**盘上那份旧锚点**, 而不是此刻。
        #     (服务启动时 `init()` 先跑, 它末尾会用判完的值重写一遍 ⇒
        #      落盘的最终值永远是对的。)
        if cur is None:
            cur = now() if _initialized else time.time()
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps({
            "version": ANCHOR_VERSION,
            "last_wall": round(cur, 3),
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S",
                                        time.localtime(cur)),
            "mode": _mode,
            "skew_sec": round(_skew_sec, 3),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(p))
        return True
    except Exception:
        return False


# ==================== 判定 ====================
def _skewed(raw: float) -> bool:
    """墙钟是不是比「已知值」还早 —— **判据只有这一处**。

    开机时比的是锚点(关机前最后一次记录), 运行中是比「见过的最大墙钟」;
    两条路共用这个判据 ⇒ 不会出现「开机认得出、运行中认不出」那种漏网。

    容差之内(≤ `SKEW_TOLERANCE_SEC`)不算倒退 —— NTP 校时拨零点几秒是
    正常现象, 不该把真时间标成不可信。
    """
    return raw < _last_observed - SKEW_TOLERANCE_SEC


def _enter_estimated(raw: float) -> None:
    """进入「推算模式」—— 从**最后一次可信的墙钟**往后推。"""
    global _mode, _ref_wall, _ref_mono, _skew_sec
    _mode = "estimated"
    _ref_wall = _last_observed
    _ref_mono = time.monotonic()
    _skew_sec = max(_skew_sec, _last_observed - raw)


def init() -> dict:
    """服务启动时调一次 —— 读锚点、判定系统时钟是不是倒退过。

    判定结果同时决定「这一轮的时间戳可不可信」⇒ 报告据此打不打黄条。
    """
    global _mode, _last_observed, _ref_wall, _ref_mono, _skew_sec, _initialized
    raw = time.time()
    anchor = _read_anchor()
    # 先把「已知值」摆好 —— 锚点(关机前最后一次记录)比墙钟可信。
    _last_observed = anchor if anchor else raw
    _skew_sec = 0.0
    if _skewed(raw):
        # 开机就发现墙钟比「关机前最后一次记录」还早 ⇒ 板子硬复位过,
        # 系统时间被退回到了上次干净关机那一刻 ⇒ 后面全用推算值。
        _enter_estimated(raw)
    else:
        _mode = "wall"
        _ref_wall = raw
        _ref_mono = time.monotonic()
    _initialized = True
    save_anchor()
    st = status()
    if st["skew_detected"]:
        print(f"[clock] ⚠ 系统时钟比上次记录倒退 {st['skew_days']:.1f} 天 "
              f"(板子硬复位过) ⇒ 本次运行的时间戳用推算值(只保证不倒退)",
              flush=True)
    return st


# ==================== 取时间 ====================
def now() -> float:
    """**可信的墙钟**(秒) —— 时钟倒退时给推算值。

    **所有要落库/上报告的时间戳都必须走这里**, 别直接用 `time.time()`。
    """
    global _last_observed
    if not _initialized:
        init()
    if _mode in ("estimated", "synced"):
        # 「推算值」和「按 NTP 对齐过的值」**都不看系统时钟** ——
        # 时间线 = 锚点 + 单调钟增量 ⇒ **系统时钟中途怎么跳都不影响**。
        # (2026-11-18: 工人反馈「测试中途连上网同步时间, 记录的时间就乱了」
        #  —— 根因就是这里在 "wall" 模式下直接照抄系统时钟。)
        val = _ref_wall + (time.monotonic() - _ref_mono)
    else:
        raw = time.time()
        if _skewed(raw):
            # **运行中途**时钟被往回拨了(又复位了一次 / NTP 回拨)
            _enter_estimated(raw)
            val = _ref_wall + (time.monotonic() - _ref_mono)
        elif raw > _last_observed:
            val = raw
        else:
            # 小幅回拨或持平 —— 不许往回退(归档序列不许倒挂)
            val = _last_observed
    if val > _last_observed:
        _last_observed = val
    return val


def monotonic() -> float:
    """单调钟 —— **算时长只能用这个**。

    墙钟在运行中途跳变(哪怕只是 NTP 拨了零点几秒)都会让
    `结束 − 开始` 变成负数; 单调钟不会。
    """
    return time.monotonic()


def raw_now() -> float:
    """原始 `time.time()` —— 只用来**展示**「系统时钟本身歪了」, 别拿来记时间戳。"""
    return time.time()


#: **墙钟跳变**的判定门槛(秒) —— 墙钟比单调钟多走(或少走)超过这个数,
#: 才算「跳了」。
#:
#: 为什么不是 0: NTP 的**微调**(slew)本来就一点点, 闰秒/频率微调也会让
#: 墙钟和单调钟差零点几秒 —— 那些**不该**被判成「时钟跳变」(否则每次校时
#: 都留一句警告, 多了就没人看了)。2 秒是个「肯定不是微调」的门槛。
WALL_JUMP_TOLERANCE_SEC = 2.0


class Duration:
    """一段「时长」的测量 —— **时长走单调钟**, 墙钟跳变单独记账。

    **为什么要有这个类** (2026-11-12 产线反馈: 内存项日志里「已用 Ns」
    突然飙到几百万秒):

      · 本板的系统时钟是 `fake-hwclock` 管的 —— 那个文件**只在干净关机时
        写** ⇒ 每硬复位一次, 下次开机就退回「上次干净关机」那一刻
        (新板实测: **倒跳 42 天**);
      · 把它扳回来的是 `ntp.service` —— 开机联网后**往前拨**一次。
        而**内存项是整个流程的第一项**(runner 的 `RECOMMENDED_ORDER`),
        那一下**正好落在内存项跑着的时候**;
      · ⇒ 用墙钟算出来的时长跟着跳: 日志里冒出「已用 3600000s / 预计
        60s」, 而**进度条上的百分比还是按真实进度算的** ⇒ 工人一比就知道
        「条和文案对不上」;
      · ⇒ 更要命的是 GNU `timeout` 用的是 **CLOCK_REALTIME**(墙钟,
        strace 实测: `timer_create(CLOCK_REALTIME, …)`)—— 墙钟往前拨,
        `timeout` 就**提前**到点 ⇒ 内存项只跑了几秒就被掐断, 而旧代码把
        那当成「跑满挂钟」(预期行为)⇒ **静默的假通过**(§9.3 点名的
        危险失效模式)。

    ⇒ 所以规矩是: **时长一律用单调钟**; 墙钟跳变**记下来、说出来**,
      但**不许混进时长**。

    用法::

        sw = Duration()
        ...
        elapsed = sw.elapsed          # 单调钟 —— 永远是对的
        if sw.jumped:
            log(sw.jump_text())       # 墙钟被校正了 —— 说清楚, 但不影响判定
    """

    def __init__(self) -> None:
        self._m0 = time.monotonic()
        self._w0 = time.time()

    @property
    def elapsed(self) -> float:
        """已经过了多少秒 —— **单调钟**, 墙钟跳变算不出负数, 也不会飙。"""
        return time.monotonic() - self._m0

    @property
    def wall_jump(self) -> float:
        """墙钟比「真实流逝」多走了多少秒。

        正数 = 墙钟**往前跳**了(NTP 把倒跳的时钟拨了回来);
        负数 = 墙钟**往回跳**了(又校回去了一点)。
        """
        return (time.time() - self._w0) - self.elapsed

    @property
    def jumped(self) -> bool:
        """墙钟有没有「跳」过(超过 `WALL_JUMP_TOLERANCE_SEC`)。"""
        return abs(self.wall_jump) > WALL_JUMP_TOLERANCE_SEC

    def jump_text(self) -> str:
        """墙钟跳变的一句话说明(给日志用)。没跳就返回空串。"""
        if not self.jumped:
            return ""
        jump = self.wall_jump
        direction = "往前" if jump > 0 else "往回"
        return (f"系统时钟在测试中途被校正了(墙钟{direction}跳了 {jump:.0f} 秒)"
                f" —— 时长按**单调钟**算, 不受影响; 但 `timeout` 走的是墙钟, "
                f"可能被提前收尾")


def note_wall_clock(ts: float) -> bool:
    """登记一个「已知正确」的墙钟 —— 只接受往前的。

    以后要是接上 NTP / 手动校时, 用这个把真时间喂进来, 锚点立刻跟上,
    推算模式随即结束。喂进来的时间比已知值还早 ⇒ 忽略(那还是歪的)。
    """
    global _mode, _last_observed, _ref_wall, _ref_mono, _skew_sec
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return False
    if ts <= 0 or ts <= _last_observed:
        return False
    _mode = "wall"
    _last_observed = ts
    _ref_wall = ts
    _ref_mono = time.monotonic()
    _skew_sec = 0.0
    # ⚠️ **显式写 `ts`** —— 不能走 `save_anchor()` 默认那条路(它算「此刻」
    #   会调 `now()`, 而 `now()` 拿**板子自己的墙钟**去比 `_last_observed`
    #   ⇒ 刚认下的这个真时间比墙钟靠后 ⇒ 被判成「时钟又倒退了」⇒ 又回到
    #   推算模式 ⇒ **推算模式永远结束不了**(这正是 `note_wall_clock()`
    #   要干的事)。
    save_anchor(cur=ts)
    return True


# ==================== 认下「权威时间」 ====================
def calibrate(ts: float) -> bool:
    """把一个**权威**的墙钟(比如 NTP 问出来的)认下来 —— **方向不限**。

    **跟 `note_wall_clock()` 的区别**(两个都留着, 各管一路):
      · `note_wall_clock()` 只接受**往前**的时间 —— 它喂的是「有人手工
        校过的时间」, 方向不对就说明那还是歪的 ⇒ 拒收;
      · `calibrate()` 接受**任何方向** —— 它认的是 NTP 的**权威值**:
        系统时钟比它快 51 天, 也是**它对**。

    认下之后模式变成 `synced`:
      · 时间线 = 权威时间 + 单调钟增量 ⇒ **系统时钟再怎么跳都不影响**
        (这条正对着「测试中途 NTP 把时钟拨了一下, 记录的时间就乱了」);
      · 报告**不打**「推算值」黄条 —— 这个时间是被核对过的, 不是猜的。
    """
    global _mode, _last_observed, _ref_wall, _ref_mono, _skew_sec, _initialized
    try:
        ts = float(ts)
    except (TypeError, ValueError):
        return False
    if ts <= 0:
        return False
    _mode = "synced"
    _last_observed = ts
    _ref_wall = ts
    _ref_mono = time.monotonic()
    _skew_sec = 0.0
    # ⚠️ **认下真时间 = 这个模块已经判定过了** —— 必须把 `_initialized`
    #   置上。否则 `now()` 会因为「还没判定过」去调 `init()`, 而 `init()`
    #   会**按锚点重新判一遍** ⇒ 把刚认下的 `synced` 模式又改回 `wall`
    #   ⇒ 认下的真时间白认(系统时钟再跳一下就又乱了)。
    _initialized = True
    # ⚠️ 显式写 `ts` —— 跟 `note_wall_clock()` 同理: 不能走 `save_anchor()`
    #    默认那条路(它算「此刻」⇒ 拿**歪着的**系统时钟去写锚点 ⇒
    #    锚点里存的是歪值 ⇒ 下次开机又倒推回去)。
    save_anchor(cur=ts)
    return True


# ==================== 开跑前: 时钟体检 + 校正 ====================
def ntp_servers(conf_path: Optional[str] = None, limit: int = 4) -> list:
    """从 `ntp.conf` 里读 NTP 服务器 —— **只读配置, 不联网**。"""
    path = conf_path or NTP_CONF
    out: list = []
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        # 只认 `pool` / `server` 两行 —— 别的行(`driftfile` / `restrict`…)
        # 不是服务器, 拿它去问 NTP 只是白等超时。
        if parts[0] in ("pool", "server") and len(parts) >= 2:
            host = parts[1]
            if host and host not in out:
                out.append(host)
            if len(out) >= limit:
                break
    return out


async def ntp_offset(server: str, timeout: float = 3.0) -> Optional[float]:
    """问一个 NTP 服务器「你比我快/慢多少秒」—— **只读查询**。

    返回 offset(秒; 正数 = 服务器比我快) 或 None(问不到)。

    ⚠️ **只读**: 用的是 `ntpdate -q` —— 它只打印偏差, **不改系统时钟**,
       也不需要 root ⇒ 产线没网时这条命令只是失败, 没有任何副作用。
    """
    exe = find_tool("ntpdate") or NTPDATE
    if not exe or not os.path.exists(exe):
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, "-q", server,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except Exception:
        return None
    try:
        rc = proc.returncode
    except Exception:
        rc = 1
    if rc != 0:
        return None
    text = (out or b"").decode("utf-8", errors="replace")
    best = None
    for line in text.splitlines():
        m = _NTP_OFFSET_RE.search(line)
        if not m:
            continue
        off = float(m.group(1))
        delay = float(m.group(2))
        # 延迟最小的那个最可信(同一台服务器可能有多条应答)。
        if best is None or delay < best[1]:
            best = (off, delay)
    return None if best is None else best[0]


async def sync_system_clock(server: str, timeout: float = 20.0) -> str:
    """**把系统时钟本身**也校过来 —— 走 root 拥有的 helper。

    返回: "synced" / "failed" / "unavailable"。

    ⚠️ **为什么需要这一步**(别以为有了「权威时间线」就够了):
      GNU `timeout` 走的是 **CLOCK_REALTIME**(墙钟)—— 墙钟往前拨,
      `timeout` 就**提前**到点 ⇒ 那一项只跑了几秒就被掐断, 而旧代码把
      那当成「跑满挂钟」(预期行为)⇒ **静默的假通过**(§9.3 点名的危险
      失效模式)。⇒ 光有自己的时间线**救不了 `timeout`** ⇒ 系统时钟本身
      得准。

    ⚠️ **没装 helper / sudoers 没放行 ⇒ 只是「没校成」**:
      返回 "unavailable", 什么都不改, 也不报错 —— 产线十有八九没这条
      提权, 但**没有它照样能测**(时间线那一层兜着)。
    """
    helper = Path(CLOCK_SYNC_HELPER)
    if not helper.is_file():
        return "unavailable"
    if find_tool("sudo") is None:
        return "unavailable"
    try:
        proc = await asyncio.create_subprocess_exec(
            "sudo", "-n", str(helper), server,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(proc.wait(), timeout=timeout)
        return "synced" if proc.returncode == 0 else "failed"
    except Exception:
        return "failed"


async def preflight(timeout: float = 3.0, force: bool = False) -> dict:
    """**开跑前**的「时钟体检 + 校正」(2026-11-18 新增)。

    做三件事:
      ① 问 NTP 问出「我比真时间差多少」(只读, `ntpdate -q`);
      ② 问到 ⇒ 把权威时间 `calibrate()` 进来 ⇒ 我们的时间线从此不看
         系统时钟 ⇒ **中途再被 NTP 拨一下也不影响记录**;
      ③ 有 root helper ⇒ **连系统时钟一起校**(救 `timeout` 那个坑)。

    返回:
        {
          "ntp": {"ok": bool, "offset": float, "server": str, "detail": str},
          "calibrated": bool,     # 时间线是不是已经按权威时间对齐
          "system_clock": str,    # synced / failed / unavailable
          "note": str,            # 给界面/日志的一句话(**中性**, 不吓人)
        }

    ⚠️ **没网不许失败**: 产线十有八九没外网 ⇒ 这一步只是「没校成」,
       后面照样跑测试(时间按板子自己的时钟算, 轮内一致性由 `Timeline` 兜底)。

    ⚠️ **有保鲜期**: 刚体检过就别重复问(问 NTP 要等超时)⇒ 成功的
       结果放 5 分钟, 失败的结果放 1 分钟(网络刚通就能很快重试)。
    """
    now_mono = time.monotonic()
    cached = _preflight_cache.get("result")
    if not force and cached:
        age = now_mono - float(_preflight_cache.get("at") or 0.0)
        ttl = PREFLIGHT_TTL_OK if cached.get("ntp", {}).get("ok") \
            else PREFLIGHT_TTL_FAIL
        if age < ttl:
            return dict(cached)

    res = {
        "ntp": {"ok": False, "offset": 0.0, "server": "", "detail": "没查"},
        "calibrated": False,
        "system_clock": "unavailable",
        "note": "",
    }
    servers = ntp_servers()
    if not servers:
        res["ntp"]["detail"] = "这台板子上没有 NTP 服务器配置"
        res["note"] = "没找到 NTP 配置 —— 时间按板子自己的时钟算"
    else:
        best = None
        for srv in servers:
            off = await ntp_offset(srv, timeout=timeout)
            if off is None:
                continue
            if best is None or abs(off) < abs(best[1]):
                best = (srv, off)
            if abs(off) < 1.0:
                break          # 够准了, 不用挨个问
        if best is None:
            res["ntp"]["detail"] = "问不到 NTP(没网 / 出不去)"
            res["note"] = "没连上 NTP —— 时间按板子自己的时钟算"
        else:
            srv, off = best
            res["ntp"] = {"ok": True, "offset": round(off, 4), "server": srv,
                          "detail": "问到了"}
            res["calibrated"] = calibrate(time.time() + off)
            res["system_clock"] = await sync_system_clock(srv)
            if res["system_clock"] == "synced":
                res["note"] = f"已按 NTP 对齐(偏差 {off:+.2f} 秒), 系统时钟也校过了"
            elif res["calibrated"]:
                res["note"] = f"已按 NTP 对齐(偏差 {off:+.2f} 秒)"
            else:
                res["note"] = f"问到 NTP(偏差 {off:+.2f} 秒), 但没能对齐"
    _preflight_cache["at"] = now_mono
    _preflight_cache["result"] = dict(res)
    return res


# ==================== 轮内时间线 ====================
class Timeline:
    """**一轮测试的时间线** —— 起跑锚点 + 单调钟增量。

    **为什么要有它**(2026-11-18 工人反馈):
        「测试中途连上网络同步时间, 时间差距就会很大, 记录的时间跟实际不符」

    病根: 轮次/逐项的时间戳都取自**系统时钟**(墙钟)。中途 NTP 把系统
    时钟往前拨 ⇒ 那一轮的「结束 − 开始」凭空多了几天 ⇒ 报告上的总耗时
    是假的、归档顺序也乱了。

    ⇒ 这条时间线**不看系统时钟**: 起跑那一刻锚一次(用当时的可信墙钟),
    之后**一律用单调钟往前推** ⇒ 墙钟中途怎么跳都不影响轮内。

    墙钟跳变**照记不误**(用户定的口径: **不平移, 只记一笔**)—— 跳了
    就记一笔, 报告上写一句**中性**的话; 但**绝不平移时间线**
    (平移 = 悄悄改数据, 比跳变更难查)。

    用法::

        tl = Timeline()             # 起跑锚点
        ts = tl.at()                # 这一轮语境下的「现在」
        tl.check()                  # 看系统时钟跳没跳(记一笔)
        tl.jumps                    # 跳变清单(给报告/日志)
    """

    def __init__(self, base: Optional[float] = None) -> None:
        # 起跑锚点 —— 默认取「此刻最可信的墙钟」(clock.now())。
        self._base = float(base) if base is not None else now()
        self._mono0 = time.monotonic()
        # 「上一次核对墙钟」的两个读数 —— 跳变就是拿它们对账对出来的。
        self._wall_check = time.time()
        self._mono_check = self._mono0
        #: 跳变清单 —— `{"at": 本轮时间线上的时刻, "delta": 跳了多少秒}`
        self.jumps: list = []

    def at(self) -> float:
        """这一轮语境下的「现在」= 起跑锚点 + 单调钟增量。"""
        return self._base + (time.monotonic() - self._mono0)

    @property
    def elapsed(self) -> float:
        """这一轮已经跑了多少秒 —— **单调钟**, 墙钟跳变算不出负数。"""
        return time.monotonic() - self._mono0

    def check(self) -> Optional[dict]:
        """核一次系统时钟有没有跳 —— **记一笔, 不平移**。

        返回这一笔(没跳就 None)。判据跟 `Duration.wall_jump` 同一个门槛
        (`WALL_JUMP_TOLERANCE_SEC`): 墙钟比单调钟多走/少走超过这个数,
        才算「跳了」(NTP 的微调/闰秒那种零点几秒不算)。
        """
        mono = time.monotonic()
        wall = time.time()
        d_mono = mono - self._mono_check
        d_wall = wall - self._wall_check
        self._mono_check = mono
        self._wall_check = wall
        jump = d_wall - d_mono
        if abs(jump) <= WALL_JUMP_TOLERANCE_SEC:
            return None
        rec = {"at": round(self.at(), 3), "delta": round(jump, 3),
               "direction": "前" if jump > 0 else "后"}
        self.jumps.append(rec)
        return rec

    def summary(self) -> dict:
        """给报告/日志用的一句话摘要(没跳过就是空串)。"""
        if not self.jumps:
            return ""
        total = sum(j["delta"] for j in self.jumps)
        direction = "前" if total > 0 else "后"
        return (f"系统时钟在测试中途被校正了(墙钟{direction}跳了 {abs(total):.0f} 秒)"
                f" —— 本轮的时间戳按起跑锚点推算, 不受影响")


# ==================== 状态 ====================
def _status_dict(now_val: float) -> dict:
    return {
        "mode": _mode,
        "skew_detected": _mode == "estimated",
        "skew_sec": round(_skew_sec, 3),
        "skew_days": round(_skew_sec / 86400.0, 4),
        "raw": time.time(),
        "now": now_val,
        "anchor": _last_observed,
    }


def status() -> dict:
    """当前时间状态(给 UI/日志/报告用)。"""
    if not _initialized:
        init()
    return _status_dict(now())


def is_estimated() -> bool:
    """现在用的是不是「推算值」。"""
    if not _initialized:
        init()
    return _mode == "estimated"


def skew_text() -> str:
    """给报告用的一句人话(正常时是空串)。"""
    if not is_estimated():
        return ""
    days = _skew_sec / 86400.0
    if days >= 1:
        return f"系统时钟倒退了 {days:.1f} 天"
    if _skew_sec >= 3600:
        return f"系统时钟倒退了 {_skew_sec / 3600.0:.1f} 小时"
    return f"系统时钟倒退了 {int(_skew_sec)} 秒"


# ==================== 每轮的时钟旁挂文件 ====================
def run_skew_path(run_id: int) -> Path:
    """某一轮的时钟旁挂文件 —— 跟证据文件同处(旁挂, 不写历史库)。"""
    return Config.data_root() / "logs" / f"clock_skew_run{run_id}.txt"


def write_run_skew(run_id: int) -> Optional[Path]:
    """**时钟正常时什么都不写** —— 只有推算值才留旁挂文件。

    为什么按轮留一份: 报告是**可以事后重导**的(§8.2)。如果只在服务级别
    记一个「现在歪不歪」, 那时钟后来被扳正之后重导一份旧报告, 横幅就没了
    —— 而那一轮的时间戳**本来就是推算值**。按轮留一份, 报告才说得准。
    """
    if not _anchor_writes:
        return None        # 服务没在维护锚点 ⇒ 不留旁挂文件(见 _anchor_writes)
    if not is_estimated():
        return None
    p = run_skew_path(run_id)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            "推算值 —— 本轮报告上的时间戳不是系统时钟的真实值\n"
            f"{skew_text()}({int(_skew_sec)} 秒)\n"
            f"推算基准: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(_ref_wall))}"
            "(关机前最后一次记录)\n"
            # ⚠️ **2026-11-16**: 这段话会**原样印在报告上**(报告是 HTML,
            #   **不跑 markdown**) ⇒ 源码里写 `**强调**`, 纸面上就是**两颗
            #   星号** ⇒ 这里直接写成不带星号的版本。
            "※ 归档顺序可信(时间戳单调不减), 但不能当准点用。\n",
            encoding="utf-8")
        return p
    except Exception:
        return None


def read_run_skew(run_id: int) -> str:
    """读某一轮的时钟旁挂文件 —— 读不到/没写过就是空串。

    ⚠️ **必须容错解码, 不能严格解码** (2026-11-11 实测踩到):
        产线 U 盘上的旁挂文件**会被写坏** —— 实测盘上
        `logs/clock_skew_run20.txt` 整个 258 字节全是乱码
        (开头 4 个字节是 `ff ff ff ff`, 后面全是随机二进制),
        同一批盘上的 `cpu_evidence_run20.txt` 尾巴有 173 个 NUL 字节。
        ⇒ `read_text(encoding="utf-8")` **抛 UnicodeDecodeError**
        ⇒ 旧代码 `except Exception: return ""` ⇒ **整份旁挂文件静默消失**
        ⇒ 报告上**「本轮时间戳是推算值」那条横幅不见了**
        ⇒ 工人以为时间戳是真的 ⇒ **拿推算值当准点用**。

        ⇒ 跟 `boot_evidence._read_text_lenient` 一个口径:
           读字节 + `errors="replace"` ⇒ 坏的那几个字节变成 �,
           **前面的正经内容照样读得到**。

    ⚠️ **文件在、内容空 ⇒ 结论照样成立, 横幅不许消失** (2026-11-11 实测):
        产线盘上另有 **3 个 0 字节**的旁挂文件(`clock_skew_run19/36/38.txt`)
        —— `write_run_skew()` 是 `write_text()`, **先建/截断文件再写**,
        写到一半断电 ⇒ 留下一个**空文件**。
        ⇒ 空文件**仍然说明「这一轮是推算值」**(时钟正常时压根不写这个文件)
        ⇒ 但旧代码读回 `""` ⇒ **横幅照样消失** ⇒ **同一个后果**。
        ⇒ 所以: **文件不存在 ⇒ 空串(不打横幅)**; **文件在但读不出内容 ⇒
        照样给一句话**(横幅在, 只是细节丢了)。
        ⚠️ **别改成「先写 .tmp 再 rename」那种原子写法** —— 那样断电时
        主文件压根不会出现 ⇒ 「这一轮是推算值」这个信号**一起没了**
        ⇒ 又变成静默消失。
    """
    try:
        raw = run_skew_path(run_id).read_bytes()
    except OSError:
        return ""
    text = raw.decode("utf-8", errors="replace").strip()
    if text:
        return text
    # 文件在, 但内容是空的 ⇒ 这一轮**确实写过**旁挂文件 ⇒ 时间戳是推算值
    # ⇒ 横幅必须还在(细节丢了就说细节丢了, 不许连结论一起丢)
    # ⚠️ 同上: 这句话也会印在报告上 ⇒ 不带星号。
    return ("本轮时间戳是推算值 —— 但旁挂文件内容是空的(写入时中断), "
            "推算细节已丢失; 归档顺序可信, 但不能当准点用。")


# ==================== A1: 让板子自己把时间存下来 ====================
async def save_hwclock() -> Optional[bool]:
    """让**板子自己**把时间存下来(A1) —— `sudo -n /sbin/fake-hwclock save`。

    **为什么需要它**: `fake-hwclock` **只在干净关机时**存时间 ⇒ 硬复位 /
    掉电之后开机, 板子回到「上次干净关机」那一刻(实测**倒跳 42 天**)。
    让它**每 5 分钟存一次**, 硬复位最多丢 5 分钟, 而不是 42 天。

    ⚠️ **只在时钟可信时才存** —— 存进去的是「系统时钟此刻的值」。系统时钟
    本身歪着(倒退了 42 天)的时候存进去, 下次开机就从 42 天前开始 ⇒
    **越歪越歪**。所以推算模式下**不许存**。

    ⚠️ 存不进去就当没有 —— 那条 sudoers 规则没配就没配, **绝不能**因为
    存时间失败把服务搞挂(那才是真事故)。

    返回: **True** = 存上了; **False** = 试了但没成(sudoers 没配/命令失败);
    **None** = 不该存(时钟是推算值, 或者压根没有 sudo)。
    """
    if is_estimated():
        return None            # 时钟不可信 ⇒ 存进去只会越歪越歪
    if find_tool("sudo") is None:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            "sudo", "-n", FAKE_HWCLOCK, "save",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=10)
        return proc.returncode == 0
    except Exception:
        return False

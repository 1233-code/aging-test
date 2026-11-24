"""§7.7 「这一轮能不能只补测失败项」的**唯一口径**。

用户原话(2026-11-23):
    「现在我想把历史记录里面的重测去掉, 就是如果出现断电维修的情况,
      要让用户必须全测, 只有在当轮测试失败或者跳过的测试项目可在测试结束后
      重测, 排除环境因素, 因为重测只测试失败项和未测项目嘛」

拆开就是三条:
    ① **重测只在本轮结束之后做** —— 历史记录里那个入口**撤掉**了。
       (前端 `static/index.html`; 后端这里也管「该不该补测」。)
    ② **补测只补失败 / 出错 / 跳过 / 没跑到的那几项** —— 过了的不重测。
       (前端 `retestableItemNames`; 后端也**自己核一遍**, 见
       `parent_retestable_names()` —— 前端只是方便, 后端才是闸门。)
    ③ **断电 / 维修过 ⇒ 必须全测** —— 这是本模块的全部内容。

**③ 为什么必须这么严**
    补测**只跑失败项 + 没测到的项** ⇒ 原来「过了」的那几项**不会再跑一遍**。
    而板子一旦**断电 / 被拆开修过**(换了件、拔插过、重新上电), 之前那几项
    「过了」的结论**已经不能代表现在这台板子**了 —— 环境变了。
    ⇒ 这时候只补测失败项, 最后那份报告会写成「全部通过」⇒
    **一块修过、状态未知的板子被放行** ⇒ 误放行好板子的反面: 放行了坏板子。
    ⇒ 所以: **板子重启过 = 这一轮作废 = 重跑整轮**。

⚠️ **③ 不只管「补测」这一条路**(2026-11-23 第二轮复核):
    补测(mini)那条路有硬闸 ⇒ 拦得住。但**另开一轮**这条路原来**没有闸**
    ⇒ 工人修完板子后在配置页只勾 1 项就点「开始测试」⇒ 这一轮判「通过」
    ⇒ 修过的板子拿着「通过」被放行, 而修之前那 11 项的结论已经作废了。
    ⇒ 现在**整轮**也归这道闸管: 板子重启过 ⇒ 下一轮**必须把上一轮要跑的那
    几项全勾上**(`check_new_round_is_full()`)⇒ 「必须全测」三个字**落到行为上**,
    不是只在提示块里喊一句。

**怎么判断「板子重启过」**
    用 **开机 ID**(`/proc/sys/kernel/random/boot_id`), **不用时间戳** ——
    这台板子的墙钟会倒退几十天(硬复位 / NTP 拨钟), 拿时间戳比是比不出来的;
    开机 ID 每次开机换一次, 跟时钟无关(见 `boot_evidence.current_boot_id`)。

    每一轮开跑时把自己的开机 ID 记进这一轮的 config(`BOOT_ID_KEY`)⇒
    以后判断「这一轮之后板子有没有重启过」只要比两个字符串。

⚠️ **三种「判不出来」, 口径不一样**(2026-11-23 第二轮复核 + 2026-11-24
第七轮复核):
    · **这一轮没有开机 ID**(老记录: 本功能上线之前跑的)⇒ **没有「环境没变」
      的证据** ⇒ **不许只补测几项**(fail-closed)。理由: 补测只跑失败项 ⇒
      拿「上一轮过了的几项」去凑「全部通过」⇒ 那几项的结论到底属不属于现在
      这台板子, **说不准** ⇒ 不能让它变成一份「全部通过」的报告。
      ⚠️ 以前这里是 fail-open(放行), 理由是「老记录走不到补测」—— **那个
      前提不成立**: 升级之后、还没跑过新一轮的那段时间里, 库里最后一轮就是
      一条老记录 ⇒ 它**同时**满足「是当轮」和「判不出重启过」⇒ 两道闸都放行。
      ⚠️ **2026-11-24: 整轮那道闸也改成同一口径**(原先它是 fail-open)——
      理由见 `check_new_round_is_full()` 的判据链第 ③ 条。
    · **现在的开机 ID 读不到**(`/proc` 读不到 ⇒ 基础设施的毛病)⇒ **放行**
      (fail-open): 不因为工具的毛病把工人堵在门外。
    · **查不到「当轮」**(历史库读不出来)⇒ **拦**(fail-closed)——
      补测的结果是**合并进那一轮**的 ⇒ 认错了轮次 = 改了一条**归档记录**的
      结论 ⇒ 宁可让人重跑整轮, 也不能改错记录。
      ⚠️ 这条跟上面那条**不一样**: 「/proc 读不到」是**这块板子**的毛病,
      而「历史库读不出来」是**产线自己的**毛病(那个库确实出过溢出页断链,
      见 §9.x)⇒ 后者不能拿「工具坏了」当理由把「历史记录里的重测」那条路
      又打开(用户明确要求撤掉的那条路)。
"""
from typing import Optional

from .boot_evidence import current_boot_id

#: 这一轮的开机 ID 存在这一轮 config 里的键名。
#:
#: ⚠️ **为什么不加一列** —— `runs` 表已经有 `mini_of` / `retest_count` 两个
#:   迁移列, 再加一个就要在产线库上做一次 schema 变更; 而开机 ID 只是
#:   「这一轮开跑时的环境标记」, 跟这一轮的**配置快照**是同一性质的东西
#:   ⇒ 放进 config 里最省事(报告只读 config["tests"], 看不见它)。
BOOT_ID_KEY = "boot_id"

#: 闸门拦下来时的**机器可读**原因码(前端拿它决定摆哪句话)。
REASON_BOARD_REBOOTED = "board_rebooted"
REASON_NO_RUN = "no_run"
#: 「这一轮不是最近跑的那一轮」—— 补测**只对当轮**开放(§7.7, 用户定的
#: 「历史记录里面的重测去掉」)。
REASON_NOT_CURRENT_RUN = "not_current_run"
#: 这一轮**没有开机 ID**(老记录)⇒ 没有「环境没变」的证据 ⇒ 不许只补测几项。
REASON_UNKNOWN_BOOT_ID = "unknown_boot_id"
#: **现在的**开机 ID 读不到 ⇒ 基础设施的毛病 ⇒ 放行(但码要跟「查过了没问题」
#: 区分开, 现场才好定位)。
REASON_BOOT_ID_UNREADABLE = "boot_id_unreadable"
#: 真的允许补测(查过了, 环境没变)。
REASON_ALLOWED = "ok"
#: **上一轮没有开机 ID**(老记录)⇒ 整轮那道闸判不出「板子有没有重启过」。
#: ⚠️ **2026-11-24 新增**: 原先这里是 fail-open(不拦) —— 现在跟补测那道闸
#:   **同一个口径**(拦), 理由见 `check_new_round_is_full()` 判据链第 ③ 条。
REASON_PREV_BOOT_ID_UNKNOWN = "prev_boot_id_unknown"
#: **查不到「当轮」**(历史库读不出来)⇒ 判不出这一轮是不是最近跑的那一轮
#: ⇒ **拦**(fail-closed): 补测的结果会合并进那一轮 ⇒ 认错了轮次 = 改了一条
#: 归档记录的结论。
REASON_CURRENT_ROUND_UNKNOWN = "current_round_unknown"
#: 闸门**自己**读库失败(整轮那道闸)⇒ 不拦(免得整个产线停摆), 但码要跟
#: 「查过了没问题」**分开** —— 现场才知道是「查过了没问题」还是「压根没查成」。
REASON_GATE_DB_UNREADABLE = "gate_db_unreadable"

#: 闸门拦下来时给工人看的话。
#:
#: ⚠️ **中性措辞**: 先说「现在能不能用」, 别一上来就吓人;
#:   也不许用「失败」两个字(§D11)—— 这一轮不是「不合格」, 是「结论作废」。
#:
#: ⚠️ **话只覆盖「机器看得出来」的那部分** —— 判据是**开机 ID 变了**
#:   ⇒ 只有**重启过**(断过电)才看得出来。**没断电的维修**(不关机就换了张卡 /
#:   拔了根网线 / 换了根线)机器上**看不出来** ⇒ 那一条只能靠人:
#:   **修过就重跑整轮**。⇒ 所以话里说的是「重启过(断电 / 维修时断过电)」,
#:   **不**吹成「维修过就一定拦得住」。
REASON_BOARD_REBOOTED_TEXT = (
    "这一轮之后板子重启过(断电 / 维修时断过电 / 换过零件) —— 环境已经变了, "
    "只补测没测成的几项不算数, 这一轮的结论要作废, 请重跑整轮(全测)"
)

#: 「老记录」(没有开机 ID)时的话。
REASON_UNKNOWN_BOOT_ID_TEXT = (
    "这一轮是补测闸门上线之前跑的, 没法确认板子之后有没有重启过 —— "
    "环境有没有变过说不准, 这一轮的结论不能只补几项就算数, 请重跑整轮(全测)"
)

#: 「不是当轮」时的话(后端那道硬闸 + 界面上那块提示都用它)。
REASON_NOT_CURRENT_RUN_TEXT = (
    "只能重测刚跑完的这一轮 —— 更早的轮次已经归档了, "
    "补测的结果会混回那条旧记录里, 对不上现在这台板子。"
    "要继续测, 请重跑整轮(全测)"
)

#: 「整轮必须全测」时的话(开了新一轮, 但勾的项比上一轮少)。
REASON_FULL_ROUND_REQUIRED_TEXT = (
    "板子重启过(断电 / 维修时断过电 / 换过零件) —— 上一轮的结论已经作废, "
    "这一轮必须**全测**: 上一轮要跑的是 {need} 项, 这一轮只勾了 {got} 项"
    "(少了: {missing})—— 请把那 {need} 项全勾上再开跑"
)

#: 「上一轮是老记录」时的话(整轮那道闸)。
REASON_PREV_BOOT_ID_UNKNOWN_TEXT = (
    "上一轮是补测闸门上线之前跑的, 没法确认板子之后有没有重启过 —— "
    "这一轮必须把上一轮要跑的那几项全勾上(全测), 少勾一项就开不了"
)

#: 「查不到当轮」时的话(补测那道闸)。
REASON_CURRENT_ROUND_UNKNOWN_TEXT = (
    "现在查不到最近跑的那一轮(历史记录读不出来) —— 这一轮不能只补几项, "
    "请重跑整轮(全测)"
)

#: 「可以补测」的项 = 父轮里**没测成**的那几种状态。
#:
#: ⚠️ 跟前端 `retestableItemNames` 是**同一份口径**(前端那一份是给工人看的,
#:   这一份是闸门 —— 后端不能信前端送来的清单)。
RETESTABLE_STATUSES = ("failed", "error", "skipped", "stopped")


#: SN 读不到时的哨兵值(`server/identity.py` 里的 `UNKNOWN`)。
#:
#: ⚠️ **为什么在这份里再写一遍**: `identity.py` 是设备身份那一摊的模块;
#:   本模块只判「这个 SN 算不算读到了」⇒ 直接 import 那个常量最省事,
#:   但 import 会把 `identity` 拖进来(它会读 /proc/cmdline)⇒ 用**惰性**
#:   的方式取: 读不到就当「不知道」。
def _sn_known(sn: str) -> bool:
    """这个 SN 算不算「真的读到了」。

    「读不到」的几种写法都算不知道: 空串、`unknown`(identity 的哨兵)、
    `UNKNOWN`(有些地方写成大写)。
    """
    s = str(sn or "").strip().lower()
    return bool(s) and s not in ("unknown", "none", "null")


def _allowed(code: str = REASON_ALLOWED) -> dict:
    """「不拦」的回执。

    ⚠️ **为什么要有这个助手**(2026-11-24 复核, 第七轮):
      「不拦」有好几种**原因**(查过了没问题 / 开机 ID 读不到 / 闸门自己读库
      失败)⇒ 它们**必须有不同的码** ⇒ 现场才知道是「查过了没问题」还是
      「压根没查成」⇒ 所以这里把码**显式传进去**, 不留一个「默认就是 ok」
      的口子。
    """
    return {"allowed": True, "reason_code": code, "reason": ""}


def run_boot_id(run: Optional[dict]) -> str:
    """取这一轮开跑时的开机 ID(没有 = 老记录 / 读不到 = 「不知道」)。"""
    cfg = (run or {}).get("config") or {}
    if not isinstance(cfg, dict):
        return ""
    return str(cfg.get(BOOT_ID_KEY) or "")


def planned_items(run: Optional[dict]) -> set:
    """这一轮**打算要跑**的项。

    口径 = **配置里 enabled 的 ∪ 这一项实际跑过的** —— 跟 `server/db.py` 的
    `recompute_run()` **同一个口径**(报告里的「共勾选 K 项」也是它算的)。

    ⚠️ **为什么要跟 `db.py` 对齐**(2026-11-24 复核, 第七轮):
      原来这里只认 `enabled` ⇒ 两处对「这一轮要跑什么」的定义**不一样**:
        · 一轮在**老版本**的配置写法下(`{"cpu": {"duration_sec": 60}}`,
          没有 `enabled` 键)跑过了 cpu ⇒ `db.py` 算它「跑过了、算计划内」,
          而这里算它「压根不在计划里」;
        · ⇒ 整轮那道闸的「全测」基准就**漏了那一项** ⇒ 断电之后那一项
          **不必重测** ⇒ 沿用的是修之前的结论 ⇒ 「必须全测」漏了一项。
      ⇒ 现在两边一样(前端那份「重跑整轮」的回填也是这个口径)。

    ⚠️ **跟「跑出来的结果」不是一回事** —— 一轮被中途掐掉时, 计划里有、
    结果里没有的项就是「压根没测到」⇒ 那也是「没测成」⇒ 可以补测,
    也意味着下一轮要**全测**时它得算进去。
    """
    cfg = (run or {}).get("config") or {}
    tests = cfg.get("tests")
    out = set()
    if isinstance(tests, dict):
        for name, c in tests.items():
            if isinstance(c, dict):
                if c.get("enabled"):
                    out.add(name)
            elif c:
                out.add(name)
    # ⚠️ 「实际跑过的」也算(跟 db.py 一样) —— 详见上面的说明。
    for r in (run or {}).get("results") or []:
        name = (r or {}).get("test_name")
        if name:
            out.add(name)
    return out


def parent_retestable_names(parent: Optional[dict]) -> set:
    """父轮里**可以补测**的项(用户原话: 「重测只测试失败项和未测项目」)。

    ① 父轮里有结果行、状态是 `failed` / `error` / `skipped` / `stopped`
       ⇒ 没测成 ⇒ 可补测;
    ② 父轮**压根没有结果行**、但在父轮的计划里 ⇒ 压根没测到 ⇒ 也可补测。

    ⚠️ **不在这个集合里的项, 一律不许补测**(后端闸门, 2026-11-23 第二轮复核):
       · 父轮里**已经 passed** 的项 —— 过了就别白跑(用户原话: 「过了就不重测」);
       · 父轮里**既没有结果行、也不在父轮的计划里**的项 —— 那是别的轮次的项, 跑它
         等于往这一轮里塞一条**来路不明**的结论(还会把父轮的 summary 改掉)。
       以前这两条只在**前端**挡着 ⇒ 拿 curl 直接 POST 一个 `passed` 的项名
       就绕过去了 ⇒ 父轮的 results/summary 被改。

    ⚠️ **文档口径跟实现口径曾经对不上**(2026-11-24 复核, 第七轮):
       原来的说明写的是「父轮**压根没有这一项** ⇒ 不许补测」, 而实现是
       「**有结果行**且状态是没测成的那几种 ⇒ 可以补测」——
       ⇒ 一条「有结果行、但不在父轮计划里」的项, **实现是放行的**, 文档却说不许。
       ⇒ 现在按**实现**改文档(实现是对的: 那一项确实跑过、确实有结论,
         结论摆在那儿 ⇒ 它就是这一轮的一部分; 而且「计划」的口径本来就
         是「enabled **或**跑过」, 见 `planned_items()`)⇒ 文档不再跟实现打架。
    """
    plan = planned_items(parent)
    rows = (parent or {}).get("results") or []
    seen = set()
    out = set()
    for r in rows:
        name = (r or {}).get("test_name")
        st = str((r or {}).get("status") or "").lower()
        seen.add(name)
        if st in RETESTABLE_STATUSES:
            out.add(name)
    for name in plan:
        if name not in seen:
            out.add(name)
    return out


def evaluate(run: Optional[dict],
             now_boot_id: Optional[str] = None) -> dict:
    """判断「这一轮能不能只补测失败项」。

    `run` —— `db.Database.get_run()` 的一条(**根轮**: mini-run 要往上找到
    最初那一轮, 因为合并永远回到最初那一轮, 归档对象也是它)。

    返回 `{"allowed": bool, "reason_code": str, "reason": str}`:
      · `allowed=False` ⇒ **必须全测**, `reason` 是给工人看的那句话;
      · `allowed=True`  ⇒ 可以补测失败/出错/跳过/没跑到的那几项。

    ⚠️ **「判不出来」有两种, 口径不一样**(见模块开头):
      · 这一轮**没有**开机 ID(老记录)⇒ **拦**(没有「环境没变」的证据);
      · **现在的**开机 ID 读不到 ⇒ **放行**(基础设施的毛病, 不冤枉人)。
    """
    if not run:
        return {
            "allowed": False,
            "reason_code": REASON_NO_RUN,
            "reason": "找不到这一轮的记录 —— 请重新跑一轮",
        }
    rid = run_boot_id(run)
    cur = now_boot_id if now_boot_id is not None else current_boot_id()
    if not rid:
        # 老记录 ⇒ 判不出「板子有没有重启过」⇒ **没有「环境没变」的证据**
        # ⇒ 不许只补测几项(要重跑整轮)。
        return {
            "allowed": False,
            "reason_code": REASON_UNKNOWN_BOOT_ID,
            "reason": REASON_UNKNOWN_BOOT_ID_TEXT,
        }
    if not cur:
        # 现在的开机 ID 读不到 ⇒ 基础设施的毛病 ⇒ 放行(码要跟「查过了没问题」
        # 分开, 现场才好定位是哪种情况)。
        return {
            "allowed": True,
            "reason_code": REASON_BOOT_ID_UNREADABLE,
            "reason": "",
        }
    if rid != cur:
        # 板子重启过 ⇒ 这一轮的环境已经变了 ⇒ 只补测失败项会把
        # 「修之前的结论」和「修之后的结论」混成一份报告 ⇒ 放行坏板子。
        return {
            "allowed": False,
            "reason_code": REASON_BOARD_REBOOTED,
            "reason": REASON_BOARD_REBOOTED_TEXT,
        }
    return {"allowed": True, "reason_code": REASON_ALLOWED, "reason": ""}


async def is_current_round(root_run_id: int, db_cls=None) -> dict:
    """这一轮是不是库里**最近**跑的那一轮(补测只对「当轮」开放)。

    `db_cls` —— 用哪个 Database 类(默认真的那个)。**测试里可以塞假库**
    ⇒ 不会去读**产线的** history.db。

    返回 `{"allowed": bool, "reason_code": str, "reason": str}`:
      · `allowed=True`  ⇒ 这一轮就是当轮(库里一条记录都没有时也算);
      · `allowed=False` ⇒ 不是当轮, 或者**判不出来**(见下)。

    ⚠️ **2026-11-24 复核(第七轮): 「判不出来」改成 fail-closed** ——
      原来是「读库失败 ⇒ 放行」(跟开机 ID 一个口径), 现在**不是**了
      (2026-11-24 用户点名授权改这一条):
      · 补测的结果是**合并进那一轮**的 ⇒ 认错了轮次 = 改了一条**归档记录**
        的结论(用户明确要求撤掉的那条路: 「历史记录里面的重测去掉」);
      · 产线的 history.db **真的出过**「某些查询炸、另一些不炸」的毛病
        (溢出页断链)⇒ 「读库失败」不是假想的, 是**真会遇上**的;
      · ⇒ 判不出是不是当轮 ⇒ **不许补测** ⇒ 请重跑整轮(全测)。
      ⚠️ **跟「开机 ID 读不到 ⇒ 放行」不一样**: 那条是**这块板子**的毛病
        (`/proc` 读不到), 跟记录本身无关; 这条是**记录本身**读不出来 ⇒
        恰恰是最不该动记录的时候。
    """
    try:
        if db_cls is None:
            from . import db
            db_cls = db.Database
        latest = await db_cls.latest_root_run_id()
    except Exception as e:
        # ⚠️ **不静默**: 打印一行, 现场排障时知道「压根没查成」。
        print(f"[retest_gate] ⚠ 查「最近跑的那一轮」失败 ({e!r}) —— "
              f"这一轮不能只补几项, 请重跑整轮(全测)", flush=True)
        return {
            "allowed": False,
            "reason_code": REASON_CURRENT_ROUND_UNKNOWN,
            "reason": REASON_CURRENT_ROUND_UNKNOWN_TEXT,
        }
    if latest is None:
        # 库里一条记录都没有 ⇒ 没有「更早的轮次」这回事 ⇒ 不拦。
        return _allowed()
    try:
        same = int(latest) == int(root_run_id)
    except (TypeError, ValueError) as e:
        print(f"[retest_gate] ⚠ 轮次号读不出来 ({latest!r} / {root_run_id!r}: "
              f"{e!r}) —— 这一轮不能只补几项, 请重跑整轮(全测)", flush=True)
        return {
            "allowed": False,
            "reason_code": REASON_CURRENT_ROUND_UNKNOWN,
            "reason": REASON_CURRENT_ROUND_UNKNOWN_TEXT,
        }
    if same:
        return _allowed()
    return {
        "allowed": False,
        "reason_code": REASON_NOT_CURRENT_RUN,
        "reason": REASON_NOT_CURRENT_RUN_TEXT,
    }


async def check_new_round_is_full(tests: Optional[dict],
                                  db_cls=None,
                                  now_boot_id: Optional[str] = None,
                                  current_sn: Optional[str] = None,
                                  available_names=None) -> dict:
    """**开新一轮**时: 板子重启过 ⇒ 这一轮必须**全测**(§7.7 的第三条)。

    `tests` —— 这一轮**打算要跑**的项(`{"名字": {"enabled": true, ...}}`)。
    `db_cls` —— 查哪个库(默认真的那个; 测试里塞假库 ⇒ 不碰产线数据)。
    `available_names` —— 现在**还能选**的项(注册表)。上一轮计划里有、
      现在已经被删掉的项**不能算进去** ⇒ 否则那一项永远补不上来 ⇒
      每一轮都被拦住 ⇒ 产线直接停摆。

    返回 `{"allowed": bool, "reason_code": str, "reason": str, "missing": [...]}`。

    **判据链**(每一步都可能是「不拦」):
      ① 库里没有上一轮 ⇒ 不拦(第一次跑);
      ② 上一轮跟**这台板子**不是同一台(SN 对不上)⇒ 不拦(那是别的板子的
         结论, 跟这块板子没关系 —— 一根盘在开发阶段流转过, 盘上混着好几块
         板子的记录, 见 §7.7.4);
      ③ 上一轮**没有开机 ID**(老记录)⇒ 判不出重启过 ⇒ **拦**(fail-closed,
         跟 `evaluate()` 同一个口径 —— 见下面那段 ⚠️);
      ④ 上一轮的开机 ID == 现在的 ⇒ 板子**没重启过** ⇒ 不拦(平时想测几项
         测几项, 别把正常用法堵死);
      ⑤ 上一轮开了机 ID 且跟现在的**不一样** ⇒ 板子**重启过** ⇒ 这一轮
         **必须把上一轮要跑的那几项全勾上**。

    ⚠️ **为什么「全测」是「上一轮要跑的那几项」而不是「注册表里全部」**:
      工人平时那一轮跑哪几项, 就是他心里的「全测」⇒ 用它当基准最贴切;
      而且注册表里有的项**不一定在这台板子上适用**(比如没有 HDMI 口的那台)。

    ⚠️ **第 ③ 条的口径 2026-11-24 改了(用户点名授权)** —— 原先这里是
      「不拦」, 理由是「免得升级后第一轮就开不了」。**那个理由不成立**:
      拦下来**不是「开不了」**, 只是「这一轮必须把上一轮要跑的那几项全勾上」
      —— 而那本来就是工人平时那一轮跑的那几项 ⇒ 正常流程不受影响。
      ⇒ 而放行的代价是: **升级之后、还没跑过新一轮的那段时间里, 库里最后
      一轮就是一条老记录** ⇒ 这道闸**形同虚设** ⇒ 工人修完板子(断过电)
      在配置页只勾 1 项就开跑 ⇒ 这一轮判「通过」⇒ **修过的板子拿着
      「通过」被放行** ⇒ 跟用户要防的那件事**一模一样**。
      ⇒ 现在老记录**也拦**(跟补测那道闸同一口径), 让人重跑整轮(全测)。

    ⚠️ **闸门自己读库失败 ⇒ 不拦, 但不再静默**(2026-11-24):
      跟 `is_current_round()` 不同, 这里**保持 fail-open** —— 这一道闸
      拦的是「少勾了项」, 判不出来时**把整个产线卡住**代价更大;
      但**码要跟「查过了没问题」分开**(`gate_db_unreadable`), 而且**打印
      一行** ⇒ 现场知道是「压根没查成」, 不是「查过了没问题」。
    """
    ok = {"allowed": True, "reason_code": REASON_ALLOWED, "reason": "",
          "missing": []}
    try:
        if db_cls is None:
            from . import db
            db_cls = db.Database
        latest = await db_cls.latest_root_run_id()
    except Exception as e:
        print(f"[retest_gate] ⚠ 整轮闸门读库失败 ({e!r}) —— "
              f"这一轮**没查**「要不要全测」(放行)", flush=True)
        return {**_allowed(REASON_GATE_DB_UNREADABLE), "missing": []}
    if latest is None:
        return ok
    try:
        prev = await db_cls.get_run(latest)
    except Exception as e:
        print(f"[retest_gate] ⚠ 整轮闸门读上一轮失败 ({e!r}) —— "
              f"这一轮**没查**「要不要全测」(放行)", flush=True)
        return {**_allowed(REASON_GATE_DB_UNREADABLE), "missing": []}
    if not prev:
        return ok

    # ② 是不是同一台板子 —— SN 对不上 ⇒ 上一轮跟这块板子没关系 ⇒ 不拦
    #
    # ⚠️ **只有「两个 SN 都读得到、且确实不一样」才跳过**:
    #   · 两个都一样 ⇒ 同一台板子 ⇒ 闸门照常;
    #   · **有一个读不到**("unknown" / 空) ⇒ 判不出是不是同一台 ⇒
    #     **照常拦**(fail-closed)—— 宁可多跑一轮, 也别放过一块修过的板子。
    prev_sn = str(prev.get("sn") or "")
    if current_sn is None:
        try:
            from . import identity
            current_sn = identity.get_sn()
        except Exception:
            current_sn = ""
    cur_sn = str(current_sn or "")
    if _sn_known(prev_sn) and _sn_known(cur_sn) and prev_sn != cur_sn:
        return ok

    rid = run_boot_id(prev)
    cur = now_boot_id if now_boot_id is not None else current_boot_id()
    # ⚠️ **现在的开机 ID 读不到 ⇒ 基础设施的毛病 ⇒ 不拦**(码要分开, 现场
    #   才知道是哪种情况)。这是**这块板子**的毛病, 跟记录本身无关 ⇒
    #   跟 `is_current_round()` 那条「记录本身读不出来 ⇒ 拦」不一样。
    if not cur:
        return {**_allowed(REASON_BOOT_ID_UNREADABLE), "missing": []}
    # ④ 板子**没重启过** ⇒ 不拦(平时想测几项测几项, 别把正常用法堵死)
    if rid and rid == cur:
        return ok

    # ③ 老记录(没开机 ID) / ⑤ 重启过(开机 ID 变了)
    #    ⇒ 这一轮**必须把上一轮要跑的那几项全勾上**。
    required = planned_items(prev)
    if available_names is not None:
        required &= set(available_names)
    if not required:
        return ok
    chosen = planned_items({"config": {"tests": tests or {}}})
    missing = sorted(required - chosen)
    if not missing:
        return ok
    if not rid:
        # 老记录 ⇒ 判不出重启过 ⇒ **没有「环境没变」的证据** ⇒ 拦。
        return {
            "allowed": False,
            "reason_code": REASON_PREV_BOOT_ID_UNKNOWN,
            "reason": REASON_PREV_BOOT_ID_UNKNOWN_TEXT,
            "missing": missing,
        }
    return {
        "allowed": False,
        "reason_code": REASON_BOARD_REBOOTED,
        "reason": REASON_FULL_ROUND_REQUIRED_TEXT.format(
            need=len(required), got=len(chosen), missing="、".join(missing)),
        "missing": missing,
    }


async def evaluate_run(run_id: int) -> dict:
    """按 run_id 算闸门 —— **自己往上找到最初那一轮**再判。

    (mini-run 是过程, 归档对象始终是最初那一轮 ⇒ 判的是那一轮。)

    两道判据, 顺序有讲究:
      ① **开机 ID 变了**(板子重启过)⇒ 这一轮作废 ⇒ 必须全测
         —— 这条**先判**, 因为它的话最贴切(「环境变了, 这一轮作废」);
      ② **不是最近跑的那一轮** ⇒ 补测只对当轮开放(§7.7)。
    """
    from . import db  # 局部导入 ⇒ 避开循环导入(db 不依赖本模块)
    run = await db.Database.get_run(run_id)
    if not run:
        return {
            "allowed": False,
            "reason_code": REASON_NO_RUN,
            "reason": "找不到这一轮的记录 —— 请重新跑一轮",
        }
    seen = {run_id}
    cur = run
    while cur.get("mini_of"):
        up = cur.get("mini_of")
        if up in seen:
            break
        seen.add(up)
        nxt = await db.Database.get_run(up)
        if not nxt:
            break
        cur = nxt
    gate = evaluate(cur)
    if not gate.get("allowed"):
        return gate
    root_id = cur.get("id") or run_id
    # ⚠️ **「是不是当轮」现在返回的是结构化结果**(2026-11-24): 判不出来
    #   (历史库读不出来)⇒ **拦**, 而且码跟「不是当轮」**分开** ⇒ 现场能
    #   分清是「你点的是更早的一轮」还是「压根没查成」。
    cur_gate = await is_current_round(root_id)
    if not cur_gate.get("allowed"):
        return {
            "allowed": False,
            "reason_code": cur_gate.get("reason_code") or REASON_NOT_CURRENT_RUN,
            "reason": cur_gate.get("reason") or REASON_NOT_CURRENT_RUN_TEXT,
        }
    return gate

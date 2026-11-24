"""§8.2.6 报告上传到厂里的服务器 —— **工人手动触发**。

⚠️ **2026-11-18 改口径**: 原来是「测完**自动**上传 + 后台自动重试」,
现在改成**工人手动点一下才传** —— 用户原话「上传到服务器的报告是需要工人
手动触发的」⇒ **不许**在每轮收尾时自动往厂里传(那是把厂内数据往外送的
默认行为, 不该默认打开)。⇒ 触发是手动的; 但**传失败的那一份会落盘排队 +
后台自动重试**(用户拍板) —— 触发手动 ≠ 传失败就丢: 产线工位常常没外网,
点一次失败就没了等于白点。

**红线**(跟 §8.2 那批老规矩同一条):
    · **报告是附加产物** ⇒ 上传失败**绝不改写测试结论**(不判 failed、不弹框);
    · **只传 PDF + JSON 摘要** ⇒ **原始采样数据不外传**(那是留在本机库里的
      安全通道, 报告是给人看的结论);
    · **判定口径留在工具里这一处** ⇒ 服务器那边只收和查, 不做放行/返修判定;
    · **不许让产线依赖公网** ⇒ 界面不因为这个功能去拉任何外部资源。

**没配上传地址 ⇒ 一个字都不显示**(界面那条规矩, 同 §8.2.5 磁盘空间提醒):
`configured()` 返回 False 时, 接口一律回「没配」, 界面上也不出现按钮。

**只用标准库 `urllib.request`** ⇒ wheels 一个不加 ⇒ 不用为了它先重打 deb。
"""

import hashlib
import json
import os
import shutil
import ssl
import urllib.error
import urllib.parse
import urllib.request
import uuid

from . import clock, config, db, disk_space, identity, report

#: ⚠️ **时间戳一律走 `clock.now()`** —— 不许直接 `time.time()`
#: (产线板子的系统时钟会被硬复位/NTP 拨 ⇒ 直接读墙钟会记出倒挂的时间,
#:  §9.3 那条老规矩: 落库/上报告的时间戳只有一个出处)。

#: 配置段名(config.yaml 里的 `report.upload:`)
CONFIG_KEY = "report.upload"

#: 队列目录(数据根下) —— **落盘** ⇒ 板子重启 / 没网 / 拔盘, 队列都还在
QUEUE_DIRNAME = "upload_queue"

#: 「已上传/待传」状态文件(数据根下) —— 给历史页那一列看
#: ⚠️ **2026-11-20 起改成「一轮一个文件」**(B8)—— 原来是一个大 dict
#: (`upload_state.json`)⇒ **一个文件坏了, 其它轮次的状态全没了**
#: ⇒ 那些轮次的小牌全变「未传」(哪怕明明传过)⇒ 工人白传一遍。
#: ⇒ 现在是 `<数据根>/upload_state/<run_id>.json` ⇒ **一个坏文件只毁它自己**。
STATE_DIRNAME = "upload_state"

#: 旧版那个「一个大 dict」的状态文件 —— 只作**回落读**(万一还在),
#: ⚠️ **不再写它**(新的一轮一个文件)。
STATE_FILENAME = "upload_state.json"

#: 重试退避(秒) —— 第 1 次失败等 5s, 之后 30s / 2min / 10min, 封顶
BACKOFF = (5, 30, 120, 600)

#: 后台扫描间隔(秒)
SCAN_INTERVAL = 10.0


class UploadError(Exception):
    """上传相关的问题 —— 消息直接给工人看, 措辞照 §8.2 的规矩:
    「哪一件事 / 出了什么事 / 是不是板子的锅 / 下一步做什么」。
    """


# ───────────────────── 数值转换的护栏(2026-11-20 复查补) ─────────────────────
#
# ⚠️ **为什么要有**(2026-11-20 复查实测)—— 队列文件在 **U 盘**上 ⇒
#   「整段写坏 / 位翻转成合法 JSON」是**实况**(见「盘上 logs/ 会整段写坏」)
#   ⇒ 队列 JSON 里某个字段**可能是字符串**。
#   而这个文件里有**三处**把字段当数字用: `queued_at`(排序)、`next_at`
#   (到点没到)、`attempts`(退避次数)⇒ 以前**三处只护了一处**
#   (`run_id`)⇒ 一个非数字字段能让**整个历史页 500** / **整个队列停摆**。
#   ⇒ 统一走这两个助手: 读不出来就用默认值, **不许抛**。
def _as_float(value, default=0.0) -> float:
    """把字段读成 float —— 读不出来就用 default(**不许抛**)。"""
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value, default=0) -> int:
    """把字段读成 int —— 读不出来就用 default(**不许抛**)。"""
    try:
        if value is None or value == "":
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


# ───────────────────── 落盘的小工具(2026-11-20 复查补) ─────────────────────

#: 临时文件名的序号 —— 同一个进程里单调递增
_tmp_seq = 0

#: **正在排队中**的 run_id —— 排队是「先拷 PDF、后写 JSON」⇒ 中间那一下
#: PDF 已经在了、JSON 还没写 ⇒ 清孤儿的人会把它当成孤儿删掉。
#: ⇒ 排队期间把 run_id 记在这儿 ⇒ 清孤儿时跳过(见 `_orphan_pdfs`)。
_inflight = set()

#: **刚才传上去的是哪一代**(run_id → gen)—— 2026-11-20 复查补。
#: ⚠️ **为什么要有**: 「我上传的那一份」和「排队器**现在**放的那一份」
#:   可能是**两代**(工人点完上传又点了一次 ⇒ 队列里换成了新的一份;
#:   合并重测后重新排队 ⇒ 也是新的一份)。
#:   ⇒ 上一次上传**随后成功**时, 若不认代次 ⇒ 它会把**后一次**排队的那份
#:   一起删掉(工人点的第二次上传被静默吃掉), 甚至把「已上传」写在
#:   **服务器上收到的那份旧的**头上 ⇒ **好板子被当坏板**。
#: ⇒ 记下每次上传用的是哪一代 ⇒ 传回来时对不上 ⇒ 那就是**上一代** ⇒
#:   不许删新的一份、不许写「已上传」。
_last_uploaded_gen: dict = {}


def _tmp_path(path):
    """写「临时名 → 原子换名」时用的**临时文件名**。

    ⚠️ **临时名必须每次都不一样**(2026-11-20 复查实测出来的)——
       原来固定叫 `<run_id>.pdf.tmp` ⇒ **两个浏览器标签 / 一台机器两个
       前端实例**同时点上传 ⇒ 两份拷贝写**同一个临时名** ⇒ 互相踩:
       一方 `os.replace` 之后另一方 `copystat` 抛 `FileNotFoundError`
       (⇒ 报出来的是「本地磁盘写不动」—— **一句假话**, 实际是竞态),
       极端情况下**交错的半截内容**被换名当成完整报告交上去
       (服务器照样回 200 ⇒ 被标成「已上传」)。
       ⇒ 临时名带上 **pid + 序号** ⇒ 并发的写各写各的, 互不干扰。
    """
    global _tmp_seq
    _tmp_seq += 1
    return path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(), _tmp_seq))


def _fsync_path(path) -> None:
    """把一个**已经写好的**文件真的刷到盘上。

    ⚠️ **fsync 是必须的**(2026-11-20 复查)—— 只 `os.replace` 的话,
       内容还在**页缓存**里 ⇒ 板子**硬复位**(掉电)时页缓存一起没了 ⇒
       留下一个 **0 字节 / 半截**的文件 ⇒ 状态文件读不出来(那一轮的
       「已上传」凭空消失, 工人白传一遍) / 队列项读不出来(队列里那份
       PDF 变成**永久孤儿**)⇒ 项目自己已经吃过「盘上日志整段写坏」的亏。
    ⚠️ **读不着的文件不许抛** —— fsync 只是「尽力刷盘」, 刷不了就算了。
    """
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _fsync_dir(path) -> None:
    """把**目录**也刷一下 —— 换名本身也要落盘, 否则复位后可能看不到新名字。"""
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _atomic_write_text(path, text: str) -> None:
    """写一个文本文件: 临时名 → fsync → 原子换名 → 刷目录。"""
    tmp = _tmp_path(path)
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(str(tmp), str(path))
    _fsync_dir(path.parent)


def _sweep_tmp_files(base):
    """找出**属于某个正式文件**的临时文件(写一半留下的垃圾)。

    ⚠️ **临时名带 pid+序号**之后就没法靠固定后缀找了 ⇒ 改成**按前缀扫**:
       `<正式文件名>.<数字>.<数字>.tmp`。
    """
    out = []
    try:
        for p in base.parent.glob(base.name + ".*.tmp"):
            out.append(p)
    except OSError:
        pass
    return out


# ───────────────────────────── 配置 ─────────────────────────────

#: 配置里那两个数字的合法范围 —— **写错了不许把整个界面带崩**(坑 28)
TIMEOUT_RANGE = (1.0, 300.0)
MAX_QUEUE_RANGE = (1, 1000)
#: 队列的**字节**上限(MB)—— 份数上限之外的第二道闸(B9)
MAX_QUEUE_MB_RANGE = (1, 5000)


def _num(cfg: dict, key: str, default, lo, hi, cast=float):
    """从配置里取一个数字 —— **写错了不许炸, 回落到默认值**。

    ⚠️ **为什么这么要紧**: `settings()` 会被 `/api/config` 调用 ⇒ 它一抛,
    整个界面**连配置都加载不出来**(不只是上传这一项坏) ⇒
    「上传那一段里写错一个字 ⇒ 整台板子的界面全废」—— **不许**。
    ⚠️ 而且 **`enabled: false` 也照样炸** —— 解析是无条件的 ⇒ 一台
    **根本不用这个功能**的机器, 只要有人在配置里写错一个字, 界面就废了。
    ⇒ 做法: **打印一行警告 + 用默认值**, 不许把异常抛出去(坑 4 的老规矩:
    「配置读不到就崩」是不许的)。
    """
    raw = cfg.get(key, default)
    try:
        val = cast(raw)
    except (TypeError, ValueError):
        print("[upload] 配置 report.upload.%s 的值 %r 不是数字 —— 用默认值 %s"
              % (key, raw, default))
        return default
    if val < lo or val > hi:
        print("[upload] 配置 report.upload.%s 的值 %s 不在 %s~%s 之间 —— "
              "用默认值 %s" % (key, val, lo, hi, default))
        return default
    return val


def settings() -> dict:
    """读 `report.upload:` 那一段, 带默认值。

    ⚠️ **默认值全部是「关」** —— 没配地址就等于没这个功能(§8.2.6 红线:
    「没配上传地址 ⇒ 一个字都不显示」)。
    ⚠️ **这一段不许抛异常**(坑 28) —— 它在 `/api/config` 的路径上 ⇒
    抛了就是**整个界面挂不起来**, 不只是上传功能坏。
    """
    cfg = config.Config.get(CONFIG_KEY, {}) or {}
    if not isinstance(cfg, dict):
        cfg = {}
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "base_url": (cfg.get("base_url") or "").strip(),
        "token": (cfg.get("token") or "").strip(),
        "token_header": (cfg.get("token_header") or "X-Aging-Token").strip(),
        "ca_file": (cfg.get("ca_file") or "").strip(),
        "timeout_sec": _num(cfg, "timeout_sec", 15.0, *TIMEOUT_RANGE),
        "max_queue": _num(cfg, "max_queue", 50, *MAX_QUEUE_RANGE, cast=int),
        # ⚠️ **队列的字节上限**(B9)—— 队列吃的是工人存报告的那个盘 ⇒
        #   光有「份数」上限不够(每份约 1.5MB)。
        "max_queue_mb": _num(cfg, "max_queue_mb", 200, *MAX_QUEUE_MB_RANGE,
                             cast=int),
        "metadata_path": (cfg.get("metadata_path") or "/api/v1/runs").strip(),
        "pdf_path": (cfg.get("pdf_path")
                     or "/api/v1/runs/{upload_id}/report.pdf").strip(),
    }


#: `metadata_path` / `pdf_path` 的**默认值** —— 拿它们当「人家没改过」
#:   的判据(见 `_base_path_is_fatal`)。
DEFAULT_METADATA_PATH = "/api/v1/runs"
DEFAULT_PDF_PATH = "/api/v1/runs/{upload_id}/report.pdf"


def _base_has_path(base: str) -> bool:
    """`base_url` 里是不是带了**路径**(例: `https://host/api`)。

    ⚠️ **这条检查以前只写在文档里**(2026-11-20 复查发现)——
       `_config_problems` 的说明里明明写着「`base_url` 只能是主机根地址,
       写带了路径的 ⇒ 永远 404」, 而**代码里没有这条检查** ⇒ 照抄示例
       就踩 ⇒ 那一轮永远排队、永远重试, 界面只说「HTTP 404」。
    ⚠️ **末尾一个斜杠不算**(例 `https://host/`)⇒ 那是人家正常的写法。
    """
    try:
        parts = urllib.parse.urlsplit(base)
    except ValueError:
        return True
    return parts.path not in ("", "/")


def _base_path_is_fatal(s: dict) -> bool:
    """`base_url` 带了路径 ⇒ **是不是一定会拼出错的地址**。

    ⚠️ **分两种**(2026-11-20 复查)——
       · 人家**只**改了 `base_url`, `metadata_path` / `pdf_path` 还是
         默认值 ⇒ 拼出来的是 `https://host/api` + `/api/v1/runs`
         = `https://host/api/api/v1/runs` ⇒ **必定 404** ⇒ **拦住**
         (当场说人话, 好过传一万次)。
       · 人家**自己**把路径挪进了 `metadata_path` / `pdf_path`
         (例: `base_url=https://host/api` + `metadata_path=v1/runs`)
         ⇒ 拼出来的是对的 ⇒ **不许拦**(配置是人家写的, 我们不许替他改)。
    """
    base = (s.get("base_url") or "").strip()
    if not base.startswith(("http://", "https://")):
        return False
    if not _base_has_path(base):
        return False
    meta = (s.get("metadata_path") or "").strip()
    pdf = (s.get("pdf_path") or "").strip()
    return meta == DEFAULT_METADATA_PATH or pdf == DEFAULT_PDF_PATH


def _blocking_problems(s: dict) -> list:
    """**致命**的配置问题 —— 有了其中任何一条, 报告**根本传不上去**。

    ⚠️ **跟 `_config_problems` 的分工**(2026-11-20 B12 复查补上)——
       那儿会把**提示性**的问题也报出来(http 明文、路径配得对得上)
       ⇒ 那两条**不拦**, 只提醒 ⇒ **界面不该拿它们当「用不了」**。
       ⇒ 这一条只挑**真拦得住**的: 地址不是 http(s) / 带路径且路径项还是
       默认值 / `pdf_path` 里没有 `{upload_id}`。
    ⚠️ **只报告, 不改配置** —— 配置是人家写的, 我们不许替他改。
    """
    out = []
    base = (s.get("base_url") or "").strip()
    if not base.startswith(("http://", "https://")):
        out.append("base_url 不是 http(s) 地址(%s)" % base[:60])
    elif _base_path_is_fatal(s):
        out.append("base_url 带了路径(%s) —— 只能是主机根地址"
                   "(路径由 metadata_path / pdf_path 带着), "
                   "带着路径会永远 404" % base[:60])
    if "{upload_id}" not in (s.get("pdf_path") or ""):
        out.append("pdf_path 里没有 {upload_id} 占位符 —— 所有板子会传到"
                   "同一个地址互相覆盖")
    return out


def _config_problems(s: dict) -> list:
    """配置里**当场就能看出来的问题** —— 返回一句一句的人话。

    ⚠️ **为什么要有这个**(2026-11-20 复查实测)—— 两个坑都是「照抄示例
       就踩」型的:
       ① **`base_url` 写成了带路径的**(例: `https://host/api`)⇒ 代码是
          **直接拼接** `metadata_path`(默认 `/api/v1/runs`)⇒ 实际地址变成
          `https://host/api/api/v1/runs` ⇒ **404** ⇒ 那一轮永远排队、
          永远重试, 而界面只说「HTTP 404」。
          ⇒ **`base_url` 只能是主机根地址** —— 路径由 `metadata_path` /
          `pdf_path` 带着。
       ② **`pdf_path` 里没有 `{upload_id}`** ⇒ 所有板子都 PUT 到**同一个
          地址** ⇒ 后传的**覆盖**先传的 ⇒ **出货证据没了**。
    ⚠️ **致命的那几条**统一由 `_blocking_problems()` 给(两处口径不许分叉)
       ⇒ 这儿只负责**补上提示性的那两条**。
    ⚠️ 这里**只报告, 不改配置** —— 配置是人家写的, 我们不许替他改;
    真正拦住的动作在 `enqueue()`(那儿才是「这一轮没排上队」的地方)。
    """
    out = list(_blocking_problems(s))
    base = (s.get("base_url") or "").strip()
    if base.startswith("http://"):
        # ⚠️ **不拦**(内网自测可能就用 http)⇒ 但要说一句: token 和
        #   出厂报告**明文过网**。
        out.append("base_url 走的是 http(明文) —— token 和报告会明文过网")
    if base.startswith(("http://", "https://")) and _base_has_path(base) \
            and not _base_path_is_fatal(s):
        out.append("base_url 带了路径(%s) —— 路径要跟 "
                   "metadata_path / pdf_path 对得上" % base[:60])
    return out


def _config_ok(s: dict) -> bool:
    """配置有没有**致命**问题(有 ⇒ 不许排队)。

    ⚠️ **口径只有一处** —— 跟 `_blocking_problems()` 是同一份清单
       ⇒ 界面说的「现在能不能用」跟这儿拦不拦**永远一致**。
    """
    return not _blocking_problems(s)


def configured() -> bool:
    """这个功能现在能不能用 —— **没配地址就是不能**。

    界面用这个判断「要不要出现上传按钮/提示」; 接口用这个判断「要不要
    跟工人说没配」⇒ **没配的时候不许静默失败**(静默失败 = 工人点了没反应,
    以为传了)。
    """
    s = settings()
    return bool(s["enabled"] and s["base_url"])


def config_state() -> dict:
    """上传功能**现在能不能用** —— 给界面看的一张说明(2026-11-20 B12)。

    ⚠️ **为什么要分「配没配」和「配得对不对」**——
       `configured()` 只看「enabled 且填了 base_url」⇒ 地址写错了
       (不是 http / 带了路径 / `pdf_path` 里没有 `{upload_id}`)时,
       界面**照样摆着上传按钮** ⇒ 工人一点就撞 400 ⇒ **白折腾一趟**,
       而且**每次都撞** ⇒ 工人会以为板子坏了。
       ⇒ 这里把**致命问题**挑出来 ⇒ 界面**先说「现在能不能用」**,
       再说缺什么 ⇒ 按钮收起来, 留一句人话。
    ⚠️ **口径跟 `_config_ok()` 是同一份清单** ⇒ 界面说「用不了」的时候,
       后端**一定**也会拒收 ⇒ 两边不会打架。
    ⚠️ **提示性的问题**(http 明文等)**不算「用不了」** ⇒ 归到 `notes`。
    """
    s = settings()
    if not (s["enabled"] and s["base_url"]):
        # ⚠️ **没配 ⇒ 界面上一个字都不显示**(老规矩)⇒ 这里也不多嘴。
        return {"configured": False, "usable": False,
                "blocking": [], "notes": []}
    blocking = _blocking_problems(s)
    notes = [p for p in _config_problems(s) if p not in blocking]
    return {"configured": True, "usable": not blocking,
            "blocking": blocking, "notes": notes}


# ───────────────────────────── 元数据 ─────────────────────────────

def build_metadata(run: dict, results: list, pdf_path: str) -> dict:
    """这一轮要传给服务器的 JSON 摘要。

    ⚠️ **只放结论, 不放原始数据** —— `items[]` 里只有「哪一项 / 什么状态 /
    为什么 / 用了多久」; **metrics / log 一个都不带**(那是留在本机库里的
    原始采样数据, 是安全通道, 不外传)。
    """
    summary = run.get("summary") or {}
    items = []
    for r in (results or []):
        items.append({
            "name": r.get("test_name") or "",
            "status": r.get("status") or "",
            # 「为什么」只带**一句话**的结论 —— 失败原因本身就是给人看的
            "reason": (r.get("error") or "")[:500],
            "duration_sec": r.get("duration_sec"),
        })
    meta = {
        "run_id": run.get("id"),
        "sn": run.get("sn") or "",
        "operator": run.get("operator") or "",
        "batch": run.get("batch") or "",
        "started_at": run.get("started_at"),
        "finished_at": run.get("finished_at"),
        "verdict": run.get("status") or "",
        "counts": {
            "total": summary.get("total"),
            "passed": summary.get("passed"),
            "failed": summary.get("failed"),
            "error": summary.get("error"),
            "skipped": summary.get("skipped"),
            "not_run": summary.get("not_run"),
        },
        "items": items,
        "pdf_name": os.path.basename(pdf_path) if pdf_path else "",
        "pdf_size": _file_size(pdf_path),
        "pdf_sha256": _sha256(pdf_path),
        "uploaded_at": clock.now(),
    }
    return meta


def _file_size(path: str) -> int:
    try:
        return os.path.getsize(path) if path else 0
    except OSError:
        return 0


def _sha256(path: str) -> str:
    """报告文件的指纹 —— 对方那边可以核对「收到的是不是同一份」。"""
    if not path:
        return ""
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()


# ───────────────────────────── 队列(落盘) ─────────────────────────────

def _storage_lost() -> bool:
    """数据根**跟丢了**没有(U 盘被拔了, 且找不到它现在挂在哪儿)。

    ⚠️ **跟丢了就绝不往设备上写** —— 那正是「挂载点漂移」的**成因**
    (`server/clock.py` 写时钟锚点时有**同一道闸**)⇒ upload 这条路也得有。
    ⇒ 没有这道闸时: 盘一拔, 后台 worker 每 10 秒就在**设备上**建一次
    `upload_queue/` 目录 ⇒ 旧挂载点目录永远非空 ⇒ udisks2 下次就往后排
    ⇒ **漂移自我强化**(那个病根花了好几天才修掉)。
    ⚠️ **设备版永远 False** —— 没记设备 ⇒ 没有「跟丢」这回事 ⇒ 不挡事。
    """
    try:
        return bool(config.Config.storage_lost())
    except Exception:       # noqa: BLE001
        # ⚠️ **判据自己出问题时 ⇒ 宁可当成「丢了」**(2026-11-20 复查)——
        #   原来这里返回 False(=「没丢」)⇒ 判据一出问题就**继续往设备上
        #   写** ⇒ 正是「挂载点漂移」的成因 ⇒ 跟整个功能的原则相反。
        #   ⇒ 判据读不出来时**不写**(宁可不传, 也不在设备上留东西)。
        return True


def queue_dir():
    """队列目录 = 数据根下的 `upload_queue/`。

    ⚠️ **放数据根不放代码根** —— deb 版代码归 root, 工人写不进去(§8.2 那些
    报告/日志都写在数据根, 同一条理由)。
    ⚠️ **盘跟丢了 ⇒ 这里只算路径, 不 mkdir**(坑 31)—— 在设备上建目录
    = 把「挂载点漂移」的病根引回来。
    """
    d = config.Config.data_root() / QUEUE_DIRNAME
    if _storage_lost():
        return d
    d.mkdir(parents=True, exist_ok=True)
    return d


def _state_path(run_id: int):
    return queue_dir() / ("%s.json" % run_id)


def _pdf_path(run_id: int):
    return queue_dir() / ("%s.pdf" % run_id)


def read_item(run_id: int) -> dict:
    """读队列里某一项的状态(没有就是空 dict)。"""
    p = _state_path(run_id)
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_item(state: dict) -> None:
    p = _state_path(state["run_id"])
    if _storage_lost():
        # ⚠️ 盘跟丢了 ⇒ **不许在设备上建文件**(坑 31)
        raise UploadError(
            "数据盘现在用不了(盘被拔走了, 或者盘上的信息读不到) —— "
            "这一轮没排上队; "
            "插回盘之后再点一次上传, 报告还在盘上, 不影响测试结果")
    # ⚠️ **临时名每次都不一样 + 写完 fsync**(2026-11-20 复查)——
    #   固定名字 ⇒ 并发写互相踩(见 `_tmp_path`); 不 fsync ⇒ 硬复位后
    #   留下 0 字节文件 ⇒ 队列项凭空消失 ⇒ 那份 PDF 变永久孤儿。
    _atomic_write_text(p, json.dumps(state, ensure_ascii=False, indent=1))


def pending_items() -> list:
    """队列里所有待传的项(按入队时间排序 —— 先传先的)。

    ⚠️ **排序用项里的 `queued_at`(走 `clock.now()`), 不用文件 mtime**(坑 32)
    —— mtime 是**系统时钟** ⇒ 板子硬复位后时钟会倒挂几十天 ⇒ 刚排进去的
    那一份 mtime 反而**最小** ⇒ 一到队列上限, **新排的那一份第一个被淘汰**
    ⇒ 这一轮永远传不出去, 界面却说「已排队待传」。
    ⚠️ **一个文件读不出来不许毁掉整份清单** —— 以前 `sorted()` 的排序键
    里 `p.stat()` 抛一次, 整个 `pending_items()` 就返回空 ⇒
    那一瞬间**所有在排队的轮次都显示「未传」**。
    """
    out = []
    try:
        paths = list(queue_dir().glob("*.json"))
    except OSError:
        return out
    for p in paths:
        try:
            with open(p, encoding="utf-8") as f:
                it = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(it, dict):
            continue
        out.append(it)
    # ⚠️ **排序键也要有护栏**(2026-11-20 复查)—— `queued_at` 不是数字
    #   (盘上文件位翻转成合法 JSON 的实况)⇒ `float()` 一抛 ⇒ **整个历史页
    #   500** ⇒ 工人连别的轮次都看不了。⇒ 读不出来当 0(排在最前)。
    out.sort(key=lambda it: _as_float(it.get("queued_at"), 0.0))
    return out


def _discard_partial_copy(run_id: int) -> None:
    """排队写到一半 ⇒ 把**已经拷进去的那份 PDF** 删掉(含半截的临时文件)。

    ⚠️ **不删它就会变成孤儿** —— `pending_items()` 只 `glob("*.json")`
    ⇒ 看不见孤儿 ⇒ `trim_queue()` 也不会清它 ⇒ 磁盘慢慢漏(而且没人知道)。

    ⚠️ **`_pdf_path()` 本身也在 try 里面** —— 它内部会调 `queue_dir()`,
    而 `queue_dir()` 会 `mkdir` ⇒ **盘写不动时它自己也会抛 OSError**
    ⇒ 把 `_pdf_path()` 写在 try 外面 ⇒ 这个助手自己会把异常再抛一次 ⇒ 白改。
    ⚠️ **`unlink` 自己的 OSError 也要接住** —— 盘都写不动了, 删也可能失败。
    ⚠️ **只删 PDF, 不删状态文件** —— 状态文件此刻还没写成, 或者写的是老内容
    (老内容留着是对的)。
    ⚠️ **临时文件也要删** —— 拷贝是「先写临时名、再原子换名」(坑 30)
    ⇒ 半截的东西落在**临时名**上 ⇒ 不删它同样是垃圾。
    ⚠️ **临时名现在带 pid+序号**(2026-11-20)⇒ 扫不到固定的 `.pdf.tmp`
       了 ⇒ 改成**按前缀扫**(见 `_sweep_tmp_files`)。
    """
    try:
        base = _pdf_path(run_id)
        paths = (base,) + tuple(_sweep_tmp_files(base))
    except OSError:
        paths = ()
    for p in paths:
        try:
            p.unlink()
        except OSError:
            pass


def _queue_pdf_missing(run_id: int) -> bool:
    """队列里那份 PDF 是不是没了。

    ⚠️ **判据用「文件在不在」这个事实, 不去匹配消息字符串** —— 消息一改
    就失效(坑 25)。
    """
    try:
        return not _pdf_path(run_id).exists()
    except OSError:
        return True


def _drop_from_queue(run_id: int) -> bool:
    """把这一项**摘出队列**。返回**摘掉了没有**(盘写不动时可能删不掉)。

    用在哪: 队列里那份 PDF 没了 ⇒ 这一项**自己好不了**(重试一万次也传不
    上去)⇒ 不许留在队列里空转(既永远传不上去, 又永远占着一个位置)。

    ⚠️ **只删队列里的东西, 不动报告正本**(`reports/pdf/` 里那份还在, D22)
    ⇒ 这一轮回到「未传」⇒ 工人重新点一次上传会**重新排队**(重新拷一份)。
    ⚠️ **不动 `upload_state.json`** —— `statuses_for()` 的判据优先级是
    「已上传 > 待传(在队列里) > 其余」⇒ 不在队列里、状态里又不是「已上传」
    ⇒ **自然就落到「未传」** ⇒ 不必多写一个第三种状态。
    """
    try:
        state_p = _state_path(run_id)
        pdf_p = _pdf_path(run_id)
    except OSError:
        return False
    # ⚠️ **判据看「状态文件删掉没有」** —— 只有它不见了, 这一项才真的
    #   从队列里消失(`pending_items()` 只看 *.json)⇒ PDF 删不掉不要紧,
    #   下次重试反正也传不上去, 但**队列位置必须先让出来**。
    dropped = False
    for p in (state_p, pdf_p):
        try:
            p.unlink()
            if p == state_p:
                dropped = True
        except OSError:
            pass
    return dropped


def _drop_entry(run_id) -> None:
    """把队列里某一项(状态文件 + PDF 副本)删掉 —— **不动报告正本**。"""
    for p in (_state_path(run_id), _pdf_path(run_id)):
        try:
            p.unlink()
        except OSError:
            pass


def _entry_size(run_id) -> int:
    """队列里某一份占多少字节(读不到当 0)。"""
    try:
        return _pdf_path(run_id).stat().st_size
    except OSError:
        return 0


def _orphan_pdfs() -> list:
    """队列目录里**没有对应状态文件**的那些 PDF 副本(孤儿)。

    ⚠️ **为什么要有这个**(2026-11-20 复查实测)—— 队列项的 JSON 一旦
       读不出来(写一半断电 / 文件坏了), `pending_items()` 就**跳过它**
       ⇒ `trim_queue()` **看不见它** ⇒ 队列里那份 PDF **永远不会被清、
       也不会被传** ⇒ **磁盘慢慢漏**, 而且没人知道。
       ⇒ 这里按「有 PDF、没有 JSON」把孤儿找出来。
    ⚠️ **正在排队的那一份不许当孤儿**(2026-11-20)—— 排队是
       「先拷 PDF、后写 JSON」⇒ **中间那一下** PDF 已经在了、JSON 还没
       写 ⇒ 正好被当成孤儿删掉 ⇒ 工人刚点完上传, 队列里就没了。
       ⇒ 排队期间把 run_id 记在 `_inflight` 里 ⇒ 这里跳过它们。
    """
    out = []
    try:
        jsons = {p.stem for p in queue_dir().glob("*.json")}
        for p in queue_dir().glob("*.pdf"):
            if p.stem in jsons or p.stem in _inflight:
                continue
            out.append(p)
    except OSError:
        pass
    return out


def _sweep_stale_tmp() -> int:
    """清掉队列目录里**写一半留下的临时文件**。返回清了几份。

    ⚠️ 临时名带 pid+序号 ⇒ 认不出来就没法清 ⇒ 按 `*.tmp` 扫。
       这些是「拷贝写了一半」的残留 ⇒ 没人会传它们 ⇒ 只是占地方。
    ⚠️ **本进程正在写的那些不许清**(2026-11-20)—— 后台 worker 和
       工人手点**在同一个进程里**⇒ 清掉了它正在写的临时文件 ⇒
       它的 `os.replace` 抛 `FileNotFoundError` ⇒ 报出来的是
       「本地磁盘写不动」—— **一句假话**(实际是被自己清掉了)。
       ⇒ 临时名里带着 pid ⇒ **本进程的不清**。
    """
    n = 0
    me = os.getpid()
    paths = []
    # ⚠️ **三个地方都要扫**(2026-11-20 复查)—— 临时文件不只落在队列目录:
    #   ① 队列目录(拷贝 PDF 留下的);
    #   ② `upload_state/`(每一轮的状态 JSON 留下的);
    #   ③ 数据根下的旧版大 dict(回落读那个)。
    #   ⇒ 以前只扫 ① ⇒ ②③ 的垃圾**永远扫不到** ⇒ 盘越坏垃圾越多 ⇒
    #   U 盘空间本来就紧 ⇒ **越坏越传不动**。
    targets = []
    for getter, pat in ((queue_dir, "*.tmp"),
                        (_state_dir, "*.tmp"),
                        (config.Config.data_root, "upload_state.json.*.tmp")):
        try:
            targets.append((getter(), pat))
        except OSError:
            continue          # ⚠️ 盘写不动时 `queue_dir()` 自己也会抛
    for d, pat in targets:
        try:
            paths.extend(list(d.glob(pat)))
        except OSError:
            continue
    for p in paths:
        parts = p.name.rsplit(".", 3)
        try:
            pid = int(parts[-3]) if (len(parts) >= 3 and parts[-3].isdigit()) else None
        except (IndexError, ValueError):
            pid = None
        if pid == me:
            continue          # 本进程正在写的
        # ⚠️ **别删「还活着」的进程正在写的**(2026-11-20 复查)—— 两个
        #   服务实例共用一个数据根时, A 正在写 `42.pdf.111.3.tmp` ⇒ B 把
        #   它删了 ⇒ A 的 `os.replace` 抛 `FileNotFoundError` ⇒ A 报出来
        #   的是「本地磁盘写不动」—— **一句假话**(实际是被自己人清掉的)。
        #   ⇒ 那个 pid 还活着(在 /proc 里)⇒ 不许删。
        if pid is not None and os.path.exists("/proc/%d" % pid):
            continue
        try:
            p.unlink()
            n += 1
        except OSError:
            pass
    return n


def trim_queue(max_items: int, max_bytes: int = 0) -> int:
    """队列满了 ⇒ **丢最老的**(返回丢了几份)。

    ⚠️ **不许把盘写满** —— 产线的盘空间很紧, 报告队列无限长会顶爆数据根
    ⇒ 满了就丢最老的(那些是最没希望传上去的: 越老越没人管)。

    ⚠️ **上限不许是 0 或负数**(坑 29)—— `max_queue: 0`(或者写成字符串
    `"0"`)⇒ 「满了就丢最老的」会把**刚排进去的那一份连同 PDF 一起删掉**
    ⇒ 这一轮永远传不出去, 界面却说「已排队待传」;
    `max_queue: -1`(少写一个符号)⇒ 循环永远成立 ⇒ `pop(0)` 弹空列表
    ⇒ **IndexError** ⇒ 这一轮**已经排进队列了**却抛异常 ⇒ 工人看到
    「没排上队」—— **这句是假的**(队列里有, 后台还会传)。
    ⇒ 这里把上限**夹到至少 1**, 坏值另有一层(见 `settings()` 的 `_num`)。
    """
    try:
        max_items = int(max_items)
    except (TypeError, ValueError):
        max_items = 50
    if max_items < 1:
        max_items = 1
    try:
        max_bytes = int(max_bytes)
    except (TypeError, ValueError):
        max_bytes = 0
    # ⚠️ **先把垃圾清掉**(2026-11-20)—— 孤儿 PDF 和写一半的临时文件
    #   都**不算队列里的东西**(传不了、也占地方)⇒ 不清就漏盘。
    _sweep_stale_tmp()
    orphans = _orphan_pdfs()
    for p in orphans:
        try:
            p.unlink()
        except OSError:
            pass
    items = pending_items()
    dropped = 0
    while len(items) > max_items:
        old = items.pop(0)
        _drop_entry(old.get("run_id"))
        dropped += 1
    # ⚠️ **字节上限**(B9)—— 队列里每一份都是一份报告 PDF 的副本
    #   (约 1.5MB)⇒ 光有「份数」上限不够: 份数不多但每份很大时,
    #   队列照样能把数据根吃满 ⇒ **队列也占着工人存报告的那个盘**。
    #   ⇒ 再加一道**字节上限** ⇒ 超了就丢最老的(跟份数上限一个规矩)。
    #   ⚠️ **字节上限 <= 0 ⇒ 不启用**(默认配置给的是 200MB, 不为 0)。
    if max_bytes > 0:
        total = sum(_entry_size(it.get("run_id")) for it in items)
        while items and total > max_bytes:
            old = items.pop(0)
            rid = old.get("run_id")
            total -= _entry_size(rid)
            _drop_entry(rid)
            dropped += 1
    return dropped


# ───────────────────────────── 「已上传」状态 ─────────────────────────────

def _state_dir():
    """「每轮一个文件」那个状态目录 = 数据根下的 `upload_state/`。

    ⚠️ **盘跟丢了 ⇒ 只算路径, 不 mkdir**(跟 `queue_dir()` 同一道闸, 坑 31)。
    """
    d = config.Config.data_root() / STATE_DIRNAME
    if _storage_lost():
        return d
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print("[upload] 状态目录建不了: %r" % (e,))
    return d


def _run_state_path(run_id: int):
    """某一轮的状态文件 = `<数据根>/upload_state/<run_id>.json`。"""
    return _state_dir() / ("%s.json" % run_id)


def _legacy_state_file():
    """旧版那个「一个大 dict」的状态文件 —— 只作**回落读**。"""
    return config.Config.data_root() / STATE_FILENAME


def read_states() -> dict:
    """`{run_id: {"status": "uploaded"|"queued", ...}}` —— 给历史页那一列。

    ⚠️ **一个文件一个状态**(B8)⇒ 读的时候**逐个 try** ⇒
    **一个坏文件只毁它自己**(不许毁掉整份清单 —— 那样所有轮次的小牌
    会一起变「未传」, 工人白传一遍)。
    ⚠️ **旧版那个大 dict 也读**(回落)—— 万一它还在(这台机器上曾经跑过
    旧版)⇒ 别把已有的「已上传」记录弄丢。**只读不写**。
    """
    out = {}
    # ① 旧版的大 dict(回落)—— 先垫底
    try:
        with open(_legacy_state_file(), encoding="utf-8") as f:
            legacy = json.load(f)
        if isinstance(legacy, dict):
            for k, v in legacy.items():
                if isinstance(v, dict):
                    out[str(k)] = v
    except (OSError, ValueError):
        pass
    # ② 新版: 一轮一个文件
    try:
        paths = list(_state_dir().glob("*.json"))
    except OSError:
        paths = []
    for p in paths:
        try:
            with open(p, encoding="utf-8") as f:
                it = json.load(f)
        except (OSError, ValueError):
            continue          # ⚠️ 一个坏文件只毁它自己
        if not isinstance(it, dict):
            continue
        rid = it.get("run_id")
        if rid is None:
            try:
                rid = p.stem
            except Exception:      # noqa: BLE001
                continue
        out[str(rid)] = it
    return out


def _write_state(run_id: int, status: str, message: str) -> None:
    if _storage_lost():
        # ⚠️ 盘跟丢了 ⇒ **状态文件也不许写在设备上**(坑 31)
        return
    p = _run_state_path(run_id)
    try:
        _atomic_write_text(p, json.dumps({
            "run_id": run_id,
            "status": status,
            "at": clock.now(),
            "message": message[:300],
        }, ensure_ascii=False, indent=1))
    except OSError as e:
        # ⚠️ **写失败要留下一句话**(别静默)—— 否则界面上「已上传」永远
        # 不出现, 而服务器上其实已经收下了 ⇒ 两头对不上, 没人知道原因。
        print("[upload] 状态文件写不动: %r" % (e,))


def _remove_state(run_id: int) -> bool:
    """把某一轮的状态**作废**(删掉它那个文件)。

    ⚠️ **「未传」是「没有条目」时的默认态** —— `statuses_for()` 查不到
    就是它 ⇒ 所以作废就是**删条目**, 不需要第三种状态值。
    ⚠️ **旧版那个大 dict 也得清一条**(它在的话)—— 不然作废不彻底。
    """
    ok = False
    try:
        _run_state_path(run_id).unlink()
        ok = True
    except OSError:
        pass
    try:
        legacy = _legacy_state_file()
        with open(legacy, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and str(run_id) in data:
            data.pop(str(run_id), None)
            # ⚠️ **写回旧 dict 也要过「盘跟丢了」那道闸**(2026-11-20 复查)——
            #   以前这一支没过闸 ⇒ 拔盘状态下会在**设备上**落一个
            #   `upload_state.json.tmp` ⇒ 又是漂移的养料。
            if _storage_lost():
                return ok
            _atomic_write_text(legacy, json.dumps(data, ensure_ascii=False,
                                                  indent=1))
            ok = True
    except (OSError, ValueError):
        pass
    return ok


def _tombstone_path(run_id: int):
    """某一轮的**作废墓碑** = `<数据根>/upload_state/<run_id>.tombstone`。

    ⚠️ **为什么要有墓碑**(2026-11-20 复查实测出来的)—— 「父轮被合并 ⇒
       那一轮的『已上传』作废」这件事, 光删文件**不够**, 有两个洞:
       ① **摘不掉**(盘写不动 ⇒ 连删都失败)⇒ 队列里那份**合并前**的 PDF
          留在队列里 ⇒ 后台 worker 照样把它传上去 ⇒ 服务器上留着一份
          **重测前判 failed 的报告** ⇒ **好板子被当坏板**(坑 17 的原意
          正是要防这个)。
       ② **在途的那一次上传**: 合并发生时工人正点着上传 / worker 正在
          重试 ⇒ 合并把它作废了 ⇒ 这次上传随后成功 ⇒ 「已上传」又被
          写回去 ⇒ 服务器上收到的**还是合并前那份**。
       ⇒ 墓碑 = 「这一轮的旧版本已经作废了」的**持久标记**:
          · 有墓碑 ⇒ 后台**不许**再传这一轮(旧的);
          · 有墓碑 ⇒ **不许**再写「已上传」;
          · 工人**重新点一次上传** ⇒ 排队时清掉墓碑 ⇒ 新版本才传得上去。
    """
    return _state_dir() / ("%s.tombstone" % run_id)


def _has_tombstone(run_id) -> bool:
    """这一轮有没有作废墓碑。"""
    try:
        return _tombstone_path(run_id).exists()
    except OSError:
        return False


def _write_tombstone(run_id: int, reason: str) -> bool:
    """立一个作废墓碑。返回立成了没有。"""
    if _storage_lost():
        return False
    try:
        p = _tombstone_path(run_id)
        _atomic_write_text(p, json.dumps({
            "run_id": run_id,
            "at": clock.now(),
            "reason": reason[:300],
        }, ensure_ascii=False, indent=1))
        return True
    except OSError as e:
        print("[upload] 作废墓碑写不下: %r" % (e,))
        return False


def _clear_tombstone(run_id: int) -> None:
    """清掉墓碑 —— 工人**重新排队**时叫(这一轮的新版本要传上去)。"""
    try:
        _tombstone_path(run_id).unlink()
    except OSError:
        pass


def invalidate_run(run_id: int) -> None:
    """这一轮的**结论变了**(父轮被重测合并)⇒ 「已上传」的那一份**作废**。

    ⚠️ **为什么必须作废**(D27 / 坑 17): 合并会让父轮的结论与 PDF 都变
    (runner 重导合并版并**原地覆盖**)。若不作废, 接收端留着的**是重测
    之前那份**(比如判 failed), 而本地/盘上已经是 passed ⇒
    **收货的人按服务器那份判, 会把好板子当坏板**。
    ⇒ **作废两样**: ① 这一轮的「已上传」条目(⇒ 界面回到「未传」)
    ② 队列里压着的那份 PDF 副本(⇒ 重试不会把旧版传上去)。

    ⚠️ **只动上传相关的东西** —— 报告正本(`reports/pdf/`)一个字不动(D22)。
    ⚠️ **由 `db.py` 的合并钩子调用**(钩子名是中性的, 见 `server/db.py`)。
    ⚠️ **先立墓碑, 再摘队列**(2026-11-20)—— 顺序反了的话, 摘队列那几步
       要是不成功(盘写不动), 就**没有任何东西挡住**后台把**合并前**那份
       传上去 ⇒ 服务器上留着重测前判 failed 的报告 ⇒ **好板子被当坏板**。
       ⇒ 墓碑是**兜底**: 摘不掉也有它挡着。
    """
    _write_tombstone(run_id, "父轮被重测合并, 这一轮的旧版本作废")
    try:
        dropped = _drop_from_queue(run_id)
    except Exception as e:                       # noqa: BLE001
        dropped = False
        print("[upload] 作废队列项出错(不影响测试): %r" % (e,))
    if not dropped:
        # ⚠️ **摘不掉也要说一句** —— 有墓碑挡着, 旧版本传不上去;
        #   但本地还压着一份旧副本 ⇒ 占地方。
        print("[upload] 作废时队列项没摘掉(盘写不动?): run_id=%s" % (run_id,))
    try:
        _remove_state(run_id)
    except Exception as e:                       # noqa: BLE001
        print("[upload] 作废上传状态出错(不影响测试): %r" % (e,))


def statuses_for(run_ids) -> dict:
    """一批轮次的上传状态 —— 历史页那一列用。

    ⚠️ **一次读盘算完所有行** —— 状态文件 + 队列各读一次, 不按行去读
    (历史页 50 行 ⇒ 50 次读盘 = 每开一次历史页都白IO一把)。
    """
    if not configured():
        return {}
    states = read_states()
    pending = {}
    for it in pending_items():
        rid = it.get("run_id")
        if rid is None:
            continue
        try:
            rid_int = int(rid)
        except (TypeError, ValueError):
            # ⚠️ **一个坏文件不许把整个历史页带崩**(2026-11-20 复查)——
            #   队列里某个 JSON 的 run_id 不是数字 ⇒ 这里一抛 ⇒
            #   `/api/history` 500 ⇒ **整个历史页打不开**(工人连别的
            #   轮次都看不了)⇒ 这一项跳过就好。
            continue
        if _has_tombstone(rid_int):
            # ⚠️ **有作废墓碑的 ⇒ 不算「待传」**(2026-11-20)——
            #   那一轮已经被重测合并了 ⇒ 队列里压着的是**合并前**那份
            #   ⇒ 它**永远不会被传上去**⇒ 显示「待传」就是在骗工人
            #   (他会以为等着就行)⇒ 显示「未传」⇒ 他重新点一次上传。
            continue
        pending[rid_int] = it
    out = {}
    for rid in run_ids:
        st = states.get(str(rid))
        if st and st.get("status") == "uploaded":
            out[rid] = {"status": "uploaded", "message": st.get("message", "")}
        elif rid in pending:
            it = pending[rid]
            out[rid] = {
                "status": "queued",
                "message": it.get("last_error", "") or "已排队待传",
                "attempts": it.get("attempts", 0),
            }
        else:
            out[rid] = {"status": "not_uploaded", "message": ""}
    return out


def status_of(run_id: int) -> dict:
    """某一轮的上传状态 —— 界面那列用。

    判据优先级: **已上传** > **待传(在队列里)** > **未传**。
    ⚠️ 没配上传地址时一律回「未配」⇒ 界面那一列**整列不显示**。
    """
    if not configured():
        return {"status": "unconfigured", "message": ""}
    return statuses_for([run_id]).get(
        run_id, {"status": "not_uploaded", "message": ""})


# ───────────────────────────── 排队 / 上传 ─────────────────────────────

async def enqueue(run_id: int) -> dict:
    """把某一轮**排进上传队列**(落盘)。

    做的事: 收拢元数据 + **把 PDF 拷一份进队列目录** + 写状态文件。

    ⚠️ **为什么拷一份**: 报告文件在 `reports/pdf/` 下, 那是本机的报告目录
    (工人可能清、可能被下一轮覆盖、可能整个目录被重导); 队列里存自己的
    副本 ⇒ 传到一半断电、或者过两天才传, 都还传得上去。
    """
    run = await db.Database.get_run(run_id)
    if not run:
        raise UploadError("这一轮不在历史里, 找不到要上传的报告")
    # ⚠️ **配置有致命问题 ⇒ 不许排队**(2026-11-20 复查)——
    #   `base_url` 不是 http(s) / `pdf_path` 里没有 `{upload_id}` ⇒
    #   前者拼出来的地址是错的(404), 后者让**所有板子传同一个地址**
    #   ⇒ 后传的覆盖先传的 ⇒ **出货证据没了**。
    #   ⇒ 宁可现在说人话, 也不让它在队列里空转一百次。
    _s = settings()
    if not _config_ok(_s):
        raise UploadError(
            "上传服务器的地址配得不对(%s) —— 这一轮没排上队; "
            "报告还在本地, 不影响测试结果"
            % ("; ".join(_config_problems(_s)) or "地址不是 http(s)"))
    stored = run.get("pdf_path")
    path = report.resolve_pdf_path(stored) if stored else None
    if path is None:
        raise UploadError(
            "这一轮还没有报告文件 —— 请先点「重新导出 PDF」, 导出来再上传")
    meta = build_metadata(run, run.get("results") or [], str(path))

    # ⚠️ **SN 读不到 ⇒ 不许排队**(2026-11-20 复查实测出来的)——
    #   幂等键是 `(sn, run_id)`(坑 14)⇒ `sn` 是 `unknown` 时, **两块板子
    #   的同一个 run_id 会撞成同一个键** ⇒ 后传的**覆盖**先传的 ⇒
    #   **出货证据没了**。而接收端那条兜底本来就是「SN 为空/`unknown`
    #   ⇒ 拒收」(设计文档 §20.2)⇒ 板子这侧提前拦, 免得白排队、
    #   白重试, 还把别人的那份盖掉。
    #   ⇒ 消息按四件事说全, **不许出现「失败」两个字**(D11)。
    sn = str(meta.get("sn") or "").strip()
    if not sn or sn == identity.UNKNOWN:
        raise UploadError(
            "这一轮没读到设备 SN(认不出是哪台板子) —— 这一轮没排上队; "
            "报告还在本地, 不影响测试结果")

    if _storage_lost():
        # ⚠️ **盘跟丢了 ⇒ 不许往设备上写**(坑 31)—— 那正是挂载点漂移的成因。
        raise UploadError(
            "数据盘现在用不了(盘被拔走了, 或者盘上的信息读不到) —— "
            "这一轮没排上队; "
            "插回盘之后再点一次上传, 报告还在盘上, 不影响测试结果")

    src = str(path)
    # ⚠️ **先看盘上还有没有地方放**(B9)—— 队列里那份是报告的**副本**
    #   (约 1.5MB)⇒ 盘满了的时候, 拷到一半失败 ⇒ 留下半截的垃圾
    #   ⇒ **提前说人话**比拷到一半失败好。
    #   ⚠️ **读不到空间就当够**(同 disk_space 那条老规矩: 读不到不许把
    #   测试搞挂)。
    free_mb = disk_space.free_space_mb()
    if free_mb is not None:
        need_mb = (_file_size(src) / (1024 * 1024)) + 1.0
        if free_mb < need_mb:
            raise UploadError(
                "本地磁盘写不动(剩余空间不够放排队用的那份报告) —— "
                "这一轮没排上队; 报告还在本地, 腾出空间后再点一次上传, "
                "不影响测试结果")
    try:
        # ⚠️ **三处写盘点全都在这个 try 里**(坑 24)—— 建目录 / 拷 PDF /
        #   写状态文件, **一个都不许漏** ⇒ 盘写不动时不会漏出裸的 OSError
        #   ⇒ `main.py` 接得住(UploadError ⇒ HTTP 400 + 一句人话)
        #   ⇒ 而不是一句英文「Internal Server Error」。
        queue_dir()
        dst = _pdf_path(run_id)
        _inflight.add(str(run_id))
        # ⚠️ **拷贝要「先写临时名、再原子换名」**(坑 30)—— 直接往最终名字上
        #   拷, 后台 worker 正在读这一份时, 操作员又点一次上传 ⇒
        #   worker 读到的是**新旧混合的半截 PDF** ⇒ 服务器收下一份坏掉的
        #   报告, **而且它照样回 200、被标成「已上传」** ⇒ 比传不上去更难查。
        # ⚠️ **临时名每次都不一样 + 拷完 fsync**(2026-11-20 复查)——
        #   固定名字 ⇒ 并发上传互相踩(见 `_tmp_path`); 不 fsync ⇒ 硬复位
        #   后可能留下半截的 PDF(服务器照样回 200)。
        tmp = _tmp_path(dst)
        shutil.copy2(src, str(tmp))
        _fsync_path(tmp)
        os.replace(str(tmp), str(dst))
        _fsync_dir(dst.parent)
        old = read_item(run_id)
        state = {
            "run_id": run_id,
            "meta": meta,
            # ⚠️ **坏值不许传染**(2026-11-20 复查)—— 旧项里 `attempts`
            #   不是数字 ⇒ 原样带进新状态 ⇒ 后面每次失败都再抛一次。
            "attempts": _as_int(old.get("attempts"), 0),
            "next_at": clock.now(),          # 立刻就能传
            "last_error": "",
            # ⚠️ **重新排队 ⇒ 刷新入队时间**(2026-11-20 复查)—— 原来沿用
            #   **旧的** `queued_at` ⇒ 这一份在队列里仍然算「最老的」⇒
            #   队列一满, `trim_queue` **先把它弹掉** ⇒ 工人刚点的这次
            #   上传**静默消失**(界面回落成「未传」)。⇒ 重新排队的就是
            #   **最新的一份** ⇒ 时间刷新。
            "queued_at": clock.now(),
            # ⚠️ **代次(gen)**(2026-11-20 复查)—— 排队器里放的那一份
            #   每次排队换一个新值 ⇒ 「**我上传的那一份**」和「**排队器
            #   现在放的那一份**」分得开 ⇒ 传成功之后不许把**后一次**
            #   排队的那份一起删掉(见 `_after_attempt`)。
            "gen": uuid.uuid4().hex,
        }
        write_item(state)
        # ⚠️ **墓碑最后才清**(2026-11-20 复查)—— 以前是在**拷贝之前**就
        #   清 ⇒ 拷贝失败(盘满/写不动)⇒ 墓碑已经没了 ⇒ 旧版本(合并**前**
        #   那份判 failed 的)失去了**唯一的保护** ⇒ 它可能照样被传上去
        #   ⇒ **好板子被当坏板**。
        #   ⇒ 现在: 新的一份**落盘成功之后**才清墓碑。
        _clear_tombstone(run_id)
        if _has_tombstone(run_id):
            # ⚠️ **清不掉**(盘写不动)⇒ 旧版本还挡着 ⇒ 这一轮等于**没排
            #   上队**(worker 看见墓碑会跳过它)⇒ 把刚写的东西收掉, 跟
            #   工人说人话(不许留下一个永远传不上去的队列项)。
            _drop_from_queue(run_id)
            raise UploadError(
                "旧版本的作废标记清不掉(盘写不动?) —— 这一轮没排上队; "
                "报告还在本地, 腾出空间后再点一次上传, 不影响测试结果")
    except UploadError:
        # 「盘跟丢了」这一类 —— 消息已经是人话, 不用再包一层。
        _discard_partial_copy(run_id)
        raise
    except OSError as e:
        # 写不动 ⇒ 这一轮**没排上队** ⇒ 把刚拷进去的那半张 PDF 收掉(坑 26)
        _discard_partial_copy(run_id)
        # ⚠️ 消息按「四件事都说全」的规矩写(哪一项 / 出了什么事 / 是不是
        #   板子的锅 / 下一步做什么)—— ⚠️ **不许出现「失败」两个字**(D11:
        #   产线上「失败」= 这一项不合格 ⇒ 这里不是那回事)⇒ 写「写不动」。
        raise UploadError(
            "本地磁盘写不动(存不下排队用的那份报告: %s) —— 这一轮没排上队; "
            "报告还在本地, 腾出空间后再点一次上传, 不影响测试结果"
            % str(e)[:120])
    finally:
        _inflight.discard(str(run_id))
    _write_state(run_id, "queued", "已排队待传")
    # ⚠️ **两道上限都生效**(B9): 份数 + 字节 ⇒ 队列永远吃不满盘。
    _s = settings()
    trim_queue(_s["max_queue"], _s["max_queue_mb"] * 1024 * 1024)
    return state


def backoff_seconds(attempts: int) -> int:
    """第 N 次失败之后等多久再试(秒) —— 5s → 30s → 2min → 10min, 封顶。"""
    if attempts < 1:
        attempts = 1
    idx = min(attempts - 1, len(BACKOFF) - 1)
    return BACKOFF[idx]


def _ssl_context(ca_file: str):
    """自签 CA 就用它; 没配就用系统默认(⚠️ **不许**关校验)。"""
    if not ca_file:
        return ssl.create_default_context()
    try:
        return ssl.create_default_context(cafile=ca_file)
    except (OSError, ssl.SSLError) as e:
        raise UploadError("证书文件用不了(%s) —— 检查配置里的 ca_file" % e)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """**不跟随重定向**的 handler。

    ⚠️ **为什么必须禁掉**(2026-11-20 复查实测)—— `build_opener` 默认带
       `HTTPRedirectHandler` ⇒ 对方回一个 302 时:
       ① **token 会被原样转发到重定向目标**(那把是**全局 token**, D24)
          ⇒ 泄给第三方;
       ② **POST 被降级成 GET**(重定向到别的方法)⇒ **请求体丢了**
          ⇒ 服务器收不到这一轮 ⇒ 板子拿不到 `upload_id` ⇒ 走兜底键
          ⇒ PUT 打到 `<sn>_<run_id>/report.pdf` ⇒ 接收端多半 404 ⇒
          **这一轮永远传不上去、永远重试**, 而界面只说「HTTP 404」。
       ⇒ 禁掉 ⇒ 3xx 直接当「没传上去」(状态码不是 2xx)⇒ 消息里能看出
         真实状态码, 也不用把 token 交出去。
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None       # 返回 None ⇒ urllib 抛 HTTPError ⇒ 我们拿到 3xx


def _opener(ctx=None):
    """**不走任何代理**的 opener(坑 19)。

    ⚠️ **为什么必须显式禁掉**: 裸 `urllib.request.urlopen()` **认环境变量**
    (`http_proxy` / `https_proxy`)⇒ 产线上常常设了代理 ⇒ 上传会**走代理**
    ⇒ 要么被代理劫走(报告送到别处), 要么代理不通就一直失败。
    ⇒ `ProxyHandler({})` = **空代理表** = 不走任何代理。
    ⚠️ **`start.sh` 里已经绕过了**(`build_opener(ProxyHandler({}))` +
    `curl --noproxy '*'`)⇒ 上传这条路要**跟齐**, 两边一个口径。
    ⚠️ **不改成「读环境变量再判断」** —— 直接禁掉最简单, 也最不容易被
    环境变量绕进去。
    ⚠️ **TLS 的 context 得挂在 `HTTPSHandler` 上** —— `OpenerDirector.open()`
    **没有** `context` 那个参数(只有 `urlopen()` 有)⇒ 挂错地方就是
    「自签 CA 配了也不生效」。
    ⚠️ **重定向也不许跟**(见 `_NoRedirect`)—— 不然 token 会跟着 302 走。
    """
    handlers = [urllib.request.ProxyHandler({}), _NoRedirect()]
    if ctx is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


def _http(method: str, url: str, body=None, headers: dict = None,
          timeout: float = 15.0, ctx=None):
    """一次 HTTP 请求 —— **只用标准库**。

    返回 (status_code, body_text)。**非 2xx 不抛异常**, 由调用方判 ——
    这样「服务器回 500」和「连不上」能分开说给工人听。
    """
    req = urllib.request.Request(url, data=body, method=method)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with _opener(ctx).open(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.getcode(), raw.decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        except Exception:
            raw = b""
        return e.code, raw.decode("utf-8", "replace")
    except urllib.error.URLError as e:
        raise UploadError("连不上上传服务器(%s) —— 报告已排队, 有网时会自动重传"
                          % (getattr(e, "reason", e),))
    except (OSError, ValueError) as e:
        raise UploadError("上传请求没发出去(%s) —— 报告已排队, 有网时会自动重传"
                          % e)


def _upload_blocking(run_id: int) -> tuple:
    """真正发一次 —— **同步阻塞**(在执行器里跑)。返回 (ok, message)。"""
    s = settings()
    state = read_item(run_id)
    if not state:
        return False, "队列里没有这一轮"
    # ⚠️ **记下这是哪一代**(2026-11-20 复查)—— 传成功之后 `_after_attempt`
    #   要拿它跟「排队器现在放的那一份」对一对 ⇒ 对不上就说明传上去的是
    #   **上一代**(工人又排了一次队)⇒ 不许删新的一份、不许写「已上传」。
    _last_uploaded_gen[run_id] = state.get("gen")
    # ⚠️ **不许无限涨**(2026-11-20 复查)—— 这张表按 run_id 记 ⇒ 跑了几千轮
    #   就是几千个键 ⇒ 长期跑着的服务会慢慢漏内存 ⇒ 只留最近这些。
    if len(_last_uploaded_gen) > 256:
        for _k in list(_last_uploaded_gen)[:-256]:
            _last_uploaded_gen.pop(_k, None)
    meta = state.get("meta") or {}
    pdf = _pdf_path(run_id)
    if not pdf.exists():
        return False, "队列里那份报告文件不见了(可能被清理过)"

    ctx = _ssl_context(s["ca_file"])
    # ⚠️ **鉴权头两步都要带**(坑 21)—— 一把全局 token(D24)⇒ 接收端对
    #   **每个**接口都校验 ⇒ 只给 POST 带、PUT 不带 ⇒ PUT 401 ⇒
    #   这一轮**永远传不上去**(还会在队列里一直重试, 每回都 401)
    #   ⇒ 看起来像「服务器坏了」。
    auth = {s["token_header"]: s["token"]} if s["token"] else {}
    headers = {"Content-Type": "application/json", **auth}

    base = s["base_url"].rstrip("/")
    meta_url = base + "/" + s["metadata_path"].lstrip("/")
    code, text = _http("POST", meta_url,
                       body=json.dumps(meta, ensure_ascii=False).encode("utf-8"),
                       headers=headers, timeout=s["timeout_sec"], ctx=ctx)
    if not (200 <= code < 300):
        return False, "服务器没收下这一轮的信息(HTTP %s)%s" % (
            code, (": " + text[:200]) if text else "")

    upload_id = ""
    try:
        obj = json.loads(text) if text else {}
        if isinstance(obj, dict):
            upload_id = str(obj.get("upload_id") or obj.get("id") or "")
    except ValueError:
        upload_id = ""
    if not upload_id:
        # ⚠️ **兜底必须是 `(sn, run_id)`**(坑 14)—— 只用 `str(run_id)` 时,
        #   多台设备共用一个接收端 ⇒ A 板第 42 轮会撞进 B 板第 42 轮 ⇒
        #   **覆盖别人的报告**(出货证据没了)。
        #   ⇒ 跟接收端的目录命名 `<sn>_<run_id>/` 一个口径。
        #   ⚠️ 对方**正常会回** `upload_id`(§7.1 已写明这是硬要求)——
        #   这里只是「万一它没回」的保险, 不是正常路径。
        #   ⚠️ **SN 为空的轮次压根排不进队**(见 `enqueue()`)⇒ 这里不会
        #   再拼出 `unknown_42` 那种**两块板子会撞**的键。
        upload_id = "%s_%s" % (str(meta.get("sn") or "").strip(), run_id)

    # ⚠️ **键要转义**(2026-11-20 复查)—— SN 来自 `/proc/cmdline`,
    #   万一里面有个 `#` / `?` / `/` ⇒ 直接拼进 URL 会**拼坏路径**
    #   (query 串被截断 / 路径多一层)⇒ 传到别的地方去。
    quoted_id = urllib.parse.quote(str(upload_id), safe="")
    pdf_url = base + "/" + s["pdf_path"].lstrip("/").replace(
        "{upload_id}", quoted_id)
    with open(pdf, "rb") as f:
        data = f.read()
    code, text = _http("PUT", pdf_url, body=data,
                       headers={"Content-Type": "application/pdf", **auth},
                       timeout=s["timeout_sec"], ctx=ctx)
    if not (200 <= code < 300):
        return False, "报告文件没传上去(HTTP %s)%s" % (
            code, (": " + text[:200]) if text else "")
    return True, "已上传到服务器"


async def _try_upload(run_id: int) -> tuple:
    """试传一次(把阻塞调用丢到执行器里)⇒ 返回 (ok, message)。"""
    import asyncio
    loop = asyncio.get_event_loop()
    try:
        return await loop.run_in_executor(None, _upload_blocking, run_id)
    except UploadError as e:
        return False, str(e)
    except Exception as e:                       # noqa: BLE001
        return False, "上传时出错(%s)" % (e,)


async def upload_now(run_id: int) -> dict:
    """**工人手动触发**的一次上传。

    顺序: 排队(落盘) → 立刻试一次 ⇒ 工人点完马上知道结果。
    试失败了**不丢**, 留在队列里由后台继续重试。
    """
    if not configured():
        raise UploadError("没配上传服务器地址 —— 这一版没启用这个功能")
    await enqueue(run_id)
    ok, msg = await _try_upload(run_id)
    await _after_attempt(run_id, ok, msg)
    return {"ok": ok, "message": msg, "run_id": run_id}


async def _after_attempt(run_id: int, ok: bool, msg: str) -> None:
    """一次尝试之后: 成功 ⇒ 出队; 失败 ⇒ 记次数 + 定下次时间。"""
    if ok:
        # ⚠️ **有作废墓碑 ⇒ 不许写「已上传」**(2026-11-20 复查实测)——
        #   合并发生时, 工人正点着上传 / worker 正在重试 ⇒ 合并把这一轮
        #   作废了 ⇒ 这次上传**随后成功**(传上去的是**合并前**那份 PDF)
        #   ⇒ 若这里照样写「已上传」⇒ 界面说「已上传」, 而服务器上留着的
        #   是**重测前判 failed 的那份** ⇒ **好板子被当坏板**(坑 17)。
        #   ⇒ 有墓碑就只把队列项收掉, 状态**留在「未传」** ⇒ 工人看到
        #   「这一轮还没传」⇒ 重新点一次上传(排的是合并后的新版本)。
        stale = _has_tombstone(run_id)
        # ⚠️ **代次对不上 ⇒ 传上去的是「上一代」**(2026-11-20 复查)——
        #   工人点了上传, 上一次还没传完他又点了一次 ⇒ 队列里换成了**新
        #   的一份** ⇒ 这一次的成功传的是**旧的那份**。
        #   ⇒ **不许删**队列里那一份新的(删了 ⇒ 工人点的第二次上传被
        #   **静默吃掉**, 界面回到「未传」)⇒ **不许写「已上传」**(服务器
        #   上留的是旧的 ⇒ 界面说「已上传」就是在骗人)⇒ 保持「待传」,
        #   让 worker 把**新的那一份**也传上去(服务器那边按 (sn, run_id)
        #   覆盖 ⇒ 最后收到的是新的那份)。
        current = read_item(run_id)
        up_gen = _last_uploaded_gen.get(run_id)
        cur_gen = (current or {}).get("gen")
        if current and up_gen and cur_gen and cur_gen != up_gen:
            _write_state(run_id, "queued", "已排队待传")
            return
        for p in (_state_path(run_id), _pdf_path(run_id)):
            try:
                p.unlink()
            except OSError:
                pass
        if not stale:
            _write_state(run_id, "uploaded", msg)
        return
    # ⚠️ **有墓碑 ⇒ 这一轮已经作废 ⇒ 不许再给它记次数**(2026-11-20)——
    #   记了次数就还在队列里 ⇒ 每 10 秒重试一次**永远传不上去的旧版本**
    #   ⇒ 白耗网络, 还把新版本的位置挤掉。
    if _has_tombstone(run_id):
        return
    # ⚠️ **坑 25**: 队列里那份 PDF 没了 ⇒ 这一项**自己好不了**(重试一万次
    #   也传不上去)⇒ **不许留在队列里空转**(既永远传不上去, 又永远占着
    #   一个位置)⇒ 摘出队列 ⇒ 这一轮回到「未传」, 工人再点一次会重新排队。
    #   ⚠️ 判据用**文件在不在**这个事实, 不去匹配消息字符串(消息一改就失效)。
    #   ⚠️ 这一支**不许再写 `_write_state(..., "queued", ...)`** —— 那一轮
    #   已经不在队列里了, 那条记录是假的。
    if _queue_pdf_missing(run_id):
        dropped = _drop_from_queue(run_id)
        if not dropped:
            # ⚠️ **摘不掉**(盘写不动 ⇒ 连删都失败)⇒ 这一项还在队列里 ⇒
            #   要是连「次数」都不记, 它就会**每 10 秒重试一次, 永远不停**
            #   (坑 32 的另一半)⇒ 照样记次数 + 定下次时间 ⇒ 退避照旧。
            state = read_item(run_id)
            if state:
                state["attempts"] = _as_int(state.get("attempts"), 0) + 1
                state["last_error"] = msg[:300]
                state["next_at"] = clock.now() + backoff_seconds(
                    state["attempts"])
                try:
                    write_item(state)
                except (OSError, UploadError):
                    pass
        return
    state = read_item(run_id)
    if not state:
        return
    # ⚠️ **不许抛**(2026-11-20 复查)—— `attempts` 不是数字 ⇒ 这里一抛
    #   ⇒ 逃出 `upload_now` ⇒ 接口回 **HTTP 500**(不是人话)。
    state["attempts"] = _as_int(state.get("attempts"), 0) + 1
    state["last_error"] = msg[:300]
    state["next_at"] = clock.now() + backoff_seconds(state["attempts"])
    try:
        write_item(state)
    except (OSError, UploadError):
        # ⚠️ **UploadError 也要接住**(2026-11-20 复查)—— 拔盘时
        #   `write_item` 抛的是 UploadError(「数据盘找不到了」)⇒ 不接住
        #   就会冒到 `upload_now` ⇒ 接口回一句**假的**「这一轮没排上队」
        #   (它其实排上了, 只是状态没写下去)。
        pass
    _write_state(run_id, "queued", msg)


async def retry_pending() -> int:
    """后台扫描一次队列 —— 到点的项各试一次。返回试了几次。"""
    if not configured():
        return 0
    if _storage_lost():
        # ⚠️ **盘跟丢了 ⇒ 这一轮扫描静默跳过**(坑 31)—— 不许往设备上写,
        #   也不许每 10 秒在日志里刷一次「盘找不到了」。
        return 0
    now = clock.now()
    tried = 0
    for item in pending_items():
        # ⚠️ **不许让一个坏项把整轮扫描带崩**(2026-11-20 复查)——
        #   `next_at` 不是数字 ⇒ 以前这里一抛 ⇒ 后面**所有**待传项
        #   这一轮都不重试 ⇒ 下一个周期又撞上同一个坏项 ⇒ **队列卡死**。
        if _as_float(item.get("next_at"), 0.0) > now:
            continue
        run_id = item.get("run_id")
        if run_id is None:
            continue
        try:
            rid = int(run_id)
        except (TypeError, ValueError):
            # ⚠️ **一个坏项不许把这一轮扫描整轮带崩**(2026-11-20 复查)——
            #   以前这里一抛 ⇒ 后面**所有**项这一轮都不重试了。
            continue
        if _has_tombstone(rid):
            # ⚠️ **作废了的 ⇒ 不许再传**(2026-11-20)—— 队列里压着的是
            #   **合并前**那份 ⇒ 传上去就是「好板子被当坏板」。
            continue
        tried += 1
        ok, msg = await _try_upload(rid)
        await _after_attempt(rid, ok, msg)
    return tried


async def status() -> dict:
    """给界面看的一眼状态。"""
    if not configured():
        return {"configured": False, "pending": [], "uploaded": 0}
    items = pending_items()
    uploaded = sum(1 for v in read_states().values()
                   if v.get("status") == "uploaded")
    return {
        "configured": True,
        "pending": [
            {"run_id": it.get("run_id"),
             "attempts": it.get("attempts", 0),
             "last_error": it.get("last_error", "")}
            for it in items
        ],
        "uploaded": uploaded,
    }


class Worker:
    """后台重试线程 —— **只在有人手动触发过之后**才有活干。

    ⚠️ **不挡界面、不挡下一轮开跑** —— 每轮扫描之间 sleep, 一轮扫描最多
    传 max_queue 份, 每份都带超时(默认 15s) ⇒ 最坏情况也就占着一个执行器
    线程, 不会把服务卡住。
    """

    def __init__(self):
        self._task = None
        self._stop = False

    async def start(self):
        if self._task is not None:
            return
        self._stop = False
        self._task = asyncio.ensure_future(self._loop())

    async def stop(self):
        self._stop = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):   # noqa: BLE001
                pass
            self._task = None

    async def _loop(self):
        while not self._stop:
            try:
                await asyncio.sleep(SCAN_INTERVAL)
                await retry_pending()
            except asyncio.CancelledError:
                raise
            except Exception as e:                       # noqa: BLE001
                # ⚠️ **后台循环绝不许把服务带崩** —— 出错就记一笔, 下一轮再来
                print("[upload] 后台重试出错: %r" % (e,))


#: 全局那一个后台 worker
worker = Worker()

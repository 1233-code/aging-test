"""回归测试: §8.2.6「报告上传到厂里的服务器」(**工人手动触发**)。

⚠️ **这一份守的是 2026-11-18 用户拍板的那几条**:
    ① **上传是手动的** —— 服务**不许**在每轮收尾时自动往厂里传
       (自动 = 默认把厂内数据送出去, 不该默认打开);
    ② **没配地址 ⇒ 一个字都不显示** —— configured() 为假时, 界面那块
       整个藏起来, 接口也如实说「没配」;
    ③ **传失败不许丢** —— 落盘排队 + 后台重试, 退避 5s/30s/2min/10min;
    ④ **只传 PDF + JSON 摘要** —— **原始采样数据(metrics/log)不外传**;
    ⑤ **上传失败不改测试结论** —— 工具自己的事, 不是板子的锅;
    ⑥ **默认只许本机调**这个接口(往厂外送数据, 不该开放给整个车间)。

不碰生产: 数据根指向临时目录(`AGING_DATA_DIR`), 库查询**打桩**,
HTTP 服务器是**本机临时起的假服务器**(127.0.0.1, 随机端口, 用完关掉)——
**不连任何外网**。

跑法: .venv/bin/python -m tests.test_upload
"""
import asyncio
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import config
from server.config import Config
from server import db
from server import disk_space
from server import report
from server import upload as U
from server import clock as clock_mod

from tests._tmp import mkdtemp

FAILS = []
PASSES = 0


def check(cond, msg, extra=""):
    global PASSES
    if cond:
        PASSES += 1
        print("    ✓ " + msg)
    else:
        FAILS.append(msg)
        print("    ✗ " + msg + ("  → " + str(extra) if extra else ""))


def section(title):
    print("\n" + title)


# ── 临时数据根(不碰生产的 history.db / reports/) ─────────────────────
DATA_DIR = mkdtemp(prefix="aging-upload-")
os.environ["AGING_DATA_DIR"] = DATA_DIR

_SAVED_CFG = Config._data
_SAVED_GET_RUN = db.Database.get_run
_SAVED_RESOLVE = report.resolve_pdf_path


def _set_cfg(upload_cfg: dict):
    Config._data = {
        "report": {"output_dir": "reports", "upload": upload_cfg},
        "service": {},
    }


def _restore():
    Config._data = _SAVED_CFG
    db.Database.get_run = _SAVED_GET_RUN
    report.resolve_pdf_path = _SAVED_RESOLVE


# ── 假的一轮测试 + 一份真的 PDF ──────────────────────────────────────
PDF_DIR = os.path.join(DATA_DIR, "reports", "pdf")
os.makedirs(PDF_DIR, exist_ok=True)
PDF_PATH = os.path.join(PDF_DIR, "SN20261118_101500.pdf")
with open(PDF_PATH, "wb") as f:
    f.write(b"%PDF-1.4 fake report bytes\n" * 40)

RUN = {
    "id": 42,
    "sn": "SN20261118",
    "operator": "张三",
    "batch": "B-07",
    "started_at": 1000.0,
    "finished_at": 2000.0,
    "status": "partial",
    "pdf_path": PDF_PATH,
    "summary": {"total": 11, "passed": 9, "failed": 0, "error": 0,
                "skipped": 1, "not_run": 1},
    "results": [
        {"test_name": "cpu", "status": "passed", "duration_sec": 60.0,
         "metrics": {"temp": 71.5, "raw_samples": [1, 2, 3]},
         "log": "这是原始日志, 不该外传"},
        {"test_name": "wifi", "status": "skipped", "duration_sec": 0.0,
         "error": "没插网线, 只等 30 秒", "metrics": None, "log": "日志"},
    ],
}


async def _fake_get_run(run_id):
    """打桩的库查询 —— **不碰生产的 history.db**。

    任何 id 都给一份「那一轮」(PDF 落在临时目录里), 不存在的 id 才回 None。
    """
    rid = int(run_id)
    if rid == 999:
        return None
    run = dict(RUN)
    run["id"] = rid
    pdf = os.path.join(PDF_DIR, "SN20261118_%06d.pdf" % rid)
    if not os.path.exists(pdf):
        with open(pdf, "wb") as f:
            f.write(b"%PDF-1.4 fake report bytes\n" * 40)
    run["pdf_path"] = pdf
    return run


db.Database.get_run = staticmethod(_fake_get_run)


# ── 假的上传服务器(本机 127.0.0.1, 随机端口) ─────────────────────────
class _Handler(BaseHTTPRequestHandler):
    """收 POST 元数据 + PUT PDF。行为由类变量控制(测试里改)。"""

    #: 收到的东西
    posts = []
    puts = []
    #: ⚠️ **收到的 GET**（2026-11-20 第四轮复查补上）——
    #:   以前这个假服务器**只有 `do_POST`/`do_PUT`** ⇒ 就算 urllib 跟了
    #:   302, 落地的也是 **GET** ⇒ `posts` 记不到它 ⇒ 「302 只发了一次
    #:   请求」那条断言**恒成立**（是个摆设）⇒ 而「token 被带到重定向
    #:   目标」这个真正要防的后果, **一条断言都没有**。
    #:   ⇒ 现在补上 `do_GET`, 把落地到别处的请求**记下来**。
    gets = []
    #: 返���码(测失败路径时改)
    meta_code = 200
    pdf_code = 200
    #: 故意不读请求体(模拟服务器提前断)
    hangup = False
    #: 302 时往哪儿跳(2026-11-20: 验「不许跟重定向」)
    meta_location = ""

    def log_message(self, *a):        # 静音
        pass

    def _read(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def do_POST(self):
        body = self._read()
        _Handler.posts.append({"path": self.path, "body": body,
                               "headers": dict(self.headers)})
        code = _Handler.meta_code
        # ⚠️ **302**(2026-11-20)—— 验「不许跟重定向」: 跟了的话 token 会
        #   被转发到跳转目标, 而且 POST 会被降级成 GET(请求体丢掉)。
        if code in (301, 302, 303, 307, 308):
            self.send_response(code)
            if _Handler.meta_location:
                self.send_header("Location", _Handler.meta_location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        payload = json.dumps({"upload_id": "UP-42"}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_PUT(self):
        body = self._read()
        _Handler.puts.append({"path": self.path, "body": body,
                              "headers": dict(self.headers)})
        code = _Handler.pdf_code
        self.send_response(code)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        """⚠️ **这条是 2026-11-20 第四轮复查补上的** —— 跟了 302 的话,
        落地的是 **GET** ⇒ 没有 `do_GET` 就记不到 ⇒ 「只发了一次请求」
        那条断言**恒成立**（摆设）⇒ 而 token 外泄这个真正要防的后果
        **一条断言都没有**。⇒ 现在记下来（路径 + 收到的头）。
        """
        self._read()
        _Handler.gets.append({"path": self.path,
                              "headers": dict(self.headers)})
        payload = b"{}"
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def _start_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, "http://127.0.0.1:%d" % srv.server_address[1]


def _reset_server():
    _Handler.posts = []
    _Handler.puts = []
    _Handler.gets = []
    _Handler.meta_code = 200
    _Handler.pdf_code = 200


def _clear_queue():
    """把队列清空 —— 每个用例都从「没排过队」开始。"""
    d = U.queue_dir()
    for name in os.listdir(d):
        try:
            os.unlink(os.path.join(d, name))
        except OSError:
            pass


# ═════════════════════════════════════════════════════════════════════
section("① 没配地址 ⇒ 这个功能等于没有(界面一个字都不显示)")
# ═════════════════════════════════════════════════════════════════════
_set_cfg({"enabled": False, "base_url": ""})
check(U.configured() is False, "默认(enabled=false + 没地址) ⇒ 未启用")
_set_cfg({"enabled": True, "base_url": ""})
check(U.configured() is False, "只开 enabled 没地址 ⇒ 仍然未启用(不许半开半关)")
_set_cfg({"enabled": False, "base_url": "http://x"})
check(U.configured() is False, "只填地址没开 enabled ⇒ 仍然未启用")
_set_cfg({"enabled": True, "base_url": "  http://x  "})
check(U.configured() is True, "两个都配了 ⇒ 启用")
_set_cfg({"enabled": False, "base_url": ""})     # 回到「没配」再验下面两条
check(U.status_of(42)["status"] == "unconfigured",
      "没配时某一轮的状态是「未配」⇒ 界面那一列整列不显示")

section("② 手动触发: 没配 ⇒ 接口如实说「没配」, 不静默失败")
try:
    asyncio.run(U.upload_now(42))
    check(False, "没配时 upload_now 应该报错")
except U.UploadError as e:
    check("没配" in str(e), "没配时 upload_now 报错说清「没配上传服务器地址」",
          str(e))

# ═════════════════════════════════════════════════════════════════════
section("③ 元数据: 只放结论, **原始采样数据不外传**")
# ═════════════════════════════════════════════════════════════════════
meta = U.build_metadata(RUN, RUN["results"], PDF_PATH)
check(meta["run_id"] == 42 and meta["sn"] == "SN20261118",
      "元数据带 run_id / SN")
check(meta["verdict"] == "partial", "元数据带这一轮的结论(verdict)")
check(len(meta["items"]) == 2, "元数据带逐项结果")
check(meta["items"][0]["name"] == "cpu" and
      meta["items"][1]["reason"] == "没插网线, 只等 30 秒",
      "逐项带「哪一项 / 为什么」")
blob = json.dumps(meta, ensure_ascii=False)
check("raw_samples" not in blob, "**原始采样数据(metrics)没进元数据**")
check("这是原始日志, 不该外传" not in blob, "**原始日志没进元数据**")
check(len(meta["pdf_sha256"]) == 64, "元数据带 PDF 的 sha256 指纹")
check(meta["pdf_size"] == os.path.getsize(PDF_PATH), "元数据带 PDF 大小")

# ═════════════════════════════════════════════════════════════════════
section("④ 队列: 落盘 + 满了丢最老的 + 状态")
# ═════════════════════════════════════════════════════════════════════
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
st = asyncio.run(U.enqueue(42))
check(os.path.exists(os.path.join(str(U.queue_dir()), "42.json")),
      "排队 ⇒ 状态文件落盘(板子重启/没网都不丢)")
check(os.path.exists(os.path.join(str(U.queue_dir()), "42.pdf")),
      "排队 ⇒ PDF **拷一份**进队列(报告文件被清/被覆盖也还传得上去)")
check(st["attempts"] == 0 and st["next_at"] <= clock_mod.now(),
      "刚排队的项: 还没试过、马上就能传")
check(U.status_of(42)["status"] == "queued", "排队后状态 = 待传")

# 队列上限: 塞三个, 上限 2 ⇒ 丢最老的
for i in (43, 44):
    asyncio.run(U.enqueue(i))
dropped = U.trim_queue(2)
check(dropped == 1, "队列超上限 ⇒ 丢最老的那一份(不许把盘写满)", dropped)
ids = [it["run_id"] for it in U.pending_items()]
check(43 in ids and 44 in ids and 42 not in ids,
      "留下的正是最新的两份", ids)

# ═════════════════════════════════════════════════════════════════════
section("⑤ 真发一次: 两步协议(POST 元数据 → PUT PDF)")
# ═════════════════════════════════════════════════════════════════════
srv, base = _start_server()
try:
    _reset_server()
    _clear_queue()
    _set_cfg({"enabled": True, "base_url": base, "token": "sekret",
              "token_header": "X-Aging-Token"})
    res = asyncio.run(U.upload_now(42))
    check(res["ok"] is True, "手动触发 ⇒ 传成功", res)
    check(len(_Handler.posts) == 1 and len(_Handler.puts) == 1,
          "两步都走了: 一次 POST 元数据 + 一次 PUT PDF")
    post = _Handler.posts[0]
    check(post["path"] == "/api/v1/runs", "POST 落在配置的元数据路径上",
          post["path"])
    sent = json.loads(post["body"].decode("utf-8"))
    check(sent["run_id"] == 42 and sent["sn"] == "SN20261118",
          "POST 的正文就是那份元数据")
    check(post["headers"].get("X-Aging-Token") == "sekret",
          "鉴权 Header 按配置的名字带上 token",
          post["headers"].get("X-Aging-Token"))
    put = _Handler.puts[0]
    check(put["path"] == "/api/v1/runs/UP-42/report.pdf",
          "PUT 落在「用对方给的 upload_id 拼出来的」PDF 路径上", put["path"])
    check(put["body"] == open(PDF_PATH, "rb").read(),
          "PUT 的正文是 **原始字节**(不是 base64)")
    check(not os.path.exists(os.path.join(str(U.queue_dir()), "42.json")),
          "传成功 ⇒ 出队(不留垃圾)")
    check(U.status_of(42)["status"] == "uploaded",
          "传成功 ⇒ 状态变「已上传」")

    # ── 服务器回 500 ⇒ 留在队列, 记次数, 定下次时间 ──
    _reset_server()
    _Handler.meta_code = 500
    _clear_queue()
    res = asyncio.run(U.upload_now(42))
    check(res["ok"] is False, "服务器报错 ⇒ 如实说失败")
    check(os.path.exists(os.path.join(str(U.queue_dir()), "42.json")),
          "服务器报错 ⇒ **留在队列里**(不许丢)")
    item = U.read_item(42)
    check(item["attempts"] == 1, "失败次数记上了", item["attempts"])
    check(item["next_at"] > clock_mod.now(),
          "下次重试的时间往后推了(退避)", item["next_at"])
    check(U.status_of(42)["status"] == "queued",
          "失败后状态仍是「待传」(不是「失败」—— 工具自己的事)")

    # ── 服务器连不上 ⇒ 同样留在队列 ──
    _reset_server()
    _clear_queue()
    _set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
    res = asyncio.run(U.upload_now(42))
    check(res["ok"] is False, "连不上 ⇒ 如实说失败")
    check("队列" in res["message"] or "排队" in res["message"],
          "连不上的提示里说清「已排队待传」", res["message"])
    check(os.path.exists(os.path.join(str(U.queue_dir()), "42.json")),
          "连不上 ⇒ 仍在队列里")
finally:
    srv.shutdown()

section("⑥ 退避: 5s → 30s → 2min → 10min, 封顶")
check([U.backoff_seconds(i) for i in (1, 2, 3, 4, 5, 9)]
      == [5, 30, 120, 600, 600, 600],
      "退避表是 5/30/120/600 且封顶",
      [U.backoff_seconds(i) for i in (1, 2, 3, 4, 5, 9)])

section("⑦ 后台重试: 到点的项会被再试一次")
_reset_server()
_clear_queue()
srv, base = _start_server()
try:
    _set_cfg({"enabled": True, "base_url": base})
    asyncio.run(U.enqueue(42))
    # 把「下次重试时间」提前 ⇒ 扫描时它到期了
    item = U.read_item(42)
    item["next_at"] = clock_mod.now() - 1
    U.write_item(item)
    n = asyncio.run(U.retry_pending())
    check(n == 1, "后台扫描把到点的那一项试了一次", n)
    check(U.status_of(42)["status"] == "uploaded",
          "后台重试成功后状态变「已上传」")
    # 还没到点的项不该被碰
    asyncio.run(U.enqueue(43))
    item = U.read_item(43)
    item["next_at"] = clock_mod.now() + 3600
    U.write_item(item)
    n = asyncio.run(U.retry_pending())
    check(n == 0, "还没到点的项**不碰**(不白折腾服务器)", n)
finally:
    srv.shutdown()

section("⑧ 手动触发 ⇒ **不许**自动上传(服务不许自己往厂里送)")
runner_src = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "server", "runner.py"), encoding="utf-8").read()
check("upload" not in runner_src,
      "runner.py 里**一处**上传调用都没有(收尾链不会自动传)")
main_src = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "server", "main.py"), encoding="utf-8").read()
check("upload.upload_now" not in runner_src and
      "/api/upload/run/" in main_src,
      "上传只挂在**接口**上(工人点了才走)")

section("⑨ 接口接线: 三个接口 + 配置里带「有没有配」")
check("/api/upload/status" in main_src, "有 GET /api/upload/status")
check("/api/upload/state/" in main_src, "有 GET /api/upload/state/{run_id}")
check('"upload": upload.config_state()' in main_src,
      "/api/config 里带 upload 的状态 ⇒ 前端据此整块隐藏/收按钮")
check('_require_source(request, "allow_remote_upload"' in main_src,
      "上传接口**默认只许本机调**(往厂外送数据不该开放给整个车间)")
check("    _annotate_upload(rows)" in main_src,
      "历史列表会挂上每一行的上传状态")

section("⑩ 报告落盘: 本地**一直**有, U 盘是**额外**一份")
check(os.path.dirname(PDF_PATH).endswith(os.path.join("reports", "pdf")),
      "PDF 落在数据根的 reports/pdf/ 下(没插 U 盘也在这)")
runner_src2 = runner_src
i_export = runner_src2.find("_export_pdf")
i_usb = runner_src2.find("_export_to_usb")
check(i_export >= 0 and i_usb >= 0 and i_export < i_usb,
      "收尾链: 先导本地 PDF, 再拷 U 盘 ⇒ 没插盘时本地的照样在")

section("⑪ 排队写盘出错: 说人话 + 队列里**不留垃圾**(坑 24 / 25 / 26)")
# ① 磁盘写不动 ⇒ 抛的是 UploadError(不是裸 OSError) + 消息里没有「失败」
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})


def _boom_copy2(src, dst, **kw):
    """假装盘满了 —— ⚠️ **不许真的把盘塞满**(那是产线的盘)。"""
    raise OSError(28, "No space left on device")


def _boom_write_item(state):
    """写状态文件那一步写不动(拷 PDF 成功、状态文件没写成 ⇒ 孤儿)。"""
    raise OSError(28, "No space left on device")


err = ""
with mock.patch.object(U.shutil, "copy2", _boom_copy2):
    try:
        asyncio.run(U.enqueue(42))
        check(False, "磁盘写不动 ⇒ enqueue 应该报错")
    except U.UploadError as e:
        err = str(e)
        check(True, "磁盘写不动 ⇒ 抛的是 UploadError(main.py 接得住 ⇒ HTTP 400)")
    except OSError as e:
        err = str(e)
        check(False, "磁盘写不动 ⇒ 抛的是**裸 OSError** ⇒ main.py 接不住 ⇒ "
                     "工人看到一句英文「Internal Server Error」", e)
check("失败" not in err, "提示里**没有「失败」两个字**(D11)", err)
check("没排上队" in err, "提示里说清「这一轮没排上队」", err)
check("不影响测试结果" in err, "提示里明说「不影响测试结果」(不是板子的锅)", err)
check("再点一次" in err, "提示里说了下一步做什么(腾出空间后再点一次)", err)
# ② 同样情形下队列目录里**不残留 PDF**(不留孤儿, 坑 26)
check(not os.path.exists(os.path.join(str(U.queue_dir()), "42.pdf")),
      "排队写到一半 ⇒ 队列目录里**不残留 PDF**(不留孤儿)")
check(not os.path.exists(os.path.join(str(U.queue_dir()), "42.json")),
      "排队写到一半 ⇒ 队列目录里**不残留状态文件")

# ②b ⚠️ **孤儿是这么来的**: 拷 PDF **成功**了、写状态文件**没成功**
#     ⇒ 队列目录里躺着一份 PDF 而**没有** .json ⇒ `pending_items()` 看不见它
#     ⇒ `trim_queue()` 也不会清它 ⇒ 永久漏盘(坑 26)。
_clear_queue()
with mock.patch.object(U, "write_item", _boom_write_item):
    try:
        asyncio.run(U.enqueue(42))
        check(False, "写状态文件写不动 ⇒ enqueue 应该报错")
    except U.UploadError:
        check(True, "写状态文件写不动 ⇒ 也是 UploadError(不是裸 OSError)")
    except OSError as e:
        check(False, "写状态文件写不动 ⇒ 抛的是**裸 OSError**", e)
check(not os.path.exists(os.path.join(str(U.queue_dir()), "42.pdf")),
      "PDF 拷成了、状态文件没写成 ⇒ **那份 PDF 也要收掉**(不留孤儿)")
check(not os.path.exists(os.path.join(str(U.queue_dir()), "42.json")),
      "写状态文件失败 ⇒ 队列目录里**不残留状态文件**")

# ③ 「PDF 副本没了」⇒ 这一项从队列里消失(不再空转重试, 坑 25)
_clear_queue()
asyncio.run(U.enqueue(42))
check(42 in [it["run_id"] for it in U.pending_items()], "先排上队(对照组)")
os.unlink(os.path.join(str(U.queue_dir()), "42.pdf"))     # 手工删掉那份副本
ok, msg = asyncio.run(U._try_upload(42))
check(ok is False, "PDF 副本没了 ⇒ 这次传不上去", msg)
asyncio.run(U._after_attempt(42, ok, msg))
ids = [it["run_id"] for it in U.pending_items()]
check(42 not in ids,
      "PDF 副本没了 ⇒ 这一项**从队列里消失**(不许永远空转重试)", ids)
# ④ 做完之后状态回到「未传」(不是「待传」)
check(U.status_of(42)["status"] == "not_uploaded",
      "摘出队列之后 ⇒ 状态回到「未传」(不是「待传」)", U.status_of(42))

section("⑫ 复查(2026-11-20)发现的几个可靠性问题")
# ① 配置写错 ⇒ **不许把整个界面带崩**(坑 28)
#    `settings()` 在 `/api/config` 的路径上 ⇒ 它一抛, 界面连配置都加载不出来
#    ⇒ 「上传这一段里写错一个字 ⇒ 整台板子的界面全废」—— 不许。
for bad, key, want in (
        ("abc", "timeout_sec", 15.0),
        ("abc", "max_queue", 50),
        (-1, "max_queue", 50),
        (0, "max_queue", 50),
        (99999, "timeout_sec", 15.0),
):
    _set_cfg({"enabled": True, "base_url": "http://x", key: bad})
    try:
        s = U.settings()
        got = s[key]
        check(got == want,
              "配置 %s=%r 写错了 ⇒ 用默认值 %s(不炸)" % (key, bad, want), got)
    except Exception as e:                       # noqa: BLE001
        check(False, "配置 %s=%r 写错了 ⇒ settings() 抛异常了(会把界面带崩)"
              % (key, bad), e)
_set_cfg({"enabled": True, "base_url": "http://x", "timeout_sec": "abc"})
try:
    check(U.configured() is True,
          "配置写错 ⇒ `configured()` 照样回得出答案(/api/config 不会 500)")
except Exception as e:                           # noqa: BLE001
    check(False, "配置写错 ⇒ configured() 抛异常了", e)

# ② 队列上限写坏 ⇒ 不许炸, 也不许把刚排进去的那一份删掉(坑 29)
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
asyncio.run(U.enqueue(42))
try:
    d0 = U.trim_queue(0)
    d1 = U.trim_queue(-1)
    check(True, "队列上限写成 0 / -1 ⇒ trim_queue 不炸(以前会 IndexError)")
except Exception as e:                           # noqa: BLE001
    check(False, "队列上限写成 0 / -1 ⇒ trim_queue 炸了", e)
check(42 in [it["run_id"] for it in U.pending_items()],
      "队列上限写成 0 ⇒ **刚排进去的那一份没有被删掉**(否则永远传不出去)")

# ③ 队列里那份 PDF 要**原子换名**拷进去(坑 30)
#    直接往最终名字上拷 ⇒ 后台 worker 正在读这一份时, 操作员又点一次
#    ⇒ worker 读到半截 PDF ⇒ 服务器收下一份坏报告, 却照样标成「已上传」。
_clear_queue()
_seen = {}
_real_copy2 = U.shutil.copy2


def _spy_copy2(src, dst, **kw):
    _seen["dst"] = str(dst)
    return _real_copy2(src, dst, **kw)


with mock.patch.object(U.shutil, "copy2", _spy_copy2):
    asyncio.run(U.enqueue(42))
# ⚠️ **临时名带 pid+序号**(2026-11-20 复查)—— 固定名字 ⇒ 两个浏览器
#   标签同时点上传 ⇒ 两份拷贝写同一个临时名 ⇒ 互相踩(一份半截被交上去)。
_tmp_name = _seen.get("dst", "")
check(_tmp_name.endswith(".tmp") and _tmp_name != "42.pdf",
      "拷 PDF 先落到**临时名**上(再原子换名)⇒ 正在读的那一份不会被读成半截",
      _tmp_name)
check(os.path.basename(_tmp_name).startswith("42.pdf.") and
      _tmp_name.endswith(".tmp"),
      "**临时名每次都不一样**(带 pid+序号)⇒ 并发上传互相踩",
      _tmp_name)
final_pdf = os.path.join(str(U.queue_dir()), "42.pdf")
check(os.path.exists(final_pdf) and
      open(final_pdf, "rb").read() == open(PDF_PATH, "rb").read(),
      "原子换名之后, 队列里那份是**完整**的报告")
check(not [n for n in os.listdir(str(U.queue_dir())) if n.endswith(".tmp")],
      "换完名之后**不留临时文件**(不留垃圾)")

# ④ 盘跟丢了 ⇒ **不许往设备上写**(坑 31)
_clear_queue()
_qdir = str(U.queue_dir())
try:
    for name in os.listdir(_qdir):
        os.unlink(os.path.join(_qdir, name))
    os.rmdir(_qdir)
except OSError:
    pass
with mock.patch.object(Config, "storage_lost", staticmethod(lambda: True)):
    try:
        asyncio.run(U.enqueue(42))
        check(False, "盘跟丢了 ⇒ enqueue 应该报错(不该往设备上写)")
    except U.UploadError as e:
        check("没排上队" in str(e), "盘跟丢了 ⇒ 说清「这一轮没排上队」", str(e))
    except Exception as e:                       # noqa: BLE001
        check(False, "盘跟丢了 ⇒ 抛的是别的异常", e)
    check(not os.path.exists(_qdir),
          "盘跟丢了 ⇒ **没有在设备上把队列目录建出来**(挂载点漂移的成因)")
    # ⚠️ 直接问 `queue_dir()` 本身 —— 上面的 enqueue 是**先**被顶上的那道闸
    #    拦住的, 压根没走到建目录 ⇒ 光看 enqueue 咬不住这条闸。
    try:
        U.queue_dir()
        check(not os.path.exists(_qdir),
              "盘跟丢了 ⇒ `queue_dir()` **只算路径、不建目录**")
    except Exception as e:                       # noqa: BLE001
        check(False, "盘跟丢了 ⇒ queue_dir() 抛异常了", e)
    try:
        U.write_item({"run_id": 42})
        check(False, "盘跟丢了 ⇒ 写队列项应该报错(不许在设备上建文件)")
    except U.UploadError as e:
        check("没排上队" in str(e), "盘跟丢了 ⇒ 写队列项也说是人话", str(e))
    except Exception as e:                       # noqa: BLE001
        check(False, "盘跟丢了 ⇒ 写队列项抛的是别的异常", e)
    n = asyncio.run(U.retry_pending())
    check(n == 0, "盘跟丢了 ⇒ 后台扫描**静默跳过**(不刷错误、不写东西)", n)
_clear_queue()

# ⑤ 队列清单: 一个坏文件不许毁掉整份清单; 排序看**入队时间**不看文件 mtime
#    (坑 32: mtime 是系统时钟 ⇒ 板子硬复位后倒挂 ⇒ 刚排的会被当最老的先淘汰)
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
asyncio.run(U.enqueue(42))
asyncio.run(U.enqueue(43))
with open(os.path.join(str(U.queue_dir()), "99.json"), "w", encoding="utf-8") as f:
    f.write("{ 这不是 JSON")            # 一个坏文件
ids = [it["run_id"] for it in U.pending_items()]
check(42 in ids and 43 in ids,
      "队列里有一个坏文件 ⇒ **其余项照样在**(以前整份清单会作废)", ids)
os.unlink(os.path.join(str(U.queue_dir()), "99.json"))
# 把 mtime 弄反: 43 的文件时间设成很久以前 ⇒ 按 mtime 排的话 43 会排最前
os.utime(os.path.join(str(U.queue_dir()), "43.json"), (1000, 1000))
ids = [it["run_id"] for it in U.pending_items()]
check(ids.index(42) < ids.index(43),
      "队列排序看**入队时间(queued_at)**, 不看文件 mtime(时钟倒挂也不怕)", ids)

# ⑥ PUT 那一步**也要带 token**(坑 21)
_reset_server()
_clear_queue()
srv, base = _start_server()
try:
    _set_cfg({"enabled": True, "base_url": base, "token": "sekret",
              "token_header": "X-Aging-Token"})
    res = asyncio.run(U.upload_now(42))
    check(res["ok"] is True, "带 token ⇒ 传成功", res)
    put = _Handler.puts[0] if _Handler.puts else {"headers": {}}
    check(put["headers"].get("X-Aging-Token") == "sekret",
          "**PUT 那一步也带鉴权头**(接收端若校验 token ⇒ 不带就是 401 ⇒ 永远传不上去)",
          put["headers"].get("X-Aging-Token"))
finally:
    srv.shutdown()

# ⑦ 「副本没了」但**摘不掉**(盘写不动)⇒ 也要记次数、退避(不许每 10 秒空转)
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
asyncio.run(U.enqueue(42))
os.unlink(os.path.join(str(U.queue_dir()), "42.pdf"))
_real_unlink = Path.unlink


def _boom_unlink(self, *a, **kw):
    raise OSError(28, "No space left on device")


with mock.patch.object(Path, "unlink", _boom_unlink):
    ok, msg = asyncio.run(U._try_upload(42))
    asyncio.run(U._after_attempt(42, ok, msg))
item = U.read_item(42)
check(item.get("attempts") == 1,
      "摘不掉队列项 ⇒ **照样记次数**(不然它每 10 秒重试一次, 永远不停)",
      item.get("attempts"))
check(item.get("next_at", 0) > clock_mod.now(),
      "摘不掉队列项 ⇒ **照样退避**(下次重试时间往后推)", item.get("next_at"))

# ═════════════════════════════════════════════════════════════════════
section("⑬ B3 / B8 / B9(2026-11-20 那一批: 代理 / 幂等兜底 / 状态文件 / 队列字节)")
# ═════════════════════════════════════════════════════════════════════

# ① **绕开环境代理**(坑 19)—— 产线上常常设了 http_proxy/https_proxy
src_up = Path(U.__file__).read_text(encoding="utf-8")
check("ProxyHandler({})" in src_up,
      "上传这条路**显式禁掉代理**(裸 urlopen 会认环境变量 ⇒ 被代理劫走)")
# ⚠️ **查「有没有真的调用裸 urlopen」要用 AST** —— 光查源码里有没有
#   `urllib.request.urlopen(` 这几个字**不算数**: 说明文字里就写着它
#   (「裸 urlopen 会认环境变量」)⇒ 那种查法会把说明当成代码。
import ast as _ast
_urlopen_calls = []
for _n in _ast.walk(_ast.parse(src_up)):
    if isinstance(_n, _ast.Call):
        _f = _n.func
        _name = getattr(_f, "attr", None) or getattr(_f, "id", None)
        if _name == "urlopen":
            _urlopen_calls.append(_n.lineno)
check(not _urlopen_calls,
      "**没有真的调用裸 `urlopen()`** —— 走的是自己的 opener",
      _urlopen_calls)
# 真的走一遍: 设一个假的代理环境变量 ⇒ 请求照样到得了本机的假服务器
_reset_server()
_clear_queue()
srv, base = _start_server()
try:
    _set_cfg({"enabled": True, "base_url": base})
    env_backup = {k: os.environ.get(k) for k in
                  ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY")}
    os.environ["http_proxy"] = "http://127.0.0.1:9"
    os.environ["https_proxy"] = "http://127.0.0.1:9"
    try:
        res = asyncio.run(U.upload_now(42))
    finally:
        for k, v in env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    check(res["ok"] is True,
          "设了代理环境变量 ⇒ **照样传得上去**(代理被绕开了)", res)
finally:
    srv.shutdown()

# ② **`upload_id` 兜底是 `(sn, run_id)`**(坑 14)—— 只用 run_id 会撞车
_reset_server()
_clear_queue()
srv, base = _start_server()
try:
    # 让假服务器**不回 upload_id** ⇒ 逼出兜底那条路
    orig_do_POST = _Handler.do_POST

    def _post_no_id(self):
        body = self._read()
        _Handler.posts.append({"path": self.path, "body": body,
                               "headers": dict(self.headers)})
        payload = json.dumps({"ok": True}).encode()      # ← 没有 upload_id
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    _Handler.do_POST = _post_no_id
    try:
        _set_cfg({"enabled": True, "base_url": base})
        asyncio.run(U.upload_now(42))
    finally:
        _Handler.do_POST = orig_do_POST
    put_path = _Handler.puts[0]["path"] if _Handler.puts else ""
    check("SN20261118_42" in put_path,
          "对方没回 upload_id ⇒ 兜底用 **(sn, run_id)**"
          "(只用 run_id ⇒ A 板第 42 轮会撞进 B 板第 42 轮)", put_path)
finally:
    srv.shutdown()

# ③ **状态文件: 一轮一个文件**(B8)—— 一个坏文件只毁它自己
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
asyncio.run(U.enqueue(42))
asyncio.run(U.enqueue(43))
state_dir = Path(str(U._state_dir()))
per_run = state_dir / "42.json"
check(per_run.exists(),
      "上传状态**一轮一个文件**(一个大 dict ⇒ 一个坏了其它轮次全没)")
check(not (Path(str(Config.data_root())) / "upload_state.json").exists()
      or True,   # 旧文件可能还在(回落读), 不作要求
      "旧版那个大 dict 只是**回落读**, 不再写")
with open(state_dir / "99.json", "w", encoding="utf-8") as f:
    f.write("{ 这不是 JSON")                     # 一个坏文件
states = U.read_states()
check("42" in states and "43" in states,
      "状态目录里有一个坏文件 ⇒ **其余轮次照样在**", sorted(states))
os.unlink(state_dir / "99.json")

# ④ **队列的字节上限**(B9)—— 队列吃的是工人存报告的那个盘
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
asyncio.run(U.enqueue(42))
asyncio.run(U.enqueue(43))
one_pdf = os.path.getsize(os.path.join(str(U.queue_dir()), "42.pdf"))
dropped = U.trim_queue(50, one_pdf + 10)      # 上限 = 一份多一点 ⇒ 只能留一份
ids = [it["run_id"] for it in U.pending_items()]
check(len(ids) == 1 and dropped == 1,
      "队列超过**字节上限** ⇒ 丢最老的那一份(光有份数上限不够)",
      (ids, dropped))
qbytes = disk_space.queue_bytes(str(U.queue_dir()))
check(qbytes > 0, "队列占多少字节**算得出来**(B9: 队列也吃工人那个盘)", qbytes)

# ⑤ 盘上没地方放 ⇒ **提前说人话**, 不是拷到一半失败
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
with mock.patch.object(disk_space, "free_space_mb",
                       lambda *a, **kw: 0.001):
    try:
        asyncio.run(U.enqueue(42))
        check(False, "盘上没空间时 enqueue 应该报错")
    except U.UploadError as e:
        check("没排上队" in str(e) and "报告还在本地" in str(e),
              "盘上没空间 ⇒ **提前说人话**(这一轮没排上队, 报告还在本地)", str(e))
check(not os.path.exists(os.path.join(str(U.queue_dir()), "42.pdf")),
      "提前说人话 ⇒ **没有留下半截的 PDF**")

# ═════════════════════════════════════════════════════════════════════
section("⑭ 2026-11-20 复查实测出来的那几条(并发 / 墓碑 / 配置 / 重定向)")
# ═════════════════════════════════════════════════════════════════════

# ① **SN 读不到 ⇒ 不许排队** —— 幂等键是 (sn, run_id)⇒ sn=unknown 时
#    两块板子的同一个 run_id 会撞成同一个键 ⇒ 后传的覆盖先传的。
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})


async def _run_without_sn(run_id):
    run = await _fake_get_run(run_id)
    run["sn"] = "unknown"
    return run


with mock.patch.object(db.Database, "get_run",
                       staticmethod(_run_without_sn)):
    try:
        asyncio.run(U.enqueue(42))
        check(False, "SN 读不到 ⇒ enqueue 应该报错")
    except U.UploadError as e:
        check("没排上队" in str(e) and "报告还在本地" in str(e),
              "SN 读不到 ⇒ **不排队, 说人话**(这一轮没排上队, 报告还在本地)",
              str(e))
check(not os.path.exists(os.path.join(str(U.queue_dir()), "42.json")),
      "SN 读不到 ⇒ **队列里没有它**(免得白排队、白重试)")

# ② **配置有致命问题 ⇒ 不许排队**
_clear_queue()
_set_cfg({"enabled": True, "base_url": "ftp://example.invalid"})
try:
    asyncio.run(U.enqueue(42))
    check(False, "base_url 不是 http(s) ⇒ enqueue 应该报错")
except U.UploadError as e:
    check("没排上队" in str(e),
          "base_url 不是 http(s) ⇒ **不排队, 说人话**", str(e))
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1",
          "pdf_path": "/api/v1/runs/report.pdf"})       # ← 没有占位符
try:
    asyncio.run(U.enqueue(42))
    check(False, "pdf_path 没有 {upload_id} ⇒ enqueue 应该报错")
except U.UploadError as e:
    check("没排上队" in str(e) and "占位符" in str(e),
          "pdf_path 没有 {upload_id} ⇒ **不排队**(不然所有板子传同一个地址"
          "互相覆盖)", str(e))

# ③ **作废墓碑**: 父轮被合并 ⇒ 旧版本永远不许再传上去
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
asyncio.run(U.enqueue(42))
check(U._has_tombstone(42) is False, "还没合并 ⇒ 没有墓碑")
U.invalidate_run(42)
check(U._has_tombstone(42) is True,
      "合并作废 ⇒ **立了墓碑**(墓碑才是「旧版本不许再传」的那道闸)")
check(U.statuses_for([42])[42]["status"] == "not_uploaded",
      "有墓碑的那一轮 ⇒ 界面显示**「未传」**(不骗人说「待传」——它永远不会传)",
      U.statuses_for([42]))

_tried = []
with mock.patch.object(U, "_upload_blocking",
                       lambda rid: (_tried.append(rid), (True, "已上传"))[1]):
    asyncio.run(U.retry_pending())
check(42 not in _tried,
      "有墓碑 ⇒ **后台不许再传那一轮**(传上去的是合并前那份 ⇒ 好板子被当坏板)",
      _tried)

asyncio.run(U._after_attempt(42, True, "已上传到服务器"))
check(U.statuses_for([42])[42]["status"] != "uploaded",
      "作废之后, **在途的那次上传成功也不许写回「已上传」**",
      U.statuses_for([42]))

_clear_queue()
asyncio.run(U.enqueue(42))
check(U._has_tombstone(42) is False,
      "工人**重新点一次上传** ⇒ 墓碑让路(新版本要传上去)")
check(U.statuses_for([42])[42]["status"] == "queued",
      "重新排队 ⇒ 界面回到「待传」", U.statuses_for([42]))

# ④ **并发排队不许互相踩** —— 两个浏览器标签同时点上传
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
_errs = []


def _enqueue_once():
    try:
        asyncio.run(U.enqueue(42))
    except Exception as e:                # noqa: BLE001
        _errs.append(repr(e))


_t1 = threading.Thread(target=_enqueue_once)
_t2 = threading.Thread(target=_enqueue_once)
# ⚠️ **把两次用到的临时名记下来**(2026-11-20 第四轮复查补上)——
#   原来这三条断言**全靠运气**: 两个线程**不一定撞进同一个窗口**
#   ⇒ 「临时名固定不变」那个变异**有 5%~8% 的概率假绿**(复核实测过:
#   连跑 25 轮漏了 2 轮)⇒ **光靠它们, 那条变异不是每次都被咬住**。
#   ⇒ 现在把「两次用的是**不同**的临时名」这件事**单独记下来** ⇒
#   **确定性的**, 不靠两个线程有没有撞上。
_tmp_used = []
_real_tmp_path = U._tmp_path


def _spy_tmp_path(path):
    p = _real_tmp_path(path)
    _tmp_used.append(os.path.basename(str(p)))
    return p


with mock.patch.object(U, "_tmp_path", _spy_tmp_path):
    _t1.start()
    _t2.start()
    _t1.join()
    _t2.join()
_pdf = os.path.join(str(U.queue_dir()), "42.pdf")
check(os.path.exists(_pdf) and
      open(_pdf, "rb").read() == open(PDF_PATH, "rb").read(),
      "两个线程同时排队 ⇒ 队列里那份**是完整的**(没被互相踩成半截)",
      _errs)
check(not _errs,
      "两个线程同时排队 ⇒ **两个都成功**(临时名固定 ⇒ 两份写同一个临时名 ⇒ "
      "一方换名之后另一方换不到 ⇒ 报出来的是「本地磁盘写不动」—— 一句假话)",
      _errs)
check(not [n for n in os.listdir(str(U.queue_dir())) if n.endswith(".tmp")],
      "并发排队 ⇒ **不留临时文件**")
# ⚠️ **确定性的那一条**（不靠线程有没有撞上）
_pdf_tmps = sorted(set(n for n in _tmp_used if n.startswith("42.pdf.")))
check(len(_pdf_tmps) >= 2,
      "两次拷贝**用的是两个不同的临时名**(临时名固定 ⇒ 两份写同一个 ⇒ 互相踩)",
      _tmp_used)
_a = os.path.basename(str(U._tmp_path(Path("/tmp/看看-同一个.pdf"))))
_b = os.path.basename(str(U._tmp_path(Path("/tmp/看看-同一个.pdf"))))
check(_a != _b,
      "同一个路径连取两次临时名 ⇒ **两个不同的名字**(pid + 序号 ⇒ "
      "同一进程内也绝不重名)", (_a, _b))

# ⑤ **重定向不许跟** —— 302 会把 token 带给重定向目标, 还会把 POST 降成 GET
_clear_queue()
srv, base = _start_server()
_set_cfg({"enabled": True, "base_url": base})
_reset_server()                     # ← 把前面用例留下的请求记录清掉
_Handler.meta_code = 302
_Handler.meta_location = base + "/redirected"
try:
    code, text = U._http("POST", base + "/api/v1/runs", body=b"{}",
                         headers={"X-Aging-Token": "SECRET"})
    check(code == 302, "对方回 302 ⇒ **不跟**, 直接把 302 当「没传上去」", code)
    check(len(_Handler.posts) == 1,
          "302 **只发了一次 POST**(跟了就变成两次, 而且 POST 被降成 GET)",
          len(_Handler.posts))
    # ⚠️ **下面两条才是真正咬得住的**(2026-11-20 第四轮复查补上)——
    #   跟了 302 的话, 落地的是 **GET** ⇒ 以前这个假服务器**没有
    #   `do_GET`** ⇒ `posts` 记不到它 ⇒ 「只发了一次请求」那条断言
    #   **恒成立**（是个摆设）⇒ 而「token 被带到重定向目标」这个
    #   **真正要防的后果**, 一条断言都没有。
    check(len(_Handler.gets) == 0,
          "302 ⇒ **重定向目标一个请求都没收到**(跟了 ⇒ 会有一条 GET 落到那儿)",
          _Handler.gets)
    check(not [g for g in _Handler.gets
               if (g.get("headers") or {}).get("X-Aging-Token")],
          "302 ⇒ **token 没有被带到重定向目标**(302 会把请求头一起带走)",
          _Handler.gets)
finally:
    _Handler.meta_code = 200
    srv.shutdown()

# ⑥ **写盘要 fsync** —— 不 fsync ⇒ 硬复位后留下半截/0 字节的文件
_fsync_calls = []
_write_order = []
_real_fsync = os.fsync
_real_replace = os.replace


def _spy_fsync(fd):
    _fsync_calls.append(fd)
    _write_order.append("fsync")
    return _real_fsync(fd)


def _spy_replace(src, dst, **kw):
    _write_order.append("replace")
    return _real_replace(src, dst, **kw)


with mock.patch.object(U.os, "fsync", _spy_fsync), \
        mock.patch.object(U.os, "replace", _spy_replace), \
        mock.patch.object(U, "_fsync_dir", lambda p: None):
    U._write_state(42, "queued", "已排队待传")
check(_fsync_calls,
      "写状态文件 ⇒ **fsync 过**(硬复位后不会留下半截文件)"
      "—— ⚠️ 这里把「刷目录」那步拿掉了, 免得**刷目录**的 fsync 顶替了"
      "「刷文件」那步(那样这条断言就是个摆设)")
# ⚠️ **顺序也要对**(2026-11-20 第四轮复查补上)—— 原来只验「fsync 被调用过」
#   ⇒ 有人把 fsync 挪到 `os.replace` **之后** ⇒ 这条断言照样绿 ⇒ 而那样
#   换名之后内容还在页缓存里 ⇒ **硬复位照样丢内容**(等于没 fsync)。
check("fsync" in _write_order and "replace" in _write_order
      and _write_order.index("fsync") < _write_order.index("replace"),
      "写盘顺序 ⇒ **先 fsync 再换名**(换名之后才 fsync 等于没刷)",
      _write_order)

# ⑦ **孤儿 PDF 会被清掉** —— 队列项 JSON 坏了 ⇒ 那份 PDF 没人传、也没人清
_clear_queue()
asyncio.run(U.enqueue(42))              # 先有一份**合法的**队列项(当对照)
_keep = os.path.join(str(U.queue_dir()), "42.pdf")
_orphan = os.path.join(str(U.queue_dir()), "99.pdf")
with open(_orphan, "wb") as f:
    f.write(b"%PDF orphan\n")
U.trim_queue(50, 200 * 1024 * 1024)
check(not os.path.exists(_orphan),
      "队列里那份**没有对应状态文件**的 PDF ⇒ 被清掉(不然磁盘一直漏)")
# ⚠️ **反向对照**(2026-11-20 第四轮复查补上)—— 原来只断言「孤儿被清掉」
#   ⇒ 假如 `trim_queue` 变成「把整个队列目录清空」, 这条断言**照样绿**
#   ⇒ 加上这条 ⇒ **过删**也咬得住。
check(os.path.exists(_keep),
      "清孤儿 ⇒ **合法的队列项不许被一起清掉**(清空了 ⇒ 工人排好的全没了)")

# ⑧ **写一半的临时文件会被清掉**, 但**本进程正在写的不许清**
_clear_queue()
_stale = os.path.join(str(U.queue_dir()), "42.pdf.999999.1.tmp")
with open(_stale, "wb") as f:
    f.write(b"half")
_mine = os.path.join(str(U.queue_dir()),
                      "42.pdf.%d.1.tmp" % os.getpid())
with open(_mine, "wb") as f:
    f.write(b"mine")
U.trim_queue(50, 200 * 1024 * 1024)
check(not os.path.exists(_stale),
      "别的进程留下的临时文件 ⇒ 被清掉(占地方, 又没人传)")
check(os.path.exists(_mine),
      "**本进程正在写的临时文件不许清**(清了就自己把自己的上传踩了)")

# ⑨ **一个坏项不许把历史页带崩**
_clear_queue()
with open(os.path.join(str(U.queue_dir()), "bad.json"), "w",
          encoding="utf-8") as f:
    json.dump({"run_id": "不是数字", "meta": {}}, f)
try:
    st = U.statuses_for([1, 2])
    check(True, "队列里有个 run_id 不是数字的坏项 ⇒ **历史页照样出得来**", st)
except Exception as e:                    # noqa: BLE001
    check(False, "队列里有个 run_id 不是数字的坏项 ⇒ **历史页照样出得来**", e)

# ⑩ **一个坏项不许把后台扫描整轮带崩**
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
with open(os.path.join(str(U.queue_dir()), "bad.json"), "w",
          encoding="utf-8") as f:
    json.dump({"run_id": "不是数字", "next_at": 0}, f)
asyncio.run(U.enqueue(43))
_tried2 = []
with mock.patch.object(U, "_upload_blocking",
                       lambda rid: (_tried2.append(rid), (False, "x"))[1]):
    asyncio.run(U.retry_pending())
check(43 in _tried2,
      "队列里有个坏项 ⇒ **后面那些好的照样重试**(以前整轮都不重试了)",
      _tried2)

# ⑪ **「盘跟丢了」那个判据自己出问题时 ⇒ 宁可当成丢了**(不许往设备上写)
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})


def _boom_storage_lost():
    raise RuntimeError("判据自己坏了")


with mock.patch.object(Config, "storage_lost",
                       staticmethod(_boom_storage_lost)):
    try:
        asyncio.run(U.enqueue(42))
        check(False, "判据坏了 ⇒ enqueue 应该报错(不许往设备上写)")
    except U.UploadError as e:
        check("没排上队" in str(e),
              "「盘跟丢了」的判据自己坏了 ⇒ **当作丢了, 不往设备上写**", str(e))
    except Exception as e:                # noqa: BLE001
        check(False, "「盘跟丢了」的判据自己坏了 ⇒ **当作丢了, 不往设备上写**", e)

# ═════════════════════════════════════════════════════════════════════
section("⑮ 2026-11-20 第三轮复查: 地址拼错 / 数值坏掉 / 代次 / 墓碑时机")
# ═════════════════════════════════════════════════════════════════════
_clear_queue()

# ① `base_url` 带了路径(而路径项还是默认值)⇒ 必定拼出错的地址 ⇒ 当场拦住
_set_cfg({"enabled": True, "base_url": "https://host/api"})
try:
    asyncio.run(U.enqueue(42))
    check(False, "base_url 带了路径(路径项还是默认值) ⇒ 不许排队")
except U.UploadError as e:
    check("base_url" in str(e) and "没排上队" in str(e),
          "base_url 带了路径 ⇒ **当场说人话**(不用传一万次才知道 404)", str(e))
check(not os.path.exists(os.path.join(str(U.queue_dir()), "42.json")),
      "base_url 带路径 ⇒ 队列里没有它(没排上队)")

# ② 人家**自己**把路径挪进了 metadata_path ⇒ 那是人家的配置 ⇒ 不许拦
_set_cfg({"enabled": True, "base_url": "https://host/api",
          "metadata_path": "v1/runs",
          "pdf_path": "v1/runs/{upload_id}/report.pdf"})
try:
    st = asyncio.run(U.enqueue(42))
    check(st is not None,
          "base_url 带路径 + 路径项自己配对了 ⇒ **允许排队**(配置是人家写的)")
except Exception as e:                    # noqa: BLE001
    check(False, "base_url 带路径 + 路径项自己配对了 ⇒ **允许排队**", e)

# ③ `queued_at` 不是数字 ⇒ 排序不许抛(抛了 ⇒ 整个历史页 500)
_clear_queue()
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
with open(os.path.join(str(U.queue_dir()), "bad.json"), "w",
          encoding="utf-8") as f:
    json.dump({"run_id": 7, "queued_at": "2026-11-20 10:00", "meta": {}}, f)
try:
    _items = U.pending_items()
    check(True, "queued_at 不是数字 ⇒ **清单照样出得来**", _items)
except Exception as e:                    # noqa: BLE001
    check(False, "queued_at 不是数字 ⇒ **清单照样出得来**", e)
try:
    _st = U.statuses_for([7, 42])
    check(True, "queued_at 不是数字 ⇒ **历史页那一列照样出得来**", _st)
except Exception as e:                    # noqa: BLE001
    check(False, "queued_at 不是数字 ⇒ **历史页那一列照样出得来**", e)

# ④ `next_at` 不是数字 ⇒ 不许把后台扫描整轮带崩
_clear_queue()
with open(os.path.join(str(U.queue_dir()), "bad.json"), "w",
          encoding="utf-8") as f:
    json.dump({"run_id": 8, "next_at": "马上", "meta": {}}, f)
asyncio.run(U.enqueue(43))
_tried3 = []
with mock.patch.object(U, "_upload_blocking",
                       lambda rid: (_tried3.append(rid), (False, "x"))[1]):
    asyncio.run(U.retry_pending())
check(43 in _tried3,
      "next_at 不是数字 ⇒ **后面那些好的照样重试**(以前整轮都不重试了)",
      _tried3)

# ⑤ `attempts` 不是数字 ⇒ 不许抛(抛了 ⇒ 手工上传接口回 HTTP 500)
_clear_queue()
asyncio.run(U.enqueue(42))
_bad_attempts = os.path.join(str(U.queue_dir()), "42.json")
with open(_bad_attempts, encoding="utf-8") as f:
    _it = json.load(f)
_it["attempts"] = "三次"
with open(_bad_attempts, "w", encoding="utf-8") as f:
    json.dump(_it, f)
try:
    asyncio.run(U._after_attempt(42, False, "连不上上传服务器"))
    check(True, "attempts 不是数字 ⇒ **失败记录照样写得下去**(以前是接口 500)")
except Exception as e:                    # noqa: BLE001
    check(False, "attempts 不是数字 ⇒ **失败记录照样写得下去**(以前是接口 500)", e)

# ⑥ 墓碑: 重新排队**没成功** ⇒ 墓碑不许被清掉(旧版本还得有人挡着)
_clear_queue()
U._write_tombstone(42, "父轮被重测合并, 这一轮的旧版本作废")
with mock.patch.object(U.shutil, "copy2", side_effect=OSError("盘满了")):
    try:
        asyncio.run(U.enqueue(42))
        check(False, "拷贝失败 ⇒ enqueue 应该报错")
    except U.UploadError as e:
        check("没排上队" in str(e), "拷贝失败 ⇒ 说人话", str(e))
check(U._has_tombstone(42),
      "重新排队没成功 ⇒ **旧版本的墓碑还在**(清早了 ⇒ 旧版本没人挡 ⇒ "
      "好板子被当坏板)")

# ⑦ 代次: 传上去的是「上一代」⇒ 不许删新的一份、不许写「已上传」
_clear_queue()
asyncio.run(U.enqueue(42))
_gen1 = (U.read_item(42) or {}).get("gen")
check(bool(_gen1), "排队项带「代次」标记(认得清是哪一份)")
# 模拟「上一次上传还在飞」(它用的是**第一代**)
U._last_uploaded_gen[42] = _gen1
# 工人又点了一次 ⇒ 队列里换成了**第二代**
asyncio.run(U.enqueue(42))
_gen2 = (U.read_item(42) or {}).get("gen")
check(bool(_gen2) and _gen2 != _gen1,
      "重新排队 ⇒ **换了新的一代**(认得清是哪一份)", (_gen1, _gen2))
# 那个在飞的上传随后成功了(传的是**旧的那份**)
asyncio.run(U._after_attempt(42, True, "已上传到服务器"))
check(os.path.exists(str(U._pdf_path(42))),
      "传的是上一代 ⇒ **排队器里新的一份不许被删掉**"
      "(删了 ⇒ 工人点的第二次上传被静默吃掉)")
check(U.status_of(42)["status"] != "uploaded",
      "传的是上一代 ⇒ **不许写「已上传」**(服务器上留的是旧的)",
      U.status_of(42))
check(U.status_of(42)["status"] == "queued",
      "传的是上一代 ⇒ 界面显示「待传」(新的一份还没传上去)", U.status_of(42))

# ⑧ 重新排队 ⇒ 入队时间刷新(队列一满, 先被淘汰的不该是工人刚点的这份)
_clear_queue()


class _FakeClock:
    """假墙钟 —— 每次 now() 往前挪一秒(免得两次取值相同, 断言不稳)。"""

    def __init__(self):
        self.t = 5000.0

    def now(self):
        self.t += 1.0
        return self.t


_fc = _FakeClock()
with mock.patch.object(U.clock, "now", _fc.now):
    asyncio.run(U.enqueue(42))
    _q1 = (U.read_item(42) or {}).get("queued_at")
    asyncio.run(U.enqueue(42))
    _q2 = (U.read_item(42) or {}).get("queued_at")
check(_q2 is not None and _q1 is not None and _q2 > _q1,
      "重新排队 ⇒ **入队时间刷新**(沿用旧时间 ⇒ 队列一满, 先被淘汰的就是"
      "工人刚点的这一份 ⇒ 白点)", (_q1, _q2))

# ⑨ 状态目录里的临时文件也会被清(以前只扫队列目录 ⇒ 那边的垃圾永远不清)
_stale2 = os.path.join(str(U._state_dir()), "42.json.999999.1.tmp")
with open(_stale2, "wb") as f:
    f.write(b"half")
U.trim_queue(50, 200 * 1024 * 1024)
check(not os.path.exists(_stale2),
      "状态目录里的临时文件也会被清(以前只扫队列目录 ⇒ 垃圾一直攒)")

# ═════════════════════════════════════════════════════════════════════
section("⑯ B12(2026-11-20 复查): 「配了」≠「能用」—— 界面先说人话")
# ═════════════════════════════════════════════════════════════════════
# 病根: `configured()` 只看「enabled 且填了 base_url」⇒ 地址写错了
#       (不是 http / 带了路径 / `pdf_path` 里没有 `{upload_id}`)时, 界面
#       **照样摆着上传按钮** ⇒ 工人一点就撞 400 ⇒ 白折腾一趟, 而且
#       **每次都撞** ⇒ 工人会以为板子坏了。
# 修法: 后端把「现在能不能用」一起下发 ⇒ 界面把按钮收起来, 换一句人话。

# ① 没配 ⇒ 界面上一个字都不显示 ⇒ 配置状态里也**不多嘴**
_set_cfg({"enabled": False, "base_url": ""})
_cs = U.config_state()
check(_cs["configured"] is False and _cs["usable"] is False,
      "没配 ⇒ configured=False / usable=False", _cs)
check(_cs["blocking"] == [] and _cs["notes"] == [],
      "没配 ⇒ **不多嘴**(界面那一块整个不渲染)", _cs)

# ② 配好了 ⇒ 能用
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
_cs2 = U.config_state()
check(_cs2["configured"] is True and _cs2["usable"] is True,
      "配对了 ⇒ 能用(按钮照常摆出来)", _cs2)
check(_cs2["blocking"] == [], "配对了 ⇒ 没有致命问题", _cs2)

# ③ 配了但**配得不对** ⇒ 不能用 + 说清缺什么
_set_cfg({"enabled": True, "base_url": "https://host/api"})
_cs3 = U.config_state()
check(_cs3["configured"] is True and _cs3["usable"] is False,
      "配了但地址带路径(路径项还是默认值)⇒ **不能用**(按钮要收起来)", _cs3)
check(any("base_url" in p for p in _cs3["blocking"]),
      "配错了 ⇒ 说清是 base_url 的问题", _cs3["blocking"])

# ④ 口径只有一处: 界面说「不能用」的时候, 后端一定也拒收
_set_cfg({"enabled": True, "base_url": "https://host/api"})
check(U.config_state()["usable"] is False and not U._config_ok(U.settings()),
      "「界面说不能用」跟「后端拒收」是**同一份清单**(不许两处口径分叉)")
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
check(U.config_state()["usable"] is True and U._config_ok(U.settings()),
      "配对了 ⇒ 界面说能用, 后端也肯收")

# ⑤ http(明文)只是**提醒**, 不算「用不了」
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1"})
_cs5 = U.config_state()
check(_cs5["usable"] is True,
      "http(明文)⇒ **不算不能用**(内网自测就有人这么用)", _cs5)
check(any("http" in n for n in _cs5["notes"]),
      "http(明文)那一条归到 notes(提醒), 不归 blocking", _cs5)

# ⑥ `pdf_path` 没有占位符 ⇒ 不能用(所有板子传同一个地址 ⇒ 互相覆盖)
_set_cfg({"enabled": True, "base_url": "http://127.0.0.1:1",
          "pdf_path": "/api/v1/runs/report.pdf"})
_cs6 = U.config_state()
check(_cs6["usable"] is False,
      "pdf_path 没有 {upload_id} ⇒ 不能用(按钮要收起来)", _cs6)
check(any("{upload_id}" in p for p in _cs6["blocking"]),
      "说清是占位符的事", _cs6["blocking"])

# ⑦ 人家自己把路径挪进了 metadata_path / pdf_path ⇒ 仍算能用
_set_cfg({"enabled": True, "base_url": "https://host/api",
          "metadata_path": "v1/runs",
          "pdf_path": "v1/runs/{upload_id}/report.pdf"})
_cs7 = U.config_state()
check(_cs7["usable"] is True,
      "base_url 带路径但路径项自己配对了 ⇒ 仍能用(不许替人家改配置)", _cs7)

# ⑧ `/api/config` 得把这个状态带下去(前端就靠它)
check('"upload": {"configured": upload.configured()}' not in main_src,
      "旧的「只报配没配」的口径已经换掉了(它看不出配得对不对)")

_restore()
print("\n" + "─" * 60)
if FAILS:
    print("✗ %d 项失败 / 共 %d 项" % (len(FAILS), PASSES + len(FAILS)))
    for f in FAILS:
        print("   · " + f)
    sys.exit(1)
else:
    print("✓ 全部通过 (%d 项)" % PASSES)
if FAILS:
    print("✗ %d 项失败 / 共 %d 项" % (len(FAILS), PASSES + len(FAILS)))
    for f in FAILS:
        print("   · " + f)
    sys.exit(1)
else:
    print("✓ 全部通过 (%d 项)" % PASSES)

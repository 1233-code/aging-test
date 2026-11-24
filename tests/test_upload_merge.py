"""回归测试: §21.5 **父轮被合并 ⇒ 那一轮的「已上传」作废**(B2)。

⚠️ **为什么这条必须测**: 工人先传了一份 **failed** 的报告, 之后**重测**
   通过了 ⇒ 父轮被合并 ⇒ 本地/盘上的报告已经变成 **passed**。
   若不作废, **服务器上留着的还是重测前那份 failed** ⇒
   **收货的人按服务器那份判 ⇒ 好板子被当成坏板**(D27 / 坑 17)。
   ⇒ 这一轮合并后必须:
     ① 状态回到「**未传**」(界面别再显示「已上传」);
     ② 队列里压着的那份 PDF 副本被**摘掉**(后台重试不会把旧版传上去);
     ③ **别的轮次不受影响**(不能一合并就把整台设备的历史清空);
     ④ `server/db.py` 源码里**不出现 `upload` 字样**(不许反向依赖);
     ⑤ `server/runner.py` 里**仍不出现 `upload`**(不许偷偷自动传)。

⚠️ **不碰生产**: 数据根指向临时目录(`AGING_DATA_DIR`), 库指向临时文件
   (`db.DB_PATH` 改掉 ⇒ 真库 `reports/history.db` 一个字都不碰),
   合并用的是**真代码路径**(`Database.apply_merge`)—— 这正是要守住的那条路。

跑法: .venv/bin/python -m tests.test_upload_merge
"""
import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import config
from server.config import Config
from server import db
from server import upload as U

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


# ── 临时数据根 + 临时库(不碰生产) ────────────────────────────────────
DATA_DIR = mkdtemp(prefix="aging-upload-merge-")
os.environ["AGING_DATA_DIR"] = DATA_DIR

_SAVED_CFG = Config._data
_SAVED_DB_PATH = db.DB_PATH
_SAVED_OBSERVER = getattr(db, "_merge_observer", None)

#: 库里要有 runs 表才能跑合并 —— 用**临时库**初始化一份 schema。
_tmp_db = Path(DATA_DIR) / "reports" / "history.db"
db.DB_PATH = _tmp_db


def _restore():
    Config._data = _SAVED_CFG
    db.DB_PATH = _SAVED_DB_PATH
    db._merge_observer = _SAVED_OBSERVER


def _upload_cfg():
    Config._data = {
        "report": {"output_dir": "reports",
                   "upload": {"enabled": True, "base_url": "https://example.invalid"}},
        "service": {},
    }


def _state_status(run_id):
    """某一轮现在的上传状态(查不到 = 未传)。"""
    st = U.read_states().get(str(run_id))
    return (st or {}).get("status") or "未传"


def _queued_ids():
    return sorted(int(it.get("run_id")) for it in U.pending_items())


def _seed(run_id, status="uploaded", queued=False):
    """造一个「已上传」的轮次(可带队列项)。"""
    U._write_state(run_id, status, "已传")
    if queued:
        U.write_item({"run_id": run_id, "queued_at": 1.0, "attempts": 0,
                      "pdf": str(U._pdf_path(run_id))})
        try:
            with open(U._pdf_path(run_id), "wb") as f:
                f.write(b"%PDF-1.4 fake")
        except OSError:
            pass


async def _init_db():
    await db.init()


asyncio.run(_init_db())

# ────────────────────────────────────────────────────────────────────
section("① 合并 ⇒ 该轮状态回到「未传」")
_upload_cfg()
db.set_merge_observer(U.invalidate_run)
_seed(1, "uploaded", queued=True)
_seed(2, "uploaded")            # 别的轮次 —— 合并不许动它
check(_state_status(1) == "uploaded", "前置: 第 1 轮确实是「已上传」",
      _state_status(1))
check(_queued_ids() == [1], "前置: 队列里压着第 1 轮那份", _queued_ids())

asyncio.run(db.Database.apply_merge(1, "passed", {"passed": 3}))

check(_state_status(1) == "未传",
      "合并后**第 1 轮回到「未传」**(别再显示「已上传」)", _state_status(1))
check(_queued_ids() == [],
      "**队列里合并前那份被摘掉**(后台重试不会把旧版传上去)", _queued_ids())

section("② 别的轮次不受影响")
check(_state_status(2) == "uploaded",
      "**第 2 轮还是「已上传」** —— 合并不许波及无关轮次", _state_status(2))

section("③ 合并本身照常完成(没配上传也不许出错)")
db.set_merge_observer(None)          # 观察者摘掉 —— 合并照跑
_seed(3, "uploaded")
n = asyncio.run(db.Database.apply_merge(3, "passed", {"passed": 3}))
check(isinstance(n, int) and n >= 1,
      "没有观察者时合并照常返回(重测轮数)", n)
check(_state_status(3) == "uploaded",
      "**没有观察者 ⇒ 状态不动**(别乱改别人的东西)", _state_status(3))

section("④ 观察者自己出错 ⇒ 不许把合并搞挂")
db.set_merge_observer(lambda run_id: (_ for _ in ()).throw(RuntimeError("boom")))
_seed(4, "uploaded")
try:
    n = asyncio.run(db.Database.apply_merge(4, "passed", {"passed": 3}))
    ok = isinstance(n, int) and n >= 1
except Exception as e:                # noqa: BLE001
    ok = False
    n = repr(e)
check(ok, "观察者抛异常 ⇒ **合并照样成功**(上传的事不许影响测试)", n)

section("⑤ 源码层面的硬约束(不许偷偷自动传)")
_src_db = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "server", "db.py"), encoding="utf-8").read()
check("upload" not in _src_db,
      "**`server/db.py` 里不出现 `upload` 字样**"
      "(钩子名是中性的, 不许反向依赖 upload 模块)", )
_src_runner = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "server", "runner.py"), encoding="utf-8").read()
check("upload" not in _src_runner,
      "**`server/runner.py` 里不出现 `upload` 字样**"
      "(上传是工人手动触发的, 不许在每轮收尾时自动传)")

section("⑥ 合并的钩子挂在哪儿")
check(callable(getattr(db, "set_merge_observer", None)),
      "`db.set_merge_observer` 存在(中性名字的观察者钩子)")
check(getattr(db, "_merge_observer", None) is not None,
      "观察者现在是那个会抛异常的桩(测试的收尾状态)")
_src_main = open(os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "server", "main.py"), encoding="utf-8").read()
check("set_merge_observer" in _src_main,
      "**`server/main.py` 启动时把钩子挂上**"
      "(不挂 ⇒ 合并永远不会作废上传状态 ⇒ 钩子写了也白写)")

_restore()

print("\n" + "─" * 60)
if FAILS:
    print("✗ %d 项失败 / 共 %d 项" % (len(FAILS), PASSES + len(FAILS)))
    for f in FAILS:
        print("   · " + f)
    sys.exit(1)
else:
    print("✓ 全部通过 (%d 项)" % PASSES)

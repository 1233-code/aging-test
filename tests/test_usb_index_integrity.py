"""回归测试: U 盘上的 `INDEX.csv` **不许被悄悄清空**(2026-11-16 复查出来的洞)。

病根(改之前的样子):
    `read_index()` 读不出来(坏字节 / 半截文件 / IO 错)时**一律当「空表」**
    ⇒ `update_index()` 接着把「只有新的一行」写回去
    ⇒ **整张索引被换掉** ⇒ 工人前面几十轮的归档记录**凭空消失**,
      而界面上一点动静都没有(导出还是「成功」)。

    产线 U 盘上文件被写坏是**真实发生过的**(2026-11-11 实测: 盘上
    `logs/` 里的旁挂文件整个是随机二进制, 还有 0 字节的空文件)
    ⇒ 这条路不是理论上的。

修法(跟 `server/db.py` 对坏历史库的处理一个路子):
    ① 读不出来 ⇒ 抛 `IndexUnreadable`, **不许**当空表;
    ② 先把坏文件**改名隔离**(不删! 人工还能捞);
    ③ 用**容错解码**把还能认出来的行捞回来;
    ④ 再写新索引。

跑法: .venv/bin/python -m tests.test_usb_index_integrity
"""
import csv
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import usb_export as U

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


def read_rows(path):
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [r for r in csv.reader(f) if r]


def good_row(sn="SN001", start="2026-11-10 10:00:00"):
    return [sn, f"{start} ~ 2026-11-10 11:00:00", "全部通过",
            "通过 9/9", "SN001_20261110_100000.pdf"]


def main():
    work = tempfile.mkdtemp(prefix="aging-index-")
    try:
        section("① 索引正常时: 追加/替换的行为一点没变")
        d1 = os.path.join(work, "d1")
        os.makedirs(d1)
        U.update_index(d1, good_row("SN001"))
        U.update_index(d1, good_row("SN002", "2026-11-10 12:00:00"))
        rows = read_rows(os.path.join(d1, "INDEX.csv"))
        check(len(rows) == 3, "表头 + 两行", rows)
        check(rows[0] == list(U.INDEX_HEADER), "表头是定死的那几列", rows[0])

        # 同一条 run 重导 ⇒ 原地替换, 不追加
        U.update_index(d1, good_row("SN001"))
        rows = read_rows(os.path.join(d1, "INDEX.csv"))
        check(len(rows) == 3, "同一条重导**不追加**(还是表头 + 两行)", rows)

        section("② 索引文件坏掉 ⇒ **不许**被清空")
        d2 = os.path.join(work, "d2")
        os.makedirs(d2)
        idx = os.path.join(d2, "INDEX.csv")
        # 造一份「一部分行是好的、一部分行是坏字节」的索引
        with open(idx, "wb") as f:
            f.write("﻿".encode("utf-8"))
            f.write((",".join(U.INDEX_HEADER) + "\n").encode("utf-8"))
            f.write((",".join(good_row("SN001")) + "\n").encode("utf-8"))
            f.write(b"SN002,\xff\xfe\x00\x01bad,broken,broken,broken.pdf\n")
            f.write((",".join(good_row("SN003")) + "\n").encode("utf-8"))
        before = read_rows(idx) if _readable(idx) else None
        try:
            U.update_index(d2, good_row("SN004", "2026-11-10 14:00:00"))
            raised = None
        except Exception as e:
            raised = e
        check(raised is None, "索引坏了也不该抛异常炸掉导出", raised)
        check(os.path.isfile(idx), "新的索引写出来了", idx)
        rows = read_rows(idx)
        body = rows[1:]
        sns = [r[0] for r in body]
        check("SN001" in sns, "**原来那几行还在**(没被清空)", sns)
        check("SN003" in sns, "**坏字节后面那行也捞回来了**", sns)
        check("SN004" in sns, "新的一行也写进去了", sns)
        check(not any("SN002" in s for s in sns),
              "坏掉的那行**没有**被当成正常行写回去", sns)

        section("③ 坏文件被**改名隔离**(不是删)")
        quads = [f for f in os.listdir(d2) if f.startswith("INDEX.csv.corrupt-")]
        check(len(quads) == 1, "隔离件在(一个)", os.listdir(d2))
        if quads:
            qp = os.path.join(d2, quads[0])
            with open(qp, "rb") as f:
                raw = f.read()
            check(b"\xff\xfe" in raw,
                  "隔离件里**坏字节原样还在**(人工能捞, 没被我们改掉)", raw[:80])

        section("③b 隔离不了(目录只读)⇒ **不许**覆盖原索引")
        d3 = os.path.join(work, "d3")
        os.makedirs(d3)
        idx3 = os.path.join(d3, "INDEX.csv")
        with open(idx3, "wb") as f:
            f.write(b"SN001,\xff\xfe\x00bad,broken,broken,broken.pdf\n")
        os.chmod(idx3, 0o644)
        os.chmod(d3, 0o555)          # 目录只读 ⇒ 改不了名(rename 要目录的写权限)
        try:
            try:
                U.update_index(d3, good_row("SN099"))
                raised = None
            except Exception as e:
                raised = e
            check(raised is not None,
                  "隔离不了时**抛错**(不装作没事发生)", raised)
            check(os.path.isfile(idx3),
                  "原索引**还在**(没被覆盖成只有新的一行)")
            with open(idx3, "rb") as f:
                raw3 = f.read()
            check(b"\xff\xfe" in raw3,
                  "而且**坏字节原样还在**(一个字都没动)", raw3[:60])
            check(not os.path.exists(os.path.join(d3, "INDEX.csv.corrupt-x")),
                  "没有留下半截隔离件")
        finally:
            os.chmod(d3, 0o755)

        section("④ 文件不在 ⇒ 还是空表(第一轮导出)")
        d4 = os.path.join(work, "d4")
        os.makedirs(d4)
        U.update_index(d4, good_row("SN010"))
        check(os.path.isfile(os.path.join(d4, "INDEX.csv")),
              "第一轮导出就把索引建起来了")

        section("⑤ read_index: 读不出来要**喊**, 不许装成空表")
        # ⚠️ 要拿**还坏着**的那份来试 —— 上面 ② 里它已经被改名隔离、
        #   原路径上现在是一份**新的、好好的**索引 ⇒ 拿它试等于什么都没验。
        still_bad = os.path.join(d2, "STILL_BAD.csv")
        with open(still_bad, "wb") as f:
            f.write(b"SN001,\xff\xfe\x00bad,broken,broken,broken.pdf\n")
        try:
            U.read_index(still_bad)
            err = None
        except U.IndexUnreadable as e:
            err = e
        check(isinstance(err, U.IndexUnreadable),
              "read_index 对坏文件抛 IndexUnreadable", err)
        check(U.read_index(os.path.join(d4, "nope.csv")) == [],
              "文件不存在 ⇒ 空表(正常)")
    finally:
        shutil.rmtree(work, ignore_errors=True)

    print("\n" + "=" * 60)
    if FAILS:
        print("✗ %d 项失败 / 共 %d 项" % (len(FAILS), PASSES + len(FAILS)))
        for f in FAILS:
            print("   · " + f)
        return 1
    print("✓ 全部通过 (%d 项)" % PASSES)
    return 0


def _readable(path):
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            list(csv.reader(f))
        return True
    except Exception:
        return False


if __name__ == "__main__":
    sys.exit(main())

# 变异测试: 故意把「老化测试用例表」改坏, 看 tests/test_case_table_bt.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把表改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-04 用户提的: 「在老化应用测试用例表中也加上蓝牙测试的
# 测试用例项」。那张表是**产线照着执行**的东西(xlsx, 二进制), 坏了没人发现:
#   ① 蓝牙用例行不见了 / 判定方向写反了(「蓝牙在工作」写成 passed —— 那是
#      **反的判定**, 写反了等于把不合格的设备判成合格);
#   ② 蓝牙用例挪错位置(跑完重载才测射频, 看的就不是最终状态了);
#   ③ 总览里的数字跟表里实际的行数对不上(表自己跟自己打架);
#   ④ 工作簿自己的三处范围(dimension / autoFilter / _FilterDatabase)没跟着走。
#
# 做法: **每个变异单开一个全新目录**, 把 docs/ + tests/ 复制进去(server/ 用
# 软链), 在**副本**上做一处改动, 在副本目录里跑测试。被改的那个 xlsx
# **从头到尾只写一次**(直接写变异后的内容), 别的文件原样复制 —— 所以整个
# 过程不覆写任何已存在的文件, 跑完也不用还原。
#
# ⚠️ 只在**副本**上改 —— 仓库里 docs/ 是产线在用的那份表, 改坏了没人知道。
#
# 跑法: .venv/bin/python tests/_mutate_case_table.py
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_VENV_PY = os.path.join(REPO, ".venv", "bin", "python")
# 仓库里自带 .venv 就用它; 没有(比如脚本被复制到别处跑)就用当前这个解释器
PY = _VENV_PY if os.path.isfile(_VENV_PY) else sys.executable
TEST = "tests.test_case_table_bt"
XLSX = os.path.join(REPO, "docs", "测试用例表.xlsx")

SHEET1 = "xl/worksheets/sheet1.xml"
SHEET2 = "xl/worksheets/sheet2.xml"
WORKBOOK = "xl/workbook.xml"


def read_parts(path):
    zf = zipfile.ZipFile(path, "r")
    parts = [(i.filename, zf.read(i.filename)) for i in zf.infolist()]
    zf.close()
    return parts


def write_zip(path, parts):
    """parts: [(名字, 内容)] —— 写一个**新**文件(不覆写任何已存在的东西)。"""
    zf = zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED)
    for name, data in parts:
        zf.writestr(name, data)
    zf.close()


def _rows(xml):
    return [(int(m.group(1)), m.group(0))
            for m in re.finditer(r'<row r="(\d+)"[^>]*>.*?</row>', xml, re.S)]


def _put(xml, num, new_block):
    """把第 num 行的整块换掉。"""
    pat = re.compile(r'<row r="%d"[^>]*>.*?</row>' % num, re.S)
    m = pat.search(xml)
    if not m:
        raise SystemExit("找不到第 %d 行" % num)
    return xml[:m.start()] + new_block + xml[m.end():]


def _set_cell(xml, num, col, new_cell):
    pat = re.compile(r'<c r="%s%d"(?:[^>/]|/(?!>))*(?:/>|>.*?</c>)' % (col, num), re.S)
    m = pat.search(xml)
    if not m:
        raise SystemExit("找不到 %s%d 这个单元" % (col, num))
    return xml[:m.start()] + new_cell + xml[m.end():]


def _num_value(xml, num, col):
    """读某个单元格里现在的数字(总览页的数字格是 <v>…</v>)。"""
    m = re.search(r'<c r="%s%d"[^>]*>.*?<v>(\d+)</v>' % (col, num), xml, re.S)
    if not m:
        raise SystemExit("读不到 %s%d 的数字" % (col, num))
    return int(m.group(1))


def _row_of(xml, needle):
    """按**内容**找一行(不写死行号 —— 行号一变就找不到了)。"""
    for n, b in _rows(xml):
        if needle in b:
            return int(re.search(r'<row r="(\d+)"', b).group(1))
    raise SystemExit("找不到含「%s」的行" % needle)


def _g_row(xml, num):
    """按用例编号找到那一行(例如 G-25)。"""
    for n, b in _rows(xml):
        if ">%s<" % num in b:
            return int(re.search(r'<row r="(\d+)"', b).group(1))
    raise SystemExit("找不到用例 %s" % num)


def _unescape(s):
    """表里的文本是十进制数字字符引用(§21333; 这种)⇒ 先解成人话再改。"""
    s = s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return re.sub(r"&#(\d+);", lambda m: chr(int(m.group(1))), s)


def _cell_text(xml, num, col):
    """读某个单元格里**解过码**的文本。"""
    m = re.search(r'<c r="%s%d"[^>]*>(.*?)</c>' % (col, num), xml, re.S)
    if not m:
        raise SystemExit("找不到 %s%d" % (col, num))
    t = re.search(r"<t[^>]*>(.*?)</t>", m.group(1), re.S)
    if not t:
        raise SystemExit("%s%d 里没有文本" % (col, num))
    return _unescape(t.group(1))


def _set_text(xml, num, col, text, style="3"):
    """把某个单元格的文本换成给定的一段(按表里的写法编码)。"""
    cell = '<c r="%s%d" s="%s" t="inlineStr"><is><t>%s</t></is></c>' % (
        col, num, style, _text(text))
    return _set_cell(xml, num, col, cell)


def _text(s):
    """和表里一样的写法: 非 ASCII 一律十进制数字字符引用。"""
    out = []
    for ch in s:
        if ch == "&":
            out.append("&amp;")
        elif ch == "<":
            out.append("&lt;")
        elif ch == ">":
            out.append("&gt;")
        elif ord(ch) < 128:
            out.append(ch)
        else:
            out.append("&#%d;" % ord(ch))
    return "".join(out)


# ══════════════════════════════════════════════════════════════════════
# 变异: 每个都改一处, 改完这份表应当是**不合格**的
# ══════════════════════════════════════════════════════════════════════
def m_delete_bt05(parts):
    """删掉 BT-05(「蓝牙在工作 ⇒ failed」那一条)。"""
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            pat = re.compile(r'<row r="\d+"[^>]*>.*?</row>', re.S)
            for m in pat.finditer(xml):
                if ">BT-05<" in m.group(0):
                    xml = xml[:m.start()] + xml[m.end():]
                    break
            data = xml.encode("utf-8")
        out.append((name, data))
    return out


def m_flip_bt05_verdict(parts):
    """把 BT-05 的判定从 failed 改成 passed —— 判定方向写反了。"""
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            row = next(b for n, b in _rows(xml) if ">BT-05<" in b)
            num = re.search(r'<row r="(\d+)"', row).group(1)
            new = _set_cell(xml, int(num), "G",
                            '<c r="G%s" s="4" t="inlineStr"><is><t>passed</t></is></c>' % num)
            data = new.encode("utf-8")
        out.append((name, data))
    return out


def m_wrong_chapter(parts):
    """把 BT-01 的章节写成 §6.4.2 —— 表跟文档/代码对不上。"""
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            row = next(b for n, b in _rows(xml) if ">BT-01<" in b)
            num = re.search(r'<row r="(\d+)"', row).group(1)
            new = _set_cell(xml, int(num), "D",
                            '<c r="D%s" s="2" t="inlineStr"><is><t>%s</t></is></c>'
                            % (num, _text("§6.4.2")))
            data = new.encode("utf-8")
        out.append((name, data))
    return out


def m_move_bt_after_usb(parts):
    """把 14 条蓝牙用例挪到 USB-01 后面 —— 位置错了。"""
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            blocks = _rows(xml)
            bt = [b for n, b in blocks if ">BT-0" in b or ">BT-1" in b]
            keep = [(n, b) for n, b in blocks if b not in bt]
            # 插到 USB-01 那一行的后面
            idx = next(i for i, (n, b) in enumerate(keep) if ">USB-01<" in b)
            merged = keep[:idx + 1] + [(0, b) for b in bt] + keep[idx + 1:]
            body = "".join(b for _, b in merged)
            head = xml.split("<sheetData>", 1)[0]
            tail = xml.split("</sheetData>", 1)[1]
            data = (head + "<sheetData>" + body + "</sheetData>" + tail).encode("utf-8")
        out.append((name, data))
    return out


def m_break_total(parts):
    """总览的「合计」数字改成错的(**现算**再 +1 —— 不许写死数字)。"""
    out = []
    for name, data in parts:
        if name == SHEET2:
            xml = data.decode("utf-8")
            num = _row_of(xml, "<t>%s</t>" % _text("合计"))
            cur = _num_value(xml, num, "B")
            new = _set_cell(xml, num, "B",
                            '<c r="B%s" s="15" t="n"><v>%d</v></c>' % (num, cur + 1))
            data = new.encode("utf-8")
        out.append((name, data))
    return out


def m_break_item_count(parts):
    """总览里「按测试项统计」的蓝牙条数写成错的(**现算**再 -1)。"""
    out = []
    for name, data in parts:
        if name == SHEET2:
            xml = data.decode("utf-8")
            # 按**内容**找蓝牙那一行(不写死行号 —— 行号一变就找不到了)
            num = _row_of(xml, _text("蓝牙 (应关闭)"))
            cur = _num_value(xml, num, "C")
            new = _set_cell(xml, num, "C",
                            '<c r="C%s" s="2" t="n"><v>%d</v></c>' % (num, cur - 1))
            data = new.encode("utf-8")
        out.append((name, data))
    return out


def m_break_distribution(parts):
    """总览的判定分布里 passed 写成错的(**现算**再 -1)—— 分布自己加不起来。"""
    out = []
    for name, data in parts:
        if name == SHEET2:
            xml = data.decode("utf-8")
            num = _row_of(xml, "<t>passed</t>")
            cur = _num_value(xml, num, "B")
            new = _set_cell(xml, num, "B",
                            '<c r="B%s" s="2" t="n"><v>%d</v></c>' % (num, cur - 1))
            data = new.encode("utf-8")
        out.append((name, data))
    return out


def m_break_autofilter(parts):
    """autoFilter 的范围没跟着往后挪(还在旧的那一行数上)。

    ⚠️ **范围不许写死**(2026-11-17 踩过): 原来这里写死 `A1:H135`,
       表里一插行(现在 137 行)这个替换就**什么也没换掉** ⇒ 变异等于没做
       ⇒ 测试照样绿 ⇒ 「漏了」。⇒ 现在**从原文里把当前行数读出来**,
       再把它改成一个小一号的值。
    """
    out = []
    for name, data in parts:
        if name == SHEET1:
            m = re.search(rb'<autoFilter ref="A1:H(\d+)"/>', data)
            if m:
                last = int(m.group(1))
                data = data.replace(
                    m.group(0),
                    b'<autoFilter ref="A1:H%d"/>' % (last - 1))
        out.append((name, data))
    return out


def m_break_filterdatabase(parts):
    """workbook.xml 里 _FilterDatabase 的范围没跟着往后挪(同上, 不许写死)。"""
    out = []
    for name, data in parts:
        if name == WORKBOOK:
            m = re.search("'测试用例表'!\\$A\\$1:\\$H\\$(\\d+)".encode("utf-8"),
                          data)
            if m:
                last = int(m.group(1))
                data = data.replace(
                    m.group(0),
                    ("'测试用例表'!$A$1:$H$%d" % (last - 1)).encode("utf-8"))
        out.append((name, data))
    return out


def m_break_dimension(parts):
    """sheet1 的 dimension 范围没跟着往后挪(小一号)。"""
    out = []
    for name, data in parts:
        if name == SHEET1:
            m = re.search(rb'<dimension ref="A1:H(\d+)"/>', data)
            if m:
                last = int(m.group(1))
                data = data.replace(m.group(0),
                                    b'<dimension ref="A1:H%d"/>' % (last - 1))
        out.append((name, data))
    return out


def m_g25_old_record_wrong(parts):
    """G-25 把「老记录 ⇒ 也拦」写成「⇒ 不拦」—— 口径说反了。

    ⚠️ **这条 2026-11-23 犯过一次, 2026-11-24 反过来又犯了一次**: 表里写
       「老记录 ⇒ 拦」, 而当时设计文档 §7.7.7.1 判据链第 3 条写的是**不拦**
       (两个闸门口径**故意相反**)⇒ 表跟文档直接打架。
       ⚠️ **2026-11-24 第七轮复核后**: 整轮那道闸对老记录也改成**拦**
       (`prev_boot_id_unknown`)⇒ 现在**两道闸同口径** ⇒ 表里写「不拦」
       同样是说反了 ⇒ 这条变异的方向也跟着反过来。
    """
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            num = _g_row(xml, "G-25")
            t = _cell_text(xml, num, "H")
            bad = t.replace("⇒ **也拦**", "⇒ **不拦**")
            assert bad != t, "G-25 里没找到「⇒ **也拦**」"
            xml = _set_text(xml, num, "H", bad)
            data = xml.encode("utf-8")
        out.append((name, data))
    return out


def m_g24_old_record_wrong(parts):
    """G-24 把「老记录 ⇒ 也拦」写成「⇒ 不拦」—— 补测那道闸的口径说反了。

    ⚠️ **2026-11-24 第七轮复核新增**: 两道闸现在**同口径** ⇒ 表上**两格**
       都得写「也拦」⇒ 漏掉哪一格, 产线就有一半的口径是反的。
    """
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            num = _g_row(xml, "G-24")
            t = _cell_text(xml, num, "H")
            bad = t.replace("⇒ **也拦**", "⇒ **不拦**")
            assert bad != t, "G-24 里没找到「⇒ **也拦**」"
            xml = _set_text(xml, num, "H", bad)
            data = xml.encode("utf-8")
        out.append((name, data))
    return out


def m_g25_drop_enabled_baseline(parts):
    """G-25 里「全测」的基准漏了「enabled 或实际跑过的」这一句。

    ⚠️ **2026-11-24 第七轮复核**: 闸门原来只认 `enabled`, 而 `server/db.py`
       认的是「**enabled 或 实际跑过**」⇒ 两边对「这一轮要跑什么」答案不一样
       ⇒ 老版本写法(配置里没有 `enabled` 键)下, 断电之后那一项**不必重测**
       ⇒ 「必须全测」漏了一项 ⇒ 表里必须把那个口径写出来。
    """
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            num = _g_row(xml, "G-25")
            t = _cell_text(xml, num, "H")
            bad = t.replace("勾选过(enabled)或实际跑过的", "勾选过的")
            assert bad != t, "G-25 里没找到「勾选过(enabled)或实际跑过的」"
            xml = _set_text(xml, num, "H", bad)
            data = xml.encode("utf-8")
        out.append((name, data))
    return out


def m_g26_drop_stopped(parts):
    """G-26 的可补测集合里少了 stopped —— 口径写窄了。"""
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            num = _g_row(xml, "G-26")
            t = _cell_text(xml, num, "H")
            bad = t.replace(" / stopped", "")
            assert bad != t, "G-26 里没找到「 / stopped」"
            xml = _set_text(xml, num, "H", bad)
            data = xml.encode("utf-8")
        out.append((name, data))
    return out


def m_g23_chapter_nowhere(parts):
    """G-23 的章节写成一个**文档里根本没有**的章节号(§7.7.9)。"""
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            num = _g_row(xml, "G-23")
            new = _set_text(xml, num, "D", "§7.7.9", style="2")
            data = new.encode("utf-8")
        out.append((name, data))
    return out


def m_g27_drop_whole_round(parts):
    """G-27 的说明里把「重跑整轮」那几个字删了 —— 场景写漏了。"""
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            num = _g_row(xml, "G-27")
            t = _cell_text(xml, num, "H")
            bad = t.replace("重跑整轮", "再测一次")
            assert bad != t, "G-27 里没找到「重跑整轮」"
            xml = _set_text(xml, num, "H", bad)
            data = xml.encode("utf-8")
        out.append((name, data))
    return out


def m_delete_g24(parts):
    """把 G-24 那一行删了 —— §7.7.5 那条口径没了。"""
    out = []
    for name, data in parts:
        if name == SHEET1:
            xml = data.decode("utf-8")
            pat = re.compile(r'<row r="\d+"[^>]*>.*?</row>', re.S)
            for m in pat.finditer(xml):
                if ">G-24<" in m.group(0):
                    xml = xml[:m.start()] + xml[m.end():]
                    break
            data = xml.encode("utf-8")
        out.append((name, data))
    return out


MUTATIONS = [
    ("用例表: 删掉 BT-05(蓝牙在工作 ⇒ failed 那一条)", m_delete_bt05),
    ("用例表: BT-05 的判定被改成 passed(判定方向写反了)", m_flip_bt05_verdict),
    ("用例表: BT-01 的章节写成 §6.4.2(跟文档/代码对不上)", m_wrong_chapter),
    ("用例表: 14 条蓝牙用例被挪到 USB 后面(位置错了)", m_move_bt_after_usb),
    ("总览: 合计数字写成错的(≠ 单项+通用)", m_break_total),
    ("总览: 按测试项统计的蓝牙条数写成错的(≠ 表里实际的条数)", m_break_item_count),
    ("总览: 判定分布里 passed 写成错的(分布自己加不起来)", m_break_distribution),
    ("用例表: autoFilter 的范围没跟着往后挪", m_break_autofilter),
    ("用例表: _FilterDatabase 的范围没跟着往后挪", m_break_filterdatabase),
    ("用例表: sheet1 的 dimension 范围没跟着往后挪", m_break_dimension),
    ("用例表: G-25 把「老记录 ⇒ 也拦」写成「⇒ 不拦」(口径说反了)",
     m_g25_old_record_wrong),
    ("用例表: G-24 把「老记录 ⇒ 也拦」写成「⇒ 不拦」(补测闸口径说反了)",
     m_g24_old_record_wrong),
    ("用例表: G-25 里「全测」基准漏了「enabled 或实际跑过的」",
     m_g25_drop_enabled_baseline),
    ("用例表: G-26 的可补测集合里少了 stopped(口径写窄了)",
     m_g26_drop_stopped),
    ("用例表: G-23 的章节写成 §7.7.9(文档里根本没有这一节)",
     m_g23_chapter_nowhere),
    ("用例表: G-27 的说明里「重跑整轮」那几个字没了", m_g27_drop_whole_round),
    ("用例表: G-24 那一行没了(§7.7.5 那条口径没了)", m_delete_g24),
]


def build_copy(root, idx, mutate):
    """每个变异单开一个全新目录; 被改的 xlsx 从头到尾**只写一次**。"""
    d = os.path.join(root, "mut%02d" % idx)
    os.makedirs(os.path.join(d, "docs"))
    os.makedirs(os.path.join(d, "tests"))
    shutil.copy2(os.path.join(REPO, "docs", "需求设计.md"),
                 os.path.join(d, "docs", "需求设计.md"))
    shutil.copy2(os.path.join(REPO, "README.md"), os.path.join(d, "README.md"))
    shutil.copy2(os.path.join(REPO, "tests", "test_case_table_bt.py"),
                 os.path.join(d, "tests", "test_case_table_bt.py"))
    # server/ 只是被 import 一下, 软链过去就行 —— 复制一份太慢也没必要
    os.symlink(os.path.join(REPO, "server"), os.path.join(d, "server"))
    parts = mutate(read_parts(XLSX))
    write_zip(os.path.join(d, "docs", "测试用例表.xlsx"), parts)
    return d


def _run_test(d):
    return subprocess.run([PY, "-m", TEST], cwd=d, capture_output=True,
                          text=True, timeout=300)


def main():
    root = tempfile.mkdtemp(prefix="case_table_mut_")

    # ⚠️ **基线自检**(2026-11-23 补): 先跑一遍**原样副本** —— 必须全绿。
    #   不然后面每条变异报「咬得动」都可能是**副本本身就坏**(缺文件/表读不开)
    #   ⇒ 证据全空。
    base_dir = build_copy(root, -1, lambda parts: parts)
    br = _run_test(base_dir)
    b_fail = len([ln for ln in br.stdout.splitlines() if ln.strip().startswith("✗")])
    if br.returncode != 0 or b_fail:
        print("✗ **基线就不绿**(exit=%s, %s 项失败) —— 副本本身有问题 "
              "⇒ 后面每条变异的证据都不算数:\n%s"
              % (br.returncode, b_fail, (br.stdout + br.stderr)[-1500:]))
        return 1
    print("基线: 原样副本跑测试 —— 全绿 ✓ (下面每条变异才可信)\n")

    caught, missed, broken = [], [], []
    for i, (name, mutate) in enumerate(MUTATIONS):
        d = build_copy(root, i, mutate)
        r = _run_test(d)
        fails = len([ln for ln in r.stdout.splitlines()
                     if ln.strip().startswith("✗")])
        if r.returncode != 0 and fails == 0:
            # ⚠️ **红了但一个 ✗ 都没有** ⇒ 那是**崩了**(副本环境坏了),
            #   不是被断言咬住的 ⇒ 不算数。
            broken.append(name)
            print("  ✗ %s\n     → 红了, 但一个 ✗ 都没有 (exit=%s) —— "
                  "这是**崩了**, 不是被断言咬住的, 不算数:\n%s"
                  % (name, r.returncode, (r.stdout + r.stderr)[-800:]))
        elif r.returncode != 0:
            caught.append(name)
            print("  ✓ 被抓住: %s" % name)
            tail = [ln for ln in r.stdout.splitlines() if ln.startswith("    - ")]
            for ln in tail[:3]:
                print("      %s" % ln.strip())
        else:
            missed.append(name)
            print("  ✗ **没抓住**: %s  ← 测试太松了" % name)

    print("\n" + "=" * 60)
    print("变异 %d 条: 抓住 %d, 漏 %d, 崩了 %d"
          % (len(MUTATIONS), len(caught), len(missed), len(broken)))
    for m in missed:
        print("    – 漏了: %s" % m)
    for m in broken:
        print("    – 崩了(不算抓住): %s" % m)
    print("(副本都在 %s 下, 跑完不用清理)" % root)
    sys.exit(1 if (missed or broken) else 0)


if __name__ == "__main__":
    main()

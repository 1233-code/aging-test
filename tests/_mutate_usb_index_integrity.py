# 变异测试: 故意把「U 盘索引不许被清空」改坏, 看 tests/test_usb_index_integrity.py
# 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-16 复查出来的洞:
#   索引读不出来(坏字节)时**一律当空表** ⇒ 写回去时**整张索引被换掉**
#   ⇒ 工人几十轮的归档记录凭空消失, 而界面上一点动静都没有。
#   ⇒ 修法: 读不出来要**喊** → **改名隔离**(不删) → 容错捞回能认的行。
#
# ⚠️ **这些改动全部只发生在临时副本里** —— 仓库里的文件一个字都不动。
#   副本跑完就扔, 不用还原。
#
# 跑法: .venv/bin/python tests/_mutate_usb_index_integrity.py
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tests._tmp import mkdtemp                       # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")

# 每个变异: (文件, from, to, 说明)
MUTATIONS = [
    # ── ① 病根本身: 读不出来当「空表」 ──
    (
        "server/usb_export.py",
        "    except (OSError, UnicodeDecodeError, csv.Error) as e:\n"
        "        raise IndexUnreadable(str(e))\n",
        "    except (OSError, UnicodeDecodeError, csv.Error):\n"
        "        return []\n",
        "索引读不出来时又**当空表**"
        "(⇒ 这一写就把整张索引换掉了 ⇒ 工人几十轮的归档记录凭空消失)",
    ),
    # ── ② 隔离件被删掉(而不是改名) ──
    (
        "server/usb_export.py",
        "    try:\n"
        "        os.replace(path, dest)\n"
        "    except OSError:\n"
        "        return \"\"\n",
        "    try:\n"
        "        os.unlink(path)\n"
        "    except OSError:\n"
        "        return \"\"\n",
        "坏索引被**删掉**(而不是改名隔离)"
        "(⇒ 人工再也捞不回来那几十轮的记录)",
    ),
    # ── ③ 容错捞行这一步被去掉 ──
    (
        "server/usb_export.py",
        "        salvaged = _read_index_tolerant(path)\n",
        "        salvaged = []\n",
        "坏索引**不捞行**了"
        "(⇒ 隔离之后新索引里一行都没有 ⇒ 归档等于清零)",
    ),
    # ⚠️ **没有**「隔离失败时照样写」这个变异 —— 因为它在现实中**不成立**:
    #   隔离靠的是 os.replace(改目录里的名), 写新索引也是 os.replace(同一个
    #   目录) ⇒ 隔离失败(目录只读)⇒ 写索引**同样失败** ⇒ 原索引反正动不了。
    #   ⇒ 那个 if 只是兜底, 不是行为差别 ⇒ 拿它当变异点等于自己骗自己。
    # ── ⑤ 容错捞行时, 坏掉的那行没被剔掉 ──
    (
        "server/usb_export.py",
        '        if "�" in joined:      # 替换字符 ⇒ 这行里有坏字节 ⇒ 丢\n'
        "            continue\n",
        "",
        "容错捞行时**坏掉的那行没被剔掉**"
        "(⇒ 带着坏字节的行被写回索引 ⇒ 索引里混进乱码行)",
    ),
]


def build_copy(dst, rel, new_text):
    """把 server/ + 测试文件复制到 dst, 被变异的那个写成变异后的内容。

    每个文件**只写一次** —— 被变异的那个根本不复制进来, 直接写变异后的
    内容。全程不覆写任何已存在的文件, 所以跑完不需要还原。
    """
    src = os.path.join(REPO, "server")
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        relroot = os.path.relpath(root, src)
        outroot = os.path.join(dst, "server", relroot)
        os.makedirs(outroot, exist_ok=True)
        for fn in files:
            relfile = os.path.normpath(os.path.join(relroot, fn))
            if os.path.join("server", relfile) == rel:
                continue          # 这个下面单独写
            shutil.copy2(os.path.join(root, fn), os.path.join(outroot, fn))

    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    for fn in ("test_usb_index_integrity.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", fn),
                     os.path.join(dst, "tests", fn))
    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def main():
    root = mkdtemp(prefix="mut_usb_index_")
    print(f"副本都在 {root} 下面\n")

    bad = 0
    for i, (rel, frm, to, desc) in enumerate(MUTATIONS):
        srcp = os.path.join(REPO, rel)
        with open(srcp, encoding="utf-8") as f:
            orig = f.read()
        if frm not in orig:
            print(f"\n✗ {desc}\n   → 变异点没找到(源文件变了?): {frm[:60]!r}")
            bad += 1
            continue
        if orig.count(frm) != 1:
            print(f"\n✗ {desc}\n   → 变异点**不唯一**({orig.count(frm)} 处) "
                  f"⇒ 证据不成立: {frm[:60]!r}")
            bad += 1
            continue

        work = os.path.join(root, f"m{i:02d}")
        os.makedirs(work, exist_ok=True)
        build_copy(work, rel, orig.replace(frm, to))

        env = dict(os.environ)
        env["PYTHONPATH"] = work
        proc = subprocess.run(
            [PY, "-m", "tests.test_usb_index_integrity"],
            cwd=work, env=env, capture_output=True, text=True, timeout=300,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        fails = out.count("✗")
        if proc.returncode != 0 and fails == 0:
            print(f"\n✗ {desc}\n   → 红了, 但一个 ✗ 都没有 (exit={proc.returncode}) —— "
                  f"这是**崩了**, 不是被断言咬住的, 不算数:\n{out[-800:]}")
            bad += 1
        elif proc.returncode != 0:
            print(f"\n✓ {desc}\n   → 测试变红 (exit={proc.returncode}, "
                  f"{fails} 项失败) —— 咬得动")
        else:
            print(f"\n✗ {desc}\n   → 测试还是绿的! 这个变异没被守住")
            bad += 1

    print("\n" + ("全部变异都被抓住了 ✓" if bad == 0
                  else f"有 {bad} 个变异没被抓住 ✗"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

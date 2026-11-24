# 变异测试: 故意把「清单可不可信」的判据改坏, 看 tests/test_postrm_manifest_trust.py
# 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-16 复查出来的洞:
#   purge 时 postrm 拿 root 权限按清单删系统文件 ⇒ 清单是「让 root 删什么」
#   的指令单 ⇒ 清单(和它所在的目录)工人改得了 = 洞。
#   原来那道判据是**按字符位切**的, 而 `stat -c %a` 不补零
#   ⇒ 权限 0002(其他人可写)打成 "2" ⇒ 切出空串 ⇒ 判成「可信」⇒ 漏判。
#
# ⚠️ **这些改动全部只发生在临时副本里** —— 仓库里的文件一个字都不动。
#   副本跑完就扔, 不用还原。
#
# 跑法: .venv/bin/python tests/_mutate_postrm_manifest_trust.py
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
    # ── ① 权限判据: 退回「按字符位切」(本洞的病根) ──
    (
        "deb/postrm",
        "    perm=$((8#$m))                   # 八进制解析(\"2\"⇒2, \"002\"⇒2, \"4755\"⇒2541)\n"
        "    [ $((perm & 0022)) -ne 0 ] && return 0\n",
        "    g=\"$(printf '%s' \"$m\" | cut -c2)\"\n"
        "    o=\"$(printf '%s' \"$m\" | cut -c3)\"\n"
        "    case \"$g\" in [2367]) return 0;; esac\n"
        "    case \"$o\" in [2367]) return 0;; esac\n",
        "权限判据退回「按字符位切」"
        "(⇒ `stat -c %a` 不补零 ⇒ 0002/0006/0007 这种「其他人可写」"
        "的清单被判成可信 ⇒ 工人改清单就能指挥 root 删系统文件)",
    ),
    # ── ② 权限判据: 只看「其他人可写」, 忘了「组可写」 ──
    (
        "deb/postrm",
        "    [ $((perm & 0022)) -ne 0 ] && return 0\n",
        "    [ $((perm & 0002)) -ne 0 ] && return 0\n",
        "权限判据只看「其他人可写」, 忘了「组可写」"
        "(⇒ 组里任何人都能改清单 ⇒ 一样是洞)",
    ),
    # ── ③ 权限判据: 「读不出来 / 看不懂」当可信 ──
    (
        "deb/postrm",
        "    [ -n \"$m\" ] || return 0          # 读不到 ⇒ 当作**不可信**\n",
        "    [ -n \"$m\" ] || return 1          # 读不到 ⇒ 当作**可信**(错)\n",
        "读不出权限时当成可信"
        "(⇒ 判据失效时「宁可不删」变成「照删」)",
    ),
    (
        "deb/postrm",
        "    case \"$m\" in *[!0-7]*) return 0;; esac   # 看不懂 ⇒ 当作**不可信**\n",
        "    case \"$m\" in *[!0-7]*) return 1;; esac\n",
        "看不懂权限时当成可信",
    ),
    # ── ④ DESTDIR: 不认假根里那份清单 ──
    (
        "deb/postrm",
        "if [ -n \"$DESTDIR\" ] && [ -f \"$DESTDIR$FILES_FILE\" ]; then\n"
        "    FILES_FILE=\"$DESTDIR$FILES_FILE\"\n"
        "fi\n",
        "",
        "沙箱里(DESTDIR 非空)不认假根里那份清单"
        "(⇒ 收尾把**真机上**那份清单删了, 假根里那份留着)",
    ),
]


def build_copy(dst, rel, new_text):
    """把 deb/postrm + 测试文件复制到 dst, 被变异的那个写成变异后的内容。

    每个文件**只写一次** —— 被变异的那个根本不复制进来, 直接写变异后的
    内容。全程不覆写任何已存在的文件, 所以跑完不需要还原。
    """
    os.makedirs(os.path.join(dst, "deb"), exist_ok=True)
    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    shutil.copy2(os.path.join(REPO, "deb", "postrm"),
                 os.path.join(dst, "deb", "postrm"))
    for fn in ("test_postrm_manifest_trust.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", fn),
                     os.path.join(dst, "tests", fn))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def main():
    root = mkdtemp(prefix="mut_postrm_trust_")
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
            [PY, "-m", "tests.test_postrm_manifest_trust"],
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

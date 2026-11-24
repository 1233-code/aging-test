"""回归测试: purge 时**清单可不可信**的判据不许漏判(2026-11-16 复查出来的洞)。

病根: `deb/postrm` 拿 **root 权限** 按清单里的路径 `rm` 系统文件
    ⇒ 清单就是「让 root 删什么」的指令单 ⇒ 清单要是**工人改得了**,
      等于让工人指挥 root 删 /usr/bin 下的任意文件(自己算一份 sha256 写进去就行)。

    所以有一道判据: **清单(和它所在的目录)组/其他人不可写** 才认。

原来那道判据的实现是**按字符位切**的:
    g="$(printf '%s' "$m" | cut -c2)"      # 第 2 位 = 组
    o="$(printf '%s' "$m" | cut -c3)"      # 第 3 位 = 其他人
而 `stat -c %a` 是**不补零**的 ⇒ 权限 0002(其他人可写)打成 "2"
    ⇒ cut -c2 / cut -c3 都切出**空串** ⇒ 判定落到「没写位」
    ⇒ 一份**工人改得了**的清单被判成「可信」⇒ 洞。

⚠️ 这里测两件事:
  ① **按位判据本身**: 直接把 postrm 里那个函数抠出来真跑一遍
     (`stat -c %a` 的各种真实输出: "2" / "22" / "644" / "4755" …),
     免得「构造不出那个权限的文件」就放过这个洞;
  ② **端到端**: 拿真 postrm 在假根沙箱里跑一遍 ——
     组可写的清单 ⇒ 一个文件都不删; 正常的清单 ⇒ 该删的删(别把自愈路径改坏)。

跑法: .venv/bin/python -m tests.test_postrm_manifest_trust
"""
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
POSTRM = REPO / "deb" / "postrm"

FAIL = []
CHECKS = 0


def check(cond, msg, detail=""):
    global CHECKS
    CHECKS += 1
    if cond:
        print(f"  ✓ {msg}")
    else:
        print(f"  ✗ {msg}" + (f"\n      {detail}" if detail else ""))
        FAIL.append(msg)


def section(title):
    print(f"\n== {title} ==")


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return f"sha256sum:{h.hexdigest()}"


# ─────────────────── 伪造的 dpkg-query(状态库) ───────────────────

FAKE_DPKG_QUERY = r"""#!/bin/bash
pkg=""
for a in "$@"; do pkg="$a"; done
case "$pkg" in
    dpkg|coreutils|libc6) echo "install ok installed"; exit 0 ;;
esac
echo "dpkg-query: no packages found matching $pkg" >&2
exit 1
"""


def make_env(tmp: Path) -> dict:
    bindir = tmp / "bin"
    bindir.mkdir(exist_ok=True)
    q = bindir / "dpkg-query"
    q.write_text(FAKE_DPKG_QUERY, encoding="utf-8")
    q.chmod(0o755)
    return {"PATH": f"{bindir}:{os.environ.get('PATH', '/usr/bin:/bin')}"}


def run_postrm(tmp: Path, env_extra: dict, files_file: Path) -> str:
    env = dict(os.environ)
    env.update(env_extra)
    env["DESTDIR"] = str(tmp / "root")
    env["AGING_TEST_FILES_FILE"] = str(files_file)
    env["AGING_TEST_DATA_DIR"] = str(tmp / "root" / "var" / "lib" / "aging-test")
    r = subprocess.run(["bash", str(POSTRM), "purge"],
                       capture_output=True, text=True, timeout=120, env=env)
    return r.stdout + r.stderr


# ─────────────────── ① 按位判据本身 ───────────────────

#: (stat -c %a 的真实输出, 这一组权限该不该判成「工人改得了」)
MODE_TABLE = [
    ("2", True, "0002(其他人可写) —— %a 打成 '2', 旧写法切成空串 ⇒ 漏判"),
    ("6", True, "0006(其他人读写) —— 同上"),
    ("7", True, "0007(其他人读写执行) —— 同上"),
    ("22", True, "0022(组可写+其他人可写)"),
    ("20", True, "0020(组可写)"),
    ("002", True, "带前导零的写法"),
    ("640", False, "0640(组只有读) ⇒ 改不了 ⇒ 可信"),
    ("644", False, "0644(只有属主可写) ⇒ 可信"),
    ("600", False, "0600(只有属主可写) ⇒ 可信"),
    ("755", False, "0755 ⇒ 可信"),
    ("4755", False, "setuid 文件 ⇒ 前导 4 不该被当成组权限"),
    ("2755", False, "setgid 文件 ⇒ 同上"),
    ("4", False, "0004(其他人只读) ⇒ 改不了 ⇒ 可信"),
    ("", True, "读不出来 ⇒ 不可信"),
    ("zz", True, "看不懂 ⇒ 不可信"),
]


def _extract_helper() -> str:
    """把 postrm 里那个函数抠出来(不执行整个 postrm —— 它会真删东西)。"""
    src = POSTRM.read_text(encoding="utf-8")
    i = src.index("_mode_group_other_writable() {")
    j = src.index("\n}\n", i) + len("\n}\n")
    return src[i:j]


def mode_section():
    section("① 权限判据: 「组/其他人可写」得认得出各种 stat 输出")
    helper = _extract_helper()
    with tempfile.TemporaryDirectory(prefix="aging-mode-") as td:
        script = Path(td) / "h.sh"
        # ⚠️ 得**真去调**那个函数 —— 只把定义写进去的话, 脚本退出码永远是 0,
        #    「什么权限都判成可写」也会看着像对(这个坑踩过一次)。
        script.write_text(
            "#!/bin/bash\n" + helper + "\n_mode_group_other_writable \"$1\"\n",
            encoding="utf-8")
        for mode, want_writable, why in MODE_TABLE:
            p = subprocess.run(["bash", str(script), mode],
                               capture_output=True, text=True, timeout=30)
            # 约定: 返回 0 = 「可写」(不可信), 返回 1 = 「不可写」(可信)
            got_writable = (p.returncode == 0)
            check(got_writable == want_writable,
                  "权限 %-5r ⇒ %s" % (mode, "判成工人改得了" if want_writable
                                      else "判成可信"),
                  f"{why}\n      返回码 {p.returncode} (期望可写={want_writable})")

    # 静态: 不能再用「按字符位切」那套(它就是本洞的病根)
    check("cut -c" not in helper,
          "postrm 里不再有「按字符位切权限」的写法",
          "cut -c2/cut -c3 ⇒ stat -c %a 不补零 ⇒ 单位数权限被漏判")
    check("8#" in helper and "0022" in helper,
          "postrm 改成**按位算**(八进制解析 + & 0022)",
          helper[:600])


# ─────────────────── ② 端到端 ───────────────────

def build_case(tmp: Path, manifest_mode: int, man_dir_mode=None):
    """摆一个假根: 一个「我们铺的工具文件」+ 一份清单。"""
    root = tmp / "root"
    (root / "usr" / "bin").mkdir(parents=True, exist_ok=True)
    man_dir = tmp / "man"
    man_dir.mkdir(exist_ok=True)
    # ⚠️ **这台机的 umask 是 002** ⇒ mkdir 落成 775(组可写) ⇒ 清单所在目录
    #    会被判「不可信」⇒ 那是另一个用例的事, 这里显式摆成 755。
    os.chmod(man_dir, 0o755)
    tool = root / "usr" / "bin" / "tool-ours"
    tool.write_text("our-bytes\n", encoding="utf-8")
    files_file = man_dir / ".installed-tools.files"
    files_file.write_text(
        "pkg-ours\t%s\t/usr/bin/tool-ours\n" % sha256_of(tool),
        encoding="utf-8")
    files_file.chmod(manifest_mode)
    if man_dir_mode is not None:
        os.chmod(man_dir, man_dir_mode)
    return files_file, tool


def e2e_section():
    section("② 端到端: 清单不可信 ⇒ 一个文件都不删")

    # ②-A 组可写的清单 ⇒ 不删
    with tempfile.TemporaryDirectory(prefix="aging-postrm-trust-") as td:
        tmp = Path(td)
        env = make_env(tmp)
        files_file, tool = build_case(tmp, 0o644)
        os.chmod(files_file, 0o664)     # 组可写
        out = run_postrm(tmp, env, files_file)
        check(tool.exists(),
              "清单**组可写** ⇒ 工具文件**没被删**(工人能改清单就能指挥 root)",
              out[-400:])
        check("不可信" in out, "而且如实报了出来", out[-400:])

    # ②-B 清单所在目录组可写 ⇒ 不删
    with tempfile.TemporaryDirectory(prefix="aging-postrm-trust-") as td:
        tmp = Path(td)
        env = make_env(tmp)
        files_file, tool = build_case(tmp, 0o644, man_dir_mode=0o775)
        out = run_postrm(tmp, env, files_file)
        check(tool.exists(),
              "清单所在**目录**组可写 ⇒ 工具文件**没被删**"
              "(否则工人能把整个目录换掉)",
              out[-400:])
        check("不可信" in out, "而且如实报了出来", out[-400:])

    # ②-C 正常的清单 ⇒ 该删的**必须删掉**(别把自愈路径改坏)
    with tempfile.TemporaryDirectory(prefix="aging-postrm-trust-") as td:
        tmp = Path(td)
        env = make_env(tmp)
        files_file, tool = build_case(tmp, 0o644)
        out = run_postrm(tmp, env, files_file)
        check(not tool.exists(),
              "清单可信(0644) ⇒ 我们铺的工具文件**被删掉了**",
              out[-400:])
        check("不可信" not in out, "而且没有误报「不可信」", out[-400:])

    # ②-D 沙箱里(DESTDIR 非空): 认**假根里**那份清单, 别去动真机上那份
    with tempfile.TemporaryDirectory(prefix="aging-postrm-trust-") as td:
        tmp = Path(td)
        env = make_env(tmp)
        root = tmp / "root"
        # 假根里的清单(该被用的那份)
        # 真机路径上那份(在沙箱里就是 tmp/hostman —— 不该被动)
        host_dir = tmp / "hostman"
        host_dir.mkdir(exist_ok=True)
        os.chmod(host_dir, 0o755)
        tool = root / "usr" / "bin" / "tool-ours"
        tool.parent.mkdir(parents=True, exist_ok=True)
        tool.write_text("our-bytes\n", encoding="utf-8")
        line = "pkg-ours\t%s\t/usr/bin/tool-ours\n" % sha256_of(tool)
        host_decoy = host_dir / ".installed-tools.files"
        host_decoy.write_text(line, encoding="utf-8")
        host_decoy.chmod(0o644)
        # ⚠️ 假根里那份 = **DESTDIR + 清单路径**(打包惯例: 前缀 + 绝对路径)
        staged = Path(str(root) + str(host_decoy))
        staged.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(staged.parent, 0o755)
        staged.write_text(line, encoding="utf-8")
        staged.chmod(0o644)

        out = run_postrm(tmp, env, host_decoy)
        check(not staged.exists(),
              "沙箱里删的是**假根里**那份清单(收尾要收拾干净)",
              out[-400:])
        check(host_decoy.exists(),
              "**真机上那份没被动**(别去删不属于这次安装的清单)",
              out[-400:])
        check(not tool.exists(),
              "工具文件被删掉了(判据没被上面那条改坏)", out[-400:])


def main():
    mode_section()
    e2e_section()
    print("\n" + "─" * 60)
    if FAIL:
        print(f"✗ {len(FAIL)} 项失败 / 共 {CHECKS + len(FAIL)} 项")
        for f in FAIL:
            print("   · " + f)
        return 1
    print(f"✓ 全部通过 ({CHECKS} 项)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

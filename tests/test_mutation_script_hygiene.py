"""回归测试: 变异脚本**自己**别坏 —— 证据链不能是空的(2026-11-11 查出来的)。

起因:
    2026-11-11 的一轮审查里, 对**全部 45 个**变异脚本做了「恒等变异探针」
    (把变异改成「原样替换成原样」= 逻辑零变化), 结果有两个脚本报了
    「咬得动」⇒ 它们的判据**根本不成立**:

      * `tests/_mutate_merge.py`: 副本只拷了 `server/` + `config.yaml` +
        `tests/test_history_retest_merge.py`, **没拷 `tests/_tmp.py`** ——
        而那个测试第 51 行 `from tests._tmp import mkdtemp` ⇒ 副本**一启动就
        ModuleNotFoundError** ⇒ **基线本来就是红的** ⇒ 26 条变异不管改对改错
        都报「咬得动」⇒ 声称「全部被抓住」的证据**一条都不成立**。
      * `tests/_mutate_hdmi_replug.py`: 副本**没拷 `config.yaml`** —— 测试
        第 546 行要读它 ⇒ 基线在第 20 节就崩 ⇒ 同上, 判据被一个**无关崩溃**
        满足。

    两处的病根是同一个: **副本少拷了测试要用的东西**, 而判据又只看
    「退出码非 0」⇒ 基线一红, 证据全空。

这个测试防的是**同一类**毛病再犯(静态查, 不跑变异, 所以很快):

  ① **依赖齐不齐**: 副本里被复制的测试文件, 它 `from tests.X import` 的
     东西 ⇒ 变异脚本也得复制 `X.py`; 它要读 `config.yaml` ⇒ 变异脚本也得
     复制 `config.yaml`。
  ② **判据硬不硬**: 脚本要数「✗」的 ⇒ 必须带「红了但一个 ✗ 都没有 ⇒
     那是**崩了**, 不算数」这道守卫(JS 侧一直有, Python 侧以前漏抄)。

跑法: .venv/bin/python -m tests.test_mutation_script_hygiene
"""
import ast
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = os.path.join(REPO, "tests")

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


def mutation_scripts():
    out = []
    for fn in sorted(os.listdir(TESTS)):
        if fn.startswith("_mutate_") and fn.endswith(".py"):
            out.append(os.path.join(TESTS, fn))
    return out


def mutation_scripts_js():
    """JS 侧的变异脚本 —— **别忘了它们**(2026-11-16 复查补上)。

    病根: 这一份看护原来只扫 `.py` ⇒ JS 的 11 个变异脚本**从来没被看过**
    ⇒ 「副本少拷了测试要用的文件」「数 ✗ 的没有『崩了不算数』守卫」
    这两类毛病在 JS 侧可以随便犯。
    """
    out = []
    for fn in sorted(os.listdir(TESTS)):
        if fn.startswith("_mutate_") and fn.endswith(".js"):
            out.append(os.path.join(TESTS, fn))
    return out


def js_test_static_files(test_path):
    """这个 JS 测试要从 static/ 里读哪些文件。

    看两处: ① 测试自己 `path.join(STATIC_DIR, 'xxx')` 点名的;
            ② 脚手架/测试的默认(app.js / index.html / style.css)。
    ⇒ **只有当变异脚本把那个环境变量指向副本时**, 副本里才必须有它 ——
       否则测试读的是仓库里那份(static/ 才是产线在跑的那份, 不许动)。
    """
    with open(test_path, encoding="utf-8") as f:
        src = f.read()
    need = set()
    for m in re.finditer(r"STATIC_DIR\s*,\s*['\"]([^'\"]+)['\"]", src):
        need.add(m.group(1))
    return sorted(need)


def js_required_copies(mut_src, test_src):
    """这个变异脚本的副本里**必须**有哪些 static/ 文件。

    判据: 脚本把哪个环境变量指向了副本, 测试就会从副本里读什么。
      · AGING_STATIC_DIR 指向副本 ⇒ 测试默认的 AGING_APP_JS = 副本/app.js,
        index.html 也从副本读 ⇒ app.js + index.html 都得在;
      · 只把 AGING_INDEX_HTML 指向副本 ⇒ 只要 index.html;
      · 只把 AGING_APP_JS 指向副本 ⇒ 只要 app.js。
    """
    need = set()
    redirs_static = "AGING_STATIC_DIR" in mut_src
    if redirs_static:
        need |= {"app.js", "index.html"}
    if "AGING_INDEX_HTML" in mut_src and not redirs_static:
        need.add("index.html")
    if "AGING_APP_JS" in mut_src and not redirs_static:
        need.add("app.js")
    # 测试自己点名要读的(它从 STATIC_DIR 读的那些)
    for m in re.finditer(r"STATIC_DIR\s*,\s*['\"]([^'\"]+)['\"]", test_src):
        if redirs_static:
            need.add(m.group(1))
    return sorted(need)


def copied_test_files(src):
    """脚本源码里提到的测试文件名(它复制到副本里的那些)。"""
    return sorted(set(re.findall(r"test_[A-Za-z0-9_]+\.py", src)))


def runs_in_copy(src):
    """这个脚本是不是**在副本里**跑测试(cwd 不是仓库本身)。

    只在副本里跑的脚本才需要把测试的依赖一起拷过去 —— 在仓库里跑的
    (cwd=REPO) 依赖自然在, 不用管。
    """
    for m in re.finditer(r"cwd\s*=\s*([A-Za-z_][A-Za-z0-9_]*)", src):
        if m.group(1) != "REPO":
            return True
    return False


def reads_repo_config_yaml(path):
    """这个测试是不是**从自己所在目录**(仓库根)读 config.yaml。

    只认「读仓库那份」—— 测试自己在临时目录里**造**一份 config.yaml
    (造镜像目录那种)不算。
    """
    with open(path, encoding="utf-8") as f:
        src = f.read()
    for m in re.finditer(r"open\(\s*os\.path\.join\([^)]*\"config\.yaml\""
                         r"[^)]*\)", src):
        tail = src[m.end():m.end() + 12]
        if ", \"w\"" in tail or ", 'w'" in tail:
            continue        # 这是**写**, 不是读
        return True
    return False


def tests_modules_imported(path):
    """这个测试文件 `from tests.X import ...` 的 X(去掉 .py 的模块名)。"""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), filename=path)
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.module and node.module.startswith("tests."):
                mods.add(node.module.split(".", 1)[1])
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name.startswith("tests."):
                    mods.add(a.name.split(".", 1)[1])
    return mods


def main():
    scripts = mutation_scripts()
    section("【1】变异脚本的判据: 数 ✗ 的必须带「崩了不算数」这道守卫")
    for p in scripts:
        name = os.path.basename(p)
        with open(p, encoding="utf-8") as f:
            src = f.read()
        counts_fails = ("fails" in src)
        has_guard = ("fails == 0" in src) or ("崩了" in src)
        if counts_fails:
            check(has_guard,
                  "%s: 数 ✗ 的脚本带「崩了不算数」守卫" % name,
                  "少了这道守卫 ⇒ 基线一崩, 证据就空了")
        else:
            check(True, "%s: 不数 ✗ 的脚本(另说)" % name)

    section("【2】副本要带的依赖: 测试 import 的模块 + 它要读的 config.yaml")
    for p in scripts:
        name = os.path.basename(p)
        with open(p, encoding="utf-8") as f:
            src = f.read()
        if not runs_in_copy(src):
            continue      # 在仓库里跑 ⇒ 依赖本来就在
        for tf in copied_test_files(src):
            tp = os.path.join(TESTS, tf)
            if not os.path.exists(tp):
                continue
            for mod in sorted(tests_modules_imported(tp)):
                need = "%s.py" % mod
                check(need in src,
                      "%s: 副本带了 %s(测试 %s 要它)" % (name, need, tf),
                      "少了 ⇒ 副本一启动就 ImportError ⇒ 基线本来就是红的")
            if reads_repo_config_yaml(tp):
                check("config.yaml" in src,
                      "%s: 副本带了 config.yaml(测试 %s 要读它)" % (name, tf),
                      "少了 ⇒ 基线读文件时就崩 ⇒ 判据被无关崩溃满足")

    section("【3】JS 侧的变异脚本: 副本要带的文件 + 「崩了不算数」守卫")
    js_scripts = mutation_scripts_js()
    check(len(js_scripts) > 0,
          "找得到 JS 变异脚本 (%d 个)" % len(js_scripts))
    for p in js_scripts:
        name = os.path.basename(p)
        with open(p, encoding="utf-8") as f:
            src = f.read()

        # ① 数 ✗ 的必须带守卫 —— 少了它, 「崩了」会被当成「咬住了」
        counts_fails = "✗" in src and ("match(/✗" in src or "match(/✗" in src
                                       or "fails" in src)
        has_guard = ("fails === 0" in src) or ("崩了" in src)
        if counts_fails:
            check(has_guard,
                  "%s: 数 ✗ 的脚本带「崩了不算数」守卫" % name,
                  "少了这道守卫 ⇒ 基线一崩, 证据就空了")
        else:
            check(True, "%s: 不数 ✗ 的脚本(另说)" % name)

        # ② 副本里要带的 static/ 文件
        copies_whole_dir = ("readdirSync(SRC)" in src
                            or "readdirSync(src" in src)
        for tf in sorted(set(re.findall(r"test_[A-Za-z0-9_]+\.js", src))):
            tp = os.path.join(TESTS, tf)
            if not os.path.exists(tp):
                continue
            with open(tp, encoding="utf-8") as f:
                test_src = f.read()
            for fn in js_required_copies(src, test_src):
                check(copies_whole_dir or ("'%s'" % fn) in src
                      or ('"%s"' % fn) in src,
                      "%s: 副本带了 static/%s(测试 %s 要读它)" % (name, fn, tf),
                      "少了 ⇒ 基线一启动就找不到文件 ⇒ 判据被无关崩溃满足")

    print("\n" + "─" * 60)
    if FAILS:
        print("✗ %d 项失败 / 共 %d 项" % (len(FAILS), PASSES + len(FAILS)))
        for f in FAILS:
            print("   · " + f)
        sys.exit(1)
    print("✓ 全部通过 (%d 项)" % PASSES)


if __name__ == "__main__":
    main()

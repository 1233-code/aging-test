# 变异测试: 故意把 §7.7「断电维修 ⇒ 必须全测」改坏, 看
# tests/test_retest_gate.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-23 用户定的三条:
#   · **历史记录里的重测入口撤了** ⇒ 补测只在本轮结束之后能做;
#   · 补测**只补失败 / 出错 / 跳过 / 没跑到**的那几项;
#   · **断电 / 维修过 ⇒ 必须全测**(板子重启过 ⇒ 这一轮作废)。
#
# ⚠️ **锚点会过期**(2026-11-23 第二轮复核踩到过): `server/retest_gate.py`
#   被重写过一次, 旧锚点(`if rid and cur and rid != cur:`)**已经不存在了**
#   ⇒ 那几条变异**从来没被验过** ⇒ 脚本会报「变异点没找到」。
#   ⇒ 改完生产代码**必须重跑这个脚本**, 不能只看「跑完了没报错」。
#
# 做法: **每个变异单开一个全新目录**, 把本仓库自己的 server/ + config.yaml
# + 测试文件复制进去(源就是**这个仓库**, 不是任何外部下载的东西), 在**副本**
# 上做一处改动, 在副本目录里跑测试。
# 被改的那个文件是从头到尾**只写一次**(直接写变异后的内容), 别的文件原样
# 复制 —— 所以整个过程不覆写任何已存在的文件, 跑完也不用还原。
#
# ⚠️ 只在**副本**上改 —— 仓库里 server/ 是产线在跑的那份, 改坏了没人知道。
#
# 跑法: .venv/bin/python tests/_mutate_retest_gate.py
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")

GATE_TEST = "tests.test_retest_gate"

# 每个变异: (文件, from, to, 说明, 跑哪个测试)。
# from 必须在源文件里**恰好命中一次**, 否则算失败。
MUTATIONS = [
    # ── ① 纯函数: 开机 ID 变了 ⇒ 拦 ────────────────────────────────
    (
        "server/retest_gate.py",
        "    if rid != cur:\n",
        "    if False:\n",
        "闸门**永远不拦**(板子重启过也放行补测)⇒ 断电维修过的板子照样"
        "只补测失败项 ⇒ 报告会写成「全部通过」⇒ 放行一块状态未知的板子",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    if rid != cur:\n",
        "    if rid == cur:\n",
        "开机 ID **一样也拦**(同一个板子正常补测都被拒)⇒ 功能被打死",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    if not rid:\n"
        "        # 老记录 ⇒ 判不出「板子有没有重启过」⇒ **没有「环境没变」的证据**\n"
        "        # ⇒ 不许只补测几项(要重跑整轮)。\n"
        "        return {\n"
        '            "allowed": False,\n',
        "    if not rid:\n"
        "        # 老记录 ⇒ 判不出「板子有没有重启过」⇒ **没有「环境没变」的证据**\n"
        "        # ⇒ 不许只补测几项(要重跑整轮)。\n"
        "        return {\n"
        '            "allowed": True,\n',
        "**老记录也放行**(fail-closed 变 fail-open)⇒ 拿「上一轮过了的那几项」"
        "去凑「全部通过」⇒ 那些结论到底属不属于现在这台板子说不准",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    if not cur:\n"
        "        # 现在的开机 ID 读不到 ⇒ 基础设施的毛病 ⇒ 放行(码要跟「查过了没问题」\n"
        "        # 分开, 现场才好定位是哪种情况)。\n"
        "        return {\n"
        '            "allowed": True,\n',
        "    if not cur:\n"
        "        # 现在的开机 ID 读不到 ⇒ 基础设施的毛病 ⇒ 放行(码要跟「查过了没问题」\n"
        "        # 分开, 现场才好定位是哪种情况)。\n"
        "        return {\n"
        '            "allowed": False,\n',
        "现在的开机 ID 读不到 ⇒ **也拦**(fail-open 变 fail-closed)⇒ "
        "`/proc` 读不到就把工人堵在门外(板子其实好好的)",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        '    return {"allowed": True, "reason_code": REASON_ALLOWED, "reason": ""}',
        '    return {"allowed": True, "reason_code": REASON_BOOT_ID_UNREADABLE, '
        '"reason": ""}',
        "「真的允许补测」跟「开机 ID 读不到」用**同一个码** ⇒ 现场排障时"
        "分不清是「查过了没问题」还是「压根没查成」",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    if not run:\n"
        "        return {\n"
        '            "allowed": False,\n'
        '            "reason_code": REASON_NO_RUN,\n'
        '            "reason": "找不到这一轮的记录 —— 请重新跑一轮",\n'
        "        }\n"
        "    rid = run_boot_id(run)",
        "    if not run:\n"
        '        return {"allowed": True, "reason_code": "", "reason": ""}\n'
        "    rid = run_boot_id(run)",
        "根本没有这一轮也放行(界面上会给一个不存在的轮次开闸)",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    seen = {run_id}\n"
        "    cur = run\n"
        '    while cur.get("mini_of"):',
        "    seen = {run_id}\n"
        "    cur = run\n"
        "    while False:",
        "问重测轮时**不往上找根轮**⇒ 判的是重测轮自己(归档对象其实是根轮)",
        GATE_TEST,
    ),
    # ── ② 后端那道硬闸 ─────────────────────────────────────────────
    (
        "server/runner.py",
        '        if not gate.get("allowed"):\n'
        '            return {\n'
        '                "ok": False,\n'
        '                "error": gate.get("reason") or "这一轮现在不能只补测几项",',
        '        if False:\n'
        '            return {\n'
        '                "ok": False,\n'
        '                "error": gate.get("reason") or "这一轮现在不能只补测几项",',
        "**后端那道硬闸没了** ⇒ 断电维修过的板子照样能开重测轮 "
        "(界面只是藏了按钮, 接口照样放行)",
        GATE_TEST,
    ),
    (
        "server/runner.py",
        '                "reason_code": gate.get("reason_code") or "",\n'
        "                # ⚠️ **这个标志前端要用**: 它决定「总结页那个重测按钮」是\n"
        "                #   藏起来, 还是摆一句「请重跑整轮」。\n"
        '                "need_full_test": True,',
        '                "reason_code": gate.get("reason_code") or "",\n'
        "                # ⚠️ **这个标志前端要用**: 它决定「总结页那个重测按钮」是\n"
        "                #   藏起来, 还是摆一句「请重跑整轮」。\n"
        '                "need_full_test": False,',
        "回执里不带 need_full_test ⇒ 界面不知道要把按钮藏起来 "
        "(工人点下去只会看到一句没头没脑的「重测启动失败」)",
        GATE_TEST,
    ),
    (
        "server/runner.py",
        "        config = dict(config)\n"
        "        config[retest_gate.BOOT_ID_KEY] = retest_gate.current_boot_id()\n"
        "        self.run_config = config",
        "        config = dict(config)\n"
        "        self.run_config = config",
        "整轮**不记开机 ID** ⇒ 那一轮之后板子重启过也看不出来 ⇒ 闸门形同虚设",
        GATE_TEST,
    ),
    (
        "server/main.py",
        "    return await retest_gate.evaluate_run(run_id)",
        '    return {"allowed": True, "reason_code": "", "reason": ""}',
        "接口**永远说「能补测」** ⇒ 界面那个按钮一直摆着(后端那道硬闸还在, "
        "但工人要点一下才知道)",
        GATE_TEST,
    ),
    # ── 「补测只对当轮开放」(§7.7: 历史记录里的重测去掉) ──────────────
    (
        "server/runner.py",
        "        cur_gate = await retest_gate.is_current_round(root_id, db_cls=Database)\n"
        '        if not cur_gate.get("allowed"):',
        "        cur_gate = await retest_gate.is_current_round(root_id, db_cls=Database)\n"
        "        if not cur_gate:",
        "后端那道「补测只对**当轮**开放」的闸门没了 ⇒ **更早的轮次也能补测**"
        "⇒ 拿旧轮次里「过了」的那几项凑出「全部通过」",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    try:\n"
        "        if db_cls is None:\n"
        "            from . import db\n"
        "            db_cls = db.Database\n"
        "        latest = await db_cls.latest_root_run_id()\n"
        "    except Exception as e:\n"
        "        # ⚠️ **不静默**: 打印一行, 现场排障时知道「压根没查成」。\n"
        "        print(f\"[retest_gate] ⚠ 查「最近跑的那一轮」失败 ({e!r}) —— \"\n"
        "              f\"这一轮不能只补几项, 请重跑整轮(全测)\", flush=True)\n"
        "        return {\n"
        '            "allowed": False,',
        "    try:\n"
        "        if db_cls is None:\n"
        "            from . import db\n"
        "            db_cls = db.Database\n"
        "        latest = await db_cls.latest_root_run_id()\n"
        "    except Exception as e:\n"
        "        # ⚠️ **不静默**: 打印一行, 现场排障时知道「压根没查成」。\n"
        "        print(f\"[retest_gate] ⚠ 查「最近跑的那一轮」失败 ({e!r}) —— \"\n"
        "              f\"这一轮不能只补几项, 请重跑整轮(全测)\", flush=True)\n"
        "        return {\n"
        '            "allowed": True,',
        "「查不到当轮」也放行 ⇒ **更早的轮次也能补测** ⇒ 用户明确要求撤掉的"
        "「历史记录里面的重测」那条路又开了(库读不出来的时候)",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        '    if not cur_gate.get("allowed"):\n'
        "        return {\n"
        '            "allowed": False,\n'
        '            "reason_code": cur_gate.get("reason_code") or REASON_NOT_CURRENT_RUN,',
        "    if False:\n"
        "        return {\n"
        '            "allowed": False,\n'
        '            "reason_code": cur_gate.get("reason_code") or REASON_NOT_CURRENT_RUN,',
        "接口那一侧不查「是不是当轮」⇒ 界面照样摆着按钮(后端硬闸还在, "
        "但工人要点一下才知道)",
        GATE_TEST,
    ),
    # ── ③ 补测只补失败/未测项(后端自己核) ─────────────────────────
    (
        "server/retest_gate.py",
        "        if st in RETESTABLE_STATUSES:\n"
        "            out.add(name)",
        "        if st in RETESTABLE_STATUSES or st == \"passed\":\n"
        "            out.add(name)",
        "**已经 passed 的项也放进可补测清单** ⇒ 白跑一遍(还改父轮的结论)"
        "⇒ 违反用户原话「过了就不重测」",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    for name in plan:\n"
        "        if name not in seen:\n"
        "            out.add(name)",
        "    for name in plan:\n"
        "        if name not in seen:\n"
        "            pass",
        "**压根没测到的项(在计划里、没结果行)不许补测** ⇒ 用户原话里的"
        "「未测项目」补不上了(卡槽空的 / 网线没插的那些项永远补不了)",
        GATE_TEST,
    ),
    (
        "server/runner.py",
        "        runnable = [n for n in valid_names if n in retestable]",
        "        runnable = list(valid_names)",
        "后端**不核**「哪些项可以补测」⇒ 工人(或者拿 curl 的人)点名一个"
        "「已经过了」的项也照跑 ⇒ 父轮的结果/汇总被改",
        GATE_TEST,
    ),
    (
        "server/runner.py",
        "        not_retestable = [n for n in valid_names if n not in retestable]",
        "        not_retestable = []",
        "回执里**不报**「哪几项不许补测」⇒ 工人以为「我点了 3 项怎么只测了 1 项」",
        GATE_TEST,
    ),
    (
        "server/runner.py",
        "        if not runnable:\n",
        "        if False:\n",
        "「这一轮没有可以补测的项」那个拒答没了 ⇒ 只点名一个已经过了的项"
        "也能开跑(开出一轮什么都没跑的补测轮)",
        GATE_TEST,
    ),
    # ── ④ 整轮也归这道闸管(板子重启过 ⇒ 下一轮必须全测) ─────────────
    (
        "server/main.py",
        '    if not full_gate.get("allowed"):\n',
        "    if False:\n",
        "**整轮那道闸门没了** ⇒ 工人修完板子(断过电)后在配置页只勾 1 项就开跑 "
        "⇒ 这一轮判「通过」⇒ 修过的板子拿着「通过」被放行",
        GATE_TEST,
    ),
    (
        "server/main.py",
        '            "missing": full_gate.get("missing") or [],',
        '            "missing": [],',
        "回执里**不报少勾了哪几项** ⇒ 界面没法替工人把缺的项勾上 "
        "⇒ 工人得自己数、自己找、自己勾 ⇒ 勾漏了再点一次又被拦",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    if rid and rid == cur:\n"
        "        return ok",
        "    if False:\n"
        "        return ok",
        "整轮那道闸门里**「板子没重启过」就不拦**这条没了 ⇒ 平时想测几项"
        "测几项的正常用法**也被堵死**(产线直接停摆)",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "        required &= set(available_names)",
        "        required = required",
        "整轮那道闸门**不跟现在的注册表求交集** ⇒ 上一轮有个已经被删掉的项"
        "⇒ 那一项永远补不上来 ⇒ 每一轮都被拦住 ⇒ **产线直接停摆**",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    if _sn_known(prev_sn) and _sn_known(cur_sn) and prev_sn != cur_sn:\n"
        "        return ok",
        "    if False:\n"
        "        return ok",
        "**不认「上一轮是别的板子跑的」** ⇒ 一根盘流转过(盘上混着别的板子的"
        "记录)⇒ 别的板子那轮把这一轮卡住 ⇒ 产线停摆",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    return bool(s) and s not in (\"unknown\", \"none\", \"null\")",
        "    return bool(s)",
        "SN 的「读不到」判不出来(\"unknown\" 也当读到了)⇒ 两边都读不到时"
        "被当成「两台不同的板子」⇒ 判不出同一台就放行 ⇒ 放过修过的板子",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    missing = sorted(required - chosen)",
        "    missing = sorted(required & chosen)",
        "整轮那道闸门算「少勾了哪几项」时算反了 ⇒ 缺口算成交集 ⇒ "
        "永远算不出缺口 ⇒ 拦不住",
        GATE_TEST,
    ),
    # ── ⑤ 来源判据(GET 那个接口也得走) ─────────────────────────────
    (
        "server/main.py",
        '    _require_source(request, "allow_remote_test_control", True,\n'
        '                    "查询补测闸门", "allow_remote_test_control")',
        "    pass",
        "GET /api/test/retest-gate **不走来源判据** ⇒ 配置成"
        "「只许本机操作」时远程照样能问出「这一轮能不能补测」",
        GATE_TEST,
    ),
    # ── ⑥ 2026-11-24 第七轮复核: 「判不出来」的三种情形 + 口径对齐 ──────
    (
        "server/retest_gate.py",
        "    if not rid:\n"
        "        # 老记录 ⇒ 判不出重启过 ⇒ **没有「环境没变」的证据** ⇒ 拦。\n"
        "        return {\n"
        '            "allowed": False,\n'
        '            "reason_code": REASON_PREV_BOOT_ID_UNKNOWN,',
        "    if not rid:\n"
        "        # 老记录 ⇒ 判不出重启过 ⇒ **没有「环境没变」的证据** ⇒ 拦。\n"
        "        return {\n"
        '            "allowed": True,\n'
        '            "reason_code": REASON_PREV_BOOT_ID_UNKNOWN,',
        "整轮那道闸门里**老记录也放行**(fail-closed 变 fail-open)⇒ 升级后第一段"
        "时间(库里最后一轮就是老记录)这道闸形同虚设 ⇒ 工人修完板子只勾 1 项"
        "就能拿「通过」放行",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    if not cur:\n"
        '        return {**_allowed(REASON_BOOT_ID_UNREADABLE), "missing": []}',
        "    if not cur:\n"
        '        return {"allowed": False, "reason_code": REASON_BOARD_REBOOTED,\n'
        '                "reason": "", "missing": []}',
        "整轮那道闸门里「现在的开机 ID 读不到 ⇒ 不拦」改成拦 ⇒ `/proc` 读不到"
        "就把工人堵在门外(板子其实好好的)⇒ 产线停摆",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        '        print(f"[retest_gate] ⚠ 整轮闸门读库失败 ({e!r}) —— "\n'
        '              f"这一轮**没查**「要不要全测」(放行)", flush=True)\n'
        '        return {**_allowed(REASON_GATE_DB_UNREADABLE), "missing": []}',
        '        print(f"[retest_gate] ⚠ 整轮闸门读库失败 ({e!r}) —— "\n'
        '              f"这一轮**没查**「要不要全测」(放行)", flush=True)\n'
        '        return {**_allowed(REASON_ALLOWED), "missing": []}',
        "整轮闸门读库失败时, 码跟「查过了没问题」**用同一个** ⇒ 现场排障时"
        "分不清是「查过了没问题」还是「压根没查成」(静默放行)",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    # ⚠️ 「实际跑过的」也算(跟 db.py 一样) —— 详见上面的说明。\n"
        '    for r in (run or {}).get("results") or []:\n'
        '        name = (r or {}).get("test_name")\n'
        "        if name:\n"
        "            out.add(name)",
        "    # ⚠️ 「实际跑过的」也算(跟 db.py 一样) —— 详见上面的说明。\n"
        '    for r in (run or {}).get("results") or []:\n'
        '        name = (r or {}).get("test_name")\n'
        "        if name:\n"
        "            pass",
        "「全测」的基准里**漏掉「实际跑过、但配置里没有 enabled 键」的项**"
        "⇒ 断电之后那一项不必重测 ⇒ 沿用修之前的结论 ⇒ 「必须全测」漏一项",
        GATE_TEST,
    ),
    (
        "server/retest_gate.py",
        "    if latest is None:\n"
        "        # 库里一条记录都没有 ⇒ 没有「更早的轮次」这回事 ⇒ 不拦。\n"
        "        return _allowed()",
        "    if latest is None:\n"
        "        # 库里一条记录都没有 ⇒ 没有「更早的轮次」这回事 ⇒ 不拦。\n"
        '        return {"allowed": False, "reason_code": REASON_NOT_CURRENT_RUN,\n'
        '                "reason": REASON_NOT_CURRENT_RUN_TEXT}',
        "「库里一条记录都没有」(第一次跑)也拦 ⇒ 新板子第一次开机就开不了跑",
        GATE_TEST,
    ),
    (
        "server/runner.py",
        "        except Exception as e:\n"
        '            print(f"[runner] ⚠ 补测闸门判不了 ({e!r}) —— "\n'
        '                  f"这一轮不能只补几项, 请重跑整轮(全测)", flush=True)\n'
        "            return {",
        "        except Exception as e:\n"
        "            raise\n"
        "            return {",
        "闸门自己炸了 ⇒ **往上抛**(HTTP 500)⇒ 界面上只有一句"
        "「启动失败 (HTTP 500)」⇒ 工人不知道是闸门判的, 日志里也没线索",
        GATE_TEST,
    ),
]


def build_copy(dst, rel, new_text):
    """把仓库复制到 dst, 只有一个文件(retest_gate 那个)被换成变异后的内容。"""
    src = os.path.join(REPO, "server")
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        relroot = os.path.relpath(root, src)
        outroot = (os.path.join(dst, "server") if relroot == "."
                   else os.path.join(dst, "server", relroot))
        os.makedirs(outroot, exist_ok=True)
        for fn in files:
            relfile = os.path.normpath(os.path.join(relroot, fn))
            if relfile == rel:
                continue          # 这个下面单独写
            shutil.copy2(os.path.join(root, fn), os.path.join(outroot, fn))

    shutil.copy2(os.path.join(REPO, "config.yaml"),
                 os.path.join(dst, "config.yaml"))
    # ⚠️ **static/ 也要复制** —— `server/main.py` 在 import 时就把 static/
    #   挂上(StaticFiles)⇒ 副本里没有这个目录 ⇒ import 就炸 ⇒
    #   「红了但一个 ✗ 都没有」⇒ 证据是空的。
    shutil.copytree(os.path.join(REPO, "static"),
                    os.path.join(dst, "static"),
                    ignore=shutil.ignore_patterns("__pycache__"))
    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    # ⚠️ **测试依赖的模块也得复制** —— 少复制一个(比如 _tmp.py)⇒ 副本里
    #   导入就炸 ⇒ 「红了但一个 ✗ 都没有」⇒ 证据是空的。
    for t in ("test_retest_gate.py", "_tmp.py"):
        shutil.copy2(os.path.join(REPO, "tests", t),
                     os.path.join(dst, "tests", t))

    outp = os.path.join(dst, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, "w", encoding="utf-8") as f:
        f.write(new_text)


def run_one(work, test_mod):
    env = dict(os.environ)
    env["PYTHONPATH"] = work
    proc = subprocess.run(
        [PY, "-m", test_mod],
        cwd=work, env=env, capture_output=True, text=True, timeout=300,
    )
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def main():
    root = tempfile.mkdtemp(prefix="mut_retest_gate_")
    print(f"副本都在 {root} 下面\n")

    bad = 0

    # ⚠️ **先跑一遍「原样」的副本** —— 基线必须**全绿**, 否则后面每一条
    #   变异报「咬得动」都可能是**副本本身就红**(缺文件/基线坏了)⇒ 证据全空。
    #   (2026-11-23 复核提出来的洞: 以前这条自检没有, 基线绿是人肉验的。)
    base = os.path.join(root, "baseline")
    os.makedirs(base, exist_ok=True)
    build_copy(base, "server/retest_gate.py",
               open(os.path.join(REPO, "server", "retest_gate.py"),
                    encoding="utf-8").read())
    bcode, bout = run_one(base, GATE_TEST)
    bfails = bout.count("✗")
    if bcode != 0 or bfails:
        print(f"\n✗ **基线就不绿**(exit={bcode}, {bfails} 项失败) —— "
              f"副本本身有问题 ⇒ 后面每一条变异的证据都不算数:\n{bout[-1500:]}")
        return 1
    print("基线: 原样副本跑测试 —— 全绿 ✓ (下面每条变异才可信)\n")

    for i, (rel, frm, to, desc, test_mod) in enumerate(MUTATIONS):
        srcp = os.path.join(REPO, rel)
        with open(srcp, encoding="utf-8") as f:
            orig = f.read()
        if frm not in orig:
            print(f"\n✗ {desc}\n   → 变异点没找到(源文件变了?): {frm[:60]!r}")
            bad += 1
            continue
        if orig.count(frm) != 1:
            print(f"\n✗ {desc}\n   → 变异点在源文件里出现 {orig.count(frm)} 次, "
                  f"不唯一 —— 这个变异脚本自己写错了")
            bad += 1
            continue

        work = os.path.join(root, f"m{i:02d}")
        os.makedirs(work, exist_ok=True)
        build_copy(work, rel, orig.replace(frm, to))

        code, out = run_one(work, test_mod)
        fails = out.count("✗")
        if code != 0 and fails == 0:
            # ⚠️ **红了但一个 ✗ 都没有** —— 那多半不是断言把它咬住的, 而是
            #   测试自己崩了(语法错/导入错/异常)。这不算「咬得动」。
            print(f"\n✗ {desc}\n   → 红了, 但一个 ✗ 都没有 (exit={code}) —— "
                  f"这是**崩了**, 不是被断言咬住的, 不算数:\n{out[-800:]}")
            bad += 1
        elif code != 0:
            print(f"\n✓ {desc}\n   → 测试变红 (exit={code}, {fails} 项失败) —— 咬得动")
        else:
            print(f"\n✗ {desc}\n   → 测试还是绿的! 这个变异没被守住")
            bad += 1

    print("\n" + ("全部变异都被抓住了 ✓" if bad == 0
                  else f"有 {bad} 个变异没被抓住 ✗"))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

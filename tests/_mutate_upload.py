# 变异测试: 故意把「§8.2.6 报告上传到服务器」改坏, 看
# tests/test_upload.py 会不会红。
#
# 为什么要有这么个东西: 「测试全绿」本身说明不了什么 —— 断言写错了、
# 写松了、或者压根没跑到, 都是绿的。唯一能证明这测试**咬得动**的办法,
# 就是亲手把代码改坏, 看它是不是真的红。
#
# 这一份守的是 2026-11-18 用户拍板的那几条:
#   · 上传**手动触发**(服务不许自动往厂里送);
#   · 没配地址 ⇒ 一个字都不显示(不许半开半关);
#   · 传失败 ⇒ **落盘排队 + 后台重试**(不许丢);
#   · 只传 PDF + JSON 摘要 ⇒ **原始采样数据不外传**;
#   · 上传失败**不改测试结论**;
#   · 默认只许本机调这个接口。
#
# 做法: **每个变异单开一个全新目录**, 把本仓库自己的 server/ + config.yaml
# + 那两个测试文件复制进去(源就是**这个仓库**, 不是任何外部下载的东西),
# 在**副本**上做一处改动, 在副本目录里跑测试。
# 被改的那个文件是从头到尾**只写一次**(直接写变异后的内容), 别的文件原样
# 复制 —— 所以整个过程不覆写任何已存在的文件, 跑完也不用还原。
#
# ⚠️ 只在**副本**上改 —— 仓库里 server/ 是产线在跑的那份, 改坏了没人知道。
#
# 跑法: .venv/bin/python tests/_mutate_upload.py
import os
import shutil
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(REPO, ".venv", "bin", "python")

UPLOAD_TEST = "tests.test_upload"
#: 快照字段的回归(§7.6 / D17「未测 N 项」靠快照带 summary)
SNAPSHOT_TEST = "tests.test_snapshot_fields"

# 每个变异: (文件, from, to, 说明, 跑哪个测试)。
# from 必须在源文件里**找得到**, 否则算失败。
MUTATIONS = [
    (
        "server/upload.py",
        '    return bool(s["enabled"] and s["base_url"])',
        '    return bool(s["base_url"])',
        "没配 enabled 只填了地址 ⇒ 也算「配好了」(半开半关 ⇒ "
        "没配的机器上也会冒出上传按钮)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '    if not configured():\n'
        '        raise UploadError("没配上传服务器地址 —— 这一版没启用这个功能")',
        '    if False:\n'
        '        raise UploadError("没配上传服务器地址 —— 这一版没启用这个功能")',
        "没配地址时 upload_now 不再拦(静默地去做一件没配的事)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '            "reason": (r.get("error") or "")[:500],',
        '            "reason": (r.get("error") or "")[:500],\n'
        '            "metrics": r.get("metrics"),',
        "元数据里带上 **原始采样数据**(metrics)⇒ 厂外多拿了一份本机的原始数据",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    state = read_item(run_id)\n"
        "    if not state:\n"
        "        return\n",
        "    try:\n"
        "        _state_path(run_id).unlink()\n"
        "    except OSError:\n"
        "        pass\n"
        "    return\n",
        "传失败 ⇒ 把队列里那一份**删掉**(点了白点, 报告永远传不上去)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "BACKOFF = (5, 30, 120, 600)",
        "BACKOFF = (1, 1, 1, 1)",
        "重试退避改成 1 秒(没网的时候一分钟能试几百次 ⇒ 把服务器和盘都磨死)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    while len(items) > max_items:\n"
        "        old = items.pop(0)\n",
        "    while len(items) > max_items:\n"
        "        old = items.pop()\n",
        "队列满了 ⇒ 丢**最新**的那一份(丢最老的那份才对 —— 老的是最没人管的)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '            upload_id = str(obj.get("upload_id") or obj.get("id") or "")',
        '            upload_id = ""',
        "不读对方给的 upload_id ⇒ PDF 传到错误的路径上(服务器收不到)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '    headers = {"Content-Type": "application/json", **auth}',
        '    headers = {"Content-Type": "application/json"}',
        "鉴权 Header 不带 ⇒ 服务器拒收(而且错得没头没脑)",
        UPLOAD_TEST,
    ),
    (
        "server/main.py",
        '    _require_source(request, "allow_remote_upload", False,\n'
        '                    "上传报告", "allow_remote_upload")',
        '    pass',
        "上传接口**去掉「只许本机调」这道**(整个车间都能把厂内报告往外传)",
        UPLOAD_TEST,
    ),
    (
        "server/main.py",
        "    _annotate_upload(rows)",
        "    pass",
        "历史列表不挂上传状态(历史页那一列永远是空的)",
        UPLOAD_TEST,
    ),
    (
        "server/main.py",
        '        "upload": upload.config_state(),',
        '        "upload": {"configured": True},',
        "/api/config 硬说「配好了」(没配的机器上也会冒出上传按钮)",
        UPLOAD_TEST,
    ),
    (
        "server/runner.py",
        "        await self._export_pdf(summary)",
        "        await self._export_pdf(summary)\n"
        "        from . import upload  # 变异: 每轮跑完自动往厂里传",
        "每轮跑完**自动上传**(用户拍板的是「工人手动触发」)",
        UPLOAD_TEST,
    ),
    # ── 坑 24 / 26(B5)──────────────────────────────────────────────
    (
        "server/upload.py",
        "    except OSError as e:\n"
        "        # 写不动 ⇒ 这一轮**没排上队** ⇒ 把刚拷进去的那半张 PDF 收掉(坑 26)\n"
        "        _discard_partial_copy(run_id)\n"
        "        # ⚠️ 消息按「四件事都说全」的规矩写(哪一项 / 出了什么事 / 是不是\n"
        "        #   板子的锅 / 下一步做什么)—— ⚠️ **不许出现「失败」两个字**(D11:\n"
        "        #   产线上「失败」= 这一项不合格 ⇒ 这里不是那回事)⇒ 写「写不动」。\n"
        "        raise UploadError(\n"
        "            \"本地磁盘写不动(存不下排队用的那份报告: %s) —— 这一轮没排上队; \"\n"
        "            \"报告还在本地, 腾出空间后再点一次上传, 不影响测试结果\"\n"
        "            % str(e)[:120])",
        "    except OSError as e:\n"
        "        # 写不动 ⇒ 这一轮**没排上队** ⇒ 把刚拷进去的那半张 PDF 收掉(坑 26)\n"
        "        _discard_partial_copy(run_id)\n"
        "        raise        # 变异: 裸 OSError 逃出去",
        "排队写盘出错时不收成 UploadError(坑 24)⇒ 裸 OSError 逃出去 ⇒ "
        "main.py 接不住 ⇒ 工人看到一句英文「Internal Server Error」",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    except OSError as e:\n"
        "        # 写不动 ⇒ 这一轮**没排上队** ⇒ 把刚拷进去的那半张 PDF 收掉(坑 26)\n"
        "        _discard_partial_copy(run_id)\n",
        "    except OSError as e:\n"
        "        # 写不动 ⇒ 这一轮**没排上队** ⇒ 把刚拷进去的那半张 PDF 收掉(坑 26)\n",
        "排队写到一半**不把刚拷进去的那半张 PDF 收掉**(坑 26)⇒ 留下一个看不见"
        "也清不掉的孤儿 ⇒ 磁盘慢慢漏",
        UPLOAD_TEST,
    ),
    # ── 坑 25(B5)──────────────────────────────────────────────────
    (
        "server/upload.py",
        "    if _queue_pdf_missing(run_id):\n"
        "        dropped = _drop_from_queue(run_id)\n",
        "    if False:\n"
        "        dropped = _drop_from_queue(run_id)\n",
        "队列里那份 PDF 没了也**不摘出队列**(坑 25)⇒ 这一项永远空转重试, "
        "既传不上去又一直占位置",
        UPLOAD_TEST,
    ),
    # ── 2026-11-20 复查发现的几个(坑 21 / 28~32)──────────────────
    (
        "server/upload.py",
        '        "timeout_sec": _num(cfg, "timeout_sec", 15.0, *TIMEOUT_RANGE),',
        '        "timeout_sec": float(cfg.get("timeout_sec", 15) or 15),',
        "配置里的数字写错了不兜着(坑 28)⇒ `settings()` 抛 ValueError ⇒ "
        "**/api/config 整个 500** ⇒ 界面连配置都加载不出来(整台板子全废)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    if max_items < 1:\n"
        "        max_items = 1\n",
        "",
        "队列上限写成 0/负数不夹住(坑 29)⇒ `trim_queue` 把**刚排进去的那一份**"
        "也删掉(这一轮永远传不出去, 界面却说「已排队待传」)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '        tmp = _tmp_path(dst)\n'
        '        shutil.copy2(src, str(tmp))\n'
        '        _fsync_path(tmp)\n'
        '        os.replace(str(tmp), str(dst))\n',
        '        shutil.copy2(src, str(dst))\n',
        "拷 PDF 不走「临时名 + 原子换名」(坑 30)⇒ 后台 worker 正在读这一份时, "
        "操作员又点一次上传 ⇒ worker 读到**半截 PDF** ⇒ 服务器收下一份坏报告, "
        "**却照样标成「已上传」**",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    d = config.Config.data_root() / QUEUE_DIRNAME\n"
        "    if _storage_lost():\n"
        "        return d\n",
        "    d = config.Config.data_root() / QUEUE_DIRNAME\n",
        "盘跟丢了还在设备上建队列目录(坑 31)⇒ 把「挂载点漂移」的病根引回来"
        "(旧挂载点目录永远非空 ⇒ udisks2 下次就往后排)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '    out.sort(key=lambda it: _as_float(it.get("queued_at"), 0.0))',
        '    out.sort(key=lambda it: -_as_float(it.get("queued_at"), 0.0))',
        "队列排序不用入队时间(坑 32)⇒ 板子时钟倒挂时, 刚排进去的那一份"
        "会被当成最老的先淘汰",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '                       headers={"Content-Type": "application/pdf", **auth},',
        '                       headers={"Content-Type": "application/pdf"},',
        "PUT 那一步**不带 token**(坑 21)⇒ 接收端若校验 token ⇒ 401 ⇒ "
        "这一轮永远传不上去(还在队列里一直重试, 每回都 401)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "        dropped = _drop_from_queue(run_id)\n"
        "        if not dropped:\n",
        "        _drop_from_queue(run_id)\n"
        "        if False:\n",
        "队列项摘不掉时**不记次数也不退避**(坑 32 的另一半)⇒ 这一项"
        "每 10 秒重试一次, 永远空转",
        UPLOAD_TEST,
    ),
    # ── 2026-11-20 那一批(B3 / B8 / B9)────────────────────────────
    (
        "server/upload.py",
        "    handlers = [urllib.request.ProxyHandler({}), _NoRedirect()]\n",
        "    handlers = [_NoRedirect()]  # 变异: 不禁代理\n",
        "上传这条路**不禁代理** ⇒ 车间里设了 http_proxy 就把厂内报告"
        "交给代理(而且代理常常不通 ⇒ 工人永远传不上去)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '        upload_id = "%s_%s" % (str(meta.get("sn") or "").strip(), run_id)',
        '        upload_id = str(run_id)  # 变异: 幂等键少了 SN',
        "幂等键退回成**只用 run_id**(坑 14)⇒ A 板第 42 轮会撞进 B 板第 42 轮"
        "⇒ **两台设备的报告互相覆盖**(出货证据没了)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '    return _state_dir() / ("%s.json" % run_id)',
        '    return _legacy_state_file()  # 变异: 回到「一个大 dict」',
        "上传状态**退回成一个共享的大文件**(B8)⇒ 一个坏文件毁掉**所有**轮次"
        "的状态(工人白传一遍)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    if max_bytes > 0:\n",
        "    if False:  # 变异: 没有字节上限\n",
        "队列**没有字节上限**(B9)⇒ 份数不多但每份很大时, 队列把工人存报告"
        "那个盘吃满 ⇒ 下一轮的结果记不下来了",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    free_mb = disk_space.free_space_mb()\n"
        "    if free_mb is not None:\n",
        "    free_mb = disk_space.free_space_mb()\n"
        "    if free_mb is not None and False:  # 变异: 不看空间就往队列里拷\n",
        "排队前**不先看空间**(B9)⇒ 盘写不动时**拷一半**才炸 ⇒ "
        "留下半截的 PDF(报告队列里一份坏的, 工人不知道)",
        UPLOAD_TEST,
    ),
    # ── 2026-11-20 复查**第三轮**(并发 / 墓碑 / 配置 / 重定向 / fsync)────
    (
        "server/upload.py",
        '    return path.with_name("%s.%d.%d.tmp" % (path.name, os.getpid(), _tmp_seq))',
        '    return path.with_name("%s.tmp" % path.name)',
        "写盘用的**临时名固定不变**(2026-11-20 复查第三轮)⇒ 两个浏览器标签"
        "同时点上传 ⇒ 两份写**同一个临时名** ⇒ 互相踩 ⇒ 一方换名之后另一方"
        "换不到 ⇒ 报出来的是「本地磁盘写不动」(**一句假话**), 极端情况下"
        "**交错的半截内容**被当成完整报告交上去(服务器照样回 200)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '    _write_tombstone(run_id, "父轮被重测合并, 这一轮的旧版本作废")',
        '    pass   # 变异: 不立墓碑',
        "父轮被合并时**不立作废墓碑**⇒ 摘队列失败的话, **没有任何东西挡住**"
        "后台把**合并前**那份(判 failed 的)传上去 ⇒ 服务器上留着旧结论 ⇒ "
        "**好板子被当坏板**(坑 17)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "        stale = _has_tombstone(run_id)\n",
        "        stale = False   # 变异: 墓碑不作数\n",
        "在途的那次上传成功时**不看墓碑**⇒ 合并之后照样写「已上传」⇒ "
        "界面说「已上传」, 而服务器上留着的**是重测前判 failed 的那份** ⇒ "
        "**好板子被当坏板**(坑 17)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '    if not sn or sn == identity.UNKNOWN:\n        raise UploadError(',
        '    if False:\n        raise UploadError(',
        "**SN 读不到也照样排队**(幂等键是 `(sn, run_id)`)⇒ sn=unknown 时 "
        "两块板子的同一个 run_id 撞成同一个键 ⇒ 后传的**覆盖**先传的 ⇒ "
        "**出货证据没了**",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    if not _config_ok(_s):\n        raise UploadError(",
        "    if False:\n        raise UploadError(",
        "**配置有致命问题也照样排队**(`base_url` 不是 http(s) / `pdf_path` "
        "里没有 `{upload_id}`)⇒ 拼出来的地址是错的(永远 404) / 所有板子传"
        "同一个地址互相覆盖 ⇒ 那一轮永远在队列里空转",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    handlers = [urllib.request.ProxyHandler({}), _NoRedirect()]\n",
        "    handlers = [urllib.request.ProxyHandler({})]\n",
        "**重定向照跟**(2026-11-20 复查第三轮)⇒ 302 把 token 带给重定向目标"
        "(**token 外泄**), 还会把 POST 降成 GET ⇒ 而且对方可能拿不到 body",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "        f.flush()\n        os.fsync(f.fileno())\n",
        "        f.flush()\n",
        "写文件**不 fsync**(2026-11-20 复查第三轮)⇒ 板子**硬复位**时页缓存"
        "一起没了 ⇒ 留下 0 字节/半截的状态文件 ⇒ 那一轮的「已上传」凭空"
        "消失(工人白传一遍) / 队列项读不出来(队列里那份 PDF 变成永久孤儿)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "        for p in queue_dir().glob(\"*.pdf\"):\n"
        "            if p.stem in jsons or p.stem in _inflight:\n"
        "                continue\n"
        "            out.append(p)\n",
        "        for p in queue_dir().glob(\"*.pdf\"):\n"
        "            continue\n",
        "**孤儿 PDF 没人清**(2026-11-20 复查第三轮)⇒ 队列项的 JSON 一旦读不出来"
        "⇒ 那份 PDF 永远不会被清、也不会被传 ⇒ **磁盘慢慢漏**, 而且没人知道",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "        #   ⇒ 判据读不出来时**不写**(宁可不传, 也不在设备上留东西)。\n"
        "        return True\n",
        "        #   判据读不出来时**不写**(宁可不传, 也不在设备上留东西)。\n"
        "        return False\n",
        "「盘跟丢了」那个判据**自己出问题时**当成「没丢」(2026-11-20 复查第三轮)"
        "⇒ 判据一出问题就**继续往设备上写** ⇒ 正是「挂载点漂移」的成因 ⇒ "
        "跟整个功能的原则相反",
        UPLOAD_TEST,
    ),
    # ── 快照要带着这一轮的 summary(界面那句「未测 N 项」靠它)──────────
    (
        "server/runner.py",
        "        self.status = decide_run_status(summary)\n"
        "        # ⚠️ 2026-11-20: **记住这一轮的 summary** —— 页面刷新/重连之后\n"
        "        #   界面那句「这一轮未测了 N 项」(D17)要靠它(快照里带着它)。\n"
        "        self.summary = summary\n",
        "        self.status = decide_run_status(summary)\n",
        "runner **不记住这一轮的 summary** ⇒ 快照里没有它 ⇒ 工人一按 F5 / "
        "一重连, 界面那句「这一轮未测了 N 项」就没了 ⇒ 而 D16 恰恰是要操作者"
        "「看着未测了几项」再决定传哪一份 ⇒ **刷新一下就把提示弄丢了**",
        SNAPSHOT_TEST,
    ),
    (
        "server/runner.py",
        "        #   「这一轮未测了 N 项」靠它算)。开跑前是 None。\n"
        "        self.summary = None\n",
        "        #   「这一轮未测了 N 项」靠它算)。开跑前是 None。\n",
        "runner **连初始的 summary 都没有** ⇒ 开跑前取快照直接 AttributeError "
        "⇒ 界面整个挂不起来",
        SNAPSHOT_TEST,
    ),
    # ── 2026-11-20 第三轮复查 ──────────────────────────────────────
    (
        "server/upload.py",
        "    return parts.path not in (\"\", \"/\")",
        "    return False",
        "**认不出 base_url 里带没带路径** ⇒ 照抄示例写成 "
        "https://host/api ⇒ 实际地址变成 /api/api/v1/runs ⇒ **永远 404** ⇒ "
        "那一轮永远排队、永远重试",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    return meta == DEFAULT_METADATA_PATH or pdf == DEFAULT_PDF_PATH",
        "    return False",
        "base_url 带路径**不再算致命** ⇒ 照抄示例就踩 ⇒ 永远 404 ⇒ "
        "界面只说「HTTP 404」",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    try:\n"
        "        if value is None or value == \"\":\n"
        "            return default\n"
        "        return float(value)\n"
        "    except (TypeError, ValueError):\n"
        "        return default",
        "    if value is None or value == \"\":\n"
        "        return default\n"
        "    return float(value)",
        "**数值转换的护栏被拆了** ⇒ 队列文件里 `queued_at` / `next_at` 不是"
        "数字时(盘上位翻转的实况)⇒ **整个历史页 500** / **队列整体卡死**",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    try:\n"
        "        if value is None or value == \"\":\n"
        "            return default\n"
        "        return int(value)\n"
        "    except (TypeError, ValueError):\n"
        "        return default",
        "    if value is None or value == \"\":\n"
        "        return default\n"
        "    return int(value)",
        "`attempts` 不是数字时**抛出去** ⇒ 手工上传接口回 HTTP 500(不是人话)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "        tmp = _tmp_path(dst)\n"
        "        shutil.copy2(src, str(tmp))",
        "        _clear_tombstone(run_id)   # 变异: 墓碑清早了\n"
        "        tmp = _tmp_path(dst)\n"
        "        shutil.copy2(src, str(tmp))",
        "**墓碑在拷贝之前就清掉** ⇒ 拷贝失败(盘满)⇒ 旧版本(合并**前**那份"
        "判 failed 的)失去唯一的保护 ⇒ 它可能照样被传上去 ⇒ **好板子被当坏板**",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "        if current and up_gen and cur_gen and cur_gen != up_gen:",
        "        if False:",
        "**认不出「传上去的是上一代」** ⇒ 上一次上传成功后把工人**后一次**"
        "排队的那份一起删掉(他点的第二次上传被静默吃掉)⇒ 还把「已上传」"
        "写在服务器上那份**旧的**头上 ⇒ **好板子被当坏板**",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '            "gen": uuid.uuid4().hex,',
        '            "gen": "",',
        "排队项**不带代次** ⇒ 认不出是哪一份 ⇒ 上一代的成功会把新的一份删掉",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '            "queued_at": clock.now(),',
        '            "queued_at": old.get("queued_at", clock.now()),',
        "**重新排队不刷新入队时间** ⇒ 这一份在队列里仍算最老的 ⇒ 队列一满, "
        "先被淘汰的就是工人刚点的这一份 ⇒ 白点",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    for getter, pat in ((queue_dir, \"*.tmp\"),\n"
        "                        (_state_dir, \"*.tmp\"),\n"
        "                        (config.Config.data_root, "
        "\"upload_state.json.*.tmp\")):",
        "    for getter, pat in ((queue_dir, \"*.tmp\"),):",
        "临时文件**只扫队列目录** ⇒ 状态目录/数据根里的垃圾永远不清 ⇒ "
        "盘越坏垃圾越多 ⇒ **越坏越传不动**",
        UPLOAD_TEST,
    ),
    # ── B12(2026-11-20 复查第四轮): 「配了」≠「能用」 ──────────────
    (
        "server/upload.py",
        "    out = []\n"
        "    base = (s.get(\"base_url\") or \"\").strip()\n"
        "    if not base.startswith((\"http://\", \"https://\")):",
        "    return []   # 变异: 致命问题一个都不报\n"
        "    out = []\n"
        "    base = (s.get(\"base_url\") or \"\").strip()\n"
        "    if not base.startswith((\"http://\", \"https://\")):",
        "**致命问题一条都不报** ⇒ 地址写错了界面也说「能用」⇒ 按钮照摆 ⇒ "
        "工人一点就撞 400 ⇒ 白折腾一趟",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "    return not _blocking_problems(s)",
        "    return True   # 变异: 恒说「配好了」",
        "后端**恒肯收**(不管地址配得对不对)⇒ 坏配置也排队、也往厂里发 ⇒ "
        "而且界面跟后端说的不一样(两边口径分叉)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        '    return {"configured": True, "usable": not blocking,',
        '    return {"configured": True, "usable": True,',
        "界面上**恒说「能用」** ⇒ 按钮永远摆在那儿 ⇒ 工人一点就撞 400",
        UPLOAD_TEST,
    ),
    # ── 第四轮复查(复核视角)补的两条: 把「靠运气」的断言钉死 ────────
    (
        "server/upload.py",
        "    _tmp_seq += 1\n"
        "    return path.with_name(\"%s.%d.%d.tmp\" % (path.name, os.getpid(), _tmp_seq))",
        "    _tmp_seq += 0   # 变异: 序号不涨\n"
        "    return path.with_name(\"%s.%d.%d.tmp\" % (path.name, os.getpid(), _tmp_seq))",
        "临时名的**序号不涨** ⇒ 同一进程里连取两次临时名 ⇒ **同名** ⇒ "
        "两个线程照样互相踩(光靠「两个线程有没有撞上」那条断言**抓不住**, "
        "实测有 5%~8% 的概率假绿)",
        UPLOAD_TEST,
    ),
    (
        "server/upload.py",
        "        os.fsync(f.fileno())\n"
        "    os.replace(str(tmp), str(path))",
        "    os.replace(str(tmp), str(path))\n"
        "    with open(path, \"r\", encoding=\"utf-8\") as f:\n"
        "        os.fsync(f.fileno())",
        "**fsync 挪到换名之后** ⇒ 换名之后、刷盘之前要是硬复位 ⇒ "
        "文件**名字在、内容空** ⇒ 等于没 fsync(光验「fsync 被调用过」抓不住)",
        UPLOAD_TEST,
    ),
]


def build_copy(dst, rel, new_text):
    """把本仓库的 server/ + config.yaml + 那两个测试文件复制到 dst。

    被变异的那个文件**只写一次** —— 根本不复制进来, 直接写变异后的内容。
    目标目录 `dst` 是**这个变异专属的新目录**(外面套着 mkdtemp), 里面
    每个文件都只写一次 —— 全程不覆写任何已存在的文件, 跑完不用还原。
    """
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
    os.makedirs(os.path.join(dst, "tests"), exist_ok=True)
    for t in ("test_upload.py", "test_snapshot_fields.py", "_tmp.py"):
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
    root = tempfile.mkdtemp(prefix="mut_upload_")
    print(f"副本都在 {root} 下面\n")

    bad = 0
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

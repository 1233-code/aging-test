#!/bin/bash
#
# ⚠️ 2026-11-16 复查 (F): 这个脚本原来**把端口写死成 8000**, 而且用
#    `localhost` + 不禁代理的 curl 去探健康 ⇒ 两个假故障:
#      ① 产线工位上服务跑在**别的端口**(PORT=xxxx 起的那份)时, 这个脚本
#         探的是 8000 ⇒ 报「服务不健康」, 而服务好好的;
#      ② 机器上配了 `http_proxy` 时, curl 会把 `localhost` **交给代理**
#         ⇒ 代理那边根本不认识本机 ⇒ 报「服务不健康」, 而服务好好的。
#         (跟 §4.1「启动就绪判定」同一个坑: curl --noproxy + 127.0.0.1。)
#    ⇒ 端口取 `PORT` 环境变量(默认 8000); 探健康用 `--noproxy '*'` +
#    127.0.0.1; 没装 curl 的机器上退回 python 探针。
PORT=${PORT:-8000}
BASE="http://127.0.0.1:$PORT"

echo "==> 1. PID 文件"
PID=$(cat logs/server.pid 2>/dev/null)
echo "   PID=$PID"
if [ -n "$PID" ] && kill -0 $PID 2>/dev/null; then
    echo "   ↑ 活着, etime = $(ps -o etime= -p $PID 2>/dev/null)"
    echo "   ↑ 命令: $(ps -o cmd= -p $PID 2>/dev/null)"
else
    echo "   ↑ 死了 / PID 文件无效"
fi
echo ""
echo "==> 2. uvicorn 进程实际文件"
PID2=$(ps -ef | grep -E "uvicorn server.main" | grep -v grep | awk '{print $2}' | head -1)
if [ -n "$PID2" ]; then
    echo "   进程 PID=$PID2, 命令:"
    ls -la /proc/$PID2/exe 2>/dev/null | head -1
    echo "   启动时间: $(ps -o lstart= -p $PID2 2>/dev/null)"
    echo ""
    # 查代码是哪个版本的: 查 static/app.js 的 mtime
    if [ -f static/app.js ]; then
        echo "   static/app.js 修改时间: $(stat -c '%y' static/app.js)"
    fi
fi
echo ""
echo "==> 3. /api/health 健康 (端口 $PORT)"
if command -v curl >/dev/null 2>&1; then
    # ⚠️ **--noproxy '\*' + 127.0.0.1**: 别让本机请求走代理(代理不认识
    #    127.0.0.1 ⇒ 会报成「服务不健康」, 而服务好好的)。
    curl -s --noproxy '*' --max-time 5 "$BASE/api/health" 2>&1
else
    echo "   (这台机器没装 curl ⇒ 用 python 探针)"
    python3 - "$BASE" <<'PY' 2>&1
import sys, urllib.request
url = sys.argv[1].rstrip("/") + "/api/health"
try:
    # 显式绕开代理(跟 curl --noproxy 一个意思)
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    print(op.open(url, timeout=5).read().decode(errors="replace"))
except Exception as e:
    print(f"探不到: {e}")
PY
fi
echo ""
echo ""
echo "==> 4. 拉个新代码签名 (验证 userStopped / killed_by_us 等关键修复点真的在)"
grep -c "userStopped" static/app.js
grep -c "killed_by_us" server/tests/gpu.py
grep -c "killed_by_us\|ran_full" server/tests/memory.py
grep -c "is_connect_fail\|connect_fail" server/tests/ethernet.py
echo ""
echo "   ↑ 全部非 0 = 修复点在, 重启就能加载"

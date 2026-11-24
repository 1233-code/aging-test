/* 回归测试: 配置页「依赖检查红条」的标题口径(前端这一半)。
 *
 * 为什么要有这个:
 *   2026-11-06 在新设备上挖出来的坑 —— 「起不来」跟「没有」是**两回事**:
 *   · 「没有」= 缺工具 ⇒ 工人装一下;
 *   · 「起不来」= 工具在, 但跑不起来(盘上那份 fio 缺 libceph)⇒
 *     **装什么都没用**(那是盘的问题, 不是板子的问题)⇒ 工人照着「缺失」
 *     去装 ⇒ 白跑一趟, 还会把工厂引到「板子坏了」上去。
 *   ⇒ 红条标题必须**先说「起不来」**。
 *
 * ⚠️ 这条以前**只有后端**有测试(tools/test_deps_check_tool_resolve.py),
 *   前端标题这一半**没有断言** ⇒ 变异脚本 `_mutate_deps_check.py` 里那条
 *   「前端: 红条标题不认『起不来』这一类」**从来没被抓住过**
 *   (它跑的是后端测试, 前端那一半改了它当然看不见)。
 *   ⇒ 这一份就是补上那个洞。
 *
 * 跑法: node tests/test_frontend_deps_banner.js
 */
'use strict';

const path = require('path');

/* 同别的前端测试: 给 AGING_STATIC_DIR 换个路径就能对着**副本**跑 ——
 * 用来验证「这个测试真的会红」: 把代码改坏, 断言必须失败。 */
const STATIC_DIR = process.env.AGING_STATIC_DIR
    || path.join(__dirname, '..', 'static');
process.env.AGING_APP_JS = process.env.AGING_APP_JS
    || path.join(STATIC_DIR, 'app.js');

const { loadApp, makeChecker } = require('./_vue_harness');

const { check, section, finish } = makeChecker();

/** 一个依赖检查的假结果。 */
function deps(over) {
    return Object.assign({
        ok: false,
        items: [],
        critical_missing: [],
        critical_broken: [],
        fix_command: 'sudo bash scripts/install_deps.sh',
    }, over || {});
}

async function main() {
    section('【1】红条标题: 「起不来」优先于「缺失」');
    {
        const a = await loadApp();
        a.depsInfo.value = deps({
            critical_broken: ['fio', 'chromium'],
            critical_missing: ['gcc'],
        });
        check(a.depsBannerTitle.value === '2 个关键工具起不来',
              '「起不来」的工具数写进标题(不是「缺失」)',
              a.depsBannerTitle.value);
    }
    {
        const a = await loadApp();
        a.depsInfo.value = deps({ critical_missing: ['gcc'] });
        check(a.depsBannerTitle.value === '缺失 1 个关键工具',
              '只是「缺失」的时候说缺失',
              a.depsBannerTitle.value);
    }
    {
        const a = await loadApp();
        a.depsInfo.value = deps({
            items: [{ name: 'gcc', ok: false }, { name: 'curl', ok: true }],
        });
        check(a.depsBannerTitle.value === '有工具没就绪(关键工具都在)',
              '关键工具都在的时候只是「有工具没就绪」',
              a.depsBannerTitle.value);
    }
    {
        const a = await loadApp();
        a.depsInfo.value = null;
        check(a.depsBannerTitle.value === '',
              '还没拿到检查结果时标题是空的',
              a.depsBannerTitle.value);
    }

    section('【2】非关键的那几个另列一行(关键的那两个不许重复列)');
    {
        const a = await loadApp();
        a.depsInfo.value = deps({
            critical_broken: ['fio'],
            critical_missing: ['gcc'],
            items: [
                { name: 'fio', ok: false },
                { name: 'gcc', ok: false },
                { name: 'curl', ok: false },
                { name: 'ls', ok: true },
            ],
        });
        const other = a.depsOtherMissing.value;
        check(Array.isArray(other) && other.length === 1 && other[0] === 'curl',
              '只列非关键的那一个(起不来的/缺失的都不许重复列)', other);
    }

    process.exit(finish());
}

main().catch(e => {
    console.error('崩溃了:', e);
    process.exit(1);
});

"""整轮「预计要跑多久」—— 界面在配置页顶上给工人一句话。

**为什么单独一个模块, 而不是把公式抄到前端**(2026-11-17):
- 每项的时长语义**都不一样**: eMMC/TF 的 `duration_sec` 是**每个阶段**的
  时长(写一遍 + 读一遍 = 2 倍), USB 是 轮数 × 单轮, CPU 是 轮数 × 单轮
  ⇒ 前端抄一份公式, 改配置时准漏掉一处 ⇒ 界面上写「预计 60s」而实际跑了
  120s, 工人按这个时间安排下一批板子就全乱了。
- 唯一的事实来源是**拥有这段时长逻辑的那个测试类**自己
  (`TestCase.expected_seconds`, 见 `server/tests/base.py`)
  ⇒ 这里只**问**它们, 一个公式都不自己写。

**算不出来的项就明说算不出来**(`None`) —— 显示一个编出来的秒数比不显示
更糟(`server/tests/base.py` 里的原话)⇒ 返回里 `unknown` 列出哪几项没有
估值, 界面照实说「这几项的时长看设备」, 不拿一个假数字糊上去。

⚠️ **不参与任何判定** —— 预计时长只是给工人做时间管理的, 算错了也绝不能
影响测试结果(跟 `expected_seconds` 的约定一样)。
"""
from typing import Dict, List, Optional, Sequence

# ⚠️ **必须 import registry** —— `TEST_REGISTRY` 是靠**导入各个测试模块**
#   时执行 `@register` 填满的(见 server/tests/base.py); 只 import base
#   的话拿到的是个**空字典** ⇒ 每一项都「算不出来」。
from .tests import registry  # noqa: F401  (import 它就是为了填满注册表)
from .tests.base import TEST_REGISTRY


def estimate(names: Sequence[str], tests_config: Optional[Dict] = None) -> Dict:
    """问每一项「你大概要跑多久」, 汇总成整轮的一个数。

    参数:
      names:        要估的测试项名字(按执行顺序)。
      tests_config: 每一项自己的配置(如 `{"times": 3, "duration_sec": 18}`)
                    —— **必须传当前工人填的那些数**, 否则估出来的是
                    默认值, 不是他要跑的那一轮。

    返回:
      {
        "total_sec":  估得出的那些项加起来(秒),
        "items":      [{"name": ..., "sec": 估出来的秒 or None}, ...],
        "unknown":    ["算不出来的项", ...],
        "count":      一共几项,
        "known_count": 几项估得出来,
      }
    """
    cfg = tests_config or {}
    items: List[Dict] = []
    unknown: List[str] = []
    total = 0.0

    for name in names:
        sec: Optional[float] = None
        cls = TEST_REGISTRY.get(name)
        if cls is not None:
            try:
                # ⚠️ **构造 + 问一句, 全包在 try 里** ——
                #   构造理论上不会抛(`runner._run_one` 也是直接 `cls()`),
                #   但万一某个测试项的 `expected_seconds` 里有别的毛病,
                #   **绝不能因此把「问一下预计时间」变成一次崩溃**
                #   ⇒ 估不出来就当没估值, 不影响任何别的事。
                instance = cls()
                raw = instance.expected_seconds(cfg.get(name, {}) or {})
                if raw is not None:
                    sec = float(raw)
            except Exception:
                sec = None
        if sec is None:
            unknown.append(name)
        else:
            total += sec
        items.append({"name": name, "sec": sec})

    return {
        "total_sec": total,
        "items": items,
        "unknown": unknown,
        "count": len(items),
        "known_count": len(items) - len(unknown),
    }

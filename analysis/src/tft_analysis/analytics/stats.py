"""统计小工具。

贝叶斯收缩（经验贝叶斯）：小样本的平均名次很不可靠。
例如某阵容只出现 3 次、平均 1.7 名，多半是运气。做法是把它往全局均值「拉回」：

    收缩后均值 = (样本名次之和 + 先验均值 × 先验强度) / (样本数 + 先验强度)

先验强度 prior_n 可以理解为「假装事先已经看过 prior_n 局全局平均水平的对局」。
样本越多，先验的影响越小；样本很少时，结果接近全局均值。
"""

from __future__ import annotations

import math

GLOBAL_MEAN_PLACEMENT = 4.5  # 8 人对局，名次 1–8 的均值
PLACEMENT_SD = math.sqrt(63 / 12)  # 1–8 均匀分布的标准差 ≈ 2.29，用作保守估计


def shrunk_mean(
    total: float, n: int, prior_mean: float = GLOBAL_MEAN_PLACEMENT, prior_n: float = 50
) -> float:
    return (total + prior_mean * prior_n) / (n + prior_n)


def ci95(mean: float, n: int, sd: float = PLACEMENT_SD) -> tuple[float, float]:
    """均值的 95% 置信区间（正态近似）。样本量越小区间越宽，前端可以据此提示「样本少」。"""
    if n <= 0:
        return (1.0, 8.0)
    half = 1.96 * sd / math.sqrt(n)
    return (max(1.0, mean - half), min(8.0, mean + half))

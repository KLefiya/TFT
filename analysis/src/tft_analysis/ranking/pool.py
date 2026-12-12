"""卡池与商店概率：估算「凑齐某张卡还要花多少钱」（可达性）。

这部分是纯概率计算，不用机器学习：规则是公开的、确定的，用公式比让模型去学更准、更可解释。

商店规则（简化版）：
- 每次刷新 5 个格子，每个格子先按「当前等级的费用概率」抽一个费用，再从该费用的剩余卡里随机抽一张。
- 所以某个格子刷出目标卡的概率 p = 该费用概率 × 目标卡剩余张数 / 该费用卡剩余总张数。
- 一次刷新期望拿到 5p 张；想再拿 k 张，期望刷新次数约 k / (5p)（负二项分布的均值）。
- 期望花费 = 刷新次数 × 2 金 + 买卡的钱 k × 费用。

简化与假设（面试时要能说清楚）：
- 不知道对手手里有多少张，默认卡池满额减去自己持有的（对手信息功能默认关闭）。
- 忽略刷新过程中卡池的变化（拿走一张后概率略降），对估算影响很小。

下面的商店概率和卡池数量是 Set 19（19.1）的值，
2026-12-12 核对了 esportstales.com 和 tftflow.com 两个来源，完全一致。
Riot 偶尔会在新赛季调整，所以写成可替换的配置（ShopRules），新赛季核对后改这里即可。
没解锁的弈子不在卡池里（Set 19 有 32 个），每个费用「有多少种卡」要减掉它们，
见 static_data/reference/set19_locked_units.csv。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# 等级 -> 1~5 费的出现概率
DEFAULT_SHOP_ODDS: dict[int, tuple[float, float, float, float, float]] = {
    1: (1.00, 0.00, 0.00, 0.00, 0.00),
    2: (1.00, 0.00, 0.00, 0.00, 0.00),
    3: (0.75, 0.25, 0.00, 0.00, 0.00),
    4: (0.55, 0.30, 0.15, 0.00, 0.00),
    5: (0.45, 0.33, 0.20, 0.02, 0.00),
    6: (0.30, 0.40, 0.25, 0.05, 0.00),
    7: (0.16, 0.30, 0.43, 0.10, 0.01),
    8: (0.15, 0.20, 0.32, 0.30, 0.03),
    9: (0.10, 0.17, 0.25, 0.33, 0.15),
    10: (0.05, 0.10, 0.20, 0.40, 0.25),
}
# 每张卡在公共卡池里的张数（按费用）
DEFAULT_COPIES_PER_UNIT = {1: 30, 2: 25, 3: 18, 4: 10, 5: 9}

STAR_COPIES = {1: 1, 2: 3, 3: 9, 4: 27}  # 几星需要几张 1 星卡


@dataclass
class ShopRules:
    odds: dict[int, tuple[float, ...]] = field(default_factory=lambda: dict(DEFAULT_SHOP_ODDS))
    copies_per_unit: dict[int, int] = field(default_factory=lambda: dict(DEFAULT_COPIES_PER_UNIT))
    units_per_cost: dict[int, int] = field(default_factory=dict)  # 每个费用有多少种不同的卡
    refresh_cost: int = 2
    slots: int = 5

    def slot_probability(self, cost: int, level: int, owned_copies: int = 0) -> float:
        """一个商店格子刷出这张卡的概率。"""
        level = max(1, min(10, level))
        p_cost = self.odds[level][cost - 1]
        kinds = self.units_per_cost.get(cost, 0)
        if p_cost == 0 or kinds == 0:
            return 0.0
        per_unit = self.copies_per_unit[cost]
        remaining_this = max(0, per_unit - owned_copies)
        remaining_cost_total = kinds * per_unit - owned_copies
        return p_cost * remaining_this / remaining_cost_total


def copies_needed(owned_copies: int, target_star: int) -> int:
    return max(0, STAR_COPIES[target_star] - owned_copies)


def expected_gold(rules: ShopRules, cost: int, level: int, owned_copies: int, need: int) -> float:
    """再拿 need 张这张卡的期望花费（金币）。概率为 0（当前等级刷不到）时返回无穷大。"""
    if need <= 0:
        return 0.0
    p = rules.slot_probability(cost, level, owned_copies)
    if p <= 0:
        return math.inf
    refreshes = need / (rules.slots * p)
    return refreshes * rules.refresh_cost + need * cost


def prob_within_budget(
    rules: ShopRules, cost: int, level: int, owned_copies: int, need: int, gold: int
) -> float:
    """在 gold 金币预算内拿到 need 张的概率（二项分布尾部）。

    简化：先扣掉买卡的钱，剩下的全用来刷新；每个格子独立，以概率 p 出目标卡。
    """
    if need <= 0:
        return 1.0
    p = rules.slot_probability(cost, level, owned_copies)
    refresh_budget = gold - need * cost
    if p <= 0 or refresh_budget < 0:
        return 0.0
    trials = (refresh_budget // rules.refresh_cost) * rules.slots
    # P(X >= need)，X ~ Binomial(trials, p)
    return 1.0 - sum(math.comb(trials, k) * p**k * (1 - p) ** (trials - k) for k in range(need))

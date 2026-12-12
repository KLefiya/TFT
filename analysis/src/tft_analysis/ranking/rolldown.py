"""搜卡的蒙特卡洛模拟：一次次刷新商店、按策略买卡，统计「这点钱能不能搜到」。

pool.py 的公式是近似：假设每次刷新概率不变、不考虑买走后卡池变少、先扣买卡钱再算刷新次数。
这里逐次模拟，能处理公式处理不了的情况：
- 买走一张，卡池就少一张（3 星 4 费卡只有 10 张，这一点影响很大）；
- 别人手里的卡（对手棋盘上看得到的）从卡池里扣掉；
- 一边刷新一边买，钱花在买卡还是刷新上按实际顺序来；
- 免费刷新（海克斯给的）先用。

商店规则（Set 19）：每次刷新 5 格，每格按等级概率抽费用，再按该费用剩余张数抽一张；
同一个商店里抽过的卡暂时离开卡池，没买的刷新时回去，
所以只有买走的会永久减少。规则数值来自 ShopRules（pool.py）。

模拟本身不知道战斗强弱，它只回答概率问题；「搜到以后名次好多少」交给阵容模型。
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from .pool import ShopRules


@dataclass
class Target:
    key: str  # 弈子 ID，只用来区分
    cost: int
    need: int  # 还要几张 1 星卡
    taken: int = 0  # 卡池外的张数：自己已有的 + 对手持有的


@dataclass
class RolldownResult:
    p_all: float  # 全部目标都搜齐的概率
    p_each: dict[str, float] = field(default_factory=dict)
    gold_left: float = 0.0  # 平均剩多少钱
    rolls: float = 0.0  # 平均刷新几次（含免费）


def simulate_rolldown(
    rules: ShopRules,
    level: int,
    gold: int,
    targets: list[Target],
    free_rolls: int = 0,
    keep_gold: int = 0,
    n: int = 2000,
    seed: int = 0,
) -> RolldownResult:
    """搜到全部目标或钱不够刷新为止。keep_gold：搜卡时保留不花的钱（比如留利息）。"""
    rng = random.Random(seed)
    odds = rules.odds[max(1, min(10, level))]
    by_cost: dict[int, list[Target]] = {}
    for t in targets:
        by_cost.setdefault(t.cost, []).append(t)

    hits_all = 0
    hits_each = dict.fromkeys((t.key for t in targets), 0)
    gold_total = rolls_total = 0
    for _ in range(n):
        need, g, rolls = _one_rolldown(rules, rng, odds, by_cost, gold, free_rolls, keep_gold)
        done = [k for k, v in need.items() if v <= 0]
        hits_all += len(done) == len(need)
        for k in done:
            hits_each[k] += 1
        gold_total += g
        rolls_total += rolls
    return RolldownResult(
        p_all=hits_all / n,
        p_each={k: v / n for k, v in hits_each.items()},
        gold_left=gold_total / n,
        rolls=rolls_total / n,
    )


def _one_rolldown(
    rules: ShopRules,
    rng: random.Random,
    odds: tuple[float, ...],
    by_cost: dict[int, list[Target]],
    gold: int,
    free: int,
    keep_gold: int,
) -> tuple[dict[str, int], int, int]:
    """模拟一次搜卡，返回（每个目标还差几张、剩多少钱、刷新了几次）。"""
    targets = [t for ts in by_cost.values() for t in ts]
    need = {t.key: t.need for t in targets}
    left = {t.key: max(0, rules.copies_per_unit[t.cost] - t.taken) for t in targets}
    # 同费用里非目标卡的总张数（只当分母用，不需要逐张跟踪）
    others = {
        c: max(0, rules.units_per_cost.get(c, 0) - len(ts)) * rules.copies_per_unit[c]
        for c, ts in by_cost.items()
    }
    g, rolls = gold, 0
    while any(v > 0 for v in need.values()):
        if free > 0:
            free -= 1
        elif g - rules.refresh_cost >= keep_gold:
            g -= rules.refresh_cost
        else:
            break
        rolls += 1
        # 同一个商店里抽过的卡暂时不在卡池里（没买的刷新时才回去）
        shown: dict[str, int] = {}
        shown_others: dict[int, int] = {}
        for _slot in range(rules.slots):
            cost = rng.choices(range(1, 6), weights=odds)[0]
            ts = by_cost.get(cost)
            if not ts:
                continue
            weights = [left[t.key] - shown.get(t.key, 0) for t in ts]
            rest = others[cost] - shown_others.get(cost, 0)
            r = rng.random() * (sum(weights) + rest)
            if sum(weights) + rest <= 0:
                continue
            for t, w in zip(ts, weights, strict=True):
                if r < w:
                    if need[t.key] > 0 and g - cost >= keep_gold:
                        g -= cost
                        need[t.key] -= 1
                        left[t.key] -= 1  # 买走了，永久离开卡池
                    else:
                        shown[t.key] = shown.get(t.key, 0) + 1
                    break
                r -= w
            else:
                shown_others[cost] = shown_others.get(cost, 0) + 1
    return need, g, rolls

"""用搜卡模拟给金币定价，替代「等级回归」推出来的金币价值。

旧做法：per_gold = 每级名次价值 / 升一级要的金币。等级和名次的关系被「早死的人等级低」严重放大，
所以金币被高估（比如派对海克斯算出来比大多数战斗海克斯都好）。

新做法把金币的作用拆成两段，每段都比等级回归干净：
1. 主 C 升星平均要花多少金币（刷新 + 买卡）：用搜卡模拟（ranking/rolldown.py）算，纯规则，不看名次。
   二星卡在阵容的平均等级搜；三星卡（赌狗阵容）在该费用的常见赌牌等级搜（1 费 5 级、2 费 6 级……）。
2. 主 C 升星本身值几名：在同一阵容、而且活到了该阵容平均等级的棋盘里比较
   「主 C 达到常见星级」和「没达到」的平均名次。限定等级是为了去掉「早死所以没升星」的那部分。
每金币的名次价值 = 升星名次差 / 升星平均花费。
（等价于把「升星概率随金币上升的曲线」在整段预算上取平均斜率：曲线从 0 升到 1，宽度约等于平均花费。）

局限：只算了「搜主 C」这一种用途，金币还能升级、搜副 C，所以这是偏低的估计；
第 2 段仍然是相关性（升星的人可能本来就运营得好），只是比等级回归的混杂小很多。
"""

from __future__ import annotations

from collections import defaultdict

from ..analytics.comps import Archetype, Board
from ..ranking.pool import STAR_COPIES, ShopRules
from ..ranking.rolldown import Target, simulate_rolldown

BIG_BUDGET = 1500  # 模拟时给足钱，看搜齐平均花多少
MIN_FINISH = 0.95  # 给足钱也常常搜不齐（比如 7 级追 5 费二星）的阵容不估，否则花费被截断、金币被高估
REROLL_LEVEL = {1: 5, 2: 6, 3: 7, 4: 8, 5: 9}  # 追三星时一般在几级搜
MIN_BOARDS = 20  # 升星 / 没升星两组各自至少这么多棋盘
SIM_N = 1000


def carry_of(comp: Archetype):
    """主 C：常见星级 ≥ 2、出场率过半的核心卡里费用最高的。"""
    cands = [u for u in comp.core_units if u.typical_star >= 2 and u.frequency >= 0.5 and u.cost]
    return max(cands, key=lambda u: (u.cost, u.frequency), default=None)


def star_gap(boards: list[Board], carry_id: str, star: int, min_level: int) -> tuple[float, int] | None:
    """活到 min_level 的棋盘里，主 C 达到 star 的平均名次 − 没达到的平均名次（负数 = 升星更好）。"""
    hit: list[int] = []
    miss: list[int] = []
    for b in boards:
        if (b.level or 0) < min_level:
            continue
        s = next((st for cid, st, *_ in b.units if cid == carry_id), None)
        if s is None:
            continue
        (hit if s >= star else miss).append(b.placement)
    if len(hit) < MIN_BOARDS or len(miss) < MIN_BOARDS:
        return None
    return sum(hit) / len(hit) - sum(miss) / len(miss), len(hit) + len(miss)


def upgrade_cost(rules: ShopRules, level: int, cost: int, star: int) -> float | None:
    """已经有低一星的卡，搜到升星平均要花多少金币（含买卡）。给足钱也经常搜不齐时返回 None。"""
    own = STAR_COPIES[star - 1]
    target = Target("carry", cost, STAR_COPIES[star] - own, taken=own)
    r = simulate_rolldown(rules, level, BIG_BUDGET, [target], n=SIM_N)
    if r.p_all < MIN_FINISH:
        return None
    return BIG_BUDGET - r.gold_left


def gold_values(
    boards: list[Board], labels: list[int | None], comps: list[Archetype], rules: ShopRules
) -> tuple[float | None, dict[int, float], dict[int, dict]]:
    """返回 (全局每金币价值, 每个阵容的每金币价值, 计算明细)。算不出来的阵容不出现。"""
    by_comp: dict[int, list[Board]] = defaultdict(list)
    for lab, b in zip(labels, boards, strict=True):
        if lab is not None:
            by_comp[lab].append(b)
    values: dict[int, float] = {}
    detail: dict[int, dict] = {}
    weight: dict[int, int] = {}
    for comp in comps:
        carry = carry_of(comp)
        if carry is None or not comp.avg_level or carry.typical_star > 3:
            continue
        level = max(4, min(10, round(comp.avg_level)))
        gap = star_gap(by_comp.get(comp.comp_id, []), carry.character_id, carry.typical_star, level)
        if gap is None:
            continue
        delta, n = gap
        roll_level = min(level, REROLL_LEVEL[carry.cost]) if carry.typical_star >= 3 else level
        spend = upgrade_cost(rules, roll_level, carry.cost, carry.typical_star)
        if spend is None:
            continue
        values[comp.comp_id] = min(0.0, delta) / spend
        weight[comp.comp_id] = n
        detail[comp.comp_id] = {
            "carry": carry.character_id,
            "star": carry.typical_star,
            "level": level,
            "star_gap": round(delta, 3),
            "roll_level": roll_level,
            "upgrade_gold": round(spend, 1),
            "boards": n,
        }
    if not values:
        return None, {}, {}
    total = sum(weight.values())
    return sum(values[c] * weight[c] for c in values) / total, values, detail

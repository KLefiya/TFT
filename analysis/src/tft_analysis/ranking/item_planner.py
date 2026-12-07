"""装备规划：手上的散件该合什么、给谁。

1. 目标阵容：取阵容排序的第一名（阶段 2 可以按多个阵容的概率加权）。
2. 候选：散件两两组合，查合成表得到能合出的成装；再加上「已经合好、还在装备栏里的成装」。
3. 打分：成装给某个装备位的价值 = 该阵容里这个弈子带这件装备的收缩名次增益（负数越好），
   出场率高的组合额外加一点分，体现「高分段共识」。
4. 分配：贪心，每次选当前分数最好的「装备 → 弈子」，用掉对应散件，直到散件用完或没有正收益。
   每个弈子最多 3 件装备。

还会给出每个装备位的「毕业装备」（出场率最高的 3 件），玩家没合够散件时也知道该攒什么。
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from ..analytics.items import CarrierItems
from ..ranking.comp_ranker import CompScore
from ..state.game_state import GameState

CONSENSUS_BONUS = 0.3  # 出场率 100% 的组合额外 −0.3 名，出场率 50% 则 −0.15
MAX_ITEMS = 3


@dataclass
class ItemAction:
    item: str
    components: tuple[str, ...]  # 空 = 装备栏里已经是成装
    character_id: str
    score: float  # 越小越好（预计名次变化）
    frequency: float
    n: int


@dataclass
class ItemPlan:
    comp_id: int | None
    comp_name: str | None
    actions: list[ItemAction] = field(default_factory=list)
    targets: dict[str, list[str]] = field(default_factory=dict)  # 装备位 -> 毕业装备


def _value(carrier: CarrierItems, item: str) -> tuple[float, float, int] | None:
    for s in carrier.items:
        if s.item == item:
            return s.delta - CONSENSUS_BONUS * s.frequency, s.frequency, s.n
    return None


def plan_items(
    state: GameState,
    comps: list[CompScore],
    stats: dict[int, list[CarrierItems]],
    recipes: dict[str, tuple[str, str]],
) -> ItemPlan:
    if not comps or comps[0].comp_id not in stats:
        return ItemPlan(None, None)
    top = comps[0]
    carriers = stats[top.comp_id]
    plan = ItemPlan(
        top.comp_id, top.name, targets={c.character_id: [s.item for s in c.items[:3]] for c in carriers}
    )

    held = Counter()  # 弈子已经带了几件装备
    for u in state.owned_units():
        held[u.character_id] = max(held[u.character_id], len(u.items))
    pool = Counter(state.item_bench)
    components = {c for r in recipes.values() for c in r}

    while True:
        best: ItemAction | None = None
        candidates = [(it, ()) for it in pool if it not in components]
        candidates += [(it, comp) for it, comp in recipes.items() if _can_make(pool, comp)]
        for item, parts in candidates:
            for c in carriers:
                if held[c.character_id] >= MAX_ITEMS:
                    continue
                v = _value(c, item)
                if v is None or v[0] >= 0:
                    continue
                if best is None or v[0] < best.score:
                    best = ItemAction(item, parts, c.character_id, round(v[0], 3), v[1], v[2])
        if best is None:
            return plan
        plan.actions.append(best)
        held[best.character_id] += 1
        for part in best.components or (best.item,):
            pool[part] -= 1
            if pool[part] == 0:
                del pool[part]


def _can_make(pool: Counter, components: tuple[str, str]) -> bool:
    need = Counter(components)
    return all(pool[c] >= k for c, k in need.items())

"""商店买卡提示：这一轮商店里哪几张该买。

一张卡的价值 = Σ_阵容 阵容权重 × 这张卡在该阵容里的重要度
- 阵容权重：和海克斯排序一样，对阵容排序分做 softmax（当前局面可能走的几个阵容）。
- 重要度：核心卡 = 它在该阵容里的出场率；常见的灵活位（flex）= 0.3；无关 = 0。
- 已经够星了（手里的张数达到该阵容常见星级）就不再加分，避免提示买多余的卡。

另外，买了就能升星（凑满 3 张 / 9 张）的卡额外标出来，哪怕它不在推荐阵容里，
升星本身也是战力，前期尤其重要。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..analytics.comps import Archetype
from ..augments.ranker import comp_weights
from ..state.game_state import GameState
from .comp_ranker import CompScore, owned_copies
from .pool import STAR_COPIES

FLEX_IMPORTANCE = 0.3
BUY = 0.5
MAYBE = 0.2


@dataclass
class ShopSlotAdvice:
    slot: int
    character_id: str
    action: str  # "buy" | "maybe" | "skip"
    value: float
    for_comp: str | None  # 主要是为哪个阵容买
    upgrades: bool  # 买了立刻升星


def advise_shop(state: GameState, comps: list[CompScore], library: list[Archetype]) -> list[ShopSlotAdvice]:
    by_id = {c.comp_id: c for c in library}
    weights = comp_weights(comps)
    owned = owned_copies(state)
    out = []
    for slot, cid in enumerate(state.shop):
        if not cid:
            continue
        value, best, best_part = 0.0, None, 0.0
        for comp_id, w in weights:
            comp = by_id.get(comp_id)
            if comp is None:
                continue
            importance = 0.0
            for u in comp.core_units:
                if u.character_id == cid and owned[cid] < STAR_COPIES[u.typical_star]:
                    importance = u.frequency
            if not importance and cid in comp.flex_units:
                importance = FLEX_IMPORTANCE
            part = w * importance
            value += part
            if part > best_part:
                best, best_part = comp.name, part
        # 按 1 星张数折算：手里 1 星凑到 3 张就合成（3、6 张合 2 星，9 张合 3 星）
        upgrades = (owned[cid] + 1) % 3 == 0 and owned[cid] + 1 <= 9
        action = "buy" if value >= BUY or upgrades else "maybe" if value >= MAYBE else "skip"
        out.append(ShopSlotAdvice(slot, cid, action, round(value, 3), best, upgrades))
    return out

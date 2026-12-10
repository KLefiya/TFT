"""转型提醒：现在走的阵容明显不如另一个能走的阵容时，提醒该转了。

- 「现在走的阵容」= 排序结果里和手牌重合度最高的那个（重合度 < 0.3 说明还没定型，不提醒）。
- 「更好的阵容」= 排序第一名。只有两者不同、而且预计名次好出 PIVOT_MARGIN 名以上才提醒，
  小差距不值得承担转型的代价（卖卡亏钱、过渡期战力下降）。
- 阶段越晚，转型越贵：第 4 阶段以后门槛提高到 LATE_MARGIN，并在理由里写明。

阵容排序本身已经有防抖（RankStabilizer），所以这里拿到的第一名是稳定之后的结果，
不会因为一次刷新就提醒转型。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..state.game_state import GameState
from .comp_ranker import CompScore

MIN_COMMIT_OVERLAP = 0.3
PIVOT_MARGIN = 0.5
LATE_MARGIN = 1.0
LATE_STAGE = 4


@dataclass
class PivotAdvice:
    current: str
    target: str
    current_placement: float
    target_placement: float
    gain: float  # 预计名次提前多少
    target_missing: int  # 转过去还缺几张核心卡
    target_gold: float  # 大概还要花多少金币
    late: bool


def advise_pivot(state: GameState, comps: list[CompScore]) -> PivotAdvice | None:
    if len(comps) < 2:
        return None
    current = max(comps, key=lambda c: c.overlap)
    best = comps[0]
    if current.overlap < MIN_COMMIT_OVERLAP or best.comp_id == current.comp_id:
        return None
    late = (state.stage or 0) >= LATE_STAGE
    gain = current.est_placement - best.est_placement
    if gain < (LATE_MARGIN if late else PIVOT_MARGIN):
        return None
    return PivotAdvice(
        current=current.name,
        target=best.name,
        current_placement=round(current.est_placement, 2),
        target_placement=round(best.est_placement, 2),
        gain=round(gain, 2),
        target_missing=len(best.missing),
        target_gold=round(best.expected_gold),
        late=late,
    )

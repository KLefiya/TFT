"""运营节奏：该升级、D 牌还是存钱。

Riot API 只有终局数据，没有逐回合的金币和等级，所以「什么时候做什么」没法直接从数据学。
这里分两部分：
1. 从数据学「目标」：推荐阵容在高分段的平均终局等级（目标等级），以及打法类型——
   核心卡里有 1–3 费卡常见 3 星的是「赌狗」（在对应等级慢 D），否则是「运营」（升人口找 4、5 费）。
2. 用社区通行的节奏表决定「时机」：标准升级节奏（2-1 到 4 级、3-2 到 6 级、4-1 到 7 级、
   4-2 到 8 级……）和利息规则（每 10 块 1 块利息，最多 5 块，所以 50 块以上才动钱）。

输出一个动作（level / roll / save / roll_down）和一句理由。这是规则系统，
有了逐回合数据（Overwolf 录到的对局）以后可以换成学出来的策略。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..analytics.comps import Archetype
from ..state.game_state import GameState
from .comp_ranker import CompScore, owned_copies
from .pool import STAR_COPIES

# 社区标准升级节奏：到这个阶段时应该达到的等级（运营阵容）
STANDARD_CURVE = [((2, 1), 4), ((2, 5), 5), ((3, 2), 6), ((4, 1), 7), ((4, 2), 8), ((5, 1), 9)]
REROLL_LEVEL_BY_COST = {1: 5, 2: 6, 3: 7}  # 赌狗阵容在几级慢 D
INTEREST_CAP_GOLD = 50
LOW_HP = 30  # 血量低于这个就该全力 D 牌稳血


@dataclass
class EconomyAdvice:
    action: str  # "level" | "roll" | "save" | "roll_down"
    reason: str
    style: str  # "reroll" | "fast"
    target_level: int
    roll_level: int  # 主要在几级 D 牌
    interest: int


def comp_style(comp: Archetype) -> tuple[str, int]:
    """(打法, 在几级 D 牌)。"""
    reroll_costs = [u.cost for u in comp.core_units if u.typical_star >= 3 and u.cost and u.cost <= 3]
    if reroll_costs:
        return "reroll", REROLL_LEVEL_BY_COST[min(reroll_costs)]
    target = round(comp.avg_level or 8)
    return "fast", max(7, min(target, 9))


def expected_level(stage: int | None, round_: int | None) -> int:
    if stage is None:
        return 1
    level = 3
    for (s, r), lv in STANDARD_CURVE:
        if (stage, round_ or 1) >= (s, r):
            level = lv
    return level


def advise_economy(
    state: GameState, comps: list[CompScore], library: list[Archetype]
) -> EconomyAdvice | None:
    if not comps:
        return None
    comp = next((c for c in library if c.comp_id == comps[0].comp_id), None)
    if comp is None:
        return None
    style, roll_level = comp_style(comp)
    target = max(roll_level, round(comp.avg_level or roll_level))
    interest = min(state.gold // 10, 5)
    owned = owned_copies(state)
    missing_carries = [
        u.character_id
        for u in comp.core_units
        if u.typical_star >= 3 and owned[u.character_id] < STAR_COPIES[u.typical_star]
    ]

    def advice(action: str, reason: str) -> EconomyAdvice:
        return EconomyAdvice(action, reason, style, target, roll_level, interest)

    if state.hp <= LOW_HP and state.gold > 0:
        return advice("roll_down", f"血量 {state.hp}，先把钱花在 D 牌上稳住血量，利息先不要了。")
    if style == "reroll" and state.level >= roll_level and missing_carries:
        if state.gold > INTEREST_CAP_GOLD:
            return advice(
                "roll", f"赌狗阵容，在 {roll_level} 级慢 D：只花 {INTEREST_CAP_GOLD} 块以上的钱，保住利息。"
            )
        return advice(
            "save", f"赌狗阵容，主 C 还没三星：先存到 {INTEREST_CAP_GOLD} 块，之后只花多出来的钱慢 D。"
        )
    if state.level < roll_level and style == "reroll":
        return advice("level" if state.gold >= 4 else "save", f"赌狗阵容，目标是 {roll_level} 级开始慢 D。")
    if state.level < min(expected_level(state.stage, state.round), target):
        if state.gold >= 4:
            return advice("level", f"按标准节奏这个阶段该到 {expected_level(state.stage, state.round)} 级。")
    if style == "fast" and state.level >= roll_level and state.gold >= 30:
        return advice("roll_down", f"已经到 {roll_level} 级，可以 D 牌找 4、5 费核心卡。")
    if state.gold < INTEREST_CAP_GOLD:
        return advice("save", f"存钱到 50 吃满利息（现在每回合 +{interest}）。")
    return advice(
        "level" if state.level < target else "roll",
        f"钱已经够 50，多出来的部分用来{'升级' if state.level < target else 'D 牌'}。",
    )

"""海克斯排序：把效果价值按「当前局面可能走的阵容」加权求和。

    海克斯分数 = Σ_阵容 P(阵容 | 当前局面) × Σ_效果 效果在该阵容下的价值  +  人工覆盖修正

- P(阵容 | 当前局面)：取阵容排序的前几名，对「预计名次」做 softmax（预计名次越小权重越大）。
  阶段 2 会换成模型 A 的输出。
- 效果价值：来自 valuation.EffectValues，比如「+1 某羁绊」在用这个羁绊的阵容里很值钱，
  在别的阵容里几乎为 0，这就是同一个海克斯在不同局面下排序会变的原因。
- 定不了价的效果（纯战斗属性等）记为 0，并在结果里标出「有未建模效果」，
  对应的海克斯可以在人工覆盖表里补一个修正值。

分数单位是「预计名次变化」，负数越小越好，例如 −0.4 表示预计名次提前 0.4 名。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from ..ranking.comp_ranker import CompScore
from .effects import AugmentTags, Effect
from .valuation import (
    COMPONENT_ITEM_RATIO,
    DEFAULT_REMAINING_ROUNDS,
    REROLL_GOLD,
    SPECIAL_ITEM_RATIO,
    UNITS_PER_TRAIT_TIER,
    XP_PER_LEVEL_MIDGAME,
    EffectValues,
)

MAX_GOLD_PER_ROUND = 5
UNMODELED = {"combat_stat", "other"}


def delay_discount(delay_rounds: int | None, half_life: float) -> float:
    """延后到手的奖励打折：每等 half_life 个回合价值减半。

    理由：等待期间海克斯不提供任何战力，要多掉血、可能连败甚至被淘汰；而别的海克斯现在就生效。
    半衰期是假设（默认见 EffectValues.delay_half_life），
    用 `tft check-augments --half-life` 对照公开榜单检验。"""
    if not delay_rounds or delay_rounds <= 0:
        return 1.0
    return 0.5 ** (delay_rounds / half_life)


def effect_value(e: Effect, comp_id: int | None, v: EffectValues) -> float:
    return _base_value(e, comp_id, v) * delay_discount(e.delay_rounds, v.delay_half_life)


def _base_value(e: Effect, comp_id: int | None, v: EffectValues) -> float:
    match e.kind:
        case "trait_bonus":
            return v.trait_value(e.target or "", comp_id) * e.amount / UNITS_PER_TRAIT_TIER
        case "completed_item":
            return v.item_value(comp_id) * e.amount
        case "item_component":
            return v.item_value(comp_id) * e.amount * COMPONENT_ITEM_RATIO
        case "special_item":
            return v.item_value(comp_id) * e.amount * SPECIAL_ITEM_RATIO
        case "gold_now":
            return v.gold_value(comp_id) * e.amount
        case "gold_over_time":
            # 旧标签把「到 9 级给 27 金」这种一次性金币也标成了 gold_over_time，乘 10 回合会放大 10 倍。
            # TFT 里每回合给的金币从不超过几块，所以没写回合数且数额偏大时按一次性算
            if e.rounds is None and e.amount > MAX_GOLD_PER_ROUND:
                return v.gold_value(comp_id) * e.amount
            return v.gold_value(comp_id) * e.amount * (e.rounds or DEFAULT_REMAINING_ROUNDS)
        case "xp_now":
            return v.per_level * e.amount / XP_PER_LEVEL_MIDGAME
        case "xp_over_time":
            return v.per_level * e.amount / XP_PER_LEVEL_MIDGAME * (e.rounds or DEFAULT_REMAINING_ROUNDS)
        case "free_rerolls":
            return v.gold_value(comp_id) * e.amount * REROLL_GOLD
        case "unit_grant":
            cost = int(e.target) if e.target and e.target.isdigit() else 3
            return v.gold_value(comp_id) * cost * e.amount
    return 0.0


def comp_weights(comps: list[CompScore], temperature: float = 0.5) -> list[tuple[int, float]]:
    """预计名次 -> 概率（softmax）。temperature 越小越集中在第一名。"""
    if not comps:
        return []
    logits = [-c.sort_key / temperature for c in comps]  # 学习型排序时用排序分（含可达性）
    m = max(logits)
    exps = [math.exp(x - m) for x in logits]
    total = sum(exps)
    return [(c.comp_id, e / total) for c, e in zip(comps, exps, strict=True)]


@dataclass
class AugmentScore:
    api_name: str
    name: str | None
    delta_placement: float
    unmodeled: bool
    breakdown: list[dict] = field(default_factory=list)  # 每个效果贡献多少，供前端和 LLM 解释


def score_augment(
    tags: AugmentTags,
    weights: list[tuple[int, float]],
    values: EffectValues,
    overrides: dict[str, dict] | None = None,
    name: str | None = None,
) -> AugmentScore:
    weights = weights or [(None, 1.0)]  # 没有阵容信息时按全局价值算
    breakdown = []
    total = 0.0
    for e in tags.effects:
        val = sum(w * effect_value(e, cid, values) for cid, w in weights)
        total += val
        item = {"kind": e.kind, "target": e.target, "amount": e.amount, "value": round(val, 3)}
        if e.delay_rounds:
            item["delay_rounds"] = e.delay_rounds
        breakdown.append(item)
    ov = (overrides or {}).get(tags.api_name)
    if ov:
        total += ov.get("delta", 0.0)
        breakdown.append(
            {"kind": "manual_override", "value": ov.get("delta", 0.0), "reason": ov.get("reason")}
        )
    unmodeled = any(e.kind in UNMODELED for e in tags.effects) and not ov
    return AugmentScore(tags.api_name, name, round(total, 3), unmodeled, breakdown)


def rank_options(
    options: list[str],
    tags: dict[str, AugmentTags],
    weights: list[tuple[int, float]],
    values: EffectValues,
    overrides: dict[str, dict] | None = None,
    names: dict[str, str] | None = None,
) -> list[AugmentScore]:
    """3 选 1：给实际出现的选项排序。没有标签的海克斯排在最后并标为未建模。"""
    out = []
    for api in options:
        if api in tags:
            out.append(score_augment(tags[api], weights, values, overrides, (names or {}).get(api)))
        else:
            out.append(AugmentScore(api, (names or {}).get(api), 0.0, True))
    return sorted(out, key=lambda s: (s.unmodeled and s.delta_placement == 0, s.delta_placement))


_TIER_SUFFIX = re.compile(r"(?:_|\b)(I{1,3}|1|2|3)$")


def augment_tier(api_name: str) -> int | None:
    """从 API 名推断品质：结尾 I / II / III（或 1/2/3）分别是白银 / 黄金 / 棱彩。推断不出返回 None。"""
    m = _TIER_SUFFIX.search(api_name)
    if not m:
        return None
    return {"I": 1, "II": 2, "III": 3, "1": 1, "2": 2, "3": 3}[m.group(1)]


def prerank(
    catalog: list[dict],
    tags: dict[str, AugmentTags],
    weights: list[tuple[int, float]],
    values: EffectValues,
    overrides: dict[str, dict] | None = None,
    top_n: int = 10,
) -> dict[str, list[AugmentScore]]:
    """选择前的三列预排序：白银 / 黄金 / 棱彩各列出前 top_n。"""
    columns: dict[str, list[AugmentScore]] = {"silver": [], "gold": [], "prismatic": [], "unknown": []}
    key = {1: "silver", 2: "gold", 3: "prismatic", None: "unknown"}
    for a in catalog:
        api = a["api_name"]
        if api not in tags:
            continue
        tier = a.get("tier") or augment_tier(api)
        columns[key[tier]].append(score_augment(tags[api], weights, values, overrides, a.get("name")))
    return {k: sorted(v, key=lambda s: s.delta_placement)[:top_n] for k, v in columns.items() if v}

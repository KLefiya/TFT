"""从排序结果里抽取证据。证据是扁平的字典，LLM 只能引用这里出现的数字。"""

from __future__ import annotations

from ..augments.ranker import AugmentScore, comp_weights
from ..ranking.comp_ranker import CompScore

EFFECT_LABELS = {
    "trait_bonus": "羁绊",
    "completed_item": "成装",
    "item_component": "散件",
    "special_item": "特殊装备",
    "gold_now": "金币",
    "gold_over_time": "持续金币",
    "xp_now": "经验",
    "xp_over_time": "持续经验",
    "free_rerolls": "免费刷新",
    "unit_grant": "送弈子",
    "combat_stat": "战斗属性",
    "other": "其他",
    "manual_override": "人工修正",
}


def _main_effect(score: AugmentScore) -> dict | None:
    if not score.breakdown:
        return None
    best = min(score.breakdown, key=lambda b: b["value"])  # 负数越小越好
    label = EFFECT_LABELS.get(best["kind"], best["kind"])
    if best.get("target"):
        label = f"{label}（{best['target']}）"
    return {"label": label, "delta": round(best["value"], 2)}


def augment_options_evidence(options: list[AugmentScore], comps: list[CompScore]) -> dict:
    """海克斯 3 选 1 的证据。delta 是预计名次变化（负数 = 名次提前）。"""
    weights = dict(comp_weights(comps))
    top_comp = comps[0] if comps else None
    return {
        "kind": "augment_options",
        "basis_comp": top_comp.name if top_comp else None,
        "basis_comp_weight_pct": round(weights[top_comp.comp_id] * 100) if top_comp else None,
        "options": [
            {
                "rank": i + 1,
                "name": s.name or s.api_name,
                "delta": round(s.delta_placement, 2),
                "main_effect": _main_effect(s),
                "unmodeled": s.unmodeled,
            }
            for i, s in enumerate(options)
        ],
    }


def comp_evidence(comps: list[CompScore]) -> dict:
    """阵容推荐的证据：第一名阵容的样本量、平均名次、重合度和还要花的钱。"""
    if not comps:
        return {"kind": "comps", "options": []}
    return {
        "kind": "comps",
        "options": [
            {
                "rank": i + 1,
                "name": c.name,
                "est_placement": round(c.est_placement, 2),
                "overlap_pct": round(c.overlap * 100),
                "expected_gold": round(c.expected_gold),
                "games": c.evidence.get("sample_size"),
                "avg_placement": c.evidence.get("avg_placement"),
                "top4_rate_pct": round(c.evidence["top4_rate"] * 100)
                if c.evidence.get("top4_rate") is not None
                else None,
            }
            for i, c in enumerate(comps[:3])
        ],
    }

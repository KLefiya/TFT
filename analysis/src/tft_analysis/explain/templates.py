"""模板句：不调 LLM、零延迟、一定正确。LLM 不可用或校验失败时用它。"""

from __future__ import annotations


def _delta_phrase(delta: float) -> str:
    if delta < 0:
        return f"预计名次提前 {abs(delta):.2f} 名"
    if delta > 0:
        return f"预计名次推后 {delta:.2f} 名"
    return "对预计名次没有可量化的影响"


def render(evidence: dict) -> str:
    opts = evidence.get("options") or []
    if not opts:
        return ""
    best = opts[0]
    if evidence["kind"] == "augment_options":
        text = f"推荐「{best['name']}」：{_delta_phrase(best['delta'])}"
        if best.get("main_effect"):
            text += f"，主要来自{best['main_effect']['label']}"
        if evidence.get("basis_comp"):
            text += f"（按 {evidence['basis_comp']} 估算，权重 {evidence['basis_comp_weight_pct']}%）"
        if best.get("unmodeled"):
            text += "；该海克斯有无法量化的效果，仅供参考"
        return text + "。"
    if evidence["kind"] == "comps":
        return (
            f"推荐 {best['name']}：预计第 {best['est_placement']:.2f} 名，"
            f"已有核心卡 {best['overlap_pct']}%，还需约 {best['expected_gold']} 金币。"
        )
    return ""

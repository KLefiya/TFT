"""给对局数据定不了价的海克斯补一个值（自动生成的人工覆盖表）。

纯战斗属性（Glass Cannon）、规则改变（Prismatic Ticket）这类海克斯，效果在终局棋盘上看不到，
所以效果定价给它们 0 分，排序时它们被夹在中间，既不推荐也不排除。

补值规则：看公开榜单把它放在哪一档，取「同品质、同一档、而且我们能定价」的海克斯的中位价值。
意思是「我们不知道它值多少，就当它和榜单上同档的其他海克斯差不多」。
- 只补「全部效果都是 combat_stat / other」的海克斯，能定价的一律不碰，榜单不会覆盖模型。
- 补出来的行带 auto=true，重新生成时只替换这些行；手写的行（没有 auto）保留。
- 这些海克斯的分数来自榜单，所以 check-augments 算相关性时要把它们排除，否则是拿答案对答案。
"""

from __future__ import annotations

from statistics import median

from .effects import AugmentTags
from .ranker import UNMODELED, augment_tier, score_augment
from .valuation import EffectValues

MIN_PEERS = 3  # 同档同品质至少几个能定价的海克斯，才拿它们的中位数


def unpriceable(tags: AugmentTags) -> bool:
    return not tags.effects or all(e.kind in UNMODELED for e in tags.effects)


def fill_overrides(
    tags: dict[str, AugmentTags],
    values: EffectValues,
    catalog: list[dict],
    consensus: dict[str, float],
    existing: dict[str, dict] | None = None,
) -> dict[str, dict]:
    """consensus：{API 名: 公开榜单平均档位}（越小越强）。返回新的覆盖表（手写行 + 新的自动行）。"""
    manual = {k: v for k, v in (existing or {}).items() if not v.get("auto")}
    rarity = {a["api_name"]: a.get("tier") or augment_tier(a["api_name"]) for a in catalog}
    names = {a["api_name"]: a.get("name") or a["api_name"] for a in catalog}
    priced: dict[tuple[int | None, int], list[float]] = {}
    for api, t in tags.items():
        if api in consensus and not unpriceable(t):
            key = (rarity.get(api), round(consensus[api]))
            priced.setdefault(key, []).append(score_augment(t, [], values).delta_placement)
    out = dict(manual)
    for api, t in tags.items():
        if api in manual or api not in consensus or not unpriceable(t):
            continue
        tier = round(consensus[api])
        peers = priced.get((rarity.get(api), tier), [])
        if len(peers) < MIN_PEERS:
            continue
        out[api] = {
            "delta": round(median(peers), 3),
            "reason": f"对局数据定不了价，取榜单同品质同档（{tier}）{len(peers)} 个海克斯的中位价值",
            "auto": True,
            "name": names.get(api),
        }
    return out

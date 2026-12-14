"""给对局数据定不了价的海克斯补一个值（自动生成的人工覆盖表）。

纯战斗属性（Glass Cannon）、规则改变（Prismatic Ticket）这类海克斯，效果在终局棋盘上看不到，
所以效果定价给它们 0 分，排序时它们被夹在中间，既不推荐也不排除。

补值规则：看公开榜单把它放在哪一档，取「同品质、同一档、而且我们能定价」的海克斯的中位价值。
意思是「我们不知道它值多少，就当它和榜单上同档的其他海克斯差不多」。
- 只补带 combat_stat / other 效果的海克斯；所有效果都能定价的一律不碰，榜单不会覆盖模型。
- 补出来的行带 auto=true，重新生成时只替换这些行；手写的行（没有 auto）保留。
- 这些海克斯的分数来自榜单，所以 check-augments 算相关性时要把它们排除，否则是拿答案对答案。
"""

from __future__ import annotations

from statistics import median

from .effects import AugmentTags
from .ranker import UNMODELED, augment_tier, score_augment
from .valuation import EffectValues

MIN_PEERS = 3  # 同档同品质至少几个能定价的海克斯，才拿它们的中位数


def unmodeled_effects(tags: AugmentTags) -> list:
    return [e for e in tags.effects if e.kind in UNMODELED]


def fill_overrides(
    tags: dict[str, AugmentTags],
    values: EffectValues,
    catalog: list[dict],
    consensus: dict[str, float],
    existing: dict[str, dict] | None = None,
) -> dict[str, dict]:
    """consensus：{API 名: 公开榜单平均档位}（越小越强）。返回新的覆盖表（手写行 + 新的自动行）。

    参照值 = 榜单同品质、同一档、所有效果都能定价的海克斯的中位分数。按没定价那部分的方向处理：
    - 全部效果都定不了价：直接取参照值。
    - 定不了价的部分是好处（Pandora's Bench 的变卡、英雄强化、送随机棱彩）：
      已定价部分和参照值取更好的那个。已定价部分已经比同档好，就不动它。
    - 定不了价的部分是坏处（Duplicator Deal 不能合三星、Solo Leveling 只上 1 个弈子）：
      已定价部分和参照值取更差的那个，免得只算好处把它排到最前面。
    - 好坏都有：取参照值。
    """
    manual = {k: v for k, v in (existing or {}).items() if not v.get("auto")}
    rarity = {a["api_name"]: a.get("tier") or augment_tier(a["api_name"]) for a in catalog}
    names = {a["api_name"]: a.get("name") or a["api_name"] for a in catalog}
    score = {api: score_augment(t, [], values).delta_placement for api, t in tags.items()}
    peers: dict[tuple[int | None, int], list[float]] = {}
    for api, t in tags.items():
        if api in consensus and t.effects and not unmodeled_effects(t):
            peers.setdefault((rarity.get(api), round(consensus[api])), []).append(score[api])
    out = dict(manual)
    for api, t in tags.items():
        unknown = unmodeled_effects(t)
        if api in manual or api not in consensus or (t.effects and not unknown):
            continue
        tier = round(consensus[api])
        group = peers.get((rarity.get(api), tier), [])
        if len(group) < MIN_PEERS:
            continue
        ref, priced = median(group), score[api]
        if len(unknown) == len(t.effects):
            total, how = ref, "全部效果定不了价，取"
        elif all(e.amount >= 0 for e in unknown):
            total, how = min(priced, ref), "定不了价的部分是好处，至少按"
        elif all(e.amount < 0 for e in unknown):
            total, how = max(priced, ref), "定不了价的部分是坏处，最多按"
        else:
            total, how = ref, "好坏都有定不了价的，取"
        if abs(total - priced) < 1e-9:  # 已定价部分本身就合理：不动，也就仍然参与 check-augments 的验证
            continue
        out[api] = {
            "delta": round(total - priced, 3),
            "reason": f"{how}榜单同品质同档（{tier}）{len(group)} 个海克斯的中位价值 {ref:+.2f}",
            "auto": True,
            "name": names.get(api),
        }
    return out

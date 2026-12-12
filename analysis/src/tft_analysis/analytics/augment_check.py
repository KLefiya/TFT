"""海克斯排序 vs 公开强度榜：我们的全局排序和几个社区榜单一致到什么程度。

海克斯没有真实标签（对局 API 里没有海克斯），所以只能和公开榜单比。但榜单彼此之间也不一致，
所以先算「榜单之间」的相关系数作为天花板：我们和榜单的相关性接近榜单彼此的相关性，就算合格。

- 每个来源单独算 Spearman，再和「共识」（至少两个来源都评过的海克斯取平均档位）算一次。
- 同品质内再算一次：实际选海克斯时三个选项同品质，跨品质的排序意义不大。
- 列出和共识分歧最大的海克斯，作为人工覆盖表（augment_overrides.json）的候选。

参考表在 static_data/reference/set{N}_augment_strength.csv（列 name,source,tier），人工读网页整理。
"""

from __future__ import annotations

import itertools
import math
import re
from collections import defaultdict
from statistics import mean

from scipy.stats import rankdata, spearmanr

from ..augments.effects import AugmentTags
from ..augments.ranker import augment_tier, score_augment
from ..augments.valuation import EffectValues
from ..static_data.reference import REF_DIR, _lookup, _name_index, _rows

TIER_SCORE = {"S+": 0.5, "S": 1, "A": 2, "B": 3, "C": 4, "D": 5}  # 越小越强，和 delta_placement 同向
RARITY = {1: "silver", 2: "gold", 3: "prismatic"}


def _rho(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 5:
        return None
    r = spearmanr(xs, ys).statistic
    return None if math.isnan(r) else round(float(r), 3)


def load_strength_table(catalog: list[dict], set_number: int) -> dict[str, dict[str, float]]:
    """{来源: {海克斯 API 名: 档位分}}。名字对不上 ID 的行跳过。"""
    index = _name_index(catalog)
    out: dict[str, dict[str, float]] = defaultdict(dict)
    for r in _rows(f"set{set_number}_augment_strength.csv"):
        api = _lookup(index, r["name"])
        if api and r["tier"] in TIER_SCORE:
            out[r["source"]][api] = TIER_SCORE[r["tier"]]
    return dict(out)


def consensus_of(table: dict[str, dict[str, float]]) -> dict[str, float]:
    """至少两个来源都评过的海克斯，取平均档位。"""
    pooled: dict[str, list[float]] = defaultdict(list)
    for scores in table.values():
        for api, s in scores.items():
            pooled[api].append(s)
    return {api: mean(v) for api, v in pooled.items() if len(v) >= 2}


def set_number_of(catalog: list[dict]) -> int | None:
    """海克斯目录属于第几赛季：先看 tag-augments 写进去的 set 字段，再看 TFT19_ 这种 ID 前缀；
    Data Dragon 的 ID 是 DA_ 开头、看不出赛季，旧目录也没有 set 字段，这时用有强度参考表的最新赛季
    （参考表按名字匹配，赛季不对的话几乎匹配不上，报告里的 n 会很小，一眼能看出来）。"""
    for a in catalog:
        if a.get("set"):
            return int(a["set"])
        m = re.match(r"TFT(\d+)_", a["api_name"])
        if m:
            return int(m.group(1))
    sets = [
        int(m.group(1))
        for p in REF_DIR.glob("set*_augment_strength.csv")
        if (m := re.match(r"set(\d+)_", p.name))
    ]
    return max(sets) if sets and catalog else None


def check_augments(
    tags: dict[str, AugmentTags],
    values: EffectValues,
    catalog: list[dict],
    table: dict[str, dict[str, float]],
    overrides: dict[str, dict] | None = None,
    top_disagreements: int = 15,
) -> dict:
    names = {a["api_name"]: a.get("name") or a["api_name"] for a in catalog}
    rarity = {a["api_name"]: a.get("tier") or augment_tier(a["api_name"]) for a in catalog}
    # 自动补值的海克斯分数来自榜单本身，拿来算相关性等于拿答案对答案，所以排除
    auto = {k for k, v in (overrides or {}).items() if v.get("auto")}
    ours = {
        api: score_augment(tags[api], [], values, overrides).delta_placement
        for api in names
        if api in tags and api not in auto
    }

    consensus = consensus_of(table)
    refs = {**table, "consensus": consensus}

    def compare(ref: dict[str, float]) -> dict:
        common = [a for a in ref if a in ours]
        by_rarity = {}
        for r, label in RARITY.items():
            sub = [a for a in common if rarity.get(a) == r]
            by_rarity[label] = {
                "n": len(sub),
                "spearman": _rho([ours[a] for a in sub], [ref[a] for a in sub]),
            }
        return {
            "n": len(common),
            "spearman": _rho([ours[a] for a in common], [ref[a] for a in common]),
            "by_rarity": by_rarity,
        }

    between = {}
    for a, b in itertools.combinations(sorted(table), 2):
        common = [x for x in table[a] if x in table[b]]
        between[f"{a}~{b}"] = {
            "n": len(common),
            "spearman": _rho([table[a][x] for x in common], [table[b][x] for x in common]),
        }

    # 分歧：两边各自转成 0~1 的排名百分位（0 最强），差得最多的列出来
    common = [a for a in consensus if a in ours]
    disagreements = []
    if common:
        pct_ours = rankdata([ours[a] for a in common]) / len(common)
        pct_ref = rankdata([consensus[a] for a in common]) / len(common)
        gaps = sorted(zip(common, pct_ours, pct_ref, strict=True), key=lambda t: -abs(t[1] - t[2]))
        for api, po, pr in gaps[:top_disagreements]:
            disagreements.append(
                {
                    "api_name": api,
                    "name": names.get(api),
                    "ours_delta": ours[api],
                    "ours_pct": round(float(po), 2),
                    "consensus_tier": round(consensus[api], 2),
                    "consensus_pct": round(float(pr), 2),
                    "unmodeled_only": all(e.kind in ("combat_stat", "other") for e in tags[api].effects),
                }
            )

    zero = sum(1 for v in ours.values() if v == 0)
    return {
        "augments": len(names),
        "tagged": len(ours),
        "zero_score": zero,
        "auto_filled": len(auto),
        "vs_source": {name: compare(ref) for name, ref in refs.items()},
        "between_sources": between,
        "disagreements": disagreements,
    }

"""用对局数据给「效果」定价：多一件成装 / 高一级 / 某羁绊多一层，平均名次能提升多少。

方法：组内回归（fixed effects）。
直接拿所有棋盘算「装备数和名次的关系」会被阵容差异污染：有的阵容天生吃装备多。
所以先把每个棋盘归到阵容库里最像的阵容，再在每个阵容内部比较：
同一套阵容里，装备多一件的人平均好多少名。具体做法是对 x 和名次都减去所在阵容的均值，
然后算斜率 slope = Σ(x−x̄)(y−ȳ) / Σ(x−x̄)²。

小样本处理：每个阵容自己的斜率会向「全部阵容合起来的斜率」收缩，样本越少收缩越多
（和阵容平均名次的贝叶斯收缩是同一个思想）。

必须说清楚的局限（面试会问）：
- 这是相关不是因果。最典型的是等级：早早被淘汰的人等级低，所以「等级和名次」的斜率会被夸大。
  这里把它当作基线，阶段 2 的条件名次模型和人工对照梯度表会修正它。
- 斜率按理不应为正（多一件装备不会让人变差），出现正值多半是噪声，这里截断为 0。
- 对局数据只有终局，没有「选海克斯那一刻」的状态，所以无法区分「第 2 阶段拿到」和「第 4 阶段拿到」。
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field

from ..analytics.comps import Archetype, Board
from ..ranking.pool import ShopRules
from .gold_value import gold_values

# 经济换算常数（近几个赛季的规则；新赛季要核对）
GOLD_PER_XP = 1.0  # 4 金买 4 经验
XP_PER_LEVEL_MIDGAME = 36  # 中期升一级大约需要的经验（6→7 约 36、7→8 约 48，取中间偏保守的值）
REROLL_GOLD = 2
COMPONENT_ITEM_RATIO = 0.5  # 一个散件约等于半件成装
SPECIAL_ITEM_RATIO = 1.5  # 神器 / 光明装备按 1.5 件成装计（假设，可在覆盖表里修正）
DEFAULT_REMAINING_ROUNDS = 10
DELAY_HALF_LIFE = 6.0  # 延后奖励每等 6 回合价值减半（假设，check-augments --half-life 可以对照榜单试别的值）
UNITS_PER_TRAIT_TIER = 2  # 多数羁绊每 2 个单位升一档，所以 +1 羁绊单位约等于半档  # 持续收益默认按 10 回合计
SHRINK_K = 100
UNIQUE_TRAIT = re.compile(r"Trait$")  # 弈子专属羁绊（DA_Teemo19_UniqueTrait），没有纹章
# 基础散件的 API 名多个赛季都没变过，直接写死
COMPONENTS = {
    f"TFT_Item_{n}"
    for n in (
        "BFSword",
        "RecurveBow",
        "NeedlesslyLargeRod",
        "TearOfTheGoddess",
        "ChainVest",
        "NegatronCloak",
        "GiantsBelt",
        "SparringGloves",
        "Spatula",
        "FryingPan",
    )
}  # 阵容内斜率向全局斜率收缩的强度（相当于 100 个棋盘的先验）


@dataclass
class EffectValues:
    """每种效果的价值，单位是「名次变化」，负数表示名次更靠前（更好）。"""

    per_level: float = 0.0
    per_item_global: float = 0.0
    per_item_by_comp: dict[int, float] = field(default_factory=dict)
    trait_global: dict[str, float] = field(default_factory=dict)
    trait_by_comp: dict[int, dict[str, float]] = field(default_factory=dict)
    samples: dict[str, int] = field(default_factory=dict)
    # 搜卡模拟定的金币价值（augments/gold_value.py）；没有时退回等级回归
    gold_global: float | None = None
    gold_by_comp: dict[int, float] = field(default_factory=dict)
    gold_detail: dict[int, dict] = field(default_factory=dict)
    delay_half_life: float = DELAY_HALF_LIFE
    comp_share: dict[int, float] = field(default_factory=dict)  # 各阵容占比，用于「不知道阵容」时取期望

    @property
    def per_gold(self) -> float:
        if self.gold_global is not None:
            return self.gold_global
        return self.per_level / (XP_PER_LEVEL_MIDGAME * GOLD_PER_XP)

    def gold_value(self, comp_id: int | None) -> float:
        if comp_id is not None and comp_id in self.gold_by_comp:
            return self.gold_by_comp[comp_id]
        return self.per_gold

    def item_value(self, comp_id: int | None) -> float:
        if comp_id is None:
            return self.per_item_global
        return self.per_item_by_comp.get(comp_id, self.per_item_global)

    def trait_value(self, trait: str | None, comp_id: int | None) -> float:
        """羁绊 +1 档的价值。trait 为空 = 随机纹章。"""
        if comp_id is None and self.comp_share:
            # 不知道玩家走什么阵容：按各阵容的出场率取期望。
            # 不能直接用 trait_global：那是「玩这个羁绊的人里，多一档好多少」，
            # 而纹章只对走这个羁绊的人有用（Jazz 纹章的全局值曾经高得离谱）。
            return sum(s * self.trait_value(trait, cid) for cid, s in self.comp_share.items())
        if not trait:
            # 随机纹章：在所有能出纹章的羁绊里平均（大多数落在用不上的羁绊上，价值 0）
            emblems = [t for t in self.trait_global if not UNIQUE_TRAIT.search(t)]
            return sum(self.trait_value(t, comp_id) for t in emblems) / len(emblems) if emblems else 0.0
        # 已知阵容但这个阵容不怎么用该羁绊：价值记为 0，而不是退回全局值。
        # （否则「法师纹章」在坦克阵容里也会被算得很值钱——测试里抓到过这个错误。）
        if comp_id is not None and comp_id in self.trait_by_comp:
            return self.trait_by_comp[comp_id].get(trait, 0.0)
        return self.trait_global.get(trait, 0.0)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> EffectValues:
        return cls(
            per_level=d["per_level"],
            per_item_global=d["per_item_global"],
            per_item_by_comp={int(k): v for k, v in d["per_item_by_comp"].items()},
            trait_global=d["trait_global"],
            trait_by_comp={int(k): v for k, v in d["trait_by_comp"].items()},
            samples=d.get("samples", {}),
            gold_global=d.get("gold_global"),
            gold_by_comp={int(k): v for k, v in d.get("gold_by_comp", {}).items()},
            gold_detail={int(k): v for k, v in d.get("gold_detail", {}).items()},
            delay_half_life=d.get("delay_half_life", DELAY_HALF_LIFE),
            comp_share={int(k): v for k, v in d.get("comp_share", {}).items()},
        )


def assign_comps(boards: list[Board], comps: list[Archetype], min_jaccard: float = 0.3) -> list[int | None]:
    """把每个棋盘归到核心卡最像的阵容；都不像就记为 None。"""
    cores = [(c.comp_id, {u.character_id for u in c.core_units}) for c in comps]
    out: list[int | None] = []
    for b in boards:
        units = {cid for cid, *_ in b.units}
        best, best_j = None, min_jaccard
        for cid, core in cores:
            j = len(units & core) / len(units | core) if core else 0.0
            if j >= best_j:
                best, best_j = cid, j
        out.append(best)
    return out


def _within_slope(rows: list[tuple[int, float, float]]) -> tuple[float, int]:
    """rows = (组, x, y)。返回组内回归斜率和样本数。"""
    by_group: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for g, x, y in rows:
        by_group[g].append((x, y))
    num = den = 0.0
    n = 0
    for pts in by_group.values():
        if len(pts) < 2:
            continue
        mx = sum(x for x, _ in pts) / len(pts)
        my = sum(y for _, y in pts) / len(pts)
        num += sum((x - mx) * (y - my) for x, y in pts)
        den += sum((x - mx) ** 2 for x, _ in pts)
        n += len(pts)
    return (num / den if den > 0 else 0.0), n


def _shrink(local: float, n: int, prior: float, k: float = SHRINK_K) -> float:
    return (n * local + k * prior) / (n + k)


def estimate_values(
    boards: list[Board], comps: list[Archetype], rules: ShopRules | None = None
) -> EffectValues:
    labels = assign_comps(boards, comps)
    data = [(lab, b) for lab, b in zip(labels, boards, strict=True) if lab is not None]
    v = EffectValues(samples={"boards": len(boards), "assigned": len(data)})
    if not data:
        return v
    v.comp_share = {cid: n / len(data) for cid, n in Counter(lab for lab, _ in data).items()}

    level_rows = [(lab, float(b.level), float(b.placement)) for lab, b in data if b.level]
    v.per_level = min(0.0, _within_slope(level_rows)[0])

    def item_count(b: Board) -> float:
        # 散件按半件成装算（终局棋盘上偶尔会有没合成的散件挂在弈子身上）
        return sum(COMPONENT_ITEM_RATIO if it in COMPONENTS else 1.0 for *_, items in b.units for it in items)

    item_rows = [(lab, item_count(b), float(b.placement)) for lab, b in data]
    v.per_item_global = min(0.0, _within_slope(item_rows)[0])
    for cid in {lab for lab, _ in data}:
        slope, n = _within_slope([r for r in item_rows if r[0] == cid])
        v.per_item_by_comp[cid] = min(0.0, _shrink(slope, n, v.per_item_global))

    # 羁绊：只在「这个羁绊在该阵容里常见」的组里估计，否则大多数棋盘都是 0 层，斜率没意义
    # 自变量是羁绊的激活档位（0、1、2……），所以得到的是「多一档」的价值
    traits = {t for _, b in data for t in b.trait_tiers}
    trait_rows: dict[str, list[tuple[int, float, float]]] = defaultdict(list)
    for lab, b in data:
        for t in traits:
            trait_rows[t].append((lab, float(b.trait_tiers.get(t, 0)), float(b.placement)))
    for t, rows in trait_rows.items():
        slope, n = _within_slope(rows)
        v.trait_global[t] = min(0.0, slope)
        by_comp: dict[int, list[tuple[int, float, float]]] = defaultdict(list)
        for r in rows:
            by_comp[r[0]].append(r)
        for cid, crow in by_comp.items():
            if sum(1 for _, x, _ in crow if x > 0) / len(crow) < 0.2:
                continue
            cs, cn = _within_slope(crow)
            v.trait_by_comp.setdefault(cid, {})[t] = min(0.0, _shrink(cs, cn, v.trait_global[t]))
    v.samples["traits"] = len(traits)
    if rules is not None:
        v.gold_global, v.gold_by_comp, v.gold_detail = gold_values(boards, labels, comps, rules)
    return v

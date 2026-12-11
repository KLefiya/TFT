"""装备统计：每个阵容里，每个主力弈子带什么装备、带了之后名次好多少。

    增益 = 带这件装备时该阵容的平均名次 − 该阵容的平均名次（负数 = 更好）

样本少的组合往 0 收缩：shrunk = raw × n / (n + K)。终局装备也受「活得久装备多」影响，
所以增益是相关性，用来在几件候选装备之间排序，不当作精确的名次承诺。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass

from ..augments.valuation import COMPONENTS, assign_comps
from .comps import Archetype, Board

SHRINK_K = 20
MIN_SAMPLES = 5  # 少于这个数的「弈子 + 装备」组合不记录
TOP_ITEMS_PER_UNIT = 6
MAX_CARRIERS = 3  # 每个阵容只记录装备最多的前几个弈子（主 C、副 C、主坦）


@dataclass
class ItemStat:
    item: str
    n: int
    frequency: float  # 该弈子在这个阵容里出场时带这件装备的比例
    delta: float  # 收缩后的名次增益


@dataclass
class CarrierItems:
    character_id: str
    items_per_board: float  # 平均每局带几件装备，用来判断谁是装备位
    items: list[ItemStat]


def item_stats(boards: list[Board], comps: list[Archetype]) -> dict[int, list[CarrierItems]]:
    labels = assign_comps(boards, comps)
    by_comp: dict[int, list[Board]] = defaultdict(list)
    for b, lab in zip(boards, labels, strict=True):
        if lab is not None:
            by_comp[lab].append(b)

    out: dict[int, list[CarrierItems]] = {}
    for comp in comps:
        members = by_comp.get(comp.comp_id, [])
        if not members:
            continue
        comp_avg = sum(b.placement for b in members) / len(members)
        appearances: dict[str, int] = defaultdict(int)
        item_count: dict[str, int] = defaultdict(int)
        with_item: dict[tuple[str, str], list[int]] = defaultdict(list)
        for b in members:
            for cid, _star, _rar, items in b.units:
                appearances[cid] += 1
                item_count[cid] += len(items)
                for it in set(items) - COMPONENTS:  # 散件不推荐，只统计成装
                    with_item[(cid, it)].append(b.placement)

        # 归类按相似度，不要求每张核心卡都在场，所以只看实际出场过的核心卡
        core = {u.character_id for u in comp.core_units if appearances[u.character_id]}
        carriers = sorted(core, key=lambda c: -item_count[c] / appearances[c])[:MAX_CARRIERS]
        result = []
        for cid in carriers:
            stats = []
            for (unit, it), places in with_item.items():
                n = len(places)
                if unit != cid or n < MIN_SAMPLES:
                    continue
                raw = sum(places) / n - comp_avg
                stats.append(
                    ItemStat(it, n, round(n / appearances[cid], 3), round(raw * n / (n + SHRINK_K), 3))
                )
            # 先按出场率排（高分段玩家的共识），再按增益
            stats.sort(key=lambda s: (-s.frequency, s.delta))
            result.append(
                CarrierItems(cid, round(item_count[cid] / appearances[cid], 2), stats[:TOP_ITEMS_PER_UNIT])
            )
        out[comp.comp_id] = result
    return out


def stats_to_json(stats: dict[int, list[CarrierItems]]) -> dict:
    return {str(k): [asdict(c) for c in v] for k, v in stats.items()}


def stats_from_json(d: dict) -> dict[int, list[CarrierItems]]:
    return {
        int(k): [
            CarrierItems(c["character_id"], c["items_per_board"], [ItemStat(**s) for s in c["items"]])
            for c in v
        ]
        for k, v in d.items()
    }


def translate_recipes(old: dict, new: dict) -> dict[str, tuple[str, str]]:
    """把旧来源的合成配方按装备显示名搬到新来源的 ID 上。

    Data Dragon 没有合成配方，但装备合成规则跨赛季基本不变（暴风大剑 + 负极斗篷 = 饮血剑），
    只是 ID 变了（TFT_Item_Bloodthirster -> DA_Bloodthirster）。所以用 CommunityDragon 的旧配方，
    按名字对上新 ID。三件装备里有一件名字对不上（新赛季删掉或改名），这条配方就丢掉，不猜。
    """
    old_name = {i["api_name"]: i.get("name") for i in old.get("items", [])}
    new_id: dict[str, str] = {}
    for i in new.get("items", []):
        if i.get("name"):
            new_id.setdefault(i["name"], i["api_name"])
    out = {}
    for item, (a, b) in recipes_from_static(old).items():
        ids = [new_id.get(old_name.get(x) or "") for x in (item, a, b)]
        if all(ids):
            out[ids[0]] = tuple(sorted(ids[1:]))
    return out


def recipes_from_static(static: dict) -> dict[str, tuple[str, str]]:
    """静态数据 -> {成装: (散件1, 散件2)}。只保留两件散件合成的装备。"""
    return {
        i["api_name"]: tuple(sorted(i["composition"]))
        for i in static.get("items", [])
        if len(i.get("composition") or []) == 2
    }

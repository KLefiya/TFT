"""阵容聚类：把成千上万个终局棋盘归并成几十个「原型阵容」。

为什么要聚类：玩家的阵容千变万化（同一套打法可能换一两张卡），直接按「完全相同的阵容」统计，
每种组合都只有几局，没有统计意义。聚类把相似的归为一类，再按类统计平均名次、前四率等。

做法（三步）：
1. 特征：每个棋盘变成一个向量，每个弈子一列（有=1），每个激活的羁绊一列（按激活程度 0–1）。
   羁绊特征让「同羁绊、换了一两张卡」的棋盘仍然靠得很近。
2. 降维：用 TruncatedSVD 压到几十维。原始向量有上百列且非常稀疏，直接算距离噪声大、也慢；
   降维相当于提取「主要打法方向」。（这一步和推荐系统里的矩阵分解是同一个思想。）
3. 密度聚类：HDBSCAN。相比 K-Means，它不用事先指定阵容个数，能自动把「不属于任何主流阵容」
   的棋盘标为噪声（label = -1），这正符合 TFT：总有一些人打得很杂。

聚类之后，对每一类统计：样本数、出场率、平均名次（含贝叶斯收缩与置信区间）、前四率、吃鸡率、
核心卡（类内出现率 ≥ 50%）、可替换卡（20%–50%）、主要羁绊、核心卡的常见星级与装备。
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np
from sklearn.cluster import HDBSCAN
from sklearn.decomposition import TruncatedSVD
from sklearn.preprocessing import normalize

from ..storage.db import Warehouse
from .stats import ci95, shrunk_mean

log = logging.getLogger(__name__)

# Riot 对局数据里 rarity 字段和费用的对应关系（不是连续的，这是 Riot 的历史遗留）
RARITY_TO_COST = {0: 1, 1: 2, 2: 3, 4: 4, 6: 5}


@dataclass
class Board:
    match_id: str
    puuid: str
    placement: int
    level: int | None
    units: list[tuple[str, int, int | None, list[str]]]  # (character_id, star, rarity, items)
    traits: dict[str, float]  # 羁绊名 -> 激活程度（tier_current / tier_total），用于聚类
    trait_tiers: dict[str, int] = field(default_factory=dict)  # 羁绊名 -> 当前激活档位，用于定价
    patch: str | None = None  # 推断出的版本号，用于新旧版本混合
    played_at: datetime | None = None


@dataclass
class CoreUnit:
    character_id: str
    frequency: float  # 在该阵容里出现的比例
    typical_star: int  # 该阵容里最常见的星级
    cost: int | None
    top_items: list[str] = field(default_factory=list)


@dataclass
class Archetype:
    comp_id: int
    name: str
    n: int
    play_rate: float
    avg_placement: float
    shrunk_avg_placement: float
    ci95: tuple[float, float]
    top4_rate: float
    win_rate: float
    avg_level: float | None
    core_units: list[CoreUnit]
    flex_units: list[str]
    main_traits: list[str]


def latest_set(wh: Warehouse) -> int | None:
    return wh.con.execute("SELECT max(tft_set_number) FROM matches").fetchone()[0]


def load_boards(
    wh: Warehouse, tiers: list[str] | None = None, set_number: int | None = None, patch: str | None = None
) -> list[Board]:
    """读出终局棋盘。

    - 默认只取最新赛季：不同赛季的弈子完全不同，混在一起会推荐当前版本不存在的卡。
    - patch 不为空时只取该版本（版本号由 matches_with_patch 视图推断）。
    - tiers 不为空时只取这些段位的玩家（采集表里查不到段位的对手会被排除）。
    """
    set_number = set_number or latest_set(wh)
    conds = ["m.tft_set_number = ?"]
    params: list = [set_number]
    if patch:
        conds.append("m.patch = ?")
        params.append(patch)
    if tiers:
        conds.append(f"p.player_tier IN ({','.join('?' for _ in tiers)})")
        params += list(tiers)
    tier_filter = "WHERE " + " AND ".join(conds)
    rows = wh.con.execute(
        f"""
        SELECT p.match_id, p.puuid, p.placement, p.level, m.patch, m.game_datetime,
               list(struct_pack(c := u.character_id, s := u.star, r := u.rarity, i := u.items)
                    ORDER BY u.slot) AS units
        FROM participants_with_tier p
        JOIN matches_with_patch m USING (match_id)
        JOIN units u USING (match_id, puuid)
        {tier_filter}
        GROUP BY ALL
        """,
        params,
    ).fetchall()
    trait_rows = wh.con.execute(
        "SELECT match_id, puuid, name, tier_current, tier_total FROM traits WHERE tier_current > 0"
    ).fetchall()
    traits: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
    tiers: dict[tuple[str, str], dict[str, int]] = defaultdict(dict)
    for mid, puuid, name, cur, total in trait_rows:
        traits[(mid, puuid)][name] = cur / total if total else 1.0
        tiers[(mid, puuid)][name] = cur
    return [
        Board(
            match_id=mid,
            puuid=puuid,
            placement=placement,
            level=level,
            units=[(u["c"], u["s"] or 1, u["r"], list(u["i"] or [])) for u in units],
            traits=traits.get((mid, puuid), {}),
            trait_tiers=tiers.get((mid, puuid), {}),
            patch=patch,
            played_at=played_at,
        )
        for mid, puuid, placement, level, patch, played_at, units in rows
    ]


def featurize(boards: list[Board]) -> tuple[np.ndarray, list[str]]:
    """棋盘 -> 稀疏特征矩阵（这里规模不大，直接用稠密数组，便于理解）。"""
    vocab: dict[str, int] = {}
    for b in boards:
        for cid, *_ in b.units:
            vocab.setdefault(f"u:{cid}", len(vocab))
        for t in b.traits:
            vocab.setdefault(f"t:{t}", len(vocab))
    X = np.zeros((len(boards), len(vocab)), dtype=np.float32)
    for i, b in enumerate(boards):
        for cid, *_ in b.units:
            X[i, vocab[f"u:{cid}"]] = 1.0
        for t, level in b.traits.items():
            X[i, vocab[f"t:{t}"]] = level
    return X, list(vocab)


def cluster_boards(
    boards: list[Board], *, n_components: int = 24, min_cluster_size: int | None = None, seed: int = 0
) -> np.ndarray:
    """返回每个棋盘的阵容编号，-1 表示噪声（不属于任何主流阵容）。"""
    X, _ = featurize(boards)
    n_components = max(2, min(n_components, X.shape[1] - 1, X.shape[0] - 1))
    Z = TruncatedSVD(n_components=n_components, random_state=seed).fit_transform(X)
    Z = normalize(Z)  # 归一化后欧氏距离等价于余弦距离：只看「方向」（打法），不看棋盘大小
    if min_cluster_size is None:
        # 至少 0.5% 的棋盘或 15 个才算一个阵容，太小的类统计不可靠
        min_cluster_size = max(15, len(boards) // 200)
    return HDBSCAN(min_cluster_size=min_cluster_size, min_samples=5, copy=True).fit_predict(Z)


def _core_set(members: list[Board], threshold: float = 0.5) -> set[str]:
    count: Counter[str] = Counter()
    for b in members:
        count.update({cid for cid, *_ in b.units})
    return {cid for cid, c in count.items() if c / len(members) >= threshold}


def merge_similar_clusters(boards: list[Board], labels: np.ndarray, threshold: float = 0.6) -> np.ndarray:
    """合并核心卡高度重合的类。

    实测发现 HDBSCAN 会把同一套阵容的不同成型阶段或小变体拆成好几类
    （例如核心卡 6 张里有 5 张相同）。对每两类算核心卡集合的 Jaccard 相似度
    （交集 / 并集），超过阈值就合并（并查集），这样阵容库更接近玩家心里的「一套阵容」。
    """
    groups: dict[int, list[Board]] = defaultdict(list)
    for b, lab in zip(boards, labels, strict=True):
        if lab >= 0:
            groups[int(lab)].append(b)
    cores = {lab: _core_set(m) for lab, m in groups.items()}
    parent = {lab: lab for lab in cores}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    labs = sorted(cores)
    for i, a in enumerate(labs):
        for b in labs[i + 1 :]:
            union = cores[a] | cores[b]
            if union and len(cores[a] & cores[b]) / len(union) >= threshold:
                parent[find(b)] = find(a)
    return np.array([find(int(lab)) if lab >= 0 else -1 for lab in labels])


def summarize(boards: list[Board], labels: np.ndarray) -> list[Archetype]:
    total = len(boards)
    groups: dict[int, list[Board]] = defaultdict(list)
    for b, lab in zip(boards, labels, strict=True):
        if lab >= 0:
            groups[int(lab)].append(b)

    archetypes = []
    for lab, members in groups.items():
        n = len(members)
        placements = [b.placement for b in members]
        avg = sum(placements) / n

        unit_count: Counter[str] = Counter()
        stars: dict[str, Counter[int]] = defaultdict(Counter)
        items: dict[str, Counter[str]] = defaultdict(Counter)
        rarity: dict[str, int | None] = {}
        for b in members:
            seen = set()
            for cid, star, rar, its in b.units:
                rarity[cid] = rar
                stars[cid][star] += 1
                items[cid].update(its)
                if cid not in seen:
                    unit_count[cid] += 1
                    seen.add(cid)
        trait_count: Counter[str] = Counter(t for b in members for t in b.traits)

        core = [
            CoreUnit(
                character_id=cid,
                frequency=round(c / n, 3),
                typical_star=stars[cid].most_common(1)[0][0],
                cost=RARITY_TO_COST.get(rarity[cid]) if rarity[cid] is not None else None,
                top_items=[i for i, _ in items[cid].most_common(3)],
            )
            for cid, c in unit_count.most_common()
            if c / n >= 0.5
        ]
        flex = [cid for cid, c in unit_count.most_common() if 0.2 <= c / n < 0.5]
        main_traits = [t for t, c in trait_count.most_common(3) if c / n >= 0.5]
        # 用装备最多的两个核心弈子命名（「Galio + Ahri」）。羁绊 API 名经常是 UniqueTrait、RnB
        # 这种内部代号，玩家看不懂；弈子名一眼就能认出是哪套阵容。
        carries = sorted(core, key=lambda u: -sum(items[u.character_id].values()))[:2]
        name = " + ".join(_short(u.character_id) for u in carries) or "混合"
        levels = [b.level for b in members if b.level]

        archetypes.append(
            Archetype(
                comp_id=lab,
                name=name,
                n=n,
                play_rate=round(n / total, 4),
                avg_placement=round(avg, 3),
                shrunk_avg_placement=round(shrunk_mean(sum(placements), n), 3),
                ci95=tuple(round(x, 2) for x in ci95(avg, n)),
                top4_rate=round(sum(p <= 4 for p in placements) / n, 3),
                win_rate=round(sum(p == 1 for p in placements) / n, 3),
                avg_level=round(sum(levels) / len(levels), 2) if levels else None,
                core_units=core,
                flex_units=flex,
                main_traits=main_traits,
            )
        )
    _disambiguate_names(archetypes)
    archetypes.sort(key=lambda a: a.shrunk_avg_placement)
    for new_id, a in enumerate(archetypes):  # 按强度重新编号，0 号最强，便于阅读
        a.comp_id = new_id
    return archetypes


def _disambiguate_names(archetypes: list[Archetype]) -> None:
    """合并后仍然同名的阵容（同羁绊同主 C 但打法不同），在名字后面加上它独有的核心卡。"""
    by_name: dict[str, list[Archetype]] = defaultdict(list)
    for a in archetypes:
        by_name[a.name].append(a)
    for same in by_name.values():
        if len(same) < 2:
            continue
        for a in same:
            others = {u.character_id for o in same if o is not a for u in o.core_units}
            unique = next((u.character_id for u in a.core_units if u.character_id not in others), None)
            a.name += f" · {_short(unique)}" if unique else f" · #{a.comp_id}"


def _short(api_name: str) -> str:
    """TFT19_Trait_Mage -> Mage，DA_Galio19 -> Galio：显示用的短名。"""
    s = api_name.split("_")[-1]
    return s.rstrip("0123456789") or s


def build_comp_library(
    wh: Warehouse,
    tiers: list[str] | None = None,
    set_number: int | None = None,
    patch: str | None = None,
    **kw,
) -> list[Archetype]:
    boards = load_boards(wh, tiers, set_number, patch)
    if not boards:
        raise ValueError("库里没有对局数据，先运行 `tft collect`")
    labels = merge_similar_clusters(boards, cluster_boards(boards, **kw))
    noise = float((labels < 0).mean())
    log.info(
        "棋盘 %d 个，合并后 %d 个阵容，噪声比例 %.0f%%", len(boards), len(set(labels) - {-1}), noise * 100
    )
    return summarize(boards, labels)


def save_library(archetypes: list[Archetype], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps([asdict(a) for a in archetypes], ensure_ascii=False, indent=1), encoding="utf-8"
    )


def load_library(path: Path) -> list[Archetype]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [
        Archetype(**{**a, "ci95": tuple(a["ci95"]), "core_units": [CoreUnit(**u) for u in a["core_units"]]})
        for a in raw
    ]

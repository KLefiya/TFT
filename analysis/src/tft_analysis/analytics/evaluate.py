"""离线评估：推荐到底比简单基线好多少。

阵容排序的评估难点：Riot 只给终局棋盘，没有中期状态。做法是「把终局棋盘倒推成中期半成品」：

1. 按对局 ID 把棋盘分成训练集和测试集（同一局的 8 个人一定在同一边，防止信息泄漏）。
2. 只用训练集聚类，得到阵容库和版本强度。
3. 对测试集每个棋盘：取其中最便宜的 k 张卡、全部当 1 星、等级 6，模拟「第 3 阶段左右的棋盘」。
4. 让排序器从这个半成品出发给阵容排序，看玩家最后真正走的阵容排在第几。

指标：Recall@1 / Recall@3（真实阵容出现在前 1 / 前 3 的比例）、MRR（平均倒数排名）。
对比三个排序器：
- full：正式的排序器（版本强度 + 重合度 + 期望金币）；
- strength：只按版本强度排（相当于「看梯度表抄最强阵容」）；
- overlap：只按和手牌的重合度排（相当于「有什么玩什么」）。
full 赢过两个基线，才说明「强度」和「可达性」结合起来是有价值的。

海克斯排序没有真实标签（API 不给海克斯），评估方式是和人工整理的社区梯度表比 Spearman 相关系数。
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import asdict, dataclass

from scipy.stats import spearmanr

from ..augments.effects import AugmentTags
from ..augments.ranker import score_augment
from ..augments.valuation import EffectValues, assign_comps
from ..ranking.comp_ranker import RankerWeights, score_comps
from ..ranking.pool import ShopRules
from ..state.events import UnitPiece
from ..state.game_state import GameState
from .comps import Archetype, Board, cluster_boards, merge_similar_clusters, summarize

TIER_SCORE = {"S": 1, "A": 2, "B": 3, "C": 4, "D": 5}


def split_by_match(
    boards: list[Board], test_fraction: float = 0.2, salt: str = ""
) -> tuple[list[Board], list[Board]]:
    """按对局 ID 的哈希分组：结果可复现，同一局的玩家不会被拆到两边。"""
    train, test = [], []
    for b in boards:
        h = int(hashlib.md5((salt + b.match_id).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
        (test if h < test_fraction else train).append(b)
    return train, test


def midgame_state(board: Board, k: int = 4, level: int = 6) -> GameState:
    """终局棋盘 -> 模拟的中期棋盘：最便宜的 k 张卡，全部 1 星。"""
    units = sorted(board.units, key=lambda u: (u[2] if u[2] is not None else 9, u[0]))[:k]
    return GameState(level=level, board=tuple(UnitPiece(character_id=u[0]) for u in units))


@dataclass
class RankingMetrics:
    n: int
    recall_at_1: float
    recall_at_3: float
    mrr: float


def _metrics(ranks: list[int | None]) -> RankingMetrics:
    n = len(ranks)
    if not n:
        return RankingMetrics(0, 0.0, 0.0, 0.0)
    return RankingMetrics(
        n=n,
        recall_at_1=round(sum(r == 1 for r in ranks) / n, 3),
        recall_at_3=round(sum(r is not None and r <= 3 for r in ranks) / n, 3),
        mrr=round(sum(1 / r for r in ranks if r) / n, 3),
    )


def _rank_of(truth: int, ordered: list[int]) -> int | None:
    return ordered.index(truth) + 1 if truth in ordered else None


OVERLAP_GRID = (0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 8.0)
GOLD_GRID = (0.0, 0.5, 1.0, 2.0)


def _ranks(
    library: list[Archetype],
    boards: list[Board],
    rules: ShopRules,
    weights: RankerWeights | str | None,
    k: int,
    level: int,
) -> list[int | None]:
    """weights=None 只按版本强度排；"overlap" 只按重合度排。测试棋盘不像任何已知阵容时不计入。"""
    by_strength = [c.comp_id for c in sorted(library, key=lambda c: c.shrunk_avg_placement)]
    out = []
    for b, truth in zip(boards, assign_comps(boards, library), strict=True):
        if truth is None:
            continue
        if weights is None:
            out.append(_rank_of(truth, by_strength))
            continue
        state = midgame_state(b, k, level)
        if weights == "overlap":
            scores = sorted(score_comps(state, library, rules, top_k=len(library)), key=lambda s: -s.overlap)
        else:
            scores = score_comps(state, library, rules, weights, top_k=len(library))
        out.append(_rank_of(truth, [s.comp_id for s in scores]))
    return out


def tune_weights(
    library: list[Archetype], boards: list[Board], rules: ShopRules, k: int = 4, level: int = 6
) -> RankerWeights:
    """在验证集上网格搜索两个系数，按 MRR 选最好的。系数从数据里学，而不是拍脑袋。"""
    best, best_mrr = RankerWeights(), -1.0
    for op in OVERLAP_GRID:
        for gp in GOLD_GRID:
            w = RankerWeights(overlap_penalty=op, gold_penalty_per_100=gp)
            mrr = _metrics(_ranks(library, boards, rules, w, k, level)).mrr
            if mrr > best_mrr:
                best, best_mrr = w, mrr
    return best


def evaluate_comp_ranking(
    boards: list[Board],
    rules: ShopRules,
    k: int = 4,
    level: int = 6,
    test_fraction: float = 0.2,
    **cluster_kw,
) -> dict:
    train, test = split_by_match(boards, test_fraction)
    if not train or not test:
        raise ValueError("对局太少，无法划分训练集和测试集")

    def build(bs: list[Board]) -> list[Archetype]:
        return summarize(bs, merge_similar_clusters(bs, cluster_boards(bs, **cluster_kw)))

    # 调参只能用训练集：再切出一块验证集，阵容库只用剩下的部分建，测试集全程不碰
    fit, valid = split_by_match(train, 0.25, salt="valid")
    tuned = tune_weights(build(fit), valid, rules, k, level)
    library = build(train)  # 系数选好后，用完整训练集重建阵容库做最终测试
    rankers: dict[str, RankerWeights | str | None] = {
        "full_default": RankerWeights(),
        "full_tuned": tuned,
        "strength": None,
        "overlap": "overlap",
    }
    return {
        "setup": {
            "train_boards": len(train),
            "test_boards": len(test),
            "comps": len(library),
            "midgame_units": k,
            "midgame_level": level,
            "tuned_weights": asdict(tuned),
        },
        "rankers": {
            name: asdict(_metrics(_ranks(library, test, rules, w, k, level))) for name, w in rankers.items()
        },
    }


def evaluate_augments_vs_reference(
    tags: dict[str, AugmentTags],
    values: EffectValues,
    reference: dict[str, str],
    overrides: dict[str, dict] | None = None,
) -> dict:
    """和社区梯度表（api_name -> S/A/B/C/D）比 Spearman 相关。

    用全局效果价值打分（不依赖具体局面），因为梯度表本身也是「平均情况」下的排序。
    相关系数为正且越接近 1，说明我们的排序和社区共识越一致。
    """
    pairs = [
        (score_augment(tags[a], [], values, overrides).delta_placement, TIER_SCORE[t.upper()])
        for a, t in reference.items()
        if a in tags and t.upper() in TIER_SCORE
    ]
    if len(pairs) < 3:
        return {"n": len(pairs), "spearman": None}
    rho = spearmanr([p[0] for p in pairs], [p[1] for p in pairs]).statistic
    return {"n": len(pairs), "spearman": None if math.isnan(rho) else round(float(rho), 3)}

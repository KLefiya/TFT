"""离线评估：推荐到底比简单基线好多少。

阵容排序的评估难点：Riot 只给终局棋盘，没有中期状态。做法是「把终局棋盘倒推成中期半成品」：

1. 按对局 ID 把棋盘分成训练集和测试集（同一局的 8 个人一定在同一边，防止信息泄漏）。
2. 只用训练集聚类，得到阵容库和版本强度。
3. 对测试集每个棋盘：取其中最便宜的 k 张卡、全部当 1 星、等级 6，模拟「第 3 阶段左右的棋盘」。
4. 让排序器从这个半成品出发给阵容排序，看玩家最后真正走的阵容排在第几。

指标：Recall@1 / Recall@3（真实阵容出现在前 1 / 前 3 的比例）、MRR（平均倒数排名），
「名次增益」：没照着推荐第一名走的玩家平均名次 − 照着走的玩家平均名次；
「同起手名次增益」：同样的增益，但只在起手完全相同的玩家之间比较，去掉「强玩家、强阵容」的混杂。
对比：阶段 1 公式（手设 / 调参）、只看强度、只看重合度、阶段 2 学习型排序
（只用 A、只用 B、λ 组合、预期多赢几名）。

海克斯排序没有真实标签（API 不给海克斯），评估方式是和人工整理的社区梯度表比 Spearman 相关系数。
"""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, dataclass

from scipy.stats import spearmanr

from ..augments.effects import AugmentTags
from ..augments.ranker import score_augment
from ..augments.valuation import EffectValues, assign_comps
from ..ranking.comp_ranker import RankerWeights, score_comps
from ..ranking.learned import LearnedRanker, midgame_state, train_learned_ranker
from ..ranking.pool import ShopRules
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


@dataclass
class RankingMetrics:
    n: int
    recall_at_1: float
    recall_at_3: float
    mrr: float
    # 看名次的指标：照着推荐第一名走的玩家（matched）平均第几，没照着走的平均第几。
    # placement_gain = 没照着走 − 照着走，越大越好。只看 Recall 会奖励「猜中玩家会怎么走」，
    # 这个指标奖励「推荐的路线确实打得更好」。两者要一起看。
    matched_avg_placement: float | None = None
    unmatched_avg_placement: float | None = None
    placement_gain: float | None = None
    # 同起手名次增益：上面的增益会被「强玩家、强阵容本来就名次好」带偏。这里只在起手（模拟的中期棋盘）
    # 完全相同的玩家之间比：同一手牌，走了推荐阵容的人比没走的人好几名。按组大小加权平均。
    # 同一手牌的推荐是确定的，所以组内的差别只来自「玩家选了什么」，更接近推荐本身的效果。
    same_start_gain: float | None = None
    same_start_coverage: float = 0.0  # 有多少比例的棋盘落在「组内既有照着走、也有没照着走」的组里


def _same_start_gain(results: list[tuple[int | None, int, tuple]]) -> tuple[float | None, float]:
    groups: dict[tuple, list[tuple[int | None, int]]] = defaultdict(list)
    for r, p, key in results:
        groups[key].append((r, p))
    total_w = 0
    acc = 0.0
    for members in groups.values():
        hit = [p for r, p in members if r == 1]
        miss = [p for r, p in members if r != 1]
        if hit and miss:
            w = len(members)
            acc += w * (sum(miss) / len(miss) - sum(hit) / len(hit))
            total_w += w
    if not total_w:
        return None, 0.0
    return round(acc / total_w, 3), round(total_w / len(results), 3)


def _metrics(results: list[tuple[int | None, int, tuple]]) -> RankingMetrics:
    """results = [(真实阵容的排名, 该玩家的名次, 起手)]。"""
    n = len(results)
    if not n:
        return RankingMetrics(0, 0.0, 0.0, 0.0)
    ranks = [r for r, _, _ in results]
    hit = [p for r, p, _ in results if r == 1]
    miss = [p for r, p, _ in results if r != 1]
    same_gain, same_cov = _same_start_gain(results)
    m_avg = round(sum(hit) / len(hit), 3) if hit else None
    u_avg = round(sum(miss) / len(miss), 3) if miss else None
    return RankingMetrics(
        n=n,
        recall_at_1=round(sum(r == 1 for r in ranks) / n, 3),
        recall_at_3=round(sum(r is not None and r <= 3 for r in ranks) / n, 3),
        mrr=round(sum(1 / r for r in ranks if r) / n, 3),
        matched_avg_placement=m_avg,
        unmatched_avg_placement=u_avg,
        placement_gain=round(u_avg - m_avg, 3) if hit and miss else None,
        same_start_gain=same_gain,
        same_start_coverage=same_cov,
    )


def _rank_of(truth: int, ordered: list[int]) -> int | None:
    return ordered.index(truth) + 1 if truth in ordered else None


OVERLAP_GRID = (0.5, 1.0, 1.5, 2.0, 3.0, 5.0, 8.0)
GOLD_GRID = (0.0, 0.5, 1.0, 2.0)
LAMBDA_GRID: tuple[float | str, ...] = (0.0, 0.25, 0.5, 1.0, 2.0, 4.0, math.inf, "ev")

# 排序器 = 函数(中期棋盘) -> 阵容编号按推荐顺序排好的列表
Orderer = Callable[[GameState], list[int]]


def formula_orderer(library: list[Archetype], rules: ShopRules, weights: RankerWeights) -> Orderer:
    return lambda s: [x.comp_id for x in score_comps(s, library, rules, weights, top_k=len(library))]


def strength_orderer(library: list[Archetype]) -> Orderer:
    order = [c.comp_id for c in sorted(library, key=lambda c: c.shrunk_avg_placement)]
    return lambda s: order


def overlap_orderer(library: list[Archetype], rules: ShopRules) -> Orderer:
    return lambda s: [
        x.comp_id
        for x in sorted(score_comps(s, library, rules, top_k=len(library)), key=lambda x: -x.overlap)
    ]


def learned_orderer(model: LearnedRanker, library: list[Archetype], lam: float | str) -> Orderer:
    def order(s: GameState) -> list[int]:
        sc = model.scores(s, library, lam)
        return sorted(sc, key=sc.get)

    return order


def _results(
    orderer: Orderer, library: list[Archetype], boards: list[Board], k: int, level: int
) -> list[tuple[int | None, int, tuple]]:
    """测试棋盘不像任何已知阵容时不计入。"""
    out = []
    for b, truth in zip(boards, assign_comps(boards, library), strict=True):
        if truth is not None:
            state = midgame_state(b, k, level)
            start = tuple(sorted(u.character_id for u in state.board))
            out.append((_rank_of(truth, orderer(state)), b.placement, start))
    return out


def tune_weights(
    library: list[Archetype], boards: list[Board], rules: ShopRules, k: int = 4, level: int = 6
) -> RankerWeights:
    """在验证集上网格搜索两个系数，按 MRR 选最好的。系数从数据里学，而不是拍脑袋。"""
    best, best_mrr = RankerWeights(), -1.0
    for op in OVERLAP_GRID:
        for gp in GOLD_GRID:
            w = RankerWeights(overlap_penalty=op, gold_penalty_per_100=gp)
            mrr = _metrics(_results(formula_orderer(library, rules, w), library, boards, k, level)).mrr
            if mrr > best_mrr:
                best, best_mrr = w, mrr
    return best


MIN_RECALL_FOR_GAIN = 0.3
RECALL_SLACK = 0.1  # 候选的 Recall@1 最多比最好的候选低这么多
MIN_COVERAGE_RATIO = 0.8  # 同起手覆盖率至少是最好候选的这个比例


def choose_lambda(sweep: dict, min_recall: float = MIN_RECALL_FOR_GAIN) -> float | str:
    """在候选里选「同起手名次增益」最大的。

    增益只在「同起手组里既有人照着走、也有人没照着走」的棋盘上算，所以一个很少被照着走的候选
    （Recall@1 低）的增益只来自少数棋盘，而且这些棋盘偏向它碰巧猜对的情况，数字会虚高。
    真实数据上就出现过：只看预计名次（λ=0）的 Recall@1 只有 0.6，同起手增益却最高。
    所以先过两道门槛，再比增益：
    - Recall@1 不低于 max(min_recall, 最好候选 − RECALL_SLACK)：推荐的得是大家真的走得成的阵容；
    - 同起手覆盖率不低于最好候选的 MIN_COVERAGE_RATIO：增益要建立在足够多的棋盘上。
    都不满足时退回 MRR 最好的。
    """
    valid = {lam: m for lam, m in sweep.items() if m.same_start_gain is not None}
    if not valid:
        return max(sweep, key=lambda lam: sweep[lam].mrr)
    recall_floor = max(min_recall, max(m.recall_at_1 for m in valid.values()) - RECALL_SLACK)
    coverage_floor = MIN_COVERAGE_RATIO * max(m.same_start_coverage for m in valid.values())
    ok = {
        lam: m
        for lam, m in valid.items()
        if m.recall_at_1 >= recall_floor and m.same_start_coverage >= coverage_floor
    }
    if not ok:
        return max(sweep, key=lambda lam: sweep[lam].mrr)
    return max(ok, key=lambda lam: (ok[lam].same_start_gain, ok[lam].mrr))


def evaluate_comp_ranking(
    boards: list[Board],
    rules: ShopRules,
    k: int = 4,
    level: int = 6,
    test_fraction: float = 0.2,
    num_rounds: int = 200,
    **cluster_kw,
) -> dict:
    train, test = split_by_match(boards, test_fraction)
    if not train or not test:
        raise ValueError("对局太少，无法划分训练集和测试集")

    def build(bs: list[Board]) -> list[Archetype]:
        return summarize(bs, merge_similar_clusters(bs, cluster_boards(bs, **cluster_kw)))

    # 调参只能用训练集：再切出一块验证集，阵容库和模型只用剩下的部分建，测试集全程不碰
    fit, valid = split_by_match(train, 0.25, salt="valid")
    fit_library = build(fit)
    tuned = tune_weights(fit_library, valid, rules, k, level)
    fit_model = train_learned_ranker(fit, fit_library, num_rounds=num_rounds)
    sweep = {
        lam: _metrics(_results(learned_orderer(fit_model, fit_library, lam), fit_library, valid, k, level))
        for lam in LAMBDA_GRID
    }
    lam = choose_lambda(sweep)

    # 选好系数后，用完整训练集重建阵容库、重训模型，做最终测试
    library = build(train)
    model = train_learned_ranker(train, library, lam=lam, num_rounds=num_rounds)
    orderers: dict[str, Orderer] = {
        "formula_default": formula_orderer(library, rules, RankerWeights()),
        "formula_tuned": formula_orderer(library, rules, tuned),
        "strength": strength_orderer(library),
        "overlap": overlap_orderer(library, rules),
        "learned_reach_only": learned_orderer(model, library, math.inf),
        "learned_outcome_only": learned_orderer(model, library, 0.0),
        "learned_ev": learned_orderer(model, library, "ev"),
        "learned": learned_orderer(model, library, lam),
    }
    return {
        "setup": {
            "train_boards": len(train),
            "test_boards": len(test),
            "comps": len(library),
            "midgame_units": k,
            "midgame_level": level,
            "tuned_weights": asdict(tuned),
            "chosen_lambda": lam if isinstance(lam, str) else ("inf" if math.isinf(lam) else lam),
            "lambda_sweep_valid": {str(lam_): asdict(m) for lam_, m in sweep.items()},
        },
        "rankers": {
            name: asdict(_metrics(_results(o, library, test, k, level))) for name, o in orderers.items()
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

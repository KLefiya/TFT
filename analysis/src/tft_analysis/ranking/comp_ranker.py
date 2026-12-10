"""统计版阵容排序（阶段 1 的基线）。

回答：「从现在的牌出发，走哪个阵容最后名次最好？」

两阶段结构（推荐系统的标准做法）：
1. 召回：阵容库里一般只有几十个阵容，这里直接全量打分，不需要单独召回；
   等阵容数变多或者加入更重的模型后，再加一层「按重合度取 Top-K」的召回。
2. 排序：对每个阵容估一个「预计名次」，越小越好：

   预计名次 = 阵容版本强度（收缩后平均名次）
            + 重合度惩罚 × (1 − 重合度)
            + 花费惩罚 × 凑齐核心卡的期望金币 / 100

   - 版本强度：这个阵容在高分段打成型后平均第几名。
   - 重合度：你手上已有的核心卡占比（按核心卡在该阵容中的出现率加权）。
   - 期望金币：用卡池概率算出来的，把核心卡升到该阵容常见星级还要花多少钱。

这些系数是人工设定的，所以叫「统计版基线」。阶段 2 会用 LightGBM 模型 B 直接从数据学习
「状态 + 阵容 → 名次」来替换它，而这个基线正好用来证明模型带来了多少提升。

每条结果都带「证据」（样本量、平均名次、缺哪些卡、要花多少钱），供前端展示和 LLM 解释使用，
LLM 只能引用这些数字。
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass, field

from ..analytics.comps import Archetype
from ..state.game_state import GameState
from .pool import STAR_COPIES, ShopRules, copies_needed, expected_gold


@dataclass
class RankerWeights:
    overlap_penalty: float = 1.5
    gold_penalty_per_100: float = 1.0
    max_gold_considered: float = 300.0  # 超过这个数视为「基本凑不齐」，避免无穷大


@dataclass
class MissingUnit:
    character_id: str
    need_copies: int
    target_star: int
    expected_gold: float | None  # None = 当前等级刷不到


@dataclass
class CompScore:
    comp_id: int
    name: str
    est_placement: float
    overlap: float
    expected_gold: float
    evidence: dict = field(default_factory=dict)
    missing: list[MissingUnit] = field(default_factory=list)
    # 排序用的分数（越小越好）。公式排序器里就是 est_placement；学习型排序器里是
    # 「预计名次 + λ×可达性惩罚」，和展示用的预计名次不同
    rank_score: float | None = None

    @property
    def sort_key(self) -> float:
        return self.est_placement if self.rank_score is None else self.rank_score


def owned_copies(state: GameState) -> Counter[str]:
    """把棋盘和备战席上的弈子折算成「1 星卡张数」：2 星 = 3 张，3 星 = 9 张。"""
    c: Counter[str] = Counter()
    for u in state.owned_units():
        c[u.character_id] += STAR_COPIES.get(u.star, 1)
    return c


def score_comps(
    state: GameState,
    library: list[Archetype],
    rules: ShopRules,
    weights: RankerWeights | None = None,
    top_k: int = 5,
) -> list[CompScore]:
    w = weights or RankerWeights()
    owned = owned_copies(state)
    results = []
    for comp in library:
        total_w = sum(u.frequency for u in comp.core_units) or 1.0
        have_w = sum(u.frequency for u in comp.core_units if owned[u.character_id] > 0)
        overlap = have_w / total_w

        gold = 0.0
        missing = []
        for u in comp.core_units:
            need = copies_needed(owned[u.character_id], u.typical_star)
            if need == 0:
                continue
            g = expected_gold(rules, u.cost, state.level, owned[u.character_id], need) if u.cost else math.inf
            missing.append(
                MissingUnit(u.character_id, need, u.typical_star, None if math.isinf(g) else round(g, 1))
            )
            gold += min(g, w.max_gold_considered)
        gold = min(gold, w.max_gold_considered)

        est = (
            comp.shrunk_avg_placement
            + w.overlap_penalty * (1 - overlap)
            + w.gold_penalty_per_100 * gold / 100
        )
        results.append(
            CompScore(
                comp_id=comp.comp_id,
                name=comp.name,
                est_placement=round(est, 3),
                overlap=round(overlap, 3),
                expected_gold=round(gold, 1),
                evidence={
                    "sample_size": comp.n,
                    "avg_placement": comp.avg_placement,
                    "shrunk_avg_placement": comp.shrunk_avg_placement,
                    "ci95": list(comp.ci95),
                    "top4_rate": comp.top4_rate,
                    "play_rate": comp.play_rate,
                },
                missing=missing,
            )
        )
    results.sort(key=lambda r: r.est_placement)
    return results[:top_k]


class RankStabilizer:
    """防抖：避免推荐列表在相邻两次刷新之间来回跳。

    - 指数平滑（EMA）：分数 = α × 新分数 + (1−α) × 旧分数，单次波动被削弱。
    - 迟滞阈值：排名靠后的阵容平滑分数要比前一名好出 margin 才交换位置。
    这样只有持续、明显的变化才会改变排名，玩家看到的列表更稳定。
    """

    def __init__(self, alpha: float = 0.5, margin: float = 0.1) -> None:
        self.alpha = alpha
        self.margin = margin
        self._ema: dict[int, float] = {}
        self._order: list[int] = []

    def reset(self) -> None:
        self._ema.clear()
        self._order.clear()

    def update(self, scores: list[CompScore]) -> list[CompScore]:
        by_id = {s.comp_id: s for s in scores}
        for s in scores:
            prev = self._ema.get(s.comp_id)
            self._ema[s.comp_id] = (
                s.sort_key if prev is None else self.alpha * s.sort_key + (1 - self.alpha) * prev
            )
        # 保留上一轮的顺序作为起点，新出现的阵容追加在后面
        order = [cid for cid in self._order if cid in by_id] + [
            s.comp_id for s in scores if s.comp_id not in self._order
        ]
        # 冒泡式调整：只有明显更好才交换
        changed = True
        while changed:
            changed = False
            for i in range(len(order) - 1):
                a, b = order[i], order[i + 1]
                if self._ema[b] + self.margin < self._ema[a]:
                    order[i], order[i + 1] = b, a
                    changed = True
        self._order = order
        return [by_id[cid] for cid in order]

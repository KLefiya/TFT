"""阶段 2：从数据里学出来的阵容排序，替换阶段 1 手设系数的公式。

真实数据（2026-12，1.2 万局）上，手设公式里的「版本强度」一项反而拖后腿：只看手牌重合度的
基线赢了正式排序器。原因是公式让所有人都被拉向同一个最强阵容，而实际上从一手牌出发，
能走成什么阵容主要取决于手里的牌。所以拆成两个模型，各管一件事：

- 模型 A（可达性，多分类）：P(最终阵容 = c | 当前半成品棋盘)。
  回答「从这手牌出发，高分段玩家最后通常走成什么」。它学的是每张卡对每个阵容的指向性，
  比固定的「核心卡重合度」细：比如某张 2 费卡在三个阵容里都有，指向性就弱。
- 模型 B（结果，回归）：E[名次 | 当前棋盘, 走阵容 c]。
  回答「走这个阵容，从这手牌出发大概打第几」。特征里有棋盘、阵容编号、棋盘和阵容的重合度。

排序分（越小越好）：

    score(c) = B(s, c) + λ × (−log A(c | s))

λ 控制「多看结果」还是「多看可达性」：λ=0 只看模型 B（只追求名次，可能推荐走不成的阵容），
λ 很大时只看模型 A（等于「高分段玩家会怎么走」）。

另一种组合是「预期多赢几名」（lam="ev"，见 _ev_scores）：走成概率 × 比常规走法好几名，没有要调的系数。
用哪种、λ 取多少，由 tft evaluate 在验证集上按「同起手名次增益」选。

局限（面试时值得主动说）：模型 B 只见过玩家「实际走的阵容」，给它没走的阵容打分是反事实外推。
重合度特征让外推有依据（重合度低的阵容名次会被预测得差），但仍是相关性，不是因果。
"""

from __future__ import annotations

import json
import math
import random
from dataclasses import dataclass
from pathlib import Path

import lightgbm as lgb
import numpy as np

from ..analytics.comps import Archetype, Board
from ..augments.valuation import assign_comps
from ..state.events import UnitPiece
from ..state.game_state import GameState
from .comp_ranker import CompScore, owned_copies, score_comps
from .pool import ShopRules

# 训练时把每个终局棋盘倒推成几种不同进度的中期棋盘：(保留几张卡, 等级)
MIDGAME_VARIANTS = ((3, 5), (4, 6), (5, 7))
EPS = 1e-4


def midgame_state(board: Board, k: int = 4, level: int = 6) -> GameState:
    """终局棋盘 -> 模拟的中期棋盘：最便宜的 k 张卡，全部 1 星。"""
    units = sorted(board.units, key=lambda u: (u[2] if u[2] is not None else 9, u[0]))[:k]
    return GameState(level=level, board=tuple(UnitPiece(character_id=u[0]) for u in units))


def _overlap(state: GameState, comp: Archetype) -> float:
    owned = owned_copies(state)
    total = sum(u.frequency for u in comp.core_units) or 1.0
    return sum(u.frequency for u in comp.core_units if owned[u.character_id] > 0) / total


@dataclass
class LearnedRanker:
    vocab: list[str]
    comp_ids: list[int]
    reach: lgb.Booster  # 模型 A
    outcome: lgb.Booster  # 模型 B
    lam: float | str = 1.0  # 数字 = λ 组合；"ev" = 按「预期多赢几名」排序

    # ---- 特征 ----
    def state_features(self, state: GameState) -> np.ndarray:
        owned = owned_copies(state)
        return np.array([owned.get(u, 0) for u in self.vocab] + [state.level], dtype=float)

    def _outcome_rows(self, x: np.ndarray, state: GameState, library: list[Archetype]) -> np.ndarray:
        by_id = {c.comp_id: c for c in library}
        rows = []
        for cid in self.comp_ids:
            onehot = [1.0 if cid == other else 0.0 for other in self.comp_ids]
            comp = by_id[cid]
            rows.append(np.concatenate([x, onehot, [_overlap(state, comp), comp.shrunk_avg_placement]]))
        return np.array(rows)

    # ---- 预测 ----
    def reach_probs(self, state: GameState) -> np.ndarray:
        return self.reach.predict(self.state_features(state)[None, :])[0]

    def expected_placements(self, state: GameState, library: list[Archetype]) -> np.ndarray:
        return self.outcome.predict(self._outcome_rows(self.state_features(state), state, library))

    def scores(
        self, state: GameState, library: list[Archetype], lam: float | str | None = None
    ) -> dict[int, float]:
        """越小越好。"""
        lam = self.lam if lam is None else lam
        p = self.reach_probs(state)
        if lam == "ev":
            return self._ev_scores(p, self.expected_placements(state, library))
        if math.isinf(lam):  # 只看可达性
            return {cid: -float(pi) for cid, pi in zip(self.comp_ids, p, strict=True)}
        b = self.expected_placements(state, library)
        return {
            cid: float(bi + lam * -math.log(max(pi, EPS)))
            for cid, bi, pi in zip(self.comp_ids, b, p, strict=True)
        }

    def _ev_scores(self, p: np.ndarray, b: np.ndarray) -> dict[int, float]:
        """预期多赢几名：

            常规走法的预计名次 baseline = Σ_j P(j) × B(j)   （高分段玩家从这手牌出发的平均结果）
            阵容 c 的优势       = baseline − B(c)            （走 c 比常规走法好几名）
            排序分             = −P(c) × 优势                （走成的概率越高、优势越大越靠前）

        乘上 P(c) 是因为走不成的阵容，优势再大也拿不到。和 λ 组合相比，这里没有需要调的系数，
        含义也直接：「按这个推荐走，预期比平常多赢几名」。
        """
        baseline = float(np.dot(p, b))
        return {cid: float(-pi * (baseline - bi)) for cid, bi, pi in zip(self.comp_ids, b, p, strict=True)}

    def rank(
        self, state: GameState, library: list[Archetype], rules: ShopRules, top_k: int = 5
    ) -> list[CompScore]:
        """给服务端用：沿用公式排序器算出的重合度、缺卡和金币（展示用），排序和预计名次换成模型的。"""
        base = {s.comp_id: s for s in score_comps(state, library, rules, top_k=len(library))}
        p = dict(zip(self.comp_ids, self.reach_probs(state), strict=True))
        b = dict(zip(self.comp_ids, self.expected_placements(state, library), strict=True))
        sc = self.scores(state, library)
        baseline = sum(p[c] * b[c] for c in self.comp_ids)  # 常规走法的预计名次
        out = []
        for cid in sorted(sc, key=sc.get)[:top_k]:
            s = base[cid]
            s.est_placement = round(float(b[cid]), 3)
            s.rank_score = round(sc[cid], 3)
            s.evidence = {
                **s.evidence,
                "reach_prob": round(float(p[cid]), 3),
                "advantage_vs_usual": round(float(baseline - b[cid]), 3),  # 比常规走法好几名
                "model": "learned",
            }
            out.append(s)
        return out

    # ---- 存取 ----
    def save(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self.reach.save_model(str(directory / "model_reach.txt"))
        self.outcome.save_model(str(directory / "model_outcome.txt"))
        meta = {"vocab": self.vocab, "comp_ids": self.comp_ids, "lam": self.lam}
        (directory / "model_meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")

    @classmethod
    def load(cls, directory: Path) -> LearnedRanker | None:
        if not (directory / "model_meta.json").exists():
            return None
        meta = json.loads((directory / "model_meta.json").read_text(encoding="utf-8"))
        return cls(
            vocab=meta["vocab"],
            comp_ids=meta["comp_ids"],
            reach=lgb.Booster(model_file=str(directory / "model_reach.txt")),
            outcome=lgb.Booster(model_file=str(directory / "model_outcome.txt")),
            lam=meta["lam"],
        )


def train_learned_ranker(
    boards: list[Board],
    library: list[Archetype],
    lam: float | str = 1.0,
    num_rounds: int = 200,
    seed: int = 0,
) -> LearnedRanker:
    labels = assign_comps(boards, library)
    pairs = [(b, lab) for b, lab in zip(boards, labels, strict=True) if lab is not None]
    if not pairs:
        raise ValueError("没有能归到已知阵容的棋盘，无法训练")
    comp_ids = [c.comp_id for c in library]
    index = {cid: i for i, cid in enumerate(comp_ids)}
    vocab = sorted({cid for b, _ in pairs for cid, *_ in b.units})
    ranker = LearnedRanker(vocab, comp_ids, reach=None, outcome=None, lam=lam)  # type: ignore[arg-type]
    by_id = {c.comp_id: c for c in library}

    rng = random.Random(seed)
    xa, ya, xb, yb = [], [], [], []
    for b, lab in pairs:
        k, level = rng.choice(MIDGAME_VARIANTS)
        state = midgame_state(b, k, level)
        x = ranker.state_features(state)
        xa.append(x)
        ya.append(index[lab])
        onehot = [1.0 if lab == other else 0.0 for other in comp_ids]
        comp = by_id[lab]
        xb.append(np.concatenate([x, onehot, [_overlap(state, comp), comp.shrunk_avg_placement]]))
        yb.append(float(b.placement))

    common = {"verbosity": -1, "seed": seed, "learning_rate": 0.05, "num_leaves": 31, "min_data_in_leaf": 20}
    ranker.reach = lgb.train(
        {**common, "objective": "multiclass", "num_class": len(comp_ids)},
        lgb.Dataset(np.array(xa), np.array(ya)),
        num_boost_round=num_rounds,
    )
    ranker.outcome = lgb.train(
        {**common, "objective": "regression"},
        lgb.Dataset(np.array(xb), np.array(yb)),
        num_boost_round=num_rounds,
    )
    return ranker

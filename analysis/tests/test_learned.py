"""学习型阵容排序测试。"""

import math

from synthetic import make_warehouse

from tft_analysis.analytics.comps import load_boards
from tft_analysis.analytics.knowledge import Knowledge, build_knowledge
from tft_analysis.ranking.learned import LearnedRanker, midgame_state, train_learned_ranker
from tft_analysis.state.events import UnitPiece
from tft_analysis.state.game_state import GameState


def _setup():
    wh = make_warehouse(150)
    k = build_knowledge(wh, lam=None)
    return load_boards(wh), k


def test_reach_model_points_to_comp_of_held_cards():
    boards, k = _setup()
    model = train_learned_ranker(boards, k.comps, num_rounds=50)
    mage = next(c for c in k.comps if any(u.character_id == "M1" for u in c.core_units))
    state = GameState(level=6, board=tuple(UnitPiece(character_id=c) for c in ("M1", "M2", "M3")))
    p = dict(zip(model.comp_ids, model.reach_probs(state), strict=True))
    assert max(p, key=p.get) == mage.comp_id and p[mage.comp_id] > 0.8
    # λ = inf 只看可达性：法师牌 -> 法师阵容排第一
    sc = model.scores(state, k.comps, math.inf)
    assert min(sc, key=sc.get) == mage.comp_id


def test_outcome_model_learns_comp_strength():
    boards, k = _setup()
    model = train_learned_ranker(boards, k.comps, num_rounds=50)
    # 合成数据：法师平均 2.5 名，冲锋平均 6 名。同样一手杂牌，走法师的预计名次应该更好
    state = midgame_state(boards[0], 2)
    b = dict(zip(model.comp_ids, model.expected_placements(state, k.comps), strict=True))
    by_name = {c.comp_id: {u.character_id[0] for u in c.core_units} for c in k.comps}
    mage = next(cid for cid, s in by_name.items() if "M" in s)
    rush = next(cid for cid, s in by_name.items() if "R" in s)
    assert b[mage] < b[rush]


def test_save_load_and_service_rank(tmp_path):
    boards, k = _setup()
    k.learned = train_learned_ranker(boards, k.comps, lam=0.5, num_rounds=30)
    k.save(tmp_path)
    loaded = Knowledge.load(tmp_path)
    assert isinstance(loaded.learned, LearnedRanker) and loaded.learned.lam == 0.5
    state = GameState(level=6, board=(UnitPiece(character_id="T1"), UnitPiece(character_id="T2")))
    ranked = loaded.learned.rank(state, loaded.comps, loaded.rules, top_k=3)
    assert len(ranked) == 3 and ranked[0].evidence["model"] == "learned"
    assert 0 <= ranked[0].evidence["reach_prob"] <= 1


def test_stabilizer_orders_by_rank_score_not_display_placement():
    from tft_analysis.ranking.comp_ranker import CompScore, RankStabilizer

    reachable = CompScore(0, "a", est_placement=4.5, overlap=0.9, expected_gold=0, rank_score=-0.9)
    dream = CompScore(1, "b", est_placement=3.0, overlap=0.0, expected_gold=0, rank_score=5.0)
    assert [s.comp_id for s in RankStabilizer().update([reachable, dream])] == [0, 1]


def test_formula_only_save_removes_old_models(tmp_path):
    boards, k = _setup()
    k.learned = train_learned_ranker(boards, k.comps, num_rounds=10)
    k.save(tmp_path)
    k.learned = None
    k.save(tmp_path)
    assert Knowledge.load(tmp_path).learned is None


def test_choose_lambda_treats_zero_gain_as_measured():
    from tft_analysis.analytics.evaluate import RankingMetrics, choose_lambda

    sweep = {
        0.5: RankingMetrics(10, 0.8, 1.0, 0.9, placement_gain=0.0),
        1.0: RankingMetrics(10, 0.8, 1.0, 0.9, placement_gain=-0.5),
    }
    assert choose_lambda(sweep) == 0.5

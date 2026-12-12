import math

from synthetic import make_warehouse

from tft_analysis.analytics.comps import build_comp_library, load_library, save_library
from tft_analysis.analytics.knowledge import Knowledge, build_knowledge, units_per_cost
from tft_analysis.analytics.stats import shrunk_mean
from tft_analysis.ranking.comp_ranker import CompScore, RankStabilizer, owned_copies, score_comps
from tft_analysis.ranking.pool import ShopRules, copies_needed, expected_gold, prob_within_budget
from tft_analysis.state import GameState, parse_event, reduce


def test_shrinkage_pulls_small_samples_to_mean():
    assert shrunk_mean(total=1.7 * 3, n=3) > 4.0  # 3 局 1.7 名，收缩后接近 4.5
    assert abs(shrunk_mean(total=2.5 * 5000, n=5000) - 2.5) < 0.05  # 样本多时几乎不变


def test_clustering_recovers_archetypes(tmp_path):
    comps = build_comp_library(make_warehouse())
    core_sets = [{u.character_id[0] for u in c.core_units} for c in comps]
    # 三种阵容都被找出来，并且每个阵容的核心卡都来自同一套
    assert {"M"} in core_sets and {"T"} in core_sets and {"R"} in core_sets
    # 按强度排序：法师阵容最强
    assert comps[0].core_units[0].character_id.startswith("M")
    assert comps[0].avg_placement < comps[-1].avg_placement
    # 存取不丢信息
    save_library(comps, tmp_path / "c.json")
    assert load_library(tmp_path / "c.json") == comps


def test_units_per_cost_from_data():
    upc = units_per_cost(make_warehouse(20, set_number=99))  # 没有解锁参考表的赛季：原样计数
    assert upc[1] >= 6 and upc[5] == 3  # 三套阵容各有一张 5 费卡
    # Set 19：只排除对局里出现过的解锁弈子；合成数据里没有，所以计数不变
    assert units_per_cost(make_warehouse(20)) == upc


def test_locked_units_excluded_by_name():
    from synthetic import make_warehouse as mk

    wh = mk(5)
    first = "(SELECT min(character_id) FROM units WHERE rarity = 0)"
    wh.con.execute(f"UPDATE units SET character_id = 'DA_Kobuko19' WHERE character_id = {first}")
    before = units_per_cost(mk(5, set_number=99))
    assert units_per_cost(wh)[1] == before[1] - 1


def test_reachability_math():
    rules = ShopRules(units_per_cost={1: 13, 2: 13, 3: 13, 4: 12, 5: 8})
    assert copies_needed(owned_copies=1, target_star=2) == 2
    assert copies_needed(owned_copies=3, target_star=2) == 0
    # 4 费卡：8 级比 6 级好凑得多；4 级根本刷不到
    g6 = expected_gold(rules, 4, 6, 0, 3)
    g8 = expected_gold(rules, 4, 8, 0, 3)
    assert g8 < g6 and math.isinf(expected_gold(rules, 4, 4, 0, 3))
    # 预算越多，凑齐的概率越高
    assert prob_within_budget(rules, 1, 4, 0, 2, 10) < prob_within_budget(rules, 1, 4, 0, 2, 40)


def _state_with(units: list[tuple[str, int]], level: int = 7) -> GameState:
    s = reduce(GameState(), parse_event({"type": "level_changed", "level": level})).state
    board = [{"character_id": c, "star": star} for c, star in units]
    return reduce(s, parse_event({"type": "board_updated", "board": board})).state


def test_ranker_prefers_comp_you_already_hold():
    k = build_knowledge(make_warehouse())
    # 手上全是坦克阵容的卡：尽管法师阵容版本更强，也应该推荐坦克
    tank_state = _state_with([("T1", 2), ("T2", 2), ("T3", 2), ("T4", 2), ("T5", 1)])
    top = score_comps(tank_state, k.comps, k.rules)[0]
    assert top.name and top.missing is not None
    assert all(u.character_id.startswith("T") for u in k.comps[top.comp_id].core_units)
    assert top.overlap > 0.5
    assert top.evidence["sample_size"] > 0
    # 空手开局：只看版本强度，法师阵容排第一
    empty_top = score_comps(GameState(), k.comps, k.rules)[0]
    assert empty_top.comp_id == 0


def test_owned_copies_counts_stars():
    s = _state_with([("A", 2), ("A", 1), ("B", 3)])
    assert owned_copies(s) == {"A": 4, "B": 9}


def _score(cid: int, est: float) -> CompScore:
    return CompScore(comp_id=cid, name=str(cid), est_placement=est, overlap=0, expected_gold=0)


def test_stabilizer_needs_clear_margin_to_swap():
    st = RankStabilizer(alpha=0.5, margin=0.2)
    assert [s.comp_id for s in st.update([_score(1, 3.0), _score(2, 3.5)])] == [1, 2]
    # 2 号只是略好一点：不交换
    assert [s.comp_id for s in st.update([_score(1, 3.0), _score(2, 2.9)])] == [1, 2]
    # 2 号持续明显更好：交换
    for _ in range(3):
        order = [s.comp_id for s in st.update([_score(1, 3.0), _score(2, 2.0)])]
    assert order == [2, 1]


def test_knowledge_roundtrip(tmp_path):
    k = build_knowledge(make_warehouse(40))
    k.save(tmp_path)
    k2 = Knowledge.load(tmp_path)
    assert k2.comps == k.comps and k2.rules.units_per_cost == k.rules.units_per_cost


def test_only_latest_set_is_used():
    wh = make_warehouse(30, set_number=18)
    wh.con.execute("UPDATE units SET character_id = 'OLD_' || character_id")  # 上个赛季的卡
    make_warehouse(120, set_number=19, wh=wh)
    k = build_knowledge(wh)
    assert not any(u.character_id.startswith("OLD_") for c in k.comps for u in c.core_units)


def test_merge_similar_clusters_joins_variants():
    import numpy as np

    from tft_analysis.analytics.comps import Board, merge_similar_clusters

    def board(units):
        return Board("m", "p", 1, 8, [(u, 1, 0, []) for u in units], {})

    a = [board(["A", "B", "C", "D", "E", "F"])] * 10  # 变体 1
    b = [board(["A", "B", "C", "D", "E", "G"])] * 10  # 变体 2：只换了一张
    c = [board(["X", "Y", "Z", "W", "V", "U"])] * 10  # 完全不同的阵容
    labels = np.array([0] * 10 + [1] * 10 + [2] * 10)
    merged = merge_similar_clusters(a + b + c, labels)
    assert len(set(merged[:20])) == 1 and merged[25] != merged[0]

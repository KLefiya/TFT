import pytest
from pydantic import ValidationError

from tft_analysis.service.workflow import plan_for
from tft_analysis.state import GameState, parse_event, reduce
from tft_analysis.state.replay import final_state, load_events, replay


def test_reducer_is_pure_and_versions():
    s0 = GameState()
    t = reduce(s0, parse_event({"type": "gold_changed", "gold": 10}))
    assert t.state.gold == 10 and t.state.version == 1
    assert s0.gold == 0  # 旧状态不变
    assert t.changes == {"gold"}


def test_no_change_returns_same_object():
    s = GameState(gold=5)
    t = reduce(s, parse_event({"type": "gold_changed", "gold": 5}))
    assert t.state is s and not t.changes


def test_augment_flow_and_idempotency():
    s = GameState(stage=2, round=1)
    s = reduce(s, parse_event({"type": "augment_options_shown", "options": ["a", "b", "c"]})).state
    assert s.augment_options == ("a", "b", "c")
    s = reduce(s, parse_event({"type": "augment_picked", "augment": "b"})).state
    assert s.augments == ("b",) and s.augment_options == ()
    s = reduce(s, parse_event({"type": "augment_picked", "augment": "b"})).state
    assert s.augments == ("b",)


def test_new_round_clears_stale_augment_options():
    s = GameState(stage=2, round=1, augment_options=("a", "b", "c"))
    s = reduce(s, parse_event({"type": "round_changed", "stage": 2, "round": 2})).state
    assert s.augment_options == ()


def test_match_started_resets_but_keeps_version_monotonic():
    s = GameState(version=7, gold=30, augments=("x",))
    t = reduce(s, parse_event({"type": "match_started", "match_id": "M2"}))
    assert t.state.gold == 0 and t.state.augments == () and t.state.version == 8


def test_opponent_partial_update_keeps_previous_fields():
    s = reduce(GameState(), parse_event({"type": "opponent_updated", "name": "B", "hp": 80})).state
    s = reduce(
        s, parse_event({"type": "opponent_updated", "name": "B", "board": [{"character_id": "U", "star": 2}]})
    ).state
    (opp,) = s.opponents
    assert opp.hp == 80 and opp.board[0].star == 2


def test_invalid_event_rejected():
    with pytest.raises(ValidationError):
        parse_event({"type": "gold_changed", "gold": -1})
    with pytest.raises(ValidationError):
        parse_event({"type": "unknown"})


def test_replay_is_deterministic(sample_game_path):
    events = load_events(sample_game_path)
    a, b = final_state(events), final_state(events)
    assert a == b
    assert a.placement == 3 and not a.in_match
    assert a.augments == ("TFTX_Augment_Econ",)
    assert a.round_label == "3-2"
    assert a.board[0].star == 2


def test_workflow_plan(sample_game_path):
    plans = {t.event.type: plan_for(t) for t in replay(load_events(sample_game_path)) if t.changes}
    assert plans["augment_options_shown"].modules == ["augment_ranking"]
    assert plans["augment_options_shown"].needs_llm
    assert "economy" in plans["gold_changed"].modules
    assert not plans["gold_changed"].needs_llm


def test_match_start_without_id_still_resets():
    s = GameState(match_id=None, in_match=False, version=3)
    t = reduce(s, parse_event({"type": "match_started"}))
    assert "reset" in plan_for(t).modules

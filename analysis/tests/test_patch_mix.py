"""版本切换时新旧数据混合的测试。"""

from datetime import datetime, timedelta

from tft_analysis.analytics.comps import Board
from tft_analysis.analytics.patch_mix import mix_patches

T0 = datetime(2026, 12, 1)


def _boards(patch: str, n_matches: int, day: int) -> list[Board]:
    return [
        Board(f"{patch}-{i}", f"p{j}", j + 1, 8, [], {}, patch=patch, played_at=T0 + timedelta(days=day))
        for i in range(n_matches)
        for j in range(2)
    ]


def test_new_patch_with_few_matches_borrows_previous():
    boards = _boards("19.1", 1000, 0) + _boards("19.2", 200, 3) + _boards("18.9", 500, -20)
    mixed, mix = mix_patches(boards, full_matches=1000)
    assert mix.current == "19.2" and mix.previous == "19.1" and mix.new_matches == 200
    assert mix.old_weight == 0.8
    assert 700 < mix.old_matches_kept < 900  # 约 80% 的旧版本对局
    assert not any(b.patch == "18.9" for b in mixed)  # 更早的版本不用
    # 同一局的玩家要么都留要么都不留
    kept = {b.match_id for b in mixed if b.patch == "19.1"}
    assert sum(b.patch == "19.1" for b in mixed) == 2 * len(kept)
    # 每次运行结果一样
    assert mix_patches(boards, full_matches=1000)[1] == mix


def test_enough_new_matches_uses_only_current():
    boards = _boards("19.1", 300, 0) + _boards("19.2", 1000, 3)
    mixed, mix = mix_patches(boards, full_matches=1000)
    assert mix.old_weight == 0 and {b.patch for b in mixed} == {"19.2"}


def test_without_patch_info_returns_boards_unchanged():
    boards = [Board("m", "p", 1, 8, [], {})]
    assert mix_patches(boards)[0] == boards

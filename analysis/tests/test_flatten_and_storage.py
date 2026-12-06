from tft_analysis.pipeline.flatten import flatten_match, parse_patch
from tft_analysis.storage.db import Warehouse


def test_parse_patch():
    assert parse_patch("Version 16.23.712.1 (Nov 20 2026) [PUBLIC] <Releases/16.23>") == "16.23"
    assert parse_patch("Version 14.1.555.1 (Jan 2024)") == "14.1"
    assert parse_patch(None) is None
    assert parse_patch("TFT Unreal Version ?.?.?.?") is None


def test_patch_inferred_from_calendar(match_raw, tmp_path):
    match_raw["info"]["game_version"] = "TFT Unreal Version ?.?.?.?"
    wh = Warehouse(":memory:")
    wh.insert_match(flatten_match(match_raw, "americas"), match_raw)  # 对局时间 2025-12-06
    patch = "SELECT patch FROM matches_with_patch"
    assert wh.con.execute(patch).fetchone()[0] == "set16"  # 日历为空：退化为赛季

    cal = tmp_path / "cal.csv"
    cal.write_text("patch,start_utc\n16.22,2025-11-01\n16.23,2025-12-01\n16.24,2025-12-20\n")
    wh.load_patch_calendar(cal)
    assert wh.con.execute(patch).fetchone()[0] == "16.23"


def test_flatten(match_raw):
    rows = flatten_match(match_raw, "americas")
    assert rows.match["patch"] == "16.23"
    assert rows.match["queue_id"] == 1100
    assert [p["placement"] for p in rows.participants] == [1, 8]
    # 同名弈子出现两次时用 slot 区分
    assert [(u["character_id"], u["slot"], u["star"]) for u in rows.units[:2]] == [
        ("TFTX_Alpha", 0, 3),
        ("TFTX_Alpha", 1, 1),
    ]
    # 老字段 items（数字）也能兼容
    assert rows.units[2]["items"] == ["44"]
    # 缺失字段记为 None / 空，而不是报错
    assert rows.participants[1]["augments"] == []
    assert rows.participants[1]["gold_left"] is None


def test_warehouse_roundtrip(match_raw):
    wh = Warehouse(":memory:")
    wh.upsert_players([{"puuid": "puuid-a", "platform": "na1", "tier": "MASTER", "league_points": 300}])
    assert wh.enqueue_matches(["NA1_1000000001"], "americas", "puuid-a") == 1
    assert wh.enqueue_matches(["NA1_1000000001"], "americas", "puuid-b") == 0  # 去重
    assert wh.pending_matches(10) == [("NA1_1000000001", "americas")]

    wh.insert_match(flatten_match(match_raw, "americas"), match_raw)
    wh.insert_match(flatten_match(match_raw, "americas"), match_raw)  # 重复写入是幂等的
    wh.mark_match("NA1_1000000001", "done")

    assert wh.count("matches") == 1
    assert wh.count("units") == 3
    assert wh.pending_matches(10) == []
    tiers = dict(wh.con.execute("SELECT puuid, player_tier FROM participants_with_tier").fetchall())
    assert tiers == {"puuid-a": "MASTER", "puuid-b": None}

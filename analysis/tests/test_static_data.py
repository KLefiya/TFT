import pytest

from tft_analysis.static_data.cdragon import normalize

RAW = {
    "items": [
        {"apiName": "TFT_Item_BFSword", "name": "B.F. Sword", "composition": []},
        {
            "apiName": "TFT_Item_GiantSlayer",
            "name": "Giant Slayer",
            "composition": ["TFT_Item_BFSword", "TFT_Item_RecurveBow"],
        },
        {"apiName": "TFTX_Augment_Econ", "name": "Econ", "desc": "Gain gold"},
    ],
    "setData": [
        {"number": 15, "mutator": "TFTSet15", "name": "Old", "champions": [], "traits": []},
        {
            "number": 16,
            "mutator": "TFTSet16",
            "name": "New",
            "champions": [
                {"apiName": "TFTX_Alpha", "name": "Alpha", "cost": 1, "traits": ["Mage"]},
                {"apiName": "TFTX_Summon", "name": "Summon", "cost": 0, "traits": []},
            ],
            "traits": [
                {"apiName": "TFTX_Trait_Mage", "name": "Mage", "effects": [{"minUnits": 2}, {"minUnits": 4}]}
            ],
            "augments": ["TFTX_Augment_Econ"],
        },
        {"number": 16, "mutator": "TFTSet16_PVEMode", "name": "Event", "champions": [], "traits": []},
    ],
}


def test_normalize_picks_latest_standard_set():
    d = normalize(RAW)
    assert d["set_number"] == 16
    assert [c["api_name"] for c in d["champions"]] == ["TFTX_Alpha"]  # 召唤物被排除
    assert d["traits"][0]["breakpoints"] == [2, 4]
    assert d["augments"][0]["name"] == "Econ"
    assert {i["api_name"] for i in d["items"]} == {"TFT_Item_BFSword", "TFT_Item_GiantSlayer"}


def test_unknown_set_raises():
    with pytest.raises(ValueError):
        normalize(RAW, set_number=99)


def test_rate_limits_env_format(monkeypatch):
    """.env.example 里的 "20:1,100:120" 写法必须能被解析（之前会被当 JSON 解析而报错）。"""
    from tft_analysis.config import Settings

    monkeypatch.setenv("TFT_RATE_LIMITS", "20:1,100:120")
    assert Settings(_env_file=None).rate_limits == [(20, 1.0), (100, 120.0)]


def test_ddragon_normalize_and_set_guess():
    from tft_analysis.static_data import ddragon

    raw = {
        "champion": {
            "data": {
                "DA_19_Ahri": {"id": "DA_19_Ahri", "name": "Ahri", "cost": 4},
                "DA_Alistar19": {"id": "DA_Alistar19", "name": "Alistar", "cost": 4},
                "DA_BaronNashor19": {"id": "DA_BaronNashor19", "name": "Baron", "cost": 7},
            }
        },
        "trait": {"data": {"DA_Arcanist19": {"id": "DA_Arcanist19", "name": "Arcanist"}}},
        "augments": {
            "data": {
                "DA_AdvancedLoan": {
                    "id": "DA_AdvancedLoan",
                    "name": "Advanced Loan",
                    "description": "Gain 24 Gold.",
                },
                "DA_Empty": {"id": "DA_Empty", "name": "Empty", "description": ""},
            }
        },
        "item": {"data": {"DA_Bloodthirster": {"id": "DA_Bloodthirster", "name": "Bloodthirster"}}},
    }
    d = ddragon.normalize(raw)
    assert d["set_number"] == 19
    assert [c["api_name"] for c in d["champions"]] == ["DA_19_Ahri", "DA_Alistar19", "DA_BaronNashor19"]
    assert d["augments"] == [
        {"api_name": "DA_AdvancedLoan", "name": "Advanced Loan", "desc": "Gain 24 Gold."}
    ]
    assert d["traits"][0]["api_name"] == "DA_Arcanist19"

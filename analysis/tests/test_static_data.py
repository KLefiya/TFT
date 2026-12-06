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

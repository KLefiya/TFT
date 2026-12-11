from tft_analysis.static_data.reference import apply_augment_tiers, reference_recipes


def test_augment_tiers_by_name_case_sensitive_first():
    static = {
        "set_number": 19,
        "augments": [
            {"api_name": "A1", "name": "Tons of Stats!"},
            {"api_name": "A2", "name": "TONS of Stats!"},
            {"api_name": "A3", "name": "pandora's box"},  # 大小写不同但不撞名：照样对上
            {"api_name": "A4", "name": "Not An Augment"},
        ],
    }
    assert apply_augment_tiers(static) == 3
    tiers = {a["api_name"]: a.get("tier") for a in static["augments"]}
    assert tiers == {"A1": 2, "A2": 3, "A3": 3, "A4": None}


def test_reference_recipes_prefer_ids_seen_in_matches():
    static = {
        "set_number": 19,
        "items": [
            {"api_name": "TFT_Item_BFSword", "name": "B.F. Sword"},
            {"api_name": "DA_BFSword", "name": "B.F. Sword"},
            {"api_name": "DA_NegatronCloak", "name": "Negatron Cloak"},
            {"api_name": "DA_Bloodthirster", "name": "Bloodthirster"},
        ],
    }
    recipes = reference_recipes(static, prefer={"DA_BFSword"})
    assert recipes == {"DA_Bloodthirster": ("DA_BFSword", "DA_NegatronCloak")}


def test_reference_tables_cover_set19():
    from tft_analysis.static_data.reference import _rows

    tiers = _rows("set19_augment_tiers.csv")
    assert len(tiers) > 300 and {r["tier"] for r in tiers} == {"silver", "gold", "prismatic"}
    assert len(_rows("set19_item_recipes.csv")) == 55

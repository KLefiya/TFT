"""合成对局数据：3 种「真实」阵容 + 随机替换，用来测试聚类能否把它们分开。"""

import random

from tft_analysis.pipeline.flatten import flatten_match
from tft_analysis.storage.db import Warehouse

# 阵容名 -> (弈子列表, 羁绊, 这套阵容的平均名次倾向)
ARCHETYPES = {
    "mage": (["M1", "M2", "M3", "M4", "M5", "M6", "M7"], "Trait_Mage", 2.5),
    "tank": (["T1", "T2", "T3", "T4", "T5", "T6", "T7"], "Trait_Tank", 4.5),
    "rush": (["R1", "R2", "R3", "R4", "R5", "R6", "R7"], "Trait_Rush", 6.0),
}
FILLERS = [f"F{i}" for i in range(20)]
# 合成卡的费用：编号 1–2 为 1 费，3–4 为 2 费，5 为 3 费，6 为 4 费，7 为 5 费
RARITY = {"1": 0, "2": 0, "3": 1, "4": 1, "5": 2, "6": 4, "7": 6}


def _unit(cid: str, rng: random.Random) -> dict:
    rarity = RARITY.get(cid[-1], 0) if cid[0] != "F" else rng.choice([0, 1, 2])
    star = 2 if rarity <= 2 else 1
    items = ["TFT_Item_A", "TFT_Item_B"] if cid.endswith("5") else []
    return {"character_id": cid, "tier": star, "rarity": rarity, "itemNames": items}


def make_warehouse(
    n_matches: int = 120, seed: int = 0, set_number: int = 19, wh: Warehouse | None = None
) -> Warehouse:
    rng = random.Random(seed)
    wh = wh or Warehouse(":memory:")
    names = list(ARCHETYPES)
    for m in range(n_matches):
        players = []
        for p in range(8):
            arch = names[p % 3]
            units, trait, bias = ARCHETYPES[arch]
            board = rng.sample(units, 6) + rng.sample(FILLERS, 2)  # 7 张核心里拿 6 张 + 2 张杂卡
            players.append((arch, board, trait, bias + rng.gauss(0, 1.5)))
        players.sort(key=lambda x: x[3])
        participants = [
            {
                "puuid": f"m{m}p{i}",
                "placement": i + 1,
                "level": 8,
                "units": [_unit(c, rng) for c in board],
                "traits": [{"name": trait, "num_units": 6, "style": 3, "tier_current": 3, "tier_total": 3}],
            }
            for i, (_, board, trait, _) in enumerate(players)
        ]
        raw = {
            "metadata": {"match_id": f"S{set_number}M{m}"},
            "info": {
                "game_datetime": 1764979200000,
                "queue_id": 1100,
                "tft_set_number": set_number,
                "participants": participants,
            },
        }
        wh.insert_match(flatten_match(raw, "europe"), raw)
    return wh

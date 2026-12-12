"""人工交叉核对的参考表（海克斯品质、装备合成配方），按名字对到静态数据的 ID 上。

为什么按名字：参考表来自公开网站，网站上只有显示名，没有 Riot 的内部 ID；
静态数据里同时有 ID 和显示名，所以名字是两边唯一的共同键。表的来源和核对方法见 reference/README.md。
"""

from __future__ import annotations

import csv
from pathlib import Path

REF_DIR = Path(__file__).parent / "reference"
TIERS = {"silver": 1, "gold": 2, "prismatic": 3}


def _rows(name: str) -> list[dict]:
    path = REF_DIR / name
    if not path.exists():
        return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _name_index(entries: list[dict], prefer: set[str] = frozenset()) -> dict[str, str]:
    """显示名 -> ID。同名多个 ID 时优先对局里出现过的那个。名字先精确匹配，再忽略大小写匹配。"""
    index: dict[str, str] = {}
    for e in sorted(entries, key=lambda e: e["api_name"] not in prefer):  # 对局里出现过的排前面
        if e.get("name"):
            index.setdefault(e["name"], e["api_name"])
    return index


def _lookup(index: dict[str, str], name: str) -> str | None:
    if name in index:
        return index[name]
    folded = [v for k, v in index.items() if k.casefold() == name.casefold()]
    return folded[0] if len(set(folded)) == 1 else None


def apply_augment_tiers(static: dict) -> int:
    """给静态数据里的海克斯写上 tier（1 白银 / 2 黄金 / 3 棱彩），返回写上了几个。

    「Tons of Stats!」（黄金）和「TONS of Stats!」（棱彩）只差大小写，所以先精确匹配；
    忽略大小写只在不会撞名时使用。
    """
    tiers = {r["name"]: TIERS[r["tier"]] for r in _rows(f"set{static.get('set_number')}_augment_tiers.csv")}
    folded: dict[str, set[int]] = {}
    for n, t in tiers.items():
        folded.setdefault(n.casefold(), set()).add(t)
    n_set = 0
    for a in static.get("augments", []):
        name = a.get("name") or ""
        t = tiers.get(name)
        if t is None and len(folded.get(name.casefold(), ())) == 1:
            t = next(iter(folded[name.casefold()]))
        if t is not None:
            a["tier"] = t
            n_set += 1
    return n_set


def reference_recipes(static: dict, prefer: set[str] = frozenset()) -> dict[str, tuple[str, str]]:
    """参考合成表 -> {成装 ID: (散件 ID, 散件 ID)}。三件里有一件对不上 ID 就跳过这条。"""
    index = _name_index(static.get("items", []), prefer)
    out = {}
    for r in _rows(f"set{static.get('set_number')}_item_recipes.csv"):
        ids = [_lookup(index, r[k]) for k in ("item", "component_a", "component_b")]
        if all(ids):
            out[ids[0]] = tuple(sorted(ids[1:]))
    return out


def augment_details(static: dict) -> dict[str, str]:
    """{海克斯 ID: 社区整理的具体效果}。官方描述只写「随机奖励」的海克斯（掷骰子、盲盒等），
    打标签时把这段拼在描述后面，LLM 才能按期望值拆效果。"""
    index = _name_index(static.get("augments", []))
    out = {}
    for r in _rows(f"set{static.get('set_number')}_augment_details.csv"):
        api = _lookup(index, r["name"])
        if api and r.get("detail"):
            out[api] = r["detail"]
    return out


def locked_per_cost(set_number: int | None) -> dict[int, int]:
    """每个费用有几个需要解锁的弈子（它们默认不在卡池里）。没有参考表时返回空。"""
    out: dict[int, int] = {}
    for r in _rows(f"set{set_number}_locked_units.csv"):
        out[int(r["cost"])] = out.get(int(r["cost"]), 0) + 1
    return out

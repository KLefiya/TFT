"""MetaTFT 的赛季数据文件（data.metatft.com/lookups/TFTSet{N}_latest_en_us.json），只做打标签时的参考输入。

Data Dragon 的海克斯描述把数值都填好了，但漏掉了描述里没写的东西：Hustler 的利息被替换成 0、
Prismatic Ticket 的 45% 概率、随机海克斯的奖励池等。MetaTFT 的文件带着游戏文件里的原始数值表
（curveTable）和奖励变体（extras.augmentTooltips），拼在描述后面，LLM 拆效果时就不用猜。

这是 MetaTFT 内部用的文件，不是公开 API：手动下载一次存到 data/static/，实时推荐不依赖它。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

_PLACEHOLDER = re.compile(r'<TFTCurveTable[^>]*row="([^"]+)"[^>]*/>')
_TAG = re.compile(r"<[^>]+>")


def _value(rows: list) -> float | None:
    return rows[0][1] if rows and len(rows[0]) > 1 else None


def augment_notes(path: Path) -> dict[str, str]:
    """{海克斯 API 名: 补充说明}：数值表、出现回合、奖励变体。同名重复的条目只取第一条。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    variants: dict[str, list[str]] = {}
    tooltips = (data.get("extras") or {}).get("augmentTooltips") or {}
    for key, t in tooltips.items() if isinstance(tooltips, dict) else enumerate(tooltips):
        if isinstance(t, dict) and t.get("owner"):
            text = _TAG.sub("", t.get("desc") or t.get("name") or str(key)).strip()
            if text:
                variants.setdefault(t["owner"], []).append(text)
    out: dict[str, str] = {}
    for a in data.get("augments", []):
        api = a.get("apiName")
        if not api or api in out:
            continue
        table = {k: _value(v) for k, v in (a.get("curveTable") or {}).items()}
        parts = []
        if table:
            parts.append("Game values: " + ", ".join(f"{k}={v:g}" for k, v in table.items() if v is not None))
        if a.get("rounds"):
            parts.append("Offered at: " + ", ".join(a["rounds"]))
        if variants.get(api):
            parts.append("Possible rewards: " + " | ".join(variants[api]))
        if parts:
            out[api] = ". ".join(parts)
    return out

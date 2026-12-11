"""版本切换时的新旧数据混合。

问题：换版本后头几天，新版本的对局很少，只用新数据的话，阵容统计和模型都很不稳；
全用旧数据又会推荐已经被削弱的阵容。

做法：按新版本攒了多少局来决定要不要、要多少上个版本的数据。
- 新版本对局数 n ≥ FULL_MATCHES：只用新版本。
- 否则按 w = 1 − n / FULL_MATCHES 的比例抽取上个版本的对局：新数据越少，旧数据借得越多；
  新数据攒满了，旧数据自然退场。
- 只借上一个版本，更早的版本差得太远，不用。

为什么用抽样而不是给每局加权重：下游的阵容聚类、统计、效果定价、LightGBM 都要改成支持权重，
改动大、容易漏；抽样后旧数据在所有环节里自动只占 w 的分量，效果相同，也更好解释。
抽样按对局 ID 的哈希决定，同一局的 8 个玩家要么都留、要么都不留，而且每次运行结果一样。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from .comps import Board

FULL_MATCHES = 5000  # 新版本攒到这么多局，就不再借旧数据


@dataclass
class PatchMix:
    current: str | None
    previous: str | None
    new_matches: int
    old_weight: float
    old_matches_kept: int


def _keep(match_id: str, weight: float) -> bool:
    h = int.from_bytes(hashlib.sha1(match_id.encode()).digest()[:8], "big")
    return h / 2**64 < weight


def mix_patches(boards: list[Board], full_matches: int = FULL_MATCHES) -> tuple[list[Board], PatchMix]:
    """返回混合后的棋盘和混合情况。没有版本信息时原样返回。"""
    latest: dict[str, object] = {}
    for b in boards:
        if b.patch is not None and b.played_at is not None:
            if b.patch not in latest or b.played_at > latest[b.patch]:
                latest[b.patch] = b.played_at
    if not latest:
        return boards, PatchMix(None, None, len({b.match_id for b in boards}), 0.0, 0)
    order = sorted(latest, key=lambda p: latest[p])
    current = order[-1]
    previous = order[-2] if len(order) > 1 else None
    new = [b for b in boards if b.patch == current]
    n_new = len({b.match_id for b in new})
    weight = max(0.0, 1 - n_new / full_matches) if previous else 0.0
    old = [b for b in boards if b.patch == previous and _keep(b.match_id, weight)] if weight > 0 else []
    mix = PatchMix(current, previous, n_new, round(weight, 3), len({b.match_id for b in old}))
    return new + old, mix

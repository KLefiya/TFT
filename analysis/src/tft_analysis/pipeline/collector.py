"""三步采集管线：高分段玩家 -> 对局 ID -> 对局详情。

为什么拆成三步、每步都落库：
1. 每一步的结果都写进 DuckDB，任何一步中断后重跑，都会从库里的进度继续（断点续传）。
2. 三步速度差别很大：玩家列表几次请求就够，对局详情要几万次。拆开后可以单独重跑慢的那步。
3. 同一局会被 8 个玩家各「发现」一次，先进队列去重，再拉详情，能省掉大量重复请求。

段位策略（设计文档「数据范围：只取高分段」）：
- 默认采集大师、宗师、王者（大师+）。
- 如果大师+ 玩家数少于阈值（新赛季初、小服），自动把钻石 I–IV 也加进来。
- 分析时再按玩家段位过滤或加权，所以多采钻石不会污染大师+ 的统计。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from ..riot.client import RiotAuthError, RiotClient
from ..storage.db import Warehouse
from .flatten import flatten_match

log = logging.getLogger(__name__)

APEX_TIERS = ["CHALLENGER", "GRANDMASTER", "MASTER"]
DIAMOND_DIVISIONS = ["I", "II", "III", "IV"]
TIER_ORDER = ["CHALLENGER", "GRANDMASTER", "MASTER", "DIAMOND"]


def tiers_at_or_above(min_tier: str) -> list[str]:
    min_tier = min_tier.upper()
    if min_tier not in TIER_ORDER:
        raise ValueError(f"min_tier 只支持 {TIER_ORDER}")
    return TIER_ORDER[: TIER_ORDER.index(min_tier) + 1]


def _entry_to_player(entry: dict, platform: str, tier: str) -> dict | None:
    puuid = entry.get("puuid")
    if not puuid:  # 极少数老数据没有 puuid，直接跳过
        return None
    return {
        "puuid": puuid,
        "platform": platform,
        "tier": tier,
        "division": entry.get("rank"),
        "league_points": entry.get("leaguePoints"),
        "wins": entry.get("wins"),
        "losses": entry.get("losses"),
    }


@dataclass
class PlayerRefreshResult:
    apex_players: int
    diamond_players: int
    used_diamond_fallback: bool


async def refresh_players(
    client: RiotClient,
    wh: Warehouse,
    *,
    min_tier: str = "MASTER",
    diamond_fallback_min_players: int = 300,
    max_diamond_pages: int = 20,
) -> PlayerRefreshResult:
    """第 1 步：拉天梯，把高分段玩家写进 players 表。"""
    apex: list[dict] = []
    for tier in APEX_TIERS:
        league = await client.apex_league(tier)
        for e in (league or {}).get("entries", []):
            if p := _entry_to_player(e, client.platform, tier):
                apex.append(p)
    wh.upsert_players(apex)
    log.info("大师+ 玩家 %d 人", len(apex))

    want_diamond = min_tier.upper() == "DIAMOND"
    fallback = not want_diamond and len(apex) < diamond_fallback_min_players
    diamond: list[dict] = []
    if want_diamond or fallback:
        if fallback:
            log.warning("大师+ 只有 %d 人，低于阈值 %d，放宽到钻石", len(apex), diamond_fallback_min_players)
        for division in DIAMOND_DIVISIONS:
            for page in range(1, max_diamond_pages + 1):
                entries = await client.league_entries("DIAMOND", division, page)
                if not entries:
                    break
                diamond += [p for e in entries if (p := _entry_to_player(e, client.platform, "DIAMOND"))]
        wh.upsert_players(diamond)
        log.info("钻石玩家 %d 人", len(diamond))
    return PlayerRefreshResult(len(apex), len(diamond), fallback)


async def discover_matches(
    client: RiotClient,
    wh: Warehouse,
    *,
    tiers: list[str],
    matches_per_player: int = 20,
    lookback_days: int = 14,
    max_players: int | None = None,
    concurrency: int = 8,
) -> int:
    """第 2 步：对每个玩家拉最近的对局 ID，进队列去重。

    增量同步：玩家上次拉过的话，只拉 last_crawled_at 之后的对局；
    第一次拉的话，回看 lookback_days 天（大致覆盖当前版本和上一个版本）。
    """
    players = wh.players_to_crawl(tiers, max_players)
    default_since = datetime.now(UTC) - timedelta(days=lookback_days)
    sem = asyncio.Semaphore(concurrency)
    new_total = 0

    async def one(puuid: str, last: datetime | None) -> tuple[str, list[str]]:
        since = last.replace(tzinfo=UTC) if last else default_since
        async with sem:
            ids = await client.match_ids(puuid, count=matches_per_player, start_time=int(since.timestamp()))
        return puuid, ids

    tasks = [asyncio.create_task(one(puuid, last)) for puuid, last in players]
    for done, fut in enumerate(asyncio.as_completed(tasks), 1):
        puuid, ids = await fut
        # 数据库写入都在这一个协程里串行做，避免并发写同一个 DuckDB 连接
        new_total += wh.enqueue_matches(ids, client.region, puuid)
        wh.mark_player_crawled(puuid)
        if done % 50 == 0:
            log.info("已处理 %d/%d 名玩家，新对局 %d", done, len(players), new_total)
    return new_total


@dataclass
class FetchResult:
    stored: int = 0
    skipped: int = 0
    failed: int = 0


async def fetch_matches(
    client: RiotClient,
    wh: Warehouse,
    *,
    limit: int = 1000,
    ranked_queue_id: int = 1100,
    concurrency: int = 8,
) -> FetchResult:
    """第 3 步：拉队列里待处理的对局详情，展开后入库。"""
    pending = wh.pending_matches(limit)
    sem = asyncio.Semaphore(concurrency)
    result = FetchResult()

    async def one(match_id: str) -> tuple[str, dict | None, Exception | None]:
        async with sem:
            try:
                return match_id, await client.match(match_id), None
            except RiotAuthError:
                raise  # Key 失效时整批停下，否则会把所有对局都错标为失败
            except Exception as exc:  # 单局失败不影响整批；记下错误，下次重试
                return match_id, None, exc

    tasks = [asyncio.create_task(one(mid)) for mid, _ in pending]
    for fut in asyncio.as_completed(tasks):
        match_id, raw, err = await fut
        if err is not None:
            wh.mark_match(match_id, "failed", repr(err)[:500])
            result.failed += 1
            continue
        if raw is None:
            wh.mark_match(match_id, "skipped", "404")
            result.skipped += 1
            continue
        rows = flatten_match(raw, client.region)
        if rows.match["queue_id"] != ranked_queue_id:
            # 只要标准排位：双人、狂暴、娱乐模式的打法和数据分布都不一样
            wh.mark_match(match_id, "skipped", f"queue_id={rows.match['queue_id']}")
            result.skipped += 1
            continue
        wh.insert_match(rows, raw)
        wh.mark_match(match_id, "done")
        result.stored += 1
        if result.stored % 100 == 0:
            log.info("已入库 %d 局", result.stored)
    return result

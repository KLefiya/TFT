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


def discovery_tiers(wh: Warehouse, min_tier: str, diamond_fallback_min_players: int) -> list[str]:
    """第 2 步该拉哪些段位的玩家。

    和第 1 步用同一个判断：大师+ 人数低于阈值时自动包含钻石。
    这个判断基于库里的数据而不是第 1 步的返回值，所以单独运行 `tft discover` 时结果也一致。
    """
    tiers = tiers_at_or_above(min_tier)
    if "DIAMOND" not in tiers:
        apex = wh.con.execute(
            "SELECT count(*) FROM players WHERE tier IN ('CHALLENGER', 'GRANDMASTER', 'MASTER')"
        ).fetchone()[0]
        if apex < diamond_fallback_min_players:
            tiers = tiers_at_or_above("DIAMOND")
    return tiers


PAGE_SIZE = 100


async def discover_matches(
    client: RiotClient,
    wh: Warehouse,
    *,
    tiers: list[str],
    matches_per_player: int = 200,
    lookback_days: int = 14,
    max_players: int | None = None,
    concurrency: int = 8,
) -> int:
    """第 2 步：对每个玩家拉最近的对局 ID，进队列去重。

    增量同步：每个玩家有一条「水位线」last_crawled_at，表示这之前的对局都已经拉过。
    - 本次拉取的区间是 [水位线, cutoff)，第一次拉的话水位线是 lookback_days 天前。
    - cutoff 在请求开始前就定好：请求过程中新打完的对局不在本区间，留给下一次，不会漏。
    - 区间内对局可能超过一页，所以按页翻到底，确认整个区间拉完了才把水位线推进到 cutoff。
      如果翻到 matches_per_player 上限还没拉完（极少见，比如停采了很久），记录警告、
      不推进水位线：已拉到的 ID 照样入队（队列会去重），下次从同一水位线重试。
    """
    players = wh.players_to_crawl(tiers, max_players)
    cutoff = datetime.now(UTC)
    default_since = cutoff - timedelta(days=lookback_days)
    sem = asyncio.Semaphore(concurrency)
    new_total = 0

    async def one(puuid: str, last: datetime | None) -> tuple[str, list[str], bool]:
        since = last.replace(tzinfo=UTC) if last else default_since
        ids: list[str] = []
        complete = False
        async with sem:
            while len(ids) < matches_per_player:
                page = await client.match_ids(
                    puuid,
                    count=min(PAGE_SIZE, matches_per_player - len(ids)),
                    start=len(ids),
                    start_time=int(since.timestamp()),
                    end_time=int(cutoff.timestamp()),
                )
                ids += page
                if len(page) < PAGE_SIZE:  # 最后一页不满，说明区间已经拉完
                    complete = True
                    break
        return puuid, ids, complete

    tasks = [asyncio.create_task(one(puuid, last)) for puuid, last in players]
    for done, fut in enumerate(asyncio.as_completed(tasks), 1):
        puuid, ids, complete = await fut
        # 数据库写入都在这一个协程里串行做，避免并发写同一个 DuckDB 连接
        new_total += wh.enqueue_matches(ids, client.region, puuid)
        if complete:
            wh.mark_player_crawled(puuid, cutoff)
        else:
            log.warning("玩家 %s 区间内对局超过 %d 局，水位线不推进，下次继续", puuid, matches_per_player)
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

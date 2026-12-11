"""端到端测试三步采集：假 Riot 服务器 + 内存 DuckDB。"""

import json

import httpx
import pytest

from tft_analysis.pipeline import collector
from tft_analysis.riot.client import RiotClient
from tft_analysis.storage.db import Warehouse


def fake_riot(match_raw, apex_size=2):
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path.startswith("/tft/league/v1/") and path.split("/")[-1] in ("challenger", "grandmaster"):
            return httpx.Response(200, json={"entries": []})
        if path == "/tft/league/v1/master":
            entries = [{"puuid": f"m{i}", "rank": "I", "leaguePoints": 100 + i} for i in range(apex_size)]
            return httpx.Response(200, json={"entries": entries})
        if path.startswith("/tft/league/v1/entries/DIAMOND/"):
            page = int(req.url.params["page"])
            div = path.split("/")[-1]
            return httpx.Response(200, json=[{"puuid": f"d{div}"}] if page == 1 else [])
        if path.endswith("/ids"):
            return httpx.Response(200, json=["NA1_1000000001", "NA1_TURBO"])
        if path.endswith("/NA1_1000000001"):
            return httpx.Response(200, json=match_raw)
        if path.endswith("/NA1_TURBO"):
            return httpx.Response(
                200, json={"metadata": {"match_id": "NA1_TURBO"}, "info": {"queue_id": 1130}}
            )
        return httpx.Response(404)

    return RiotClient("k", "na1", rate_limits=[(1000, 1.0)], transport=httpx.MockTransport(handler))


async def test_full_pipeline(match_raw):
    wh = Warehouse(":memory:")
    async with fake_riot(match_raw) as c:
        r = await collector.refresh_players(c, wh, diamond_fallback_min_players=1)
        assert (r.apex_players, r.used_diamond_fallback) == (2, False)

        tiers = collector.discovery_tiers(wh, "MASTER", diamond_fallback_min_players=1)
        assert tiers == ["CHALLENGER", "GRANDMASTER", "MASTER"]
        new = await collector.discover_matches(c, wh, tiers=tiers)
        assert new == 2  # 两个玩家发现同样的两局，去重后只有 2 局

        res = await collector.fetch_matches(c, wh)
        assert (res.stored, res.skipped, res.failed) == (1, 1, 0)  # 狂暴模式被跳过

        # 续跑：队列已空，不会重复请求
        again = await collector.fetch_matches(c, wh)
        assert again.stored == 0
    assert wh.count("matches") == 1


async def test_diamond_fallback(match_raw):
    wh = Warehouse(":memory:")
    async with fake_riot(match_raw, apex_size=1) as c:
        r = await collector.refresh_players(c, wh, diamond_fallback_min_players=10)
    assert r.used_diamond_fallback
    assert r.diamond_players == 4  # 钻石 I–IV 各一人
    # 第 2 步也要自动包含钻石，否则兜底拉来的玩家对局永远不会被采集
    assert "DIAMOND" in collector.discovery_tiers(wh, "MASTER", diamond_fallback_min_players=10)


async def test_discovery_paginates_and_uses_cutoff():
    """区间内对局多于一页时要翻页拉完；请求带固定的 endTime；拉完后水位线推进到 cutoff。"""
    all_ids = [f"NA1_{i}" for i in range(250)]
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        q = req.url.params
        seen.append((int(q["start"]), int(q["count"]), q.get("endTime")))
        start, count = int(q["start"]), int(q["count"])
        return httpx.Response(200, json=all_ids[start : start + count])

    wh = Warehouse(":memory:")
    wh.upsert_players([{"puuid": "p", "platform": "na1", "tier": "MASTER"}])
    c = RiotClient("k", "na1", rate_limits=[(1000, 1.0)], transport=httpx.MockTransport(handler))
    async with c:
        n = await collector.discover_matches(c, wh, tiers=["MASTER"], matches_per_player=1000)
    assert n == 250
    assert [(s, cnt) for s, cnt, _ in seen] == [(0, 100), (100, 100), (200, 100)]
    assert len({e for _, _, e in seen}) == 1 and seen[0][2] is not None  # 每页 endTime 相同
    assert wh.players_to_crawl(["MASTER"])[0][1] is not None


async def test_discovery_cap_does_not_advance_watermark():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[f"X{i}" for i in range(int(req.url.params["count"]))])

    wh = Warehouse(":memory:")
    wh.upsert_players([{"puuid": "p", "platform": "na1", "tier": "MASTER"}])
    c = RiotClient("k", "na1", rate_limits=[(1000, 1.0)], transport=httpx.MockTransport(handler))
    async with c:
        await collector.discover_matches(c, wh, tiers=["MASTER"], matches_per_player=100)
    assert wh.players_to_crawl(["MASTER"])[0][1] is None


async def test_collect_platforms_parallel_and_region_scoped(match_raw):
    """两个大区同时采集：玩家按服区分，对局按大区去各自的主机拉。"""
    from tft_analysis.riot.rate_limiter import MultiWindowRateLimiter

    hosts = []

    def handler(req: httpx.Request) -> httpx.Response:
        hosts.append(req.url.host)
        host, path = req.url.host.split(".")[0], req.url.path
        if path == "/tft/league/v1/master":
            return httpx.Response(200, json={"entries": [{"puuid": f"{host}-p", "rank": "I"}]})
        if path.startswith("/tft/league/v1/"):
            return httpx.Response(200, json={"entries": []} if "entries" not in path else [])
        if path.endswith("/ids"):
            return httpx.Response(200, json=[f"{host.upper()}_1"])
        raw = json.loads(json.dumps(match_raw))
        raw["metadata"]["match_id"] = path.split("/")[-1]
        return httpx.Response(200, json=raw)

    shared: dict[str, MultiWindowRateLimiter] = {}
    clients = [
        RiotClient("k", p, rate_limits=[(1000, 1.0)], transport=httpx.MockTransport(handler), limiters=shared)
        for p in ("euw1", "kr")
    ]
    wh = Warehouse(":memory:")
    results = await collector.collect_platforms(clients, wh, diamond_fallback_min_players=0)
    assert {r: res.stored for r, res in results.items()} == {"europe": 1, "asia": 1}
    assert dict(wh.con.execute("SELECT region, count(*) FROM matches GROUP BY region").fetchall()) == {
        "europe": 1,
        "asia": 1,
    }
    assert {
        "euw1.api.riotgames.com",
        "kr.api.riotgames.com",
        "europe.api.riotgames.com",
        "asia.api.riotgames.com",
    } <= set(hosts)
    assert set(shared) == {"euw1", "kr", "europe", "asia"}  # 每个主机一份限流器，所有客户端共享


async def test_discovery_since_is_hard_floor():
    """since（如新补丁上线时间）比默认回看起点晚时，startTime 用 since，只要新版本的对局。"""
    from datetime import UTC, datetime, timedelta

    starts = []

    def handler(req: httpx.Request) -> httpx.Response:
        starts.append(int(req.url.params["startTime"]))
        return httpx.Response(200, json=[])

    since = datetime.now(UTC) - timedelta(days=1)
    wh = Warehouse(":memory:")
    wh.upsert_players([{"puuid": "p", "platform": "na1", "tier": "MASTER"}])
    c = RiotClient("k", "na1", rate_limits=[(1000, 1.0)], transport=httpx.MockTransport(handler))
    async with c:
        await collector.discover_matches(c, wh, tiers=["MASTER"], lookback_days=14, since=since)
    assert starts == [int(since.timestamp())]


async def test_discovery_drops_undecryptable_puuid():
    """换了别的应用的 Key 后，旧 PUUID 返回 400：跳过并删掉该玩家，不中断整个采集。"""

    def handler(req: httpx.Request) -> httpx.Response:
        if "/by-puuid/old/" in req.url.path:
            return httpx.Response(400, json={"status": {"message": "Bad Request - Exception decrypting old"}})
        return httpx.Response(200, json=["NA1_1"])

    wh = Warehouse(":memory:")
    wh.upsert_players(
        [
            {"puuid": "old", "platform": "na1", "tier": "MASTER"},
            {"puuid": "new", "platform": "na1", "tier": "MASTER"},
        ]
    )
    c = RiotClient("k", "na1", rate_limits=[(1000, 1.0)], transport=httpx.MockTransport(handler))
    async with c:
        n = await collector.discover_matches(c, wh, tiers=["MASTER"])
    assert n == 1
    assert [p for p, _ in wh.players_to_crawl(["MASTER"])] == ["new"]


async def test_discovery_other_400_is_raised_not_deleted():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"status": {"message": "Bad Request - invalid startTime"}})

    wh = Warehouse(":memory:")
    wh.upsert_players([{"puuid": "p", "platform": "na1", "tier": "MASTER"}])
    c = RiotClient("k", "na1", rate_limits=[(1000, 1.0)], transport=httpx.MockTransport(handler))
    with pytest.raises(httpx.HTTPStatusError):
        async with c:
            await collector.discover_matches(c, wh, tiers=["MASTER"])
    assert [p for p, _ in wh.players_to_crawl(["MASTER"])] == ["p"]

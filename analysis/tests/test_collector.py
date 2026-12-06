"""端到端测试三步采集：假 Riot 服务器 + 内存 DuckDB。"""

import httpx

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

        new = await collector.discover_matches(c, wh, tiers=["CHALLENGER", "GRANDMASTER", "MASTER"])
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

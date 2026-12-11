from fastapi.testclient import TestClient

from tft_analysis.service.app import create_app


def test_websocket_roundtrip():
    client = TestClient(create_app())
    with client.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "snapshot"
        ws.send_text('{"type": "augment_options_shown", "options": ["a", "b", "c"]}')
        msg = ws.receive_json()
        assert msg["type"] == "update"
        assert msg["changes"] == ["augment_options"]
        assert msg["plan"]["modules"] == ["augment_ranking"]

        # 状态没变的事件也会收到 ack，保证「每个事件一条回复」
        ws.send_text('{"type": "augment_options_shown", "options": ["a", "b", "c"]}')
        assert ws.receive_json()["type"] == "ack"

        ws.send_text('{"type": "gold_changed", "gold": -3}')
        assert ws.receive_json()["type"] == "error"

    assert client.get("/state").json()["augment_options"] == ["a", "b", "c"]
    assert client.get("/health").json() == {"ok": True}


def test_service_pushes_comp_recommendations():
    from synthetic import make_warehouse

    from tft_analysis.analytics.knowledge import build_knowledge

    client = TestClient(create_app(knowledge=build_knowledge(make_warehouse())))
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_text('{"type": "board_updated", "board": [{"character_id": "T1", "star": 2}]}')
        msg = ws.receive_json()
        comps = msg["recommendations"]["comps"]
        assert len(comps) == 3 and {"est_placement", "overlap", "evidence", "missing"} <= comps[0].keys()
        # 只改金币：阵容排序不重算，但推荐包沿用上一次的结果
        ws.send_text('{"type": "gold_changed", "gold": 10}')
        assert ws.receive_json()["recommendations"]["comps"] == comps


def test_service_pushes_item_plan():
    from synthetic import make_warehouse

    from tft_analysis.analytics.knowledge import build_knowledge

    client = TestClient(create_app(knowledge=build_knowledge(make_warehouse())))
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_text('{"type": "board_updated", "board": [{"character_id": "M1", "star": 2}]}')
        items = ws.receive_json()["recommendations"]["items"]
        assert {"comp_id", "actions", "targets"} <= items.keys()


def test_service_pushes_shop_and_economy():
    from synthetic import make_warehouse

    from tft_analysis.analytics.knowledge import build_knowledge

    client = TestClient(create_app(knowledge=build_knowledge(make_warehouse(), lam=None)))
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_text('{"type": "shop_updated", "slots": ["M1", "T1", null, "R1", "F3"]}')
        rec = ws.receive_json()["recommendations"]
        assert [a["slot"] for a in rec["shop"]] == [0, 1, 3, 4]
        assert rec["economy"]["action"] in {"level", "roll", "save", "roll_down"}


def test_panel_page_and_snapshot_carries_recommendations():
    from synthetic import make_warehouse

    from tft_analysis.analytics.knowledge import build_knowledge

    client = TestClient(create_app(knowledge=build_knowledge(make_warehouse())))
    page = client.get("/")
    assert page.status_code == 200 and "TFT 决策助手" in page.text and "/ws" in page.text
    with client.websocket_connect("/ws") as ws:
        ws.receive_json()
        ws.send_text('{"type": "board_updated", "board": [{"character_id": "T1", "star": 2}]}')
        ws.receive_json()
    # 中途打开的窗口：快照里直接带上当前推荐，不用等下一个事件
    with client.websocket_connect("/ws") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot" and snap["recommendations"]["comps"]

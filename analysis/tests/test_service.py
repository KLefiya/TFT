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

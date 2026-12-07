"""本地分析服务入口。

一个进程同时提供：
- WebSocket /ws：Overwolf 客户端把游戏事件发进来；服务把新状态和推荐推回去。
- HTTP GET /state、/health：调试和外部窗口首次加载时用。

为什么用 WebSocket 而不是 HTTP 轮询：状态变化是服务端先知道的，需要「推」给窗口；
轮询要么延迟高、要么浪费请求，WebSocket 一条长连接双向通信，正好满足 1 秒内刷新的目标。

当前只维护一个对局会话（单机单玩家），够用且简单。
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from ..analytics.knowledge import Knowledge
from ..ranking.comp_ranker import RankStabilizer, score_comps
from ..state import GameState, Transition, parse_event, reduce
from .workflow import Plan, plan_for

log = logging.getLogger(__name__)


class GameSession:
    def __init__(self, knowledge: Knowledge | None = None) -> None:
        self.state = GameState()
        self.clients: set[WebSocket] = set()
        self.knowledge = knowledge
        self.stabilizer = RankStabilizer()
        self.recommendations: dict = {}

    def recompute(self, t: Transition, plan: Plan) -> dict:
        """按调度计划重算需要更新的模块；没被触发的模块沿用上一次的结果。"""
        if "reset" in plan.modules:
            self.stabilizer.reset()
            self.recommendations = {}
        if self.knowledge and "comp_ranking" in plan.modules:
            scores = score_comps(t.state, self.knowledge.comps, self.knowledge.rules, top_k=5)
            self.recommendations["comps"] = [asdict(s) for s in self.stabilizer.update(scores)]
        return self.recommendations

    async def broadcast(self, message: dict) -> None:
        dead = []
        for ws in self.clients:
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


def create_app(knowledge: Knowledge | None = None, knowledge_dir: Path | None = None) -> FastAPI:
    if knowledge is None and knowledge_dir and (knowledge_dir / "comps.json").exists():
        knowledge = Knowledge.load(knowledge_dir)
        log.info("已加载知识库：%d 个阵容", len(knowledge.comps))
    app = FastAPI(title="TFT 决策助手分析服务", version="0.1.0")
    session = GameSession(knowledge)
    app.state.session = session

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/state")
    def get_state() -> dict:
        return session.state.model_dump(mode="json")

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        session.clients.add(ws)
        # 新连接先拿到一份完整状态，避免窗口打开时是空白
        await ws.send_json({"type": "snapshot", "state": session.state.model_dump(mode="json")})
        try:
            while True:
                raw = await ws.receive_text()
                try:
                    event = parse_event(raw)
                except ValidationError as exc:
                    await ws.send_json({"type": "error", "detail": exc.errors(include_url=False)})
                    continue
                t = reduce(session.state, event)
                if not t.changes:
                    # 协议约定：每个事件都有且只有一条回复（update / ack / error），
                    # 发送方据此确认事件已处理，回放工具也靠它保证顺序和不丢事件。
                    await ws.send_json({"type": "ack", "version": t.state.version})
                    continue
                session.state = t.state
                plan = plan_for(t)
                await session.broadcast(
                    {
                        "type": "update",
                        "state": t.state.model_dump(mode="json"),
                        "changes": sorted(t.changes),
                        "plan": asdict(plan),
                        "recommendations": session.recompute(t, plan),
                    }
                )
        except WebSocketDisconnect:
            pass
        finally:
            session.clients.discard(ws)

    return app


def _default_app() -> FastAPI:
    from ..config import Settings

    return create_app(knowledge_dir=Settings().knowledge_dir)


app = _default_app()

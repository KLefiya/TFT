"""本地分析服务入口。

一个进程同时提供：
- WebSocket /ws：Overwolf 客户端把游戏事件发进来；服务把新状态和推荐推回去。
- HTTP GET /state、/health：调试和外部窗口首次加载时用。

为什么用 WebSocket 而不是 HTTP 轮询：状态变化是服务端先知道的，需要「推」给窗口；
轮询要么延迟高、要么浪费请求，WebSocket 一条长连接双向通信，正好满足 1 秒内刷新的目标。

当前只维护一个对局会话（单机单玩家），够用且简单。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import ValidationError

from ..analytics.knowledge import Knowledge
from ..augments.ranker import comp_weights, prerank, rank_options
from ..explain import templates
from ..explain.evidence import augment_options_evidence
from ..explain.explainer import Explainer
from ..ranking.comp_ranker import CompScore, RankStabilizer, score_comps
from ..ranking.economy import advise_economy
from ..ranking.item_planner import plan_items
from ..ranking.pivot import PivotAdvice, advise_pivot
from ..ranking.shop import advise_shop
from ..state import GameState, Transition, parse_event, reduce
from .workflow import Plan, plan_for

log = logging.getLogger(__name__)


class GameSession:
    def __init__(self, knowledge: Knowledge | None = None, explainer: Explainer | None = None) -> None:
        self.state = GameState()
        self.explainer = explainer
        # 等 LLM 改写的证据，连同产生它的状态版本（本次 update 里先放模板句）
        self.pending_evidence: tuple[int, dict] | None = None
        self.background: set[asyncio.Task] = set()
        self.clients: set[WebSocket] = set()
        self.knowledge = knowledge
        self.stabilizer = RankStabilizer()
        self.recommendations: dict = {}
        self.comp_scores: list[CompScore] = []
        self.pivot: PivotAdvice | None = None

    def recompute(self, t: Transition, plan: Plan) -> dict:
        """按调度计划重算需要更新的模块；没被触发的模块沿用上一次的结果。"""
        if "reset" in plan.modules:
            self.stabilizer.reset()
            self.recommendations = {}
            self.pending_evidence = None
        k = self.knowledge
        if not k:
            return self.recommendations
        if "comp_ranking" in plan.modules:
            raw = (
                k.learned.rank(t.state, k.comps, k.rules, top_k=5)
                if k.learned
                else score_comps(t.state, k.comps, k.rules, top_k=5)
            )
            self.comp_scores = self.stabilizer.update(raw)
            self.recommendations["comps"] = [asdict(s) for s in self.comp_scores]
            self.pivot = advise_pivot(t.state, self.comp_scores, self.pivot)
            self.recommendations["pivot"] = asdict(self.pivot) if self.pivot else None
        comps_changed = "comp_ranking" in plan.modules
        if "shop_advice" in plan.modules or comps_changed:
            self.recommendations["shop"] = [
                asdict(a) for a in advise_shop(t.state, self.comp_scores, k.comps)
            ]
        if "economy" in plan.modules or comps_changed:
            eco = advise_economy(t.state, self.comp_scores, k.comps)
            self.recommendations["economy"] = asdict(eco) if eco else None
        if k.item_stats and ("item_planning" in plan.modules or "comp_ranking" in plan.modules):
            self.recommendations["items"] = asdict(
                plan_items(t.state, self.comp_scores, k.item_stats, k.item_recipes)
            )
        if k.effect_values and k.augment_tags:
            weights = comp_weights(self.comp_scores)
            # 阵容排序变了，海克斯价值也跟着变，所以预排序也要重算
            if "augment_preranking" in plan.modules or "comp_ranking" in plan.modules:
                columns = prerank(
                    k.augment_catalog, k.augment_tags, weights, k.effect_values, k.augment_overrides
                )
                self.recommendations["augment_preranking"] = {
                    col: [asdict(s) for s in scores] for col, scores in columns.items()
                }
            if t.state.augment_options and (
                "augment_ranking" in plan.modules or "comp_ranking" in plan.modules
            ):
                ranked = rank_options(
                    list(t.state.augment_options),
                    k.augment_tags,
                    weights,
                    k.effect_values,
                    k.augment_overrides,
                    k.augment_names,
                )
                self.recommendations["augment_options"] = [asdict(s) for s in ranked]
                evidence = augment_options_evidence(ranked, self.comp_scores)
                self.recommendations["augment_explanation"] = {
                    "text": templates.render(evidence),
                    "source": "template",
                }
                self.pending_evidence = (t.state.version, evidence)
            elif not t.state.augment_options:
                self.pending_evidence = None
                self.recommendations.pop("augment_options", None)
                self.recommendations.pop("augment_explanation", None)
        return self.recommendations

    def schedule_explanation(self, version: int) -> None:
        """后台让 LLM 改写模板句，不阻塞事件处理；完成后推一条 explanation 消息。"""
        pending, self.pending_evidence = self.pending_evidence, None
        # 只解释这次事件刚算出来的证据；旧证据对应的选项可能已经关掉了
        if not (self.explainer and pending and pending[0] == version):
            return
        evidence = pending[1]
        task = asyncio.create_task(self._explain(version, evidence))
        self.background.add(task)  # 保留引用，防止任务被垃圾回收
        task.add_done_callback(self.background.discard)

    async def _explain(self, version: int, evidence: dict) -> None:
        exp = await self.explainer.explain(evidence)
        if exp.source != "llm" or self.state.version != version:
            return  # 模板句已经发过；状态已变则这句话过时了，丢掉
        self.recommendations["augment_explanation"] = {"text": exp.text, "source": "llm"}
        await self.broadcast(
            {
                "type": "explanation",
                "state_version": version,
                "target": "augment_options",
                "text": exp.text,
            }
        )

    async def broadcast(self, message: dict) -> None:
        dead = []
        for ws in self.clients:
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


def create_app(
    knowledge: Knowledge | None = None,
    knowledge_dir: Path | None = None,
    explainer: Explainer | None = None,
) -> FastAPI:
    if knowledge is None and knowledge_dir and (knowledge_dir / "comps.json").exists():
        knowledge = Knowledge.load(knowledge_dir)
        log.info("已加载知识库：%d 个阵容", len(knowledge.comps))
    app = FastAPI(title="TFT 决策助手分析服务", version="0.1.0")
    session = GameSession(knowledge, explainer)
    app.state.session = session

    @app.get("/", include_in_schema=False)
    def panel() -> FileResponse:
        """推荐面板：浏览器打开 http://127.0.0.1:8000/ 即可，将来 Overwolf 窗口也加载这个页面。"""
        return FileResponse(Path(__file__).parent / "static" / "panel.html")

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
        await ws.send_json(
            {
                "type": "snapshot",
                "state": session.state.model_dump(mode="json"),
                "recommendations": session.recommendations,
            }
        )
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
                if plan.needs_llm:
                    session.schedule_explanation(t.state.version)
        except WebSocketDisconnect:
            pass
        finally:
            session.clients.discard(ws)

    return app


def _default_app() -> FastAPI:
    from ..config import Settings

    s = Settings()
    explainer = None
    if s.llm_explanations:
        try:
            import anthropic

            explainer = Explainer(anthropic.AsyncAnthropic(), model=s.explain_model)
        except Exception as exc:  # 没有凭据也能用，只是理由一直是模板句
            log.info("LLM 解释未启用（%s），使用模板句", exc)
    return create_app(knowledge_dir=s.knowledge_dir, explainer=explainer)


app = _default_app()

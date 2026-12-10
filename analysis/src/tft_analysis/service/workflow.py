"""实时 Workflow 的骨架：根据「变化集」决定要重算哪些模块。

第 1 步（当前 PR）只实现「调度表」：给出本次状态变化应该触发哪些模块，
各模块本身（阵容排序、海克斯排序……）在后续 PR 里逐个接上，每接一个就把 None 换成真实结果。

调度表直接对应设计文档「触发策略」一节。把它写成数据而不是一堆 if，
好处是一眼能看清「什么变化 -> 重算什么」，也方便测试和以后加模块。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..state import Transition

# 状态字段 -> 受影响的下游模块
TRIGGERS: dict[str, tuple[str, ...]] = {
    "board": ("features", "comp_ranking", "item_planning"),
    "bench": ("features", "comp_ranking", "item_planning"),
    "shop": ("features", "comp_ranking", "shop_advice"),
    "item_bench": ("item_planning", "comp_ranking"),
    "augment_options": ("augment_ranking",),
    "augments": ("features", "comp_ranking", "augment_preranking"),
    # 每个小回合都全量重算；进入新阶段（stage 变化）时额外让 LLM 写一段阶段总结
    "round": ("features", "comp_ranking", "augment_preranking", "economy"),
    "stage": ("features", "comp_ranking", "augment_preranking", "economy", "stage_summary"),
    "opponents": ("contest_features", "comp_ranking"),
    "gold": ("economy",),
    "level": ("features", "comp_ranking", "economy"),
    "hp": ("economy",),
    "match_id": ("reset",),
    "placement": ("post_game_log",),  # 对局结束：把整局推荐与实际选择写入追踪日志，供离线评估
}

# 需要调用 LLM 生成解释的模块（其余模块只出数字，LLM 不参与打分）
LLM_MODULES = {"augment_ranking", "stage_summary"}


@dataclass
class Plan:
    state_version: int
    modules: list[str] = field(default_factory=list)
    needs_llm: bool = False


def plan_for(t: Transition) -> Plan:
    modules: list[str] = []
    if t.event.type == "match_started":
        # 新对局一定要重置推荐历史；不能只看 match_id 是否变化（客户端可能不给 match_id）
        modules.append("reset")
    for change in sorted(t.changes):
        for m in TRIGGERS.get(change, ()):
            if m not in modules:
                modules.append(m)
    return Plan(t.state.version, modules, any(m in LLM_MODULES for m in modules))

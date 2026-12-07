/**
 * 客户端 <-> 本地 Python 服务的通信协议。
 *
 * 这里的类型必须和 analysis/src/tft_analysis/state/events.py 保持一致。
 * Python 端是「唯一事实来源」：改了事件后运行 `uv run tft export-schema`，
 * 会更新 client/schema/events.schema.json，再据此核对或自动生成本文件
 * （以后可以接 json-schema-to-typescript 自动生成）。
 */

export interface UnitPiece {
  character_id: string;
  star?: number; // 1–4，默认 1
  items?: string[];
  position?: string | null; // 备战席为 null
}

interface Base {
  ts?: number | null; // Unix 秒
}

export type GameEvent = Base &
  (
    | { type: "match_started"; match_id?: string | null }
    | { type: "round_changed"; stage: number; round: number; round_type?: string | null }
    | { type: "gold_changed"; gold: number }
    | { type: "level_changed"; level: number; xp?: number }
    | { type: "health_changed"; hp: number }
    | { type: "shop_updated"; slots: (string | null)[] }
    | { type: "board_updated"; board?: UnitPiece[]; bench?: UnitPiece[] }
    | { type: "item_bench_updated"; items?: string[] }
    | { type: "augment_options_shown"; options: string[]; source?: "overwolf" | "manual" | "ocr" }
    | { type: "augment_picked"; augment: string }
    | { type: "opponent_updated"; name: string; hp?: number | null; board?: UnitPiece[] | null }
    | { type: "match_ended"; placement: number }
  );

/**
 * 服务端推回来的消息：每个事件恰好对应一条 update / ack / error。
 * explanation 是服务端主动推的（LLM 改写好的推荐理由），不算事件回复；
 * state_version 和当前状态不一致时说明已经过时，忽略即可。
 */
export type ServerMessage =
  | { type: "snapshot"; state: GameState }
  | {
      type: "update";
      state: GameState;
      changes: string[];
      plan: { state_version: number; modules: string[]; needs_llm: boolean };
      recommendations: unknown | null; // 第 1 阶段后续 PR 定义推荐包结构
    }
  | { type: "explanation"; state_version: number; target: "augment_options"; text: string }
  | { type: "ack"; version: number }
  | { type: "error"; detail: unknown };

export interface GameState {
  version: number;
  in_match: boolean;
  match_id: string | null;
  stage: number | null;
  round: number | null;
  round_type: string | null;
  gold: number;
  level: number;
  xp: number;
  hp: number;
  shop: (string | null)[];
  board: UnitPiece[];
  bench: UnitPiece[];
  item_bench: string[];
  augments: string[];
  augment_options: string[];
  opponents: { name: string; hp: number | null; board: UnitPiece[] }[];
  placement: number | null;
}

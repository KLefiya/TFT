/**
 * 【接口桩】把 Overwolf 游戏事件（GEP）翻译成本项目的 GameEvent。
 *
 * 现状：真实的 Overwolf 应用需要在装有游戏的 Windows 电脑上开发和调试，
 * 所以这里只定义「翻译层」的形状。Python 服务和回放工具已经可以独立运行，
 * 等在 Windows 上接入时，只需要实现 translate()，下游完全不用改。
 *
 * 待在真机上校准的内容（不要凭文档猜，要对照真实事件日志）：
 * - Overwolf TFT 接口里 board / bench / store / me / roster / augments 等字段的确切 JSON 结构；
 * - 弈子 ID 的写法是否与 Riot API 的 character_id 一致（不一致就在这里做映射）。
 */
import type { GameEvent } from "./protocol";

/** Overwolf onInfoUpdates2 / onNewEvents 回调里拿到的原始数据（结构待校准）。 */
export interface OverwolfInfoUpdate {
  feature: string;
  category?: string;
  key?: string;
  value?: unknown;
}

export interface OverwolfAdapter {
  /** 一条 Overwolf 原始更新可能对应 0 条或多条 GameEvent。 */
  translate(update: OverwolfInfoUpdate): GameEvent[];
}

/** 占位实现：什么都不翻译。真机开发时替换。 */
export const stubAdapter: OverwolfAdapter = {
  translate: () => [],
};

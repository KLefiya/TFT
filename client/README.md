# Overwolf 客户端（接口桩）

这个目录将来是一个 Overwolf 应用：读取 TFT 实时游戏事件 → 转发给本地 Python 服务 → 在独立桌面窗口里显示推荐。

**当前状态：只有接口，没有可运行的 Overwolf 应用。** 原因是 Overwolf 应用必须在装有游戏的 Windows 电脑上开发调试。
为了不卡住进度，系统被设计成「客户端很薄」：所有逻辑都在 Python 服务里，客户端只做两件事——翻译事件、渲染结果。
在没有游戏的环境里，用 `uv run tft send-replay` 回放事件文件来代替客户端。

| 文件 | 作用 |
| --- | --- |
| `src/protocol.ts` | 事件与服务端消息的类型，和 Python 端 `state/events.py` 一一对应 |
| `src/service-connection.ts` | WebSocket 连接、断线重连与补发 |
| `src/overwolf-adapter.ts` | Overwolf 原始事件 → `GameEvent` 的翻译层（待在真机上实现） |
| `schema/events.schema.json` | 由 `uv run tft export-schema` 从 Python 端导出的 JSON Schema |

类型检查：`npm install && npm run typecheck`

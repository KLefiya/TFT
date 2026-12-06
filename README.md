# TFT AI 决策助手

一个在游戏外独立运行的云顶之弈（TFT）决策辅助系统：读取对局状态，用统计和机器学习算出阵容、海克斯、装备的推荐，再由 LLM 把结果解释成人话。系统不操作游戏，最终决策由玩家做出。

核心原则：**数字由模型算，话由 LLM 说。** LLM 不参与打分和排序，只负责解释与对话。这样推荐可复现、可评估，也能在面试时讲清楚「为什么这不是一个 LLM 套壳」。

> 完整设计见设计文档 v0.1（阵容推荐、海克斯排序、模型、局外知识库、路线图、评估方法）。本 README 只讲代码是怎么组织的、为什么这样组织。

## 当前进度

| 阶段 | 内容 | 状态 |
| --- | --- | --- |
| 0 数据底座 | Riot API 采集管线、DuckDB 入库、事件 Schema、GameState、回放 | ✅ 本 PR |
| 0 数据底座 | 版本静态数据（CommunityDragon） | ✅ 代码完成，待联网实测 |
| 1 实时 MVP | 本地服务 + WebSocket 骨架、增量调度表 | ✅ 骨架（推荐模块未接） |
| 1 实时 MVP | 阵容聚类、统计版阵容排序、可达性计算、海克斯排序与三列预排序、LLM 解释 | ⏳ 后续 PR |
| 1 实时 MVP | Overwolf 客户端 | ⏳ 只有接口桩，需要 Windows + 游戏 |

## 系统长什么样

```
 ┌─────────────── 离线（每天 / 手动） ───────────────┐
 │ Riot API ──► 采集管线 ──► DuckDB ──► 统计 / 聚类 / 模型 ──► 版本知识库 │
 └───────────────────────────────────────────────────┘
                                                    │ 开局时加载
 ┌─────────────── 实时（每个状态变化） ──────────────▼┐
 │ Overwolf 客户端 ──事件──► Reducer ──► GameState ──► 调度表 ──► 推荐模块 ──► LLM 解释 │
 │      ▲                                                                │       │
 │      └──────────────────────── WebSocket 推送 ◄─────────────────────────┘       │
 └──────────────────────────────────────────────────────────────────────┘
```

两个本地进程：

- **Overwolf 客户端（TypeScript，`client/`）**：读取游戏事件、显示外部窗口。Overwolf 应用只能用 JS/TS 写，所以这部分必须是 TS。
- **Python 分析服务（`analysis/`）**：状态、统计、模型、LLM 都在这里。数据处理和机器学习的生态在 Python。

客户端被刻意做得很薄，只翻译事件和渲染结果。好处是：没有游戏的时候，用录制好的事件文件回放就能开发和测试全部逻辑。

## 目录结构

```
TFT/
├── analysis/                     Python 分析服务（uv 管理）
│   ├── src/tft_analysis/
│   │   ├── config.py             配置（环境变量 / .env，密钥不进代码）
│   │   ├── riot/                 Riot API：两级路由、多窗口限流、重试
│   │   ├── pipeline/             采集管线（玩家 → 对局 ID → 对局详情）与 JSON 展开
│   │   ├── storage/              DuckDB 建表与读写、Parquet 导出
│   │   ├── static_data/          CommunityDragon 静态数据
│   │   ├── state/                事件 Schema、不可变 GameState、Reducer、回放
│   │   ├── service/              FastAPI + WebSocket 服务、增量调度表
│   │   └── cli.py                命令行入口 `tft`
│   └── tests/                    单元测试（不需要网络和 API Key）
├── client/                       Overwolf 客户端（接口桩）
├── fixtures/sample_game.jsonl    示例事件文件（合成数据）
└── data/                         本地数据库与导出文件（不提交）
```

## 快速开始

需要 Python 3.12+ 和 [uv](https://docs.astral.sh/uv/)。

```bash
cd analysis
uv sync                     # 安装依赖
uv run pytest               # 跑测试（不需要 Key）

# 不需要 Key 也能体验实时链路：
uv run tft replay ../fixtures/sample_game.jsonl      # 离线回放，打印每步变化和要重算的模块
uv run tft serve                                     # 终端 1：启动本地服务
uv run tft send-replay ../fixtures/sample_game.jsonl # 终端 2：模拟客户端发送事件
```

采集真实数据（需要 Riot API Key）：

```bash
cp .env.example .env        # 填入 TFT_RIOT_API_KEY 和 TFT_PLATFORM
uv run tft collect --max-players 50 --fetch-limit 200   # 小规模试跑
uv run tft summary          # 看库里有多少数据
uv run tft collect          # 正式采集；可以随时中断，再次运行会自动续跑
```

> ⚠️ `.env` 已在 `.gitignore` 里，Key 永远不要提交。开发者 Key 24 小时过期，过期后会看到「Key 无效或已过期」的报错，去开发者后台重新生成即可。

## 关键设计选择与理由

下面每一条都是面试可能被问到的点。

### 1. 采集管线：三步走，每步落库

`高分段玩家 → 对局 ID → 对局详情`，每一步的结果都写进 DuckDB。

- **断点续传**：进度在库里（`players.last_crawled_at`、`match_queue.status`），任何时候中断，重跑都从上次的位置继续。
- **去重省请求**：一局有 8 个玩家，同一局会被发现 8 次。先进队列去重，再拉详情，详情请求数减少到约 1/8。
- **增量同步**：玩家拉过一次后，下次只拉 `last_crawled_at` 之后的对局。每天刷新时只有新增部分需要请求。
- **原始 JSON 存档**：`matches.raw` 保留原文。字段解析写错了或者需要新字段，重新解析即可，不用重新请求。

### 2. 限流：多窗口滑动日志

Riot 的限额是多个窗口**同时**生效，开发者 Key 是「每秒 20 次」**并且**「每 120 秒 100 次」。`riot/rate_limiter.py` 记录最近的请求时间戳，发请求前检查每个窗口，满了就算出要等多久。

- 为什么不是令牌桶：令牌桶允许攒令牌后突发，而 Riot 服务端按固定窗口计数，滑动日志更保守，基本不会触发 429。
- 每个路由主机（`na1`、`americas`）各一个限流器，因为 Riot 是按主机分别计数的。
- 收到 429 时以服务端的 `Retry-After` 为准整体暂停；5xx 和网络错误指数退避重试；401/403 是 Key 问题，重试无意义，直接停下。

### 3. 段位：大师+ 默认，钻石兜底

默认采集王者、宗师、大师。大师+ 玩家数少于阈值（`TFT_DIAMOND_FALLBACK_MIN_PLAYERS`，默认 300，例如赛季初或小服）时，自动把钻石 I–IV 也加进来。玩家段位存在 `players.tier`，视图 `participants_with_tier` 把段位挂到每个参与者上，分析时再按段位过滤或加权，所以多采钻石不会污染大师+ 的统计。

### 4. 为什么用 DuckDB

DuckDB 是嵌入式的分析型数据库：一个文件就是整个库，不用装服务；列式存储，对百万行做 `GROUP BY` 很快。本项目的使用方式是「采集一次、反复做统计」，正好是它擅长的。需要拿去做实验时，`tft export-parquet` 导出 Parquet，Polars / Pandas 直接读。

### 5. 实时状态：事件溯源 + 不可变状态 + 纯函数 Reducer

```
新状态, 变化集 = reduce(旧状态, 事件)
```

- **事件是快照式的**：`board_updated` 携带整个棋盘，而不是「买了一张卡」。这和 Overwolf 接口的数据形态一致，而且丢一条消息会被下一条纠正，不会越积越错。
- **GameState 不可变**：每次变化生成新对象并且 `version + 1`。推荐模块计算时拿到的状态不会被别人改掉，也能保留历史快照方便调试。
- **Reducer 是纯函数**：同样的事件序列一定得到同样的状态。所以录下一局的事件文件就能完美复现，开发、压测、复盘、测试都靠它。

### 6. 增量调度：变化集决定重算什么

`service/workflow.py` 里的 `TRIGGERS` 表写明「哪个字段变了 → 哪些模块要重算」，直接对应设计文档的「触发策略」。比如只有金币变了，只重算运营建议，不做阵容召回；海克斯选项出现时，只触发海克斯排序并调用 LLM。这是做到「1 秒内刷新」的关键。写成一张表而不是一堆 `if`，一眼就能看清，也方便测试。

### 7. 协议：每个事件恰好一条回复

客户端每发一个事件，服务端回且只回一条 `update`（状态变了）、`ack`（没变）或 `error`（格式错误）。发送方据此确认事件已处理，回放工具也靠它保证顺序、不丢事件。事件 Schema 以 Python 端为准，`tft export-schema` 导出 JSON Schema 给 TypeScript 端对齐。

### 8. 合规提醒

设计文档「数据来源与合规可行性」一节已经说明：Riot 的 TFT 开发者政策禁止基于当前对局状态的实时推荐。本项目作为个人项目本地运行、不分发；对手相关功能默认关闭。是否在排位中使用由使用者自行决定。

## 测试

```bash
cd analysis && uv run pytest
```

测试全部离线：Riot 服务器用 `httpx.MockTransport` 模拟，数据库用内存 DuckDB，限流器用假时钟（不真的等 120 秒）。覆盖限流、路由与重试、JSON 展开、入库幂等、三步采集与续跑、钻石兜底、Reducer 各分支、回放确定性、WebSocket 往返。

## 已知限制

真实数据实测（2026-12-06，euw1，第 19 赛季）发现的情况：

- **对局接口已不返回海克斯**：`participants.augments` 会是空的。海克斯排序的数据来源需要另行设计。
- **版本号被屏蔽**：`game_version` 返回 `"TFT Unreal Version ?.?.?.?"`。版本改为按对局时间查 `storage/patch_calendar.csv` 推断（视图 `matches_with_patch`）；新版本上线时在 CSV 里加一行「版本号, 上线时间」即可。日历为空时按赛季归类（如 `set19`）。
- **CommunityDragon 更新滞后**：新赛季刚上线时可能还没有对应的静态数据，第 19 赛季弈子 ID 形如 `DA_Galio19`。

- 示例对局和事件文件是**合成数据**，弈子和海克斯 ID 是占位符。
- CommunityDragon 静态数据的解析是按其公开格式写的，只用小样本测过，第一次联网下载时需要核对。
- Overwolf 事件的真实 JSON 结构需要在 Windows 真机上核对后再实现翻译层。

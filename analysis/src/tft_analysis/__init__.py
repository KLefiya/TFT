"""TFT 决策助手的本地 Python 分析服务。

子包一览（详见仓库根目录 README）：
- riot/        Riot 官方 API 客户端：路由、限流、重试
- pipeline/    离线采集管线：高分段玩家 -> 对局 ID -> 对局详情
- storage/     DuckDB 数据仓库：建表、入库、断点续传状态
- static_data/ 版本静态数据（弈子、羁绊、装备、海克斯）
- state/       实时对局状态：事件 Schema、不可变 GameState、纯函数 Reducer、回放
- service/     FastAPI + WebSocket 服务，Overwolf 客户端连到这里
"""

__version__ = "0.1.0"

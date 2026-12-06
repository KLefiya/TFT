-- 表结构说明
-- 采集状态表（players、match_queue）让采集可以随时中断、随时续跑：
--   进度都在数据库里，重启后从 status='pending' 的地方继续，不会重复请求。
-- 分析表（matches、participants、units、traits）是把对局 JSON 展开后的「宽表」，
--   之后的聚类和统计都直接对它们写 SQL。
-- matches.raw 保留原始 JSON：Riot 字段变了或者想要新字段时，不用重新请求就能重新解析。

CREATE TABLE IF NOT EXISTS players (
    puuid               VARCHAR PRIMARY KEY,
    platform            VARCHAR NOT NULL,
    tier                VARCHAR NOT NULL,   -- CHALLENGER / GRANDMASTER / MASTER / DIAMOND
    division            VARCHAR,            -- 大师及以上为 I
    league_points       INTEGER,
    wins                INTEGER,
    losses              INTEGER,
    updated_at          TIMESTAMP NOT NULL,
    last_crawled_at     TIMESTAMP           -- 上次拉这个玩家对局 ID 的时间，用于增量同步
);

CREATE TABLE IF NOT EXISTS match_queue (
    match_id            VARCHAR PRIMARY KEY,
    region              VARCHAR NOT NULL,
    discovered_from     VARCHAR,            -- 从哪个玩家发现的
    discovered_at       TIMESTAMP NOT NULL,
    status              VARCHAR NOT NULL DEFAULT 'pending',  -- pending / done / skipped / failed
    attempts            INTEGER NOT NULL DEFAULT 0,
    last_error          VARCHAR
);

CREATE TABLE IF NOT EXISTS matches (
    match_id            VARCHAR PRIMARY KEY,
    region              VARCHAR NOT NULL,
    game_datetime       TIMESTAMP,
    game_length         DOUBLE,
    game_version        VARCHAR,
    patch               VARCHAR,            -- 从 game_version 解析出的版本号，如 16.23
    queue_id            INTEGER,
    tft_set_number      INTEGER,
    tft_set_core_name   VARCHAR,
    raw                 JSON
);

CREATE TABLE IF NOT EXISTS participants (
    match_id                VARCHAR NOT NULL,
    puuid                   VARCHAR NOT NULL,
    placement               INTEGER NOT NULL,
    level                   INTEGER,
    gold_left               INTEGER,
    last_round              INTEGER,
    time_eliminated         DOUBLE,
    total_damage_to_players INTEGER,
    players_eliminated      INTEGER,
    augments                VARCHAR[],
    PRIMARY KEY (match_id, puuid)
);

CREATE TABLE IF NOT EXISTS units (
    match_id        VARCHAR NOT NULL,
    puuid           VARCHAR NOT NULL,
    slot            INTEGER NOT NULL,       -- 该玩家棋盘上的第几个弈子（同名弈子可以出现两次）
    character_id    VARCHAR NOT NULL,
    star            INTEGER,                -- Riot 字段名叫 tier，这里改叫 star，避免和段位 tier 混淆
    rarity          INTEGER,
    items           VARCHAR[],
    PRIMARY KEY (match_id, puuid, slot)
);

CREATE TABLE IF NOT EXISTS traits (
    match_id        VARCHAR NOT NULL,
    puuid           VARCHAR NOT NULL,
    name            VARCHAR NOT NULL,
    num_units       INTEGER,
    style           INTEGER,                -- 0 未激活，1 铜，2 银，3 金，4 彩
    tier_current    INTEGER,
    tier_total      INTEGER,
    PRIMARY KEY (match_id, puuid, name)
);

-- 版本日历：Riot 现在把 game_version 屏蔽成 "Version ?.?.?.?"，只能按对局时间推断版本。
-- 每个版本一行（版本号、上线时间），由 patch_calendar.csv 加载。
CREATE TABLE IF NOT EXISTS patch_calendar (
    patch       VARCHAR PRIMARY KEY,
    start_utc   TIMESTAMP NOT NULL
);

-- 带版本的对局视图：ASOF JOIN 给每局找「开始时间不晚于它」的最近一个版本。
-- game_version 能解析出版本号时优先用它；日历也查不到时退化为赛季编号，如 set19。
CREATE OR REPLACE VIEW matches_with_patch AS
SELECT m.* EXCLUDE (patch, raw),
       coalesce(m.patch, c.patch, 'set' || m.tft_set_number::VARCHAR) AS patch
FROM matches m
ASOF LEFT JOIN patch_calendar c ON m.game_datetime >= c.start_utc;

-- 带段位的参与者视图：分析时按「大厅平均段位」过滤或加权。
-- 玩家段位用采集时的快照，不在库里的玩家（低于采集门槛）记为 NULL。
CREATE OR REPLACE VIEW participants_with_tier AS
SELECT p.*, pl.tier AS player_tier
FROM participants p
LEFT JOIN players pl USING (puuid);

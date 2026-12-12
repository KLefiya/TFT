# 人工核对的参考表

Data Dragon（Set 19 的官方静态数据）缺两样东西：海克斯的品质（白银 / 黄金 / 棱彩）和装备合成配方。
这里的表是从公开网站**人工读取、交叉核对**后整理的，不是爬虫抓取。按名字对到静态数据的 ID 上。

- `set19_augment_tiers.csv`：来源 tftanalytics.com/en/augments 和 tftactics.gg/db/augments（2026-12-11 读取）。
  两边都有且品质一致的 339 个；只在一边出现的也保留（`sources` 只有一个来源，多是已禁用或刚改名的海克斯）。
  两边冲突的（Bundle o' Shrooms：同名有白银和黄金两个）不写，交给 ID 后缀推断。
- `set19_item_recipes.csv`：来源 mobalytics.gg/tft/set19/items/combined 和 seemeta.com/en/tft/set-19/items，
  55 件（39 件成装 + 16 个纹章/金铲金锅）两边完全一致；tftactics.gg 的物品合成器上能看到的部分也一致。
- `set19_augment_strength.csv`（列 name,source,tier）：海克斯**强度**档位，2026-12-11 读取 19.1 的
  metasrc.com/tft/tier-list/augments（按对局统计，全段位，S+ 到 D）、pivottft.com/augments（编辑评级，S 到 C）、
  seemeta.com/en/tft/set-19/augments（编辑评级；页面太长只读到 S、A 和大部分 B，没有 C/D）。
  三个来源分开存，不合并：它们彼此相关性很低，`tft check-augments` 会单独报告每个来源和共识。

新赛季要重做一份：照同样的方法读两个以上来源，一致的写进 `set{N}_*.csv`。
- `set19_augment_details.csv`（列 name,detail,sources）：官方描述只写「随机奖励」的海克斯的具体奖励表（掷骰子、金蛋、盲盒包等），
  2026-12-11 从 seemeta.com/en/tft/set-19/rewards、seemeta 单个海克斯页和 littlebuddybot.com 人工读取。
  `tft tag-augments --retag-detailed` 会把这段拼在官方描述后面，只重打这些海克斯。没有公开数据的（Cheat Code、Expedition 的奖励等）不写。
- `set19_locked_units.csv`：需要解锁才进卡池的 32 个弈子（费用、解锁条件），2026-12-12 读 senseos.gg/guides/tft/set-19-unlocks；
  和 MetaTFT 数据文件交叉核对：解锁前每个费用的卡池种类是 14 / 13 / 14 / 13 / 8，两边一致。解锁后进同费用卡池，所有解锁的玩家共用。
  商店概率（`ranking/pool.py` 的 DEFAULT_SHOP_ODDS）同日核对 esportstales.com 和 tftflow.com。

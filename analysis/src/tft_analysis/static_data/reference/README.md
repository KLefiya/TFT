# 人工核对的参考表

Data Dragon（Set 19 的官方静态数据）缺两样东西：海克斯的品质（白银 / 黄金 / 棱彩）和装备合成配方。
这里的表是从公开网站**人工读取、交叉核对**后整理的，不是爬虫抓取。按名字对到静态数据的 ID 上。

- `set19_augment_tiers.csv`：来源 tftanalytics.com/en/augments 和 tftactics.gg/db/augments（2026-12-11 读取）。
  两边都有且品质一致的 339 个；只在一边出现的也保留（`sources` 只有一个来源，多是已禁用或刚改名的海克斯）。
  两边冲突的（Bundle o' Shrooms：同名有白银和黄金两个）不写，交给 ID 后缀推断。
- `set19_item_recipes.csv`：来源 mobalytics.gg/tft/set19/items/combined 和 seemeta.com/en/tft/set-19/items，
  55 件（39 件成装 + 16 个纹章/金铲金锅）两边完全一致；tftactics.gg 的物品合成器上能看到的部分也一致。

新赛季要重做一份：照同样的方法读两个以上来源，一致的写进 `set{N}_*.csv`。

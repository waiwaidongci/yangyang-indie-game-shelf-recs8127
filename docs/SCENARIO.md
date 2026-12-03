# 独立游戏数字捆绑包操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `publish-bundle` | revision, changed |
| 2 | `publish-bundle` | revision |
| 3 | `publish-player-profile` | revision, status |
| 4 | `personalize-shelf` | item_ids, exclusions |
| 5 | `check-download-fit` | install |
| 6 | `hold-license` | error |
| 7 | `hold-license` | state, request_revision, item_revision |
| 8 | `publish-bundle` | error |
| 9 | `claim-license` | state, item_id |
| 10 | `report-play` | changed, item_revision |
| 11 | `bundle-performance` | samples, codes |
| 12 | `decision-drift` | request_changed, stale_items, expired |
| 13 | `set-bundle-status` | status, revision |
| 14 | `personalize-shelf` | item_ids, exclusions |
| 15 | `personalize-shelf` | error |

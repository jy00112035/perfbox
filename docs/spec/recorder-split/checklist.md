# 录制机拆分 · 验收清单

| # | 检查项 | 结果 |
| --- | --- | --- |
| [x] | `python tools/selftest.py` 全绿 | 114/114（原 105 + 9 条录制机用例） |
| [x] | 录制机 hello 回 `rec_hello_ack`（含 recorder_id / legacy） | PASS |
| [x] | `GET /recorders` 字段、`online=1`、`station_id` 过滤 | PASS |
| [x] | `PUT /recorders/<uid>` 改名、空名 400、未知 404 | PASS |
| [x] | `recorder_id=""` / 不存在 / 非法 / 离线 原因码 | PASS |
| [x] | 指定 id 只发目标连接，另一台收不到 | PASS |
| [x] | 默认规则命中该人该工位上次使用的一台 | PASS |
| [x] | 结果/完成行输出 `recorder{name,online}` | PASS |
| [x] | 首页三路灯无省略号、超长名字换行（1366 下高度 38px） | PASS |
| [x] | 1366×768 无横向滚动 | PASS（scrollW 1366 / clientW 1366） |
| [x] | 1920×1080 无横向滚动、单块不超过 460px | PASS |
| [x] | 连接总览显示「录制手机 · 名字（工位）」与 App 人员/未选人员 | PASS |
| [x] | 结果行显示「录制手机 · 名字」 | PASS |

截图见 `tmp/shot/p11_rec_*.png`，检查脚本 `tmp/cdp_rec_split.py`。

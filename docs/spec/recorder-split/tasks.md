# 录制机拆分 · 任务清单

按顺序执行；每步完成后跑一次 `python tools/selftest.py` 防止回归。

| # | 任务 | 文件 | 验收 |
| --- | --- | --- | --- |
| [x] T1 | 建 `recorders` 表 + `runs` 两个新列 + 迁移 | `server/storage.py` | 新旧库都能启动 |
| [x] T2 | 录制机台账方法：upsert/get/list/rename/touch/last_recorder_for；`create_run` 增参 | `server/storage.py` | 单测通过 |
| [x] T3 | Hub：hello 解析、uid 映射、ack、断开保留、按 uid 发送/在线/最近 | `server/app.py` | 两台录制机互不串命令 |
| [x] T4 | `GET /recorders`、`PUT /recorders/<uid>` 路由与 handler | `server/testapi.py` | 列表/过滤/改名正确 |
| [x] T5 | `recorder_id` 解析、默认链、原因码；run 响应与结果行 `recorder{}` | `server/testapi.py` | 9 种场景均符合契约 |
| [x] T6 | 命令按 run 的 uid 下发，未指定时回退旧逻辑 | `server/testapi.py` | 指定连接收到，其他连接不收到 |
| [x] T7 | 连接总览/首页返回录制机 name/model/station_name；bootstrap 保持兼容 | `server/testapi.py` | 字段齐全 |
| [x] T8 | 首页三路灯重写：无省略、可换行、显示机器名/人员名/盒子尾号 | `server/static/test.js`、`test.html` | 1366/1920 无横滚、不省略 |
| [x] T9 | 连接总览与结果行显示录制手机名称 | `server/static/test.js` | 改名后界面即时更新 |
| [x] T10 | selftest 新增 ≥8 条（见 spec 3.5） | `tools/selftest.py` | 105 → 114 全绿 |
| [x] T11 | 同步 protocol/README/HANDOVER | 3 个 md | 与实现一致 |
| [x] T12 | 临时实例 + CDP 截图，1366/1920 复验 | `tmp/shot/p11_rec_*` | 截图可见、无横滚 |

## 实际截图（`tmp/shot/`）
- `p11_rec_home_idle_1920.png` / `p11_rec_home_running_1920.png`
- `p11_rec_home_idle_1366.png` / `p11_rec_home_running_1366.png`
- `p11_rec_conn.png`（连接总览：录制手机名字 + 执行 App 人员/未选人员）
- `p11_rec_result.png`（结果行「录制手机 · 名字」）

## 回滚/边界
- 不修改 `server/perfbox.db`；所有验证用临时库。
- `recorders` 旧数据缺失字段一律按「未记录」展示，不写 `null`。
- 旧 run 不虚构 `recorder` 对象。

# 阶段 5 · run 日志采集 · 任务清单（Tasks）

> 依赖顺序：协议 → 服务端 →（停下报告）→ 采集端。每个阶段完成后单独报告。
> 状态：`[ ]` 待办 / `[~]` 进行中 / `[x]` 完成

## A. 协议定稿（本轮）

- [x] A1 `protocol.md` 增加 v1.1 变化行：`runs.log_*`、`run_log_segments`、`log_start/log_stop/log_event`、3 个 HTTP 端点、独立配额与默认开关。
- [x] A2 「测试平台 HTTP 接口」表补 3 行（upload / log 文件 / 删除整组）。
- [x] A3 新增「run 日志采集口径」章节：状态机、段命名、上传字段与幂等、cancel discard、保留/清理、结果行 `logs` 结构、Agent 侧职责边界。
- [x] A4 「消息类型」补 Agent→Server `log_event`、Server→Agent `log_start/log_stop`；「表」章节补 4 列 + 段表。
- [x] A5 阶段报告①：协议定稿结论。

## B. 服务端（本轮，不碰 `agent/`）

- [x] B1 `server/storage.py`：`runs` 4 列 + `run_log_segments` 建表；老库 `_ensure_column` 迁移。
- [x] B2 `server/storage.py`：`set_run_log_state` / `upsert_log_segment` / `get_log_segments` / `finish_log` / `expire_log_group` / `delete_log_group` / `stale_pending_logs`。
- [x] B3 `server/app.py`：`Hub.log_devices`、`Hub.send_agent()`、`log_event` 分发；新增 4 个启动参数；retention 接入 `purge_logs`；启动打印开关。
- [x] B4 `server/testapi.py`：常量与消息构造；`_start_run` / `_run_result` / `_void_run` 接入；`_log_upload` / `_serve_log` / `_delete_logs` / `handle_log_event`；路由。
- [x] B5 `server/testapi.py`：`_result_row` / `_completed_row` 增加 `logs`；`purge_logs()`。
- [x] B6 `server/static/test.html|test.js`：结果页「日志」列、日志弹层（段表/在线查看/下载/删除）、历史弹层入口、`?v=` 递增。
- [x] B7 `tools/selftest.py`：启动参数与 `PERFBOX_LOGS`；新增 8 条断言（见 spec §4）。
- [x] B8 `README.md` / `HANDOVER.md`：功能说明、开关、代码地图、自测数同步。
- [x] B9 临时端口 + 临时库自测全绿；浏览器验证结果页日志列与弹层。
- [x] B10 阶段报告②：服务端可跑结论 + 是否需重启正式 8765（不自行重启）。

## C. 阶段闸门（必须停）

- [x] C1 报告「下一步改 `agent/*.py` 会让两台执行机下次启动自动升级」，等待用户指定时间窗口与首台灰度设备后，才允许开始 D。

## D. 采集端（等待确认后另起一轮）

- [x] D1 `agent/logrun.py`（或等价模块）：`log_start/log_stop` 处理、pidof 定位、主通道 + events/ANR 通道、15 分钟切段、gzip、换包/pid 重启切段、上传队列与 30s×10 退避。
- [x] D2 `agent/agent.py`：消息分发、包名跟随、退出/断线 flush、`log_event` 上报。
- [x] D3 `agent/gui.py`（如需）：状态日志兼容。
- [x] D4 自测补断言（agent 侧 mock）+ 两台执行机灰度顺序说明。
- [ ] D5 阶段报告③：采集端完成 + 指纹变化 + 灰度与回滚步骤。

## E. 验证命令

```powershell
python tools/selftest.py
# 临时实例（示例）
python server/app.py --host 127.0.0.1 --port 18879 --token dev --db <tmp>/t.db `
  --run-logcat-devices MOCK-LOG --artifact-days 0 --artifact-gb 0 --keep-days 0
```

> 生产 8765 不启动、不重启；不 git 提交/推送；不连真机。

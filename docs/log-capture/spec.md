# 阶段 5 · run 日志采集 · 实现规格（Spec）

> 状态：待评审 · 日期：2026-11-16 · 依据：`docs/test-platform-design.md` §11、`docs/test-platform-plan.md` T5-1
> 本规格只覆盖「协议 → 服务端 → 结果页」。**采集端（`agent/*.py`）不在本轮实施范围内**，开始前单独停下报告并等时间窗口确认。

---

## 1. 目标与硬约束

1. 为一次 run 采 main/system/crash/events 全缓冲区日志，按 15 分钟切段、gzip 落 `server/logs/`，按 run 整组归档/删除。**v1.3 口径变更（2026-11-21）**：主通道由 `*:W` 改为 `*:V`，目标进程 pid 全级别保留、其他进程只留系统关键 tag 的 W+；`-T` 从设备时间回溯 10 秒起抓，不再回放历史缓冲区；段首写入机型/系统/构建号/APK 版本；fail/cancel 追加一诊断段（`dumpsys audio` + `gfxinfo`）。原因：W+ 口径下 42 个附录包里应用/引擎日志几乎为 0（引擎 tag 仅 62 行），且 19 个包日志早于 run 开始 1~38 分钟，开发无法定位。
2. **默认关闭**：`--run-logcat-devices` 默认为空。为空时：
   - 创建/结单/取消 run 不发任何 `log_*` 下行消息；
   - 页面上所有 run 的日志列显示「无日志」；
   - 不产生任何日志目录写入；保留期扫描对不存在的目录直接返回。
3. 纯标准库；页面不引外链。
4. 自测断言只增不减；不为过测试放宽既有判断。
5. 不启动/重启正式 8765；验证用临时端口 + 临时库 + 临时 `PERFBOX_LOGS` 目录；不连真机、不动手机 App；不 git 提交/推送。

---

## 2. 协议（protocol.md 升 v1.1）

### 2.1 新增 WS 下行（Server → Agent）

`log_start`（run 已启用日志且 `pkg` 非空、Agent 在线时，紧随 session/rec_start 下发）：

```json
{"type":"log_start","run_id":"20261116-101500-abcd","device":"192.168.20.170:5555",
 "pkg":"com.example.game","segment_seconds":900,"max_segment_bytes":52428800,
 "server_time":1730000000.0}
```

`log_stop`（result 结单；pass 时 `discard=true`，fail 时 `discard=false`；cancel 亦为 `true`）：

```json
{"type":"log_stop","run_id":"20261116-101500-abcd","discard":false,"server_time":1730000000.0}
```

- `discard=true` 表示这次 run 的日志不保留：Agent 停止 logcat、**删除本地 spool 中该 run 的未上传段**、不再补传。
- 服务端在**结单请求内**同步完成丢弃，不等 Agent 确认（见 §2.5）。
- 旧版 Agent 不识别这两个 type 时会忽略，**不产生副作用**（协议视为向后兼容）。

### 2.2 新增 WS 上行（Agent → Server）

```json
{"type":"log_event","run_id":"...","kind":"started","pkg":"...","pid":1234}
{"type":"log_event","run_id":"...","kind":"failed","reason":"app_not_running"}
{"type":"log_event","run_id":"...","kind":"segment","seg":2,"pkg":"...",
 "lines":120,"bytes":34567,"started_at":"...","ended_at":"..."}
{"type":"log_event","run_id":"...","kind":"stopped","seg_total":3,
 "lines":800,"bytes":120000,"error":""}
```

- `kind` ∈ `started|failed|segment|stopped`；未知 kind 忽略。
- `failed.reason` ∈ `app_not_running|logcat_unavailable|pkg_unknown|agent_offline`。
- `stopped.seg_total` 用于对账：服务端已收段数 == `seg_total` → `uploaded`，否则 `partial`。
- `log_event` 不参与 seq/spool/ack（不属于采样通道），失败只记服务端日志，不影响 run。

### 2.3 新增 HTTP 接口（全部校验 `?token=`）

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/test/log/upload?run=<id>&seg=<n>` | multipart：`file`（必填，gzip 字节）+ `pkg`/`lines`/`started_at`/`ended_at`。段号 `1..99`，单段 `--log-max-mb`（默认 50 MB）。成功 upsert `run_log_segments` 并更新 `runs.log_segments/log_bytes`。同 run 同 seg 重复 → 409 `already_uploaded`（不覆盖首到元数据）。run 已取消 → 409 `run_cancelled`；run 为 pass 或 `log_state='discarded'` → 409 `log_discarded`（文件即使已落盘也会立即删除）；`deleted/expired` → 409 `log_closed`。 |
| `GET` | `/api/test/log/<file>` | 文件名白名单 `^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}(-[0-9]{2})?\.log\.gz$`；`Content-Type: application/gzip`；越权/穿越 404。 |
| `DELETE` | `/api/test/logs/<run_id>` | 整组删除该 run 全部段与 `run_log_segments` 行，`log_state='deleted'`、`log_bytes=0`、`log_segments=0`。run 不存在 404。 |

### 2.4 状态与数据

`runs` 新增：`log_state`（`none/pending/uploaded/partial/failed/expired/deleted/discarded`）、`log_segments`、`log_bytes`、`log_error`。

新表：

```sql
CREATE TABLE IF NOT EXISTS run_log_segments (
  run_id TEXT NOT NULL,
  seg INTEGER NOT NULL,
  pkg TEXT NOT NULL DEFAULT '',
  bytes INTEGER DEFAULT 0,
  lines INTEGER DEFAULT 0,
  started_at TEXT DEFAULT '',
  ended_at TEXT DEFAULT '',
  uploaded_at TEXT DEFAULT '',
  PRIMARY KEY (run_id, seg)
);
```

文件：`server/logs/<run_id>-<NN>.log.gz`（NN 从 01 起）；目录可用 `PERFBOX_LOGS` 覆盖（自测隔离）。

生命周期：
- 开工：未启用或 `pkg` 为空 → `none`；Agent 离线 → `failed/log_error=agent_offline`；否则 `pending` + 下发 `log_start`。
- 收段：`none → pending`（只在 `none/pending` 时提升），累计段数与字节。
- 结单 **pass**：先 `log_stop{discard:true}`，并在同一请求内整组删段 → `discarded`（`log_segments=0`、`log_bytes=0`）。
- 结单 **fail**：`log_stop{discard:false}`；收到 `stopped` 后按 `seg_total` 对账 → `uploaded/partial`，文件保留可下载。
- 取消：先下发 `log_stop{discard:true}`，再整组删除 → `deleted`。
- 保留：独立配额 `--log-days 14` / `--log-gb 30`，按 run 前缀整组删，置 `expired` 并清段元数据；`.part` 超 24 h 清理。
- run 结束 24 h 仍 pending 的兜底置 `failed/upload_lost`（复用现有 stale 扫描窗口，服务端定时逻辑）。

### 2.5 只保留 fail（v1.2 口径）

| 问题 | 结论 |
|---|---|
| 采不采 | 执行中照常采（logcat 无法事后补抓），开关与配额不变。 |
| 谁丢 | **服务端**在 `POST /runs/<id>/result` 内丢弃；Agent 只是收到 `log_stop{discard:true}` 后删本地 spool。以服务端为准，Agent 离线也照样丢。 |
| 何时丢 | **提交时立即丢**，不等 Agent 确认、不等视频/性能对齐：删 `server/logs/<run>-*.log.gz` + `run_log_segments` 行，`log_state='discarded'`。本次根本没采到日志（`log_state='none'`，如开关关闭）时保持 `none`，不改写成 `discarded`。 |
| 迟到段 | pass 结单后任何上传 → 409 `log_discarded`；若与结单竞速已落盘，`upsert_log_segment` 拒绝写并立即删除文件。迟到的 `log_event(stopped)` 也不会把状态改回 `uploaded`。 |
| 异常路径 | 断网/超时/未结单 → 日志保持 `pending`（不预删），恢复后照常补传；补传后仍按最终结果处理。`fail` 的日志永不主动删；`blocked/skip` 也保留（只有 pass 丢）。 |
| 失败重试 | 重复提交同一 pass 返回 `duplicate`，不会重复删除；先删后重试结果一致。 |
| 页面 | 结果行日志列显示灰色「不保留」；弹层显示「该次执行结果为 pass：按口径已在结单时丢弃」，不显示为丢文件/采集失败。 |
| 历史数据 | 不回溯删除。新口径上线前的 pass 日志若存在，保持原样可下载（视为旧口径），由人工按需删除；当前库里没有任何 run 日志（开关未启用），无需迁移。 |
| 预警线 | 不变：`--log-days/--log-gb` 只做占用预警与手工导出提示，不自动删 fail 日志。 |

---

## 3. 服务端改动清单

### 3.1 `server/storage.py`

- `SCHEMA` 的 `runs` 建表语句加 4 个 `log_*` 列；新增 `run_log_segments` 建表语句。
- `Store.__init__` 迁移段追加 4 个 `_ensure_column("runs", ...)`（老库自动补列）。
- 新增方法（均持 `self.lock`）：
  - `set_run_log_state(rid, state, error=None)`
  - `set_run_log_pkg(rid, pkg)`（首段定位到的实际包名，仅在 `pkg` 为空时写）
  - `upsert_log_segment(run_id, seg, pkg, nbytes, lines, started_at, ended_at)` → 首到返回 True、重复 False；成功后重算 `runs.log_segments/log_bytes`，`none → pending`
  - `get_log_segments(run_id)` → 按 seg 升序的行列表
  - `finish_log(run_id, seg_total, error="")` → 对账后写 `uploaded/partial`，返回最终状态
  - `expire_log_group(run_id)` / `delete_log_group(run_id)` → 删段行、清计数、置 `expired|deleted`
  - `stale_pending_logs(hours=24)` → 返回超时仍 pending 的 run id（供启动/定时兜底）

### 3.2 `server/testapi.py`

- 常量：`LOG_DIR = Path(os.environ.get("PERFBOX_LOGS") or (ROOT / "logs"))`、`LOG_FILE_RE`、`LOG_MAX_UPLOAD = 50MB`（可被启动参数覆盖）、`LOG_PART_TTL = 24h`、`LOG_SEGMENT_SECONDS = 900`。
- 消息构造：`log_start_message(run)`、`log_stop_message(run, discard=False)`。
- 开工接入：`_start_run()` 末尾调用 `maybe_start_log(hub, run)`；判定顺序：开关含 `device` → `pkg` 非空 → Agent 在线。发送失败置 `failed/agent_offline`，不抛错、不影响 run。
- 结单接入：`_run_result()` 成功路径按 `LOG_DISCARD_STATUSES = ("pass",)` 计算 `discard`，调用 `stop_run_log(hub, finished, discard)`；`discard` 为真时紧接着 `_purge_log_group(hub, run_id, "discarded")`（同一请求内完成，不等 Agent 确认）。
- 取消接入：`_void_run()` 在下发 `rec_cancel` 附近先 `stop_run_log(discard=True)`，随后 `_purge_log_group()`。
- 处理器：
  - `_log_upload(handler, hub, query)`（复用现有 `parse_multipart` / `.part` 原子改名 / 单文件上限）
  - `_serve_log(handler, filename)`
  - `_delete_logs(handler, hub, run_id)`
- `log_event` 处理：在 `app.py` 的 agent 消息分支增加 `elif kind == "log_event": testapi.handle_log_event(hub, msg)`；校验 run 存在、状态，非法静默。
- 结果行：`_result_row()` 与 `_completed_row()` 增加：
  ```json
  "logs": {"state":"uploaded","segments":2,"bytes":123456,"error":"",
           "segments_detail":[{"seg":1,"pkg":"...","bytes":...,"lines":...,
                               "started_at":"...","ended_at":"...",
                               "url":"/api/test/log/<file>"}]}
  ```
  `urls`/`segments_detail` 由 `run_log_segments` + 目录实际文件合成，缺文件不出现死链。
- 保留：新增 `purge_logs(store, days=14, limit_gb=30, logs_dir=None, now=None)`，与 `purge_artifacts` 同构（年龄 → 总量 → 整组删 → `expire_log_group`）。
- 路由：`GET log/(.+)`、`POST log/upload`、`DELETE logs/([^/]+)`。

### 3.3 `server/app.py`

- `Hub.__init__` 增加 `self.log_devices = set()`。
- 新增 `Hub.send_agent(device, payload) -> bool`：取 `DeviceState.conn` 发送；无连接/异常返回 False。
- Agent 消息分发增加 `log_event` 分支，转 `testapi.handle_log_event`。
- 启动参数：
  - `--run-logcat-devices`（默认 `""`，逗号分隔，strip 后进 `hub.log_devices`）
  - `--log-days`（默认 14）、`--log-gb`（默认 30）、`--log-max-mb`（默认 50）
- `_retention_loop` 增加日志清理；启动时先跑一次；打印当前开关与目录。
- 开关为空时打印「run 日志采集：关闭」，且不改变任何现有行为。

### 3.4 `server/static/test.html` + `test.js`

- 结果表新增「日志」列（colspan 9 → 10）：
  - `none` → 无日志；`pending` → 待上传；`failed` → 红色「失败」+ 悬停原因；`expired/deleted` → 灰标签；`discarded` → 灰色「不保留」（悬停「通过的用例不保留日志」）；
  - `uploaded/partial` → 「查看日志（N 段 · 大小）」，`partial` 额外标注「部分」。
- 新增日志弹层：
  - 段表：段号 / 该段包名 / 大小 / 行数 / 起止时间 / 下载；
  - 「查看」用 `fetch + DecompressionStream('gzip')` 解压后显示在 `<pre>`，不支持则退化为下载；
  - 「删除日志」二次确认「将删除该次执行（run）的全部日志段，不可恢复」→ `DELETE /api/test/logs/<run_id>` → 刷新结果；
  - 无段时只显示状态与原因，不出现死链；`discarded` 明确写「该次执行结果为 pass：按口径已在结单时丢弃」，不显示为丢文件。
- 执行历史弹层同步加「日志」入口（共用同一弹层）。
- `test.html` 静态资源 `?v=` 递增（当前 `20261115-12` → `20261116-01`）。
- 不引入外链、不改布局风格。

---

## 4. 自测（`tools/selftest.py`，只增不减）

启动参数增加 `--run-logcat-devices MOCK-LOG` 与 `PERFBOX_LOGS=<tmp>/logs`；新增断言：

1. `log capture stays off for stations not in the switch`：未列入开关的工位创建 run → `logs.state == 'none'`，目录无文件。
2. `log_start reaches the enabled agent`：用 `WSClient` 冒充 `MOCK-LOG` 的 Agent，建工位/run，读到 `log_start`（run_id/pkg/segment_seconds），`logs.state == 'pending'`。
3. `log upload stores per-segment pkg and bytes`：上传 2 段 gzip，段元数据 pkg 不同；结果行 `segments==2`、`bytes` 合计正确、`segments_detail` 包名正确。
4. `log upload is idempotent and refuses cancelled runs`：重复同段 409 `already_uploaded`；取消 run 后上传 409 `run_cancelled`。
5. `log download serves gzip and blocks traversal`：GET 文件 200 + `application/gzip` + 字节一致；`../` 路径 404。
6. `log_stop reconciles uploaded vs partial`：`seg_total` 等于/大于实收段数分别得到 `uploaded` / `partial`。
7. `log delete removes the whole run group`：DELETE 后文件全消失、`state=deleted`、段元数据清空。
8. `log retention expires a whole group`：临时目录 + 临库直接调 `purge_logs`，验证年龄与总量两条规则、整组删除与 `expired` 状态。
9. `pass runs discard their logs on submit`：pass 结单后结果行 `logs.state == 'discarded'`、段数与明细为 0、目录无该 run 文件；迟到段上传 409 `log_discarded`；采集端收到 `log_stop{discard:true}`。fail 的 run 仍保留日志供手工删除。

预期：现有断言全部保留，总数只增。

---

## 5. 验证与交付

1. `python tools/selftest.py` 全绿。
2. 临时端口（18879+）+ 临时库 + 临时日志目录做浏览器验证：结果页日志列、弹层段表、在线查看、删除二次确认。
3. 文档同步：`protocol.md`（v1.1 + 端点/消息/口径/表）、`README.md`（run 日志章节与开关）、`HANDOVER.md`（代码地图与自测数）。
4. 正式 8765 **不重启**；报告里说明需要重启才生效。
5. **阶段闸门**：服务端完成并报告后停下。`agent/*.py` 的采集实现另起一轮，需用户确认时间窗口；届时两台执行机会因代码哈希变化自动升级。

---

## 6. 回滚

- 从 `--run-logcat-devices` 移除设备并重启 Server：新 run 立即停止下发，已有文件与元数据保留可查。
- 代码回滚只需还原上述文件；`runs.log_*` 与 `run_log_segments` 为空/存在均不影响旧逻辑（纯新增列与表）。

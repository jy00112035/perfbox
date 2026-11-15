# 录制机拆分 · 规格说明

- 项目：`C:\Users\Admin\WorkBuddy\2026-11-10-13-46-16\perfbox`
- 日期：2026-11-15
- 约束：不 git 提交；不动 8765 实例与 `server/perfbox.db`；不新增第三方依赖；`tools/selftest.py` 只增不减（当前 105/105）；验证一律用临时端口 + 临时库。

## 1. 目标

1. 录制端从「工位附属设备」拆成可单独选择、可命名、可跨工位的设备（录制机）。
2. 服务端实现 Android 侧已写好的调用契约（hello / recorders / run 指定 recorder_id / 原因码）。
3. 首页工位方块三路灯改为可换行、不省略，显示完整可读名称。
4. 结果/连接总览显示录制机名称；文档与自测同步。

## 2. App 已定契约（以 App 源码为准，不可改）

### 2.1 录制端 WS hello
```json
{"type":"hello","role":"recorder","recorder_id":"稳定 Android ID","model":"LIO-AN00",
 "name":"机器名","station_id":1,"station_name":"联调工位 1 号","device":"设备序列号",
 "recorder":"android","version":"1.0.0","version_code":1,"agent_time":0}
```
- `station_id=0` 表示未绑工位、可跨工位。
- 服务端必须回：
```json
{"type":"rec_hello_ack","name":"...","recorder_id":"...","legacy":false,
 "station_id":1,"device":"...","server_time":0}
```
- 旧 APK 不上报 `recorder_id`：`legacy=true`，仍要能连、能收命令。

### 2.2 录制机列表
`GET /api/test/recorders?online=1&station_id=N` →
```json
{"recorders":[{"id":"...","name":"...","model":"...","online":true,
 "last_seen_ago_s":0,"station_id":1,"station_name":"","legacy":false}]}
```
- `station_name` 为空字符串 = 未绑工位。
- `last_seen_ago_s = -1` 表示从未记录。

### 2.3 改名
`PUT /api/test/recorders/<uid>` body `{"name":"..."}` → 200 + 更新后的对象；未知 uid → 404 `{"error":"recorder_not_found"}`；空名 → 400 `{"error":"name_required"}`。

### 2.4 开跑 / 复测指定录制机
`POST /api/test/runs`、`POST /api/test/assignments/<id>/rerun` 可带 `recorder_id`：
- 缺省 / null → 默认：该人该工位上次用过的 → 绑定该工位且在线的一台 → 无。
- `""` → 本次不录（`rec_reason` 为空）。
- 字符串 id → 指定该台。

解析失败**不阻断开跑**，原因写入 `rec_reason`：
| 场景 | rec_reason |
| --- | --- |
| 非字符串 / 非法 | `recorder_id_invalid` |
| uid 不存在 | `recorder_not_found` |
| uid 存在但离线 | `recorder_offline` |
| 默认规则没找到 | `no_recorder` |

run 创建响应、`/results`、`/results/history`、`/runs/completed` 行输出：
```json
"recorder": {"name":"...","online":true}
```
旧 run 无 `recorder_uid` → 不输出该对象（App 显示「未记录（旧 run）」）。

### 2.5 兼容保留
- `bootstrap.stations[].recorder_online` 继续表示「该工位绑定的录制机有在线」。
- `rec_start/rec_stop/rec_cancel` 必须发到指定 uid 的那条连接；未指定时才回退旧的工位/设备匹配。

## 3. 服务端改动

### 3.1 `server/storage.py`
1. 新建表（建表 SQL 与现有风格一致）：
```sql
CREATE TABLE IF NOT EXISTS recorders (
    uid TEXT PRIMARY KEY,
    name TEXT DEFAULT '',
    model TEXT DEFAULT '',
    station_id INTEGER DEFAULT 0,
    station_name TEXT DEFAULT '',
    device TEXT DEFAULT '',
    version TEXT DEFAULT '',
    version_code INTEGER DEFAULT 0,
    legacy INTEGER DEFAULT 0,
    renamed INTEGER DEFAULT 0,
    last_seen REAL DEFAULT 0,
    created_at REAL,
    updated_at REAL
);
```
2. `_migrate()` 增加：
   - `runs.recorder_uid TEXT DEFAULT ''`
   - `runs.recorder_name TEXT DEFAULT ''`
3. 新方法：
   - `upsert_recorder(uid, name, model, station_id, station_name, device, version, version_code, legacy, seen_at)`：
     `ON CONFLICT(uid) DO UPDATE`；`name` 仅在 `renamed=0` 且新值非空时覆盖；`model/station/device/version` 非空才覆盖；`last_seen` 取较大值。
   - `get_recorder(uid)` / `list_recorders(station_id=None)`（返回 dict 行，online 由 hub 叠加）。
   - `rename_recorder(uid, name)`：不存在返回 False；成功置 `renamed=1`。
   - `touch_recorder(uid, seen_at)`：断开时持久化 `last_seen`。
   - `last_recorder_for(person_id, station_id)`：查 `runs` 中该人该工位最近一条 `recorder_uid != ''`，用于默认规则。
4. `create_run(...)` 增加参数 `recorder_uid=""`、`recorder_name=""` 并落库。

### 3.2 `server/app.py` Hub
1. 新映射：`self.recorder_uid = {}`（conn→uid）、`self.rec_uid_conn = {}`（uid→当前 conn）。
2. `_rec_keys` 增加 `u:<uid>`；`_touch_recorder` 同时写 `u:` 键并 `store.touch_recorder`（节流 ≥2s）。
3. `on_recorder_message` hello：
   - 解析 `recorder_id`；缺失时 `legacy=True`，uid 用 `legacy:<station_id>:<device>` 稳定生成。
   - `station_id=0` 视为未绑工位（仍记录，但不算绑定）。
   - `store.upsert_recorder(...)`；同 uid 新连接顶掉旧连接映射。
   - 回 `rec_hello_ack`（含 `name/recorder_id/legacy/station_id/device/server_time`）。
   - 之后 `replay_rec(conn, sid)` 仅在该录制机绑定了工位时执行。
4. `remove_recorder`：删除 conn→uid / uid→conn，保留 `rec_seen` 与库内 `last_seen`。
5. 新方法：
   - `send_to_recorder(uid, payload)`（按 uid 精确下发）。
   - `recorder_online_uid(uid)`。
   - `recorder_last_seen_uid(uid)`。
   - `recorder_info(station_id=None)`：优先在线、其次最近 `last_seen` 的一台，返回库行 + `online`。
6. `recorder_online(station_id, device)` 保持旧语义（给 bootstrap 用），内部可走 uid 映射。

### 3.3 `server/testapi.py`
1. `_rec_command_message` 不变；`recorder_command` 改为：
   - `run["recorder_uid"]` 非空 → `hub.send_to_recorder(uid, msg)`；
   - 否则回退旧的 `hub.send_recorder(station, device, msg)`。
2. 新 handler + 路由：
   - `GET /api/test/recorders` → `_list_recorders`（`online=1` 过滤；`station_id` 过滤；`last_seen_ago_s`）。
   - `PUT /api/test/recorders/<uid>` → `_rename_recorder`。
   - 路由表 `handle()` 的 GET/PUT 分支各加一条（PUT 分支若不存在需新增）。
3. 新增 `_resolve_recorder(hub, body, person, station)`：
   - 返回 `(uid, name, online, rec_reason)`。
   - `recorder_id` 缺省走默认链；`""` 返回全空；非 str → `recorder_id_invalid`；不存在/离线分别给原因码。
   - 默认链取到离线机时也记 `recorder_offline` 且不录（与「只录在线的」一致）。
4. `_start_run` 接收解析结果，`create_run(..., recorder_uid, recorder_name)`；响应加 `recorder` 与 `rec_reason`。
5. `_create_run` / `_rerun_assignment`：解析 body 的 `recorder_id`（复测默认站沿用上次站）。
6. `_result_row` / `_completed_row`：
   - 新增 `_recorder_part(hub, row)`：有 `recorder_uid` 时返回 `{"name": 现名, "online": 当前在线}`，名字优先读 `recorders` 表（改名即时生效），表里没有才用快照 `recorder_name`；无 uid 返回 None 且不输出键。
   - `_completed_row` 增加 `hub` 参数并更新调用点。
7. `_station_links.recorder` 叠加 `name/model/station_name`（来自 `hub.recorder_info(sid)`），供连接总览与首页使用。
8. `_home` 的 `recorder_name` 改为录制机 `name`；新增 `recorder_model`、`recorder_station_name`；未绑工位时 `recorder_station_name=""`。
9. 原因码常量集中定义，避免散落字符串。

### 3.4 Web（`server/static/test.js` / `test.html`）
1. 首页三路灯：
   - 采集盒子：`盒子 ·<device 尾号>`，`title` 给完整 device；不再用 `…` 前缀。
   - 执行 App：在线时显示 `person_name`，无人员显示 `未选人员`，离线仍显示时间。
   - 录制手机：显示 `model · station_name`（未绑工位显示 `name`；都没有显示 `未记录`），`title` 给全名 + 在线状态。
   - `.tile-lamps` 改为纵向网格（`display:grid; gap:6px`），`.lamp` 允许换行，`em` 不设 nowrap/不省略；方块可自然增高。
   - 只有 1–2 台工位时沿用 `.tile max-width:460px` 上限，不拉伸。
2. 连接总览 `#conn-rows`：录制端文案 `录制手机 · 名称（工位名）`，未绑定写 `可跨工位`。
3. 结果表：在行内显示 `录制手机 · 名称`；旧 run 显示 `未记录（旧 run）`。
4. 图例文案同步：三盏灯不再说「…1234 是尾号」。

### 3.5 自测（`tools/selftest.py`，105 → ≥113）
新增用例（复用现有假 WS/HTTP helper）：
1. 录制机 hello 后 `GET /recorders` 有记录，字段齐全。
2. `online=1` 与 `station_id` 过滤正确。
3. `PUT` 改名后列表返回新名；空名 400；未知 uid 404。
4. `recorder_id=""` 开跑 → 无 `recorder`、`rec_reason=""`。
5. 未知 id → run 仍 201，`rec_reason=recorder_not_found`。
6. 非字符串 id → `rec_reason=recorder_id_invalid`。
7. 离线录制机 → `rec_reason=recorder_offline`，命令不发。
8. 默认规则命中该人该工位上次使用的一台。
9. hello ack 含 `recorder_id` 与 `legacy`；旧 APK 无 id 时 `legacy=true`。
10. `_rec` 命令按 uid 下发到指定连接（另一台不收到）。

### 3.6 文档
- `protocol.md`：录制机列表/改名/hello-ack/原因码/命令按 uid 下发。
- `README.md`：功能说明与接口示例。
- `HANDOVER.md`：当前状态、自测数、截图路径、App 需发字段。

## 4. 验收
- `python tools/selftest.py` 全绿且 ≥113。
- 临时实例 + CDP 截图：
  - `tmp/shot/p11_recorder_list.png`（录制机列表，含在线/离线/未绑）
  - `tmp/shot/p11_run_recorder.png`（结果行显示录制手机）
  - `tmp/shot/p12_home_lamps_1920.png`、`tmp/shot/p12_home_lamps_1366.png`（三路灯换行、无省略、无横向滚动）
- 1366×768 与 1920×1080 均无横向滚动，三盏灯不挤成一行省略。

## 5. 给 App 线的字段
- 上报：`recorder_id`（字符串，稳定 Android ID）、`model`、`name`、`station_id`、`station_name`、`version`、`version_code`。
- 收：`rec_hello_ack {name, recorder_id, legacy}`；命令 `rec_start/rec_stop/rec_cancel`。
- 开跑可带：`recorder_id`（字符串；空串=不录）。

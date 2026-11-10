# PerfBox 消息协议 v0.3

单条 WebSocket **文本帧**（UTF-8 JSON），无分片、无扩展；Server 出站帧不 mask，客户端帧必须 mask，均由 `common/ws.py` 处理。HTTP 与 WebSocket 复用同一个端口。

**v0.2 变化（多设备）**：Server 按 `device` 分片维护每台设备独立的会话 / 样本 / 事件 / 控制通道；`hello`、`sample`、`label` 必须带 `device`；Viewer 指令可带 `device` 定向到某台设备，缺省作用于该 Viewer 当前聚焦的设备。

**v0.3 变化（错误采集 + 自动升级）**：新增 Agent → Server 的 `errors` 消息（logcat 错误按指纹聚类后批量上报，与样本共用 seq/spool/ack 通道，断网补传与重放均幂等）；Server 新增 `/api/errors`（聚合统计）、`/api/version`、`/api/update`（执行端启动时哈希比对自动升级，只下发 agent/ 与 common/ 的 .py）。

## 端点

| 路径 | 用途 |
|---|---|
| `GET /ws?role=agent&token=xxx` | 执行机 Agent 上行 |
| `GET /ws?role=viewer&token=xxx` | 浏览器看板订阅 / 下发指令 |
| `GET /` `/app.js` `/style.css` | 静态看板 |
| `GET /api/health` | 健康检查（含 `devices` 概要） |
| `GET /api/devices` | 可见设备列表（agent_id / 在线状态 / 当前包名 / 应用名 / 样本数）。在线设备 + 离线未满 10 分钟的才返回，更久的历史会话只存在于会话列表 |
| `GET /api/sessions` | 会话列表（含样本数）与当前设备状态 |
| `GET /api/labels` | 应用名映射 `{包名: 显示名}` |
| `GET /api/history?session=<id>` | 历史样本 + 事件 + 错误，用于回放 |
| `GET /api/errors?session=<id>` | 错误统计：`total`（条数）、`summary`（按指纹聚类的 Top，含首末时间与完整栈）、`series`（每分钟错误率序列） |
| `GET /api/csv?session=<id>` | 导出会话 CSV（带 UTF-8 BOM） |
| `GET /api/version` | `{hash, ts}` — Server 本机 agent/common 代码的内容哈希（执行端自升级的比对基准） |
| `GET /api/update` | 一个 zip，只含 `agent/*.py` 与 `common/*.py`；执行端启动时哈希不一致则下载覆盖后重启一次 |

token 不匹配时 `/ws` 返回 HTTP 401，不升级。

## 消息类型

### Agent → Server

**`hello`** — 连接建立后第一条
```json
{"type":"hello","agent_id":"win-agent-01","device":"192.168.1.50:5555",
 "pkg":"com.yourcompany.game","agent_time":1762754538.10}
```

**`sample`** — 每个采样周期一条
```json
{"type":"sample","session":"20261110-140218-82b5",
 "device":"192.168.1.50:5555","agent":"win-agent-01",
 "pkg":"com.yourcompany.game","ts":1762754538.123,"seq":42,
 "metrics":{"fps":59.2,"jank":0.0,"frame_p95_ms":16.8,"frame_max_ms":18.1,
            "cpu_app":43.2,"cpu_total":36.1,"mem_pss_mb":523.4,
            "mem_avail_mb":1849.2,"temp_c":41.3}}
```
`metrics` 中不可得的指标为 `null`（前端显示 `N/A`）。Server 转发给 Viewer 时会额外附 `srv_ts`。

**`labels`** — 连接建立后批量同步已解析的应用名（来自 Agent 本地缓存 / 手工覆盖）；**键必须是合法包名**（点分 ASCII，两端都有 `valid_pkg` 校验，脏键直接丢弃）
```json
{"type":"labels","labels":{"com.youdoo.yd1072":"脑力训练营",
                           "com.youdoo.yd1038":"奥特曼·体感超激斗"}}
```

**`label`** — 前台应用变化时上报单条；解析失败时 `label` 为空字符串，前端回退显示包名
```json
{"type":"label","device":"192.168.20.91:5555",
 "pkg":"com.youdoo.yd1072","label":"脑力训练营"}
```
应用名由 Agent 从 APK 的 `AndroidManifest.xml`（`application android:label`）+ `resources.arsc` 解析，经 `adb exec-out unzip -p <apk> ...` 只取这两个条目，不下载整包。Server 合并后持久化到 `server/labels.json` 并广播给所有 Viewer。

**`errors`** — 每 ~2 秒一批，logcat 错误按指纹聚类后的增量（`count` 是本批新增条数；同一指纹的完整 `stack` 只在首次上报时携带）
```json
{"type":"errors","session":"20261110-140218-82b5",
 "device":"192.168.1.50:5555","agent":"win-agent-01",
 "ts":1762754540.0,"seq":43,
 "items":[
   {"ts":1762754539.8,"level":"F","tag":"AndroidRuntime","pid":4242,
    "fp":"crash:java.lang.NullPointerException: score is null@com.example.game.Round",
    "msg":"FATAL EXCEPTION: main java.lang.NullPointerException: ...",
    "count":1,"stack":"java.lang.NullPointerException: score is null\n    at ..."},
   {"ts":1762754540.0,"level":"E","tag":"GameEngine","pid":4242,
    "fp":"line:EGameEngineFailed to load texture <n>",
    "msg":"Failed to load texture 10483","count":3}]}
```
采集范围：被测应用进程的错误级及以上日志 + 系统 tag 白名单（`ActivityManager` 的 ANR/死亡行、`lowmemorykiller`、`DEBUG`/`libc`/`tombstoned` 的 native 崩溃）；指纹对数字/十六进制地址归一化，同类错误重复出现只累计 `count`。走与样本相同的 spool/ack 通道，`errors` 表唯一约束 `(session_id, device, rec_seq, item_idx)`，重放幂等。配置：`log_capture`（默认开）、`log_level`（E/W）、`log_keywords`（正则白名单，命中即抓不看级别）、`log_raw_path`（原始行滚动落盘 2MB×2）。

**`status`** — 预留，用于 Agent 心跳与设备状态更新。

### Server → Agent

| 消息 | 字段 | 说明 |
|---|---|---|
| `session` | `session_id, running, pkg, server_time` | 连接建立、开始/停止会话时下发；Agent 据此更新会话与时钟 offset |
| `ack` | `seq, session` | 确认已落库的样本，Agent 据此清理 spool |
| `command` | `cmd=pkg, pkg` | 切换被测应用包名 |

### Viewer → Server（统一 `{"type":"command", ...}`）

除 `select` 外均可带 `"device":"<device>"` 定向到指定设备；缺省时作用于该 Viewer 聚焦的设备（未聚焦则为 primary 设备）。

| `cmd` | 附加字段 | 行为 |
|---|---|---|
| `select` | `device` | 把该 Viewer 的焦点切到某台设备，Server 单独回 `focus` |
| `start` | `pkg` | 新建会话，清空当前曲线，通知 Agent 开始 |
| `stop` | — | 结束当前会话，Agent 停止上报 |
| `pkg` | `pkg` | 更新包名并转发给 Agent |
| `tag` | `label` | 写入 events 表，广播给所有 Viewer（曲线上画竖线） |
| `load` | `session` | 请求历史样本，Server 回 `history` |

### Server → Viewer

| 消息 | 说明 |
|---|---|
| `snapshot` | 连接时发送：`session_id/running/pkg/device/samples/events/errors` + **`labels`（全量映射）** + **`devices`（全部设备概要，用于顶部设备条）**，刷新页面可恢复曲线 |
| `focus` | `select` 的应答：`device/session_id/running/pkg/samples/events/errors/labels`，切换看板视图 |
| `sample` | 实时转发（带 `srv_ts`） |
| `errors` | 新错误批次实时转发 `device/session/items`（栈截断为前 15 行） |
| `session` | 会话切换 / 采集状态变化 |
| `status` | `agent_online, agent_id, device, session_id, running, pkg, app_label, sample_count` |
| `labels` | 全量应用名映射（Agent 批量上报或 Server 合并后广播） |
| `label` | 单条应用名更新 `pkg, label` |
| `event` | 场景标记（含 `device`） |
| `history` | `session_id, samples, events, errors, device, replay=true`，进入回放模式 |
| `command` | `pkg` 变更回显（含 `device`） |

## 时序

```
Agent                         Server                     Viewer
  |--- WS 升级 ----------------->|                          |
  |--- hello ------------------->|                          |
  |<-- session (含 server_time) --|                          |
  |--- 重放 spool 中未 ack 记录 ->|                          |
  |<-- ack(seq) ------------------|                          |
  |                              |<-- WS 升级 / snapshot ---|
  |--- sample(seq=n) ----------->|--- sample (含 srv_ts) --->|
  |<-- ack(n) --------------------|                          |
  |                              |<-- command: tag ----------|
  |                              |--- event ---------------->|
  |<-- command: pkg -------------|<-- command: pkg ----------|
```

## 去重、时钟与补传

- **去重**：`samples` 表唯一约束 `(session_id, device, seq)`，落库用 `INSERT OR IGNORE`，补传天然幂等。
- **时钟**：`hello.agent_time` 与 `session.server_time` 做一次 offset 校正，`offset = server_time - time.time()`；之后每条 `ts = time.time() + offset`。多设备曲线因此对齐到本机 Server 时间轴，不依赖被测机系统时间。
- **补传**：Agent 每条样本先追加 `spool_{device}.jsonl` 再发送；收到 `ack(seq)` 后删除所有 `seq <= ack` 的记录并原子重写文件；重连时重放剩余记录。`seq` 单调递增且从 spool 恢复，进程重启也不会倒退；spool 文件按设备名隔离。
- **CSV 列**：`time, ts_ms, device, pkg, seq` + 9 个指标字段；`time` 由 `ts` 转本地时间，`null` 指标导出为空。

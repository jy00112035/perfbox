# PerfBox 测试执行平台 · 开发文档

> 状态：设计定稿（待评审） · 日期：2026-11-12 · 前置讨论结论已全部落入本文
> 本文档描述在现有 PerfBox（纯标准库 Python，单端口 8765）之上扩展的四个能力：
> ①测试用例管理与执行；②手机端录制 APP；③手机端测试执行 APP；④执行机 Agent 性能数据按用例关联。
> 配套的分期任务见 [test-platform-plan.md](test-platform-plan.md)。

---

## 1. 目标与边界

### 1.1 目标

测试员在工位上（被测盒子 + 执行机 Agent + 随身执行手机 + 固定在支架上的录制手机）执行分配给自己的用例：

1. 执行手机上看用例（名称 / 前置 / 步骤 / 预期结果），点「开始执行」；
2. 工位支架上的录制 APP 立即开始录制（单摄像头一帧同时拍到测试员动作与电视画面，麦克风收环境声）；开始指令由执行 APP 经 Server 下发；
3. 执行机 Agent 同步开始抓性能数据，会话与本次用例执行绑定；（可选，默认关闭）同时采集该 App 的 W/E/crash/ANR 日志，见 §11；
4. 标记 pass / fail / skip / blocked 后：录制停止并上传视频、性能会话结束、用例结果回填管理页；日志采集同时停止并按段上传；
5. 管理页（PC 网页）可看每条执行的结果、视频、性能数据、错误统计与日志（可选）。

### 1.2 明确不做（本期）

- 不做盒子屏幕的镜像 / 画中画合成（录制画面 = 摄像头实拍人 + 电视，不叠加数字画面）；
- 不做盒子内录音频（录像声音 = 手机麦克风环境声，含游戏外放与测试员语音）；
- 不采整机日志：日志只按当前 run 的包名过滤，目标进程保留全级别（含 I/D/V，v1.3 起），其他进程只留 W+ 与崩溃/ANR 事件（§11，默认关闭）；
- 不做账号密码体系（内网，执行人以「选人」方式标识身份，见 §5.1 persons）；
- 不对接外部用例平台（Excel 导入列二期）；
- Server 侧保持 **零 pip 依赖、单端口 8765** 不变；HTTP 新端点与视频上传全部走同一端口。

### 1.3 已确认的关键决策

| 决策点 | 结论 |
|---|---|
| 录制方式 | 手机原生录制 APP，单摄一帧含人 + 电视，麦克风环境声 |
| 执行端形态 | 原生安卓 APP（手机） |
| APP 开发 | 由本会话搭建 Android 工程（需先装 JDK17 + Android SDK + Gradle，见计划阶段 0） |
| 用例管理 | 现有 Server 上的网页管理页（PC 用） |
| 工位绑定 | 工位（盒子/Agent）预先在 Server 登记；执行 APP 与录制 APP 首次选择工位 |
| 开跑包名 | 取 Agent 上报的当前受采 App 包名（`st.pkg`），不新增人工录入、手机端不做二次确认；`cases` 不新增 `pkg` 列 |
| 录制控制 | 执行 APP 与录制 APP 分属两部手机，开始/停止/取消经 Server 中转（HTTP 提交 → WS 下发）；原「同机显式 Intent + signature 权限」方案废弃 |
| 视频切片 | 按体积切片，单段上限约 295 MB（由标称 720p/2.5 Mbps + AAC 128k 折算 15 分钟得出）；实测静态画面约 0.75–0.8 Mbps，15 分钟仅约 90 MB，因此单段时长可能显著超过 15 分钟，不承诺「每 15 分钟一段」 |
| 多段视频 | 同一 run 的所有段统一以 `<run_id>` 为前缀 + 两位段号（`-01`、`-02`…），文件名可直接归组；上传与断点续传以段为单位、各自独立幂等重传，单段失败不影响其他段；过期清理按 run 整组删除，不允许只删前段；管理页按段号顺序列出并连播（`runs.video` 存首段） |
| run 日志 | 只采当前 run 的日志 W/E/crash/ANR，不采整机；采集跟随实际在采的包名，中途换包切新段并在段元数据记包名；取消（cancel）的 run 日志整组删除（与视频同口径）；默认关闭，按工位灰度启用；日志独立 30 GB / 14 天配额，与视频 300 GB 互不挤占；按 run 整组删除；经用户确认不做脱敏，按原样存储；新增接口待随 protocol v0.5 定义（§11） |
| 规模 | 中：每天几百条执行记录；视频按容量 + 天数双上限滚动清理 |

---

## 2. 角色、术语与拓扑

| 术语 | 含义 |
|---|---|
| 工位 station | 一套「被测盒子 + 执行机 Agent + 支架录制手机」组合，对应 PerfBox 里一个 `device` 键（如 `192.168.20.170:5555`）；录制 APP 绑定工位后按工位接收控制指令 |
| 执行人 person | 测试员，管理页登记（姓名 + 工号），无密码 |
| 用例 case | 标题 / 前置条件 / 步骤列表 / 预期结果 / 优先级 / 所属套件 |
| 分配 assignment | 把若干用例分给某个执行人（含截止时间，可选） |
| 执行 run | 用例的一次实际执行，绑 case、person、station、性能 session、结果、视频 |
| 录制器 recorder | 固定在工位支架上的录制 APP（独立 APK，独立手机） |
| 执行器 executor | 执行人员随身手机上的测试执行 APP（独立 APK） |

拓扑与网络（全部走现有局域网，Server 单端口 8765）：

```
                    ┌────────────────────────── Server (8765, 不变) ──────────────────┐
                    │ HTTP: 静态页 + /api/* + /api/test/* + 视频/日志上传点播       │
                    │ WS  : agent 上行 / viewer 订阅 / 录制 APP 控制通道（新增）     │
                    │ DB  : perfbox.db（新表） + artifacts/（视频） + logs/（日志）  │
                    └───▲───────────────▲──────────────────▲───────────────────────┘
                        │ WS + 日志上传  │ HTTP(拉用例/传结果/  │ HTTP(multipart 传视频)
                        │ (可选 HTTP)    │      提交录制意图)   │ + WS(收录制指令)
              ┌─────────┴──┐      ┌─────┴──────┐      ┌─────┴──────────┐
              │ 执行机 Agent │      │ 执行 APP   │      │ 录制 APP       │
              │ adb → 盒子  │      │(执行人员手机)│      │(工位支架手机)  │
              └─────────────┘      └────────────┘      └────────────────┘
```

执行 APP 与录制 APP 装在两部不同手机上（执行人员随身手机 / 固定在工位支架的录制手机），两者之间没有本地通信通道。开始 / 停止 / 取消录制由执行 APP 提交给 Server，Server 通过 WS 下发到该工位的录制 APP；手机与服务端通信用 HTTP / WS。日志采集由执行机 Agent 经可选 HTTP 通道上传到 Server（默认关闭，见 §11）。

---

## 3. 端到端时序

```
执行APP              Server                  Agent           录制APP(支架手机)
   │ POST /api/test/runs ─► │                    │                    │
   │  (case,person,station) │ new_session(st,    │                    │
   │                        │  st.pkg,           │                    │
   │                        │  case_run_id) ────►│ 开始性能采集       │
   │◄─ run_id + perf ───────│ ── WS rec_start ───────────────────────►│ 起录
   │                        │                    │                    │
   │   [测试员按步骤操作，录着]                    │                    │
   │                        │◄─ sample/errors 流 │                    │
   │ POST /runs/<id>/result►│                    │                    │
   │  (status,note)         │ stop_session(st) ─►│ 结束会话           │
   │                        │ ── WS rec_stop ────────────────────────►│ 停录
   │◄─ 200 结果已记录       │◄─ rec_event(stopped) ──────────────────│
   │  （视频待补）           │◄─ POST /upload?run=<id>&seg=<n> ───────│
   │                        │ 回填 video，run 完成│                    │
```

失败路径（断网 / 上传失败 / 录制 APP 崩溃）见 §8。

日志采集（可选，默认关闭）不改变上述主链路：run 创建后 Server 另向该工位 Agent 发 `log_start`，result/cancel 后发 `log_stop`，Agent 按段上传 `POST /api/test/log/upload`，详见 §11。

---

## 4. 数据模型（新增于 `server/storage.py` 的 SCHEMA）

沿用现有约定：SQLite、`CREATE TABLE IF NOT EXISTS` + `PRAGMA table_info` 探测老库自动迁移（`errors.evidence` 列的既有先例）。时间统一 `time.time()` 秒级浮点。

```sql
CREATE TABLE IF NOT EXISTS persons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,            -- 姓名（唯一）
    code TEXT,                     -- 工号（可选，展示用）
    active INTEGER NOT NULL DEFAULT 1,
    created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_persons_name ON persons(name);

CREATE TABLE IF NOT EXISTS stations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,            -- 工位名，如「体感1号位」
    device TEXT NOT NULL,          -- 必须与某台 Agent 上报的 device 完全一致
    agent_id TEXT,                 -- 展示用（以 device 为准做联动）
    created_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_stations_device ON stations(device);

CREATE TABLE IF NOT EXISTS cases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    suite TEXT DEFAULT '',         -- 套件/模块名
    title TEXT NOT NULL,
    precondition TEXT DEFAULT '',  -- 前置条件
    steps TEXT NOT NULL,          -- JSON 数组 ["启动游戏","进入脑力训练营",...]
    expected TEXT NOT NULL,       -- 预期结果
    priority INTEGER DEFAULT 2,   -- 1 高 / 2 中 / 3 低
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at REAL, updated_at REAL
);

CREATE TABLE IF NOT EXISTS assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL,
    person_id INTEGER NOT NULL,
    assigned_at REAL, due_at REAL,
    state INTEGER NOT NULL DEFAULT 0   -- 0 待执行 / 1 已执行(有 run) / 2 取消
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,           -- 复用 new_session_id 风格：20261112-180102-a1b2
    case_id INTEGER NOT NULL,
    person_id INTEGER NOT NULL,
    assignment_id INTEGER,         -- 来源分配；可空（临时加练/无分配），用于回写 assignments.state
    station_id INTEGER NOT NULL,
    device TEXT,                   -- 冗余自 stations，便于查询
    pkg TEXT DEFAULT '',           -- run 开始时的起始受采包名（来自 st.pkg）；日志实际采集包名以 run_log_segments.pkg 为准
    session_id TEXT,               -- 关联 perfbox sessions.id（性能会话）
    status TEXT NOT NULL DEFAULT 'running',
        -- running / pass / fail / skip / blocked / error(流程本身出错)
    note TEXT DEFAULT '',          -- 执行备注（失败原因等）
    started_at REAL, ended_at REAL,
    video TEXT DEFAULT '',         -- 首段视频在 artifacts 下的相对文件名；''=无
    video_state TEXT DEFAULT 'none',
        -- none(未要求/未产生) / pending(结果已交，等视频) / uploaded / failed / expired
    uploaded_bytes INTEGER DEFAULT 0,
    log_state TEXT DEFAULT 'none',
        -- none(未启用/无包名/未产生) / pending(采集中或等上传) / uploaded / partial / failed / expired / deleted
    log_segments INTEGER DEFAULT 0,
    log_bytes INTEGER DEFAULT 0,
    log_error TEXT DEFAULT '',     -- pkg_unknown / app_not_running / agent_offline / upload_lost 等
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_runs_case ON runs(case_id, started_at);
CREATE INDEX IF NOT EXISTS idx_runs_assignment ON runs(assignment_id);

-- 既有表加列（自动迁移）：
-- sessions 增加 case_run_id TEXT DEFAULT ''（性能会话 ← 本次执行）
```

关系图：

```
persons ─┬─ assignments ──┐
         │                 ├─ runs ── sessions(case_run_id)
         └─ cases ─────────┘        ├─ artifacts/<run_id>[-NN].mp4（视频）
                                    └─ logs/<run_id>-NN.log.gz（日志，可选）
stations ┘（经 device 关联 Agent）
```

要点：

- `runs.id` 同时充当视频文件名的统一前缀，全局唯一、可排序（时间前缀）；段文件为 `<run_id>-<NN>.mp4`（`NN` 为两位段号，单段时即 `-01`），仅凭文件名即可归组到同一 run。
- `runs.pkg` 记录 run 创建时的起始包名；日志采集**跟随 Agent 上报的实际在采包名**，中途换包不终止采集，而是切新段并把该段包名记入 `run_log_segments.pkg`（见 §11）。
- `runs.session_id` 为空表示该次执行没有可用的性能会话（如 Agent 离线，见 §8.3）。
- `runs.assignment_id` 指向来源分配；`assignments.state` 与 `runs` 由服务端经该列联动维护（有 run 即视为已执行），避免双写不一致。
- 日志元数据存 `runs.log_*` 聚合列 + `run_log_segments` 段元数据表，正文落 `server/logs/`；换包时同一 run 的段可对应不同包名（§11.3）。
- 每个工位**同一时刻只允许一个 running 的 run**（`stations` 上的软锁，见 §8.6）。

---

## 5. 服务端设计（`server/app.py` + 新增 `server/testapi.py`）

路由按前缀分流，新增前缀 `/api/test/` 全部为 HTTP JSON / multipart，与既有 `/api/*` 风格一致；`/test.html` `/test.js` 为管理页静态资源。内部建议新增 `server/testapi.py` 模块承担用例域的 Handler 逻辑，避免 `app.py` 继续膨胀（拆分方式见计划任务 T1-2）。

### 5.1 端点一览（protocol.md 将升 v0.4）

| 方法与路径 | 调用方 | 用途 |
|---|---|---|
| `GET /api/test/bootstrap` | 执行 APP / 录制 APP | 首次进入：`{persons[], stations[](含 agent 在线状态、录制端在线状态), server_time}`，一次拉齐 |
| `GET /api/test/cases?suite=&q=&enabled=` | 管理页 | 用例列表（含分页，默认 200 条） |
| `POST /api/test/cases` | 管理页 | 新建用例（steps 为字符串数组，逐条 ≤500 字） |
| `PUT /api/test/cases/<id>` | 管理页 | 编辑 |
| `DELETE /api/test/cases/<id>` | 管理页 | 软删（`enabled=0`，保留历史 run） |
| `GET /api/test/assignments?person_id=&state=` | 管理页 | 分配列表 |
| `POST /api/test/assignments` | 管理页 | 批量分配 `{case_ids[], person_id, due_at?}` |
| `DELETE /api/test/assignments/<id>` | 管理页 | 取消分配（无 run 时物理删） |
| `GET /api/test/tasks?person_id=&station_id=` | 执行 APP | 该执行人的待办：待执行 assignments + 进行中 run + 今日已完成数 |
| `POST /api/test/runs` | 执行 APP | 开始执行（见下）；Server 随即向该工位录制 APP 下发 `rec_start` |
| `POST /api/test/runs/<id>/result` | 执行 APP | 标记结果；Server 随即下发 `rec_stop` |
| `POST /api/test/runs/<id>/cancel` | 执行 APP | 中途放弃＝该 run 作废（视同没跑过）：下发 `rec_cancel`；`status=cancelled`，不产生结果记录、不参与通过率/统计/看板；关闭关联性能会话并从看板隐藏；删除该 run 的视频（本地与 artifacts）与日志；对应分配回退为待执行（`state=0`） |
| `POST /api/test/upload?run=<id>&seg=<n>` | 录制 APP | multipart 上传视频段（`seg` 从 1 起，缺省 1） |
| `GET /api/test/results?case_id=&person_id=&date=&status=&page=` | 管理页 | 执行结果列表（含视频 / 性能摘要） |
| `GET /api/test/video/<file>` | 管理页 `<video>` | 视频点播（支持 Range，支持 206） |
| `POST /api/test/log/upload?run=<id>&seg=<n>` | Agent | 上传 run 日志段（multipart；与视频同构但独立端点/目录/配额；待随 protocol v0.5 定义） |
| `GET /api/test/log/<file>` | 管理页 | 下载/查看单个日志段（gzip；待随 protocol v0.5 定义） |
| `DELETE /api/test/logs/<run_id>` | 管理页 | 按 run 整组删除日志（待随 protocol v0.5 定义） |
| `GET /api/test/persons` `POST/PUT/DELETE` 同风格 | 管理页 | 执行人 CRUD |
| `GET /api/test/stations` `POST/PUT/DELETE` 同风格 | 管理页 | 工位 CRUD（device 必须与 Agent 上报键一致） |
| `GET /test.html`（管理页） | 管理页 | PC 网页，风格与现有看板一致（原生 JS，无外链） |

> 日志相关的三个 HTTP 端点与 Agent 的 `log_start/log_stop/log_event` WS 消息均**待随 protocol v0.5 定义**；本轮不改 protocol.md。

### 5.2 关键端点细节

**`POST /api/test/runs`**（开始执行，事务性最强的一个）

请求：`{"case_id":12, "person_id":3, "station_id":1, "assignment_id":57}`

服务端行为（顺序）：

1. 校验 case / person / station 存在，assignment（若传）存在且与 case / person 一致，station 上无其他 `running` run；
2. `Hub` 定位 `stations.device` 对应的 `DeviceState`（与 viewer `select` 用同一 `_state()`）：
   - Agent 在线 → `new_session(st, pkg=st.pkg, case_run_id=run_id)`，`pkg` 取 Agent 上报的当前受采 App 包名（不新增人工录入、手机端不做二次确认；为空则留空），Agent 收到既有 `session` 消息即开始采集；
   - Agent 离线 → 照常建 run，`session_id=""`，响应里 `perf:false, perf_reason:"agent_offline"`（结果流程不因此失败）；
3. 建 `runs` 行（`status=running`、`assignment_id=请求值或 NULL`、`pkg=st.pkg`）、`assignments.state=1`；
4. 经 WS 向该工位录制 APP 下发 `rec_start`（不阻塞响应；录制端不在线则挂起，重连后补发）；
5. 若该工位已开启日志功能且 `pkg` 非空：Agent 在线 → 置 `log_state=pending` 并下发 `log_start`（待 protocol v0.5）；Agent 离线 → `log_state='failed'`、`log_error='agent_offline'`；未开启或包名为空 → `log_state='none'`；
6. 响应：`{run_id, case:{...全字段+步骤数组}, perf:bool, station:{name}, recorder_online:bool, log_enabled:bool, started_at}`。

**`POST /api/test/runs/<id>/result`**

请求：`{"status":"pass|fail|skip|blocked", "note":""}`（status 白名单校验）

1. 校验 run 存在且 `status=running`（幂等：重复提交同一结果返回 200 + `duplicate:true`）；
2. `stop_session(st)`（有会话才停）；`ended_at` 落库；`video_state`：pass/fail → `pending`，skip/blocked → `none`（不强制要视频，来了也收）；
3. 向该工位录制 APP 下发 `rec_stop`；不可达时按 run 挂起，录制端重连后补发；若 `log_state=pending`，同时向 Agent 下发 `log_stop`（待 protocol v0.5）；
4. 响应 `{ok:true, expect_video:true|false}`。

**`POST /api/test/upload?run=<id>&seg=<n>`**（multipart/form-data，字段 `file`）

- 标准库解析（`cgi` 已弃用 → 按边界手写流式解析器，边收边写盘，上限 `--artifact-max-mb`，默认 500 MB 单文件）；
- 校验 run 存在；写 `server/artifacts/<run_id>-<NN>.mp4`（同一 run 的所有段共用 `<run_id>` 前缀，`NN` 为两位段号，单段时即 `-01`；先写 `.part` 临时名再原子改名，防半截文件）；
- 幂等：同 run 同 `seg` 重复上传 → 409 `already_uploaded`（录制 APP 重试时据此停止）；不同 `seg` 正常接收。上传与断点续传均以段为单位，各段独立重传，单段失败不影响其他段；
- 成功 → 首段回填 `video`、`video_state=uploaded`、`uploaded_bytes` 累加，临时文件清理。

**`GET /api/test/video/<file>`**

- 文件名白名单正则 `^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}(-[0-9]{2})?\.mp4$`（防目录穿越）；
- 支持 `Range: bytes=` 单段请求（206）与完整 200，供 `<video>` 拖动进度；`Content-Type: video/mp4`。

**`POST /api/test/log/upload?run=<id>&seg=<n>`**（multipart，字段 `file`）

- 与视频共用同一套流式解析、`.part` 原子改名、段级幂等（同 run 同 seg → 409 `already_uploaded`）与独立重试模式；但**独立端点、独立目录、独立配额**，不挤占视频 300 GB；
- 落盘 `server/logs/<run_id>-<NN>.log.gz`（统一前缀 `<run_id>`，两位段号）；单段上限 `--log-max-mb`（默认 50 MB）；
- 成功累加 `runs.log_segments/log_bytes`，并置 `log_state=pending|uploaded`（结束事件到达且段齐才置 `uploaded`，见 §11.3）。

**`GET /api/test/results`** 每行返回：

```json
{"run_id":"...", "case":{"id":12,"title":"...","suite":"..."},
 "person":"张三", "station":"体感1号位", "status":"fail", "note":"第二步卡顿",
 "started_at":..., "ended_at":..., "duration_s":183.2,
 "video":"/api/test/video/20261112-...-a1b2-01.mp4", "video_state":"uploaded",
 "videos":["/api/test/video/20261112-...-a1b2-01.mp4","/api/test/video/20261112-...-a1b2-02.mp4"],
 "logs":{"state":"uploaded","segments":1,"bytes":48211,
         "urls":["/api/test/log/20261112-...-a1b2-01.log.gz"]},
 "perf":{"session":"20261112-...-e3f4", "samples":182, "fps_avg":29.6,
         "frame_p95_ms":18.2, "cpu_app_avg":57.1, "mem_pss_max":803.4,
         "errors_total":0}}
```

`perf` 由服务端对 `session_id` 做一次聚合查询（复用 `Store` 既有查询思路新增 `session_perf_summary()`；错误数复用 errors 表按 session 聚合）。`videos` / `logs.urls` 分别由服务端按 `<run_id>` 前缀列 `server/artifacts/` 与 `server/logs/` 得到，按段号排序（日志字段待随 protocol v0.5 定义）。

### 5.3 Agent 联动（改动面最小）

- `Hub.new_session(st, pkg, case_run_id="")` 加一个可选参数；`sessions` 表加列 `case_run_id`；`pkg` 传 `st.pkg`（Agent 上报的当前受采 App 包名），不新增人工录入、不做手机端二次确认；
- 停止复用现有 `stop_session(st)`，无需改；
- 性能链路的 `command` 协议与 Agent 代码不动；**run 日志采集是独立可选功能，需要改 `agent/*.py`**（默认关闭、按工位灰度），见 §11；
- 自升级机制（`/api/version` 只哈希 `agent/*.py + common/*.py`）不变；日志功能合入后两台执行机下次启动会自升级，因此该功能必须默认关闭，先一台灰度、稳定后再放开第二台；
- 看板现有会话列表/回放不受影响；仅 `sessions` 列表接口多返回一个 `case_run_id` 字段（可空）。

### 5.4 管理页（`server/static/test.html` + `test.js`，PC 用）

独立页面（不挤进现有单页看板的 tab 结构；看板页脚加一个「测试管理」互链）：

- **用例页签**：套件筛选、搜索、表格 + 新建/编辑表单（步骤为可增删的行列表）、软删；
- **分配页签**：按套件/执行人勾选用例批量分配，附截止日期；分配列表可取消；
- **结果页签**：按日期/执行人/状态/用例过滤；行内「播放视频」（原生 `<video controls>`）、「查看日志」（日志段列表 + 下载/在线查看，可选功能）与「性能详情」（弹层显示 §5.2 的 perf 摘要 + 链接跳看板回放该 session，看板需支持 `#session=<id>` 进入即回放，列入计划 T3-2）；日志行另有「删除日志」（按 run 整组删除，二次确认）；
- **工位/人员页签**：CRUD；工位表单里 `device` 下拉直接列当前 `/api/devices` 的在线设备 + 历史会话出现过的 device，防手滑打错键。

交互原则与现有一致：原生 JS、无外链资源、表格 + 弹层、错误用行内提示。

### 5.5 视频存储与保留

- 目录：`server/artifacts/`（gitignore；DB 只存相对文件名）；
- 保留：新增 `--artifact-days 14 --artifact-gb 300` 启动参数；`_retention_loop` 扩展为同时执行「按天删过期 + 按总量删最旧」两条规则（每 6 小时扫一次目录聚合大小，超限则按 mtime 从旧到新删；过期清理按 `<run_id>` 前缀整组删除该 run 的全部段文件，不允许只删前段；同时把对应 run 的 `video` 置空、`video_state=expired`）；
- `.part` 临时文件超 24 小时自动清理（视为失败上传残留）；
- 容量估算（默认参数）：720p / 2.5 Mbps / 30 fps / AAC 128 kbps ≈ 0.32 MB/s ≈ 19 MB/分钟；按单条 5 分钟、300 条/天 ≈ 28 GB/天 → 14 天双上限先触顶；调小 `--artifact-gb` 即缩周期；
- 日志使用**独立配额** `--log-days 14 --log-gb 30` 与独立目录 `server/logs/`，不与视频 300 GB 互相挤占（见 §11.5）。

### 5.6 安全边界（如实声明）

- 与现有姿态一致：内网无认证。`/api/test/*` 与其他 `/api/*` 一样不做 token 校验（token 只拦 `/ws`）；
- 视频含测试员人像与语音 —— 文档明确：**数据只落本机 Server 目录、gitignore、不上公网**；
- 日志可能含包名、堆栈与设备信息 —— **经用户确认不做脱敏**，按原样存储；只落本机 `server/logs/`、加入 `.gitignore`、不上公网；只采目标 App，不落整机日志；
- 视频端点做了文件名白名单与目录穿越防护；上传有大小与字段白名单。

---

## 6. Android 执行 APP（`apps/executor-app`，包名 `com.youdoo.perfbox.executor`）

技术底线：Kotlin + View（不用 Compose，降低构建链复杂度）、`HttpURLConnection` + `org.json`（**零第三方依赖**，与项目「零依赖」哲学对齐）、`minSdk 26`（Android 8.0，MediaRecorder/前台服务 API 覆盖无虞）、竖屏为主、无 Google 服务依赖。

### 6.1 页面流

```
首次:  配置页(填 Server 地址 http://192.168.20.192:8765, 保存 SharedPreferences)
        └→ 选工位(列表来自 /api/test/bootstrap) ─→ 选执行人(同源) ─→ 任务页
日常:  任务页 ──┬─ 待执行(assignment 列表)  → 用例详情 → [开始执行]
              ├─ 进行中(run 卡片, 计时)     → 用例详情(带计时与步骤勾选)
              └─ 今日完成(计数)            → 历史(当日结果)
用例详情: 标题/套件/优先级、前置条件、步骤(可勾选)、预期结果
状态区:   任务页与用例详情页顶部常驻一行连接状态——服务器 / 采集 / 录制 三个状态点，有问题时多一行后果提示，点这行展开详情
标记结果: pass / fail / skip / blocked + 备注(可选) → 确认对话框(含"将停止录制并结束性能采集")
上传队列页: 视频上传失败重试的透明度展示(见 6.4)
```

### 6.2 与 Server 的调用

- 开始执行 → `POST /api/test/runs` → 成功后切用例详情页；Server 已随 run 创建向该工位录制 APP 下发 `rec_start`（执行 APP 不直接联系录制 APP）；响应 `perf:false` 时用例详情页黄条提示「性能采集未启动（原因）」，与顶部状态区并存；
- 连接状态常驻一行（不靠一次性 Toast）：`GET /api/test/bootstrap` 一次拿齐三块状态——App↔Server 由这次请求成败判定、Server↔采集盒子 Agent 取 `stations[].agent_online`、Server↔录制端取 `stations[].recorder_online`（服务端字段无新增）；三个圆点分别是绿（通）/ 红（不通）/ 灰（未知），右侧是检查时刻与「刷新」兜底入口，点状态行展开逐项详情；页面在前台时每 15 s 自动刷新，切后台停止、回前台立即刷一次；状态没变化只更新时间，不重建视图（不闪、不重排）；离线时只多一行后果（三者都不通时合并成一句），Server 不可达时后两项转灰并说明无法开跑、结果先本地排队；
- 列表类请求（任务列表 / 状态自查）不重试，断网约 10 s 内就和状态条同时见红；列表加载失败不清空已有内容，改在列表上方挂一条「加载失败 + 重试」，避免整页被一次网络抖动清空。要保证送达的请求（提交结果、心跳、上报）仍按原重试策略；
- 版本与自更新：任务页副标题显示 `vx.y.z`，设置页有「检查更新」；回前台查一次 `GET /api/test/app/version?app=executor&code=<当前 code>`（10 分钟内不重复）。是否强制只由服务端判定：`mandatory` 时仅在「开始执行」前拦截（任务页红条 + 不可关闭的对话框），**进行中的 run 不打断**；服务端不可达、超时、`policy` 非 `ok` 一律放行。开工时 `POST /runs` 上报 `executor_version/executor_code`；下载包先校验长度 + SHA-256 + 签名，不一致不安装并 `POST /api/test/app/report` 留痕（永远 202，不阻断）；
- 开跑前提示而非拦截：状态在 60 s 内且关键方离线时弹「开跑前提醒」逐条列后果，按钮为「先不开始 / 仍然开始」；状态过期则先补查一次再决定，任何情况都不阻止用户开跑；
- 标记结果 → `POST /runs/<id>/result` → Server 下发 `rec_stop`；**结果提交不等录制 APP 应答**（录制失败不阻塞结果，见 §8.4）；
- 中途放弃 → `POST /runs/<id>/cancel` → run 作废（`cancelled`）、分配回退待执行 → Server 下发 `rec_cancel`；
- 任务列表 60 s 轮询 + 下拉刷新（不引入推送）。

### 6.3 与录制 APP 的控制协议（经 Server 中转；原同机 Intent 方案已废弃）

执行 APP 与录制 APP 分属两部手机（执行人员随身手机 / 工位支架手机），显式 Intent + `signature` 级自定义权限的方案**无法跨设备送达，已废弃**：执行 APP 不再声明 `com.youdoo.perfbox.RECORDER_CONTROL`，也不再直接 `startService` 调录制 APP。

控制意图统一交给 Server：

1. 执行 APP 调 `POST /api/test/runs`（开始）、`POST /runs/<id>/result`（停止）、`POST /runs/<id>/cancel`（取消）；
2. Server 按 `run.station_id → stations.device → 该工位录制 APP 的 WS 连接` 下发 `{"type":"rec","action":"start|stop|cancel","run_id":...,"case_title":...,"server_base":...}`（消息名暂定，正式定义见 protocol.md v0.4）；
3. 录制 APP 以 WS 客户端连现有 `/ws?role=recorder`（沿用 token 校验），首次配置时绑定工位并在 `hello` 里上报 `station_id`，Server 据此建立「工位 → 录制连接」映射；
4. 录制 APP 上行 `{"type":"rec_event","run_id":...,"status":"started|stopped|failed","reason":...}`，Server 记入 run 并按需转给执行 APP；
5. 指令不可达（录制端离线/断网）时 Server 按 run 暂存，录制端重连后补发（按 run 当前状态判定，run 已结束则丢弃挂起的 `start`）；重复指令幂等（已开始/已停止只回执）。

录制 APP 的本地手动停止按钮作为兜底保留（见 §7.2）。控制通道的鉴权沿用 `/ws` 的 token，不再依赖 APK 签名。

### 6.4 上传队列（本 APP 只传结果 JSON，视频归录制 APP；失败重试在各自 APP 内做）

- 结果提交失败（弱网）→ 本地落 `queue.json`（files dir），前台/网络可用时重试；界面有「待同步 N 条」角标；
- 所有请求超时 10 s、重试 2 次；非 2xx 展示服务端 `error` 字段文案。

---

## 7. Android 录制 APP（`apps/recorder-app`，包名 `com.youdoo.perfbox.recorder`）

### 7.1 结构

```
RecorderService (ForegroundService, START_NOT_STICKY)
 ├─ CameraManager → CameraDevice → MediaRecorder(Surface)
 ├─ MediaRecorder: MPEG_4 / 1280x720 / 30fps / 2.5Mbps / H.264 + AAC 128k / MIC
 ├─ ControlClient: WS 连 /ws?role=recorder，上报绑定工位，接收 Server 的 rec 指令
 └─ 录制中常驻通知("录制中 · <case_title>") + 通知栏【停止】按钮(兜底)
RecorderActivity: 首次配置(Server 地址 + 工位绑定) + 手动模式(取景、开始/停止、查看队列) + 授权引导
UploadWorker   : 单线程顺序上传队列(files dir, 成功即删本地文件)
```

录制 APP 装在固定在工位支架上的手机上，首次配置时选工位（数据来自 `/api/test/bootstrap`），绑定关系存 SharedPreferences，并在 WS `hello` 中上报（含真实 `version`/`version_code`）。支架手机保持前台常驻（屏幕常亮 + 充电），避免 Android 后台启动前台服务的限制。

版本与自更新：标题与状态区显示 `vx.y.z`，「服务器与工位」区有「检查更新」；回前台查一次 `GET /api/test/app/version?app=recorder&code=<当前 code>`（10 分钟节流）。服务端判定强制时**只拦下一次 `rec_start`**（回 `rec_event(failed, reason=update_required)`），录制中与上传中不打断；服务端不可达/返回异常一律放行。下载包校验长度 + SHA-256 + 签名后调系统安装器，失败 `POST /api/test/app/report` 留痕。

### 7.2 生命周期

- `rec_start`（WS 下发）：检查相机/麦克风权限（未授权→通知栏提示并回执 `rec_event(failed)`）→ 起前台服务 → 配置 MediaRecorder → `files/rec/<run_id>-01.mp4` → 开始；通知显示用例名；
- 按体积切段（`setMaxFileSize`，阈值约 295 MB，由标称码率折算 15 分钟得出），**不停止录制**；已关闭的段立即入上传队列。实测静态画面码率约 0.75–0.8 Mbps，15 分钟仅约 90 MB，故单段时长可能显著超过 15 分钟；
- `rec_stop`（WS 下发）：停止 → `release()` → 当前段入上传队列（`POST /api/test/upload?run=<id>&seg=<n>`）→ 成功（200 或 409 already_uploaded）删本地；失败保留，30 s 退避重试，最多 10 次（之后留在队列等手动/下次网络恢复）。各段独立重传，单段失败不阻塞其他段；
- `rec_cancel`（WS 下发）：停止并删除该 run 的全部段文件（中途放弃的执行不产生视频）；
- 作废口径：`POST /runs/<id>/cancel` 或 `/runs/<id>/rec action=cancel` 都视为该 run 从未执行——`runs.status='cancelled'`、结果页不显示（仅 `?status=cancelled` 可查）、不参与通过率与看板汇总，关联性能会话按现有 stop 路径关闭并从看板会话列表隐藏，该 run 的分配回到待执行（`state=0`），同一分配可立即重新开跑；
- 本地手动停止按钮（通知栏 + `RecorderActivity`）作为兜底：停止后按 `rec_stop` 同样入上传队列并回执；
- 断网收不到 `rec_stop` 时，最多再录 15 分钟（离线保护上限 `OFFLINE_LIMIT_MS`，与体积阈值无关）后自动停；恢复连接后 Server 补发 `rec_stop`，已停止则只回执不重复处理。

### 7.3 回执（可选增强，二期）

录制 APP 经 WS 上行 `rec_event`（status: started/stopped/failed + run_id + reason），Server 记入 run 并转给执行 APP；执行 APP 据此在用例详情页显示「● 录制中 / ○ 录制失败(原因)」。一期先只做通知栏状态与 Server 记录，执行 APP 的展示列二期以控制首个可用版本体积。

### 7.4 ROM 兼容（现场部署步骤，写入部署文档）

- MIUI/EMUI 等国产 ROM 需手工给两台手机上的 APP（执行手机 / 支架录制手机）开「自启动/后台弹出/无限制电池」白名单（部署清单逐台过）；
- 相机与麦克风权限首次安装后由 `RecorderActivity` 引导授权一次（ thereafter 全走前台服务不再弹窗）；
- 录制参数遇设备不支持 720p30 时降级 640x480（`CamcorderProfile` 探测）。

---

## 8. 可靠性与失败模式

| # | 场景 | 行为 |
|---|---|---|
| 8.1 | 标记结果时网络断 | 执行 APP 本地队列重试；停止意图随结果提交给 Server，由 Server 补发 `rec_stop`；录制 APP 断网期间最多再录 15 分钟（离线保护上限）后自动停 |
| 8.2 | 视频上传中断 | `.part` 原子改名机制 + 录制 APP 重试队列；服务端无半截文件 |
| 8.3 | Agent 离线时开始执行 | run 照建、`session_id=""`、APP 显示黄条；结果流程完全不受阻；视频照常收 |
| 8.4 | 录制 APP 崩溃/离线 | 下发失败不影响执行 APP 主流程；用例详情页顶部状态区常驻「录制端 离线 · 本次不会录制视频」，`rec_event` 仍用于事后判定录制失败（不再探测同机 Intent） |
| 8.5 | 双重提交结果 | 端点幂等（`duplicate:true`），不重复 stop |
| 8.6 | 同工位并发第二个 run | 服务端软锁：409 `station_busy`，返回当前占用 run 的信息 |
| 8.7 | Server 重启 | run `running` 状态残留 → 启动时把超过 12 h 的 `running` 置为 `error`（复用会话恢复同样的 12 h 思路） |
| 8.8 | 视频超期被清理 | 该 run 的全部段整组删除，`video` 置空 + `video_state=expired`，管理页显示「视频已过期清理」而非死链 |
| 8.9 | 手机半路没电/被杀 | 录制服务是前台服务（系统不会静默杀）；真被杀则该 run 视频缺失（`pending` 超过 24 h 自动置 `failed` 的兜底扫描） |
| 8.10 | 日志开关关闭/包名为空 | 不采集，`log_state='none'`；run、视频与性能流程完全不受影响 |
| 8.11 | 日志采集或上传中断 | Agent 本地按段排队，30 s 退避 ×10；恢复后按段续传；有段缺失置 `partial`，不阻塞结果 |
| 8.12 | 日志过期/手动删除 | 按 run 整组删除全部段，`log_state=expired` 或 `deleted`，`log_bytes/log_segments` 归零，管理页显示对应状态而非死链 |

---

## 9. 验收标准（对应计划里的里程碑验收）

1. 管理页完成「建用例 → 分配 → 看结果 → 播视频 → 看性能摘要」全闭环（无 APP 参与，用 curl/假视频即可验）；
2. 执行 APP 在真机完成：选工位/人 → 拉任务 → 开始 → 详情 → 标记 → 30 s 内 Server 收到结果；
3. 录制 APP 在支架手机完成：收到 Server 转发的 `rec_start` 起录（通知常驻）→ `rec_stop` 收尾 → 视频上传成功且管理页可播、可拖进度；
4. Agent 联动：开始执行后 `sessions.case_run_id` 正确落库，结果页 perf 摘要与该会话一致；性能联动零改动（日志采集为可选功能，需改 `agent/*.py`，默认关闭，见 §11）；
5. 断网恢复后结果/视频最终一致（§8.1/8.2 演练）；
6. selftest 扩展全绿（原 29 项不回归，新增用例域检查，见计划的逐阶段清单）；
7. 视频清理规则生效（构造过期/超限数据验证）；
8. （可选，默认关闭）日志采集在灰度工位完成：目标进程全级别（V~F）可见、其他进程只留 W+ 与崩溃/ANR；日志起点落在 run 开始前 10 秒内（不回放历史缓冲区）；段首带机型/系统/构建号/APK 版本；fail 有诊断段；段可独立重传；管理页可查看并整组删除；14 天 / 30 GB 配额生效，且不影响验收 1–7。

---

## 10. 未决项（默认值已定，可被推翻）

| 未决项 | 默认值 | 推翻时机 |
|---|---|---|
| 测试手机最低 Android 版本 | minSdk 26（8.0） | 若现场有 Android 7 手机需告知（部分前台服务 API 差异） |
| 测试手机 ROM 清单 | 未提供 | 真机联调阶段逐台验证白名单设置 |
| 视频参数 | 720p / 标称 2.5 Mbps / 30 fps；按体积切片（约 295 MB 上限，跨段不断录）。实测静态画面约 0.75–0.8 Mbps，单段时长可能显著超过 15 分钟 | 若要求更高画质再调（码率 ×2 ≈ 容量 ×2） |
| 双上限参数 | `--artifact-days 14 --artifact-gb 300` | 上线前按实际盘容量定 |
| 执行人身份 | 无密码选人 | 若要求简单 PIN 再加一列 |
| 单工位并发 | 硬性 1 | 若要允许「看完视频再开始下一条」的并行再议 |
| 日志单段上限 | 50 MB（`--log-max-mb`） | 按现场日志量调整 |
| 日志首台灰度工位 | 未指定（待用户确认） | 由用户指定 `device` 与上线时间窗口 |

---

## 11. run 日志（logcat）采集（可选功能，默认关闭）

> 规格已定；实现与上线排在阶段 4 之后单独安排（计划 T5-1）。日志相关 HTTP 端点与 `log_start/log_stop/log_event` WS 消息**待随 protocol v0.5 定义**，本轮不改 protocol.md。

### 11.1 目标与边界

- 只为「一次 run」采日志，`run_id` 是唯一归组键；采集跟随 Agent 上报的**实际在采包名**（起始为 `runs.pkg`），不采整机；中途换包不结束 run，而是切新段并在段元数据里记录当时的包名；
- 只保留 **W / E / crash / ANR**；I / D / V 与其他 tag 的行在 Agent 内存中直接丢弃，不落盘；
- 功能默认关闭，按工位灰度启用（§11.7）；采集失败、上传失败都不阻塞执行与结果提交；
- **经用户确认不做脱敏**：日志按原样存储，不替换包名、账号、手机号等字段；
- 日志元数据放 `runs.log_*` 聚合列 + `run_log_segments` 段元数据表，正文放文件目录（§11.3）。

### 11.2 数据来源与过滤

数据源是工位执行机 Agent，经 adb 连被测盒子；Server 只做控制和归档，不直接连盒子。

1. **开始**：run 创建时，若该工位已开启日志功能且 `runs.pkg` 非空，Server 经现有 WS 向 Agent 下发 `log_start {run_id, pkg}`（待 protocol v0.5）；Agent 离线置 `failed/agent_offline`，未开启或包名为空置 `none`；
2. **定位进程**：Agent 用 `adb shell pidof <cur_pkg>` 解析 pid（初始 `cur_pkg = runs.pkg`）；解析不到时重试 3 次（间隔 2 s），仍失败则 `log_event(failed, reason='app_not_running')`，run 继续；
3. **主通道（全级别 + 全缓冲区 + 时间窗）**（v1.3 变更）：`adb logcat -v threadtime -T <设备时间-10s> -b main -b system -b crash *:V` —— Agent 在本地按 pid 过滤：目标进程保留 V~F 全级别（引擎 Info/Debug 与业务日志都在这里），系统关键 tag 保留 W+，其余进程的行丢弃；`-T` 保证不回放历史环形缓冲区（旧口径下 19/42 个附录包日志早于 run 开始 1~38 分钟）；老盒子不认 `-T` 时退化为不带起点，采集不中断；
4. **ANR / 崩溃事件通道**：`adb logcat -b events -v threadtime -s am_crash:I am_anr:I am_proc_died:I`，Agent 只保留包名字段等于 `cur_pkg` 的记录；另从 `adb logcat -v threadtime -b main -s ActivityManager:E` 中只保留含 `ANR in <cur_pkg>` 或 `Force finishing activity <cur_pkg>` 的行（其余 ActivityManager 行丢弃，不落盘）；
5. **事件标记**：事件通道与 ANR 行写入同一文件时加 `[event]` 前缀，便于与主通道区分；
6. **中途换包**：Agent 复用现有包名轮询（`DeviceState.pkg`）得到当前在采包名；发现 `cur_pkg` 变化时，关闭当前段→按旧包名入上传队列→新开下一段（元数据 `pkg=新包名`）→按新包名重新 `pidof` 并重挂主通道；`cur_pkg` 变为空（桌面/未知）时暂停采集并关闭当前段，恢复后新开段。换包不结束 run；
7. **进程重启**：同一 `cur_pkg` 下发现 pid 变化（`am_proc_died` / 再次 `pidof` 不一致）时，按新 pid 重挂主通道，并写入分隔行 `--- pid <old> -> <new> ---`；同一段与段号不变；
8. **结束**：result 时 Server 下发 `log_stop {run_id}`；cancel 时下发 `log_stop` 后按 run 整组删除日志；Agent 停止 logcat、flush 当前段、把剩余段入上传队列，并上报 `log_event {run_id, seg_total, lines, bytes, error}`（待 protocol v0.5）；
9. **过滤位置**：全部在 Agent 进程内完成，未命中行不写临时文件；不保存整机日志、不做事后二次全量扫描。

### 11.3 存储、表与生命周期

**表**：`runs` 存聚合状态，另新增 `run_log_segments` 段元数据表承载「每段当时的包名」，用于中途换包后的对账。

```sql
-- runs 增加（聚合）
pkg TEXT DEFAULT '',            -- run 创建时的起始包名；实际采集包名以 run_log_segments.pkg 为准
log_state TEXT DEFAULT 'none',  -- none/pending/uploaded/partial/failed/expired/deleted
log_segments INTEGER DEFAULT 0,
log_bytes INTEGER DEFAULT 0,
log_error TEXT DEFAULT ''       -- pkg_unknown/app_not_running/agent_offline/upload_lost/segment_too_large

-- 新增段元数据表（每段一行）
CREATE TABLE IF NOT EXISTS run_log_segments (
  run_id      TEXT NOT NULL,
  seg         INTEGER NOT NULL,
  pkg         TEXT NOT NULL DEFAULT '',  -- 该段采集时的实际包名（换包后的新段记新包名）
  bytes       INTEGER DEFAULT 0,
  lines       INTEGER DEFAULT 0,
  started_at  TEXT DEFAULT '',
  ended_at    TEXT DEFAULT '',
  uploaded_at TEXT DEFAULT '',
  PRIMARY KEY (run_id, seg)
);
```

主键 `(run_id, seg)` 同时覆盖按 run 前缀查询，不另建索引。

**目录与文件**：`server/logs/<run_id>-<NN>.log.gz`。同一 run 统一用 `<run_id>` 前缀 + 两位段号（与视频同一归组规则），gzip 压缩（标准库 `gzip`）；日志正文不进 DB。

**切片**：日志仍按时间切（15 分钟一段，与视频的体积切片口径不同），Agent 以 `log_start` 为 0 点独立计时，段号从 `-01` 起；与视频段号语义一致，但不要求严格同刻（两者独立计时）。关闭当前段即入上传队列。日志体积小，15 分钟一段同时保证崩溃时最多丢一段。

**状态机**：

| 状态 | 含义 / 进入条件 |
|---|---|
| `none` | 未启用、`runs.pkg` 为空，或整个 run 未产生任何段 |
| `pending` | 已下发 `log_start`，采集中或段在等待上传 |
| `uploaded` | 正常收到 `log_stop`，`log_event.seg_total` 与已收段数一致 |
| `partial` | 正常收到 `log_stop`，但有段重试后仍缺失（`log_segments < seg_total`） |
| `failed` | 未启动（`agent_offline` / `app_not_running`）或异常终止且无任何段 |
| `expired` | 自动保留期/配额清理 |
| `deleted` | 网页手动整组删除，或 run 被 cancel 后自动整组删除 |

**与 run 对齐**：创建 run 即开始、result/cancel 即停止；采集跟随 Agent 上报的**实际在采包名**，中途换包不结束 run，而是切新段并在 `run_log_segments.pkg` 记下当时的包名（`runs.pkg` 只保存起始包名，用于展示与首段定位）；run 结束后 24 h 仍为 `pending` 且无结束事件 → `failed`（`log_error='upload_lost'`，复用 §8.9 的兜底扫描）；**cancel 的 run：先 `log_stop`，再按 run 整组删除已产生段、置 `log_state='deleted'`，不保留**（与视频同口径）。

### 11.4 上传与下载（接口待随 protocol v0.5 定义）

- **与视频是否共用一套**：共用同一套「流式 multipart 解析 + `.part` 原子改名 + 段级幂等 + 独立重试 + 按 run 整组清理」的实现模式；但**独立端点、独立目录 `server/logs/`、独立配额 `--log-gb/--log-days`**，不共用视频端点与 300 GB 配额；
- 上传：`POST /api/test/log/upload?run=<id>&seg=<n>`，multipart 字段 `file`（必填）与 `pkg`、`lines`、`started_at`、`ended_at`（段元数据，Agent 关闭该段时填写，`pkg` 为**该段实际采集的包名**）；Server 成功后 upsert `run_log_segments(run_id, seg)` 并累加 `runs.log_bytes/log_segments`。Agent 每关闭一段立即上传，成功（200 或 409 `already_uploaded`）删本地；失败 30 s 退避 ×10 后留队列；各段独立重传，单段失败不影响其他段；
- 幂等：同 run 同 seg 重复上传返回 409 `already_uploaded`，**不覆盖**首段的 `pkg` 与时间字段（先到者为准），避免重传把换包对账信息改错；
- 上限：单段 `--log-max-mb`（默认 50 MB）；超限该段标记失败并回报 `log_error='segment_too_large'`，不阻塞其他段；
- 下载/查看：`GET /api/test/log/<file>`，文件名白名单 `^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}(-[0-9]{2})?\.log\.gz$`（防目录穿越），`Content-Type: application/gzip`；管理页按段列出，单段下载/在线查看；
- 删除：`DELETE /api/test/logs/<run_id>`，整组删除该 run 的全部段、同时删除 `run_log_segments` 中该 run 的所有行，并置 `log_state='deleted'`（cancel 触发的自动删除走同一路径）；
- results 行新增 `logs:{state,segments,bytes,urls[]}`，`urls` 由服务端按 `<run_id>` 前缀扫描 `server/logs/` 得到（§5.2）。

### 11.5 保留与清理

- 日志独立配额：`--log-days 14`（默认 14 天）、`--log-gb 30`（默认 30 GB），与视频 `--artifact-*` 完全独立；
- 清理频率与视频相同（每 6 小时），但独立统计 `server/logs/` 目录；按 mtime 从旧到新、**按 `<run_id>` 前缀整组删除**，不允许只删前段；
- 自动清理后置 `log_state='expired'`、`log_bytes=0`、`log_segments=0`，并删除该 run 的 `run_log_segments` 行；网页手动删除置 `deleted`（同样清空段元数据）；
- `.part` 临时文件超 24 h 自动清理（视为失败上传残留）。

### 11.6 网页入口

- 位置：管理页「结果」页签，每条 run 行内增加「日志」列与操作：
  - `查看日志`：弹层按段号列出（段号、**该段包名**、大小、起止时间），便于中途换包后按包名对账；支持逐段下载与在线查看（前端用 `DecompressionStream('gzip')` 解压展示，不支持则降级为下载）；状态为 `expired/deleted/failed` 时按钮置灰并显示原因；
  - `删除日志`：二次确认文案「将删除该次执行（run）的全部日志段，不可恢复」，确认后调 `DELETE /api/test/logs/<run_id>`（run 被 cancel 时由服务端自动执行同样的整组删除，无需人工操作）；
- 日志未启用或无日志时显示「无日志」，不出现死链。

### 11.7 开关与灰度（上线前置）

- 配置开关：启动参数 `--run-logcat-devices=<device[,device...]>`，**默认空 = 功能关闭**；只有列出的工位在创建 run 时才会下发 `log_start`，其余工位代码存在但不采集；
- 灰度顺序：先填第一台执行机的 `device` → 观察至少一个完整班次/若干条真实用例 → 稳定后再追加第二台；回滚只需从参数中移除该 device 并重启 Server（Agent 侧代码沉默，不采集）；
- 该功能改动落在 `agent/*.py`，合入后**两台执行机下次启动会触发自升级**（`/api/version` 哈希范围），因此实现与上线单独安排时间窗口，**不并入阶段 4**；未确认窗口前不得合入/启用；
- 与录制控制、视频链路的关系：日志与视频都按 run 归组、都经 Server 的 8765 端口上传（视频按体积切段、日志按 15 分钟切段）；日志不依赖录制 APP，也不参与 `rec_*` 指令链路。

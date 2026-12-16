# 报错看板（工位 × 包名）· 产品方案与数据建议

- 日期：2026-12-16
- 需求来源：报错目前只在「单次执行 / 单个会话」里可见，没人持续关注；需要按工位 + 包名长期看。
- 本文范围：只做产品方案、数据口径与接口建议，不改业务代码。可点原型见同目录 `prototype.html`。
- 结论先说：**现有表结构能支撑这个看板，不用新建业务汇总表**；但必须给 `errors` 补两样东西——`pkg` 字段和一个按时间的索引，否则「包名筛选」不准、「按时间段查」会全表扫。

---

## 一、现状核对（以代码为准）

### 1.1 三张表的事实

| 表 | 关键字段 | 位置 |
| --- | --- | --- |
| `errors` | `session_id, device, agent, ts, level, tag, pid, fingerprint, message, stack, evidence, count, rec_seq, item_idx`；唯一键 `(session_id, device, rec_seq, item_idx)` | `server/storage.py:90-102` |
| `sessions` | `id, device, pkg, agent, started_at, updated_at, ended_at`，后补 `case_run_id` | `server/storage.py:48-52`、`509` |
| `runs` | `id, case_id, person_id, station_id, device, session_id, pkg, status, started_at, ended_at, version_id, kind` | `server/storage.py:196-233` |

**报错是按 session 聚合的，不是按设备/包名。** `errors` 里没有 `pkg`，也没有 `station_id`；一行 = 一个指纹在一个上报批次里的累计条数（`count`），唯一键把「重连补传的同一批」去重。

### 1.2 能不能通过 `runs.session_id` 关联到工位？——能，但不是全覆盖

两条路，要一起用：

1. **主路（执行产生的会话）**：`errors.session_id → sessions.case_run_id → runs.station_id`
   建 run 时确实写了：`_start_run()` 里 `hub.new_session(st, pkg, case_run_id=rid)` 然后 `set_run_session(rid, session_id, pkg)`（`server/testapi.py:2449-2452`），`create_session()` 会把 `case_run_id` 落到 sessions（`server/storage.py:1285-1289`）。
   这条路的工位、执行人、版本都是历史真值。
2. **兜底（没有 run 的会话）**：`errors.device → stations.device`
   `stations.device` 上有唯一索引（`server/storage.py:123`），可以直接映射到工位。
   适用场景：监控台手点「开始新会话」、Agent 自起会话、或老数据没绑 run。代价是「设备后来换到别的工位」时历史归属会跟着变。

**结论**：`COALESCE(r.station_id, st.id, 0)`，`0` 表示"未关联工位"，必须在页面上显式展示，不能悄悄丢掉。

### 1.3 三个筛选维度的可用性

| 维度 | 数据是否支持 | 缺什么 |
| --- | --- | --- |
| 时间范围 | ✅ `errors.ts` 有 | ❌ 没有 `errors(ts)` 索引；现有索引是 `(session_id, ts)`，不带 session 条件时时间范围查不了索引，只能全表扫。`--keep-days` 默认 0（永久保留，`server/app.py:1357`），所以历史天数不受限；一旦配了 N 天，`purge_older_than()` 会真删 errors（`server/storage.py:1419-1436`）。 |
| 工位 | ⚠️ 可推导 | 没有 `station_id` 字段，靠 1.2 的两条 join；工位名来自 `stations` 当前配置（改名后历史显示新名）。 |
| 包名 | ⚠️ 只到"会话级"，且会被改写 | `errors` 无 `pkg`；`sessions.pkg` 会被 `set_pkg()` 中途覆盖（`server/storage.py:1301-1305`，Agent 跟随前台应用换包时调用）；`runs.pkg` 只是起始包名，`run_log_segments.pkg` 才是分段真值。**中途换包的那段历史，包名归属现在就丢了。** |
| 报错类型 | ✅ 已有"隐含编码" | 指纹自带前缀：`crash:` / `anr:` / `exc:` / `line:`（`agent/logprobe.py:350,358,374,394`）。所以"崩溃数 / ANR 数"今天就能用 `fingerprint LIKE 'crash:%'` 算，**不需要新字段，也不需要改采集端**。 |
| 应用 / 系统来源 | ❌ 只在浏览器里判 | `app.js:714-731` 用 TAG 白名单 + FATAL 的 `Process:` 字段做启发式，判完就丢，没落库，也没法在服务端过滤。 |

### 1.4 现有接口盘点

| 接口 | 能力 | 位置 |
| --- | --- | --- |
| `GET /api/errors?session=` | 单会话：`total` / `summary`（按指纹分组）/ `series`（按分钟） | `server/app.py:1193-1199`，实现 `storage.py:1489-1515` |
| `GET /api/history?session=` | 单会话：样本 + 事件 + 最多 2000 条报错明细 + 视频 | `server/app.py:1186-1192` |
| `/api/test/*` | **没有任何跨会话的报错聚合接口** | `server/testapi.py` |
| 前端 | 监控台「报错」Tab：KPI / 趋势 / 指纹排行 / 明细，全部来自 `state.errors`（当前会话） | `server/static/index.html:221-264`、`app.js:733-891` |

前端已经有的两个好东西，看板可以直接沿用口径：
- 栈帧行过滤：`FRAME_MSG_RE`（`app.js:695`），栈帧不算独立错误。
- 指纹聚合显示：同一指纹的条数、首次/最近、证据包、系统/应用/崩溃分类。

### 1.5 需不需要新增汇总表？——不需要（MVP 阶段）

- 体量：`errors` 写入前已经按指纹聚类，一次上报是"一批指纹"而不是"一行日志"。按每会话几十~几百行估，一天 50 次执行 ≈ 万级/月，量很小。
- 查询：所有聚合都是 `WHERE ts BETWEEN ? AND ?` + `GROUP BY`，一条索引 + 实时聚合就够，几万行毫秒级。
- 什么时候才需要汇总表：① 要保留超过 `--keep-days` 的日报（errors 会被删）；② 单表到百万行；③ 要多天环比且不许现算。那时再加 `error_daily(day, station_id, pkg, fingerprint, kind, count, sessions)`，在保留期清理**之前**归档。

---

## 二、产品方案

### 2.1 定位与入口

- 一句话：**盘点"哪台工位、哪个包，最近在报什么错"**，回答趋势和排名；单次执行的细节仍然回监控台看。
- 建议独立页 `/errors.html`（新页面），而不是塞进 `test.html` 的统计报表 Tab：
  - 数据源和交互（跨会话聚合 + 下钻到会话）跟统计报表（按项目/版本汇总）不是一类；
  - 侧边导航加一项「报错看板」，位置放在「统计报表」之后、「工位配置」之前。
- 反向入口：监控台「报错」Tab 右上加一个「看这台工位的历史报错 →」，带上 `station_id` + `pkg` + 当天日期，点进去就是已筛好的看板。

### 2.2 页面布局（自上而下）

```
┌ 筛选条（吸顶） ────────────────────────────────────────────────┐
│ 时间[今天▾/自定义起止] 工位[全部▾] 包名[全部▾] 类型[全部▾] 关键字[   ]  [查询][重置][导出CSV] │
└──────────────────────────────────────────────────────────────┘
┌ KPI 6 张 ────────────────────────────────────────────────────┐
│ 报错总数  崩溃   ANR   涉及会话  涉及工位  独立指纹            │
└──────────────────────────────────────────────────────────────┘
┌ 趋势（按天/按小时堆叠柱：崩溃 / ANR / 普通错误）──────────────┐
└──────────────────────────────────────────────────────────────┘
┌ Top 指纹（前10）│ Top 包名 │ Top 工位 ───────────────────────┐
└──────────────────────────────────────────────────────────────┘
┌ 明细：［按指纹］［按工位×包名］两个视图 ──────────────────────┐
│ …行…（点行展开：工位×包名分布 + 会话列表 → 监控台回放）        │
└──────────────────────────────────────────────────────────────┘
┌ 口径说明 / 数据说明（折叠）──────────────────────────────────┐
```

### 2.3 筛选条件

| 筛选 | 形态 | 默认 | 说明 |
| --- | --- | --- | --- |
| 时间 | 快捷：今天 / 昨天 / 近 7 天 / 近 30 天；自定义：起止日期（含当天） | 今天 | 复用 `date_from` / `date_to` 口径（`testapi.py:1145-1157`）。落桶用 `errors.ts`（采集端时钟）。 |
| 工位 | 下拉，全部 / 各工位 / **未关联工位** | 全部 | 未关联工位必须是一个可选项，不是被过滤掉的数据。 |
| 包名 | 下拉，全部 / 各包名 / **未知包名** | 全部 | 选项来自 `SELECT pkg, COUNT(*) FROM errors GROUP BY pkg`。 |
| 类型 | 全部 / 崩溃 / ANR / 普通错误 | 全部 | 由指纹前缀判定。 |
| 关键字 | 文本框 | 空 | 匹配 TAG 与消息（LIKE，转义同 `list_results` 的写法）。 |
| 级别 | 可选，收在"更多"里 | E 及以上 | `errors.level` 有 W，是否计入默认需要产品拍板（见第七节）。 |

### 2.4 核心指标口径

| 指标 | 定义 | 备注 |
| --- | --- | --- |
| 报错总数 | `SUM(count)`，剔除栈帧行 | 与监控台 `errTotal()` 同口径（`app.js:701-708`）。 |
| 崩溃数 | `fingerprint LIKE 'crash:%'` 的 `SUM(count)` | 含 `Fatal signal` 的 native 崩溃。 |
| ANR 数 | `fingerprint LIKE 'anr:%'` | 单独一列，因为 ANR 和崩溃的定位人不同。 |
| 涉及会话数 | `COUNT(DISTINCT session_id)` | "有多少次执行被污染"。 |
| 涉及工位数 | `COUNT(DISTINCT station_id)`，排除 0 | 配合"未关联工位"角标。 |
| 独立指纹数 | `COUNT(DISTINCT fingerprint)` | "多少个不同问题"。 |
| 趋势桶 | 跨度 > 2 天按自然日；≤ 2 天按小时 | 与 `error_rate_series()` 的分桶写法一致（`storage.py:1508-1515`）。 |

补充说明：不做"报错率（每千帧/每小时）"分母，因为各工位采集时长差异大，比值会误导；需要时再加"每会话平均报错数"。

### 2.5 列表字段

**视图 A · 按指纹**

| 列 | 内容 |
| --- | --- |
| 类型 | 崩溃 / ANR / 普通（崩溃红、ANR 橙、普通灰） |
| 级别 | E / W / F |
| TAG | logcat tag |
| 消息 | 指纹首条消息（截断，悬停看全文） |
| 次数 | `SUM(count)` |
| 涉及会话 | 该指纹出现在几次执行里 |
| 涉及工位 | 出现在几台工位上（可看"只在 1 台 → 设备问题"，"多台都有 → 包问题"） |
| 最近 | `MAX(ts)`，相对时间 |
| 证据 | 崩溃/ANR 有 `evidence` 的标记（`crashlogs/xxx.zip` 在采集机本地） |

**视图 B · 按工位×包名**（这就是需求里的"按工位 + 包名汇总"）

| 列 | 内容 |
| --- | --- |
| 工位 | 未关联的显示「未关联工位」灰标 |
| 包名 | 未知的显示「未知包名」 |
| 报错数 / 崩溃数 / ANR 数 | 三个数字 |
| 会话数 | 该组合下有多少次执行 |
| 指纹数 | 有多少个不同问题 |
| Top 指纹 | 该组合里条数最多的一条（TAG + 消息摘要） |
| 最近 | 最后一次报错时间 |

### 2.6 下钻路径

1. 看板 →（点视图 B 的行）→ 自动带上「该工位 + 该包名 + 当前时间」→ 视图 A 的指纹列表。
2. 视图 A →（点行展开）→ 上半部分：该指纹在各工位×包名的分布；下半部分：会话列表（会话 ID、工位、包名、首次/最近、条数）。
3. 会话列表 →（点会话）→ 监控台该会话回放：`/?session=<sid>#session=<sid>`（现有深链机制，`app.js` 的 `#session` 处理）。
4. 若该会话来自 run：再加一条「看这次执行的测试结果 →」跳 `test.html#results` 并高亮该 run。

### 2.7 空数据 / 无工位关联的处理（容易漏，必须做）

| 场景 | 处理 |
| --- | --- |
| 整段时间完全没数据 | 整页空态卡：说明"这段时间没有采集到报错"，列三个最可能原因（没开 logcat 采集 / Agent 离线 / 保留期已清理），并给一个「放宽到近 7 天」按钮。**不要显示成 0 条 KPI 一片空白。** |
| 筛选后为空 | 列表内空态 + 「清除筛选」，KPI 保留真实 0，不整页清空。 |
| 会话没有 run（手动开会话 / Agent 自起） | 走设备→工位兜底；兜不到就归「未关联工位」，在 Top 工位里单列一行，筛选里可选中，明细里灰标显示。**不能隐藏**，否则用户会以为报错丢了。 |
| 包名未知（老数据回填不到） | 归「未知包名」，同上单列。 |
| 工位改名/换设备 | 历史归属以 `runs.station_id` 为准；只有走设备兜底的数据会跟着当前配置变。页面口径说明里写清这一点。 |
| 保留期裁剪 | 若服务端配了 `--keep-days N`，页头提示"仅保留最近 N 天，更早数据已清理"。 |

---

## 三、数据与接口建议

### 3.1 表改动（最小集）

```sql
-- 1) errors 补 pkg：写入时取"当时的"包名，而不是查 sessions.pkg
ALTER TABLE errors ADD COLUMN pkg TEXT DEFAULT '';
-- 2) 老数据回填（近似，接受中途换包不准；只跑一次）
UPDATE errors SET pkg = COALESCE((SELECT s.pkg FROM sessions s WHERE s.id = errors.session_id), '')
 WHERE pkg = '';
-- 3) 时间范围必备
CREATE INDEX IF NOT EXISTS idx_errors_ts ON errors(ts);
-- 4) 包名 + 时间组合筛选
CREATE INDEX IF NOT EXISTS idx_errors_pkg_ts ON errors(pkg, ts);
```

写入点只有一处：`server/app.py:906-931` 的 `errors` 分支，那里已经在锁内拿到了 `st`（设备状态），`st.pkg` 就是当前包名，直接放进 `insert_errors()` 的参数即可（`storage.py:1446-1470` 加一列）。**这是"包名筛选准不准"的关键，改这里比事后回填重要。**

不建议存 `station_id`：工位是配置，改名/换设备后存下来的快照会跟 `stations` 表打架；查询时 join 一次的成本远低于维护两份真值。工位表是几行到几十行的小表，join 可以忽略。

可选（P1，非 MVP）：`errors.origin TEXT`（`app`/`sys`），写入时按 `app.js:714-731` 同一套规则判定，之后"只看应用报错"才能在服务端过滤、才能进 KPI。现在这一步只在浏览器里做，服务端拿不到，所以**看板 MVP 不做这个筛选**，避免出现"前端过滤后 KPI 与总数不一致"。

### 3.2 接口（沿用 `/api/test/` 前缀与鉴权风格）

| 接口 | 用途 | 返回要点 |
| --- | --- | --- |
| `GET /api/test/errors/board?date_from&date_to&station_id&pkg&kind&q` | 看板首屏一次拿全 | `{scope, kpis, trend:{bucket, points[]}, top_fingerprints[], top_pkgs[], top_stations[], unmatched:{sessions, devices}, truncated}` |
| `GET /api/test/errors/groups?…&group_by=fingerprint\|station_pkg&page&page_size` | 明细分页 | `{rows[], total, page, page_size}` |
| `GET /api/test/errors/fingerprint?fp=…&…` | 指纹下钻 | `{fingerprint, kind, level, tag, message, stack, sessions:[{session_id, station_id, station_name, pkg, first_ts, last_ts, count, run_id}]}` |
| `GET /api/test/errors/pkgs?date_from&date_to` | 包名下拉选项 | `{pkgs:[{pkg, count}]}`（也可以并进 board 的 scope） |

- 参数校验复用 `_int_field` / `_day_range` / `_q`（`testapi.py:347-354`），日期非法直接 400 `date_invalid`，与现有一致。
- 权限：沿用 `_permission_problem`；`tester` 建议只看自己执行产生的报错（`runs.person_id = 本人`），跟 `results` 的口径一致；`lead/admin` 看全量。**这条要产品确认**（见第七节）。
- 时间上限：单次查询跨度建议 ≤ 90 天，超出返回 400 或自动截断并在 `truncated` 里说明。

### 3.3 SQL 骨架（一次 join 解决三个维度）

```sql
SELECT e.ts, e.session_id, e.fingerprint, e.level, e.tag, e.message,
       e.count, e.evidence,
       COALESCE(NULLIF(e.pkg,''), s.pkg, '') AS pkg,
       COALESCE(r.station_id, st.id, 0)      AS station_id
FROM errors e
LEFT JOIN sessions s ON s.id = e.session_id
LEFT JOIN runs     r ON r.id = s.case_run_id
LEFT JOIN stations st ON st.device = e.device
WHERE e.ts >= ? AND e.ts < ?
  AND (? = '' OR COALESCE(NULLIF(e.pkg,''), s.pkg, '') = ?)
  AND (? = 0  OR COALESCE(r.station_id, st.id, 0) = ?)
```

聚合列示例（类型判定不查表、不加字段）：

```sql
SELECT e.fingerprint,
       SUM(e.count)                                   AS n,
       COUNT(DISTINCT e.session_id)                    AS sessions,
       COUNT(DISTINCT COALESCE(r.station_id, st.id, 0)) AS stations,
       MIN(e.ts) AS first_ts, MAX(e.ts) AS last_ts,
       CASE WHEN e.fingerprint LIKE 'crash:%' THEN 'crash'
            WHEN e.fingerprint LIKE 'anr:%'   THEN 'anr'
            WHEN e.fingerprint LIKE 'exc:%'   THEN 'exc'
            ELSE 'line' END                            AS kind
FROM errors e LEFT JOIN sessions s ON s.id=e.session_id
     LEFT JOIN runs r ON r.id=s.case_run_id
     LEFT JOIN stations st ON st.device=e.device
WHERE e.ts >= ? AND e.ts < ?
GROUP BY e.fingerprint
ORDER BY n DESC LIMIT 200
```

### 3.4 性能考虑

1. **时间必须先收窄**：所有查询都带 `ts` 区间，走 `idx_errors_ts`；没有这个索引，跨会话按天查一定全表扫（现有 `(session_id, ts)` 用不上）。
2. **聚合限制返回量**：Top 榜 `LIMIT 10`，明细 `page_size` 默认 50 / 上限 200，指纹明细里会话列表 `LIMIT 50`。不做"一次返回全部行"。
3. **不要 SELECT `stack`**：`errors.stack` 单行可到 4000 字符，列表接口一律不带，只在下钻单条时取。
4. **趋势分桶在 SQL 里做**（`CAST(ts/? AS INTEGER)*?`），不要把明细全捞回 Python 再算。
5. **`truncated` 标记**：聚合超过上限时前端要能说"只显示前 N"，否则用户会以为总量就是这些。
6. **保留期联动**：`--keep-days` 设了值时，看板页头要显示保留窗口，否则用户会问"上周的报错怎么没了"。

---

## 四、MVP 与后续

### MVP（v1，只读，不改采集端）

1. 数据层：`errors` 加 `pkg`、回填、两个索引；`insert_errors()` 写入当时包名。
2. 接口：`errors/board`、`errors/groups`、`errors/fingerprint` 三个。
3. 页面 `/errors.html`：筛选（时间 / 工位 / 包名 / 类型 / 关键字）、6 张 KPI、趋势、Top 指纹/包名/工位、双视图明细、指纹与工位×包名下钻、会话跳监控台回放、空态与"未关联工位/未知包名"处理。
4. 监控台「报错」Tab 加「看这台工位的历史报错 →」入口（带筛选参数）。
5. 口径说明面板（含保留期提示）。

### 后续（v2+，按需）

- `errors.origin` 落库 + 「只看应用报错」默认开（要先解决"系统噪声占比"问题，否则看板数字很吓人）。
- 新指纹标记：与该包上一版本对比，新出现的指纹打 `NEW` 角标（版本对比用 `runs.version_id`）。
- 报错 → 缺陷：一键从指纹提单（`bugs` 表与创建接口已存在）。
- 日报归档表 `error_daily` + 保留期联动，支持跨保留期趋势。
- 阈值提醒：某工位崩溃数超阈值时推送（现在没有任何通知通道，需要单独设计）。
- 按项目/版本对比视图。

---

## 五、原型

- 文件：`docs/error-board/prototype.html`（单文件，无外部依赖，浏览器直接打开）。
- 能点的：时间快捷切换与自定义起止、工位/包名/类型/关键字筛选、两个明细视图切换、点指纹行展开、点会话弹跳转提示、空态与"未关联工位"分支。
- **哪些是真实口径**（照代码来，开发可直接实现）：
  - 页面结构与筛选维度、KPI 定义、趋势分桶规则；
  - 类型判定用指纹前缀 `crash:/anr:/exc:/line:`（真实存在于 `agent/logprobe.py`）；
  - 列表字段与下钻路径、`/?session=…#session=` 深链、空态文案、未关联工位/未知包名的处理规则。
- **哪些是占位**：
  - 全部数据是脚本生成的模拟数据（6 个工位、4 个包名、近 7 天），不代表生产实际分布；
  - 工位名称、包名、异常消息均为示例；
  - "查询"按钮只是前端重算，没有请求后端；
  - 顶部有「原型 · 数据为模拟」角标，页内口径面板重复说明一次。

---

## 六、验收标准（MVP）

| # | 检查项 |
| --- | --- |
| 1 | 选"今天"，报错总数、崩溃数、ANR 数与逐条明细求和一致 |
| 2 | 时间切"近 7 天"，趋势自动变按天；切"今天"变按小时 |
| 3 | 选某工位后，明细里所有行的工位都等于该工位；涉及工位数变 1 |
| 4 | 包名筛选结果与该包名会话内的报错一致；中途换包的会话归属到实际报错的包 |
| 5 | 视图 B 某行的报错数 = 切到视图 A 并带上该工位+包名后的合计 |
| 6 | 点指纹行能看到会话列表，点会话能跳到监控台并定位该会话 |
| 7 | 无数据时间段显示空态卡，不显示空白 KPI |
| 8 | 没有 run 的会话出现在"未关联工位"，不被隐藏，且可被单独筛选 |
| 9 | 接口响应：近 30 天数据在 500 ms 内（本地库、万级行） |
| 10 | 不受保留期影响时，跨月查询结果稳定（同参数重复查询一致） |

---

## 七、待确认（需要用户拍板，我不自行假设）

1. **放哪里**：独立页 `/errors.html`（建议）还是并进「统计报表」Tab？
2. **谁看什么**：tester 只能看自己执行的报错，还是全车间都能看？（影响接口权限与 KPI）
3. **W 级日志算不算"报错"**：现在监控台把 `E` 及以上和关键词命中计为报错，W 不强调；看板默认是否收录 W？
4. **系统噪声要不要默认隐藏**：AndroidRuntime / ActivityManager / lowmemorykiller 这类会污染排名。默认隐藏需要先落 `origin` 字段（MVP 之外）。
5. **采集覆盖**：logcat 报错采集依赖 Agent 开着 `--run-logcat-devices`；没开采集的工位在看板上是"0 报错"还是标注"未采集"？（建议标注"未采集"，否则 0 会被误读成很干净）
6. **保留期**：生产上要不要配 `--keep-days`？设多少天？看板要据此显示窗口提示。

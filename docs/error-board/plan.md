# 报错看板（工位 × 包名）· 产品方案与数据建议

- 日期：2026-12-16（v3，按六项已定口径收口）
- 交付形态：**「统计报表」页内的第二个子 Tab**，不单独开页、不新增导航项。
- 已定口径（本轮锁定，下文全部按此展开）：
  1. 放在统计报表里，作为 Tab / 区块；
  2. **全车间可见**，测试员也能看全部数据，不按人过滤；
  3. **E 级及以上算报错；W 单独可筛，不计入报错总数**；
  4. **系统噪声默认隐藏**：采集入库时新增 `origin` 区分应用/系统，老数据回填；看板默认只看应用，可切换；
  5. 没开 logcat 采集的工位显示「**未采集**」，不显示 0；
  6. 性能打点保留 30 天（`--keep-days 30`），看板提示数据窗口。
- 技术结论：**不用新建业务汇总表**；但 `errors` 必须补 `pkg`、`origin` 两个字段和按时间的索引，`sessions` 要补 `err_capture`（否则"未采集"没法判定）。

---

## 一、现状核对（以代码为准）

### 1.1 三张表的事实

| 表 | 关键字段 | 位置 |
| --- | --- | --- |
| `errors` | `session_id, device, agent, ts, level, tag, pid, fingerprint, message, stack, evidence, count, rec_seq, item_idx`；唯一键 `(session_id, device, rec_seq, item_idx)` | `server/storage.py:90-102` |
| `sessions` | `id, device, pkg, agent, started_at, updated_at, ended_at`，后补 `case_run_id` | `server/storage.py:48-52`、`509` |
| `runs` | `id, case_id, person_id, station_id, device, session_id, pkg, status, started_at, ended_at, version_id, kind` | `server/storage.py:196-233` |

**报错是按 session 聚合的，不是按设备/包名。** 一行 = 一个指纹在一个上报批次里的累计条数（`count`），唯一键把重连补传的同一批去重。

### 1.2 工位归属：能关联，但不是全覆盖

1. **主路（执行产生的会话）**：`errors.session_id → sessions.case_run_id → runs.station_id`
   `_start_run()` 里 `hub.new_session(st, pkg, case_run_id=rid)` + `set_run_session(...)`（`testapi.py:2449-2452`），`create_session()` 把 `case_run_id` 落库（`storage.py:1285-1289`）。工位、执行人、版本都是历史真值。
2. **兜底（没有 run 的会话）**：`errors.device → stations.device`（唯一索引 `storage.py:123`）。适用于监控台手点「开始新会话」、Agent 自起会话、老数据。代价是设备换工位后历史归属会跟着变。

结论：`COALESCE(r.station_id, st.id, 0)`，`0` 表示"未关联工位"，页面上必须显示。

### 1.3 各筛选维度的可用性

| 维度 | 现状 | 缺什么 |
| --- | --- | --- |
| 时间范围 | ✅ `errors.ts` 有 | ❌ 没有 `errors(ts)` 索引；现有 `(session_id, ts)` 不带 session 条件时用不上，会全表扫。 |
| 工位 | ⚠️ 可推导 | 无 `station_id`，靠 1.2 两条 join；工位名取 `stations` 当前配置。 |
| 包名 | ⚠️ 只到会话级且会被改写 | `errors` 无 `pkg`；`sessions.pkg` 被 `set_pkg()` 中途覆盖（`storage.py:1301-1305`）；`runs.pkg` 只是起始包名。**中途换包的历史归属会丢。** |
| 报错类型 | ✅ 指纹自带前缀 | `crash:` / `anr:` / `exc:` / `line:`（`agent/logprobe.py:350,358,374,394`），`LIKE` 即可分类。 |
| 级别 | ⚠️ 有字段，没口径 | `errors.level` 存 1 个字符（E/W/F）。**当前没有任何地方把 W 排除在总数外**，看板要自己定口径（本轮已定：默认 E 及以上）。 |
| 应用 / 系统来源 | ❌ 完全没落库 | 只在浏览器里用 TAG 白名单 + FATAL 的 `Process:` 猜（`app.js:714-731`），判完就丢。**要新增 `origin`。** |
| 采集覆盖（有没有开 logcat 采集） | ❌ 没有任何记录 | `hub.log_devices` 只是启动参数（`--run-logcat-devices`），`runs.log_state` 是 run 日志**上传**状态，都不是"这次会话开没开报错采集"。**要新增 `sessions.err_capture`。** |
| 保留期 | ⚠️ 可配，默认永久 | `--keep-days` 默认 0（`app.py:1357`），`purge_older_than()` 会删 `samples/errors/events`（`storage.py:1419-1436`）。本轮定为 **30 天**，看板必须提示窗口。 |

### 1.4 现有接口

| 接口 | 能力 | 位置 |
| --- | --- | --- |
| `GET /api/errors?session=` | 单会话：`total` / 按指纹 `summary` / 按分钟 `series` | `app.py:1193-1199`，`storage.py:1489-1515` |
| `GET /api/history?session=` | 单会话：样本 + 事件 + 最多 2000 条报错 + 视频 | `app.py:1186-1192` |
| `/api/test/*` | **没有跨会话的报错聚合接口** | `testapi.py` |
| 前端 | 监控台报错 Tab（KPI/趋势/排行/明细），数据来自 `state.errors`（当前会话） | `index.html:221-264`、`app.js:733-891` |

可复用的口径：栈帧行过滤 `FRAME_MSG_RE`（`app.js:695`）、指纹聚合展示、证据包提示。

### 1.5 统计报表页现状（并进去的落点）

| 项 | 现状 | 位置 |
| --- | --- | --- |
| 导航 | `button.tab[data-tab="stats"]`，带 `data-perm="view_board"` | `test.html:387-389` |
| 页面 | `#sheet-stats`：开始/结束日期 + 项目 + 版本 + 统计按钮 + `#stat-cards` + 口径说明 | `test.html:858-873` |
| 数据 | `loadStats()` → `/api/test/stats/summary?date_from&date_to&project_id&version_id` | `test.js:4017-4048` |
| 卡片 | `kpiCard()` 渲染 10 张（执行/通过/失败/阻塞/重复/暂缓/通过率/完成率/缺陷数/缺陷密度） | `test.js:4006-4048` |
| 样式 | 页面内私有 `.kpi-grid` / `.kpi-card` | `test.html:322-331` |
| 路由 | 只认 `location.hash` 第一个值当 `data-tab` | `test.js:4346-4351` |

**结论**：报错看板复用这个页面壳、这套卡片样式和 `view_board` 权限，只加子 Tab 与一块 pane。

### 1.6 不用新建汇总表

`errors` 入库前已按指纹聚类（一批指纹 ≠ 一行日志），一天 50 次执行 ≈ 万级/月；`WHERE ts BETWEEN ? AND ?` + `GROUP BY` 配一条时间索引就是毫秒级。只有以下情况才需要 `error_daily`：要保留超过 30 天的日报、单表到百万行、或要跨窗口环比。**本轮不做。**

---

## 二、产品方案

### 2.1 定位与入口

- 一句话：**盘点"哪台工位、哪个包，最近在报什么错"**，回答趋势和排名；单次执行细节仍回监控台看。
- 入口：侧边栏「统计报表」→ 页内子 Tab「报错看板」。侧边导航**仍是 8 项**，不新增条目。
- 默认落在「汇总」（与现在一致），切到「报错看板」才发聚合请求。
- 反向入口：监控台「报错」Tab 右上「看这台工位的历史报错 →」，跳已筛好的看板（URL 见 2.3）。

### 2.2 与现有统计报表的关系

| 维度 | 汇总（现有，不动） | 报错看板（新增） |
| --- | --- | --- |
| 回答的问题 | 做了多少、通过率、缺陷 | 哪台工位、哪个包在报什么错 |
| 数据源 | `runs` + `cases` + `bugs` | `errors` + `sessions` + `runs` + `stations` |
| 时间 | 顶部开始/结束日期，空 = 不限 | **共用同一组日期**；快捷按钮回写这对输入框 |
| 项目 / 版本 | 参与筛选 | 不参与（口径是工位 + 包名）→ 切过来时隐藏 |
| 可见范围 | `view_board` 权限 | **同一个权限，全车间可见；不按执行人过滤**（与「测试结果」不同） |
| KPI 样式 | `.kpi-grid` / `.kpi-card` | 同一套 |
| 加载 | 点「统计」或首次进入 | 首次切到该子 Tab 才请求，切回不重复请求（筛选未变时） |

**注意**：两个 Tab 的 KPI 不互相校验——汇总按执行算通过率，看板按报错条数算；口径面板里要写明，避免被当成 bug。

### 2.3 URL 与导航变化

现有 hash 路由只取第一个值，因此新增带后缀的 key，先映射主 Tab 再选子 Tab：

| 场景 | URL | 行为 |
| --- | --- | --- |
| 现有统计报表 | `/test.html#stats` | 统计报表 · 汇总（行为不变） |
| 报错看板 | `/test.html#stats-errors` | 统计报表 · 报错看板（默认今天、E 及以上、仅应用） |
| 带筛选深链 | `/test.html#stats-errors?station=1&pkg=com.yd.game.arena&from=2026-12-01&to=2026-12-16&kind=crash&level=ef&origin=app` | 打开即按参数筛好 |
| 监控台跳过来 | `/test.html#stats-errors?station=<工位ID>&pkg=<包名>&from=<当天>&to=<当天>` | 只带得出来的参数 |

解析与实现要点：
1. `const [tabKey, qs] = (location.hash || '').slice(1).split('?')`。
2. `stats-errors` → 主 Tab `stats` + 子 Tab `errors`；`stats` → 主 Tab `stats` + 子 Tab `summary`。
3. `new URLSearchParams(qs)` 取 `station / pkg / from / to / kind / level / origin`，写进控件再请求。
4. 切子 Tab 用 `history.replaceState` 改 hash，刷新后停在同一子 Tab。
5. 未知 key 维持现有回退（忽略）。

### 2.4 原独立页方案需要调整的地方

| 项 | v1 独立页 | 现在 v3 |
| --- | --- | --- |
| 新增文件 | `errors.html` + `errors.js` | **不新增前端文件**：改 `test.html`（子 Tab + pane）+ `test.js`（切换 + 加载） |
| 静态注册 | `app.py` 的 `STATIC_FILES` / `_serve_static` | **不需要**，只加 `/api/test/errors/*` |
| 导航 | 侧边加「报错看板」 | 侧边不变，页内子 Tab |
| 页面壳 / 权限 | 自带一套 | 复用 `test.html` 壳、`view_board`、Toast |
| 时间控件 | 自己一组起止日期 | 共用顶部日期；快捷按钮回写输入框 |
| 项目 / 版本 | 未涉及 | 切到看板时隐藏（选择了也不生效，避免误以为被筛） |
| 首屏加载 | 打开即加载 | 切到子 Tab 才加载 |
| 深链 | `/errors.html?...` | `/test.html#stats-errors?...` |
| 导出 | 页面级按钮 | 子 Tab 筛选行右侧「导出 CSV」，只导当前筛选 |

### 2.5 布局（统计报表页内）

```
统计报表页头
┌ 页面控件行（现有）──────────────────────────────────────────────┐
│ 开始日期 [ ] 结束日期 [ ] 项目 [ ] 版本 [ ]  [统计]   meta        │
│ 数据窗口提示：仅保留最近 30 天（--keep-days 30）                  │
└──────────────────────────────────────────────────────────────┘
┌ 子 Tab：［汇总］ ［报错看板］──────────────────────────────────┐
└──────────────────────────────────────────────────────────────┘
汇总 pane（现有）：10 张 KPI 卡 + 口径说明

报错看板 pane：
┌ 筛选行 ───────────────────────────────────────────────────────┐
│ 快捷[今天|昨天|近7天|近30天] 工位[ ] 包名[ ] 类型[ ]             │
│ 级别[E及以上▾] 来源[仅应用▾] 关键字[ ]   [查询][重置][导出]      │
│ 小字：时间沿用上方日期；项目/版本对本 Tab 无效（已隐藏）           │
└──────────────────────────────────────────────────────────────┘
┌ 覆盖提示条：「工位 05 未开启报错采集，已显示未采集」──────────────┐
┌ KPI 6 张：报错总数(E+) / 崩溃 / ANR / 涉及会话 / 涉及工位 / 独立指纹 ┐
┌ 趋势（按天或按小时堆叠柱：崩溃 / ANR / 普通）────────────────────┐
┌ Top 指纹 │ Top 包名 │ Top 工位 ────────────────────────────────┐
┌ 明细：［按指纹］［按工位×包名］─────────────────────────────────┐
│ 点行展开：工位×包名分布 + 会话列表 → 监控台回放；未采集单列        │
└──────────────────────────────────────────────────────────────┘
口径说明（折叠）
```

### 2.6 筛选条件（含本轮口径）

| 筛选 | 形态 | 默认 | 说明 |
| --- | --- | --- | --- |
| 时间 | 顶部起止日期 + 快捷按钮 | 今天 | 复用 `date_from` / `date_to`（`testapi.py:1145-1157`）；`min = 今天-29 天`；快捷「近 30 天」= 今天-29 ~ 今天。落桶用 `errors.ts`。 |
| 工位 | 全部 / 各工位 / **未关联工位** / **未采集工位**（灰） | 全部 | 未关联、未采集都是可选项，不是被隐藏的数据。 |
| 包名 | 全部 / 各包名 / **未知包名** | 全部 | 选项来自 `SELECT pkg, COUNT(*) FROM errors GROUP BY pkg`。 |
| 类型 | 全部 / 崩溃 / ANR / 普通错误 | 全部 | 由指纹前缀判定。 |
| **级别** | **E 及以上（默认）/ 仅 W / 全部** | **E 及以上** | `E 及以上 = level IN ('E','F')`。**W 不计入默认报错总数**，要看得显式切。 |
| **来源** | **仅应用（默认）/ 全部 / 仅系统** | **仅应用** | 依据 `errors.origin`；系统噪声默认隐藏，可切换查看。 |
| 关键字 | 文本框 | 空 | 匹配 TAG 与消息。 |
| 项目 / 版本 | 隐藏 | — | 不参与报错口径；"按版本看报错"留 v2。 |

**三条口径必须写在页面上**（否则会被追问数字对不上）：① 只统计 E 及以上；② 不含系统日志；③ 只统计最近 30 天。

### 2.7 核心指标口径

| 指标 | 定义 | 备注 |
| --- | --- | --- |
| 报错总数 | `SUM(count)`，**默认 = `level IN ('E','F')` 且 `origin='app'`**，剔除栈帧行 | 与监控台 `errTotal()` 的"E 及以上"一致，但**不含 W、不含系统日志**，所以数字会小于监控台原始条数，口径面板要说明。 |
| 崩溃数 | `fingerprint LIKE 'crash:%'` 的 `SUM(count)` | 已含在默认口径内。 |
| ANR 数 | `fingerprint LIKE 'anr:%'` | 单独一列，定位人不同。 |
| 涉及会话数 | `COUNT(DISTINCT session_id)` | "多少次执行被污染"。 |
| 涉及工位数 | `COUNT(DISTINCT station_id)`，排除 0 | 旁边小字显示"另有 X 台未采集"。 |
| 独立指纹数 | `COUNT(DISTINCT fingerprint)` | "多少个不同问题"。 |
| 趋势桶 | 跨度 > 2 天按自然日；≤ 2 天按小时 | 与 `error_rate_series()` 同写法（`storage.py:1508-1515`）。 |
| 未采集判定 | 时间窗内该工位有会话，但 `err_capture=1` 的会话数为 0 | `state=not_captured`；有部分会话开了 → `partial`，正常统计并加提示。 |

W 的处理不是"KPI 减掉 W"，而是**默认筛选就不含 W**——趋势、排行、明细全部跟随同一筛选，保证四处数字一致。切到「仅 W」时，KPI 标题旁出现"W 级日志，不计入默认报错总数"的标注。

### 2.8 列表字段

**视图 A · 按指纹**

| 列 | 内容 |
| --- | --- |
| 类型 | 崩溃 / ANR / 普通 |
| 级别 | E / W / F |
| **来源** | **应用 / 系统**（系统行只在切到「全部」或「仅系统」时出现） |
| TAG | logcat tag |
| 消息 | 指纹首条消息（截断，悬停看全文） |
| 次数 | `SUM(count)` |
| 涉及会话 | 出现在几次执行里 |
| 涉及工位 | 出现在几台工位（1 台 → 设备问题；多台 → 包问题） |
| 最近 | `MAX(ts)` |
| 证据 | 崩溃/ANR 有 `evidence` 的标记 |

**视图 B · 按工位×包名**（"按工位 + 包名汇总"）

| 列 | 内容 |
| --- | --- |
| 工位 | 未关联 →「未关联工位」；**未采集 →「未采集」灰标（不计 0）** |
| 包名 | 未知 →「未知包名」；未采集行可留空 |
| 报错数 / 崩溃 / ANR | 三个数字；未采集行显示「—」而不是 0 |
| 会话数 | 该组合下执行次数 |
| 指纹数 | 不同问题数 |
| Top 指纹 | 条数最多的一条（TAG + 消息摘要） |
| 最近 | 最后一次报错时间；未采集行显示该工位最后一次执行时间 |

### 2.9 下钻路径

1. 视图 B 点行 → 带上「工位 + 包名 + 当前时间与级别/来源」→ 视图 A 指纹列表。
2. 视图 A 点行展开 → 上：工位×包名分布；下：会话列表（会话、工位、包名、首次/最近、条数）。
3. 会话 → 监控台回放：`/?session=<sid>#session=<sid>`。
4. 来自 run 的会话 → 多一条「看这次执行的测试结果 →」跳 `#results` 并高亮。
5. 未采集行不提供下钻（没有报错可看），只给「看这台工位最近的执行 →」跳结果页。

### 2.10 空数据 / 未采集 / 无工位关联

| 场景 | 处理 |
| --- | --- |
| 整段时间完全没数据 | 看板内空态卡：列原因（没开采集 / 离线 / 超出 30 天窗口），给「放宽到近 7 天」「看最近 30 天」按钮。不显示一排 0。 |
| 筛选后为空（有采集、确实没报错） | 列表内空态 + 「清除筛选」，KPI 保留真实 0。**要和"未采集"区分开**：前者是干净，后者是没数据。 |
| 选中工位未开采集 | 整块显示「该工位未开启 logcat 报错采集」卡 + 如何开启（`--run-logcat-devices` 加上该设备）+ 「看这台工位的执行记录 →」，**不显示 0 条**。 |
| 会话没有 run | 走设备→工位兜底；兜不到归「未关联工位」，单列、可筛、灰标，不隐藏。 |
| 包名未知 | 归「未知包名」，同上单列。 |
| 工位改名 / 换设备 | 历史以 `runs.station_id` 为准；设备兜底的数据跟当前配置变，口径面板写清。 |
| 超出 30 天窗口 | 页头固定提示 + 日期 `min` 限制；若 URL 带了更早日期，自动夹到窗口起点并提示"已超出保留窗口，起始日调整为 X"。 |

---

## 三、数据与接口建议

### 3.1 表改动

```sql
-- 1) 报错补包名：写入时取"当时的"包名，而不是查 sessions.pkg
ALTER TABLE errors ADD COLUMN pkg TEXT NOT NULL DEFAULT '';

-- 2) 报错补来源：'app' / 'sys'，空串 = 未判定（回填前）
ALTER TABLE errors ADD COLUMN origin TEXT NOT NULL DEFAULT '';

-- 3) 会话补"有没有开报错采集"：0=未采/未知，1=开启
ALTER TABLE sessions ADD COLUMN err_capture INTEGER NOT NULL DEFAULT 0;

-- 4) 时间范围必备
CREATE INDEX IF NOT EXISTS idx_errors_ts ON errors(ts);

-- 5) 包名 + 时间组合筛选
CREATE INDEX IF NOT EXISTS idx_errors_pkg_ts ON errors(pkg, ts);
```

`origin` 不单独建索引：基数只有 2，且默认值占比高，先走 `ts` 收窄再过滤更划算；如果实测慢再加 `(origin, ts)`。

**写入点只有两处**：
- `server/app.py:906-931` 的 `errors` 分支：锁内已经拿到 `st`（设备状态），`st.pkg` 就是当时包名 → 补 `pkg`；同一批数据按下面规则算 `origin` 后一起交给 `insert_errors()`（`storage.py:1446-1470` 加两列）。
- `server/app.py:374-392` 的 `new_session()`：建会话时判定 `device in self.log_devices` → `err_capture=1`（`create_session()` 加参数）。

### 3.2 `origin` 的采集 / 回填 / 默认过滤（本轮重点）

**取值**：`app`（应用日志）/ `sys`（系统噪声）/ `''`（未判定）。

**判定时机 — 推荐服务端判定（方案 A）**：在 `insert_errors()` 入库前，用 `tag` + `message` 按与 `app.js:714-731` **一致**的规则判，并补两条归属修正：
1. 崩溃行（`message` 含 `FATAL EXCEPTION` / `Fatal signal`）：取 `Process:\s*([\w.]+)` 与 `sessions.pkg` 比较——相等 → `app`，不等 → `sys`；取不到 `Process` → `app`（宁可算应用，不吞崩溃）。
2. ANR 行（`message` 含 `ANR in <包名>`）：包名等于本会话包名 → `app`，否则 → `sys`。**这条必须加**，否则 ANR 全部落在 `am_anr` 这个系统 TAG 上，默认口径下"ANR 数"永远为 0。
3. 其余行：`tag ∈ {ActivityManager, am_anr, lowmemorykiller, tombstoned, DEBUG, libc, AndroidRuntime}` → `sys`，否则 `app`。
4. 判定函数只留一份（建议放 `server/` 内共用），前端直接读 `origin`，不要再在浏览器里写第二套。

**备选（方案 B，采集端判定）**：agent 手里有 app 的 pid 集合，能按 pid 归属，判得更准；但要发采集端版本并做双端兼容。如果选 B，服务端仍保留回填与兜底，字段语义不变。

**为什么不靠 `pid`**：`errors.pid` 是日志里的 pid，服务端没存"这次会话的 app pid"，判不出来。

**老数据回填**（一次性，跑完打日志核对）：

```sql
UPDATE errors SET origin = CASE
  WHEN message LIKE '%ANR in %' THEN
    CASE WHEN message LIKE '%ANR in ' || COALESCE(
           (SELECT s.pkg FROM sessions s WHERE s.id = errors.session_id), '') || '%'
         THEN 'app' ELSE 'sys' END
  WHEN message LIKE '%FATAL EXCEPTION%' OR message LIKE '%Fatal signal%' THEN 'app'
  WHEN tag IN ('ActivityManager','am_anr','lowmemorykiller','tombstoned','DEBUG','libc','AndroidRuntime')
       THEN 'sys'
  ELSE 'app' END
WHERE origin = '';
```

回填是近似的：崩溃行没法逐条比对 `Process:`，一律先算 `app`（少隐藏比多隐藏安全）。回填后统计一下 `origin=''` 的剩余行数，必须为 0；再抽 20 条 `sys` 和 20 条 `app` 人工核对。

**默认过滤**：看板默认 `origin='app'`；筛选项「仅应用（默认）/ 全部 / 仅系统」；切到「仅系统」时 KPI 区出现明确标注"当前为系统日志，不计入默认报错口径"。

### 3.3 级别口径落地

- 默认 `level=ef`（`level IN ('E','F')`）；筛选项 `E 及以上（默认）/ 仅 W / 全部`。
- W **不进默认总数**，靠筛选实现，不做"总数减 W"的第二套算术。
- 趋势、排行、明细、导出全部跟随同一筛选，保证一致。
- 监控台报错 Tab 的现有口径（E + 关键词命中、含系统）先不改；两处差异在口径面板说明。

### 3.4 未采集（coverage）落地

- `sessions.err_capture` 在 `new_session()` 写入；`errors` 入库不等于"采集过"，必须用会话记录判断。
- 看板聚合：
  ```sql
  SELECT COALESCE(r.station_id, st.id, 0) AS station_id,
         COUNT(*) AS sessions,
         SUM(CASE WHEN s.err_capture=1 THEN 1 ELSE 0 END) AS captured
  FROM sessions s
  LEFT JOIN runs r ON r.id = s.case_run_id
  LEFT JOIN stations st ON st.device = s.device
  WHERE s.started_at >= ? AND s.started_at < ?
  GROUP BY station_id
  ```
  `captured = 0` 且有会话 → `not_captured`；`0 < captured < sessions` → `partial`（正常出数，加提示）；无会话 → `no_run`（该工位这段时间没干活，不显示为未采集）。
- 老数据 `err_capture` 回填不了（当时没记），一律按"未知"处理：`captured=0` 但该工位有报错行 → 视为已采集过（有数据就是证据），避免把历史数据误标成未采集。

### 3.5 保留 30 天与看板窗口

- 启动参数定为 `--keep-days 30`；`purge_older_than()` 会真删 `samples / errors / events`（`storage.py:1419-1436`），**报错历史最多只有 30 天**。
- 页头固定一行："数据窗口：最近 30 天（服务端 `--keep-days 30`），更早的报错已清理"。
- 日期输入 `min = 今天-29 天`；快捷「近 30 天」= 今天-29 ~ 今天。
- URL 带更早日期时夹到窗口起点并提示，不要静默返回空。
- 跨天边界：purge 用 `time.time()`，落桶用本地自然日，月初/月末会有不到一天的重叠或缺口，页面不承诺小时级精确。

### 3.6 接口

| 接口 | 用途 | 返回要点 |
| --- | --- | --- |
| `GET /api/test/errors/board?date_from&date_to&station_id&pkg&kind&level=ef\|w\|all&origin=app\|sys\|all&q` | 首屏一次拿全 | `{scope, window:{keep_days, min_date, truncated}, kpis, trend:{bucket, points[]}, top_fingerprints[], top_pkgs[], top_stations[], coverage[], unmatched:{sessions, devices}}` |
| `GET /api/test/errors/groups?…&group_by=fingerprint\|station_pkg&page&page_size` | 明细分页 | `{rows[], total, page, page_size}` |
| `GET /api/test/errors/fingerprint?fp=…&…` | 指纹下钻 | `{fingerprint, kind, level, origin, tag, message, stack, sessions:[{session_id, station_id, station_name, pkg, first_ts, last_ts, count, run_id}]}` |
| `GET /api/test/errors/pkgs?date_from&date_to` | 包名下拉 | `{pkgs:[{pkg, count}]}` |

- 参数名与统计报表一致：`date_from` / `date_to`（`testapi.py:1145-1157`）；非法日期 400 `date_invalid`。
- **权限：只校验 `view_board`，不做 `_scope_query` 的人员过滤**——已定"全车间可见，测试员也看全部"。接口注释要写明，避免以后有人照 `results` 的写法加上 `person_id` 过滤。
- 跨度上限 90 天，且不超过保留窗口；超出用 `window.truncated` 说明。
- 不新增静态路由：前端就是 `test.html` / `test.js`。

### 3.7 SQL 骨架

```sql
SELECT e.ts, e.session_id, e.fingerprint, e.level, e.origin, e.tag, e.message,
       e.count, e.evidence,
       COALESCE(NULLIF(e.pkg,''), s.pkg, '')  AS pkg,
       COALESCE(r.station_id, st.id, 0)       AS station_id
FROM errors e
LEFT JOIN sessions s  ON s.id = e.session_id
LEFT JOIN runs     r  ON r.id = s.case_run_id
LEFT JOIN stations st ON st.device = e.device
WHERE e.ts >= ? AND e.ts < ?
  AND e.level IN ('E','F')                       -- level=ef（默认）
  AND (e.origin = 'app' OR e.origin = '')        -- origin=app（默认；空串按应用算）
  AND (? = '' OR COALESCE(NULLIF(e.pkg,''), s.pkg, '') = ?)
  AND (? = 0  OR COALESCE(r.station_id, st.id, 0) = ?)

SELECT e.fingerprint,
       SUM(e.count)                                     AS n,
       COUNT(DISTINCT e.session_id)                     AS sessions,
       COUNT(DISTINCT COALESCE(r.station_id, st.id, 0)) AS stations,
       MIN(e.ts) AS first_ts, MAX(e.ts) AS last_ts,
       CASE WHEN e.fingerprint LIKE 'crash:%' THEN 'crash'
            WHEN e.fingerprint LIKE 'anr:%'   THEN 'anr'
            WHEN e.fingerprint LIKE 'exc:%'   THEN 'exc'
            ELSE 'line' END AS kind
FROM errors e
LEFT JOIN sessions s  ON s.id = e.session_id
LEFT JOIN runs     r  ON r.id = s.case_run_id
LEFT JOIN stations st ON st.device = e.device
WHERE e.ts >= ? AND e.ts < ? AND e.level IN ('E','F')
      AND (e.origin = 'app' OR e.origin = '')
GROUP BY e.fingerprint
ORDER BY n DESC LIMIT 200
```

`origin=''` 按应用算：回填前/漏判时不至于把真报错藏起来；回填后这个分支自然失效。

### 3.8 性能考虑

1. 所有查询先按 `ts` 收窄，走 `idx_errors_ts`；没有这个索引就一定全表扫。
2. 懒加载：切到子 Tab 才请求；切回不重复请求（缓存 scope，筛选变了才重取）。
3. 聚合限量：Top 10、明细 `page_size` 默认 50 / 上限 200、指纹下钻会话列表 50。
4. 列表不取 `stack`（单行可 4000 字符），只在下钻单条时取。
5. 趋势分桶在 SQL 内完成，不把明细捞回 Python。
6. 30 天窗口本身也是性能护栏：最坏情况数据量固定。
7. `truncated` 要能透出，前端提示"只显示前 N"。

---

## 四、MVP 与后续

### MVP（v1，只读，不改采集端协议）

1. **数据层**
   - `errors` 加 `pkg`、`origin`；`sessions` 加 `err_capture`；加 `idx_errors_ts`、`idx_errors_pkg_ts`。
   - `insert_errors()` 写入当时包名 + 判定来源（3.2 方案 A）。
   - `new_session()` 写 `err_capture`。
   - 老数据回填 `pkg`（按 `sessions.pkg` 近似）与 `origin`（3.2 SQL）。
2. **服务端**
   - 启动参数确认 `--keep-days 30`。
   - 三个接口 + `pkgs`，参数含 `level` / `origin`；权限只校验 `view_board`。
   - `coverage` 聚合（3.4）。
3. **前端**（`test.html` + `test.js` 两个现有文件）
   - `#sheet-stats` 内加子 Tab 条：汇总（现有内容包一层）/ 报错看板。
   - 看板 pane：筛选行（快捷时间、工位、包名、类型、**级别**、**来源**、关键字）、6 张 `kpi-card`、覆盖提示条、趋势、Top 三栏、明细双视图、未采集行、口径面板。
   - 切到看板隐藏项目/版本；切回恢复且值不丢。
   - 日期 `min` 与 30 天窗口提示；快捷「近 30 天」= 今天-29 ~ 今天。
   - hash 解析/同步（`#stats-errors?…`，含 `level` / `origin`）。
4. **监控台入口**：报错 Tab 右上「看这台工位的历史报错 →」。
5. **口径面板**：E 及以上 / 不含系统 / 30 天窗口 / 与监控台数字差异的原因 / 与汇总不互相校验。

### 后续（v2+）

- 方案 B：采集端按 pid 判 `origin`（更准），并与服务端判定对齐校验。
- W 的独立 KPI/趋势（现在只能切筛选看）。
- 新指纹标记 `NEW`（对比该包上一版本，`runs.version_id` 已有）。
- 报错 → 缺陷一键提单（`bugs` 表与创建接口已有）。
- 日报归档表 `error_daily` + 跨 30 天趋势（要先定保留策略）。
- 阈值提醒（现在没有通知通道，需单独设计）。
- 按项目/版本看报错：把项目/版本下拉接回来。

---

## 五、原型

- 文件：`docs/error-board/prototype.html`（单文件、无外部依赖，浏览器直接打开）。
- 结构：统计报表页 → 顶部日期/项目/版本/统计 + 数据窗口提示 → 子 Tab（汇总 / 报错看板）。原型为方便评审默认停在「报错看板」，页内有标注"真实产品默认停在汇总"。
- 能点：子 Tab 切换（汇总显示 10 张占位卡并恢复项目/版本，看板隐藏它们）、快捷时间回写顶部日期、工位/包名/类型/**级别**/**来源**/关键字、双视图、行展开、会话跳转提示、未关联工位、**未采集工位**、空态与放宽按钮。
- **真实口径**：页面结构、子 Tab 与 URL 规则、筛选维度与默认值（E 及以上 + 仅应用）、KPI 定义、趋势分桶、类型判定（指纹前缀）、来源判定规则（TAG 白名单 + FATAL 的 `Process:`）、未采集判定（有会话无采集）、30 天窗口与 `min` 限制、列表字段、下钻路径、深链格式、空态文案。
- **占位**：全部报错数据为脚本生成（6 工位 / 4 包名 / 近 7 天）；工位名、包名、异常消息为示例；「汇总」10 张卡是静态占位；「查询」只做前端重算；导出与会话跳转只弹提示；未采集工位（工位 05）是特意造的数据。

---

## 六、验收标准（MVP）

| # | 检查项 |
| --- | --- |
| 1 | 侧边栏仍是 8 项，没有新增「报错看板」；进入统计报表默认「汇总」 |
| 2 | 停在汇总时，网络面板**没有** `/api/test/errors/*` 请求；切到看板才发，切回不重复发 |
| 3 | 默认口径 = E 及以上 + 仅应用：KPI、趋势、排行、明细四处合计一致 |
| 4 | W 级：默认不出现；切「仅 W」能看到且 KPI 有明确标注；切回后总数回到原值 |
| 5 | 系统噪声：默认不出现；切「仅系统」能看到 ActivityManager / lowmemorykiller 等行 |
| 6 | `origin` 回填后 `SELECT COUNT(*) FROM errors WHERE origin=''` 为 0 |
| 7 | 测试员账号登录后能看到所有工位的数据（接口未按 `person_id` 过滤） |
| 8 | 有执行但没开采集的工位显示「未采集」，不是 0；点它有"如何开启采集"与"看执行记录" |
| 9 | 日期不能选 30 天以前；「近 30 天」= 今天-29 ~ 今天；页头有窗口提示 |
| 10 | URL 带更早日期时起始日被夹到窗口起点并提示，不静默返回空 |
| 11 | 视图 B 某行报错数 = 切到视图 A 并带上该工位+包名后的合计 |
| 12 | 点指纹行出现会话列表，点会话跳到监控台并定位 |
| 13 | 空态分两种：有采集没报错（0）、没采集（未采集），文案不同 |
| 14 | 刷新 `#stats-errors?station=1&level=w&origin=sys` 后筛选状态完整还原 |
| 15 | 近 30 天数据接口 500 ms 内（本地库、万级行） |

---

## 七、还要开发确认的点（不是产品口径）

1. `origin` 判定放服务端（方案 A，不用发采集端）还是采集端（方案 B，按 pid 更准）——产品上两者都对，取 A 可先上线，B 后续替换。
2. `sessions.err_capture` 的判定依据：`device in --run-logcat-devices` 是否足够？（若一台设备临时从参数里移除，历史会话仍按写入时的值算，不受影响。）
3. 回填脚本的排期与是否需要跑一次 `VACUUM`（`errors` 加了列，老库体积会涨）。
4. 监控台报错 Tab 是否要在同一迭代里也显示"不含 W / 不含系统"的标注，避免两处口径被反复追问。

# 报错看板（工位 × 包名）· 产品方案与数据建议

- 日期：2026-12-16（v2，按"并入统计报表、不单独开页"的决策更新）
- 需求来源：报错目前只在「单次执行 / 单个会话」里可见，没人持续关注；需要按工位 + 包名长期看。
- 本文范围：只做产品方案、数据口径与接口建议，不改业务代码。可点原型见同目录 `prototype.html`。
- 交付形态：**报错看板作为「统计报表」页里的第二个子 Tab**，不新增页面、不新增导航项。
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

### 1.5 统计报表页现状（这次要并进去的地方）

| 项 | 现状 | 位置 |
| --- | --- | --- |
| 导航 | 侧边栏「统计报表」是 `button.tab[data-tab="stats"]`，带 `data-perm="view_board"` | `test.html:387-389` |
| 页面 | `<section class="sheet" id="sheet-stats">`：一行 `开始日期 / 结束日期 / 项目 / 版本 / 统计` 控件 + `<div class="kpi-grid" id="stat-cards">` + 口径说明 panel | `test.html:858-873` |
| 数据 | `loadStats()` 打 `/api/test/stats/summary?date_from&date_to&project_id&version_id`，日期为空 = 不限 | `test.js:4017-4048` |
| 卡片 | `kpiCard(label, value, extra, tone)` 渲染 10 张卡（执行数 / 通过 / 失败 / 阻塞 / 重复 / 暂缓 / 通过率 / 完成率 / 缺陷数 / 缺陷密度） | `test.js:4006-4048` |
| 样式 | 页面内私有 `.kpi-grid` / `.kpi-card`，与监控台的 `.kpis` / `.kpi` 不是一套 | `test.html:322-331` |
| 路由 | 只认 `location.hash` 的第一个值当 `data-tab`，`#stats` 落到统计报表 | `test.js:4346-4351` |

**这意味着**：报错看板不需要自己的页面壳、导航和权限判断，只需要在 `#sheet-stats` 里加一个子 Tab，并复用同一套 `kpi-grid / kpi-card` 视觉。

### 1.6 需不需要新增汇总表？——不需要（MVP 阶段）

- 体量：`errors` 写入前已经按指纹聚类，一次上报是"一批指纹"而不是"一行日志"。按每会话几十~几百行估，一天 50 次执行 ≈ 万级/月，量很小。
- 查询：所有聚合都是 `WHERE ts BETWEEN ? AND ?` + `GROUP BY`，一条索引 + 实时聚合就够，几万行毫秒级。
- 什么时候才需要汇总表：① 要保留超过 `--keep-days` 的日报（errors 会被删）；② 单表到百万行；③ 要多天环比且不许现算。那时再加 `error_daily(day, station_id, pkg, fingerprint, kind, count, sessions)`，在保留期清理**之前**归档。

---

## 二、产品方案

### 2.1 定位与入口

- 一句话：**盘点"哪台工位、哪个包，最近在报什么错"**；单次执行的细节仍然回监控台看。
- 入口：侧边栏「统计报表」→ 页内子 Tab「报错看板」。
  - 侧边导航**不新增条目**，保持现有 8 项不变。
  - 「统计报表」页内保留现有内容，作为第一个子 Tab「汇总」；新增第二个子 Tab「报错看板」。
  - 默认打开「汇总」——不改变现有用户习惯，也不让打开统计报表就多打一次聚合查询。
- 反向入口：监控台「报错」Tab 右上加「看这台工位的历史报错 →」，跳到已筛好的报错看板（URL 见 2.3）。

### 2.2 与现有统计报表的关系

| 维度 | 汇总（现有，不动） | 报错看板（新增） |
| --- | --- | --- |
| 回答的问题 | 这段时间做了多少、通过率多少、缺陷多少 | 哪台工位、哪个包在报什么错，趋势如何 |
| 数据源 | `runs` + `cases` + `bugs`（`stats_summary`） | `errors` + `sessions` + `runs` + `stations` |
| 时间 | 顶部「开始日期 / 结束日期」，空 = 不限 | **共用同一组日期**，不重复放第二组时间控件 |
| 项目 / 版本 | 参与筛选 | **不参与**（报错口径是工位 + 包名）→ 切到报错看板时这两个下拉隐藏 |
| KPI 样式 | `.kpi-grid` / `.kpi-card` | 同一套，保证一页内视觉一致 |
| 权限 | `data-perm="view_board"` | 复用同一个权限，不新增权限点 |
| 加载时机 | 点「统计」或首次进入 | 首次切到该子 Tab 时才请求；切回再切回不重复请求（除非筛选变了） |

一句话：**同一页、同一组时间、同一套卡片；项目/版本只服务汇总，报错看板只服务工位/包名。**

### 2.3 URL 与导航变化

现有 hash 路由只取第一个值（`test.js:4346-4351`），所以新增一个带后缀的 Tab key，解析时先映射到主 Tab，再选子 Tab：

| 场景 | URL | 行为 |
| --- | --- | --- |
| 现有统计报表 | `/test.html#stats` | 统计报表 · 汇总（行为不变） |
| 报错看板 | `/test.html#stats-errors` | 统计报表 · 报错看板（默认今天） |
| 带筛选深链 | `/test.html#stats-errors?station=1&pkg=com.yd.game.arena&from=2026-12-01&to=2026-12-16&kind=crash` | 打开即按参数筛好 |
| 监控台跳过来 | `/test.html#stats-errors?station=<工位ID>&pkg=<包名>&from=<当天>&to=<当天>` | 只带得出来的参数；没有工位就不带 `station` |
| 侧边栏「统计报表」 | `/test.html#stats` | 落到汇总，与现在一致 |

解析规则（实现要点）：
1. `const [tabKey, qs] = (location.hash || '').slice(1).split('?')`。
2. `tabKey === 'stats-errors'` → 激活主 Tab `stats` + 子 Tab `errors`；`tabKey === 'stats'` → 主 Tab `stats` + 子 Tab `summary`。
3. `qs` 用 `new URLSearchParams(qs)` 取 `station / pkg / from / to / kind / q`，写进筛选控件再发请求。
4. 切换子 Tab 时用 `history.replaceState` 把 hash 改成对应 key，刷新后停在同一子 Tab（不污染浏览器历史）。
5. 未知 key 维持现有回退（忽略，停在首页）。

### 2.4 原独立页方案需要调整的地方

| 项 | 原独立页方案（v1） | 现在（v2） |
| --- | --- | --- |
| 新增文件 | `server/static/errors.html` + `errors.js` | **不新增前端文件**：改 `test.html`（加子 Tab 与一个 pane）+ `test.js`（加切换与加载函数） |
| 静态注册 | `app.py` 的 `STATIC_FILES` / `_serve_static` 要加 `/errors.html` | **不需要**，只加 `/api/test/errors/*` 接口 |
| 导航 | 侧边栏加「报错看板」 | 侧边栏不变，页内子 Tab |
| 页面壳 | 自带 sidebar / 页头 / 连接状态 | 复用 `test.html` 的壳、账号、权限、Toast |
| 时间控件 | 页面自己一组起止日期 + 快捷按钮 | 时间**共用顶部日期**；快捷按钮（今天/昨天/近 7 天/近 30 天）写在报错看板筛选行，点了会回写顶部日期输入框，两边始终一致 |
| 项目 / 版本 | 未涉及 | 切到报错看板时隐藏（选择了也不生效，避免"看起来被筛了"） |
| KPI 视觉 | 监控台 `.kpis/.kpi` | 统计报表 `.kpi-grid/.kpi-card`，与汇总一致 |
| 权限 | 页面级判断 | 复用 `view_board`，不新增权限点 |
| 首屏加载 | 打开页面即加载 | 切到子 Tab 才加载（懒加载），避免统计报表页多一次聚合查询 |
| 深链 | `/errors.html?station=…` | `/test.html#stats-errors?station=…` |
| 监控台入口 | 跳 `/errors.html` | 跳 `/test.html#stats-errors?...` |
| 导出 | 页面级按钮 | 子 Tab 筛选行右侧的「导出 CSV」，只导当前筛选结果 |

### 2.5 布局（统计报表页内）

```
统计报表页头
┌ 页面控件行（现有）──────────────────────────────────────────────┐
│ 开始日期 [ ] 结束日期 [ ]  项目 [ ]  版本 [ ]  [统计]   meta      │
└──────────────────────────────────────────────────────────────┘
┌ 子 Tab（新增）────────────────────────────────────────────────┐
│  ［汇总］  ［报错看板］                                          │
└──────────────────────────────────────────────────────────────┘
汇总 pane（现有，不动）： 10 张 KPI 卡 + 口径说明

报错看板 pane：
┌ 筛选行 ───────────────────────────────────────────────────────┐
│ 快捷[今天|昨天|近7天|近30天] 工位[ ] 包名[ ] 类型[ ] 关键字[ ]  [查询][重置][导出] │
│ 次要说明：时间沿用上方日期；项目/版本对报错不生效（已隐藏）        │
└──────────────────────────────────────────────────────────────┘
┌ KPI 6 张：报错总数 / 崩溃 / ANR / 涉及会话 / 涉及工位 / 独立指纹 ┐
┌ 趋势（按天或按小时堆叠柱：崩溃 / ANR / 普通）────────────────────┐
┌ Top 指纹 │ Top 包名 │ Top 工位 ────────────────────────────────┐
┌ 明细：［按指纹］［按工位×包名］─────────────────────────────────┐
│ 点行展开：工位×包名分布 + 会话列表 → 监控台回放                  │
└──────────────────────────────────────────────────────────────┘
口径说明（折叠）
```

### 2.6 筛选条件

| 筛选 | 形态 | 默认 | 说明 |
| --- | --- | --- | --- |
| 时间 | **页面顶部**起止日期（含当天）+ 筛选行快捷按钮 | 今天 | 复用现有 `date_from` / `date_to` 口径（`testapi.py:1145-1157`）。快捷按钮读写同一对输入框。落桶用 `errors.ts`（采集端时钟）。 |
| 工位 | 下拉：全部 / 各工位 / **未关联工位** | 全部 | 未关联工位是可选筛选项，不是被过滤掉的数据。 |
| 包名 | 下拉：全部 / 各包名 / **未知包名** | 全部 | 选项来自 `SELECT pkg, COUNT(*) FROM errors GROUP BY pkg`。 |
| 类型 | 全部 / 崩溃 / ANR / 普通错误 | 全部 | 由指纹前缀判定。 |
| 关键字 | 文本框 | 空 | 匹配 TAG 与消息（LIKE，转义同 `list_results`）。 |
| 项目 / 版本 | 隐藏 | — | 不参与报错口径；将来"按版本看报错"走 `runs.version_id`，属于 v2。 |

### 2.7 核心指标口径

| 指标 | 定义 | 备注 |
| --- | --- | --- |
| 报错总数 | `SUM(count)`，剔除栈帧行 | 与监控台 `errTotal()` 同口径（`app.js:701-708`）。 |
| 崩溃数 | `fingerprint LIKE 'crash:%'` 的 `SUM(count)` | 含 `Fatal signal` 的 native 崩溃。 |
| ANR 数 | `fingerprint LIKE 'anr:%'` | 单独一列，ANR 和崩溃的定位人不同。 |
| 涉及会话数 | `COUNT(DISTINCT session_id)` | "有多少次执行被污染"。 |
| 涉及工位数 | `COUNT(DISTINCT station_id)`，排除 0 | 配合"未关联工位"角标。 |
| 独立指纹数 | `COUNT(DISTINCT fingerprint)` | "多少个不同问题"。 |
| 趋势桶 | 跨度 > 2 天按自然日；≤ 2 天按小时 | 与 `error_rate_series()` 的分桶写法一致（`storage.py:1508-1515`）。 |

不设"报错率"分母：各工位采集时长差异大，比值会误导；需要时再加"每会话平均报错数"。

### 2.8 列表字段

**视图 A · 按指纹**

| 列 | 内容 |
| --- | --- |
| 类型 | 崩溃 / ANR / 普通（红 / 橙 / 灰） |
| 级别 | E / W / F |
| TAG | logcat tag |
| 消息 | 指纹首条消息（截断，悬停看全文） |
| 次数 | `SUM(count)` |
| 涉及会话 | 该指纹出现在几次执行里 |
| 涉及工位 | 出现在几台工位上（只在 1 台 → 设备问题；多台都有 → 包问题） |
| 最近 | `MAX(ts)`，相对时间 |
| 证据 | 崩溃/ANR 有 `evidence` 的标记（`crashlogs/xxx.zip` 在采集机本地） |

**视图 B · 按工位×包名**（需求里的"按工位 + 包名汇总"）

| 列 | 内容 |
| --- | --- |
| 工位 | 未关联的显示「未关联工位」灰标 |
| 包名 | 未知的显示「未知包名」 |
| 报错数 / 崩溃数 / ANR 数 | 三个数字 |
| 会话数 | 该组合下有多少次执行 |
| 指纹数 | 有多少个不同问题 |
| Top 指纹 | 该组合里条数最多的一条（TAG + 消息摘要） |
| 最近 | 最后一次报错时间 |

### 2.9 下钻路径

1. 视图 B 点行 → 自动带上「该工位 + 该包名 + 当前时间」→ 视图 A 的指纹列表。
2. 视图 A 点行展开 → 上：该指纹在各工位×包名的分布；下：会话列表（会话 ID、工位、包名、首次/最近、条数）。
3. 会话 → 监控台该会话回放：`/?session=<sid>#session=<sid>`（现有深链）。
4. 该会话来自 run 时，再多一条「看这次执行的测试结果 →」跳 `#results` 并高亮该 run。

### 2.10 空数据 / 无工位关联的处理

| 场景 | 处理 |
| --- | --- |
| 整段时间完全没数据 | 看板 pane 内空态卡：说明"这段时间没有采集到报错"，列三个最可能原因（没开 logcat 采集 / Agent 离线 / 保留期已清理），给「放宽到近 7 天」按钮。**不要显示成 0 条 KPI 一片空白。** |
| 筛选后为空 | 列表内空态 + 「清除筛选」，KPI 保留真实 0，不整页清空。 |
| 会话没有 run（手动开会话 / Agent 自起） | 走设备→工位兜底；兜不到归「未关联工位」，Top 工位单列、筛选可选、明细灰标。**不能隐藏。** |
| 包名未知（老数据回填不到） | 归「未知包名」，同上单列。 |
| 工位改名/换设备 | 历史归属以 `runs.station_id` 为准；走设备兜底的数据会跟当前配置变。口径说明写清。 |
| 保留期裁剪 | 配了 `--keep-days N` 时，看板顶部提示"仅保留最近 N 天，更早数据已清理"。 |
| 汇总与看板口径不一致 | 两个 Tab 的 KPI 不互相校验（一个按执行、一个按报错），在口径面板里分开说明，避免被当成 bug。 |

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

写入点只有一处：`server/app.py:906-931` 的 `errors` 分支，那里已经在锁内拿到了 `st`（设备状态），`st.pkg` 就是当前包名，直接放进 `insert_errors()` 参数即可（`storage.py:1446-1470` 加一列）。**这是"包名筛选准不准"的关键，改这里比事后回填重要。**

不建议存 `station_id`：工位是配置，改名/换设备后快照会跟 `stations` 表打架；查询时 join 一次成本很低（工位表只有几十行）。

可选（P1，非 MVP）：`errors.origin TEXT`（`app`/`sys`），写入时按 `app.js:714-731` 同一套规则判定，之后"只看应用报错"才能在服务端过滤、才能进 KPI。现在这一步只在浏览器里做，**看板 MVP 不做这个筛选**，避免"前端过滤后 KPI 与总数不一致"。

### 3.2 接口（沿用 `/api/test/` 前缀与鉴权风格）

| 接口 | 用途 | 返回要点 |
| --- | --- | --- |
| `GET /api/test/errors/board?date_from&date_to&station_id&pkg&kind&q` | 看板首屏一次拿全 | `{scope, kpis, trend:{bucket, points[]}, top_fingerprints[], top_pkgs[], top_stations[], unmatched:{sessions, devices}, truncated}` |
| `GET /api/test/errors/groups?…&group_by=fingerprint\|station_pkg&page&page_size` | 明细分页 | `{rows[], total, page, page_size}` |
| `GET /api/test/errors/fingerprint?fp=…&…` | 指纹下钻 | `{fingerprint, kind, level, tag, message, stack, sessions:[{session_id, station_id, station_name, pkg, first_ts, last_ts, count, run_id}]}` |
| `GET /api/test/errors/pkgs?date_from&date_to` | 包名下拉选项 | `{pkgs:[{pkg, count}]}`（也可并进 board 的 scope） |

- 参数名与统计报表保持一致：`date_from` / `date_to`（`testapi.py:1145-1157`），日期非法 400 `date_invalid`。
- 权限：复用 `view_board`；`tester` 是否只看自己执行产生的报错，与 `results` 的 `_scope_query` 口径保持一致（**待确认**，见第七节）。
- 跨度上限：单次建议 ≤ 90 天，超出 400 或截断并在 `truncated` 说明。
- **不新增静态路由**：前端就是 `test.html` / `test.js` 两个现有文件，`app.py` 只多三条 `/api/test/errors/*`。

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

聚合列示例（类型不查表、不加字段）：

```sql
SELECT e.fingerprint,
       SUM(e.count)                                     AS n,
       COUNT(DISTINCT e.session_id)                     AS sessions,
       COUNT(DISTINCT COALESCE(r.station_id, st.id, 0)) AS stations,
       MIN(e.ts) AS first_ts, MAX(e.ts) AS last_ts,
       CASE WHEN e.fingerprint LIKE 'crash:%' THEN 'crash'
            WHEN e.fingerprint LIKE 'anr:%'   THEN 'anr'
            WHEN e.fingerprint LIKE 'exc:%'   THEN 'exc'
            ELSE 'line' END                             AS kind
FROM errors e LEFT JOIN sessions s ON s.id=e.session_id
     LEFT JOIN runs r ON r.id=s.case_run_id
     LEFT JOIN stations st ON st.device=e.device
WHERE e.ts >= ? AND e.ts < ?
GROUP BY e.fingerprint
ORDER BY n DESC LIMIT 200
```

### 3.4 性能考虑

1. **时间必须先收窄**：所有查询带 `ts` 区间走 `idx_errors_ts`；没有这个索引，跨会话按天查一定全表扫（现有 `(session_id, ts)` 用不上）。
2. **懒加载**：只有切到「报错看板」子 Tab 才请求，打开统计报表不额外打查询。
3. **聚合限制返回量**：Top 榜 `LIMIT 10`，明细 `page_size` 默认 50 / 上限 200，指纹明细里的会话列表 `LIMIT 50`。
4. **不要 SELECT `stack`**：单行可到 4000 字符，列表接口一律不带，只在下钻单条时取。
5. **趋势分桶在 SQL 里做**（`CAST(ts/? AS INTEGER)*?`），不要把明细捞回 Python 再算。
6. **`truncated` 标记**：聚合超上限时前端要说"只显示前 N"。
7. **保留期联动**：`--keep-days` 设了值时页头显示保留窗口。

---

## 四、MVP 与后续

### MVP（v1，只读，不改采集端）

1. 数据层：`errors` 加 `pkg`、回填、两个索引；`insert_errors()` 写入当时包名。
2. 接口：`errors/board`、`errors/groups`、`errors/fingerprint`（+ `errors/pkgs` 可选）。
3. 前端（两个现有文件，不新增页面）：
   - `test.html`：`#sheet-stats` 内加子 Tab 条（汇总 / 报错看板），现有内容包进「汇总」pane；新增「报错看板」pane：筛选行、6 张 `kpi-card`、趋势、Top 三栏、明细双视图、口径说明。
   - `test.js`：子 Tab 切换 + hash 解析（`#stats-errors` 与查询参数）+ `loadErrorBoard()`（懒加载、缓存 scope）+ 筛选控件事件 + 下钻渲染。
   - 切到报错看板时隐藏项目/版本下拉，切回恢复。
4. 监控台「报错」Tab 加「看这台工位的历史报错 →」，跳 `#stats-errors?station=…&pkg=…&from=…&to=…`。
5. 口径说明面板（含保留期提示、与汇总口径不同的说明）。

### 后续（v2+，按需）

- `errors.origin` 落库 + 「只看应用报错」默认开。
- 新指纹标记：与该包上一版本对比，新出现的打 `NEW`（`runs.version_id` 已有）。
- 报错 → 缺陷一键提单（`bugs` 表与创建接口已存在）。
- 日报归档表 `error_daily` + 保留期联动。
- 阈值提醒（现在没有通知通道，需单独设计）。
- 按项目/版本看报错：报错经 `runs.version_id` 关联版本后，把项目/版本下拉接回来。

---

## 五、原型

- 文件：`docs/error-board/prototype.html`（单文件，无外部依赖，浏览器直接打开）。
- 已按新方案改成「统计报表」页：顶部日期/项目/版本 + 子 Tab（汇总 / 报错看板），默认停在「报错看板」方便评审；「汇总」pane 里放的是现有 10 张卡的占位复刻，用来说明"不动原来的东西"。
- 能点的：子 Tab 切换（切到汇总会隐藏报错看板、显示项目/版本；切回报错看板它们再次隐藏）、快捷时间（会回写顶部日期）、工位/包名/类型/关键字筛选、两个明细视图、点行展开、点会话弹跳转、空态与"未关联工位"分支。
- **真实口径**（照代码来，开发可直接落地）：页面结构、子 Tab 与 URL 规则、筛选维度、KPI 定义、趋势分桶、类型判定（`crash:/anr:/exc:/line:` 前缀）、列表字段、下钻路径、`/?session=…#session=` 深链、空态文案、未关联工位/未知包名处理、与汇总共用日期。
- **占位**：全部数据为脚本生成的模拟数据（6 工位 / 4 包名 / 近 7 天）；工位名、包名、异常消息为示例；「查询」只是前端重算；「汇总」pane 的 10 张卡是静态占位数字；会话跳转只弹提示。页内和侧边栏都标了「原型 · 数据为模拟」。

---

## 六、验收标准（MVP）

| # | 检查项 |
| --- | --- |
| 1 | 侧边栏仍是 8 项，没有新增「报错看板」；从「统计报表」进入默认停在「汇总」 |
| 2 | 打开统计报表（停在汇总）时，网络面板里**没有** `/api/test/errors/*` 请求 |
| 3 | 切到「报错看板」才发请求；切回报错看板不重复请求（除非筛选变了） |
| 4 | 选"今天"，报错总数、崩溃数、ANR 数与逐条明细求和一致 |
| 5 | 时间切"近 7 天"，趋势变按天；切"今天"变按小时；顶部日期输入框与快捷按钮始终一致 |
| 6 | 选某工位后，明细所有行工位都等于该工位，涉及工位数变 1 |
| 7 | 包名筛选与该包名会话内的报错一致；中途换包的会话归属到实际报错的包 |
| 8 | 视图 B 某行报错数 = 切到视图 A 并带上该工位+包名后的合计 |
| 9 | 点指纹行出现会话列表，点会话跳到监控台并定位该会话 |
| 10 | 无数据时间段显示空态卡，不显示空白 KPI |
| 11 | 没有 run 的会话出现在「未关联工位」，不被隐藏，且可单独筛选 |
| 12 | 刷新 `#stats-errors?station=1&pkg=xxx` 后筛选状态保持；`#stats` 仍落到汇总 |
| 13 | 切到报错看板时项目/版本下拉隐藏，切回汇总恢复且值不丢 |
| 14 | 近 30 天数据接口 500 ms 内（本地库、万级行） |

---

## 七、待确认（需要用户拍板，我不自行假设）

1. **时间是否真的共用**：我按"共用顶部起止日期 + 快捷按钮回写"设计。如果你希望报错看板有独立的默认范围（比如永远默认近 7 天），就需要在接口层加默认值——会影响两个 Tab 的联动预期。
2. **谁看什么**：tester 只能看自己执行的报错，还是全车间都能看？（影响接口权限与 KPI）
3. **W 级日志算不算"报错"**：现在监控台把 `E` 及以上和关键词命中计为报错；看板默认是否收录 W？
4. **系统噪声要不要默认隐藏**：AndroidRuntime / ActivityManager / lowmemorykiller 这类会污染排名。默认隐藏需要先落 `origin` 字段（MVP 之外）。
5. **采集覆盖**：没开 `--run-logcat-devices` 的工位，看板显示"0 报错"还是"未采集"？建议标"未采集"，否则 0 会被误读成很干净。
6. **保留期**：生产上要不要配 `--keep-days`？设多少天？看板要据此显示窗口提示。

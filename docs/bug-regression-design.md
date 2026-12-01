# 缺陷回归任务设计方案（v0.1，仅设计，未实现）

> 目标：执行端「记录页」能看到我提过的 bug；「任务」里能收到 bug 回归任务；服务端能分配回归。
> 本文只做方案与取舍，不含代码改动。现状描述均来自当前仓库（2026-11-27）。

---

## 一、现状盘点

### 1.1 缺陷数据

`server/storage.py`（`SCHEMA`，L312-L344）：

```
bugs(id, bug_no, title, description, severity, state, source,
     run_id, case_id, version_id, project_id,
     case_no_snapshot, case_title_snapshot, module_snapshot,
     reporter_person_id, assignee_person_id, client_uid, resolution,
     probability, probability_detail, environment,
     created_at, updated_at)
```

- `source`：`manual`（网页新建）/ `run`（执行结单时提交）。
- `run_id`：来源执行的 run id（手工建时为空）。
- `case_id` / `version_id` / `project_id`：**来源快照**，用于筛选与统计，不是外键级联。
- `case_no_snapshot / case_title_snapshot / module_snapshot`：用例改名/删除后仍能显示原貌。
- `assignee_person_id`：缺陷处理人（开发/负责人），**不是**回归执行人。
- `deleted_at`：软删除，列表默认过滤。

`bug_events(id, bug_id, from_state, to_state, actor_person_id, comment, created_at)`（L345-L354）：只有状态流转与评论，**没有 run 关联，也没有事件类型字段**。

### 1.2 状态机（testapi.py `_bug_state`，L713-L720）

```
pending ──confirm──> confirmed ──> fixing ──> verifying ──> closed
   │                    │            │           │
   └──reject──> rejected └─reject─> rejected    └─fail─> fixing
closed ─> confirmed（重开）；rejected ─> pending（恢复）
```

关键点：**`verifying`（待验证）已经是"等待回归"的语义位**，当前只是缺"派给谁"和"怎么执行"。

### 1.3 执行分配

`assignments(id, case_id, person_id, assigned_at, due_at, state, version_id, station_id)`（storage L170-L178）。

- `state`：`0` 待做 / `1` 进行中（当用户回写时置位）/ `2` 取消（保留审计）。
- 互斥（`create_assignments`，L2603-L2679）：
  - 同一 `version_id + case_id` 在同一时刻**只允许一个人持有 state=0**；他人再分配返回 `conflicts`（不写入）。
  - 同一人同工位重复分配 → `skipped`；
  - 同一人换工位 → 旧行置 `state=2`，返回 `moved`；
  - 旧行上有 running 的 run → 拒绝（`reason: running`）。
- 取消（`delete_assignment`）只置 `state=2`，不删行。
- **没有类型字段，也没有 bug 关联**，一行分配 = 一个用例。

`assignment_summary(version_id)`（L2438+）：按"本版启用用例集合"统计 `assigned / done / rate`，`state=0/1` 或有 run 的用例算已分配。**任何新类型的分配行若带 case_id 进入这张表，都会抬高已分配与完成率**——这是回归建模必须绕开的点。

### 1.4 任务下发口径（`_tasks`，testapi L2657-L2691）

```
GET /api/test/tasks?person_id=&station_id=
→ { person, todo:[assignment+case], running:[...], done_today, server_time }
```

- `todo` 只取 `state=0`，按 `case_id` 去重（换工位残留不重复）。
- 每条会补 `case`（`_run_case`：编号/标题/套件/模块/优先级）。
- 执行端「任务」页直接渲染这个数组，没有类型字段可区分。

### 1.5 执行端记录页现状

- 数据源：`Api.myRuns()` → `GET /api/test/results?person_id=&project_id=&version_id=`（`TaskActivity.kt` L59-L74、L605-L653）。
- 行字段（`_result_row`，testapi L2414-L2450）：`run_id / case{编号,标题,...} / person / station / device / status / bug_count / started_at / ended_at / duration_s / session / pkg / executor_version / recorder_version / attempts / is_latest / version_name`。
- 点开进 `RecordDetailActivity`：视频、历次、再测一次。
- **记录页只按"我执行的 run"组织，没有"我提的 bug"这个维度**；`Deficiencies.kt` 只有提交表单，没有列表/详情。

### 1.6 已结单 run 与 bug

- 结单 `POST /api/test/runs/<id>/result`：`fail` 必须带 `bugs[]`，逐条落库（`source='run'`，回填 run/case/version/项目/执行人快照）。
- 已结单 run 的 `samples / video / logs` 都保留（`pass/fail` 的 video_state=pending，日志按白名单保留）。
- 「再测一次」`POST /api/test/assignments/<id>/rerun` 会新建 run，绑定原 assignment。
- 结论：**回归完全可以复用 run/samples/录像/日志这套**，只需给 run 打上"回归"标记，避免污染用例统计。

---

## 二、设计要点与取舍

### 2.1 回归任务建模

**方案 A：`assignments` 加类型（推荐）**

新增列（`_ensure_column` 补，见 §2.8）：
```
assignments.kind     TEXT DEFAULT 'case'     -- 'case' | 'regression'
assignments.bug_id   INTEGER DEFAULT 0       -- kind='regression' 时必填
runs.kind            TEXT DEFAULT 'case'     -- 统计口径靠它分流
```

- 互斥规则落在应用层：`kind='regression' AND bug_id=? AND state IN (0,1)` 全表**最多一条**；重新分配时把旧行置 `state=2`（沿用 `moved` 语义）。
- 不改 `assignments` 主键/索引结构，不改 `assignment_summary` 的 SQL 之外的任何历史数据。
- `assignment_summary` 与「已分配/未分配」判断统一加 `a.kind='case'`，回归行天然不进入用例口径。
- `_tasks` 原样返回，但每条多一个 `kind`/`bug` 字段；执行端按 `kind` 渲染两种卡片。
- 复用点：工位绑定、due_at、取消审计、心跳里的"我有几个待办"、`rerun`。
- 代价：`assignments.case_id NOT NULL` 约束对"没有原用例的手工缺陷"不友好。处理：回归行统一写 `case_id = bug.case_id`（没有就写 0），**不新建表也不放宽约束**；0 值行一律被 `kind='case'` 过滤掉，不影响任何现有查询。

**方案 B：新表 `regression_tasks`**

- 优点：语义干净，字段自由（bug_id、执行人、站、状态、结论）。
- 缺点：任务下发、取消、改派、工位占用、`_tasks`、看板、统计都要**双写/双读**；两套生命周期一旦漂移就会出现"任务页少一条"这类难查的问题；还要额外处理"同一 bug 既有用例回归又有独立回归"。
- 结论：**不选 B**。除非以后回归需要完全不同的生命周期（如多轮次、多人并行、审批流），再迁移。

**统计影响（方案 A 下）**
| 指标 | 现状口径 | 回归行加入后 |
|---|---|---|
| 执行数 | `runs.status` 计数 | 回归 run 若 `runs.kind='regression'` 被 WHERE 排除 → 不变 |
| 通过率 | `pass/(pass+fail)` | 同上，不变 |
| 完成率 | `assignment_summary` | 加 `kind='case'` 后不变 |
| 缺陷数 | `bugs` 计数 | 不变 |
| 新增 | 回归通过率/回归待办数 | 新指标，单列 |

### 2.2 谁来回归

候选：

1. **原执行人**（`bug.run_id → runs.person_id`）：最了解复现路径，手里有当时的录像/日志。~~推荐默认值~~。
2. **缺陷提交人**（`reporter_person_id`）：通常就是原执行人，手工建缺陷时两者相同。
3. **缺陷处理人**（`assignee_person_id`，开发）：不应默认，开发不占测试工位。

**最终规则（甲方已拍板，以此为准）**：
- **默认回归人 = 缺陷提交人**（`reporter_person_id`），不是文档原先推荐的原执行人；提交人为空 → 400 `person_required`，必须显式指定。
- `admin/lead` 可以指派给任何人（含自己）与改派；`tester` **不能分配、不能自行领取**（403），只能执行派到自己名下的回归。
- 允许改派：改派必须显式带 `reassign:true`，新分配生效时旧行 `state=2`，历史保留；未带 `reassign` 且有 active 任务 → 409 `regression_exists`。
- 默认 `due_at` 为空（不强制期限）；需要时由分配人填。
- **工位不强制**：分配时未给 `station_id` 就按「缺陷来源 run 的工位 → 该人最近一条带工位的任务 → 0」兜底；仍兜不到存 `0`。下发时对回归任务放宽工位过滤（`station_id=0` 的回归也发给本人），避免像 BUG-000005 那样因工位为空而永远收不到。

### 2.3 回归任务与用例的关系

- **挂原用例，但不占用用例分配**：回归行 `case_id = 原用例`、`version_id = 原版本`，仅作展示/跳转/复用录像用；`kind='regression'` 使其不进入"该用例是否已分配"。
- 为什么不独立"回归执行"：回归要能打开**原用例步骤、原执行录像、原日志**，脱离 case 就得把这一堆都复制进任务，成本高且易漂移。
- 代价：同一用例在任务页可能同时出现"普通待办"和"回归待办"。用卡片角标「回归」+ 缺陷编号区分，不做合并。
- 对"已分配/未分配"：`assignment_summary` 只认 `kind='case'`，回归不影响；某用例原本没人做、只被派了回归，仍显示"未分配"——这是**正确**的，因为回归不等于首轮执行。
- 手工缺陷没有 case_id：回归行 `case_id=0`，任务卡只显示缺陷标题与环境。`_run_case(0)` 现在返回 `None`（`testapi.py` L1848-L1850），不会报 404，但执行端必须能容忍 `todo[].case` 为 `null`——这是 P1 的客户端契约之一。

### 2.4 回归结果回写

新增动作（建议独立路由，不复用 `result` 的全部语义）：
`POST /api/test/bugs/<id>/regression/result`

```
{ assignment_id, run_id?, result: 'pass'|'fail', comment? }
```

- `pass`：bug `verifying → closed`，`bug_events` 记一条 `event_type='regression'`，带 `run_id`、assignment_id、结论。
- `fail`：bug `verifying → fixing`；**不自动挂子缺陷**（甲方拍板），不通过原因写在 `comment` 里（`fail` 且 `comment` 为空 → 400 `comment_required`）。
- 同时允许**不建 run 的纯验证回归**：`run_id` 可省，`regression/result` 直接回写状态；若带 `run_id` 且该回归 run 还在跑，服务端按结论一并收尾（不撞「`fail` 必须带 `bugs[]`」的规则）。
- 不允许把 `regression/result` 用在非 `verifying` 状态 → 400 `bug_state_invalid`（实现比原稿的 409 更贴合现有错误码风格）。
- 是否需要专门的 `bug_events` 类型：**需要**。给 `bug_events` 增加 `event_type TEXT DEFAULT 'state'`（`state|regression`）与 `run_id TEXT DEFAULT ''`；否则"这条状态变化是不是回归导致的"无法追溯。老数据 `event_type='state'` 兼容。原稿里的 `comment` 事件类型本次不落列，只保留 `state`/`regression` 两值。
- 回归 run 本身仍可走现有 `runs/<id>/result`（`fail` 必须带 bug 的规则保留），`regression/result` 只负责"把结论写回缺陷"，两者用 `run_id` 关联，避免一套接口两种语义。

### 2.5 服务端 UI

- 缺陷详情页（`test.html` 的 `bug-modal`）：
  - 新增区块「回归」：当前回归人、工位、状态、最近一次回归 run（可跳结果页）、按钮「分配回归 / 改派 / 取消」。
  - 仅在 `state ∈ {verifying, fixing}` 时可分配；`closed/rejected/pending` 置灰并提示原因。
- **最终实现为独立 tab「回归任务」**（原因是缺陷列表筛选 `regression=...` 无法按负责人/项目/版本组合筛选任务本身）：状态（待回归/回归中/已取消）、负责人、项目、版本可筛选；缺陷列表另加「回归」筛选列与状态列。
- 权限：
  - 分配/改派/取消：`admin`、`lead` 任意；`tester` 不能分配（原稿「未分配时可领取给自己」被甲方否决）。
  - 执行结果回写：只有该回归任务的 `person_id` 本人（`admin` 可代操作）。
  - 查看：tester 可看自己提交/负责的缺陷，以及**指派给自己回归过**的缺陷；其余角色全量。

### 2.6 执行端

**记录页**：顶部加分段「执行记录 / 我提的 bug」（默认执行记录，保持现状）。
「我提的 bug」数据源：`GET /api/test/bugs/mine`，字段：
```
id, bug_no, title, state, severity, probability,
case{id,case_no,title}, version_name, run_id,
created_at, reporter{id,name}, is_mine: true,
regression{assigned_to_me, person_name, state:'none|todo|doing|passed|failed'}
```
- 列表项：`[状态标签] BUG-编号  标题` + `严重级 · 出现概率` + `来源用例 + 版本` + `提交时间`。
- 点进去：描述（含模板正文）、环境、具体次数、时间线（用 `bug_events`）、原执行入口（有 run 时跳 RecordDetail）、若分配给我则显示「去回归」。
- 排序：`verifying` 优先，其次按时间倒序；支持状态筛选。

**任务页**：`todo` 每条带 `kind`：
- `kind='case'` 维持现状；
- `kind='regression'` 卡片加红色「回归」角标，标题用 `BUG-编号 缺陷标题`，副标题「原用例：…（版本）」+ 环境摘要，按钮「开始回归」。
- `running` 列表同样带 `kind`，避免回归执行中被当成普通用例。
- 首页「今日完成」计数：回归 run 单列 `regression_done_today`，不混入执行数（与 §2.1 统计口径一致）。

### 2.7 接口清单

| 方法 | 路由 | 说明 | 权限 |
|---|---|---|---|
| GET | `/api/test/bugs?regression=` | 列表扩展：回归状态筛选（`unassigned/todo/doing/passed/failed`） | 登录即可 |
| GET | `/api/test/bugs/mine?state=&version_id=` | 我提交的 bug（`reporter_person_id=me`），包裹键固定 `bugs`，带 regression 摘要 | 登录即可 |
| GET | `/api/test/bugs/<id>/regression` | 当前回归任务（`task`，标识 `assignment_id`）与历史（`runs[]`、`history[]`） | 提交人/负责人/被指派回归人 |
| POST | `/api/test/bugs/<id>/regression` | 分配/改派回归 `{person_id?, station_id?, due_at?, reassign?}`；**默认提交人**；已有 active 且无 `reassign` → 409 | admin/lead；tester 403 |
| DELETE | `/api/test/assignments/<id>` | 取消（复用，`state=2`） | admin/lead |
| POST | `/api/test/assignments/<id>/rerun` | 复用建回归 run（`kind='regression'`，无需历史 run） | 任务执行人 |
| POST | `/api/test/bugs/<id>/regression/result` | 回写结论 `{assignment_id, run_id?, result, comment}` | 任务执行人/ admin/lead |
| GET | `/api/test/tasks?client_version=` | 响应每条加 `kind`、`bug_id`、`bug` 摘要、`regression` 字段；低版本过滤回归 | 现状 |
| GET | `/api/test/regressions?state=&person_id=&project_id=&version_id=` | 回归任务列表（服务端 UI） | 登录即可（tester 仅自己） |
| GET | `/api/test/results?kind=` | `kind` 默认 `case`，回归 run 默认不出现 | 现状 |

错误码（沿用现有风格）：
- `bug_state_invalid`（400）：bug 不在 `fixing/verifying`，或 `regression/result` 时不在 `verifying`；
- `regression_exists`（409）：该 bug 已有 active 回归任务且未带 `reassign`；
- `bug_not_found` / `assignment_not_found` / `subject_not_found`（404）；
- `person_required`（400）：缺陷无提交人时未指定回归人；
- `result_invalid` / `comment_required` / `run_not_regression` / `kind_invalid` / `regression_state_invalid`（400）；
- `forbidden`（403）：tester 分配/改派、tester 回写不属于自己的任务、tester 看无关缺陷。

### 2.8 迁移与兼容

- `SCHEMA` 里为新库补列：`assignments.kind/bug_id`、`runs.kind`、`bug_events.event_type/run_id`。**不新增 `bugs.parent_bug_id`**——甲方决定回归不通过不自动挂子缺陷，暂不需要该列；将来要做再补，避免空列。
- 老库走现有 `_ensure_column`（storage 启动时，与 `bugs.probability` 同一段模式），默认值保证历史行语义不变：`kind='case'`、`bug_id=0`、`event_type='state'`、`run_id=''`。
- 回填：**不做**。历史缺陷没有回归记录就是没有。
- 统计 SQL 只在 `assignment_summary` / `stats_summary` 增加 `kind` 过滤，不改数据。
- 前端兼容：`_tasks`、`_results` 都是**加字段**，新版忽略未知字段不受影响。
- 旧执行端：**已落地**——`_tasks` 读取 `client_version`，低于 `0.3.16` 不下发回归任务并返回 `regression_enabled:false`；`list_results` 默认 `kind='case'`，回归 run 不会抢占「最新一次」。

### 2.9 分期

| 期 | 交付物 | 依赖 |
|---|---|---|
| P1 模型与接口 | 迁移列、`POST bugs/<id>/regression`、`GET bugs/<id>/regression`、`regression/result`、`_tasks` 加 `kind`、自测 | 无 |
| P2 服务端 UI | 缺陷详情「分配回归」、回归筛选/看板、权限 | P1 |
| P3 执行端 | 记录页「我提的 bug」、任务页回归卡、回归结果提交 | P1（接口稳定后） |
| P4 统计与提醒 | 回归通过率、回归待办数、超期提醒 | P1-P3 |

---

## 三、甲方拍板结论（2026-11-27，已生效）

> 原「待拍板」清单已被甲方逐项确认，实现以本节为准。

| # | 决策点 | 甲方结论 |
|---|---|---|
| 1 | 默认回归人 | **缺陷提交人**（`reporter_person_id`），非原执行人；可改派 |
| 2 | 是否计入执行数/通过率/完成率 | **不计入**，回归单独统计（回归次数 / 回归通过率） |
| 3 | 是否允许并行回归 | **不允许**；同一 bug 同一时刻一条 active，改派把旧行 `state=2` |
| 4 | 回归不通过的处理 | **回「修复中」**，**不自动挂子缺陷**；原因写回归结果 `comment` |
| 5 | 回归通过是否自动关闭 | **是**，`verifying → closed`，`bug_events` 留痕 |
| 6 | 没有原用例的手工缺陷 | 允许，回归行 `case_id=0`，任务卡只显示缺陷信息 |
| 7 | 回归 run 是否采集 | 复用现有 run 链路（可选不建 run 的纯验证回归） |
| 8 | 谁能分配 | `admin/lead` 任意；`tester` **不能分配、不能自行领取** |
| 9 | 执行端「我提的 bug」范围 | 只看自己提交的，带状态/版本筛选 |
| 10 | 记录页是否显示别人提的 bug | **否** |
| 11 | 超期 | `due_at` 选填，仅看板标红，不阻断 |
| 12 | 旧版执行端兼容 | 服务端按 `client_version < 0.3.16` 过滤回归任务 |


---

## 四、风险与未决

- `assignments.case_id NOT NULL` 与"无用例回归"的冲突：当前用 `case_id=0` 规避；若后续允许"只回归不建 run"，需再评估是否放宽约束。
- `_run_case(0)` 返回 `None`：服务端安全，但执行端「任务」页当前把 `case` 当必有对象解析，P1 需同步改客户端容错（设计层要求，本轮不改代码）。
- 回归 run 若复用 `runs` 表，`_results` 默认 `latest=1` 会让回归 run 覆盖同一用例的"最新一次执行"；因此 `list_results` 需要默认排除 `kind='regression'`，仅在回归视图里查。**这是 P1 必须处理的隐藏影响。**
- 缺陷详情页当前一次性返回 `run_view`；回归历史可能有多条 run，需要分页或只返回最近 N 条。

---

## 五、验收口径（供后续实现对照）

- 分配一条回归后：缺陷详情显示回归人；执行端该人任务页出现「回归」卡；用例的"已分配/完成率"不变。
- 回归 `pass`：缺陷变「已关闭」，`bug_events` 有一条 `event_type='regression'` 且带 `run_id`。
- 回归 `fail`：缺陷回「修复中」，**不自动挂子缺陷**（甲方决定），不通过原因写在 `bug_events.comment` 里；原 bug 的 `resolution` 不被覆盖。
- 记录页「我提的 bug」条数与 `GET /api/test/bugs/mine` 一致（包裹键 `bugs`），点开能看到环境/概率/时间线。
- 统计页执行数、通过率与改造前同版本数据一致（回归 run 不进入）。

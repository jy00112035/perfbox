# PerfBox 双功能产品方案：飞书用例导入 / 每日同步 + 缺陷描述审计 / 预期依据

> 状态：产品方案 + 静态原型，不含后端代码改动，不提交代码。
> 配套原型：`prototype.html`（同目录，纯静态单文件，双击即可打开）。
> 代码核对基线：本工作区 `270a683`（分支 `trae/agent-c36272675964994c`）。任务描述里的 Gitee 分支 `public-https` / HEAD `d88caae` 在当前工作区不存在（`git cat-file` 报 Not a valid object name，`origin` 指向 `github.com/jy00112035/perfbox.git`，只有 `main`）。下文所有「现有字段」结论都来自 `270a683` 的真实代码；如果 `public-https` 上另有 AI 模块，需要拿到该分支后按实际接口再对齐一次。

---

## 0. 一页结论

### 0.1 两个功能各自解决什么

| 功能 | 解决的问题 | 关键机制 | 不做什么 |
| --- | --- | --- | --- |
| 飞书用例导入与每日同步 | 用例在飞书表里持续被「豆包改 + 人工复核」，PerfBox 里没有同步机制，只能手工导 Excel，且导入只进基线 | 以 `全局编号` 为稳定键，每天读 Hermes 导出的 JSON，按 P（复核状态）决定是否应用内容；先预览确认再落库；只改当前版本，基线不动；每次变更留 revision | 不直连飞书 HTTP、不写回飞书、不自动改基线、不自动应用待复核内容 |
| Bug 描述审计 + 预期依据 | 缺陷描述质量参差，复现步骤/预期/证据缺失，送客户前没人把关；预期结果在策划案里有没有依据说不清 | 建单/改单后异步审计，给出「通过/建议补充/不合格/未审计」+ 分数 + 问题点 + 改写建议 + 策划案引用；不合格/未审计/依据待确认的缺陷拦住「导出送客户」 | 不自动改缺陷内容、不自动关闭缺陷、不替代审核人拍板、不做模型训练 |

### 0.2 必须先说清的三个代码事实（与需求假设不一致）

| # | 需求里的说法 | 代码里的实际情况 | 本方案的处理 |
| --- | --- | --- | --- |
| 1 | 「复用现有 DeepSeek/OpenAI 兼容客户端和 AI 设置」 | **当前仓库没有任何 AI 客户端、AI 设置页、审计表或审计字段**。全仓检索 `deepseek / chat\/completions / api_key / 审计` 无业务实现；只有 `app_meta` 这个通用 KV 表（`server/storage.py:325-329`、`574-587`）。历史方案 `version-case-ai-selection-plan.md` 提过 OpenAI 兼容调用，但那是文档，不是代码 | 方案按「新增最小 AI 调用封装 + 复用 `app_meta` 存配置」写，接口按 OpenAI 兼容 `/chat/completions` 设计；如果 `public-https` 上已有客户端，替换成它的函数即可，上层流程不变。见 §3.11 和 §5 待确认 |
| 2 | 「导出送客户」 | 现有代码没有「送客户」这个概念，只有 `GET /api/test/bugs/export`（缺陷 Excel，`server/testapi.py:685-748`，路由 `5081-5082`）和 `GET /api/test/results/export`（执行结果 Excel，`3151+`）。两者都无任何质量门槛 | 把缺陷导出当作「送客户」入口加闸；执行结果导出不在本次范围（见 §3.6、§5）。加闸会改变 tester 现在能直接导出的行为，需要确认 |
| 3 | Bug 有「复现步骤 / 预期 / 实际 / 截图」 | `bugs` 只有 `title` 和一个 8000 字的 `description`（`server/storage.py:332-357`），没有结构化步骤、预期、实际字段；附件只有 run 的录像和日志，**没有截图字段**。`environment` 是拼出来的文本（工位/设备/包名/版本/执行端/录制端），没有机型和系统版本（`server/testapi.py:625-650`） | 审计按「描述文本 + 关联用例 expected/requirement_ref + run 证据」做，能判「有没有写」，不能保证「写得对」；「截图」这一项按当前模型不存在，只能要求录像/日志。是否新增结构化字段见 §5 |

### 0.3 方案边界

- 本次只产出 `plan.md` 和 `prototype.html`，不改 `server/`、`apps/`、`agent/` 任何代码，不提交。
- 所有新增表/字段/接口都是建议，需开发评估后落地；文中标注了「复用现有」还是「必须新建」。
- 不假设任何不存在的字段；凡是当前模型补不出来的（截图、机型、策划案链接），一律写进「待确认依赖」。
- 数据模型优先复用现有 `cases / project_versions / version_pull_items / version_case_changes / bugs / bug_events`，新增部分只做「最小必要」。

---

## 1. 代码核对结论（方案的事实基础）

### 1.1 `cases`：用例主表

`server/storage.py:155-182`，25 列：

| 字段 | 类型/默认 | 含义 | 本方案用途 |
| --- | --- | --- | --- |
| `id` | INTEGER PK | 用例行 ID | 执行记录、任务、缺陷都引用它 |
| `suite` | TEXT | 套件，导入时取一级模块 | 飞书「线别」写入 |
| `title` | TEXT NOT NULL | 用例标题 | 飞书「用例标题」 |
| `precondition` | TEXT | 前置条件 | 飞书「前置条件」 |
| `steps` | TEXT NOT NULL | **JSON 数组字符串**，不是纯文本 | 飞书「测试步骤」按行拆成数组 |
| `expected` | TEXT NOT NULL | 预期结果（纯文本，可多行） | 飞书「预期结果」 |
| `priority` | INTEGER 默认 2 | 只允许 1/2/3 | 飞书 P0-P3 需映射，原文另存 |
| `enabled` | INTEGER 默认 1 | 软删除位 | 同步删除时置 0 或走 drop |
| `created_at / updated_at` | REAL | 时间戳 | revision 需另建，不能只靠它 |
| `project_id / version_id` | INTEGER | 归属项目/版本；基线行 `version_id=基线版本 ID` | 同步只写目标版本 |
| `case_no` | TEXT | 用例编号；唯一索引是 `(version_id, case_no)`，基线行与版本副本因 `version_id` 不同可以同号；`_case_no_taken()` 只校验基线行（`server/storage.py:384-385`、`2268-2282`） | 飞书「全局编号」写入 |
| `owner_kind` | TEXT 默认 `baseline` | `baseline` / `version` | 版本副本判断 |
| `baseline_case_id` | INTEGER | 版本副本指向的基线行 | 版本副本溯源 |
| `case_type / case_type_raw` | TEXT | `func/perf/other` + 原文 | 飞书无此列，需定口径 |
| `module_l1/l2/l3` | TEXT | 三级模块 | 线别 / 所属模块 / 子功能 |
| `test_item / design_method / coverage / body_action / test_data` | TEXT | Excel 模板字段 | 飞书无对应列，空着或按映射 |
| `overlap_refs` | TEXT | 备注（重叠通用用例编号） | **语义与飞书「备注（假设/待确认）」不同，不能直接复用** |
| `requirement_ref` | TEXT | 关联需求出处 | 飞书「追溯需求点」 |

**没有的东西（不能假设存在）**：来源系统、外部稳定键、原编号、复核状态/建议、优先级原文、数值标注、内容哈希、revision 号、最后修改人。

### 1.2 项目/版本：基线 + 版本差异模型

- `projects`：`id/name/code/active/note/created_at`，名称唯一（`server/storage.py:253-261`）。
- `project_versions`：`kind` 为 `baseline` 或 `release`；每个项目只允许一个 `baseline`（部分唯一索引，`server/storage.py:277-278`）；`source_version_id`、`baseline_cutoff`、`state=active/archived`。
- 新建项目会自动建「基线」+「v1.0」（`server/storage.py:739-770`，常量 `DEFAULT_BASELINE="基线"`、`FIRST_VERSION="v1.0"`）。
- `version_pull_items(version_id, baseline_case_id)`：版本从基线拉了哪些用例。
- `version_case_changes`：`op=add/modify/drop` + `case_id` + `changed_fields`（**只有字段名，没有旧值/新值、没有操作人、没有时间线**，`server/storage.py:290-303`）。
- 现有编辑语义（`server/storage.py:2369-2450`）：
  - 在基线视图编辑 → 直接改基线行，所有继承该行的版本立刻看到；
  - 在版本视图编辑基线行 → **新建一条版本副本**（`owner_kind='version'`、`baseline_case_id=基线行`），基线不动；
  - 再编辑版本副本 → 改副本，`changed_fields` 取并集。
- 现有 Excel 导入（`server/caseimport.py:501-584`、`server/testapi.py:2008-2047`）**只写基线**，并且先 dry-run 出 digest，确认时校验 digest，整批单事务、失败整体回滚（`server/storage.py:2301-2350`）。

> 结论：现有模型天然支持「基线不动、版本副本承载变化」。每日同步应复用「版本副本」这条路，而不是直接改基线。但 `version_case_changes` 不足以承担「用例变更历史」，需要新增 `case_revisions`。

### 1.3 `bugs` / `bug_events`

`server/storage.py:332-376`：

| 字段 | 说明 |
| --- | --- |
| `bug_no` | 自动编号，唯一（非空时） |
| `title` | 标题，必填 |
| `description` | 问题描述，最长 8000 字，**复现步骤/预期/实际都混在这里** |
| `severity` | `blocker/critical/major/minor/trivial` |
| `state` | `pending/confirmed/fixing/verifying/closed/rejected`，状态机在 `server/testapi.py:884-915` |
| `source` | `manual` 或 `run`（执行失败自动建单） |
| `run_id / case_id` | 关联执行与用例 |
| `version_id / project_id` | 归属 |
| `case_no_snapshot / case_title_snapshot / module_snapshot` | 建单时的用例快照 |
| `reporter_person_id / assignee_person_id` | 人 |
| `probability / probability_detail` | 出现概率枚举 + 具体次数 |
| `environment` | 测试环境文本（500 字） |
| `resolution` | 处理说明 |
| `created_at / updated_at / closed_at / deleted_at` | 时间 |

`bug_events`：`from_state/to_state/actor_person_id/comment/created_at/event_type/run_id`，已承担流转记录（`event_type='state'` 等）。**可以复用来展示审计人工操作留痕**。

执行失败自动建单的真实路径：`POST /api/test/runs/{id}/result` → `server/testapi.py:2665-2695` 要求 fail 至少带一条缺陷 → `finish_run_with_bugs()`（`server/storage.py:3051-3130`）在一个事务里插入 `source='run'` 的缺陷。**目前没有任何异步任务/队列**，审计要新增。

### 1.4 现有导入（Excel/CSV）能复用与不能复用的部分

`server/caseimport.py`：

- 16 个规范列 `FIELDS`（`21-25`），表头别名词典、`_find_header()`、合并单元格警告、`_parse_priority()`、`_split_steps()`、digest、预览计划都现成。
- 但规范列是「用例编号/一级模块/二级模块/三级模块/用例名称/优先级/测试项/设计方法/覆盖点/体感动作与站位/前置条件/测试数据/测试步骤/预期结果/备注（重叠通用用例编号）/关联需求出处」，**与飞书的 17 列只有一部分同名**。
- `备注（假设/待确认）` 会被别名匹配到 `overlap_refs`（`server/caseimport.py:54-56`），语义错误；`线别/所属模块/子功能/原编号/数值标注/执行状态/执行方式/复核状态/复核建议` 都没有对应。
- `MAX_IMPORT=5MB`（`server/testapi.py:87`），562 行 JSON 远小于上限。

> 结论：**不要直接套用 `caseimport.py` 的 16 列表头映射**。新增独立的飞书解析/映射模块，复用其通用工具函数（优先级解析、步骤拆分、digest、xlsxout）即可。

### 1.5 导出送客户现状

- 缺陷导出：`GET /api/test/bugs/export` → `_export_bugs()`（`server/testapi.py:685-748`），复用列表筛选，最多 10000 条，生成 21 列 xlsx；**没有任何质量校验，也没有「客户/内部」参数**。
- 执行结果导出：`GET /api/test/results/export`（`server/testapi.py:3151+`），独立功能。
- 权限：tester 的 GET 白名单里包含 `bugs/export`（`server/testapi.py:4909-4913`），也就是说 tester 现在可以导出缺陷。

> 结论：加闸只有两个落点——导出接口本身（权威、绕不过）和前端按钮（提示前置）。方案选「接口硬拦 + 前端预检」，不依赖前端。

### 1.6 权限模型

`server/testapi.py:4464-4482` 与 `4928-4948`：

| 角色 | 能力 |
| --- | --- |
| `admin` | 全部；项目/版本/工位/账号管理 |
| `lead` | 用例管理、任务分配、看板、缺陷状态；不能改人员/工位/项目/版本 |
| `tester` | 只读白名单 + 执行任务 + 提交缺陷/结果；不能进用例管理、不能建项目/版本 |

前端权限位来自 `/api/test/bootstrap` 的 `permissions`；后端以 `_permission_problem()` 为准。新功能的权限要同时加这两处，不能只藏按钮。

### 1.7 AI 现状

- 没有 AI 客户端、没有 `api_key` 配置、没有出网调用、没有审计表。
- 有 `app_meta(key, value, updated_at)` 通用 KV，可存非敏感配置；密钥不建议明文存库（见 §3.11）。
- `deploy/docker-compose.yml:10-22` 已设置 `TZ=Asia/Shanghai`、`PERFBOX_DB/ARTIFACTS/LOGS/APKS`，挂载 `./data:/data`；**没有 AI 相关环境变量，也没有 exports 目录变量**。

### 1.8 代码改动点清单（供开发评估，不在本次实施）

| 文件 | 改动 |
| --- | --- |
| `server/storage.py` | `SCHEMA` 增表；`MIGRATIONS` 给 `cases/bugs` 补列；`POST_MIGRATION_INDEXES` 增索引；新增同步/审计读写方法 |
| 新增 `server/feishu_sync.py` | JSON 读取、表头识别、17 列映射、校验、diff、批次计划、快照归档 |
| 新增 `server/bugaudit.py` | 审计 prompt、OpenAI 兼容调用、策划案检索、结果落库、导出闸函数 |
| `server/testapi.py` | 新路由与 handler；`_export_bugs` 加闸；`_create_bug/_update_bug/_run_result` 投递审计任务；`_role_permissions` 增权限位 |
| `server/app.py` | 启动/停止后台线程（每日扫描 + 审计 worker）；优雅退出 |
| `server/static/test.html` / `test.js` / `style.css` | 用例页入口、导入向导、同步差异页、变更历史、缺陷审计列/抽屉/拦截/覆盖弹窗 |
| `deploy/docker-compose.yml` | 可选：`PERFBOX_FEISHU_DIR=/data/exports/feishu`、`PERFBOX_AI_*` 环境变量；目录已由 `./data:/data` 覆盖，不需要新卷 |
| `agent/`、`apps/` | **不改** |

---

## 2. 功能一：飞书用例导入与每日同步

### 2.1 目标与非目标

**目标**

1. 第一次导入把「百变贪吃蛇-测试用例 V2.4」562 条有效用例建成新项目的基线，并让当前版本（默认 v1.0）可见、可分配、可执行。
2. 以后每天读取 Hermes 导出的 JSON，按 `全局编号` 算出新增/修改/删除，**先给差异，人确认后才落库**。
3. 修改是否应用由 P（复核状态）决定，P/Q 状态和复核建议在 PerfBox 里可见。
4. 只改当前版本；基线内容一个字节都不动；每次应用留 revision，旧内容和执行记录都在。
5. 每次同步都留批次和原始文件快照，任何一条变更都能回答「哪一天、哪个文件、从什么改成什么、谁确认的」。

**非目标**

- 不直连飞书开放平台，不调用 Hermes 端口，不做写回（P/Q 仍在飞书里维护）。
- 不做「自动应用」：即使 P=已采纳，也要人点确认。
- 不改基线，不改历史版本，不改已完成的执行记录。
- 不识别图片/附件内容；不处理多 sheet（V2.4 只有 1 个 sheet）。
- 不做飞书表结构可视化编辑。

### 2.2 角色与场景

| 角色 | 能做什么 |
| --- | --- |
| 管理员 `admin` | 配置数据源（目录/项目/版本/计划）、首次导入建项目、扫描、应用、忽略批次 |
| 测试负责人 `lead` | 查看同步差异、勾选/取消、确认应用到当前版本、查看变更历史 |
| 测试员 `tester` | 只读查看用例的复核状态和变更历史；不能导入/应用 |

**场景 A：首次接入（一次性）**

管理员在「用例管理 → 飞书导入」里选来源文件，向导校验表头 17 列、显示 563 行/562 条数据、列出错误行；选择「新建项目」填项目名（百变贪吃蛇）、版本名（默认 v1.0）、用例类型口径；确认后：建项目（自动生成基线 + v1.0）→ 562 条写入基线 → 全部拉入 v1.0 → 每条写 r1 revision。全程单事务，失败整体回滚。

**场景 B：每日同步（主场景）**

Hermes 06:00 导出 `A1:Q563` 到宿主机 `/opt/perfbox/data/exports/feishu/`（容器 `/data/exports/feishu/`）。PerfBox 每 10 分钟扫一次目录，发现新 md5 就生成一个「待确认」批次，用例页出现角标。负责人打开差异页：新增 2、可应用修改 7、待复核 3、不采纳 1、存疑 1、删除 1、无变化 547。取消勾选 2 条不想现在应用的修改，确认后：只改 v1.0；基线快照哈希前后一致；新增 9 条 revision；批次状态 applied。

**场景 C：P=待复核，第二天被采纳**

第 1 天：某条内容从 A 改成 B，P=待复核 → 只记录，不应用，本地仍是 A。
第 2 天：内容还是 B，P=已采纳 → 系统必须能应用 B。**不能因为「和昨天比没变化」而跳过**，所以 diff 要同时记「上游上次看到的值」和「本地已应用的值」（见 §2.7）。

**场景 D：编号体系变了**

某天 `全局编号` 整体重编，出现大量「新增 + 删除」。系统识别为「疑似编号体系变化」，默认阻断并提示人工处理，避免把 562 条全部软删再重建。

**场景 E：有人在执行**

某条待删除用例还有未执行任务。差异页该行标「有 N 条未执行任务」，默认**不勾选**；要删必须显式勾选「同时取消未执行任务」。已完成的执行记录和缺陷永远保留。

### 2.3 业务流程

```text
Hermes 定时导出（宿主机 /opt/perfbox/data/exports/feishu/*.json）
        │
        ▼
[1] 扫描与识别：只读稳定文件，算 md5，按 source 去重
        │
        ▼
[2] 解析与校验：JSON 形态 → 表头行 → 17 列映射 → 行级校验
        │          失败：批次 failed / 阻断，不动库
        ▼
[3] 生成差异（dry-run）：新增 / 修改 / 待复核 / 不采纳 / 存疑 / 删除 / 无变化 / 错误
        │          批次 state=preview，保存原始快照
        ▼
[4] 人看差异：筛选、逐条勾选、展开字段级新旧值、看 P/Q
        │
        ▼
[5] 确认应用（digest 校验 + 单事务）
        │  ├─ 新增：在当前版本建用例 + r(n)
        │  ├─ 修改：更新/创建版本副本 + r(n)
        │  ├─ 删除：版本副本 enabled=0 或基线行 drop + r(n)
        │  └─ 只改 P/Q：更新展示字段，不产生内容 revision
        ▼
[6] 批次 applied + 写 case_sync_state（上次看到/已应用）
        │
        ▼
[7] 通知相关缺陷重新审计（用例 expected 变了的联动，见 §4）
```

### 2.4 数据源契约

#### 2.4.1 目录与文件

| 项 | 值 | 说明 |
| --- | --- | --- |
| 宿主机目录 | `/opt/perfbox/data/exports/feishu/` | 用户给定 |
| 容器目录 | `/data/exports/feishu/` | 由 `deploy/docker-compose.yml` 的 `./data:/data` 映射而来；实际部署目录若不同，以挂载为准 |
| 策划案全文目录 | `/data/exports/feishu/plan/` | 功能二用；没有文件就进「无全文」模式 |
| 快照归档 | `/data/exports/feishu/archive/` | PerfBox 自己写，按 md5 去重 |
| 文件匹配 | `*.json`（忽略 `.tmp`、`.part`、隐藏文件） | Hermes 必须先写临时文件再原子 rename |
| 稳定判定 | `mtime` 距今 > 60 秒且两次扫描 size/md5 不变 | 避免读到半个文件 |
| 编码 | UTF-8（允许带 BOM） | 非 UTF-8 直接失败并提示 |
| 大小上限 | 20 MB | 562 行约 300KB-1MB，20MB 足够且防误读大文件 |

#### 2.4.2 JSON 形态

Hermes 的实际产物格式尚未给样例，解析层按以下三种形态兼容，**最终以真实样例为准**：

```json
// 形态 1：二维数组（最贴近 A1:Q563）
{
  "sheet": "百变贪吃蛇-测试用例 V2.4",
  "range": "A1:Q563",
  "exported_at": "2026-12-22T06:00:00+08:00",
  "rows": [
    ["全局编号","原编号","线别","所属模块","子功能","用例标题","优先级","前置条件","测试步骤","预期结果","追溯需求点","数值标注","备注（假设/待确认）","执行状态","执行方式","复核状态","复核建议"],
    ["WF-TC-M2-01-001","TC-M2-01-001","玩法","M2-01 对局生命周期与流程","首页","首页内容完整并可进入模式选择","P0","游戏已登录，账号已完成新手引导。","1. 启动游戏，停留在首页。\n2. 观察首页内容。\n3. 按确定键。","1. 首页展示游戏标题、健康公告、按键提示与版本号，四项均可见且无遮挡。\n2. 按确定后进入「模式与人数」选择页，焦点位于默认选项。","《策划大纲》6.1「界面清单」；《策划大纲》3.1「一局怎么开始、怎么结束」","—（本用例不含需求数值）","交叉引用：平台线 TC-M3-02-001（健康公告合规与文案核对，不重复执行）","执行","手工判定","",""]
  ]
}
```

```json
// 形态 2：对象数组（第一行表头已在 key 里）
{"rows": [{"全局编号":"WF-TC-M2-01-001","原编号":"TC-M2-01-001","线别":"玩法", "...":"..."}]}
// 形态 3：飞书 values 风格
{"valueRange": {"values": [["全局编号", "..."], ["WF-TC-M2-01-001", "..."]]}}
```

解析规则：

1. 依次尝试 `rows` → `values` → `valueRange.values` → 顶层数组；对象数组直接按 key 取列。
2. 在前 5 行里找表头：与 17 个规范列名匹配 ≥ 10 个即认定表头行；找不到 → `header_not_found`，整批失败。
3. 表头之前的行记为「表头前内容」，非空则警告并忽略。
4. `sheet` 若存在且不是配置的 sheet 名 → 警告（不阻断，V2.4 只有 1 个 sheet）。
5. `range` 若存在但不是 `A1:Q563` → 只记录到批次元信息，用于追溯。

#### 2.4.3 行数与阻断阈值

| 检查 | 阈值 | 处理 |
| --- | --- | --- |
| 总行数 | 含表头 563 | 只记录；不等于 563 给警告 |
| 数据行 | 562 | 首次导入 < 1 阻断；日常同步与上一批差异 > 20% 且绝对差 > 20 行 → 阻断，提示「疑似导出不完整」 |
| 关键列空值率 | 标题/步骤/预期 任一 > 5% | 阻断，列错误行 |
| 新 key 比例 + 缺失 key 比例 | 同时 > 30% | 判定「疑似编号体系变化」，阻断，默认不生成可应用项 |

### 2.5 17 列字段映射

| 飞书列 | 目标 | 必填 | 处理规则 |
| --- | --- | --- | --- |
| A 全局编号 | `cases.case_no` + `cases.source_key` | 是 | trim；长度 ≤64；项目/版本内唯一；作为 diff 稳定键 |
| B 原编号 | `cases.source_no` | 否 | 原样保留，仅展示/检索 |
| C 线别 | `cases.module_l1` + `suite` | 是 | 如「玩法」「平台线」；空则继承上一行并标 `inherited` |
| D 所属模块 | `cases.module_l2` | 是 | 如「M2-01 对局生命周期与流程」 |
| E 子功能 | `cases.module_l3` | 否 | 如「首页」 |
| F 用例标题 | `cases.title` | 是 | 必填；≤200 字 |
| G 优先级 | `cases.priority` + `source_meta.priority_raw` | 是 | 复用 `_parse_priority()`：P0→1、P1→2、P2→3、P3→3；原文保留；非法值→警告+默认 2 |
| H 前置条件 | `cases.precondition` | 否 | ≤2000 字 |
| I 测试步骤 | `cases.steps` | 是 | 按换行拆成 JSON 数组；每行 ≤500 字；≤100 行；保留「1.」序号原文 |
| J 预期结果 | `cases.expected` | 是 | 多行纯文本；≤2000 字 |
| K 追溯需求点 | `cases.requirement_ref` | 否 | ≤500 字；功能二引用它做依据线索 |
| L 数值标注 | `source_meta.value_note` | 否 | ≤500 字；不塞进 `test_data`，避免语义混淆 |
| M 备注（假设/待确认） | `source_meta.note` | 否 | ≤1000 字；**不能映射到 `overlap_refs`** |
| N 执行状态 | `source_meta.exec_status` | 否 | 原样保留（如「执行」） |
| O 执行方式 | `source_meta.exec_method` | 否 | 原样保留（如「手工判定」） |
| P 复核状态 | `cases.review_state` | 否 | 只允许 待复核/已采纳/不采纳/存疑/空；未知值→警告并按「待复核」保守处理 |
| Q 复核建议 | `cases.review_note` | 否 | 自由文本；≤1000 字；换行保留 |

固定补充：

- `cases.case_type`：飞书没有测试项/类型列。建议统一 `func`（整表是功能用例），`case_type_raw='飞书用例'`；这是产品口径，需确认（§5）。
- `cases.design_method / coverage / body_action / test_data / test_item / overlap_refs`：留空。
- `cases.owner_kind`：首次导入写 `baseline`；同步时按 §2.8 写 `version` 或复用现有行。
- `cases.source_id`：指向 `case_sources.id`。

**首行样例落库结果**：

| 字段 | 值 |
| --- | --- |
| case_no | `WF-TC-M2-01-001` |
| source_no | `TC-M2-01-001` |
| suite / module_l1 | `玩法` |
| module_l2 | `M2-01 对局生命周期与流程` |
| module_l3 | `首页` |
| title | `首页内容完整并可进入模式选择` |
| priority / priority_raw | `1` / `P0` |
| precondition | `游戏已登录，账号已完成新手引导。` |
| steps | `["1. 启动游戏，停留在首页。","2. 观察首页内容。","3. 按确定键。"]` |
| expected | 两行预期原文 |
| requirement_ref | 《策划大纲》6.1…；3.1… |
| source_meta.value_note | `—（本用例不含需求数值）` |
| source_meta.note | `交叉引用：平台线 TC-M3-02-001…` |
| source_meta.exec_status / exec_method | `执行` / `手工判定` |
| review_state / review_note | 空 / 空 |

### 2.6 解析与校验规则

| 场景 | 判定 | 处理 | 是否阻断 |
| --- | --- | --- | --- |
| 表头列名变了（如「复核状态」→「审核状态」） | 已知列 < 10 个 | 显示「找到 X/17 列」，列出缺失列；提示改别名映射或改表头 | 阻断 |
| 缺必填列 | A/F/I/J 任一缺失 | 顶部红色提示缺失列名 | 阻断 |
| 缺可选列 | B/C/D/E/H/K/L/M/N/O/P/Q 缺失 | 黄色警告；对应字段留空；P 缺失按「空」处理（空=豆包已改完，可正常应用），Q 缺失不影响 | 不阻断 |
| 重复 `全局编号` | 同一 key ≥2 行 | 两行都标 `duplicate_key`，显示行号；整批不生成可应用项 | 阻断 |
| 全局编号为空、其他列非空 | 疑似合并单元格/串行 | 标 `missing_key` | 阻断 |
| 线别/所属模块/子功能为空、全局编号非空 | 疑似合并单元格 | 继承上一行，标 `inherited_modules`；预览里黄色标记 | 不阻断 |
| 整行全空 | 尾部空行 | 跳过，不计入数据行 | 不阻断 |
| 列数 >17（R-T） | 多出的列无表头 | 记录「未识别列」及非空值数量；不落库 | 不阻断 |
| 列数 <17 | 尾部列缺失 | 缺的可选列按空；缺必填列阻断 | 视列而定 |
| P 值不在 4 个枚举 | 未知复核状态 | 警告 + 按「待复核」处理（不应用内容） | 不阻断 |
| 优先级非法 | `P9`、空 | 警告 + 默认 2 + 原文保留 | 不阻断 |
| 标题/步骤/预期超长 | 超上限 | 截断 + 警告（列出前 20 条） | 不阻断 |
| 单元格含公式错误值 `#REF!` | 文本检测 | 标 `cell_error`，该字段按空处理 | 阻断该行 |
| 编码非 UTF-8 | 解码失败 | 批次失败 | 阻断 |
| JSON 截断/不合法 | 解析失败 | 批次失败，保留上一版 | 阻断 |

错误行结构统一为：`{row: 12, key: "WF-...", field: "title", code: "required", message: "用例标题为空"}`，前端可直接定位到 sheet 行号。

### 2.7 diff 规则

#### 2.7.1 为什么要两个「上次」

只和本地用例比，会把「待复核时记录过、第二天被采纳」的内容误判为「没变化」；只和昨天的文件比，又不知道本地到底应用了没有。所以 `case_sync_state` 同时记：

- `last_seen_json/hash`：上一批**已确认**的批次里，这条在上游长什么样（不管有没有应用）；
- `applied_hash`：本地当前版本实际内容哈希（应用成功后更新）。

判定：

```text
incoming_hash = hash(除 P/Q 外的 15 个内容列)
needs_apply   = incoming_hash != applied_hash        # 本地和上游不一致
upstream_diff = incoming_hash != last_seen_hash      # 上游今天改过
```

#### 2.7.2 决策表

| 条件 | 动作 `action` | 默认勾选 | 说明 |
| --- | --- | --- | --- |
| key 不存在于 `case_sync_state`，本地也没有 | `create` | ✅ | 新增建用例 |
| key 存在，`needs_apply=false`，P/Q 也没变 | `unchanged` | — | 无变化，不显示在默认筛选 |
| key 存在，`needs_apply=false`，只有 P/Q 变了 | `status` | ✅ | 只更新复核状态/建议，不产生内容 revision |
| `needs_apply=true`，P=`已采纳` | `update` | ✅ | 应用内容 |
| `needs_apply=true`，P 为空 | `update` | ✅ | 「豆包已改完」，正常应用 |
| `needs_apply=true`，P=`待复核` | `pending` | ❌ | 只记录 Q/差异，不应用；本地保持旧内容 |
| `needs_apply=true`，P=`不采纳` | `rejected` | ❌ | 不应用；即使以前应用过也不回滚 |
| `needs_apply=true`，P=`存疑` | `doubt` | ❌ | 不应用，等人工结论 |
| 上游有、本批没有 | `delete` | ⚠️ 默认勾选，有未执行任务时默认取消 | 软删除；保留 revision 和执行记录 |
| 解析/校验失败的行 | `blocked` | ❌ | 不可应用；修表后重新导出 |

补充规则：

1. **已采纳但内容没变化**（`needs_apply=false`）→ `unchanged`，不产生 revision。
2. **待复核只记录不应用**：`last_seen` 仍然推进（否则每天重复提示同一差异）；`applied_hash` 不变，所以第二天变「已采纳」时 `needs_apply=true`，能正确应用。
3. **不采纳/存疑不回滚**：如果本地已经应用过旧版本，保持现状；差异页明确写「上游不采纳，本地未变更」。
4. **删除不按 P 判断**：上游没了就是没了；但仍要人确认。
5. P/Q 本身不参与 `incoming_hash`，否则「只改复核状态」会被误判为内容修改。

#### 2.7.3 差异展示

每条 item 保存：

- 身份：`global_key`、`case_id`（若已存在）、`row_no`；
- `action`、`applicable`、`selected`；
- `changed_fields`（字段名数组）；
- `old` / `new` 只存**变更字段 + 身份字段**，不存整行，控制体积；
- `review_state` / `review_note`（本批的 P/Q）；
- `reason`：例如 `待复核，仅记录` / `上游已删除` / `有 2 条未执行任务`。

字段级 diff 示例：

```json
{
  "global_key": "WF-TC-M2-01-001",
  "action": "update",
  "changed_fields": ["expected", "priority"],
  "old": {"expected": "首页展示四项内容。", "priority": 2},
  "new": {"expected": "首页展示游戏标题、健康公告、按键提示与版本号，四项均可见且无遮挡。", "priority": 1},
  "review_state": "已采纳",
  "review_note": "预期补全了四项，采纳"
}
```

### 2.8 应用规则（只改当前版本，基线不动）

#### 2.8.1 目标版本

- 同步必须绑定一个 `release` 版本（当前用例页选中的版本）；选中基线时，同步入口禁用并提示「请先选择版本；首次导入请用导入向导」。
- 版本必须 `state='active'`，归档版本拒绝（`version_archived`）。
- 首次导入例外：先写基线，再把全部基线用例拉进新项目的 v1.0。

#### 2.8.2 每种动作的落库方式

| action | 落库 |
| --- | --- |
| `create` | 在目标版本插入 `cases`：`owner_kind='version'`、`baseline_case_id=0`、`version_id=目标版本`；`version_case_changes(op='add')`；写 revision r1 |
| `update`（目标版本已有该用例的版本副本） | 直接更新副本内容 + `changed_fields` 并集；写 revision |
| `update`（目标版本只有继承的基线行，且已 pull） | 复用现有语义：复制基线行成版本副本（`owner_kind='version'`、`baseline_case_id=基线行`），`op='modify'`，基线不动；写 revision |
| `update`（目标版本还没 pull 这条基线行） | 先 `version_pull_items` 纳入，再复制成版本副本并应用；写 revision |
| `status` | 只更新目标版本可见行的 `review_state/review_note`；不写内容 revision；如果该行还是基线行，**不能直接改基线** → 同样复制成版本副本再改状态 |
| `delete`（存在版本副本） | `enabled=0` + `updated_at`；写 revision（action=delete，保留删除前内容） |
| `delete`（只有继承的基线行） | 复用 `drop_case()`：`version_case_changes(op='drop')`，基线行不动；写 revision |
| `unchanged` | 不写库 |

#### 2.8.3 revision

每次应用 create/update/delete 都写一条 `case_revisions`：

- `revision_no` 按「项目 + 全局编号」 lineage 递增，不按 `case_id`（版本副本会换行）；
- `content_json` 保存**完整内容快照**（映射后的 15 个内容字段 + source_meta + P/Q），便于任意时点还原；
- `source='feishu'`、`batch_id`、`changed_fields`、`created_by`；
- 首次导入每条写 r1（`source='baseline'`，`batch_id` 指向首次导入批次）。

「旧用例保留」的口径：

- 被修改的旧内容在上一版 revision 里完整可查；
- 被删除的用例 `enabled=0`，执行记录、缺陷、任务仍然引用原 `case_id`，不会断链；
- 不做物理删除；不重建 `case_id`（避免执行记录指空）。

#### 2.8.4 事务与幂等

- 整个 apply 在一个 `BEGIN IMMEDIATE` 事务里完成：批次状态、items、cases、version_case_changes、revisions、sync_state 全成或全败。
- 应用前校验：`batch.state='preview'`、`digest` 一致、`item_ids` 都属于该批次、目标版本未变。
- 同一批次重复提交 → 409 `batch_already_applied`，返回已应用结果。
- 同一来源同一时间只允许一个 apply（进程内锁 + 批次状态兜底）。

### 2.9 页面与交互

#### UI-1 用例页入口

- 工具栏新增「飞书导入 / 同步」按钮组：
  - 主管/管理员：`导入飞书用例`、`同步差异`（带角标，显示待确认批次数）、`变更历史`；
  - 测试员：只显示「复核状态」列和只读历史入口。
- 用例表新增两列：
  - **复核**：P 标签（待复核/已采纳/不采纳/存疑，空显示「—」）；
  - **来源**：`飞书` 标签 + 原编号（hover 显示 Q 全文）。
- 筛选区新增「复核状态」下拉和「来源」下拉。
- 空态：项目下没有飞书来源时，按钮显示「接入飞书用例」，点击直接进向导第一步。

#### UI-2 导入向导（4 步，宽 960px 弹层）

| 步骤 | 内容 | 主按钮 | 失败态 |
| --- | --- | --- | --- |
| 1 数据源 | 表名、目录、最近导出时间、文件大小/md5、行数；「重新扫描」；可手动选文件 | 下一步 | 目录不可读：红字 + 排查提示（挂载/权限/文件名） |
| 2 表头校验 | 17 行映射表：飞书列 → 目标字段、必填/可选、识别状态；缺失列红、未识别列黄、额外列灰 | 下一步（有阻断时禁用） | 缺必填列：列出列名和修复建议 |
| 3 预览 | 统计卡（数据行/新增/修改/待复核/不采纳/存疑/删除/无变化/错误）；错误行表格（行号/编号/字段/原因）；合并单元格继承提示；重复键提示 | 下一步（错误>0 禁用） | 行级错误可导出 CSV 便于修表 |
| 4 落库 | 目标项目/版本（新建 or 选择已有）；首次导入勾选「写入基线并全部拉入当前版本」；展示「将写入 562 条、生成 562 条 r1」 | 确认导入 | 写库失败：整体回滚 + 保留预览可重试 |

交互细节：

- 步骤可回退，回退不重新请求（用同一份预览结果）。
- 关闭弹层保留批次（state=preview），下次从「同步差异」继续。
- 预览结果带 `digest`，确认时必须回传；文件变了 → 提示重新预览。

#### UI-3 同步差异页（宽 1200px 弹层/整页）

- 顶部批次信息条：批次号、来源表、文件 md5 前 8 位、导出时间、扫描时间、数据行数、创建人。
- 统计卡：新增 / 可应用修改 / 待复核 / 不采纳 / 存疑 / 删除 / 无变化 / 错误。
- 筛选 chips：全部、仅看可应用、待复核、不采纳/存疑、删除、错误。
- 表格列：
  - 勾选框（不可应用的行 disabled）；
  - 全局编号 + 标题；
  - 动作标签（新增/修改/仅状态/待复核/不采纳/存疑/删除/无变化/错误）；
  - 变更字段 chips（预期结果、优先级…）；
  - P 标签 + Q 摘要（点击展开全文）；
  - 来源行号；
  - 展开箭头。
- 行展开：字段级「旧 → 新」对照，长文本折叠 6 行；删除行显示「删除后仍保留执行记录和 revision」。
- 底部操作条：`已选 N 条`、`全选可应用`、`取消全选`、`忽略本批次`、`确认应用`。
- 有未执行任务的删除行：黄色警示 + 需要二次勾选「同时取消未执行任务」，否则该行不可应用。
- 确认弹窗：列出将执行的数量 + 一句「基线不会变化；旧内容会保留为 revision；已完成的执行记录不受影响」；要求输入/确认 digest 不暴露给用户，只做后台校验。
- 成功后：toast「已应用：新增 2、修改 7、删除 1；基线未变」+ 自动刷新用例列表和角标。

#### UI-4 用例变更历史

入口两处：同步差异页的批次号、用例行的「历史」链接。

- 抽屉宽 720px，头部：用例编号 + 标题 + 当前 P 标签。
- 时间线卡片：`r7 · 飞书同步 · 2026-12-22 06:10 · 批次 #31 · 张三`；下面列 changed fields；点「查看快照」展开字段对照。
- r1 标「基线导入」，带原始文件 md5；首次导入前的空状态显示「无历史」。
- 删除动作显示红色节点，内容仍可查看（快照保留）。
- 顶部筛选：全部 / 仅飞书 / 仅手工 / 仅删除。

#### 交互状态与文案

| 状态 | 表现 |
| --- | --- |
| 扫描中 | 按钮 loading，禁止重复点击 |
| 目录为空 | 空态「未发现导出文件；确认 Hermes 已写入 /data/exports/feishu/」 |
| 文件无变化 | 提示「文件与上一批相同（md5 一致），未生成新批次」 |
| 批次已过期 | 提示「已有更新文件，本批次已标记被取代」 |
| 应用失败 | 红色 toast + 批次详情里的错误；库不变 |
| 并发应用 | 提示「另一个同步正在应用，请稍后」 |

### 2.10 接口草案

统一前缀 `/api/test/`，沿用现有 `handler._json`、`ApiError`、token 鉴权与 `_permission_problem`。

| 方法 | 路径 | 作用 | 主要权限 |
| --- | --- | --- | --- |
| GET | `/feishu/sources` | 数据源列表 + 最近批次摘要 | lead/admin |
| POST | `/feishu/sources` | 新建来源（项目、目录、sheet、计划） | admin |
| PUT | `/feishu/sources/{id}` | 改来源配置/启停 | admin |
| POST | `/feishu/sources/{id}/scan` | 立即扫描目录，有新文件则生成预览批次 | lead/admin |
| GET | `/feishu/batches?project_id=&state=` | 批次列表 | lead/admin |
| GET | `/feishu/batches/{id}` | 批次详情 + items（分页/筛选） | lead/admin |
| POST | `/feishu/batches/preview` | 指定文件 dry-run，生成 preview 批次 | lead/admin |
| POST | `/feishu/batches/{id}/apply` | 确认应用（digest + item_ids + version_id） | lead/admin |
| POST | `/feishu/batches/{id}/ignore` | 忽略本批次 | lead/admin |
| GET | `/cases/{id}/revisions` | 用例 revision 列表 | lead/admin（tester 可选只读） |
| GET | `/cases/revisions/{rid}` | 单条 revision 快照 | 同上 |
| GET | `/cases/{id}/revisions/diff?from=&to=` | 两个 revision 的字段 diff | 同上 |

**预览请求/响应示例**

```http
POST /api/test/feishu/batches/preview
{"source_id": 1, "artifact_path": "/data/exports/feishu/cases-20261222.json"}
```

```json
{
  "batch_id": 31,
  "digest": "sha256:9f2c...",
  "state": "preview",
  "artifact": {"path": "...", "md5": "9f2c...", "bytes": 412337, "exported_at": "2026-12-22T06:00:00+08:00"},
  "header": {"found_row": 1, "known": 17, "missing": [], "extra": ["R", "S", "T"]},
  "summary": {"total_rows": 563, "data_rows": 562, "create": 2, "update": 7,
              "status": 4, "pending": 3, "rejected": 1, "doubt": 1,
              "delete": 1, "unchanged": 543, "error": 0},
  "warnings": [{"code": "inherited_modules", "rows": [42, 43], "message": "3 行模块列为空，已按上一行补齐"}],
  "errors": [],
  "items": [{"id": 101, "row": 57, "global_key": "WF-TC-M2-01-001", "action": "update",
             "applicable": true, "selected": true, "changed_fields": ["expected"],
             "review_state": "已采纳", "review_note": "预期补全了四项"}]
}
```

**应用请求/响应示例**

```http
POST /api/test/feishu/batches/31/apply
{"digest": "sha256:9f2c...", "item_ids": [101, 102], "version_id": 12,
 "cancel_open_assignments": [204]}
```

```json
{"ok": true, "batch_id": 31, "state": "applied",
 "applied": {"create": 2, "update": 6, "status": 4, "delete": 1},
 "revisions": 9, "baseline_unchanged": true, "warnings": []}
```

**错误码**

| HTTP | code | 场景 |
| --- | --- | --- |
| 400 | `header_not_found` / `required_column_missing` | 表头/缺列 |
| 400 | `baseline_not_supported` | 目标选了基线 |
| 400 | `duplicate_key` | 重复全局编号 |
| 409 | `digest_mismatch` | 预览后文件变了 |
| 409 | `batch_already_applied` | 重复应用 |
| 409 | `version_archived` | 目标版本已归档 |
| 409 | `active_assignments` | 删除行有待执行任务且未确认取消 |
| 413 | `artifact_too_large` | 文件 >20MB |
| 422 | `key_scheme_changed` | 疑似编号体系变化 |
| 503 | `db_busy` | SQLite 写锁超时 |

### 2.11 数据模型（新增表/字段）

> SQLite + `storage.py` 现有迁移方式：建表放 `SCHEMA`，老库补列放 `MIGRATIONS`（`_ensure_column`），索引放 `POST_MIGRATION_INDEXES`。

#### 2.11.1 `cases` 增列

```sql
ALTER TABLE cases ADD COLUMN source_id INTEGER DEFAULT 0;
ALTER TABLE cases ADD COLUMN source_key TEXT DEFAULT '';
ALTER TABLE cases ADD COLUMN source_no TEXT DEFAULT '';
ALTER TABLE cases ADD COLUMN review_state TEXT DEFAULT '';
ALTER TABLE cases ADD COLUMN review_note TEXT DEFAULT '';
ALTER TABLE cases ADD COLUMN source_meta TEXT DEFAULT '{}';
ALTER TABLE cases ADD COLUMN revision_no INTEGER DEFAULT 0;
ALTER TABLE cases ADD COLUMN content_hash TEXT DEFAULT '';

CREATE UNIQUE INDEX IF NOT EXISTS idx_cases_source_key
    ON cases(version_id, source_key) WHERE source_key <> '';
```

- `version_id` 已包含基线行（=基线版本 ID），所以索引天然区分基线与各版本；
- `source_meta` 存 原编号以外的扩展：`value_note/note/exec_status/exec_method/priority_raw/inherited`；
- `review_state` 用中文原值（和飞书一致），空串=未标注；
- `revision_no` 是冗余的当前版本号，列表页免 join。

#### 2.11.2 `case_sources`

```sql
CREATE TABLE IF NOT EXISTS case_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'feishu',
    name TEXT NOT NULL,
    sheet_name TEXT DEFAULT '',
    export_dir TEXT NOT NULL DEFAULT '/data/exports/feishu',
    archive_dir TEXT DEFAULT '',
    mapping_version INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    last_scan_at REAL DEFAULT 0,
    last_batch_id INTEGER DEFAULT 0,
    created_at REAL, updated_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_case_sources_name
    ON case_sources(project_id, name COLLATE NOCASE);
```

#### 2.11.3 `case_sync_batches`

```sql
CREATE TABLE IF NOT EXISTS case_sync_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    version_id INTEGER NOT NULL DEFAULT 0,
    mode TEXT NOT NULL DEFAULT 'daily',          -- initial | daily | manual
    state TEXT NOT NULL DEFAULT 'preview',        -- preview|applied|ignored|superseded|failed
    artifact_path TEXT NOT NULL DEFAULT '',
    artifact_md5 TEXT NOT NULL DEFAULT '',
    artifact_bytes INTEGER DEFAULT 0,
    artifact_mtime REAL DEFAULT 0,
    exported_at TEXT DEFAULT '',
    sheet_name TEXT DEFAULT '',
    header_row INTEGER DEFAULT 0,
    total_rows INTEGER DEFAULT 0,
    data_rows INTEGER DEFAULT 0,
    create_n INTEGER DEFAULT 0,
    update_n INTEGER DEFAULT 0,
    status_n INTEGER DEFAULT 0,
    pending_n INTEGER DEFAULT 0,
    rejected_n INTEGER DEFAULT 0,
    doubt_n INTEGER DEFAULT 0,
    delete_n INTEGER DEFAULT 0,
    unchanged_n INTEGER DEFAULT 0,
    error_n INTEGER DEFAULT 0,
    warnings_json TEXT DEFAULT '[]',
    digest TEXT DEFAULT '',
    error TEXT DEFAULT '',
    created_by INTEGER DEFAULT 0,
    created_at REAL,
    applied_by INTEGER DEFAULT 0,
    applied_at REAL
);
CREATE INDEX IF NOT EXISTS idx_batches_project
    ON case_sync_batches(project_id, state, created_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_batches_artifact
    ON case_sync_batches(source_id, artifact_md5) WHERE artifact_md5 <> '';
```

#### 2.11.4 `case_sync_items`

```sql
CREATE TABLE IF NOT EXISTS case_sync_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    row_no INTEGER DEFAULT 0,
    global_key TEXT NOT NULL,
    case_id INTEGER DEFAULT 0,
    action TEXT NOT NULL,                 -- create|update|status|pending|rejected|doubt|delete|unchanged|blocked
    applicable INTEGER NOT NULL DEFAULT 1,
    selected INTEGER NOT NULL DEFAULT 1,
    changed_fields TEXT DEFAULT '',
    review_state TEXT DEFAULT '',
    review_note TEXT DEFAULT '',
    old_json TEXT DEFAULT '{}',
    new_json TEXT DEFAULT '{}',
    reason TEXT DEFAULT '',
    applied_at REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sync_items_batch
    ON case_sync_items(batch_id, action);
```

#### 2.11.5 `case_sync_state`（解决「第二天采纳」的关键）

```sql
CREATE TABLE IF NOT EXISTS case_sync_state (
    source_id INTEGER NOT NULL,
    global_key TEXT NOT NULL,
    project_id INTEGER NOT NULL DEFAULT 0,
    case_id INTEGER DEFAULT 0,
    last_seen_hash TEXT DEFAULT '',
    last_seen_json TEXT DEFAULT '{}',
    last_seen_batch_id INTEGER DEFAULT 0,
    last_seen_at REAL DEFAULT 0,
    applied_hash TEXT DEFAULT '',
    applied_revision INTEGER DEFAULT 0,
    deleted INTEGER NOT NULL DEFAULT 0,
    updated_at REAL,
    PRIMARY KEY (source_id, global_key)
);
CREATE INDEX IF NOT EXISTS idx_sync_state_case ON case_sync_state(project_id, case_id);
```

#### 2.11.6 `case_revisions`

```sql
CREATE TABLE IF NOT EXISTS case_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    version_id INTEGER NOT NULL DEFAULT 0,
    case_id INTEGER NOT NULL,
    global_key TEXT DEFAULT '',
    revision_no INTEGER NOT NULL DEFAULT 1,
    source TEXT NOT NULL DEFAULT 'baseline',  -- baseline|feishu|manual|version
    batch_id INTEGER DEFAULT 0,
    action TEXT DEFAULT 'update',             -- create|update|delete|status
    content_json TEXT NOT NULL DEFAULT '{}',
    changed_fields TEXT DEFAULT '',
    review_state TEXT DEFAULT '',
    review_note TEXT DEFAULT '',
    created_by INTEGER DEFAULT 0,
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_revisions_case ON case_revisions(case_id, revision_no);
CREATE INDEX IF NOT EXISTS idx_revisions_key
    ON case_revisions(project_id, global_key, revision_no);
CREATE UNIQUE INDEX IF NOT EXISTS idx_revisions_batch
    ON case_revisions(case_id, batch_id) WHERE batch_id <> 0;
```

**体积估算**：562 条 × 每次实际变化约 10-20 条 × 每日 ≈ 每年 4-7 万条 revision；单条 content_json 约 1-3KB，年增 100-200MB。可接受；后续可按「只保留最近 180 天 + 关键批次」，但本期不做自动清理。

#### 2.11.7 迁移顺序

1. 建新表（`SCHEMA`，`IF NOT EXISTS`）。
2. 给 `cases` 补列（`MIGRATIONS` + `_ensure_column`）。
3. 建索引（`POST_MIGRATION_INDEXES`，必须在补列之后）。
4. 历史数据：`source_key` 为空；不回填、不猜测；`review_state` 为空。
5. 首次导入成功后写 `case_sources` + `case_sync_state` + r1。

### 2.12 权限

| 操作 | admin | lead | tester |
| --- | --- | --- | --- |
| 查看用例复核状态/来源列 | ✅ | ✅ | ✅（只读） |
| 查看变更历史 | ✅ | ✅ | ✅（只读，可选） |
| 扫描目录/生成预览批次 | ✅ | ✅ | ❌ |
| 勾选/应用批次 | ✅ | ✅ | ❌ |
| 忽略批次 | ✅ | ✅ | ❌ |
| 新建/修改数据源、首次建项目导入 | ✅ | ❌ | ❌ |
| 查看批次原始快照路径 | ✅ | ✅ | ❌ |

实现要点：

- 后端：`_permission_problem` 给 tester 显式拒绝 `feishu/*`；`case_sources` 的写操作在 handler 里二次校验 `role=='admin'`（因为 lead 默认能过通用规则）。
- 前端：用 `/api/test/bootstrap` 的 `permissions` 控制按钮显隐；不能只靠前端。

### 2.13 边界与失败兜底

| 场景 | 系统表现 | 兜底 |
| --- | --- | --- |
| Hermes 当天没导出 | 不生成批次；来源卡片显示「上次导出 2026-12-21 06:00（26 小时前）」 | 不报错；超过 48 小时在来源卡片标黄提醒 |
| Hermes 写了半个文件 | 文件 `mtime` 太新或 md5 两次不一致 → 跳过本轮 | 下一轮再读；`.tmp/.part` 永不读 |
| 同一文件被重复扫描 | md5 去重命中已有批次 | 返回已有批次，不新建 |
| 表头改版 | 阻断，显示缺失/未知列对照 | 支持「别名映射」配置，改完重新预览 |
| 行数骤降 | 阻断（>20% 且 >20 行） | 显示「疑似导出不完整」，可人工勾选「我确认这是完整文件」后继续（记 warnings） |
| 编号体系变化 | 阻断 `key_scheme_changed` | 提供「按新编号重建」危险操作，需 admin 二次确认；默认不做 |
| 重复编号 | 阻断，列出所有重复行 | 修表后重新导出 |
| 合并单元格 | 空模块列按上一行继承，标 inherited | 预览里可逐行取消继承（本期不做批量编辑，只展示） |
| R-T 无表头列 | 忽略 + 警告，显示非空值数量 | 如果确认是有效列，下一期加映射 |
| 同步时有人正在执行 | 允许；执行中的 run 不受影响 | 删除行有未执行任务时默认不勾选 |
| 应用过程中 DB 锁 | 事务回滚，批次仍 preview | 提示稍后重试；不做半批提交 |
| 应用后才发现选错 | 只能通过「变更历史」看旧快照，手工改回 | 本期不做一键回滚；作为 P2 增强 |
| 基线被误改 | 不可能：同步路径只写版本副本/drop | 加验收项「基线 content hash 前后一致」 |
| 版本已归档 | 409，不允许同步 | 提示先启用新版本 |
| 磁盘满 | 快照归档失败 → 批次 failed，不落库 | 启动时检查可写；失败信息带路径 |

### 2.14 验收标准

**首次导入**

1. 选 `/data/exports/feishu/*.json` 后，向导能识别表头在第 1 行，显示 17/17 列已知、0 缺失。
2. 显示总行数 563、数据行 562；错误行 0 时「确认导入」可点。
3. 确认后新项目出现「基线」+「v1.0」两个版本；基线 562 条，v1.0 562 条。
4. 任取首行样例，字段落库与 §2.5 表格完全一致（含 P/Q 空值、步骤数组 3 行）。
5. 每条用例 `revision_no=1`，`case_revisions` 有 562 条 r1，`source='baseline'`。
6. 故意删掉「预期结果」列再导入：向导第 2 步红字列出缺失列，第 4 步不可点。
7. 故意造两个相同 `全局编号`：第 3 步错误表列出两行行号，整批不可应用。
8. 导入失败（如磁盘只读）时，数据库无任何新增项目/用例。

**每日同步**

9. 同一文件重复扫描不生成第二个批次（md5 去重）。
10. 构造 1 条新增、1 条已采纳修改、1 条待复核修改、1 条不采纳修改、1 条删除，差异页统计与逐条动作完全对应。
11. 待复核那条确认后：本地内容不变，Q 文本更新，差异页显示「仅记录」。
12. 第二天同一内容把 P 改成「已采纳」，再次同步：该条变成「可应用修改」，确认后内容更新（验证 `case_sync_state` 双哈希）。
13. 应用后基线所有用例的 `content_hash` 与导入时一致；`version_id` 未变。
14. 修改已执行过的用例：旧 revision 可查，历史 run 的 `case_id` 仍指向有效行，结果页标题快照不变。
15. 删除一条有未执行任务的用例：默认不可勾选；勾选「同时取消未执行任务」后可应用，任务状态变取消，已完成 run 不受影响。
16. 应用失败（人为制造唯一键冲突）后：批次仍 preview，cases/revisions 均无变化。
17. 变更历史时间线按 r1→rN 倒序，能展开任意两版的字段新旧值。
18. 测试员登录：看不到导入/应用按钮，直接调接口返回 403。

### 2.15 明确不改的东西

- 现有 Excel/CSV 16 列模板与导入流程保持原样；飞书导入是并列入口。
- 基线唯一、版本=基线+差异的模型不改。
- 执行端/录制端协议不改；`runs` 表不改。
- 不做飞书写回，不改 P/Q 的维护位置。

---
## 3. 功能二：Bug 描述审计 + 预期依据

### 3.1 目标与非目标

**目标**

1. 手工新建缺陷、执行失败自动建单、编辑缺陷后，**异步**给出描述质量结论，不阻塞建单/执行。
2. 结论要能落到具体问题：哪一句空、缺哪一步、缺哪个必要信息、预期和实际混在哪里。
3. 判断「预期结果在策划案里有没有明确依据」，能给到章节和原文引用；没有全文时明确说「缺失」，不编。
4. 把结论变成「导出送客户」的硬门槛：不合格、未审计不能导；依据不明确/缺失必须先人工确认。
5. 审核人可以人工覆盖，但必须留「谁、何时、理由」，并且导出前看得见。

**非目标**

- 不自动改写缺陷正文（只给建议，是否采纳由人决定）。
- 不自动流转缺陷状态、不自动指派处理人、不自动关闭。
- 不判断缺陷是否真实、是否重复、严重级是否合理（这些是人的判断）。
- 不做图片理解：当前模型没有截图字段，不假装能审计截图。
- 不保证「预期一定正确」，只保证「预期写清楚了 + 有可追溯依据」。

### 3.2 触发时机与状态机

#### 3.2.1 触发

| 时机 | 代码落点 | 行为 |
| --- | --- | --- |
| 手工新建缺陷 | `POST /api/test/bugs` → `_create_bug()`（`server/testapi.py:797-845`） | 插入成功后投递 `bug_audit` 任务 |
| 执行失败自动建单 | `POST /api/test/runs/{id}/result` → `finish_run_with_bugs()`（`server/storage.py:3051-3130`）返回的每条新缺陷 | 同一请求返回前只投递任务，不同步调用模型 |
| 编辑缺陷 | `PUT /api/test/bugs/{id}` → `_update_bug()`（`server/testapi.py:848-881`） | 标题/描述/环境/概率/关联执行变化时重新投递；内容哈希没变则不重复 |
| 用例预期变化 | 功能一 apply 成功后 | 关联的未关闭缺陷投递重审（见 §4） |
| 人工点「重新审计」 | 新接口 | 强制投递，忽略哈希去重 |
| 策划案全文更新 | 扫描到 plan 目录 md5 变化 | 只记录「依据库已更新」，不批量重审；管理员可手动触发 |

任务写 `ai_jobs` 表，由后台 worker 线程消费；服务重启后未完成任务继续。**建单/改单接口永远不因为 AI 失败而失败**。

#### 3.2.2 状态

DB 里只存四态（与需求一致）：

```text
unaudited ──(worker 成功)──> ok | suggest | invalid
    ▲                              │
    └──────(内容变化/重新审计)──────┘
```

| 状态 | 含义 | 导出 |
| --- | --- | --- |
| `unaudited` 未审计 | 还没跑、AI 未配置、调用失败、超时、内容已变更待重审 | 拦 |
| `ok` 通过 | 五个维度都过，分数 ≥80，依据明确 | 放 |
| `suggest` 建议补充 | 没有硬伤，但有可改进项（分数 60-79 或 major 问题） | 放，但导出弹窗提示「N 条建议补充」 |
| `invalid` 不合格 | 存在 blocker（见 §3.3） | 拦，除非人工覆盖 |

UI 额外显示「审计中」（`ai_jobs.state='running'`），不落成第五个 DB 状态。

### 3.3 审计维度与判定口径

#### 3.3.1 五个维度

| # | 维度 | 检查什么 | 不合格（blocker）示例 | 建议补充（major/minor）示例 |
| --- | --- | --- | --- | --- |
| 1 | 标题是否一针见血 | 是否一句话说清「在哪、什么操作、什么现象」；是否只有「有问题/异常/不对」 | 标题为空或 ≤4 字；标题只写「bug」「闪退」 | 标题混入大段步骤；含「可能」「好像」等不确定词 |
| 2 | 复现步骤是否可执行且与描述对应 | 是否有 ≥2 步、有先后顺序、有入口；步骤现象是否和标题一致 | 没有步骤；步骤只有「打开游戏试试」；步骤描述的是另一个现象 | 步骤缺账号/前置状态；步骤可合并；顺序词缺失 |
| 3 | 预期/实际是否明确 | 是否分别写清「应该怎样」和「实际怎样」 | 只有「失败」「不对」；预期=实际；实际缺失 | 预期笼统（「正常显示」）；实际缺具体位置 |
| 4 | 必要信息是否齐全 | 版本 / 模块 / 工位 / 复现率 / 日志或录像 | 五项里缺 ≥3 项，或「版本+模块+复现率」全缺 | 缺 1-2 项；复现率只有「偶现」没有次数 |
| 5 | 预期结果在策划案中是否有明确依据 | 能否检索到对应段落并引用原文 | 无全文；有全文但检索不到相关段落；模型判「无依据」 | 有段落但只沾边；引用的是旧版本策划案 |

**「必要信息」在现有数据里怎么取（不能假设字段存在）**：

| 信息 | 来源 | 手工缺陷没有 run 时 |
| --- | --- | --- |
| 版本 | `bugs.version_id` → `project_versions.name`；列表带 `version_name` | 关联了用例则取用例版本；否则缺 |
| 模块 | `bugs.module_snapshot`（建单时从用例拼「一级 / 二级 / 三级」） | 关联用例才有；纯手工无用例 → 缺 |
| 工位 | 只有 run 才有：`runs.station_id` → `stations.name`，或 `environment` 文本里含「工位：」 | 缺 |
| 复现率 | `bugs.probability`（必现/高概率/偶现/极低/仅一次）+ `probability_detail` | 有字段，未填即缺 |
| 日志/录像 | `runs.log_state/log_video_state`；没有截图字段 | 缺 |

> 这条必须写进产品说明：**「截图」当前不存在**，审计只能说「缺日志/录像」；是否新增截图上传能力，见 §5。

#### 3.3.2 分数

- 初始 100 分；
- 每个 blocker −25，每个 major −10，每个 minor −3，最低 0；
- `blocker` 在维度表里定义，模型只能从枚举里选，不能自创；
- 分数只用于排序和展示，**拦截只看状态**，避免「59 分但没硬伤」被误拦。

#### 3.3.3 结构化输出（服务端强校验）

```json
{
  "status": "invalid",
  "score": 45,
  "dimensions": {
    "title":          {"verdict": "weak",    "issue": "标题只写「结算有问题」，没说是金额还是按钮", "fix": "结算页点击「再来一局」后金额显示为 0"},
    "steps":          {"verdict": "missing", "issue": "描述里只有一句「结算有问题」", "fix": "补充 1-4 步复现路径"},
    "expected_actual":{"verdict": "missing", "issue": "没有写预期，也没有写实际", "fix": "预期：应显示本局得分；实际：显示 0"},
    "evidence":       {"version": false, "module": true, "station": false, "probability": false, "logs": true},
    "expected_basis": {"verdict": "missing", "quote": "", "section": ""}
  },
  "issues": [
    {"dimension": "steps", "severity": "blocker", "message": "没有可执行步骤", "fix": "补 1-4 步，含入口、操作、观察点"}
  ],
  "rewrite": {
    "title": "结算页点击「再来一局」后本局得分显示为 0",
    "description": "版本：v1.0.3\n模块：玩法 / 结算\n工位：A3\n复现率：10 次 3 次\n步骤：1. ...\n预期：...\n实际：..."
  },
  "citations": [
    {"doc": "百变贪吃蛇-策划大纲", "section": "6.1 界面清单", "quote": "结算页需展示本局得分、最高分与「再来一局」按钮", "score": 0.82}
  ]
}
```

服务端校验规则：

- `status` 必须在四态里；`score` 0-100 整数；
- `dimensions` 五个 key 必须齐全；`verdict` 必须在枚举里；
- `issues[].severity` 只能是 `blocker/major/minor`；
- `citations[].quote` 必须是检索提供的 chunk 的**原文子串**，否则该引用作废并降级为 `vague`；
- 模型输出 JSON 解析失败 → 标 `unaudited`（不猜）。

### 3.4 预期依据：两种模式

#### 模式 A：有策划案全文（目标态）

1. Hermes 把策划案导出为 `.md/.txt/.json`（纯文本）到 `/data/exports/feishu/plan/`，建议文件名带版本，如 `百变贪吃蛇-策划大纲-v2.4.md`。
2. PerfBox 扫描目录，按 md5 建索引 `plan_docs`，按标题层级切块 `plan_chunks`（300-600 字，重叠 80 字，保留「章节路径」）。
3. 审计时用本地检索（不调模型）取 top 5 相关块：
   - 查询词 = 缺陷标题 + 描述 + 关联用例标题/预期 + 模块；
   - 中文按 bigram、英文按单词切分，TF-IDF/BM25 打分；stdlib 实现，不引入依赖；
   - 过滤低分块；一个都不过阈值 → 直接判 `missing`，不把整篇策划案塞给模型。
4. 把 top 5 块（带 doc/section/quote）连同缺陷一起交给模型，要求：
   - 只能引用给到的块；
   - 引用必须原文摘录；
   - 找不到就返回 `missing`，禁止编造章节。
5. 输出 `explicit / vague / missing`：
   - `explicit`：有明确段落直接规定了该行为（如「结算页需展示本局得分」）；
   - `vague`：只提到模块/界面，没有规定具体行为；
   - `missing`：检索不到或模型判定无依据。

#### 模式 B：没有全文（当前过渡态）

- 没有 plan 文件，或索引为空：所有缺陷的 `expected_basis='missing'`，原因写「未配置策划案全文」。
- 不调用模型做依据判断，省 token；其余四个维度照常审。
- 抽屉里显示引导：「策划案全文未接入，预期依据统一按缺失处理；可由审核人人工确认后放行」。
- 人工确认时必须填写「依据说明」（引用章节文字或说明为什么可接受），留痕。
- 一旦 plan 目录出现文件：新审计自动走模式 A；历史审计不自动改，标「依据待重审」，管理员可批量重审（分期，见 §7）。

> 用户已明确「百变贪吃蛇策划案链接还没给」，所以模式 B 是上线第一天就必须能用的路径，不能把功能卡在全文上。

### 3.5 导出拦截规则

#### 3.5.1 判定输入

| 变量 | 来源 |
| --- | --- |
| `S` | 最新 `bug_audits.status`（无记录=`unaudited`） |
| `H` | 最新审计的 `content_hash` 是否等于当前缺陷内容哈希（不等 = 过期，按未审计） |
| `O` | 是否存在有效人工通过（`bug_audit_actions.action in ('override_pass','manual_pass')`，且晚于最新审计） |
| `B` | `expected_basis`：`explicit/vague/missing` |
| `C` | 是否有有效预期依据确认（`expected_confirm` 且晚于最新审计） |

#### 3.5.2 决策表

| S / H | O | B | C | 结果 | 提示 |
| --- | --- | --- | --- | --- | --- |
| `invalid` | 无 | 任意 | 任意 | **拦：描述不合格** | 「先按建议补充，或由审核人覆盖」 |
| `invalid` | 有 | `explicit` | — | 放 | 标签「不合格（人工通过）」 |
| `invalid` | 有 | `vague/missing` | 无 | **拦：预期依据待确认** | 「人工通过只清了描述闸，依据还要确认」 |
| `suggest` | — | `explicit` | — | 放（提示） | 「N 条建议补充」 |
| `suggest` | — | `vague/missing` | 无 | **拦：依据待确认** | |
| `ok` | — | `explicit` | — | 放 | |
| `ok` | — | `vague/missing` | 无 | **拦：依据待确认** | |
| `unaudited`（含失败/未配置/过期） | 无 | 任意 | 任意 | **拦：未审计** | 「重新审计或人工审计通过」 |
| `unaudited` | 有（人工通过） | `explicit` 或已确认 | — | 放 | 标「未审计（人工通过）」 |
| `unaudited` | 有 | `vague/missing` | 无 | **拦：依据待确认** | 人工通过弹窗里必须同时给依据结论 |

#### 3.5.3 接口行为

- 导出前先跑同一套判定（后端函数唯一来源），任一被拦 → **409 `export_blocked`，不生成文件**，返回：
  ```json
  {"error": "export_blocked",
   "message": "3 条缺陷未通过审计，2 条预期依据待确认，已阻止导出",
   "counts": {"total": 120, "invalid": 1, "unaudited": 2, "basis_pending": 2},
   "bugs": [{"id": 88, "bug_no": "BUG-0121", "title": "...", "reason": "unaudited"}]}
  ```
- 最多返回 20 条示例 + 总数，避免响应过大。
- 建议补充不拦，但导出成功响应头/前端 toast 提示数量。
- 导出成功后记录 `audit_export_logs`（谁、筛选条件、条数、被拦数量、时间）；不写进客户 Excel。
- **客户 Excel 不新增审计列**（审计是内部质量信息）；内部要看审计，走页面。

> 这是行为变更：现在 tester 可以直接导出，加闸后会被拦。必须确认（§5），并给一条上线过渡策略（见 §6 风险 R1）。

### 3.6 人工覆盖与留痕

| 操作 | 谁 | 必填 | 效果 | 留痕 |
| --- | --- | --- | --- | --- |
| 重新审计 | lead/admin，或缺陷提交人 | 无 | 重新投递任务；状态置 `unaudited` + 「审计中」 | `bug_audit_actions(action='retry')` |
| 退回修改 | lead/admin | 理由 | 不改缺陷状态；标「待补充」，通知提交人（站内提示/列表标记） | `action='return'` + `bug_events` |
| 人工通过（未审计） | lead/admin | 理由 + 依据结论（明确/可接受 + 说明） | 清审计闸；按所填依据结论决定依据闸 | `action='manual_pass'` |
| 覆盖不合格 | lead/admin | 理由 ≥10 字 | 清审计闸；保留原 `invalid` 和分数，标签显示「不合格（人工通过）」 | `action='override_pass'` |
| 预期依据确认 | lead/admin | 结论 + 依据说明/引用 | 清依据闸 | `action='expected_confirm'` |
| 预期依据不认可 | lead/admin | 理由 | 保持拦截，标「依据不成立」 | `action='expected_reject'` |

留痕结构（`bug_audit_actions`）：`bug_id / audit_id / action / from_status / to_status / actor_person_id / reason / created_at`。同时写一条 `bug_events(event_type='audit', comment='人工覆盖不合格；理由：…')`，复用现有「流转记录」展示，不另造一套时间线组件。

界面要求：

- 被覆盖的标签必须带「人工」角标，hover 显示「谁 / 何时 / 理由」；
- 抽屉底部有「审计与人工操作记录」，按时间倒序；
- 导出拦截弹窗里，被人工覆盖的缺陷显示「已人工通过」而不是直接消失，避免审核人不知道发生过例外。

### 3.7 页面与交互

#### UI-5 缺陷列表

在现有表格（`server/static/test.html:803-819`）增加两列，放在「状态」之后：

| 列 | 内容 | 交互 |
| --- | --- | --- |
| 描述审计 | 标签 + 分数，如 `不合格 45` / `建议补充 72` / `通过 91` / `未审计` / `审计中` | hover 显示最后审计时间/模型；点击进抽屉 |
| 预期依据 | `明确` / `不明确` / `缺失` / `待确认`（已确认显示 `明确（人工）`） | hover 显示引用章节 |

筛选区新增：

- 描述审计：全部 / 不合格 / 未审计 / 建议补充 / 通过；
- 预期依据：全部 / 明确 / 不明确 / 缺失 / 待确认；
- 审计时间范围（可选）。

导出按钮改为「导出送客户」，点击先调 `preflight`：

- 全通过 → 二次确认弹窗（显示条数、版本范围）→ 直接下载；
- 有拦截 → 打开拦截弹窗，不下载。

#### UI-6 审计详情抽屉

宽度 760px，右侧滑出（或复用现有宽弹层）；结构：

1. **结论卡**：大标签 + 分数 + 最后审计时间 + 模型 + 「审计中」状态；右上角「重新审计」。
2. **五维检查表**：每行维度名、✓/!/✗、一句话问题、建议；点击可定位到下方问题点。
3. **必要信息 chips**：版本 / 模块 / 工位 / 复现率 / 日志录像；有=绿、无=灰、缺失=红；hover 说明来源（如「来自执行记录 run-…」）。
4. **问题点**：按严重级分组，每条「问题 → 怎么改」；blocker 红色左边框。
5. **改写建议**：标题 + 描述两段，带「复制」和「应用到缺陷」（二次确认，覆盖前提示会触发重新审计）。
6. **策划案引用**：doc / 章节 / 原文引用 / 匹配度；「查看上下文」展开 chunk；模式 B 显示「策划案全文未接入」。
7. **人工操作区**（按角色显示）：重新审计 / 退回修改 / 人工通过 / 覆盖不合格 / 预期依据确认。
8. **审计历史**：每次审计的时间、模型、状态、分数变化（↑↓），以及全部人工操作留痕。

抽屉顶部固定缺陷标题和 `bug_no`，底部固定「关闭 / 保存缺陷」。

#### UI-7 导出拦截弹窗

- 标题：`导出被拦截：还有 5 条缺陷没准备好`
- 三个计数块：不合格 1、未审计 2、预期依据待确认 2。
- 分组列表：每条显示 `BUG-0121 标题`、拦截原因、当前标签、`去处理` 按钮（关闭弹窗并打开该缺陷抽屉）。
- 底部说明：「这是送客户文件，必须全部通过；如需例外，请审核人人工通过并填写理由。」
- 按钮：`去筛选这些缺陷`（把列表筛选设为被拦条件）、`关闭`；**不提供「仍然导出」**。
- 如果超过 20 条：显示「仅列出前 20 条，共 N 条」。

#### UI-8 人工覆盖 / 人工通过弹窗

- 显示当前状态、分数、AI 结论摘要；
- 原因 textarea（必填，≥10 字，实时计数）；
- 人工通过额外要求：预期依据结论（`明确` 需填章节/原文；`可接受` 需填理由）；
- 勾选「我确认已人工核对，愿意承担放行责任」；
- 提交后：更新标签、写留痕、toast「已人工通过，本次操作已记录」；
- 失败：保留输入，显示错误。

#### 状态与文案

| 场景 | 表现 |
| --- | --- |
| AI 未配置 | 列表标签「未审计」，抽屉顶部黄条「未配置 AI，可人工审计通过」 |
| 审计中 | 标签「审计中」+ 旋转小图标；3 秒轮询一次，最多 60 秒 |
| AI 超时/失败 | 标签「未审计」，抽屉显示错误原因和「重试」；本地预检结果仍展示 |
| 依据过期 | 标签「未审计」+ 提示「用例预期已变更，需重新审计」 |
| 建议补充 | 黄色标签；导出允许但弹窗提示 |
| 人工覆盖 | 标签保留「不合格」+ 灰色「人工通过」角标 |

### 3.8 接口草案

| 方法 | 路径 | 作用 | 权限 |
| --- | --- | --- | --- |
| GET | `/bugs`（扩展现有） | 返回 `audit_status/audit_score/expected_basis/audit_at/override`；支持 `audit_status`、`expected_basis` 筛选 | 按现有可见范围 |
| GET | `/bugs/{id}/audit` | 最新审计 + 历史 + 人工操作 + 引用 | 可见该缺陷的人 |
| POST | `/bugs/{id}/audit/retry` | 重新审计 | lead/admin 或提交人 |
| POST | `/bugs/{id}/audit/override` | 覆盖不合格 | lead/admin |
| POST | `/bugs/{id}/audit/manual-pass` | 未审计人工通过 | lead/admin |
| POST | `/bugs/{id}/audit/expected` | 预期依据确认/不认可 | lead/admin |
| POST | `/bugs/{id}/audit/return` | 退回修改 | lead/admin |
| GET | `/bugs/export/preflight` | 按当前筛选预检，返回拦截统计 | 同导出 |
| GET | `/bugs/export`（改造） | 加闸；`purpose=customer` 默认 | 同现有 |
| GET | `/settings/ai` | 读取 AI 配置（key 掩码） | admin |
| PUT | `/settings/ai` | 保存配置 | admin |
| POST | `/settings/ai/test` | 测试连通性（只发一句固定文本） | admin |
| GET | `/plan/status` | 策划案索引状态（文件数/最后更新/模式 A/B） | lead/admin |

**人工通过请求示例**

```http
POST /api/test/bugs/88/audit/manual-pass
{
  "reason": "AI 未配置，已人工核对描述与复现步骤，信息完整",
  "basis": {"verdict": "acceptable", "note": "策划大纲 6.1 只规定展示得分，未规定 0 分场景，按可接受处理"}
}
```

**导出被拦响应示例**

```json
{
  "error": "export_blocked",
  "message": "还有 5 条缺陷未通过审计或依据待确认，已阻止导出",
  "counts": {"total": 120, "invalid": 1, "unaudited": 2, "basis_pending": 2},
  "bugs": [
    {"id": 88, "bug_no": "BUG-0121", "title": "结算页点击再来一局后金额显示为 0", "reason": "invalid"},
    {"id": 91, "bug_no": "BUG-0124", "title": "首页健康公告遮挡按钮", "reason": "unaudited"},
    {"id": 95, "bug_no": "BUG-0128", "title": "模式选择页焦点错位", "reason": "basis_pending"}
  ]
}
```

### 3.9 数据模型

#### 3.9.1 `bugs` 增列（列表/筛选/闸门用，避免 N+1）

```sql
ALTER TABLE bugs ADD COLUMN audit_status TEXT NOT NULL DEFAULT 'unaudited';
ALTER TABLE bugs ADD COLUMN audit_score INTEGER DEFAULT -1;
ALTER TABLE bugs ADD COLUMN expected_basis TEXT DEFAULT '';      -- explicit|vague|missing|''
ALTER TABLE bugs ADD COLUMN audit_hash TEXT DEFAULT '';
ALTER TABLE bugs ADD COLUMN audit_at REAL DEFAULT 0;
ALTER TABLE bugs ADD COLUMN audit_override TEXT DEFAULT '';      -- pass|''
ALTER TABLE bugs ADD COLUMN expected_confirmed INTEGER NOT NULL DEFAULT 0;
ALTER TABLE bugs ADD COLUMN audit_plan_md5 TEXT DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_bugs_audit ON bugs(audit_status, expected_basis);
```

> 这些是「最新结论」的冗余投影，真相仍在 `bug_audits` / `bug_audit_actions`；每次审计/覆盖后同事务更新。

#### 3.9.2 `bug_audits`（append-only）

```sql
CREATE TABLE IF NOT EXISTS bug_audits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bug_id INTEGER NOT NULL,
    content_hash TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unaudited',
    score INTEGER NOT NULL DEFAULT 0,
    expected_basis TEXT NOT NULL DEFAULT '',
    dimensions_json TEXT DEFAULT '{}',
    issues_json TEXT DEFAULT '[]',
    rewrite_json TEXT DEFAULT '{}',
    citations_json TEXT DEFAULT '[]',
    model TEXT DEFAULT '',
    prompt_version TEXT DEFAULT 'v1',
    plan_md5 TEXT DEFAULT '',
    local_json TEXT DEFAULT '{}',       -- 不依赖 AI 的结构化预检结果
    error TEXT DEFAULT '',
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_bug_audits_bug ON bug_audits(bug_id, created_at);
```

#### 3.9.3 `bug_audit_actions`（人工留痕）

```sql
CREATE TABLE IF NOT EXISTS bug_audit_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bug_id INTEGER NOT NULL,
    audit_id INTEGER DEFAULT 0,
    action TEXT NOT NULL,               -- retry|return|manual_pass|override_pass|expected_confirm|expected_reject
    from_status TEXT DEFAULT '',
    to_status TEXT DEFAULT '',
    reason TEXT DEFAULT '',
    actor_person_id INTEGER DEFAULT 0,
    created_at REAL
);
CREATE INDEX IF NOT EXISTS idx_bug_audit_actions ON bug_audit_actions(bug_id, created_at);
```

#### 3.9.4 `ai_jobs`

```sql
CREATE TABLE IF NOT EXISTS ai_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'bug_audit',
    target_id INTEGER NOT NULL,
    content_hash TEXT DEFAULT '',
    state TEXT NOT NULL DEFAULT 'queued',   -- queued|running|done|failed|cancelled
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL DEFAULT 0,
    error TEXT DEFAULT '',
    created_at REAL, updated_at REAL
);
CREATE INDEX IF NOT EXISTS idx_ai_jobs_queue ON ai_jobs(state, next_at);
CREATE INDEX IF NOT EXISTS idx_ai_jobs_target ON ai_jobs(kind, target_id, state);
```

#### 3.9.5 策划案索引

```sql
CREATE TABLE IF NOT EXISTS plan_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER DEFAULT 0,
    path TEXT NOT NULL,
    md5 TEXT NOT NULL DEFAULT '',
    title TEXT DEFAULT '',
    version TEXT DEFAULT '',
    bytes INTEGER DEFAULT 0,
    chunk_count INTEGER DEFAULT 0,
    indexed_at REAL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_plan_docs_md5 ON plan_docs(md5);

CREATE TABLE IF NOT EXISTS plan_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doc_id INTEGER NOT NULL,
    ord INTEGER NOT NULL DEFAULT 0,
    heading TEXT DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    tokens INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_plan_chunks_doc ON plan_chunks(doc_id, ord);
```

#### 3.9.6 导出日志（可选，但建议）

```sql
CREATE TABLE IF NOT EXISTS audit_export_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_person_id INTEGER DEFAULT 0,
    purpose TEXT DEFAULT 'customer',
    filters_json TEXT DEFAULT '{}',
    total INTEGER DEFAULT 0,
    blocked INTEGER DEFAULT 0,
    created_at REAL
);
```

### 3.10 AI 调用与配置（现状缺口）

#### 3.10.1 配置

| 项 | 存放 | 说明 |
| --- | --- | --- |
| `ai_enabled` | `app_meta` | 总开关，默认关 |
| `ai_base_url` | `app_meta` | OpenAI 兼容根地址，如 `https://api.deepseek.com/v1` |
| `ai_model` | `app_meta` | 模型名 |
| `ai_timeout_ms` | `app_meta` | 默认 25000 |
| `ai_max_tokens` | `app_meta` | 默认 1500 |
| `ai_key` | **环境变量 `PERFBOX_AI_KEY` 优先**；无环境变量时允许 `app_meta` 加密/明文存 | 接口只返回 `sk-****abcd`；日志/异常统一脱敏 |
| `ai_plan_dir` | `app_meta` | 默认 `/data/exports/feishu/plan` |

- 设置页 `AI 设置` 仅 admin 可见；保存时若 key 为空且原来有值，表示「不修改」。
- 「测试连接」只发送固定一句话，不发送业务数据。
- 未配置/401/403 → 所有任务标 `unaudited`，抽屉提示原因；不影响建单、执行、导出以外的其他功能。

#### 3.10.2 调用

- 协议：`POST {base_url}/chat/completions`，`Authorization: Bearer <key>`；stdlib `urllib.request`，超时 25s。
- `temperature=0.1`，`response_format={"type":"json_object"}`（不支持的供应商降级为「只输出 JSON」提示）。
- 单次请求内容：缺陷结构化字段 + 关联用例标题/预期/需求出处 + top 5 策划案块（每块 ≤600 字）+ 固定 JSON schema 说明。**不发送整篇策划案、不发送无关缺陷。**
- 重试：429/5xx/超时重试 2 次（1s、4s 退避）；401/403 不重试，直接标未审计并提示配置。
- 并发：worker 单线程串行（SQLite + 内网，量小足够）；`ai_jobs` 保证重启不丢。
- 成本控制：内容哈希去重；同一缺陷 10 分钟内不重复审；批量上限（每批 apply 触发的重审最多 200 条，超出排队）。

#### 3.10.3 Prompt 约定（版本化）

- `prompt_version='bug-audit-v1'` 落库，便于回溯为什么当时判不合格。
- System：角色、五个维度定义、blocker 枚举、禁止编造、只输出 JSON。
- User：JSON 输入（缺陷 + 用例 + 引用块）。
- 输出后做 schema 校验与引用校验；不合格的输出不入库为主结论，记 `error`。

#### 3.10.4 本地预检（不依赖 AI，必须有）

即使 AI 不可用，也能给出确定性的结构化检查：

- 标题长度/空/模糊词；
- 描述里是否有编号步骤、是否出现「预期」「实际」；
- 版本/模块/工位/复现率/日志录像的有无（来自结构化字段）；
- 关联用例是否存在、`expected` 是否为空、`requirement_ref` 是否为空。

本地预检结果存 `bug_audits.local_json`，抽屉里展示为「本地检查」，供审核人人工通过时参考。**它不改变 `unaudited` 状态**，避免「没调 AI 却显示通过」。

### 3.11 权限

| 操作 | admin | lead | tester |
| --- | --- | --- | --- |
| 看审计列/抽屉 | ✅ | ✅ | ✅（仅自己可见范围） |
| 重新审计 | ✅ | ✅ | ✅（自己提交的） |
| 退回修改 | ✅ | ✅ | ❌ |
| 人工通过/覆盖/依据确认 | ✅ | ✅ | ❌ |
| 导出送客户 | ✅ | ✅ | ✅（受闸限制） |
| AI 设置 | ✅ | ❌ | ❌ |
| 策划案索引状态 | ✅ | ✅ | ❌ |

- 后端复用 `_bug_visible()` 的可见范围（tester 只能看自己提交/负责/回归的缺陷，`server/testapi.py:968-980`）。
- 「审核人」在现有角色里没有独立角色，本方案映射为 `lead/admin`；如果客户要求独立「审核员」角色，需要新增角色（§5）。

### 3.12 边界与失败兜底

| 场景 | 表现 | 兜底 |
| --- | --- | --- |
| AI 未配置 | 全部未审计 | 人工通过路径可用；设置页引导配置 |
| AI 超时/429/5xx | 未审计 + 原因 | 自动重试 2 次；之后人工重试 |
| AI 返回非 JSON | 未审计 + `invalid_json` | 不把半截文本当结论 |
| AI 编造章节 | 引用校验失败 | 降级 `vague`，标 `citation_invalid`，不展示假引用 |
| 无策划案全文 | 依据统一缺失 | 模式 B；人工确认放行 |
| 策划案有全文但检索不到 | 依据缺失 | 抽屉显示「已尝试检索，无相关段落」 |
| 缺陷描述 8000 字上限 | 截断风险 | 审计只取前 4000 字 + 提示「描述过长，建议精简」 |
| 缺陷被删除 | 任务取消 | 导出/列表不显示；审计记录保留 |
| 缺陷内容在审计中被编辑 | 旧审计过期 | 内容哈希不一致 → 按未审计，自动重投 |
| 用例 revision 更新 | 关联缺陷依据过期 | 批量投递重审（上限 200），标「依据待重审」 |
| 并发人工操作 | 后写覆盖 | 以最新 `bug_audits` + 最新 action 时间为准；actions append-only |
| 导出 10000 条上限 | 现有行为 | 先缩范围；预检同样受上限约束 |
| 模型费用失控 | — | 每日审计上限（可配置，默认 2000 次）；超限排队并提示 |
| 内网无外网 | 调用失败 | 标未审计，不阻塞其他功能；支持内网兼容网关地址 |

### 3.13 验收标准

1. 手工新建缺陷后 1 分钟内出现「审计中 → 通过/建议补充/不合格/未审计」之一；建单接口响应不被 AI 拖慢。
2. 执行失败自动建单的每条缺陷都生成审计任务；同一 `(run_id, client_uid)` 重试不会重复审计。
3. 编辑描述后旧审计立即标记过期（列表显示「审计中/未审计」），完成后更新分数。
4. 五个维度都有结论和至少一句问题/建议；必要信息 chips 与结构化字段一致（无 run 的手工单不显示「工位」为已具备）。
5. 未配置 AI 时：全部未审计，抽屉显示本地检查结果；人工通过（填理由+依据结论）后可导出。
6. 审核人覆盖「不合格」：列表标签保留不合格 + 人工角标；hover 显示操作人/时间/理由；刷新后仍在。
7. 依据模式 B 下：所有缺陷依据=缺失；人工确认（填说明）后依据闸放行；未确认时导出被拦。
8. 模式 A 下：能给出 doc/章节/原文引用；引用必须是策划案原文子串；伪造引用会被降级。
9. 导出时存在 1 条不合格 + 1 条未审计 + 1 条依据待确认：接口 409，文件不生成；弹窗计数与列表一致。
10. 修复上述 3 条后再次导出：成功生成 xlsx，内容与现有 21 列一致（不混入审计内部列）。
11. 建议补充不拦导出，但前端有提示。
12. 测试员不能调用覆盖/人工通过接口（403）；只能看自己可见的缺陷审计。
13. AI 超时/401 后：任务进入失败队列，缺陷仍可人工处理；服务重启后队列继续。
14. 用例同步修改了缺陷关联用例的 expected：未关闭缺陷被投递重审；已关闭缺陷不重审（可配置）。
15. 审计历史能看到每次状态/分数变化和全部人工动作，顺序正确。

### 3.14 隐私与合规

- 发送到外部模型的内容包含缺陷描述、用例预期、策划案片段，可能含未公开玩法；上线前必须确认客户允许出网/允许使用该模型（§5）。
- 只发必要片段，不发整篇策划案、不发人员账号/工号、不发录像/日志原文。
- 日志脱敏：`Authorization`、`api_key`、`key` 一律不落日志；异常信息截断。
- 审计结论是内部质量信息，不写进送客户 Excel。
- 人工覆盖必须留理由，避免「静默放行」；导出日志保留操作人和筛选条件。

---

## 4. 两个功能的联动

这两个功能不是各做各的，联动点有三处：

### 4.1 用例预期是缺陷审计的依据之一

- 缺陷通过 `case_id` 关联用例；审计输入包含用例的 `expected`、`requirement_ref`、模块。
- 预期依据仍然以策划案原文为准；用例预期只是「测试侧已认可的预期」，不能替代策划案引用，但可以作为 `explicit` 的佐证之一。
- 如果用例 P=`已采纳`，说明这条预期刚被人复核过，审计可以在「预期/实际明确」维度加分，但**不能因此跳过策划案依据判断**（两件事）。

### 4.2 用例同步会改变缺陷依据的有效性

- 功能一应用 revision 后，若某条用例的 `expected` 变化：
  - 找到 `bugs.case_id` 指向该用例（或该用例的历史行）且状态未关闭/未拒绝的缺陷；
  - 把这些缺陷的审计标记为「依据待重审」，投递重审任务（每批上限 200，去重）；
  - 列表显示「依据待重审」，导出按未审计处理，直到重审完成或人工确认。
- 若只是 P/Q 或备注变化，不触发重审。
- 审计记录里保存当时使用的 `case_revision_id`，可以回答「这条结论基于哪一版用例」。

### 4.3 质量门禁共享同一个「客户可交付」概念

- 缺陷导出走审计闸；
- 未来如果执行结果导出也要送客户，可以复用同一套「可交付」判定（本期不做，避免范围膨胀）。

---

## 5. 待确认依赖（不自行编造）

| # | 待确认 | 为什么必须确认 | 方案里的临时处理 | 阻塞程度 |
| --- | --- | --- | --- | --- |
| D1 | **百变贪吃蛇策划案链接/全文**还没给，Hermes 暂时导不了 | 决定「预期依据」是模式 A 还是 B | 两种模式都实现；默认按 B 上线，plan 目录出现文件自动切 A | 阻塞模式 A，不阻塞上线 |
| D2 | PerfBox 项目还没建，项目名/版本名待定 | 首次导入要建项目/版本，不能写死 ID | 向导里填名称，默认项目「百变贪吃蛇」、版本「v1.0」（与 `create_project` 一致），不绑定 ID | 不阻塞 |
| D3 | Hermes 导出的 JSON **真实结构**（是否含表头、sheet 名、exported_at、是否 `rows/values`、是否原子写） | 解析层不能靠猜 | 兼容三种形态 + 表头识别 + 原子写约定；以样例为准 | 阻塞解析器定稿 |
| D4 | 宿主机实际部署目录是否就是 `/opt/perfbox/data`（compose 用的是 `./data:/data`） | 目录映射错了读不到文件 | 只认容器内 `/data/exports/feishu`，可通过环境变量覆盖 | 阻塞联调 |
| D5 | 「现有 DeepSeek/OpenAI 兼容客户端和 AI 设置」在哪 | 当前工作区没有；可能在未提供的 `public-https` 分支 | 新增最小客户端 + `app_meta` 配置；若已有则替换调用层 | 阻塞功能二开发 |
| D6 | 是否允许缺陷内容/策划案片段出网到模型供应商；用哪个模型/网关；key 谁提供 | 合规与网络审批 | 默认关闭 AI，未配置=未审计；支持内网兼容地址 | 阻塞功能二上线 |
| D7 | 「导出送客户」具体指哪个入口：现有 `bugs/export`、`results/export`，还是另有交付流程 | 闸门装错地方等于没装 | 先装 `bugs/export`；results 不动 | 阻塞功能二验收 |
| D8 | 历史缺陷（上线前已存在的）是否要一次性补审/豁免 | 否则上线第一天所有历史缺陷都未审计，导出全被拦 | 建议设 `audit_gate_from` 时间点，之前创建的缺陷标「历史未审计」不拦；编辑后重新纳入 | 阻塞上线策略 |
| D9 | P/Q 是否只在飞书维护，PerfBox 只读？要不要回写 P/Q？ | 回写涉及飞书权限、冲突合并，工作量翻倍 | 只读展示，不回写；P/Q 以导出文件为准 | 影响范围 |
| D10 | 用例类型（`func/perf/other`）统一算什么；P3 映射到 3 是否可接受 | 562 条全落「其他」会影响用例页筛选 | 建议全 `func`，`priority_raw` 保 P0-P3；P0→1、P1→2、P2→3、P3→3 | 影响体验 |
| D11 | 删除用例时若有未执行任务：取消任务还是保留？ | 影响执行端任务列表 | 默认不勾选删除，必须显式确认「同时取消未执行任务」 | 影响验收 |
| D12 | 缺陷是否需要新增「截图上传」和结构化「复现步骤/预期/实际」字段 | 当前只有 description，审计精度受限 | 本期按纯文本审计；截图项按「不存在」处理 | 影响审计质量 |
| D13 | 飞书表 R-T 无表头列到底是什么（截图为 P/Q，R-T 未给样例） | 可能是有效数据，也可能是导出脏列 | 本期忽略 + 警告；确认后再加映射 | 不阻塞 |
| D14 | 「审核人」是否要独立角色（现有只有 admin/lead/tester） | 覆盖权限给谁 | 暂映射 lead/admin | 影响权限设计 |
| D15 | 每日同步的执行时间、是否要失败告警（企业微信/飞书通知） | 无人看差异页时批次会堆积 | 默认每 10 分钟扫描、每日首个新文件生成批次；只在页面显示角标 | 不阻塞 |

---

## 6. 风险清单

| # | 风险 | 影响 | 概率 | 应对 |
| --- | --- | --- | --- | --- |
| R1 | 导出加闸后，历史缺陷全部未审计，导致「一条也导不出去」 | 业务中断、用户抵触 | 高 | 上线前定 D8：历史缺陷豁免/批量补审；先灰度到 lead，再放开 tester |
| R2 | 把 `bugs/export` 当送客户入口，但实际交付走别的系统 | 闸门形同虚设 | 中 | 先确认 D7；如另有入口，把判定函数复用到那个入口 |
| R3 | 飞书 JSON 结构/表头变动，同步天天报错 | 信任度下降 | 中 | 表头别名映射、批次失败可见、错误行可导出；契约写进 Hermes 交付说明 |
| R4 | 「待复核→已采纳」被误判为无变化，内容永远不更新 | 数据静默落后 | 中 | 双哈希 `last_seen/applied`（§2.7.1），列入验收 12 |
| R5 | 编号体系重编被当成 562 条删除+新增 | 误删、任务全乱 | 中 | 阈值阻断 + admin 二次确认；默认不自动应用删除 |
| R6 | 合并单元格继承错模块，562 条模块大面积错位 | 统计/筛选用错 | 中 | 只在模块列为空且 key 非空时继承；预览黄色标记；可关掉继承 |
| R7 | 版本副本数量膨胀（每条修改一份副本） | 用例页重复、查询变慢 | 中 | 复用现有副本语义（同基线只保留一份副本，后续原地改）；索引 `(version_id, case_no)` |
| R8 | AI 判「不合格」但人认为没问题，反复覆盖 | 审核疲劳、闸门被绕过 | 高 | 阈值可调、blocker 枚举可解释、覆盖留痕、每周抽样复盘；不要把 minor 判成 blocker |
| R9 | 模型编造策划案章节 | 假依据进结论 | 中 | 引用必须是原文子串 + 服务端校验；不合格降级 |
| R10 | 策划案全文过期（V2.3 当 V2.4 用） | 依据错误 | 中 | 文件名/头部版本号入库；抽屉显示引用文档版本；过期提醒 |
| R11 | 审计把未公开玩法发给外部模型 | 合规风险 | 低-中 | 默认关闭；出网审批；只发片段；支持内网网关 |
| R12 | 562 条 revision 日积月累撑大 SQLite | 备份/查询变慢 | 低 | 体积估算可控；预留按时间归档策略（本期不做） |
| R13 | 同步应用与执行端同时写库，SQLite 锁冲突 | 偶发 503 | 中 | `BEGIN IMMEDIATE` + 短事务 + 重试提示；避免在 apply 里调用网络 |
| R14 | 用例 revision 变更触发大量重审，费用/队列暴涨 | 成本、延迟 | 中 | 每批上限 200、去重、只重审未关闭缺陷；每日上限可配 |

---

## 7. 分阶段实施建议

> 只给阶段与退出标准，不给工期；具体排期由开发评估。

### 阶段 0：数据契约与解析器（无 UI）

- 交付：`feishu_sync.py` 的解析/校验/diff 纯函数；用真实 JSON 样例做 fixture；dry-run 接口或脚本；17 列映射表定稿。
- 退出标准：562 行样例能稳定解析出 562 条；缺列/重复键/合并单元格/额外列四类边界有可复现结果；基线不被写。
- 依赖：D3、D13。

### 阶段 1：首次导入 + P/Q 展示

- 交付：`case_sources` / 批次表 / `cases` 增列 / `case_revisions` r1；导入向导 4 步；项目+基线+v1.0 落库；用例页复核列/筛选。
- 退出标准：§2.14 的 1-8 全过；现有 Excel 导入回归通过。
- 依赖：D2、D10。

### 阶段 2：每日同步 + 差异确认 + 变更历史

- 交付：目录扫描线程、`case_sync_state`、差异页、逐条勾选、digest 应用、revision 时间线；删除与任务冲突处理。
- 退出标准：§2.14 的 9-18 全过；重点验证「待复核第二天采纳」和「删除有任务」。
- 依赖：D4、D9、D11。

### 阶段 3：审计后端 + 列表展示

- 交付：`bug_audits` / actions / jobs；AI 客户端与配置；本地预检；模式 B 依据缺失；列表审计列/筛选；抽屉（不含覆盖）。
- 退出标准：§3.13 的 1-5、9、11、13 全过；AI 关闭时功能可用。
- 依赖：D5、D6、D12。

### 阶段 4：导出闸 + 人工覆盖 + 依据确认

- 交付：导出前统一判定、409 拦截、拦截弹窗、覆盖/人工通过/依据确认、留痕、导出日志；模式 A 检索与引用校验。
- 退出标准：§3.13 的 6-10、12、14-15 全过；历史缺陷策略落地。
- 依赖：D1、D7、D8、D14。

### 阶段 5：联动与运营

- 交付：用例 revision 触发缺陷重审；策划案更新提示；审计统计（合格率/覆盖率/人工覆盖率）；告警。
- 退出标准：§4.2 场景可复现；连续 2 周审计失败率 <5%；人工覆盖率可解释。
- 依赖：阶段 2/4 稳定。

**建议顺序理由**：功能一的解析和基线导入不依赖 AI，先落地能立刻减少手工导 Excel；功能二的闸门会改变现有导出行为，放在后面，等审计质量和历史策略验证过再开。

---

## 8. 附录

### 8.1 状态色（与现有 PerfBox 风格一致）

| 语义 | 建议色 | 用法 |
| --- | --- | --- |
| 通过 / 已采纳 / 明确 | 绿 `#f0fdf4 / #15803d / #bbf7d0` | 标签 |
| 建议补充 / 待复核 / 存疑 | 黄 `#fffbeb / #b45309 / #fde68a` | 标签 |
| 不合格 / 不采纳 / 缺失 | 红 `#fef2f2 / #b91c1c / #fecaca` | 标签 |
| 未审计 / 无 | 灰 `#f8fafc / #64748b / #e2e8f0` | 标签 |
| 主色 / 链接 | 蓝 `#2563eb` | 按钮、选中 |
| 页面底色 | `#f5f7fa` | body |

### 8.2 飞书 17 列 → 现有字段速查

| 飞书列 | 现有字段 | 新增字段 |
| --- | --- | --- |
| 全局编号 | `case_no` | `source_key` |
| 原编号 | — | `source_no` |
| 线别 | `module_l1` / `suite` | — |
| 所属模块 | `module_l2` | — |
| 子功能 | `module_l3` | — |
| 用例标题 | `title` | — |
| 优先级 | `priority` | `source_meta.priority_raw` |
| 前置条件 | `precondition` | — |
| 测试步骤 | `steps`（JSON 数组） | — |
| 预期结果 | `expected` | — |
| 追溯需求点 | `requirement_ref` | — |
| 数值标注 | — | `source_meta.value_note` |
| 备注（假设/待确认） | —（**不要用 `overlap_refs`**） | `source_meta.note` |
| 执行状态 | — | `source_meta.exec_status` |
| 执行方式 | — | `source_meta.exec_method` |
| 复核状态 | — | `review_state` |
| 复核建议 | — | `review_note` |

### 8.3 术语

| 术语 | 含义 |
| --- | --- |
| 稳定键 | 全局编号；跨天、跨版本不变，用来判断「同一条用例」 |
| 批次 | 一次同步尝试（preview/applied/ignored/superseded/failed） |
| 差异项 | 批次里的一条新增/修改/删除/无变化/错误 |
| revision | 用例内容的一次完整快照，按「项目 + 全局编号」递增 |
| 版本副本 | 版本视图里从基线复制出来、承载本版修改的 `cases` 行 |
| P/Q | 飞书 P 列复核状态 / Q 列复核建议 |
| 模式 A / B | 有策划案全文 / 没有全文 |
| 描述闸 / 依据闸 | 导出前的两道检查：审计状态、预期依据 |

### 8.4 原型页面清单（`prototype.html`）

| 编号 | 页面/弹层 | 覆盖需求 |
| --- | --- | --- |
| UI-1 | 用例页（含复核列、来源列、同步入口） | P/Q 展示 |
| UI-2 | 飞书导入向导（4 步） | 表头校验/预览/错误行 |
| UI-3 | 同步差异确认（统计、筛选、逐条勾选、字段新旧值） | 新增/修改/删除、P/Q、逐条确认 |
| UI-4 | 用例变更历史（时间线 + 快照对比） | 变更历史 |
| UI-5 | 缺陷列表（描述审计列、预期依据列、筛选） | 审计列 + 分数 |
| UI-6 | 审计详情抽屉（五维、chips、问题点、改写、引用、留痕） | 详情抽屉 |
| UI-7 | 导出拦截弹窗 | 导出拦截提示 |
| UI-8 | 人工覆盖 / 人工通过弹窗 | 人工覆盖/留痕 |

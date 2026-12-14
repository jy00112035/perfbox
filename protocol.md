# PerfBox 消息协议 v1.0

单条 WebSocket **文本帧**（UTF-8 JSON），无分片、无扩展；Server 出站帧不 mask，客户端帧必须 mask，均由 `common/ws.py` 处理。HTTP 与 WebSocket 复用同一个端口。

**v0.2 变化（多设备）**：Server 按 `device` 分片维护每台设备独立的会话 / 样本 / 事件 / 控制通道；`hello`、`sample`、`label` 必须带 `device`；Viewer 指令可带 `device` 定向到某台设备，缺省作用于该 Viewer 当前聚焦的设备。

**v0.3 变化（错误采集 + 自动升级）**：新增 Agent → Server 的 `errors` 消息（logcat 错误按指纹聚类后批量上报，与样本共用 seq/spool/ack 通道，断网补传与重放均幂等）；Server 新增 `/api/errors`（聚合统计）、`/api/version`、`/api/update`（执行端启动时哈希比对自动升级，只下发 agent/ 与 common/ 的 .py）。

**v0.4 变化（测试用例管理与执行）**：新增 `/test.html` 测试管理页与 `/api/test/*` 一组 HTTP 接口（用例 / 分配 / 执行结果 / 工位人员 CRUD、run 生命周期、视频分段上传与 Range 点播）；`runs` 表新增 `assignment_id`、`pkg` 等列，`sessions` 新增 `case_run_id`；视频按 run 分段存放并按整组做过期清理。WebSocket 帧格式与消息类型不变。

**v0.5 变化（run ↔ 会话 ↔ 录制端打通）**：run 开工时由 Server 新建性能会话并写入 `sessions.case_run_id`，结单时关闭会话；结果页性能汇总改为 `session_perf_summary()` 真实取数，结果行带看板回放深链 `/?token=..#session=<id>`。新增 `/ws?role=recorder&token=` 录制端角色（录制 APK），Server 下发 `rec_start` / `rec_stop` / `rec_cancel`，录制端回 `rec_event` 并上报带 `station_id`/`device` 的 `hello`；断线期间未确认的指令在重连后补发，已确认的 `stop` 不重复下发。另外：同一端口已有监听时第二实例直接报错退出（防止两个 Server 静默分走请求）。

**v0.6 变化（项目与版本 P1）**：新增 `projects`、`project_versions`、`version_pull_items`、`version_case_changes` 四张表；`cases` 补 `project_id`/`version_id`/`case_no`/`owner_kind`/`baseline_case_id`/`case_type`/`case_type_raw`，`assignments`/`runs` 补 `version_id`。启动时幂等种子「体感游戏 A / 基线 / v1.0」，并把存量 `version_id=0` 的用例、分配、run 回填到首项目基线。`bootstrap` 增加 `projects`/`versions`；用例、分配、结果查询支持 `version_id` 过滤。WebSocket 帧格式与消息类型不变。

**v0.7 变化（项目与版本 P2）**：`cases` 补三级模块 `module_l1/l2/l3`（启动时把 `module_l1` 为空且 `suite` 非空的存量行回填为 `suite`），`assignments` 补 `station_id`。新增版本内维护接口（建版本、拉取/追加、未纳入清单、差异四计数、恢复剔除）与分配预览；`PUT/DELETE /cases/<id>` 带发布 `version_id` 时进入版本内维护（复制修改 / 本版不要）。分配页改为「三级模块树 + 类型筛选（并且关系）+ 分页 + 跨页勾选」，**基线不可分配**，只能从发布版本分配，判重键为 `version_id + case_id + person_id + station_id`。WebSocket 帧格式与消息类型不变。

**v0.8 变化（App 更新，服务端）**：`runs` 补 `executor_version/executor_code/recorder_version/recorder_code`（开工可选上报、结果页回显，旧版留空/0）。新增 `/api/test/app/version`、`/api/test/app/download/<app>/<file>`（支持 Range）、`/api/test/app/report`；清单/APK 放在 `server/apks/<app>/`，由 `tools/publish_apk.py` 发布并维护 `index.json`。App 版本号 `x.y.z` 各自独立、只增不减，强制策略只由服务端下发。WebSocket 帧格式与消息类型不变。

**v0.9 变化（Excel / CSV 用例导入 P3）**：`cases` 补 `test_item/design_method/coverage/body_action/test_data/overlap_refs/requirement_ref`（16 列映射的其余文本列，旧行空串）。新增 `GET /api/test/cases/import/template` 与 `POST /api/test/cases/import`（multipart，先 `dry_run=1` 预览、再带 `digest` 提交）。**导入只写基线**，发布版本的用例仍只能从基线拉取；导入行与手工新增一样参与三级模块树、类型筛选与分配生效集解析。`.xlsx` 用标准库 `zipfile + ElementTree` 解析，不引入第三方依赖。WebSocket 帧格式与消息类型不变。

**v1.0 变化（复测保留历史 P4）**：`runs` 补 `rerun_of`（指向上一有效 run，旧行空串，启动时幂等迁移）。新增 `POST /api/test/assignments/<id>/rerun`（对已跑完的分配再开一次 run）、`GET /api/test/results/history?case_id=`（按用例翻历史）、`GET /api/test/runs/completed?person_id=&date=`（执行端问「某人今天跑完哪些」）。结果列表默认 `latest=1`：**同一版本 + 同一用例 + 同一执行人**只留最新一条，不同人各一行；行内新增 `attempt/attempts/is_latest/rerun_of`。作废 run 不算一次复测、不进历史、不占编号。`tasks` 的 `done_today` 改为按 `ended_at` 统计，与 completed 列表一致。WebSocket 帧格式与消息类型不变。

**v1.1 变化（run 日志采集，可选、默认关闭）**：`runs` 新增 `log_state/log_segments/log_bytes/log_error`，新增 `run_log_segments` 段元数据表；日志正文按 run 段存 `server/logs/<run_id>-<NN>.log.gz`（gzip）。新增 Agent 下行 `log_start` / `log_stop`、上行 `log_event`，以及 `POST /api/test/log/upload`、`GET /api/test/log/<file>`、`DELETE /api/test/logs/<run_id>` 三个 HTTP 接口。功能由 `--run-logcat-devices` 控制，**默认空 = 关闭**；关闭时不下发任何 `log_*` 消息、不产生日志文件。日志配额独立于视频：`--log-days 14`、`--log-gb 30`、`--log-max-mb 50`。结果行新增 `logs` 字段。

**v1.2 变化（分配互斥）**：**同一版本内一条用例只归一个人**。`assignments/preview` 增加 `taken` / `taken_by`（已被其他执行人待办的条数与归属），`will_assign = total - already - taken`；`assignments` 创建时同样跨执行人判重，被拒的进 `conflicts`（不写库），换工位重分时同人同用例的旧待办自动置 `state=2` 并列入 `moved`。`GET /api/test/tasks` 支持 `station_id`（只返回该工位待办，未带时退回全部工位）并按用例去重，执行端列表可按 `station_name` 显示工位。WebSocket 帧格式与消息类型不变。

**v1.2 日志口径（只保留 fail）**：执行中照常采集；`POST /api/test/runs/<id>/result` 提交 **pass** 时服务端在**同一请求内**下发 `log_stop{discard:true}` 并整组删除该 run 的日志段，`runs.log_state='discarded'`（`log_segments/log_bytes=0`），不等采集端确认；`fail` 保留并照常对账为 `uploaded/partial`。pass 之后的迟到段上传一律 409 `log_discarded`（已落盘也会删除），迟到的 `log_event(stopped)` 不会把状态改回 `uploaded`。断网/超时/未结单的 run 不预删，补传后按最终结果处理。结果行 `logs.state='discarded'` 在页面上显示「不保留」，不显示为丢文件。历史日志不回溯删除。

**v1.3 变化（工位账号收敛）**：配对码整体删除（`/api/pair/redeem` 与 `/api/test/pair/codes*` 全部 404，老库 `pair_codes` 表只读保留）。设备自助接入唯一入口为**工位账号**：`POST /api/test/device/accounts` 不选工位时自动建同名工位（`device` 占位 `unbound-<账号>`，采集端 hello 自动回填真实序列号），可配默认执行人；`POST /api/device/login` 登录换长期 token（同账号同用途踢旧、跨用途共存、连错 5 次锁 5 分钟）。三端 UI 收敛为「工位账号登录 + 一个服务器地址回落」，token / 端口 / 配对码输入全部退场；共享 token 仅作内网兼容，公网部署应随机生成且不用于接入。WebSocket 帧格式与消息类型不变。

## 端点

| 路径 | 用途 |
|---|---|
| `GET /ws?role=agent&token=xxx` | 执行机 Agent 上行 |
| `GET /ws?role=viewer&token=xxx` | 浏览器看板订阅 / 下发指令 |
| `GET /ws?role=recorder&token=xxx` | 录制端 APK（录音录屏那台手机）：上行 `hello` / `rec_event`，下行 `rec_start` / `rec_stop` / `rec_cancel` |
| `GET /` `/app.js` `/style.css` | 静态看板 |
| `GET /api/health` | 健康检查（含 `devices` 概要） |
| `GET /api/devices` | 可见设备列表（agent_id / 在线状态 / 当前包名 / 应用名 / 样本数）。在线设备 + 离线未满 10 分钟的才返回，更久的历史会话只存在于会话列表 |
| `GET /api/sessions` | 会话列表（含样本数）与当前设备状态 |
| `GET /api/labels` | 应用名映射 `{包名: 显示名}` |
| `GET /api/history?session=<id>` | 历史样本 + 事件 + 错误，用于回放；另带 `video`（录像回放用，见下） |
| `GET /api/errors?session=<id>` | 错误统计：`total`（条数）、`summary`（按指纹聚类的 Top，含首末时间与完整栈）、`series`（每分钟错误率序列） |
| `GET /api/csv?session=<id>` | 导出会话 CSV（带 UTF-8 BOM） |
| `GET /api/version` | `{hash, ts}` — Server 本机 agent/common 代码的内容哈希（执行端自升级的比对基准） |
| `GET /api/update` | 一个 zip，只含 `agent/*.py` 与 `common/*.py`；执行端启动时哈希不一致则下载覆盖后重启一次 |
| `GET /test.html` `GET /test.js` | 测试用例管理页（用例 / 分配 / 结果 / 工位人员四个 Tab）；页面本身不需要 token，页面内请求会带 `?token=` |
| `* /api/test/...` | 测试平台接口（见下节），**必须带 `?token=`**，不匹配返回 401 `bad_token` |

token 不匹配时 `/ws` 返回 HTTP 401，不升级。

## 测试平台 HTTP 接口（v0.5）

纯 JSON（`POST`/`PUT` 请求体 `application/json`，上限 1 MB）；上传接口除外。所有 `/api/test/*` 先校验 `?token=`，失败 401。错误统一 `{"error":"<code>","message":"<人类可读>"}`。

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/api/test/bootstrap` | 人员 / 工位（含 Agent 在线状态、录制端在线状态、当前包名）/ 可用设备 / `projects` / `versions` / `upload.max_bytes` / `server_time`；执行端用 `stations[].agent_online` / `recorder_online` 渲染常驻连接状态区 |
| `GET` | `/api/test/projects?all=` | 项目列表，含 `case_count/version_count/last_activity/active`；默认只回启用中的项目，`all=1` 连停用一起回（历史仍可查） |
| `POST` | `/api/test/projects` | 新建项目 `{name}`（只填名字）：自动建好「基线」与 `v1.0`，响应 `{project,baseline,version}`；同名 409 `project_exists` |
| `PUT` | `/api/test/projects/<id>` | 改名 / 停用 / 启用：`{name?,active?,code?,note?}`；停用是软停用，不删历史 |
| `GET` | `/api/test/projects/<id>/versions?state=` | 某项目的版本列表，含 `case_count/diff_total/unpulled/state`（基线 `diff_total=0`）；缺项目 404 `project_not_found` |
| `GET` | `/api/test/versions?project_id=&state=` | 版本列表（`kind=baseline` 为基线，含 `pulled_count` 与 `case_count/diff_total/unpulled`） |
| `PUT` | `/api/test/versions/<id>` | 改名 / 归档 / 恢复：`{name?,note?,state:"active" 或 "archived"}`；基线不可归档（400 `baseline_not_archivable`），归档不删数据 |
| `GET` | `/api/test/cases?q=&suite=&enabled=&limit=&offset=&page=&page_size=&project_id=&version_id=&case_no=&case_type=&nodes=&include_dropped=` | 用例列表 + `total`/`page`/`page_size`；带 `version_id` 时按生效集解析（基线=自身 + 存量 0 行；发布版本=已拉取 − 已删 + 新增/修改）；`case_type`（`func/perf/other`）、`nodes`（JSON 三元组，如 `[["冷启动","",""]]`，空层级=通配）与其它条件为「并且」；`include_dropped=1` 额外显示本版剔除的基线行 |
| `GET` | `/api/test/cases/tree?version_id=&case_type=&q=&enabled=` | 三级模块树（`tree[].path/count/children` + `total`）；只含有内容的模块，缺层归「未分类」 |
| `GET` | `/api/test/cases/types?version_id=&nodes=&q=&enabled=&suite=` | 类型计数 `types[] = [{key:all/func/perf/other,label,count}]`，与模块选择同时生效 |
| `GET` | `/api/test/cases/ids?version_id=&case_type=&nodes=&q=&enabled=&suite=` | 当前筛选结果的全部 id（分页外的「全选筛选结果」用） |
| `GET` | `/api/test/cases/<id>/impact` | 该基线行被哪些发布版本继承（`versions[]`），保存前提示影响面 |
| `POST` | `/api/test/cases` | 新建用例（`title` 必填，`steps` 数组 1..100 条、每条 ≤500 字，`priority` 1..3；可选 `case_no`、`case_type`、`module_l1/l2/l3`、`test_item`、`design_method`、`coverage`、`body_action`、`test_data`、`overlap_refs`、`requirement_ref`、`project_id`、`version_id`，缺省落基线）；编号非空时项目内唯一（忽略大小写），重复 409 |
| `GET` | `/api/test/cases/import/template` | 下载 16 列导入模板（`.xlsx`，含一行示例） |
| `POST` | `/api/test/cases/import?dry_run=&mode=&digest=&project_id=` | multipart 字段名 `file`，上传 `.xlsx`/`.csv` 导入基线；`dry_run=1` 只预览，提交带预览返回的 `digest`；见下「用例导入」 |
| `PUT` `DELETE` | `/api/test/cases/<id>` | 基线视图：`PUT` 直接改基线（返回 `affected_versions`），`DELETE` 软删 `enabled=0`。带发布 `version_id`：`PUT` 把基线行复制为版本行（`owner_kind=version`，`op=modify`），`DELETE` 记 `drop`（**仅已拉取的条目**，否则 400 `case_not_pulled` / `drop_added_not_allowed`） |
| `POST` | `/api/test/cases/<id>/restore` | 撤销「本版不要」：`{version_id}`，删除该版本的 `drop` 记录 |
| `POST` | `/api/test/versions` | 新建发布版本 `{project_id,name,case_ids?,source_version_id?,note?}`；`case_ids` 默认全选基线，可只勾一部分；同名 409 `version_exists`；响应带 `diff` |
| `POST` | `/api/test/versions/<id>/pull` | 拉取基线用例 `{case_ids[]}`（只接受基线行），返回 `pulled/total/requested` 与 `diff` |
| `POST` | `/api/test/versions/<id>/append` | 从基线追加（语义同 `pull`，`append:true`），供「未纳入清单」使用 |
| `GET` | `/api/test/versions/<id>/unpulled` | 本版未纳入的基线用例 `{items[],unpulled,new,baseline_cutoff}`；`group=new` 为建版后基线新增的行 |
| `GET` | `/api/test/versions/<id>/diff` | 四计数 + 差异三栏：`pulled/added/modified/dropped/case_count/diff_total/unpulled/baseline_total` 与 `items{added,modified,dropped}` |
| `GET` | `/api/test/assignments?person_id=&state=&version_id=` | 分配列表 |
| `POST` | `/api/test/assignments/preview` | 分配前预览 `{person_id, case_ids[], version_id, station_id?}` → `{total,already,taken,taken_by[],will_assign,missing,version_id,version_name}`；`taken` 为已被**其他执行人**待办的条数（`taken_by` 给出归属），基线 400 `baseline_cannot_assign` |
| `POST` | `/api/test/assignments` | 批量分配 `{person_id, case_ids[], version_id, station_id?, due_at?}`；**必须指定发布版本**（基线 400 `baseline_cannot_assign`），不在版本生效集的 id 进 `invalid`；**同一版本一条用例只归一个人**：他人仍待办的进 `conflicts`（不写库），同人同工位重复进 `skipped`，换工位的旧待办自动置 `state=2` 并列入 `moved`；返回 `ids/skipped/invalid/conflicts/moved` |
| `DELETE` | `/api/test/assignments/<id>` | 无 run 时物理删除，有 run 时置 `state=2`（取消），返回 `deleted`/`cancelled` |
| `POST` | `/api/test/assignments/<id>/rerun` | 复测：对已跑完的分配再开一次 run（见下「复测与历史」） |
| `POST` | `/api/test/runs` | 开工：`{case_id, person_id, station_id, assignment_id?, pkg?, version_id?, executor_version?, executor_code?, recorder_version?, recorder_code?}`；工位占用返回 409 `station_busy`；响应带 `perf`、`session_id`、`perf_reason`、`recorder_online`；`version_id` 缺省取用例版本；版本字段缺省按空串/0 落库（旧版 App 兼容） |
| `POST` | `/api/test/runs/<id>/result` | 结单：`{status: pass|fail|skip|blocked, note?}`；`fail` 必须带 `bugs[]`（每条含 `title`、`severity`，以及下「缺陷字段」中的 `probability/probability_detail/environment`、`client_uid`）；关闭性能会话并下发 `rec_stop`；同状态重复 200 `duplicate:true`（不重复 stop），已结单改状态 409 `run_finished` |
| `POST` | `/api/test/runs/<id>/rec` | 手动录制控制：`{action: start|stop|cancel}`，也接受 `{"type":"rec","action":...}` 或 `{"type":"rec_start"}`；返回 `{ok, recorder_online, rec_state}` |
| `GET` | `/api/test/results?date=&person_id=&status=&case_id=&project_id=&version_id=&latest=&kind=&q=&page=&page_size=` | 结果列表（join 用例 / 人员 / 工位），含 `video`、`video_state`、`uploaded_bytes`、真实 `perf`（`session_perf_summary`）、`rec_state`、App 版本对账（`executor_version/executor_code/recorder_version/recorder_code`，未上报为空串/0）与看板深链 `replay`；`date` 按**结束时间落天**（仅 `status=running` 用开始时间）；`latest` 默认 1（同版本 + 用例 + 执行人只留最新），行内带 `attempt/attempts/is_latest/rerun_of`；`kind` 默认 `case`（回归 run 默认不出现，见「缺陷回归」）；`project_id` 与 `version_id` 都是严格筛选（可组合），版本选基线时也只匹配该基线版本；`q` 见下「记录页筛选与搜索」 |
| `GET` | `/api/test/results/history?case_id=&person_id=&version_id=&q=&include_voided=&page=&page_size=` | 按用例翻历史，按 `started_at` 倒序；作废 run 默认不出现（`include_voided=1` 才带出）；缺 `case_id` 400 `case_id_required`；`q` 同上 |
| `GET` | `/api/test/runs/completed?person_id=&date=&case_id=&version_id=&q=&include_voided=&page=&page_size=` | 某人某天跑完了哪些（按 `ended_at`，默认当天）；缺 `person_id` 400 `person_id_required`；`q` 同上 |
| `GET` | `/api/test/tasks?person_id=&station_id=&client_version=` | 某人待办 / 进行中 / 今日完成；带 `station_id` 只返回该工位待办，同一用例只出现一次（新分配优先）；`client_version` 低于 `0.3.16` 时不下发回归任务（见「缺陷回归」）；另返回 `regression_enabled`、`regression_done_today` |
| `GET` `POST` | `/api/test/persons` | 人员列表 / 新建 |
| `PUT` `DELETE` | `/api/test/persons/<id>` | 修改 / 停用（软删 `active=0`） |
| `GET` `POST` | `/api/test/stations` | 工位列表 / 新建。列表返回 `stations[]`（每行带 `agent_online` / `recorder_online`）、`devices[]`（可绑定设备：在线在前，最近 7 天出现过的离线设备在后并带 `last_seen`；更早的历史设备不列出）、`online_devices[]`（此刻在线的设备号）。新建要求 `device` 此刻在线，否则 400 `device_offline` / `unknown_device`；重复绑定 409 `station_device_exists`；失败时 `message` 是可直接展示的中文 |
| `PUT` `DELETE` | `/api/test/stations/<id>` | 修改 / 改绑（body 带 `device` 即改绑，新设备必须此刻在线，规则与新建相同）/ 删除（被 runs 引用时 409 `station_in_use`） |
| `POST` | `/api/test/stations/heartbeat` | 执行 App 工位心跳：身份同下（`X-PerfBox-Station` / `X-PerfBox-Person`），落 `station_heartbeats`；body 可省略，带了也会被读完丢弃（不参与判定），保证 HTTP/1.1 长连接不残留字节；缺身份 400 `station_required`，未知工位 404 `station_not_found`；返回 `{ok,station_id,last_beat,source,beat_count,online_seconds}` |
| `GET` | `/api/test/connections` | 连接总览：每个工位的采集端 / 执行 App / 录制手机在线状态与「多久前还在」；采集端带机器名 `agent_id`、来源 IP `remote`、多连接明细 `links[]`；录制手机带 `name/model/station_name`；见下「连接总览口径」 |
| `GET` | `/api/test/recorders` | 录制机列表。`?online=1` 只看在线，`?station_id=N` 只看绑定该工位的；每项 `{id,name,model,online,last_seen_ago_s,station_id,station_name,legacy}`，`station_name=""` 表示未绑工位（可跨工位），`last_seen_ago_s=-1` 表示从未记录 |
| `PUT` | `/api/test/recorders/<uid>` | 录制机改名，body `{name}`；空名 400 `name_required`，未知 uid 404 `recorder_not_found`；改名优先于 APK 上报的名字 |
| `GET` | `/api/test/home` | 首页车间地图：今日账 + 每台工位的方块状态、三路连接、正在跑与最近一次结果；见下「车间地图口径」 |
| `POST` | `/api/test/upload?run=<run_id>&seg=<n>` | multipart 流式上传，字段名 `file`（见下） |
| `GET` | `/api/test/video/<文件名>` | 视频点播，支持 `Range`（见下） |
| `POST` | `/api/test/log/upload?run=<run_id>&seg=<n>` | run 日志段上传（multipart：`file` + `pkg/lines/started_at/ended_at`）；同段重复 409 `already_uploaded`，run 已取消 409 `run_cancelled`；见下「run 日志采集口径」 |
| `GET` | `/api/test/log/<文件名>` | 日志段下载，`application/gzip`，文件名白名单防穿越；见下 |
| `DELETE` | `/api/test/logs/<run_id>` | 整组删除该 run 的全部日志段与段元数据，`log_state='deleted'`；见下 |
| `GET` | `/api/test/app/version?app=executor&code=10099` | App 更新清单：`latest{code,name,size,sha256,notes,mandatory,published_at}`、`update`、`mandatory`、`min_supported{code}`、`url`、`size`、`sha256`、`notes`、`policy`；见下「App 自动更新」 |
| `GET` `HEAD` | `/api/test/app/download/<app>/<file>` | APK 下载，`application/vnd.android.package-archive`，支持 `Range`（206/416）；文件名白名单 + 目录逃逸校验，否则 404 |
| `POST` | `/api/test/app/report` | App 上报下载/校验/安装失败（可选）：`{app,code,event,file?,detail?}` → 202，只记日志，不阻断 |

### 缺陷字段（M2 扩展 / 2026-11-27）

`bugs` 表与缺陷创建、更新、详情、列表接口统一支持下面三个字段；App 执行端提交 `bugs[]` 与网页手工新建用的都是同一套契约。

| 字段 | 类型 | 取值 / 长度 | 默认 |
|---|---|---|---|
| `probability` | 字符串枚举 | `always`(必现) · `high`(高概率) · `occasional`(偶现) · `rare`(极低) · `once`(仅遇到一次) · 空串(未标注) | 空串 |
| `probability_detail` | 可选文本 | ≤ 200 字，写具体次数（如「10 次中 3 次」） | 空串 |
| `environment` | 可选文本 | ≤ 500 字，机型 / 系统版本 / 包名版本等 | 空串 |

- 校验：`probability` 非空且不在枚举内 → 400 `probability_invalid`（创建、更新、`bugs[]` 提交、列表筛选 `?probability=` 一致）；两个文本字段超限按现有策略**截断**（200 / 500），不报错。
- 老数据：迁移只补列、不回填，历史缺陷 `probability` 为空串，界面显示「未标注」——不臆测当时是否必现。
- 自动带入：`environment` 留空且带 `run_id` 时，服务端用该次执行已有信息拼一份（工位 / 设备号 / 包名 / 项目版本 / 执行端与录制端版本）。服务端从未采集被测机的 Android 机型与系统版本，因此这部分需要测试人员补填。
- 列表：`GET /api/test/bugs?probability=` 可筛选；列表与详情响应额外带 `probabilities[]`（`{value,label}`）供界面渲染下拉。

### 缺陷回归（P2 / 2026-11-27）

把「缺陷修完后由谁复测」做成一条**独立于用例执行的回归任务**，不复用分配口径、不进执行统计。App 执行端与网页服务端共用下面这套契约。

**数据模型**：`assignments.kind`（`case` / `regression`）+ `assignments.bug_id`；`runs.kind`（`case` / `regression`）；`bug_events.event_type`（`state` / `regression`）+ `bug_events.run_id`。迁移走 `_ensure_column`，只补列不回填：历史行 `kind` 一律按 `case` 处理（老缺陷、老分配、老 run 语义不变）。未新增 `bugs.parent_bug_id`——回归不通过不自动挂子缺陷（见下），暂不需要该列；将来要挂再补。

**甲方拍板的规则**（实现以此为准则）：

1. **默认回归人 = 缺陷提交人**（`bugs.reporter_person_id`，即原执行人只有在他是提交人时才默认命中）。分配 body 不传 `person_id` 就落提交人；提交人为空 → 400 `person_required`，必须显式指定。
2. **回归单独统计**：回归任务与回归 run **不计入**执行数、通过率、完成率，也不影响「已分配 / 未分配」用例口径（那些口径一律加 `kind='case'`）。统计里单列回归指标。
3. **回归不通过 → 打回「修复中」**，**不自动挂子缺陷**；不通过原因写在回归结论的 `comment` 里（`bug_events.comment` 留痕）。通过 → 「已关闭」。
4. **不许并行回归**：同一 bug 同一时刻只允许一条 active（`state IN (0,1)`）回归任务。已经在跑时再建 → 409 `regression_exists`；要换人必须先显式改派（body `reassign:true`），改派会把旧行 `state=2`（已取消）并把旧任务 id 放进响应 `moved[]`。
5. **分配权限**：`admin` / `lead` 可分配与改派；`tester` **不能分配、不能自行领取**（403 `forbidden`），只能执行派到自己名下的回归、回写结论。
6. **可做「不建 run 的纯验证回归」**：`regression/result` 的 `run_id` 可省。不通过若强制建 run 会撞上「fail 必须带 `bugs[]`」的规则，所以纯验证回归只回写状态、不建 run 记录。

**接口**：

| `POST` | `/api/test/bugs/<id>/regression` | 分配 / 改派回归：`{person_id?, station_id?, due_at?, reassign?}`。缺陷状态须为 `fixing` 或 `verifying`，否则 400 `bug_state_invalid`；缺人 400 `person_required`；未知人 404 `subject_not_found`；已 active 且未带 `reassign` → 409 `regression_exists`；tester 调用 403 `forbidden`。响应 `{ok, assignment{...assignment_id...}, moved[], bug}`（201） |
| `GET` | `/api/test/bugs/<id>/regression` | 该缺陷回归详情：`{bug_id, bug, regression{state,assignment_id,person_id,person_name,station_name,due_at}, task, active, runs[], history[]}`。`state` ∈ `none`(未分配) / `todo`(待回归) / `doing`(回归中) / `passed`(通过) / `failed`(不通过)。任务本体放 `task`，标识统一用 `assignment_id`（`active` 是它的兼容别名） |
| `POST` | `/api/test/bugs/<id>/regression/result` | 回写回归结论：`{assignment_id, run_id?, result: pass\|fail, comment?}`。缺陷须为 `verifying`，否则 400 `bug_state_invalid`；`result` 非法 400 `result_invalid`；`fail` 必须带非空 `comment`，否则 400 `comment_required`；`assignment_id` 不存在或不属于该缺陷 404 `assignment_not_found`；tester 只能回写派给自己的任务，否则 403。`pass`→`closed`、`fail`→`fixing`，并写一条 `event_type=regression` 的 `bug_events`（带 `run_id`）。若 `run_id` 指向的回归 run 还在跑，服务端一并按结论收尾 |
| `GET` | `/api/test/regressions?state=&person_id=&project_id=&version_id=&page=&page_size=` | 回归任务列表（服务端看板用）。`state` ∈ `todo`/`doing`/`active`/`cancelled`，非法值 400 `regression_state_invalid`；行内带缺陷摘要与 `regression_state`；tester 只看自己名下 |
| `GET` | `/api/test/bugs/mine?state=&version_id=&page=&page_size=` | 「我提交的 bug」（记录页用）。包裹键固定为 **`bugs`**；每行带 `case{id,case_no,title}` 与 `regression` 摘要；未绑定测试员 403 `person_required` |
| `GET` | `/api/test/bugs/<id>` | 详情额外返回 `regression` 摘要、`regression_runs[]`；tester 若**被指派回归**该缺陷（含已完成/已取消）也能查看，不再因「不是提交人」403 |

**`GET /api/test/tasks` 的回归任务形状**（定死，App 收敛到这套）：待办数组 `todo[]` 里，回归任务行在最外层带 `kind:"regression"`、`bug_id`，并**嵌套一个 `bug{...}` 对象**（含 `id/bug_no/title/state/severity/probability/environment/version_id/version_name/case_no_snapshot/case_title_snapshot` 等缺陷全量字段）与 `regression` 摘要；用例任务行 `kind:"case"`、无 `bug_id`/`bug`。`tasks` 另返回 `regression_enabled`（该客户端是否支持回归）与 `regression_done_today`。

**回归任务的工位**：回归任务**不强制绑定工位**。分配时若未显式给 `station_id`，服务端按「缺陷来源 run 的工位 → 该人最近一条带工位的任务 → 0」顺序兜底；仍兜不到就存 0。`GET /api/test/tasks?station_id=X` 对**回归任务**放宽过滤：`kind='regression'` 且 `station_id=0` 的任务也下发给本人（否则网页/改派产生的无工位回归永远收不到）；用例任务仍严格按工位过滤，不放宽。

**旧客户端兼容**：`runs.kind` 与任务行一样按 `client_version` 分水岭。首个支持回归的版本为 **`0.3.16`**（常量 `REGRESSION_MIN_CLIENT`）；`GET /api/test/tasks?client_version=` 低于该值或未上报时，**不下发任何回归任务**（`todo` 里 `kind` 只会是 `case`，并 `regression_enabled:false`），避免旧版 App 把回归卡当普通用例渲染。旧版 token 仍不能访问 `bugs` / `regressions` / `stats` 前缀。

**结果列表**：`GET /api/test/results` 新增 `kind` 参数，默认 `case`（**回归 run 不进「最新一次」也不出现在默认列表**）；`kind=regression` 只看回归执行，`kind=all` 全看；非法值 400 `kind_invalid`。每一行新增 `kind` 字段。`latest=1` 的去重也只在同 `kind` 内进行，回归 run 永远不会抢占某用例的「最新执行」。`GET /api/test/results/history`、`GET /api/test/runs/completed` 同样默认排除回归 run。

**统计**：`GET /api/test/stats/summary` 的执行数 / 通过 / 不通过 / 通过率 / 完成率 / 缺陷密度一律排除回归（`runs.kind='case'`）；新增回归指标 `regression_runs`（回归执行数）、`regression_pass`、`regression_fail`、`regression_pass_rate`（`pass/(pass+fail)`）、`regression_active`（进行中的回归任务数）。首页今日账新增 `regression_done_today`。

### 连接总览口径

三路状态各按自己的协议判定，**不互相推断**：

| 路 | 判定依据 | 说明 |
|---|---|---|
| 采集端 | WebSocket 连接在 = 在线 | 执行机上的「PerfBox 执行端」；断开即离线。每行带 `agent_id`（执行端上报的机器名）与 `remote`（服务端握手时看到的来源 IP），同一个设备有多条连接时 `links[]` 全部列出 |
| 录制手机 | WebSocket 连接在 = 在线 | APK 上报稳定 `recorder_id`；可绑工位或不绑（`station_id=0`，可跨工位），断开即离线，不用心跳时间推断 |
| 执行 App | **60 秒内有过工位心跳 = 在线** | App 只走 HTTP，没有长连接；心跳独立落 `station_heartbeats`，在线只看这张表的 `last_beat`，不再按「多久前有过请求」推测 |

执行 App 的工位身份按以下顺序解析（命中即记一次心跳）：

1. 请求头 `X-PerfBox-Station: <工位 ID>`
2. 查询参数 `station_id=<工位 ID>`（旧版 App 兼容）
3. 请求头 `X-PerfBox-Device: <设备号>`，再用设备号反查绑定的工位

`GET /api/test/connections` 返回：

```json
{"now":1729999999.1,
 "rules":{"app_online_seconds":60,"app_basis":"heartbeat",
          "app_heartbeat_path":"/api/test/stations/heartbeat",
          "agent_basis":"ws","recorder_basis":"ws",
          "app_station_header":"X-PerfBox-Station",
          "app_device_header":"X-PerfBox-Device","app_person_header":"X-PerfBox-Person",
          "note":"..."},
 "rows":[{"station_id":1,"name":"体感 1 号位","device":"192.168.1.50:5555",
   "agent":   {"online":true,"last_seen":1729999999.1,"ago_s":0,"never":false,
               "agent_id":"DESKTOP-O947J03","remote":"192.168.1.67",
               "links":[{"agent_id":"DESKTOP-O947J03","remote":"192.168.1.67",
                         "online":true}]},
   "app":     {"online":true,"last_seen":1729999999.1,"ago_s":0,"never":false,
               "person_id":3,"person_name":"张三","person_recorded":true,
               "beat_source":"app","beat_count":42},
   "recorder":{"online":false,"last_seen":null,"ago_s":null,"never":true}}]}
```

- `ago_s`：在线恒为 `0`；离线为 `now - last_seen` 的整数秒；从未连上是 `null` 且 `never=true`。
- **采集端是哪台机器**：`agent.agent_id` 是执行端 `hello` 上报的机器名，`agent.remote` 是服务端握手时看到的来源 IP（`agent.links[]` 里是同一设备每一条连接的对应值）。两者都没有时为空串，前端写「未上报」，不编造。
- **一台设备挂了多条采集端连接**（同一个序列号被两台执行机同时上报、或旧 socket 还没超时新连接就上来了）时 `links[]` 返回全部记录，不只挑一条；`agent.agent_id` / `agent.remote` 取其中第一条在线的。离线时 `links[]` 给一条 `online=false` 的历史记录，`remote` 是它上一次连入的来源地址——这个 IP 只存内存，服务端重启后要等设备重新连上才补得回来。
- **执行 App 的心跳**：新版本执行端进程存活期间每 20 秒 `POST /api/test/stations/heartbeat`（`source=app`，body 可为空 `{}`，服务端读完即丢）；旧版 App 升级前，任意带工位身份的请求仍会写一条 `source=request` 的兼容心跳，灯不会因为升级服务端而全变红。旧库启动时把 `stations.app_seen` 回填为 `source=legacy` 的初始心跳，保留「多久前还在」。`beat_source` / `beat_count` 只用于排查，不改变三盏灯的含义。
- **录制端最近活动时间**：运行期存内存（`hello` 与任意上行消息都会刷新），同时节流写 `recorders.last_seen`；Server 重启后从库里读回，所以「多久前还在」不会归零。在线判定仍是 WebSocket 连接，不看心跳时间。

**执行 App 人员**（谁在用这台工位）：

1. 请求头 `X-PerfBox-Person: <人员 ID>`（与工位身份同一套请求头前缀）
2. 查询参数 `person_id=<人员 ID>`（旧版 App 兼容）

- 只存人员 **id** 到 `stations.app_person_id`，名字在响应时用 `persons` 表实时解析——人员改名后显示跟着变，不存死字符串。
- 同一工位换人使用会立刻更新为最新上报的人；App 后续请求没带人员时保留上一次的人，不主动清空。
- 显示规则：有人员 → 名字；App 在线但从未上报 → 「未选人员」；App 从没连过/历史数据没有这一项 → 「未记录」（`person_recorded=false` 且 `never=true`）。前端渲染成「执行 App · 张三 在线」。

### 记录页筛选与搜索

三个查询（`/api/test/results`、`/api/test/results/history`、`/api/test/runs/completed`）都用同一个参数名 `q`，与日期 / 项目 / 版本 / 人叠加：

- **日期**：`date=YYYY-MM-DD` 按本地时区、**结束时间落天**（`[day_start, day_end)`）；跨零点的 run 只算结束那天。唯一例外是 `status=running`，此时用开始时间。
- **关键字**：不区分 ASCII 大小写；匹配 **用例标题**、**用例编号**、**备注**（`runs.note`）。`%`、`_`、`\` 按字面量转义；空格与中文原样传（URL 编码即可）。
- **命中原因**：每行带 `match`，命中备注时给 18 字上下文片段（带省略号），否则只标字段：
  `{"field":"note","text":"…回归 验证：开始对局后帧率稳定…"}` / `{"field":"title","text":""}` / `{"field":"case_no","text":""}`。
- 搜不到返回 200 + 空数组（`total=0`），不报错；响应里回显 `q` 便于 App 端确认条件。
- 已知误判：执行 App 被系统冻结、或旧版 App 没带上述任一身份，都会显示离线——界面上要写清这一点，别让人以为是服务器坏了。

### 工位绑定与设备下拉口径

- **绑定的本质是设备号**：`stations.device` 存的就是采集端上报的设备序列号；采集盒子的灯只拿这个字段去比 `hub` 里当前连接的设备号，一致且在线才亮。换设备后工位不会自动跟随，必须在工位页「改绑设备」。
- **改绑入口**：`/test.html` →「工位人员」→ 工位表格每行的「改绑设备」，选一台在线设备后「保存」；底层走 `PUT /api/test/stations/<id>`，不删旧工位、不丢历史 run。改绑成功后前端立即刷新工位表与首页卡片，灯的颜色当场变。
- **只允许绑此刻在线的设备**：新建和改绑都要求设备当前有采集端连接，否则 400 `device_offline`（服务端认识的旧设备）或 `unknown_device`（从没见过）；被别的工位占用是 409 `station_device_exists`，`message` 里带占用的工位名。
- **下拉只列有用的设备**：当前在线 + 最近 7 天（`RECENT_DEVICE_SECONDS`）在会话或 run 里出现过的设备。更早的历史设备（例如已停用的 Wi-Fi 调试地址 `192.168.20.91:5555`）留在库里但不出现在下拉中；离线的近期设备会以灰色不可选项列出，让人知道“服务端认识它，只是现在没连”。
- **灯的文案**：采集盒子没连时不再只写「从没连上」，而是「工位绑的设备 X 没连；现在在线的是 Y」（没有在线设备时写「现在没有采集端在线」），抽屉里同时列出「绑定设备」和「当前在线采集端」两行。执行 App / 录制手机没有绑定设备的概念，未上报过仍写「从没连上」。

### 车间地图口径

`GET /api/test/home` 只读，一次返回首页需要的全部数据，不落任何新表：

- `today`：`{date, done, pass, fail, skip, blocked, error, running}`，按**结束时间落天**统计，作废 run 不计入 `done`；`running` 是当前所有进行中的 run 数。
- `stations[]`：每台工位 `agent / app / recorder` 的结构与「连接总览」完全一致，另外带 `recorder_name` / `recorder_model` / `recorder_station_name`（录制机台账里的名字、机型、上报工位名；没有绑定录制机时为空 → 前端写「未记录」）、`run`（正在跑，含 `case_title/person_name/started_at/session_id`）、`latest`（最近一次已结束的有效 run）。
- `state` 判定优先级：

| 状态 | 条件 | 界面 |
|---|---|---|
| `running` | 有正在跑的 run 且采集端在线 | 蓝 |
| `recording` | 有正在跑的 run，采集端不在、录制端在线 | 橙（在录但没在采集） |
| `offline` | 有 run 但两路都不在，或没在跑且采集端离线 | 红（掉线） |
| `error` | 没在跑、采集端在线，但最近一次已结束 run 是 `error` | 红（最近一次异常） |
| `idle` | 其余 | 灰（空闲） |

- 没有正在跑的 run 时 `run` 为 `null`，前端不会画进度条或计时；`last_activity` 取三路最后活动时间的最大值，来源缺失时为 `null`。顶层另有 `online_devices[]`（此刻在线的设备号），前端用它和 `stations[].device` 对照，写出「绑的是哪台、现在在线的是哪台」。

### 项目与版本（P2 口径）

- **生效集只有一种解析方式**：`version_pull_items` 决定「拉入了哪些」，`version_case_changes` 的 `add/modify/drop` 叠加其上；已拉取又被 `modify` 的基线行**不再单独出现**（版本行取代它），`drop` 的行默认隐藏、`include_dropped=1` 时灰显。基线视图 = 基线行 + 存量 `version_id=0` 行。
- **拉取记凭据**：建版本时 `case_ids` 可只勾一部分（缺省全选），逐条写 `version_pull_items` 并记 `baseline_cutoff`（那一刻基线 id 上限，仅作快照凭据，不参与解析）。
- **未纳入 ≠ 剔除**：基线全集 − 已拉入 = 未纳入，单独列在 `unpulled`（`group=unpulled` 为当初没勾、`group=new` 为建版后基线新增）；`drop` 只能作用于已拉入条目，未拉入返回 400 `case_not_pulled`，本版新增行返回 `drop_added_not_allowed`。
- **基线改动不自动进版本**：基线新增行只出现在未纳入清单，需「从基线追加」；基线修改已拉取且未被覆盖的行是共享内容，会即时影响所有未覆盖版本（`GET /cases/<id>/impact` 给出清单，保存前提示）。
- **四计数统一口径**：`本版用例数 = 已拉入 − 剔除 + 新增`；`差异合计 = 新增 + 修改 + 剔除`；`未纳入数 = 基线总数 − 已拉入`；`基线总数` 为项目基线全部行。
- **类型归一**：`case_type` 取 `func/perf/other`；原文含「性能」/`perf` → `perf`，含「功能」/`func` → `func`，其余（含空）→ `other`，原值保留在 `case_type_raw`。
- **分配页筛选**：三级模块树 + 类型筛选为「并且」；树为空层级通配（点父节点=其下全部），缺级补「未分类」；切换任一条件重新计数、清空勾选、回到第 1 页。列表分页（`page/page_size`，上限 200）；勾选用 id 集合跨页保留，「全选筛选结果」走 `/cases/ids`。分配页三处请求（`/cases`、`/cases/tree`、`/cases/types`）固定带 `unassigned=1`：只列**本版当前无人待办**的用例（`assignments.state=0` 视为占用，已执行 `state=1` 不算），树计数与类型计数同口径。
- **分配只认版本**：基线视图不提供分配入口；目标区为人员 / 工位 / 版本，提交前先 `assignments/preview` 预览「共 N 条，其中 M 条已分配 / K 条已被他人待办」，确认后才写库。**同一版本内一条用例只归一个人**；换工位重分时同人同用例的旧待办自动取消。

### 用例导入（P3 口径）

- **只进基线**：`project_id` 缺省首个项目；请求里的 `version_id` 不生效。发布版本的用例仍只能通过「从基线拉取 / 追加」进入，导入不会绕过这条原则。
- **文件**：`.xlsx`（ZIP + XML，标准库解析）或 `.csv`（UTF-8 / GB18030 / UTF-16，自动识别）；≤ 5 MB、≤ 2000 数据行；`.xls` 返回 400 `xls_unsupported`。
- **表头**：前 5 行内出现 ≥ 4 个已知列名即认定为表头；必填列 `用例编号/用例名称/优先级/测试步骤/预期结果`，缺列 400 `missing_columns`（`missing[]` 给出中文列名）。支持常见别名（编号、标题、操作步骤等），未识别列进 `ignored_columns`，不阻断。
- **行校验**：`优先级` 接受 `P0/P1/P2/P3`（映射 1/2/3，P3→3）、`高/中/低`、`1..3`；`测试步骤` 1..100 条、每条 ≤500 字；`预期结果` 必填。错误逐行返回 `{row,case_no,field,message}`，任一行有错则**整批不写**。
- **测试项可空**：为空不阻断整批，响应 `missing_test_item` 给条数、`missing_test_item_rows` 给前 50 行；类型按「其他」处理并保留原值。类型归一规则同 P2（含「性能」→perf、含「功能」→func、其余→other）。
- **重复**：文件内编号重复 → 整批拒绝；库内重复按 `mode`：`skip`（默认，计入 `to_skip`，不改库）、`overwrite`（覆盖并列出 `changed_fields/changed_labels`）、`error`（整批拒绝）。判重键为基线内 `case_no`，忽略大小写。
- **预览**：`dry_run=1` 返回 `total/to_create/to_update/to_skip/unchanged/blocked/errors/warnings/missing_test_item/dangling/dangling_count/rows[]/digest`；`rows[]` 最多 200 条，标注 `create/update/skip/unchanged/error` 与变更列。`digest` 是文件解析结果的指纹。
- **提交**：必须带预览返回的 `digest`；缺失 400 `digest_required`，不符 409 `import_changed`（提示重新预览）。有行错误时 400 `import_invalid`；写入在一个事务内完成，任一失败整体回滚（500 `import_failed`）。成功响应在预览字段上补 `ok:true`、`created/updated/skipped/unchanged`。
- **落库后可见**：导入行立即进入基线的三级模块树、类型计数与用例列表，并在拉入发布版本后参与分配筛选；`overlap_refs` 中无法在基线内解析的编号以 `dangling` 提示，不阻断。
- **错误码**：415 `expected_multipart`、411 `content_length_required`、413 `file_too_large`、400 `file_required` / `unsupported_file` / `xls_unsupported` / `bad_xlsx` / `bad_csv` / `bad_encoding` / `header_not_found` / `missing_columns` / `empty_rows` / `too_many_rows` / `mode_invalid` / `digest_required` / `import_invalid`、409 `import_changed`、500 `import_failed`。

### App 自动更新（服务端口径）

- **两个 App 各自独立**：`executor` 与 `recorder` 各有一个目录 `server/apks/<app>/`，互不影响；目录不受 artifacts 保留策略清理（`--apk-dir` 可改，默认 `server/apks`）。
- **唯一策略来源**：版本号 `x.y.z`，版本码 `x*10000+y*100+z`，只增不减。`update = latest.code > code`；`mandatory = update 且 (latest.mandatory 或 code < min_supported.code)`。客户端只执行服务端结论，不本地比大小。
- **清单**：`server/apks/<app>/index.json`，字段 `{app, latest{code,name,file,size,sha256,notes,mandatory,published_at}, min_supported{code}, history[]}`。每次请求实时读取，发布后无需重启。
- **fail-open**：清单缺失 → 200 `policy=no_release`；清单损坏、字段非法或 APK 文件缺失/大小不符 → 200 `policy=degraded`；两种都带 `update=false, mandatory=false`，是给 App 的**明确放行信号**。`app` 参数非法才 404 `unknown_app`；`code` 非法 400 `bad_code`；无 token 401 `bad_token`。
- **下载**：`GET/HEAD /api/test/app/download/<app>/<file>`，文件名必须匹配 `<app>-<code>-<x.y.z>.apk` 且不出 `<app>` 目录；支持 `Range`（206 + `Content-Range`，非法范围 416），其余 404 `download_not_found`。
- **校验**：服务端不解析 APK 证书，只保证字节一致（`size` + `sha256`）；App 下载后必须本地重算，并用 PackageManager 校验签名与自身一致，任一不符即丢弃。校验/安装失败可 `POST /app/report` 留痕（202，永不阻断）。
- **发布入口**：`python tools/publish_apk.py --app executor --file <apk> --version 1.2.0 [--notes ...] [--mandatory] [--min-supported x.y.z]`；脚本算 SHA-256、搬包、原子写 `index.json`，只保留最近 5 个历史版本文件。

### 公网自助接入：下载页、预置地址、工位账号登录（v1.3）

- **公开下载页**：`GET /download`（`download.html` + `download.js`）无需登录，页面本身不带 token；数据来自 `GET /api/public/packages`，返回执行端 APK / 录制端 APK / 采集端 Windows 包三类，各含 `version / size / updated_at / url / available`。
- **公开下载**：`GET/HEAD /api/public/download/<executor|recorder>` 直接下发 `server/apks/<app>/index.json` 里的 latest（支持 Range）；`GET /api/public/download/collector` 现场生成采集端 zip。公开接口只暴露安装包，任何凭据都不会出现在响应里。
- **采集端包按域名注入**：生成 zip 时用请求的 `Host` + `X-Forwarded-Proto` 写入 `agent/config.json` 的 `server`（https 反代即 `wss://`），token 为空并带 `needs_pair:true`；包内**不含**任何凭据，首次启动用工位账号登录。
- **配对码已删除**（v0.7）：`POST /api/pair/redeem` 与 `GET/POST /api/test/pair/codes*` 全部 404；老库里的 `pair_codes` 表只作历史保留，代码不再读写。设备侧唯一入口是工位账号登录。
- **工位账号**（每工位一个、三端共用，管理员网页 `/pair.html`）：
  - `POST /api/test/device/accounts` `{username, password, station_id?, person_id?, note}`（仅 `admin`）→ 201。`station_id` 省略或 0 时**同时自动建同名工位**（`device` 记占位值 `unbound-<账号>`，等采集端 hello 回填）；`person_id` 为该工位的默认执行人。共享 token 与设备 token 都不能访问（403）。
  - `GET /api/test/device/accounts` 列出账号、默认执行人、各自绑定的设备（含在线状态）；`POST /api/test/device/accounts/<id>/password` 重置密码（该账号已签发 token 全部失效并断开在线 WS，已吊销账号借此「改密恢复」）；`POST /api/test/device/accounts/<id>/revoke` 吊销账号并级联吊销其全部设备（HTTP 立即 401 + 主动断 WS）。
  - `POST /api/device/login`（无需登录）`{username, password, purpose, name, device_key, version}` → `{token, station_id, station_name, person_id, person_name, server_base, ws_url}`。错误码：`401 invalid_credentials`、`403 account_revoked`、`423 account_locked`（连错 5 次锁 5 分钟）、`400 purpose_invalid`。**踢旧互斥**：同一账号同一用途再次登录立即吊销旧 token 并断开旧 WS；不同用途互不干扰，三端可同时在线。
  - **agent hello 自动回填**：工位账号建的工位 `device` 是占位值时，该工位采集端 hello 上报的第一个 adb 序列号会自动填进 `stations.device`（`Store.fill_station_device`；序列号已被其他工位占用则保持占位不报错）。
- **设备 token**：与共享 token 同级用于 `/api/test/*` 的 `?token=` 和 `/ws?role=agent|recorder`，但不能访问配对/账号管理。`GET /api/test/pair/devices` 返回工位、用途、`last_seen_at`、`online`；`POST /api/test/pair/devices/<id>/revoke` 吊销后 HTTP 立即 401，已建立的 WS 也会被服务端主动断开。
- **App 预置地址**：构建时 `PERFBOX_SERVER_BASE=http://117.34.72.126:8765`（当前公网部署已预置；换地址后重建）写入 `BuildConfig.DEFAULT_SERVER_BASE`；本地没保存地址时回落到它，留空则保持手填。地址不写死在代码里，一律由构建参数注入。
- **三端入口**：采集端 GUI「工位账号 · 账号登录」、执行端 `SetupActivity`「工位账号登录」、录制端 `MainActivity`「工位账号登录」；登录即保存服务器地址、长期 token 与工位，执行端还会自动带出账号配好的默认执行人。地址/端口/token/配对码输入全部从界面退场，仅保留一个「服务器地址」作内网回落。共享 token 保留仅为内网兼容，公网部署应随机生成且不用于接入。

### 工位与 run 生命周期

- 每个工位**同时只允许 1 条 run**：`runs.station_id` + `status='running'` 查重，占用中 409 `station_busy`。
- run 开跑时 `pkg` 取 Agent 上报的当前受采应用包名；若该工位 Agent 在线，Server 用现有 `session` 帧新建一个性能会话（Agent 端无需改动），把 run 的 `case_run_id` 写进 `sessions`，run 的 `session_id` 指向它，响应 `perf:true` 并带回 `session_id`；Agent 离线则 `perf:false, perf_reason:"agent_offline"`，run 照常创建。
- 结单时关闭该会话（样本停止累积），结果页的性能汇总即该会话的真实统计。
- Server 启动时把超过 12 小时仍 `running` 的 run 置为 `error`（进程崩溃后的兜底）。

### 录制端通道（`role=recorder`）

录制机（录屏/录音手机上的 APK）连 `/ws?role=recorder&token=xxx`，上线后先发：

```json
{"type":"hello","role":"recorder","recorder_id":"稳定 Android ID","model":"LIO-AN00",
 "name":"机器名","station_id":2,"station_name":"联调工位 1 号",
 "device":"192.168.20.1705555","recorder":"android",
 "version":"0.2.0","version_code":200}
```

- `recorder_id` 是设备稳定标识（Android ID），服务端用它区分「同一台机器」，也是指定录制机、改名的键。
- `station_id=0` 表示未绑工位、可跨工位使用；`station_id>0` 时 `station_name` 随之上报，界面直接显示。
- `version`/`version_code` 取 APK 构建值（`BuildConfig`），Server 据此记录本次录制使用的版本。
- 旧 APK 不带 `recorder_id`：Server 视为 `legacy=true`，用 `station_id+device` 拼稳定 id，仍可收命令。

Server 回：

```json
{"type":"rec_hello_ack","name":"机器名","recorder_id":"...","legacy":false,
 "station_id":2,"device":"...","server_time":1729999999.1}
```

`name` 是服务端台账里的显示名（被手工改过名时以改名为准）。此后该工位在 `bootstrap` 的 `stations[].recorder_online` 为 `true`（未绑工位的录制机不计入任何工位）。

**开跑/复测指定录制机**：`POST /runs` 与 `POST /assignments/<id>/rerun` 的 body 可带 `recorder_id`：

| 传值 | 行为 |
|---|---|
| 缺省 / `null` | 该人该工位上次用过的 → 绑定该工位且在线的 → 无 |
| `""` | 本次不录，`rec_reason` 为空 |
| 字符串 id | 指定该台；不存在/离线只记原因，不阻断开跑 |

原因码写入 `runs.rec_reason`：`recorder_id_invalid`（非字符串）、`recorder_not_found`、`recorder_offline`、`no_recorder`。run 创建响应与 `/results`、`/results/history`、`/runs/completed` 行输出 `recorder:{name,online}`（名字按台账实时解析，改名立即生效；旧 run 没有该对象）。

下行指令同时带 `type` 与 `action`，两种格式（`rec_start` 扁平格式、设计文档 `{"type":"rec","action":...}`）都能被录制机识别：

```json
{"type":"rec_start","action":"start","run_id":"20261114-232118-14e3",
 "case_id":7,"case_title":"...","station_id":2,"device":"...","pkg":"...","server_time":1729999999.1}
```

指令**只发到该 run 选中的那台录制机连接**；未指定 uid 的旧 run 才回退到「同工位/同设备」匹配。

| 时机 | Server 下发 |
|---|---|
| 开工（`POST /runs`） | `rec_start`；响应 `recorder_online` 如实反映该台是否在线 |
| 结单（`POST /runs/<id>/result`，非重复提交） | `rec_stop` |
| 取消（`POST /runs/<id>/cancel`，或 `/runs/<id>/rec` `{action:"cancel"}`） | `rec_cancel`；同时该 run 置 `cancelled`（作废） |

录制端回报：

```json
{"type":"rec_event","run_id":"...","event":"started|stopped|failed","reason":"可选"}
```

Server 落库到 `runs.rec_state`（`start_pending/started/stop_pending/stopped/cancel_pending/cancelled/failed`）与 `runs.rec_reason`。录制端离线时 run 流程**不阻塞**，指令留在 pending；重连 `hello` 后补发未确认的指令——已完成的 run 若 start 未确认会改发 `stop`，已确认 `stopped` 的 run **不会重复下发**。手动 `rec` 接口与自动流程共用同一状态机。录制端被服务端标记为强制更新且尚未升级时，收到 `rec_start` 回 `{"event":"failed","reason":"update_required"}`，不开始录制（进行中的录制不受影响）。

取消（`cancel`）是把 run 作废（视同没跑过）：`runs.status='cancelled'`，不产生结果记录、不参与结果列表/通过率/看板汇总（仅 `GET /api/test/results?status=cancelled` 可查），关联性能会话按 stop 路径关闭并从看板会话列表隐藏，该 run 的分配回到待执行（`state=0`）可重新开跑；重复取消返回 `duplicate:true`，已结单的 run 返回 409 `run_finished`。

### 项目与版本管理

- **三层口径**：项目 → 版本；每个项目有且仅有一条「基线」（`kind=baseline`，标准用例库），发布版本在基线上做差量。用例页顶部固定显示「你现在在：项目 · 基线（标准用例）/ 版本」，切换后用例、分配、结果三页共用同一个范围，不再各存一份。
- **新建项目只填名字**：`POST /projects` 在同一个事务里建好项目、基线与 `v1.0`，返回 `{project,baseline,version}`，避免建完没有可分配版本。
- **只停用 / 归档，不删除**：`PUT /projects/<id>` `{active:0}` 与 `PUT /versions/<id>` `{state:"archived"}` 都是软状态；默认项目/版本下拉不再出现，`GET /projects?all=1` 与 `GET /projects/<id>/versions` 仍能查到，历史 run 与结果不受影响。基线不可归档（400 `baseline_not_archivable`）。
- **版本管理**：新建版本可只勾部分基线用例（`case_ids`，省略=全选），也可从基线追加（`/pull`、`/append`，只接受基线行）；列表展示 `case_count`（本版生效条数）、`diff_total`（新增+修改+剔除）、`state`。
- **结果页范围**：项目 / 版本都按具体 id 严格过滤；选中基线只看基线自己的执行，选中发布版本只看本版，不会把其它版本的结果算进来。

### 复测与历史（P4 口径）

- **复测 = 再开一次 run**：`POST /api/test/assignments/<id>/rerun`，旧 run 原样保留，不删不改；首次执行仍走 `POST /api/test/runs`，行为不变。
- **可复测的前置**：该分配至少有一次已结束且未作废的 run；还有 `running` 的 run 返回 409 `run_running`；分配已取消返回 400 `assignment_cancelled`；没有已结束的 run 返回 400 `rerun_not_ready`。
- **响应**：与 `POST /runs` 同结构，另加 `rerun_of`（上一有效 run id）、`attempt`（该人第几次跑这条）、`assignment_id`、`version_id`、`history_url`。
- **列表只显示最新**：`GET /results` 默认 `latest=1`，去重键是 **（版本, 用例, 执行人）**；同一条用例不同人各算一行，同一个人复测多次才合并成最新一条。`latest=0` 返回全部。
- **次数口径**：`attempt/attempts/is_latest` 都按「同一用例 + 同一执行人」计算，`attempt` 按 `started_at` 升序编号；作废 run 不参与、不占号。
- **今日跑完**：`GET /runs/completed` 与 `tasks.done_today` 都按 `ended_at` 落在当天统计，与列表口径一致。

### 视频分段命名、上传与清理

命名（同一 run 的所有段共用前缀 `<run_id>`，段号缀在后面，可直接从文件名归组）：

| 段 | 文件名 |
|---|---|
| seg 0 | `<run_id>.mp4` |
| seg N（1..99） | `<run_id>-NN.mp4`（两位补零） |

- **按体积切片**：`MediaRecorder.setMaxFileSize`，阈值约 **295 MB**（由标称 720p 2.5 Mbps + AAC 128k 折算 15 分钟得出，`SLICE_BYTES`），到量轮转并预建下一段，录制不中断。实测静态画面约 **0.75–0.8 Mbps**（15 分钟仅约 90 MB），所以单段时长可能**显著超过 15 分钟**，不承诺「每 15 分钟一段」。
- **按段独立、幂等**：`POST /api/test/upload?run=<id>&seg=<n>`，每段单独重传；同段重传直接覆盖（先写 `.part` 再 `os.replace` 原子改名），不返回冲突。某段失败只影响该段，已成功的段保持可用。
- 单文件上限 **500 MB**（超过返回 413 `file_too_large`，`.part` 清理）；中途断线残留的 `.part` 只在显式开启保留策略后才按 24 小时清理，默认保留。
- 每次上传成功后按组重算总字节数写回 `runs.uploaded_bytes`，`runs.video` 指向编号最小的段；响应 `{ok, file, bytes, seg, segments, total_bytes}`。
- **默认参数**：`--artifact-days 14`、`--artifact-gb 80`（`start.bat` 显式写出），按组内最新 mtime 判年龄、按组最旧优先整组删除，绝不只删前几段；删除后对应 run 置 `video_state='expired'`。传 0 可关闭对应规则；显式参数与容量 85% 取较小值作为界面预警线，只提示不删文件。
- 点播：`GET /api/test/video/<文件名>` 校验文件名白名单 `^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}(?:-[0-9]{2})?\.mp4$` 并确认解析后的父目录就是 `server/artifacts/`（杜绝路径穿越，非法名 404）。`Range: bytes=a-b` / `bytes=-n` 返回 206 + `Content-Range`，其余 `Accept-Ranges: bytes`；`HEAD` 返回与 `GET` 相同的头、无响应体。
- **回放页取录像**：`GET /api/history` 响应带 `video`：`{state, run_id, session_id, anchor_ts, estimated, segments[], started_at, ended_at}`。`state` 为 `ready`（至少一段文件仍在磁盘）/`pending`/`expired`/`deleted`/`none`；`segments` 每段 `{seg, file, bytes, url}`（按段号升序，只列真实存在的文件）；`anchor_ts` 是视频 t=0 对应的服务器时间，`estimated=true` 表示该 run 录制时还没有锚点、用 `started_at` 估算。会话没有对应 run 时返回 `{state:"none", reason:"no_run", segments:[]}`。

### run 日志采集口径

> 可选功能，**默认关闭**。启动参数 `--run-logcat-devices=<device[,device...]>` 为空时，创建/结单/取消 run 都不下发任何 `log_*` 消息，也不写日志目录。

- **开关与灰度**：只有列出的工位在创建 run 时才下发 `log_start`；回滚只需从参数移除该设备并重启 Server（Agent 侧代码沉默，不采集）。
- **开始**：run 创建时按顺序判断——开关含该设备、`runs.pkg` 非空、Agent 在线；任一不满足则 `log_state='none'`（未启用/无包名）或 `'failed'` + `log_error='agent_offline'`。满足则置 `pending` 并下发 `log_start {run_id, device, pkg, segment_seconds:900, max_segment_bytes, server_time}`。
- **段命名**：`server/logs/<run_id>-<NN>.log.gz`，NN 从 `01` 起，按 15 分钟切段（Agent 以 `log_start` 为 0 点独立计时）；gzip 压缩，正文不进 DB。
- **上传**：`POST /api/test/log/upload?run=<id>&seg=<n>`，multipart 字段 `file`（必填，gzip 字节）与段元数据 `pkg`（**该段实际采集的包名**，中途换包后的新段记新包名）、`lines`、`started_at`、`ended_at`。先写 `.part` 再原子改名；成功后 upsert `run_log_segments` 并重算 `runs.log_segments/log_bytes`（仅在 `none/pending` 时把状态提升为 `pending`）。同 run 同 seg 重复上传返回 409 `already_uploaded`，**不覆盖首到元数据**；单段上限 `--log-max-mb`（默认 50 MB），超限 413 `file_too_large` 且不阻塞其他段。
- **结束**：result 结单时若 `log_state='pending'` 下发 `log_stop {run_id, discard:false}`；Agent 停 logcat、flush 当前段、补齐上传后上报 `log_event{kind:'stopped', seg_total, lines, bytes, error}`。Server 对账：已收段数 == `seg_total` → `uploaded`，否则 `partial`。
- **取消**：先下发 `log_stop {run_id, discard:true}`（Agent 停止并丢弃未上传段，不再补传），随后整组删除已有文件、删除段元数据，`log_state='deleted'`（作废 run 不保留日志）。
- **失败**：Agent 定位不到进程时上报 `log_event{kind:'failed', reason:'app_not_running'}`，run 继续执行；`log_state='failed'`，`log_error` 记原因（`app_not_running|logcat_unavailable|pkg_unknown|agent_offline|upload_lost|segment_too_large`）。run 结束 24 h 仍 `pending` 的兜底置 `failed/upload_lost`。
- **保留与清理**：默认**不自动删除**（`--log-days` / `--log-gb` 默认 0）；显式开启后按 `<run_id>` 前缀整组删除，绝不止删前段，清理后 `log_state='expired'`、`log_bytes=0`、`log_segments=0` 并删除段元数据。`.part` 也只在开启后才按 24 h 清理。占用到 `--warn-log-gb`（默认 30 GB）只在界面提示导出后手动删。与视频保留策略完全独立。
- **下载**：`GET /api/test/log/<文件名>` 校验 `^[0-9]{8}-[0-9]{6}-[0-9a-f]{4}(-[0-9]{2})?\.log\.gz$`，`Content-Type: application/gzip`；非法名/穿越 404。
- **结果行**：`GET /results`、`/results/history`、`/runs/completed` 的每行新增 `logs:{state,segments,bytes,error,segments_detail[]}`；`segments_detail` 每段含 `seg/pkg/bytes/lines/started_at/ended_at/url`，`url` 只对磁盘上真实存在的段生成，避免死链。
- **Agent 职责边界**：Server 只做开关、控制消息、归档与对账，不直接连盒子；过滤在 Agent 进程内完成，只保留 W/E/crash/ANR，I/D/V 与其他 tag 不上传。日志不依赖录制 APP，也不参与 `rec_*` 链路。

### 存储预警口径（只提示，不删除）

`GET /api/test/storage?token=` 返回 `{ok, warn, items[], cards[], database_bytes, points_bytes, disk_total, disk_free, paths, auto_delete, retention, thresholds, hint}`：

- `items[]` 三项：`videos`（`artifacts/*.mp4` 合计）、`logs`（`logs/*.log.gz` 合计）、`disk_free`（视频目录所在卷剩余，`lower_better`）。
- 每项带 `bytes`、`warn_bytes`（预警线取显式 `--warn-*` 与容量 85% 中的较小值）与 `warn`；`warn` 为真时测试页顶部显示占用、剩余空间与该导出建议。
- `cards[]` 四项：`database`（主库文件）、`points`（samples/events/errors/session_stats 的 dbstat 页统计，dbstat 不可用时按行数估算并标 `estimated`）、`logs`、`videos`；`level` 按 70/85/95% 分 `notice/warn/danger`，无容量上限的卡不评级。
- `retention`（`points/videos/logs`）与 `auto_delete` 跟随实际启动参数；`thresholds` 给出 70/85/95% 与磁盘剩余 20GB/10GB 两档。
- 接口只读：不删文件、不改库。

### 表（`server/storage.py`）

- `persons(id, name, code, active, created_at)`
- `stations(id, name, device, agent_id, created_at)`
- `cases(id, suite, title, precondition, steps, expected, priority, enabled, created_at, updated_at, project_id, version_id, case_no, owner_kind, baseline_case_id, case_type, case_type_raw, module_l1, module_l2, module_l3)` — `owner_kind`: `baseline` / `version`；`module_l1/l2/l3` 为三级模块路径
- `assignments(id, case_id, person_id, version_id, station_id, assigned_at, due_at, state, kind, bug_id)` — `state`: 0 待办 / 1 执行中 / 2 取消；`kind`: `case`（默认）/ `regression`，回归行 `bug_id` 指向缺陷；**同一版本内一条用例只允许一个人持有待办**（跨执行人互斥，仅 `kind='case'`），同人同工位判重 `(version_id, case_id, person_id, station_id)` 且 `state=0`，换工位时旧待办自动置 `state=2`；回归任务另见「缺陷回归」的互斥规则（同一 bug 只一条 active）
- `projects(id, name, code, active, note, created_at)`；`project_versions(id, project_id, name, kind, source_version_id, baseline_cutoff, state, pkg, note, created_at, archived_at)` — `kind`: `baseline` / `release`
- `version_pull_items(version_id, baseline_case_id, pulled_at)` — 建版/追加时勾选的凭据
- `version_case_changes(id, version_id, op, baseline_case_id, case_id, changed_fields, created_at, updated_at)` — `op`: `add` / `modify` / `drop`
- `runs(id PK, case_id, person_id, assignment_id, station_id, device, session_id, pkg, status, note, started_at, ended_at, video, video_state, uploaded_bytes, video_started_at, rec_state, rec_reason, rec_updated_at, created_at, log_state, log_segments, log_bytes, log_error, kind)` — `status`: `running` / `pass` / `fail` / `skip` / `blocked` / `error` / `cancelled`（作废，默认不出现在结果列表）；`kind`: `case`（默认）/ `regression`（回归执行，默认不进结果列表与统计）；`log_state`: `none` / `pending` / `uploaded` / `partial` / `failed` / `expired` / `deleted`；`video_started_at` 是录像 t=0 对应的服务器时间（收到录制端 `started` 事件时写入，只写首次），用于回放时把视频时间对齐到样本时间轴
- `run_log_segments(run_id, seg, pkg, bytes, lines, started_at, ended_at, uploaded_at, PK(run_id, seg))` — 每段一行，`pkg` 是该段实际采集的包名，用于中途换包后的对账
- `bugs(...)` + `bug_events(id, bug_id, from_state, to_state, actor_person_id, comment, created_at, event_type, run_id)` — `event_type`: `state`（默认，人工流转）/ `regression`（回归结论，`run_id` 可空）

老库通过 `PRAGMA table_info` + `ALTER TABLE` 自动补列（`runs.pkg`、`sessions.case_run_id` 等），无需手工迁移。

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
采集范围：被测应用进程的错误级及以上日志 + 系统 tag 白名单（`ActivityManager` 的 ANR/死亡行、`lowmemorykiller`、`DEBUG`/`libc`/`tombstoned` 的 native 崩溃）；指纹对数字/十六进制地址归一化，同类错误重复出现只累计 `count`。走与样本相同的 spool/ack 通道，`errors` 表唯一约束 `(session_id, device, rec_seq, item_idx)`，重放幂等。配置：`log_capture`（默认开）、`log_level`（E/W）、`log_keywords`（正则白名单，命中即抓不看级别）、`log_raw_path`（原始行只追加落盘，不自动滚动删除）。

**`session_stats`** — 会话停止时上报一次帧耗时尾部分布，按被测应用分段（一次会话中途换包会产生多条 `items`）
```json
{"type":"session_stats","session":"20261110-140218-82b5",
 "device":"192.168.1.50:5555","agent":"win-agent-01",
 "pkg":"com.yourcompany.game","ts":1762754600.0,"seq":900,
 "items":[{"pkg":"com.yourcompany.game","p99_frame_ms":48.2,
           "low1_fps":38.5,"frame_count":3620,"slow_frame_count":37}]}
```
口径：`p99_frame_ms` 为帧间隔的 99 分位（nearest-rank）；`low1_fps` 为 **最慢 1% 帧合起来的平均帧率**（最慢 1% 帧数 / 其总耗时，即这些帧帧率的调和平均，PerfDog 口径）。帧间隔在采集端按会话累积，长卡顿不受 1 s 窗口 500 ms 过滤影响。走样本相同的 spool/ack 通道，服务端按 `(session_id, device, pkg)` 幂等写入，重放不重复。

**`status`** — 预留，用于 Agent 心跳与设备状态更新。

**`log_event`** — run 日志采集的生命周期事件（不参与 seq/spool/ack，失败只记服务端日志，不影响 run）
```json
{"type":"log_event","run_id":"20261116-101500-abcd","kind":"started",
 "pkg":"com.example.game","pid":4242}
{"type":"log_event","run_id":"20261116-101500-abcd","kind":"failed",
 "reason":"app_not_running"}
{"type":"log_event","run_id":"20261116-101500-abcd","kind":"segment","seg":2,
 "pkg":"com.example.game","lines":120,"bytes":34567,
 "started_at":"2026-11-16 10:15:00","ended_at":"2026-11-16 10:30:00"}
{"type":"log_event","run_id":"20261116-101500-abcd","kind":"stopped",
 "seg_total":3,"lines":800,"bytes":120000,"error":""}
```
`kind` ∈ `started|failed|segment|stopped`；未知 kind 忽略。`failed.reason` ∈ `app_not_running|logcat_unavailable|pkg_unknown|agent_offline`。`stopped.seg_total` 用于与已收段数对账（相等 `uploaded`，否则 `partial`）。

### Server → Agent

| 消息 | 字段 | 说明 |
|---|---|---|
| `session` | `session_id, running, pkg, server_time` | 连接建立、开始/停止会话时下发；Agent 据此更新会话与时钟 offset |
| `ack` | `seq, session` | 确认已落库的样本，Agent 据此清理 spool |
| `command` | `cmd=pkg, pkg` | 切换被测应用包名 |
| `log_start` | `run_id, device, pkg, segment_seconds, max_segment_bytes, server_time` | 开始为某次 run 采日志；仅在 `--run-logcat-devices` 含该设备且 Agent 在线时下发 |
| `log_stop` | `run_id, discard, server_time` | 停止采集；`discard=true` 表示取消的 run 丢弃未上传段、不再补传 |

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
| `rec_event` | 录制端回报的 `started/stopped/failed`（含 `run_id/station_id/reason`）转发 |

### Recorder → Server / Server → Recorder

| 方向 | 消息 | 说明 |
|---|---|---|
| ↑ | `hello` | `{type:"hello", role:"recorder", recorder_id, model, name, station_id, station_name, device, version, version_code}`；未绑工位时 `station_id=0`；Server 回 `rec_hello_ack {name, recorder_id, legacy}` |
| ↑ | `rec_event` | `{type:"rec_event", run_id, event:"started|stopped|failed", reason?}`；`failed` 落 `runs.rec_state='failed'` |
| ↓ | `rec_start` / `rec_stop` / `rec_cancel` | 只发给 run 选中的录制机连接；同时带 `type`（`rec_*`）与 `action`（`start/stop/cancel`），附 `run_id/case_id/case_title/station_id/device/pkg` |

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

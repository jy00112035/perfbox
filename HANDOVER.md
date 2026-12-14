# PerfBox 交接文档（Agent 接手用）

> 更新：2026-11-15 · P2 收尾 + App 更新服务端 + Excel/CSV 用例导入（P3）+ 复测保留历史（P4）+ 项目与版本管理
> 面向对象：**接管本项目的另一个 AI Agent**。读完这份就能独立改代码、部署、验证。
> 更细的协议与真机校准记录在 `protocol.md` / `README.md`，本文不重复，只给「必须知道」和「别踩」。

---

## 0. 一句话

纯标准库 Python 的安卓性能采集系统，**零 pip 依赖（Python 3.8+）**：
本机跑 Server（单端口 8765 = HTTP 静态看板 + WebSocket 双向），局域网里任意 Windows 机器跑 Agent（adb 连安卓设备），浏览器实时看 FPS / CPU / 内存 / 温度曲线，并自动抓取 logcat 错误做指纹聚类统计。

主战场是 **youdoo box 体感游戏机（Android 11 / SDK 30）**，走 WiFi adb，纯 adb 零侵入。

---

## 1. 接手时的现场状态

| 项 | 状态 |
|---|---|
| Server | **正在本机运行**，PID `11008`，监听 `0.0.0.0:8765`（`server/app.py --port 8765 --token perfbox --run-logcat-devices 192.168.3.5:5555,192.168.3.4`） |
| 看板 | http://127.0.0.1:8765/?token=perfbox |
| 在线执行机① | `焦糖布叮` / 设备 `YDG01010000291`（USB 直连），会话 `20261110-164514-9eaa`，running |
| 在线执行机② | `LAPTOP-TG7JLB86` / 设备 `192.168.20.170:5555`（WiFi adb），会话 `20261110-164633-351c`，running |
| 数据 | `server/perfbox.db`（**未入库**，`*.db` 已 gitignore），两台各 3600 样本 |
| 测试平台 | 阶段 1–3 + 项目与版本 **P1/P2** 已完成（`server/testapi.py` + `server/static/test.html|test.js`）：http://127.0.0.1:8765/test.html?token=perfbox ；run 开工自动新建性能会话并写 `sessions.case_run_id`，结单关闭；结果页真实性能汇总 + 看板 `#session=` 回放；录制端 `/ws?role=recorder` 已接通 start/stop/cancel 与重连补发；P1 四表 + 种子「体感游戏 A / 基线 / v1.0」；P2 版本内维护（拉取/追加/未纳入/差异四计数/本版不要/版本内新增修改）与分配页三级模块树 + 类型筛选 + 分页 + 跨页勾选 + 分配预览（基线不可分配）；P3 Excel/CSV 用例导入只进基线（预览/重复策略/逐行错误/整批回滚/digest 防串）已完成；P4 复测保留历史（`POST /assignments/<id>/rerun`、结果默认按「版本+用例+人」取最新、`results/history`、`runs/completed`）已完成；**项目与版本管理已完成**：用例页顶部统一「项目 / 版本 / 你现在在」导航（用例、分配、结果三页同步），「管理项目与版本」支持新建项目（自动基线 + v1.0）、改名、停用/启用、新建版本/归档/恢复，停用与归档均不删历史；**连接总览已完成**：工位页顶部三路状态（采集端 / 执行 App / 录制端）+「多久前还在」+ 可点开的红灯人话，口径见 `protocol.md`「连接总览口径」；**车间地图首页已完成**：默认首页按工位铺方块（灰/蓝/橙/红）、方块内三盏灯与实时计时、今日账可点跳转、方块右侧详情含曲线与视频入口，导航统一为 首页/用例/分配/结果/工位/监控台，数据源 `GET /api/test/home`，口径见 `protocol.md`「车间地图口径」；**首页方块已放大**（360–460 px 自适应、字号同步提升、单块封顶，1366/1920 无横向滚动）；**连接总览已显示执行 App 人员**（`X-PerfBox-Person`/`person_id` 上报 id，显示时取人员名，未上报「未选人员」、历史「未记录」，`stations.app_person_id`）；**记录页按天筛选 + 关键字搜索已完成**（三接口统一 `q`，匹配标题/编号/备注，`date` 按结束时间落天，备注命中给片段），口径见 `protocol.md`「记录页筛选与搜索」；**录制机拆分已完成**：`recorders` 台账（稳定 `recorder_id`、改名、未绑工位 `station_id=0` 可跨工位）、`GET/PUT /api/test/recorders`、run/rerun 支持 `recorder_id` 与 `rec_reason`、命令按 uid 精确下发、结果/连接总览显示「录制手机 · 名字」；**首页三路灯已改为可换行不省略**（盒子尾号、App 人员名/未选人员、录制手机机器名 + 工位），1366/1920 无横向滚动；**run 日志采集（阶段 5）服务端已完成**：`--run-logcat-devices` 默认空 = 关闭，开启后按 run 段存 `server/logs/<run_id>-NN.log.gz`，`POST /api/test/log/upload`、`GET /api/test/log/<file>`、`DELETE /api/test/logs/<run_id>`，结果页新增日志列与弹层（查看/下载/删除），自动清理默认关闭（`--log-days/--log-gb` 默认 0，`--warn-log-gb 30` 只预警），`--log-max-mb 50` 只限单段，口径见 `protocol.md` v1.1「run 日志采集口径」；**全站已改为手动清理**：视频/日志/样本默认不删，`GET /api/test/storage` + 测试页顶部预警条提示导出后手动删；**采集端已完成**：`agent/logrun.py`（`log_start/log_stop`、双通道 logcat、15 分钟 / 50 MB 切段、gzip 分段上传、30 s×10 退避、`discard` 清本地 spool）已接入 `agent/agent.py`，selftest 增加采集端 multipart 断言；服务端已对 `192.168.3.5:5555`、`192.168.3.4` 两台开启，**执行机需重启一次 Agent 让自动升级生效** |
| 代码 | 工作区干净，`main` 分支，`baeca50` 首次提交 |
| App 更新 | **服务端已就绪**（`/api/test/app/version|download|report`、`server/apks/`、`tools/publish_apk.py`，selftest 覆盖）；两个 App 端的检查/下载/签名校验由另一条线实现。生产 8765 与 8771 尚未重启加载，需要时按用户授权重启 |
| ⚠️ 关键遗留 | **两台执行机跑的还是旧代码**（没有 `agent/logprobe.py`、`agent/update.py`、`agent/gui.py` 的最近改动）。自动升级只对「已经在跑新代码」的机器生效，所以**必须手动各拷一次** `dist/perfbox-executor.zip` 解压重启，之后才能靠自动升级。 |

清空历史数据：停两端 → 删 `server/perfbox.db` + `agent/spool_*.jsonl(.seq)` → 重启（`labels.json` 想重置一起删）。

---

## 2. 代码地图

| 文件 | 行数 | 职责 | 改这里的情况 |
|---|---|---|---|
| `common/ws.py` | 239 | 手写 RFC6455 帧编解码 + `WSClient`（含线程收帧、ping/pong） | 协议层、重连、心跳。**不要引入 websockets 库** |
| `common/version.py` | 20 | `code_hash()`：对 `agent/*.py` + `common/*.py` 做 md5 内容哈希 | 版本号机制的唯一实现处 |
| `server/app.py` | 1229 | HTTP 路由 + `/ws` 升级 + `Hub`（设备分片、viewer、**recorder**）+ `DeviceState` + 指令下行 + 保留期清理循环 + 测试平台路由分发（`_maybe_test`）+ 端口重复绑定防护（`_port_listening`） | 新增接口、改看板数据、改聚合逻辑 |
| `server/testapi.py` | 2700 | **测试平台全部业务**：用例 / 分配 / 结果 / 工位人员 CRUD、run 生命周期与工位软锁、run↔`sessions.case_run_id` 绑定、录制指令中转（`rec_command_message`）、multipart 流式上传、视频 Range 点播、按 run 整组过期清理、项目/版本下发与 `version_id` 过滤、P2 版本维护（tree/types/ids/impact、versions pull/append/unpulled/diff、assignments preview）、**run 日志段（可选、默认关闭）**：`log_start/log_stop`、`log_event`、`log/upload`、`log/<file>`、`logs/<run_id>` 删除与 `purge_logs` | 测试平台功能都加在这里，别往 `app.py` 堆 |
| `server/storage.py` | 2132 | SQLite 建表与写入/查询：sessions / samples / events / **errors** + persons / stations（`app_seen`、`app_person_id`）/ cases / assignments / runs + **projects / project_versions / version_pull_items / version_case_changes** + **recorders**；9+7 列迁移与存量回填、`version_case_rows()` 生效集解析、`baseline_case_index()` / `apply_case_import()`（导入单事务）、`list_results(..., q=)`（标题/编号/备注 LIKE）、`upsert_recorder/rename_recorder/list_recorders/last_recorder_for`、`purge_older_than(days)` / `vacuum()` / `expire_stale_runs()` / `session_perf_summary()` / `set_run_rec()` / `pending_rec_runs()` | 加指标列、加查询 |
| `server/caseimport.py` | 560 | Excel/CSV 导入：xlsx 用 `zipfile + ElementTree` 解析（sharedStrings / inlineStr / 合并单元格提示）、表头别名词典、16 列映射、优先级与步骤校验、缺测试项计数、重复策略分类、digest、模板生成 | 改导入列、别名、校验规则、错误码 |
| `server/static/*` | 2400 | 看板：7 KPI + 6 组曲线 + 内存分析 + 错误面板 + 设备卡，`#session=` 深链回放；测试管理页 `test.html` + `test.js`（原生 JS，无框架、无 CDN；工位表含 Agent / 录制端双状态；用例页顶部统一项目/版本导航 + 「你现在在」+ 管理项目与版本弹层（新建/改名/停用、版本新建/归档）+ Excel/CSV 导入弹层；分配页三级模块树 + 类型筛选 + 分页 + 跨页勾选，版本范围与用例页同步） | 改 UI。**禁止外链资源**（内网离线） |
| `agent/agent.py` | 496 | 主循环：hello/session、1 Hz 采样上报、seq/spool/ack、包名跟随、错误上报循环、run 日志 `log_start/log_stop` 分发、启动自升级 | 采集调度、连接生命周期 |
| `agent/probes.py` | 641 | Frame / Cpu / Mem / Thermal 四个探针，`build_probes()` 是**可插拔入口** | 加指标（GPU、功耗）从这里进 |
| `agent/logprobe.py` | 476 | 流式 `adb logcat`、普通异常栈归并、指纹归一化聚类、2 s 批量上报、原始日志滚动 2MB×2、mock 合成 | 错误采集规则、过滤噪音 |
| `agent/logrun.py` | 622 | run 日志采集：`log_start/log_stop`、主通道 W+ 与 events ANR 双流、换包/pid 切段、15 分钟或 50 MB 切段、gzip、multipart 分段上传 30 s×10 退避、`discard` 清本地 spool | run 日志采集规则、分段与上传 |
| `agent/crashkit.py` | 107 | 崩溃证据包：全量 logcat dump / meminfo / ANR traces / tombstone 打 zip 到 `agent/crashlogs/`（保留 20 个） | 证据包内容、保留策略 |
| `agent/update.py` | 118 | 下 zip → 路径白名单解压 → `os.execv` 重启 | 升级流程 |
| `agent/gui.py` | 736 | tkinter 界面：把 `agent.py` 当**子进程**跑，逐行解析日志得状态 | 界面改动。状态全靠日志正则，改日志格式要同步改这里 |
| `agent/apk_label.py` | 281 | 解析 APK 的 `AndroidManifest.xml` + `resources.arsc` 取应用中文名 | 应用名显示 |
| `agent/adb_shell.py` | — | 长连交互式 `adb shell`（省掉每次起进程的开销） | adb 交互性能 |
| `agent/spool.py` | — | JSONL spool 读写、原子重写、seq 持久化 | 断线补传 |
| `tools/make_bundle.py` | 479 | 生成 `dist/perfbox-executor.zip`：注入 LAN IP、打进 `bin/adb.exe`、写 `AGENT_PROMPT.md` | 改部署包内容 |
| `tools/selftest.py` | 3300 | **234 项**端到端自测（起真 server + mock agent + viewer + recorder；测试平台用独立临库与临时 artifacts/apks/exports/logs 目录；stdout 分线程抽干，防 PIPE 满导致假挂死） | 加断言。改完功能必须补一条 |
| `tools/publish_apk.py` | 132 | 发布执行端/录制端 APK：校验 `x.y.z` 只增、算 SHA-256、原子写 `index.json`、留 5 版并删旧包 | 发布入口；不要手工改 index.json |
| `tools/reset_cases.py` | 97 | 一次性清库：备份后只删 cases/assignments/runs，保留性能会话与采样；默认 dry run | 清测试数据、不要扩表范围 |
| `tools/viewer_check.py` | 108 | 看板链路校验 10 项（快照/设备条/select 切换/回放） | 改前端后跑一遍 |

`dist/`、`yd1072_20261109/`（145 MB 游戏 APK）、`tmp/`（截图）、`*.db`、`*.jsonl`、`*.log` 都已 **gitignore**，不要提交。`dist/` 由 `python tools/make_bundle.py` 重新生成。

---

## 3. 必须遵守的不变量（破坏会静默出错，不报异常）

1. **零第三方依赖**。所有代码只用标准库。`pip install` 一律不加——执行机只装 Python 就能跑，这是产品前提。
2. **单端口 8765**。静态页、Agent 上行、Viewer 订阅、指令下行全在同一端口，靠 `/ws?role=` 区分。别拆端口、别引入反向代理。
3. **seq + spool + ack 三件套不可拆**。每条 sample/errors 先落 `spool_{device}.jsonl` 再发，Server 回 `ack(seq)` 后才清。`samples` 唯一约束 `(session_id, device, seq)`、`errors` 唯一约束 `(session_id, device, rec_seq, item_idx)`，落库用 `INSERT OR IGNORE` → 重放天然幂等。**agent 重启后 seq 从 `spool_*.jsonl.seq` 恢复**，绝不能归零（否则被服务端全量去重丢掉）。
4. **一切按 `device` 分片**。`hello` / `sample` / `label` / `errors` 必须带 `device`；Server 侧 `Hub` 用 `DeviceState` 字典按设备隔离会话；Viewer 指令可带 `device` 定向，缺省作用于该 Viewer 聚焦设备（`select` → `focus`）。
5. **版本号 = 代码内容哈希**（`common/version.py`），不要加 `VERSION` 文件或手写版本号。执行端启动比对 `/api/version`，不一致才拉 `/api/update`；`PB_UPDATED=1` 环境变量防升级死循环。
6. **`_apply_pkg()` 必须由调用方持锁**。函数内部自己拿锁会和 GUI 线程死锁（已踩过一次）。
7. **包名一律过 `valid_pkg`**（点分 ASCII 正则）。两端都有校验，脏键直接丢。历史上 AXML 解析 bug 曾把截断的中文名写进 `labels.json` 的**键**，导致看板显示乱码。
8. **所有本机 HTTP 请求走 `ProxyHandler({})`**。执行机开着 Clash 时 `http://192.168.x.x` 会被代理劫持返回 403/407（`probe_server`、`check_connectivity`、升级下载都这么写的）。
9. **mock logcat 合成行必须带 `-v time` 时间戳头**，否则 `logprobe._LINE_RE` 全不匹配，自测看起来"采集正常但 0 错误"。
10. **`logprobe._SYS_TAGS` 必须含 `ActivityManager`**——ANR 的唯一来源，删了抓不到 ANR。
11. **`libc` 只放行崩溃信号**（`_LIBC_CRASH_RE`：Fatal signal / SIGxxx）。它其余的行（`Access denied finding property`、`property too large`）是 TV 盒子 ROM 的 SELinux 噪声，曾在 11-11 把报错页刷成 21 条全噪声；如果放宽 libc 过滤会立刻复发。
12. **崩溃证据包只增首次、只在本地**（`agent/crashkit.py`）：每种崩溃/ANR 指纹第一次出现才打包（`ev_state` 门闩），zip 落在 `agent/crashlogs/`，**不自动删除、不上传**（由操作员导出后手动清理）。错误记录多了一列 `evidence`（老库靠 `PRAGMA table_info` + `ALTER TABLE` 自动迁移），`app.py` 直播 `errors` 的行索引是 **插入了 evidence 后的偏移**（msg=r[8]、stack=r[9]、evidence=r[10]、count=r[11]）——改这条 INSERT 元组时务必同步两边。
13. **`bat` 脚本必须 CRLF**；终端中文依赖 `chcp 65001`。
14. **保留策略只删数据行，不删会话元数据**：`purge_older_than(days)` 按 `ts` 删 `samples/errors/events`，`sessions` 保留（过期会话在历史里仍可见，`load` 回 `archived: true` 让前端提示「仅保留会话记录」）。`VACUUM` **只在启动时**做；运行期 6 小时清理不 VACUUM（会锁库、拖慢写盘），删掉的页留给后续写入复用，文件大小稳定在峰值。`--keep-days` **默认 0（关闭）**：不加参数时永久保留，只有显式给天数才清理；视频/日志同理，容量线只做预警。
15. **栈帧不算独立错误**。采集侧：普通应用异常头之后 1.5 秒内的 `at ...` / `Caused by:` / `Suppressed:` / `... n more` 归入同一条错误一起上报，孤立栈帧只写原始日志；指纹归一化只折叠「非标识符内」的数字，`f123` / `f456` 这类混淆类名不能被合并。展示侧：历史库里遗留的栈帧行从总数/排行里排除，渲染时按 TAG + pid、3 秒内归并到最近一条头部记录，只在明细里显示「另归并 N 行栈帧（未计入错误数）」。来源分类：`FATAL EXCEPTION` / `Fatal signal` 标「崩溃」，按 `Process:` 与被测包名判断系统/应用；其余按 TAG 分「系统」「应用」。
16. **测试平台代码放 `server/testapi.py`**，`app.py` 只保留 `_maybe_test()` 分发与 `do_PUT/do_DELETE`。所有 `/api/test/*` 必须校验 `?token=`（401 `bad_token`），`/test.html`、`/test.js` 本身不需要 token。
17. **工位同时只允许 1 条 run**。开工前用 `runs.station_id + status='running'` 查重，占用中返回 409 `station_busy`；Server 启动时 `expire_stale_runs(12)` 把超过 12 小时仍 running 的置 `error`。结单只能从 `running` 出发，同状态重复 200 `duplicate:true`，改状态 409 `run_finished`。
18. **视频分段按 run 归组，按段幂等、按组清理**。命名 `<run_id>.mp4`（seg 0）/ `<run_id>-NN.mp4`（seg N），统一前缀即 run_id，`_run_group_files()` 从目录重建组。上传先写 `.part` 再 `os.replace`；同段重传是覆盖而非 409；单文件 500 MB 上限。清理按组内最新 mtime 判年龄、按组最旧优先整组删（`--artifact-days` / `--artifact-gb` **默认 0 = 不删**，旧值 14/300 只作为 `--warn-video-gb` 预警线），删完置 `video_state='expired'`。`.part` 也只在显式开启上限后才清理。点播文件名必须过白名单正则，且 `resolve().parent` 必须等于 `server/artifacts/`。
19. **开发验证绝不动生产**。生产 8765 + `server/perfbox.db` 正在真实采集：验证一律用 8773+ 临时端口与 `sqlite3 backup()` 拷出的库副本（`tmp/devdb/`），artifacts 用 `PERFBOX_ARTIFACTS` 指向临时目录；`selftest.py` 自己起临时实例、临时库、临时 artifacts。
20. **同一端口只允许一个 Server**。`app.py` 的 `_port_listening()` 在打开数据库前探活 `127.0.0.1:<port>`，已有监听则打印原因并以退出码 2 退出。Windows 的 `SO_REUSEADDR` 会让两个实例静默共存并把请求随机分走，曾造成「样本丢失」假象；不要为了「重启快一点」去掉这个探活。selftest 也每次用 `bind(0)` 取空闲端口 + 唯一 token，并发跑互不干扰。
21. **录制端走 `/ws?role=recorder`，Server 中转**。录制 APK 上线发 `hello{station_id,device}` 绑定工位；开工/结单/取消由 `testapi.recorder_command()` 经 Hub 下发 `rec_start/rec_stop/rec_cancel`（同一帧同时带 `type` 与 `action`，录两种格式）。录制端回 `rec_event{run_id,event}` 落 `runs.rec_state/rec_reason`。离线不阻塞 run：指令留 pending，重连后 `Hub.replay_rec()` 补发；**已确认 `stopped` 的 run 不重复下发**（`pending_rec_runs()` 只取 pending 状态）。录入失败置 `failed`，不要吞。
22. **版本生效集只有 `Store.version_case_rows()` 一个解析入口**：基线视图 = 基线行 + 存量 `version_id=0` 行；发布版本 = `version_pull_items` 中**未被 `modify/drop` 覆盖**的基线行 + `add/modify` 的版本行。已拉取又被修改的基线行必须排除（否则会重复计数）。`version_pull_items` 是唯一来源，`baseline_cutoff` 只作快照凭据，不参与解析。
23. **版本内维护的边界**：`drop`（本版不要）只能打在已拉入条目上（未拉入 400 `case_not_pulled`，本版新增行 `drop_added_not_allowed`），只写 `version_case_changes` 不删内容；`PUT` 在版本视图遇到基线行时复制成本版独立行（`owner_kind=version` + `baseline_case_id` + `op=modify`），基线行不动；改基线前 `GET /cases/<id>/impact` 提示受影响版本数。四个计数口径固定：本版用例数 = 已拉入 − 剔除 + 新增，差异合计 = 新增 + 修改 + 剔除，未纳入数 = 基线总数 − 已拉入。
24. **分配只认版本、基线不可分配、一人一条**：`POST /assignments` 与 `/preview` 必须带发布 `version_id`（基线 400 `baseline_cannot_assign`），只接受该版本生效集内的 id（其余进 `invalid`）。**同一版本内一条用例只归一个人**：他人仍持 `state=0` → preview 计入 `taken/taken_by`、create 进 `conflicts` 且不写库；同人同工位重复进 `skipped`；换工位重分时同人同用例的旧待办自动置 `state=2` 并列入 `moved`。`/api/test/tasks` 带 `station_id` 时只返回该工位待办，并按用例去重。三级模块树（`cases.module_l1/l2/l3`，缺级补「未分类」）与类型筛选（`func/perf/other`，由原「测试项」归一）是「并且」关系；切换任一条件前端重算计数、清空勾选、回第 1 页；勾选是前端 id 集合，跨页保留。
25. **App 更新必须 fail-open**：`/app/version` 只在「清单完整且 APK 文件大小匹配」时给 `update/mandatory`；清单缺失 → `policy=no_release`、损坏/文件缺失 → `policy=degraded`，都是 200 + `update=false` + `mandatory=false`，App 拿到即放行，不要让它自己猜异常。`app` 参数非法才 404。版本码 `x*10000+y*100+z` 只增不减，发布只走 `tools/publish_apk.py`（原子写 index，留 5 版）。下载只服务 `server/apks/<app>/` 下 `<app>-<code>-<x.y.z>.apk`，支持 Range；`server/apks/` 不参与 artifacts 保留清理。
26. **复测只追加、不覆盖**：`rerun` 在旧 run 之后新开一条，`runs.rerun_of` 指向上一条有效 run；旧的 run/视频/会话一律不动。结果列表默认 `latest=1`，去重键是 **（version_id, case_id, person_id）**，同用例不同人各一行；`attempt/attempts/is_latest` 同键编号。`cancelled` 的 run 不占号、不进历史、不计入「今天跑完」，`tasks.done_today` 与 `runs/completed` 统一按 `ended_at`。复测前置：分配至少有一次已结束的有效 run（否则 400 `rerun_not_ready`），同分配还有 `running` 的 run 则 409 `run_running`。
27. **项目/版本只停用、只归档，绝不删除**：`projects.active=0` 与 `project_versions.state='archived'` 都是软状态，默认下拉隐藏、`all=1` 仍可查，历史 run 与结果不受影响；基线不可归档。新建项目在一个事务里同时建「基线」和 `v1.0`，不允许留下没有可分配版本的空项目。用例页顶部的项目/版本是**全局唯一范围**，分配页与结果页不得各存一份：结果页按具体 `version_id` 严格过滤，选基线时只看基线自己的执行，选发布版本时只看本版，不跨版本混结果。

---

## 4. 常用命令

```bash
# 工作目录
cd C:/Users/Admin/WorkBuddy/2026-11-10-13-46-16/perfbox

# 自测（约 75 秒，234 项，改完必跑）
python tools/selftest.py

# 启动 Server（重启前先查端口占用，确认后再停现有进程）
python server/app.py --port 8765 --token perfbox      # 默认不自动删任何数据
#   公网自助接入：GET /download 公开下载页；/pair.html 管理员配对页（配对码 + 设备账号）

# 生成执行机部署包（自动注入本机 LAN IP + 打包 adb.exe）
python tools/make_bundle.py            # → dist/perfbox-executor.zip (~4 MB)

# 构建 App 时预置服务器地址（已预置公网 117.34.72.126:8765；换域名后重建）
#   PowerShell: $env:PERFBOX_SERVER_BASE="http://117.34.72.126:8765"
# 发布 App 安装包（版本码只增不减；写 server/apks/<app>/index.json）
python tools/publish_apk.py --app executor --file path/to/app-release.apk --version 1.2.0 --notes "..." [--mandatory] [--min-supported 1.1.0]
python tools/publish_apk.py --app recorder --file path/to/recorder.apk --version 1.0.1

# 看板链路校验（需 Server 在跑）
python tools/viewer_check.py

# 单台设备手动采样（需 Server 已启动；调试时加 --no-update 跳过自升级）
cd agent && python agent.py --server "ws://192.168.20.192:8765/ws?role=agent&token=perfbox" --device 192.168.20.91:5555 --package com.youdoo.yd1038

# 执行机侧自检（部署包里）
check.bat        # TCP / HTTP 健康 / WS token / adb 设备，4 项
start.bat        # 图形界面（无 tkinter 用 start_console.bat）
```

无头截图验证看板（本机 Edge）：

```bash
msedge --headless=new --screenshot=tmp/dash.png --window-size=1600,2400 \
  "http://127.0.0.1:8765/?token=perfbox"
```

测试管理页的四个 Tab 需要实际点击切换，用 CDP 驱动 Edge（参考 `tmp/cdp_test_shot.py`：`--remote-debugging-port` + `Page.navigate` / `Runtime.evaluate` / `Page.captureScreenshot`，stdout 加 `line_buffering=True`），截图在 `tmp/shot/`。

---

## 5. 数据模型 / 接口速查

**表**（`server/storage.py`）
- `sessions(id PK, device, pkg, agent, started_at, updated_at, ended_at)`
- `samples(…, ts, seq, fps, jank, frame_p95_ms, frame_max_ms, cpu_app, cpu_total, mem_pss_mb, mem_avail_mb, temp_c)`，`UNIQUE(session_id, device, seq)`
- `events(id, session_id, ts, label, device)` — 场景打点
- `errors(id, session_id, device, agent, ts, level, tag, pid, fingerprint, message, stack, evidence, count, rec_seq, item_idx)`，`UNIQUE(session_id, device, rec_seq, item_idx)`
- 测试平台五张表（阶段 1）：`persons` / `stations` / `cases` / `assignments` / `runs`，字段见 `protocol.md` v1.0；`runs` 含 `assignment_id, station_id, session_id, pkg, video, video_state, uploaded_bytes, executor_version, executor_code, recorder_version, recorder_code, recorder_uid, recorder_name, rerun_of`（`recorder_uid/recorder_name/rerun_of` 迁移时自动补列，旧行空串），`sessions` 新增 `case_run_id`（阶段 3 接线用）；`stations` 增 `app_seen`（执行 App 最后一次带工位身份的请求时间，旧数据兼容用）；工位在线另有独立表 `station_heartbeats(station_id PK, last_beat, first_beat, beat_count, source, device, person_id, updated_at)`，在线判定只看它的 `last_beat`；启动时把旧 `stations.app_seen` 回填成 `source=legacy` 的心跳（不覆盖已有行）；`recorders` 台账 `uid PK, name, model, station_id, station_name, device, version, version_code, legacy, renamed, last_seen, created_at, updated_at`（`renamed=1` 后 APK 重连不再覆盖名字）
- 项目与版本（P1/P2）：`cases` 增 `project_id/version_id/case_no/owner_kind/baseline_case_id/case_type/case_type_raw/module_l1/module_l2/module_l3`；P3 再增 `test_item/design_method/coverage/body_action/test_data/overlap_refs/requirement_ref`（导入 16 列中的文本列，旧行为空串）；`assignments` 增 `version_id/station_id`；另四表 `projects` / `project_versions` / `version_pull_items` / `version_case_changes`（定义见 `protocol.md` v0.9）。启动时把 `module_l1` 为空且 `suite` 非空的存量行回填 `module_l1=suite`
- App 更新：不建表。`server/apks/<app>/index.json` + 安装包（`--apk-dir`/`PERFBOX_APKS` 可改），App 上报追加到 `server/apks/<app>/report.log`；`runs` 四列只做版本对账
- 设备自助接入（v0.7：配对码已删，唯一入口为工位账号）：`paired_devices(id, token_hash, purpose, station_id, station_name, station_device, name, device_key, pair_code, account_id, created_at, last_seen_at, last_ip, version, revoked_at)`（`pair_code` 仅历史行保留，新行空串）；`device_accounts(id, username UNIQUE, password_hash, station_id, station_name, note, created_by, default_person_id, created_at, last_login_at, failed_logins, locked_until, revoked_at)`。账号密码只存 PBKDF2 哈希，设备只存 token 的 SHA-256；建号不选工位即自动建同名工位（`device` 占位 `unbound-<账号>`，采集端 hello 自动回填真实序列号）

**默认不自动删除**：`--keep-days` / `--artifact-days` / `--artifact-gb` / `--log-days` / `--log-gb` 默认全为 0，只保留数据；显式开启后才在启动时 purge + `VACUUM`（视频/日志按 run 整组）并每 6 小时再清。预警线 `--warn-video-gb 300` / `--warn-log-gb 30` / `--warn-disk-free-gb 10` 只驱动 `GET /api/test/storage` 与测试页顶部提示，从不删文件。App 安装包在 `--apk-dir`（默认 `server/apks`，或 `PERFBOX_APKS`），**不参与**上述保留策略。

**HTTP**：`/api/health` `/api/devices` `/api/sessions` `/api/labels` `/api/history?session=` `/api/errors?session=` `/api/csv?session=` `/api/version` `/api/update`
**公网自助接入 HTTP**：`GET /api/public/packages`、`GET/HEAD /api/public/download/<executor|recorder|collector>`、`GET /download`（公开，无 token）；`POST /api/device/login`（设备侧，无需登录；配对码 `POST /api/pair/redeem` 已删，404）；`GET/POST /api/test/device/accounts`、`POST /api/test/device/accounts/<id>/password|revoke`（仅 admin；共享 token 与设备 token 403）；`GET /api/test/pair/devices` + `POST /api/test/pair/devices/<id>/revoke`（设备台账与吊销）
**测试平台 HTTP**：`/test.html` `/test.js` + `/api/test/{bootstrap,projects,versions,cases,assignments,tasks,results,persons,stations,runs,upload,video,app/version,app/download,app/report}`（P2 新增 `cases/tree|types|ids|<id>/impact|restore`、`versions/<id>/pull|append|unpulled|diff`、`assignments/preview`；P3 新增 `cases/import/template`、`cases/import`（multipart，`dry_run` 预览 + `digest` 提交，只写基线）；P4 新增 `assignments/<id>/rerun`、`results/history`、`runs/completed`，`results` 支持 `latest`；项目/版本管理新增 `POST projects`、`PUT projects/<id>`、`GET projects/<id>/versions`、`PUT versions/<id>`，`GET projects` 带 `case_count/version_count/last_activity`（`all=1` 含停用），`results` 支持 `project_id`；连接总览新增 `GET connections`（三路 `online/last_seen/ago_s/never` + `rules`，执行 App 只看 `station_heartbeats` 心跳，行内附 `beat_source/beat_count`）、`POST stations/heartbeat`（执行 App 每 20 秒上报，`source=app`，body 可空且会被读完丢弃，长连接不残留；旧版任意带 `X-PerfBox-Station` 的请求记 `source=request` 兼容心跳）；车间地图新增 `GET home`（`today` 今日账 + `stations[].state/run/latest/recorder_name/recorder_model/recorder_station_name`，只读不写库）；录制机拆分新增 `GET recorders`（`online=1`/`station_id` 过滤）、`PUT recorders/<uid>`（改名），`runs`/`rerun` 接受 `recorder_id` 并输出 `recorder{name,online}` + `rec_reason`；App 更新三件套见 `protocol.md` v1.0；全部要 `?token=`）
**WS**：`/ws?role=agent|viewer|recorder&token=`
**消息类型**：agent→`hello/sample/labels/label/errors/status`；server→agent `session/ack/command`；viewer→`command{select,start,stop,pkg,tag,load}`；server→viewer `snapshot/focus/sample/errors/session/status/labels/label/event/history/command/rec_event`；recorder→`hello/rec_event`；server→recorder `rec_hello_ack/rec_start/rec_stop/rec_cancel`

完整字段见 `protocol.md`（v1.0）。

**采集口径**：reporter 1 Hz（`hz`）；`auto_package` 每 3 秒跟随前台应用并重置 FPS 层名与基线；温度优先 `dumpsys thermalservice` HAL（盒子无电池），手机侧退 `dumpsys battery /10`；FPS 主通道 `SurfaceFlinger --latency '<layer>'`，Android 16+ 才降级 `gfxinfo framestats`。离线设备在 `/api/devices` 里只保留 10 分钟（`OFFLINE_VISIBLE_SEC=600`）。

---

## 6. 验证清单（改完照打勾）

- [ ] `python tools/selftest.py` → `234/234 checks passed`
- [ ] `python tools/viewer_check.py` → 10/10 PASS
- [ ] 无头截图看板：7 个 KPI、6 组曲线、错误面板、设备卡无 `N/A` 异常
- [ ] 无头截图测试管理页：用例 / 分配 / 结果 / 工位人员四个 Tab 都能渲染（结果页有视频时点开可播）
- [ ] 真机（盒子）：日志出现 `frame=surfaceflinger layer=SurfaceView - <pkg>`（出现 `NONE -> gfxinfo fallback` 说明层名没解析到）
- [ ] 错误通道：日志有 `[errlog] capture enabled`，`agent/errors_raw.log` 在增长
- [ ] 升级通道：执行端日志 `[upd] ... applied N files` 后必须有 `restarting`
- [ ] 断线：kill Server 3 秒再拉起，`sent/acked` 对齐、无丢点

**实测基线**（yd1072 锁定 30 fps 场景）：`fps 29–30`、`cpu_app ~57%`、`cpu_total 27–29%`、`PSS ~801 MB`、`temp 55.4–55.8 °C`、健康游戏 **0 错误**（噪音全过滤）。盒子 `yd1038`：`fps 58–60`、`cpu_app 120–143%`、`PSS ~920 MB`、`temp 57.7 °C`。

---

## 7. 踩过的坑（别再踩）

| 现象 | 根因 / 处理 |
|---|---|
| 采集正常但错误数为 0 | mock 合成行缺时间戳头；或 `_SYS_TAGS` 漏了 `ActivityManager` |
| 崩溃栈断在半截 | 崩溃续行 keep 条件太窄。现规则：同 tag 同 pid 且 E+ 级继续收，超 2 s 无新行则超时 finalize |
| 同一崩溃重复上报整段栈 | 指纹聚类后 `stack` 只在首次带，后续只累 `count` |
| 健康游戏被噪音刷满 | 白名单级过滤：只看被测进程 E+ 级 + 系统 tag（ANR / lowmemorykiller / native tombstone）；W 级与无关 tag 丢弃 |
| 看板显示乱码应用名 | 标签缓存键未过 `valid_pkg`（历史脏数据），两端校验 + 清 `labels.json` |
| mock 设备长期灰卡 | `/api/devices` 离线过滤（`OFFLINE_VISIBLE_SEC`），restore 用最后样本 ts |
| GUI 偶发卡死 | `_apply_pkg` 自持锁 → 改调用方持锁 |
| `check.bat` 选到没 tkinter 的 Python | 先试 `py -3`，再退 `pythonw`；都失败走控制台版 |
| `start.bat` 从源码启动路径错 | 源码版与部署包版路径不同（`%~dp0agent\` vs 同级），两套分开写 |
| 系统代理导致 403 | 全部本机请求加 `ProxyHandler({})` |
| FPS 虚高（60 Hz 报 80+） | 早期按「轮询帧数 ÷ 本机耗时」算；现在按设备帧时间戳窗口算 |
| 盒子温度 4 °C / 103 °C | `dumpsys battery` 在盒子上是模拟值；`thermal_zone` 混毫摄氏度/0.1 °C 节点；改 thermalservice HAL |
| selftest 偶发失败 | 时序太紧。mock 节奏 4 s → 1 s，错误原始日志写临时目录 |

---

## 8. 待办与已决策事项

**P0（必须先做）**
1. 把 `dist/perfbox-executor.zip` 手动拷到两台执行机各解压一次、重启——之后才享受自动升级。

**P1**
2. V2 设备端 daemon（APK）：给 Android 16+ 设备用 `FrameTimeline` / `atrace gfx` 抓真实呈现帧；`build_probes()` 已留插拔位。**盒子当前不需要**。
3. GPU 占用率 / 频率、电流功耗：按芯片平台读 sysfs，做成可插拔 probe，拿不到就明确 `N/A`。
4. 时钟 offset 目前只在握手时校正一次，长跑漂移需周期性重校正。
5. **测试平台后续**（阶段 1–3 已完成：表 + CRUD + run 生命周期 + 上传/点播/清理 + 页面 + run↔会话绑定 + 录制端通道；**项目与版本 P1 已完成**：四表 + 9 列迁移 + 种子「体感游戏 A / 基线 / v1.0」+ 用例页只读项目/版本下拉 + `tools/reset_cases.py` 备份清库；**P2 已完成**：版本拉取/追加/未纳入清单/差异四计数/版本内新增修改与本版不要、分配页三级模块树 + 类型筛选 + 分页 + 跨页勾选 + 分配预览，基线不可分配；**App 更新服务端已完成**：`/app/version|download|report` + `server/apks/` + `tools/publish_apk.py`；**P3 Excel/CSV 导入已完成**：`POST /api/test/cases/import` + 模板下载 + 用例页导入弹层，只写基线、预览/逐行错误/失败整体回滚/digest 防串，默认重复策略 `skip`，覆盖需手动切换）**工位心跳已完成**：`station_heartbeats` 独立表 + `POST /api/test/stations/heartbeat` + 执行 App 20 秒周期上报，在线只看心跳记录，旧 `app_seen` 回填为 `source=legacy`；待办：pending 视频超 24 小时置 `failed`；两个 App 端的检查/下载/签名校验逻辑（另一条线实现，服务端已就绪）。

**P2**
5. 用例脚本化 / 基线回归告警。
6. TLS 与更强鉴权（现在只有明文 token，仅限可信局域网）。

**已决策但暂时搁置：monkey 任务下发**（用户明确「先放放」，别主动实现，除非再提）。已确认的边界：
- 崩一次即停 = **可选**，默认仍是「崩溃后继续」
- 任务结束后采集不停，**多采 30 秒**再收尾
- 结束后**不清数据**
- 任务运行期**锁死下发指令**（不可中途改包名/停止）
- 点击频率 **1000 ms/次**（体感游戏靠摄像头捕捉动作，频率高了会一直卡在捕捉界面）
- **砍掉**压力档位
- 盒子强制插电，不需电池保护逻辑

---

## 9. 协作约定

- 改完功能**先跑 selftest**，加功能就加断言（234 项是当前基线，只增不减）。
- 前端**不引 CDN / 外部字体 / 图标库**，内网可能无外网。
- 提交信息用中文、写清「改了什么 + 为什么」，一次提交一件事。
- 用户偏好：**先分析再动手**，改动前说清楚影响范围；涉及多台真机的操作要说明需要他手动做什么。
- 不要把 token、内网 IP、APK 提交进仓库（`agent/config.json` 里已有 LAN IP，属部署样板，保留即可）。

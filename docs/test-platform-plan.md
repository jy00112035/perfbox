# PerfBox 测试执行平台 · 开发计划

> 状态：计划待评审 · 日期：2026-11-12 · 依据：[test-platform-design.md](test-platform-design.md)（先读设计再读本文）
> 原则：每阶段独立可验收、每阶段结束跑 selftest 全量回归、不破坏现有 29 项基线；
> 提交与部署遵守现行约定——**未经确认不 commit/push、不重启生产 8765、不动真机**。

---

## 0. 总览

| 阶段 | 内容 | 产出可验收物 | 预估 | 依赖 |
|---|---|---|---|---|
| 0 | 构建环境 + Android 工程骨架 | 两 APK 空壳可装机 | 0.5 天 | 需用户批准装 JDK/SDK/Gradle |
| 1 | 服务端用例域（表/API/上传/管理页） | 无 APP 也全流程可跑 | 2 天 | 无 |
| 2 | 执行 APP + 录制 APP | 手机上全流程真录 | 3 天 | 阶段 0、1 |
| 3 | Agent 联动 + 看板互链 | 用例↔性能闭环 | 1 天 | 阶段 1（可与 2 并行） |
| 4 | 真机联调 + 文档 + 上线 | 现场可用 | 1 天 | 全部 |
| 5（可选） | run 日志（logcat）采集 | 单台灰度可用 | 单独排期 | 阶段 4 之后 |

合计约 **7.5 人天**（不含可选的阶段 5）；阶段 2 是不确定性最大的部分（Android 工具链 + ROM 行为）。

每阶段完成定义：代码 + selftest 全绿 + 文档同步 + 截图/录屏证据（UI 类）+ **经用户确认后一次 commit**。

---

## 阶段 0 · 构建环境与 Android 工程骨架（0.5 天）

> 前提：用户批准在本机安装约 1–2 GB 工具链（JDK 17、Android SDK cmdline-tools + platform/build-tools、Gradle；安装目录固定在 `C:\Users\Admin\AppData\Local\Android` 与项目外，不污染仓库）。

| 任务 | 内容 | 验收 |
|---|---|---|
| T0-1 安装工具链 | JDK17（Temurin zip 免安装）+ cmdline-tools + `sdkmanager --install "platforms;android-34" "build-tools;34.0.0"` + Gradle 分发包；全程记录命令清单备现场复刻 | `java -version`、`gradle -v`、`sdkmanager --list_installed` 输出正常 |
| T0-2 双工程骨架 | `apps/executor-app`、`apps/recorder-app`：Gradle Kotlin DSL、`minSdk 26 / target 34`、applicationId 定型、**同一 debug keystore**（两 APK 共用签名便于调试；跨设备录制控制已改为 Server 中转，不再依赖 signature 权限；密钥放 `apps/keystore/debug.jks` 并 gitignore 说明）、`.gitignore` 屏蔽 `build/`、`local.properties` | 两条 `gradlew assembleDebug` 各产出 APK |
| T0-3 APK 装机验证 | `adb install` 到任一台可用手机（届时找用户要测试手机；无手机则装机验证顺延到阶段 2 一起） | 手机桌面出现两个图标 |

交付物：`apps/` 目录 + 环境安装清单（`docs/android-build-setup.md`）。

---

## 阶段 1 · 服务端用例域（2 天，无 APP 参与即可验收）

| 任务 | 内容 | 涉及文件 | 验收 |
|---|---|---|---|
| T1-1 存储层 | 设计 §4 全部 DDL + `sessions.case_run_id` 自动迁移；`Store` 新增：persons/stations/cases/assignments/runs 的 CRUD、`session_perf_summary()`（fps/cpu/mem/错误聚合，供结果页）、`run_busy_on_station()`、启动时 12 h `running` 兜底置 `error` | `server/storage.py` | 单元级冒烟：内存库跑一遍 CRUD + 迁移；旧 `perfbox.db` 副本打开不报错且补列 |
| T1-2 路由分流 | 新增 `server/testapi.py`：`/api/test/*` 与 `/test.html`、`/test.js` 的 Handler 逻辑按前缀分流挂进 `app.py`（`app.py` 只加 ~30 行分发，避免继续膨胀） | `server/app.py`、新 `server/testapi.py` | 分发不破坏既有 9 个端点；`/api/test/bootstrap` 可用 |
| T1-3 用例/分配/人员/工位 CRUD | 设计 §5.1 的表格式端点；输入校验（title 非空、steps 数组元素 ≤500 字、station.device 必须命中 `/api/devices` 或历史会话出现过的 device） | `server/testapi.py` | curl 全端点正反用例 |
| T1-4 run 生命周期 | `POST /api/test/runs`（软锁 409 station_busy；`runs.assignment_id` 落库并联动 `assignments.state`；`perf` 一律 `false`——阶段 3 接 Hub）、`POST /runs/<id>/result`（幂等）、`POST /runs/<id>/cancel`、`GET /api/test/tasks`、`GET /api/test/results`（perf 摘要先返回 `null` 占位） | `server/testapi.py` | curl：创建→标记→重复标记返回 duplicate |
| T1-5 视频上传与点播 | 标准库 multipart 流式解析（字段白名单 `file`、单文件上限 500 MB、`.part`→原子改名）；同一 run 的所有段共用 `<run_id>` 前缀 + 两位段号（`<run_id>-<NN>.mp4`）；上传与断点续传以段为单位，同 run 同 `seg` 幂等，各段独立重传、单段失败不影响其他段；`GET /api/test/video/<file>` 文件名白名单 + Range/206 | `server/testapi.py` | curl 构造假 mp4 上传→列表出现→带 Range 请求返回 206；路径穿越请求 404；单段失败重传不影响其他段 |
| T1-6 artifacts 保留 | `--artifact-days`（默认 14）、`--artifact-gb`（默认 300）启动参数；`_retention_loop` 扩展双规则；`.part` 24 h 清理；过期清理按 `<run_id>` 前缀整组删除全部段（不允许只删前段）并回写 `video_state=expired` | `server/app.py`、`server/storage.py` | 临时库造 3 个假视频 + 小上限参数验证删旧/置 expired；确认整组删除 |
| T1-7 管理页 | `test.html` / `test.js`：四个页签（用例/分配/结果/工位人员），风格复用现有 CSS 变量；看板页脚互链 | 新 `server/static/test.html`、`test.js`（CSS 复用 style.css） | Edge headless 截图四页签 + CRUD 全走一遍；console 无错误 |
| T1-8 selftest 扩展 | 新增检查：bootstrap、case CRUD 往返、分配、run 创建（perf=false）、result 幂等、multipart 上传、Range 206、results 含视频路径、artifacts 过期清理（小参数）——预期 +9 项 → **38 项** | `tools/selftest.py` | `38/38 checks passed` |
| T1-9 文档同步 | protocol.md 升 v0.4（新端点表 + run 生命周期）；README 增「测试平台」章节（服务端部分）；HANDOVER 代码地图补 `testapi.py`/`test.js` 行 + 新不变量（multipart 白名单、视频文件名正则、单工位软锁） | `protocol.md`、`README.md`、`HANDOVER.md` | 文档评审 |

里程碑验收（设计 §9-1）：`curl + 假视频` 在管理页完整走通「建用例→分配→(模拟 APP)开始/标记→传视频→看结果/播视频」，38 项全绿，截图归档 `tmp/shot/`。

---

## 阶段 2 · 两个 Android APP（3 天，不确定性最高，逐日验收）

### 2A 执行 APP（约 1.5 天）

| 任务 | 内容 | 验收 |
|---|---|---|
| T2-1 网络层 | `Api` 单例：HttpURLConnection + org.json；Server 地址配置页（SharedPreferences）；10 s 超时 + 2 次重试；统一错误文案 | 单元冒烟：`bootstrap` 拉到工位/人员 |
| T2-2 选工位/选人页 | bootstrap 数据驱动的两个列表页；选中持久化，可从设置改 | 真机：两次进入不再重选 |
| T2-3 任务页 | `/api/test/tasks` 三段（待执行/进行中/今日完成）；60 s 轮询 + 手动刷新 | 真机：分配后 1 分钟内出现在手机 |
| T2-4 用例详情 + 开始执行 | 调 `POST /api/test/runs`；`perf:false` 黄条提示；Server 随 run 创建向该工位录制 APP 下发 `rec_start`，响应 `recorder_online:false` 时灰条提示；进行中卡片计时 | 真机：服务端建 run、软锁生效（第二个工位占用请求 409 有提示）、支架录制端起录 |
| T2-5 标记结果 | pass/fail/skip/blocked + 备注；确认框文案（将停止录制与性能采集）；提交后 Server 下发 `rec_stop`；失败入本地队列重试 + 角标 | 真机：结果 30 s 内到 Server；飞行模式标记→恢复后队列补传 |
| T2-6 上传队列 | `queue.json` 持久化 + 前台重试 + 「待同步 N 条」角标 | 演练 §8.1 |

### 2B 录制 APP（约 1.5 天）

| 任务 | 内容 | 验收 |
|---|---|---|
| T2-7 权限与手动模式 | `RecorderActivity`：相机/麦克风权限引导、取景预览、手动开始/停止（先让单 APP 自证可录） | 真机能出 mp4、时长/分辨率符合参数 |
| T2-8 前台服务 + MediaRecorder | 720p/2.5 Mbps/30 fps/AAC 128k；不支持时 CamcorderProfile 降级；通知常驻（含用例名与本地停止按钮）；按体积自动切段（阈值约 295 MB，不停止录制；实测码率低时段时长会显著超过 15 分钟） | 锁屏 10 分钟录制不中断（前台服务不被杀）；写满阈值产生 `-01` 段 |
| T2-9 录制控制接入（经 Server） | 录制 APP 用 WS 连 `/ws?role=recorder` 并上报绑定工位；接收 `rec_start/rec_stop/rec_cancel`，上行 `rec_event`；不再使用同机 Intent 与 `signature` 权限 | 执行 APP 一键起录/停录（跨设备生效）；无 token 的连接无法下发指令（401） |
| T2-10 上传队列 | 按段 multipart 上传 `/api/test/upload?run=<id>&seg=<n>`；200/409 视为成功并删本地；失败 30 s 退避 ×10 后留队列；各段独立重传，单段失败不阻塞其他段；本地最多缓存 2 个视频防占满 | 断网停录→恢复后自动补传成功；重复上传遇 409 正常终止；单段失败时其他段照常上传 |
| T2-11 ROM 白名单演练 | 两台手机（执行手机 / 支架录制手机）逐台设置自启动/电池白名单并记录（写入部署清单） | 连杀后台 3 次仍能接收 `rec_start` 拉起（Server 重连补发） |

里程碑验收（设计 §9-2/3）：真机全流程——开始→录着执行→标记→视频上传→管理页可播可拖进度。

---

## 阶段 3 · Agent 联动与看板互链（1 天，可与阶段 2 并行）

| 任务 | 内容 | 涉及文件 | 验收 |
|---|---|---|---|
| T3-1 run↔会话绑定 | `Hub.new_session(st, pkg=st.pkg, case_run_id)` 传 run_id（`pkg` 取 Agent 上报的当前受采包名，不新增人工录入）；`/api/test/runs` 里定位 station.device 的 `DeviceState` 在线则开新会话、离线则 `perf:false`；`result` 端点里 `stop_session`；`/api/test/results` 的 `perf` 由 `session_perf_summary()` 实算 | `server/app.py`、`server/testapi.py`、`server/storage.py` | mock agent 在线时 run 创建后 `sessions.case_run_id` 落库；离线建 run 不报错 |
| T3-2 看板回放互链 | 看板支持 `#session=<id>`（或 `?session=`）进入即回放该会话；结果页「性能详情」弹层链过去 | `server/static/app.js`、`test.js` | 结果页点链接→看板直接回放该 run 的会话 |
| T3-3 selftest | 新增 3 项：run 创建触发 mock agent 新会话、`case_run_id` 落库、results 的 perf 摘要与该会话 CSV 行数/均值一致 → **41 项** | `tools/selftest.py` | `41/41 checks passed` |

---

## 阶段 4 · 真机联调与上线（1 天）

| 任务 | 内容 | 验收 |
|---|---|---|
| T4-1 全链路真机联调 | 工位真机（盒子 + Agent + 测试手机）跑 10 条真实用例：含 2 条断网、1 条 Agent 离线、1 条录制崩溃重试 | 设计 §8 各行逐条演练留证据 |
| T4-2 数据核账 | 抽 3 条 run 核对：视频可播、perf 摘要与看板一致、errors 统计一致 | 人工核账记录 |
| T4-3 上线部署 | 与用户确认后：重启生产 8765（带上 `--artifact-days/--artifact-gb`）、两 APK `adb install` 到测试手机、ROM 白名单逐台设置、工位/人员/用例首版录入 | 现场可用 |
| T4-4 文档收尾 | README 测试平台章节完稿、`docs/android-build-setup.md`、HANDOVER 更新（新文件行数、自测 41 项、新不变量、部署一节） | 文档评审 |
| T4-5 提交推送 | 经用户确认后按阶段分次 commit（0–3 阶段各一次或合并一次，提交信息中文）→ push Gitee | 仓库与文档一致 |

## 阶段 5（可选）· run 日志（logcat）采集（阶段 4 之后单独立项，不并入阶段 4）

> 前置：功能**默认关闭**（`--run-logcat-devices` 为空）；实现与上线单独安排时间窗口。该功能改动落在 `agent/*.py`，合入后两台执行机下次启动会触发自升级，因此必须按「先一台、稳了再第二台」灰度，未确认窗口前不合入/不启用。

| 任务 | 内容 | 涉及文件 | 验收 |
|---|---|---|---|
| T5-1 run 日志采集 | 设计 §11：`runs` 增 `pkg/log_state/log_segments/log_bytes/log_error`（`pkg` 为起始包名），新增 `run_log_segments` 段元数据表（`run_id+seg` 主键，记每段实际包名、行数、起止时间）；Agent 侧采集**跟随 Agent 上报的实际在采包名**（`logcat --pid *:W`，不支持 `--pid` 时按 pid 内存过滤）+ `am_crash/am_anr` 事件过滤（只留目标包名 W/E/crash/ANR，丢弃 I/D/V，不采整机）；**中途换包切新段并在段元数据记当时包名**（不结束 run）；每 15 分钟切段、gzip 落 `<run_id>-NN.log.gz`；`POST /api/test/log/upload?run=&seg=`（与视频同构但独立端点/目录/配额，段级幂等、独立重传，上传携带 `pkg/lines/started_at/ended_at` 并 upsert 段元数据）；`GET /api/test/log/<file>`、`DELETE /api/test/logs/<run_id>`（整组删文件与段元数据）；**cancel 的 run 在 `log_stop` 后整组删除日志、置 `deleted`（与视频同口径，不保留）**；**经用户确认不做脱敏**，日志按原样存储；`--log-days 14 --log-gb 30 --log-max-mb 50`；`--run-logcat-devices` 默认空（关闭）；结果页按段显示包名、查看/整组删除；`log_start/log_stop/log_event` 与三个 HTTP 端点**待随 protocol v0.5 定义** | `agent/*.py`、`server/app.py`、`server/storage.py`、`server/testapi.py`、`server/static/test.html`、`test.js`、`tools/selftest.py` | 默认关闭时零采集、零请求；首台工位灰度只出现目标包名 W/E/crash/ANR（无 I/D/V）；**中途换包后产生新段，且各段 `run_log_segments.pkg` 与当时在采包名一致**；段各自重传、单段失败不影响其他段，重复上传返回 409 且不改写首段元数据；**cancel 的 run 日志文件与段元数据全部删除、`log_state='deleted'`**；日志内容为原始文本（不做脱敏，含账号/包名等字段照存）；结果页可查看并整组删除；14 天 / 30 GB 独立配额生效且不挤占视频；第二台加入后既有验收 1–7 不回归；selftest 增日志相关断言全绿 |

---

## 5. 风险与对策

| 风险 | 等级 | 对策 |
|---|---|---|
| Android 工具链安装/代理问题（JDK、SDK 下载需外网） | 高（阶段 0 唯一硬前提） | 全部走 zip 免安装分发；失败则 APK 部分整体顺延，服务端（阶段 1/3）不受阻先行 |
| 国产 ROM 杀后台导致 `rec_start` 收不到 | 高 | 支架手机录制 APP 前台常驻 + 现场白名单清单（T2-11）；WS 重连后 Server 补发指令；执行 APP 主流程不被录制失败阻塞（§8.4） |
| multipart 手写解析边界（超大上传占满 8765 单端口连接） | 中 | 流式逐块写盘不做内存缓冲；500 MB 上限；`_pump` 已是每连接独立线程，不影响采样通道 |
| 视频容量超预期（>300 条/天或码率上调） | 中 | 双上限参数化，现场一条命令调整重启 |
| 管理页页签多、原生 JS 工作量被低估 | 中 | T1-7 拆四页签独立提交；先表格后弹层，砍装饰 |
| SQLite 上传回填与采样写并发竞争 | 低 | 沿用 `Store` 单 RLock 串行化（既有模式）；视频文件不在 DB |
| 生产 Server 重启窗口 | 低 | 上线前置确认（现行约定）；重启一次同时激活 30 天保留期 + 测试平台 |
| 日志功能改 `agent/*.py` 触发两台执行机自升级 | 中 | 默认关闭（`--run-logcat-devices` 空）；先一台灰度、稳定后再第二台；实现与上线单独时间窗口；回滚只需移除 device 重启 Server；不并入阶段 4 |

---

## 6. 与现有系统的相容性清单（开发中随时对照）

- Server 仍零 pip 依赖：multipart/Range/分页全部标准库实现；
- 端口仍只有 8765：视频上传、点播、管理页、既有看板与 WS 全在一口；
- Agent 代码零改动（性能联动）：`/api/version` 哈希范围不含新增的服务端文件，两台执行机不因测试平台/视频功能触发自动升级；**可选的 run 日志功能例外**（改 `agent/*.py`，默认关闭、按工位灰度，阶段 4 之后单独排期，见 T5-1）；
- `perfbox.db` 新表用 `CREATE TABLE IF NOT EXISTS` + 探测加列，老库无感升级；
- `dist/` 部署包内容不变（apps/ 与服务端新静态文件由 git 仓库分发，make_bundle 本期不动）；
- selftest 基线只增不减：29 → 38 → 41。

## 7. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-11-12 | 初版（依据四项决策：单摄录制 / 原生双 APP / 网页管理 / 预绑定工位） |
| 2026-11-14 | 录入已拍板决定：runs.assignment_id、开跑包名取 Agent 上报、录制控制经 Server 中转、视频 15 分钟切片、多段视频按段上传/整组清理；新增可选阶段 5（run 日志采集，默认关闭 + 灰度）；run 日志三项已定：cancel 整组删除、换包切段并在段元数据记包名、经用户确认不做脱敏 |
| 2026-11-15 | 两处口径调整（用户拍板）：① 取消录制＝run 作废（`status=cancelled`）：无结果记录、不参与通过率/结果列表/看板汇总（仅 `?status=cancelled` 可查），性能会话按 stop 路径关闭并从看板隐藏，分配回待执行可重新开跑，视频/日志清掉；新增 `POST /api/test/runs/<id>/cancel` 并移除重放里的死分支。② 视频切片改为「按体积切」，阈值仍约 295 MB（`setMaxFileSize` 不变）；依据实测静态画面约 0.75–0.8 Mbps、15 分钟仅约 90 MB，单段时长可能显著超过 15 分钟 |

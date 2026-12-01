# PerfBox · 本地安卓性能采集工具（MVP）

面向 **Android 体感游戏 / youdoo box** 的局域网实时性能看板。

```
Android 设备 --(adb / WiFi)--> Windows 执行机 Agent --(WebSocket / LAN)--> 本机 Server --> 浏览器实时曲线
```

纯 Python 标准库，**两端都不需要 `pip install`**；看板用原生 Canvas 自绘，不依赖 CDN，断外网也能用。
消息协议见 [protocol.md](protocol.md)。已通过 114/114 端到端自测（含双设备并行、断网补传、定向指令、错误采集、自动升级端点、数据保留清理、测试平台 CRUD、视频上传点播、run↔会话绑定与录制端通道、录制机拆分与指定/改名/原因码、项目/版本管理与版本内维护、分配页三级树筛选、App 更新清单与续传下载、Excel/CSV 导入、复测与历史、连接总览与车间地图、记录页按天筛选 + 关键字搜索）。

## 已实现

- **多设备并行**：Server 按 device 分片，每台设备独立会话 / 样本 / 控制指令；看板顶部设备条点击切换，执行机部署包一键自检
- 单设备 1 Hz 实时采集：FPS、Jank、帧间隔 p95/max、App CPU、整机 CPU、内存 PSS、可用内存、温度
- 4 个独立异步 probe，各自持有一条长连 `adb shell`，慢命令不阻塞快命令
- **错误采集与统计**：流式 logcat 抓取被测应用 + 系统关键 tag 的错误（Java 崩溃 / ANR / native 崩溃 / 应用 E 日志），按指纹聚类去重后落库；看板新增错误率曲线、错误 KPI 与「错误 Top」列表，报错趋势图悬停时显示跟随鼠标的时间游标（横轴直接标出对应时间），`/api/errors` 出聚合报告
- **执行端自动升级**：每次启动先与 Server 比对 agent/common 代码哈希，不一致自动下载覆盖并重启一次（只动 .py，不碰配置与数据），`config.json` 的 `auto_update: false` 可关
- 本机 Server：会话管理、SQLite 落库、Viewer 广播、指令下行、CSV 导出
- 实时看板：7 组曲线 + 数值卡、2/5/10 分钟窗口、场景打点、历史回放、断线自动重连与快照恢复；性能页内置「内存分析」——打点区间 PSS 阶差（同一场景再次到达应回到上次水准，抬高标「未回落」）+ 会话级斜率提示（疑似缓慢泄漏 / 无明显趋势 / 整体回落）
- 断网不丢数据：本地 JSONL spool + `seq` 去重 + ack 清除 + 重连补传（样本与错误共用同一通道，崩溃记录也不丢）
- 应用名映射：从 APK 的 `application label` 读中文游戏名，看板与会话列表显示「脑力训练营」而不是 `com.youdoo.yd1072`
- `--mock` 模式：没有真机也能先把整条链路跑起来（mock 下同样合成崩溃 / ANR / 错误日志，可离线验证错误链路）
- **测试用例管理与执行**（`/test.html`）：项目 / 版本 / 基线三层口径（基线唯一，版本＝基线＋差异）；用例库 CRUD 与版本内新增/修改/「本版不要」；批量分配给人员与工位（**只从发布版本分配**，先预览「共 N 条，其中 M 条已分配 / K 条已被他人待办」；**同一版本内一条用例只归一个人**，跨执行人自动互斥，换工位重分时同人同用例的旧待办自动取消）；分配页左侧三级模块树 + 类型（功能/性能/其他）筛选，两者「并且」，带条数与分页，支持跨页勾选；按工位开工 / 结单（工位同时只允许 1 条 run，占用返回 409）、执行结果与**真实性能摘要**（FPS / P95 / 内存 / 错误数，来自该 run 的性能会话）、工位与人员维护；执行端录制的视频按段上传（单文件 500 MB 上限）并可 Range 点播
- **run ↔ 会话 ↔ 录制端联动**：开工时 Server 用现有 `session` 帧新建性能会话并写入 `sessions.case_run_id`（Agent 端零改动），结单关闭会话；录制端 APK 连 `/ws?role=recorder` 后，开工/结单/取消分别下发 `rec_start`/`rec_stop`/`rec_cancel`，录制端回 `rec_event` 落库；离线不阻塞流程，重连后补发未确认指令，已确认的 stop 不重复
- **单端口防重复绑定**：启动时先探活端口，已有实例监听就打印原因并以退出码 2 退出，避免两个 Server 在 Windows 上同时绑同一端口、请求被随机分走
- **App 自动更新（执行端 / 录制端各自独立）**：服务端 `server/apks/<app>/index.json` 下发 `x.y.z` 版本码、大小、SHA-256、更新说明与强制策略；`GET /api/test/app/version` 返回明确结论（清单缺失/损坏时返回 `policy=no_release|degraded` + `update=false`，App 可直接放行），`/app/download` 支持 Range 续传，`POST /app/report` 收集下载/校验/安装失败；发布用 `python tools/publish_apk.py`
- **Excel / CSV 用例导入（只进基线）**：用例页「导入 Excel / CSV」上传 16 列模板，自动识别表头与常见别名；先预览（新增 / 修改 / 跳过 / 无变化、逐行错误、缺「测试项」条数、悬空引用），确认后带 `digest` 提交，整批单事务、失败整体回滚；重复编号**默认跳过**，可手动切换覆盖 / 整批拒绝；`.xlsx` 用标准库解 ZIP+XML，不引入依赖。导入行立即进入三级模块树与类型计数，拉入版本后即可被分配页筛选到
- **复测保留历史**：已跑完的分配可再开一次 run（`POST /api/test/assignments/<id>/rerun`），旧 run 原样保留、不删不改；结果列表默认只显示「同一版本 + 同一用例 + 同一执行人」的最新一条（不同人各一行），行内标注「第 N/M 次 / 最新」并可点「看历史」翻各次；执行端可问「某人今天跑完哪些」（按 `ended_at`）；作废 run 不算一次复测、不进历史
- **项目与版本管理**：用例页顶部固定「项目 / 版本」导航，旁边直接写明「你现在在：项目 · 基线（标准用例）| 版本」，切换后用例、分配、结果三页同步跟随；「管理项目与版本」里可新建项目（只填名字，自动建好基线 + v1.0）、改名、停用/启用，版本可新建（可从基线带入全部用例）、查看本版差异并追加、归档/恢复。项目停用、版本归档都**不删除**，默认下拉里隐藏，历史 run 与结果照常可查
- **首页 · 车间地图**：`/test.html` 默认页，网格工位方块（灰空闲 / 蓝正在跑 / 橙在录没采集 / 红掉线或最近异常），块内三盏灯分别对应采集端 / 执行 App / 录制端；正在跑显示用例名、执行人、实时计时。卡片按 360–460 px 自适应（1366 与 1920 均无横向滚动，1–2 台工位也不会拉满屏），字号随卡片放大。上方今日账（跑完 / 通过 / 进行中 / 异常）可点击筛选，点方块右侧抽屉给曲线入口、最近结果与视频回放；采集盒子没连时直写「工位绑的设备 X 没连 · 现在在线的是 Y」，缺身份写「未记录」，不造假数据。工位页每行可「改绑设备」，设备下拉只列在线或最近 7 天出现过的设备（历史老设备保留在库里但不可选）
- **连接总览**：执行 App 60 秒内有任意接口请求即在线，采集端与录制端只看 WS 连接（不互相推断），每格都写「多久前还在」并附口径图例；采集端那一格还写明**是哪台机器**——执行端上报的机器名（`agent_id`）+ 服务端看到的来源 IP，同一设备多开时全部列出，都没上报写「未上报」；执行 App 那一路显示**当前是谁在用**（`X-PerfBox-Person` / `person_id` 上报人员 id，显示时按人员表取名字），未上报写「未选人员」、历史无数据写「未记录」
- **录制机拆分**：录制手机不再从属于工位，可用稳定 `recorder_id` 单独登记、改名（`PUT /api/test/recorders/<uid>`）、`GET /api/test/recorders` 查看；未绑工位（`station_id=0`）可跨工位使用。开跑/复测可带 `recorder_id` 指定机器，缺省按「该人该工位上次用过 → 工位绑定在线 → 无」；选不到只写 `rec_reason`（`recorder_id_invalid / recorder_not_found / recorder_offline / no_recorder`），不阻断开跑；命令只发到指定那台，结果与连接总览显示「录制手机 · 名字」
- **记录页按天筛选 + 关键字搜索**：结果列表、按用例翻历史、某人某天跑完三个查询统一用 `q`，不区分大小写地匹配用例标题 / 编号 / 备注，与日期（按结束时间落天）、项目、版本、人叠加；备注命中时行内展示命中片段，搜不到返回空列表

## 目录结构

```
perfbox/
├── common/ws.py             零依赖 RFC6455 帧编解码（Server / Agent 共用）
├── common/version.py        agent/common 代码内容哈希（自升级比对，两端共用）
├── server/
│   ├── app.py               HTTP + WebSocket Hub + 会话管理 + 升级下发（仅做路由分发）
│   ├── testapi.py           测试平台接口：用例 / 分配 / 结果 / 工位人员、run 生命周期、视频上传与点播、run 日志段
│   ├── caseimport.py        Excel/CSV 解析、表头映射、逐行校验与导入预览（标准库，无第三方依赖）
│   ├── storage.py           SQLite（sessions / samples / events / errors + 测试平台表 + 项目/版本四表）
│   ├── labels.json          应用名映射（运行时生成，重启不丢）
│   ├── artifacts/           录制视频分段（运行时生成，gitignore）
│   ├── logs/                run 日志段 <run_id>-NN.log.gz（可选功能，运行时生成，gitignore）
│   ├── apks/<app>/          执行端 / 录制端安装包 + index.json（publish_apk.py 生成，gitignore）
│   ├── static/              看板 index.html + style.css + app.js、测试管理 test.html + test.js
│   └── start.bat            本机双击启动
├── agent/
│   ├── agent.py             主循环、上报、补传、指令处理
│   ├── adb_shell.py         长连交互式 adb shell（Windows 兼容）
│   ├── probes.py            Frame / CPU / Mem / Thermal / Mock probe
│   ├── logprobe.py          流式 logcat 错误采集 + 指纹聚类 + 限流上报
│   ├── apk_label.py         纯标准库 AXML + resources.arsc 解析，读 APK 应用名
│   ├── update.py            执行端自升级客户端（哈希比对 / 下载 / 安全解压 / 重启）
│   ├── gui.py               执行端窗口（tkinter）：状态灯、改服务端 IP、启停、日志
│   ├── spool.py             本地 JSONL 缓冲
│   ├── labels.json          应用名缓存 / 手工覆盖（运行时生成）
│   ├── config.json         部署配置
│   └── start.bat            执行机双击启动
├── dist/executor/           一键部署包（tools/make_bundle.py 生成，整文件夹拷到执行机）
└── tools/
    ├── selftest.py          端到端自测（mock 模式，无需设备，91 项）
    ├── viewer_check.py      对运行中的 Server 做看板侧校验（快照 / 设备条 / 切换 / 回放）
    ├── publish_apk.py       发布执行端/录制端安装包（算 SHA-256、写 index.json、留 5 版）
    └── make_bundle.py       生成 dist/executor 部署包
```

## 三步跑起来

### 0. 先跑自测（可选，约 25 秒）

```bash
cd perfbox
python tools/selftest.py
```

会临时起一个 server + mock agent + viewer，验证实时推流、落库、CSV、打点、指令、断网补传、**双设备并行与定向指令、错误聚类上报与升级端点、保留期清理、测试平台用例/分配/run 生命周期、视频分段上传与 Range 点播、按组过期清理、run↔会话绑定与真实性能汇总、录制端 start/stop/重连补发、项目/版本种子与回填、项目新建自动基线+v1.0、项目停用/版本归档后历史仍可查、版本拉取/追加/剔除/差异四计数、三级模块树与类型「并且」筛选、分配预览与基线拒绝、App 更新清单/下载续传/上报、Excel/CSV 导入（模板/预览/重复策略/整批回滚/digest/树与类型可见）、清库工具**。看到 `91/91 checks passed` 即环境没问题。

### 1. 本机启动 Server

```bash
python server/app.py --port 8765 --token perfbox
```

或双击 `server/start.bat`。控制台会打印：

```
dashboard : http://127.0.0.1:8765/?token=perfbox
agent url : ws://192.168.1.20:8765/ws?role=agent&token=perfbox
```

浏览器打开 dashboard。**Windows 防火墙首次运行要允许 Python 访问专用网络**；若执行机连不上，手动放行 TCP 8765。改了 `--token`，页面 URL 也要带 `?token=你的token`。

### 数据保留（默认不删，到线只提示）

服务端**默认不删除任何数据**：样本/错误/事件、测试视频、run 日志全部永久保留。自动清理必须显式传参，默认值均为 0（关闭）：

```bash
python server/app.py --port 8765 --token perfbox                 # 默认：全不删
python server/app.py ... --keep-days 30                          # 可选：样本/错误/事件超 30 天删
python server/app.py ... --artifact-days 14 --artifact-gb 300    # 可选：视频按天/按容量删
python server/app.py ... --log-days 14 --log-gb 30               # 可选：run 日志按天/按容量删
```

- 显式开启后：启动时先清一次，之后每 6 小时再清一次；`sessions` 元数据始终保留（历史列表仍能看到会话）
- 不开启时启动日志会打印 `retention : auto-delete OFF`、`artifacts ... auto-delete OFF`、`run logs ... auto-delete OFF`
- **达到预警线只提示、不删文件**：默认视频 300 GB、run 日志 30 GB、磁盘剩余 10 GB（`--warn-video-gb` / `--warn-log-gb` / `--warn-disk-free-gb` 可改）。测试页顶部会显示当前占用、剩余空间和「先导出再手动删除」的建议
- 手动删除入口不变：结果页删除视频、日志弹层整组删除、清空测试数据

容量参考：单设备约 1200 条样本/小时 ≈ 0.3 MB/小时 ≈ 7 MB/天。执行端本地文件也不再滚动覆盖（spool、`errors_raw.log`、`agent.log`、`crashlogs/` 都只增不减），GUI 里会显示本地占用与磁盘剩余并提示导出后手动清理。

### 视频文件保留（录制分段）

执行端录制的视频落在 `server/artifacts/`，按 run 分段命名（`<run_id>.mp4`、`<run_id>-NN.mp4`）。**默认永久保留**；只有显式传 `--artifact-days` / `--artifact-gb` 才会自动清理：

```bash
python server/app.py --port 8765 --token perfbox --artifact-days 14 --artifact-gb 300
```

- 年龄按「run 组内最新一段的 mtime」判定，容量超限按组最旧优先，**按 run 整组删除**，不会只删前几段留下后几段
- 清理在启动时与每 6 小时周期任务里执行；删掉的 run 标记 `video_state='expired'`，结果页显示「已过期」
- 上传中断留下的 `.part` 也只在开启上述任一上限后才会按 24 小时清理

### run 日志采集（可选，默认关闭）

给指定工位开启「一次 run 采一份 logcat 日志」：Agent 按 15 分钟切段、gzip 压缩后上传，服务端落在 `server/logs/<run_id>-NN.log.gz`，结果页可分段查看、下载或整组删除。

```bash
python server/app.py --port 8765 --token perfbox \
  --run-logcat-devices 192.168.20.170:5555 \
  --log-days 14 --log-gb 30 --log-max-mb 50
```

- **默认关闭**：`--run-logcat-devices` 为空时，创建/结单/取消 run 不下发任何 `log_*` 消息，不写日志目录，结果页只显示「无日志」
- 只有列出的设备且 Agent 在线、run 有包名时才下发 `log_start`；按设备逐个灰度，回滚只需从参数移除并重启
- 采集端实现在 `agent/logrun.py`（主通道 `*:V` + events ANR 双流；目标进程 pid 全级别保留、其他进程只留系统关键 tag 的 W+；`-T` 回溯 10 秒起抓，不回放历史缓冲区；段首写机型/系统/构建号/APK 版本；fail 追加 dumpsys audio + gfxinfo 诊断段；15 分钟/50 MB 切段、gzip 分段上传、30 s×10 退避、discard 清本地 spool）；执行机 Agent 启动时自动升级，**已在运行的 Agent 需重启一次**才会加载采集逻辑
- 日志默认**永久保留**：`--log-days` / `--log-gb` 默认 0（不自动删），显式开启后按 run 整组删除并标记 `log_state='expired'`；`--log-max-mb` 单段上限默认 50 MB（上传时拒绝超大段，不删已有数据）
- 占用达到 `--warn-log-gb`（默认 30 GB）时只在测试页顶部提示导出后手动删，不会自动清理
- **只保留 fail 的日志**：执行中照常采集；提交 **pass** 时服务端在同一请求内下发 `log_stop{discard:true}` 并整组删除该 run 的日志（`log_state='discarded'`），不等采集端确认；pass 之后的迟到段一律 409 `log_discarded`，已落盘也会删掉。`fail` 保留可下载，`blocked/skip` 也保留；断网/超时/未结单不预删，补传后按最终结果处理
- 取消的 run 下发 `log_stop{discard:true}` 并整组删除，不给作废记录留日志
- 协议字段见 `protocol.md` v1.2「日志口径（只保留 fail）」；结果行 `logs` 含状态、段数、字节与各段包名，`discarded` 在页面上显示「不保留」

### 测试管理页

浏览器打开 `http://127.0.0.1:8765/test.html?token=perfbox`（看板页脚也有入口），四个 Tab：**用例**（项目/版本下拉 + 「版本管理」弹层：本版用例数 / 差异合计 / 未纳入数 / 基线总数四个计数、未纳入清单与「从基线追加」、差异三栏；基线可直接增改，改基线前提示影响多少个版本，版本内编辑会生成本版独立行，删除＝「本版不要」且可撤销；工具栏「导入 Excel / CSV」可先下载 16 列模板，上传后先预览新增/修改/跳过/无变化与逐行错误，确认才写库，且只写基线）、**分配**（选项目/版本后按三级模块树 + 类型筛选，带条数与分页，支持全选本页/反选/按筛选全选与跨页勾选；指定人员/工位后先预览再提交）、**结果**（按日期/人员/状态筛选，行内显示**该 run 会话的真实** FPS / P95 / 内存 / 错误数，带「看板回放」深链、视频播放与日志入口）、**工位人员**（人员与工位维护，工位绑定设备并分别显示 Agent 与录制端在线状态）。基线视图不提供分配入口，请切到具体版本。接口全部要求 `?token=`，与看板同一个 token。

结果行的「看板回放」会打开 `/?token=...#session=<id>`，看板启动后自动载入该会话的历史曲线与错误。

**首页 · 车间地图**（打开测试页默认就是这一页）：一台工位一个方块，网格自动排列；灰 = 空闲、蓝 = 正在跑、橙 = 在录但没在采集、红 = 采集端掉线或最近一次异常。正在跑的方块直接写用例标题、执行人，并在方块上按秒走时。每个方块底部三盏灯分别是采集盒子、执行 App、录制手机，各自带设备号尾号或录制手机名，不点开也能看出缺哪一环；从没连上的写「从没连上」，旧数据缺身份的写「未记录」。上方是今天的账（跑完 / 通过 / 正在跑 / 异常），点「跑完」「通过」「异常」会带着日期跳到结果页，点「正在跑」就地只留蓝/橙方块。点方块右侧滑出详情：三路连接、正在跑的计时与曲线入口、最近一次结果与视频回放入口。导航统一为 首页 / 用例 / 分配 / 结果 / 工位 / 监控台，监控台仍是独立看板。数据源是 `GET /api/test/home`，口径见 `protocol.md`「车间地图口径」。

**连接总览**（「工位人员」页顶部）：每台工位一行，三盏灯分别对应采集端、执行 App、录制端，旁边写「刚刚还在」或「N 秒/分钟/小时前还在」。口径固定写在表格下方的图例里：**执行 App 60 秒内有过任意接口请求算在线**，**采集端与录制端只看 WebSocket 连接在不在**，不用心跳时间推断；红灯那一格可以点开，会直说意味着什么、该去那台机器做什么。执行 App 需要带上工位身份（请求头 `X-PerfBox-Station`，旧版可用 `station_id` 查询参数或 `X-PerfBox-Device`），否则会被判为离线。接口见 `GET /api/test/connections`。

### App 安装包发布（执行端 / 录制端）

```bash
# 版本号只增不减，x.y.z → code = x*10000+y*100+z
python tools/publish_apk.py --app executor --file apps/executor/app-release.apk \
    --version 1.2.0 --notes "修复结果页闪退" [--mandatory] [--min-supported 1.1.0]
python tools/publish_apk.py --app recorder --file apps/recorder/app-release.apk --version 1.0.1
```

脚本会算 SHA-256、把包放到 `server/apks/<app>/`、原子更新 `index.json`，只留最近 5 个版本。App 通过 `GET /api/test/app/version?app=executor&code=<本机版本码>` 取结论（`update` / `mandatory`），再走 `/api/test/app/download/...` 下载（支持断点续传），下载后按 `size`+`sha256` 与 APK 签名自检。


### 2. 执行机部署（另一台 Windows PC）

**推荐用部署包**：先在本机跑一次 `python tools/make_bundle.py`（会自动把 LAN IP 写进包内配置，并把本机 `adb.exe` 一起打进去），然后把 `dist/perfbox-executor.zip`（约 4 MB）拷到执行机解压，或直接拷 `dist/executor/` 整个文件夹。

执行机上**只需要装 Python**，不用装 Android platform-tools（adb 已随包在 `bin\`）：

1. 装 Python 3.8+，安装时勾选「Add python.exe to PATH」，官方包默认勾选的「tcl/tk and IDLE」保留（界面需要它）
2. 双击 `check.bat` 做 4 项自检：TCP / HTTP 健康 / WebSocket token / adb 设备。全 PASS 再往下
3. 双击 `start.bat`，弹出「PerfBox 执行端」窗口：
   - 顶部大圆点即状态：灰=未启动、黄=启动中、绿=已连接正在采集、红=断开重连
   - 「服务端配置」填 IP / 端口 / token 三项；也可以整段粘贴
     `ws://192.168.1.20:8765/ws?role=agent&token=perfbox` 按回车自动拆分
   - 「被测设备」留空=自动选 adb 第一台；WiFi 盒子填 `<盒子IP>:5555`
   - 点「测试连接」三项全绿后点「启动采集」；配置自动写回 `agent/config.json`
   - 「打开看板」直接在本机浏览器打开那台 Server 的看板
4. 窗口变「已连接 · 正在采集」即成功；下方日志与真实控制台输出一致（`[net] connected`、`[stat] sent=… acked=…`），并同步写入 `agent/agent.log`
5. 回到 Server 那台电脑的浏览器，顶部「被测设备」条会出现这台设备

两个脚本都会先检测 `python` 是否在 PATH，缺了会给出明确提示而不是窗口一闪而过。TCP 不通时在本机（Server 侧）以管理员执行一次：
`netsh advfirewall firewall add rule name="PerfBox 8765" dir=in action=allow protocol=TCP localport=8765`

Python 缺 tkinter 或无图形环境时用 `start_console.bat`（纯控制台，功能等价）。

config 关键项（正常用界面即可，不必手改；完整字段见 `dist/executor/agent/config.json` 与 README.txt）：

```json
{
  "server": "ws://192.168.1.20:8765/ws?role=agent&token=perfbox",
  "agent_id": "",
  "adb_path": "adb",
  "adb_connect": "192.168.20.91:5555",
  "device": "192.168.20.91:5555",
  "package": "",
  "auto_package": true,
  "layer": "",
  "refresh_ns": 0,
  "hz": 1,
  "app_labels": true,
  "label_cache": "labels.json",
  "spool_path": "spool_{device}.jsonl"
}
```

不用部署包、手工拷贝也可以：把 `agent/` 和 `common/` 两个文件夹**同级复制**过去（`agent.py` 依赖上一级的 `common/ws.py`），双击 `agent/start.bat` 同样出界面。

`app_labels` 开启应用名解析（见下节），`label_cache` 是执行机上的缓存文件。

`adb_path` 默认 `"adb"`：Agent 会**优先使用包内 `bin\adb.exe`**，包内没有才回退到 PATH 里的 adb；填绝对路径则强制用指定的那个。所以执行机不需要装 platform-tools，也不会和你机器上别的 adb 版本打架。

`server` 必须填 Server 那台机器的 **LAN IP**，不要写 `127.0.0.1`（那指执行机自己）；Server 和 Agent 在同一台机器调试时才填 `127.0.0.1`。`device` 留空则自动选 `adb devices` 里第一台；`adb_connect` 非空会先执行 `adb connect`。`PERFBOX_AGENT_ID` 已默认取 `%COMPUTERNAME%`，多台执行机天然不冲突。

内置的 HTTP 健康检查**已绕过系统代理**——执行机开着 Clash 之类的代理时，`http://192.168.x.x` 会被代理劫持返回 403/407，工具不受影响。

`auto_package` 为 `true` 时每 3 秒自动跟随前台应用，并且**会随包名重新解析 FPS 渲染层**（盒子上游戏随时切换，这比填死包名省事），默认开启；测固定游戏时可设 `false` 并填死 `package`。命令行 `--package` 会自动关闭自动跟随。`refresh_ns` 为 `0` 表示自动读刷新周期。

### 3. 连设备并启动

yoodoo box 一般走网络 adb（执行机用包内 adb 即可，`cd` 到部署包目录）：

```bash
bin\adb.exe connect <盒子IP>:5555
bin\adb.exe devices
```

若盒子还没开网络 ADB：用 USB 连一次执行 `adb tcpip 5555`，或在开发者选项里打开「网络 ADB 调试」。然后：

```bash
cd agent
python agent.py --config config.json
```

或双击 `agent/start.bat`。没有真机时先验证链路：

```bash
python agent.py --config config.json --mock
```

### 4. 多设备 / 多执行机

- **多台执行机各带一台设备**：每台拷一份 `dist/executor`，`agent_id` 默认取 `%COMPUTERNAME%` 不用改
- **一台执行机带多台设备**：复制整个 executor 文件夹为多份，各自设置 `PERFBOX_DEVICE`（或 config 的 `device`）；spool 文件名已按设备名自动隔离（`spool_{device}.jsonl`）
- Server 自动按 device 分片：独立会话、独立样本、独立控制指令；看板顶部「被测设备」条点击卡片切换
- 所有控制指令（开始/停止/打点/改包名）只作用于当前选中的设备；`tools/viewer_check.py` 可随时验证看板侧链路
- **离线设备自动收起**：Agent 断开后设备卡保留 10 分钟（显示灰色圆点，方便看它最后一帧数据），超时从设备条隐藏；历史会话仍在 `perfbox.db` 里，可从会话列表回放。Server 重启时从库里恢复的旧会话按「最后一条样本时间」算，不会因为恢复而假装在线

## youdoo box / 体感游戏专项说明

**实测机型**：`HP52S0-Youdoo`，Android 11（SDK 30），WiFi adb，前台 Unity 游戏 `com.youdoo.yd1038`。这台盒子上 `SurfaceFlinger --latency` 逐帧历史完整可用，所以 **FPS 主通道直接有效，不需要 V2 设备端 APK**。

- **FPS 双通道**：主通道 `dumpsys SurfaceFlinger --latency '<layer>'` 读 128 帧环形缓冲，按「上次见到的最大时间戳」去重，只统计新增帧。Unity / Unreal 渲染到 SurfaceView，盒子上实测 `gfxinfo <pkg> framestats` **完全没有 PROFILEDATA**，只能覆盖普通 View 应用，因此仅作降级通道。连续 2 次读不到帧时降级，主通道恢复有帧自动切回。采集端日志 `frame=... layer=...` 显示当前帧源和层名。
- **FPS 由帧时间戳本身算**：`(窗口帧数 - 1) ÷ (窗口首末帧时间戳差)`，而不是「轮询到的帧数 ÷ 本机耗时」。后者在 0.5 s 采样时少算一个采样周期，实测把 51 fps 虚报成 79 fps。
- **层名必须加引号**：盒子层名形如 `SurfaceView - com.youdoo.yd1038/com.unity3d.player.UnityPlayerActivity#0`，含空格和 `#0`，不加引号会被 shell 拆成多个参数。`_latency_cmd` 已自动加单引号。
- **层名自动探测顺序**：`SurfaceView` 且含当前包名 → 含当前包名 → 任意 `SurfaceView` → 无层（降级 gfxinfo）。会排除 `Bounds for -`、`Background for -`、`ActivityRecord`、`InputSink` 等容器层——它们的 latency 输出全是 `0 0 0`。`auto_package` 切游戏时自动重新解析并重置基线。查层名：
  ```bash
  adb -s <盒子IP>:5555 shell dumpsys SurfaceFlinger --list
  ```
- **绝对不要退回不带层名的 `--latency`**：盒子上它返回的是**全局 display vsync 网格**（恒定 60 帧），看起来有数实为假数据。解析不到可靠层时宁可走 gfxinfo 或显示 `N/A`。
- **刷新率**：`refresh_ns` 默认 `0` = 从 latency 第一行自动读（盒子实测 `16683333` ns = 60 Hz）。若 HDMI 输出锁 30 Hz 填 `33333333`。Jank 阈值默认用窗口内帧间隔中位数自适应（clamp 8–66 ms），兼容 120 Hz / VRR 面板。
- **温度**：优先 `dumpsys thermalservice` 的 `Current temperatures from HAL`，按传感器类型优选（battery / skin > SoC > GPU）。盒子无电池，`dumpsys battery` 报的是假的 `40`（= 4.0 °C），且 `thermal_zone*/temp` 根本读不到，只有 HAL 的 `soc_thermal` 可信（实测 52–58 °C）。兜底顺序：thermalservice → thermal_zone 中位数 → battery；都拿不到就 `N/A`。
- **功耗 / 电量指标不做**：TV 盒子无电池，电流节点无意义，有意取舍。
- 盒子通常可 `adb root`，V2 加 GPU probe（高通 `kgsl` / Mali sysfs）会比手机机型更容易。

## 应用名映射（APK application label）

盒子上游戏包名是 `com.youdoo.yd10xx` 这种编号，看板会额外显示从 APK 里读出的中文名。

**读取方式**（零第三方依赖、不下载整包）：

1. `pm path <pkg>` 拿 APK 路径，`adb exec-out unzip -p <apk> AndroidManifest.xml` 只取约 10 KB 的二进制 AXML，解析 `<application android:label>`。
2. label 通常是资源引用（如 `0x7f040005`），再取 `resources.arsc` 查全局字符串池；多语言配置下优先选含中文的值。UTF-8 字符串池的长度顺序是「UTF-16 字符数 → UTF-8 字节数」，读反了会把中文名截成一个字。
3. 结果缓存在执行机 `agent/labels.json`，Agent 连上时批量同步给 Server（`server/labels.json`），前台应用切换时再单条增量上报；Server 广播给所有看板，页面刷新或 Server 重启都不丢。

实测解析结果：

| 包名 | 应用名 |
|---|---|
| `com.youdoo.yd1072` | 脑力训练营 |
| `com.youdoo.yd1038` | 奥特曼·体感超激斗 |
| `com.youdoo.yd1071` | 太空沙狐球-Demo |
| `com.youdoo.lobby` | 大厅 |
| `com.youdoo.settings` | 系统设置 |

单次解析 0.3–0.8 s（150 MB 的游戏 APK 也只传 manifest + arsc），在独立线程执行，不阻塞 1 Hz 采样；缓存命中不再读设备。看板顶部「应用」状态条、「应用包名」字段标签、历史会话下拉都会显示中文名，输入框仍保留包名（下发指令需要它）。

**手工覆盖**：编辑执行机 `agent/labels.json` 的 `overrides`，重启 Agent 生效（优先于自动解析结果）：

```json
{
  "version": 1,
  "labels": { "com.youdoo.yd1072": "脑力训练营" },
  "overrides": { "com.youdoo.yd9999": "我的压测包" }
}
```

解析失败（设备没有 `/system/bin/unzip`、拆分包 APK、label 动态生成）时 `label` 为空，看板回退显示包名，不影响采集；关掉解析设 `"app_labels": false`。

## 指标与口径

| 指标 | 数据源 | 采样 | 口径 |
|---|---|---|---|
| `fps` | `SurfaceFlinger --latency '<layer>'` → 降级 `gfxinfo framestats` | 0.5 s 读 / 1.25 s 滑窗 | `(窗口帧数 - 1) ÷ 窗口首末帧时间戳差`，不用本机轮询耗时推算 |
| `jank` | 同上 | 1 s | 帧间隔 > 阈值的帧数 ÷ 秒；阈值取 2 × 帧间隔中位数（显式配 `refresh_ns` 时按配置） |
| `frame_p95_ms` / `frame_max_ms` | 同上 | 1 s | 窗口内帧间隔 p95 / 最大值 |
| `cpu_app` | `/proc/<pid>/stat` | 1 s | Δ(utime+stime) 单核归一化，多核满载可 > 100% |
| `cpu_total` | `/proc/stat` | 1 s | Δbusy ÷ Δtotal × 100 |
| `mem_pss_mb` | `dumpsys meminfo <pkg>` | 3 s | TOTAL PSS (KB) ÷ 1024 |
| `mem_avail_mb` | `/proc/meminfo` | 3 s | MemAvailable |
| `temp_c` | `dumpsys thermalservice` HAL → `thermal_zone` → `battery` | 2 s | 按传感器类型优选（battery/skin > SoC > GPU）；无有效值显示 `N/A` |

各 probe 独立节奏采集，reporter 每 1 s 取当前快照对齐到统一时间轴，所以慢指标（meminfo 可能 1–2 s）不会拖慢 FPS。

## 错误采集与自动统计

Agent 启动后额外开一条**流式 logcat 通道**（`agent/logprobe.py`，独立 shell，不影响 FPS/CPU probe），实时抓取：

| 类别 | 来源 | 说明 |
|---|---|---|
| Java 崩溃 | `AndroidRuntime` 的 `FATAL EXCEPTION` + 完整栈 | 首次出现保留整栈，之后只计数 |
| ANR | `ActivityManager` 的 `ANR in ...` | 卡死多数表现为 ANR 而非崩溃 |
| native 崩溃 | `DEBUG` / `libc` / `tombstoned`（crash buffer） | `F/DEBUG: Fatal signal ...`；`libc` 仅保留崩溃信号（`Fatal signal` / `SIGxxx`），其余（`Access denied finding property` 等 ROM 噪声）丢弃 |
| 应用错误日志 | 被测进程 pid 的 `*:E`（可配 `*:W`） | pid 每 5 秒随 `pidof` 刷新，应用重启自动跟上；普通异常（`XxxException: ...`）会连同后续 `at ...` / `Caused by:` 栈帧合成一条上报 |
| 系统关键行 | `lowmemorykiller` 杀进程、`ActivityManager` 死亡/强停 | 恰好发生在应用进程之外、但解释「游戏为什么死了」 |

**指纹聚类**：异常类名 + 首帧（崩溃类）或 tag + 消息归一化生成指纹；同指纹错误刷几百条也只占一条记录，`count` 累计。归一化只折叠**不属于标识符**的数字/地址（`f123` 与 `f456` 保持两个指纹），行号、PID、十六进制地址统一成占位符。上报每 ~2 秒一批，与样本共用 spool/ack 通道——**断网期间发生的崩溃也不会丢**。原始错误行滚动写入 `agent/errors_raw.log`（2MB×2）供追溯。

普通应用异常同样保留栈：异常头之后的 `at ...` / `Caused by:` / `Suppressed:` / `... n more` 在 1.5 秒内归入同一条错误（去重指纹优先取首个业务包帧，如 `com.` / `org.`）；没有头部可挂的孤立栈帧只写原始日志、不上报，避免把一条异常拆成几十条“错误”。

**看板**：报错页与性能页分 Tab。报错页含 KPI（总数/指纹数/最近 5 分钟速率/最高频 TAG）、「报错趋势」（每个 TAG 一条曲线，横轴覆盖整个会话，按跨度自动聚合粒度，悬停显示时间游标）、「指纹排行」（按条数取前 8，点击筛选明细）、「错误明细」（点击展开堆栈，含崩溃证据包文件名；跨天时间带日期）。总数与排行**不把栈帧当独立错误**：历史库里的 `at ...` 行会在渲染时按 TAG + pid、3 秒内归并到最近一条头部记录，明细里注明「另归并 N 行栈帧（未计入错误数）」。来源分三类：`FATAL EXCEPTION` / `Fatal signal` 显示「崩溃」（按 `Process:` 与被测包名区分系统/应用），其余按 TAG 分「系统」「应用」。接口 `GET /api/errors?session=<id>` 返回 `total / summary / series`。

**崩溃证据包**（`agent/crashkit.py`）：每种崩溃 / ANR 指纹**首次出现**时，Agent 立即从设备抓一份现场快照并打包到 `agent/crashlogs/<时间>_<类型>_<指纹>.zip`（保留最近 20 个）：全量 `logcat -d -v time`（所有级别、所有进程，live 流按级别/范围过滤掉的就是这里的全部上下文）、崩溃后 `dumpsys meminfo`、最新 `/data/anr` traces、最新 tombstone。文件名随错误记录入库，看板错误明细里直接显示；证据包只在执行机本地，不上传。

**看板**：报错页与性能页分 Tab。报错页含 KPI（总数/指纹数/最近 5 分钟速率/最高频 TAG）、「报错趋势」（每个 TAG 一条曲线，横轴覆盖整个会话，按跨度自动聚合粒度）、「指纹排行」（按条数取前 8，点击筛选明细）、「错误明细」（点击展开堆栈，含崩溃证据包文件名；跨天时间带日期）。接口 `GET /api/errors?session=<id>` 返回 `total / summary / series`。

**配置**（`agent/config.json`）：`log_capture`（默认 true）、`log_level`（`E` 或 `W`）、`log_keywords`（正则数组，命中即抓不看级别，如 `\[YD-ERR-`）、`log_raw_path`。

## 执行端自动升级

Server 是执行端代码的唯一权威。执行端每次启动（`start.bat`、GUI 或命令行）先做四步：

1. `GET /api/version` 拿 Server 的 agent/common `.py` 内容哈希（`common/version.py`，md5 over 文件字节，无版本号要人维护）
2. 与本地哈希不一致才 `GET /api/update`（zip 只含 `agent/*.py` 与 `common/*.py`）
3. 安全解压覆盖（路径白名单 `^(agent|common)/[A-Za-z0-9_]+\.py$`），config/spool/labels/日志永不动
4. `os.execv` 重启一次生效；`PB_UPDATED=1` 防循环，第二次不一致只记日志不升级

升级下载同样走 `ProxyHandler({})` 绕过系统代理。日常发版流程：改完 Server 这边的 agent/common 代码 → 执行端下次启动自动跟上，不用再拷文件。`auto_update: false` 可关。

## 断线不丢数据

每条 sample 先写 `agent/spool_{device}.jsonl`（按设备隔离）再发送；Server 以 `(session, device, seq)` 唯一约束去重并回 `ack`；Agent 收到 ack 后原子重写 spool 删除已确认记录；重连时先发 `hello`，再把剩余记录全量重放。自测里 kill 掉 Server 3 秒再拉起，离线样本全部补回。`spool_{device}.jsonl.seq` 另外持久化最后发出的 seq，保证 Agent 重启后不会因 seq 归零被去重丢弃。

## 真机校准记录（2026-11-10 · PKH110 / Android 17 / ColorOS）

用一台 USB 直连的折叠屏手机实测。以下都是 mock 测不出来、只有真机才暴露的问题，已全部修进代码：

| 真机现象 | 处理 |
|---|---|
| `SurfaceFlinger --latency` 只返回一行刷新周期（`8333333` = 120 Hz），**不再输出逐帧时间戳** | 增加 `gfxinfo framestats` 降级通道，按最大 `FrameTimelineVsyncId` 去重；主通道恢复有帧自动切回 |
| 面板 120 Hz / VRR，latency 报的周期在 8.33 ms ↔ 16.67 ms 之间跳 | Jank 阈值改用窗口内帧间隔中位数自适应（clamp 8–66 ms）；显式配 `refresh_ns` 时以配置为准 |
| `--list` 输出 `RequestedLayerState{...}` 而非层名 | 自动探测只接受纯层名行，否则退回设备默认层，避免把整行拼进 `--latency` 命令 |
| `thermal_zone*/temp` 混着毫摄氏度 CPU 节点、0.1 °C 电流节点和虚拟 trip 点，取最大值得到假的 103 °C | 改用 `dumpsys battery` 的 `temperature / 10`（实测 36–38 °C）；thermal_zone 只作中位数兜底 |
| Agent 重启后 spool 已清空导致 `seq` 从 0 重来，被服务端去重丢弃 | `spool_{device}.jsonl.seq` 持久化最后 seq，实测重启后 1..101 严格递增、无丢点 |

另外新增 `auto_package`：每 3 秒跟随前台应用，实测自动从桌面切到 `com.ss.android.ugc.aweme`（抖音），CPU / PSS / 温度随之变化。

**这台手机上 FPS 的含义要特别注意**：`--latency` 逐帧历史不可用，`gfxinfo framestats` 只统计应用 HWUI 的 View 帧，覆盖不了 SurfaceView 视频 / 游戏画面。抖音场景读到的 5–9 是 **UI 渲染帧率，不是画面帧率**。这是新版 Android 的行为差异，不是工具缺陷；后续在 yoodoo box（Android 11）上实测确认主通道完整可用，见下一节。

## 真机校准记录（2026-11-10 · yoodoo box / Android 11）

WiFi adb 连上 `192.168.20.91:5555`（`HP52S0-Youdoo`，Android 11 / SDK 30），前台 Unity 体感游戏 `com.youdoo.yd1038`。结论：**盒子上 FPS 主通道完全可用，手机侧对帧率的担忧不适用于盒子，V2 设备端 APK 不是拿真实游戏帧率的前提**。

| 真机现象 | 处理 |
|---|---|
| `SurfaceFlinger --latency '<layer>'` 返回完整 129 行逐帧历史，刷新周期 `16683333` ns（60 Hz） | 主通道直接可用；`gfxinfo framestats` 对 Unity 游戏无 PROFILEDATA，只留作降级 |
| 候选层名里混着 `Bounds for - ...`、`Background for -SurfaceView - ...`，这些层的 latency 全是 `0 0 0` | 自动探测优先 `SurfaceView - <pkg>`，显式排除容器层；Android 16+ 的 `RequestedLayerState{...}` 同样过滤 |
| 层名含空格和 `#0`，直接拼命令会被 shell 拆坏 | `_latency_cmd` 自动加单引号 |
| 不带层名的 `--latency` 返回**全局 display vsync 网格**，恒定 60 帧 | 解析不到可靠层时禁止用默认层，改走 gfxinfo 或 `N/A`，杜绝假曲线 |
| 按「轮询到的帧数 ÷ 本机耗时」算 FPS，51 fps 被虚报成 79 fps | 改用设备帧时间戳窗口计算，实测稳定 51–60 fps |
| `auto_package` 切游戏后仍读旧游戏的层 | 包名变化触发重新解析层名 + 重置基线 + `latency-clear` |
| `dumpsys battery` 报 `temperature: 40`（假 4.0 °C，盒子无电池），`thermal_zone*/temp` 读不到 | 温度改走 `dumpsys thermalservice` HAL 的 `soc_thermal`，实测 52–58 °C |

实测样本（游戏运行中）：`fps 58–60`、`jank 0–0.7`、`frame_p95_ms ≈ 16.8`、`cpu_app 120–143%`（单核归一化）、`cpu_total 38–45%`、`mem_pss_mb ≈ 920`、`temp_c 57.7 °C`；采集端 `sent/acked` 对齐、`probe_errors` 为空、`seq` 严格递增。

### 跨机部署回归（2026-11-10 · 局域网实测）

Server（WLAN `192.168.20.192`）+ Agent 连同一 WiFi 的盒子，`tools/make_bundle.py` 生成部署包后用 LAN IP 实测：

| 验证项 | 结果 |
|---|---|
| `dist/executor/check_connectivity.py`（TCP / HTTP 健康 / WS token / adb） | 4/4 PASS |
| Agent 重连自动恢复会话、补传 spool | seq 连续无丢失 |
| 应用名批量同步（7 个缓存条目） | 看板显示「脑力训练营」等中文名 |
| `tools/viewer_check.py`（快照 / 设备条 / select 切换 / 历史回放） | 10/10 PASS |
| 无头浏览器渲染看板 | 设备卡片、6 组曲线、数值卡全部正常，无 N/A |

发现并修复：早期 AXML 解析 bug 曾把截断的中文名写进标签缓存的**键**（如 `"脑力训": ""`），现已加包名格式校验（`valid_pkg`，两端都有），加载与合并时自动丢弃脏键。

## 已知限制 / 下一步

- **MVP 刻意用纯 adb、零侵入**。Android 11 盒子上主通道已验证可用；只有 Android 16+ 这类废弃 `--latency` 逐帧历史的设备才需要 V2 设备端 daemon（盒子能装 APK），用 `FrameTimeline` / `atrace gfx` 抓 SurfaceFlinger present 事件，同时用 `ActivityManager`、`Debug.MemoryInfo` 做进程级拆分；`build_probes()` 已做成可插拔入口。
- `temp_c` 取 `thermalservice` 中按类型优选的一个传感器（手机偏电池温度，盒子是 SoC 温度），**不代表 CPU 逐核结温**；逐核温度留到 V2 做成可配 probe。
- 时间同步是握手时的一次性 offset 校正；长时间运行若执行机时钟漂移，需要周期性重校正。
- GPU 占用率 / 频率、电流功耗尚未实现：需要按芯片平台适配 sysfs 节点，做成可插拔 probe，拿不到就明确 `N/A`。
- 多设备并行已支持（一台执行机可带多台设备：复制 executor 文件夹、各设 `PERFBOX_DEVICE`）；测试平台已打通 run↔性能会话↔录制端通道；**项目与版本 P1/P2 已完成**（基线+差异模型、版本拉取/追加/剔除、版本内维护、分配页三级树与类型筛选）。剩余：工位状态仍由 Agent 心跳/设备列表推导（未做独立心跳表）、pending 视频超 24 小时自动置 `failed`、用例 Excel 批量导入（方案待确认）
- 只有 token 明文鉴权、没有 TLS，**仅用于可信局域网**。

## 排障

| 现象 | 排查 |
|---|---|
| Agent 一直 `disconnected` | IP / 端口 / token 是否一致；本机防火墙 8765；`telnet <本机IP> 8765` |
| 页面有数值但 FPS 恒为 0 或 `N/A` | 看采集端日志 `frame=` 与 `layer=`：盒子正常应为 `frame=surfaceflinger layer=SurfaceView - ...`；出现 `NONE -> gfxinfo fallback` 说明层没解析到，用 `SurfaceFlinger --list` 查出来填 `layer`；Android 16+ 只能拿到 UI 帧口径 |
| FPS 看着虚高（如 60 Hz 屏报 80+） | 确认跑的是最新版 `probes.py`；旧版按轮询耗时算 FPS 会少算一个采样周期 |
| `cpu_app` 一直 `N/A` | 包名不对或应用没跑，`adb shell pidof <pkg>` 验证；开了 `auto_package` 时看日志 `[fg] package ->` 是否切对 |
| `mem_pss_mb` 为 `N/A` | 该 ROM 的 `dumpsys meminfo` 格式差异，需调 `MemProbe` 的正则 |
| 应用名只显示包名、没有中文 | 看采集端日志 `[label] ...`；设备需有 `/system/bin/unzip`；删掉 `agent/labels.json` 里对应条目可强制重新解析 |
| `temp_c` 为 `N/A` | `dumpsys thermalservice` 无 HAL 温度且 thermal_zone / battery 也无有效值，属正常 |
| 看板错误一直为 0 | 采集端日志应有 `[errlog] capture enabled`；真机看 `agent/errors_raw.log` 是否在增长（无 = 设备本身无 E 级日志）；确认 `log_capture` 未关、`log_level` 配置正确 |
| 升级不生效 | 执行端日志找 `[upd]` 前缀：`server unreachable` 是连不上；`applied N files` 后必须有 `restarting`；`PB_UPDATED=1` 存在时本次启动不再二次升级 |
| Windows 终端中文乱码 | 先执行 `chcp 65001` |
| 温度明显不合理（如 4 °C 或 100 °C 以上） | 检查 `adb shell dumpsys thermalservice \| grep Temperature`；TV 盒子的 `dumpsys battery` 是模拟值，不要用 |
| 启动报 `port 8765 already has a listener` | 已有 Server 在该端口（或别的程序占用）。先 `netstat -ano \| findstr :8765` 定位 PID 再决定是否停；新版本会拒绝第二实例，避免两个 Server 静默分走请求 |
| 录制端一直是「离线」 | 检查 APK 里的 WS 地址是否为 `ws://<ServerIP>:8765/ws?role=recorder&token=...`，以及 `hello` 是否带 `recorder_id`（旧 APK 可只带 `station_id`/`device`，服务端会标 `legacy`）；未绑工位时 `station_id=0`，不会亮在任何工位上 |
| Windows 终端中文乱码 | 先执行 `chcp 65001` |
| 想清空历史 | 删掉 `server/perfbox.db` 和 `agent/spool_*.jsonl(l.seq)`，重启两端；应用名映射想重置就删 `server/labels.json` |
| `perfbox.db` / 视频 / 日志太大 | 默认不自动删（`--keep-days`/`--artifact-days`/`--artifact-gb`/`--log-days`/`--log-gb` 默认全 0）。先按测试页顶部预警提示导出，再手动删 `server/artifacts`、`server/logs` 里的旧文件；确需自动清理再加参数重启 |

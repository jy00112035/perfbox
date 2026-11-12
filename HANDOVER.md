# PerfBox 交接文档（Agent 接手用）

> 更新：2026-11-12 17:55 · 基线提交 `85b4530` · 作者会话：报错页口径与普通异常栈归并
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
| Server | **正在本机运行**，PID `55348`，监听 `0.0.0.0:8765`（`server/app.py --port 8765 --token perfbox`） |
| 看板 | http://127.0.0.1:8765/?token=perfbox |
| 在线执行机① | `焦糖布叮` / 设备 `YDG01010000291`（USB 直连），会话 `20261110-164514-9eaa`，running |
| 在线执行机② | `LAPTOP-TG7JLB86` / 设备 `192.168.20.170:5555`（WiFi adb），会话 `20261110-164633-351c`，running |
| 数据 | `server/perfbox.db`（**未入库**，`*.db` 已 gitignore），两台各 3600 样本 |
| 代码 | 工作区干净，`main` 分支，`baeca50` 首次提交 |
| ⚠️ 关键遗留 | **两台执行机跑的还是旧代码**（没有 `agent/logprobe.py`、`agent/update.py`、`agent/gui.py` 的最近改动）。自动升级只对「已经在跑新代码」的机器生效，所以**必须手动各拷一次** `dist/perfbox-executor.zip` 解压重启，之后才能靠自动升级。 |

清空历史数据：停两端 → 删 `server/perfbox.db` + `agent/spool_*.jsonl(.seq)` → 重启（`labels.json` 想重置一起删）。

---

## 2. 代码地图

| 文件 | 行数 | 职责 | 改这里的情况 |
|---|---|---|---|
| `common/ws.py` | 239 | 手写 RFC6455 帧编解码 + `WSClient`（含线程收帧、ping/pong） | 协议层、重连、心跳。**不要引入 websockets 库** |
| `common/version.py` | 20 | `code_hash()`：对 `agent/*.py` + `common/*.py` 做 md5 内容哈希 | 版本号机制的唯一实现处 |
| `server/app.py` | 832 | HTTP 路由 + `/ws` 升级 + `Hub`（设备分片）+ `DeviceState` + 指令下行 + 保留期清理循环 | 新增接口、改看板数据、改聚合逻辑 |
| `server/storage.py` | 285 | SQLite 建表与写入/查询：sessions / samples / events / **errors**；`purge_older_than(days)` / `vacuum()` | 加指标列、加查询 |
| `server/static/*` | 1597 | 看板：7 KPI + 6 组曲线 + 内存分析 + 错误面板 + 设备卡（原生 JS，无框架、无 CDN） | 改 UI。**禁止外链资源**（内网离线） |
| `agent/agent.py` | 430 | 主循环：hello/session、1 Hz 采样上报、seq/spool/ack、包名跟随、错误上报循环、启动自升级 | 采集调度、连接生命周期 |
| `agent/probes.py` | 641 | Frame / Cpu / Mem / Thermal 四个探针，`build_probes()` 是**可插拔入口** | 加指标（GPU、功耗）从这里进 |
| `agent/logprobe.py` | 476 | 流式 `adb logcat`、普通异常栈归并、指纹归一化聚类、2 s 批量上报、原始日志滚动 2MB×2、mock 合成 | 错误采集规则、过滤噪音 |
| `agent/crashkit.py` | 107 | 崩溃证据包：全量 logcat dump / meminfo / ANR traces / tombstone 打 zip 到 `agent/crashlogs/`（保留 20 个） | 证据包内容、保留策略 |
| `agent/update.py` | 118 | 下 zip → 路径白名单解压 → `os.execv` 重启 | 升级流程 |
| `agent/gui.py` | 736 | tkinter 界面：把 `agent.py` 当**子进程**跑，逐行解析日志得状态 | 界面改动。状态全靠日志正则，改日志格式要同步改这里 |
| `agent/apk_label.py` | 281 | 解析 APK 的 `AndroidManifest.xml` + `resources.arsc` 取应用中文名 | 应用名显示 |
| `agent/adb_shell.py` | — | 长连交互式 `adb shell`（省掉每次起进程的开销） | adb 交互性能 |
| `agent/spool.py` | — | JSONL spool 读写、原子重写、seq 持久化 | 断线补传 |
| `tools/make_bundle.py` | 479 | 生成 `dist/perfbox-executor.zip`：注入 LAN IP、打进 `bin/adb.exe`、写 `AGENT_PROMPT.md` | 改部署包内容 |
| `tools/selftest.py` | 322 | **29 项**端到端自测（起真 server + mock agent + viewer） | 加断言。改完功能必须补一条 |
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
12. **崩溃证据包只增首次、只在本地**（`agent/crashkit.py`）：每种崩溃/ANR 指纹第一次出现才打包（`ev_state` 门闩），zip 落在 `agent/crashlogs/` 保留 20 个，**不上传**。错误记录多了一列 `evidence`（老库靠 `PRAGMA table_info` + `ALTER TABLE` 自动迁移），`app.py` 直播 `errors` 的行索引是 **插入了 evidence 后的偏移**（msg=r[8]、stack=r[9]、evidence=r[10]、count=r[11]）——改这条 INSERT 元组时务必同步两边。
13. **`bat` 脚本必须 CRLF**；终端中文依赖 `chcp 65001`。
14. **保留策略只删数据行，不删会话元数据**：`purge_older_than(days)` 按 `ts` 删 `samples/errors/events`，`sessions` 保留（过期会话在历史里仍可见，`load` 回 `archived: true` 让前端提示「仅保留会话记录」）。`VACUUM` **只在启动时**做；运行期 6 小时清理不 VACUUM（会锁库、拖慢写盘），删掉的页留给后续写入复用，文件大小稳定在峰值。`--keep-days 0` 关闭全部清理。
15. **栈帧不算独立错误**。采集侧：普通应用异常头之后 1.5 秒内的 `at ...` / `Caused by:` / `Suppressed:` / `... n more` 归入同一条错误一起上报，孤立栈帧只写原始日志；指纹归一化只折叠「非标识符内」的数字，`f123` / `f456` 这类混淆类名不能被合并。展示侧：历史库里遗留的栈帧行从总数/排行里排除，渲染时按 TAG + pid、3 秒内归并到最近一条头部记录，只在明细里显示「另归并 N 行栈帧（未计入错误数）」。来源分类：`FATAL EXCEPTION` / `Fatal signal` 标「崩溃」，按 `Process:` 与被测包名判断系统/应用；其余按 TAG 分「系统」「应用」。

---

## 4. 常用命令

```bash
# 工作目录
cd C:/Users/Admin/WorkBuddy/2026-11-10-13-46-16/perfbox

# 自测（约 25 秒，29 项，改完必跑）
python tools/selftest.py

# 启动 Server（重启前先查端口占用，确认后再停现有进程）
python server/app.py --port 8765 --token perfbox --keep-days 30

# 生成执行机部署包（自动注入本机 LAN IP + 打包 adb.exe）
python tools/make_bundle.py            # → dist/perfbox-executor.zip (~4 MB)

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

---

## 5. 数据模型 / 接口速查

**表**（`server/storage.py`）
- `sessions(id PK, device, pkg, agent, started_at, updated_at, ended_at)`
- `samples(…, ts, seq, fps, jank, frame_p95_ms, frame_max_ms, cpu_app, cpu_total, mem_pss_mb, mem_avail_mb, temp_c)`，`UNIQUE(session_id, device, seq)`
- `events(id, session_id, ts, label, device)` — 场景打点
- `errors(id, session_id, device, agent, ts, level, tag, pid, fingerprint, message, stack, evidence, count, rec_seq, item_idx)`，`UNIQUE(session_id, device, rec_seq, item_idx)`

默认保留 30 天（`--keep-days`），过期只删数据行、保留 `sessions` 元数据；启动时 purge + `VACUUM`，运行期每 6 小时 purge。

**HTTP**：`/api/health` `/api/devices` `/api/sessions` `/api/labels` `/api/history?session=` `/api/errors?session=` `/api/csv?session=` `/api/version` `/api/update`
**WS**：`/ws?role=agent|viewer&token=`
**消息类型**：agent→`hello/sample/labels/label/errors/status`；server→agent `session/ack/command`；viewer→`command{select,start,stop,pkg,tag,load}`；server→viewer `snapshot/focus/sample/errors/session/status/labels/label/event/history/command`

完整字段见 `protocol.md`（v0.3）。

**采集口径**：reporter 1 Hz（`hz`）；`auto_package` 每 3 秒跟随前台应用并重置 FPS 层名与基线；温度优先 `dumpsys thermalservice` HAL（盒子无电池），手机侧退 `dumpsys battery /10`；FPS 主通道 `SurfaceFlinger --latency '<layer>'`，Android 16+ 才降级 `gfxinfo framestats`。离线设备在 `/api/devices` 里只保留 10 分钟（`OFFLINE_VISIBLE_SEC=600`）。

---

## 6. 验证清单（改完照打勾）

- [ ] `python tools/selftest.py` → `29/29 checks passed`
- [ ] `python tools/viewer_check.py` → 10/10 PASS
- [ ] 无头截图看板：7 个 KPI、6 组曲线、错误面板、设备卡无 `N/A` 异常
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

- 改完功能**先跑 selftest**，加功能就加断言（29 项是基线，只增不减）。
- 前端**不引 CDN / 外部字体 / 图标库**，内网可能无外网。
- 提交信息用中文、写清「改了什么 + 为什么」，一次提交一件事。
- 用户偏好：**先分析再动手**，改动前说清楚影响范围；涉及多台真机的操作要说明需要他手动做什么。
- 不要把 token、内网 IP、APK 提交进仓库（`agent/config.json` 里已有 LAN IP，属部署样板，保留即可）。

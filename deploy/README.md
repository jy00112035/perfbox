# PerfBox NAS 部署包

这是 NAS（Docker）部署所需的三个文件：

```
supervisor.py        守护进程：代码变更自动重启、崩溃自动拉起
docker-compose.yml   容器编排（python:3.12-slim，端口 8765）
.env.example         环境变量模板（复制为 .env 并填 token）
```

## 部署目录结构

```
perfbox-deploy/
├── app/                本仓库代码（server / common / agent / tools + supervisor.py）
├── data/               perfbox.db、artifacts、logs、apks
├── docker-compose.yml
├── .env
└── 部署说明.md
```

把本目录的 `supervisor.py` 放到 `app/` 根目录（与 `server/` 同级），`docker-compose.yml` 和 `.env` 放到 `perfbox-deploy/` 根目录。

---

# PerfBox 部署说明（NAS · Docker）

> 部署位置：`docker/hermes/data/perfbox-deploy`（File Station 路径）
> 容器项目名：`perfbox`　端口：`8765`

## 1. 访问地址

- 看板（实时监控）：
  `http://192.168.31.109:8765/?token=请填写48位随机token`
- 测试管理页（用例 / 分配 / 结果 / 工位）：
  `http://192.168.31.109:8765/test.html?token=请填写48位随机token`
- 健康检查：`http://192.168.31.109:8765/api/health`

> token 建议保存在部署目录的 `.env` 里，权限设为 600。
> **这个 token 泄露 = 任何人都能看/改数据**，只发给内部同事。

## 2. 登录账号（测试管理平台）

| 项 | 值 |
|---|---|
| 账号 | `admin` |
| 初始密码 | `请填写初始密码` |

首次登录会强制修改密码。改完请记在自己的密码管理器里。

## 3. 目录结构

```
perfbox-deploy/
├── app/                程序代码（server / agent / common / tools + 文档）
├── data/
│   ├── perfbox.db      SQLite：会话、样本、用例、分配、结果、账号
│   ├── artifacts/      录制视频分段（单段最大 500MB）
│   ├── logs/           run 日志段 .log.gz
│   └── apks/           执行端 / 录制端 APK 与更新清单
├── docker-compose.yml
├── .env                token（600 权限）
└── 部署说明.md
```

**所有数据都在 `data/` 里，容器重建不丢。**

## 4. 执行机（Windows）接入

在执行端窗口「服务端配置」填：

```
ws://192.168.31.109:8765/ws?role=agent&token=请填写48位随机token
```

或直接改 `agent/config.json` 的 `server` 字段后重启。

- 已有 Agent：只改服务端地址，重启采集
- 新机器：拷 `app/agent/` 与 `app/common/`（同级目录）到 Windows，装 Python 3.8+ 和 adb；或在一台 Windows 上执行 `python tools/make_bundle.py` 生成带 adb.exe 的一键包

## 5. 日常维护

| 操作 | 方法 |
|---|---|
| 看日志 | Container Manager → 容器 `perfbox` → 日志 |
| 重启 | Container Manager → 项目 `perfbox` → 重新启动 |
| 备份 | 停止容器 → 复制整个 `data/` 目录 → 启动 |
| 更新代码 | 把新代码覆盖到 `app/` → **自动**重启（见第 6 节），无需操作容器 |
| 清空历史 | 停容器 → 删 `data/perfbox.db` → 重启（会重新建库，需重新初始化管理员） |

## 6. 自动更新（以后不用操作 NAS）

容器由 `app/supervisor.py` 守护，代码改了会自动重启服务：

| 改动类型 | 生效方式 |
|---|---|
| `app/server/*.py`、`app/common/*.py` | **2 秒内自动重启**，无需任何操作 |
| 页面 `app/server/static/*`（HTML/CSS/JS） | 直接刷新浏览器，不用重启 |
| 强制重启 | 在 `app/` 下新建空文件 `RESTART`，秒级生效后自动删除 |

- 容器日志里以 `[sup]` 开头的行是守护进程日志（启动、重启、崩溃退避都记在这里）
- 服务崩溃会自动拉起；连续崩溃按 2→30 秒退避，不会刷爆日志
- 执行端 Agent：服务端代码哈希变化后，Agent 下次启动会自动拉取最新 `agent/common` 代码
- 回滚：把上一版 `app` 覆盖回来即可，同样自动重启

## 7. 注意事项

1. **只在内网使用**：token 明文、无 TLS。不要映射到公网、不要加 Cloudflare 隧道。远程访问请走 Tailscale。
2. **不要加 nginx 反向代理**：8765 同时承载 HTTP 和 WebSocket，官方明确要求单端口直连。
3. **时区已设 Asia/Shanghai**：不要改，否则「今日账」跨天统计会错。
4. **视频默认永久保留**：单段最大 500MB，NAS 目前 3.4TB 可用。若要自动清理，在 `docker-compose.yml` 的 `PERFBOX_EXTRA_ARGS` 里追加：
   `--artifact-days 30 --artifact-gb 300`（按 run 整组删除）
5. **DSM 防火墙**：若局域网打不开，检查是否放行 TCP 8765。

## 8. 排障

| 现象 | 排查 |
|---|---|
| 浏览器打不开 | 容器是否运行；`/api/health`；DSM 防火墙 8765 |
| 页面 401 / 要求 token | URL 少了 `?token=...`，或 token 与 `.env` 不一致 |
| 执行机一直 disconnected | 地址是否 `ws://192.168.31.109:8765/ws?role=agent&token=...`；执行机能否 `ping 192.168.31.109` |
| 看板有数值但 FPS 为 N/A | 采集端日志看 `frame=` / `layer=`；安卓 16+ 只能拿 UI 帧率 |
| 登录密码忘了 | 停容器，用 `--init-admin` 重新建账号（见第 5 节清空/重建说明） |

#!/usr/bin/env python3
"""Build a ready-to-copy executor-PC bundle (agent + common + launcher + checks).

    python tools/make_bundle.py

Output: dist/executor/  -- copy this whole folder to every Windows executor PC.
The bundle keeps the server address already present in
dist/executor/agent/config.json, so rebuilding never points executors at this
machine's LAN IP by accident; only a first build (no old bundle) guesses it.
Override with PERFBOX_SERVER on the executor PC if it changes.
"""

import io
import json
import shutil
import socket
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "dist" / "executor"

FILES = [
    "common/__init__.py",
    "common/ws.py",
    "common/version.py",
    "agent/agent.py",
    "agent/gui.py",
    "agent/adb_shell.py",
    "agent/probes.py",
    "agent/spool.py",
    "agent/apk_label.py",
    "agent/logprobe.py",
    "agent/logrun.py",
    "agent/crashkit.py",
    "agent/update.py",
]


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


CONFIG = {
    "server": "ws://{ip}:8765/ws?role=agent&token=perfbox",
    "agent_id": "",
    "adb_path": "adb",
    "adb_connect": "",
    "device": "",
    "package": "",
    "auto_package": True,
    "layer": "",
    "refresh_ns": 0,
    "hz": 1,
    "app_labels": True,
    "label_cache": "labels.json",
    "spool_path": "spool_{device}.jsonl",
    "max_spool": 20000,
    "auto_update": True,
    "log_capture": True,
    "log_level": "E",
    "log_keywords": [],
    "log_raw_path": "errors_raw.log",
    "mock": False,
}

START_BAT = """@echo off
chcp 65001 >nul
setlocal
if "%PERFBOX_AGENT_ID%"=="" set "PERFBOX_AGENT_ID=%COMPUTERNAME%"
where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo [error] Python was not found on this PC.
  echo         Install Python 3.8+ from https://www.python.org/downloads/windows/
  echo         and tick "Add python.exe to PATH" during setup.
  echo.
  pause
  exit /b 1
)
rem Pick an interpreter that actually has tkinter. Try the py launcher first
rem (it points at the official install), then pythonw from PATH. Without this,
rem a machine with several Pythons would silently fall back to console mode.
set "PYW="
py -3 -c "import tkinter" >nul 2>nul
if not errorlevel 1 set "PYW=pyw -3"
if not defined PYW (
  pythonw -c "import tkinter" >nul 2>nul
  if not errorlevel 1 set "PYW=pythonw"
)
if not defined PYW (
  echo.
  echo [warn] no Python with tkinter found - starting the console agent instead.
  echo        Reinstall official Python and tick "tcl/tk and IDLE" for the window UI.
  echo.
  python -u -X utf8 "%~dp0agent\\agent.py" --config "%~dp0agent\\config.json" %*
  pause
  exit /b
)
start "" %PYW% -X utf8 "%~dp0agent\\gui.py" %*
exit /b
"""

CONSOLE_BAT = """@echo off
chcp 65001 >nul
setlocal
if "%PERFBOX_AGENT_ID%"=="" set "PERFBOX_AGENT_ID=%COMPUTERNAME%"
echo PerfBox executor agent (console mode)
echo   server  : see agent\\config.json (override with PERFBOX_SERVER)
echo   device  : %PERFBOX_DEVICE%
echo   agent id: %PERFBOX_AGENT_ID%
echo.
python "%~dp0agent\\agent.py" --config "%~dp0agent\\config.json" %*
pause
"""

CHECK_BAT = """@echo off
chcp 65001 >nul
where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo [error] Python was not found on this PC.
  echo         Install Python 3.8+ from https://www.python.org/downloads/windows/
  echo         and tick "Add python.exe to PATH" during setup.
  echo.
  pause
  exit /b 1
)
python "%~dp0check_connectivity.py"
pause
"""

CHECK_PY = r'''#!/usr/bin/env python3
"""Pre-flight checks for an executor PC. Run check.bat (double click)."""

import base64
import json
import os
import socket
import subprocess
import sys
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
CFG = json.loads((HERE / "agent" / "config.json").read_text(encoding="utf-8"))
URL = os.environ.get("PERFBOX_SERVER") or CFG["server"]
u = urlparse(URL)
HOST, PORT = u.hostname or "127.0.0.1", u.port or 8765
TOKEN = ""
for part in (u.query or "").split("&"):
    if part.startswith("token="):
        TOKEN = part.split("=", 1)[1]

results = []


def check(name, ok, hint=""):
    results.append(bool(ok))
    print("[%s] %s%s" % ("PASS" if ok else "FAIL", name,
                         ("  -> " + hint) if hint and not ok else ""))
    return bool(ok)


def main():
    print("PerfBox executor pre-flight")
    print("  bundle  : %s" % HERE)
    print("  server  : %s" % URL)
    print("  local ip: %s" % local_ip())
    print("")

    try:
        s = socket.create_connection((HOST, PORT), timeout=3)
        s.close()
        check("TCP %s:%d reachable" % (HOST, PORT), True)
    except OSError as exc:
        check("TCP %s:%d reachable" % (HOST, PORT), False,
              "%s; check server is running and Windows Firewall allows inbound TCP %d"
              % (exc, PORT))

    if not TOKEN:
        # 下载页注入的包里没有 token（凭据不进包），首次必须先配对。
        print("[SKIP] 尚未配对：双击 start.bat，在「配对码」里输入管理员生成的码；")
        print("       配对成功后再运行 check.bat 做完整自检。")
    else:
        try:
            # Bypass the system proxy: a local Clash-style proxy answers LAN IPs
            # with 403/407, which would look like a broken server.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open("http://%s:%d/api/health?token=%s" % (HOST, PORT, TOKEN),
                             timeout=3) as resp:
                health = json.load(resp)
            check("server HTTP health", health.get("ok") is True, str(health))
            print("         devices on server: %s" %
                  (", ".join(d["device"] for d in health.get("devices", [])) or "none"))
        except Exception as exc:
            check("server HTTP health", False, str(exc))

        check("websocket upgrade with token", ws_upgrade(),
              "token mismatch or non-LAN address; copy the exact agent url from server console")

    adb = CFG.get("adb_path", "adb")
    if not os.path.isabs(adb) and os.sep not in adb:
        # the bundle ships adb.exe in bin/ so the executor needs no install
        bundled = HERE / "bin" / "adb.exe"
        if bundled.exists():
            adb = str(bundled)
    print("         adb: %s" % adb)
    try:
        out = subprocess.run([adb, "devices"], capture_output=True, text=True,
                             timeout=15).stdout or ""
        lines = [l for l in out.splitlines()[1:] if l.strip().endswith("device")]
        check("adb devices", bool(lines),
              "no device; for a TV box run: %s connect <box-ip>:5555" % adb)
        for line in lines:
            print("         %s" % line.strip())
    except (OSError, subprocess.SubprocessError) as exc:
        check("adb available", False, "%s; install Android platform-tools or set adb_path" % exc)

    target = CFG.get("device") or CFG.get("adb_connect") or ""
    if target:
        print("  configured device: %s" % target)
    else:
        print("  configured device: (auto - first adb device)")

    print("\n%d/%d checks passed" % (sum(results), len(results)))
    return 0 if all(results) else 1


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "unknown"
    finally:
        s.close()


def ws_upgrade():
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    req = (
        "GET /ws?role=viewer&token=%s HTTP/1.1\r\n"
        "Host: %s:%d\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        "Sec-WebSocket-Key: %s\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n"
    ) % (TOKEN, HOST, PORT, key)
    try:
        s = socket.create_connection((HOST, PORT), timeout=3)
        s.settimeout(3)
        s.sendall(req.encode("ascii"))
        data = b""
        while b"\r\n\r\n" not in data and len(data) < 4096:
            chunk = s.recv(1024)
            if not chunk:
                break
            data += chunk
        s.close()
        return b"101 Switching Protocols" in data
    except OSError:
        return False


if __name__ == "__main__":
    sys.exit(main())
'''

README = r"""PerfBox 执行机部署包
=====================

把这个 executor 文件夹整个拷贝到执行机（Windows PC），与本机 Server 保持同一局域网。

本包默认服务器地址（下载时按当前域名自动注入，不含任何凭据）
--------------------------------------------------------
__SERVER_URL__

首次启动双击 start.bat：包内没有凭据时，两种方式任选其一——
  1. 在「配对码」输入框填管理员在网页「设备配对」页生成的配对码，点「配对」；
  2. 或者在「设备账号」填管理员建的设备账号（每工位一个，采集端/执行端/录制端
     共用），点「账号登录」。
都会自动拿到本机长期 token 并连上服务端；包内已带 token 的部署包则直接点
「启动采集」。之后都不需要再填 IP 或口令。

前置条件
--------
1. 安装 Python 3.8+（官方安装包，保留默认勾选的「tcl/tk and IDLE」，界面需要它），
   勾选「Add python.exe to PATH」。这是唯一必须装的东西。
2. adb 已经随包附带（bin\adb.exe），不用装 platform-tools。
   若想改用自己装的 adb，在界面或 agent\config.json 里把 adb_path 设成绝对路径即可。
3. 本机（Server 那台电脑）已运行 server/start.bat，且 Windows 防火墙放行入站 TCP 8765。
4. 盒子/手机与执行机在同一局域网（WiFi 调试需先用 USB 执行过一次
   adb tcpip 5555，或者用 bin\adb.exe 直接 connect）。

步骤
----
1. 双击 start.bat，出现「PerfBox 执行端」窗口。
   首次使用：如果窗口里「token」为空，在「配对码」里输入管理员在网页「设备配对」
   页生成的码并点「配对」，或在「设备账号」填账号密码点「账号登录」，本机自动
   拿到长期 token 并连上服务端；已带 token 的部署包直接点「启动采集」即可，
   不需要再填 IP 或口令。
   - 若「TCP 不通」：在本机 Server 上以管理员身份执行一次
       netsh advfirewall firewall add rule name="PerfBox 8765" dir=in action=allow protocol=TCP localport=8765
2. 窗口里还能看到这些配置：
   - 顶部大圆点是状态：灰=未启动，绿=已连接正在采集，红=断开重连中。
   - 已配对后再换地址：在「服务端配置」里填 IP、端口、token 三项（也可以整段粘贴
     __SERVER_URL__ 后按回车自动拆分）。
   - 「被测设备」USB 直连就留空（自动选 adb 第一台，也就是列表里 state=device 的那台）；
     盒子走 WiFi 才填 192.168.20.91:5555。留空会把残留的旧盒子地址一并清掉。
   - 先点「测试连接」，三项全绿再点「启动采集」。配置会自动存进 agent/config.json。
   - 「打开看板」直接在本机浏览器打开该 Server 的看板页面。
3. 窗口状态变成「已连接 · 正在采集」即成功；下方日志出现
   [net] connected to server 与 [stat] sent=... acked=...
4. 回到 Server 那台电脑的浏览器，顶部「被测设备」会出现这台设备，
   点击卡片切换即可看它的曲线。
5. 没有图形环境（或 Python 缺 tkinter）时用 start_console.bat，效果等价，只有控制台。

配置文件（一般用界面就行，不必手改）
------------------------------------
   server        __SERVER_URL__（配对成功后 token 由服务端下发）
   device        被测设备：USB 直连留空（自动选第一台），或填 <盒子IP>:5555
   adb_connect   界面会跟着 device 自动同步，不用手填；WiFi 地址连不上只会降级
                 去用 USB 设备，不会让采集直接退出
   adb_path      默认 "adb"，会优先用包内 bin\adb.exe；填绝对路径则强制用指定的 adb
   package 留空 + auto_package=true = 自动跟随前台应用；锁死某游戏就填包名并设 false
   多台执行机请用不同的 PERFBOX_AGENT_ID（start.bat 默认取 %COMPUTERNAME%）
   server 用服务端的 LAN IP，不要写 127.0.0.1 —— 那指的是执行机自己

多台设备 / 多台执行机
----------------------
每台设备独立会话、独立样本、独立控制指令；Server 自动按 device 分片。
同一台执行机跑多个设备时，复制整个 executor 文件夹为两份，各自设置
PERFBOX_DEVICE（或界面里的「被测设备」）；spool 文件已按设备名自动隔离。

断网不丢数据
------------
样本先写 agent/spool_<设备>.jsonl，Server 回 ack 才删除；重连后自动补传。
不要手动删 spool 文件，除非要清空未确认数据。

排障
----
- 界面一直「连接断开，正在重连」：先点「测试连接」看哪一项红；多为 IP/防火墙。
- 系统开了代理（Clash 等）也不影响：内置检查已绕过系统代理。
- adb 相关报错：先在命令行跑 bin\adb.exe devices 看设备是否 state=device；
  USB 设备显示 unauthorized 就到盒子上点「允许 USB 调试」。
- cpu_app / mem_pss_mb 为 N/A：bin\adb.exe shell pidof <包名> 验证包名与进程。
- FPS 恒为 0：看日志里 frame= 与 layer=，必要时在 config.json 手动填 layer。
- 界面日志同时写入 agent\agent.log，排查时可直接发这个文件。

自动升级
--------
每次启动（start.bat 或 GUI）会先向 Server 校对本机代码指纹（agent\ + common\ 下的
.py 内容哈希），不一致就自动下载更新并重启一次，然后才连设备开始采集。
- 升级只覆盖 .py 代码文件；config.json、spool、labels、日志都不会被动。
- config.json 里 "auto_update": false 可关闭。
- Server 控制台启动时打印的 agent code hash 就是执行端对表的基准。
- 日志里出现 [upd] applied ... 即本次升级成功。

logcat 错误采集
---------------
采集启动后 Agent 额外监听设备的错误日志（默认 E 级以上），按指纹聚类去重后
实时推给 Server：看板上新增「错误率」曲线、「错误」KPI 与「错误 Top」列表，
接口为 /api/errors?session=<会话>。
- 只抓被测应用的进程 + 少量系统关键 tag（ANR、lowmemorykiller、native crash）。
- log_level 改成 "W" 可连警告一起抓；log_keywords 可加正则白名单关键字。
- 同一条错误刷几百遍只算一个指纹，完整堆栈只在首次出现时保留一份。
- 原始错误行滚动写入 agent\errors_raw.log（2MB x 2），排查时直接看这个文件。
"""


DEPLOY_PROMPT = r"""# 交给执行机 AI 助手的部署指令

把下面「---」之间的整段内容，粘贴给执行机上的 AI 助手（需要它能执行命令、读写文件）。

---

你是这台 Windows 电脑上的 AI 助手。请帮我部署 **PerfBox 执行端**：一个纯 Python 的采集程序，把连在本机的安卓设备（体感游戏盒子）的 FPS / CPU / 内存 / 温度实时回传给局域网里另一台电脑上的服务端。零第三方依赖，**不要 pip install 任何东西**。

## 环境事实（直接用，不用再问我）

| 项目 | 值 |
|---|---|
| 服务端地址 | `__SERVER_URL__` |
| Python | 3.8+，且必须带 tkinter（窗口界面要用） |
| adb | **不用装**，包里 `bin\adb.exe` 已自带 |
| 部署包 | `perfbox-executor.zip`，已拷到这台电脑上（先搜桌面 / 下载 / D 盘根目录） |
| 被测设备 | 网络 ADB 的安卓盒子，地址形如 `<盒子IP>:5555`；若 `agent\config.json` 里已有值就用它 |

## 步骤

1. **找包解压**：定位 `perfbox-executor.zip`，解压到 `D:\perfbox`（无 D 盘则 `C:\perfbox`）。解压后目录里应有 `start.bat`、`check.bat`、`agent\`、`bin\`、`common\`、`README.txt`。
2. **检查 Python**：
   - `python --version` 需 ≥ 3.8
   - `python -c "import tkinter"` 不能报错
   - 缺的话装：`winget install -e --id Python.Python.3.12`，装完重开终端再验；PATH 没生效就用 python.exe 绝对路径
3. **连通性自检**（在解压目录执行）：`python check_connectivity.py`
   必须出现 `4/4 checks passed`。哪一项 FAIL 就按提示处理：
   - TCP 不通 → 本机 IP 应与服务端 `10.218.196.226` 同网段；并在**服务端那台机器**放行 8765 入站
   - HTTP 403 → 本机开着 Clash 类代理，脚本已绕过代理；仍失败说明服务端没启动
   - adb FAIL → 执行 `bin\adb.exe connect <盒子IP>:5555`，再 `bin\adb.exe devices`，状态必须是 `device`
4. **核对配置** `agent\config.json`：
   - `server` = `__SERVER_URL__`（**绝不要**写 127.0.0.1，那指的是本机自己）
   - `device` 填 `<盒子IP>:5555`（WiFi 盒子）或留空（USB 直连自动选设备）
   - `adb_connect` 由界面自动同步，不用手改；里面残留的旧地址留空保存后会被清掉
   - `auto_package` 保持 `true`（自动跟随前台游戏，并随包名重新解析 FPS 渲染层）
5. **启动**（二选一）：
   - 有人值守：双击 `start.bat` → 窗口里点「测试连接」→「启动采集」
   - 无人值守：`python agent\agent.py --config agent\config.json`（启动即采集，无界面）
6. **验证**：查看 `agent\agent.log`，应出现 `[net] connected to server` 与 `[stat] sent=… acked=…`，且 `pending=0`。

## 验收标准（全部满足才算完成）

- `check_connectivity.py` 输出 `4/4 checks passed`
- 采集进程在跑（GUI 是 `pythonw.exe`，命令行模式是 `python.exe`）
- `agent.log` 有 `connected to server`，`sent` 持续增长，`pending` 始终为 0
- 回报给我：本机 IP、agent_id（默认等于计算机名）、设备序列号、最近一条 `[stat]` 里的 FPS / CPU / 温度

## 注意

- **不要删** `agent\spool_*.jsonl`，那是断网补传缓冲，删掉会丢未确认样本
- 只改 `config.json` 里的 `server` / `adb_connect` / `device`，不要改任何代码
- `start.bat` 若提示没有 tkinter，改用 `start_console.bat`
- adb 掉线后（日志出现 `adb shell EOF`）不会自动重连：重新执行 `bin\adb.exe connect <盒子IP>:5555` 并重启采集

---

## 启动方式速查（人看的）

| 方式 | 命令 | 适用 |
|---|---|---|
| 窗口界面 | 双击 `start.bat` | 日常使用，能看到状态灯和日志 |
| 纯控制台 | 双击 `start_console.bat` | 机器没有 tkinter 或远程桌面不便看窗口 |
| 命令行直跑 | `python agent\agent.py --config agent\config.json` | 集成到脚本、开机任务 |
| 界面 + 自动采集 | `pyw -3 agent\gui.py --autostart` | 开机自启快捷方式 |

`start.bat` 会自动挑一个带 tkinter 的解释器（先试 `py -3`，再试 `pythonw`），都不可用才退回控制台模式。
"""


def find_adb():
    """Locate the platform-tools folder on this PC so we can ship adb.exe."""
    for name in ("adb.exe", "adb"):
        hit = shutil.which(name)
        if hit:
            path = Path(hit).resolve()
            if path.exists():
                return path.parent
    return None


def keep_server():
    """Reuse the server address already in the bundle instead of guessing.

    The bundle is built on the server PC, but the address written into it has
    to stay whatever the executors were told to connect to -- the LAN IP found
    here is at best a first-build guess.
    """
    try:
        old = json.loads((OUT / "agent" / "config.json").read_text(encoding="utf-8"))
        server = str(old.get("server") or "").strip()
        if server:
            return server
    except (OSError, ValueError):
        pass
    return CONFIG["server"].format(ip=lan_ip())


def missing_py():
    """Every .py the server's auto-update ships must be listed in FILES, or a
    hand-copied bundle silently keeps an old copy of that module."""
    listed = set(FILES)
    on_disk = {"%s/%s" % (folder, p.name)
               for folder in ("agent", "common")
               for p in (ROOT / folder).glob("*.py")}
    return sorted(on_disk - listed)


def populate(out_dir, server_url, include_adb=True):
    """Write one ready-to-use executor folder into `out_dir`."""
    out_dir = Path(out_dir)
    (out_dir / "agent").mkdir(parents=True, exist_ok=True)
    (out_dir / "common").mkdir(parents=True, exist_ok=True)
    for rel in FILES:
        shutil.copy2(ROOT / rel, out_dir / rel)
    cfg = dict(CONFIG)
    cfg["server"] = server_url
    # 下载页生成的包没有凭据：首次必须在 GUI 里配对换 token。
    cfg["needs_pair"] = server_url.rstrip().endswith("token=")
    (out_dir / "agent" / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # cmd.exe is happiest with CRLF .bat files; LF-only sometimes breaks
    # multi-line if blocks.
    for name, text in (("start.bat", START_BAT),
                       ("start_console.bat", CONSOLE_BAT),
                       ("check.bat", CHECK_BAT)):
        (out_dir / name).write_bytes(text.replace("\n", "\r\n").encode("ascii"))
    (out_dir / "check_connectivity.py").write_text(CHECK_PY, encoding="utf-8")
    (out_dir / "README.txt").write_text(
        README.replace("__SERVER_URL__", server_url), encoding="utf-8")
    (out_dir / "AGENT_PROMPT.md").write_text(
        DEPLOY_PROMPT.replace("__SERVER_URL__", server_url), encoding="utf-8")

    # Ship adb so an executor PC needs no platform-tools install at all.
    if include_adb:
        adb_dir = OUT / "bin"
        if not (adb_dir / "adb.exe").exists():
            adb_dir = find_adb()
        if adb_dir:
            (out_dir / "bin").mkdir(exist_ok=True)
            for name in ("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll"):
                src = Path(adb_dir) / name
                if src.exists():
                    shutil.copy2(src, out_dir / "bin" / name)
            print("bundled adb from %s" % adb_dir)
        else:
            print("WARN adb.exe not found on this PC - executors must install "
                  "Android platform-tools")
    return out_dir


def zip_dir(src, dest):
    """Zip with forward slashes and no wrapper folder (start.bat at root)."""
    src = Path(src)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                zf.write(p, p.relative_to(src).as_posix())
    return Path(dest)


def build_bundle_bytes(server_url, include_adb=True):
    """In-memory bundle for the public download page (domain injected, no token)."""
    work = Path(tempfile.mkdtemp(prefix="perfbox-bundle-"))
    try:
        populate(work, server_url, include_adb=include_adb)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for p in sorted(work.rglob("*")):
                if p.is_file():
                    zf.write(p, p.relative_to(work).as_posix())
        return buf.getvalue()
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main():
    missing = missing_py()
    if missing:
        print("ERROR FILES does not cover these .py files: %s" % ", ".join(missing))
        print("      the server ships them via auto-update; add them and re-run.")
        return 1
    server = keep_server()
    if OUT.exists():
        shutil.rmtree(OUT)
    populate(OUT, server)
    print("bundle ready: %s" % OUT)
    for p in sorted(OUT.rglob("*")):
        if p.is_file():
            print("  %s" % p.relative_to(OUT))
    print("\nserver url in bundle: %s" % server)

    zpath = ROOT / "dist" / "perfbox-executor.zip"
    zip_dir(OUT, zpath)
    print("zip ready: %s (%.2f MB)" % (zpath, zpath.stat().st_size / 1048576.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())

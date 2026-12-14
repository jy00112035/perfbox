#!/usr/bin/env python3
"""PerfBox executor GUI: start/stop the agent and configure the server address.

Double click start.bat on an executor PC. The window shows whether this
executor is actually connected, what it is collecting, and lets the operator
type the server IP without editing JSON by hand.

The capture logic still lives in agent.py -- this GUI runs it as a child
process and reads its log lines, so there is exactly one implementation of
the protocol on this side.

    python agent/gui.py            (GUI)
    python agent/gui.py --headless-check   (start, verify, exit; used by dev)
"""

import json
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse


def terminate_tree(proc):
    """Stop the agent process and any children it spawned.

    The self-updater re-execs via os.execv, which on Windows runs the new code
    as a child of the original Popen wrapper. A plain terminate() then kills
    only that wrapper and orphans the real agent, so the next start would run
    two agents against the same spool. taskkill /T walks the whole tree.
    """
    if proc is None:
        return
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            proc.terminate()
    except (OSError, subprocess.TimeoutExpired):
        pass


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CONFIG_PATH = HERE / "config.json"
LOG_PATH = HERE / "agent.log"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
from update import local_code_hash  # noqa: E402  (agent dir on sys.path above)

DEFAULT_PORT = 8765
DEFAULT_TOKEN = "perfbox"
STATUS_COLORS = {
    "stopped": "#B4B2A9",
    "starting": "#E0B44E",
    "connected": "#1D9E75",
    "retrying": "#E0605E",
    "error": "#A32D2D",
}
STAT_COLOR = {
    "net": "#0F6E56", "adb": "#185FA5", "label": "#7A4FB5",
    "frame": "#0E7490", "stat": "#888780", "spool": "#5F5E5A",
    "fg": "#5F5E5A", "ctrl": "#854F0B", "probe": "#0E7490",
    "mock": "#854F0B", "sys": "#2C2C2A",
    "errlog": "#B3261E", "upd": "#633806",
}
# 表单口径（与看板表单对齐）：标签列 86px、输入框高 28px、按钮高 30px。
FORM_LABEL_W = 86
BIND_CODE_LEN = 6
# 绑定码弹窗：输入框 190×50、字号 20、宽度固定 380px。
CODE_BOX_W, CODE_BOX_H = 190, 50


def mid_ellipsis(text, limit=18):
    """中间省略：agent_id 这类前后都有信息的长串，只留头尾。"""
    text = str(text or "-")
    if len(text) <= limit:
        return text
    keep = max(2, (limit - 1) // 2)
    return text[:keep] + "…" + text[-keep:]


# ---------------------------------------------------------------- config ----
def load_config():
    cfg = {}
    try:
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("server", "ws://127.0.0.1:%d/ws?role=agent&token=%s"
                   % (DEFAULT_PORT, DEFAULT_TOKEN))
    cfg.setdefault("agent_id", "")
    cfg.setdefault("adb_path", "adb")
    cfg.setdefault("adb_connect", "")
    cfg.setdefault("device", "")
    cfg.setdefault("package", "")
    cfg.setdefault("auto_package", True)
    cfg.setdefault("layer", "")
    cfg.setdefault("refresh_ns", 0)
    cfg.setdefault("hz", 1)
    cfg.setdefault("app_labels", True)
    cfg.setdefault("label_cache", "labels.json")
    cfg.setdefault("spool_path", "spool_{device}.jsonl")
    cfg.setdefault("max_spool", 0)
    cfg.setdefault("local_warn_mb", 512)
    cfg.setdefault("local_warn_free_mb", 2048)
    cfg.setdefault("mock", False)
    return cfg


def split_server(raw, fallback_port, fallback_token, fallback_secure=False):
    """Accept '192.168.1.20' or a full ws:// / wss:// url.

    Returns (host, port, token, secure). A bare host keeps fallback_secure, so
    editing the address of a wss:// server never downgrades it to ws://.
    """
    raw = (raw or "").strip()
    if "://" not in raw:
        host = raw.split("/")[0].split(":")[0] if raw else ""
        port = fallback_port
        if ":" in raw.split("/")[0]:
            tail = raw.split("/")[0].split(":", 1)[1]
            if tail.isdigit():
                port = int(tail)
        return host, port, fallback_token, fallback_secure
    u = urlparse(raw)
    secure = (u.scheme or "").lower() in ("wss", "https")
    # A pasted url without a port lands on the scheme's port, exactly like the
    # agent's own WSClient resolves it (wss://host -> 443).
    port = u.port or (443 if secure else 80)
    token = fallback_token
    qs = parse_qs(u.query or "")
    if qs.get("token"):
        token = qs["token"][0]
    return (u.hostname or ""), port, token, secure


def http_origin(host, port, secure=False):
    """Where /api/* and the dashboard live for this server."""
    return "%s://%s:%d" % ("https" if secure else "http", host,
                           int(port or DEFAULT_PORT))


def ws_url(host, port, token, role="agent", secure=False):
    return "%s://%s:%d/ws?role=%s&token=%s" % (
        "wss" if secure else "ws", host.strip(), int(port or DEFAULT_PORT),
        role, (token or "").strip())


def build_url(host, port, token, secure=False):
    return ws_url(host, port, token, "agent", secure)


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "unknown"
    finally:
        s.close()


def python_exe():
    """A windows-less parent may run under pythonw; prefer console python."""
    exe = sys.executable or "python"
    if exe.lower().endswith("pythonw.exe"):
        cand = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(cand):
            return cand
    return exe


# ----------------------------------------------------------- connectivity ----
# LAN traffic must never go through the system proxy: on machines running a
# local proxy (Clash and friends) http://192.168.x.x gets answered with
# 403/407 by the proxy instead of reaching the server.
_NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def server_version(host, port, token="", secure=False, timeout=3):
    """The server computes /api/version per request from its own agent code,
    so this reflects the code the executor *should* be running."""
    suffix = ("?token=" + quote(token)) if token else ""
    try:
        with _NO_PROXY.open("%s/api/version%s" % (
                http_origin(host, port, secure), suffix),
                            timeout=timeout) as resp:
            return str((json.load(resp) or {}).get("hash") or "")
    except Exception:
        return ""


def probe_server(host, port, token, secure=False):
    """Same three checks as check_connectivity.py, for the GUI button."""
    results = []
    if not host:
        return [("服务端地址", False, "请先填写服务端 IP")]
    try:
        sock = socket.create_connection((host, port), timeout=3)
        sock.close()
        results.append(("TCP %s:%d 可达" % (host, port), True, ""))
    except OSError as exc:
        return [("TCP %s:%d 可达" % (host, port), False, str(exc))]

    try:
        suffix = ("?token=" + quote(token)) if token else ""
        with _NO_PROXY.open("%s/api/health%s" % (
                http_origin(host, port, secure), suffix),
                            timeout=4) as resp:
            health = json.load(resp)
        devices = health.get("devices") or []
        names = ", ".join(d.get("device", "?") for d in devices) or "暂无设备上报"
        results.append(("HTTP 健康检查", health.get("ok") is True,
                        "Server 上现有设备：%s" % names))
    except Exception as exc:  # noqa: BLE001 - surfaced to the operator
        results.append(("HTTP 健康检查", False, str(exc)))

    ok, detail = ws_check(host, port, token, secure)
    results.append(("WebSocket 与 token 校验", ok, detail))
    return results


def ws_check(host, port, token, secure=False, wait=3.5):
    from common.ws import WSClient

    state = {"snapshot": False}

    def on_msg(_client, msg):
        if isinstance(msg, dict) and msg.get("type") == "snapshot":
            state["snapshot"] = True

    client = WSClient(ws_url(host, port, token, "viewer", secure),
                      on_message=on_msg)
    threading.Thread(target=client.run, kwargs={"retry": 0.5},
                     daemon=True).start()
    deadline = time.time() + wait
    while time.time() < deadline and not (state["snapshot"] or client.is_connected()):
        time.sleep(0.05)
    ok = state["snapshot"] or client.is_connected()
    detail = "握手成功" if ok else (client.last_error or "token 不匹配或被拒绝")
    client.stop()
    return ok, detail


# ------------------------------------------------------------------- gui ----
class ExecutorApp:
    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.root = root
        self.cfg = load_config()
        self.proc = None
        self.queue = queue.Queue()
        self.state = "stopped"
        self.info = {"device": "-", "app": "-", "frame": "-",
                     "sent": 0, "acked": 0, "pending": 0, "session": "-"}
        self.pkg = ""
        self.app_name = ""
        self.labels = {}
        self.secure = False       # wss:// + https:// when the operator pasted one
        self._closing = False
        self._bind_win = None
        self._bind_ent = None
        self._tip = None
        self._wrap_hints = []
        self.var_bind_code = tk.StringVar()

        root.title("PerfBox 执行端 · Android 性能采集")
        root.geometry("900x820")
        root.minsize(820, 700)

        style = ttk.Style()
        for theme in ("vista", "winnative", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Card.TLabelframe", padding=10)
        style.configure("Card.TLabelframe.Label", font=("Microsoft YaHei UI", 9))
        style.configure("Hint.TLabel", foreground="#6B7280",
                        font=("Microsoft YaHei UI", 8))
        style.configure("Key.TLabel", foreground="#6B7280",
                        font=("Microsoft YaHei UI", 9))
        style.configure("Val.TLabel", font=("Microsoft YaHei UI", 10))
        # 输入框/按钮统一同一套 style：ttk 的高度由字体 + 内边距决定，
        # padding 取 (6,5)/(10,6)，Windows 9pt 下正好 28px / 30px。
        style.configure("Form.TEntry", padding=(6, 5))
        style.configure("Code.TEntry", padding=(4, 8), font=("Consolas", 20))
        style.configure("Form.TButton", padding=(10, 6))
        style.configure("Primary.TButton", padding=(12, 6),
                        font=("Microsoft YaHei UI", 10))
        style.map("Primary.TButton",
                  foreground=[("disabled", "#9AA0A6")])

        self._build()
        self._load_into_form()
        # 布局自然需要的高度通常在 1000 像素以上。窗口如果固定 820，差额会全部
        # 从「采集日志」那一行扣掉，日志框被压成 1 像素高，报错等于看不见。
        # 宽度按内容取 max(860, 需要值)，高度按内容增高，再用屏幕可用空间封顶，
        # 并摆回屏幕内，避免窗口下沿跑到屏幕外面（那样日志又看不见了）。
        root.update_idletasks()
        need = root.winfo_reqheight()
        needw = root.winfo_reqwidth()
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        width = max(860, needw)
        if sw > 0:
            width = min(width, max(640, sw - 40))
        height = min(need, max(700, sh - 120))
        root.geometry("%dx%d+%d+%d" % (
            width, height, max(0, (sw - width) // 2), max(0, (sh - height) // 4)))
        root.minsize(820, 700)
        if self.cfg.get("needs_pair"):
            self._set_state("stopped", "等待登录",
                            "把管理员给的工位账号填到「工位账号」再点账号登录；本机 IP %s" % lan_ip())
            self._set_flash("首次使用：用工位账号登录，不用填 IP 和口令", ok=False)
        else:
            self._set_state("stopped", "未启动",
                            "填好服务端地址后点「启动采集」；本机 IP %s" % lan_ip())
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(120, self._pump)
        root.after(300, self._refresh_version)
        root.after(600, self._refresh_local)

    # ---- layout ---------------------------------------------------------
    def _form_entry(self, parent, var, width=None, **kw):
        from tkinter import ttk
        ent = ttk.Entry(parent, textvariable=var, style="Form.TEntry", **kw)
        if width is not None:
            ent.configure(width=width)
        return ent

    def _build(self):
        tk = self.tk
        from tkinter import ttk
        root = self.root
        root.columnconfigure(0, weight=1)

        head = ttk.Frame(root, padding=(14, 12, 14, 4))
        head.grid(row=0, column=0, sticky="ew")
        head.columnconfigure(0, weight=1)
        ttk.Label(head, text="PerfBox 执行端",
                  font=("Microsoft YaHei UI", 14, "bold")).grid(row=0, column=0, sticky="w")
        ttk.Label(head, text="Android 性能采集 · 数据回传到本机 Server 的看板",
                  style="Hint.TLabel").grid(row=1, column=0, sticky="w", pady=(2, 0))
        self.lbl_ver = ttk.Label(head, text="版本 …", style="Hint.TLabel",
                                 anchor="e", justify="right", wraplength=300)
        self.lbl_ver.grid(row=0, column=1, rowspan=2, sticky="ne")

        card = ttk.LabelFrame(root, text="运行状态", style="Card.TLabelframe")
        card.grid(row=1, column=0, sticky="ew", padx=14, pady=(8, 6))
        card.columnconfigure(1, weight=1)
        self.dot = tk.Canvas(card, width=30, height=30, highlightthickness=0)
        self.dot.grid(row=0, column=0, rowspan=2, sticky="w", padx=(4, 10))
        self._dot_id = self.dot.create_oval(4, 4, 26, 26, fill="#B4B2A9", outline="")
        self.lbl_state = ttk.Label(card, text="未启动",
                                   font=("Microsoft YaHei UI", 14, "bold"))
        self.lbl_state.grid(row=0, column=1, sticky="w")
        self.lbl_detail = ttk.Label(card, text="", style="Hint.TLabel",
                                    justify="left")
        self.lbl_detail.grid(row=1, column=1, sticky="w", pady=(2, 0))
        card.bind("<Configure>", lambda e: self.lbl_detail.configure(
            wraplength=max(240, e.width - 260)))
        btns = ttk.Frame(card)
        btns.grid(row=0, column=2, rowspan=2, sticky="e")
        self.btn_start = ttk.Button(btns, text="启动采集", width=12,
                                    style="Primary.TButton", command=self.start)
        self.btn_start.pack(side="left", padx=(0, 8))
        self.btn_stop = ttk.Button(btns, text="停止", width=7,
                                   style="Form.TButton", command=self.stop,
                                   state="disabled")
        self.btn_stop.pack(side="left")

        # 采集端绑定（V1）：状态一栏看，绑定码收进弹窗；采集端只认会话，
        # 换人后数据自动归新会话，不需要在这里改配置。
        bindf = ttk.LabelFrame(root, text="采集端绑定", style="Card.TLabelframe")
        bindf.grid(row=2, column=0, sticky="ew", padx=14, pady=6)
        bindf.columnconfigure(1, weight=1)
        self.lbl_bind_state = ttk.Label(bindf, text="未绑定",
                                        font=("Microsoft YaHei UI", 10, "bold"),
                                        foreground="#B45309")
        self.lbl_bind_state.grid(row=0, column=0, sticky="w")
        self.lbl_bind_meta = ttk.Label(bindf, text="绑定人 - · 工位 - · 会话 -",
                                       style="Val.TLabel")
        self.lbl_bind_meta.grid(row=0, column=1, sticky="w", padx=(12, 8))
        bindbtns = ttk.Frame(bindf)
        bindbtns.grid(row=0, column=2, sticky="e")
        ttk.Button(bindbtns, text="输入绑定码", style="Form.TButton",
                   command=self.open_bind_dialog).pack(side="left", padx=(0, 8))
        self.btn_unbind = ttk.Button(bindbtns, text="解绑", style="Form.TButton",
                                     command=self.agent_unbind, state="disabled")
        self.btn_unbind.pack(side="left")
        self.lbl_bind_hint = ttk.Label(
            bindf, text="绑定码在执行端「工位看板」生成，一码一次、10 分钟内有效；"
                        "绑定后采集数据自动归到该会话。",
            style="Hint.TLabel", justify="left")
        self.lbl_bind_hint.grid(row=1, column=0, columnspan=3, sticky="w",
                                pady=(6, 0))
        bindf.bind("<Configure>", lambda e: self.lbl_bind_hint.configure(
            wraplength=max(240, e.width - 28)))

        conf = ttk.LabelFrame(
            root, text="服务端配置（在 Server 那台电脑上双击 server\\start.bat）",
            style="Card.TLabelframe")
        conf.grid(row=3, column=0, sticky="ew", padx=14, pady=6)
        conf.columnconfigure(0, minsize=FORM_LABEL_W)
        conf.columnconfigure(1, weight=1)

        def hint(text, row, columnspan=6):
            lbl = ttk.Label(conf, text=text, style="Hint.TLabel", justify="left")
            lbl.grid(row=row, column=0, columnspan=columnspan, sticky="w",
                     pady=(4, 10))
            self._wrap_hints.append(lbl)
            return lbl

        def rewrap(event):
            for lbl in self._wrap_hints:
                lbl.configure(wraplength=max(240, event.width - 150))
            self.lbl_test.configure(wraplength=max(240, event.width - 150))

        # 地址单字段：预置包已带地址；内网回落可填 IP[:端口] 或整段 ws:// 地址。
        # 端口/Token/配对码输入全部退场——设备身份只靠工位账号登录。
        ttk.Label(conf, text="服务器地址").grid(row=0, column=0, sticky="w")
        self.var_addr = tk.StringVar()
        self._form_entry(conf, self.var_addr).grid(
            row=0, column=1, columnspan=5, sticky="ew", padx=(8, 0))
        hint("预置包已带地址；内网可填 192.168.1.20[:端口] 或整段 ws://… 地址", 1)
        # 登录换到的设备 token 藏在内部变量里；界面不再提供口令输入。
        self.var_token = tk.StringVar()

        ttk.Label(conf, text="被测设备").grid(row=2, column=0, sticky="w")
        self.var_device = tk.StringVar()
        self._form_entry(conf, self.var_device).grid(
            row=2, column=1, columnspan=5, sticky="ew", padx=(8, 0))
        hint("留空 = 自动选 adb 第一台；WiFi 盒子填 192.168.20.91:5555", 3)

        # 工位账号：每工位一个、三端共用；同用途新登录踢掉旧设备。
        ttk.Label(conf, text="工位账号").grid(row=4, column=0, sticky="w",
                                            pady=(6, 0))
        self.var_acct_user = tk.StringVar()
        self._form_entry(conf, self.var_acct_user, width=14).grid(
            row=4, column=1, sticky="ew", padx=(8, 12), pady=(6, 0))
        self.var_acct_pass = tk.StringVar()
        self._form_entry(conf, self.var_acct_pass, width=14, show="*").grid(
            row=4, column=2, sticky="ew", padx=(8, 12), pady=(6, 0))
        self.btn_acct = ttk.Button(conf, text="账号登录", width=8,
                                   style="Form.TButton",
                                   command=self.device_login)
        self.btn_acct.grid(row=4, column=3, sticky="w", pady=(6, 0))
        w = ttk.Label(conf, text="管理员建一次，三端共用；登录即换 token 并绑工位",
                      style="Hint.TLabel", justify="left")
        w.grid(row=4, column=4, columnspan=2, sticky="w", pady=(6, 0))
        self._wrap_hints.append(w)

        self.var_mock = tk.BooleanVar(value=False)
        ttk.Checkbutton(conf, text="模拟设备（无真机也能验证链路）",
                        variable=self.var_mock).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(12, 0))

        actions = ttk.Frame(conf)
        actions.grid(row=5, column=2, columnspan=4, sticky="e", pady=(12, 0))
        ttk.Button(actions, text="测试连接", width=10, style="Form.TButton",
                   command=self.test_connection).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text="保存配置", width=10, style="Form.TButton",
                   command=self.save_config).pack(side="left", padx=(0, 6))
        ttk.Button(actions, text="打开看板", width=10, style="Form.TButton",
                   command=self.open_dashboard).pack(side="left")

        self.lbl_test = ttk.Label(conf, text="", style="Hint.TLabel",
                                  justify="left")
        self.lbl_test.grid(row=6, column=0, columnspan=6, sticky="w",
                           pady=(8, 0))
        conf.bind("<Configure>", rewrap)

        info = ttk.LabelFrame(root, text="实时信息", style="Card.TLabelframe")
        info.grid(row=4, column=0, sticky="nsew", padx=14, pady=6)
        for col in (1, 3, 5):
            info.columnconfigure(col, weight=1)
        self.val_labels = {}
        cells = [("设备", "device"), ("应用", "app"), ("帧源", "frame"),
                 ("已确认", "acked"), ("待补传", "pending"), ("会话", "session")]
        for idx, (name, key) in enumerate(cells):
            r, c = divmod(idx, 3)
            ttk.Label(info, text=name, style="Key.TLabel").grid(
                row=r * 2, column=c * 2, sticky="w", pady=(6 if r else 0, 0))
            lbl = ttk.Label(info, text="-", style="Val.TLabel", anchor="w",
                            font=("Microsoft YaHei UI", 10))
            lbl.grid(row=r * 2 + 1, column=c * 2, columnspan=2, sticky="w",
                     pady=(0, 6 if r == 0 else 0))
            # 动态值不换行：超宽单行省略，悬停看全。
            lbl.bind("<Configure>", lambda e, k=key: self._fit_value(k))
            lbl.bind("<Enter>", lambda e, k=key: self._show_tip(k, e))
            lbl.bind("<Leave>", lambda e: self._hide_tip())
            self.val_labels[key] = lbl

        # 本地数据不再自动滚动覆盖：越过预警线只提示，由操作员导出后手动删。
        self.lbl_local = ttk.Label(info, text="本地数据：计算中…", style="Hint.TLabel",
                                   justify="left")
        self.lbl_local.grid(row=4, column=0, columnspan=4, sticky="w", pady=(8, 0))
        info.bind("<Configure>", lambda e: self.lbl_local.configure(
            wraplength=max(240, e.width - 170)))
        ttk.Button(info, text="打开数据目录", width=13, style="Form.TButton",
                   command=self.open_data_dir).grid(row=4, column=5, sticky="e",
                                                    pady=(8, 0))

        logf = ttk.LabelFrame(root, text="采集日志", style="Card.TLabelframe")
        logf.grid(row=5, column=0, sticky="nsew", padx=14, pady=(6, 12))
        root.rowconfigure(5, weight=1)
        logf.columnconfigure(0, weight=1)
        logf.rowconfigure(1, weight=1)
        bar = ttk.Frame(logf)
        bar.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Button(bar, text="清空", width=6, style="Form.TButton",
                   command=self.clear_log).pack(side="left")
        self.var_follow = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="自动滚动", variable=self.var_follow).pack(
            side="left", padx=(10, 0))
        ttk.Label(bar, text="同步写入 agent.log（不自动覆盖删除）",
                  style="Hint.TLabel").pack(side="right")
        wrap = ttk.Frame(logf)
        wrap.grid(row=1, column=0, sticky="nsew")
        wrap.columnconfigure(0, weight=1)
        wrap.rowconfigure(0, weight=1)
        self.log = tk.Text(wrap, height=10, wrap="none", relief="flat",
                           bg="#17191F", fg="#D7DBE3", insertbackground="#D7DBE3",
                           font=("Consolas", 9), padx=8, pady=6)
        self.log.grid(row=0, column=0, sticky="nsew")
        ybar = ttk.Scrollbar(wrap, orient="vertical", command=self.log.yview)
        ybar.grid(row=0, column=1, sticky="ns")
        # 日志不折行，横向内容靠这条滚动条看全，避免一行被截断后误判。
        xbar = ttk.Scrollbar(wrap, orient="horizontal", command=self.log.xview)
        xbar.grid(row=1, column=0, sticky="ew")
        self.log.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
        for tag, color in STAT_COLOR.items():
            self.log.tag_configure(tag, foreground=color)
        self.log.tag_configure("err", foreground="#F09595")
        self.log.tag_configure("sys", foreground="#8B93A3")
        self.log.configure(state="disabled")

        foot = ttk.Frame(root, padding=(14, 0, 14, 10))
        foot.grid(row=6, column=0, sticky="ew")
        foot.columnconfigure(0, weight=1)
        agent_id = (os.environ.get("PERFBOX_AGENT_ID")
                    or os.environ.get("COMPUTERNAME", "?"))
        self.lbl_foot = ttk.Label(
            foot, text="本机 %s · agent %s · %s" % (
                lan_ip(), mid_ellipsis(agent_id), CONFIG_PATH.name),
            style="Hint.TLabel")
        self.lbl_foot.grid(row=0, column=0, sticky="w")

    # ---- form <-> config -------------------------------------------------
    def _load_into_form(self):
        host, port, token, secure = split_server(
            self.cfg.get("server", ""), DEFAULT_PORT, "")
        self.secure = secure
        # 地址栏只显示主机（:端口），token 不再上界面：配对码/共享口令全退场，
        # 设备身份只来自工位账号登录（或老配置里已存在的 token，作为兼容保留）。
        shown = host + (":%s" % port if port not in (80, 443) else "")
        self.var_addr.set(shown)
        self.var_token.set("" if self.cfg.get("needs_pair") else token)
        # 只回填「被测设备」本身；不再拿 adb_connect 假装用户填过，
        # 否则一台早就离网的 Wi-Fi 盒子会一直顶在输入框里。
        self.var_device.set(self.cfg.get("device", ""))
        self.var_mock.set(bool(self.cfg.get("mock", False)))
        # 绑定信息随配置落盘：重启 GUI 不用重新输码，解绑/换绑时再刷新。
        self._set_bind_card(self.cfg.get("bind") or {})

    def current_url(self):
        """地址栏支持 IP / IP:端口 / 整段 ws:// 或 wss:// 地址。"""
        host, port, url_token, secure = split_server(
            self.var_addr.get(), DEFAULT_PORT,
            self.var_token.get().strip(), self.secure)
        self.secure = secure
        token = url_token or self.var_token.get().strip()
        return host, port, token, secure

    def save_config(self, silent=False):
        host, port, _token, secure = self.current_url()
        if not host:
            self._set_flash("请先填写服务器地址", ok=False)
            return None
        token = self.var_token.get().strip()
        cfg = dict(self.cfg)
        cfg["server"] = build_url(host, port, token, secure)
        # token 为空 = 还没登录工位账号。
        cfg["needs_pair"] = not token
        device = self.var_device.get().strip()
        cfg["device"] = device
        # 留空 = 自动选 adb 第一台。旧的 WiFi 地址必须一起清掉，否则界面上
        # 看着是"自动"，agent 启动时仍会去 connect 那台已经不在网里的盒子。
        cfg["adb_connect"] = device if ":" in device else ""
        cfg["mock"] = bool(self.var_mock.get())
        try:
            tmp = CONFIG_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            tmp.replace(CONFIG_PATH)
        except OSError as exc:
            self._set_flash("保存失败：%s" % exc, ok=False)
            return None
        self.cfg = cfg
        if not silent:
            self._set_flash("配置已保存到 agent/config.json", ok=True)
            self._log("[sys] 配置已保存：%s" % cfg["server"])
        return cfg

    # ---- actions ---------------------------------------------------------
    def _token_ready(self, token, data, label):
        """工位账号登录成功后的落点：存 token、关 needs_pair、提示。"""
        self.btn_acct.configure(state="normal")
        self.var_token.set(token)
        self.var_acct_pass.set("")
        self.cfg["needs_pair"] = False
        self.save_config(silent=True)
        station = str(data.get("station_name") or "")
        self._set_flash("%s成功%s；可以直接「启动采集」"
                        % (label, "，工位 " + station if station else ""), ok=True)
        self._log("[login] %s成功，token 已保存（工位 %s）" % (label, station or "-"))

    def device_login(self):
        """设备账号（每工位一个、三端共用）-> 长期 token；同用途新登录踢旧设备。"""
        username = self.var_acct_user.get().strip()
        password = self.var_acct_pass.get()
        if not username or not password:
            self._set_flash("请填写设备账号和密码", ok=False)
            return
        host, port, _token, secure = self.current_url()
        if not host:
            self._set_flash("请先填写服务端地址", ok=False)
            return
        origin = http_origin(host, port, secure)
        self.btn_acct.configure(state="disabled")
        self._set_flash("登录中…")

        def work():
            try:
                payload = json.dumps({
                    "username": username,
                    "password": password,
                    "purpose": "collector",
                    "name": os.environ.get("PERFBOX_AGENT_ID")
                            or os.environ.get("COMPUTERNAME", ""),
                    "device_key": socket.gethostname(),
                }).encode("utf-8")
                req = urllib.request.Request(
                    origin + "/api/device/login", data=payload, method="POST",
                    headers={"Content-Type": "application/json; charset=utf-8"})
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(req, timeout=8) as resp:
                    data = json.load(resp)
                token = str(data.get("token") or "")
                if not token:
                    raise RuntimeError("服务端没有返回 token")
                self.root.after(0, lambda: self._token_ready(token, data, "账号登录"))
            except urllib.error.HTTPError as exc:
                try:
                    body = json.loads(exc.read().decode("utf-8") or "{}")
                    message = body.get("message") or body.get("error") or ""
                except Exception:  # noqa: BLE001
                    message = "HTTP %d" % exc.code
                self.root.after(0, lambda: self._acct_failed(message))
            except Exception as exc:  # noqa: BLE001
                self.root.after(0, lambda: self._acct_failed(str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _acct_failed(self, message):
        self.btn_acct.configure(state="normal")
        self._set_flash("账号登录失败：%s" % message, ok=False)

    # ---- 采集端绑定码（V1） ------------------------------------------------
    def _agent_device_id(self):
        return (os.environ.get("PERFBOX_AGENT_ID")
                or os.environ.get("COMPUTERNAME", "")
                or socket.gethostname())

    def _set_bind_card(self, info=None):
        """卡片一行：状态 + 已绑定人 + 工位 + 会话；没绑时解绑按钮置灰。"""
        info = info or {}
        user = str(info.get("user_name") or "")
        station = str(info.get("station_name") or "")
        code = str(info.get("session") or "")
        bound = bool(user or station or code)
        self.lbl_bind_state.configure(
            text="已绑定" if bound else "未绑定",
            foreground="#0F6E56" if bound else "#B45309")
        self.lbl_bind_meta.configure(
            text="绑定人 %s · 工位 %s · 会话 %s"
                 % (user or "-", station or "-", code or "-"))
        self.btn_unbind.configure(state="normal" if bound else "disabled")

    def open_bind_dialog(self):
        """380px 弹窗收绑定码：只收数字，Enter 提交、Esc 取消，不自动提交。"""
        tk = self.tk
        from tkinter import ttk
        if self._bind_win is not None:
            self._bind_win.deiconify()
            self._bind_win.lift()
            self._bind_ent.focus_set()
            return
        win = tk.Toplevel(self.root)
        self._bind_win = win
        win.title("采集端绑定")
        win.transient(self.root)
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self.close_bind_dialog)
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="输入 6 位绑定码",
                  font=("Microsoft YaHei UI", 12, "bold")).pack(anchor="w")
        ttk.Label(body, text="在执行端「工位看板」生成，10 分钟内有效，一码一次",
                  style="Hint.TLabel", justify="left",
                  wraplength=340).pack(anchor="w", pady=(4, 12))
        box = tk.Frame(body, width=CODE_BOX_W, height=CODE_BOX_H)
        box.pack(anchor="center")
        box.pack_propagate(False)
        self.var_bind_code.set("")
        self._bind_ent = ttk.Entry(box, textvariable=self.var_bind_code,
                                   justify="center", font=("Consolas", 20),
                                   style="Code.TEntry")
        self._bind_ent.place(x=0, y=0, width=CODE_BOX_W, height=CODE_BOX_H)
        vcmd = (win.register(self._bind_code_ok), "%P")
        self._bind_ent.configure(validate="key", validatecommand=vcmd)
        self.lbl_bind_err = ttk.Label(body, text="", foreground="#A32D2D",
                                      justify="left", wraplength=340)
        self.lbl_bind_err.pack(anchor="w", pady=(10, 0))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(10, 0))
        ttk.Button(row, text="取消", style="Form.TButton",
                   command=self.close_bind_dialog).pack(side="right")
        ttk.Button(row, text="绑定", style="Form.TButton",
                   command=self.submit_bind_code).pack(side="right", padx=(0, 8))
        win.bind("<Return>", lambda _e: self.submit_bind_code())
        win.bind("<Escape>", lambda _e: self.close_bind_dialog())
        win.update_idletasks()
        win.geometry("380x%d" % max(200, win.winfo_reqheight()))
        self._bind_ent.focus_set()

    def close_bind_dialog(self):
        win, self._bind_win = self._bind_win, None
        if win is not None:
            try:
                win.destroy()
            except Exception:  # noqa: BLE001 - 已关闭的窗口再 destroy 会报错
                pass
        self.var_bind_code.set("")

    def _bind_code_ok(self, proposed):
        """只允许 6 位数字：多余字符和字母直接拒绝，不做满 6 位自动提交。"""
        return proposed == "" or (len(proposed) <= BIND_CODE_LEN
                                  and proposed.isdigit())

    def _bind_failed(self, message):
        """失败不关弹窗，把服务端文案留在原地（41001/41002/40905/40401/42901）。"""
        text = message or "绑定失败，请重试"
        if self._bind_win is not None:
            self.lbl_bind_err.configure(text=text)
        else:
            self._set_flash("绑定失败：%s" % text, ok=False)

    def submit_bind_code(self):
        self.agent_bind(on_error=self._bind_failed)

    def _agent_post(self, path, payload, on_ok, busy_text, on_error=None):
        """用设备 token 调工位会话接口；失败只提示，不改本地配置。"""
        host, port, token, secure = self.current_url()
        if not token:
            message = "请先用工位账号登录，再绑定采集端"
            if on_error is not None:
                on_error(message)
            else:
                self._set_flash(message, ok=False)
            return
        if not host:
            message = "请先填写服务端地址"
            if on_error is not None:
                on_error(message)
            else:
                self._set_flash(message, ok=False)
            return
        origin = http_origin(host, port, secure)
        self._set_flash(busy_text)

        def fail(message):
            if on_error is not None:
                on_error(message)
            else:
                self._set_flash("操作失败：%s" % message, ok=False)

        def work():
            try:
                data = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(
                    origin + path + "?token=" + quote(token), data=data,
                    method="POST",
                    headers={"Content-Type": "application/json; charset=utf-8"})
                opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({}))
                with opener.open(req, timeout=8) as resp:
                    body = json.load(resp)
                self.root.after(0, lambda: on_ok(body))
            except urllib.error.HTTPError as exc:
                try:
                    body = json.loads(exc.read().decode("utf-8") or "{}")
                    message = body.get("message") or body.get("error") or ""
                except Exception:  # noqa: BLE001
                    message = "HTTP %d" % exc.code
                self.root.after(0, lambda m=message: fail(m))
            except Exception as exc:  # noqa: BLE001
                self.root.after(0, lambda m=str(exc): fail(m))

        threading.Thread(target=work, daemon=True).start()

    def agent_bind(self, on_error=None):
        code = self.var_bind_code.get().strip()
        if len(code) != BIND_CODE_LEN or not code.isdigit():
            message = "请输入 6 位数字绑定码"
            if on_error is not None:
                on_error(message)
            else:
                self._set_flash(message, ok=False)
            return

        def done(data):
            sess = data.get("session") or {}
            info = {"user_name": sess.get("user_name") or "",
                    "station_name": sess.get("station_name") or "",
                    "session": sess.get("code") or ""}
            self.var_bind_code.set("")
            self.close_bind_dialog()
            self.cfg["bind"] = info
            self.save_config(silent=True)
            self._set_bind_card(info)
            self._set_flash("已绑定 %s · 工位 %s · 会话 %s" % (
                info["user_name"] or "-", info["station_name"] or "-",
                info["session"] or "-"), ok=True)
            self._log("[bind] 采集端已绑定 工位 %s 会话 %s" % (
                info["station_name"] or "-", info["session"] or "-"))

        self._agent_post("/api/test/workstation/agent/bind",
                         {"code": code,
                          "agent_device_id": self._agent_device_id()},
                         done, "绑定中…", on_error=on_error)

    def agent_unbind(self):
        def done(_data):
            self.cfg.pop("bind", None)
            self.save_config(silent=True)
            self._set_bind_card({})
            self._set_flash("已解绑，采集数据将不再上传", ok=True)
            self._log("[bind] 已解绑采集端")

        self._agent_post("/api/test/workstation/agent/unbind",
                         {"agent_device_id": self._agent_device_id()},
                         done, "解绑中…")

    def test_connection(self):
        host, port, token, secure = self.current_url()
        if not host:
            self._set_flash("请先填写服务端 IP", ok=False)
            return
        self._set_flash("正在测试 %s:%d …" % (host, port), ok=None)

        def work():
            results = probe_server(host, port, token, secure)
            self.queue.put(("__test__", results))

        threading.Thread(target=work, daemon=True).start()

    def open_dashboard(self):
        host, port, token, secure = self.current_url()
        if not host:
            self._set_flash("请先填写服务端 IP", ok=False)
            return
        url = "%s/?token=%s" % (http_origin(host, port, secure), token)
        self._log("[sys] 打开看板 %s" % url)
        try:
            os.startfile(url)  # noqa: S606 - Windows default browser
        except AttributeError:
            import webbrowser
            webbrowser.open(url)
        except OSError as exc:
            self._set_flash("打不开浏览器：%s" % exc, ok=False)

    def start(self):
        if self.proc is not None:
            return
        cfg = self.save_config(silent=True)
        if not cfg:
            return
        if cfg.get("needs_pair"):
            self._set_flash("还没有登录：先在「工位账号」登录，再启动采集", ok=False)
            return
        cmd = [python_exe(), "-u", str(HERE / "agent.py"),
               "--config", str(CONFIG_PATH), "--server", cfg["server"]]
        if cfg.get("device"):
            cmd += ["--device", cfg["device"]]
        if cfg.get("mock"):
            cmd += ["--mock"]
        env = {k: v for k, v in os.environ.items() if not k.startswith("PERFBOX_")}
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        self._log("[sys] 启动：%s" % " ".join(cmd[1:]))
        try:
            self.proc = subprocess.Popen(
                cmd, cwd=str(HERE), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                encoding="utf-8", errors="replace", bufsize=1, env=env,
                creationflags=flags)
        except OSError as exc:
            self.proc = None
            self._set_state("error", "启动失败", str(exc))
            return
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self._set_state("starting", "正在启动…", "连接 %s" % cfg["server"])
        threading.Thread(target=self._reader, args=(self.proc,),
                         daemon=True).start()
        # agent 在子进程启动时会自升级（execv 重启），几秒后重算版本号
        self.root.after(6000, self._refresh_version)

    def _reader(self, proc):
        try:
            for line in proc.stdout:
                self.queue.put(line.rstrip("\r\n"))
        except (OSError, ValueError):
            pass
        code = proc.wait()
        self.queue.put(("__exit__", code))

    def stop(self):
        if self.proc is None:
            return
        proc, self.proc = self.proc, None
        self._log("[sys] 停止采集")

        def reap():
            terminate_tree(proc)
            try:
                proc.wait(timeout=3)
            except (subprocess.TimeoutExpired, OSError):
                try:
                    proc.kill()
                except OSError:
                    pass

        threading.Thread(target=reap, daemon=True).start()
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        self._set_state("stopped", "已停止", "点「启动采集」重新开始")

    def _on_exit(self, code):
        self.proc = None
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        if self._closing:
            return
        if code not in (0, None):
            self._set_state("error", "进程已退出",
                            "退出码 %s，看下方日志最后几行" % code)
        else:
            self._set_state("stopped", "已停止", "采集进程正常退出")

    # ---- state / log -----------------------------------------------------
    def _set_state(self, state, text, detail=""):
        self.state = state
        self.dot.itemconfigure(self._dot_id, fill=STATUS_COLORS.get(state, "#B4B2A9"))
        self.lbl_state.configure(text=text)
        self.lbl_detail.configure(text=detail)

    def _set_flash(self, text, ok=None):
        self.lbl_test.configure(
            text=text, foreground="#0F6E56" if ok else ("#A32D2D" if ok is False
                                                        else "#6B7280"))

    def _value_full(self, key):
        val = self.info.get(key, "-")
        return str(val) if val not in ("", None) else "-"

    def _fit_value(self, key):
        """动态值单行显示：超出列宽就省略，完整值放进悬停提示。"""
        lbl = self.val_labels.get(key)
        if lbl is None:
            return
        full = self._value_full(key)
        text = full
        try:
            from tkinter import font as tkfont
            font = tkfont.Font(font=lbl.cget("font") or "TkDefaultFont")
            avail = max(40, lbl.winfo_width() - 2)
            if font.measure(full) > avail:
                while text and font.measure(text + "…") > avail:
                    text = text[:-1]
                text = (text + "…") if text else "…"
        except Exception:  # noqa: BLE001 - 字体不可用时退回原文，不挡刷新
            text = full
        if lbl.cget("text") != text:
            lbl.configure(text=text)

    def _show_tip(self, key, event):
        text = self._value_full(key)
        if not text or text == "-":
            return
        self._hide_tip()
        tip = self.tk.Toplevel(self.root)
        tip.wm_overrideredirect(True)
        try:
            tip.attributes("-topmost", True)
        except Exception:  # noqa: BLE001 - 个别平台没有该属性
            pass
        self.tk.Label(tip, text=text, background="#2C2C2A", foreground="#FFFFFF",
                      font=("Microsoft YaHei UI", 9), justify="left",
                      wraplength=520, padx=8, pady=4).pack()
        tip.geometry("+%d+%d" % (event.x_root + 12, event.y_root + 16))
        self._tip = tip

    def _hide_tip(self):
        tip, self._tip = self._tip, None
        if tip is not None:
            try:
                tip.destroy()
            except Exception:  # noqa: BLE001
                pass

    def _update_detail(self):
        for key in self.val_labels:
            self._fit_value(key)
        if self.state != "connected":
            return
        host, port, _token, _secure = self.current_url()
        self.lbl_detail.configure(
            text="%s:%d · %s · %s · 已确认 %d 条" % (
                host, port, self.info["device"], self.info["app"],
                self.info["acked"]))

    def _log(self, line, tag=None):
        stamp = time.strftime("%H:%M:%S")
        if tag is None:
            m = re.match(r"^\[(\w+)\]", line)
            tag = m.group(1) if m and m.group(1) in STAT_COLOR else "sys"
            low = line.lower()
            if "failed" in low or "error" in low or "disconnected" in low:
                tag = "err"
        self.log.configure(state="normal")
        self.log.insert("end", "%s  %s\n" % (stamp, line), tag)
        self.log.configure(state="disabled")
        if self.var_follow.get():
            self.log.see("end")
        try:
            with open(LOG_PATH, "a", encoding="utf-8") as fh:
                fh.write("%s %s  %s\n" % (time.strftime("%Y-%m-%d"), stamp, line))
        except OSError:
            pass

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def open_data_dir(self):
        """打开 agent 目录，方便把 spool / errors_raw.log / agent.log 拷出去。"""
        try:
            os.startfile(str(HERE))  # noqa: S606 - Windows shell open
        except (AttributeError, OSError) as exc:
            self._log("[sys] 打不开目录 %s：%s" % (HERE, exc))

    def _refresh_local(self):
        """本地占用与磁盘剩余：只提示，不删除任何文件。"""
        total = 0
        for path in HERE.rglob("*"):
            try:
                if path.is_file():
                    total += path.stat().st_size
            except OSError:
                continue
        try:
            free = shutil.disk_usage(str(HERE)).free
        except OSError:
            free = 0
        warn_mb = float(self.cfg.get("local_warn_mb") or 0)
        warn_free = float(self.cfg.get("local_warn_free_mb") or 0) * 1024 * 1024
        over = bool((warn_mb and total >= warn_mb * 1024 * 1024)
                    or (warn_free and free < warn_free))
        text = "本地数据 %.0f MB · 磁盘剩余 %.1f GB" % (
            total / 1048576.0, free / 1073741824.0)
        if over:
            text += " · 已过预警线：请导出后手动删除 spool_*.jsonl / errors_raw.log / agent.log"
        self.lbl_local.configure(text=text,
                                 foreground="#B45309" if over else "#6B7280")
        self.root.after(15000, self._refresh_local)

    def _pump(self):
        try:
            while True:
                item = self.queue.get_nowait()
                if isinstance(item, tuple):
                    if item[0] == "__exit__":
                        self._on_exit(item[1])
                    elif item[0] == "__test__":
                        self._show_test(item[1])
                    elif item[0] == "__ver__":
                        self._on_ver(item[1])
                    continue
                self._log(item)
                self._parse(item)
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(120, self._pump)

    def _refresh_version(self):
        """Compare local code hash with the server's, off the Tk thread.

        The agent self-updates only at process start, so this tells the
        operator whether the next 启动采集 will upgrade (hash mismatch) or
        already runs the latest code."""
        try:
            host, port, token, secure = self.current_url()
        except (TypeError, ValueError):
            return

        def job():
            try:
                local = local_code_hash()
            except Exception:
                local = ""
            srv = server_version(host, port, token, secure) if host else ""
            if not local:
                text = "版本未知"
            elif srv and srv != local:
                text = "本机 v%s · 服务端 v%s（下次启动采集时自动升级）" % (
                    local[:8], srv[:8])
            elif srv:
                text = "v%s · 与服务端一致" % local[:8]
            else:
                text = "v%s" % local[:8]
            if not self._closing:
                self.queue.put(("__ver__", text))

        threading.Thread(target=job, daemon=True).start()

    def _on_ver(self, text):
        if self.lbl_ver is not None:
            self.lbl_ver.config(text=text)
        if not self._closing:
            self.root.after(60000, self._refresh_version)

    def _show_test(self, results):
        lines = []
        for name, ok, detail in results:
            self._log("[sys] %s %s%s" % ("PASS" if ok else "FAIL", name,
                                         ("  " + detail) if detail else ""),
                      tag="sys" if ok else "err")
            lines.append(("✓ " if ok else "✗ ") + name)
        ok_all = all(r[1] for r in results)
        self._set_flash(("连接正常：" if ok_all else "有问题：") + "；".join(lines),
                        ok=ok_all)

    def _show_app(self):
        if self.pkg and self.app_name:
            self.info["app"] = "%s（%s）" % (self.app_name, self.pkg)
        else:
            self.info["app"] = self.pkg or "-"
        self._update_detail()

    def _parse(self, line):
        info = self.info
        if line.startswith("[net] connected to server"):
            self._set_state("connected", "已连接 · 正在采集", "")
            self._update_detail()
        elif line.startswith("[net] disconnected"):
            self._set_state("retrying", "连接断开，正在重连…",
                            "数据会先攒在本地 spool，恢复后自动补传")
        elif line.startswith("[adb] device="):
            m = re.search(r"device=(.+?) state=(\S+)", line)
            if m:
                info["device"] = m.group(1)
                if m.group(2) != "device":
                    self._set_state("error", "设备状态异常",
                                    "%s state=%s" % (m.group(1), m.group(2)))
                self._update_detail()
        elif line.startswith("[adb] device resolution failed"):
            self._set_state("error", "没有可用设备",
                            "没有可用的安卓设备；请插好 USB 线，或把「被测设备」填成 adb devices 里的序列号")
        elif "falling back to a locally attached device" in line:
            self._set_state("retrying", "已跳过连不上的设备地址",
                            line.split("[adb]", 1)[-1].strip()[:120])
        elif line.startswith("[stat]"):
            m = re.search(r"sent=(\d+) acked=(\d+) pending=(\d+) frame=(\S+)", line)
            if m:
                info["sent"] = int(m.group(1))
                info["acked"] = int(m.group(2))
                info["pending"] = int(m.group(3))
                info["frame"] = m.group(4)
                self._update_detail()
        elif line.startswith("[fg] package ->"):
            self.pkg = line.split("->", 1)[1].strip()
            self.app_name = self.labels.get(self.pkg, "")
            self._show_app()
        elif line.startswith("[label] ") and " -> " in line and "cache=" not in line:
            pkg, label = line[len("[label] "):].split(" -> ", 1)
            pkg, label = pkg.strip(), label.strip()
            if label and label != "(unresolved)":
                self.labels[pkg] = label
                if not self.pkg or self.pkg == pkg:
                    self.pkg = pkg
                    self.app_name = label
                    self._show_app()
        elif line.startswith("[ctrl] session="):
            m = re.search(r"session=(\S+)", line)
            if m:
                info["session"] = m.group(1)
                self._update_detail()
        elif line.startswith("[spool] path="):
            m = re.search(r"seq=(\d+)", line)
            if m:
                info["acked"] = int(m.group(1))
                self._update_detail()

    def _on_close(self):
        from tkinter import messagebox
        if self.proc is not None:
            if not messagebox.askyesno("退出", "采集正在运行，确定要停止并退出吗？"):
                return
        self._closing = True
        if self.proc is not None:
            proc, self.proc = self.proc, None
            terminate_tree(proc)
        self.root.destroy()


def headless_check():
    """Import-time + config sanity without opening a window (CI / dev)."""
    cfg = load_config()
    host, port, token, secure = split_server(
        cfg["server"], DEFAULT_PORT, DEFAULT_TOKEN)
    print("config ok: server=%s:%s token=%s device=%s scheme=%s"
          % (host, port, token, cfg.get("device") or "(auto)",
             "wss" if secure else "ws"))
    print("url rebuilt: %s" % build_url(host, port, token, secure))
    print("lan ip: %s" % lan_ip())
    return 0


def main():
    if "--headless-check" in sys.argv:
        return headless_check()
    # One-shot self-update before the window opens (same rule as agent.py:
    # never mid-run, never on mock, guarded against loops by PB_UPDATED).
    try:
        pre_cfg = load_config()
        if not pre_cfg.get("mock", False) and pre_cfg.get("auto_update", True):
            from update import check_and_update, reexec
            if check_and_update(pre_cfg["server"]):
                reexec()
    except Exception:  # noqa: BLE001 - an update problem must not block the GUI
        pass
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001 - non-Windows or old API
        pass
    try:
        import tkinter as tk
    except ImportError:
        msg = ("这个 Python 没有 tkinter，无法打开窗口。\n\n"
               "解决办法一：重装官方 Python，勾选「tcl/tk and IDLE」。\n"
               "解决办法二：改用命令行模式，双击 start_console.bat。")
        print(msg)
        try:
            from ctypes import windll
            windll.user32.MessageBoxW(None, msg, "PerfBox 执行端", 0x10)
        except Exception:  # noqa: BLE001 - best effort notice
            pass
        return 2
    root = tk.Tk()
    app = ExecutorApp(root)
    if "--autostart" in sys.argv:
        root.after(400, app.start)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())

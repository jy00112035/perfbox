"""Minimal RFC 6455 WebSocket helpers, Python standard library only.

Both the local server and the Windows agent use this module, so neither side
needs a pip install. Text frames only, single-frame messages, no extensions.
"""

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import threading
import time
from urllib.parse import urlparse

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

# Default ports follow the scheme like a browser does: wss:// lands on 443 and
# ws:// on 80 unless the URL names a port explicitly.
DEFAULT_PORTS = {"ws": 80, "wss": 443}

OP_TEXT = 0x1
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WSError(Exception):
    pass


def accept_key(key):
    raw = (key + GUID).encode("ascii")
    return base64.b64encode(hashlib.sha1(raw).digest()).decode("ascii")


def client_target(url):
    """ws:// or wss:// url -> (host, port, path, secure).

    An explicit port always wins, so ws://host:8765 keeps its old meaning.
    """
    u = urlparse(url)
    secure = (u.scheme or "").lower() in ("wss", "https")
    return (u.hostname or "",
            u.port or DEFAULT_PORTS["wss" if secure else "ws"],
            (u.path or "/") + (("?" + u.query) if u.query else ""),
            secure)


def http_base(url):
    """The plain-HTTP sibling of a websocket server url.

    ws://host:8765/ws?... -> http://host:8765, wss://host/ws?... -> https://host
    (the scheme's default port is left out, exactly as the agent would type it).
    """
    host, port, _path, secure = client_target(url)
    if not host:
        return ""
    default = DEFAULT_PORTS["wss" if secure else "ws"]
    return "%s://%s%s" % ("https" if secure else "http", host,
                          "" if port == default else ":%d" % port)


def _tls_context():
    """System CA store with hostname checking: verification is never disabled."""
    return ssl.create_default_context()


def read_exact(reader, n):
    parts = []
    left = n
    while left:
        chunk = reader.read(left)
        if not chunk:
            raise WSError("connection closed")
        parts.append(chunk)
        left -= len(chunk)
    return b"".join(parts)


def read_frame(reader):
    """Read one frame from a buffered binary reader. Returns (opcode, payload)."""
    head = read_exact(reader, 2)
    b1, b2 = head[0], head[1]
    fin = bool(b1 & 0x80)
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack(">H", read_exact(reader, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", read_exact(reader, 8))[0]
    mask = read_exact(reader, 4) if masked else None
    payload = read_exact(reader, length) if length else b""
    if mask:
        payload = bytes(c ^ mask[i & 3] for i, c in enumerate(payload))
    if not fin:
        raise WSError("fragmented frames are not supported")
    return opcode, payload


def build_frame(opcode, payload, mask=False):
    """Build one unfragmented frame. Clients must mask their payloads."""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    head = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        head.append((0x80 if mask else 0) | n)
    elif n < 65536:
        head.append((0x80 if mask else 0) | 126)
        head += struct.pack(">H", n)
    else:
        head.append((0x80 if mask else 0) | 127)
        head += struct.pack(">Q", n)
    if mask:
        key = os.urandom(4)
        head += key
        payload = bytes(c ^ key[i & 3] for i, c in enumerate(payload))
    return bytes(head) + payload


class WSConnection:
    """Wraps an upgraded socket. Server connections do not mask, clients do."""

    def __init__(self, sock, reader, mask=False):
        self.sock = sock
        self.reader = reader
        self.mask = mask
        self.lock = threading.Lock()
        self.alive = True
        self.last_rx = time.time()  # updated on every frame, for heartbeat

    def _send(self, opcode, payload):
        frame = build_frame(opcode, payload, mask=self.mask)
        try:
            with self.lock:
                self.sock.sendall(frame)
            return True
        except OSError:
            self.alive = False
            return False

    def send_json(self, obj):
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
        return self._send(OP_TEXT, data)

    def send_pong(self, payload=b""):
        self._send(OP_PONG, payload)

    def send_ping(self, payload=b""):
        self._send(OP_PING, payload)

    def recv_loop(self, on_message):
        """Block until the peer closes. on_message receives a decoded dict."""
        try:
            while self.alive:
                opcode, payload = read_frame(self.reader)
                self.last_rx = time.time()
                if opcode == OP_TEXT:
                    try:
                        msg = json.loads(payload.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        continue
                    on_message(msg)
                elif opcode == OP_PING:
                    self.send_pong(payload)
                elif opcode == OP_PONG:
                    continue
                elif opcode == OP_CLOSE:
                    break
        except (WSError, OSError, ValueError):
            pass
        finally:
            self.alive = False

    def close(self):
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class WSClient:
    """Client used by the agent (and by the selftest viewer). Reconnects forever."""

    def __init__(self, url, on_message=None, on_open=None, on_close=None, timeout=5):
        self.url = url
        self.on_message = on_message
        self.on_open = on_open
        self.on_close = on_close
        self.timeout = timeout
        self.conn = None
        self.sock = None
        self.reader = None
        self.last_error = ""
        self._stop = threading.Event()
        self.ping_interval = 15.0
        self.ping_timeout = 45.0
        self._hb_stop = None

    def _connect(self):
        host, port, path, secure = client_target(self.url)
        if not host:
            raise WSError("no host in %s" % self.url)
        # The handshake below must not hang: keep the connect timeout until the
        # TLS handshake (when any) is done, then block on recv like before.
        self.sock = socket.create_connection((host, port), timeout=self.timeout)
        if secure:
            self.sock = _tls_context().wrap_socket(self.sock, server_hostname=host)
        self.sock.settimeout(None)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = host if port == DEFAULT_PORTS["wss" if secure else "ws"] \
            else "%s:%d" % (host, port)
        request = (
            "GET %s HTTP/1.1\r\n"
            "Host: %s\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Key: %s\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        ) % (path, host_header, key)
        self.sock.sendall(request.encode("ascii"))
        self.reader = self.sock.makefile("rb")
        status = self.reader.readline().decode("latin1").strip()
        if " 101 " not in " " + status + " ":
            raise WSError("handshake failed: %s" % status)
        headers = {}
        while True:
            line = self.reader.readline().decode("latin1")
            if line in ("\r\n", "\n", ""):
                break
            name, _, value = line.partition(":")
            headers[name.lower().strip()] = value.strip()
        expected = accept_key(key)
        if headers.get("sec-websocket-accept", expected) != expected:
            raise WSError("bad Sec-WebSocket-Accept")
        self.conn = WSConnection(self.sock, self.reader, mask=True)

    def _cleanup(self):
        if self.conn:
            self.conn.close()
        self.conn = None
        if self.reader:
            try:
                self.reader.close()
            except OSError:
                pass
        self.reader = None
        self.sock = None

    def send_json(self, obj):
        if not self.conn or not self.conn.alive:
            return False
        return self.conn.send_json(obj)

    def is_connected(self):
        return bool(self.conn and self.conn.alive)

    def _dispatch(self, msg):
        if self.on_message:
            self.on_message(self, msg)

    def _start_heartbeat(self):
        """Ping the peer regularly and force a reconnect when it goes silent.

        Without this a half-open TCP connection (Wi-Fi drop, box power-off)
        only surfaces when the OS notices, which can take minutes.
        """
        stop = threading.Event()
        self._hb_stop = stop
        conn = self.conn

        def beat():
            while not stop.wait(self.ping_interval):
                if not conn.alive:
                    return
                if time.time() - conn.last_rx > self.ping_timeout:
                    conn.close()
                    return
                conn.send_ping()

        threading.Thread(target=beat, daemon=True).start()

    def run(self, retry=2.0):
        while not self._stop.is_set():
            try:
                self._connect()
                self.last_error = ""
                if self.on_open:
                    self.on_open(self)
                self._start_heartbeat()
                self.conn.recv_loop(self._dispatch)
            except (WSError, OSError) as exc:
                self.last_error = str(exc)
            finally:
                if self._hb_stop:
                    self._hb_stop.set()
                    self._hb_stop = None
                if self.on_close:
                    self.on_close(self)
                self._cleanup()
            if self._stop.wait(retry):
                break

    def stop(self):
        self._stop.set()
        self._cleanup()

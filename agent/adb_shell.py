"""Long-lived interactive adb shell sessions.

Each probe owns one session so a slow command (dumpsys meminfo can take 1-2s)
never blocks the fast FPS / CPU probes. A background reader thread pushes lines
into a queue; run() writes the command plus a unique sentinel and collects
lines until that sentinel comes back. Using select() on a pipe is not possible
on Windows, hence the queue-based reader.
"""

import queue
import subprocess
import threading
import time
import uuid


class AdbShellError(Exception):
    pass


class AdbShell:
    def __init__(self, adb, serial, name="probe"):
        self.adb = adb
        self.serial = serial
        self.name = name
        self.ok = True
        self.q = queue.Queue()
        self.lock = threading.Lock()
        self.proc = subprocess.Popen(
            [adb, "-s", serial, "shell"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        try:
            for raw in iter(self.proc.stdout.readline, b""):
                self.q.put(raw.decode("utf-8", "replace").rstrip("\r\n"))
        except (OSError, ValueError):
            pass
        finally:
            self.q.put(None)

    def run(self, command, timeout=6.0):
        """Send a command, return its output lines, or raise AdbShellError."""
        token = "__PB_%s__" % uuid.uuid4().hex[:10]
        with self.lock:
            if not self.ok or self.proc.poll() is not None:
                raise AdbShellError("adb shell is closed")
            try:
                self.proc.stdin.write(("\n" + command + "\necho " + token + "\n").encode("utf-8"))
                self.proc.stdin.flush()
            except (OSError, ValueError):
                self.ok = False
                raise AdbShellError("cannot write to adb shell")
            out = []
            deadline = time.monotonic() + timeout
            while True:
                remain = deadline - time.monotonic()
                if remain <= 0:
                    # The pending reply would poison the next call, so this
                    # session must be discarded and rebuilt by the probe.
                    self.ok = False
                    raise AdbShellError("timeout: %s" % command[:70])
                try:
                    line = self.q.get(timeout=min(remain, 0.5))
                except queue.Empty:
                    continue
                if line is None:
                    self.ok = False
                    raise AdbShellError("adb shell EOF")
                if line.strip() == token:
                    return out
                out.append(line)

    def close(self):
        self.ok = False
        try:
            self.proc.kill()
        except OSError:
            pass

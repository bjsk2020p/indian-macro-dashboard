"""Drive the shipped dashboard in headless Edge/Chrome over the DevTools protocol (stdlib only).

Every request the page makes is paused by the DevTools Fetch domain and answered by a Python
router, so tests never touch the network: the page, its snapshot and the /api responses come
from fixtures, CDN libraries are replaced by a recording stub (or refused), and anything else
fails. A router can also hold a request and release it later, to deliver responses out of
order. A fixed clock is installed before the page's scripts run.

Used by tests/test_refresh_flow.py. Skipped there when no Chromium-based browser is installed.
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE_PATH = os.path.join(ROOT, "india_macro_dashboard_v5.html")

# Records what the page hands to Chart.js: window.__charts[canvasId] = {type, labels, datasets}.
CHART_STUB = b"""
window.__charts = {};
window.Chart = class {
  constructor(ctx, cfg) {
    this.canvas = ctx && ctx.canvas ? ctx.canvas : ctx;
    this.config = cfg; this.data = cfg.data; this.options = cfg.options || {};
    window.__charts[this.canvas.id] = this;
  }
  destroy() { if (window.__charts[this.canvas.id] === this) delete window.__charts[this.canvas.id]; }
  update() {}
};
"""


def clock_script(iso: str) -> str:
    """Freeze 'now' at iso (time still advances from there) before any page script runs."""
    return """(() => {
  const Real = Date, offset = Real.parse(%s) - Real.now();
  class FixedDate extends Real {
    constructor(...a) { if (a.length) super(...a); else super(Real.now() + offset); }
    static now() { return Real.now() + offset; }
  }
  window.Date = FixedDate;
})();""" % json.dumps(iso)


def find_browser() -> str | None:
    names = ("msedge", "chrome", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
    cands = [os.environ.get("DASHBOARD_TEST_BROWSER")] + [shutil.which(n) for n in names] + [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    return next((c for c in cands if c and os.path.isfile(c)), None)


class CDPError(Exception):
    pass


class _WebSocket:
    """Just enough RFC 6455 for one DevTools connection (text frames, client masking)."""

    def __init__(self, url: str, timeout: float = 30):
        u = urllib.parse.urlparse(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise CDPError("DevTools closed the connection during the handshake")
            head += chunk
        head, self.buf = head.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise CDPError("DevTools refused the WebSocket: " + head.split(b"\r\n", 1)[0].decode(errors="replace"))

    def send(self, text: str) -> None:
        data = text.encode()
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n)
                                 if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
        mask = os.urandom(4)
        keystream = (mask * (n // 4 + 1))[:n]
        masked = (int.from_bytes(data, "big") ^ int.from_bytes(keystream, "big")).to_bytes(n, "big") if n else b""
        self.sock.sendall(head + mask + masked)

    def _exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self.buf)))
            if not chunk:
                raise CDPError("DevTools connection closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self, timeout: float) -> str | None:
        """One complete text message, or None if nothing arrived within timeout."""
        self.sock.settimeout(max(timeout, 0.001))
        parts = []
        while True:
            try:
                b0, b1 = self._exact(2)
            except socket.timeout:
                if parts:          # mid-message: finish reading it
                    self.sock.settimeout(30)
                    continue
                return None
            self.sock.settimeout(30)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._exact(8))[0]
            payload = self._exact(n)
            op = b0 & 0x0F
            if op == 9:                                   # ping -> pong
                self.sock.sendall(bytes([0x8A, 0x80 | len(payload)]) + b"\x00\x00\x00\x00" + payload)  # zero mask
                continue
            if op == 8:
                raise CDPError("DevTools sent close")
            parts.append(payload)
            if b0 & 0x80:
                return b"".join(parts).decode("utf-8")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class Response:
    def __init__(self, body: bytes | str = b"", status: int = 200, ctype: str = "text/plain; charset=utf-8"):
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.status, self.ctype = status, ctype


HOLD = object()       # router result: keep the request paused until release()
CONTINUE = object()   # router result: let the request go to the network (only for 127.0.0.1 servers)


class Browser:
    """One headless browser with one page. router(request) -> Response | HOLD | CONTINUE | None (fail)."""

    def __init__(self, router, now_iso: str):
        exe = find_browser()
        if not exe:
            raise CDPError("no Chromium-based browser found")
        self.router, self.held, self._id = router, {}, 0
        self.requests: list[tuple[str, str]] = []      # (method, url) of every request the page made
        self.profile = tempfile.mkdtemp(prefix="dash-cdp-")
        self.proc = subprocess.Popen(
            [exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
             "--disable-extensions", "--disable-background-networking", "--disable-sync",
             "--disable-component-update", "--mute-audio", "--window-size=1280,2400",
             f"--user-data-dir={self.profile}", "--remote-debugging-port=0", "about:blank"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = os.path.join(self.profile, "DevToolsActivePort")

        def port_info():
            try:
                with open(port_file) as f:
                    return f.read().split()
            except OSError:
                return []
        deadline = time.time() + 30
        while len(port_info()) < 2:
            if time.time() > deadline or self.proc.poll() is not None:
                self.close()
                raise CDPError("browser did not open a DevTools port")
            time.sleep(0.1)
        port, path = port_info()[:2]
        self.ws = _WebSocket(f"ws://127.0.0.1:{port}{path}")
        self.session = None
        target = self.call("Target.createTarget", {"url": "about:blank"}, session=False)["targetId"]
        self.session = self.call("Target.attachToTarget", {"targetId": target, "flatten": True}, session=False)["sessionId"]
        for m in ("Page.enable", "Runtime.enable"):
            self.call(m)
        self.call("Fetch.enable", {"patterns": [{"urlPattern": "*", "requestStage": "Request"}]})
        self.call("Page.addScriptToEvaluateOnNewDocument", {"source": clock_script(now_iso)})
        self.console: list[str] = []

    # ── protocol ──
    def _send(self, method: str, params: dict | None = None, session: bool = True) -> int:
        self._id += 1
        msg = {"id": self._id, "method": method, "params": params or {}}
        if session and self.session:
            msg["sessionId"] = self.session
        self.ws.send(json.dumps(msg))
        return self._id

    def call(self, method: str, params: dict | None = None, session: bool = True, timeout: float = 30):
        want = self._send(method, params, session)
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise CDPError(f"{method}: no reply in {timeout}s")
            raw = self.ws.recv(left)
            if raw is None:
                continue
            msg = json.loads(raw)
            if msg.get("id") == want:
                if "error" in msg:
                    raise CDPError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            self._event(msg)

    def pump(self, seconds: float = 0.05) -> None:
        deadline = time.time() + seconds
        while True:
            left = deadline - time.time()
            if left <= 0:
                return
            raw = self.ws.recv(left)
            if raw is not None:
                self._event(json.loads(raw))

    def _event(self, msg: dict) -> None:
        method = msg.get("method")
        if method == "Runtime.consoleAPICalled":
            args = msg["params"].get("args", [])
            self.console.append(" ".join(str(a.get("value", a.get("description", ""))) for a in args))
        elif method == "Runtime.exceptionThrown":
            self.console.append("EXCEPTION " + json.dumps(msg["params"].get("exceptionDetails", {}))[:500])
        elif method == "Fetch.requestPaused":
            p = msg["params"]
            req = p["request"]
            self.requests.append((req["method"], req["url"]))
            out = self.router(req)
            if out is HOLD:
                self.held.setdefault(req["method"] + " " + urllib.parse.urlparse(req["url"]).path, []).append(p["requestId"])
            elif out is CONTINUE:
                self._send("Fetch.continueRequest", {"requestId": p["requestId"]})
            else:
                self._answer(p["requestId"], out)

    def _answer(self, request_id: str, out) -> None:
        if out is None:
            self._send("Fetch.failRequest", {"requestId": request_id, "errorReason": "ConnectionRefused"})
            return
        self._send("Fetch.fulfillRequest", {
            "requestId": request_id, "responseCode": out.status,
            "responseHeaders": [{"name": "Content-Type", "value": out.ctype}, {"name": "Cache-Control", "value": "no-store"}],
            "body": base64.b64encode(out.body).decode()})

    def release(self, key: str, response: Response | None) -> None:
        """Answer the oldest held request whose 'METHOD /path' is key."""
        self._answer(self.held[key].pop(0), response)

    def held_count(self, key: str) -> int:
        return len(self.held.get(key, []))

    # ── page helpers ──
    def evaluate(self, expression: str, timeout: float = 30):
        r = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True}, timeout=timeout)
        if "exceptionDetails" in r:
            raise CDPError("page exception: " + json.dumps(r["exceptionDetails"])[:800])
        return r.get("result", {}).get("value")

    def wait_for(self, expression: str, timeout: float = 20, what: str = ""):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = self.evaluate(expression)
            if last:
                return last
            self.pump(0.1)
        raise AssertionError(f"timed out waiting for {what or expression!r} (last={last!r}); console={self.console[-8:]}")

    def wait_held(self, key: str, count: int = 1, timeout: float = 20) -> None:
        deadline = time.time() + timeout
        while self.held_count(key) < count:
            if time.time() > deadline:
                raise AssertionError(f"request {key} was not made (made: {self.requests[-10:]})")
            self.pump(0.1)

    def goto(self, url: str) -> None:
        self.call("Page.navigate", {"url": url})
        self.wait_for("document.readyState === 'complete'", what="page load")

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass
        if getattr(self, "proc", None) and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self.profile, ignore_errors=True)


def page_bytes() -> bytes:
    with open(PAGE_PATH, "rb") as f:
        return f.read()


def snapshot_js(snapshot: dict) -> bytes:
    return ("// fixture\nwindow.MACRO_SNAPSHOT = " + json.dumps(snapshot) + ";\n").encode()

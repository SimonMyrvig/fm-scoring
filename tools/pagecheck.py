"""Headless-Chrome check of the built pages: open each in Chrome and fail on any uncaught JS error, console.error, unhandled rejection or failed
resource load.

    python tools/pagecheck.py [--dir out/<save>] [--shots DIR] [--pages squad,plan,...] [--settle SECONDS]

Default dir: score.out_root() / the active save. One line per page; exit code 1 when any page has an error (or Chrome can't be run).
How: Chrome is started headless with a throwaway profile and --remote-debugging-port, and driven over the DevTools protocol with a tiny
WebSocket client written here (stdlib only). The error events are enabled before the page is navigated, so nothing is missed; after the load
event the page gets --settle seconds (default 3) for timers and lazy rendering. Chrome's stdout / stderr are unusable on Windows (the launcher
process exits at once), which is why this isn't `chrome --dump-dom`. Runs on Windows, macOS and Linux; $CHROME overrides the browser path.
"""
import argparse
import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

PAGES = ["squad", "plan", "tactics", "signings", "players", "finance", "staff", "charts"]


def find_chrome():
    cands = [os.environ.get("CHROME")]
    if sys.platform == "win32":
        for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            if os.environ.get(env):
                cands.append(str(Path(os.environ[env]) / "Google/Chrome/Application/chrome.exe"))
        cands += ["C:/Program Files/Google/Chrome/Application/chrome.exe", "C:/Program Files (x86)/Google/Chrome/Application/chrome.exe"]
    elif sys.platform == "darwin":
        cands += ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium"]
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        cands.append(shutil.which(name))
    for c in cands:
        if c and Path(c).is_file():
            return c
    return None


class WebSocket:
    """Just enough of RFC 6455 for the DevTools protocol: text messages, masked client frames, fragments, ping."""

    def __init__(self, url):
        assert url.startswith("ws://"), url
        host, _, path = url[5:].partition("/")
        h, _, port = host.partition(":")
        self.sock = socket.create_connection((h, int(port)), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET /{path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("websocket handshake failed")
            buf += chunk
        head, _, self.buf = buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0]:
            raise ConnectionError(head.decode(errors="replace"))

    def send(self, text):
        data = text.encode()
        n = len(data)
        hdr = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n) if n < 65536 else bytes([0x80 | 127]) + struct.pack(">Q", n))
        mask = os.urandom(4)
        self.sock.sendall(hdr + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _read(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("websocket closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def recv(self, timeout):
        """The next text message, or None after `timeout` seconds with nothing."""
        self.sock.settimeout(timeout)
        msg = b""
        try:
            while True:
                b0, b1 = self._read(2)
                n = b1 & 0x7F
                if n == 126:
                    n = struct.unpack(">H", self._read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self._read(8))[0]
                payload = self._read(n)
                op = b0 & 0x0F
                if op == 9:  # ping: pong back
                    self.sock.sendall(bytes([0x8A, 0x80]) + os.urandom(4))
                elif op == 8:
                    raise ConnectionError("websocket closed by Chrome")
                else:
                    msg += payload
                    if b0 & 0x80:
                        return msg.decode("utf-8", "replace")
                self.sock.settimeout(30)
        except (socket.timeout, TimeoutError):
            return None

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class Chrome:
    def __init__(self, exe):
        self.prof = tempfile.mkdtemp(prefix="pagecheck-")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.proc = subprocess.Popen([exe, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--allow-file-access-from-files",
                                      "--hide-scrollbars", f"--remote-debugging-port={self.port}", f"--user-data-dir={self.prof}", "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.browser_ws = None
        for _ in range(100):
            try:
                self.browser_ws = json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/version", timeout=2))["webSocketDebuggerUrl"]
                break
            except Exception:
                time.sleep(0.2)
        if not self.browser_ws:
            self.close()
            raise RuntimeError("Chrome did not start")
        pages = [t for t in json.load(urllib.request.urlopen(f"http://127.0.0.1:{self.port}/json/list")) if t.get("type") == "page"]
        self.ws = WebSocket(pages[0]["webSocketDebuggerUrl"])
        self.n = 0
        for m in ("Page.enable", "Runtime.enable", "Log.enable", "Network.enable"):
            self.call(m)
        self.call("Emulation.setDeviceMetricsOverride", width=1600, height=1000, deviceScaleFactor=1, mobile=False)

    def call(self, method, **params):
        self.n += 1
        mid = self.n
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            m = self.ws.recv(60)
            if m is None:
                raise TimeoutError(method)
            d = json.loads(m)
            if d.get("id") == mid:
                if "error" in d:
                    raise RuntimeError(f"{method}: {d['error']}")
                return d.get("result", {})

    def visit(self, url, settle=3.0, shot=None):
        """Open url; the list of errors seen from navigation to `settle` seconds after the load event."""
        errors, loaded, deadline = [], False, time.time() + 90
        self.call("Page.navigate", url="about:blank")  # a clean slate
        self.call("Page.navigate", url=url)
        end = None
        while time.time() < (end or deadline):
            m = self.ws.recv(0.5)
            if m is None:
                continue
            d = json.loads(m)
            ev, p = d.get("method"), d.get("params", {})
            if ev == "Page.loadEventFired" and not loaded and p is not None:
                loaded, end = True, time.time() + settle
            elif ev == "Runtime.exceptionThrown":
                x = p["exceptionDetails"]
                desc = (x.get("exception") or {}).get("description") or x.get("text", "")
                errors.append(f"uncaught: {desc.splitlines()[0] if desc else '?'} (line {x.get('lineNumber', 0) + 1}:{x.get('columnNumber', 0)})")
            elif ev == "Runtime.consoleAPICalled" and p.get("type") == "error":
                errors.append("console.error: " + " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args", [])))
            elif ev == "Log.entryAdded" and p["entry"].get("level") == "error":
                e = p["entry"]
                errors.append(f"{e.get('source', 'log')}: {e.get('text', '')} {e.get('url', '')}".strip())
        if not loaded:
            errors.append("the page did not finish loading in 90 s")
        if shot:
            Path(shot).parent.mkdir(parents=True, exist_ok=True)
            Path(shot).write_bytes(base64.b64decode(self.call("Page.captureScreenshot", format="png")["data"]))
        return errors

    def close(self):
        try:
            if self.browser_ws:
                w = WebSocket(self.browser_ws)
                w.send(json.dumps({"id": 1, "method": "Browser.close"}))
                w.recv(3)
                w.close()
        except Exception:
            pass
        try:
            self.ws.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
        for _ in range(10):  # Chrome keeps the profile files open for a moment after it exits
            try:
                shutil.rmtree(self.prof)
                break
            except OSError:
                time.sleep(0.5)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--dir", help="folder with the built pages (default: the active save's folder under the out root)")
    ap.add_argument("--shots", help="write a 1600x1000 screenshot of each page here")
    ap.add_argument("--pages", help="comma list (default: " + ",".join(PAGES) + ")")
    ap.add_argument("--settle", type=float, default=3.0, help="seconds to keep listening after the load event (default 3)")
    a = ap.parse_args(argv)
    if a.dir:
        d = Path(a.dir)
    else:
        import score
        d = score.out_root() / score.load_config()["active_save"]
    exe = find_chrome()
    if not exe:
        print("Chrome not found (set $CHROME to its path)")
        return 1
    pages = a.pages.split(",") if a.pages else PAGES
    bad = 0
    chrome = Chrome(exe)
    try:
        for p in pages:
            f = (d / f"{p}.html").resolve()
            if not f.is_file():
                print(f"{p:9} MISSING {f}")
                bad += 1
                continue
            errors = chrome.visit(f.as_uri(), a.settle, str(Path(a.shots) / f"{p}.png") if a.shots else None)
            if errors:
                bad += 1
                print(f"{p:9} {len(errors)} ERROR(S)")
                for e in errors[:8]:
                    print("          " + e)
            else:
                print(f"{p:9} OK")
    finally:
        chrome.close()
    print("FAILED" if bad else "all OK")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""
Headless Google Chrome CDP E2E Browser & Viewport Verification for DhanyaQuant UP.

Uses 100% Python 3.9+ standard library (`--headless=new --remote-debugging-pipe` over FDs 3/4)
against an isolated ephemeral ThreadingHTTPServer + temporary SQLite database.

Usage:
  python3 scripts/e2e_browser_check.py
  python3 scripts/e2e_browser_check.py --strict-v2
  python3 scripts/e2e_browser_check.py --require-chrome --strict-v2
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import errno
import http.client
import json
import os
import re
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
from http.server import ThreadingHTTPServer
from typing import Any, Callable, Dict, List, Optional, Tuple
from unittest import mock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import backend.database as db_mod
import backend.server as srv_mod
from backend.database import rebuild_database
from backend.server import BasmatiRequestHandler


def find_chrome_binary() -> Optional[str]:
    candidates = [
        os.environ.get("CHROME_BIN", ""),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        shutil.which("google-chrome") or "",
        shutil.which("chromium") or "",
        shutil.which("chromium-browser") or "",
    ]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


class _FakeHTTPResponse:
    def __init__(self, body: bytes, status: int = 200, headers: Optional[Dict[str, str]] = None) -> None:
        self._body = body
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self, amt: Optional[int] = None) -> bytes:
        return self._body if amt is None else self._body[:amt]

    def getheader(self, name: str, default: Optional[str] = None) -> Optional[str]:
        return self.headers.get(name, default)

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _mock_urlopen(url_or_req: Any, *args: Any, **kwargs: Any) -> _FakeHTTPResponse:
    url = url_or_req.full_url if hasattr(url_or_req, "full_url") else str(url_or_req)
    ist_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
    d0 = ist_today.isoformat()
    d0_slash = ist_today.strftime("%d/%m/%Y")
    noon_utc_ts = int(dt.datetime(ist_today.year, ist_today.month, ist_today.day, 12, 0, tzinfo=dt.timezone.utc).timestamp())
    if "open-meteo.com" in url:
        return _FakeHTTPResponse(
            json.dumps({
                "current": {"relative_humidity_2m": 58},
                "daily": {
                    "time": [d0],
                    "temperature_2m_max": [25.6],
                    "temperature_2m_min": [12.1],
                    "precipitation_sum": [0.0],
                },
            }).encode("utf-8")
        )
    if "open.er-api.com" in url or "frankfurter" in url:
        return _FakeHTTPResponse(
            json.dumps({
                "result": "success",
                "base": "USD",
                "date": d0,
                "time_last_update_unix": noon_utc_ts,
                "rates": {"INR": 93.15},
            }).encode("utf-8")
        )
    if "sntcgroup.com" in url:
        return _FakeHTTPResponse(b"<html><body>1718 Golden Sella &#8377; 9580 - 9760</body></html>", headers={"Content-Type": "text/html"})
    if "commodityonline.com" in url:
        html = (
            "<html><body><table>"
            f"<tr><td>Khair</td><td>Paddy(Dhan)(Basmati)</td><td>1718</td><td>{d0_slash}</td><td>4600</td><td>4780</td><td>4710</td></tr>"
            "</table></body></html>"
        )
        return _FakeHTTPResponse(html.encode("utf-8"), headers={"Content-Type": "text/html"})
    if "data.gov.in" in url:
        return _FakeHTTPResponse(json.dumps({"records": []}).encode("utf-8"))
    raise urllib.error.URLError(f"Blocked external test URL: {url}")


class _SocketPairServerShim:
    server_address = ("127.0.0.1", 0)
    server_name = "127.0.0.1"
    server_port = 0


def serve_in_process_http(
    method: str,
    path_and_query: str,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
    timeout: float = 25.0,
) -> Tuple[int, List[Tuple[str, str]], bytes]:
    client_sock, server_sock = socket.socketpair()
    client_sock.settimeout(timeout)
    server_sock.settimeout(timeout)
    hdrs = {k: v for k, v in (headers or {}).items() if k.lower() != "connection"}
    if body is not None:
        hdrs["Content-Length"] = str(len(body))
    lines = [f"{method} {path_and_query} HTTP/1.1", "Host: 127.0.0.1", "Connection: close"]
    for k, v in hdrs.items():
        lines.append(f"{k}: {v}")
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + (body or b"")

    def _run_one() -> None:
        try:
            BasmatiRequestHandler(server_sock, ("127.0.0.1", 0), _SocketPairServerShim())
        finally:
            try:
                server_sock.close()
            except Exception:
                pass

    t = threading.Thread(target=_run_one, daemon=True)
    t.start()
    try:
        client_sock.sendall(raw_req)
        resp = http.client.HTTPResponse(client_sock)
        resp.begin()
        raw_body = resp.read()
        return resp.status, resp.getheaders(), raw_body
    finally:
        client_sock.close()
        t.join(timeout=timeout)


class ChromeCDPClient:
    """Thread-safe pure-Python stdlib Chrome DevTools Protocol client over --remote-debugging-pipe."""

    def __init__(self, chrome_bin: str, user_data_dir: str) -> None:
        self.chrome_bin = chrome_bin
        self.user_data_dir = user_data_dir
        self._proc: Optional[subprocess.Popen] = None
        self._p_write: Optional[int] = None
        self._p_read: Optional[int] = None
        self._write_lock = threading.Lock()
        self._cond = threading.Condition()
        self._next_id = 1
        self._buf = bytearray()
        self._pending: Dict[int, Dict[str, Any]] = {}
        self._reader_thread: Optional[threading.Thread] = None
        self._closed = False
        self.console_errors: List[str] = []
        self.exceptions: List[str] = []
        self.http_errors: List[str] = []
        self.loading_failures: List[str] = []
        self._fetch_handler: Optional[Callable[[str, Dict[str, Any]], None]] = None
        self.session_id: Optional[str] = None

    def start(self) -> None:
        c_read, p_write = os.pipe()
        p_read, c_write = os.pipe()

        def _preexec() -> None:
            tmp_r = os.dup(c_read)
            tmp_w = os.dup(c_write)
            os.dup2(tmp_r, 3)
            os.dup2(tmp_w, 4)
            os.set_inheritable(3, True)
            os.set_inheritable(4, True)
            for fd in (tmp_r, tmp_w, c_read, c_write, p_write, p_read):
                if fd not in (3, 4):
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        cmd = [
            self.chrome_bin,
            "--headless=new",
            "--disable-gpu",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--remote-debugging-pipe",
            f"--user-data-dir={self.user_data_dir}",
            "about:blank",
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=False,
            preexec_fn=_preexec,
        )
        os.close(c_read)
        os.close(c_write)
        self._p_write = p_write
        self._p_read = p_read
        self._closed = False
        self._reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._reader_thread.start()

    def close(self) -> None:
        self._closed = True
        with self._cond:
            self._cond.notify_all()
        for fd in (self._p_write, self._p_read):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        self._p_write = None
        self._p_read = None
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def set_fetch_handler(self, fn: Optional[Callable[[str, Dict[str, Any]], None]]) -> None:
        self._fetch_handler = fn

    def _send_raw(self, obj: Dict[str, Any]) -> None:
        assert self._p_write is not None
        data = (json.dumps(obj) + "\0").encode("utf-8")
        with self._write_lock:
            view = memoryview(data)
            while view:
                written = os.write(self._p_write, view)
                view = view[written:]

    def _reader_loop(self) -> None:
        while not self._closed and self._p_read is not None:
            try:
                rlist, _, _ = select.select([self._p_read], [], [], 0.1)
            except (OSError, ValueError):
                break
            if not rlist:
                continue
            try:
                chunk = os.read(self._p_read, 65536)
            except OSError:
                break
            if not chunk:
                break
            self._buf.extend(chunk)
            while True:
                nul = self._buf.find(b"\0")
                if nul == -1:
                    break
                raw = bytes(self._buf[:nul])
                del self._buf[: nul + 1]
                try:
                    msg = json.loads(raw.decode("utf-8"))
                except Exception:
                    continue
                if "id" in msg:
                    with self._cond:
                        self._pending[msg["id"]] = msg
                        self._cond.notify_all()
                elif "method" in msg:
                    self._handle_event(msg)
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def _handle_event(self, msg: Dict[str, Any]) -> None:
        method = msg.get("method", "")
        params = msg.get("params", {})
        sid = msg.get("sessionId", "")
        if method == "Runtime.consoleAPICalled" and params.get("type") == "error":
            args = [str(a.get("value", a.get("description", ""))) for a in params.get("args", [])]
            self.console_errors.append(" ".join(args))
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails", {})
            txt = details.get("text", "")
            desc = (details.get("exception") or {}).get("description", "")
            self.exceptions.append(f"{txt}: {desc}".strip(": "))
        elif method == "Network.responseReceived":
            resp = params.get("response", {})
            st = int(resp.get("status", 0))
            if st >= 400:
                self.http_errors.append(f"{st} {resp.get('url', '')}")
        elif method == "Network.loadingFailed":
            if not params.get("canceled"):
                self.loading_failures.append(f"{params.get('errorText', 'load failed')} ({params.get('type', '')})")
        elif method == "Fetch.requestPaused" and self._fetch_handler is not None:
            threading.Thread(target=self._fetch_handler, args=(sid, params), daemon=True).start()

    def call(self, method: str, params: Optional[Dict[str, Any]] = None, session_id: Optional[str] = None, timeout: float = 25.0) -> Dict[str, Any]:
        with self._cond:
            msg_id = self._next_id
            self._next_id += 1
        payload: Dict[str, Any] = {"id": msg_id, "method": method}
        if params is not None:
            payload["params"] = params
        if session_id is not None:
            payload["sessionId"] = session_id
        self._send_raw(payload)

        deadline = time.monotonic() + timeout
        with self._cond:
            while msg_id not in self._pending:
                if self._closed:
                    raise EOFError(f"CDP closed while waiting for {method}")
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"Timed out waiting for CDP {method}")
                self._cond.wait(timeout=rem)
            resp = self._pending.pop(msg_id)
        if "error" in resp:
            raise RuntimeError(f"CDP error on {method}: {resp['error']}")
        return resp.get("result", {})

    def pump(self, duration: float = 0.2) -> None:
        time.sleep(duration)

    def eval_js(self, expr: str, await_promise: bool = False) -> Any:
        assert self.session_id is not None
        res = self.call(
            "Runtime.evaluate",
            {
                "expression": expr,
                "returnByValue": True,
                "awaitPromise": await_promise,
            },
            session_id=self.session_id,
        )
        if "exceptionDetails" in res:
            raise RuntimeError(f"JS exception: {res['exceptionDetails']}")
        return (res.get("result") or {}).get("value")

    def wait_for_js(self, predicate_js: str, timeout: float = 20.0, desc: str = "condition") -> Any:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            val = self.eval_js(predicate_js)
            if val:
                return val
            self.pump(0.1)
        raise TimeoutError(
            f"Timed out waiting for JS {desc} "
            f"(console_errors={self.console_errors}, exceptions={self.exceptions}, "
            f"http_errors={self.http_errors}, loading_failures={self.loading_failures})"
        )


def run_browser_checks(strict_v2: bool, force_fetch_bridge: bool) -> int:
    chrome_bin = find_chrome_binary()
    if not chrome_bin:
        print("[SKIP] Google Chrome / Chromium binary not found. Set CHROME_BIN or install Chrome.")
        return 0

    with tempfile.TemporaryDirectory(prefix="paddy_e2e_browser_") as tmpdir:
        tmp_db = os.path.join(tmpdir, "browser_e2e.db")
        chrome_profile = os.path.join(tmpdir, "chrome_profile")
        os.makedirs(chrome_profile, exist_ok=True)
        rebuild_database(force=True, db_path=tmp_db)

        orig_db = db_mod.DB_PATH
        orig_srv = srv_mod.DB_PATH
        db_mod.DB_PATH = tmp_db
        srv_mod.DB_PATH = tmp_db
        srv_mod._CACHED_BASE_SNAPSHOT = None
        srv_mod._CACHED_LIVE_FEEDS = None
        if hasattr(srv_mod, "_LAST_LIVE_SYNC_AT"):
            srv_mod._LAST_LIVE_SYNC_AT = 0.0

        urlopen_patch = mock.patch("urllib.request.urlopen", side_effect=_mock_urlopen)
        urlopen_patch.start()
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), BasmatiRequestHandler)
        port = int(httpd.server_address[1])
        srv_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        srv_thread.start()

        # Detect whether sandbox blocks TCP loopback connect()
        use_fetch_bridge = force_fetch_bridge
        if not use_fetch_bridge:
            try:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
                conn.request("GET", "/api/health")
                r = conn.getresponse()
                r.read()
                conn.close()
            except PermissionError as exc:
                if exc.errno == errno.EPERM:
                    use_fetch_bridge = True
                else:
                    raise

        client = ChromeCDPClient(chrome_bin, chrome_profile)
        failures: List[str] = []
        notes: List[str] = []

        def _assert(cond: bool, msg: str) -> None:
            if not cond:
                failures.append(msg)

        try:
            client.start()
            targets = client.call("Target.getTargets").get("targetInfos", [])
            page_target = next((t for t in targets if t.get("type") == "page"), None)
            if page_target is None:
                created = client.call("Target.createTarget", {"url": "about:blank"})
                target_id = created["targetId"]
            else:
                target_id = page_target["targetId"]

            attach = client.call("Target.attachToTarget", {"targetId": target_id, "flatten": True})
            sid = attach["sessionId"]
            client.session_id = sid

            client.call("Page.enable", session_id=sid)
            client.call("Runtime.enable", session_id=sid)
            client.call("Network.enable", session_id=sid)

            if use_fetch_bridge:
                notes.append("Using CDP Fetch bridge (sandbox blocks 127.0.0.1 TCP connect).")

                def _handle_fetch(req_sid: str, params: Dict[str, Any]) -> None:
                    req_id = params["requestId"]
                    req = params["request"]
                    parsed = urllib.parse.urlparse(req["url"])
                    path_q = parsed.path or "/"
                    if parsed.query:
                        path_q += f"?{parsed.query}"
                    body_bytes = req.get("postData", "").encode("utf-8") if req.get("postData") else None
                    st, hdr_list, raw_body = serve_in_process_http(
                        req.get("method", "GET"),
                        path_q,
                        headers=req.get("headers", {}),
                        body=body_bytes,
                    )
                    cdp_hdrs = [{"name": k, "value": v} for k, v in hdr_list if k.lower() != "transfer-encoding"]
                    try:
                        client.call(
                            "Fetch.fulfillRequest",
                            {
                                "requestId": req_id,
                                "responseCode": st,
                                "responseHeaders": cdp_hdrs,
                                "body": base64.b64encode(raw_body).decode("ascii"),
                            },
                            session_id=req_sid or sid,
                        )
                    except Exception:
                        pass

                client.set_fetch_handler(_handle_fetch)
                client.call(
                    "Fetch.enable",
                    {"patterns": [{"urlPattern": f"http://127.0.0.1:{port}/*", "requestStage": "Request"}]},
                    session_id=sid,
                )

            base_url = f"http://127.0.0.1:{port}/"
            client.call(
                "Emulation.setDeviceMetricsOverride",
                {"width": 1280, "height": 800, "deviceScaleFactor": 1, "mobile": False},
                session_id=sid,
            )
            client.call("Page.navigate", {"url": base_url}, session_id=sid)

            # Wait for app hydration (variety cards + mandi table populated)
            client.wait_for_js(
                "(() => document.readyState === 'complete' "
                "&& document.querySelectorAll('[data-select-variety]').length === 3 "
                "&& document.querySelectorAll('#mandiTableBody tr').length > 5)()",
                timeout=25.0,
                desc="initial dashboard hydration",
            )
            client.pump(0.3)

            # 1. Desktop 1280x800 zero-overflow & initial render checks
            ov_1280 = client.eval_js(
                "({sw: document.documentElement.scrollWidth, iw: window.innerWidth, title: document.title})"
            )
            _assert(ov_1280["sw"] <= ov_1280["iw"], f"Desktop 1280x800 horizontal overflow: {ov_1280}")

            # 2. Interactive variety switch (1718 -> 1121 -> 1509 -> 1718)
            for var in ("1121", "1509", "1718"):
                client.eval_js(f"document.querySelector('[data-select-variety=\"{var}\"]').click()")
                client.pump(0.25)
                eyebrow = client.eval_js("document.getElementById('chartEyebrow').textContent")
                crush_lbl = client.eval_js("document.getElementById('crushVarLabel').textContent")
                _assert(var in str(eyebrow) and var in str(crush_lbl), f"Variety switch to {var} failed: {eyebrow} / {crush_lbl}")

            # 3. Asset tab switch (rice_golden_sella_up -> rice_sella_up -> paddy_combine_up)
            client.eval_js("document.querySelector('[data-asset=\"rice_golden_sella_up\"]').click()")
            client.pump(0.2)
            ladder_name = client.eval_js("document.getElementById('ladderAssetName').textContent")
            _assert("Golden Sella" in str(ladder_name), f"Asset switch failed: {ladder_name}")
            client.eval_js("document.querySelector('[data-asset=\"paddy_combine_up\"]').click()")
            client.pump(0.2)

            # 4. History range switch (365 -> 1420 -> 90)
            for rng in ("365", "1420", "90"):
                client.eval_js(f"document.querySelector('[data-range=\"{rng}\"]').click()")
                client.pump(0.15)
                active_rng = client.eval_js("document.querySelector('[data-range].active')?.dataset.range")
                _assert(active_rng == rng, f"History range {rng} did not activate: {active_rng}")

            # 5. Forecast canvas non-empty pixels + hover tooltip check (T2-27 / T4-17)
            canvas_box = client.eval_js(
                "(() => { const c = document.getElementById('priceForecastCanvas');"
                "c.scrollIntoView({block: 'center', inline: 'nearest'});"
                "const r = c.getBoundingClientRect();"
                "const ctx = c.getContext('2d');"
                "const d = ctx.getImageData(0, 0, Math.min(c.width, 400), Math.min(c.height, 250)).data;"
                "let nz = 0; for (let i = 3; i < d.length; i += 4) if (d[i] > 0) nz++;"
                "return {x: r.left, y: r.top, w: r.width, h: r.height, nonZero: nz}; })()"
            )
            _assert(canvas_box["nonZero"] > 50, f"Forecast canvas appears empty: {canvas_box}")

            # Hover inside plot and outside plot
            client.call(
                "Input.dispatchMouseEvent",
                {
                    "type": "mouseMoved",
                    "pointerType": "mouse",
                    "x": canvas_box["x"] + canvas_box["w"] * 0.65,
                    "y": canvas_box["y"] + canvas_box["h"] * 0.45,
                },
                session_id=sid,
            )
            client.pump(0.2)
            tip_state = client.eval_js(
                "({hidden: document.getElementById('chartTooltip').hidden, text: document.getElementById('chartTooltip').textContent})"
            )
            _assert(not tip_state["hidden"] and "NaN" not in str(tip_state["text"]), f"Chart tooltip invalid inside plot: {tip_state}")
            client.call(
                "Input.dispatchMouseEvent",
                {"type": "mouseMoved", "pointerType": "mouse", "x": canvas_box["x"] + 2, "y": canvas_box["y"] + 10},
                session_id=sid,
            )
            client.pump(0.1)
            _assert(bool(client.eval_js("document.getElementById('chartTooltip').hidden")), "Chart tooltip stayed visible outside plot left edge")

            # 6. Cluster switch (aligarh -> bareilly -> aligarh)
            client.eval_js(
                "(() => { const s = document.getElementById('clusterSelect'); s.value='bareilly'; s.dispatchEvent(new Event('change')); })()"
            )
            client.wait_for_js(
                "(() => document.getElementById('mandiTableBody').textContent.includes('172 km'))()",
                timeout=10.0,
                desc="bareilly cluster switch",
            )
            client.eval_js(
                "(() => { const s = document.getElementById('clusterSelect'); s.value='aligarh'; s.dispatchEvent(new Event('change')); })()"
            )
            client.wait_for_js(
                "(() => document.getElementById('mandiTableBody').textContent.includes('8 km'))()",
                timeout=10.0,
                desc="aligarh cluster switch",
            )

            # 7. Theme toggle (dark -> light -> dark)
            orig_theme = client.eval_js("document.documentElement.dataset.theme")
            client.eval_js("document.getElementById('btnThemeToggle').click()")
            client.pump(0.15)
            new_theme = client.eval_js("document.documentElement.dataset.theme")
            _assert(new_theme != orig_theme, f"Theme toggle did not switch: {orig_theme} -> {new_theme}")
            client.eval_js("document.getElementById('btnThemeToggle').click()")
            client.pump(0.15)

            # 8. Crush Simulator input change (paddy price + horizon + reset)
            client.eval_js(
                "(() => { const el = document.getElementById('inpPaddyPrice'); el.value = '4800';"
                "el.dispatchEvent(new Event('input', {bubbles:true})); })()"
            )
            client.pump(0.4)
            crush_txt = client.eval_js("document.getElementById('crushComparisonCards').textContent")
            _assert("4,8" in str(crush_txt) or "Qtl" in str(crush_txt), "Crush cards failed to render after input change")
            client.eval_js("document.getElementById('btnResetCrush').click()")
            client.pump(0.4)

            # 9. Mandi Arbitrage filter/search (UP only + Khair + zzzz + clear)
            client.eval_js("(() => { const c = document.getElementById('chkUpOnly'); c.checked = true; c.dispatchEvent(new Event('change')); })()")
            client.pump(0.15)
            client.eval_js("(() => { const i = document.getElementById('inpMandiSearch'); i.value = 'Khair'; i.dispatchEvent(new Event('input')); })()")
            client.pump(0.15)
            khair_cnt = client.eval_js("document.querySelectorAll('#mandiTableBody tr').length")
            _assert(khair_cnt >= 1, f"Mandi search for Khair returned {khair_cnt} rows")
            client.eval_js("(() => { const i = document.getElementById('inpMandiSearch'); i.value = 'zzzz'; i.dispatchEvent(new Event('input')); })()")
            client.pump(0.15)
            _assert(client.eval_js("document.querySelectorAll('#mandiTableBody tr').length") == 0, "Expected 0 rows for zzzz search")
            client.eval_js("(() => { const i = document.getElementById('inpMandiSearch'); i.value = ''; i.dispatchEvent(new Event('input'));"
                           "const c = document.getElementById('chkUpOnly'); c.checked = false; c.dispatchEvent(new Event('change')); })()")
            client.pump(0.15)

            # 10. WhatsApp Ingest modal open -> load sample -> submit -> close
            client.eval_js("document.getElementById('btnOpenIngest').click()")
            client.pump(0.15)
            _assert(bool(client.eval_js("document.getElementById('ingestDialog').open")), "ingestDialog failed to open")
            client.eval_js("document.getElementById('btnLoadSampleSms').click()")
            client.pump(0.1)
            client.eval_js("document.getElementById('btnSubmitIngest').click()")
            client.wait_for_js(
                "(() => !document.getElementById('ingestResultBox').hidden && document.getElementById('ingestResultBox').textContent.includes('Parsed'))()",
                timeout=20.0,
                desc="WhatsApp ingest result box",
            )
            client.eval_js("document.querySelector('[data-close-dialog=\"ingestDialog\"]').click()")
            client.pump(0.15)
            _assert(not bool(client.eval_js("document.getElementById('ingestDialog').open")), "ingestDialog failed to close")

            # 10b. T4-11: WhatsApp .txt file upload via CDP DOM.setFileInputFiles -> populate -> submit -> cleanup
            wa_txt_path = os.path.join(tmpdir, "whatsapp_t4_11.txt")
            with open(wa_txt_path, "w", encoding="utf-8") as wf:
                wf.write(
                    "28/11/26, 3:05 pm - +91 98111 22334: *INTERNATIONAL SMS SERVICE*\n"
                    "*ALIGARH MANDI-UP*\n"
                    "1718 PADDY COMBINED 4590-4740+(35)\n"
                    "FRESH ARRIVAL 14500 BAGS AROUND\n"
                )
            try:
                client.eval_js(
                    "(() => { document.getElementById('txtWhatsappInput').value = '';"
                    "document.getElementById('ingestResultBox').hidden = true;"
                    "document.getElementById('btnOpenIngest').click(); })()"
                )
                client.pump(0.15)
                client.call("DOM.enable", session_id=sid)
                doc_node = client.call("DOM.getDocument", {"depth": 1}, session_id=sid)
                file_node = client.call(
                    "DOM.querySelector",
                    {"nodeId": doc_node["root"]["nodeId"], "selector": "#inpWhatsappFile"},
                    session_id=sid,
                )
                _assert(bool(file_node.get("nodeId")), "T4-11: #inpWhatsappFile element missing in DOM")
                client.call(
                    "DOM.setFileInputFiles",
                    {"files": [wa_txt_path], "nodeId": file_node["nodeId"]},
                    session_id=sid,
                )
                client.wait_for_js(
                    "(() => document.getElementById('txtWhatsappInput').value.includes('ALIGARH MANDI-UP'))()",
                    timeout=10.0,
                    desc="T4-11 WhatsApp .txt upload populates textarea",
                )
                uploaded_val = str(client.eval_js("document.getElementById('txtWhatsappInput').value"))
                _assert("ALIGARH MANDI-UP" in uploaded_val, "T4-11: #txtWhatsappInput did not populate from uploaded .txt file")
                client.eval_js("document.getElementById('btnSubmitIngest').click()")
                client.wait_for_js(
                    "(() => !document.getElementById('ingestResultBox').hidden && document.getElementById('ingestResultBox').textContent.includes('Parsed'))()",
                    timeout=20.0,
                    desc="T4-11 WhatsApp .txt ingest result box",
                )
                result_txt = str(client.eval_js("document.getElementById('ingestResultBox').textContent"))
                m_cnt = re.search(r"Parsed\s+(\d+)", result_txt)
                parsed_cnt = int(m_cnt.group(1)) if m_cnt else 0
                _assert(parsed_cnt >= 1, f"T4-11: Expected >= 1 extracted quote in #ingestResultBox, got: {result_txt!r}")
                client.eval_js("document.querySelector('[data-close-dialog=\"ingestDialog\"]').click()")
                client.pump(0.15)
                _assert(not bool(client.eval_js("document.getElementById('ingestDialog').open")), "T4-11: ingestDialog failed to close")
            finally:
                if os.path.exists(wa_txt_path):
                    os.remove(wa_txt_path)

            # 11. Add Godown Lot modal open -> submit -> delete lot
            client.eval_js("document.getElementById('btnOpenAddLot').click()")
            client.pump(0.15)
            _assert(bool(client.eval_js("document.getElementById('addLotDialog').open")), "addLotDialog failed to open")
            default_valid = client.eval_js("document.getElementById('addLotForm').checkValidity()")
            if strict_v2:
                _assert(bool(default_valid), "[V2] Default prefilled #addLotForm fails HTML5 validation (e.g. lotQty stepMismatch)")
            if not default_valid:
                if not strict_v2:
                    notes.append("Known V1 UI bug: #addLotForm default lotQty=2500 with min=10 step=50 fails HTML5 stepMismatch; using 2510.")
                client.eval_js("document.getElementById('lotQty').value = '2510';")
            client.eval_js("(() => { document.getElementById('lotCode').value = 'E2E-BROWSER-LOT';"
                           "document.querySelector('#addLotForm button[type=\"submit\"]').click(); })()")
            client.wait_for_js(
                "(() => document.getElementById('inventoryTableBody').textContent.includes('E2E-BROWSER-LOT'))()",
                timeout=10.0,
                desc="E2E-BROWSER-LOT added to table",
            )
            client.eval_js(
                "(() => { const rows = [...document.querySelectorAll('#inventoryTableBody tr')];"
                "const r = rows.find(x => x.textContent.includes('E2E-BROWSER-LOT'));"
                "r.querySelector('[data-del-lot]').click(); })()"
            )
            client.wait_for_js(
                "(() => !document.getElementById('inventoryTableBody').textContent.includes('E2E-BROWSER-LOT'))()",
                timeout=10.0,
                desc="E2E-BROWSER-LOT deleted from table",
            )

            # 12. Live Sync button check
            client.eval_js("document.getElementById('btnSyncLive').click()")
            client.wait_for_js("(() => !document.getElementById('btnSyncLive').disabled)()", timeout=15.0, desc="sync-live button re-enable")

            # 13. Responsive Viewports (Desktop 1440x900, Breakpoint 1024x800, Mobile 375x812 & 360x780)
            viewport_metrics: Dict[str, Dict[str, Any]] = {}
            for name, w, h, is_mob in (
                ("desktop_1440x900", 1440, 900, False),
                ("breakpoint_1024x800", 1024, 800, False),
                ("mobile_375x812", 375, 812, True),
                ("mobile_360x780", 360, 780, True),
            ):
                client.call(
                    "Emulation.setDeviceMetricsOverride",
                    {"width": w, "height": h, "deviceScaleFactor": 2 if is_mob else 1, "mobile": is_mob},
                    session_id=sid,
                )
                client.eval_js("window.dispatchEvent(new Event('resize'));")
                client.pump(0.25)
                m = client.eval_js("({sw: document.documentElement.scrollWidth, iw: window.innerWidth})")
                viewport_metrics[name] = m
                if not is_mob:
                    _assert(m["sw"] <= w and m["sw"] <= m["iw"], f"Horizontal overflow at {name}: scrollWidth={m['sw']} > width={w}")
                elif strict_v2:
                    _assert(m["sw"] <= w and m["iw"] <= w, f"[V2] Mobile horizontal overflow at {name}: scrollWidth={m['sw']}, innerWidth={m['iw']}, target={w}")
                else:
                    notes.append(f"Baseline mobile {name}: scrollWidth={m['sw']} (innerWidth={m['iw']}, target={w})")

            # 14. Strict V2 UI Declutter, Morning Brief, Freshness, Tab Switching, Reverse FOB, T4-04 Moisture/Bardana
            if strict_v2:
                v2_dom = client.eval_js(
                    """(() => {
                        const isVisible = (el) => Boolean(el && (el.offsetParent !== null || el.getBoundingClientRect().height > 0));
                        const briefEl = document.querySelector('[data-morning-brief], #morningBrief, .morning-brief');
                        const briefLines = briefEl
                            ? Math.max(
                                briefEl.querySelectorAll('li, p, .brief-line, [data-brief-line]').length,
                                (briefEl.innerText || '').trim().split(/\\n+/).filter((s) => s.trim().length > 0).length
                              )
                            : 0;
                        const hasBrief = Boolean(isVisible(briefEl) && briefLines >= 3);

                        const badgeEls = [...document.querySelectorAll(
                            '[data-freshness], [data-source-status], .freshness-badge, .source-badge, #freshnessBar [class*="badge"], #freshnessBar [data-source]'
                        )].filter(isVisible);
                        const badgeTextAll = badgeEls.map((el) => el.innerText || '').join(' | ');
                        const freshnessBar = document.querySelector('#freshnessBar, [data-freshness-bar], .freshness-bar');
                        const freshnessContext = ((freshnessBar ? freshnessBar.innerText : '') + ' ' + badgeTextAll);
                        const hasFreshness = badgeEls.length >= 2
                            && /live|cached|fallback/i.test(badgeTextAll)
                            && /\\d{4}-\\d{2}-\\d{2}|T\\d{2}:\\d{2}|as of|synced/i.test(freshnessContext);

                        const fobEl = document.querySelector('#mundraNetbackBadge, [data-reverse-fob], #maxSafePaddyBid, .netback-pill');
                        const fobText = fobEl ? (fobEl.innerText || '') : '';
                        const hasReverseFob = /max safe paddy|safe paddy bid/i.test(fobText) && /₹\\s*[\\d,]+/.test(fobText);

                        const btRows = [...document.querySelectorAll('#backtestTableBody tr')];
                        const negativeGreenLeak = btRows.some((tr) => {
                            const txt = tr.innerText || '';
                            return /-\\d+\\.\\d+%/.test(txt) && tr.querySelector('.delta-up');
                        });

                        const navTabs = [...document.querySelectorAll(
                            '[role="tablist"].primary-nav [role="tab"], .primary-tabs [role="tab"], .primary-tabs button, nav [data-view], [data-tab-view]'
                        )];
                        return {
                            hasBrief,
                            briefLines,
                            hasFreshness,
                            badgeCount: badgeEls.length,
                            hasReverseFob,
                            negativeGreenLeak,
                            navTabCount: navTabs.length,
                        };
                    })()"""
                )
                _assert(v2_dom["hasBrief"], f"[V2] Missing visible 3-line Executive Morning Brief (lines={v2_dom['briefLines']})")
                _assert(v2_dom["hasFreshness"], f"[V2] Missing explicit Live/Cached freshness badges with timestamps (badges={v2_dom['badgeCount']})")
                _assert(v2_dom["hasReverseFob"], "[V2] Missing Reverse FOB Max Safe Paddy Bid pill with ₹ ceiling")
                _assert(not v2_dom["negativeGreenLeak"], "[V2] Backtest renders negative skill with positive green .delta-up class")

                # Interactive primary navigation tab switching verification
                if v2_dom["navTabCount"] >= 2:
                    tab_switch = client.eval_js(
                        """(() => {
                            const tabs = [...document.querySelectorAll(
                                '[role="tablist"].primary-nav [role="tab"], .primary-tabs [role="tab"], .primary-tabs button, nav [data-view], [data-tab-view]'
                            )];
                            const isActive = (t) => t.classList.contains('active') || t.getAttribute('aria-selected') === 'true' || t.dataset.active === 'true';
                            const beforeIdx = tabs.findIndex(isActive);
                            const targetIdx = beforeIdx === 0 ? 1 : 0;
                            const targetTab = tabs[targetIdx];
                            const visBefore = [...document.querySelectorAll('main section, [data-view-panel], .tab-panel')]
                                .map((el) => el.id || el.dataset.viewPanel || el.className)
                                .filter((_, i, arr) => true);
                            const hiddenCountBefore = [...document.querySelectorAll('main section, [data-view-panel], .tab-panel')]
                                .filter((el) => el.hidden || getComputedStyle(el).display === 'none').length;
                            targetTab.click();
                            const afterActive = isActive(targetTab);
                            const hiddenCountAfter = [...document.querySelectorAll('main section, [data-view-panel], .tab-panel')]
                                .filter((el) => el.hidden || getComputedStyle(el).display === 'none').length;
                            const activeViewChanged = (beforeIdx !== targetIdx) && afterActive;
                            if (beforeIdx >= 0) tabs[beforeIdx].click();
                            return {activeViewChanged, afterActive, beforeIdx, targetIdx, hiddenCountBefore, hiddenCountAfter};
                        })()"""
                    )
                    _assert(bool(tab_switch["activeViewChanged"]), f"[V2] Primary nav tab click did not switch active view: {tab_switch}")
                else:
                    _assert(False, f"[V2] Missing decluttered segmented/tabbed primary navigation (tabs={v2_dom['navTabCount']})")

                # T4-04: Interactive Moisture Katoti (17.5%) & Bardana (60) recalculation in Mandi Arbitrage
                arb_controls = client.eval_js(
                    """(() => {
                        const arbSection = document.getElementById('mandiArbTable')?.closest('section') || document;
                        const moistEl = document.querySelector('#inpArbMoisture, [data-arb-moisture]')
                            || arbSection.querySelector('input[id*="moisture" i], input[name*="moisture" i]');
                        const bardEl = document.querySelector('#inpArbBardana, [data-arb-bardana]')
                            || arbSection.querySelector('input[id*="bardana" i], input[name*="bardana" i]');
                        const dryToggle = document.querySelector('#chkDryBasis, [data-moisture-toggle]');
                        return {hasMoist: Boolean(moistEl), hasBard: Boolean(bardEl), hasDry: Boolean(dryToggle)};
                    })()"""
                )
                if arb_controls["hasMoist"] and arb_controls["hasBard"]:
                    def _set_arb_and_read_landed(moist_val: str, bard_val: str) -> float:
                        client.eval_js(
                            f"""(() => {{
                                const arbSection = document.getElementById('mandiArbTable')?.closest('section') || document;
                                const dryToggle = document.querySelector('#chkDryBasis, [data-moisture-toggle]');
                                if (dryToggle && !dryToggle.checked) {{
                                    dryToggle.checked = true;
                                    dryToggle.dispatchEvent(new Event('change', {{bubbles: true}}));
                                }}
                                const moistEl = document.querySelector('#inpArbMoisture, [data-arb-moisture]')
                                    || arbSection.querySelector('input[id*="moisture" i], input[name*="moisture" i]');
                                const bardEl = document.querySelector('#inpArbBardana, [data-arb-bardana]')
                                    || arbSection.querySelector('input[id*="bardana" i], input[name*="bardana" i]');
                                moistEl.value = {json.dumps(moist_val)};
                                moistEl.dispatchEvent(new Event('input', {{bubbles: true}}));
                                moistEl.dispatchEvent(new Event('change', {{bubbles: true}}));
                                bardEl.value = {json.dumps(bard_val)};
                                bardEl.dispatchEvent(new Event('input', {{bubbles: true}}));
                                bardEl.dispatchEvent(new Event('change', {{bubbles: true}}));
                            }})()"""
                        )
                        client.pump(0.45)
                        val = client.eval_js(
                            """(() => {
                                const tr = document.querySelector('#mandiTableBody tr');
                                if (!tr) return 0;
                                const explicit = tr.querySelector('[data-landed-inr]');
                                const cell = explicit || (() => {
                                    const ths = [...document.querySelectorAll('#mandiArbTable thead th')];
                                    const idx = ths.findIndex((th) => th.dataset.sort === 'landed_mill_gate_qtl' || /landed/i.test(th.innerText));
                                    return idx >= 0 ? tr.children[idx] : tr.children[6];
                                })();
                                const txt = (cell ? cell.innerText : '') || '';
                                const num = Number(txt.replace(/[^0-9.]/g, ''));
                                return Number.isFinite(num) ? num : 0;
                            })()"""
                        )
                        return float(val or 0.0)

                    landed_base = _set_arb_and_read_landed("14.0", "0")
                    landed_wet = _set_arb_and_read_landed("17.5", "60")
                    _assert(
                        landed_base > 1000.0 and landed_wet > landed_base,
                        f"[V2] T4-04: Landed cost in #mandiTableBody did not increase for 17.5%/60 vs 14.0%/0 ({landed_base} -> {landed_wet})",
                    )
                    _set_arb_and_read_landed("14.0", "0")

                    # T5-11a: #morningBriefList & #maxSafePaddyBid sync on variety click (1718 -> 1121 -> 1718)
                    def _read_brief_and_top_bid() -> Dict[str, Any]:
                        return client.eval_js(
                            """(() => {
                                const line0 = document.querySelector('#morningBriefList [data-brief-line="0"]')?.innerText || '';
                                const topTxt = document.getElementById('maxSafePaddyBid')?.innerText || '';
                                const mBrief = line0.match(/max safe bid\\s*₹\\s*([\\d,]+)/i);
                                const mTop = topTxt.match(/₹\\s*([\\d,]+)/);
                                return {
                                    line0,
                                    topTxt,
                                    briefBid: mBrief ? Number(mBrief[1].replace(/,/g, '')) : 0,
                                    topBid: mTop ? Number(mTop[1].replace(/,/g, '')) : 0,
                                };
                            })()"""
                        )

                    sync_1718 = _read_brief_and_top_bid()
                    _assert(
                        "1718" in sync_1718["line0"] and sync_1718["briefBid"] > 0 and sync_1718["briefBid"] == sync_1718["topBid"],
                        f"[V2] T5-11: Initial 1718 brief/pill desync: {sync_1718}",
                    )
                    client.eval_js("document.querySelector('[data-select-variety=\"1121\"]').click()")
                    client.pump(0.4)
                    sync_1121 = _read_brief_and_top_bid()
                    _assert(
                        "1121" in sync_1121["line0"] and sync_1121["briefBid"] > 0 and sync_1121["briefBid"] == sync_1121["topBid"],
                        f"[V2] T5-11: Variety 1121 click brief/pill desync: {sync_1121}",
                    )
                    client.eval_js("document.querySelector('[data-select-variety=\"1718\"]').click()")
                    client.pump(0.4)

                    # T5-11b: Verify #morningBriefList[0] == #maxSafePaddyBid across:
                    #   - default 14.0% moisture: Add Lot -> Delete Lot -> #btnSyncLive -> WhatsApp ingest
                    #   - custom 22.0% moisture on 1121: Variety switch -> Add Lot -> Delete Lot -> #btnSyncLive -> WhatsApp ingest
                    bid_1718_14 = _read_brief_and_top_bid()["topBid"]

                    def _verify_lot_sync_ingest_parity(tag: str, expected_var: str, expected_bid: Optional[int] = None) -> Dict[str, Any]:
                        # Add Lot
                        client.eval_js(
                            f"""(() => {{
                                document.getElementById('btnOpenAddLot').click();
                                document.getElementById('lotCode').value = {json.dumps(f'PARITY-{tag}')};
                                document.getElementById('lotOrigin').value = 'Khair Mandi (UP)';
                                document.querySelector('#addLotForm button[type="submit"]').click();
                            }})()"""
                        )
                        client.wait_for_js(
                            f"(() => document.getElementById('inventoryTableBody').textContent.includes({json.dumps(f'PARITY-{tag}')}))()",
                            timeout=10.0,
                            desc=f"{tag} parity lot added",
                        )
                        after_add = _read_brief_and_top_bid()
                        _assert(
                            expected_var in after_add["line0"]
                            and after_add["briefBid"] > 0
                            and after_add["briefBid"] == after_add["topBid"]
                            and (expected_bid is None or after_add["topBid"] == expected_bid),
                            f"[V2] T5-11 ({tag} addLot): brief/pill mismatch (expected={expected_bid}): {after_add}",
                        )

                        # Delete Lot
                        client.eval_js(
                            f"""(() => {{
                                const rows = [...document.querySelectorAll('#inventoryTableBody tr')];
                                const r = rows.find(x => x.textContent.includes({json.dumps(f'PARITY-{tag}')}));
                                if (r) r.querySelector('[data-del-lot]')?.click();
                            }})()"""
                        )
                        client.wait_for_js(
                            f"(() => !document.getElementById('inventoryTableBody').textContent.includes({json.dumps(f'PARITY-{tag}')}))()",
                            timeout=10.0,
                            desc=f"{tag} parity lot deleted",
                        )
                        after_del = _read_brief_and_top_bid()
                        _assert(
                            expected_var in after_del["line0"]
                            and after_del["briefBid"] > 0
                            and after_del["briefBid"] == after_del["topBid"]
                            and (expected_bid is None or after_del["topBid"] == expected_bid),
                            f"[V2] T5-11 ({tag} delLot): brief/pill mismatch (expected={expected_bid}): {after_del}",
                        )

                        # Sync Live (#btnSyncLive)
                        client.eval_js("document.getElementById('btnSyncLive').click()")
                        client.wait_for_js(
                            "(() => !document.getElementById('btnSyncLive').disabled)()",
                            timeout=15.0,
                            desc=f"{tag} btnSyncLive re-enable",
                        )
                        client.pump(0.25)
                        after_sync = _read_brief_and_top_bid()
                        _assert(
                            expected_var in after_sync["line0"]
                            and after_sync["briefBid"] > 0
                            and after_sync["briefBid"] == after_sync["topBid"]
                            and (expected_bid is None or after_sync["topBid"] == expected_bid),
                            f"[V2] T5-11 ({tag} btnSyncLive): brief/pill mismatch (expected={expected_bid}): {after_sync}",
                        )

                        # WhatsApp ingest (non-price prose so spot doesn't shift while verifying moisture/variety parity)
                        client.eval_js(
                            """(() => {
                                document.getElementById('btnOpenIngest').click();
                                document.getElementById('ingestResultBox').hidden = true;
                                document.getElementById('txtWhatsappInput').value = 'Good morning Western UP mandi desk';
                                document.getElementById('btnSubmitIngest').click();
                            })()"""
                        )
                        client.wait_for_js(
                            "(() => !document.getElementById('ingestResultBox').hidden && document.getElementById('ingestResultBox').textContent.includes('Parsed'))()",
                            timeout=15.0,
                            desc=f"{tag} WhatsApp ingest complete",
                        )
                        client.eval_js("document.querySelector('[data-close-dialog=\"ingestDialog\"]').click()")
                        client.pump(0.2)
                        after_wa = _read_brief_and_top_bid()
                        _assert(
                            expected_var in after_wa["line0"]
                            and after_wa["briefBid"] > 0
                            and after_wa["briefBid"] == after_wa["topBid"]
                            and (expected_bid is None or after_wa["topBid"] == expected_bid),
                            f"[V2] T5-11 ({tag} ingest): brief/pill mismatch (expected={expected_bid}): {after_wa}",
                        )
                        return after_wa

                    # Run parity check at default 14.0% on 1718
                    _verify_lot_sync_ingest_parity("1718-14", "1718", bid_1718_14)

                    # Switch to 1121, set moisture 22.0%, verify drop & consistency across lot/sync/ingest
                    client.eval_js("document.querySelector('[data-select-variety=\"1121\"]').click()")
                    client.pump(0.4)
                    bid_1121_14 = _read_brief_and_top_bid()["topBid"]
                    _set_arb_and_read_landed("22.0", "0")
                    client.pump(0.5)
                    sync_22 = _read_brief_and_top_bid()
                    _assert(
                        "1121" in sync_22["line0"] and 0 < sync_22["topBid"] < bid_1121_14 and sync_22["briefBid"] == sync_22["topBid"],
                        f"[V2] T5-11: Moisture 22.0% on 1121 did not update or got clobbered ({bid_1121_14} -> {sync_22})",
                    )
                    _verify_lot_sync_ingest_parity("1121-22", "1121", sync_22["topBid"])

                    # Restore 1718 and 14.0%
                    client.eval_js("document.querySelector('[data-select-variety=\"1718\"]').click()")
                    client.pump(0.35)
                    _set_arb_and_read_landed("14.0", "0")
                    client.pump(0.35)
                    restored = _read_brief_and_top_bid()
                    _assert(
                        "1718" in restored["line0"] and restored["briefBid"] == restored["topBid"] == bid_1718_14,
                        f"[V2] T5-11: Restore 1718/14.0% brief/pill desync: {restored}",
                    )

                    # T5-11c: Stored DOM XSS immunity via Add Godown Lot payload
                    client.eval_js(
                        """(() => {
                            document.getElementById('btnOpenAddLot').click();
                            document.getElementById('lotCode').value = 'XSS-<img src=x onerror="window.__xss=1">';
                            document.getElementById('lotOrigin').value = 'Khair-<svg onload="window.__xss=1">';
                            document.querySelector('#addLotForm button[type="submit"]').click();
                        })()"""
                    )
                    client.wait_for_js(
                        "(() => document.getElementById('inventoryTableBody').textContent.includes('XSS-<img'))()",
                        timeout=10.0,
                        desc="T5-11 XSS test lot rendered safely as text",
                    )
                    xss_flag = client.eval_js("window.__xss ?? null")
                    _assert(xss_flag is None, f"[V2] T5-11: Stored DOM XSS executed! window.__xss={xss_flag!r}")
                    client.eval_js(
                        """(() => {
                            const rows = [...document.querySelectorAll('#inventoryTableBody tr')];
                            const r = rows.find(x => x.textContent.includes('XSS-<img'));
                            if (r) r.querySelector('[data-del-lot]')?.click();
                        })()"""
                    )
                    client.wait_for_js(
                        "(() => !document.getElementById('inventoryTableBody').textContent.includes('XSS-<img'))()",
                        timeout=10.0,
                        desc="T5-11 XSS test lot cleaned up",
                    )
                else:
                    _assert(False, f"[V2] T4-04: Missing interactive Moisture Katoti / Bardana controls in Mandi Arbitrage: {arb_controls}")

            # 15. Console, JS Exception, and HTTP >=400 Network Gates
            _assert(len(client.console_errors) == 0, f"Console errors: {client.console_errors}")
            _assert(len(client.exceptions) == 0, f"Uncaught JS exceptions: {client.exceptions}")
            _assert(len(client.http_errors) == 0, f"HTTP >=400 responses: {client.http_errors}")
            _assert(len(client.loading_failures) == 0, f"Network loading failures: {client.loading_failures}")

            print(f"Chrome CDP Check Summary (strict_v2={strict_v2}):")
            print(f"  Chrome Binary: {chrome_bin}")
            print(f"  Viewport Metrics: {json.dumps(viewport_metrics)}")
            for n in notes:
                print(f"  Note: {n}")
            if failures:
                print("FAILURES:")
                for f in failures:
                    print(f"  - {f}")
                return 1
            print("ALL BROWSER E2E CHECKS PASSED.")
            return 0
        finally:
            client.close()
            try:
                httpd.shutdown()
                httpd.server_close()
            except Exception:
                pass
            srv_mod._CACHED_BASE_SNAPSHOT = None
            srv_mod._CACHED_LIVE_FEEDS = None
            db_mod.DB_PATH = orig_db
            srv_mod.DB_PATH = orig_srv
            urlopen_patch.stop()


def main() -> int:
    parser = argparse.ArgumentParser(description="Headless Chrome CDP E2E check for DhanyaQuant UP")
    parser.add_argument("--strict-v2", action="store_true", help="Enforce M3/V2 mobile overflow, declutter & UI contract checks")
    parser.add_argument("--require-chrome", action="store_true", help="Exit non-zero if Chrome binary is not installed")
    parser.add_argument("--cdp-fetch-bridge", action="store_true", help="Force CDP Fetch interception over in-process socketpair")
    args = parser.parse_args()

    if args.require_chrome and not find_chrome_binary():
        print("ERROR: Chrome binary not found and --require-chrome was specified.", file=sys.stderr)
        return 2
    return run_browser_checks(strict_v2=args.strict_v2, force_fetch_bridge=args.cdp_fetch_bridge)


if __name__ == "__main__":
    raise SystemExit(main())

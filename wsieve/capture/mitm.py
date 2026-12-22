"""mitmproxy capture adapter (works in-process with DumpMaster or standalone via `mitmdump -s`).

Self-contained: does not require `wsieve` or `aiohttp` to be installed in mitmdump's Python.

Usage as standalone mitmdump forward proxy:
    mitmdump -p 8888 -s wsieve/capture/mitm.py \\
        --set wsieve_url=http://127.0.0.1:8080 \\
        --set wsieve_target=192.168.1.50

Then configure your browser/client to use HTTP proxy 127.0.0.1:8888 (do NOT open
http://127.0.0.1:8888 directly in the address bar).
"""

from __future__ import annotations

import base64
import json
import queue
import threading
import time
import urllib.request
from typing import TYPE_CHECKING, Any, Dict, List, Optional
from urllib.parse import urlparse

if TYPE_CHECKING:
    from wsieve.store import CaptureStore

_STATIC_EXTENSIONS = (
    ".js",
    ".mjs",
    ".css",
    ".map",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".html",
)


def _looks_like_xmlrpc(body: bytes, content_type: str = "") -> bool:
    if not body:
        return False
    head = body[:512].lstrip()
    if b"<methodCall" in head or b"<methodResponse" in head:
        return True
    ct = content_type.lower()
    if ("text/xml" in ct or "application/xml" in ct) and b"<method" in head:
        return True
    return False


def _should_capture_http(method: str, path: str, content_type: str) -> bool:
    clean_path = path.split("?", 1)[0].lower()
    if clean_path.endswith(_STATIC_EXTENSIONS):
        return False
    if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        return True
    if "application/json" in content_type.lower():
        return True
    return False


def _normalize_target_filter(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    val = raw.strip()
    if not val:
        return None
    if "://" in val:
        parsed = urlparse(val)
        return parsed.netloc or parsed.path or None
    return val.rstrip("/")


class MitmCaptureAddon:
    """mitmproxy addon capturing WebSocket frames, XML-RPC, and optional HTTP API calls."""

    def __init__(
        self,
        store: Optional["CaptureStore"] = None,
        target_host: Optional[str] = None,
        capture_http: bool = False,
        wsieve_url: str = "http://127.0.0.1:8080",
        max_retained_ws_messages: int = 8,
    ) -> None:
        self.store = store
        self.target_host = _normalize_target_filter(target_host)
        self.capture_http = capture_http
        self.wsieve_url = wsieve_url.rstrip("/")
        self.max_retained_ws_messages = max_retained_ws_messages
        self._xmlrpc_flows: set = set()

        # Used only in standalone `mitmdump -s` mode (when store is None)
        self._out_queue: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=20000)
        self._sender_started = False
        self._stop_event = threading.Event()

    def load(self, loader: Any) -> None:
        """mitmproxy lifecycle hook registering CLI `--set` options."""
        loader.add_option(
            name="wsieve_url",
            typespec=str,
            default=self.wsieve_url,
            help="wsieve server base URL for standalone mitmdump forwarding",
        )
        loader.add_option(
            name="wsieve_target",
            typespec=str,
            default=self.target_host or "",
            help="Substring/comma-separated filter on target host (empty = all non-wsieve hosts)",
        )
        loader.add_option(
            name="wsieve_capture_http",
            typespec=bool,
            default=self.capture_http,
            help="Also capture JSON/mutation HTTP API traffic alongside WS and XML-RPC",
        )

    def configure(self, updates: Any) -> None:
        try:
            from mitmproxy import ctx  # type: ignore
        except ImportError:
            return
        if "wsieve_url" in updates:
            self.wsieve_url = str(ctx.options.wsieve_url).rstrip("/")
        if "wsieve_target" in updates:
            self.target_host = _normalize_target_filter(str(ctx.options.wsieve_target))
        if "wsieve_capture_http" in updates:
            self.capture_http = bool(ctx.options.wsieve_capture_http)
        if self.store is None and not self._sender_started:
            self._start_sender()

    def done(self) -> None:
        self._stop_event.set()

    def _start_sender(self) -> None:
        self._sender_started = True
        t = threading.Thread(target=self._sender_loop, name="wsieve-mitm-shipper", daemon=True)
        t.start()

    def _sender_loop(self) -> None:
        endpoint = "{}/api/ingest".format(self.wsieve_url)
        while not self._stop_event.is_set():
            batch: List[Dict[str, Any]] = []
            try:
                first = self._out_queue.get(timeout=0.1)
                batch.append(first)
            except queue.Empty:
                continue
            while len(batch) < 100:
                try:
                    batch.append(self._out_queue.get_nowait())
                except queue.Empty:
                    break
            body = json.dumps({"events": batch}).encode("utf-8")
            req = urllib.request.Request(
                endpoint,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=2.0):
                    pass
            except Exception:
                pass

    def _matches_target(self, flow: Any) -> bool:
        req = getattr(flow, "request", None)
        if req is None:
            handshake_flow = getattr(flow, "handshake_flow", None)
            req = getattr(handshake_flow, "request", None)
        if req is None:
            return True
        host = getattr(req, "pretty_host", None) or getattr(req, "host", "") or ""
        port = getattr(req, "port", None)
        host_port = "{}:{}".format(host, port) if port else host

        # Never capture wsieve's own UI/ingest traffic if routed through proxy
        if self.wsieve_url and host_port and host_port in self.wsieve_url:
            return False
        if not self.target_host:
            return True
        patterns = [p.strip() for p in self.target_host.split(",") if p.strip()]
        return any(p in host_port for p in patterns)

    def _emit(self, event_dict: Dict[str, Any]) -> None:
        if self.store is not None:
            kind = event_dict["kind"]
            if kind == "ws":
                raw_val = (
                    base64.b64decode(event_dict["raw_b64"])
                    if "raw_b64" in event_dict
                    else event_dict["raw"]
                )
                self.store.ingest_ws(
                    raw_val,
                    direction=event_dict["direction"],
                    flow_id=event_dict["flow_id"],
                    ts_ns=event_dict["ts_ns"],
                    is_binary=event_dict.get("is_binary", False),
                )
            elif kind == "xmlrpc":
                self.store.ingest_xmlrpc(
                    event_dict["raw"],
                    is_request=event_dict["is_request"],
                    flow_id=event_dict["flow_id"],
                    ts_ns=event_dict["ts_ns"],
                )
            elif kind == "http":
                self.store.ingest_http(
                    method=event_dict["method"],
                    path=event_dict["path"],
                    raw=event_dict["raw"],
                    is_request=event_dict["is_request"],
                    flow_id=event_dict["flow_id"],
                    status=event_dict.get("status"),
                    content_type=event_dict.get("content_type", ""),
                    ts_ns=event_dict["ts_ns"],
                )
            return

        if not self._sender_started:
            self._start_sender()
        try:
            self._out_queue.put_nowait(event_dict)
        except queue.Full:
            pass

    def websocket_message(self, flow: Any) -> None:
        if not self._matches_target(flow):
            return
        ws_data = getattr(flow, "websocket", None)
        messages = getattr(ws_data, "messages", None) if ws_data is not None else getattr(flow, "messages", None)
        if not messages:
            return

        msg = messages[-1]
        ts_ns = time.time_ns()
        raw_content = getattr(msg, "content", b"")
        is_text_attr = getattr(msg, "is_text", None)
        if is_text_attr is not None:
            is_text = bool(is_text_attr)
        else:
            msg_type = getattr(msg, "type", None)
            if msg_type is not None:
                is_text = int(msg_type) == 1  # wsproto Opcode.TEXT (mitmproxy 4.x-6.x)
            else:
                is_text = isinstance(raw_content, str)
        from_client = bool(getattr(msg, "from_client", False))
        flow_id = str(getattr(flow, "id", "ws-mitm"))

        if is_text:
            raw_str = (
                raw_content.decode("utf-8", errors="replace")
                if isinstance(raw_content, (bytes, bytearray))
                else str(raw_content)
            )
            payload_dict: Dict[str, Any] = {
                "kind": "ws",
                "direction": "out" if from_client else "in",
                "flow_id": flow_id,
                "ts_ns": ts_ns,
                "is_binary": False,
                "raw": raw_str,
            }
        else:
            raw_bytes = (
                bytes(raw_content)
                if isinstance(raw_content, (bytes, bytearray))
                else str(raw_content).encode("utf-8")
            )
            payload_dict = {
                "kind": "ws",
                "direction": "out" if from_client else "in",
                "flow_id": flow_id,
                "ts_ns": ts_ns,
                "is_binary": True,
                "raw_b64": base64.b64encode(raw_bytes).decode("ascii"),
            }

        self._emit(payload_dict)

        # Trim older mitmproxy messages to prevent unbounded memory growth on long-lived WS
        if self.max_retained_ws_messages > 0 and len(messages) > self.max_retained_ws_messages:
            del messages[:-self.max_retained_ws_messages]

    def request(self, flow: Any) -> None:
        if not self._matches_target(flow):
            return
        req = getattr(flow, "request", None)
        if req is None:
            return
        ts_ns = time.time_ns()
        flow_id = str(getattr(flow, "id", "http-mitm"))
        method = str(getattr(req, "method", "GET")).upper()
        path = str(getattr(req, "path", "/"))
        headers = getattr(req, "headers", {}) or {}
        ct = str(headers.get("Content-Type") or headers.get("content-type") or "")
        body = getattr(req, "content", None) or getattr(req, "raw_content", b"") or b""
        if isinstance(body, str):
            body = body.encode("utf-8")

        if method == "POST" and _looks_like_xmlrpc(body, ct):
            self._xmlrpc_flows.add(flow_id)
            self._emit({
                "kind": "xmlrpc",
                "is_request": True,
                "flow_id": flow_id,
                "ts_ns": ts_ns,
                "raw": body.decode("utf-8", errors="replace"),
            })
        elif self.capture_http and _should_capture_http(method, path, ct):
            self._emit({
                "kind": "http",
                "is_request": True,
                "method": method,
                "path": path,
                "content_type": ct,
                "flow_id": flow_id,
                "ts_ns": ts_ns,
                "raw": body.decode("utf-8", errors="replace"),
            })

    def response(self, flow: Any) -> None:
        if not self._matches_target(flow):
            return
        req = getattr(flow, "request", None)
        resp = getattr(flow, "response", None)
        if req is None or resp is None:
            return
        ts_ns = time.time_ns()
        flow_id = str(getattr(flow, "id", "http-mitm"))
        method = str(getattr(req, "method", "GET")).upper()
        path = str(getattr(req, "path", "/"))
        headers = getattr(resp, "headers", {}) or {}
        ct = str(headers.get("Content-Type") or headers.get("content-type") or "")
        body = getattr(resp, "content", None) or getattr(resp, "raw_content", b"") or b""
        if isinstance(body, str):
            body = body.encode("utf-8")
        status = int(getattr(resp, "status_code", 200))

        is_xmlrpc = flow_id in self._xmlrpc_flows or (status < 500 and _looks_like_xmlrpc(body, ct))
        self._xmlrpc_flows.discard(flow_id)
        if is_xmlrpc:
            self._emit({
                "kind": "xmlrpc",
                "is_request": False,
                "flow_id": flow_id,
                "ts_ns": ts_ns,
                "raw": body.decode("utf-8", errors="replace"),
            })
        elif self.capture_http and _should_capture_http(method, path, ct):
            self._emit({
                "kind": "http",
                "is_request": False,
                "method": method,
                "path": path,
                "status": status,
                "content_type": ct,
                "flow_id": flow_id,
                "ts_ns": ts_ns,
                "raw": body.decode("utf-8", errors="replace"),
            })


addons = [MitmCaptureAddon()]

from __future__ import annotations

import asyncio
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import aiohttp
from aiohttp import WSMsgType, web
from multidict import CIMultiDict

from wsieve.models import now_ns
from wsieve.store import CaptureStore

HOP_BY_HOP_HEADERS = frozenset({
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "content-encoding",
})

STATIC_EXTENSIONS = (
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

PROXY_STORE_KEY = web.AppKey("proxy_store", CaptureStore)
PROXY_SESSION_KEY = web.AppKey("proxy_session", aiohttp.ClientSession)
PROXY_TARGET_KEY = web.AppKey("proxy_target", str)
PROXY_WS_BASE_KEY = web.AppKey("proxy_ws_base", str)
PROXY_HTTP_CAP_KEY = web.AppKey("proxy_capture_http", bool)
PROXY_SSL_KEY = web.AppKey("proxy_ssl", bool)
PROXY_SEQ_KEY = web.AppKey("proxy_flow_seq", List[int])


def looks_like_xmlrpc(body: bytes, content_type: str = "") -> bool:
    """Return True if an HTTP body appears to be an XML-RPC request or response."""
    if not body:
        return False
    head = body[:512].lstrip()
    if b"<methodCall" in head or b"<methodResponse" in head:
        return True
    ct = content_type.lower()
    if ("text/xml" in ct or "application/xml" in ct) and b"<method" in head:
        return True
    return False


def should_capture_http(method: str, path: str, content_type: str) -> bool:
    """Skip static browser assets while capturing API/JSON/mutation HTTP traffic."""
    clean_path = path.split("?", 1)[0].lower()
    if clean_path.endswith(STATIC_EXTENSIONS):
        return False
    if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        return True
    if "application/json" in content_type.lower():
        return True
    return False


def _derive_ws_base(target_url: str) -> str:
    parsed = urlparse(target_url)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    return "{}://{}".format(scheme, parsed.netloc)


def _filter_request_headers(
    headers: Iterable[Tuple[str, str]],
    target_url: str,
    for_ws: bool = False,
) -> Dict[str, str]:
    parsed = urlparse(target_url)
    target_origin = "{}://{}".format(parsed.scheme, parsed.netloc)
    out: Dict[str, str] = {}
    for k, v in headers:
        kl = k.lower()
        if kl in HOP_BY_HOP_HEADERS or kl == "host":
            continue
        if for_ws and kl.startswith("sec-websocket-"):
            continue
        if kl == "accept-encoding" and not for_ws:
            continue
        if kl == "origin":
            out[k] = target_origin
            continue
        out[k] = v
    if not for_ws:
        out["Accept-Encoding"] = "identity"
    return out


def _filter_response_headers(
    headers: Iterable[Tuple[str, str]],
    target_url: str,
    proxy_host: Optional[str],
) -> CIMultiDict:
    parsed_target = urlparse(target_url)
    target_origin = "{}://{}".format(parsed_target.scheme, parsed_target.netloc)
    out = CIMultiDict()
    for k, v in headers:
        kl = k.lower()
        if kl in HOP_BY_HOP_HEADERS:
            continue
        if kl == "location" and proxy_host and v.startswith(target_origin):
            v = "http://{}{}".format(proxy_host, v[len(target_origin):])
        out.add(k, v)
    return out


def create_proxy_app(
    target_url: str,
    store: CaptureStore,
    capture_http: bool = False,
    ssl_verify: bool = True,
) -> web.Application:
    """Create an aiohttp HTTP + WebSocket reverse proxy feeding CaptureStore."""
    normalized_target = target_url.rstrip("/")
    app = web.Application(client_max_size=16 * 1024 * 1024)
    app[PROXY_STORE_KEY] = store
    app[PROXY_TARGET_KEY] = normalized_target
    app[PROXY_WS_BASE_KEY] = _derive_ws_base(normalized_target)
    app[PROXY_HTTP_CAP_KEY] = capture_http
    app[PROXY_SSL_KEY] = ssl_verify
    app[PROXY_SEQ_KEY] = [0]

    async def on_startup(app_inst: web.Application) -> None:
        connector = aiohttp.TCPConnector(ssl=None if app_inst[PROXY_SSL_KEY] else False)
        app_inst[PROXY_SESSION_KEY] = aiohttp.ClientSession(connector=connector)

    async def on_cleanup(app_inst: web.Application) -> None:
        session = app_inst.get(PROXY_SESSION_KEY)
        if session is not None and not session.closed:
            await session.close()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_route("*", "/{tail:.*}", handle_proxy)
    return app


def _next_flow_id(app: web.Application, prefix: str) -> str:
    counter = app[PROXY_SEQ_KEY]
    counter[0] += 1
    return "{}-{}".format(prefix, counter[0])


async def handle_proxy(request: web.Request) -> web.StreamResponse:
    if request.headers.get("Upgrade", "").lower() == "websocket":
        return await _proxy_websocket(request)
    return await _proxy_http(request)


async def _proxy_websocket(request: web.Request) -> web.WebSocketResponse:
    app = request.app
    store = app[PROXY_STORE_KEY]
    session = app[PROXY_SESSION_KEY]
    upstream_url = "{}{}".format(app[PROXY_WS_BASE_KEY], request.rel_url)
    flow_id = _next_flow_id(app, "ws")

    raw_protos = request.headers.get("Sec-WebSocket-Protocol", "")
    protocols = [p.strip() for p in raw_protos.split(",") if p.strip()]
    fwd_headers = _filter_request_headers(request.headers.items(), app[PROXY_TARGET_KEY], for_ws=True)

    upstream_ws = await session.ws_connect(
        upstream_url,
        headers=fwd_headers,
        protocols=protocols or (),
        heartbeat=30.0,
    )

    client_ws = web.WebSocketResponse(
        protocols=[upstream_ws.protocol] if upstream_ws.protocol else (),
        heartbeat=30.0,
    )
    await client_ws.prepare(request)

    async def pump_client_to_upstream() -> None:
        async for msg in client_ws:
            if msg.type == WSMsgType.TEXT:
                store.ingest_ws(msg.data, direction="out", flow_id=flow_id, ts_ns=now_ns())
                await upstream_ws.send_str(msg.data)
            elif msg.type == WSMsgType.BINARY:
                store.ingest_ws(msg.data, direction="out", flow_id=flow_id, ts_ns=now_ns(), is_binary=True)
                await upstream_ws.send_bytes(msg.data)
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED):
                break
            elif msg.type == WSMsgType.ERROR:
                break

    async def pump_upstream_to_client() -> None:
        async for msg in upstream_ws:
            if msg.type == WSMsgType.TEXT:
                store.ingest_ws(msg.data, direction="in", flow_id=flow_id, ts_ns=now_ns())
                await client_ws.send_str(msg.data)
            elif msg.type == WSMsgType.BINARY:
                store.ingest_ws(msg.data, direction="in", flow_id=flow_id, ts_ns=now_ns(), is_binary=True)
                await client_ws.send_bytes(msg.data)
            elif msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED):
                break
            elif msg.type == WSMsgType.ERROR:
                break

    t_c2u = asyncio.create_task(pump_client_to_upstream())
    t_u2c = asyncio.create_task(pump_upstream_to_client())
    try:
        done, pending = await asyncio.wait(
            [t_c2u, t_u2c],
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        for task in pending:
            try:
                await task
            except asyncio.CancelledError:
                pass
        for task in done:
            # Propagate unexpected errors only via clean shutdown
            task.exception()
    finally:
        if not upstream_ws.closed:
            await upstream_ws.close()
        if not client_ws.closed:
            await client_ws.close()

    return client_ws


async def _proxy_http(request: web.Request) -> web.Response:
    app = request.app
    store = app[PROXY_STORE_KEY]
    session = app[PROXY_SESSION_KEY]
    upstream_url = "{}{}".format(app[PROXY_TARGET_KEY], request.rel_url)

    req_body = await request.read()
    req_ts = now_ns()
    req_ct = request.headers.get("Content-Type", "")
    fwd_headers = _filter_request_headers(request.headers.items(), app[PROXY_TARGET_KEY], for_ws=False)

    is_xmlrpc_req = request.method.upper() == "POST" and looks_like_xmlrpc(req_body, req_ct)
    capture_http = app[PROXY_HTTP_CAP_KEY]
    flow_id = _next_flow_id(app, "http")

    if is_xmlrpc_req:
        store.ingest_xmlrpc(req_body, is_request=True, flow_id=flow_id, ts_ns=req_ts)
    elif capture_http and should_capture_http(request.method, str(request.rel_url), req_ct):
        store.ingest_http(
            method=request.method,
            path=str(request.rel_url),
            raw=req_body,
            is_request=True,
            flow_id=flow_id,
            content_type=req_ct,
            ts_ns=req_ts,
        )

    async with session.request(
        request.method,
        upstream_url,
        headers=fwd_headers,
        data=req_body if req_body else None,
        allow_redirects=False,
    ) as resp:
        resp_body = await resp.read()
        resp_ts = now_ns()
        resp_ct = resp.headers.get("Content-Type", "")

        if is_xmlrpc_req or (resp.status < 500 and looks_like_xmlrpc(resp_body, resp_ct)):
            store.ingest_xmlrpc(resp_body, is_request=False, flow_id=flow_id, ts_ns=resp_ts)
        elif capture_http and should_capture_http(request.method, str(request.rel_url), resp_ct or req_ct):
            store.ingest_http(
                method=request.method,
                path=str(request.rel_url),
                raw=resp_body,
                is_request=False,
                flow_id=flow_id,
                status=resp.status,
                content_type=resp_ct,
                ts_ns=resp_ts,
            )

        resp_headers = _filter_response_headers(
            resp.headers.items(),
            app[PROXY_TARGET_KEY],
            request.headers.get("Host"),
        )
        return web.Response(status=resp.status, body=resp_body, headers=resp_headers)

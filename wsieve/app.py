from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from aiohttp import WSMsgType, web

from wsieve.capture.mock import MockDeviceSource
from wsieve.models import Event, json_dumps, json_loads
from wsieve.store import CaptureStore, FilterSpec

STATIC_DIR = Path(__file__).resolve().parent / "static"


@dataclass(eq=False)
class ClientView:
    ws: web.WebSocketResponse
    filter_spec: FilterSpec = field(default_factory=FilterSpec)
    columns: List[str] = field(default_factory=list)
    limit: int = 800
    last_sent_seq: int = 0
    delta_seq: int = 0


STORE_KEY = web.AppKey("store", CaptureStore)
MOCK_KEY = web.AppKey("mock_source", Optional[MockDeviceSource])
CLIENTS_KEY = web.AppKey("clients", Set[ClientView])
PENDING_KEY = web.AppKey("pending_events", List[Event])
BATCH_KEY = web.AppKey("batch_interval_s", float)
BG_TASKS_KEY = web.AppKey("bg_tasks", List[asyncio.Task])


def create_app(
    store: Optional[CaptureStore] = None,
    mock_source: Optional[MockDeviceSource] = None,
    batch_interval_s: float = 0.08,
) -> web.Application:
    """Create the aiohttp application sharing a single asyncio event loop."""
    app = web.Application()
    capture_store = store or CaptureStore()
    app[STORE_KEY] = capture_store
    app[MOCK_KEY] = mock_source
    app[CLIENTS_KEY] = set()
    app[PENDING_KEY] = []
    app[BATCH_KEY] = batch_interval_s

    def on_new_event(ev: Event) -> None:
        app[PENDING_KEY].append(ev)

    capture_store.add_listener(on_new_event)

    async def broadcast_loop() -> None:
        facet_tick = 0
        try:
            while True:
                await asyncio.sleep(app[BATCH_KEY])
                pending = app[PENDING_KEY]
                if not pending or not app[CLIENTS_KEY]:
                    pending.clear()
                    continue

                batch = list(pending)
                pending.clear()
                facet_tick += 1
                include_facets = (facet_tick % 3) == 0  # refresh facet counts ~4x/sec

                stale: List[ClientView] = []
                stats = capture_store.stats()

                for client in list(app[CLIENTS_KEY]):
                    if client.ws.closed:
                        stale.append(client)
                        continue

                    unseen = [ev for ev in batch if ev.seq > client.last_sent_seq]
                    if unseen:
                        client.last_sent_seq = unseen[-1].seq
                    matched = [ev for ev in unseen if client.filter_spec.matches(ev)]
                    if not matched and not include_facets:
                        continue

                    client.delta_seq += 1
                    msg: Dict[str, Any] = {
                        "kind": "delta",
                        "delta_seq": client.delta_seq,
                        "seq_to": client.last_sent_seq,
                        "stats": stats,
                        "rows": [ev.to_summary_dict(columns=client.columns) for ev in matched],
                    }
                    if include_facets:
                        if _is_unfiltered(client.filter_spec):
                            msg["facets"] = capture_store.get_global_facets()
                        else:
                            msg["facets"] = capture_store.query(
                                filter_spec=client.filter_spec,
                                columns=client.columns,
                                limit=1,
                            )["facets"]

                    try:
                        await client.ws.send_str(json_dumps(msg))
                    except Exception:
                        stale.append(client)

                for client in stale:
                    app[CLIENTS_KEY].discard(client)
        except asyncio.CancelledError:
            return

    async def on_startup(app_inst: web.Application) -> None:
        tasks: List[asyncio.Task] = []
        tasks.append(asyncio.create_task(broadcast_loop()))
        src = app_inst[MOCK_KEY]
        if src is not None:
            src.seed_initial(capture_store, count=24)
            tasks.append(asyncio.create_task(src.run(capture_store)))
        app_inst[BG_TASKS_KEY] = tasks

    async def on_cleanup(app_inst: web.Application) -> None:
        for task in app_inst[BG_TASKS_KEY]:
            task.cancel()
        for task in app_inst[BG_TASKS_KEY]:
            try:
                await task
            except asyncio.CancelledError:
                pass
        for client in list(app_inst[CLIENTS_KEY]):
            if not client.ws.closed:
                await client.ws.close()
        app_inst[CLIENTS_KEY].clear()

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    # Routes
    app.router.add_get("/", handle_index)
    app.router.add_get("/ws", handle_ws)
    app.router.add_get("/api/stats", handle_stats)
    app.router.add_get("/api/event/{seq}", handle_event_detail)
    app.router.add_get("/api/diff", handle_diff)
    app.router.add_post("/api/control", handle_control)
    app.router.add_post("/api/ingest", handle_ingest)
    app.router.add_get("/api/export", handle_export)
    app.router.add_static("/static", STATIC_DIR, show_index=False)

    return app


def _is_unfiltered(spec: FilterSpec) -> bool:
    return (
        spec.protocol == "all"
        and not spec.equals
        and not spec.not_equals
        and not spec.search
        and spec.time_min_ms is None
        and spec.time_max_ms is None
    )


async def handle_index(_request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC_DIR / "index.html")


async def handle_stats(request: web.Request) -> web.Response:
    store = request.app[STORE_KEY]
    return web.Response(text=json_dumps(store.stats()), content_type="application/json")


async def handle_event_detail(request: web.Request) -> web.Response:
    store = request.app[STORE_KEY]
    try:
        seq = int(request.match_info["seq"])
    except ValueError:
        return web.json_response({"error": "invalid seq"}, status=400)

    ev = store.get_event(seq)
    if ev is None:
        return web.json_response({"error": "event not found"}, status=404)

    prev = store.find_previous_similar(seq)
    diff_prev = store.diff_events(prev.seq, seq) if prev is not None else None

    body = {
        "event": ev.to_full_dict(),
        "prev_similar_seq": prev.seq if prev is not None else None,
        "diff_prev": diff_prev,
    }
    return web.Response(text=json_dumps(body), content_type="application/json")


async def handle_diff(request: web.Request) -> web.Response:
    store = request.app[STORE_KEY]
    try:
        seq_a = int(request.rel_url.query["a"])
        seq_b = int(request.rel_url.query["b"])
    except (KeyError, ValueError):
        return web.json_response({"error": "query params 'a' and 'b' must be integers"}, status=400)

    diff = store.diff_events(seq_a, seq_b)
    if diff is None:
        return web.json_response({"error": "one or both events not found"}, status=404)

    return web.Response(text=json_dumps(diff), content_type="application/json")


async def handle_control(request: web.Request) -> web.Response:
    store = request.app[STORE_KEY]
    mock_src = request.app[MOCK_KEY]
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "invalid json"}, status=400)

    action = data.get("action")
    if "paused" in data:
        store.set_paused(bool(data["paused"]))
    elif action == "clear":
        store.clear()
        request.app[PENDING_KEY].clear()
        await _broadcast_snapshots(request.app)
    elif action == "emit_rpc":
        if mock_src is None:
            return web.json_response({"error": "mock source not active"}, status=400)
        asyncio.create_task(mock_src.emit_xmlrpc_interaction(store))
    else:
        return web.json_response({"error": "unknown control action"}, status=400)

    return web.Response(text=json_dumps({"ok": True, "stats": store.stats()}), content_type="application/json")


async def handle_export(request: web.Request) -> web.Response:
    store = request.app[STORE_KEY]
    payload = store.export_jsonl()
    return web.Response(
        text=payload,
        content_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="wsieve-capture.jsonl"'},
    )


async def handle_ingest(request: web.Request) -> web.Response:
    """Accept captured events from external capture adapters (e.g. standalone mitmdump)."""
    store = request.app[STORE_KEY]
    try:
        body = await request.text()
        data = json_loads(body)
    except Exception:
        return web.json_response({"error": "invalid json"}, status=400)

    items = data if isinstance(data, list) else data.get("events", [data])
    ingested = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "ws")
        flow_id = str(item.get("flow_id") or "ext-0")
        ts_ns = item.get("ts_ns")
        ts_val = int(ts_ns) if ts_ns is not None else None
        raw = item.get("raw")
        if raw is None and "raw_b64" in item:
            raw = base64.b64decode(item["raw_b64"])
        elif raw is None and "payload" in item:
            raw = json_dumps(item["payload"])

        if kind == "ws":
            ev = store.ingest_ws(
                raw if raw is not None else "",
                direction=str(item.get("direction") or "in"),
                flow_id=flow_id,
                ts_ns=ts_val,
                is_binary=bool(item.get("is_binary", False)),
            )
            if ev is not None:
                ingested += 1
        elif kind == "xmlrpc":
            ev = store.ingest_xmlrpc(
                raw if raw is not None else "",
                is_request=bool(item.get("is_request", True)),
                flow_id=flow_id,
                ts_ns=ts_val,
            )
            if ev is not None:
                ingested += 1
        elif kind == "http":
            ev = store.ingest_http(
                method=str(item.get("method") or "GET"),
                path=str(item.get("path") or "/"),
                raw=raw if raw is not None else "",
                is_request=bool(item.get("is_request", True)),
                flow_id=flow_id,
                status=int(item["status"]) if item.get("status") is not None else None,
                content_type=str(item.get("content_type") or ""),
                ts_ns=ts_val,
            )
            if ev is not None:
                ingested += 1

    return web.Response(text=json_dumps({"ok": True, "ingested": ingested}), content_type="application/json")


async def _send_snapshot(store: CaptureStore, client: ClientView) -> None:
    watermark_seq = store.last_seq()
    client.last_sent_seq = watermark_seq
    client.delta_seq = 0
    res = store.query(
        filter_spec=client.filter_spec,
        columns=client.columns,
        limit=client.limit,
        tail=True,
    )
    msg = {
        "kind": "snapshot",
        "watermark_seq": watermark_seq,
        "stats": store.stats(),
        "total_matching": res["total_matching"],
        "rows": res["rows"],
        "facets": res["facets"],
    }
    if not client.ws.closed:
        await client.ws.send_str(json_dumps(msg))


async def _broadcast_snapshots(app: web.Application) -> None:
    store = app[STORE_KEY]
    for client in list(app[CLIENTS_KEY]):
        if not client.ws.closed:
            await _send_snapshot(store, client)


async def handle_ws(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=25.0)
    await ws.prepare(request)

    store = request.app[STORE_KEY]
    client = ClientView(ws=ws)
    request.app[CLIENTS_KEY].add(client)

    try:
        await _send_snapshot(store, client)

        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    payload = json_loads(msg.data)
                except Exception:
                    continue
                action = payload.get("action")
                if action == "set_view":
                    client.filter_spec = FilterSpec.from_dict(payload.get("filter"))
                    cols = payload.get("columns") or []
                    client.columns = [str(c) for c in cols]
                    limit = payload.get("limit")
                    if isinstance(limit, int) and 10 <= limit <= 5000:
                        client.limit = limit
                    await _send_snapshot(store, client)
                elif action == "refresh":
                    await _send_snapshot(store, client)
            elif msg.type == WSMsgType.ERROR:
                break
    finally:
        request.app[CLIENTS_KEY].discard(client)

    return ws

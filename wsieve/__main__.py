from __future__ import annotations

import argparse
import asyncio
import inspect
import signal
import threading
from pathlib import Path
from typing import List, Optional

from aiohttp import web

from wsieve.app import create_app
from wsieve.capture.mock import MockDeviceSource
from wsieve.capture.proxy import create_proxy_app
from wsieve.store import CaptureStore


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="wsieve",
        description="Inspect and visualize WebSocket JSON, XML-RPC, and HTTP API traffic.",
    )
    parser.add_argument("--host", default="127.0.0.1", help="UI bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8080, help="UI bind port (default: 8080)")

    # Live reverse proxy (built-in, zero extra deps)
    parser.add_argument(
        "--target",
        default=None,
        help="Target device/app base URL to reverse-proxy (e.g. http://192.168.1.50:80)",
    )
    parser.add_argument(
        "--proxy-host",
        default="127.0.0.1",
        help="Reverse proxy bind host (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--proxy-port",
        type=int,
        default=8081,
        help="Reverse proxy bind port (default: 8081)",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS certificate verification when --target uses https://",
    )
    parser.add_argument(
        "--capture-http",
        action="store_true",
        help="Also capture JSON/mutation HTTP API traffic alongside WS and XML-RPC",
    )

    # Optional in-process mitmproxy forward proxy
    parser.add_argument(
        "--mitm-port",
        type=int,
        default=None,
        help="Start in-process mitmproxy DumpMaster forward proxy on this port (requires mitmproxy)",
    )
    parser.add_argument(
        "--mitm-target",
        default=None,
        help="Optional host substring filter for --mitm-port",
    )

    # Replay & mock options
    parser.add_argument(
        "--load",
        default=None,
        help="Load an exported .jsonl capture file on startup",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        default=None,
        help="Enable built-in mock generator (default: enabled only when no live/load source is given)",
    )
    parser.add_argument(
        "--no-mock",
        action="store_false",
        dest="mock",
        help="Disable mock generator (e.g. when receiving events via /api/ingest or standalone mitmdump)",
    )
    parser.add_argument(
        "--rate",
        type=float,
        default=15.0,
        help="Mock WebSocket message rate in msg/s (default: 15.0)",
    )
    parser.add_argument(
        "--max-events",
        type=int,
        default=100000,
        help="In-memory ring buffer capacity (default: 100000)",
    )
    return parser.parse_args()


async def run_all(args: argparse.Namespace) -> None:
    store = CaptureStore(max_events=args.max_events)

    if args.load:
        text = Path(args.load).read_text(encoding="utf-8")
        loaded = store.load_jsonl(text)
        print("Loaded {} events from {}".format(loaded, args.load))

    use_mock = args.mock
    if use_mock is None:
        use_mock = not (args.target or args.mitm_port or args.load)

    mock_source = MockDeviceSource(rate_hz=args.rate) if use_mock else None
    ui_app = create_app(store=store, mock_source=mock_source)

    runners: List[web.AppRunner] = []
    bg_tasks: List[asyncio.Task] = []

    ui_runner = web.AppRunner(ui_app)
    await ui_runner.setup()
    runners.append(ui_runner)
    await web.TCPSite(ui_runner, args.host, args.port).start()
    print("wsieve UI listening on http://{}:{}".format(args.host, args.port))

    if args.target:
        proxy_app = create_proxy_app(
            target_url=args.target,
            store=store,
            capture_http=args.capture_http,
            ssl_verify=not args.insecure,
        )
        proxy_runner = web.AppRunner(proxy_app)
        await proxy_runner.setup()
        runners.append(proxy_runner)
        await web.TCPSite(proxy_runner, args.proxy_host, args.proxy_port).start()
        print(
            "wsieve reverse proxy listening on http://{}:{} -> {}".format(
                args.proxy_host, args.proxy_port, args.target
            )
        )

    mitm_master: Optional[object] = None
    mitm_thread: Optional[threading.Thread] = None
    if args.mitm_port is not None:
        try:
            from mitmproxy import options as mitm_options  # type: ignore
            from mitmproxy.tools.dump import DumpMaster  # type: ignore
        except ImportError as exc:
            raise SystemExit(
                "In-process --mitm-port requires `mitmproxy` in this Python environment.\n"
                "Alternatively, run standalone mitmdump against wsieve --no-mock:\n"
                "  mitmdump -p {} -s wsieve/capture/mitm.py --set wsieve_url=http://{}:{}".format(
                    args.mitm_port, args.host, args.port
                )
            ) from exc

        from wsieve.capture.mitm import MitmCaptureAddon

        connect_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
        wsieve_url = "http://{}:{}".format(connect_host, args.port)
        opts = mitm_options.Options(listen_host="127.0.0.1", listen_port=args.mitm_port)

        if inspect.iscoroutinefunction(DumpMaster.run):
            # mitmproxy 7+: DumpMaster.run() is async and shares aiohttp's loop
            mitm_master = DumpMaster(opts, with_termlog=False, with_dumper=False)
            addon = MitmCaptureAddon(
                store=store,
                target_host=args.mitm_target,
                capture_http=args.capture_http,
                wsieve_url=wsieve_url,
            )
            mitm_master.addons.add(addon)  # type: ignore[attr-defined]
            bg_tasks.append(asyncio.create_task(mitm_master.run()))  # type: ignore[attr-defined]
        else:
            # mitmproxy 4.x-6.x: DumpMaster.run() is synchronous and needs its own
            # event loop/thread plus an explicit ProxyServer.
            from mitmproxy.proxy import config as mitm_proxy_config  # type: ignore
            from mitmproxy.proxy.server import ProxyServer  # type: ignore

            ready = threading.Event()
            holder: List[object] = []

            def _run_sync_mitm() -> None:
                mitm_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(mitm_loop)
                master = DumpMaster(opts, with_termlog=False, with_dumper=False)
                master.server = ProxyServer(mitm_proxy_config.ProxyConfig(opts))
                addon = MitmCaptureAddon(
                    store=None,
                    target_host=args.mitm_target,
                    capture_http=args.capture_http,
                    wsieve_url=wsieve_url,
                )
                master.addons.add(addon)
                holder.append(master)
                ready.set()
                try:
                    master.run()
                finally:
                    if not mitm_loop.is_closed():
                        mitm_loop.close()

            mitm_thread = threading.Thread(target=_run_sync_mitm, name="wsieve-mitm", daemon=True)
            mitm_thread.start()
            ready.wait(timeout=5.0)
            if holder:
                mitm_master = holder[0]

        print("wsieve mitmproxy forward proxy listening on 127.0.0.1:{}".format(args.mitm_port))

    if use_mock:
        print("Mock generator active at {} msg/s".format(args.rate))
    elif not args.target and args.mitm_port is None and not args.load:
        print("Waiting for events via POST http://{}:{}/api/ingest".format(args.host, args.port))

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        await stop_event.wait()
    finally:
        if mitm_master is not None:
            mitm_master.shutdown()  # type: ignore[attr-defined]
        if mitm_thread is not None:
            mitm_thread.join(timeout=3.0)
        for task in bg_tasks:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        for runner in reversed(runners):
            await runner.cleanup()


def main() -> None:
    args = parse_args()
    try:
        asyncio.run(run_all(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

# AGENTS.md

Project-specific constraints and conventions for `wsieve`. See `README.md` for usage and layout.

## Runtime & Compatibility
- Target **Python 3.8+** (`from __future__ import annotations`).
- System `mitmproxy` in this environment may be **4.0.4**. Keep `wsieve/capture/mitm.py` and `wsieve/__main__.py` compatible with both:
  - **4.x–6.x**: `flow.handshake_flow.request`, `flow.messages`, integer `msg.type` (`1` = TEXT), synchronous `DumpMaster.run()` with explicit `ProxyServer(ProxyConfig(opts))` in its own thread/loop.
  - **7+/10+**: `flow.request`, `flow.websocket.messages`, `msg.is_text`, async `DumpMaster.run()` on the shared loop.

## Architecture Invariants
- `wsieve/capture/mitm.py` must stay **self-contained** (stdlib only at runtime — do not import `wsieve` or `aiohttp`) so it works under standalone `mitmdump -s`.
- `CaptureStore` is **not** thread-safe. All mutations must happen on `aiohttp`'s event loop (the threaded sync `DumpMaster` path ships events via `POST /api/ingest`).
- Frontend (`wsieve/static/`) is vanilla JS/CSS with **no build step or bundler**; `wsieve/app.py` broadcasts batched deltas over `/ws`.

## Verification
```bash
python3 -m unittest discover -s tests -v
```

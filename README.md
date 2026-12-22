# wsieve

Interactive WebSocket JSON, XML-RPC, and HTTP API inspector with field-facet filtering, pinned column projection, structural JSON diffing, and unified timestamp correlation.

## Live Traffic Capture

### Option 1: Built-in Reverse Proxy (Zero Extra Dependencies)
Best when your device web GUI runs over `http://` + `ws://` (and uses relative URLs or `window.location.host`):

```bash
python3 -m wsieve --target http://192.168.1.50:80 --proxy-port 8081 --port 8080
```

- Open the **device GUI** through `http://127.0.0.1:8081`
- Open the **wsieve inspector** at `http://127.0.0.1:8080`
- Add `--capture-http` to also record JSON/mutation HTTP API calls alongside WebSocket frames and XML-RPC.
- Add `--insecure` if `--target` uses `https://` with a self-signed certificate.

### Option 2: External `mitmdump` Forward Proxy (for `https://` / `wss://` or hardcoded device IPs)
Start `wsieve` in ingest mode:

```bash
python3 -m wsieve --no-mock --port 8080
```

Then run `mitmdump` (from any Python/pipx/container installation) with the included addon:

```bash
mitmdump -p 8888 -s wsieve/capture/mitm.py \
  --set wsieve_url=http://127.0.0.1:8080 \
  --set wsieve_target=192.168.1.50
```

### Option 3: Replay Saved Capture

```bash
python3 -m wsieve --load wsieve-capture.jsonl --port 8080
```

### Option 4: Mock Demo Mode

```bash
python3 -m wsieve --rate 15 --port 8080
```

## Project Layout

```text
wsieve/
├── pyproject.toml
├── requirements.txt
├── wsieve/
│   ├── __main__.py          # CLI entrypoint (UI + reverse proxy + mitmproxy + replay)
│   ├── app.py               # Single-loop aiohttp server (REST, /api/ingest, /ws)
│   ├── models.py            # Event model, wildcard JSON flattening, XML-RPC normalization
│   ├── store.py             # Ring-buffer CaptureStore, facet index, filters, diffing
│   ├── capture/
│   │   ├── proxy.py         # Built-in aiohttp HTTP + WebSocket reverse proxy
│   │   ├── mitm.py          # mitmproxy addon (in-process DumpMaster or standalone mitmdump)
│   │   └── mock.py          # Mock device WS + LED array + XML-RPC generator
│   └── static/
│       ├── index.html       # 3-pane DevTools-style UI
│       ├── styles.css
│       └── js/
│           ├── main.js      # Central state, WebSocket stream, seq continuity, controls
│           ├── facets.js    # Field/value facet explorer (==, !=, +Col)
│           ├── table.js     # Unified WS + XML-RPC + HTTP timeline & pinned columns
│           ├── inspector.js # Interactive JSON tree with inline filter/pin actions
│           └── diff.js      # Structural JSON diff table
└── tests/
    ├── test_store.py
    ├── test_app.py
    └── test_capture.py
```

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```

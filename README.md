# wsieve

Interactive WebSocket JSON, XML-RPC, and HTTP API inspector with field-facet filtering, pinned column projection, structural JSON diffing, and unified timestamp correlation.

## Quick Start

Install dependencies:

```bash
pip install -r requirements.txt
```

Run in demo mode with mock traffic:

```bash
python3 -m wsieve --rate 15 --port 8080
```

Open the inspector UI at `http://127.0.0.1:8080`.

## Live Traffic Capture

`wsieve` supports two capture modes depending on your target app:

| Mode | Best For | Browser/Client Setup |
| --- | --- | --- |
| Built-in reverse proxy (`--target`) | Single-origin `http://`/`ws://` (or `https://` with relative URLs / `window.location.host`) | Open `http://127.0.0.1:8081` (no proxy config or CA cert needed) |
| `mitmproxy` forward proxy (`--mitm-port` or `mitmdump`) | `https://`/`wss://`, hardcoded IPs/hosts, or multi-origin apps | Point client/browser proxy at `127.0.0.1:8888`, then open the real URL |

### Option 1: Built-in Reverse Proxy (Zero Extra Dependencies)

```bash
python3 -m wsieve --target http://192.168.1.50:80 --proxy-port 8081 --port 8080
```

- Open the **target app** at `http://127.0.0.1:8081`.
- Open the **wsieve inspector** at `http://127.0.0.1:8080`.
- Add `--capture-http` to also capture JSON/mutation HTTP API calls alongside WebSocket frames and XML-RPC.
- Add `--insecure` if `--target` uses `https://` with a self-signed certificate.

### Option 2: `mitmproxy` Forward Proxy

With `mitmproxy`, you don't pass the destination URL as a proxy target — you point your **client/browser** at `127.0.0.1:8888` and visit the real server URL normally. `--mitm-target` / `wsieve_target` is an optional host **filter** to ignore unrelated traffic.

#### In-process (`--mitm-port`)

Single command (works with both `mitmproxy` 4.x–6.x and 7+/10+):

```bash
python3 -m wsieve --port 8080 --mitm-port 8888 --capture-http --mitm-target 192.168.1.50
```

#### Standalone `mitmdump`

Useful when `mitmdump` lives in a separate Python/pipx/container installation (e.g., a newer version than your system package):

```bash
# Terminal 1: wsieve UI in ingest mode
python3 -m wsieve --no-mock --port 8080

# Terminal 2: mitmdump with the self-contained addon
mitmdump -p 8888 -s wsieve/capture/mitm.py \
  --set wsieve_url=http://127.0.0.1:8080 \
  --set wsieve_target=192.168.1.50 \
  --set wsieve_capture_http=true
```

#### Routing Traffic Through `mitmproxy`

- **`curl`:**
  ```bash
  curl -x http://127.0.0.1:8888 -k https://httpbin.org/get
  ```
- **Chrome / Chromium (isolated profile):**
  ```bash
  google-chrome --proxy-server=http://127.0.0.1:8888 --user-data-dir=/tmp/wsieve-chrome
  ```
- **CLI tools / scripts:**
  ```bash
  HTTPS_PROXY=http://127.0.0.1:8888 HTTP_PROXY=http://127.0.0.1:8888 your-command
  ```

#### HTTPS Certificates

To intercept `https://` / `wss://` traffic, clients must trust `mitmproxy`'s generated CA cert (`~/.mitmproxy/mitmproxy-ca-cert.pem`):

- Open `http://mitm.it` in the proxied browser and install the certificate, **or**
- Use `-k` (`curl`) / `--ignore-certificate-errors` (temporary test Chrome) for quick throwaway tests.

#### Optional: `mitmdump` Reverse-Proxy Mode

If you want to pass a single target URL directly to `mitmdump` instead of configuring client proxy settings:

```bash
mitmdump -p 8888 --mode reverse:https://httpbin.org -s wsieve/capture/mitm.py \
  --set wsieve_url=http://127.0.0.1:8080 \
  --set wsieve_capture_http=true
```

### Option 3: Replay Saved Capture

```bash
python3 -m wsieve --load wsieve-capture.jsonl --port 8080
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
│   │   ├── mitm.py          # Self-contained mitmproxy addon (in-process or standalone mitmdump)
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

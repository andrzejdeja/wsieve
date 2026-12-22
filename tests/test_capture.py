import base64
import unittest
import xmlrpc.client
from types import SimpleNamespace

from aiohttp import WSMsgType, web
from aiohttp.test_utils import TestClient, TestServer

from wsieve.app import create_app
from wsieve.capture.mitm import MitmCaptureAddon
from wsieve.capture.proxy import create_proxy_app
from wsieve.store import CaptureStore


class TestReverseProxyCapture(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        # Upstream mock device server (HTML + XML-RPC + JSON API + WS echo)
        self.upstream_app = web.Application()

        async def handle_index(_req: web.Request) -> web.Response:
            return web.Response(text="<html>device ui</html>", content_type="text/html")

        async def handle_rpc(req: web.Request) -> web.Response:
            raw = await req.read()
            params, method = xmlrpc.client.loads(raw)
            resp_xml = xmlrpc.client.dumps(
                ({"ok": True, "method": method, "arg": params[0]},),
                methodresponse=True,
            )
            return web.Response(text=resp_xml, content_type="text/xml")

        async def handle_api(req: web.Request) -> web.Response:
            data = await req.json()
            return web.json_response({"echo": data, "status": "applied"})

        async def handle_ws(req: web.Request) -> web.WebSocketResponse:
            ws = web.WebSocketResponse()
            await ws.prepare(req)
            await ws.send_str('{"type":"telemetry","data":{"temp":21.5}}')
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await ws.send_str('{"type":"ack","echo":' + msg.data + "}")
                elif msg.type == WSMsgType.BINARY:
                    await ws.send_bytes(msg.data)
            return ws

        self.upstream_app.router.add_get("/", handle_index)
        self.upstream_app.router.add_post("/RPC2", handle_rpc)
        self.upstream_app.router.add_post("/api/cmd", handle_api)
        self.upstream_app.router.add_get("/ws", handle_ws)

        self.upstream_server = TestServer(self.upstream_app)
        await self.upstream_server.start_server()
        self.target_url = "http://{}:{}".format(
            self.upstream_server.host, self.upstream_server.port
        )

        self.store = CaptureStore()
        self.proxy_app = create_proxy_app(
            target_url=self.target_url,
            store=self.store,
            capture_http=True,
        )
        self.proxy_client = TestClient(TestServer(self.proxy_app))
        await self.proxy_client.start_server()

    async def asyncTearDown(self) -> None:
        await self.proxy_client.close()
        await self.upstream_server.close()

    async def test_proxy_http_xmlrpc_and_ws_capture(self) -> None:
        # 1. Static HTML asset should pass through without polluting CaptureStore
        idx = await self.proxy_client.get("/")
        self.assertEqual(idx.status, 200)
        self.assertIn("device ui", await idx.text())
        self.assertEqual(self.store.stats()["total_stored"], 0)

        # 2. XML-RPC call through proxy
        req_xml = xmlrpc.client.dumps(("boost",), methodname="device.setMode")
        rpc_resp = await self.proxy_client.post(
            "/RPC2",
            data=req_xml,
            headers={"Content-Type": "text/xml"},
        )
        self.assertEqual(rpc_resp.status, 200)
        rpc_out, _ = xmlrpc.client.loads(await rpc_resp.text())
        self.assertTrue(rpc_out[0]["ok"])

        # 3. JSON HTTP API call through proxy
        api_resp = await self.proxy_client.post("/api/cmd", json={"power": True})
        self.assertEqual(api_resp.status, 200)
        self.assertEqual((await api_resp.json())["status"], "applied")

        # 4. Bidirectional WebSocket (text JSON + binary) through proxy
        async with self.proxy_client.ws_connect("/ws") as ws:
            first = await ws.receive_json()
            self.assertEqual(first["type"], "telemetry")
            await ws.send_str('{"cmd":"ping"}')
            ack = await ws.receive_json()
            self.assertEqual(ack["type"], "ack")
            await ws.send_bytes(b"\x01\x02\x03")
            echoed = await ws.receive_bytes()
            self.assertEqual(echoed, b"\x01\x02\x03")

        res = self.store.query()
        # 2 xmlrpc + 2 http + 5 ws frames (1 initial + 2 text + 2 binary)
        self.assertEqual(res["total_stored"], 9)
        self.assertEqual(self.store.stats()["parse_errors"], 0)

        protos = [r["protocol"] for r in res["rows"]]
        self.assertEqual(protos.count("xmlrpc"), 2)
        self.assertEqual(protos.count("http"), 2)
        self.assertEqual(protos.count("ws"), 5)


class TestMitmAddonAndIngest(unittest.IsolatedAsyncioTestCase):
    def test_mitm_addon_ws_xmlrpc_and_trim(self) -> None:
        store = CaptureStore()
        addon = MitmCaptureAddon(
            store=store,
            target_host="device.local",
            capture_http=True,
            wsieve_url="http://127.0.0.1:8080",
            max_retained_ws_messages=3,
        )

        # Non-matching host should be ignored
        other_flow = SimpleNamespace(
            id="f0",
            request=SimpleNamespace(pretty_host="example.com", port=443, method="POST", path="/RPC2", headers={}, content=b""),
            websocket=SimpleNamespace(messages=[SimpleNamespace(content='{"type":"ignore"}', is_text=True, from_client=False)]),
        )
        addon.websocket_message(other_flow)
        self.assertEqual(store.stats()["total_stored"], 0)

        # Target WS flow trims messages beyond max_retained_ws_messages
        msgs = [
            SimpleNamespace(content='{"type":"m1"}', is_text=True, from_client=False),
            SimpleNamespace(content='{"type":"m2"}', is_text=True, from_client=True),
            SimpleNamespace(content=b"\xaa\xbb", is_text=False, from_client=False),
            SimpleNamespace(content='{"type":"m4"}', is_text=True, from_client=False),
        ]
        ws_flow = SimpleNamespace(
            id="f1",
            request=SimpleNamespace(pretty_host="device.local", port=80),
            websocket=SimpleNamespace(messages=list(msgs[:1])),
        )
        addon.websocket_message(ws_flow)
        for m in msgs[1:]:
            ws_flow.websocket.messages.append(m)
            addon.websocket_message(ws_flow)

        self.assertEqual(len(ws_flow.websocket.messages), 3)
        self.assertEqual(store.stats()["total_stored"], 4)
        self.assertEqual(store.stats()["parse_errors"], 0)

        # Target XML-RPC request + response
        req_xml = xmlrpc.client.dumps((123,), methodname="device.ping").encode("utf-8")
        resp_xml = xmlrpc.client.dumps((True,), methodresponse=True).encode("utf-8")
        rpc_flow = SimpleNamespace(
            id="f2",
            request=SimpleNamespace(
                pretty_host="device.local",
                port=80,
                method="POST",
                path="/RPC2",
                headers={"Content-Type": "text/xml"},
                content=req_xml,
            ),
            response=SimpleNamespace(
                status_code=200,
                headers={"Content-Type": "text/xml"},
                content=resp_xml,
            ),
        )
        addon.request(rpc_flow)
        addon.response(rpc_flow)
        self.assertEqual(store.stats()["total_stored"], 6)

    def test_mitm_addon_legacy_v4_websocket_flow(self) -> None:
        store = CaptureStore()
        addon = MitmCaptureAddon(
            store=store,
            target_host="device.local",
            capture_http=True,
            wsieve_url="http://127.0.0.1:8080",
        )

        # mitmproxy 4.x puts handshake request on `handshake_flow`, messages on
        # `flow.messages`, and uses integer `type` (1=TEXT, 2=BINARY) with bytes content.
        other_v4_flow = SimpleNamespace(
            id="v4-0",
            handshake_flow=SimpleNamespace(
                request=SimpleNamespace(pretty_host="example.com", port=443)
            ),
            messages=[SimpleNamespace(type=1, from_client=False, content=b'{"type":"ignore"}')],
        )
        addon.websocket_message(other_v4_flow)
        self.assertEqual(store.stats()["total_stored"], 0)

        target_v4_flow = SimpleNamespace(
            id="v4-1",
            handshake_flow=SimpleNamespace(
                request=SimpleNamespace(pretty_host="device.local", port=443)
            ),
            messages=[
                SimpleNamespace(type=1, from_client=False, content=b'{"type":"telemetry","ok":true}'),
            ],
        )
        addon.websocket_message(target_v4_flow)
        target_v4_flow.messages.append(
            SimpleNamespace(type=2, from_client=True, content=b"\x01\x02")
        )
        addon.websocket_message(target_v4_flow)

        rows = store.query()["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["protocol"], "ws")
        self.assertEqual(rows[0]["summary"], "telemetry")
        self.assertEqual(store.get_event(rows[0]["seq"]).payload, {"type": "telemetry", "ok": True})
        self.assertEqual(rows[1]["protocol"], "ws")
        self.assertIn("binary", rows[1]["summary"])

    async def test_api_ingest_and_jsonl_roundtrip(self) -> None:
        store = CaptureStore()
        app = create_app(store=store, mock_source=None)
        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            resp = await client.post(
                "/api/ingest",
                json={
                    "events": [
                        {
                            "kind": "ws",
                            "direction": "in",
                            "flow_id": "ext-ws",
                            "raw": '{"type":"status","data":{"ok":true}}',
                        },
                        {
                            "kind": "ws",
                            "direction": "out",
                            "flow_id": "ext-ws",
                            "is_binary": True,
                            "raw_b64": base64.b64encode(b"\xde\xad").decode("ascii"),
                        },
                        {
                            "kind": "xmlrpc",
                            "is_request": True,
                            "flow_id": "ext-rpc",
                            "raw": xmlrpc.client.dumps(("x",), methodname="sys.info"),
                        },
                    ]
                },
            )
            self.assertEqual(resp.status, 200)
            body = await resp.json()
            self.assertEqual(body["ingested"], 3)
            self.assertEqual(store.stats()["total_stored"], 3)

            exported = store.export_jsonl()
            reloaded = CaptureStore()
            count = reloaded.load_jsonl(exported)
            self.assertEqual(count, 3)
            self.assertEqual(reloaded.stats()["total_stored"], 3)
        finally:
            await client.close()


if __name__ == "__main__":
    unittest.main()

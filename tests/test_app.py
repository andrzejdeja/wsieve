import json
import unittest

from aiohttp.test_utils import AioHTTPTestCase

from wsieve.app import create_app
from wsieve.capture.mock import MockDeviceSource
from wsieve.store import CaptureStore


class TestAppEndpoints(AioHTTPTestCase):
    async def get_application(self):
        store = CaptureStore()
        mock = MockDeviceSource(rate_hz=20.0)
        return create_app(store=store, mock_source=mock, batch_interval_s=0.05)

    async def test_index_and_stats(self) -> None:
        resp = await self.client.get("/")
        self.assertEqual(resp.status, 200)
        html = await resp.text()
        self.assertIn("wsieve", html)

        sresp = await self.client.get("/api/stats")
        self.assertEqual(sresp.status, 200)
        stats = await sresp.json()
        self.assertGreaterEqual(stats["total_stored"], 24)

    async def test_ws_snapshot_filter_and_detail_diff(self) -> None:
        async with self.client.ws_connect("/ws") as ws:
            snap_msg = await ws.receive_json()
            self.assertEqual(snap_msg["kind"], "snapshot")
            self.assertGreaterEqual(len(snap_msg["rows"]), 24)
            self.assertIn("watermark_seq", snap_msg)
            self.assertEqual(snap_msg["watermark_seq"], snap_msg["rows"][-1]["seq"])

            # Wait for a live delta and check delta_seq continuity
            delta_msg = await ws.receive_json()
            while delta_msg.get("kind") != "delta":
                delta_msg = await ws.receive_json()
            self.assertEqual(delta_msg["delta_seq"], 1)
            self.assertGreaterEqual(delta_msg["seq_to"], snap_msg["watermark_seq"])

            first_seq = snap_msg["rows"][0]["seq"]
            last_seq = snap_msg["rows"][-1]["seq"]

            # Test dynamic filter + column projection over WS
            await ws.send_json({
                "action": "set_view",
                "filter": {"protocol": "ws", "equals": {"type": ["telemetry"]}},
                "columns": ["data.zone", "data.sensor.temp_c"],
                "limit": 100,
            })
            filtered_snap = await ws.receive_json()
            while filtered_snap.get("kind") != "snapshot":
                filtered_snap = await ws.receive_json()
            self.assertEqual(filtered_snap["kind"], "snapshot")
            for row in filtered_snap["rows"]:
                self.assertEqual(row["summary"], "telemetry")
                self.assertIn("data.zone", row["cols"])

            # Test event detail + explicit diff REST endpoints
            dresp = await self.client.get("/api/event/{}".format(last_seq))
            self.assertEqual(dresp.status, 200)
            detail = await dresp.json()
            self.assertEqual(detail["event"]["seq"], last_seq)

            diff_resp = await self.client.get("/api/diff?a={}&b={}".format(first_seq, last_seq))
            self.assertEqual(diff_resp.status, 200)
            diff_data = await diff_resp.json()
            self.assertIn("changes", diff_data)

    async def test_control_emit_rpc_and_export(self) -> None:
        resp = await self.client.post("/api/control", json={"action": "emit_rpc"})
        self.assertEqual(resp.status, 200)

        exp = await self.client.get("/api/export")
        self.assertEqual(exp.status, 200)
        text = await exp.text()
        lines = [ln for ln in text.strip().splitlines() if ln]
        self.assertGreaterEqual(len(lines), 24)
        parsed = json.loads(lines[0])
        self.assertIn("payload", parsed)


if __name__ == "__main__":
    unittest.main()

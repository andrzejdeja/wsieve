import unittest
import xmlrpc.client

from wsieve.capture.mock import MockDeviceSource
from wsieve.models import flatten_event_fields, get_by_path
from wsieve.store import CaptureStore, FilterSpec, diff_json


class TestModelsAndStore(unittest.TestCase):
    def test_flatten_and_get_by_path(self) -> None:
        payload = {
            "type": "telemetry",
            "data": {
                "zone": "zone-a",
                "sensor": {"temp_c": 22.5, "active": True},
                "tags": ["fast", "ok"],
                "leds": [{"id": i, "color": "green" if i < 10 else "red"} for i in range(12)],
            },
        }
        flat, flat_multi = flatten_event_fields(payload)
        self.assertEqual(flat["type"], "telemetry")
        self.assertEqual(flat["data.zone"], "zone-a")
        self.assertEqual(flat["data.sensor.temp_c"], "22.5")
        self.assertEqual(flat["data.sensor.active"], "true")
        self.assertEqual(flat["data.tags.$len"], "2")
        self.assertEqual(flat["data.leds.$len"], "12")
        self.assertEqual(flat_multi["data.tags[*]"], frozenset({"fast", "ok"}))
        self.assertEqual(flat_multi["data.leds[*].color"], frozenset({"green", "red"}))

        self.assertEqual(get_by_path(payload, "data.sensor.temp_c"), 22.5)
        self.assertEqual(get_by_path(payload, "data.tags[1]"), "ok")
        self.assertEqual(get_by_path(payload, "data.leds[10].color"), "red")
        self.assertIsNone(get_by_path(payload, "data.leds[99].color"))
        self.assertEqual(
            get_by_path(payload, "data.leds[*].color"),
            ["green"] * 10 + ["red"] * 2,
        )

    def test_wildcard_array_facets_and_filtering(self) -> None:
        store = CaptureStore()
        store.ingest_ws('{"type":"leds","data":{"leds":[{"id":0,"color":"green"},{"id":1,"color":"green"}]}}')
        store.ingest_ws('{"type":"leds","data":{"leds":[{"id":0,"color":"green"},{"id":1,"color":"red"}]}}')

        # Facet counts should count each distinct value once per event
        facets = {f["path"]: {v["value"]: v["count"] for v in f["values"]} for f in store.get_global_facets()}
        self.assertEqual(facets["data.leds[*].color"], {"green": 2, "red": 1})

        # Filter == red matches only the event containing at least one red LED
        res_eq = store.query(
            filter_spec=FilterSpec(equals={"data.leds[*].color": ["red"]}),
            columns=["data.leds[*].color", "data.leds[1].color"],
        )
        self.assertEqual(res_eq["total_matching"], 1)
        self.assertEqual(res_eq["rows"][0]["cols"]["data.leds[*].color"], ["green", "red"])
        self.assertEqual(res_eq["rows"][0]["cols"]["data.leds[1].color"], "red")

        # Filter != red excludes the event containing red
        res_neq = store.query(filter_spec=FilterSpec(not_equals={"data.leds[*].color": ["red"]}))
        self.assertEqual(res_neq["total_matching"], 1)

    def test_facet_filtering_and_projection(self) -> None:
        store = CaptureStore()
        store.ingest_ws('{"type":"type1","data":{"zone":"a","val":10}}')
        store.ingest_ws('{"type":"type2","data":{"zone":"a","val":20}}')
        store.ingest_ws('{"type":"type2","data":{"zone":"b","val":30}}')

        res = store.query(
            filter_spec=FilterSpec(equals={"type": ["type2"], "data.zone": ["b"]}),
            columns=["data.val"],
        )
        self.assertEqual(res["total_matching"], 1)
        self.assertEqual(res["rows"][0]["summary"], "type2")
        self.assertEqual(res["rows"][0]["cols"]["data.val"], 30)

        # Exclude type1
        res_neq = store.query(filter_spec=FilterSpec(not_equals={"type": ["type1"]}))
        self.assertEqual(res_neq["total_matching"], 2)

    def test_ring_buffer_eviction_updates_facets_and_counters(self) -> None:
        store = CaptureStore(max_events=2)
        store.ingest_ws('{"type":"old"}')
        store.ingest_ws('{"type":"keep1"}')
        store.ingest_ws('{"type":"keep2"}')
        store.ingest_ws("not-json-at-all")
        store.set_paused(True)
        store.ingest_ws('{"type":"dropped"}')

        st = store.stats()
        self.assertEqual(st["total_stored"], 2)
        self.assertEqual(st["evicted"], 2)
        self.assertEqual(st["parse_errors"], 1)
        self.assertEqual(st["paused_dropped"], 1)
        self.assertEqual(st["last_seq"], 4)

        facets = {f["path"]: f["values"] for f in store.get_global_facets()}
        type_vals = {v["value"]: v["count"] for v in facets["type"]}
        self.assertNotIn("old", type_vals)
        self.assertEqual(type_vals, {"keep2": 1})

    def test_xmlrpc_correlation_and_latency(self) -> None:
        store = CaptureStore()
        req_xml = xmlrpc.client.dumps(("zone-a", 23.0), methodname="device.setSetpoint")
        resp_xml = xmlrpc.client.dumps(({"ok": True},), methodresponse=True)

        ev_req = store.ingest_xmlrpc(req_xml, is_request=True, flow_id="rpc-1", ts_ns=1_000_000_000)
        ev_resp = store.ingest_xmlrpc(resp_xml, is_request=False, flow_id="rpc-1", ts_ns=1_015_500_000)

        self.assertIsNotNone(ev_req)
        self.assertIsNotNone(ev_resp)
        self.assertEqual(ev_req.summary, "device.setSetpoint")
        self.assertEqual(ev_resp.summary, "device.setSetpoint -> ok")
        self.assertAlmostEqual(ev_resp.latency_ms, 15.5, places=2)

    def test_structural_diff_and_previous_similar(self) -> None:
        store = CaptureStore()
        e1 = store.ingest_ws('{"type":"telemetry","data":{"temp":21.0,"ok":true}}')
        store.ingest_ws('{"type":"heartbeat","data":{"rssi":-60}}')
        e3 = store.ingest_ws('{"type":"telemetry","data":{"temp":21.5,"ok":true,"extra":1}}')

        prev = store.find_previous_similar(e3.seq)
        self.assertIsNotNone(prev)
        self.assertEqual(prev.seq, e1.seq)

        diff = store.diff_events(prev.seq, e3.seq)
        self.assertEqual(diff["summary"]["change"], 1)
        self.assertEqual(diff["summary"]["add"], 1)
        self.assertEqual(diff["path_ops"]["data.temp"], "change")
        self.assertEqual(diff["path_ops"]["data.extra"], "add")

    def test_mock_seed(self) -> None:
        store = CaptureStore()
        mock = MockDeviceSource(rate_hz=15.0)
        mock.seed_initial(store, count=10)
        self.assertEqual(store.stats()["total_stored"], 10)


if __name__ == "__main__":
    unittest.main()

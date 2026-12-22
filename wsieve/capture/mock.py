from __future__ import annotations

import asyncio
import random
import xmlrpc.client
from typing import Any, Dict, List

from wsieve.models import json_dumps, now_ns
from wsieve.store import CaptureStore


class MockDeviceSource:
    """Simulates a device streaming JSON over WebSocket and receiving XML-RPC commands.

    Runs inside the same asyncio event loop as the aiohttp server (no threads).
    XML-RPC requests mutate the simulated device state so subsequent WebSocket
    frames visibly reflect the command that caused the change.
    """

    def __init__(self, rate_hz: float = 15.0, seed: int = 42) -> None:
        self.rate_hz = max(0.5, float(rate_hz))
        self._rng = random.Random(seed)
        self._seq_counter = 0
        self._rpc_counter = 0
        self._uptime_s = 1240

        self._mode = "eco"  # "eco" | "boost" | "standby"
        self._zones: Dict[str, Dict[str, Any]] = {
            "zone-a": {"temp_c": 21.4, "target_c": 22.0, "valve_open": True, "power_w": 420},
            "zone-b": {"temp_c": 20.1, "target_c": 20.0, "valve_open": False, "power_w": 15},
            "zone-c": {"temp_c": 22.8, "target_c": 21.5, "valve_open": False, "power_w": 12},
        }
        self._alarms: List[str] = []
        self._leds: List[Dict[str, Any]] = [
            {"id": idx, "color": "green" if idx < 4 else "off", "on": idx < 4}
            for idx in range(12)
        ]

    def emit_one_ws(self, store: CaptureStore) -> None:
        """Emit a single realistic WS JSON message into the store."""
        self._seq_counter += 1
        roll = self._rng.random()

        if roll < 0.65:
            # High-frequency telemetry per zone
            zone_name = self._rng.choice(["zone-a", "zone-b", "zone-c"])
            z = self._zones[zone_name]
            drift = 0.08 if z["valve_open"] else -0.04
            if self._mode == "boost":
                drift *= 1.8
            elif self._mode == "standby":
                drift = -0.05
            z["temp_c"] = round(z["temp_c"] + drift + self._rng.uniform(-0.05, 0.05), 2)
            should_heat = self._mode != "standby" and z["temp_c"] < z["target_c"]
            z["valve_open"] = should_heat
            z["power_w"] = (
                int(650 if self._mode == "boost" else 410) + self._rng.randint(-18, 18)
                if should_heat
                else self._rng.randint(10, 18)
            )
            payload = {
                "type": "telemetry",
                "device_id": "ctrl-01",
                "msg_seq": self._seq_counter,
                "data": {
                    "zone": zone_name,
                    "mode": self._mode,
                    "sensor": {
                        "temp_c": z["temp_c"],
                        "target_c": z["target_c"],
                        "humidity_pct": round(44.0 + self._rng.uniform(-0.6, 0.6), 1),
                    },
                    "actuator": {
                        "valve_open": z["valve_open"],
                        "power_w": z["power_w"],
                    },
                },
            }
        elif roll < 0.78:
            # Periodic heartbeat noise (ideal to filter out in UI)
            payload = {
                "type": "heartbeat",
                "device_id": "ctrl-01",
                "msg_seq": self._seq_counter,
                "data": {
                    "rssi_dbm": -58 + self._rng.randint(-3, 3),
                    "uptime_s": self._uptime_s,
                    "queue_depth": self._rng.randint(0, 3),
                },
            }
        elif roll < 0.89:
            # Status snapshot
            total_power = sum(z["power_w"] for z in self._zones.values())
            payload = {
                "type": "status",
                "device_id": "ctrl-01",
                "msg_seq": self._seq_counter,
                "data": {
                    "state": "active" if self._mode != "standby" else "idle",
                    "mode": self._mode,
                    "fw_version": "2.4.1",
                    "total_power_w": total_power,
                    "active_alarms": list(self._alarms),
                },
            }
        elif roll < 0.96:
            # 12-element LED array state (exercises [*] wildcard & [idx] array handling)
            led_idx = self._rng.randrange(len(self._leds))
            led = self._leds[led_idx]
            if self._alarms and led_idx == 10:
                led["color"] = "red"
                led["on"] = True
            else:
                led["on"] = self._rng.choice([True, True, False])
                led["color"] = (
                    self._rng.choice(["green", "amber", "blue", "red"])
                    if led["on"]
                    else "off"
                )
            payload = {
                "type": "led_state",
                "device_id": "ctrl-01",
                "msg_seq": self._seq_counter,
                "data": {
                    "panel": "front",
                    "leds": [dict(item) for item in self._leds],
                },
            }
        else:
            # Discrete event
            severity = self._rng.choice(["info", "info", "warn"])
            code = "E_FLOW_LOW" if severity == "warn" else "I_CYCLE_OK"
            if severity == "warn" and code not in self._alarms:
                self._alarms.append(code)
            payload = {
                "type": "event",
                "device_id": "ctrl-01",
                "msg_seq": self._seq_counter,
                "data": {
                    "severity": severity,
                    "code": code,
                    "source": self._rng.choice(["pump", "boiler", "sensor-bus"]),
                    "acknowledged": False,
                },
            }

        store.ingest_ws(
            json_dumps(payload),
            direction="in",
            flow_id="ws-device-1",
            ts_ns=now_ns(),
        )

    async def emit_xmlrpc_interaction(self, store: CaptureStore) -> None:
        """Emit a matched XML-RPC request + response pair and trigger resulting WS change."""
        self._rpc_counter += 1
        flow_id = "rpc-{}".format(self._rpc_counter)

        action = self._rng.choice(["setSetpoint", "setMode", "getDiagnostics", "ackAlarm"])
        if action == "setSetpoint":
            zone = self._rng.choice(["zone-a", "zone-b", "zone-c"])
            new_target = round(self._rng.uniform(19.5, 24.5), 1)
            method = "device.setSetpoint"
            params: tuple = (zone, new_target)
            req_xml = xmlrpc.client.dumps(params, methodname=method)
            store.ingest_xmlrpc(req_xml, is_request=True, flow_id=flow_id, ts_ns=now_ns())

            await asyncio.sleep(self._rng.uniform(0.008, 0.025))
            old_target = self._zones[zone]["target_c"]
            self._zones[zone]["target_c"] = new_target
            resp_xml = xmlrpc.client.dumps(
                ({"ok": True, "zone": zone, "previous_target": old_target, "target_c": new_target},),
                methodresponse=True,
            )
            store.ingest_xmlrpc(resp_xml, is_request=False, flow_id=flow_id, ts_ns=now_ns())

            # Emit a GUI -> device WS confirmation or device status push right after
            await asyncio.sleep(0.03)
            self._emit_status_change(store, reason="setpoint_updated", extra={"zone": zone, "target_c": new_target})

        elif action == "setMode":
            new_mode = self._rng.choice(["eco", "boost", "standby"])
            method = "device.setMode"
            req_xml = xmlrpc.client.dumps((new_mode,), methodname=method)
            store.ingest_xmlrpc(req_xml, is_request=True, flow_id=flow_id, ts_ns=now_ns())

            await asyncio.sleep(self._rng.uniform(0.010, 0.030))
            prev_mode = self._mode
            self._mode = new_mode
            resp_xml = xmlrpc.client.dumps(
                ({"ok": True, "previous_mode": prev_mode, "mode": new_mode},),
                methodresponse=True,
            )
            store.ingest_xmlrpc(resp_xml, is_request=False, flow_id=flow_id, ts_ns=now_ns())

            await asyncio.sleep(0.025)
            self._emit_status_change(store, reason="mode_changed", extra={"previous_mode": prev_mode, "mode": new_mode})

        elif action == "ackAlarm":
            code = self._alarms[0] if self._alarms else "E_FLOW_LOW"
            method = "device.ackAlarm"
            req_xml = xmlrpc.client.dumps((code,), methodname=method)
            store.ingest_xmlrpc(req_xml, is_request=True, flow_id=flow_id, ts_ns=now_ns())

            await asyncio.sleep(self._rng.uniform(0.006, 0.018))
            cleared = code in self._alarms
            if cleared:
                self._alarms.remove(code)
            resp_xml = xmlrpc.client.dumps(
                ({"ok": True, "code": code, "cleared": cleared},),
                methodresponse=True,
            )
            store.ingest_xmlrpc(resp_xml, is_request=False, flow_id=flow_id, ts_ns=now_ns())

        else:
            method = "device.getDiagnostics"
            req_xml = xmlrpc.client.dumps((False,), methodname=method)
            store.ingest_xmlrpc(req_xml, is_request=True, flow_id=flow_id, ts_ns=now_ns())

            await asyncio.sleep(self._rng.uniform(0.012, 0.035))
            diag_payload = {
                "fw_version": "2.4.1",
                "mode": self._mode,
                "alarms": list(self._alarms),
                "blob": xmlrpc.client.Binary(b"\xde\xad\xbe\xef\x01\x02\x03\x04"),
            }
            resp_xml = xmlrpc.client.dumps((diag_payload,), methodresponse=True)
            store.ingest_xmlrpc(resp_xml, is_request=False, flow_id=flow_id, ts_ns=now_ns())

    def _emit_status_change(self, store: CaptureStore, reason: str, extra: Dict[str, Any]) -> None:
        self._seq_counter += 1
        event_payload = {
            "type": "event",
            "device_id": "ctrl-01",
            "msg_seq": self._seq_counter,
            "data": {
                "severity": "info",
                "code": "I_CONFIG_APPLIED",
                "source": "xmlrpc-bridge",
                "reason": reason,
                **extra,
            },
        }
        store.ingest_ws(
            json_dumps(event_payload),
            direction="in",
            flow_id="ws-device-1",
            ts_ns=now_ns(),
        )

    def seed_initial(self, store: CaptureStore, count: int = 24) -> None:
        """Populate an initial batch of messages so the UI has data immediately on load."""
        for _ in range(count):
            self.emit_one_ws(store)

    async def run(self, store: CaptureStore) -> None:
        """Continuously stream mock WS messages and periodic XML-RPC calls."""
        interval = 1.0 / self.rate_hz
        tick = 0
        rpc_every = max(10, int(self.rate_hz * 3.5))  # ~every 3.5 seconds

        try:
            while True:
                tick += 1
                if not store.paused:
                    self._uptime_s += 1 if tick % max(1, int(self.rate_hz)) == 0 else 0
                    self.emit_one_ws(store)
                    if tick % rpc_every == 0:
                        asyncio.create_task(self.emit_xmlrpc_interaction(store))
                await asyncio.sleep(interval)
        except asyncio.CancelledError:
            return

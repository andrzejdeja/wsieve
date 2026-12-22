from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, Iterable, List, Optional, Set, Tuple

from wsieve.models import (
    Event,
    flatten_event_fields,
    format_scalar,
    json_dumps,
    json_loads,
    now_ns,
    parse_xmlrpc_payload,
)

MAX_FACET_CARDINALITY = 200


@dataclass
class FilterSpec:
    """Filter criteria applied across captured events."""

    protocol: str = "all"  # "all" | "ws" | "xmlrpc"
    equals: Dict[str, List[str]] = field(default_factory=dict)
    not_equals: Dict[str, List[str]] = field(default_factory=dict)
    search: str = ""
    time_min_ms: Optional[float] = None
    time_max_ms: Optional[float] = None

    @classmethod
    def from_dict(cls, data: Optional[Dict[str, Any]]) -> "FilterSpec":
        if not data:
            return cls()
        equals_raw = data.get("equals") or {}
        not_equals_raw = data.get("not_equals") or {}
        equals = {
            str(k): [str(v) for v in (vals if isinstance(vals, list) else [vals])]
            for k, vals in equals_raw.items()
            if vals
        }
        not_equals = {
            str(k): [str(v) for v in (vals if isinstance(vals, list) else [vals])]
            for k, vals in not_equals_raw.items()
            if vals
        }
        time_min = data.get("time_min_ms")
        time_max = data.get("time_max_ms")
        return cls(
            protocol=str(data.get("protocol") or "all"),
            equals=equals,
            not_equals=not_equals,
            search=str(data.get("search") or "").strip().lower(),
            time_min_ms=float(time_min) if time_min is not None else None,
            time_max_ms=float(time_max) if time_max is not None else None,
        )

    def matches(self, event: Event) -> bool:
        if self.protocol != "all" and event.protocol != self.protocol:
            return False

        if self.time_min_ms is not None and event.ts_rel_ms < self.time_min_ms:
            return False
        if self.time_max_ms is not None and event.ts_rel_ms > self.time_max_ms:
            return False

        for path, allowed_vals in self.equals.items():
            if not _field_matches_any(event, path, allowed_vals):
                return False

        for path, blocked_vals in self.not_equals.items():
            if _field_matches_any(event, path, blocked_vals):
                return False

        if self.search:
            if self.search in event.summary.lower():
                return True
            for k, v in event.flat.items():
                if self.search in k.lower() or self.search in v.lower():
                    return True
            for k, vals in event.flat_multi.items():
                if self.search in k.lower():
                    return True
                for v in vals:
                    if self.search in v.lower():
                        return True
            return False

        return True


def _field_matches_any(event: Event, path: str, candidates: List[str]) -> bool:
    if path == "$protocol":
        return event.protocol in candidates
    if path == "$direction":
        return event.direction in candidates
    scalar = event.flat.get(path)
    if scalar is not None:
        return scalar in candidates
    multi = event.flat_multi.get(path)
    if multi is not None:
        return not multi.isdisjoint(candidates)
    return False


def diff_json(
    a: Any,
    b: Any,
    path: str = "",
    changes: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """Compute structural JSON diff from `a` (baseline) to `b` (target)."""
    if changes is None:
        changes = []

    if type(a) is not type(b):
        # Allow int/float numeric equality check if both numeric, else treat as change
        if isinstance(a, (int, float)) and not isinstance(a, bool) and isinstance(b, (int, float)) and not isinstance(b, bool):
            if a == b:
                return changes
        changes.append({"op": "change", "path": path or "$", "old": a, "new": b})
        return changes

    if isinstance(a, dict):
        all_keys = list(dict.fromkeys(list(a.keys()) + list(b.keys())))
        for k in all_keys:
            k_str = str(k)
            sub_path = "{}.{}".format(path, k_str) if path else k_str
            in_a = k in a
            in_b = k in b
            if in_a and not in_b:
                changes.append({"op": "remove", "path": sub_path, "old": a[k], "new": None})
            elif in_b and not in_a:
                changes.append({"op": "add", "path": sub_path, "old": None, "new": b[k]})
            else:
                diff_json(a[k], b[k], sub_path, changes)
        return changes

    if isinstance(a, list):
        max_len = max(len(a), len(b))
        for idx in range(max_len):
            sub_path = "{}[{}]".format(path, idx)
            if idx >= len(a):
                changes.append({"op": "add", "path": sub_path, "old": None, "new": b[idx]})
            elif idx >= len(b):
                changes.append({"op": "remove", "path": sub_path, "old": a[idx], "new": None})
            else:
                diff_json(a[idx], b[idx], sub_path, changes)
        return changes

    if a != b:
        changes.append({"op": "change", "path": path or "$", "old": a, "new": b})
    return changes


class CaptureStore:
    """In-memory bounded capture store with path flattening, facet indexing, and diffing."""

    def __init__(self, max_events: int = 100_000) -> None:
        self.max_events = max_events
        self._events: Deque[Event] = deque()
        self._by_seq: Dict[int, Event] = {}
        self._next_seq: int = 1
        self._start_ts_ns: Optional[int] = None
        self._paused: bool = False
        self._evicted_count: int = 0
        self._paused_dropped: int = 0
        self._parse_errors: int = 0

        # Pending XML-RPC requests by flow_id -> (ts_ns, method_name)
        self._pending_xmlrpc: Dict[str, Tuple[int, str]] = {}

        # Global facet counters: path -> Counter[str, int]
        self._facet_counts: Dict[str, Counter] = defaultdict(Counter)
        self._high_card_paths: Set[str] = set()

        # Subscribers notified on new events (async callback or queue)
        self._listeners: List[Callable[[Event], None]] = []

    @property
    def paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool) -> None:
        self._paused = paused

    def add_listener(self, fn: Callable[[Event], None]) -> None:
        self._listeners.append(fn)

    def remove_listener(self, fn: Callable[[Event], None]) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def clear(self) -> None:
        self._events.clear()
        self._by_seq.clear()
        self._pending_xmlrpc.clear()
        self._facet_counts.clear()
        self._high_card_paths.clear()
        self._start_ts_ns = None
        self._next_seq = 1
        self._evicted_count = 0
        self._paused_dropped = 0
        self._parse_errors = 0

    def last_seq(self) -> int:
        return self._next_seq - 1

    def stats(self) -> Dict[str, Any]:
        return {
            "total_stored": len(self._events),
            "next_seq": self._next_seq,
            "last_seq": self._next_seq - 1,
            "max_events": self.max_events,
            "paused": self._paused,
            "evicted": self._evicted_count,
            "paused_dropped": self._paused_dropped,
            "parse_errors": self._parse_errors,
            "facet_paths": len(self._facet_counts) + len(self._high_card_paths),
        }

    def ingest_ws(
        self,
        raw: bytes | str,
        direction: str = "in",
        flow_id: str = "ws-0",
        ts_ns: Optional[int] = None,
        is_binary: bool = False,
    ) -> Optional[Event]:
        """Parse and store a WebSocket frame."""
        if self._paused:
            self._paused_dropped += 1
            return None

        raw_bytes = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
        if is_binary:
            payload: Any = {
                "$binary_bytes": len(raw_bytes),
                "hex_preview": raw_bytes[:64].hex(),
            }
            summary = "binary ({} B)".format(len(raw_bytes))
        else:
            try:
                payload = json_loads(raw_bytes)
                summary = self._derive_ws_summary(payload)
            except Exception:
                self._parse_errors += 1
                text = raw_bytes.decode("utf-8", errors="replace")
                payload = {"$raw_text": text}
                summary = "text ({} B)".format(len(raw_bytes))

        return self._append_event(
            protocol="ws",
            direction=direction,
            flow_id=flow_id,
            summary=summary,
            payload=payload,
            raw_size=len(raw_bytes),
            ts_ns=ts_ns,
        )

    def ingest_http(
        self,
        method: str,
        path: str,
        raw: bytes | str,
        is_request: bool,
        flow_id: str,
        status: Optional[int] = None,
        content_type: str = "",
        ts_ns: Optional[int] = None,
    ) -> Optional[Event]:
        """Parse and store a non-XML-RPC HTTP API request or response."""
        if self._paused:
            self._paused_dropped += 1
            return None

        ts = ts_ns if ts_ns is not None else now_ns()
        raw_bytes = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
        parsed_body: Any = None
        if raw_bytes:
            if "json" in content_type.lower() or raw_bytes.lstrip()[:1] in (b"{", b"["):
                try:
                    parsed_body = json_loads(raw_bytes)
                except Exception:
                    parsed_body = raw_bytes.decode("utf-8", errors="replace")[:1000]
            else:
                parsed_body = raw_bytes.decode("utf-8", errors="replace")[:1000]

        latency_ms: Optional[float] = None
        label = "{} {}".format(method.upper(), path)
        if is_request:
            self._pending_xmlrpc[flow_id] = (ts, label)
            payload: Dict[str, Any] = {
                "kind": "http_request",
                "method": method.upper(),
                "path": path,
                "body": parsed_body,
            }
            summary = label
        else:
            req_info = self._pending_xmlrpc.pop(flow_id, None)
            if req_info is not None:
                req_ts, label = req_info
                latency_ms = max(0.0, (ts - req_ts) / 1_000_000.0)
            payload = {
                "kind": "http_response",
                "method": method.upper(),
                "path": path,
                "status": status,
                "body": parsed_body,
            }
            summary = "{} -> {}".format(label, status if status is not None else "resp")

        return self._append_event(
            protocol="http",
            direction="out" if is_request else "in",
            flow_id=flow_id,
            summary=summary,
            payload=payload,
            raw_size=len(raw_bytes),
            ts_ns=ts,
            latency_ms=latency_ms,
        )

    def ingest_xmlrpc(
        self,
        raw: bytes | str,
        is_request: bool,
        flow_id: str,
        ts_ns: Optional[int] = None,
    ) -> Optional[Event]:
        """Parse and store an XML-RPC HTTP request or response."""
        if self._paused:
            self._paused_dropped += 1
            return None

        ts = ts_ns if ts_ns is not None else now_ns()
        raw_bytes = raw.encode("utf-8") if isinstance(raw, str) else bytes(raw)
        summary, payload = parse_xmlrpc_payload(raw_bytes, is_request=is_request)
        if summary == "xmlrpc_parse_error":
            self._parse_errors += 1
        latency_ms: Optional[float] = None

        if is_request:
            method_name = payload.get("method", "unknown") if isinstance(payload, dict) else "unknown"
            self._pending_xmlrpc[flow_id] = (ts, method_name)
        else:
            req_info = self._pending_xmlrpc.pop(flow_id, None)
            if req_info is not None:
                req_ts, method_name = req_info
                latency_ms = max(0.0, (ts - req_ts) / 1_000_000.0)
                if isinstance(payload, dict):
                    payload["method"] = method_name
                if isinstance(payload, dict) and payload.get("fault"):
                    summary = "{} -> FAULT {}".format(method_name, payload.get("faultCode", ""))
                else:
                    summary = "{} -> ok".format(method_name)

        return self._append_event(
            protocol="xmlrpc",
            direction="out" if is_request else "in",
            flow_id=flow_id,
            summary=summary,
            payload=payload,
            raw_size=len(raw_bytes),
            ts_ns=ts,
            latency_ms=latency_ms,
        )

    def _derive_ws_summary(self, payload: Any) -> str:
        if isinstance(payload, dict):
            for key in ("type", "event", "op", "action", "kind", "topic", "cmd", "method"):
                if key in payload and isinstance(payload[key], (str, int, float, bool)):
                    return format_scalar(payload[key])
            keys = list(payload.keys())[:4]
            return "{" + ", ".join(str(k) for k in keys) + "}"
        if isinstance(payload, list):
            return "[array len={}]".format(len(payload))
        return format_scalar(payload)

    def _append_event(
        self,
        protocol: str,
        direction: str,
        flow_id: str,
        summary: str,
        payload: Any,
        raw_size: int,
        ts_ns: Optional[int] = None,
        latency_ms: Optional[float] = None,
    ) -> Event:
        ts = ts_ns if ts_ns is not None else now_ns()
        if self._start_ts_ns is None:
            self._start_ts_ns = ts
        ts_rel_ms = max(0.0, (ts - self._start_ts_ns) / 1_000_000.0)

        flat, flat_multi = flatten_event_fields(payload)
        seq = self._next_seq
        self._next_seq += 1

        event = Event(
            seq=seq,
            ts_ns=ts,
            ts_rel_ms=ts_rel_ms,
            protocol=protocol,
            direction=direction,
            flow_id=flow_id,
            summary=summary,
            payload=payload,
            raw_size=raw_size,
            latency_ms=latency_ms,
            flat=flat,
            flat_multi=flat_multi,
        )

        # Evict oldest if ring buffer is full
        if len(self._events) >= self.max_events:
            evicted = self._events.popleft()
            self._by_seq.pop(evicted.seq, None)
            self._unindex_event(evicted)
            self._evicted_count += 1

        self._events.append(event)
        self._by_seq[seq] = event
        self._index_event(event)

        for listener in list(self._listeners):
            listener(event)

        return event

    def _index_event(self, event: Event) -> None:
        self._facet_counts["$protocol"][event.protocol] += 1
        self._facet_counts["$direction"][event.direction] += 1
        for path, val in event.flat.items():
            if path in self._high_card_paths:
                continue
            counter = self._facet_counts[path]
            counter[val] += 1
            if len(counter) > MAX_FACET_CARDINALITY:
                self._high_card_paths.add(path)
                self._facet_counts.pop(path, None)
        for path, vals in event.flat_multi.items():
            if path in self._high_card_paths:
                continue
            counter = self._facet_counts[path]
            for val in vals:
                counter[val] += 1
            if len(counter) > MAX_FACET_CARDINALITY:
                self._high_card_paths.add(path)
                self._facet_counts.pop(path, None)

    def _unindex_event(self, event: Event) -> None:
        for special_path, special_val in (("$protocol", event.protocol), ("$direction", event.direction)):
            counter = self._facet_counts.get(special_path)
            if counter is not None:
                counter[special_val] -= 1
                if counter[special_val] <= 0:
                    del counter[special_val]

        for path, val in event.flat.items():
            counter = self._facet_counts.get(path)
            if counter is None:
                continue
            counter[val] -= 1
            if counter[val] <= 0:
                del counter[val]
            if not counter:
                del self._facet_counts[path]

        for path, vals in event.flat_multi.items():
            counter = self._facet_counts.get(path)
            if counter is None:
                continue
            for val in vals:
                counter[val] -= 1
                if counter[val] <= 0:
                    del counter[val]
            if not counter:
                del self._facet_counts[path]

    def get_event(self, seq: int) -> Optional[Event]:
        return self._by_seq.get(seq)

    def query(
        self,
        filter_spec: Optional[FilterSpec] = None,
        columns: Optional[List[str]] = None,
        limit: int = 1000,
        tail: bool = True,
    ) -> Dict[str, Any]:
        """Return matching rows (with projected columns) and facet counts over the matching set."""
        spec = filter_spec or FilterSpec()
        matching: List[Event] = [ev for ev in self._events if spec.matches(ev)]
        total_matching = len(matching)

        if tail and total_matching > limit:
            window = matching[-limit:]
        else:
            window = matching[:limit]

        facets = self._compute_facets(matching)
        return {
            "total_stored": len(self._events),
            "total_matching": total_matching,
            "rows": [ev.to_summary_dict(columns=columns) for ev in window],
            "facets": facets,
        }

    def get_global_facets(self) -> List[Dict[str, Any]]:
        """Return facet summary from the incrementally maintained global index."""
        return self._format_facets(self._facet_counts, self._high_card_paths)

    def _compute_facets(self, events: Iterable[Event]) -> List[Dict[str, Any]]:
        counts: Dict[str, Counter] = defaultdict(Counter)
        high_card: Set[str] = set(self._high_card_paths)

        for ev in events:
            counts["$protocol"][ev.protocol] += 1
            counts["$direction"][ev.direction] += 1
            for path, val in ev.flat.items():
                if path in high_card:
                    continue
                c = counts[path]
                c[val] += 1
                if len(c) > MAX_FACET_CARDINALITY:
                    high_card.add(path)
                    counts.pop(path, None)
            for path, vals in ev.flat_multi.items():
                if path in high_card:
                    continue
                c = counts[path]
                for val in vals:
                    c[val] += 1
                if len(c) > MAX_FACET_CARDINALITY:
                    high_card.add(path)
                    counts.pop(path, None)

        return self._format_facets(counts, high_card)

    def _format_facets(
        self,
        counts_map: Dict[str, Counter],
        high_card: Set[str],
    ) -> List[Dict[str, Any]]:
        def sort_key(path: str) -> Tuple[int, str]:
            priority = {
                "type": 0,
                "method": 1,
                "$protocol": 2,
                "$direction": 3,
                "kind": 4,
            }
            if path in priority:
                return (priority[path], path)
            return (10 + path.count("."), path)

        all_paths = sorted(set(counts_map.keys()) | set(high_card), key=sort_key)
        result: List[Dict[str, Any]] = []
        for path in all_paths:
            if path in high_card and path not in counts_map:
                result.append({
                    "path": path,
                    "high_cardinality": True,
                    "values": [],
                    "total": 0,
                })
                continue
            counter = counts_map[path]
            values = [
                {"value": val, "count": cnt}
                for val, cnt in counter.most_common(50)
            ]
            result.append({
                "path": path,
                "high_cardinality": False,
                "values": values,
                "total": sum(counter.values()),
            })
        return result

    def find_previous_similar(self, seq: int) -> Optional[Event]:
        """Find the closest earlier event with the same protocol and message type/method."""
        target = self._by_seq.get(seq)
        if target is None:
            return None

        target_key = self._similarity_key(target)
        # Walk backwards from target position
        for ev in reversed(self._events):
            if ev.seq >= seq:
                continue
            if self._similarity_key(ev) == target_key:
                return ev
        return None

    def _similarity_key(self, ev: Event) -> Tuple[str, str]:
        if ev.protocol == "xmlrpc":
            method = ev.flat.get("method", "")
            kind = ev.flat.get("kind", "")
            return ("xmlrpc", "{}:{}".format(kind, method))
        msg_type = ev.flat.get("type") or ev.flat.get("event") or ev.summary
        return ("ws", msg_type)

    def diff_events(self, seq_a: int, seq_b: int) -> Optional[Dict[str, Any]]:
        """Return structural JSON diff between baseline event seq_a and target seq_b."""
        ev_a = self._by_seq.get(seq_a)
        ev_b = self._by_seq.get(seq_b)
        if ev_a is None or ev_b is None:
            return None

        changes = diff_json(ev_a.payload, ev_b.payload)
        path_ops: Dict[str, str] = {}
        summary = {"add": 0, "remove": 0, "change": 0}
        for ch in changes:
            op = ch["op"]
            summary[op] = summary.get(op, 0) + 1
            path_ops[ch["path"]] = op

        return {
            "seq_a": seq_a,
            "seq_b": seq_b,
            "summary": summary,
            "changes": changes,
            "path_ops": path_ops,
        }

    def export_jsonl(self) -> str:
        lines = [json_dumps(ev.to_full_dict()) for ev in self._events]
        return "\n".join(lines) + ("\n" if lines else "")

    def load_jsonl(self, text: str) -> int:
        """Load events from an exported JSONL string into the store."""
        loaded = 0
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            item = json_loads(line)
            protocol = str(item.get("protocol") or "ws")
            direction = str(item.get("direction") or "in")
            flow_id = str(item.get("flow_id") or "replay")
            payload = item.get("payload")
            ts_ns = item.get("ts_ns")
            latency_ms = item.get("latency_ms")
            raw_size = int(item.get("raw_size") or 0)
            if protocol == "ws":
                summary = self._derive_ws_summary(payload)
            elif isinstance(payload, dict) and payload.get("method"):
                summary = str(payload["method"])
            else:
                summary = str(item.get("summary") or protocol)
            self._append_event(
                protocol=protocol,
                direction=direction,
                flow_id=flow_id,
                summary=summary,
                payload=payload,
                raw_size=raw_size,
                ts_ns=int(ts_ns) if ts_ns is not None else None,
                latency_ms=float(latency_ms) if latency_ms is not None else None,
            )
            loaded += 1
        return loaded

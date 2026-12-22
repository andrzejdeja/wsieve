from __future__ import annotations

import json
import time
import xmlrpc.client
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Set, Tuple

try:
    import orjson  # type: ignore

    def json_dumps(obj: Any) -> str:
        return orjson.dumps(obj).decode("utf-8")

    def json_loads(data: bytes | str) -> Any:
        return orjson.loads(data)

except ImportError:

    def json_dumps(obj: Any) -> str:
        return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)

    def json_loads(data: bytes | str) -> Any:
        if isinstance(data, (bytes, bytearray)):
            data = data.decode("utf-8", errors="replace")
        return json.loads(data)


MAX_FACET_VALUE_LEN = 160
MAX_FLATTEN_DEPTH = 6
MAX_ARRAY_WILDCARD = 128


def format_scalar(value: Any) -> str:
    """Convert a JSON scalar into a canonical string for facet indexing."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value)
    if len(text) > MAX_FACET_VALUE_LEN:
        return text[: MAX_FACET_VALUE_LEN - 3] + "..."
    return text


def flatten_json(
    obj: Any,
    prefix: str = "",
    depth: int = 0,
    out: Optional[Dict[str, str]] = None,
    multi_out: Optional[Dict[str, Set[str]]] = None,
    in_array: bool = False,
) -> Dict[str, str]:
    """Flatten nested JSON objects into dot-separated path -> scalar string pairs.

    Array elements are indexed under wildcard paths (`prefix[*]`, `prefix[*].field`)
    into `multi_out` while preserving scalar non-array paths in `out`.
    """
    if out is None:
        out = {}
    if depth > MAX_FLATTEN_DEPTH:
        return out

    if isinstance(obj, dict):
        for key, val in obj.items():
            key_str = str(key)
            path = "{}.{}".format(prefix, key_str) if prefix else key_str
            flatten_json(val, path, depth + 1, out, multi_out, in_array=in_array)
    elif isinstance(obj, list):
        if prefix and not in_array:
            out["{}.$len".format(prefix)] = str(len(obj))
        if multi_out is not None and len(obj) <= MAX_ARRAY_WILDCARD:
            wild_prefix = "{}[*]".format(prefix) if prefix else "[*]"
            for item in obj:
                if isinstance(item, (str, int, float, bool)) or item is None:
                    multi_out.setdefault(wild_prefix, set()).add(format_scalar(item))
                elif depth + 1 <= MAX_FLATTEN_DEPTH:
                    flatten_json(item, wild_prefix, depth + 1, out, multi_out, in_array=True)
    else:
        if prefix:
            formatted = format_scalar(obj)
            if in_array:
                if multi_out is not None:
                    multi_out.setdefault(prefix, set()).add(formatted)
            else:
                out[prefix] = formatted
    return out


def flatten_event_fields(obj: Any) -> Tuple[Dict[str, str], Dict[str, FrozenSet[str]]]:
    """Return (scalar_paths, wildcard_multi_paths) for an event payload."""
    flat: Dict[str, str] = {}
    multi_raw: Dict[str, Set[str]] = {}
    flatten_json(obj, out=flat, multi_out=multi_raw)
    flat_multi = {k: frozenset(v) for k, v in multi_raw.items() if v}
    return flat, flat_multi


def get_by_path(obj: Any, path: str) -> Any:
    """Resolve a dot/bracket path (including `[*]` wildcards) from JSON."""
    if not path:
        return obj
    if path.endswith(".$len"):
        base = get_by_path(obj, path[:-5])
        return len(base) if isinstance(base, list) else None

    parts = path.split(".")
    return _resolve_parts(obj, parts, 0)


def _resolve_parts(cur: Any, parts: List[str], part_idx: int) -> Any:
    while part_idx < len(parts):
        if cur is None:
            return None
        part = parts[part_idx]
        part_idx += 1

        if "[" in part and part.endswith("]"):
            # Peel key and one or more [idx]/[*] segments (e.g. "leds[*]" or "matrix[0][*]")
            first_bracket = part.index("[")
            key_part = part[:first_bracket]
            suffix = part[first_bracket:]
            if key_part:
                if not isinstance(cur, dict) or key_part not in cur:
                    return None
                cur = cur[key_part]

            while suffix:
                if not isinstance(cur, list) or not suffix.startswith("["):
                    return None
                close_pos = suffix.find("]")
                if close_pos == -1:
                    return None
                selector = suffix[1:close_pos]
                suffix = suffix[close_pos + 1 :]

                if selector == "*":
                    # Fan out across remaining suffix + remaining dot parts
                    results = []
                    for item in cur:
                        val = _resolve_suffix_and_rest(item, suffix, parts, part_idx)
                        if isinstance(val, list) and not suffix and part_idx >= len(parts):
                            results.append(val)
                        elif val is not None:
                            results.append(val)
                    return results if results else None

                try:
                    idx = int(selector)
                except ValueError:
                    return None
                if idx < 0 or idx >= len(cur):
                    return None
                cur = cur[idx]
        else:
            if not isinstance(cur, dict) or part not in cur:
                return None
            cur = cur[part]

    return cur


def _resolve_suffix_and_rest(item: Any, suffix: str, parts: List[str], next_part_idx: int) -> Any:
    if suffix:
        # Build synthetic remaining part for chained brackets like [*][0]
        synthetic_parts = [suffix] + parts[next_part_idx:]
        return _resolve_parts(item, synthetic_parts, 0)
    return _resolve_parts(item, parts, next_part_idx)


def xmlrpc_to_jsonable(value: Any) -> Any:
    """Recursively convert xmlrpc.client types (Binary, DateTime, etc.) into JSON-safe values."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, xmlrpc.client.Binary):
        raw = value.data or b""
        return {
            "$xmlrpc_binary_bytes": len(raw),
            "preview": raw[:32].hex(),
        }
    if isinstance(value, xmlrpc.client.DateTime):
        return value.value
    if isinstance(value, (bytes, bytearray)):
        return {"$bytes": len(value), "preview": bytes(value[:32]).hex()}
    if isinstance(value, (list, tuple)):
        return [xmlrpc_to_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): xmlrpc_to_jsonable(v) for k, v in value.items()}
    return str(value)


def parse_xmlrpc_payload(raw: bytes | str, is_request: bool) -> Tuple[str, Any]:
    """Parse an XML-RPC HTTP request or response into (summary, normalized_dict)."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else raw
    try:
        params, method = xmlrpc.client.loads(text, use_builtin_types=False)
        norm_params = xmlrpc_to_jsonable(list(params))
        if is_request:
            method_name = method or "unknown"
            payload = {
                "kind": "xmlrpc_request",
                "method": method_name,
                "params": norm_params,
            }
            return method_name, payload
        result = norm_params[0] if len(norm_params) == 1 else norm_params
        payload = {
            "kind": "xmlrpc_response",
            "fault": False,
            "result": result,
        }
        return "response", payload
    except xmlrpc.client.Fault as fault:
        payload = {
            "kind": "xmlrpc_response",
            "fault": True,
            "faultCode": fault.faultCode,
            "faultString": fault.faultString,
        }
        return "FAULT {}".format(fault.faultCode), payload
    except Exception as exc:
        return "xmlrpc_parse_error", {
            "kind": "xmlrpc_raw",
            "error": str(exc),
            "raw_preview": text[:500],
        }


@dataclass
class Event:
    """Normalized captured event (WebSocket message or XML-RPC request/response)."""

    seq: int
    ts_ns: int
    ts_rel_ms: float
    protocol: str  # "ws" | "xmlrpc"
    direction: str  # "in" | "out"
    flow_id: str
    summary: str
    payload: Any
    raw_size: int
    latency_ms: Optional[float] = None
    flat: Dict[str, str] = field(default_factory=dict)
    flat_multi: Dict[str, FrozenSet[str]] = field(default_factory=dict)

    def to_summary_dict(self, columns: Optional[List[str]] = None) -> Dict[str, Any]:
        """Serialize compact row representation with optional projected column values."""
        projected: Dict[str, Any] = {}
        if columns:
            for col in columns:
                val = get_by_path(self.payload, col)
                if val is not None:
                    projected[col] = val
        return {
            "seq": self.seq,
            "ts_ns": self.ts_ns,
            "ts_rel_ms": round(self.ts_rel_ms, 2),
            "protocol": self.protocol,
            "direction": self.direction,
            "flow_id": self.flow_id,
            "summary": self.summary,
            "latency_ms": round(self.latency_ms, 2) if self.latency_ms is not None else None,
            "raw_size": self.raw_size,
            "cols": projected,
        }

    def to_full_dict(self) -> Dict[str, Any]:
        """Serialize complete event including full JSON payload."""
        return {
            "seq": self.seq,
            "ts_ns": self.ts_ns,
            "ts_rel_ms": round(self.ts_rel_ms, 2),
            "protocol": self.protocol,
            "direction": self.direction,
            "flow_id": self.flow_id,
            "summary": self.summary,
            "latency_ms": round(self.latency_ms, 2) if self.latency_ms is not None else None,
            "raw_size": self.raw_size,
            "payload": self.payload,
        }


def now_ns() -> int:
    return time.time_ns()

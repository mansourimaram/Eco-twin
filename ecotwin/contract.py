"""MQTT payload contract: validation of incoming JSON (malformed messages never crash the twin)."""

from __future__ import annotations

import json
import math
from typing import Any


class PayloadError(ValueError):
    """Raised when a message does not follow the MQTT contract."""


def _num(d: dict[str, Any], key: str, lo: float | None = None, hi: float | None = None) -> float:
    if key not in d:
        raise PayloadError(f"missing field '{key}'")
    try:
        v = float(d[key])
    except (TypeError, ValueError) as e:
        raise PayloadError(f"field '{key}' is not a number") from e
    if not math.isfinite(v):
        raise PayloadError(f"field '{key}' is not finite")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise PayloadError(f"field '{key}'={v} outside [{lo}, {hi}]")
    return v


def decode(raw: bytes | str) -> dict[str, Any]:
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as e:
        raise PayloadError("payload is not valid JSON") from e
    if not isinstance(data, dict):
        raise PayloadError("payload must be a JSON object")
    return data


def parse_state(d: dict[str, Any]) -> dict[str, Any]:
    """Validated state message: x, y (m), soc (%) required; epc/rfid/x_raw/y_raw optional."""
    out: dict[str, Any] = {"x": _num(d, "x"), "y": _num(d, "y"), "soc": _num(d, "soc", 0.0, 100.0)}
    out["t"] = float(d["t"]) if isinstance(d.get("t"), (int, float)) else None
    for k in ("x_raw", "y_raw"):
        if k in d:
            out[k] = _num(d, k)
    if "epc" in d:
        if not isinstance(d["epc"], str) or not d["epc"]:
            raise PayloadError("field 'epc' must be a non-empty string")
        out["epc"] = d["epc"]
    if "rfid" in d:
        out["rfid"] = str(d["rfid"])
    return out


def parse_order(d: dict[str, Any], valid_faces: set[str]) -> list[str]:
    lines = d.get("lines")
    if not isinstance(lines, list) or not lines:
        raise PayloadError("order needs a non-empty 'lines' list")
    bad = [x for x in lines if x not in valid_faces]
    if bad:
        raise PayloadError(f"unknown pick faces: {bad[:5]}")
    return list(dict.fromkeys(lines))

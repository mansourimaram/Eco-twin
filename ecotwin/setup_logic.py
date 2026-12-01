"""Fields, validation and summary for the setup window (setup_gui.py). No GUI, no file I/O."""

from __future__ import annotations

from typing import Any

FIELDS: list[tuple[str, str, str, tuple[str, ...], str, float, float]] = [
    ("n_aisles", "Prototype dimensions", "Number of aisles", ("layouts", "poc", "n_aisles"), "int", 1, 8),
    ("faces_per_aisle", "Prototype dimensions", "Pick faces per aisle", ("layouts", "poc", "faces_per_aisle"), "int", 1, 10),
    ("aisle_len_m", "Prototype dimensions", "Aisle length (m)", ("layouts", "poc", "aisle_len_m"), "float", 0.5, 10),
    ("aisle_gap_m", "Prototype dimensions", "Distance between aisles (m)", ("layouts", "poc", "aisle_gap_m"), "float", 0.3, 3),
    ("n_carts", "Starting conditions", "Number of simulated carts", ("demo", "n_carts"), "int", 1, 6),
    ("start_soc", "Starting conditions", "Starting battery SoC of cart 1 (%)", ("demo", "start_soc"), "float", 0, 100),
    ("mispick_rate_pct", "Starting conditions", "Mispick rate (% of picks)", ("demo", "mispick_rate_pct"), "float", 0, 100),
    ("drain_x", "Starting conditions", "Battery drain speed-up (x)", ("demo", "drain_x"), "float", 0, 5000),
    ("speed_mps", "Starting conditions", "Cart speed (m/s)", ("demo", "speed_mps"), "float", 0.1, 3),
    ("dwell_s", "Starting conditions", "Time at each pick (s)", ("demo", "dwell_s"), "float", 0, 10),
    ("order_lines", "Starting conditions", "Lines in the first order", ("demo", "order_lines"), "int", 1, 80),
    ("block_below_pct", "SoC rule", "Block new batches below SoC (%)", ("soc", "block_below_pct"), "float", 5, 95),
    ("resume_above_pct", "SoC rule", "Resume dispatch above SoC (%)", ("soc", "resume_above_pct"), "float", 10, 100),
    ("capacity_wh", "Battery model", "Battery capacity (Wh)", ("battery", "capacity_wh"), "float", 50, 100000),
    ("wh_per_m", "Battery model", "Energy per metre (Wh/m)", ("battery", "wh_per_m"), "float", 0.001, 10),
]
FLAGS: list[tuple[str, str]] = [
    ("auto_order", "Send a first order automatically"),
    ("open_browser", "Open the dashboard in the browser"),
    ("uwb_noise", "Simulate UWB noise + Kalman filter on positions"),
]
_FLAG_DEFAULT = {"auto_order": True, "open_browser": True, "uwb_noise": False}


def _get(cfg: dict[str, Any], path: tuple[str, ...]) -> Any:
    for k in path:
        cfg = cfg[k]
    return cfg


def current_values(cfg: dict[str, Any]) -> dict[str, Any]:
    vals = {f[0]: _get(cfg, f[3]) for f in FIELDS}
    vals.update({k: bool(cfg["demo"].get(k, _FLAG_DEFAULT[k])) for k, _ in FLAGS})
    return vals


def arena_summary(vals: dict[str, Any]) -> str:
    try:
        n, f = int(float(vals["n_aisles"])), int(float(vals["faces_per_aisle"]))
        L, g = float(vals["aisle_len_m"]), float(vals["aisle_gap_m"])
        return f"Arena about {(n + 1) * g:.1f} x {L:.1f} m  |  {n * f} pick faces (R1..R{n * f})  |  {100 * L / (f + 1):.0f} cm between faces"
    except (ValueError, KeyError, ZeroDivisionError):
        return "Arena: (enter valid numbers)"


def build_overrides(raw: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """raw = {field id: text from the GUI} -> (nested overrides, error messages)."""
    errors: list[str] = []
    parsed: dict[str, float | int] = {}
    for fid, _, label, _path, kind, lo, hi in FIELDS:
        text = str(raw.get(fid, "")).strip().replace(",", ".")
        try:
            fv = float(text)
            if kind == "int" and fv != int(fv):
                raise ValueError
            v: float | int = int(fv) if kind == "int" else fv
        except ValueError:
            errors.append(f"{label}: '{raw.get(fid, '')}' is not a valid {'whole number' if kind == 'int' else 'number'}")
            continue
        if not lo <= v <= hi:
            errors.append(f"{label}: must be between {lo} and {hi}")
            continue
        parsed[fid] = v
    if not errors:
        if parsed["resume_above_pct"] <= parsed["block_below_pct"]:
            errors.append("SoC rule: 'resume above' must be higher than 'block below'")
        faces = parsed["n_aisles"] * parsed["faces_per_aisle"]
        if parsed["order_lines"] > faces:
            errors.append(f"Lines in the first order ({parsed['order_lines']}) cannot exceed the number of pick faces ({faces})")
        if parsed["aisle_len_m"] / (parsed["faces_per_aisle"] + 1) < 0.15:
            errors.append("Faces would be closer than 15 cm: lengthen the aisle or use fewer faces")
    if errors:
        return {}, errors
    out: dict[str, Any] = {}
    for fid, _, _, path, _, _, _ in FIELDS:
        d = out
        for k in path[:-1]:
            d = d.setdefault(k, {})
        d[path[-1]] = parsed[fid]
    for k, _ in FLAGS:
        out.setdefault("demo", {})[k] = bool(raw.get(k, _FLAG_DEFAULT[k]))
    return out, []

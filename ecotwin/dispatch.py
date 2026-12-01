"""Dispatch helpers for several carts: eligibility, merge evaluation (route overlap + proximity + detour) and ranking.

Pure functions (no MQTT, no OR-Tools) -> unit-tested without a broker. Thresholds: config.yaml ``dispatch``.

Merge rule for a NEW line ``f`` against a busy cart (remaining route ``here -> r1 .. rn -> P``):
  overlap    f is on a shelf the cart still has to visit (same aisle as a remaining line, or the same face)
  proximity  walking distance from the cart's position or any remaining line to f is <= proximity_m
  detour     cheapest-insertion cost of f into the remaining route is <= max_detour_m
  -> f is eligible when (overlap OR proximity) AND detour.  All eligible lines together may add at most max_total_detour_m.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import networkx as nx

from ecotwin.planner import Router
from ecotwin.soc import drain_pct

AUTO = "auto"  # pseudo cart id: ecotwin/auto/order -> the twin chooses the cart(s)


@dataclass(frozen=True)
class DispatchCfg:
    proximity_m: float = 1.0
    max_detour_m: float = 2.0
    max_total_detour_m: float = 4.0
    workload_m_per_line: float = 1.5
    low_soc_pct: float = 60.0
    low_soc_m_per_pct: float = 0.1
    critical_soc_pct: float = 20.0
    depleted_pct: float = 0.0
    min_soc_after_pct: float = 5.0
    drain_factor: float = 1.0
    max_lines_per_cart: int = 16
    state_timeout_s: float = 5.0
    wh_per_m: float = 0.28
    capacity_wh: float = 4800.0

    @classmethod
    def from_cfg(cls, cfg: dict[str, Any]) -> DispatchCfg:
        d = dict(cfg.get("dispatch", {}))
        keys = cls.__dataclass_fields__.keys()
        kw = {k: (int(v) if k == "max_lines_per_cart" else float(v)) for k, v in d.items() if k in keys}
        kw.setdefault("wh_per_m", float(cfg["battery"]["wh_per_m"]))
        kw.setdefault("capacity_wh", float(cfg["battery"]["capacity_wh"]))
        return cls(**kw)


def est_drain_pct(length_m: float, d: DispatchCfg) -> float:
    return drain_pct(length_m, d.wh_per_m, d.capacity_wh) * d.drain_factor


def battery_ok(soc: float, length_m: float, d: DispatchCfg) -> bool:
    """True if the cart can walk ``length_m`` and still end above ``min_soc_after_pct``."""
    return soc > d.depleted_pct and soc - est_drain_pct(length_m, d) >= d.min_soc_after_pct


def insertion(router: Router, route: Sequence[str], face: str) -> tuple[float, int]:
    """(extra metres, index) of the cheapest place to insert ``face`` into ``route``."""
    best = (float("inf"), 1)
    for i, (a, b) in enumerate(zip(route[:-1], route[1:])):
        extra = router.length(a, face) + router.length(face, b) - router.length(a, b)
        if extra < best[0]:
            best = (extra, i + 1)
    return best


def solo_tour_m(router: Router, start: str, faces: Sequence[str], end: str = "P") -> float:
    """Length of a separate journey start -> faces (nearest neighbour) -> end: the price of NOT merging."""
    left, cur, total = list(dict.fromkeys(faces)), start, 0.0
    while left:
        nxt = min(left, key=lambda f: router.length(cur, f))
        total += router.length(cur, nxt)
        cur = nxt
        left.remove(nxt)
    return total + router.length(cur, end)


def merge_options(
    G: nx.Graph, router: Router, here: str, remaining: Sequence[str], new_faces: Sequence[str], d: DispatchCfg
) -> list[dict[str, Any]]:
    """Evaluate every new face against a cart's remaining route (see module docstring)."""
    route = [here, *remaining, "P"]
    aisles = {G.nodes[f]["aisle"] for f in remaining}
    anchors = [here, *remaining]
    out = []
    for f in new_faces:
        overlap = f in remaining or G.nodes[f]["aisle"] in aisles
        prox = min(router.length(a, f) for a in anchors)
        detour = 0.0 if f in remaining else insertion(router, route, f)[0]
        near = prox <= d.proximity_m
        eligible = (overlap or near) and detour <= d.max_detour_m
        if not (overlap or near):
            reason = "no route overlap and too far from the cart"
        elif detour > d.max_detour_m:
            reason = f"detour {detour:.1f} m > {d.max_detour_m:g} m"
        else:
            reason = "route overlap" if overlap else f"proximity {prox:.1f} m"
        out.append(
            {
                "face": f,
                "overlap": overlap,
                "proximity_m": round(prox, 2),
                "detour_m": round(detour, 2),
                "eligible": eligible,
                "reason": reason,
            }
        )
    return out


def select_merge(options: Sequence[dict[str, Any]], d: DispatchCfg, capacity_left: int) -> list[dict[str, Any]]:
    """Cheapest eligible lines first, while the summed detour stays <= max_total_detour_m and the cart has free totes."""
    chosen, total = [], 0.0
    for o in sorted((o for o in options if o["eligible"]), key=lambda o: o["detour_m"]):
        if len(chosen) >= capacity_left:
            break
        if total + o["detour_m"] <= d.max_total_detour_m:
            chosen.append(o)
            total += o["detour_m"]
    return chosen


def rank_cost(router: Router, here: str, faces: Sequence[str], soc: float, pending_lines: int, d: DispatchCfg) -> float:
    """Lower is better: walking distance to the nearest requested line + workload penalty + low-battery penalty.
    The closest cart wins unless its workload or battery makes another cart the better operational choice."""
    approach = min(router.length(here, f) for f in faces)
    return approach + d.workload_m_per_line * pending_lines + d.low_soc_m_per_pct * max(0.0, d.low_soc_pct - soc)

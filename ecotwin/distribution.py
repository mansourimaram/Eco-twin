"""AS-IS vs TO-BE picking-line distribution per warehouse zone (pure functions, used by the dashboard).

Zone = aisle ``A1..An`` (the shelves along it) or ``Cross`` (front/back cross-aisles and the packing connection).
lines_by_zone : how many pick lines (faces) sit in each zone                       -> identical for AS-IS and TO-BE
metres_by_zone: walked metres inside each zone along the route (shortest legs)      -> differs: S-shape vs optimised route
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import networkx as nx

from ecotwin.planner import Router


def zone_of_edge(G: nx.Graph, a: str, b: str) -> str:
    xa, ya, xb, yb = G.nodes[a]["x"], G.nodes[a]["y"], G.nodes[b]["x"], G.nodes[b]["y"]
    if abs(xa - xb) < 1e-9 and abs(ya - yb) > 1e-9:  # runs along an aisle
        return f"A{round(xa / G.graph['aisle_gap_m'])}"
    return "Cross"


def zones(G: nx.Graph) -> list[str]:
    return [f"A{k + 1}" for k in range(G.graph["n_aisles"])] + ["Cross"]


def lines_by_zone(G: nx.Graph, faces: Iterable[str]) -> dict[str, int]:
    out = dict.fromkeys(zones(G), 0)
    for f in faces:
        out[f"A{G.nodes[f]['aisle'] + 1}"] += 1
    return out


def metres_by_zone(G: nx.Graph, router: Router, route: Sequence[str]) -> dict[str, float]:
    out = dict.fromkeys(zones(G), 0.0)
    for a, b in zip(route[:-1], route[1:]):
        p = router.nodes(a, b)
        for u, v in zip(p[:-1], p[1:]):
            out[zone_of_edge(G, u, v)] += G[u][v]["length"]
    return out


def expand(router: Router, route: Sequence[str]) -> list[str]:
    """Stops -> every graph node walked (so a drawn route follows the aisles instead of cutting through racks)."""
    out: list[str] = list(route[:1])
    for a, b in zip(route[:-1], route[1:]):
        out += router.nodes(a, b)[1:]
    return out


def distribution(G: nx.Graph, router: Router, as_is: Sequence[str], to_be: Sequence[str], faces: Iterable[str]) -> list[dict]:
    """Rows: zone, lines, lines_pct, as_is_m, as_is_pct, to_be_m, to_be_pct (percent of each column's total)."""
    ln, a, b = lines_by_zone(G, faces), metres_by_zone(G, router, as_is), metres_by_zone(G, router, to_be)
    tl, ta, tb = sum(ln.values()), sum(a.values()), sum(b.values())
    pct = lambda v, t: round(100 * v / t, 1) if t else 0.0
    return [
        {
            "zone": z,
            "lines": ln[z],
            "lines_pct": pct(ln[z], tl),
            "as_is_m": round(a[z], 2),
            "as_is_pct": pct(a[z], ta),
            "to_be_m": round(b[z], 2),
            "to_be_pct": pct(b[z], tb),
        }
        for z in zones(G)
    ]


def sum_rows(parts: Sequence[Sequence[dict]]) -> list[dict]:
    """Add several per-cart ``distribution`` tables (same zones) and recompute the percentages."""
    if not parts:
        return []
    rows = [{"zone": r["zone"], "lines": 0, "as_is_m": 0.0, "to_be_m": 0.0} for r in parts[0]]
    for table in parts:
        for acc, r in zip(rows, table):
            acc["lines"] += r["lines"]
            acc["as_is_m"] += r["as_is_m"]
            acc["to_be_m"] += r["to_be_m"]
    tl, ta, tb = (sum(r[k] for r in rows) for k in ("lines", "as_is_m", "to_be_m"))
    pct = lambda v, t: round(100 * v / t, 1) if t else 0.0
    return [
        {
            "zone": r["zone"],
            "lines": r["lines"],
            "lines_pct": pct(r["lines"], tl),
            "as_is_m": round(r["as_is_m"], 2),
            "as_is_pct": pct(r["as_is_m"], ta),
            "to_be_m": round(r["to_be_m"], 2),
            "to_be_pct": pct(r["to_be_m"], tb),
        }
        for r in rows
    ]

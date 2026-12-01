"""Warehouse aisle graph (networkx): packing point P, front (y=0) and back cross-aisles, N parallel aisles
with pick faces R1, R2, ...  Edge weights: ``length`` (real metres) and ``w`` (length + turn penalty, for routing)."""

from __future__ import annotations

import math
from typing import Any

import networkx as nx


def _dist(G: nx.Graph, a: str, b: str) -> float:
    return math.hypot(G.nodes[a]["x"] - G.nodes[b]["x"], G.nodes[a]["y"] - G.nodes[b]["y"])


def build_layout(
    n_aisles: int, faces_per_aisle: int, aisle_len_m: float, aisle_gap_m: float, turn_penalty_m: float = 0.5, **_: Any
) -> nx.Graph:
    G = nx.Graph(n_aisles=n_aisles, aisle_len_m=aisle_len_m, aisle_gap_m=aisle_gap_m)
    G.add_node("P", x=0.0, y=0.0, aisle=None, kind="packing")
    spacing = aisle_len_m / (faces_per_aisle + 1)
    face_no = 1

    def link(a: str, b: str, turn: float = 0.0) -> None:
        d = _dist(G, a, b)
        G.add_edge(a, b, length=d, w=d + turn)

    for k in range(n_aisles):
        x = (k + 1) * aisle_gap_m
        front, back = f"F{k}", f"B{k}"
        G.add_node(front, x=x, y=0.0, aisle=None, kind="cross")
        G.add_node(back, x=x, y=aisle_len_m, aisle=None, kind="cross")
        chain = [front]
        for j in range(faces_per_aisle):
            name = f"R{face_no}"
            face_no += 1
            G.add_node(name, x=x, y=(j + 1) * spacing, aisle=k, kind="face")
            chain.append(name)
        chain.append(back)
        for a, b in zip(chain[:-1], chain[1:]):
            link(a, b, turn_penalty_m if (a == front or b == back) else 0.0)
        if k == 0:
            link("P", front)
        else:
            link(f"F{k-1}", front)
            link(f"B{k-1}", back)
    return G


def layout_from_cfg(cfg: dict[str, Any], name: str | None = None) -> nx.Graph:
    name = name or cfg["active_layout"]
    return build_layout(turn_penalty_m=cfg["planner"]["turn_penalty_m"], **cfg["layouts"][name])


def footprint_m2(layout: dict[str, Any], margin_m: float = 0.0) -> float:
    """Rack-zone floor area: width (n+1)*gap x aisle length (+ optional margin all round)."""
    return ((layout["n_aisles"] + 1) * layout["aisle_gap_m"] + 2 * margin_m) * (layout["aisle_len_m"] + 2 * margin_m)


def face_nodes(G: nx.Graph) -> list[str]:
    return sorted((n for n, d in G.nodes(data=True) if d["kind"] == "face"), key=lambda n: int(n[1:]))


def xy(G: nx.Graph, node: str) -> tuple[float, float]:
    return G.nodes[node]["x"], G.nodes[node]["y"]


def nearest_node(G: nx.Graph, x: float, y: float, kinds: tuple[str, ...] | None = None) -> tuple[str | None, float]:
    """(node, distance) of the graph node closest to (x, y)."""
    best, best_d = None, 1e9
    for n, d in G.nodes(data=True):
        if kinds and d["kind"] not in kinds:
            continue
        dist = math.hypot(d["x"] - x, d["y"] - y)
        if dist < best_d:
            best, best_d = n, dist
    return best, best_d


def aisle_at(G: nx.Graph, x: float, y: float) -> int | None:
    """Aisle index containing (x, y), or None in a cross-aisle / outside the rack zone."""
    n, L, gap = G.graph["n_aisles"], G.graph["aisle_len_m"], G.graph["aisle_gap_m"]
    if not 0.0 < y < L:
        return None
    k = round(x / gap) - 1
    if 0 <= k < n and abs(x - (k + 1) * gap) <= gap / 2:
        return int(k)
    return None

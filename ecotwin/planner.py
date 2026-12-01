"""Routing: AS-IS fixed S-shape vs TO-BE optimised route, plus batching.

Router          : all-pairs shortest paths, computed once per layout.
s_shape_route   : AS-IS baseline (aisle by aisle, alternating direction).
optimize_route  : TO-BE, OR-Tools TSP, cost = distance + turns + congestion; never costlier than the S-shape.
batch_orders    : seed an order, add orders sharing aisles until the line limit.
``search="greedy"`` (deterministic greedy descent) is used by the simulation so results are machine-independent;
``search="gls"`` (guided local search, time-limited) by the live twin.
"""

from __future__ import annotations

from collections.abc import Sequence

import networkx as nx


class Router:
    def __init__(self, G: nx.Graph):
        self.G = G
        self._d: dict[str, dict[str, float]] = {}
        self._p: dict[str, dict[str, list[str]]] = {}
        for src, (dist, path) in nx.all_pairs_dijkstra(G, weight="w"):
            self._d[src], self._p[src] = dist, path
        self._len: dict[tuple[str, str], float] = {}

    def d(self, a: str, b: str) -> float:
        """Routing cost (metres + turn penalties)."""
        return self._d[a][b]

    def nodes(self, a: str, b: str) -> list[str]:
        return self._p[a][b]

    def length(self, a: str, b: str) -> float:
        """Real walked metres along the cheapest path."""
        key = (a, b)
        if key not in self._len:
            p = self._p[a][b]
            self._len[key] = sum(self.G[u][v]["length"] for u, v in zip(p[:-1], p[1:]))
        return self._len[key]


def route_length(router: Router, route: Sequence[str]) -> float:
    return sum(router.length(a, b) for a, b in zip(route[:-1], route[1:]))


def route_cost(router: Router, route: Sequence[str]) -> float:
    return sum(router.d(a, b) for a, b in zip(route[:-1], route[1:]))


def s_shape_route(G: nx.Graph, items: Sequence[str], start: str = "P", end: str = "P") -> list[str]:
    """AS-IS: visit aisles in order; up one aisle, down the next."""
    by_aisle: dict[int, list[str]] = {}
    for n in dict.fromkeys(items):
        by_aisle.setdefault(G.nodes[n]["aisle"], []).append(n)
    route, up = [start], True
    for a in sorted(by_aisle):
        route += sorted(by_aisle[a], key=lambda n: G.nodes[n]["y"], reverse=not up)
        up = not up
    return route + [end]


def optimize_route(
    router: Router,
    items: Sequence[str],
    occupancy: dict[int, int] | None = None,
    beta: float = 0.0,
    time_limit_ms: int = 1000,
    search: str = "gls",
    start: str = "P",
    end: str = "P",
) -> list[str]:
    """TO-BE: cheapest tour from ``start`` through ``items`` to ``end``.

    occupancy : {aisle: number of OTHER carts in it} (live UWB data)
    beta      : metres-equivalent per other cart in the aisle being ENTERED (aisle change only)
    """
    from ortools.constraint_solver import pywrapcp, routing_enums_pb2

    G = router.G
    stops = [x for x in dict.fromkeys(items) if x not in (start, end)]
    if not stops:
        return [start, end]
    if len(stops) == 1:
        return [start, stops[0], end]
    nodes = [start, *stops] if start == end else [start, *stops, end]
    occupancy = occupancy or {}
    n = len(nodes)

    def arc(i: int, j: int) -> int:
        ai, aj = G.nodes[nodes[i]]["aisle"], G.nodes[nodes[j]]["aisle"]
        extra = beta * occupancy.get(aj, 0) if (aj is not None and aj != ai) else 0.0
        return int(round(100 * (router.d(nodes[i], nodes[j]) + extra)))

    M = [[arc(i, j) for j in range(n)] for i in range(n)]
    mgr = pywrapcp.RoutingIndexManager(n, 1, 0) if start == end else pywrapcp.RoutingIndexManager(n, 1, [0], [n - 1])
    model = pywrapcp.RoutingModel(mgr)
    cb = model.RegisterTransitCallback(lambda i, j: M[mgr.IndexToNode(i)][mgr.IndexToNode(j)])
    model.SetArcCostEvaluatorOfAllVehicles(cb)
    prm = pywrapcp.DefaultRoutingSearchParameters()
    prm.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    meta = routing_enums_pb2.LocalSearchMetaheuristic
    if search == "gls":
        prm.local_search_metaheuristic = meta.GUIDED_LOCAL_SEARCH
        prm.time_limit.FromMilliseconds(int(time_limit_ms))
    else:
        prm.local_search_metaheuristic = meta.GREEDY_DESCENT
        prm.time_limit.FromSeconds(30)  # safety net; greedy descent stops at a local optimum
    sol = model.SolveWithParameters(prm)
    if sol is None:  # pragma: no cover
        return s_shape_route(G, stops, start, end)
    i, out = model.Start(0), []
    while not model.IsEnd(i):
        out.append(nodes[mgr.IndexToNode(i)])
        i = sol.Value(model.NextVar(i))
    out.append(end)
    # Guarantee: TO-BE is never costlier than the AS-IS S-shape order (greedy descent may stop at a local optimum).
    idx = {nd: k for k, nd in enumerate(nodes)}
    if start == end:
        idx[end] = 0

    def cost(r: list[str]) -> int:
        return sum(M[idx[a]][idx[b]] for a, b in zip(r[:-1], r[1:], strict=False))

    alt = s_shape_route(G, stops, start, end)
    return alt if cost(alt) < cost(out) else out


def batch_orders(G: nx.Graph, pool: Sequence[Sequence[str]], max_lines: int) -> list[int]:
    """Indices of orders in ``pool`` to pick together; pool[0] is the seed (always taken)."""
    if not pool:
        return []

    def aisles_of(o: Sequence[str]) -> set[int]:
        return {G.nodes[f]["aisle"] for f in o}

    chosen, lines, aisles = [0], len(pool[0]), aisles_of(pool[0])
    remaining = list(range(1, len(pool)))
    while remaining:
        fits = [i for i in remaining if lines + len(pool[i]) <= max_lines]
        if not fits:
            break
        best = max(fits, key=lambda i: (len(aisles_of(pool[i]) & aisles), -len(pool[i]), -i))
        chosen.append(best)
        remaining.remove(best)
        lines += len(pool[best])
        aisles |= aisles_of(pool[best])
    return chosen

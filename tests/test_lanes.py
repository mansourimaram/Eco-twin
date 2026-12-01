"""Lane offsets: routes of different carts must never be drawn on top of each other."""

import random

from ecotwin.distribution import expand
from ecotwin.graph import face_nodes, layout_from_cfg
from ecotwin.lanes import lane_offsets, lane_spacing, shift
from ecotwin.planner import Router, optimize_route

EPS = 1e-9


def _segments(G, route_nodes, dx=0.0, dy=0.0):
    pts = [(G.nodes[n]["x"] + dx, G.nodes[n]["y"] + dy) for n in route_nodes]
    return [(a, b) for a, b in zip(pts[:-1], pts[1:]) if a != b]


def _overlap(s1, s2) -> bool:
    """True if two axis-aligned segments lie on the same line and share a stretch longer than EPS."""
    (ax, ay), (bx, by) = s1
    (cx, cy), (dx, dy) = s2
    if abs(ay - by) < EPS and abs(cy - dy) < EPS and abs(ay - cy) < EPS:  # both horizontal, same y
        return min(max(ax, bx), max(cx, dx)) - max(min(ax, bx), min(cx, dx)) > EPS
    if abs(ax - bx) < EPS and abs(cx - dx) < EPS and abs(ax - cx) < EPS:  # both vertical, same x
        return min(max(ay, by), max(cy, dy)) - max(min(ay, by), min(cy, dy)) > EPS
    return False


def _count_overlaps(G, routes, offsets):
    n = 0
    for i in range(len(routes)):
        for j in range(i + 1, len(routes)):
            si, sj = _segments(G, routes[i], *offsets[i]), _segments(G, routes[j], *offsets[j])
            n += sum(_overlap(a, b) for a in si for b in sj)
    return n


def _random_routes(G, router, n_carts, rng):
    faces = face_nodes(G)
    return [expand(router, optimize_route(router, rng.sample(faces, 5), time_limit_ms=30, search="greedy")) for _ in range(n_carts)]


def test_offsets_are_centred_and_distinct():
    offs = lane_offsets(5, 0.1)
    assert len(set(offs)) == 5
    assert abs(sum(o[0] for o in offs)) < EPS and abs(sum(o[1] for o in offs)) < EPS
    assert lane_offsets(1, 0.1) == [(0.0, 0.0)]  # a single cart stays on the aisle centre line


def test_spacing_keeps_bundle_inside_the_aisle():
    s = lane_spacing([0, 33], [0, 40], 6, gap_m=3.4)
    assert (6 - 1) * s <= 0.45 * 3.4 + EPS
    assert lane_spacing([0, 4], [0, 2.4], 1, gap_m=1.0) > 0


def test_shift_moves_every_point():
    assert shift([0, 1], [2, 3], 0.5, -0.5) == ([0.5, 1.5], [1.5, 2.5])


def test_lanes_remove_all_overlaps_poc_and_warehouse(cfg):
    for layout, n_carts in (("poc", 3), ("poc", 6), ("warehouse", 6)):
        G = layout_from_cfg(cfg, layout)
        router = Router(G)
        xs, ys = [d["x"] for _, d in G.nodes(data=True)], [d["y"] for _, d in G.nodes(data=True)]
        offs = lane_offsets(n_carts, lane_spacing(xs, ys, n_carts, G.graph["aisle_gap_m"]))
        for seed in range(15):
            routes = _random_routes(G, router, n_carts, random.Random(seed))
            assert _count_overlaps(G, routes, offs) == 0, (layout, n_carts, seed)


def test_overlaps_exist_without_lanes(cfg):
    """Guards the test itself: without lanes the same routes DO overlap (every route starts P -> first aisle)."""
    G = layout_from_cfg(cfg, "poc")
    routes = _random_routes(G, Router(G), 3, random.Random(1))
    assert _count_overlaps(G, routes, [(0.0, 0.0)] * 3) > 0


def test_opposite_directions_also_separate(cfg):
    G = layout_from_cfg(cfg, "poc")
    router = Router(G)
    out_and_back = expand(router, ["P", "R4", "P"])
    other = list(reversed(out_and_back))
    offs = lane_offsets(2, 0.05)
    assert _count_overlaps(G, [out_and_back, other], offs) == 0
    assert _count_overlaps(G, [out_and_back, other], [(0.0, 0.0)] * 2) > 0

"""3D map: builds for both layouts, hides finished carts, turns the trolley in the driving direction."""
import math

from ecotwin.graph import layout_from_cfg
from ecotwin.planner import Router
from warehouse3d import HeadingTracker, Mesh, _dashed_xyz, warehouse_figure_3d

SNAP = {
    "states": {"cart1": {"x": 1.0, "y": 1.2, "soc": 55}, "cart2": {"x": 0.0, "y": 0.0, "soc": 0}},
    "routes": {"cart1": {"to_be": ["R2", "R7", "P"], "as_is": ["P", "R2", "R7", "P"]}, "cart2": {}},
    "status": {"cart1": {"status": "busy", "pending_orders": {"R7": ["O1"]}, "picked": [{"face": "R2", "orders": ["O1"]}]},
               "cart2": {"status": "unavailable"}},
}


def test_box_has_8_vertices_12_triangles_with_outward_normals():
    m = Mesh()
    m.box(1.0, 2.0, 0.5, 2.0, 1.0, 1.0, 0.3)
    assert len(m.x) == 8 and len(m.i) == 12 and max(m.i + m.j + m.k) == 7
    cx, cy, cz = 1.0, 2.0, 1.0
    for a, b, c in zip(m.i, m.j, m.k):
        ux, uy, uz = m.x[b] - m.x[a], m.y[b] - m.y[a], m.z[b] - m.z[a]
        vx, vy, vz = m.x[c] - m.x[a], m.y[c] - m.y[a], m.z[c] - m.z[a]
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        mx, my, mz = (m.x[a] + m.x[b] + m.x[c]) / 3 - cx, (m.y[a] + m.y[b] + m.y[c]) / 3 - cy, (m.z[a] + m.z[b] + m.z[c]) / 3 - cz
        assert nx * mx + ny * my + nz * mz > 0


def test_dashed_xyz_splits_segments():
    dx, dy, dz = _dashed_xyz([0.0, 1.0], [0.0, 0.0], 0.05, dash_len=0.3, gap_len=0.2)
    assert dx.count(None) == 2
    assert all(v == 0.05 for v in dz if v is not None)


def test_empty_snapshot_and_full_soc_build(cfg):
    G = layout_from_cfg(cfg, "poc")
    r = Router(G)
    empty_fig = warehouse_figure_3d(G, r, ["cart1"], {"states": {}, "routes": {}, "status": {}}, "Compare")
    assert len(empty_fig.data) >= 8
    full_snap = {
        "states": {"cart1": {"x": 1.0, "y": 1.0, "soc": 100}},
        "routes": {},
        "status": {"cart1": {"status": "available", "pending_orders": {}, "picked": []}},
    }
    full_fig = warehouse_figure_3d(G, r, ["cart1"], full_snap, "TO-BE")
    assert any(t.name == "cart1" for t in full_fig.data)


def test_figure_builds_for_both_layouts(cfg):
    for name in ("poc", "warehouse"):
        G = layout_from_cfg(cfg, name)
        for view in ("TO-BE", "AS-IS", "Compare"):
            fig = warehouse_figure_3d(G, Router(G), ["cart1", "cart2"], SNAP, view)
            assert fig.layout.scene.aspectmode == "manual" and len(fig.data) > 8


def test_hidden_cart_keeps_trolley_but_no_route(cfg):
    G = layout_from_cfg(cfg, "poc")
    shown = warehouse_figure_3d(G, Router(G), ["cart1", "cart2"], SNAP, "TO-BE")
    hidden = warehouse_figure_3d(G, Router(G), ["cart1", "cart2"], SNAP, "TO-BE", hidden={"cart1"})
    assert any(t.name == "cart1 route" for t in shown.data) and not any(t.name == "cart1 route" for t in hidden.data)
    assert any(t.name == "cart1" for t in hidden.data)


def test_heading_follows_movement():
    h = HeadingTracker()
    assert h.update("c", 0, 0) == math.pi / 2
    assert abs(h.update("c", 1, 0)) < 1e-9
    assert abs(h.update("c", 1, 1) - math.pi / 2) < 1e-9
    assert abs(h.update("c", 1, 1.001) - math.pi / 2) < 1e-9  # tiny jitter keeps the last heading


# ---- New tests requested by the spec ----

def test_trace_count_under_limit(cfg):
    """3-cart Compare view must produce fewer than 40 traces (performance requirement)."""
    G = layout_from_cfg(cfg, "poc")
    snap3 = {
        "states": {"cart1": {"x": 1.0, "y": 0.6, "soc": 55}, "cart2": {"x": 2.0, "y": 1.8, "soc": 90}, "cart3": {"x": 0.0, "y": 0.0, "soc": 15}},
        "routes": {
            "cart1": {"to_be": ["R1", "R6", "P"], "as_is": ["P", "R1", "R6", "P"]},
            "cart2": {"to_be": ["R7", "R11", "P"], "as_is": ["P", "R7", "R11", "P"]},
            "cart3": {},
        },
        "status": {
            "cart1": {"status": "busy", "pending_orders": {"R1": ["O1"], "R6": ["O2"]}, "picked": [{"face": "R2", "orders": ["O1"]}]},
            "cart2": {"status": "busy", "pending_orders": {"R7": ["O3"]}, "picked": []},
            "cart3": {"status": "low_battery", "pending_orders": {}, "picked": []},
        },
    }
    fig = warehouse_figure_3d(G, Router(G), ["cart1", "cart2", "cart3"], snap3, "Compare")
    assert len(fig.data) < 40, f"too many traces: {len(fig.data)}"


def test_camera_presets_exist(cfg):
    """The 4 camera buttons (3D, Top, Front, Side) must exist in the layout."""
    G = layout_from_cfg(cfg, "poc")
    fig = warehouse_figure_3d(G, Router(G), ["cart1"], {"states": {}, "routes": {}, "status": {}}, "TO-BE")
    assert len(fig.layout.updatemenus) == 1
    labels = [b.label for b in fig.layout.updatemenus[0].buttons]
    for expected in ("3D", "Top", "Front", "Side"):
        assert expected in labels, f"camera preset '{expected}' missing"


def test_builds_with_1_3_6_carts(cfg):
    """The figure must build without error for 1, 3, and 6 carts."""
    G = layout_from_cfg(cfg, "poc")
    r = Router(G)
    for n_carts in (1, 3, 6):
        cart_names = [f"cart{i+1}" for i in range(n_carts)]
        snap = {
            "states": {c: {"x": float(i), "y": 0.6, "soc": 50 + i * 10} for i, c in enumerate(cart_names)},
            "routes": {},
            "status": {c: {"status": "available", "pending_orders": {}, "picked": []} for c in cart_names},
        }
        fig = warehouse_figure_3d(G, r, cart_names, snap, "TO-BE")
        assert len(fig.data) > 8
        # Every cart should have its status ring (named after the cart)
        for c in cart_names:
            assert any(t.name == c for t in fig.data), f"cart '{c}' status ring missing"

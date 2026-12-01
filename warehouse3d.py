"""3D live warehouse view for the ECO-TWIN TN dashboard (Plotly 3D, no extra package, works offline).

Same data as the 2D map (dashboard.warehouse_figure): states, routes, status, jobs. What changes is the drawing:
  floor + aisle network        high-contrast dark floor with perimeter frame, aisle graph raised above floor
  racks                        low semi-transparent shelving that never hides carts or beacons
  pick faces                   visible emerald bin on lower shelf + readable label above the rack
  lines to pick                staggered vertical beacon at the pick face (short order label, star = shared)
  picked lines                 ring on the aisle floor + small tick marker
  routes                       TO-BE = solid line, AS-IS = explicit 3D dashes (no z-fighting)
  carts                        merged 3D trolleys (chassis, 4 wheels, 2 totes, U-handle) with status ring
                               and flush battery bar + staggered label above
  packing / charging station   small dock pad at P + compact workstation at floor edge, clear of parked carts

Camera: left-drag = rotate, right-drag = pan, scroll = zoom. Camera is kept across the 1 s refresh (uirevision).
Performance: traces are merged aggressively — one Mesh3d each for all trolley bodies, darks, and batteries;
one Scatter3d for all cart labels. Target <35 traces for 3 carts.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import networkx as nx
import plotly.graph_objects as go

from ecotwin.distribution import expand
from ecotwin.lanes import lane_offsets, lane_spacing


# ----------------------------------------------------------------------------------------------- mesh helpers
class Mesh:
    """Collects many boxes into ONE Mesh3d trace (one trace per box would make Plotly slow)."""

    def __init__(self) -> None:
        self.x: list[float] = []
        self.y: list[float] = []
        self.z: list[float] = []
        self.i: list[int] = []
        self.j: list[int] = []
        self.k: list[int] = []
        self.face_colors: list[str] = []
        self.vertex_hover: list[str] = []

    def empty(self) -> bool:
        return not self.i

    def box(
        self,
        cx: float,
        cy: float,
        z0: float,
        lx: float,
        ly: float,
        lz: float,
        yaw: float = 0.0,
        color: str | None = None,
        hover: str | None = None,
    ) -> None:
        """Box centred on (cx, cy), bottom at z0, size lx (along heading) x ly x lz, turned by yaw (radians)."""
        if lx <= 0 or ly <= 0 or lz <= 0:
            return
        c, s = math.cos(yaw), math.sin(yaw)
        base = len(self.x)
        for dz in (0.0, lz):
            for dx, dy in ((-lx / 2, -ly / 2), (lx / 2, -ly / 2), (lx / 2, ly / 2), (-lx / 2, ly / 2)):
                self.x.append(cx + dx * c - dy * s)
                self.y.append(cy + dx * s + dy * c)
                self.z.append(z0 + dz)
        # Counter-clockwise outward-facing triangles for consistent lighting
        for a, b, d in (
            (0, 3, 2), (0, 2, 1),  # bottom (-Z)
            (4, 5, 6), (4, 6, 7),  # top (+Z)
            (0, 1, 5), (0, 5, 4),  # front (-Y local)
            (1, 2, 6), (1, 6, 5),  # right (+X local)
            (2, 3, 7), (2, 7, 6),  # back (+Y local)
            (3, 0, 4), (3, 4, 7),  # left (-X local)
        ):
            self.i.append(base + a)
            self.j.append(base + b)
            self.k.append(base + d)
        if color is not None:
            self.face_colors.extend([color] * 12)
        if hover is not None:
            self.vertex_hover.extend([hover] * 8)

    def trace(self, color: str = "#888888", name: str = "", opacity: float = 1.0, hover: str | None = None) -> go.Mesh3d:
        has_fc = len(self.face_colors) == len(self.i) and len(self.i) > 0
        has_vh = len(self.vertex_hover) == len(self.x) and len(self.x) > 0
        kw: dict[str, Any] = dict(
            x=self.x, y=self.y, z=self.z, i=self.i, j=self.j, k=self.k,
            opacity=opacity, flatshading=True, name=name, showlegend=False,
            hoverinfo="text" if (has_vh or hover) else "skip",
            hovertext=self.vertex_hover if has_vh else hover,
            lighting=dict(ambient=0.65, diffuse=0.80, specular=0.22, roughness=0.55, fresnel=0.12),
            lightposition=dict(x=-120, y=-180, z=450),
        )
        if has_fc:
            kw["facecolor"] = self.face_colors
        else:
            kw["color"] = color
        return go.Mesh3d(**kw)


def _circle(cx: float, cy: float, r: float, z: float, n: int = 28) -> tuple[list[float], list[float], list[float]]:
    a = [2 * math.pi * t / n for t in range(n + 1)]
    return [cx + r * math.cos(t) for t in a], [cy + r * math.sin(t) for t in a], [z] * (n + 1)


def _rect_outline(cx: float, cy: float, lx: float, ly: float, z: float) -> tuple[list[float], list[float], list[float]]:
    hx, hy = lx / 2, ly / 2
    return (
        [cx - hx, cx + hx, cx + hx, cx - hx, cx - hx],
        [cy - hy, cy - hy, cy + hy, cy + hy, cy - hy],
        [z] * 5,
    )


def _dashed_xyz(
    xs: Sequence[float], ys: Sequence[float], z: float, dash_len: float, gap_len: float
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    """Convert a polyline into explicit 3D dash segments (reliable in Plotly gl3d, unlike line.dash)."""
    dx_out: list[float | None] = []
    dy_out: list[float | None] = []
    dz_out: list[float | None] = []
    step = dash_len + gap_len
    for x0, y0, x1, y1 in zip(xs[:-1], ys[:-1], xs[1:], ys[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg < 1e-6:
            continue
        ux, uy = (x1 - x0) / seg, (y1 - y0) / seg
        s = 0.0
        while s < seg:
            e = min(seg, s + dash_len)
            dx_out.extend([x0 + ux * s, x0 + ux * e, None])
            dy_out.extend([y0 + uy * s, y0 + uy * e, None])
            dz_out.extend([z, z, None])
            s += step
    return dx_out, dy_out, dz_out


def _short_order_tag(orders: Sequence[str]) -> str:
    if not orders:
        return ""
    return orders[0] if len(orders) == 1 else f"★{orders[0]}+"


class HeadingTracker:
    """Remembers the driving direction of each cart (from its last positions) so the trolley is drawn turned."""

    def __init__(self, min_move_m: float = 0.04) -> None:
        self.last: dict[str, tuple[float, float]] = {}
        self.yaw: dict[str, float] = {}
        self.min_move = min_move_m

    def update(self, cart: str, x: float, y: float) -> float:
        px, py = self.last.get(cart, (x, y))
        if math.hypot(x - px, y - py) >= self.min_move:
            self.yaw[cart] = math.atan2(y - py, x - px)
            self.last[cart] = (x, y)
        elif cart not in self.last:
            self.last[cart] = (x, y)
        return self.yaw.get(cart, math.pi / 2)  # parked carts face the aisles


# ----------------------------------------------------------------------------------------------- sub-builders
def _add_racks_and_bins(
    fig: go.Figure,
    G: nx.Graph,
    faces: list[str],
    u: float,
    gap: float,
    L: float,
    n: int,
    H: float,
    rw: float,
) -> float:
    fy = sorted({G.nodes[f]["y"] for f in faces})
    face_dy = (fy[1] - fy[0]) if len(fy) > 1 else L / 2
    levels = [0.06 * H, 0.50 * H, 0.95 * H]
    steel, boards, cartons, bins = Mesh(), Mesh(), Mesh(), Mesh()

    ry0 = max(0.08 * u, fy[0] - face_dy * 0.5) if fy else 0.18 * u
    ry1 = min(L - 0.08 * u, fy[-1] + face_dy * 0.5) if fy else L - 0.18 * u
    n_bays = len(fy) if fy else max(1, int(round((ry1 - ry0) / face_dy)))
    post = 0.028 * u
    board_t = 0.012 * u

    for k in range(n + 1):
        cx = (k + 0.5) * gap
        for p in range(n_bays + 1):
            py = ry0 + (ry1 - ry0) * p / n_bays
            for side in (-1, 1):
                steel.box(cx + side * (rw / 2 - post / 2), py, 0.0, post, post, H)
        for z in levels:
            boards.box(cx, (ry0 + ry1) / 2, z, rw, ry1 - ry0, board_t)
        for li, z in enumerate(levels[:-1]):
            for p in range(n_bays):
                if li == 0 and k < n:
                    continue  # lower bay of pick racks holds the pick-face bins
                seed = (k * 131 + li * 17 + p * 7) % 11
                if seed < 3:
                    continue
                py = fy[p] if (fy and p < len(fy)) else ry0 + (ry1 - ry0) * (p + 0.5) / n_bays
                h = (0.08 + 0.02 * (seed % 3)) * u
                max_h = levels[li + 1] - z - board_t - 0.010 * u
                tone = "#c9945d" if (seed % 2 == 0) else "#a37446"
                cartons.box(cx, py, z + board_t, rw * 0.70, face_dy * (0.45 + 0.05 * (seed % 3)), min(h, max_h), color=tone)

    if not steel.empty():
        fig.add_trace(steel.trace("#8aacbe"))
    if not boards.empty():
        fig.add_trace(boards.trace("#4a6878", opacity=0.35))
    if not cartons.empty():
        fig.add_trace(cartons.trace(opacity=0.45))

    # Pick-face bins on the lower shelf facing the aisle
    bin_z = levels[0] + board_t
    bin_x_off = -gap / 2 + rw / 2 - 0.012 * u
    for f in faces:
        fx, fyy = G.nodes[f]["x"], G.nodes[f]["y"]
        bins.box(fx + bin_x_off, fyy, bin_z, 0.10 * u, face_dy * 0.52, 0.09 * u)
    if not bins.empty():
        fig.add_trace(bins.trace("#2ee08c"))

    # Keep labels sparse enough to stay distinct in both the compact and full layouts.
    label_limit = 4 if len(faces) <= 24 else 10
    step = max(1, math.ceil(len(faces) / label_limit))
    lab = faces[::step]
    fig.add_trace(
        go.Scatter3d(
            x=[G.nodes[f]["x"] - gap / 2 for f in lab],
            y=[G.nodes[f]["y"] for f in lab],
            z=[H + 0.09 * u] * len(lab),
            mode="text",
            text=lab,
            textfont=dict(color="#c5ffe1", size=12),
            hovertext=[f"pick face {f}" for f in lab],
            hoverinfo="text",
            showlegend=False,
        )
    )
    return bin_z


def _add_packing_station(fig: go.Figure, px_: float, py_: float, x0: float, y0: float, u: float) -> None:
    """Small dock pad outline at P and compact workstation tucked at the outer floor edge."""
    # Small dashed-style outline at P (not a big filled rectangle)
    bx, by, bz = _rect_outline(px_, py_, 0.36 * u, 0.36 * u, 0.008 * u)
    fig.add_trace(go.Scatter3d(x=bx, y=by, z=bz, mode="lines", line=dict(color="#38bdf8", width=3), hoverinfo="skip", showlegend=False))

    # Compact station at the outer floor edge, well clear of P where carts park
    sx = x0 + 0.26 * u
    sy = y0 + 0.18 * u
    st_mesh = Mesh()
    st_mesh.box(sx, sy, 0.008 * u, 0.40 * u, 0.16 * u, 0.092 * u, color="#1a5870", hover="P · Packing / charging station")
    st_mesh.box(sx, sy, 0.10 * u, 0.44 * u, 0.20 * u, 0.015 * u, color="#2984a8", hover="P · Packing / charging station")
    st_mesh.box(sx - 0.08 * u, sy + 0.015 * u, 0.115 * u, 0.12 * u, 0.03 * u, 0.08 * u, color="#1e293b", hover="P · Packing / charging station")
    st_mesh.box(sx + 0.14 * u, sy, 0.115 * u, 0.05 * u, 0.05 * u, 0.11 * u, color="#334155", hover="P · Packing / charging station")
    st_mesh.box(sx + 0.14 * u, sy, 0.225 * u, 0.055 * u, 0.055 * u, 0.02 * u, color="#38bdf8", hover="P · Packing / charging station")
    fig.add_trace(st_mesh.trace(hover="P · Packing / charging station"))

    fig.add_trace(
        go.Scatter3d(
            x=[sx - 0.10 * u], y=[sy - 0.10 * u], z=[0.22 * u],
            mode="text", text=["⚡ P · Pack"],
            textfont=dict(color="#7dd3fc", size=10),
            hoverinfo="skip", showlegend=False,
        )
    )


def _append_trolley_geometry(
    bodies: Mesh, darks: Mesh, batteries: Mesh,
    cart: str, cx_: float, cy_: float, soc: float, yaw: float,
    col: str, label: str, dead: bool, u: float,
) -> float:
    """Append one trolley's meshes into shared scene-wide Mesh builders; returns battery top z."""
    body_col = "#555555" if dead else col
    dark_col = "#1b262c"
    nose_col = "#64748b" if dead else "#e2e8f0"
    tip = f"{cart} · {label} · battery {soc:.1f}%"

    cl, cw = 0.28 * u, 0.17 * u
    wz = 0.028 * u

    # 4 wheels
    for sx in (-1, 1):
        for sy in (-1, 1):
            wx = cx_ + math.cos(yaw) * sx * cl * 0.34 - math.sin(yaw) * sy * cw * 0.44
            wy = cy_ + math.sin(yaw) * sx * cl * 0.34 + math.cos(yaw) * sy * cw * 0.44
            darks.box(wx, wy, 0.0, 0.045 * u, 0.022 * u, wz, yaw, color=dark_col, hover=tip)

    # Chassis deck
    darks.box(cx_, cy_, wz, cl, cw, 0.022 * u, yaw, color=dark_col, hover=tip)
    # Front nose bumper
    fx_n = cx_ + math.cos(yaw) * cl * 0.47
    fy_n = cy_ + math.sin(yaw) * cl * 0.47
    bodies.box(fx_n, fy_n, wz + 0.003 * u, 0.022 * u, cw * 0.84, 0.024 * u, yaw, color=nose_col, hover=tip)

    # Two coloured totes on the deck
    for tx in (-cl * 0.21, cl * 0.20):
        bx = cx_ + math.cos(yaw) * tx
        by = cy_ + math.sin(yaw) * tx
        bodies.box(bx, by, wz + 0.022 * u, cl * 0.34, cw * 0.80, 0.07 * u, yaw, color=body_col, hover=tip)

    # U-shaped push handle at the back
    hx = cx_ - math.cos(yaw) * cl * 0.45
    hy = cy_ - math.sin(yaw) * cl * 0.45
    for sy in (-1, 1):
        px = hx - math.sin(yaw) * sy * cw * 0.40
        py = hy + math.cos(yaw) * sy * cw * 0.40
        darks.box(px, py, wz + 0.022 * u, 0.018 * u, 0.018 * u, 0.14 * u, yaw, color=dark_col, hover=tip)
    darks.box(hx, hy, wz + 0.155 * u, 0.022 * u, cw * 0.88, 0.020 * u, yaw, color=dark_col, hover=tip)

    # Flush non-overlapping battery bar
    bl, bh, bd = 0.24 * u, 0.025 * u, 0.022 * u
    bz = wz + 0.22 * u
    frac = max(0.0, min(1.0, soc / 100.0))
    bcol = "#ff6b73" if soc <= 20 else ("#ffca5c" if soc < 60 else "#65e69a")
    x_start = cx_ - bl / 2
    if frac > 0.01:
        batteries.box(x_start + (bl * frac) / 2, cy_, bz, bl * frac, bd, bh, color=bcol, hover=tip)
    if frac < 0.99:
        rem = 1.0 - frac
        batteries.box(x_start + bl * frac + (bl * rem) / 2, cy_, bz, bl * rem, bd, bh, color="#1d2d27", hover=tip)
    batteries.box(cx_ + bl / 2 + 0.008 * u, cy_, bz + 0.003 * u, 0.010 * u, bd * 0.60, bh * 0.60, color="#64748b", hover=tip)
    return bz + bh


# ----------------------------------------------------------------------------------------------- the figure
def warehouse_figure_3d(
    G: nx.Graph,
    router: Any,
    carts: Sequence[str],
    snap: dict[str, Any],
    view: str = "TO-BE",
    lanes: bool = True,
    hidden: frozenset[str] | set[str] = frozenset(),
    jobs: dict[str, dict[str, Any]] | None = None,
    colors: Sequence[str] = ("#00e69d", "#50a7ff", "#ffb84d", "#e879f9", "#ff6b73", "#efefef"),
    status: dict[str, tuple[str, str, str]] | None = None,
    as_is_color: str = "#f0a44b",
    headings: HeadingTracker | None = None,
    uirevision: str = "map3d",
    height: int = 580,
) -> go.Figure:
    status = status or {}
    gap = float(G.graph["aisle_gap_m"])
    L = float(G.graph["aisle_len_m"])
    n = int(G.graph["n_aisles"])
    u = gap  # every size scales with aisle spacing
    faces = sorted((nd for nd, d in G.nodes(data=True) if d.get("kind") == "face"), key=lambda s: int(s[1:]))
    H = 0.28 * u  # low racks: carts and beacons always visible from every angle
    rw = 0.26 * u
    zr = 0.016 * u  # base z-layer offset for floor elements

    # --- Compute scene bounds from graph nodes so both layouts are always centred and fully visible ---
    gxs = [float(d["x"]) for _, d in G.nodes(data=True)]
    gys = [float(d["y"]) for _, d in G.nodes(data=True)]
    px_, py_ = float(G.nodes["P"]["x"]), float(G.nodes["P"]["y"])
    x0 = min(min(gxs), px_) - 0.80 * u
    x1 = max(max(gxs), (n + 0.5) * gap) + 0.40 * u
    y0 = min(min(gys), py_) - 0.60 * u
    y1 = max(max(gys), L) + 0.35 * u

    dx_span = x1 - x0
    dy_span = y1 - y0
    max_xy = max(dx_span, dy_span, 1e-6)
    x_mid = (x0 + x1) / 2
    y_mid = (y0 + y1) / 2

    # Explicit aspect ratio: x, y proportional to real extents; z modest so racks are crisp
    ax_r = dx_span / max_xy
    ay_r = dy_span / max_xy
    az_r = min(0.22, 0.4 * min(ax_r, ay_r))  # never taller than the floor is wide

    fig = go.Figure()

    # 1. Floor slab + perimeter outline
    fig.add_trace(
        go.Mesh3d(
            x=[x0, x1, x1, x0], y=[y0, y0, y1, y1], z=[0, 0, 0, 0],
            i=[0, 0], j=[1, 2], k=[2, 3],
            color="#060f0b", opacity=1.0, hoverinfo="skip", showlegend=False, flatshading=True,
        )
    )
    fx_b, fy_b, fz_b = _rect_outline(x_mid, y_mid, dx_span, dy_span, zr * 0.5)
    fig.add_trace(go.Scatter3d(x=fx_b, y=fy_b, z=fz_b, mode="lines", line=dict(color="#245946", width=3), hoverinfo="skip", showlegend=False))

    # 2. Walkable aisle network — raised clearly above floor to avoid z-fighting
    ex: list[float | None] = []
    ey: list[float | None] = []
    ez: list[float | None] = []
    for a, b in G.edges:
        ex += [G.nodes[a]["x"], G.nodes[b]["x"], None]
        ey += [G.nodes[a]["y"], G.nodes[b]["y"], None]
        ez += [zr, zr, None]
    fig.add_trace(go.Scatter3d(x=ex, y=ey, z=ez, mode="lines", line=dict(color="#3d9070", width=4), hoverinfo="skip", showlegend=False))

    # 3. Racks, bins, rack labels & packing station
    bin_z = _add_racks_and_bins(fig, G, faces, u, gap, L, n, H, rw)
    _add_packing_station(fig, px_, py_, x0, y0, u)

    # 4. Lane offsets
    spacing = lane_spacing(gxs, gys, len(carts), gap) if lanes else 0.0
    if lanes and len(carts) > 1:
        spacing = min(spacing, (0.22 * u) / (len(carts) - 1))
    offs = lane_offsets(len(carts), spacing)
    layer = max(spacing * 0.36, 0.022 * u) if lanes else 0.022 * u
    shown_as_is = False

    def path_xy(nodes: list[str]) -> tuple[list[float], list[float]]:
        p = expand(router, nodes) if len(nodes) > 1 else nodes
        return [G.nodes[q]["x"] for q in p], [G.nodes[q]["y"] for q in p]

    # Shared merged mesh builders for ALL trolleys
    trolley_bodies, trolley_darks, trolley_bats = Mesh(), Mesh(), Mesh()
    lbl_x: list[float] = []
    lbl_y: list[float] = []
    lbl_z: list[float] = []
    lbl_txt: list[str] = []
    lbl_col: list[str] = []
    lbl_tip: list[str] = []

    for i, cart in enumerate(carts):
        col = colors[i % len(colors)]
        ox, oy = offs[i]
        state = snap["states"].get(cart, {})
        route = snap["routes"].get(cart, {})
        stat = snap["status"].get(cart, {})
        hide = cart in hidden
        job = (jobs or {}).get(cart) or {"pending_orders": stat.get("pending_orders", {}), "picked": stat.get("picked", [])}
        # each cart's routes sit at a distinct z to avoid z-fighting between carts
        z_asis = zr * (2.5 + i * 0.6)
        z_tobe = zr * (3.0 + i * 0.6)

        # --- AS-IS route (dashed) ---
        if not hide and view in ("AS-IS", "Compare"):
            nodes = [q for q in (route.get("as_is") or []) if q in G.nodes]
            x, y = path_xy(nodes)
            if len(x) > 1:
                compare = view == "Compare"
                dx, dy, dz = _dashed_xyz(
                    [v + ox - layer for v in x], [v + oy - layer for v in y],
                    z_asis, dash_len=0.14 * u, gap_len=0.09 * u,
                )
                fig.add_trace(go.Scatter3d(
                    x=dx, y=dy, z=dz, mode="lines",
                    line=dict(color=as_is_color if compare else col, width=4),
                    name="AS-IS (S-shape)" if compare else f"{cart} AS-IS",
                    legendgroup="asis" if compare else cart,
                    showlegend=not (compare and shown_as_is), hoverinfo="skip",
                ))
                shown_as_is = shown_as_is or compare

        # --- TO-BE route (solid) ---
        if not hide and view in ("TO-BE", "Compare"):
            nodes = [q for q in (route.get("to_be") or []) if q in G.nodes]
            x, y = path_xy(nodes)
            if len(x) > 1:
                fig.add_trace(go.Scatter3d(
                    x=[v + ox for v in x], y=[v + oy for v in y], z=[z_tobe] * len(x),
                    mode="lines", line=dict(color=col, width=6 if len(carts) <= 3 else 5),
                    name=f"{cart} route", legendgroup=cart, hoverinfo="skip",
                ))

        # --- Pending pick beacons (staggered per cart) ---
        pend = {} if hide else {f: o for f, o in job["pending_orders"].items() if f in G.nodes}
        if pend:
            bx_l: list[float | None] = []
            by_l: list[float | None] = []
            bz_l: list[float | None] = []
            stagger_y = (i - (len(carts) - 1) / 2) * 0.07 * u
            top_z = H + (0.18 + (i % 3) * 0.06) * u
            mx, my = [], []
            for f in pend:
                fx = G.nodes[f]["x"] - gap / 2 + rw / 2 + 0.02 * u
                fyy = G.nodes[f]["y"] + stagger_y
                bx_l += [fx, fx, None]
                by_l += [fyy, fyy, None]
                bz_l += [bin_z + 0.04 * u, top_z, None]
                mx.append(fx)
                my.append(fyy)
            fig.add_trace(go.Scatter3d(
                x=bx_l, y=by_l, z=bz_l, mode="lines",
                line=dict(color=col, width=3), hoverinfo="skip", legendgroup=cart, showlegend=False,
            ))
            fig.add_trace(go.Scatter3d(
                x=mx, y=my, z=[top_z] * len(pend), mode="markers+text",
                text=[_short_order_tag(o) for o in pend.values()],
                textposition="top center", textfont=dict(color=col, size=10),
                marker=dict(size=6, color=col, symbol="diamond", line=dict(color="white", width=1)),
                hovertext=[f"{f} · {', '.join(o)} · to pick by {cart}" for f, o in pend.items()],
                hoverinfo="text", legendgroup=cart, showlegend=False,
            ))

        # --- Picked rings ---
        done = [] if hide else [p for p in job["picked"] if p["face"] in G.nodes]
        if done:
            rx: list[float | None] = []
            ry: list[float | None] = []
            rz: list[float | None] = []
            for p in done:
                cx_, cy_, cz_ = _circle(G.nodes[p["face"]]["x"] + ox, G.nodes[p["face"]]["y"] + oy, 0.07 * u, zr * 1.8)
                rx += cx_ + [None]
                ry += cy_ + [None]
                rz += cz_ + [None]
            fig.add_trace(go.Scatter3d(x=rx, y=ry, z=rz, mode="lines", line=dict(color=col, width=3), hoverinfo="skip", legendgroup=cart, showlegend=False))
            fig.add_trace(go.Scatter3d(
                x=[G.nodes[p["face"]]["x"] - gap / 2 + rw / 2 + 0.02 * u for p in done],
                y=[G.nodes[p["face"]]["y"] for p in done],
                z=[bin_z + 0.11 * u] * len(done), mode="markers",
                marker=dict(size=3, color=col, symbol="circle", line=dict(color="white", width=1)),
                hovertext=[f"{p['face']} · picked ✓ · {', '.join(p['orders'])} · {cart}" for p in done],
                hoverinfo="text", legendgroup=cart, showlegend=False,
            ))

        # --- Trolley + status ring + label ---
        if state:
            cx_, cy_ = float(state.get("x", 0)) + ox, float(state.get("y", 0)) + oy
            soc = float(state.get("soc", 0))
            kind = stat.get("status", "")
            ring = status.get(kind, ("", "", "#65e69a"))[2]
            label = status.get(kind, ("live", "", ""))[0] or "live"
            yaw = headings.update(cart, cx_, cy_) if headings else math.pi / 2
            dead = kind in ("unavailable", "offline")

            bat_top = _append_trolley_geometry(
                trolley_bodies, trolley_darks, trolley_bats,
                cart, cx_, cy_, soc, yaw, col, label, dead, u,
            )

            # Status ring on the floor (this trace carries name=cart for test assertions)
            rx_, ry_, rz_ = _circle(cx_, cy_, 0.17 * u, zr * 2.0)
            fig.add_trace(go.Scatter3d(
                x=rx_, y=ry_, z=rz_, mode="lines", line=dict(color=ring, width=5),
                name=cart, legendgroup=cart, hoverinfo="skip", showlegend=False,
            ))

            # Stagger cart labels by index so they never overlap each other
            label_angle = math.pi / 2 + 2 * math.pi * i / max(len(carts), 1)
            lbl_x.append(cx_ + 0.75 * u * math.cos(label_angle))
            lbl_y.append(cy_ + 0.75 * u * math.sin(label_angle))
            lbl_z.append(bat_top + (0.08 + (i % 4) * 0.055) * u)
            lbl_txt.append(f"{'✖ ' if dead else ''}{cart} {soc:.0f}%")
            lbl_col.append("#9ca3af" if dead else col)
            lbl_tip.append(f"{cart} · {label} · battery {soc:.1f}%")

    # --- Merged trolley Mesh3d traces (bodies, darks, batteries) + merged cart labels ---
    for m in (trolley_bodies, trolley_darks, trolley_bats):
        if not m.empty():
            fig.add_trace(m.trace())
    if lbl_x:
        fig.add_trace(go.Scatter3d(
            x=lbl_x, y=lbl_y, z=lbl_z, mode="text",
            text=lbl_txt, textfont=dict(color=lbl_col, size=13),
            hovertext=lbl_tip, hoverinfo="text", showlegend=False,
        ))

    # --- Camera presets derived from scene bounds ---
    # The scene.camera eye is in normalised coordinates where the data centre maps to (0,0,0)
    # and the visible range is ~ [-1, 1] in each axis. We scale the eye distance so the whole
    # floor is always visible and centred.
    # Because aspectmode="manual" with our ratios makes the scene box non-cubic, we scale the
    # eye distance by the aspect ratio so longer axes don't get clipped.
    d_iso = 0.9
    iso = dict(
        eye=dict(x=-0.90 * ax_r * d_iso, y=-1.10 * ay_r * d_iso, z=0.95 * d_iso),
        center=dict(x=0.0, y=0.0, z=-0.06),
        up=dict(x=0, y=0, z=1),
    )
    top = dict(
        eye=dict(x=0.0, y=-0.001, z=1.2 * max(ax_r, ay_r)),
        center=dict(x=0.0, y=0.0, z=0.0),
        up=dict(x=0, y=1, z=0),
    )
    front = dict(
        eye=dict(x=0.0, y=-1.55 * max(ax_r, ay_r), z=0.35),
        center=dict(x=0.0, y=0.0, z=-0.05),
        up=dict(x=0, y=0, z=1),
    )
    side = dict(
        eye=dict(x=-1.55 * max(ax_r, ay_r), y=0.0, z=0.35),
        center=dict(x=0.0, y=0.0, z=-0.05),
        up=dict(x=0, y=0, z=1),
    )

    fig.update_layout(
        height=height,
        margin=dict(l=0, r=0, t=38, b=28),
        paper_bgcolor="rgba(0,0,0,0)",
        font=dict(color="#dff5e8"),
        legend=dict(orientation="h", y=-0.01, yanchor="top", x=0.5, xanchor="center"),
        uirevision=uirevision,
        hovermode="closest",
        scene=dict(
            xaxis=dict(visible=False, range=[x0, x1]),
            yaxis=dict(visible=False, range=[y0, y1]),
            zaxis=dict(visible=False, range=[0.0, H + 0.50 * u]),
            aspectmode="manual",
            aspectratio=dict(x=ax_r, y=ay_r, z=az_r),
            bgcolor="#07120e",
            dragmode="turntable",
            camera=iso,
            uirevision=uirevision,
        ),
        updatemenus=[dict(
            type="buttons", direction="left",
            x=1.0, xanchor="right", y=1.02, yanchor="bottom", showactive=False,
            bgcolor="#163428", bordercolor="#31584b", font=dict(color="#dff5e8", size=11),
            pad=dict(r=2, t=2),
            buttons=[
                dict(label="3D", method="relayout", args=[{"scene.camera": iso}]),
                dict(label="Top", method="relayout", args=[{"scene.camera": top}]),
                dict(label="Front", method="relayout", args=[{"scene.camera": front}]),
                dict(label="Side", method="relayout", args=[{"scene.camera": side}]),
            ],
        )],
    )
    return fig

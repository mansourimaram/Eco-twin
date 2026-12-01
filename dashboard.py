"""ECO-TWIN TN live Streamlit dashboard.

Run through ``python start_demo.py`` or directly with
``streamlit run dashboard.py`` while the MQTT broker and twin are running.
"""
from __future__ import annotations

import json
import random
import threading
import time
from collections import deque
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from paho.mqtt import client as mqtt

from ecotwin.common import cart_ids
from ecotwin.dispatch import AUTO, DispatchCfg
from ecotwin.distribution import distribution, expand, sum_rows
from ecotwin.graph import face_nodes, layout_from_cfg
from ecotwin.jobview import FinishedTracker, job_view
from ecotwin.lanes import lane_offsets, lane_spacing, shift
from ecotwin.planner import Router
from twinio.config import load_config
from warehouse3d import HeadingTracker, warehouse_figure_3d

st.set_page_config(page_title="ECO-TWIN TN", page_icon="⚡", layout="wide")

CSS = """
<style>
[data-testid="stAppViewContainer"] {background: radial-gradient(circle at 10% 0%, #102b25 0, #07130f 38%, #050908 100%);}
[data-testid="stHeader"] {background: rgba(0,0,0,0);}
.eco-title {font-size:2rem;font-weight:800;letter-spacing:.02em;color:#f5fff9;margin-bottom:.1rem}
.eco-sub {color:#9fcdb8;margin-bottom:1rem}
.card {background:linear-gradient(145deg,rgba(20,54,44,.96),rgba(8,24,19,.96));border:1px solid #245b49;border-radius:16px;padding:15px;min-height:128px;box-shadow:0 8px 25px rgba(0,0,0,.22)}
.cart-name {font-weight:800;font-size:1.05rem;color:#eafff1}.muted{color:#9fc0b1;font-size:.82rem}.big{font-size:1.65rem;font-weight:800;color:white}.ok{color:#65e69a}.warn{color:#ffca5c}.bad{color:#ff6b73}
.info{color:#6cb4ff}.chip{display:inline-block;margin:2px 4px 0 0;padding:1px 8px;border-radius:999px;font-size:.72rem;border:1px solid #2b7059;background:#10382d;color:#bff7d5}
.chip.merge{border-color:#e879f9;color:#f5c2ff;background:#3a1740}
.bat{height:9px;border-radius:6px;background:#0d2a21;overflow:hidden;margin-top:6px;border:1px solid #1d4a3b}.bat>div{height:100%;border-radius:6px}
.crit{animation:blink 1s infinite}@keyframes blink{50%{opacity:.35}}
.card.crit-card{border-color:#ff6b73;box-shadow:0 0 14px rgba(255,107,115,.35)}.card.dead{opacity:.72;border-color:#7a2b31}
.pill {display:inline-block;padding:3px 9px;border-radius:999px;background:#173f33;color:#bff7d5;font-size:.76rem;border:1px solid #2b7059}
</style>
"""
st.markdown(CSS, unsafe_allow_html=True)

CFG = load_config()
CARTS = cart_ids(CFG)
G = layout_from_cfg(CFG)
FACES = face_nodes(G)
ROOT = CFG["topic_root"]
D = DispatchCfg.from_cfg(CFG)
CART_COLORS = ["#00e69d", "#50a7ff", "#ffb84d", "#e879f9", "#ff6b73", "#efefef"]
LINGER_S = 3.0  # a finished order stays on the map this long, then its lines are removed
AS_IS_COLOR, TO_BE_COLOR = "#f0a44b", "#24c982"  # same colours as the original AS-IS / TO-BE bar chart
STATUS = {  # status -> (label, css class, colour)
    "available": ("AVAILABLE", "ok", "#65e69a"),
    "busy": ("BUSY", "info", "#6cb4ff"),
    "low_battery": ("LOW BATTERY", "warn", "#ffca5c"),
    "charging": ("CHARGING / BLOCKED", "bad", "#ff6b73"),
    "unavailable": ("UNAVAILABLE · 0 %", "bad", "#ff6b73"),
    "offline": ("OFFLINE", "warn", "#8a9a92"),
}


class LiveStore:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.connected = False
        self.twin_online = False
        self.last_message = 0.0
        self.states: dict[str, dict[str, Any]] = {c: {} for c in CARTS}
        self.routes: dict[str, dict[str, Any]] = {c: {} for c in CARTS}
        self.commands: dict[str, dict[str, Any]] = {c: {} for c in CARTS}
        self.orders: dict[str, dict[str, Any]] = {c: {} for c in CARTS}
        self.status: dict[str, dict[str, Any]] = {c: {} for c in CARTS}  # twin -> per-cart availability / workload / assignments
        self.route_rx: dict[str, float] = {}  # arrival time of the latest route / status message per cart
        self.status_rx: dict[str, float] = {}
        self.order_book: dict[str, Any] = {}  # twin -> per order and line: cart, state, history
        self.alerts: deque[dict[str, Any]] = deque(maxlen=100)
        self.client = self._make_client()
        self.client.connect_async(CFG["broker"]["host"], int(CFG["broker"]["port"]), 30)
        self.client.loop_start()

    def _make_client(self):
        try:
            c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"dashboard-{random.randint(1000,9999)}")
        except (AttributeError, TypeError):
            c = mqtt.Client(client_id=f"dashboard-{random.randint(1000,9999)}")
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_message = self._on_message
        c.reconnect_delay_set(1, 10)
        return c

    def _on_connect(self, client, userdata, flags, reason_code, properties=None):
        ok = int(reason_code) == 0 if hasattr(reason_code, "__int__") else reason_code == 0
        with self.lock:
            self.connected = bool(ok)
        if ok:
            client.subscribe(f"{ROOT}/#", qos=0)

    def _on_disconnect(self, client, userdata, disconnect_flags=None, reason_code=0, properties=None):
        with self.lock:
            self.connected = False
            self.twin_online = False

    def _on_message(self, client, userdata, msg):
        try:
            data = json.loads(msg.payload.decode("utf-8"))
            if not isinstance(data, dict):
                return
        except (UnicodeDecodeError, ValueError):
            return
        parts = msg.topic.split("/")
        now = time.time()
        with self.lock:
            self.last_message = now
            if len(parts) == 3 and parts[1] == "twin":
                if parts[2] == "status":
                    self.twin_online = bool(data.get("online"))
                elif parts[2] == "orders":
                    self.order_book = data.get("orders", {})
                elif parts[2] == "alert":
                    self.alerts.appendleft({"cart": "twin", **data})
                return
            if len(parts) == 3 and parts[1] == AUTO:  # alerts about orders sent to ecotwin/auto/order
                if parts[2] == "alert":
                    self.alerts.appendleft({"cart": AUTO, **data})
                return
            if len(parts) != 3 or parts[1] not in CARTS:
                return
            cart, kind = parts[1], parts[2]
            if kind == "state":
                self.states[cart] = data
            elif kind == "route":
                self.routes[cart] = data
                self.route_rx[cart] = now
            elif kind == "cmd":
                self.commands[cart] = data
            elif kind == "order":
                self.orders[cart] = data
            elif kind == "status":
                self.status[cart] = data
                self.status_rx[cart] = now
            elif kind == "alert":
                self.alerts.appendleft({"cart": cart, **data})

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "connected": self.connected,
                "twin_online": self.twin_online,
                "last_message": self.last_message,
                "states": {k: dict(v) for k, v in self.states.items()},
                "routes": {k: dict(v) for k, v in self.routes.items()},
                "commands": {k: dict(v) for k, v in self.commands.items()},
                "orders": {k: dict(v) for k, v in self.orders.items()},
                "status": {k: dict(v) for k, v in self.status.items()},
                "route_rx": dict(self.route_rx),
                "status_rx": dict(self.status_rx),
                "book": dict(self.order_book),
                "alerts": list(self.alerts),
            }

    def send_order(self, cart: str, lines: list[str]) -> bool:
        if not self.connected or not lines:
            return False
        info = self.client.publish(f"{ROOT}/{cart}/order", json.dumps({"lines": lines}), qos=1)
        return info.rc == mqtt.MQTT_ERR_SUCCESS

    def send_sim(self, cart: str, soc: float) -> bool:
        """DEMO: force a cart's battery level (node_sim listens on ecotwin/<cart>/sim)."""
        if not self.connected:
            return False
        return self.client.publish(f"{ROOT}/{cart}/sim", json.dumps({"soc": soc}), qos=1).rc == mqtt.MQTT_ERR_SUCCESS


@st.cache_resource
def get_store() -> LiveStore:
    return LiveStore()


STORE = get_store()


@st.cache_resource
def get_router() -> Router:
    return Router(G)


ROUTER = get_router()


FACE_SET = set(FACES)
MAP_CFG = {"scrollZoom": True, "displaylogo": False, "doubleClick": "reset", "modeBarButtonsToRemove": ["select2d", "lasso2d"]}


def _nodes(route: dict[str, Any], key: str) -> list[str]:
    return [n for n in route.get(key, []) if n in G.nodes]


def _line(nodes: list[str]) -> tuple[list[float], list[float]]:
    path = expand(ROUTER, nodes) if len(nodes) > 1 else nodes  # follow the aisles instead of cutting through racks
    return [G.nodes[n]["x"] for n in path], [G.nodes[n]["y"] for n in path]


def warehouse_figure(snap: dict[str, Any], view: str = "TO-BE", lanes: bool = True, hidden: frozenset[str] | set[str] = frozenset(), jobs: dict[str, dict[str, Any]] | None = None) -> go.Figure:
    """view: TO-BE (remaining optimised route), AS-IS (fixed S-shape trips) or Compare (both).
    A constant ``uirevision`` + a fixed chart key keep zoom / pan across the 1 s live updates.
    lanes: give every cart its own parallel lane (ecotwin/lanes.py) so routes of different carts never overlap.
    hidden: carts whose order is finished: their route lines, pending and picked markers are not drawn (the cart is).
    jobs: per cart {"pending_orders", "picked"} of the CURRENT job (ecotwin/jobview.py); defaults to the status message."""
    fig = go.Figure()
    ex: list[float | None] = []
    ey: list[float | None] = []
    for a, b in G.edges:  # all aisle segments in ONE trace (one trace per segment made the original slow)
        ex += [G.nodes[a]["x"], G.nodes[b]["x"], None]
        ey += [G.nodes[a]["y"], G.nodes[b]["y"], None]
    fig.add_trace(go.Scatter(x=ex, y=ey, mode="lines", line=dict(color="#31584b", width=3), hoverinfo="skip", showlegend=False))
    faces = [n for n, d in G.nodes(data=True) if d.get("kind") == "face"]
    fig.add_trace(go.Scatter(x=[G.nodes[n]["x"] for n in faces], y=[G.nodes[n]["y"] for n in faces], text=faces, mode="markers+text", textposition="middle right", marker=dict(size=9, color="#72d69a"), name="Pick faces", hoverinfo="text"))
    shown_as_is = False
    xs_all, ys_all = [d["x"] for _, d in G.nodes(data=True)], [d["y"] for _, d in G.nodes(data=True)]
    spacing = lane_spacing(xs_all, ys_all, len(CARTS), G.graph.get("aisle_gap_m")) if lanes else 0.0
    offs = lane_offsets(len(CARTS), spacing)  # (0, 0) for every cart when lanes are off
    layer = spacing / 3  # within one cart's lane, AS-IS sits just beside TO-BE (Compare view)
    lw = 3 if len(CARTS) <= 3 else 2
    for i, cart in enumerate(CARTS):
        col = CART_COLORS[i % len(CART_COLORS)]
        ox, oy = offs[i]
        state, route, stat = snap["states"].get(cart, {}), snap["routes"].get(cart, {}), snap["status"].get(cart, {})
        hide = cart in hidden
        job = (jobs or {}).get(cart) or {"pending_orders": stat.get("pending_orders", {}), "picked": stat.get("picked", [])}
        if not hide and view in ("AS-IS", "Compare"):
            x, y = shift(*_line(_nodes(route, "as_is")), ox - layer, oy - layer)
            if len(x) > 1:
                compare = view == "Compare"
                fig.add_trace(go.Scatter(x=x, y=y, mode="lines", line=dict(color=AS_IS_COLOR if compare else col, width=2 if compare or lw == 2 else 3, dash="dash"), name="AS-IS (S-shape)" if compare else f"{cart} AS-IS", legendgroup="asis" if compare else cart, showlegend=not (compare and shown_as_is), hoverinfo="skip"))
                shown_as_is = shown_as_is or compare
        if not hide and view in ("TO-BE", "Compare"):
            x, y = shift(*_line(_nodes(route, "to_be")), ox, oy)
            if len(x) > 1:
                fig.add_trace(go.Scatter(x=x, y=y, mode="lines", line=dict(color=col, width=lw, dash="dot"), name=f"{cart} route", legendgroup=cart, hoverinfo="skip"))
        pend = {} if hide else {f: o for f, o in job["pending_orders"].items() if f in G.nodes}
        if pend:  # lines still to pick, tagged with their order(s); star = shared by several orders
            fig.add_trace(go.Scatter(x=[G.nodes[f]["x"] + ox for f in pend], y=[G.nodes[f]["y"] + oy for f in pend], mode="markers+text", text=[",".join(o) for o in pend.values()], textposition="middle left", textfont=dict(color=col, size=11), marker=dict(size=13, color=col, symbol=["star" if len(o) > 1 else "diamond" for o in pend.values()], line=dict(color="white", width=1)), hovertext=[f"{f} · {', '.join(o)} · to pick by {cart}" for f, o in pend.items()], hoverinfo="text", legendgroup=cart, showlegend=False))
        done = [] if hide else [x for x in job["picked"] if x["face"] in G.nodes]
        if done:  # completed picks
            fig.add_trace(go.Scatter(x=[G.nodes[x["face"]]["x"] + ox for x in done], y=[G.nodes[x["face"]]["y"] + oy for x in done], mode="markers", marker=dict(size=11, color="rgba(0,0,0,0)", symbol="circle", line=dict(color=col, width=2)), hovertext=[f"{x['face']} · picked ✓ · {', '.join(x['orders'])} · {cart}" for x in done], hoverinfo="text", legendgroup=cart, showlegend=False))
        if state:
            kind = stat.get("status", "")
            ring = STATUS.get(kind, STATUS["available"])[2]
            dead = kind == "unavailable"
            fig.add_trace(go.Scatter(x=[state.get("x", 0) + ox], y=[state.get("y", 0) + oy], mode="markers+text", text=[f"{cart} {float(state.get('soc', 0)):.0f}%"], textposition="top center", marker=dict(size=17, color=col, symbol="x" if dead else "square", line=dict(color=ring, width=3)), hovertext=[f"{cart} · {STATUS.get(kind, ('', '', ''))[0] or 'live'} · battery {float(state.get('soc', 0)):.1f}%"], hoverinfo="text", name=cart, legendgroup=cart))
    fig.update_layout(height=480, margin=dict(l=5, r=5, t=25, b=5), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#08130f", font=dict(color="#dff5e8"), legend=dict(orientation="h", y=1.08), dragmode="pan", hovermode="closest", uirevision=f"map-{st.session_state.get('map_rev', 0)}", xaxis=dict(title="x (m)", gridcolor="#163428"), yaxis=dict(title="y (m)", gridcolor="#163428", scaleanchor="x", scaleratio=1))
    return fig


def comparison_figure(rows: list[dict[str, Any]]) -> go.Figure:
    carts = [r["Cart"] for r in rows]
    custom = [[r["Orders"], r["Lines"], r["Saving (%)"]] for r in rows]
    fig = go.Figure()
    fig.add_trace(go.Bar(name="AS-IS · one S-shape trip per order", x=carts, y=[r["AS-IS (m)"] for r in rows], marker_color=AS_IS_COLOR, customdata=custom, hovertemplate="<b>%{x}</b><br>AS-IS: %{y:.1f} m<br>Orders: %{customdata[0]}<br>Lines: %{customdata[1]}<extra></extra>"))
    fig.add_trace(go.Bar(name="TO-BE · optimised / merged route", x=carts, y=[r["TO-BE (m)"] for r in rows], marker_color=TO_BE_COLOR, customdata=custom, hovertemplate="<b>%{x}</b><br>TO-BE: %{y:.1f} m<br>Saving vs AS-IS: %{customdata[2]:.1f} %<br>Orders: %{customdata[0]}<br>Lines: %{customdata[1]}<extra></extra>"))
    fig.update_layout(title=dict(text="Walked distance per cart · AS-IS vs TO-BE", font=dict(size=14)), barmode="group", height=300, margin=dict(l=5, r=5, t=45, b=5), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#08130f", font=dict(color="#dff5e8"), legend=dict(orientation="h", y=-0.25), xaxis=dict(title="Cart"), yaxis=dict(title="Walked distance (m)", gridcolor="#163428"), uirevision="cmp")
    return fig


def zone_figure(rows: list[dict[str, Any]], view: str) -> go.Figure:
    zs = [r["zone"] for r in rows]
    fig = go.Figure()
    for key, pct, name, colr, on in (("as_is_m", "as_is_pct", "AS-IS", AS_IS_COLOR, view in ("AS-IS", "Compare")), ("to_be_m", "to_be_pct", "TO-BE (proposed)", TO_BE_COLOR, view in ("TO-BE", "Compare"))):
        if on:
            fig.add_trace(go.Bar(name=name, x=zs, y=[r[key] for r in rows], marker_color=colr, text=[f"{r[key]:.1f} m · {r[pct]:.0f}%" for r in rows], textposition="outside", customdata=[[r["lines"], r["lines_pct"], r[pct]] for r in rows], hovertemplate=f"<b>%{{x}}</b> · {name}<br>Walked: %{{y:.2f}} m (%{{customdata[2]:.1f}} % of the total)<br>Pick lines in this zone: %{{customdata[0]}} (%{{customdata[1]:.1f}} %)<extra></extra>"))
    fig.update_layout(title=dict(text=f"Walked metres per warehouse zone · {view}", font=dict(size=14)), barmode="group", height=320, margin=dict(l=5, r=5, t=45, b=5), paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="#08130f", font=dict(color="#dff5e8"), legend=dict(orientation="h", y=-0.25), xaxis=dict(title="Zone (A = aisle shelves, Cross = cross-aisles)"), yaxis=dict(title="Walked distance (m)", gridcolor="#163428"), uirevision="zones")
    return fig


def zone_rows(snap: dict[str, Any], who: str) -> list[dict[str, Any]]:
    """AS-IS vs TO-BE per zone from the routes the twin published (whole job of each cart: picked + remaining lines)."""
    parts = []
    for cart, r in snap["routes"].items():
        if not r or (who != "All carts" and cart != who):
            continue
        as_is, to_be = _nodes(r, "as_is"), _nodes(r, "to_be_full") or _nodes(r, "to_be")
        if len(as_is) > 1 and len(to_be) > 1:
            parts.append(distribution(G, ROUTER, as_is, to_be, [n for n in as_is if n in FACE_SET]))
    return sum_rows(parts)


def fmt_age(ts: float) -> str:
    if not ts:
        return "waiting"
    return f"{max(0, int(time.time()-ts))}s ago"


st.markdown('<div class="eco-title">⚡ ECO-TWIN TN · Live Control Center</div>', unsafe_allow_html=True)
st.markdown('<div class="eco-sub">Low-cost digital twin for energy-aware order picking · MQTT + UWB + RFID + SoC-aware routing</div>', unsafe_allow_html=True)

AUTO_LABEL = "Auto (best cart)"
with st.sidebar:
    st.header("Demo controls")
    chosen = st.selectbox("Target cart", [AUTO_LABEL, *CARTS], help="Auto: the twin merges the order into a cart already passing by, or picks the best available cart (distance, workload, battery).")
    chosen_cart = AUTO if chosen == AUTO_LABEL else chosen
    count = st.slider("Number of pick faces", 1, min(10, len(FACES)), min(6, len(FACES)))
    chosen_faces = st.multiselect("Pick faces", FACES, default=[])
    if st.button("Send random order", type="primary", use_container_width=True):
        lines = random.sample(FACES, min(count, len(FACES)))
        st.success(f"Order sent to {chosen}: {lines}" if STORE.send_order(chosen_cart, lines) else "MQTT is not connected yet")
    if st.button("Send selected faces", use_container_width=True, disabled=not chosen_faces):
        st.success(f"Order sent to {chosen}: {chosen_faces}" if STORE.send_order(chosen_cart, chosen_faces) else "MQTT is not connected yet")
    st.radio("Map view", ["3D", "2D"], index=0, horizontal=True, key="map_mode", help="3D: racks, trolleys and routes in 3D (drag = rotate, scroll = zoom). 2D: the original flat map.")
    st.checkbox("Separate cart lanes (no overlapping lines)", value=True, key="lanes_on", help="Each cart is drawn in its own parallel lane so carts sharing an aisle stay visible. Positions are shifted by a few centimetres on the map only.")
    st.checkbox("Keep finished orders on the map", value=False, key="keep_done", help="Off: when a cart has picked everything and is back at the packing point, its route lines and pick markers disappear after a few seconds, so only the current orders are drawn. On: they stay until the cart gets a new order.")
    st.divider()
    st.caption("Battery test (demo)")
    sim_cart = st.selectbox("Cart", CARTS, key="sim_cart")
    if st.button("Drain battery to 0 %", use_container_width=True):
        st.success(f"{sim_cart} battery forced to 0 %" if STORE.send_sim(sim_cart, 0.0) else "MQTT is not connected yet")
    st.divider()
    st.caption("Battery rule")
    st.write(f"Block below **{CFG['soc']['block_below_pct']}%** · Resume above **{CFG['soc']['resume_above_pct']}%**")
    st.write(f"Low **<{D.low_soc_pct:.0f}%** · Critical **≤{D.critical_soc_pct:.0f}%** · Hand-over at **{D.depleted_pct:.0f}%**")
    st.caption(f"Merge rule: proximity ≤ {D.proximity_m:g} m · detour ≤ {D.max_detour_m:g} m per line, ≤ {D.max_total_detour_m:g} m per order (config.yaml → dispatch).")
    st.caption("The demo uses accelerated battery drain and a high mispick rate so the jury can see the safety functions quickly.")


@st.fragment(run_every=1 / 30)
def live_panel() -> None:
    snap = STORE.snapshot()
    online_carts = sum(1 for s in snap["states"].values() if s and time.time() - float(s.get("t", 0)) < 5)
    total_as_is = sum(float(r.get("as_is_m", 0)) for r in snap["routes"].values())
    total_to_be = sum(float(r.get("to_be_m", 0)) for r in snap["routes"].values())
    saving = 100 * (total_as_is-total_to_be)/total_as_is if total_as_is else 0
    mispicks = sum(1 for a in snap["alerts"] if a.get("type") == "mispick")
    replans = sum(1 for a in snap["alerts"] if a.get("type") == "replan")

    a,b,c,d,e = st.columns(5)
    a.metric("MQTT", "Connected" if snap["connected"] else "Offline")
    b.metric("Digital twin", "Online" if snap["twin_online"] else "Waiting")
    c.metric("Live carts", f"{online_carts}/{len(CARTS)}")
    d.metric("Route saving", f"{saving:.1f}%", f"{total_as_is-total_to_be:.1f} m")
    e.metric("Alerts", str(mispicks), f"{replans} replans")
    st.caption(f"Last MQTT message: {fmt_age(snap['last_message'])}")

    for cart in CARTS:  # visual alerts for critical / empty batteries
        s, stat = snap["states"].get(cart, {}), snap["status"].get(cart, {})
        if s and stat.get("status") == "unavailable":
            st.error(f"🪫 {cart.upper()} is UNAVAILABLE (battery {float(s.get('soc', 0)):.0f} %): its unpicked lines were handed to another cart, picked lines stay in its history.")
        elif s and float(s.get("soc", 100)) <= D.critical_soc_pct:
            st.error(f"🔋 {cart.upper()} battery CRITICAL: {float(s.get('soc', 0)):.0f} % (≤ {D.critical_soc_pct:.0f} %)")

    cols = st.columns(len(CARTS))
    for col, cart in zip(cols, CARTS):
        s, r, cmd, stat = snap["states"].get(cart, {}), snap["routes"].get(cart, {}), snap["commands"].get(cart, {}), snap["status"].get(cart, {})
        soc = float(s.get("soc", 0))
        blocked = bool(cmd.get("block", False))
        fresh = bool(s) and time.time() - float(s.get("t", 0)) < 5
        kind = stat.get("status") or ("charging" if blocked else ("available" if fresh else "offline"))
        if s and not fresh:
            kind = "offline"
        label, cls, _ = STATUS.get(kind, STATUS["available"])
        if not s:
            label = "WAITING"
        critical, low = bool(s) and soc <= D.critical_soc_pct, bool(s) and soc < D.low_soc_pct
        bar = "#ff6b73" if critical else ("#ffca5c" if low else "#65e69a")
        pend = stat.get("pending_orders", {})
        per_order: dict[str, int] = {}
        for oids in pend.values():
            for o in oids:
                per_order[o] = per_order.get(o, 0) + 1
        chips = "".join(f'<span class="chip">{o} · {n}</span>' for o, n in per_order.items())
        if len(per_order) > 1:
            chips += '<span class="chip merge">MERGED</span>'
        work = f"{len(stat.get('pending', []))} to pick · {len(stat.get('picked', []))} ✓ picked" if stat else "no workload yet"
        extra = " crit-card" if critical else (" dead" if kind in ("unavailable", "offline") else "")
        big = "big crit bad" if critical else "big"
        fill = "crit" if critical else ""
        width = max(0.0, min(100.0, soc))
        with col:
            st.markdown(f'''<div class="card{extra}"><div class="cart-name">🛒 {cart.upper()}</div><div class="{cls}">{label}</div><div class="{big}">🔋 {soc:.1f}%</div><div class="bat"><div class="{fill}" style="width:{width:.0f}%;background:{bar}"></div></div><div class="muted">Position: ({float(s.get('x',0)):.1f}, {float(s.get('y',0)):.1f}) m</div><div class="muted">Workload: {work}</div><div>{chips}</div><div class="muted">Route: {float(r.get('to_be_m',0)):.1f} m · saving {float(r.get('saving_pct',0)):.1f}%</div></div>''', unsafe_allow_html=True)

    left, right = st.columns([1.6, 1])
    with left:
        st.subheader("Live warehouse twin")
        v1, v2 = st.columns([4, 1])
        choice = v1.radio("Route view", ["TO-BE (proposed)", "AS-IS", "Compare"], horizontal=True, key="route_view", label_visibility="collapsed")
        if v2.button("Reset view", use_container_width=True):
            st.session_state["map_rev"] = st.session_state.get("map_rev", 0) + 1
            st.session_state["warehouse_camera_preset"] = "3D"
        view = choice.split(" ")[0]
        now, px = time.time(), (G.nodes["P"]["x"], G.nodes["P"]["y"])
        tracker = st.session_state.setdefault("job_tracker", FinishedTracker(LINGER_S))
        jobs, hidden = {}, set()
        for cart in CARTS:
            s_ = snap["states"].get(cart, {})
            jv = job_view(snap["routes"].get(cart, {}), snap["status"].get(cart, {}), (float(s_["x"]), float(s_["y"])) if s_ else None, px, snap["route_rx"].get(cart, 0.0), snap["status_rx"].get(cart, 0.0), now)
            jobs[cart] = {"pending_orders": jv.pending_orders, "picked": jv.picked}
            if tracker.update(cart, jv.finished, now) and not st.session_state.get("keep_done", False):
                hidden.add(cart)
        if st.session_state.get("map_mode", "3D") == "3D":
            camera_preset = st.radio(
                "3D camera",
                ["3D", "Top", "Front", "Side"],
                horizontal=True,
                key="warehouse_camera_preset",
                label_visibility="collapsed",
            )
            camera_revision = f"map3d-{st.session_state.get('map_rev', 0)}-{camera_preset}"
            fig3d = warehouse_figure_3d(
                G, ROUTER, CARTS, snap, view, st.session_state.get("lanes_on", True),
                hidden, jobs, colors=CART_COLORS, status=STATUS, as_is_color=AS_IS_COLOR,
                headings=st.session_state.setdefault("heading_tracker", HeadingTracker()),
                uirevision=camera_revision,
            )
            cameras = {
                button.label: button.args[0]["scene.camera"]
                for button in fig3d.layout.updatemenus[0].buttons
            }
            fig3d.update_layout(scene_camera=cameras[camera_preset])
            fig3d.layout.updatemenus = ()
            st.plotly_chart(fig3d, use_container_width=True, key="warehouse-map-3d", config={**MAP_CFG, "displayModeBar": False})
            st.caption("Left-drag to rotate, right-drag to pan, scroll to zoom, double-click or Reset view to recenter. ◆ beacon = line to pick (★ shared order) · ○ ring = picked · 3D trolley = cart (floor ring = status colour, bar = SoC). Finished orders disappear a few seconds after the cart returns to P.")
        else:
            st.plotly_chart(warehouse_figure(snap, view, st.session_state.get("lanes_on", True), hidden, jobs), use_container_width=True, key="warehouse-map", config=MAP_CFG)
            st.caption("Scroll to zoom, drag to pan, double-click to reset. ◆ line to pick (label = order, ★ shared by several orders) · ○ picked · square = cart (ring = status colour). Each cart has its own lane, shifted a few centimetres, so carts sharing an aisle stay visible. Finished orders disappear a few seconds after the cart is back at P.")
    with right:
        st.subheader("AS-IS vs TO-BE")
        rows=[]
        for cart,r in snap["routes"].items():
            if r:
                stat = snap["status"].get(cart, {})
                orders = {o for p in stat.get("picked", []) for o in p["orders"]} | set(stat.get("orders", []))
                rows.append({"Cart":cart,"AS-IS (m)":r.get("as_is_m",0),"TO-BE (m)":r.get("to_be_m",0),"Saving (%)":r.get("saving_pct",0),"Replan":bool(r.get("replan",False)),"Orders":", ".join(sorted(orders)) or "-","Lines":len(stat.get("pending", [])) + len(stat.get("picked", []))})
        if rows:
            df=pd.DataFrame(rows)
            st.plotly_chart(comparison_figure(rows), use_container_width=True, key="cmp-chart", config={"displaylogo": False})
            st.dataframe(df.drop(columns=["Orders", "Lines"]), use_container_width=True, hide_index=True)
            with st.expander("What does this chart show?"):
                st.markdown("**Data:** the route each cart receives from the twin (`ecotwin/<cart>/route`), summed over the whole job of the cart (lines already picked + lines still to pick).\n\n"
                            "- **AS-IS (m)**: walked distance if every order were picked on its own trip from the packing point P with the fixed S-shape (aisle by aisle, alternating direction).\n"
                            "- **TO-BE (m)**: walked distance of the optimised route (OR-Tools TSP, turn + congestion cost); orders merged into one journey are one route.\n"
                            "- **Saving (%)** = (AS-IS − TO-BE) / AS-IS · **Replan** = the route was re-planned because the next aisle was occupied.")
        else:
            st.info("Waiting for the first route...")

    st.subheader("Picking-line distribution · AS-IS vs TO-BE")
    who = st.selectbox("Carts", ["All carts", *CARTS], key="dist_cart")
    view = st.session_state.get("route_view", "TO-BE (proposed)").split(" ")[0]
    zr = zone_rows(snap, who)
    if zr:
        zc1, zc2 = st.columns([1.3, 1])
        zc1.plotly_chart(zone_figure(zr, view), use_container_width=True, key="zone-chart", config={"displaylogo": False})
        cols_ = {"zone": "Zone", "lines": "Pick lines", "lines_pct": "Lines %", "as_is_m": "AS-IS (m)", "as_is_pct": "AS-IS %", "to_be_m": "TO-BE (m)", "to_be_pct": "TO-BE %"}
        keep = [k for k in cols_ if not (view == "TO-BE" and k.startswith("as_is")) and not (view == "AS-IS" and k.startswith("to_be"))]
        tot = {"zone": "Total", "lines": sum(r["lines"] for r in zr), "lines_pct": 100.0, "as_is_m": round(sum(r["as_is_m"] for r in zr), 2), "as_is_pct": 100.0, "to_be_m": round(sum(r["to_be_m"] for r in zr), 2), "to_be_pct": 100.0}
        zc2.dataframe(pd.DataFrame([*zr, tot])[keep].rename(columns=cols_), use_container_width=True, hide_index=True)
        st.caption("Zone = aisle A1…An (its shelves) or Cross (front/back cross-aisles). Pick lines per zone come from the orders and are the same in both views; what differs is the distance walked in each zone: AS-IS fixed S-shape vs the TO-BE optimised route. Use the route view switch above the map to change the view.")
    else:
        st.info("Waiting for the first route...")

    st.subheader("RFID, battery and replanning events")
    if snap["alerts"]:
        data=[]
        for item in snap["alerts"][:20]:
            stamp=time.strftime("%H:%M:%S", time.localtime(float(item.get("t",time.time()))))
            data.append({"Time":stamp,"Cart":item.get("cart",""),"Type":str(item.get("type","event")).upper(),"Message":item.get("msg","")})
        st.dataframe(pd.DataFrame(data), use_container_width=True, hide_index=True)
    else:
        st.info("No alert received yet.")

    st.subheader("Orders · traceability")
    book = snap["book"]
    if book:
        ob = []
        for oid, o in book.items():
            ls = o["lines"]
            ob.append({"Order": oid, "Status": str(o["status"]).upper(), "Lines": len(ls), "Picked": sum(1 for v in ls.values() if v["state"] == "picked"), "Carts": ", ".join(sorted({v["cart"] for v in ls.values() if v.get("cart")})) or "-", "Last event": (o["history"][-1]["event"] if o["history"] else "")})
        st.dataframe(pd.DataFrame(ob[::-1]), use_container_width=True, hide_index=True)
        with st.expander("Line-level history of one order"):
            pick_o = st.selectbox("Order", list(book)[::-1], key="trace_order")
            if pick_o in book:
                st.dataframe(pd.DataFrame([{"Line": f, "State": v["state"], "Cart": v.get("cart") or "-"} for f, v in book[pick_o]["lines"].items()]), use_container_width=True, hide_index=True)
                st.dataframe(pd.DataFrame([{"Time": time.strftime("%H:%M:%S", time.localtime(h["t"])), "Event": h["event"], "Cart": h.get("cart", ""), "Line": h.get("face", "")} for h in book[pick_o]["history"]]), use_container_width=True, hide_index=True)
    else:
        st.info("No order received yet.")

    st.subheader("Industrial impact target")
    x1,x2,x3,x4=st.columns(4)
    x1.metric("Travel", "-30%", "target")
    x2.metric("Energy", "-21%", "target")
    x3.metric("Mispicks", "0.8%", "from 2.0%")
    x4.metric("Battery life", "+40%", "target")
    st.caption("Target impact from the project hypothesis. Live route values above are measured by the running PoC.")


live_panel()

"""PROGRAM 2 - virtual cart node (replaces ESP32 + UWB + RFID + battery). Same MQTT messages as the firmware.

    python node_sim.py --cart cart2 --start-soc 80 --drain-x 300 --mispick-rate 10 [--uwb-noise]

--uwb-noise  positions from the SIMULATED UWB chain (noisy ranges to 4 anchors -> least squares -> Kalman):
             x, y = filtered estimate; x_raw, y_raw = raw fix.
--drain-x    multiplies battery drain so the SoC rule triggers within a minute (DEMO ONLY).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import signal
import time
from collections import deque

import numpy as np

from ecotwin.common import topics
from ecotwin.graph import face_nodes, layout_from_cfg, nearest_node, xy
from ecotwin.planner import Router
from ecotwin.rfid_check import epc_of
from ecotwin.soc import drain_pct
from ecotwin.uwb import KalmanCV, UwbModel, anchor_layout, measure_ranges, rack_segments, solve_ls
from twinio.config import load_config
from twinio.mqtt import connect_async, make_client, publish


def main() -> None:
    cfg = load_config()
    d = cfg["demo"]
    ap = argparse.ArgumentParser()
    ap.add_argument("--cart", default=None)
    ap.add_argument("--start-soc", type=float, default=d["start_soc"])
    ap.add_argument("--drain-x", type=float, default=d["drain_x"])
    ap.add_argument("--speed", type=float, default=d["speed_mps"])
    ap.add_argument("--dwell", type=float, default=d["dwell_s"])
    ap.add_argument("--mispick-rate", type=float, default=d["mispick_rate_pct"])
    ap.add_argument("--mispick-every", type=int, default=0, help="deterministic: every Nth pick is wrong")
    ap.add_argument("--uwb-noise", action="store_true", default=bool(d.get("uwb_noise", False)))
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--hz", type=float, default=5.0)
    args = ap.parse_args()
    rnd = random.Random(args.seed)
    cart = args.cart or cfg["cart_id"]
    T = topics(cfg, cart)
    G = layout_from_cfg(cfg)
    router = Router(G)
    faces = face_nodes(G)
    bat = cfg["battery"]
    lay = cfg["layouts"][cfg["active_layout"]]
    inbox: deque = deque()
    running = [True]
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: running.__setitem__(0, False))

    def on_message(c, u, m):
        try:
            inbox.append((m.topic.rsplit("/", 1)[-1], json.loads(m.payload)))
        except ValueError:
            print(f"[node {cart}] ignored malformed message on {m.topic}", flush=True)

    def on_connect(c, u, flags, rc, props=None):
        c.subscribe([(T["route"], 0), (T["cmd"], 0), (T["sim"], 0)])
        print(f"[node {cart}] connected to broker", flush=True)

    client = make_client(cfg, f"ecotwin-node-{cart}-{int(time.time())}", connect=False, on_connect=on_connect)
    client.on_message = on_message
    connect_async(client, cfg)
    client.loop_start()
    uwb = None
    if args.uwb_noise:
        W, H = (lay["n_aisles"] + 1) * lay["aisle_gap_m"], lay["aisle_len_m"]
        uwb = dict(
            model=UwbModel.from_cfg(cfg["uwb"]),
            anchors=anchor_layout("perimeter", 4, W, H),
            racks=rack_segments(lay["n_aisles"], H, lay["aisle_gap_m"]),
            kf=KalmanCV(),
            rng=np.random.default_rng(args.seed),
            last=None,
        )
    x, y = xy(G, "P")
    digits = "".join(ch for ch in cart if ch.isdigit())
    x -= 0.3 * (int(digits) - 1 if digits else 0)  # carts park side by side at the packing / charging station
    soc, blocked = args.start_soc, False
    waypoints: list[str] = []
    picks: set[str] = set()
    dwell_left, pick_count, epc_to_send = 0.0, 0, None
    dt = 1.0 / args.hz
    print(
        f"[node {cart}] at P, SoC {soc:.0f}%, mispick rate {args.mispick_rate:.0f}%, UWB noise {'on' if uwb else 'off'}",
        flush=True,
    )
    while running[0]:
        while inbox:
            kind, data = inbox.popleft()
            if kind == "route" and not blocked and isinstance(data.get("to_be"), list) and data["to_be"]:
                here, _ = nearest_node(G, x, y)
                seq = [here] + [n for n in data["to_be"] if n in G]
                full: list[str] = []
                for a, b in zip(seq[:-1], seq[1:]):
                    full += router.nodes(a, b)[1:]
                waypoints, picks = full, set(data["to_be"][1:-1]) & set(faces)  # [0] = start node, [-1] = P: never picked
                print(
                    f"[node {cart}] {'re-planned' if data.get('replan') else 'new'} route, {len(picks)} picks, {data.get('to_be_m')} m (AS-IS {data.get('as_is_m')} m)",
                    flush=True,
                )
            elif kind == "sim" and isinstance(data.get("soc"), (int, float)):  # DEMO: force the battery (dashboard button)
                soc = max(0.0, min(100.0, float(data["soc"])))
                print(f"[node {cart}] battery forced to {soc:.0f}%", flush=True)
            elif kind == "cmd":
                blocked = bool(data.get("block"))
                if blocked:
                    waypoints, picks = router.nodes(nearest_node(G, x, y)[0], "P")[1:], set()
                    if soc <= 0:  # a flat battery cannot drive to the charger
                        waypoints = []
                print(f"[node {cart}] ALARM LED {'ON' if data.get('alarm') else 'off'} - {data.get('reason')}", flush=True)
        if dwell_left > 0:
            dwell_left -= dt
        elif waypoints and soc <= 0:
            waypoints, picks = [], set()  # battery empty: the cart stops where it is (the twin hands its lines over)
        elif waypoints:
            tx, ty = xy(G, waypoints[0])
            dist = math.hypot(tx - x, ty - y)
            step = args.speed * dt
            if dist <= step:
                x, y = tx, ty
                node = waypoints.pop(0)
                if node in picks:
                    picks.discard(node)
                    pick_count += 1
                    wrong = (
                        (pick_count % args.mispick_every == 0) if args.mispick_every else rnd.random() * 100 < args.mispick_rate
                    )
                    epc_to_send = epc_of(faces[(faces.index(node) + 1) % len(faces)] if wrong else node)
                    dwell_left = args.dwell
            else:
                x, y = x + step * (tx - x) / dist, y + step * (ty - y) / dist
            soc = max(0.0, soc - drain_pct(min(step, dist), bat["wh_per_m"], bat["capacity_wh"]) * args.drain_x)
        elif soc < 100 and blocked:
            soc = min(100.0, soc + 0.5)  # on the charger (DEMO speed)
        msg: dict = {"t": round(time.time(), 2), "x": round(x, 3), "y": round(y, 3), "soc": round(soc, 1)}
        if uwb:
            r, _ = measure_ranges(uwb["rng"], uwb["model"], uwb["anchors"], np.array([x, y]), uwb["racks"])
            fix = solve_ls(uwb["anchors"], r, uwb["last"])
            if fix is not None:
                uwb["last"] = fix
                msg["x_raw"], msg["y_raw"] = round(float(fix[0]), 3), round(float(fix[1]), 3)
            est = uwb["kf"].step(fix, dt)
            if est is not None:
                msg["x"], msg["y"] = round(float(est[0]), 3), round(float(est[1]), 3)
        if epc_to_send:
            msg["epc"], epc_to_send = epc_to_send, None
        publish(client, T["state"], msg)
        time.sleep(dt)
    client.loop_stop()
    client.disconnect()
    print(f"[node {cart}] stopped", flush=True)


if __name__ == "__main__":
    main()

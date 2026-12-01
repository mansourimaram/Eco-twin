"""SimPy model of the full warehouse (6 pickers, 6 carts) - ablation scenarios S0..S4.

    S0   AS-IS           one order per trip, fixed S-shape route, no battery rule
    S1a  batching only   orders batched (shared aisles, <= batch_lines), S-shape route
    S1b  routing only    one order per trip, OR-Tools route
    S1c  batch + route   both
    S2   + congestion    live re-planning when the next aisle is occupied/blocked
    S3   + SoC rule      no new batch below 40 % SoC; opportunity charge
    S4   + RFID check    shelf check at every stop (ecotwin/rfid_check.py read model)

Walking time = (metres + turn penalties)/speed x (1 + gamma x other carts in aisle); entering an occupied aisle
blocks with prob 1-(1-p_block)^n; battery energy per metre with Peukert + temperature; charging costs picker time.
Random streams are split (orders / congestion / RFID): same seed -> same orders in every scenario (PAIRED design).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from typing import Any

import networkx as nx
import numpy as np
import simpy

from ecotwin.graph import face_nodes, layout_from_cfg
from ecotwin.planner import Router, batch_orders, optimize_route, s_shape_route
from ecotwin.rfid_check import RfidModel
from ecotwin.soc import BatteryModel, CycleLifeCurve, SocRule, lifetime_years, miner_damage

SCENARIOS: dict[str, dict[str, bool]] = {
    "S0": dict(batching=False, routing=False, congestion=False, soc_rule=False, shelf_check=False),
    "S1a": dict(batching=True, routing=False, congestion=False, soc_rule=False, shelf_check=False),
    "S1b": dict(batching=False, routing=True, congestion=False, soc_rule=False, shelf_check=False),
    "S1c": dict(batching=True, routing=True, congestion=False, soc_rule=False, shelf_check=False),
    "S2": dict(batching=True, routing=True, congestion=True, soc_rule=False, shelf_check=False),
    "S3": dict(batching=True, routing=True, congestion=True, soc_rule=True, shelf_check=False),
    "S4": dict(batching=True, routing=True, congestion=True, soc_rule=True, shelf_check=True),
}
LABELS = {
    "S0": "S0 AS-IS",
    "S1a": "S1a batching",
    "S1b": "S1b routing",
    "S1c": "S1c batch+route",
    "S2": "S2 +congestion",
    "S3": "S3 +SoC rule",
    "S4": "S4 +RFID",
}
METRICS = [
    "lines_per_picker_hour",
    "travel_m_per_line",
    "travel_time_share_pct",
    "energy_kwh_per_1000_lines",
    "grid_kwh_per_1000_lines",
    "peak_dod_pct",
    "cycles_below_20pct",
    "mispick_delivered_pct",
    "charge_breaks",
    "charge_time_share_pct",
    "congestion_wait_s_per_picker_h",
    "battery_life_years",
]
_ROUTE_CACHE: dict[tuple, list[str]] = {}


def _route(router: Router, stops: list[str], occ: dict[int, int], beta: float, start: str = "P") -> list[str]:
    key = (id(router), tuple(sorted(stops)), start, tuple(sorted(occ.items())), beta)
    r = _ROUTE_CACHE.get(key)
    if r is None:
        if len(_ROUTE_CACHE) > 200_000:
            _ROUTE_CACHE.clear()
        r = optimize_route(router, stops, occupancy=occ, beta=beta, search="greedy", start=start, end="P")
        _ROUTE_CACHE[key] = r
    return r


@dataclass
class Order:
    oid: int
    faces: list[str]
    mis: list[bool]
    locational: list[bool]
    arrival_s: float = 0.0
    urgent: bool = False


class OrderStream:
    """Deterministic stream of orders (same seed -> same orders in every scenario)."""

    def __init__(self, rng: np.random.Generator, faces: list[str], o: dict, p_mis: float, det_share: float):
        self.rng, self.faces, self.o, self.p, self.share = rng, faces, o, p_mis, det_share
        self.n = 0

    def next(self, now: float = 0.0) -> Order:
        k = min(int(self.rng.integers(self.o["lines_min"], self.o["lines_max"] + 1)), len(self.faces))
        f = [str(x) for x in self.rng.choice(self.faces, k, replace=False)]
        mis = (self.rng.random(k) < self.p).tolist()
        loc = (self.rng.random(k) < self.share).tolist()
        self.n += 1
        return Order(self.n, f, mis, loc, now)


@dataclass
class _Stats:
    lines: int = 0
    orders: int = 0
    dist: float = 0.0
    travel_t: float = 0.0
    wait_t: float = 0.0
    charge_t: float = 0.0
    energy_wh: float = 0.0
    soc_used_pct: float = 0.0
    mis: int = 0
    mis_delivered: int = 0
    false_alarms: int = 0
    detected: int = 0
    charges: int = 0
    replans: int = 0
    urgent_lead_s: list[float] = field(default_factory=list)


def run_once(
    cfg: dict[str, Any],
    name: str,
    seed: int,
    G: nx.Graph | None = None,
    router: Router | None = None,
    disturbance: dict[str, Any] | None = None,
    collect: bool = False,
    features: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """One replication (one shift) of scenario ``name`` -> KPI dict (plus traces if ``collect``)."""
    sc = dict(features or SCENARIOS[name])
    S, B, P, O, R = cfg["sim"], cfg["battery"], cfg["planner"], cfg["orders"], cfg["rfid"]
    G = G if G is not None else layout_from_cfg(cfg, "warehouse")
    router = router or Router(G)
    dist = disturbance or {}
    rng_orders, rng_block, rng_rfid = (np.random.default_rng(s) for s in np.random.SeedSequence(seed).spawn(3))
    env = simpy.Environment()
    faces = face_nodes(G)
    aisle = {n: d["aisle"] for n, d in G.nodes(data=True)}
    n_pick, shift_s, speed = int(S["pickers"]), float(S["shift_h"]) * 3600.0, float(S["speed_mps"])
    gamma, p_block, block_wait = float(S["congestion_gamma"]), float(S["p_block"]), float(S["block_wait_s"])
    beta = float(P["congestion_beta_m"])
    bat, curve, rfid = BatteryModel.from_cfg(B), CycleLifeCurve.from_cfg(B["cycle_life"]), RfidModel.from_cfg(R)
    spacing = G.graph["aisle_len_m"] / (len(faces) / G.graph["n_aisles"] + 1)
    op = R["operating_point"]
    rp = rfid.probs(op["d_m"], op["theta_deg"], int(op["n_tags"]), spacing)
    stream = OrderStream(rng_orders, faces, O, float(S["p_mispick"]), rfid.detectable_share)
    pool: deque[Order] = deque(stream.next() for _ in range(int(S["pool_size"])))
    occ: dict[int, set[int]] = {k: set() for k in range(G.graph["n_aisles"])}
    st = _Stats()
    socs = [100.0] * n_pick
    if dist.get("low_soc_cart"):
        socs[int(dist["low_soc_cart"]["cart"])] = float(dist["low_soc_cart"]["soc"])
    min_soc, segment_start = list(socs), list(socs)
    segments: list[list[float]] = [[] for _ in range(n_pick)]
    below20, finish = [0] * n_pick, [shift_s] * n_pick
    trace: list[tuple[float, int, float]] = []
    blk = dist.get("blocked_aisle")
    replan_mode = sc["congestion"]

    def blocked_now(k: int | None) -> bool:
        return bool(blk) and k == blk["aisle"] and blk["t0_s"] <= env.now < blk["t1_s"]

    def occupancy(me: int) -> dict[int, int]:
        o = {k: len(v - {me}) for k, v in occ.items() if v - {me}}
        if blk and blocked_now(blk["aisle"]):
            o[blk["aisle"]] = o.get(blk["aisle"], 0) + 100  # the twin knows the aisle is blocked
        return o

    if dist.get("urgent_order"):

        def inject():
            yield env.timeout(float(dist["urgent_order"]["t_s"]))
            o = stream.next(env.now)
            o.urgent = True
            pool.appendleft(o) if replan_mode else pool.append(o)  # twin dispatches it first; static list is FIFO

        env.process(inject())

    def charge(me: int, target: float):
        start = socs[me]
        segments[me].append(segment_start[me] - start)
        if start < 20.0:
            below20[me] += 1
        dt = max(0.0, target - start) / float(B["charge_rate_pct_per_min"]) * 60.0
        if collect:
            trace.append((env.now, me, start))
        st.charges += 1
        st.charge_t += dt
        yield env.timeout(dt)
        socs[me] = max(start, target)
        segment_start[me] = socs[me]
        if collect:
            trace.append((env.now, me, socs[me]))

    def leg(me: int, a: str, b: str):
        L, W = router.length(a, b), router.d(a, b)
        ka, kb = aisle[a], aisle[b]
        if ka is not None and ka != kb:
            occ[ka].discard(me)
        wait, slow = 0.0, 1.0
        if kb is not None:
            if kb != ka and blocked_now(kb):
                wait += blk["t1_s"] - env.now
            others = len(occ[kb] - {me})
            if others:
                slow += gamma * others
                if kb != ka and rng_block.random() < 1.0 - (1.0 - p_block) ** others:
                    wait += block_wait
            occ[kb].add(me)
        t = W / speed * slow
        st.dist += L
        st.travel_t += t
        st.wait_t += wait
        yield env.timeout(wait + t)
        return L

    def picker(me: int):
        rule = SocRule(cfg["soc"]["block_below_pct"], cfg["soc"]["resume_above_pct"]) if sc["soc_rule"] else None
        while env.now < shift_s:
            if rule is not None and rule.update(socs[me]):
                yield from charge(me, max(float(B["charge_to_pct"]), rule.resume_above + 1.0))
                rule.update(socs[me])
                continue
            if socs[me] <= float(B["hard_floor_pct"]):
                yield from charge(me, float(B["charge_to_pct"]))
                continue
            idx = batch_orders(G, [o.faces for o in pool], int(S["batch_lines"])) if sc["batching"] else [0]
            orders = [pool[i] for i in idx]
            for i in sorted(idx, reverse=True):
                del pool[i]
            while len(pool) < int(S["pool_size"]):
                pool.append(stream.next(env.now))
            lines_at: dict[str, list[tuple[bool, bool]]] = {}
            for o in orders:
                for f, m, loc in zip(o.faces, o.mis, o.locational):
                    lines_at.setdefault(f, []).append((m, loc))
            stops = list(lines_at)
            route = (
                _route(router, stops, occupancy(me) if sc["congestion"] else {}, beta)
                if sc["routing"]
                else s_shape_route(G, stops)
            )
            t0, cur, e_trip = env.now, "P", 0.0
            remaining = route[1:-1]
            while remaining:
                nxt = remaining[0]
                if replan_mode and len(remaining) > 1 and aisle[nxt] != aisle[cur]:
                    o = occupancy(me)
                    if o.get(aisle[nxt], 0) > 0:
                        remaining = _route(router, remaining, o, beta, start=cur)[1:-1]
                        st.replans += 1
                        nxt = remaining[0]
                L = yield from leg(me, cur, nxt)
                e_trip += L * float(B["wh_per_m"])
                pick_t = 0.0
                for m, loc in lines_at[nxt]:
                    pick_t += float(S["pick_time_s"])
                    st.lines += 1
                    st.mis += int(m)
                    if sc["shelf_check"]:
                        if m and loc and rng_rfid.random() < rp["p_detect_location"]:
                            st.detected += 1
                            pick_t += float(S["rework_s"])
                            continue
                        if not m and rng_rfid.random() < rp["p_false_alarm"]:
                            st.false_alarms += 1
                            pick_t += float(R["false_alarm_s"])
                    if m and not (rng_rfid.random() < float(S["packing_detect"])):
                        st.mis_delivered += 1
                if sc["shelf_check"]:
                    pick_t += rp["extra_s_per_pick"]
                yield env.timeout(pick_t)
                cur = nxt
                remaining = remaining[1:]
            L = yield from leg(me, cur, "P")
            e_trip += L * float(B["wh_per_m"])
            yield env.timeout(float(S["pack_time_s"]) * len(orders))
            st.urgent_lead_s += [env.now - o.arrival_s for o in orders if o.urgent]
            st.orders += len(orders)
            st.energy_wh += e_trip
            used = bat.drain_pct(e_trip, (env.now - t0) / 3600.0)
            st.soc_used_pct += used
            socs[me] = max(0.0, socs[me] - used)
            min_soc[me] = min(min_soc[me], socs[me])
            if collect:
                trace.append((env.now, me, socs[me]))
        finish[me] = env.now

    for i in range(n_pick):
        env.process(picker(i))
    env.run()
    end_s = max(env.now, shift_s)
    for me in range(n_pick):  # close the last discharge segment (overnight full charge)
        segments[me].append(segment_start[me] - socs[me])
        below20[me] += int(socs[me] < 20.0)
    lives = [
        lifetime_years(miner_damage(seg, curve), float(B["days_per_year"]), float(B["calendar_life_years"])) for seg in segments
    ]
    picker_s = sum(max(f, shift_s) for f in finish)  # active picker-seconds (last trip may overrun)
    picker_h = picker_s / 3600.0
    lines = max(st.lines, 1)
    grid_wh = st.soc_used_pct / 100.0 * bat.capacity_wh / float(B["charge_efficiency"])
    out: dict[str, Any] = {
        "scenario": name,
        "seed": seed,
        "lines_total": st.lines,
        "orders_total": st.orders,
        "lines_per_picker_hour": st.lines / picker_h,
        "travel_m_per_line": st.dist / lines,
        "travel_time_share_pct": 100.0 * st.travel_t / picker_s,
        "energy_kwh_per_1000_lines": st.energy_wh / lines,
        "grid_kwh_per_1000_lines": grid_wh / lines,
        "peak_dod_pct": 100.0 - min(min_soc),
        "mean_peak_dod_pct": float(np.mean([100.0 - m for m in min_soc])),
        "cycles_below_20pct": int(sum(below20)),
        "mispick_pct": 100.0 * st.mis / lines,
        "mispick_delivered_pct": 100.0 * st.mis_delivered / lines,
        "mispicks_detected": st.detected,
        "false_alarms": st.false_alarms,
        "charge_breaks": st.charges,
        "charge_time_share_pct": 100.0 * st.charge_t / picker_s,
        "congestion_wait_s_per_picker_h": st.wait_t / picker_h,
        "replans": st.replans,
        "battery_life_years": float(np.mean(lives)),
        "battery_life_min_years": float(np.min(lives)),
        "min_soc_cart0": float(min_soc[0]),
        "overrun_s": end_s - shift_s,
        "urgent_lead_s": float(np.mean(st.urgent_lead_s)) if st.urgent_lead_s else float("nan"),
    }
    if collect:
        out["segments"], out["trace"] = segments, trace
    return out

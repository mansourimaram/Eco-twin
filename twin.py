"""PROGRAM 1 - the digital twin (decision engine).   python twin.py

Listens  ecotwin/+/state and ecotwin/+/order (any number of carts)
Decides  SoC rule (block below 40 %, resume above 60 %), RFID shelf check, AS-IS vs TO-BE route per order with
         aisles occupied by other carts penalised, live re-planning when the next aisle becomes occupied
Publishes ecotwin/<cart>/route, /cmd (retained), /alert and ecotwin/twin/status (retained + last will)
Dispatch ecotwin/auto/order picks the cart(s): a busy cart absorbs new lines that overlap its route / are close (bounded detour,
         order identity kept per line), otherwise the best idle cart (distance + workload + battery) takes the order.
         A cart at 0 % (or blocked by the SoC rule) hands its UNPICKED lines to the best other cart; picked lines are never reissued.
         ecotwin/<cart>/status and ecotwin/twin/orders (retained) feed the dashboard; ``Twin.tick()`` is called about once a second.
Logs     runs/twin_<ts>.jsonl (structured) and runs/run_<ts>.csv (every state)
Robust   malformed messages counted and ignored; broker reconnect; graceful shutdown (SIGINT/SIGTERM/SIGBREAK).
All logic is in class Twin, returning (topic, payload) pairs -> unit-tested without a broker.
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import pathlib
import signal
import threading
import time
from typing import Any

from ecotwin.common import split_topic, topic
from ecotwin.contract import PayloadError, decode, parse_order, parse_state
from ecotwin.dispatch import AUTO, DispatchCfg, battery_ok, merge_options, rank_cost, select_merge, solo_tour_m
from ecotwin.graph import aisle_at, face_nodes, layout_from_cfg, nearest_node
from ecotwin.planner import Router, optimize_route, route_length, s_shape_route
from ecotwin.rfid_check import check_rfid, face_of
from ecotwin.soc import SocRule

Msg = tuple[str, dict[str, Any]]


class Twin:
    def __init__(self, cfg: dict[str, Any], log_path: pathlib.Path | None = None):
        self.cfg = cfg
        self.G = layout_from_cfg(cfg)
        self.router = Router(self.G)
        self.faces = set(face_nodes(self.G))
        lay = cfg["layouts"][cfg["active_layout"]]
        self.face_tol = min(0.30, lay["aisle_len_m"] / (lay["faces_per_aisle"] + 1) / 2)
        self.rules: dict[str, SocRule] = {}
        self.aisle: dict[str, int | None] = {}
        self.state: dict[str, dict[str, Any]] = {}
        self.plan: dict[str, dict[str, Any]] = {}
        self.counters = dict(states=0, orders=0, bad_messages=0, mispicks=0, rfid_ok=0, refused=0, replans=0, merges=0, handoffs=0)
        self.dcfg = DispatchCfg.from_cfg(cfg)
        self.clock = time.time  # injectable for tests
        self.seen: dict[str, float] = {}  # last state message per cart
        self.unavailable: dict[str, bool] = {}  # cart at 0 % battery: receives nothing until it has recharged
        self.orders: dict[str, dict[str, Any]] = {}  # order book: id -> {lines: {face: {cart, state, t}}, history: [...]}
        self.pending: list[dict[str, dict[str, list[str]]]] = []  # lines waiting for an eligible cart
        self._seq = 0
        self._sig: dict[str, tuple[str, float]] = {}
        self._orders_sig = ""
        self._log = None
        if log_path:
            new = not log_path.exists()
            log_path.parent.mkdir(parents=True, exist_ok=True)
            self._log = open(log_path, "a", newline="", encoding="utf-8")
            self._csv = csv.writer(self._log)
            if new:
                self._csv.writerow(["t", "cart", "x", "y", "soc", "dod", "blocked", "aisle", "epc"])

    def _t(self, cart: str, kind: str) -> str:
        return topic(self.cfg, cart, kind)

    def _alert(self, cart: str, kind: str, msg: str) -> Msg:
        return self._t(cart, "alert"), {"t": round(time.time(), 2), "type": kind, "msg": msg}

    def rule(self, cart: str) -> SocRule:
        if cart not in self.rules:
            self.rules[cart] = SocRule(self.cfg["soc"]["block_below_pct"], self.cfg["soc"]["resume_above_pct"])
        return self.rules[cart]

    def occupancy(self, me: str) -> dict[int, int]:
        occ: dict[int, int] = {}
        for c, a in self.aisle.items():
            if c != me and a is not None:
                occ[a] = occ.get(a, 0) + 1
        return occ

    def close(self) -> None:
        if self._log:
            self._log.close()
            self._log = None

    # ------------------------------------------------------------------ order book / plans
    def _event(self, oid: str, event: str, **kw: Any) -> None:
        o = self.orders[oid]
        o["history"].append({"t": round(self.clock(), 2), "event": event, **kw})
        del o["history"][:-30]

    def _new_order(self, lines: list[str], wanted: Any, target: str) -> str:
        if isinstance(wanted, str) and 0 < len(wanted) <= 32 and wanted not in self.orders:
            oid = wanted
        else:
            self._seq += 1
            oid = f"O{self._seq}"
            while oid in self.orders:
                self._seq += 1
                oid = f"O{self._seq}"
        self.orders[oid] = {"id": oid, "created": round(self.clock(), 2), "lines": {f: {"cart": None, "state": "unassigned"} for f in lines}, "history": []}
        self._event(oid, "created", target=target, lines=len(lines))
        return oid

    def _fresh_plan(self) -> dict[str, Any]:
        return {"remaining": [], "items": {}, "picked": [], "order_lines": {}, "as_is": ["P", "P"], "replanned_for": None}

    def _busy(self, cart: str) -> bool:
        return bool(self.plan.get(cart, {}).get("remaining"))

    def _pending_lines(self, cart: str) -> int:
        return len(self.plan.get(cart, {}).get("remaining", []))

    def _here(self, cart: str, avoid: set[str] | frozenset[str] = frozenset()) -> str:
        """Graph node the cart is at (never one of ``avoid``, so an unpicked line is not used as the route start)."""
        st = self.state.get(cart)
        if not st:
            return "P"
        best, best_d = "P", 1e9
        for n, d in self.G.nodes(data=True):
            if n in avoid:
                continue
            dist = math.hypot(d["x"] - st["x"], d["y"] - st["y"])
            if dist < best_d:
                best, best_d = n, dist
        return best

    def _eligible(self, cart: str, need_m: float = 0.0) -> bool:
        st = self.state.get(cart)
        if not st or self.unavailable.get(cart) or self.rule(cart).blocked:
            return False
        if self.clock() - self.seen.get(cart, 0.0) > self.dcfg.state_timeout_s:
            return False
        return battery_ok(st["soc"], need_m, self.dcfg)

    def _plan_route(self, cart: str, faces: list[str], here: str) -> list[str]:
        P = self.cfg["planner"]
        occ = self.occupancy(cart)
        return optimize_route(self.router, faces, occ, P["congestion_beta_m"], P["tsp_time_limit_ms"], "gls", start=here)

    def cart_state(self, cart: str) -> str:
        st = self.state.get(cart)
        if self.unavailable.get(cart):
            return "unavailable"
        if not st or self.clock() - self.seen.get(cart, 0.0) > self.dcfg.state_timeout_s:
            return "offline"
        if self.rule(cart).blocked:
            return "charging"
        if self._busy(cart):
            return "busy"
        return "low_battery" if st["soc"] < self.dcfg.low_soc_pct else "available"

    def _route_msg(self, cart: str, to_be: list[str], kind: str, replan: bool = False) -> Msg:
        """Route payload. as_is_m / to_be_m / saving_pct always compare the WHOLE job of this cart (picked + remaining lines):
        AS-IS = one S-shape trip per order, TO-BE = the optimised (and merged) route actually walked."""
        plan = self.plan[cart]
        as_is: list[str] = ["P"]
        for faces in plan["order_lines"].values():
            if faces:
                r = s_shape_route(self.G, faces)
                as_is += r[1:]
        picked = [p["face"] for p in plan["picked"]]
        stops = [n for n in to_be[1:-1] if n in plan["items"]] if len(to_be) > 2 else []
        to_be_full = ["P", *picked, *stops, "P"]
        a, b = route_length(self.router, as_is), route_length(self.router, to_be_full)
        plan["as_is"] = as_is
        p: dict[str, Any] = {
            "as_is": as_is,
            "to_be": to_be,
            "to_be_full": to_be_full,
            "as_is_m": round(a, 2),
            "to_be_m": round(b, 2),
            "saving_pct": round(100 * (a - b) / a, 1) if a else 0.0,
            "remaining_m": round(route_length(self.router, to_be), 2),
            "kind": kind,
            "items": {f: list(o) for f, o in plan["items"].items()},
            "picked": [{"face": x["face"], "orders": x["orders"]} for x in plan["picked"]],
        }
        if replan:
            p["replan"] = True
        return self._t(cart, "route"), p

    def _commit(self, cart: str, items: dict[str, list[str]], route: list[str], kind: str, note: str) -> list[Msg]:
        """Write ``items`` (face -> order ids) into the cart's plan together with the already optimised ``route``."""
        plan = self.plan.setdefault(cart, self._fresh_plan())
        for face, oids in items.items():
            for o in oids:
                if o not in plan["items"].setdefault(face, []):
                    plan["items"][face].append(o)
                if face not in plan["order_lines"].setdefault(o, []):
                    plan["order_lines"][o].append(face)
                self.orders[o]["lines"][face] = {"cart": cart, "state": "pending"}
                self._event(o, "assigned" if kind == "route" else kind, cart=cart, face=face)
        plan["remaining"] = [n for n in route[1:-1] if n in plan["items"]]
        plan["replanned_for"] = None
        return [self._route_msg(cart, route, kind), self._alert(cart, kind, note)]

    def _place(self, cart: str, items: dict[str, list[str]], kind: str = "route") -> list[Msg]:
        """Start a NEW journey for an idle cart (the original single-order behaviour, from the cart's current node)."""
        faces = list(items)
        here = self._here(cart, set(faces))
        self.plan[cart] = self._fresh_plan()
        route = self._plan_route(cart, faces, here)
        occ = self.occupancy(cart)
        out = self._commit(cart, items, route, kind, "")
        r = out[0][1]
        oids = sorted({o for v in items.values() for o in v})
        busy = f", avoiding aisles {sorted(k + 1 for k in occ)}" if occ else ""
        out[1][1]["msg"] = f"{'+'.join(oids)}: {len(faces)} lines: TO-BE {r['to_be_m']:.1f} m vs AS-IS {r['as_is_m']:.1f} m (-{r['saving_pct']} %){busy}"
        return out

    def _try_merge(self, cart: str, items: dict[str, list[str]]) -> list[Msg] | None:
        """Re-plan the cart's remaining lines plus ``items``; accept only if the REAL added distance respects the limits."""
        plan, d = self.plan[cart], self.dcfg
        old, new = list(plan["remaining"]), [f for f in items if f not in plan["remaining"]]
        here = self._here(cart, set(old) | set(items))
        route = self._plan_route(cart, [*old, *new], here) if new else [here, *old, "P"]
        added = route_length(self.router, route) - route_length(self.router, [here, *old, "P"])
        solo = solo_tour_m(self.router, "P", new) if new else 0.0
        if added > d.max_total_detour_m + 1e-6 or (new and added >= solo - 1e-6):
            return None
        if not self._eligible(cart, route_length(self.router, route)):
            return None
        self.counters["merges"] += 1
        oids = sorted({o for v in items.values() for o in v})
        note = f"{'+'.join(oids)} merged into the active route: {len(items)} line(s), +{max(added, 0):.1f} m instead of a separate {solo:.1f} m trip"
        return self._commit(cart, items, route, "merge", note)

    def _dispatch(self, items: dict[str, list[str]], preferred: str | None = None, retry: bool = False) -> list[Msg]:
        """1) merge into busy carts where overlap/proximity + detour allow it, 2) the rest goes to the best idle cart,
        3) otherwise it waits in ``pending`` until a cart is eligible."""
        out: list[Msg] = []
        todo = {f: list(o) for f, o in items.items()}
        cands = [preferred] if preferred else [c for c in sorted(self.state) if c != AUTO]
        cands = [c for c in cands if c and self._busy(c) and self._eligible(c)]
        while todo and cands:
            ranked = []
            for c in cands:
                plan = self.plan[c]
                opts = merge_options(self.G, self.router, self._here(c, set(plan["remaining"])), plan["remaining"], list(todo), self.dcfg)
                chosen = select_merge(opts, self.dcfg, self.dcfg.max_lines_per_cart - len(plan["remaining"]))
                if chosen:
                    ranked.append((-len(chosen), sum(o["detour_m"] for o in chosen), c, [o["face"] for o in chosen]))
            if not ranked:
                break
            _, _, c, faces = min(ranked)
            cands.remove(c)
            msgs = self._try_merge(c, {f: todo[f] for f in faces})
            if msgs:
                out += msgs
                for f in faces:
                    todo.pop(f)
        if todo:
            idle = []
            for c in sorted(self.state):
                if c == AUTO or self._busy(c):
                    continue
                here = self._here(c)
                if self._eligible(c, solo_tour_m(self.router, here, list(todo))):
                    idle.append((rank_cost(self.router, here, list(todo), self.state[c]["soc"], 0, self.dcfg), c))
            if idle:
                _, c = min(idle)
                out += self._place(c, todo, "route")
            else:
                self.pending.append(todo)
                for o in {o for v in todo.values() for o in v}:
                    self._event(o, "queued")
                if not retry:
                    out.append(self._alert(preferred or "twin", "queued", f"no eligible cart: {len(todo)} line(s) wait for one"))
        return out

    def _handoff(self, cart: str, reason: str) -> list[Msg]:
        """The cart cannot continue: give its UNPICKED lines (never the picked ones) to the best other eligible cart."""
        plan = self.plan.get(cart)
        if not plan or not plan["remaining"]:
            return []
        items = {f: list(plan["items"].get(f, [])) for f in plan["remaining"]}
        for f, oids in items.items():  # donor keeps only what it really picked
            for o in oids:
                if f in plan["order_lines"].get(o, []):
                    plan["order_lines"][o].remove(f)
                self.orders[o]["lines"][f] = {"cart": None, "state": "unassigned"}
                self._event(o, "handoff_out", cart=cart, face=f, reason=reason)
        plan["remaining"], plan["items"] = [], {}
        self.counters["handoffs"] += 1
        out: list[Msg] = [self._route_msg(cart, [], "handoff")]
        faces = list(items)
        best = None
        for c in sorted(self.state):
            if c in (cart, AUTO):
                continue
            busy_n = self._pending_lines(c)
            if busy_n + len(faces) > self.dcfg.max_lines_per_cart:
                continue
            here = self._here(c, set(self.plan.get(c, {}).get("remaining", [])) | set(faces))
            need = solo_tour_m(self.router, here, faces) + (route_length(self.router, [here, *self.plan[c]["remaining"], "P"]) if busy_n else 0)
            if self._eligible(c, need):
                cost = rank_cost(self.router, here, faces, self.state[c]["soc"], busy_n, self.dcfg)
                if best is None or cost < best[0]:
                    best = (cost, c)
        n_picked = len(plan["picked"])
        if best is None:
            self.pending.append(items)
            for o in {o for v in items.values() for o in v}:
                self._event(o, "queued")
            out.append(self._alert(cart, "handoff", f"{reason}: {len(faces)} unpicked line(s) kept ({n_picked} already picked), no eligible cart yet"))
            return out
        target = best[1]
        out.append(self._alert(cart, "handoff", f"{reason}: {len(faces)} unpicked line(s) -> {target} ({n_picked} already picked stay with {cart})"))
        if self._busy(target):
            tplan = self.plan[target]
            here = self._here(target, set(tplan["remaining"]) | set(faces))
            route = self._plan_route(target, [*tplan["remaining"], *[f for f in faces if f not in tplan["remaining"]]], here)
            out += self._commit(target, items, route, "handoff_in", f"took over {len(faces)} line(s) from {cart} ({reason})")
        else:
            out += self._place(target, items, "handoff_in")
            out[-1][1]["msg"] = f"took over {len(faces)} line(s) from {cart} ({reason}): " + out[-1][1]["msg"]
        return out

    def on_order(self, cart: str, data: dict[str, Any]) -> list[Msg]:
        self.counters["orders"] += 1
        try:
            lines = parse_order(data, self.faces)
        except PayloadError as e:
            self.counters["bad_messages"] += 1
            return [self._alert(cart, "bad_order", f"order ignored: {e}")]
        explicit = cart != AUTO
        if explicit and self.rule(cart).blocked:
            self.counters["refused"] += 1
            soc = self.state.get(cart, {}).get("soc", float("nan"))
            return [self._alert(cart, "refused", f"order REFUSED: SoC {soc:.0f} % below rule, cart must charge")]
        oid = self._new_order(lines, data.get("order_id"), cart)
        items = {f: [oid] for f in lines}
        if explicit and not self._busy(cart):  # idle target cart: unchanged behaviour
            return self._place(cart, items)
        return self._dispatch(items, preferred=cart if explicit else None)

    def tick(self) -> list[Msg]:
        """Called ~1 Hz by main(): retry queued lines, publish changed cart status and the order book."""
        out: list[Msg] = []
        queue, self.pending = self.pending, []
        for items in queue:
            live = {f: [o for o in oids if self.orders[o]["lines"].get(f, {}).get("state") == "unassigned"] for f, oids in items.items()}
            live = {f: o for f, o in live.items() if o}
            if live:
                out += self._dispatch(live, retry=True)
        now = self.clock()
        for cart in sorted(set(self.state) | set(self.plan)):
            p = self.status_payload(cart)
            sig = json.dumps({k: v for k, v in p.items() if k != "t"}, sort_keys=True)
            if cart not in self._sig or self._sig[cart][0] != sig or now - self._sig[cart][1] > 5:
                self._sig[cart] = (sig, now)
                out.append((self._t(cart, "status"), p))
        book = self.order_book()
        sig = json.dumps(book, sort_keys=True)
        if sig != self._orders_sig:
            self._orders_sig = sig
            out.append((f"{self.cfg['topic_root']}/twin/orders", {"t": round(now, 2), "orders": book}))
        return out

    def status_payload(self, cart: str) -> dict[str, Any]:
        plan, st = self.plan.get(cart, {}), self.state.get(cart, {})
        soc = float(st.get("soc", 0.0))
        pend = {f: list(o) for f, o in plan.get("items", {}).items()}
        active = sorted({o for v in pend.values() for o in v})
        return {
            "t": round(self.clock(), 2),
            "status": self.cart_state(cart),
            "soc": soc,
            "low": bool(st) and soc < self.dcfg.low_soc_pct,
            "critical": bool(st) and soc <= self.dcfg.critical_soc_pct,
            "pending": list(plan.get("remaining", [])),
            "pending_orders": pend,
            "picked": [{"face": x["face"], "orders": x["orders"]} for x in plan.get("picked", [])],
            "orders": active,
            "merged": len(active) > 1,
        }

    def order_book(self) -> dict[str, Any]:
        keep = sorted(self.orders)[-40:]
        book = {}
        for oid in keep:
            o = self.orders[oid]
            states = [v["state"] for v in o["lines"].values()]
            status = "completed" if all(x == "picked" for x in states) else ("waiting" if "unassigned" in states else "in progress")
            book[oid] = {"status": status, "lines": o["lines"], "history": o["history"][-8:]}
        return book

    def on_state(self, cart: str, data: dict[str, Any]) -> list[Msg]:
        st = parse_state(data)  # PayloadError is counted by handle()
        self.counters["states"] += 1
        out: list[Msg] = []
        self.state[cart] = st
        self.seen[cart] = self.clock()
        soc, x, y = st["soc"], st["x"], st["y"]
        rule = self.rule(cart)
        was, now = rule.blocked, rule.update(soc)
        if now != was:
            reason = (
                f"SoC {soc:.0f} % < {rule.block_below:.0f} % (DoD > {100 - rule.block_below:.0f} %): new batches blocked, go to charger"
                if now
                else f"SoC {soc:.0f} % > {rule.resume_above:.0f} %: dispatch enabled"
            )
            out += [(self._t(cart, "cmd"), {"alarm": now, "block": now, "reason": reason}), self._alert(cart, "soc_rule", reason)]
        self.aisle[cart] = aisle_at(self.G, x, y)
        out += self._progress(cart, x, y)  # a line picked in this very message is recorded before any hand-over
        if soc <= self.dcfg.depleted_pct and not self.unavailable.get(cart):
            self.unavailable[cart] = True
            out.append(self._alert(cart, "battery_empty", f"battery at {soc:.0f} %: cart UNAVAILABLE"))
            out += self._handoff(cart, f"battery {soc:.0f} %")
        elif now and not was:  # the SoC rule sends the cart to the charger: its unpicked lines must not be lost
            out += self._handoff(cart, f"SoC {soc:.0f} % below rule")
        if self.unavailable.get(cart) and soc > rule.resume_above:
            self.unavailable[cart] = False
            out.append(self._alert(cart, "recovered", f"battery back at {soc:.0f} %: cart available again"))
        if "epc" in st:
            face, d = nearest_node(self.G, x, y, ("face",))
            if face is not None and d <= self.face_tol:
                if check_rfid(st["epc"], face) == "mispick":
                    self.counters["mispicks"] += 1
                    out.append(
                        self._alert(
                            cart, "mispick", f"wrong tag at {face}: read {face_of(st['epc']) or st['epc']} - check the item"
                        )
                    )
                else:
                    self.counters["rfid_ok"] += 1
        if self._log:
            self._csv.writerow(
                [st["t"] or round(time.time(), 2), cart, x, y, soc, round(100 - soc, 1), now, self.aisle[cart], st.get("epc", "")]
            )
        return out

    def _progress(self, cart: str, x: float, y: float) -> list[Msg]:
        """Record picked lines (per order, never re-issued); re-plan when the next aisle is occupied by another cart."""
        plan = self.plan.get(cart)
        if not plan or not plan["remaining"]:
            return []
        rem = plan["remaining"]
        hit = next((i for i, f in enumerate(rem) if (self.G.nodes[f]["x"] - x) ** 2 + (self.G.nodes[f]["y"] - y) ** 2 <= self.face_tol**2), None)
        if hit is None:
            return []
        done = rem.pop(hit)
        oids = plan["items"].pop(done, [])
        plan["picked"].append({"face": done, "orders": oids, "t": round(self.clock(), 2)})
        out: list[Msg] = []
        for o in oids:
            self.orders[o]["lines"][done] = {"cart": cart, "state": "picked", "t": round(self.clock(), 2)}
            self._event(o, "picked", cart=cart, face=done)
            if all(v["state"] == "picked" for v in self.orders[o]["lines"].values()):
                self._event(o, "completed")
                out.append(self._alert(cart, "order_done", f"{o} complete: {len(self.orders[o]['lines'])} line(s) picked"))
        if len(rem) < 2:
            return out
        here, nxt = self.G.nodes[done]["aisle"], self.G.nodes[rem[0]]["aisle"]
        occ = self.occupancy(cart)
        if nxt == here or occ.get(nxt, 0) == 0 or plan["replanned_for"] == done:
            return out
        P = self.cfg["planner"]
        new = optimize_route(self.router, rem, occ, P["congestion_beta_m"], P["tsp_time_limit_ms"], "gls", start=done)
        plan["replanned_for"] = done
        if new[1:-1] == rem:
            return out
        plan["remaining"] = new[1:-1]
        self.counters["replans"] += 1
        return out + [
            self._route_msg(cart, new, "replan", replan=True),
            self._alert(cart, "replan", f"aisle {nxt + 1} occupied: re-planned remaining {len(rem)} picks, next {new[1]}"),
        ]

    def handle(self, topic_name: str, raw: bytes | str) -> list[Msg]:
        """MQTT entry point: never raises on bad input (returns [] and counts it)."""
        try:
            cart, kind = split_topic(topic_name)
            data = decode(raw)
            if kind == "state":
                return self.on_state(cart, data)
            if kind == "order":
                return self.on_order(cart, data)
        except (PayloadError, ValueError) as e:
            self.counters["bad_messages"] += 1
            logging.getLogger("twin").warning("malformed message ignored", extra={"data": {"topic": topic_name, "error": str(e)}})
        return []


def main() -> None:
    from twinio import jsonlog
    from twinio.config import RUNS, load_config
    from twinio.mqtt import connect_async, make_client

    ap = argparse.ArgumentParser(description="ECO-TWIN TN digital twin")
    ap.add_argument("--config", default=None)
    cfg = load_config(ap.parse_args().config)
    log = jsonlog.setup("twin", RUNS)
    twin = Twin(cfg, RUNS / f"run_{time.strftime('%Y%m%d_%H%M%S')}.csv")
    status_t = f"{cfg['topic_root']}/twin/status"
    stop, lock = threading.Event(), threading.Lock()

    def on_connect(c, u, flags, rc, props=None):
        c.subscribe([(f"{cfg['topic_root']}/+/state", 0), (f"{cfg['topic_root']}/+/order", 1)])
        c.publish(status_t, json.dumps({"online": True, "t": round(time.time(), 2)}), qos=1, retain=True)
        log.info("connected to broker, subscribed", extra={"data": {"rc": str(rc)}})

    def on_disconnect(c, u, flags, rc, props=None):
        if not stop.is_set():
            log.warning("broker connection lost - reconnecting", extra={"data": {"rc": str(rc)}})

    def on_message(c, u, m):
        with lock:
            out = twin.handle(m.topic, m.payload)
        for t, p in out:
            c.publish(t, json.dumps(p), qos=0, retain=t.endswith(("/route", "/cmd", "/status", "/orders")))  # late dashboards still see plan/block
            if t.endswith("/alert"):
                log.info(p["msg"], extra={"data": {"event": p["type"], "topic": t}})

    client = make_client(cfg, f"ecotwin-twin-{int(time.time())}", connect=False)
    client.will_set(status_t, json.dumps({"online": False}), qos=1, retain=True)
    client.on_connect, client.on_disconnect, client.on_message = on_connect, on_disconnect, on_message
    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), lambda *_: stop.set())
    log.info(
        f"twin starting: layout {cfg['active_layout']}, {len(twin.faces)} faces, broker {cfg['broker']['host']}:{cfg['broker']['port']}"
    )
    connect_async(client, cfg)
    client.loop_start()
    try:
        while not stop.wait(1.0):
            with lock:
                out = twin.tick()
            for t, p in out:
                client.publish(t, json.dumps(p), qos=0, retain=t.endswith(("/route", "/cmd", "/status", "/orders")))
                if t.endswith("/alert"):
                    log.info(p["msg"], extra={"data": {"event": p["type"], "topic": t}})
    finally:
        client.publish(status_t, json.dumps({"online": False}), qos=1, retain=True)
        time.sleep(0.2)
        client.loop_stop()
        client.disconnect()
        twin.close()
        log.info("twin stopped cleanly", extra={"data": twin.counters})


if __name__ == "__main__":
    main()

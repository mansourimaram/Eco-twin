"""Multi-cart dispatch: battery hand-over, order merging (overlap / proximity / detour), cart ranking, AS-IS distribution.

PoC layout: aisle 1 = R1..R4 (x=1), aisle 2 = R5..R8 (x=2), aisle 3 = R9..R12 (x=3); faces every 0.48 m, aisle 2.4 m, packing point P = (0, 0).
"""

import copy

from ecotwin.dispatch import AUTO, DispatchCfg, merge_options, rank_cost, select_merge
from ecotwin.distribution import distribution, expand, lines_by_zone, metres_by_zone, sum_rows
from ecotwin.graph import layout_from_cfg
from ecotwin.planner import Router, route_length, s_shape_route
from twin import Twin


def at(t, face):
    return t.G.nodes[face]["x"], t.G.nodes[face]["y"]


def put(t, cart, x=0.0, y=0.0, soc=90.0):
    return t.on_state(cart, {"x": x, "y": y, "soc": soc})


def routes(msgs, cart=None):
    return [(tp, p) for tp, p in msgs if tp.endswith("/route") and (cart is None or tp.split("/")[1] == cart)]


def pick(t, cart, faces):
    """Drive the cart to ``faces`` one after another (what node_sim does); returns the messages."""
    out = []
    for f in faces:
        out += t.on_state(cart, {"x": at(t, f)[0], "y": at(t, f)[1], "soc": t.state[cart]["soc"]})
    return out


def line_owners(t):
    """(order, face) -> carts that currently hold it unpicked; must never be more than one."""
    held = {}
    for cart, plan in t.plan.items():
        for face, oids in plan["items"].items():
            for o in oids:
                held.setdefault((o, face), []).append(cart)
    return held


def three_carts(cfg, **over):
    c = copy.deepcopy(cfg)
    c["dispatch"].update(over)
    t = Twin(c)
    for cart in ("cart1", "cart2", "cart3"):
        put(t, cart)
    return t


# 1 + 2: a cart reaches 0 % half-way through its order, another cart takes over exactly the unpicked lines
def test_battery_zero_hands_over_only_unpicked_lines(cfg):
    t = three_carts(cfg)
    t.on_order("cart1", {"lines": ["R1", "R2", "R6", "R7"], "order_id": "A"})
    first_two = t.plan["cart1"]["remaining"][:2]
    pick(t, "cart1", first_two)
    left = list(t.plan["cart1"]["remaining"])
    x, y = at(t, first_two[-1])
    out = t.on_state("cart1", {"x": x, "y": y, "soc": 0.0})
    assert t.unavailable["cart1"] and t.cart_state("cart1") == "unavailable"
    assert t.plan["cart1"]["remaining"] == [] and sorted(p["face"] for p in t.plan["cart1"]["picked"]) == sorted(first_two)
    new = [(tp, p) for tp, p in routes(out) if not tp.startswith("ecotwin/cart1/")]
    assert len(new) == 1
    target = new[0][0].split("/")[1]
    assert target in ("cart2", "cart3")
    assert sorted(t.plan[target]["remaining"]) == sorted(left)  # all unpicked lines, none of the picked ones
    assert not set(first_two) & set(new[0][1]["to_be"])
    assert all(len(c) == 1 for c in line_owners(t).values())
    lines = t.orders["A"]["lines"]
    assert [f for f, v in lines.items() if v["state"] == "picked" and v["cart"] == "cart1"] == first_two or set(first_two) == {
        f for f, v in lines.items() if v["state"] == "picked"
    }
    assert all(lines[f]["cart"] == target and lines[f]["state"] == "pending" for f in left)
    assert {"handoff_out", "handoff_in"} <= {e["event"] for e in t.orders["A"]["history"]}
    # the target finishes the order: every line picked exactly once
    pick(t, target, list(t.plan[target]["remaining"]))
    assert all(v["state"] == "picked" for v in t.orders["A"]["lines"].values())
    assert sum(1 for e in t.orders["A"]["history"] if e["event"] == "picked") == 4


def test_dead_cart_stays_unavailable_until_recharged(cfg):
    t = three_carts(cfg)
    t.on_state("cart1", {"x": 0, "y": 0, "soc": 0.0})
    assert t.cart_state("cart1") == "unavailable"
    assert any("cart1" not in tp for tp, _ in t.on_order(AUTO, {"lines": ["R1"]}) if tp.endswith("/route"))
    assert t.plan.get("cart1", {}).get("remaining", []) == []
    t.on_state("cart1", {"x": 0, "y": 0, "soc": 65.0})
    assert t.cart_state("cart1") == "available"


def test_handoff_without_eligible_cart_keeps_lines_queued_then_dispatches(cfg):
    t = Twin(cfg)
    put(t, "cart1")
    t.on_order("cart1", {"lines": ["R1", "R6"], "order_id": "A"})
    out = t.on_state("cart1", {"x": 0, "y": 0, "soc": 0.0})
    assert any(p["type"] == "handoff" for tp, p in out if tp.endswith("/alert")) and t.pending
    assert all(v["state"] == "unassigned" for v in t.orders["A"]["lines"].values())
    put(t, "cart2")
    msgs = t.tick()
    assert routes(msgs, "cart2") and not t.pending and sorted(t.plan["cart2"]["remaining"]) == ["R1", "R6"]


# 2: several carts work independently, nothing is assigned twice
def test_multiple_carts_pick_different_orders(cfg):
    t = three_carts(cfg)
    t.on_order("cart1", {"lines": ["R1", "R2"], "order_id": "A"})
    t.on_order("cart2", {"lines": ["R9", "R10"], "order_id": "B"})
    assert set(t.plan["cart1"]["remaining"]) == {"R1", "R2"} and set(t.plan["cart2"]["remaining"]) == {"R9", "R10"}
    assert all(len(c) == 1 for c in line_owners(t).values())
    pick(t, "cart1", list(t.plan["cart1"]["remaining"]))
    assert t.plan["cart2"]["remaining"] and not t.plan["cart1"]["remaining"]
    states = {p["status"] for tp, p in t.tick() if tp.endswith("/status")}
    assert {"busy", "available"} <= states


# 4: new order overlaps the shelves of an active route -> merged, identity kept, cheaper than two trips
def test_overlapping_order_is_merged_into_active_route(cfg):
    t = three_carts(cfg)
    t.on_order("cart1", {"lines": ["R2", "R7", "R11"], "order_id": "O1"})
    out = t.on_order(AUTO, {"lines": ["R3", "R8"], "order_id": "O2"})
    r = routes(out, "cart1")
    assert len(r) == 1 and r[0][1]["kind"] == "merge"
    assert not routes(out, "cart2") and not routes(out, "cart3")  # no extra journey
    items = t.plan["cart1"]["items"]
    assert items["R3"] == ["O2"] and items["R8"] == ["O2"] and items["R2"] == ["O1"]
    assert set(r[0][1]["to_be"][1:-1]) == {"R2", "R7", "R11", "R3", "R8"}
    p = r[0][1]
    assert p["to_be_m"] < p["as_is_m"] and p["saving_pct"] > 0  # AS-IS = one S-shape trip per order
    assert {f for f, v in t.orders["O2"]["lines"].items() if v["cart"] == "cart1"} == {"R3", "R8"}
    pick(t, "cart1", list(t.plan["cart1"]["remaining"]))
    assert all(v["state"] == "picked" for o in ("O1", "O2") for v in t.orders[o]["lines"].values())


def test_same_shelf_in_two_orders_is_one_stop_two_lines(cfg):
    t = three_carts(cfg)
    t.on_order("cart1", {"lines": ["R2", "R7"], "order_id": "O1"})
    t.on_order(AUTO, {"lines": ["R2"], "order_id": "O2"})
    assert t.plan["cart1"]["items"]["R2"] == ["O1", "O2"] and t.plan["cart1"]["remaining"].count("R2") == 1
    pick(t, "cart1", ["R2"])
    assert t.orders["O1"]["lines"]["R2"]["state"] == "picked" and t.orders["O2"]["lines"]["R2"]["state"] == "picked"


# 5: close to the cart but not on its route -> only merged when proximity AND detour allow it (configurable)
# walking distance counts: R1 -> R5 is 1.96 m (aisles only connect at the cross-aisles), inserting R5 costs +2.96 m
def test_proximity_merge_needs_thresholds(cfg):
    strict = three_carts(cfg)  # defaults: proximity 1.0 m, detour 2.0 m
    strict.on_order("cart1", {"lines": ["R1", "R2"], "order_id": "O1"})
    G, router = strict.G, strict.router
    opt = merge_options(G, router, "R1", ["R2"], ["R5"], strict.dcfg)[0]
    assert not opt["overlap"] and opt["proximity_m"] > strict.dcfg.proximity_m and not opt["eligible"]
    out = strict.on_order(AUTO, {"lines": ["R5"], "order_id": "O2"})
    assert not routes(out, "cart1") and routes(out)  # went to another cart instead

    near_but_costly = three_carts(cfg, proximity_m=2.0)  # close enough, but the detour limit (2.0 m) still says no
    opt = merge_options(G, router, "R1", ["R2"], ["R5"], near_but_costly.dcfg)[0]
    assert not opt["eligible"] and "detour" in opt["reason"]

    loose = three_carts(cfg, proximity_m=2.0, max_detour_m=3.5, max_total_detour_m=6.0)
    loose.on_order("cart1", {"lines": ["R1", "R2"], "order_id": "O1"})
    out = loose.on_order(AUTO, {"lines": ["R5"], "order_id": "O2"})
    assert routes(out, "cart1") and loose.plan["cart1"]["items"]["R5"] == ["O2"]
    assert merge_options(G, router, "R1", ["R2"], ["R5"], loose.dcfg)[0]["reason"].startswith("proximity")


def test_total_detour_cap_limits_how_many_lines_merge(cfg):
    t = three_carts(cfg, max_total_detour_m=1.0)
    opts = merge_options(t.G, t.router, "P", ["R2", "R7"], ["R1", "R3", "R4"], t.dcfg)
    chosen = select_merge(opts, t.dcfg, 16)
    assert sum(o["detour_m"] for o in chosen) <= 1.0 and len(chosen) < len([o for o in opts if o["eligible"]]) + 1
    assert select_merge(opts, t.dcfg, 0) == []


# 6: no useful overlap -> separate cart, the busy cart's route is untouched
def test_order_without_overlap_goes_to_another_cart(cfg):
    t = three_carts(cfg)
    t.on_order("cart1", {"lines": ["R1", "R2"], "order_id": "O1"})
    before = list(t.plan["cart1"]["remaining"])
    out = t.on_order(AUTO, {"lines": ["R12"], "order_id": "O2"})
    assert not routes(out, "cart1") and t.plan["cart1"]["remaining"] == before
    assert len(routes(out)) == 1 and "R12" in routes(out)[0][1]["to_be"]


# 7: closest eligible cart wins, unless workload / battery make another one the better choice
def test_closest_eligible_cart_is_chosen(cfg):
    t = Twin(cfg)
    put(t, "cart1", 0, 0)
    put(t, "cart2", *at(t, "R10"))
    put(t, "cart3", *at(t, "R5"))
    out = t.on_order(AUTO, {"lines": ["R11", "R12"], "order_id": "O1"})
    assert [tp.split("/")[1] for tp, _ in routes(out)] == ["cart2"]


def test_low_battery_or_blocked_cart_loses_even_if_closest(cfg):
    t = Twin(cfg)
    put(t, "cart1", *at(t, "R10"), soc=45.0)  # closest but low
    put(t, "cart2", *at(t, "R9"), soc=95.0)  # 0.48 m further
    out = t.on_order(AUTO, {"lines": ["R11"], "order_id": "O1"})
    assert [tp.split("/")[1] for tp, _ in routes(out)] == ["cart2"]
    put(t, "cart2", *at(t, "R9"), soc=30.0)  # now blocked by the SoC rule
    out = t.on_order(AUTO, {"lines": ["R12"], "order_id": "O2"})
    assert [tp.split("/")[1] for tp, _ in routes(out)] == ["cart1"]
    d = DispatchCfg.from_cfg(cfg)
    assert rank_cost(t.router, "R10", ["R11"], 45, 0, d) > rank_cost(t.router, "R10", ["R11"], 95, 0, d)
    assert rank_cost(t.router, "R10", ["R11"], 95, 4, d) > rank_cost(t.router, "R9", ["R11"], 95, 0, d)


def test_offline_cart_gets_nothing(cfg):
    t = three_carts(cfg)
    clock = [t.clock()]
    t.clock = lambda: clock[0]
    for c in ("cart1", "cart2", "cart3"):
        put(t, c)
    clock[0] += 60
    put(t, "cart3")
    out = t.on_order(AUTO, {"lines": ["R1"]})
    assert [tp.split("/")[1] for tp, _ in routes(out)] == ["cart3"] and t.cart_state("cart1") == "offline"


def test_order_waits_when_no_cart_is_eligible(cfg):
    t = Twin(cfg)
    put(t, "cart1", soc=30.0)
    out = t.on_order(AUTO, {"lines": ["R1"], "order_id": "Q"})
    assert not routes(out) and t.pending and t.orders["Q"]["lines"]["R1"]["state"] == "unassigned"
    put(t, "cart1", soc=70.0)
    assert routes(t.tick(), "cart1") and t.orders["Q"]["lines"]["R1"]["cart"] == "cart1"


def test_status_and_order_book_payloads(cfg):
    t = three_carts(cfg)
    t.on_order("cart1", {"lines": ["R2", "R7"], "order_id": "O1"})
    t.on_order(AUTO, {"lines": ["R3"], "order_id": "O2"})
    msgs = dict(t.tick())
    s = msgs["ecotwin/cart1/status"]
    assert s["status"] == "busy" and s["merged"] and s["orders"] == ["O1", "O2"] and s["pending_orders"]["R3"] == ["O2"]
    assert msgs["ecotwin/twin/orders"]["orders"]["O2"]["status"] == "in progress"
    put(t, "cart2", soc=15.0)
    assert [p for tp, p in t.tick() if tp == "ecotwin/cart2/status"][0]["critical"] is True
    assert t.tick() == [] or all(not tp.endswith("/orders") for tp, _ in t.tick())  # nothing changed -> nothing re-published


# 9: AS-IS vs TO-BE distribution
def test_distribution_percentages_and_totals(cfg):
    G = layout_from_cfg(cfg)
    r = Router(G)
    faces = ["R1", "R6", "R11", "R3", "R9"]
    as_is = s_shape_route(G, faces)
    to_be = ["P", "R1", "R3", "R6", "R9", "R11", "P"]
    rows = distribution(G, r, as_is, to_be, faces)
    assert sum(x["lines"] for x in rows) == 5 and abs(sum(x["lines_pct"] for x in rows) - 100) < 0.2
    assert abs(sum(x["as_is_m"] for x in rows) - route_length(r, as_is)) < 0.05
    assert abs(sum(x["to_be_m"] for x in rows) - route_length(r, to_be)) < 0.05
    assert lines_by_zone(G, faces)["A1"] == 2 and metres_by_zone(G, r, ["P", "R1"])["Cross"] > 0
    assert expand(r, ["P", "R1"])[0] == "P" and expand(r, ["P", "R1"])[-1] == "R1"


def test_sum_rows_adds_carts_and_recomputes_percentages(cfg):
    G = layout_from_cfg(cfg)
    r = Router(G)
    a = distribution(G, r, s_shape_route(G, ["R1", "R6"]), ["P", "R1", "R6", "P"], ["R1", "R6"])
    b = distribution(G, r, s_shape_route(G, ["R11"]), ["P", "R11", "P"], ["R11"])
    tot = sum_rows([a, b])
    assert sum(x["lines"] for x in tot) == 3 and abs(sum(x["to_be_pct"] for x in tot) - 100) < 0.2
    assert abs(sum(x["as_is_m"] for x in tot) - sum(x["as_is_m"] for x in a + b)) < 0.05 and sum_rows([]) == []

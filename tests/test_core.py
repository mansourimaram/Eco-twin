"""Core behaviour kept from the original 12 tests (updated to the cited battery table and new packages)."""

import json

from ecotwin.common import deep_merge
from ecotwin.graph import build_layout, face_nodes, footprint_m2, layout_from_cfg
from ecotwin.planner import Router, batch_orders, optimize_route, route_length, s_shape_route
from ecotwin.rfid_check import check_rfid, epc_of
from ecotwin.setup_logic import arena_summary, build_overrides, current_values
from ecotwin.soc import SocRule, soc_from_rest_voltage
from twin import Twin


def test_layouts(cfg):
    assert len(face_nodes(layout_from_cfg(cfg, "poc"))) == 12 and len(face_nodes(layout_from_cfg(cfg, "warehouse"))) == 200
    assert 1450 <= footprint_m2(cfg["layouts"]["warehouse"]) <= 1550  # problem statement ~1,500 m2


def test_to_be_never_longer_than_as_is(cfg):
    G = layout_from_cfg(cfg, "poc")
    r = Router(G)
    items = ["R1", "R6", "R11", "R3", "R9"]
    t = optimize_route(r, items, time_limit_ms=200)
    assert route_length(r, t) <= route_length(r, s_shape_route(G, items)) + 1e-9 and t[0] == "P"


def test_congestion_changes_route_cost_not_validity(cfg):
    r = Router(layout_from_cfg(cfg, "poc"))
    assert set(optimize_route(r, ["R1", "R5", "R9"], occupancy={0: 3}, beta=5.0, time_limit_ms=200)) >= {"P", "R1", "R5", "R9"}


def test_batching_respects_limit(cfg):
    G = layout_from_cfg(cfg, "warehouse")
    pool = [["R1", "R2", "R3", "R4", "R5"], ["R6", "R7", "R8", "R9", "R10"], ["R25", "R26", "R27", "R28", "R29", "R30"]]
    idx = batch_orders(G, pool, 11)
    assert idx[0] == 0 and sum(len(pool[i]) for i in idx) <= 11


def test_soc_rule_hysteresis():
    r = SocRule(40, 60)
    assert not r.update(55) and r.update(39) and r.update(50) and not r.update(61)


def test_soc_from_voltage():
    assert soc_from_rest_voltage(12.84) == 100 and soc_from_rest_voltage(11.64) == 0
    assert soc_from_rest_voltage(12.24) == 50 and soc_from_rest_voltage(24.48, n_blocks=2) == 50


def test_rfid():
    assert check_rfid(epc_of("R7"), "R7") == "ok" and check_rfid(epc_of("R8"), "R7") == "mispick"


def test_twin_end_to_end_logic(cfg):
    t = Twin(cfg)
    route = t.on_order("cart1", {"lines": ["R1", "R6", "R11", "R3"]})[0][1]
    assert route["to_be_m"] <= route["as_is_m"]
    out = t.on_state("cart1", {"x": 1, "y": 0, "soc": 35})
    assert json.dumps(out) and out[0][1]["block"] is True
    assert "REFUSED" in t.on_order("cart1", {"lines": ["R1"]})[0][1]["msg"]
    t2 = Twin(cfg)
    x, y = t2.G.nodes["R1"]["x"], t2.G.nodes["R1"]["y"]
    assert any(p["type"] == "mispick" for _, p in t2.on_state("cart1", {"x": x, "y": y, "soc": 90, "epc": epc_of("R2")}))


def test_deep_merge_keeps_other_keys():
    assert deep_merge({"a": {"x": 1, "y": 2}, "b": 3}, {"a": {"y": 9}}) == {"a": {"x": 1, "y": 9}, "b": 3}


def test_setup_valid_input_builds_nested_overrides(cfg):
    raw = current_values(cfg)
    raw.update(n_aisles="4", faces_per_aisle="5", start_soc="80", mispick_rate_pct="0")
    ov, errors = build_overrides(raw)
    assert (
        not errors
        and ov["layouts"]["poc"]["n_aisles"] == 4
        and ov["demo"]["start_soc"] == 80.0
        and ov["soc"]["block_below_pct"] == 40
    )
    assert "12 pick faces" in arena_summary(current_values(cfg)) and "valid" in arena_summary({})


def test_setup_rejects_bad_input(cfg):
    base = current_values(cfg)
    for field, bad in [("start_soc", "150"), ("n_aisles", "2.5"), ("aisle_len_m", "abc"), ("mispick_rate_pct", "-1")]:
        assert build_overrides({**base, field: bad})[1], field
    assert any("resume" in x for x in build_overrides({**base, "block_below_pct": "70", "resume_above_pct": "60"})[1])
    assert any("cannot exceed" in x for x in build_overrides({**base, "order_lines": "40"})[1])
    assert any("15 cm" in x for x in build_overrides({**base, "aisle_len_m": "0.6", "faces_per_aisle": "10"})[1])


def test_custom_layout_builds():
    assert len(face_nodes(build_layout(n_aisles=4, faces_per_aisle=5, aisle_len_m=3.0, aisle_gap_m=0.8))) == 20

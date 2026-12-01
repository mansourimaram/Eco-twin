"""Task 9: twin robustness (malformed messages, multi-cart congestion, re-planning) and the MQTT contract."""

import json

import pytest

from ecotwin.common import cart_ids, split_topic, topics
from ecotwin.contract import PayloadError, decode, parse_order, parse_state
from ecotwin.rfid_check import epc_of
from twin import Twin
from twinio.report import md_to_html, page


def test_contract_validation():
    assert parse_state({"x": 1, "y": 2, "soc": 50})["t"] is None
    s = parse_state({"t": 5, "x": 1, "y": 2, "soc": 50, "epc": "E280", "rfid": "ok", "x_raw": 1.1, "y_raw": 2.1})
    assert s["epc"] == "E280" and s["x_raw"] == 1.1
    for bad in (
        {"x": 1, "y": 2},
        {"x": "a", "y": 2, "soc": 3},
        {"x": 1, "y": 2, "soc": 130},
        {"x": float("nan"), "y": 1, "soc": 1},
        {"x": 1, "y": 2, "soc": 3, "epc": 5},
    ):
        with pytest.raises(PayloadError):
            parse_state(bad)
    for raw in (b"{not json", "[1,2]"):
        with pytest.raises(PayloadError):
            decode(raw)
    assert parse_order({"lines": ["R1", "R1", "R2"]}, {"R1", "R2"}) == ["R1", "R2"]
    for bad in ({"lines": []}, {"lines": ["R99"]}):
        with pytest.raises(PayloadError):
            parse_order(bad, {"R1"})


def test_topics_and_carts(cfg):
    assert split_topic("ecotwin/cart2/state") == ("cart2", "state")
    with pytest.raises(ValueError):
        split_topic("ecotwin/cart2/foo")
    assert cart_ids(cfg) == ["cart1", "cart2", "cart3"] and topics(cfg, "cart3")["route"] == "ecotwin/cart3/route"


def test_twin_ignores_malformed_messages(cfg):
    t = Twin(cfg)
    assert t.handle("ecotwin/cart1/state", b"garbage") == [] and t.handle("ecotwin/cart1/state", json.dumps({"x": 1})) == []
    assert t.handle("bad/topic", b"{}") == []
    out = t.handle("ecotwin/cart1/order", json.dumps({"lines": ["R404"]}))
    assert out and out[0][1]["type"] == "bad_order" and t.counters["bad_messages"] == 4
    assert t.handle("ecotwin/cart1/state", json.dumps({"x": 0, "y": 0, "soc": 80})) == []


def test_twin_congestion_and_replanning(cfg):
    t = Twin(cfg)
    gx = lambda f: (t.G.nodes[f]["x"], t.G.nodes[f]["y"])
    t.on_state("cart2", {"x": gx("R6")[0], "y": gx("R6")[1], "soc": 90})  # cart2 sits in aisle 2
    assert t.occupancy("cart1") == {1: 1}
    assert "avoiding aisles [2]" in t.on_order("cart1", {"lines": ["R1", "R2", "R5", "R9"]})[1][1]["msg"]
    first = t.plan["cart1"]["remaining"][0]
    for topic_name, p in t.on_state("cart1", {"x": gx(first)[0], "y": gx(first)[1], "soc": 90}):
        if topic_name.endswith("/route"):
            assert p["replan"] is True and p["to_be"][0] == first
    assert t.plan["cart1"]["remaining"] and first not in t.plan["cart1"]["remaining"]


def test_twin_soc_unblock_and_csv_log(cfg, tmp_path):
    t = Twin(cfg, tmp_path / "log.csv")
    t.on_state("cart1", {"x": 0, "y": 0, "soc": 30})
    assert t.on_state("cart1", {"x": 0, "y": 0, "soc": 65})[0][1]["block"] is False
    t.on_state("cart1", {"x": t.G.nodes["R3"]["x"], "y": t.G.nodes["R3"]["y"], "soc": 65, "epc": epc_of("R3")})
    assert t.counters["rfid_ok"] == 1
    t.close()
    rows = (tmp_path / "log.csv").read_text().splitlines()
    assert rows[0].startswith("t,cart") and len(rows) == 4


def test_report_html():
    h = md_to_html("# T\n\n| a | b |\n|---|---|\n| **1** | `2` |\n\n- x\n- y\ntext")
    assert (
        "<table>" in h
        and "<b>1</b>" in h
        and "<li>x</li>" in h
        and "<h2>T</h2>" in h
        and page("x", h).startswith("<!doctype html>")
    )

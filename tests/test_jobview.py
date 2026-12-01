"""Finished orders must leave the map; current ones must stay."""

from ecotwin.jobview import FinishedTracker, job_view

P = (0.0, 0.0)
NOW = 1000.0
ROUTE = {"to_be": ["P", "R1", "R5", "P"], "as_is": ["P", "R1", "R5", "P"], "items": {"R1": ["O1"], "R5": ["O1"]}, "picked": []}


def status(pending=None, picked=None):
    return {"pending_orders": pending or {}, "picked": picked or []}


def test_job_in_progress_is_not_finished():
    jv = job_view(ROUTE, status({"R5": ["O1"]}, [{"face": "R1", "orders": ["O1"]}]), (1.0, 1.0), P, NOW - 20, NOW - 1, NOW)
    assert not jv.finished and jv.pending_orders == {"R5": ["O1"]} and jv.picked[0]["face"] == "R1"


def test_everything_picked_but_still_walking_home_is_not_finished():
    jv = job_view(ROUTE, status({}, [{"face": "R1", "orders": ["O1"]}, {"face": "R5", "orders": ["O1"]}]), (2.0, 1.4), P, NOW - 20, NOW - 1, NOW)
    assert not jv.finished  # the way back to P still belongs to the job


def test_back_at_packing_point_means_finished():
    jv = job_view(ROUTE, status({}, [{"face": "R1", "orders": ["O1"]}]), (0.1, 0.0), P, NOW - 20, NOW - 1, NOW)
    assert jv.finished


def test_donor_cart_after_handoff_has_nothing_left_to_walk():
    donor_route = {**ROUTE, "to_be": [], "items": {}}
    assert job_view(donor_route, status({}, [{"face": "R1", "orders": ["O1"]}]), (1.0, 1.0), P, NOW - 5, NOW - 1, NOW).finished


def test_cart_that_is_not_live_counts_as_finished_when_nothing_is_pending():
    assert job_view(ROUTE, status(), None, P, NOW - 50, NOW - 50, NOW).finished


def test_new_route_beats_a_stale_status():
    """New job on an idle cart: route arrived 0.8 s ago, the status still describes the OLD job."""
    old = status({}, [{"face": "R9", "orders": ["O0"]}])  # old picked line must not be drawn
    jv = job_view(ROUTE, old, (0.0, 0.0), P, NOW - 0.8, NOW - 2.0, NOW)
    assert not jv.finished
    assert set(jv.pending_orders) == {"R1", "R5"} and jv.picked == []


def test_retained_messages_on_page_load_do_not_look_like_a_new_job():
    """Dashboard just connected: route and status arrive within milliseconds, and the job is long finished."""
    jv = job_view(ROUTE, status({}, [{"face": "R1", "orders": ["O1"]}]), (0.0, 0.0), P, NOW - 0.05, NOW - 0.06, NOW)
    assert jv.finished
    # an old route is never trusted over the status once it is no longer fresh
    assert job_view(ROUTE, status(), (0.0, 0.0), P, NOW - 30, NOW - 40, NOW).finished


def test_linger_then_hide_and_reset_on_new_job():
    t = FinishedTracker(linger_s=3.0)
    assert t.update("cart1", True, 100.0) is False  # just finished: still visible
    assert t.update("cart1", True, 102.9) is False
    assert t.update("cart1", True, 103.1) is True  # lingered long enough: hide
    assert t.update("cart1", False, 104.0) is False  # a new job starts: visible again at once
    assert t.update("cart1", True, 105.0) is False  # and gets a fresh linger period
    assert t.update("cart2", True, 105.0) is False  # carts are tracked independently

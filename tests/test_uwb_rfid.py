"""Tasks 5 and 6: UWB positioning model and RFID read model."""

import numpy as np
import pytest

from ecotwin.graph import aisle_at, build_layout
from ecotwin.rfid_check import RfidModel, face_of, simulate_checks
from ecotwin.uwb import KalmanCV, UwbModel, anchor_layout, error_stats, measure_ranges, rack_segments, solve_ls, track


def test_anchor_layouts():
    for kind in ("perimeter", "one_side", "grid"):
        assert anchor_layout(kind, 6, 30, 40).shape == (6, 2)
    assert np.all(anchor_layout("one_side", 4, 10, 10)[:, 1] == 0)
    for args in (("perimeter", 2, 10, 10), ("star", 4, 10, 10)):
        with pytest.raises(ValueError):
            anchor_layout(*args)


def test_ls_exact_without_noise():
    a = anchor_layout("perimeter", 4, 10, 8)
    p = np.array([3.0, 5.0])
    r = np.linalg.norm(a - p, axis=1)
    assert np.allclose(solve_ls(a, r), p, atol=1e-4)
    r[:2] = np.nan
    assert solve_ls(a, r) is None


def test_nlos_and_dropout_behaviour():
    rng = np.random.default_rng(0)
    a = anchor_layout("perimeter", 4, 10, 10)
    r, nlos = measure_ranges(rng, UwbModel(sigma_los_m=0.0, p_nlos_base=1.0, p_dropout=0.0), a, np.array([5.0, 5.0]))
    assert nlos.all() and np.all(r >= np.linalg.norm(a - [5, 5], axis=1))
    assert np.isnan(measure_ranges(rng, UwbModel(p_dropout=1.0), a, np.array([5.0, 5.0]))[0]).all()


def test_rack_crossing_raises_nlos():
    racks = rack_segments(3, 10, 3)
    rng = np.random.default_rng(1)
    a = np.array([[0.0, 5.0], [12.0, 5.0], [6.0, -1.0]])
    _, nlos = measure_ranges(rng, UwbModel(p_nlos_base=0.0, p_nlos_rack=1.0), a, np.array([6.0, 5.0]), racks)
    assert nlos[0] and nlos[1]
    _, n2 = measure_ranges(rng, UwbModel(p_nlos_base=0.0, p_nlos_rack=1.0, elevated_anchors=True), a, np.array([6.0, 5.0]), racks)
    assert not n2.any()


def test_kalman_filter_behaviour():
    t = np.linspace(0, 20, 101)
    path = np.column_stack([1 + 0.5 * t, np.full_like(t, 4.0)])
    raw, est = track(
        np.random.default_rng(3), UwbModel(p_nlos_base=0.2, p_dropout=0.2), anchor_layout("perimeter", 6, 14, 8), path, 0.2
    )
    assert error_stats(path, est)["rms_m"] < error_stats(path, raw)["rms_m"]
    assert error_stats(path, est)["availability"] >= error_stats(path, raw)["availability"]
    kf = KalmanCV(max_coast_s=0.5)
    assert kf.step(None, 0.2) is None
    assert kf.step(np.array([1.0, 1.0]), 0.2) is not None
    assert kf.step(None, 0.2) is not None and kf.step(None, 0.2) is not None  # coasting 0.4 s
    assert kf.step(None, 0.2) is None  # > 0.5 s without a fix: position lost
    assert np.allclose(kf.step(np.array([1.0, 1.0]), 0.2), [1.0, 1.0])
    far = np.array([50.0, 50.0])
    assert not np.allclose(kf.step(far, 0.2), far) and not np.allclose(kf.step(far, 0.2), far)  # NLOS-like jumps rejected
    assert np.allclose(kf.step(far, 0.2), far)  # 3rd rejection: re-initialise, never lock onto a wrong track


def test_error_stats_and_aisle_at():
    s = error_stats(np.zeros((4, 2)), np.array([[0.1, 0], [0.3, 0], [np.nan, np.nan], [0.5, 0]]))
    assert s["availability"] == 0.75 and s["within_20cm"] == pytest.approx(1 / 3)
    G = build_layout(3, 4, 2.4, 1.0)
    assert (
        aisle_at(G, 1.0, 1.0) == 0 and aisle_at(G, 2.1, 1.0) == 1 and aisle_at(G, 1.0, 0.0) is None and aisle_at(G, 9, 1) is None
    )


def test_rfid_read_model_monotone():
    m = RfidModel()
    d = [m.p_read(x) for x in np.linspace(0.05, 2, 50)]
    assert all(b <= a for a, b in zip(d, d[1:]))
    assert m.p_read(0.4, 0) > m.p_read(0.4, 60) > m.p_read(0.4, 90) and m.p_read(0.4, 0, 1) > m.p_read(0.4, 0, 10)
    p = m.probs(0.4, 30, 3, 1.9)
    assert 0 < p["p_false_alarm"] < p["p_detect_location"] < 1
    assert (
        p["p_detect_mispick"] == pytest.approx(m.detectable_share * p["p_detect_location"])
        and p["extra_s_per_pick"] >= m.read_time_s
    )


def test_rfid_monte_carlo_matches_closed_form():
    m = RfidModel()
    p = m.probs(0.6, 30, 3, 1.9)
    mc = simulate_checks(m, np.random.default_rng(5), 60000, 0.5, 0.6, 30, 3, 1.9)
    assert mc["detection_rate"] == pytest.approx(p["p_detect_mispick"], abs=0.02)
    assert mc["false_alarm_rate"] == pytest.approx(p["p_false_alarm"], abs=0.01)
    assert np.isnan(simulate_checks(m, np.random.default_rng(1), 100, 0.0, 0.4, 0, 1, 1.9)["detection_rate"])


def test_rfid_from_cfg_and_face_of(cfg):
    m = RfidModel.from_cfg(cfg["rfid"])
    assert isinstance(m.retries, int) and m.d50_m == cfg["rfid"]["d50_m"]
    assert face_of("E280" + f"{12:020X}") == "R12" and face_of("XYZ") is None and face_of("E28Z") is None

"""Task 4: lead-acid battery model - monotonicity, edge cases, hysteresis property."""

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from ecotwin.soc import (
    BatteryModel,
    CycleLifeCurve,
    SocRule,
    drain_pct,
    lifetime_years,
    miner_damage,
    peukert_factor,
    rest_voltage_from_soc,
    soc_from_rest_voltage,
    temperature_factor,
)


def test_rest_voltage_table_monotone_and_clamped():
    s = [soc_from_rest_voltage(x) for x in np.linspace(11.0, 13.5, 200)]
    assert all(b >= a for a, b in zip(s, s[1:]))
    assert soc_from_rest_voltage(10.0) == 0 and soc_from_rest_voltage(14.0) == 100
    for soc in (0, 25, 50, 75, 100):
        assert soc_from_rest_voltage(rest_voltage_from_soc(soc, 2), 2) == pytest.approx(soc)
    with pytest.raises(ValueError):
        soc_from_rest_voltage(12.0, n_blocks=0)


def test_peukert_reduces_capacity_at_high_current():
    assert peukert_factor(10, 200, 20, 1.25) == pytest.approx(1.0)
    assert peukert_factor(40, 200, 20, 1.25) < peukert_factor(20, 200, 20, 1.25) < 1.0
    assert peukert_factor(0.0, 200, 20, 1.25) == peukert_factor(2.0, 200, 20, 1.25)
    assert peukert_factor(40, 200, 20, 1.0) == pytest.approx(1.0)
    with pytest.raises(ValueError):
        peukert_factor(10, 0, 20)
    with pytest.raises(ValueError):
        peukert_factor(10, 200, 20, 0.9)


def test_temperature_factor_monotone_and_clamped():
    t = [temperature_factor(x) for x in range(-40, 80, 5)]
    assert all(b >= a for a, b in zip(t, t[1:]))
    assert temperature_factor(25) == 1.0 and temperature_factor(-200) == 0.5 and temperature_factor(200) == 1.15


def test_battery_model_drain():
    b = BatteryModel()
    assert b.capacity_ah == 200 and b.drain_pct(0, 1) == 0.0
    slow, fast = b.drain_pct(480, 8.0), b.drain_pct(480, 0.5)
    assert fast > slow > 0 and BatteryModel(temp_c=5).drain_pct(480, 8.0) > slow
    assert drain_pct(100, 0.28, 4800) == pytest.approx(100 * 28 / 4800)
    assert BatteryModel.from_cfg({"capacity_wh": 4800}, capacity_wh=2400).capacity_wh == 2400


def test_cycle_life_monotone_decreasing_and_capped():
    c = CycleLifeCurve()
    assert np.all(np.diff(c.cycles(np.linspace(1, 100, 100))) <= 0)
    assert c.cycles(50) == pytest.approx(1200) and c.cycles(0.0) == c.cycles(1.0) <= c.n_max
    assert c.cycles(150) == c.cycles(100) and isinstance(c.cycles(30), float)


def test_miner_and_lifetime():
    c = CycleLifeCurve()
    assert miner_damage([], c) == 0.0 and miner_damage([0, -1], c) == 0.0
    assert miner_damage([80], c) < miner_damage([40, 40], c)  # exponent < 1: Ah-throughput ~ constant
    steep = CycleLifeCurve(exponent=1.3)
    assert miner_damage([80], steep) > miner_damage([40, 40], steep)
    assert (
        lifetime_years(0, 300, 6) == 6
        and lifetime_years(1 / 600, 300, 6) == pytest.approx(2.0)
        and lifetime_years(1e-6, 300, 6) == 6
    )
    assert 2.0 <= lifetime_years(miner_damage([80], c), 300, 6) <= 3.0  # 80 % DoD daily -> 2-3 years (problem statement)


def test_soc_rule_rejects_bad_thresholds():
    with pytest.raises(ValueError):
        SocRule(60, 40)


@settings(max_examples=200, deadline=None)
@given(st.lists(st.floats(min_value=0, max_value=100), min_size=1, max_size=300), st.floats(0, 9.9))
def test_soc_rule_never_chatters(readings, noise):
    """The state only flips below 40 % or above 60 %; noise inside the band never flips it."""
    r = SocRule(40, 60)
    states = [r.update(x) for x in readings]
    for i in range(1, len(states)):
        if states[i] != states[i - 1]:
            assert (states[i] and readings[i] < 40) or (not states[i] and readings[i] > 60)
    r2 = SocRule(40, 60)
    r2.update(30)
    assert all(r2.update(50 + noise * s) for s in (-1, 1, -1, 1))

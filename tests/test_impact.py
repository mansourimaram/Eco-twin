"""Task 7: economic and environmental model."""

import numpy as np
import pytest

from ecotwin.impact import (
    Kpis,
    capex_tnd,
    evaluate,
    evaluate_with,
    irr,
    monte_carlo,
    npv,
    optimistic_values,
    system_kwh_per_year,
    tornado,
)

BASE, NEW = Kpis(40.0, 14.0, 2.0, 2.7), Kpis(51.0, 6.6, 0.4, 4.3)


def test_npv_irr_consistency():
    flows = [30.0] * 5
    assert npv(irr(100.0, flows), 100.0, flows) == pytest.approx(0.0, abs=1e-6)
    assert np.isnan(irr(100.0, [-1.0] * 5)) and irr(1.0, [1000.0] * 5) == float("inf")


def test_capex_and_system_energy(cfg):
    imp = cfg["impact"]
    hw = sum(v["qty"] * v["unit"] for v in imp["bom_tnd"].values())
    c = capex_tnd(imp)
    assert c["hardware"] == pytest.approx(hw) and c["total"] == pytest.approx(hw + imp["installation_tnd"] + imp["software_tnd"])
    assert capex_tnd(imp, 2.0)["hardware"] == pytest.approx(2 * hw) and system_kwh_per_year(imp, 6, 8, 300) > 0


def test_evaluate_signs_and_realisation(cfg):
    imp = dict(cfg["impact"], demand_lines_per_year=576000)
    full = evaluate(BASE, NEW, imp, cfg["sim"], cfg["battery"])
    half = evaluate(BASE, NEW, imp, cfg["sim"], cfg["battery"], realisation=0.5)
    for k in ("labour_tnd", "energy_tnd", "battery_tnd", "returns_tnd", "co2_grid_kg", "co2_returns_kg"):
        assert full[k] > 0 and half[k] == pytest.approx(full[k] / 2)
    assert full["co2_system_kg"] < 0 and full["net_saving_tnd"] == pytest.approx(full["gross_saving_tnd"] - full["opex_tnd"])
    assert full["payback_years"] == pytest.approx(full["capex_tnd"] / full["net_saving_tnd"])
    same = evaluate(BASE, BASE, imp, cfg["sim"], cfg["battery"])
    assert same["gross_saving_tnd"] == pytest.approx(0) and np.isnan(same["payback_years"])
    no_capex = evaluate(BASE, NEW, imp, cfg["sim"], cfg["battery"], with_capex=False)
    assert no_capex["capex_tnd"] == 0 and np.isnan(no_capex["irr"])


def test_uncertainty_tools(cfg):
    mc = monte_carlo(BASE, NEW, cfg, 50, np.random.default_rng(0), kpi_sd={"lines_per_picker_hour": 0.1})
    assert len(mc) == 50 and all("in_return_share" in m for m in mc)
    t = tornado(BASE, NEW, cfg)
    assert [r["swing"] for r in t] == sorted((r["swing"] for r in t), reverse=True)
    assert (
        evaluate_with(BASE, NEW, cfg, optimistic_values(BASE, NEW, cfg))["npv_tnd"]
        >= evaluate_with(BASE, NEW, cfg, {})["npv_tnd"]
    )

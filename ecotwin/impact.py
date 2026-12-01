"""Economic and environmental impact model, driven by config.yaml (``impact``) and SIMULATED KPIs (never poster
numbers). Money in TND, CO2 in kg, per year unless stated."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

import numpy as np


@dataclass(frozen=True)
class Kpis:
    lines_per_picker_hour: float
    grid_kwh_per_1000_lines: float
    mispick_delivered_pct: float
    battery_life_years: float


def capex_tnd(imp: dict[str, Any], factor: float = 1.0) -> dict[str, float]:
    hw = sum(float(v["qty"]) * float(v["unit"]) for v in imp["bom_tnd"].values()) * factor
    inst = float(imp["installation_tnd"]) * factor
    sw = float(imp["software_tnd"])
    return {"hardware": hw, "installation": inst, "software": sw, "total": hw + inst + sw}


def system_kwh_per_year(imp: dict[str, Any], n_carts: int, shift_h: float, days: float) -> float:
    p = imp["system_power_w"]
    carts = float(p["per_cart"]) * n_carts * shift_h * days
    fixed = (float(p["per_anchor"]) * int(imp["n_anchors"]) + float(p["edge_pc"])) * float(imp["system_hours_per_year"])
    return (carts + fixed) / 1000.0


def npv(rate: float, capex: float, flows: list[float]) -> float:
    return -capex + sum(f / (1 + rate) ** (t + 1) for t, f in enumerate(flows))


def irr(capex: float, flows: list[float]) -> float:
    """Bisection on [-0.99, 10]; +inf if NPV still positive at 1,000 %, NaN if never positive."""
    lo, hi = -0.99, 10.0
    f_lo, f_hi = npv(lo, capex, flows), npv(hi, capex, flows)
    if f_lo * f_hi > 0:
        return float("inf") if f_hi > 0 else float("nan")
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid, capex, flows)
        if f_lo * f_mid <= 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


def evaluate(
    base: Kpis,
    new: Kpis,
    imp: dict[str, Any],
    sim: dict[str, Any],
    battery: dict[str, Any],
    realisation: float = 1.0,
    capex_factor: float = 1.0,
    battery_life_factor: float = 1.0,
    with_capex: bool = True,
) -> dict[str, float]:
    """Annual savings, CO2, CAPEX, payback, NPV, IRR of moving from ``base`` to ``new``."""
    n, days, shift_h, r = int(sim["pickers"]), float(battery["days_per_year"]), float(sim["shift_h"]), float(realisation)
    lines = float(imp["demand_lines_per_year"] or n * shift_h * days * base.lines_per_picker_hour)
    hourly = float(imp["wage_tnd_per_month"]) * (1 + float(imp["employer_charges"])) / float(imp["hours_per_month"])
    hours_saved = lines / base.lines_per_picker_hour - lines / new.lines_per_picker_hour
    labour = hours_saved * hourly * float(imp["labour_value_share"]) * r
    tar = imp["tariff_tnd_per_kwh"]
    price = float(imp["night_charge_share"]) * float(tar["night"]) + (1 - float(imp["night_charge_share"])) * float(tar["day"])
    kwh_saved = lines / 1000.0 * (base.grid_kwh_per_1000_lines - new.grid_kwh_per_1000_lines) * r
    energy = kwh_saved * price
    life_b = base.battery_life_years
    life_n = life_b + (new.battery_life_years - life_b) * battery_life_factor
    packs_saved = n * (1 / life_b - 1 / life_n) * r
    batt = packs_saved * (float(imp["battery_pack_price_tnd"]) + float(imp["battery_install_tnd"]))
    mis_saved = lines * (base.mispick_delivered_pct - new.mispick_delivered_pct) / 100.0 * r
    returns = mis_saved * (float(imp["mispick_handling_tnd"]) + float(imp["return_share"]) * float(imp["return_cost_tnd"]))
    sys_kwh = system_kwh_per_year(imp, n, shift_h, days) if with_capex else 0.0
    cap = capex_tnd(imp, capex_factor) if with_capex else {"hardware": 0.0, "installation": 0.0, "software": 0.0, "total": 0.0}
    opex = cap["hardware"] * float(imp["maintenance_share"]) + sys_kwh * float(tar["day"])
    gf = float(imp["grid_kgco2_per_kwh"])
    co2_grid = kwh_saved * gf
    co2_returns = mis_saved * float(imp["return_share"]) * float(imp["return_marginal_km"]) * float(imp["van_kgco2_per_km"])
    co2_batt = packs_saved * float(imp["battery_kgco2_per_pack"])
    co2_sys = sys_kwh * gf
    gross = labour + energy + batt + returns
    net = gross - opex
    H, rate = int(imp["horizon_years"]), float(imp["discount_rate"])
    flows = [net] * H
    cum, dpb = -cap["total"], float("nan")
    for t in range(H):
        f = net / (1 + rate) ** (t + 1)
        if cum + f >= 0 and not np.isfinite(dpb):
            dpb = t + (-cum / f if f else 0)
        cum += f
    return {
        "annual_lines": lines,
        "hours_saved": hours_saved * r,
        "labour_tnd": labour,
        "energy_kwh": kwh_saved,
        "energy_tnd": energy,
        "battery_packs_saved": packs_saved,
        "battery_tnd": batt,
        "mispicks_avoided": mis_saved,
        "returns_tnd": returns,
        "gross_saving_tnd": gross,
        "opex_tnd": opex,
        "net_saving_tnd": net,
        "co2_grid_kg": co2_grid,
        "co2_returns_kg": co2_returns,
        "co2_battery_kg": co2_batt,
        "co2_system_kg": -co2_sys,
        "co2_net_kg": co2_grid + co2_returns + co2_batt - co2_sys,
        "capex_tnd": cap["total"],
        "payback_years": cap["total"] / net if net > 0 and cap["total"] > 0 else float("nan"),
        "discounted_payback_years": dpb,
        "npv_tnd": npv(rate, cap["total"], flows),
        "irr": irr(cap["total"], flows) if cap["total"] > 0 else float("nan"),
    }


def evaluate_with(base: Kpis, new: Kpis, cfg: dict[str, Any], values: dict[str, float]) -> dict[str, float]:
    """Evaluate with some uncertain inputs (keys of impact.uncertain) overridden."""
    imp = dict(cfg["impact"])
    kw = {"realisation": 1.0, "capex_factor": 1.0, "battery_life_factor": 1.0}
    for k, v in values.items():
        if k in kw:
            kw[k] = float(v)
        else:
            imp[k] = float(v)
    return evaluate(base, new, imp, cfg["sim"], cfg["battery"], **kw)


def monte_carlo(
    base: Kpis, new: Kpis, cfg: dict[str, Any], draws: int, rng: np.random.Generator, kpi_sd: dict[str, float] | None = None
) -> list[dict[str, float]]:
    """Uniform draws over impact.uncertain, optionally perturbing the simulated KPIs of ``new`` (normal, SE)."""
    out = []
    for _ in range(draws):
        vals = {k: rng.uniform(float(lo), float(hi)) for k, (lo, hi) in cfg["impact"]["uncertain"].items()}
        nk = replace(new, **{k: getattr(new, k) + rng.normal(0, s) for k, s in kpi_sd.items()}) if kpi_sd else new
        res = evaluate_with(base, nk, cfg, vals)
        res.update({f"in_{k}": v for k, v in vals.items()})
        out.append(res)
    return out


def tornado(base: Kpis, new: Kpis, cfg: dict[str, Any], output: str = "npv_tnd") -> list[dict[str, float]]:
    """One-at-a-time swing of ``output`` between the low and high value of each uncertain input."""
    ref = evaluate_with(base, new, cfg, {})[output]
    rows = []
    for k, (lo, hi) in cfg["impact"]["uncertain"].items():
        a, b = evaluate_with(base, new, cfg, {k: lo})[output], evaluate_with(base, new, cfg, {k: hi})[output]
        rows.append(
            {
                "input": k,
                "low_value": float(lo),
                "high_value": float(hi),
                "at_low": a,
                "at_high": b,
                "swing": abs(b - a),
                "reference": ref,
            }
        )
    return sorted(rows, key=lambda r: r["swing"], reverse=True)


def optimistic_values(base: Kpis, new: Kpis, cfg: dict[str, Any], output: str = "npv_tnd") -> dict[str, float]:
    """For each uncertain input, the end of its range favourable to ``output``."""
    vals = {}
    for k, (lo, hi) in cfg["impact"]["uncertain"].items():
        vals[k] = float(
            hi if evaluate_with(base, new, cfg, {k: hi})[output] >= evaluate_with(base, new, cfg, {k: lo})[output] else lo
        )
    vals["realisation"] = 1.0
    return vals

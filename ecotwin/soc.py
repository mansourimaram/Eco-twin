"""Lead-acid battery model: SoC from rest voltage, Peukert + temperature corrected drain, cycle life vs DoD,
Palmgren-Miner damage -> lifetime, and the SoC dispatch rule. Parameters: config.yaml ``battery``.
SoC and DoD in percent (DoD = 100 - SoC). 24 V pack = ``n_blocks`` x 12 V blocks.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import numpy as np

# Rest (open-circuit) voltage of ONE 12 V flooded block vs SoC at 25 degC. Source: Trojan T-105 datasheet
# (2.14 / 2.09 / 2.04 / 1.99 / 1.94 V per cell x 6). Valid after >= 4 h rest.
REST_V_12V: tuple[float, ...] = (11.64, 11.94, 12.24, 12.54, 12.84)
REST_SOC: tuple[float, ...] = (0.0, 25.0, 50.0, 75.0, 100.0)


def soc_from_rest_voltage(
    v: float, n_blocks: int = 1, table: Sequence[float] = REST_V_12V, socs: Sequence[float] = REST_SOC
) -> float:
    """SoC (%) from the rest voltage of ``n_blocks`` 12 V blocks in series. Clamped to 0..100."""
    if n_blocks < 1:
        raise ValueError("n_blocks must be >= 1")
    return float(np.interp(v / n_blocks, table, socs))


def rest_voltage_from_soc(soc: float, n_blocks: int = 1) -> float:
    return float(np.interp(np.clip(soc, 0, 100), REST_SOC, REST_V_12V)) * n_blocks


def drain_pct(distance_m: float, wh_per_m: float, capacity_wh: float) -> float:
    """Linear drain used by the live demo cart."""
    return 100.0 * distance_m * wh_per_m / capacity_wh


def peukert_factor(current_a: float, capacity_ah: float, rated_hours: float = 20.0, k: float = 1.25) -> float:
    """Available / rated capacity at constant current: (C / (I * H)) ** (k - 1); current floored at the C100 rate."""
    if capacity_ah <= 0 or rated_hours <= 0:
        raise ValueError("capacity and rated hours must be positive")
    if k < 1:
        raise ValueError("Peukert exponent must be >= 1")
    i = max(float(current_a), capacity_ah / 100.0)
    return float((capacity_ah / (i * rated_hours)) ** (k - 1.0))


def temperature_factor(temp_c: float, coeff_per_c: float = 0.006, ref_c: float = 25.0) -> float:
    """Capacity multiplier vs temperature (linear, clamped to 0.5..1.15)."""
    return float(np.clip(1.0 + coeff_per_c * (temp_c - ref_c), 0.5, 1.15))


@dataclass(frozen=True)
class BatteryModel:
    """24 V lead-acid pack; ``capacity_wh`` = nominal C20 energy at 25 degC."""

    capacity_wh: float = 4800.0
    voltage_v: float = 24.0
    rated_hours: float = 20.0
    peukert_k: float = 1.25
    temp_c: float = 25.0
    temp_coeff_per_c: float = 0.006

    @property
    def capacity_ah(self) -> float:
        return self.capacity_wh / self.voltage_v

    def effective_capacity_wh(self, avg_power_w: float) -> float:
        current = max(avg_power_w, 0.0) / self.voltage_v
        return (
            self.capacity_wh
            * peukert_factor(current, self.capacity_ah, self.rated_hours, self.peukert_k)
            * temperature_factor(self.temp_c, self.temp_coeff_per_c)
        )

    def drain_pct(self, energy_wh: float, duration_h: float) -> float:
        """Percent SoC used by drawing ``energy_wh`` over ``duration_h`` (average-current Peukert)."""
        if energy_wh <= 0:
            return 0.0
        return 100.0 * energy_wh / self.effective_capacity_wh(energy_wh / max(duration_h, 1e-6))

    @classmethod
    def from_cfg(cls, b: dict, capacity_wh: float | None = None) -> BatteryModel:
        return cls(
            capacity_wh=float(capacity_wh if capacity_wh is not None else b["capacity_wh"]),
            voltage_v=float(b.get("voltage_v", 24.0)),
            rated_hours=float(b.get("rated_hours", 20.0)),
            peukert_k=float(b.get("peukert_k", 1.25)),
            temp_c=float(b.get("temp_c", 25.0)),
            temp_coeff_per_c=float(b.get("temp_coeff_per_c", 0.006)),
        )


@dataclass(frozen=True)
class CycleLifeCurve:
    """N(DoD) = n_ref * (DoD / dod_ref) ** (-exponent), capped at n_max.
    Anchor: Trojan T-105, 1,200 cycles at 50 % DoD; exponent 0.9 fitted to IEC 60254-1 rule-of-thumb ratios."""

    n_ref: float = 1200.0
    dod_ref: float = 50.0
    exponent: float = 0.9
    n_max: float = 10000.0

    def cycles(self, dod_pct: float | np.ndarray) -> np.ndarray | float:
        d = np.clip(np.asarray(dod_pct, dtype=float), 1.0, 100.0)
        n = np.minimum(self.n_ref * (d / self.dod_ref) ** (-self.exponent), self.n_max)
        return float(n) if n.ndim == 0 else n

    @classmethod
    def from_cfg(cls, c: dict) -> CycleLifeCurve:
        return cls(float(c["n_ref"]), float(c["dod_ref_pct"]), float(c["exponent"]), float(c["n_max"]))


def miner_damage(dods_pct: Iterable[float], curve: CycleLifeCurve) -> float:
    """Palmgren-Miner damage of a set of discharge half-cycles (each = 1 / N(DoD))."""
    d = np.asarray([x for x in dods_pct if x > 0], dtype=float)
    return float(np.sum(1.0 / curve.cycles(d))) if d.size else 0.0


def lifetime_years(damage_per_day: float, days_per_year: float, calendar_life_years: float) -> float:
    """Years until damage = 1, never longer than the calendar life."""
    if damage_per_day <= 0:
        return float(calendar_life_years)
    return float(min(calendar_life_years, 1.0 / (damage_per_day * days_per_year)))


class SocRule:
    """Block new batches when SoC < block_below (DoD > 60 %); unblock only above resume_above (hysteresis)."""

    def __init__(self, block_below: float = 40.0, resume_above: float = 60.0):
        if resume_above <= block_below:
            raise ValueError("resume_above must be higher than block_below")
        self.block_below, self.resume_above = float(block_below), float(resume_above)
        self.blocked = False

    def update(self, soc: float) -> bool:
        if not self.blocked and soc < self.block_below:
            self.blocked = True
        elif self.blocked and soc > self.resume_above:
            self.blocked = False
        return self.blocked

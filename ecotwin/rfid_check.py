"""UHF-RFID shelf check: EPC helpers (live twin) and a read model (simulation, E5) replacing rfid_detect = 0.90.

p_read(d, theta, n) = p_max * 1/(1+exp((d-d50)/slope)) * (1 - orient_loss*sin(theta)^2) * 1/(1+density_coeff*(n-1))
p_cross = min(cross_max, cross_coeff * d / face_spacing)  (strongest reply from a neighbouring face)
A wrong-location mispick is detected if a read happens and it is not a cross-read; a correct pick raises a false
alarm if a read happens and it is a cross-read. ``detectable_share`` = mispicks that are wrong-LOCATION.
All parameters are ASSUMPTIONS until E2 measures them.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


def epc_of(face: str) -> str:
    """Synthetic 96-bit EPC for a face (R7 -> E280...0007)."""
    return f"E280{int(face[1:]):020X}"


def face_of(epc: str) -> str | None:
    try:
        if not epc.upper().startswith("E280"):
            return None
        return f"R{int(epc[4:], 16)}"
    except ValueError:
        return None


def check_rfid(epc: str, expected_face: str) -> str:
    return "ok" if epc.upper() == epc_of(expected_face) else "mispick"


@dataclass(frozen=True)
class RfidModel:
    p_max: float = 0.99
    d50_m: float = 0.8
    slope_m: float = 0.12
    orient_loss: float = 0.5
    density_coeff: float = 0.05
    cross_coeff: float = 0.10
    cross_max: float = 0.5
    retries: int = 1
    read_time_s: float = 1.0
    retry_s: float = 2.0
    detectable_share: float = 0.85

    @classmethod
    def from_cfg(cls, r: dict) -> RfidModel:
        keys = cls.__dataclass_fields__.keys()
        return cls(**{k: (int(v) if k == "retries" else float(v)) for k, v in r.items() if k in keys})

    def p_read(self, d_m: float, theta_deg: float = 0.0, n_tags: int = 1) -> float:
        logistic = 1.0 / (1.0 + math.exp((d_m - self.d50_m) / self.slope_m))
        orient = 1.0 - self.orient_loss * math.sin(math.radians(theta_deg)) ** 2
        density = 1.0 / (1.0 + self.density_coeff * max(n_tags - 1, 0))
        return float(np.clip(self.p_max * logistic * orient * density, 0.0, 1.0))

    def p_cross(self, d_m: float, face_spacing_m: float) -> float:
        return float(min(self.cross_max, self.cross_coeff * d_m / max(face_spacing_m, 1e-3)))

    def probs(self, d_m: float, theta_deg: float, n_tags: int, face_spacing_m: float) -> dict[str, float]:
        """Closed-form detection / false-alarm probabilities and expected time per pick."""
        p1 = self.p_read(d_m, theta_deg, n_tags)
        p_any = 1.0 - (1.0 - p1) ** (1 + self.retries)
        pc = self.p_cross(d_m, face_spacing_m)
        exp_retries = sum((1.0 - p1) ** k for k in range(1, self.retries + 1))
        return {
            "p_read_single": p1,
            "p_read_any": p_any,
            "p_cross": pc,
            "p_detect_location": p_any * (1.0 - pc),
            "p_detect_mispick": self.detectable_share * p_any * (1.0 - pc),
            "p_false_alarm": p_any * pc,
            "extra_s_per_pick": self.read_time_s + exp_retries * self.retry_s,
        }


def simulate_checks(
    model: RfidModel,
    rng: np.random.Generator,
    n_picks: int,
    p_mispick: float,
    d_m: float,
    theta_deg: float,
    n_tags: int,
    face_spacing_m: float,
) -> dict[str, float]:
    """Monte-Carlo of ``n_picks`` shelf checks (validates :meth:`RfidModel.probs`)."""
    p1 = model.p_read(d_m, theta_deg, n_tags)
    pc = model.p_cross(d_m, face_spacing_m)
    mis = rng.random(n_picks) < p_mispick
    locational = mis & (rng.random(n_picks) < model.detectable_share)
    read = np.zeros(n_picks, dtype=bool)
    scans = np.zeros(n_picks)
    for _ in range(1 + model.retries):
        todo = ~read
        scans += todo
        read |= todo & (rng.random(n_picks) < p1)
    cross = rng.random(n_picks) < pc
    detected = locational & read & ~cross
    false_alarm = ~mis & read & cross
    n_mis, n_ok = int(mis.sum()), int((~mis).sum())
    return {
        "mispicks": n_mis,
        "detected": int(detected.sum()),
        "detection_rate": detected.sum() / n_mis if n_mis else float("nan"),
        "false_alarm_rate": false_alarm.sum() / n_ok if n_ok else float("nan"),
        "mean_scans": float(scans.mean()),
    }

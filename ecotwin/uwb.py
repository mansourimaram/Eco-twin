"""UWB positioning model (SIMULATION - real accuracy must be measured, docs/EXPERIMENTS.md E1).

LOS : r = d + N(0, sigma_los)    NLOS: r = d + Exp(bias_mean) + |t_df| * tail_scale  (positive, heavy tail)
NLOS probability = p_nlos_rack when the anchor-tag line crosses a rack, else p_nlos_base; dropouts; max range.
Solver: Gauss-Newton least squares with Huber weights and sanity checks, then a constant-velocity Kalman filter
with innovation gating, re-initialisation after repeated rejections and bounded coasting.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

Array = np.ndarray


@dataclass(frozen=True)
class UwbModel:
    sigma_los_m: float = 0.10
    p_nlos_base: float = 0.05
    p_nlos_rack: float = 0.40
    nlos_bias_mean_m: float = 0.30
    nlos_tail_scale_m: float = 0.10
    nlos_tail_df: float = 3.0
    p_dropout: float = 0.05
    max_range_m: float = 40.0
    elevated_anchors: bool = False  # ceiling anchors see over the racks

    @classmethod
    def from_cfg(cls, u: dict, **over: float) -> UwbModel:
        keys = cls.__dataclass_fields__.keys()
        d = {k: v for k, v in u.items() if k in keys}
        d.update(over)
        return cls(**d)


def rack_segments(n_aisles: int, aisle_len_m: float, aisle_gap_m: float) -> list[tuple[float, float, float]]:
    """Racks as vertical segments (x, y0, y1) between aisles and on both outer sides."""
    return [((k + 0.5) * aisle_gap_m, 0.0, aisle_len_m) for k in range(n_aisles + 1)]


def _crosses(a: Array, b: Array, racks: Sequence[tuple[float, float, float]]) -> bool:
    (x1, y1), (x2, y2) = a, b
    if x1 == x2:
        return False
    for x, y0, y1r in racks:
        if (x1 - x) * (x2 - x) < 0:
            y = y1 + (x - x1) / (x2 - x1) * (y2 - y1)
            if y0 <= y <= y1r:
                return True
    return False


def anchor_layout(kind: str, n: int, width: float, height: float) -> Array:
    """'perimeter' (walls), 'one_side' (collinear, poor geometry) or 'grid' (ceiling)."""
    if n < 3:
        raise ValueError("at least 3 anchors are needed for a 2-D fix")
    if kind == "perimeter":
        per = 2 * (width + height)
        out = []
        for i in range(n):
            s = per * i / n
            if s < width:
                out.append((s, 0.0))
            elif s < width + height:
                out.append((width, s - width))
            elif s < 2 * width + height:
                out.append((width - (s - width - height), height))
            else:
                out.append((0.0, height - (s - 2 * width - height)))
        return np.array(out, dtype=float)
    if kind == "one_side":
        return np.column_stack([np.linspace(0, width, n), np.zeros(n)])
    if kind == "grid":
        cols = int(np.ceil(np.sqrt(n * width / max(height, 1e-9))))
        rows = int(np.ceil(n / cols))
        pts = [((c + 0.5) * width / cols, (r + 0.5) * height / rows) for r in range(rows) for c in range(cols)]
        return np.array(pts[:n], dtype=float)
    raise ValueError(f"unknown anchor layout {kind!r}")


def measure_ranges(
    rng: np.random.Generator, m: UwbModel, anchors: Array, pos: Array, racks: Sequence = ()
) -> tuple[Array, Array]:
    """Noisy ranges (NaN = dropout) and the NLOS flag per anchor."""
    d = np.linalg.norm(anchors - pos, axis=1)
    nlos = np.zeros(len(anchors), dtype=bool)
    for i, a in enumerate(anchors):
        blocked = (not m.elevated_anchors) and _crosses(a, pos, racks)
        nlos[i] = rng.random() < (m.p_nlos_rack if blocked else m.p_nlos_base)
    r = d + rng.normal(0.0, m.sigma_los_m, len(d))
    k = int(nlos.sum())
    if k:
        r[nlos] += rng.exponential(m.nlos_bias_mean_m, k) + m.nlos_tail_scale_m * np.abs(rng.standard_t(m.nlos_tail_df, k))
    lost = (rng.random(len(d)) < m.p_dropout) | (d > m.max_range_m)
    r[lost] = np.nan
    return r, nlos


def solve_ls(
    anchors: Array, ranges: Array, x0: Array | None = None, iters: int = 15, huber_m: float = 0.2, max_residual_m: float = 1.0
) -> Array | None:
    """Huber-weighted Gauss-Newton multilateration. None with < 3 ranges or an inconsistent / diverged fix."""
    ok = np.isfinite(ranges)
    if ok.sum() < 3:
        return None
    A, r = anchors[ok], ranges[ok]
    x = np.array(x0 if x0 is not None else A.mean(axis=0), dtype=float)
    for _ in range(iters):
        diff = x - A
        dist = np.maximum(np.linalg.norm(diff, axis=1), 1e-6)
        res = r - dist
        J = diff / dist[:, None]
        w = np.where(np.abs(res) <= huber_m, 1.0, huber_m / np.maximum(np.abs(res), 1e-12))
        JW = J * w[:, None]
        try:
            step = np.linalg.solve(JW.T @ J + 1e-9 * np.eye(2), JW.T @ res)
        except np.linalg.LinAlgError:  # pragma: no cover
            return None
        x = x + step
        if np.linalg.norm(step) < 1e-5:
            break
    lo, hi = A.min(axis=0) - 5.0, A.max(axis=0) + 5.0
    if not np.all(np.isfinite(x)) or np.any(x < lo) or np.any(x > hi):
        return None
    if np.median(np.abs(r - np.linalg.norm(x - A, axis=1))) > max_residual_m:
        return None
    return x


class KalmanCV:
    """Constant-velocity Kalman filter (x, y, vx, vy) with Mahalanobis gating. Re-initialises after ``max_reject``
    consecutive rejections; reports None after ``max_coast_s`` without an accepted fix (honest loss of position)."""

    def __init__(
        self, q_accel: float = 1.5, r_pos: float = 0.2, gate: float = 4.0, max_reject: int = 3, max_coast_s: float = 1.0
    ):
        self.q, self.r, self.gate, self.max_reject, self.max_coast_s = q_accel, r_pos, gate, max_reject, max_coast_s
        self.x: Array | None = None
        self.P = np.eye(4)
        self.rejected = 0
        self.coast = 0.0

    def _reset(self, z: Array) -> None:
        self.x = np.array([z[0], z[1], 0.0, 0.0])
        self.P = np.diag([self.r**2, self.r**2, 1.0, 1.0])
        self.rejected = 0
        self.coast = 0.0

    def step(self, z: Array | None, dt: float) -> Array | None:
        if self.x is not None and z is None and self.coast + dt > self.max_coast_s:
            self.x = None
        if self.x is None:
            if z is None:
                return None
            self._reset(z)
            return self.x[:2].copy()
        F = np.eye(4)
        F[0, 2] = F[1, 3] = dt
        Gm = np.array([[dt**2 / 2, 0], [0, dt**2 / 2], [dt, 0], [0, dt]])
        self.x = F @ self.x
        self.P = F @ self.P @ F.T + Gm @ Gm.T * self.q**2
        if z is not None:
            H = np.zeros((2, 4))
            H[0, 0] = H[1, 1] = 1.0
            S = H @ self.P @ H.T + np.eye(2) * self.r**2
            y = z - H @ self.x
            if float(y @ np.linalg.solve(S, y)) <= self.gate**2:
                K = self.P @ H.T @ np.linalg.inv(S)
                self.x = self.x + K @ y
                self.P = (np.eye(4) - K @ H) @ self.P
                self.rejected = 0
                self.coast = 0.0
            else:
                self.coast += dt
                self.rejected += 1
                if self.rejected >= self.max_reject:
                    self._reset(z)
        else:
            self.coast += dt
        return self.x[:2].copy()


def track(
    rng: np.random.Generator, m: UwbModel, anchors: Array, path: Array, dt: float, racks: Sequence = (), use_kf: bool = True
) -> tuple[Array, Array]:
    """Estimate a trajectory: (least-squares fixes, final estimates); NaN rows = no position."""
    kf = KalmanCV()
    raw = np.full_like(path, np.nan, dtype=float)
    est = np.full_like(path, np.nan, dtype=float)
    last = None
    for i, p in enumerate(path):
        r, _ = measure_ranges(rng, m, anchors, p, racks)
        fix = solve_ls(anchors, r, last)
        if fix is not None:
            raw[i] = fix
            last = fix
        e = kf.step(fix, dt) if use_kf else fix
        if e is not None:
            est[i] = e
    return raw, est


def error_stats(true: Array, est: Array, limits: Sequence[float] = (0.20, 0.40)) -> dict[str, float]:
    ok = np.all(np.isfinite(est), axis=1)
    e = np.linalg.norm(est[ok] - true[ok], axis=1)
    out = {
        "availability": float(ok.mean()),
        "rms_m": float(np.sqrt(np.mean(e**2))) if e.size else float("nan"),
        "p95_m": float(np.percentile(e, 95)) if e.size else float("nan"),
    }
    for lim in limits:
        out[f"within_{int(round(lim * 100))}cm"] = float(np.mean(e <= lim)) if e.size else 0.0
    return out

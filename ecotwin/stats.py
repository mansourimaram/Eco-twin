"""Statistics helpers: mean with t-based 95 % CI, paired Wilcoxon, Holm correction."""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np
from scipy import stats


def mean_ci(x: Sequence[float], level: float = 0.95) -> tuple[float, float]:
    """(mean, half-width of the t confidence interval); half-width 0 for n < 2."""
    a = np.asarray(x, dtype=float)
    a = a[np.isfinite(a)]
    if a.size == 0:
        return float("nan"), float("nan")
    if a.size < 2:
        return float(a.mean()), 0.0
    return float(a.mean()), float(stats.t.ppf(0.5 + level / 2, a.size - 1) * a.std(ddof=1) / np.sqrt(a.size))


def paired_wilcoxon(a: Sequence[float], b: Sequence[float]) -> float:
    """Two-sided paired Wilcoxon signed-rank p-value; 1.0 when all differences are zero."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    if np.allclose(a - b, 0):
        return 1.0
    try:
        return float(stats.wilcoxon(a, b, zero_method="wilcox").pvalue)
    except ValueError:  # pragma: no cover
        return 1.0


def holm(pvalues: Sequence[float]) -> list[float]:
    """Holm-Bonferroni adjusted p-values (input order kept; NaN stays NaN)."""
    p = np.asarray(pvalues, dtype=float)
    idx = [i for i in range(p.size) if np.isfinite(p[i])]
    m = len(idx)
    adj = np.full(p.size, np.nan)
    running = 0.0
    for rank, i in enumerate(sorted(idx, key=lambda i: p[i])):
        running = max(running, min(1.0, (m - rank) * p[i]))
        adj[i] = running
    return adj.tolist()


def pct_change(new: float, base: float) -> float:
    return float(100.0 * (new - base) / base) if base else 0.0

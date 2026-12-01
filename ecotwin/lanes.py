"""Lane offsets so the drawn routes of several carts never lie on top of each other.

Every cart's route follows the same aisle graph, so two carts sharing an aisle (or the first segment out of the
packing point P) are drawn on identical coordinates and one line hides the other. Each cart therefore gets its own
*lane*: its WHOLE drawing (route, markers, pick labels) is shifted by a small fixed vector.

Why a rigid diagonal shift?  Aisles are horizontal or vertical. Shifting cart k by (d_k, d_k) with different d_k per
cart separates horizontal segments (they differ in y by d_i - d_j) AND vertical segments (they differ in x), for any
two carts, in the same or the opposite direction. A rigid shift also keeps every corner joined, so no mitre maths is
needed. Pure functions, no plotting or streamlit imports: unit-tested in tests/test_lanes.py.
"""

from __future__ import annotations

from collections.abc import Sequence


def lane_spacing(xs: Sequence[float], ys: Sequence[float], n_lanes: int, gap_m: float | None = None, frac: float = 0.014) -> float:
    """Distance between neighbouring lanes, in map units (metres).

    ``frac`` of the larger map extent is about 7-11 screen pixels on a 480 px high chart, enough to see two parallel
    lines. With several carts the whole bundle is capped at 45 % of the aisle spacing so it stays inside its aisle.
    """
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-9)
    s = frac * span
    if n_lanes > 1 and gap_m:
        s = min(s, 0.45 * gap_m / (n_lanes - 1))
    return s


def lane_offsets(n_lanes: int, spacing: float) -> list[tuple[float, float]]:
    """One (dx, dy) per cart, centred on 0 so the middle cart stays on the true aisle centre line."""
    mid = (n_lanes - 1) / 2
    return [((i - mid) * spacing, (i - mid) * spacing) for i in range(n_lanes)]


def shift(xs: Sequence[float], ys: Sequence[float], dx: float, dy: float) -> tuple[list[float], list[float]]:
    return [x + dx for x in xs], [y + dy for y in ys]

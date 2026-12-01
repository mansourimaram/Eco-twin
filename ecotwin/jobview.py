"""Which lines of a cart still belong to a CURRENT job (pure functions, used by the dashboard map).

The twin keeps publishing (and the broker keeps *retaining*) a cart's last route and status after its job is done, so
the map used to keep drawing finished orders next to new ones. A cart's job is finished when

  * no line is left to pick, AND
  * the cart is back at the packing point P (it still has to walk home), or has nothing left to walk, or is not live.

Finished jobs stay visible for a short linger time (so the end of the order can be seen) and are then hidden. The cart's
own marker is never hidden. Order history stays in the order book table.

A second problem fixed here: the twin publishes a NEW route at once but the matching status up to a second later. For
that moment the old status (old picked lines) would be drawn next to the new route, so a clearly newer route is
trusted over the status (its ``items`` / ``picked`` fields hold the same information).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

AT_P_TOL_M = 0.5  # closer than this to P = back at the packing point
ROUTE_NEWER_LAG_S = 0.3  # route must have arrived this much after the status to count as newer
ROUTE_FRESH_S = 3.0  # ... and only for this long (retained messages on page load are not "new")


@dataclass
class JobView:
    pending_orders: dict[str, list[str]] = field(default_factory=dict)  # face -> order ids still to pick
    picked: list[dict[str, Any]] = field(default_factory=list)  # [{"face", "orders"}] of the current job
    finished: bool = True


def job_view(
    route: dict[str, Any],
    status: dict[str, Any],
    cart_xy: tuple[float, float] | None,
    p_xy: tuple[float, float],
    route_rx: float,
    status_rx: float,
    now: float,
    tol: float = AT_P_TOL_M,
) -> JobView:
    route_newer = bool(route) and route_rx - status_rx > ROUTE_NEWER_LAG_S and now - route_rx < ROUTE_FRESH_S
    if route_newer:
        pending, picked = route.get("items", {}) or {}, route.get("picked", []) or []
    else:
        pending, picked = status.get("pending_orders", {}) or {}, status.get("picked", []) or []
    at_p = cart_xy is None or math.hypot(cart_xy[0] - p_xy[0], cart_xy[1] - p_xy[1]) <= tol
    nothing_to_walk = len(route.get("to_be", []) or []) <= 1
    finished = not pending and (at_p or nothing_to_walk)
    return JobView(dict(pending), list(picked), finished)


class FinishedTracker:
    """Remembers since when each cart's job has been finished; ``update`` says if its lines should be hidden now."""

    def __init__(self, linger_s: float = 3.0) -> None:
        self.linger_s = linger_s
        self.since: dict[str, float] = {}

    def update(self, cart: str, finished: bool, now: float) -> bool:
        if not finished:
            self.since.pop(cart, None)
            return False
        return now - self.since.setdefault(cart, now) >= self.linger_s

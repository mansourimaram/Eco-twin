"""Pure helpers shared by every program: config merging and MQTT topic names.

    ecotwin/<cart>/state   node  -> twin, dashboard   {"t","x","y","soc","epc"?,"rfid"?,"x_raw"?,"y_raw"?}
    ecotwin/<cart>/order   user  -> twin              {"lines": ["R3","R7",...]}
    ecotwin/<cart>/route   twin  -> node, dashboard   {"as_is","to_be","to_be_full","as_is_m","to_be_m","saving_pct","kind","items","picked","replan"?}
                           as_is_m / to_be_m compare the WHOLE job of the cart (picked + remaining); "to_be" = route still to walk
    ecotwin/<cart>/cmd     twin  -> node, dashboard   {"alarm","block","reason"}
    ecotwin/<cart>/alert   twin  -> dashboard         {"t","type","msg"}
    ecotwin/<cart>/status  twin  -> dashboard         {"status","soc","pending","pending_orders","picked","orders","merged",...}
    ecotwin/<cart>/sim     dashboard -> node          {"soc": 0}   (demo only: force the battery level)
    ecotwin/auto/order     user  -> twin              same as order, the twin picks / merges / assigns the cart(s)
    ecotwin/twin/orders    twin  -> dashboard         order book: per order and line the cart, state and history
"""

from __future__ import annotations

from typing import Any

KINDS: tuple[str, ...] = ("state", "order", "route", "cmd", "alert", "status", "sim")


def deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge ``over`` into a copy of ``base`` (``over`` wins)."""
    out = dict(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def topic(cfg: dict[str, Any], cart: str, kind: str) -> str:
    return f"{cfg['topic_root']}/{cart}/{kind}"


def topics(cfg: dict[str, Any], cart: str | None = None) -> dict[str, str]:
    cart = cart or cfg["cart_id"]
    return {k: topic(cfg, cart, k) for k in KINDS}


def cart_ids(cfg: dict[str, Any]) -> list[str]:
    """Cart ids used by the live demo (cart1..cartN)."""
    n = int(cfg.get("demo", {}).get("n_carts", 1))
    prefix = cfg["cart_id"].rstrip("0123456789") or "cart"
    return [f"{prefix}{i}" for i in range(1, n + 1)]


def split_topic(t: str) -> tuple[str, str]:
    """'ecotwin/cart2/state' -> ('cart2', 'state'). Raises ValueError if malformed."""
    parts = t.split("/")
    if len(parts) != 3 or parts[2] not in KINDS or not parts[1]:
        raise ValueError(f"unexpected topic {t!r}")
    return parts[1], parts[2]

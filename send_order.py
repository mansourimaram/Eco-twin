"""PROGRAM 3 - order sender (stands in for the web shop / ERP).
    python send_order.py R3 R7 R11 R2  |  python send_order.py --random 6 --cart cart2  |  python send_order.py --all
    python send_order.py --random 4 --cart auto   (the twin merges it into a passing cart or picks the best cart)
"""

from __future__ import annotations

import argparse
import json
import random

from ecotwin.common import cart_ids, topics
from ecotwin.graph import face_nodes, layout_from_cfg
from twinio.config import load_config
from twinio.mqtt import make_client


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("lines", nargs="*")
    ap.add_argument("--random", type=int, default=None)
    ap.add_argument("--cart", default=None)
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()
    cfg = load_config()
    faces = face_nodes(layout_from_cfg(cfg))
    n = min(args.random or cfg["demo"]["order_lines"], len(faces))
    carts = cart_ids(cfg) if args.all else [args.cart or cfg["cart_id"]]
    client = make_client(cfg, f"ecotwin-order-{random.randint(0, 99999)}")
    client.loop_start()
    for cart in carts:
        lines = args.lines or random.sample(faces, n)
        client.publish(topics(cfg, cart)["order"], json.dumps({"lines": lines}), qos=1).wait_for_publish(timeout=5)
        print(f"order sent to {cart}: {lines}", flush=True)
    client.loop_stop()
    client.disconnect()


if __name__ == "__main__":
    main()

"""Tiny pure-Python MQTT broker (amqtt), used by start_demo.py when Mosquitto is not found. Binds to 127.0.0.1.
    python broker.py [--port 1883]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys


async def main(port: int) -> None:
    from amqtt.broker import Broker

    broker = Broker(
        {
            "listeners": {"default": {"type": "tcp", "bind": f"127.0.0.1:{port}"}},
            "sys_interval": 0,
            "auth": {"allow-anonymous": True, "plugins": ["auth_anonymous"]},
            "topic-check": {"enabled": False},
        }
    )
    await broker.start()
    print(f"python broker listening on 127.0.0.1:{port}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=1883)
    a = ap.parse_args()
    logging.disable(logging.CRITICAL)
    try:
        asyncio.run(main(a.port))
    except ModuleNotFoundError:
        print("ERROR: the built-in broker needs amqtt:  python -m pip install amqtt==0.11.0", flush=True)
        sys.exit(2)
    except KeyboardInterrupt:
        pass

"""paho-mqtt 2.x helpers with automatic reconnect."""

from __future__ import annotations

import json
from typing import Any


def make_client(cfg: dict[str, Any], name: str, connect: bool = True, on_connect=None):
    """Client that reconnects by itself (1-30 s back-off). Subscribe inside ``on_connect`` to survive broker restarts."""
    import paho.mqtt.client as mqtt

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=name, clean_session=True)
    c.reconnect_delay_set(min_delay=1, max_delay=30)
    if on_connect:
        c.on_connect = on_connect
    if connect:
        c.connect(cfg["broker"]["host"], int(cfg["broker"]["port"]), keepalive=30)
    return c


def connect_async(client, cfg: dict[str, Any]) -> None:
    client.connect_async(cfg["broker"]["host"], int(cfg["broker"]["port"]), keepalive=30)


def publish(client, topic_name: str, payload: dict[str, Any], qos: int = 0) -> None:
    client.publish(topic_name, json.dumps(payload), qos=qos)

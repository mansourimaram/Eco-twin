"""Configuration loading (config.yaml + optional config.user.yaml written by setup_gui.py)."""

from __future__ import annotations

import os
import pathlib
from typing import Any

import yaml

from ecotwin.common import deep_merge

ROOT = pathlib.Path(__file__).resolve().parents[1]
USER_CFG = ROOT / "config.user.yaml"
RESULTS = ROOT / "results"
FIGURES = RESULTS / "figures"
RUNS = ROOT / "runs"


def load_config(path: str | pathlib.Path | None = None, user: bool = True) -> dict[str, Any]:
    """config.yaml with config.user.yaml merged on top; an explicit path or ``user=False`` loads that file only."""
    with open(pathlib.Path(path) if path else ROOT / "config.yaml", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    if path is None and user and USER_CFG.exists():
        with open(USER_CFG, encoding="utf-8") as f:
            cfg = deep_merge(cfg, yaml.safe_load(f) or {})
    if os.environ.get("ECOTWIN_BROKER_HOST"):  # docker-compose: broker = 'mosquitto' service
        cfg["broker"]["host"] = os.environ["ECOTWIN_BROKER_HOST"]
    return cfg


def save_overrides(overrides: dict[str, Any]) -> None:
    with open(USER_CFG, "w", encoding="utf-8") as f:
        f.write("# Written by setup_gui.py. Delete this file (or press Reset) to return to config.yaml.\n")
        yaml.safe_dump(overrides, f, sort_keys=False)


def reset_overrides() -> None:
    if USER_CFG.exists():
        USER_CFG.unlink()

"""
start_wokwi.py - run ECO-TWIN TN with the ESP32 simulated in Wokwi (put this file next to start_demo.py).

What it does (nothing to download):
  1. writes config.user.yaml: public broker broker.hivemq.com + a UNIQUE topic root (generated once, reused after)
  2. starts twin.py and the dashboard (NO local broker, NO simulated carts: your Wokwi ESP32 is cart1)
  3. prints the exact line to paste into the Wokwi sketch

Usage:
  python start_wokwi.py            # start
  python start_wokwi.py --reset    # restore your previous config.user.yaml (back to the normal local demo)
  python start_wokwi.py --prepare-only   # only write the config and print the topic root
"""
from __future__ import annotations

import argparse
import pathlib
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

import yaml

ROOT = pathlib.Path(__file__).resolve().parent
USER_CFG = ROOT / "config.user.yaml"
BACKUP = ROOT / "config.user.yaml.before_wokwi"
PY = sys.executable
BROKER_HOST, BROKER_PORT = "broker.hivemq.com", 1883


def prepare() -> str:
    cfg = {}
    if USER_CFG.exists():
        cfg = yaml.safe_load(USER_CFG.read_text(encoding="utf-8")) or {}
        if not BACKUP.exists():
            shutil.copy(USER_CFG, BACKUP)
    elif not BACKUP.exists():
        BACKUP.write_text("# (there was no config.user.yaml before Wokwi mode)\n", encoding="utf-8")
    root = str(cfg.get("topic_root", ""))
    if not root.startswith("ecotwin-tn-"):
        root = f"ecotwin-tn-{secrets.token_hex(3)}"  # public broker: keep it unique
    cfg["topic_root"] = root
    cfg["broker"] = {"host": BROKER_HOST, "port": BROKER_PORT}
    cfg.setdefault("demo", {})["n_carts"] = 1  # dashboard lists cart1 = your ESP32
    USER_CFG.write_text("# Written by start_wokwi.py. Run: python start_wokwi.py --reset\n" + yaml.safe_dump(cfg, sort_keys=False), encoding="utf-8")
    return root


def reset() -> None:
    if BACKUP.exists():
        text = BACKUP.read_text(encoding="utf-8")
        if text.startswith("# (there was no"):
            USER_CFG.unlink(missing_ok=True)
        else:
            USER_CFG.write_text(text, encoding="utf-8")
        BACKUP.unlink()
        print("Restored your previous configuration.")
    else:
        print("Nothing to restore.")


def pump(name: str, p: subprocess.Popen) -> None:
    for line in p.stdout:  # type: ignore[union-attr]
        print(f"[{name}] {line.rstrip()}", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--prepare-only", action="store_true")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--port", type=int, default=8501)
    a = ap.parse_args()
    if a.reset:
        reset()
        return 0
    root = prepare()
    print("=" * 70)
    print("Paste this line in your Wokwi sketch.ino (replace the ROOT line):\n")
    print(f'   const char* ROOT = "{root}";')
    print("\n   and keep:  CART = \"cart1\",  BROKER = \"broker.hivemq.com\",  PORT = 1883")
    print("=" * 70, flush=True)
    if a.prepare_only:
        return 0
    cmds = {
        "twin": [PY, "-u", "twin.py"],
        "dashboard": [PY, "-m", "streamlit", "run", "dashboard.py", "--server.port", str(a.port), "--server.headless", "true", "--browser.gatherUsageStats", "false"],
    }
    procs = {}
    for name, cmd in cmds.items():
        procs[name] = subprocess.Popen(cmd, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        threading.Thread(target=pump, args=(name, procs[name]), daemon=True).start()
        time.sleep(1.5)
    url = f"http://localhost:{a.port}"
    print(f"\nDashboard: {url}   (press Play in Wokwi, then send an order from the dashboard)\nCtrl+C stops everything.\n", flush=True)
    if not a.no_browser:
        time.sleep(3)
        webbrowser.open(url)
    try:
        while True:
            time.sleep(1)
            dead = [n for n, p in procs.items() if p.poll() is not None]
            if dead:
                print(f"\n{dead[0]} stopped (see its last lines above). Run: python doctor.py")
                return 1
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())

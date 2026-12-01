"""ONE-FILE LAUNCHER.   python start_demo.py    (or double-click start_demo.bat)

Starts MQTT broker -> twin -> N virtual carts -> dashboard -> first orders. Ctrl+C stops everything.
* busy dashboard port -> next free port, exact URL printed
* first order only once the dashboard answers on /_stcore/health
* if any program dies: its last 20 log lines are printed and the demo stops with a clear message
Options: --soc 100 --drain-x 600 --mispick-rate 0 --carts 3 --uwb-noise --port 8502 --no-order --no-browser --timeout 90
"""

from __future__ import annotations

import argparse
import atexit
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from collections import deque
from pathlib import Path

from ecotwin.common import cart_ids
from twinio.config import load_config

ROOT = Path(__file__).resolve().parent
PY = sys.executable
procs: dict[str, subprocess.Popen] = {}
logs: dict[str, deque] = {}
_stopping = threading.Event()


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def free_port(start: int, tries: int = 20) -> int:
    for p in range(start, start + tries):
        if not port_open(p):
            with socket.socket() as s:
                try:
                    s.bind(("127.0.0.1", p))
                    return p
                except OSError:
                    continue
    raise RuntimeError(f"no free port between {start} and {start + tries - 1}")


def wait_port(port: int, timeout: float = 15) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if port_open(port):
            return True
        time.sleep(0.3)
    return False


def wait_http(url: str, timeout: float, watch: list[str]) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if any(procs[n].poll() is not None for n in watch if n in procs):
            return False
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return True
        except OSError:
            pass
        time.sleep(0.5)
    return False


def pump(name: str, proc: subprocess.Popen) -> None:
    for line in proc.stdout:  # type: ignore[union-attr]
        line = line.rstrip()
        logs[name].append(line)
        print(f"[{name:<9}] {line}", flush=True)


def launch(name: str, cmd: list[str]) -> subprocess.Popen:
    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
    p = subprocess.Popen(
        cmd,
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        **kw,
    )
    procs[name] = p
    logs[name] = deque(maxlen=200)
    threading.Thread(target=pump, args=(name, p), daemon=True).start()
    return p


def find_mosquitto() -> str | None:
    for c in (
        shutil.which("mosquitto"),
        r"C:\Program Files\mosquitto\mosquitto.exe",
        r"C:\Program Files (x86)\mosquitto\mosquitto.exe",
    ):
        if c and Path(c).exists():
            return c
    return None


def stop_all() -> None:
    if _stopping.is_set():
        return
    _stopping.set()
    for p in procs.values():
        if p.poll() is None:
            p.terminate()
    deadline = time.time() + 4
    for p in procs.values():
        try:
            p.wait(timeout=max(0.1, deadline - time.time()))
        except subprocess.TimeoutExpired:
            p.kill()


def report_death(name: str) -> None:
    p = procs[name]
    print(
        "\n" + "=" * 78 + f"\nERROR: '{name}' stopped unexpectedly (exit code {p.returncode}). Last 20 log lines:\n" + "-" * 78,
        flush=True,
    )
    for line in list(logs[name])[-20:]:
        print(f"  {line}", flush=True)
    print("-" * 78 + "\nRun  python doctor.py  for a full check. Stopping the demo.\n" + "=" * 78, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--soc", type=float, default=None)
    ap.add_argument("--drain-x", type=float, default=None)
    ap.add_argument("--mispick-rate", type=float, default=None)
    ap.add_argument("--carts", type=int, default=None)
    ap.add_argument("--uwb-noise", action="store_true")
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--timeout", type=float, default=90)
    ap.add_argument("--no-order", action="store_true")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--run-for", type=float, default=0, help="stop after N seconds (tests)")
    a = ap.parse_args()
    cfg = load_config()
    d = cfg["demo"]
    soc = a.soc if a.soc is not None else d["start_soc"]
    drain = a.drain_x if a.drain_x is not None else d["drain_x"]
    rate = a.mispick_rate if a.mispick_rate is not None else d["mispick_rate_pct"]
    cfg["demo"]["n_carts"] = a.carts or int(d.get("n_carts", 1))
    carts = cart_ids(cfg)
    uwb = a.uwb_noise or bool(d.get("uwb_noise", False))
    mqtt_port = int(cfg["broker"]["port"])
    print("=== ECO-TWIN TN demo launcher ===", flush=True)
    print(
        f"settings: {len(carts)} cart(s), cart1 start SoC {soc:g}%, drain x{drain:g}, mispick rate {rate:g}%, UWB noise {'on' if uwb else 'off'}",
        flush=True,
    )
    atexit.register(stop_all)
    for sig in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, sig):
            signal.signal(getattr(signal, sig), lambda *_: sys.exit(0))
    if port_open(mqtt_port):
        print(f"broker already running on port {mqtt_port}, reusing it", flush=True)
    else:
        mosq = find_mosquitto()
        if mosq:
            conf = ROOT / "mosquitto-local.conf"
            conf.write_text(f"listener {mqtt_port} 127.0.0.1\nallow_anonymous true\n", encoding="utf-8")
            print("starting Mosquitto", flush=True)
            launch("broker", [mosq, "-c", str(conf)])
        else:
            print("Mosquitto not found, starting the built-in Python broker", flush=True)
            launch("broker", [PY, "-u", "broker.py", "--port", str(mqtt_port)])
        if not wait_port(mqtt_port):
            if "broker" in procs and procs["broker"].poll() is not None:
                report_death("broker")
            else:
                print(f"ERROR: broker did not open port {mqtt_port} within 15 s. Run python doctor.py", flush=True)
            stop_all()
            return 1
    launch("twin", [PY, "-u", "twin.py"])
    time.sleep(1.5)
    starts = [soc] + [max(soc, v) for v in (90, 75, 85, 70, 95)][: max(0, len(carts) - 1)]
    for i, cart in enumerate(carts):
        cmd = [
            PY,
            "-u",
            "node_sim.py",
            "--cart",
            cart,
            "--start-soc",
            str(starts[i]),
            "--drain-x",
            str(drain),
            "--mispick-rate",
            str(rate),
            "--seed",
            str(cfg["seed"] + i),
            "--hz",
            "30",
        ]
        launch(cart, cmd + (["--uwb-noise"] if uwb else []))
    time.sleep(1.0)
    first = a.port or int(d.get("dashboard_port", 8501))
    port = free_port(first)
    if port != first:
        print(f"port {first} is busy, using {port} for the dashboard", flush=True)
    launch(
        "dashboard",
        [
            PY,
            "-m",
            "streamlit",
            "run",
            "dashboard.py",
            "--server.port",
            str(port),
            "--server.headless",
            "true",
            "--browser.gatherUsageStats",
            "false",
        ],
    )
    url = f"http://localhost:{port}"
    print(f"waiting for the dashboard at {url} ...", flush=True)
    if not wait_http(f"{url}/_stcore/health", a.timeout, watch=["dashboard"]):
        if procs["dashboard"].poll() is not None:
            report_death("dashboard")
        else:
            print(f"ERROR: the dashboard did not answer within {a.timeout:.0f} s. Last lines:", flush=True)
            for line in list(logs["dashboard"])[-20:]:
                print("  " + line, flush=True)
        stop_all()
        return 1
    print("\n" + "*" * 78 + "\n" + f"*  DASHBOARD READY:  {url}".ljust(77) + "*\n" + "*" * 78 + "\n", flush=True)
    if d["open_browser"] and not a.no_browser:
        webbrowser.open(url)
    if d["auto_order"] and not a.no_order:
        time.sleep(1.0)
        for cart in carts[:2]:
            subprocess.run([PY, "send_order.py", "--cart", cart], cwd=ROOT)
    print("Running. Use the dashboard buttons for more orders. Ctrl+C here to stop everything.\n", flush=True)
    t0, code = time.time(), 0
    try:
        while True:
            time.sleep(1)
            dead = [n for n, p in procs.items() if p.poll() is not None]
            if dead:
                report_death(dead[0])
                code = 1
                break
            if a.run_for and time.time() - t0 > a.run_for:
                print(f"--run-for {a.run_for:g}s reached, stopping", flush=True)
                break
    except KeyboardInterrupt:
        pass
    finally:
        print("stopping ...", flush=True)
        stop_all()
    return code


if __name__ == "__main__":
    sys.exit(main())

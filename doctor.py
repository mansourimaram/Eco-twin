"""Preflight check - run this first when something does not start.
    python doctor.py [--json] [--quick]
Checks Python, pinned packages, config.yaml, MQTT port 1883, dashboard port 8501, Mosquitto / built-in broker,
Streamlit CLI, write access to runs/ and results/. Prints PASS / WARN / FAIL with the exact fix. Exit 0 if no FAIL.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import pathlib
import platform
import shutil
import socket
import subprocess
import sys
from dataclasses import asdict, dataclass

ROOT = pathlib.Path(__file__).resolve().parent
PKGS = {
    "numpy": "numpy",
    "scipy": "scipy",
    "pandas": "pandas",
    "simpy": "simpy",
    "ortools": "ortools",
    "networkx": "networkx",
    "yaml": "PyYAML",
    "matplotlib": "matplotlib",
    "plotly": "plotly",
    "pyarrow": "pyarrow",
    "streamlit": "streamlit",
    "paho.mqtt": "paho-mqtt",
    "amqtt": "amqtt",
}
WIN = os.name == "nt"


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


def pinned() -> dict[str, str]:
    out = {}
    req = ROOT / "requirements.txt"
    if req.exists():
        for line in req.read_text(encoding="utf-8").splitlines():
            line = line.split("#")[0].strip()
            if "==" in line:
                k, v = line.split("==", 1)
                out[k.strip().lower()] = v.strip()
    return out


def check_python(v: tuple[int, int] | None = None) -> Check:
    v = v or sys.version_info[:2]
    s = f"{v[0]}.{v[1]} ({platform.python_implementation()}, {sys.executable})"
    if (3, 10) <= v <= (3, 12):
        return Check("Python version", "PASS", s)
    if v > (3, 12):
        return Check(
            "Python version", "WARN", s + " - newer than tested", "Install Python 3.12 from python.org if a package fails."
        )
    return Check(
        "Python version",
        "FAIL",
        s,
        "Install Python 3.10-3.12 from https://www.python.org/downloads/ (tick 'Add python.exe to PATH').",
    )


def _version(mod) -> str:
    v = getattr(mod, "__version__", None)
    if v:
        return str(v)
    try:
        from importlib.metadata import version

        return version(PKGS.get(mod.__name__, mod.__name__))
    except Exception:  # noqa: BLE001
        return "?"


def check_packages() -> list[Check]:
    pins, out = pinned(), []
    for mod, dist in PKGS.items():
        want = pins.get(dist.lower())
        try:
            m = importlib.import_module(mod)
        except Exception as e:  # noqa: BLE001
            out.append(
                Check(
                    f"package {dist}",
                    "FAIL",
                    f"not importable ({type(e).__name__})",
                    f'python -m pip install "{dist}=={want}"' if want else f"python -m pip install {dist}",
                )
            )
            continue
        v = _version(m)
        if want and v not in ("?", want):
            out.append(
                Check(f"package {dist}", "WARN", f"{v} installed, {want} tested", "python -m pip install -r requirements.txt")
            )
        else:
            out.append(Check(f"package {dist}", "PASS", v))
    return out


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def mqtt_answers(port: int, host: str = "127.0.0.1") -> bool:
    """True when something on the port speaks MQTT (CONNECT -> CONNACK)."""
    pkt = bytes([0x10, 0x10, 0x00, 0x04]) + b"MQTT" + bytes([0x04, 0x02, 0x00, 0x0A, 0x00, 0x04]) + b"doct"
    try:
        with socket.create_connection((host, port), timeout=1.5) as s:
            s.sendall(pkt)
            return s.recv(4)[:1] == b"\x20"
    except OSError:
        return False


def who_uses(port: int) -> str:
    return f"netstat -ano | findstr :{port}   then   taskkill /PID <pid> /F" if WIN else f"lsof -i :{port}   then   kill <pid>"


def check_broker_port(port: int = 1883) -> Check:
    if not port_in_use(port):
        return Check(f"port {port} (MQTT)", "PASS", "free - the demo will start a broker")
    if mqtt_answers(port):
        return Check(f"port {port} (MQTT)", "PASS", "an MQTT broker is already running - it will be reused")
    return Check(f"port {port} (MQTT)", "FAIL", "used by a program that is not an MQTT broker", who_uses(port))


def check_dash_port(port: int = 8501) -> Check:
    if not port_in_use(port):
        return Check(f"port {port} (dashboard)", "PASS", "free")
    return Check(
        f"port {port} (dashboard)",
        "WARN",
        "busy - start_demo.py will use the next free port and print the URL",
        "optional: " + who_uses(port),
    )


def find_mosquitto() -> str | None:
    for c in (
        shutil.which("mosquitto"),
        r"C:\Program Files\mosquitto\mosquitto.exe",
        r"C:\Program Files (x86)\mosquitto\mosquitto.exe",
        "/usr/sbin/mosquitto",
    ):
        if c and pathlib.Path(c).exists():
            return c
    return None


def check_mosquitto() -> Check:
    m = find_mosquitto()
    if m:
        return Check("Mosquitto broker", "PASS", m)
    try:
        importlib.import_module("amqtt")
        return Check(
            "Mosquitto broker",
            "WARN",
            "not installed - the built-in Python broker (amqtt) will be used",
            "optional: install Mosquitto from https://mosquitto.org/download/ or 'sudo apt install mosquitto'",
        )
    except Exception:  # noqa: BLE001
        return Check(
            "Mosquitto broker", "FAIL", "neither Mosquitto nor amqtt is available", "python -m pip install amqtt==0.11.0"
        )


def check_streamlit_cli() -> Check:
    try:
        r = subprocess.run([sys.executable, "-m", "streamlit", "version"], capture_output=True, text=True, timeout=60)
        if r.returncode == 0:
            return Check("Streamlit CLI", "PASS", r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "ok")
        return Check(
            "Streamlit CLI",
            "FAIL",
            (r.stderr or r.stdout).strip()[-200:],
            "python -m pip install --force-reinstall streamlit==1.39.0",
        )
    except Exception as e:  # noqa: BLE001
        return Check("Streamlit CLI", "FAIL", str(e)[:200], "python -m pip install streamlit==1.39.0")


def check_writable(folder: pathlib.Path) -> Check:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe = folder / ".doctor_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return Check(f"write {folder.name}/", "PASS", str(folder))
    except OSError as e:
        return Check(
            f"write {folder.name}/", "FAIL", str(e)[:150], "move the project out of a protected folder (e.g. to C:\\eco-twin-tn)"
        )


def check_config() -> Check:
    try:
        sys.path.insert(0, str(ROOT))
        from twinio.config import load_config

        cfg = load_config()
        for key in ("broker", "layouts", "battery", "sim", "soc", "uwb", "rfid", "impact"):
            if key not in cfg:
                return Check("config.yaml", "FAIL", f"section '{key}' missing", "restore config.yaml: git checkout config.yaml")
        return Check(
            "config.yaml",
            "PASS",
            f"active layout '{cfg['active_layout']}' ({cfg['layouts'][cfg['active_layout']]['n_aisles']} aisles)",
        )
    except Exception as e:  # noqa: BLE001
        return Check(
            "config.yaml",
            "FAIL",
            f"{type(e).__name__}: {str(e)[:150]}",
            "fix the YAML, or delete config.user.yaml (setup window -> Reset)",
        )


def run_checks(slow: bool = True) -> list[Check]:
    checks = [check_python(), *check_packages(), check_config(), check_broker_port(), check_dash_port(), check_mosquitto()]
    if slow:
        checks.append(check_streamlit_cli())
    return checks + [check_writable(ROOT / "runs"), check_writable(ROOT / "results")]


def render(checks: list[Check]) -> str:
    w = max(len(c.name) for c in checks)
    lines = [f"{'CHECK'.ljust(w)}  STATUS  DETAIL", "-" * (w + 60)]
    for c in checks:
        lines.append(f"{c.name.ljust(w)}  {c.status:<6}  {c.detail}")
        if c.fix and c.status != "PASS":
            lines.append(f"{''.ljust(w)}  {'':<6}  -> FIX: {c.fix}")
    n_fail, n_warn = sum(c.status == "FAIL" for c in checks), sum(c.status == "WARN" for c in checks)
    lines += [
        "-" * (w + 60),
        "RESULT: "
        + (
            "FAIL - fix the lines marked FAIL, then run python doctor.py again"
            if n_fail
            else f"PASS ({n_warn} warning(s)) - you can run: python start_demo.py"
        ),
    ]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--quick", action="store_true")
    a = ap.parse_args()
    checks = run_checks(slow=not a.quick)
    print(json.dumps([asdict(c) for c in checks], indent=2) if a.json else render(checks))
    return 1 if any(c.status == "FAIL" for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())

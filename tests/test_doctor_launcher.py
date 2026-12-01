"""Task 1: preflight checks and launcher helpers."""

import socket

import doctor
import start_demo


def test_python_version_rules():
    assert (
        doctor.check_python((3, 11)).status == "PASS"
        and doctor.check_python((3, 9)).status == "FAIL"
        and doctor.check_python((3, 13)).status == "WARN"
    )


def test_packages_and_config_pass():
    assert all(c.status != "FAIL" for c in doctor.check_packages()) and doctor.check_config().status == "PASS"


def test_render_has_fix_lines():
    txt = doctor.render([doctor.Check("x", "FAIL", "broken", "do this"), doctor.Check("y", "PASS", "ok")])
    assert "FIX: do this" in txt and "RESULT: FAIL" in txt


def test_writable(tmp_path):
    assert doctor.check_writable(tmp_path / "runs").status == "PASS"


def test_busy_port_detection_and_free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    port = s.getsockname()[1]
    try:
        assert start_demo.port_open(port) and doctor.check_dash_port(port).status == "WARN"
        assert doctor.check_broker_port(port).status == "FAIL"  # listening but not MQTT
        assert start_demo.free_port(port) != port
    finally:
        s.close()


def test_pinned_requirements_parsed():
    pins = doctor.pinned()
    assert pins["ortools"] and pins["streamlit"] and pins["pyarrow"]

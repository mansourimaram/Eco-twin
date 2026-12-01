"""Adds the 3D warehouse view to dashboard.py (run ONCE from the project folder):   python apply_3d_patch.py

- keeps a backup:            dashboard_2d_backup.py
- adds the import:           from warehouse3d import HeadingTracker, warehouse_figure_3d
- adds in the sidebar:       "Map view: 3D / 2D"  (3D by default)
- the live map draws the 3D scene when 3D is selected, the original 2D map otherwise
Running it twice does nothing the second time.
"""
from __future__ import annotations

import pathlib
import re
import shutil
import sys

ROOT = pathlib.Path(__file__).resolve().parent
DASH = ROOT / "dashboard.py"
MARK = "warehouse_figure_3d"


def main() -> int:
    if not DASH.exists():
        print("ERROR: dashboard.py not found. Put apply_3d_patch.py and warehouse3d.py in the project folder.")
        return 1
    if not (ROOT / "warehouse3d.py").exists():
        print("ERROR: warehouse3d.py is missing next to dashboard.py.")
        return 1
    raw = DASH.read_bytes().decode("utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"
    src = raw.replace("\r\n", "\n")
    if MARK in src:
        print("dashboard.py already has the 3D view - nothing to do.")
        return 0

    # 1) import
    imp = "from twinio.config import load_config\n"
    if imp not in src:
        print("ERROR: import line 'from twinio.config import load_config' not found.")
        return 1
    src = src.replace(imp, imp + "from warehouse3d import HeadingTracker, warehouse_figure_3d\n", 1)

    # 2) sidebar switch, just before the "Separate cart lanes" checkbox
    m = re.search(r'^([ \t]*)st\.checkbox\("Separate cart lanes', src, re.M)
    if not m:
        print("ERROR: sidebar checkbox 'Separate cart lanes' not found.")
        return 1
    ind = m.group(1)
    radio = (f'{ind}st.radio("Map view", ["3D", "2D"], index=0, horizontal=True, key="map_mode", '
             f'help="3D: racks, trolleys and routes in 3D (drag = rotate, scroll = zoom). 2D: the original flat map.")\n')
    src = src[: m.start()] + radio + src[m.start():]

    # 3) the map call inside the live panel
    m = re.search(r"^([ \t]*)(st\.plotly_chart\(warehouse_figure\(.*\)\s*)$", src, re.M)
    if not m:
        print("ERROR: the line 'st.plotly_chart(warehouse_figure(...' was not found.")
        return 1
    ind, call = m.group(1), m.group(2).rstrip()
    new = (
        f'{ind}if st.session_state.get("map_mode", "3D") == "3D":\n'
        f'{ind}    st.plotly_chart(warehouse_figure_3d(G, ROUTER, CARTS, snap, view, st.session_state.get("lanes_on", True), hidden, jobs, '
        f'colors=CART_COLORS, status=STATUS, as_is_color=AS_IS_COLOR, '
        f'headings=st.session_state.setdefault("heading_tracker", HeadingTracker()), '
        f'uirevision=f"map3d-{{st.session_state.get(\'map_rev\', 0)}}"), '
        f'use_container_width=True, key="warehouse-map-3d", config=MAP_CFG)\n'
        f"{ind}else:\n"
        f"{ind}    {call}"
    )
    src = src[: m.start()] + new + src[m.end():]

    shutil.copyfile(DASH, ROOT / "dashboard_2d_backup.py")
    DASH.write_bytes(src.replace("\n", nl).encode("utf-8"))
    compile(src, "dashboard.py", "exec")
    print("OK - dashboard.py patched (backup: dashboard_2d_backup.py). Now run:  python start_demo.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())

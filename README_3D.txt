ECO-TWIN TN - 3D warehouse view
================================
1. Copy warehouse3d.py, apply_3d_patch.py and tests\test_warehouse3d.py into your project folder
   (the folder that holds dashboard.py, e.g. C:\eco-twin-tn-final).
2. In PowerShell, in that folder:
      .\.venv\Scripts\Activate.ps1
      python apply_3d_patch.py
      python -m pytest -q tests/test_warehouse3d.py
      python start_demo.py
3. The dashboard opens in 3D. Sidebar -> "Map view" switches 3D / 2D.
   Mouse: drag = rotate, scroll = zoom, right-drag = pan. Buttons on the map: 3D / Top / Front / Side.
   "Reset view" resets the camera.
To undo: copy dashboard_2d_backup.py over dashboard.py.
No new package needed (Plotly is already in requirements.txt).

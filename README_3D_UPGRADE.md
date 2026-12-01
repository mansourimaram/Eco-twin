# ECO-TWIN TN 3D Upgrade

Replace the existing 2D Plotly warehouse view in dashboard.py with `warehouse_3d_figure` from `warehouse3d.py`. The renderer uses Plotly 3D, so no new dependency is required.

## Integration
1. Copy `warehouse3d.py` beside dashboard.py.
2. In dashboard.py add: `from warehouse3d import warehouse_3d_figure`
3. Replace the call to `warehouse_figure(...)` under **Live warehouse twin** with:
   `warehouse_3d_figure(G, ROUTER, CARTS, CART_COLORS, snap, view, hidden, jobs)`
4. Run `python start_demo.py`.

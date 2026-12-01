"""SETUP WINDOW - edit the live-demo configuration, then launch.   python setup_gui.py
"Save & launch" writes config.user.yaml and starts start_demo.py in its own console; "Reset" deletes the overrides.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from ecotwin.setup_logic import FIELDS, FLAGS, arena_summary, build_overrides, current_values
from twinio.config import ROOT, USER_CFG, load_config, reset_overrides, save_overrides


class SetupWindow(ttk.Frame):
    def __init__(self, master: tk.Tk):
        super().__init__(master, padding=12)
        master.title("ECO-TWIN TN - setup")
        master.resizable(False, False)
        self.pack(fill="both", expand=True)
        self.vars: dict[str, tk.Variable] = {}
        self.demo_proc: subprocess.Popen | None = None
        ttk.Label(self, text="ECO-TWIN TN digital twin", font=("Segoe UI", 14, "bold")).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(
            self,
            text="Using your saved settings." if USER_CFG.exists() else "Using the defaults from config.yaml.",
            foreground="#555",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))
        vals = current_values(load_config())
        sections: dict[str, ttk.LabelFrame] = {}
        row = 2
        for fid, section, label, _, _kind, lo, hi in FIELDS:
            if section not in sections:
                sections[section] = ttk.LabelFrame(self, text=section, padding=8)
                sections[section].grid(row=row, column=0, columnspan=2, sticky="ew", pady=4)
                row += 1
            box = sections[section]
            r = len(box.grid_slaves(column=0))
            ttk.Label(box, text=label, width=34).grid(row=r, column=0, sticky="w", pady=2)
            v = tk.StringVar(value=str(vals[fid]))
            v.trace_add("write", lambda *_: self.refresh_summary())
            ttk.Entry(box, textvariable=v, width=10, justify="right").grid(row=r, column=1, padx=6)
            ttk.Label(box, text=f"{lo} to {hi}", foreground="#888").grid(row=r, column=2, sticky="w")
            self.vars[fid] = v
        opts = ttk.LabelFrame(self, text="Launch options", padding=8)
        opts.grid(row=row, column=0, columnspan=2, sticky="ew", pady=4)
        for i, (key, label) in enumerate(FLAGS):
            b = tk.BooleanVar(value=vals[key])
            ttk.Checkbutton(opts, text=label, variable=b).grid(row=i, column=0, sticky="w")
            self.vars[key] = b
        self.summary = ttk.Label(self, text="", foreground="#1a5e3a", wraplength=480, justify="left")
        self.summary.grid(row=row + 1, column=0, columnspan=2, sticky="w", pady=(6, 2))
        self.status = ttk.Label(self, text="", foreground="#444", wraplength=480, justify="left")
        self.status.grid(row=row + 2, column=0, columnspan=2, sticky="w")
        bar = ttk.Frame(self)
        bar.grid(row=row + 3, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        self.launch_btn = ttk.Button(bar, text="Save & launch demo", command=self.launch)
        self.launch_btn.pack(side="left")
        ttk.Button(bar, text="Save only", command=self.save).pack(side="left", padx=6)
        ttk.Button(bar, text="Reset to defaults", command=self.reset).pack(side="left")
        self.stop_btn = ttk.Button(bar, text="Stop demo", command=self.stop, state="disabled")
        self.stop_btn.pack(side="right")
        self.refresh_summary()

    def raw(self) -> dict:
        return {k: v.get() for k, v in self.vars.items()}

    def refresh_summary(self) -> None:
        self.summary.config(text=arena_summary(self.raw()))

    def save(self) -> bool:
        overrides, errors = build_overrides(self.raw())
        if errors:
            messagebox.showerror("Please fix these values", "\n".join(f"- {e}" for e in errors))
            return False
        save_overrides(overrides)
        self.status.config(text=f"Saved to {USER_CFG.name}")
        return True

    def reset(self) -> None:
        reset_overrides()
        for k, v in current_values(load_config(ROOT / "config.yaml")).items():
            self.vars[k].set(v if isinstance(self.vars[k], tk.BooleanVar) else str(v))
        self.status.config(text="Back to the defaults from config.yaml")

    def launch(self) -> None:
        if self.demo_proc and self.demo_proc.poll() is None:
            messagebox.showinfo("Demo running", "Stop the running demo first, then launch again.")
            return
        if not self.save():
            return
        kw = {"creationflags": subprocess.CREATE_NEW_CONSOLE} if os.name == "nt" else {}
        self.demo_proc = subprocess.Popen([sys.executable, "start_demo.py"], cwd=ROOT, **kw)
        self.launch_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.status.config(text="Demo started in its own window. The dashboard URL is printed there.")
        self.after(1000, self.poll)

    def poll(self) -> None:
        if self.demo_proc and self.demo_proc.poll() is None:
            self.after(1000, self.poll)
        else:
            self.launch_btn.config(state="normal")
            self.stop_btn.config(state="disabled")
            self.status.config(text="Demo stopped.")

    def stop(self) -> None:
        if self.demo_proc and self.demo_proc.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.demo_proc.pid)], capture_output=True)
            else:
                self.demo_proc.terminate()


def main() -> None:
    root = tk.Tk()
    win = SetupWindow(root)
    root.protocol("WM_DELETE_WINDOW", lambda: (win.stop(), root.destroy()))
    root.mainloop()


if __name__ == "__main__":
    main()

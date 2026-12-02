"""RayStation script: the spot extent of every energy layer of the current beam set, in one table.

One row per layer of each beam (layer numbers from 1 in delivery order), with the layer's nominal energy and the
largest spot positions on each side at isocenter: +x is the largest x, -x the smallest x, +y the largest y and -y
the smallest y (cm, as RayStation stores the spot positions; not rotated by the collimator angle). A side that no
spot reaches shows the nearest spot (e.g. +x negative when every spot has x < 0). Nothing is changed in RayStation.
Verbose log to stderr with RS_SPOT_EXTENT_VERBOSE=1.
"""
import os
import sys
import time
import tkinter as tk
from tkinter import ttk

from connect import get_current

VERBOSE = os.environ.get("RS_SPOT_EXTENT_VERBOSE") == "1"
T0 = time.time()
COLUMNS = ("Beam", "Layer", "Energy (MeV)", "+x (cm)", "-x (cm)", "+y (cm)", "-y (cm)")


def log(message):
    if VERBOSE:
        print("[spot extent %6.1fs] %s" % (time.time() - T0, message), file=sys.stderr)


def layer_extents(beam_set):
    """[(beam name, layer number, energy, +x, -x, +y, -y)] of every layer with spots, each layer's Positions read
    once (every read converts the whole list)."""
    rows = []
    for beam in beam_set.Beams:
        for number, layer in enumerate(beam.Segments, start=1):
            positions = layer.Spots.Positions
            if not positions:
                continue
            xs, ys = [p.x for p in positions], [p.y for p in positions]
            rows.append((beam.Name, number, layer.NominalEnergy, max(xs), min(xs), max(ys), min(ys)))
        log("%s: %d layers" % (beam.Name, beam.Segments.Count))
    return rows


def show(rows, title):
    root = tk.Tk()
    root.title(title)
    frame = ttk.Frame(root, padding=10)
    frame.pack(fill="both", expand=True)
    table = ttk.Treeview(frame, columns=COLUMNS, show="headings", height=min(max(len(rows), 1), 30))
    for name in COLUMNS:
        table.heading(name, text=name)
        table.column(name, width=160 if name == "Beam" else 100, anchor="w" if name == "Beam" else "e")
    for beam, number, energy, *extent in rows:
        table.insert("", "end", values=(beam, number, "%.2f" % energy) + tuple("%+.2f" % (round(v, 2) + 0.0) for v in extent))  # + 0.0: -0.0 shows +0.00
    scroll = ttk.Scrollbar(frame, orient="vertical", command=table.yview)
    table.configure(yscrollcommand=scroll.set)
    table.grid(row=0, column=0, sticky="nsew")
    scroll.grid(row=0, column=1, sticky="ns")
    frame.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    ttk.Button(frame, text="Close", command=root.destroy).grid(row=1, column=0, columnspan=2, sticky="e", pady=(8, 0))
    root.mainloop()


def main():
    beam_set = get_current("BeamSet")
    log("beam set %s: %d beams" % (beam_set.DicomPlanLabel, beam_set.Beams.Count))
    rows = layer_extents(beam_set)
    log("%d layers read" % len(rows))
    show(rows, "Spot extent per layer - %s" % beam_set.DicomPlanLabel)


if __name__ == "__main__":
    main()

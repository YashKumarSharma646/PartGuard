#!/usr/bin/env python3
"""PartGuard local Tkinter demo: pair compare with evidence, trap buttons, batch CSV scan + review export.
Falls back to the CLI (partguard.py) if Tkinter/display is unavailable."""
import json
import sys

import partguard as pg

TRAPS = [("10mm torx screw", "torx screw 10 mm/MM"), ("10mm torx screw", "11mm torx screw"),
         ("B/T top cover", "Top cover"), ("L/T top cover", "B/T top cover"),
         ("Hex Bolt M8 x 30 Gr 8.8 ZP", "hex bolt m8x30 10.9"), ("1.5 kW motor", "1500 W motor"),
         ("12mm torx scerw", "12mm torx screw"), ("1/4 in hex bolt", "6.35mm hex bolt")]
COLORS = {pg.DUP: "#1f8f4e", pg.POSS: "#c98a00", pg.UNIQ: "#b03030"}


def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext

    root = tk.Tk(); root.title("PartGuard - One screw, five names"); root.geometry("900x620")
    top = tk.Frame(root, padx=10, pady=8); top.pack(fill="x")
    ea, eb = tk.Entry(top, width=45, font=("Segoe UI", 11)), tk.Entry(top, width=45, font=("Segoe UI", 11))
    tk.Label(top, text="Name A").grid(row=0, column=0, sticky="w"); ea.grid(row=0, column=1, padx=4)
    tk.Label(top, text="Name B").grid(row=1, column=0, sticky="w"); eb.grid(row=1, column=1, padx=4)
    verdict = tk.Label(root, text="", font=("Segoe UI", 18, "bold")); verdict.pack()
    out = scrolledtext.ScrolledText(root, height=22, font=("Consolas", 10)); out.pack(fill="both", expand=True, padx=10)

    def do_compare(*_):
        d = pg.compare(ea.get(), eb.get())
        verdict.config(text=f"{d.label.upper()}   (similarity {d.similarity}, descriptive only)", fg=COLORS[d.label])
        out.delete("1.0", "end")
        out.insert("end", f"REASON: {d.reason}\n\nA fingerprint:\n{json.dumps(d.a.to_dict(), indent=2)}\n\n"
                          f"B fingerprint:\n{json.dumps(d.b.to_dict(), indent=2)}\n")

    tk.Button(top, text="Compare", command=do_compare, width=12).grid(row=0, column=2, rowspan=2, padx=8)
    root.bind("<Return>", do_compare)

    def do_scan():
        src = filedialog.askopenfilename(title="Material CSV", filetypes=[("CSV", "*.csv")])
        if not src:
            return
        dst = filedialog.asksaveasfilename(title="Save review CSV", defaultextension=".csv",
                                           initialfile="review_export.csv")
        if not dst:
            return
        try:
            st = pg.scan(src, dst)
        except SystemExit as e:
            messagebox.showerror("PartGuard", str(e)); return
        out.delete("1.0", "end"); out.insert("end", json.dumps(st, indent=2))
        verdict.config(text=f"Scan done: {st['written_rows']} review rows", fg="#333")

    tk.Button(top, text="Batch scan CSV...", command=do_scan, width=16).grid(row=0, column=3, rowspan=2)
    traps = tk.Frame(root, padx=10); traps.pack(fill="x", before=verdict)
    tk.Label(traps, text="Traps:").pack(side="left")
    for i, (a, b) in enumerate(TRAPS):
        def load(a=a, b=b):
            ea.delete(0, "end"); ea.insert(0, a); eb.delete(0, "end"); eb.insert(0, b); do_compare()
        tk.Button(traps, text=f"{i + 1}", width=3, command=load).pack(side="left", padx=2)
    load0 = TRAPS[0]; ea.insert(0, load0[0]); eb.insert(0, load0[1]); do_compare()
    root.mainloop()


if __name__ == "__main__":
    try:
        run_gui()
    except Exception as exc:  # no Tk / no display -> CLI fallback
        print(f"GUI unavailable ({exc}); CLI fallback - running trap pairs:\n")
        for a, b in TRAPS:
            d = pg.compare(a, b)
            print(f"{a!r} vs {b!r}\n  -> {d.label} | {d.reason}\n")
        print("Use: python partguard.py compare \"A\" \"B\" | parse \"A\" | scan in.csv out.csv")

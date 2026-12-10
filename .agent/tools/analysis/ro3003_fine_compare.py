"""RO3003, fine grid (361 points): bare board R1 against the board with the chip R2, square recess 0.5 mm.

    python .agent/tools/analysis/ro3003_fine_compare.py

Prints the band means (2-6 / 6-10 / 10-14 / 14-20 GHz), chip minus bare, the number of points that are not passive
(|S11|^2+|S21|^2 or |S12|^2+|S22|^2 above 1.02), the 6.9 GHz dip, and draws figures/ro3003_fine_chip_vs_bare_2026-10-30.png.
"""
import csv
import json
import urllib.request

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

RUNS = "D:/microwave-package/runs"
OUT = "D:/microwave-package/reports/figures/ro3003_fine_chip_vs_bare_2026-10-30.png"
BARE_RUN, CHIP_RUN = "run_20261030_024245", "run_20261030_023845"
BANDS = [(2, 6), (6, 10), (10, 14), (14, 20)]
SURFACE, INK, INK2, GRID, BARE, CHIP = "#fcfcfb", "#0b0b0b", "#52514e", "#e6e5e1", "#2a78d6", "#eb6834"


def load(run):
    rows = []
    with open(f"{RUNS}/{run}/models/default/results.csv", encoding="utf-8") as handle:
        for r in csv.DictReader(handle):
            v = {k: float(r[k]) for k in ("freq_ghz", "s11_db", "s21_db", "s12_db", "s22_db")}
            lin = {k: 10 ** (v[k] / 20) for k in ("s11_db", "s21_db", "s12_db", "s22_db")}
            v["power"] = max(lin["s11_db"] ** 2 + lin["s21_db"] ** 2, lin["s12_db"] ** 2 + lin["s22_db"] ** 2)
            rows.append(v)
    return rows


def band_mean(rows, key, lo, hi):
    pts = [r[key] for r in rows if lo <= r["freq_ghz"] < hi or (hi == 20 and r["freq_ghz"] == 20)]
    return sum(pts) / len(pts)


bare, chip = load(BARE_RUN), load(CHIP_RUN)
print(f"points: bare {len(bare)}, chip {len(chip)}; non-passive (>1.02): bare {sum(r['power'] > 1.02 for r in bare)}, chip {sum(r['power'] > 1.02 for r in chip)}; above 0 dB: "
      f"bare {sum(max(r['s11_db'], r['s21_db']) > 0 for r in bare)}, chip {sum(max(r['s11_db'], r['s21_db']) > 0 for r in chip)}")
fb = {round(r["freq_ghz"], 4) for r in bare}
both = [f for f in sorted(fb) if f in {round(r['freq_ghz'], 4) for r in chip}]
print("band (GHz)          S11 bare / chip / diff        S21 bare / chip / diff")
rows_out = []
for lo, hi in BANDS:
    b11, c11 = band_mean(bare, "s11_db", lo, hi), band_mean(chip, "s11_db", lo, hi)
    b21, c21 = band_mean(bare, "s21_db", lo, hi), band_mean(chip, "s21_db", lo, hi)
    rows_out.append((lo, hi, b11, c11, b21, c21))
    print(f"{lo:2d}-{hi:2d}   {b11:7.2f} {c11:7.2f} {c11 - b11:+6.2f}      {b21:7.2f} {c21:7.2f} {c21 - b21:+6.2f}")
for name, rows in (("bare", bare), ("chip", chip)):
    near = [r for r in rows if 6.80 <= r["freq_ghz"] <= 7.00]
    low = min(near, key=lambda r: r["s21_db"])
    print(f"{name}: lowest S21 in 6.8-7.0 GHz: {low['s21_db']:.2f} dB at {low['freq_ghz']:.3f} GHz (neighbours {[round(r['s21_db'], 1) for r in near]})")
try:
    with urllib.request.urlopen("http://127.0.0.1:5000/runs.json", timeout=30) as response:
        payload = json.load(response)
        run_entries = payload.get("runs", []) if isinstance(payload, dict) else payload
        for r in run_entries:
            if r["run_id"] in (BARE_RUN, CHIP_RUN):
                print(r["run_id"], "solver status:", r.get("solver_status"))
except Exception as exc:  # noqa: BLE001
    print("solver status unavailable:", exc)

fig, axes = plt.subplots(2, 2, figsize=(11, 7), dpi=170, facecolor=SURFACE)
for col, (a, b) in enumerate([(2, 10), (10, 20)]):
    for row, (key, name) in enumerate([("s21_db", "S21 (dB)"), ("s11_db", "S11 (dB)")]):
        ax = axes[row][col]
        ax.set_facecolor(SURFACE)
        for rows, color, lw in ((bare, BARE, 2.4), (chip, CHIP, 1.4)):
            pts = [r for r in rows if a <= r["freq_ghz"] <= b]
            ax.plot([r["freq_ghz"] for r in pts], [r[key] for r in pts], color=color, lw=lw)
        ax.set_xlim(a, b)
        ax.grid(True, color=GRID, lw=0.8)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.spines["bottom"].set_color(GRID)
        ax.tick_params(colors=INK2, labelsize=8, length=0)
        ax.set_ylabel(name, color=INK2, fontsize=9)
        if row == 1:
            ax.set_xlabel("Frequency (GHz)", color=INK2, fontsize=9)
        if row == 0:
            ax.set_title(f"{a}-{b} GHz", color=INK2, fontsize=9.5, loc="left", fontweight="bold")
fig.suptitle("RO3003, fine grid (0.05 GHz): bare board (blue) and with the chip (orange), 0.5 mm square recess", color=INK, fontsize=11.5, fontweight="bold", x=0.02, ha="left")
fig.tight_layout(rect=(0, 0.02, 1, 0.95))
fig.savefig(OUT, facecolor=SURFACE)
print("saved", OUT)

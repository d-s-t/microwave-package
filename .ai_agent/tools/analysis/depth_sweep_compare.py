"""RO3003 with the chip, fine grid: the recess depth sweep (flat floor, 0.2, 0.3, 0.4, 0.5 mm square recess), judged in the 5-9 GHz band.

    python .ai_agent/tools/analysis/depth_sweep_compare.py                      # the five runs of 2026-11-02 / 2026-10-30
    python .ai_agent/tools/analysis/depth_sweep_compare.py 0=RUN 0.2=RUN ...    # other runs, DEPTH=RUN_ID

The user's band is 5-9 GHz and close-by resonances must go too (2026-11-02), so the table gives, per depth: mean and worst-case S11 and S21 in 5-9 GHz
and in 4-10 GHz, the narrow S21 features in 4-10 GHz (0.3 dB or more off the local baseline, up or down), and the whole-band means
for context. A depth whose results.csv does not exist yet is skipped. Each run is also checked for passivity (power sum above 1.02).
"""
import csv
import os
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

RUNS = "D:/microwave-package/runs"
OUT = "D:/microwave-package/reports/figures/ro3003_depth_sweep_2026-11-02.png"
DEFAULT = {"0": "run_20261102_122404", "0.2": "run_20261102_144226", "0.3": "run_20261102_144657", "0.4": "run_20261102_145057", "0.5": "run_20261030_023845"}
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e6e5e1"
# depth is an ordered quantity: one hue, light to dark; the flat floor (the reference) is grey and dashed
RAMP = {"0.2": "#9ec5f0", "0.3": "#5b9be3", "0.4": "#2a78d6", "0.5": "#10407e"}


def load(run):
    path = f"{RUNS}/{run}/models/default/results.csv"
    if not os.path.exists(path):
        return None
    rows = []
    with open(path, encoding="utf-8") as handle:
        for r in csv.DictReader(handle):
            v = {k: float(r[k]) for k in ("freq_ghz", "s11_db", "s21_db", "s12_db", "s22_db")}
            lin = {k: 10 ** (v[k] / 20) for k in ("s11_db", "s21_db", "s12_db", "s22_db")}
            v["power"] = max(lin["s11_db"] ** 2 + lin["s21_db"] ** 2, lin["s12_db"] ** 2 + lin["s22_db"] ** 2)
            rows.append(v)
    return rows


def band(rows, lo, hi):
    pts = [r for r in rows if lo - 1e-9 <= r["freq_ghz"] <= hi + 1e-9]
    w11, w21 = max(pts, key=lambda r: r["s11_db"]), min(pts, key=lambda r: r["s21_db"])
    return (sum(r["s11_db"] for r in pts) / len(pts), sum(r["s21_db"] for r in pts) / len(pts),
            w11["s11_db"], w11["freq_ghz"], w21["s21_db"], w21["freq_ghz"])


def notches(rows, lo, hi, half=3):
    """Narrow features, up or down: a local extreme of S21 standing 0.3 dB or more off the points 2-3 steps either side (S11 shown beside it).
    The broad S11 matching nulls are not listed: they are not resonances."""
    out = []
    for i in range(half, len(rows) - half):
        f = rows[i]["freq_ghz"]
        if not lo <= f <= hi:
            continue
        side = [rows[j] for j in (i - half, i - half + 1, i + half - 1, i + half)]
        base = sum(r["s21_db"] for r in side) / 4
        v, a, b = rows[i]["s21_db"], rows[i - 1]["s21_db"], rows[i + 1]["s21_db"]
        if abs(v - base) >= 0.3 and ((v <= a and v <= b) or (v >= a and v >= b)):
            out.append(f"{f:.2f} GHz: S21 {v - base:+.1f} dB (S11 {rows[i]['s11_db']:.1f})")
    return out


pairs = [a.split("=", 1) for a in sys.argv[1:]] or list(DEFAULT.items())
data = {}
for depth, run in pairs:
    rows = load(run)
    if rows is None:
        print(f"depth {depth}: {run} has no results.csv yet, skipped")
        continue
    data[depth] = rows
if len(data) < 2:
    raise SystemExit("need at least two runs with results")

print(f"{'depth':>6} {'pts':>4} {'nonpass':>7} | 5-9 GHz: {'S11 mean':>8} {'S21 mean':>8} {'S11 worst':>16} {'S21 worst':>16} | 4-10 mean S11/S21 | 2-20 mean S11/S21")
for depth in sorted(data, key=float):
    rows = data[depth]
    m11, m21, w11, f11, w21, f21 = band(rows, 5, 9)
    a11, a21 = band(rows, 4, 10)[:2]
    t11, t21 = band(rows, 2, 20)[:2]
    print(f"{depth:>6} {len(rows):>4} {sum(r['power'] > 1.02 for r in rows):>7} | {'':9}{m11:8.2f} {m21:8.2f} {w11:8.2f} @{f11:5.2f} {w21:8.2f} @{f21:5.2f} | {a11:7.2f} {a21:7.2f} | {t11:7.2f} {t21:7.2f}")
print("narrow features in 4-10 GHz (0.05 GHz grid: a notch a few MHz wide can fall between points):")
for depth in sorted(data, key=float):
    found = notches(data[depth], 4, 10)
    print(f"{depth:>6}: {', '.join(found) if found else 'none'}")

fig, axes = plt.subplots(2, 2, figsize=(11.5, 7.2), dpi=170, facecolor=SURFACE)
for col, (a, b) in enumerate([(4, 10), (10, 20)]):
    for row, (key, name) in enumerate([("s21_db", "S21 (dB)"), ("s11_db", "S11 (dB)")]):
        ax = axes[row][col]
        ax.set_facecolor(SURFACE)
        if col == 0:
            ax.axvspan(5, 9, color="#eef3fb", zorder=0)
        for depth in sorted(data, key=float):
            pts = [r for r in data[depth] if a <= r["freq_ghz"] <= b]
            color, ls, lw = ("#6d6c68", "--", 1.6) if depth == "0" else (RAMP.get(depth, "#2a78d6"), "-", 1.5)
            ax.plot([r["freq_ghz"] for r in pts], [r[key] for r in pts], color=color, ls=ls, lw=lw, label=("flat floor" if depth == "0" else f"{depth} mm recess"))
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
            ax.set_title(f"{a}-{b} GHz" + ("  (your band 5-9 GHz shaded)" if col == 0 else ""), color=INK2, fontsize=9.5, loc="left", fontweight="bold")
axes[0][0].legend(loc="lower left", fontsize=8, frameon=False, ncol=2, labelcolor=INK)
fig.suptitle("RO3003 with the chip, fine grid: recess depth under the chip", color=INK, fontsize=11.5, fontweight="bold", x=0.02, ha="left")
fig.tight_layout(rect=(0, 0.02, 1, 0.95))
fig.savefig(OUT, facecolor=SURFACE)
print("saved", OUT)

"""RO3003, fine grid, WITH the chip: flat floor (run 'flat') against a 0.5 mm square recess (run 'recess'): does the recess under the chip help?

    python .ai_agent/tools/analysis/recess_vs_flat_compare.py FLAT_RUN_ID RECESS_RUN_ID

Prints the band means (2-6 / 6-10 / 10-14 / 14-20 GHz and the whole 2-20 GHz), recess minus flat, the passivity check and a verdict by the rule the user set
(2026-11-02): IMPROVEMENT when the whole-band mean S21 is higher by >= 0.3 dB or the whole-band mean S11 lower by >= 1.0 dB, and the other is not worse by more than
those amounts; otherwise NO IMPROVEMENT. The user can overrule: the per-band numbers are printed too.
"""
import csv
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

RUNS = "D:/microwave-package/runs"
OUT = "D:/microwave-package/reports/figures/ro3003_chip_flat_vs_recess_2026-11-02.png"
BANDS = [(2, 6), (6, 10), (10, 14), (14, 20), (2, 20)]
SURFACE, INK, INK2, GRID, FLAT, RECESS = "#fcfcfb", "#0b0b0b", "#52514e", "#e6e5e1", "#2a78d6", "#eb6834"


def load(run):
    rows = []
    with open(f"{RUNS}/{run}/models/default/results.csv", encoding="utf-8") as handle:
        for r in csv.DictReader(handle):
            v = {k: float(r[k]) for k in ("freq_ghz", "s11_db", "s21_db", "s12_db", "s22_db")}
            lin = {k: 10 ** (v[k] / 20) for k in ("s11_db", "s21_db", "s12_db", "s22_db")}
            v["power"] = max(lin["s11_db"] ** 2 + lin["s21_db"] ** 2, lin["s12_db"] ** 2 + lin["s22_db"] ** 2)
            rows.append(v)
    return rows


def mean(rows, key, lo, hi):
    pts = [r[key] for r in rows if lo <= r["freq_ghz"] <= hi]
    return sum(pts) / len(pts)


flat, recess = load(sys.argv[1]), load(sys.argv[2])
print(f"points: flat {len(flat)}, recess {len(recess)}; non-passive: flat {sum(r['power'] > 1.02 for r in flat)}, recess {sum(r['power'] > 1.02 for r in recess)}")
print("band (GHz)     S11 flat / recess / diff        S21 flat / recess / diff")
diffs = {}
for lo, hi in BANDS:
    f11, r11, f21, r21 = mean(flat, "s11_db", lo, hi), mean(recess, "s11_db", lo, hi), mean(flat, "s21_db", lo, hi), mean(recess, "s21_db", lo, hi)
    diffs[(lo, hi)] = (r11 - f11, r21 - f21)
    print(f"{lo:2d}-{hi:2d}    {f11:8.2f} {r11:8.2f} {r11 - f11:+6.2f}       {f21:8.2f} {r21:8.2f} {r21 - f21:+6.2f}")
d11, d21 = diffs[(2, 20)]
better = d21 >= 0.3 or d11 <= -1.0
ok_other = (d21 >= -0.3) and (d11 <= 1.0)
print(f"whole band: S11 {d11:+.2f} dB (negative = better), S21 {d21:+.2f} dB (positive = better) -> {'IMPROVEMENT' if better and ok_other else 'NO IMPROVEMENT by the rule'}")

fig, axes = plt.subplots(2, 2, figsize=(11, 7), dpi=170, facecolor=SURFACE)
for col, (a, b) in enumerate([(2, 10), (10, 20)]):
    for row, (key, name) in enumerate([("s21_db", "S21 (dB)"), ("s11_db", "S11 (dB)")]):
        ax = axes[row][col]
        ax.set_facecolor(SURFACE)
        for rows, color, lw in ((flat, FLAT, 2.4), (recess, RECESS, 1.4)):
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
fig.suptitle("RO3003 with the chip, fine grid: flat floor (blue) and 0.5 mm square recess (orange)", color=INK, fontsize=11.5, fontweight="bold", x=0.02, ha="left")
fig.tight_layout(rect=(0, 0.02, 1, 0.95))
fig.savefig(OUT, facecolor=SURFACE)
print("saved", OUT)

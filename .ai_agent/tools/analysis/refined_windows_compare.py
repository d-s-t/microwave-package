"""RO3003 with the chip, refined 6.6-7.2 GHz windows (4 MHz steps): flat floor, 0.2, 0.3, 0.4, 0.5 mm square recess.

    python .ai_agent/tools/analysis/refined_windows_compare.py
    python .ai_agent/tools/analysis/refined_windows_compare.py 0=PART_RUN 0.2=PART_RUN ...      # other parts, DEPTH=RUN_ID

The 0.05 GHz grid of the broad runs sees a 4-9 MHz wide resonance only by luck (2026-11-02: the flat-floor chip run showed a
one-point feature at 6.85 GHz, which the refined window turned out to be the edge of a -6.7 dB notch at 6.840 GHz). The parts
are the hidden refine parts of the five broad runs (N4-N8 in post_refines.py). For every part this prints each dip (frequency,
S21 at the dip, depth against the level beside it, width at half depth, Q, S11 and the unaccounted power) with notch_analysis's
fit, and saves the figure: the whole window on the left, the 6.82-6.94 GHz zoom on the right, S21 above S11.
"""
import os
import sys

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import notch_analysis as na  # noqa: E402

OUT = "D:/microwave-package/reports/figures/ro3003_refined_6p9_2026-11-02.png"
DEFAULT = {"0": "run_20261102_122404_fine1", "0.2": "run_20261102_144226_fine1", "0.3": "run_20261102_144657_fine1",
           "0.4": "run_20261102_145057_fine1", "0.5": "run_20261030_023845_fine2"}
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e6e5e1"
RAMP = {"0.2": "#9ec5f0", "0.3": "#5b9be3", "0.4": "#2a78d6", "0.5": "#10407e"}   # one hue, light to dark with the depth
# the dips to fit: the 6.90 GHz mode in every run, and the 6.84 GHz notch the flat floor alone has; each is found with the
# other one's frequencies left out, so the deepest dip that remains is the one asked for
LEAVE_OUT = {"6.90 GHz mode": (6.82, 6.87), "6.84 GHz notch": (6.88, 6.92)}

pairs = [a.split("=", 1) for a in sys.argv[1:]] or list(DEFAULT.items())
data = {}
for depth, run in pairs:
    try:
        data[depth] = na.read(run)
    except FileNotFoundError:
        print(f"depth {depth}: {run} has no results yet, skipped")
if len(data) < 2:
    raise SystemExit("need at least two parts with results")

for depth in sorted(data, key=float):
    rows = data[depth]
    print(f"{'flat floor' if depth == '0' else depth + ' mm recess'}:")
    for name, (lo, hi) in LEAVE_OUT.items():
        a = na.analyse({f: v for f, v in rows.items() if not lo <= f <= hi})
        if a["base_db"] - a["min_db"] < 0.5:
            print(f"    {name}: none (the deepest point is {a['base_db'] - a['min_db']:.1f} dB below its surroundings)")
            continue
        print(f"    {name}: {a['f0']:.4f} GHz, S21 {a['min_db']:.1f} dB (beside it {a['base_db']:.1f}, depth {a['base_db'] - a['min_db']:.1f} dB), "
              f"{a['width_mhz']:.1f} MHz wide, Q {a['q']:.0f}, S11 {a['s11_db']:.1f} dB, power not accounted for {a['absorbed']:.2f} (beside it {a['absorbed_base']:.2f})")

fig, axes = plt.subplots(2, 2, figsize=(11.5, 7.2), dpi=170, facecolor=SURFACE)
for col, (a, b) in enumerate([(6.6, 7.2), (6.82, 6.94)]):
    for row, (key, name) in enumerate([(1, "S21 (dB)"), (0, "S11 (dB)")]):
        ax = axes[row][col]
        ax.set_facecolor(SURFACE)
        for depth in sorted(data, key=float):
            fs = sorted(f for f in data[depth] if a - 1e-9 <= f <= b + 1e-9)
            color, ls, lw = ("#6d6c68", "--", 1.6) if depth == "0" else (RAMP.get(depth, "#2a78d6"), "-", 1.5)
            ax.plot(fs, [data[depth][f][key] for f in fs], color=color, ls=ls, lw=lw, marker="o" if col else None, ms=2.8,
                    label=("flat floor" if depth == "0" else f"{depth} mm recess"))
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
            ax.set_title("6.6-7.2 GHz, 4 MHz steps" if col == 0 else "zoom 6.82-6.94 GHz", color=INK2, fontsize=9.5, loc="left", fontweight="bold")
axes[0][1].annotate("flat floor: 6.84 GHz notch", xy=(6.840, -6.7), xytext=(6.865, -5.2), color=INK, fontsize=8,
                    arrowprops=dict(arrowstyle="-", color=INK2, lw=0.8))
axes[0][1].annotate("6.90 GHz mode, every depth", xy=(6.900, -1.4), xytext=(6.907, -3.2), color=INK, fontsize=8,
                    arrowprops=dict(arrowstyle="-", color=INK2, lw=0.8))
axes[0][0].legend(loc="lower right", fontsize=8, frameon=False, ncol=2, labelcolor=INK)
fig.suptitle("RO3003 with the chip: the 6.8-6.9 GHz resonances on the refined windows", color=INK, fontsize=11.5, fontweight="bold", x=0.02, ha="left")
fig.tight_layout(rect=(0, 0.02, 1, 0.95))
fig.savefig(OUT, facecolor=SURFACE)
print("saved", OUT)

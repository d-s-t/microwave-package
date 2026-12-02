import sys, matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
sys.path.insert(0, "D:/microwave-package")
from microwave_package.design import equations as eq
from microwave_package.hfss.line import section as sec
import json
content = open("D:/microwave-package/base_parts/default.txt", encoding="utf-8-sig").read()
vals = {k: v for k, v in (getattr(eq, "parse_values", None) or (lambda c: {}))(content).items()} if hasattr(eq, "parse_values") else {}
def make(depth, gap=0.12):
    v = dict(vals); v["pedestal_depth"] = depth
    return sec.from_parameters(sec.CHIP, v, "silicon", 11.9, 2.0, 1.5, gap)
colors = {"substrate": "#9ecae1", "copper": "#d98c2b", "lid": "#7a8794"}
fig, axes = plt.subplots(1, 2, figsize=(13, 6), gridspec_kw={"width_ratios": [1, 1.6]})
for ax, depth, zoom in ((axes[0], 2.0, False), (axes[1], 2.0, True)):
    s = make(depth)
    lo, hi = s.region()
    ax.add_patch(Rectangle((-s.half_width, 0), 2 * s.half_width, s.top, fc="#f4f4f4", ec="k", lw=1))
    ax.text(0, s.air_below / 2, f"air slab {depth:g} mm (pedestal depth)\n-> box floor (PEC) below", ha="center", va="center", fontsize=9)
    for p in s.parts():
        c = colors["substrate"] if "substrate" in p.name else colors["copper"] if "copper" in p.name else colors["lid"]
        h = p.hi[1] - p.lo[1]
        if "copper" in p.name and zoom: h *= 20
        ax.add_patch(Rectangle((p.lo[2], p.lo[1]), p.hi[2] - p.lo[2], h, fc=c, ec="k", lw=0.6))
    ax.set_aspect("auto")
    if zoom:
        ax.set_xlim(-0.6, 0.6); ax.set_ylim(s.substrate_bottom - 0.05, s.copper_top + 0.15)
        ax.set_title("Zoom on the line (copper drawn 20x thicker; it is 0.2 µm)", fontsize=10)
        ax.annotate(f"gap {s.gap*1000:.0f} µm", (s.trace_width/2 + s.gap/2, s.copper_top), xytext=(0.3, s.copper_top + 0.1), arrowprops=dict(arrowstyle="->"))
        ax.annotate(f"trace {s.trace_width*1000:.0f} µm", (0, s.copper_top), xytext=(-0.5, s.copper_top + 0.1), arrowprops=dict(arrowstyle="->"))
        ax.text(0, s.substrate_bottom + s.substrate_height/2, f"silicon {s.substrate_height*1000:.0f} µm", ha="center", va="center", fontsize=9)
    else:
        ax.set_xlim(-s.half_width - .1, s.half_width + .1); ax.set_ylim(-0.1, s.top + .1)
        ax.set_title("Whole section (depth 2 mm)", fontsize=10)
    ax.set_xlabel("z across the line (mm)"); ax.set_ylabel("y (mm)")
fig.suptitle("Gap check model: uniform across z under the die, so square and circle pedestals are the same here", fontsize=11); fig.tight_layout(); fig.savefig("D:/microwave-package/.ai_agent/local/chip_gap_study/model_section.png", dpi=140)
print(vals.get("pedestal_depth"), len(vals))

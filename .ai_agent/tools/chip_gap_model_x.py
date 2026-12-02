import sys, matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle
sys.path.insert(0, "D:/microwave-package")
from microwave_package.hfss.line import section as sec
s = sec.from_parameters(sec.CHIP, {"pedestal_depth": 2.0}, "silicon", 11.9, 2.0, 1.5, 0.12)
L = s.length
fig, ax = plt.subplots(figsize=(11, 5))
ax.add_patch(Rectangle((0, 0), L, s.top, fc="#f4f4f4", ec="k"))
ax.add_patch(Rectangle((0, s.substrate_bottom), L, s.substrate_height, fc="#9ecae1", ec="k", lw=.6))
y1 = s.copper_top
ax.add_patch(Rectangle((0, s.substrate_top), L, 0.03, fc="#d98c2b", ec="k", lw=.6))   # trace (drawn thick)
ax.add_patch(Rectangle((0, y1), L, s.route_clearence, fc="#f4f4f4", ec="k", lw=.6))  # relief channel (air)
ax.add_patch(Rectangle((0, y1 + s.route_clearence), L, s.top - y1 - s.route_clearence, fc="#7a8794", ec="k", lw=.6))
ax.text(L/2, s.air_below/2, "air slab 2 mm, same along x", ha="center", va="center")
ax.text(L/2, s.substrate_bottom + s.substrate_height/2, "silicon 381 µm", ha="center", va="center", fontsize=9)
ax.text(L/2, s.top - 0.7, "lid (relief channel over the trace)", ha="center", va="center", color="w", fontsize=9)
ax.annotate("signal trace (cut at z=0)", (L*0.75, s.substrate_top + .015), xytext=(L*0.75, s.substrate_top + .6), arrowprops=dict(arrowstyle="->"), ha="center")
for x, t in ((0, "port 1\n(whole end face,\n50 Ω)"), (L, "port 2\n(whole end face,\n50 Ω)")):
    ax.plot([x, x], [0, s.top], color="#c62828", lw=3)
    ax.text(x + (0.04 if x == 0 else -0.04), 0.35, t, color="#c62828", ha="left" if x == 0 else "right", fontsize=9)
ax.annotate("", (0, -0.2), (L, -0.2), arrowprops=dict(arrowstyle="<->")); ax.text(L/2, -0.35, "2 mm line length (x)", ha="center")
ax.set_xlim(-0.1, L + 0.1); ax.set_ylim(-0.5, s.top + 0.1); ax.set_xlabel("x along the line (mm)"); ax.set_ylabel("y (mm)")
ax.set_title("Longitudinal section at z = 0: nothing changes along x (a straight uniform line)")
fig.tight_layout(); fig.savefig("D:/microwave-package/.ai_agent/local/chip_gap_study/model_section_x.png", dpi=140)

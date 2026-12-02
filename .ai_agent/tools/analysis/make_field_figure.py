"""Side-by-side |E| maps in the middle of the board, zoomed on the die: the flat floor's die mode and the 0.508 mm board at 9.05 GHz.

usage: python make_field_figure.py OUT.png PLANE [run_id|label ...]   (run folders under D:/microwave-package/runs; PLANE e.g. substrate_mid_E)
Each panel is normalised to its own peak inside the zoom window; the peak is printed in the panel title.
"""
import sys

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import colormaps

sys.path.insert(0, r"D:\microwave-package")
from microwave_package.workflow import field_images as FI  # noqa: E402

RUNS = r"D:\microwave-package\runs"
HALF = 6.5          # mm, half-width of the zoom window around the die
DIE = 6.3           # mm, die side in the model


def load_plane(run_id, plane):
    grid = FI.read_fld(f"{RUNS}/{run_id}/models/default/fields/{plane}.fld")
    data, across, up, _extent = FI._picture(grid)          # data[up_index, across_index]
    xs, zs = grid.axes[across], grid.axes[up]
    return xs, zs, data


def crop(xs, zs, data, half=HALF):
    ix = np.where(np.abs(xs) <= half)[0]
    iz = np.where(np.abs(zs) <= half)[0]
    return xs[ix], zs[iz], data[np.ix_(iz, ix)]


def draw(panels, out, plane, cols=None):
    cols = cols or len(panels)
    rows = -(-len(panels) // cols)
    fig, axes = plt.subplots(rows, cols, figsize=(4.6 * cols, 4.5 * rows), constrained_layout=True)
    axes = np.atleast_1d(axes).ravel()
    cmap = colormaps["viridis"].with_extremes(bad="#bdbdbd")
    for ax, (title, run_id) in zip(axes, panels):
        xs, zs, data = load_plane(run_id, plane)
        xs, zs, data = crop(xs, zs, data)
        peak = float(np.nanmax(data))
        ext = [xs[0], xs[-1], zs[0], zs[-1]]
        im = ax.imshow(np.ma.masked_invalid(data) / peak, origin="lower", extent=ext, cmap=cmap, vmin=0, vmax=1, aspect="equal", interpolation="bilinear")
        ax.add_patch(plt.Rectangle((-DIE / 2, -DIE / 2), DIE, DIE, fill=False, ec="white", lw=1.2, ls="--"))
        X, Z = np.meshgrid(xs, zs)
        inside = (np.abs(X) <= DIE / 2) & (np.abs(Z) <= DIE / 2) & ~np.isnan(data)
        frac = float(data[inside].mean()) / peak            # mean |E| over the die square, as a fraction of the peak in the window
        ax.set_title(f"{title}\npeak {peak:.3g} V/m; die mean {frac:.2f} of peak", fontsize=9)
        ax.set_xlabel("x along the line (mm)", fontsize=9)
        ax.set_ylabel("z across the line (mm)", fontsize=9)
        ax.tick_params(labelsize=8)
        cb = fig.colorbar(im, ax=ax, shrink=0.8)
        cb.set_label("|E| / peak", fontsize=9)
        cb.ax.tick_params(labelsize=8)
    fig.savefig(out, dpi=200, facecolor="white")
    print("wrote", out)


if __name__ == "__main__":
    out, plane = sys.argv[1], sys.argv[2]
    cols = None
    panels = []
    for arg in sys.argv[3:]:
        if arg.startswith('--cols='):
            cols = int(arg.split('=')[1])
            continue
        label, run_id = arg.split("=", 1)
        panels.append((label, run_id))
    draw(panels, out, plane, cols)

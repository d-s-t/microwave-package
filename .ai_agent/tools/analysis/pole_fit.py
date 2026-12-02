"""The 6.8-6.9 GHz resonances as poles of the driven S-parameters: frequency, width, coupling to the ports, internal loss, true notch depth.

    python .ai_agent/tools/analysis/pole_fit.py                              # the refined windows below
    python .ai_agent/tools/analysis/pole_fit.py NAME=run_id@lo:hi ...        # other runs (models/default/results.csv), band in GHz around ONE resonance

One resonance coupled to two ports gives, in every S-parameter, the same pole on top of a smooth background (temporal coupled-mode theory):
    S_ij(f) = bg_ij(f) + r_ij / (x - xp),   x = f - f_c in MHz,   xp = x0 - i G / 2,   |r_ij| = sqrt(G_i G_j)
with G the full width at half maximum of the mode's response (loaded Q = f0 / G) and G_i the rate at which the mode leaks into port i, so
G_int = G - G_1 - G_2 is what the board and the box lose inside (internal Q = f0 / G_int). The background is a quadratic in x, the pole is searched on a grid
and polished (x0 and G are the only non-linear unknowns), S11, S21 and S22 are fitted with the same pole, and the fit is judged by its rms residual and by
sqrt(|r11| |r22|) = |r21| (a single mode that couples to both ports). The notch depth is read from the fitted model on a 0.01 MHz grid, not from the samples:
a mode a few MHz wide is hit by a 4 MHz grid only by luck, and the sampled minimum is usually shallower than the true one.

HFSS writes the phase for exp(+j w t): a decaying mode has its pole in the upper half plane. The model puts it in the lower half plane, so the samples are
conjugated here. (The first version of this fit did not, found no pole in any run, and looked like data the model could not describe.)

Checked on 2026-11-02: the 0.5 MHz window of the TMM bare flat-floor run and its 2 MHz window (another run of the same board) give the same pole to 0.1 MHz
(6.8977 GHz, G 4.8 MHz); the fits use only every second sample with the same result.
"""
import csv
import math
import sys

import numpy as np
from scipy.optimize import minimize

RUNS = "D:/microwave-package/runs"
DEFAULT = [
    ("TMM bare, flat floor, 0.5 MHz step", "run_20261025_141347_fine1@6.89:6.91"),
    ("TMM bare, 2 MHz step", "run_20261025_142208_fine1@6.865:6.935"),
    ("TMM chip, 4 MHz step", "run_20261026_121722_fine2@6.865:6.935"),
    ("RO3003 bare, 4 MHz step", "run_20261025_143807_fine1@6.865:6.935"),
    ("RO3003 chip, flat floor", "run_20261102_122404_fine1@6.865:6.935"),
    ("RO3003 chip, 0.2 mm recess", "run_20261102_144226_fine1@6.865:6.935"),
    ("RO3003 chip, 0.3 mm recess", "run_20261102_144657_fine1@6.865:6.935"),
    ("RO3003 chip, 0.4 mm recess", "run_20261102_145057_fine1@6.865:6.935"),
    ("RO3003 chip, 0.5 mm recess", "run_20261030_023845_fine2@6.865:6.935"),
    ("RO3003 chip, flat floor: the 6.84 GHz notch", "run_20261102_122404_fine1@6.795:6.885"),
]


def read(run, lo, hi):
    f, data = [], {"s11": [], "s21": [], "s22": []}
    with open(f"{RUNS}/{run}/models/default/results.csv", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            ghz = float(row["freq_ghz"])
            if lo - 1e-9 <= ghz <= hi + 1e-9:
                f.append(ghz)
                for key in data:
                    data[key].append(10 ** (float(row[key + "_db"]) / 20) * np.exp(-1j * math.radians(float(row[key + "_deg"]))))
    return np.array(f), {k: np.array(v) for k, v in data.items()}


def solve(x0, gamma, x, y, deg=2):
    """Residual and coefficients of y = polynomial + r / (x - xp) for a pole at x0 - i gamma / 2."""
    basis = np.column_stack([x ** k for k in range(deg + 1)] + [1.0 / (x - (x0 - 0.5j * gamma))]).astype(complex)
    coef, *_ = np.linalg.lstsq(basis, y, rcond=None)
    return float(np.sum(np.abs(basis @ coef - y) ** 2)), coef


def find_pole(x, y):
    best = None
    for x0 in np.arange(float(x.min()), float(x.max()) + 0.01, 0.25):
        for gamma in (0.3, 0.5, 0.8, 1.2, 1.8, 2.5, 4.0, 6.0, 9.0, 14.0):
            val = solve(x0, gamma, x, y)[0]
            if best is None or val < best[0]:
                best = (val, x0, gamma)
    res = minimize(lambda p: solve(p[0], abs(p[1]), x, y)[0], [best[1], best[2]], method="Nelder-Mead",
                   options={"xatol": 1e-5, "fatol": 1e-20, "maxiter": 6000})
    return float(res.x[0]), abs(float(res.x[1]))


def analyse(f, data):
    fc = float(f[int(np.argmin(np.abs(data["s21"])))])
    x = (f - fc) * 1000.0
    x0, gamma = find_pole(x, data["s21"])
    rms, coef21 = solve(x0, gamma, x, data["s21"])
    r11, r22, r21 = (abs(solve(x0, gamma, x, data[k])[1][-1]) for k in ("s11", "s22", "s21"))
    f0 = fc + x0 / 1000.0
    ext = r11 + r22
    # the true notch: the fitted S21 and its own background on a fine grid around the pole
    grid = np.arange(x0 - 15.0, x0 + 15.0, 0.01)
    bg = sum(coef21[k] * grid ** k for k in range(3))
    model = bg + coef21[-1] / (grid - (x0 - 0.5j * gamma))
    rel = 20 * np.log10(np.abs(model) / np.abs(bg))
    low = grid[rel < -0.5]
    return {"f0": f0, "gamma": gamma, "q": f0 * 1000 / gamma, "rms": rms, "g1": r11, "g2": r22, "g_ext": ext, "g_int": gamma - ext,
            "q_int": f0 * 1000 / (gamma - ext) if gamma - ext > 1e-6 else float("inf"), "consistency": math.sqrt(r11 * r22) / r21 if r21 else float("nan"),
            "min_db": float(20 * np.log10(np.abs(model).min())), "depth_db": float(rel.min()),
            "wide_mhz": float(low.max() - low.min()) if len(low) else 0.0, "sampled_db": float(20 * np.log10(np.abs(data["s21"]).min())), "n": len(f)}


def model_db(f, data, points=1500):
    """The fitted S21 (dB) on a fine grid over the window of f, and the pole's frequency in GHz: for drawing the fit over the solved points."""
    fc = float(f[int(np.argmin(np.abs(data["s21"])))])
    x = (f - fc) * 1000.0
    x0, gamma = find_pole(x, data["s21"])
    coef = solve(x0, gamma, x, data["s21"])[1]
    grid = np.linspace(float(x.min()), float(x.max()), points)
    model = sum(coef[k] * grid ** k for k in range(3)) + coef[-1] / (grid - (x0 - 0.5j * gamma))
    return fc + grid / 1000.0, 20 * np.log10(np.abs(model)), fc + x0 / 1000.0


def main(args):
    pairs = [(a.split("=")[0], a.split("=", 1)[1]) for a in args if "=" in a] or DEFAULT
    for name, spec in pairs:
        run, _, band = spec.partition("@")
        lo, hi = (float(v) for v in band.split(":"))
        f, data = read(run, lo, hi)
        a = analyse(f, data)
        step = 1000 * float(np.median(np.diff(f)))
        print(f"{name} ({a['n']} points, {step:.1f} MHz step):\n"
              f"    pole {a['f0']:.4f} GHz, width {a['gamma']:.2f} MHz, loaded Q {a['q']:.0f}; leaks into the ports at {a['g1']:.2f} + {a['g2']:.2f} MHz, "
              f"internal width {a['g_int']:.2f} MHz (Q {a['q_int']:.0f}); fit rms {a['rms']:.1e}, coupling check {a['consistency']:.2f}\n"
              f"    S21 notch from the fit: {a['depth_db']:.1f} dB below its background (bottom {a['min_db']:.1f} dB), more than 0.5 dB down over {a['wide_mhz']:.1f} MHz; "
              f"lowest sample {a['sampled_db']:.1f} dB")


if __name__ == "__main__":
    main(sys.argv[1:])

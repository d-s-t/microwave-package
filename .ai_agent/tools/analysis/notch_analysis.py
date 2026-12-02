"""The narrow S21 notch near 6.9 GHz of the TMM board: where it is, how deep, how wide, and what the chip and the substrate do to it.

    python .ai_agent/tools/analysis/notch_analysis.py                      # N1-N3 below
    python .ai_agent/tools/analysis/notch_analysis.py NAME=run_id[@lo:hi] ...   # any other runs; @lo:hi limits the search to that band (GHz)
    python .ai_agent/tools/analysis/notch_analysis.py --selftest

Reads runs/<id>/models/default/results.csv (freq_ghz, s11_db, s21_db, s22_db, s12_db). For the deepest dip of S21 in
the run it prints the frequency (parabola through the three lowest points, in dB), the depth against the median level
2-10 samples-widths away, the full width at half depth of |S21|^2 (linear interpolation) and Q = f0 / width, S11 and the
unaccounted power 1 - max(|S11|^2+|S21|^2, |S12|^2+|S22|^2) at the dip against the level beside it.
Reading: the same f0 on another substrate means the mode lives in the air cavity (box mode, 7.18 GHz in the 10-09 runs);
a different f0 means the substrate or the via lattice carries it. A shift with the chip in place says the chip sits in its field.
"""
import csv
import math
import sys

RUNS = "D:/microwave-package/runs"
DEFAULT = [
    ("N1 C1  TMM, recess, bare", "run_20261025_142208_fine1"),
    ("N2 C2  TMM, recess, chip", "run_20261026_121722_fine2"),
    ("N3 M2  RO3003, flat, bare", "run_20261025_143807_fine1"),
]


def read(run):
    rows = {}
    with open(f"{RUNS}/{run}/models/default/results.csv", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            rows[round(float(row["freq_ghz"]), 5)] = tuple(float(row[k]) for k in ("s11_db", "s21_db", "s12_db", "s22_db"))
    return rows


def power(db):
    return 10 ** (db / 10)


def median(values):
    values = sorted(values)
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else 0.5 * (values[mid - 1] + values[mid])


def crossing(fs, ys, i, j, level):
    """Where the segment between samples i and j (ys[i] < level <= ys[j] or the reverse) meets level."""
    return fs[i] + (level - ys[i]) * (fs[j] - fs[i]) / (ys[j] - ys[i])


def analyse(rows, lo=None, hi=None):
    fs = sorted(f for f in rows if (lo is None or f >= lo) and (hi is None or f <= hi))
    s21 = [power(rows[f][1]) for f in fs]
    absorbed = [1 - max(power(rows[f][0]) + power(rows[f][1]), power(rows[f][2]) + power(rows[f][3])) for f in fs]
    k = min(range(1, len(fs) - 1), key=lambda n: s21[n])          # the deepest dip, not on the window's edge
    # parabola through the three lowest samples (in dB) for the centre
    y0, y1, y2 = (10 * math.log10(s21[n]) for n in (k - 1, k, k + 1))
    curve = y0 - 2 * y1 + y2
    f0 = fs[k] + (0.5 * (y0 - y2) / curve * (fs[k + 1] - fs[k - 1]) / 2 if curve > 1e-12 else 0.0)
    step = (fs[-1] - fs[0]) / (len(fs) - 1)
    # the level beside the dip: the median of the samples 20-100 MHz away
    side = [n for n, f in enumerate(fs) if 0.02 <= abs(f - fs[k]) <= 0.1]
    base = median([s21[n] for n in side]) if len(side) >= 4 else float("nan")
    half = 0.5 * (base + s21[k])
    left = next((n for n in range(k, 0, -1) if s21[n - 1] >= half), None)
    right = next((n for n in range(k, len(fs) - 1) if s21[n + 1] >= half), None)
    width = (crossing(fs, s21, right, right + 1, half) - crossing(fs, s21, left, left - 1, half)) if left and right is not None else float("nan")
    absorbed_base = median([absorbed[n] for n in side]) if len(side) >= 4 else float("nan")
    return {"f0": f0, "min_db": 10 * math.log10(s21[k]), "base_db": 10 * math.log10(base) if base == base and base > 0 else float("nan"),
            "width_mhz": width * 1000, "q": f0 / width if width == width and width > 0 else float("nan"),
            "s11_db": rows[fs[k]][0], "absorbed": absorbed[k], "absorbed_base": absorbed_base, "step_mhz": step * 1000,
            "span": (fs[0], fs[-1]), "points": len(fs)}


def show(name, rows, lo=None, hi=None):
    a = analyse(rows, lo, hi)
    print(f"{name}: {a['points']} points {a['span'][0]:g}-{a['span'][1]:g} GHz (step {a['step_mhz']:.1f} MHz)")
    print(f"    dip at {a['f0']:.4f} GHz, S21 {a['min_db']:.1f} dB (level beside it {a['base_db']:.1f} dB, depth {a['base_db'] - a['min_db']:.1f} dB), "
          f"width at half depth {a['width_mhz']:.1f} MHz, Q {a['q']:.0f}, S11 there {a['s11_db']:.1f} dB, "
          f"power not accounted for {a['absorbed']:.2f} (beside it {a['absorbed_base']:.2f})")
    return a


def selftest():
    f0, gamma, base, floor = 6.9013, 0.0100, 0.5, 0.001
    rows = {}
    for n in range(101):
        f = round(6.8 + n * 0.002, 5)
        s21 = base - (base - floor) / (1 + ((f - f0) / (gamma / 2)) ** 2)
        rows[f] = (-3.0, 10 * math.log10(s21), -3.0, -3.0)
    a = analyse(rows)
    ok = abs(a["f0"] - f0) < 0.0005 and abs(a["width_mhz"] - gamma * 1000) < 0.06 * gamma * 1000 and abs(a["base_db"] - 10 * math.log10(base)) < 0.2
    print("selftest:", "ok" if ok else "FAILED", f"f0 {a['f0']:.4f} (true {f0}), width {a['width_mhz']:.2f} MHz (true {gamma * 1000:g}), base {a['base_db']:.2f} dB")
    return 0 if ok else 1


def main(args):
    if "--selftest" in args:
        raise SystemExit(selftest())
    pairs = [(a.split("=")[0], a.split("=")[1]) for a in args if "=" in a] or DEFAULT
    found = {}
    for name, run in pairs:
        run, _, band = run.partition("@")
        lo, hi = (float(x) for x in band.split(":")) if band else (None, None)
        try:
            found[name] = show(name, read(run), lo, hi)
        except FileNotFoundError:
            print(f"{name}: no results yet ({run})")
    names = list(found)
    for other in names[1:]:
        print(f"{other.split()[0]} minus {names[0].split()[0]}: dip frequency {1000 * (found[other]['f0'] - found[names[0]]['f0']):+.1f} MHz, "
              f"depth {(found[other]['base_db'] - found[other]['min_db']) - (found[names[0]]['base_db'] - found[names[0]]['min_db']):+.1f} dB, "
              f"width {found[other]['width_mhz'] - found[names[0]]['width_mhz']:+.1f} MHz")


if __name__ == "__main__":
    main(sys.argv[1:])

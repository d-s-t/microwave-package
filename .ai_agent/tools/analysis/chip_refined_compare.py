"""Chip pairs with the refined windows merged in: C2 (+ its refine part) against C1, C3 (+ its parts) against C0.

    python .ai_agent/tools/analysis/chip_refined_compare.py [--selftest]

Reads runs/<id>/models/default/results.csv (freq_ghz, s11_db, s21_db, s22_db, s12_db, ...). The parent is the
broad 0.05 GHz sweep; a part (the web app's 'refine a frequency range', a hidden run) holds only narrow
windows at finer steps. Merge: a part's value replaces the parent's wherever the part has the same frequency
(its step divides 0.05), so everything is compared on the parent's grid; the part's extra dense points are only
used to judge the refinement itself. A point is non-physical when max(|S11|^2+|S21|^2, |S12|^2+|S22|^2) > 1.02.
Prints how far the parent was from its parts at the shared frequencies and which stretches no part covers (the
parent alone decides those, so they stay suspect when the parent was wrong inside the windows).
--selftest merges each parent with itself: must reproduce chip_compare.py's C1-vs-C2 numbers.
"""
import csv
import os
import sys

RUNS = "D:/microwave-package/runs"
PAIRS = [
    ("C2", "run_20261026_121722", ["run_20261026_121722_fine1"], "C1", "run_20261025_142208"),
    ("C3", "run_20261026_122222", ["run_20261026_122222_fine1", "run_20261026_122222_fine2", "run_20261026_122222_fine3"], "C0", "run_20261025_141347"),
]
BANDS = [(2, 6), (6, 10), (10, 14), (14, 20)]
TOL = 1.02
WINDOW_GAP = 0.03   # GHz: a larger gap between two points of a part starts a new window


def read(run):
    path = f"{RUNS}/{run}/models/default/results.csv"
    rows = {}
    with open(path, encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            f = round(float(row["freq_ghz"]), 4)
            s11, s21 = 10 ** (float(row["s11_db"]) / 20), 10 ** (float(row["s21_db"]) / 20)
            s22, s12 = 10 ** (float(row["s22_db"]) / 20), 10 ** (float(row["s12_db"]) / 20)
            rows[f] = (float(row["s11_db"]), float(row["s21_db"]), max(s11 ** 2 + s21 ** 2, s12 ** 2 + s22 ** 2))
    return rows


def bands(series, freqs):
    out = []
    for lo, hi in BANDS:
        pts = [f for f in freqs if lo <= f < hi or (hi == 20 and f == 20)]
        out.append((sum(series[f][0] for f in pts) / len(pts), sum(series[f][1] for f in pts) / len(pts)) if pts else (None, None))
    return out


def fmt(values):
    return " / ".join("  n/a" if v is None else f"{v:6.2f}" for v in values)


def bad(series):
    return sorted(f for f, v in series.items() if v[2] > TOL)


def windows(freqs):
    """The (first, last) frequency of each window of a part."""
    out = []
    for f in sorted(freqs):
        if out and f - out[-1][1] <= WINDOW_GAP:
            out[-1][1] = f
        else:
            out.append([f, f])
    return [tuple(w) for w in out]


def uncovered(covered, lo=2.0, hi=20.0):
    """The stretches of lo..hi that no window of any part reaches."""
    out, edge = [], lo
    for a, b in sorted(covered):
        if a > edge + 1e-9:
            out.append((edge, a))
        edge = max(edge, b)
    if edge < hi - 1e-9:
        out.append((edge, hi))
    return [(a, b) for a, b in out if b - a > 0.05 + 1e-9]


def quantile(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(q * len(values)))]


def main(selftest=False):
    for chip, parent, parts, bare, bare_run in PAIRS:
        base = read(parent)
        print(f"\n=== {chip} (parent {parent}) vs {bare} ({bare_run})")
        extras = [(parent, base)] if selftest else [(p, read(p)) for p in parts if os.path.isfile(f"{RUNS}/{p}/models/default/results.csv")]
        if not extras:
            print("   no part has results yet:", ", ".join(parts))
            continue
        if not selftest and len(extras) < len(parts):
            print("   NOT YET IN:", ", ".join(p for p in parts if p not in dict(extras)))
        print(f"   parent: {len(base)} points, non-physical {len(bad(base))}")
        merged, covered = dict(base), []
        for name, extra in extras:
            merged.update({f: v for f, v in extra.items() if f in base})
            dense = [f for f in extra if f not in base]
            print(f"   {name[len(parent):] or 'self'}: {len(extra)} points ({len(dense)} off the parent's grid), non-physical {len(bad(extra))}"
                  + (f", first {min(bad(extra)):.3f}, last {max(bad(extra)):.3f} GHz" if bad(extra) else "")
                  + ("" if selftest else ", windows " + ", ".join(f"{a:g}-{b:g}" for a, b in windows(extra))))
            covered += windows(extra)
            shared = [f for f in extra if f in base]
            if shared and not selftest:
                d21 = [abs(extra[f][1] - base[f][1]) for f in shared]
                d11 = [abs(extra[f][0] - base[f][0]) for f in shared]
                print(f"      parent vs part at {len(shared)} shared frequencies: |dS21| median {quantile(d21, .5):.2f} / 90% {quantile(d21, .9):.2f} / max {max(d21):.2f} dB, "
                      f"{sum(1 for v in d21 if v > 3)} above 3 dB; |dS11| median {quantile(d11, .5):.2f} / 90% {quantile(d11, .9):.2f} / max {max(d11):.2f} dB")
        print(f"   merged on the parent's grid: non-physical {len(bad(merged))}"
              + (f" at {', '.join(f'{f:.2f}' for f in bad(merged)[:14])}{' ...' if len(bad(merged)) > 14 else ''}" if bad(merged) else ""))
        if not selftest:
            gaps = uncovered(covered)
            print("   parent alone decides: " + (", ".join(f"{a:g}-{b:g}" for a, b in gaps) + " GHz" if gaps else "nothing (every stretch is refined)"))
        ref = read(bare_run)
        ok = [f for f in sorted(merged) if f in ref and merged[f][2] <= TOL and ref[f][2] <= TOL]
        a, b = bands(ref, ok), bands(merged, ok)
        print(f"   jointly physical points: {len(ok)} of {len(merged)}")
        print(f"   S11 {bare}: {fmt([x[0] for x in a])}   {chip}: {fmt([x[0] for x in b])}")
        print(f"   S21 {bare}: {fmt([x[1] for x in a])}   {chip}: {fmt([x[1] for x in b])}")
        d11 = [None if x[0] is None else y[0] - x[0] for x, y in zip(a, b)]
        d21 = [None if x[1] is None else y[1] - x[1] for x, y in zip(a, b)]
        print(f"   {chip} minus {bare}: dS11 {fmt(d11)}   dS21 {fmt(d21)}  (dB; bands 2-6 / 6-10 / 10-14 / 14-20 GHz)")


if __name__ == "__main__":
    main("--selftest" in sys.argv)

"""Chip check: passivity and band means of C0-C6 and their bare references (reads each run's Setup_1_Sweep_1.s2p)."""
import math
import sys

RUNS = "D:/microwave-package/runs"
SET = {
    "C0": ("run_20261025_141347", "TMM bare flat (fine)"),
    "C1": ("run_20261025_142208", "TMM bare sq-recess (fine)"),
    "C2": ("run_20261026_121722", "TMM chip sq-recess (fine)"),
    "C3": ("run_20261026_122222", "TMM chip flat (fine)"),
    "C4": ("run_20261026_122623", "TMM chip=vacuum sq-recess (fine)"),
    "M2": ("run_20261025_143807", "RO3003 bare flat (quick)"),
    "M3": ("run_20261025_144208", "RO3003 bare sq-recess (quick)"),
    "C5": ("run_20261026_132451", "RO3003 chip sq-recess (quick)"),
    "M5": ("run_20261025_145007", "RO4003 bare flat (quick)"),
    "M6": ("run_20261025_145407", "RO4003 bare sq-recess (quick)"),
    "C6": ("run_20261026_132921", "RO4003 chip sq-recess (quick)"),
}
BANDS = [(2, 6), (6, 10), (10, 14), (14, 20)]
TOL = 1.02  # power sum above this is not physical (small numerical slack)


def load(run):
    rows = []
    for line in open(f"{RUNS}/{run}/models/default/Setup_1_Sweep_1.s2p"):
        line = line.strip()
        if not line or line[0] in "!#":
            continue
        v = [float(x) for x in line.split()]
        if len(v) != 9:
            raise SystemExit(f"{run}: unexpected line with {len(v)} numbers")
        rows.append(v)
    return rows


def parse(rows):
    out = {}
    for v in rows:
        f = round(v[0], 4)
        c = lambda m, a: complex(m * math.cos(math.radians(a)), m * math.sin(math.radians(a)))
        s11, s21, s12, s22 = c(v[1], v[2]), c(v[3], v[4]), c(v[5], v[6]), c(v[7], v[8])
        p1 = abs(s11) ** 2 + abs(s21) ** 2
        p2 = abs(s12) ** 2 + abs(s22) ** 2
        out[f] = (abs(s11), abs(s21), max(p1, p2))
    return out


def db(x):
    return 20 * math.log10(max(x, 1e-9))


def band_means(d, freqs):
    res = []
    for lo, hi in BANDS:
        pts = [f for f in freqs if lo <= f < hi or (hi == 20 and f == 20)]
        if not pts:
            res.append((None, None, 0))
            continue
        res.append((sum(db(d[f][0]) for f in pts) / len(pts), sum(db(d[f][1]) for f in pts) / len(pts), len(pts)))
    return res


def fmt(res, which):
    return " / ".join("  n/a" if r[which] is None else f"{r[which]:6.2f}" for r in res)


data = {k: parse(load(run)) for k, (run, _) in SET.items()}

print("== passivity (power sum |S11|^2+|S21|^2 or |S12|^2+|S22|^2; > %.2f counted) ==" % TOL)
for k, d in data.items():
    bad = [f for f, v in d.items() if v[2] > TOL]
    mx = max(v[2] for v in d.values())
    print(f"{k:3} {SET[k][1]:34} points {len(d):4}  non-passive {len(bad):4}  max sum {mx:7.2f}"
          + (f"  first bad {min(bad):.2f} GHz, last {max(bad):.2f}" if bad else ""))

print("\n== band means over all points (dB), bands 2-6 / 6-10 / 10-14 / 14-20 GHz ==")
print(f"{'':3} {'':34} {'S11':>34}   {'S21':>34}")
for k, d in data.items():
    r = band_means(d, sorted(d))
    print(f"{k:3} {SET[k][1]:34} {fmt(r, 0):>34}   {fmt(r, 1):>34}")


def pair(a, b):
    fa, fb = data[a], data[b]
    common = sorted(set(fa) & set(fb))
    ok = [f for f in common if fa[f][2] <= TOL and fb[f][2] <= TOL]
    ra, rb = band_means(fa, ok), band_means(fb, ok)
    print(f"\n{a} ({SET[a][1]}) vs {b} ({SET[b][1]}): {len(common)} common points, {len(ok)} jointly physical")
    print(f"   S11 {a}: {fmt(ra, 0)}   {b}: {fmt(rb, 0)}")
    print(f"   S21 {a}: {fmt(ra, 1)}   {b}: {fmt(rb, 1)}")
    dif11 = [rb[i][0] - ra[i][0] if ra[i][0] is not None else None for i in range(4)]
    dif21 = [rb[i][1] - ra[i][1] if ra[i][1] is not None else None for i in range(4)]
    print("   {} minus {}:  dS11 {}   dS21 {}   (dB)".format(
        b, a, " / ".join("n/a" if x is None else f"{x:+5.2f}" for x in dif11),
        " / ".join("n/a" if x is None else f"{x:+5.2f}" for x in dif21)))
    # largest pointwise change
    worst = max(ok, key=lambda f: abs(db(fb[f][1]) - db(fa[f][1])), default=None)
    if worst is not None:
        print(f"   largest |dS21| {abs(db(fb[worst][1]) - db(fa[worst][1])):.2f} dB at {worst:.2f} GHz")


print("\n== pairs, restricted to points that are physical in both runs ==")
for a, b in [("C0", "C3"), ("C1", "C2"), ("C1", "C4"), ("C4", "C2"), ("M3", "C5"), ("M6", "C6"), ("M2", "C5"), ("M5", "C6")]:
    pair(a, b)

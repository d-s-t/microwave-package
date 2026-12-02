"""The conductor loss of the box against the gap under the die, from two eigenmode runs of the same model (the idea of Fig. 2e of arXiv 1906.05425).

    python .ai_agent/tools/analysis/eigen_loss_compare.py LOSSY_RUN PEC_RUN [combo ...]

LOSSY_RUN has a box (walls, lid, screws) of a poor finite conductivity (box_conductivity, 1e6 S/m in E7a), PEC_RUN the same model with a perfect-E box (E7b); both with the
die's CPW left without wirebonds and the die made of sapphire (no loss of its own). For every combination (one pedestal depth, or shape and depth) the modes of the two runs
are matched by frequency (within 0.5 %), and for each pair 1/Q_box = 1/Q(lossy) - 1/Q(PEC): the loss that the lossy box adds to that mode. The box loss scales with the surface
resistance, 1/sqrt(sigma), so the value for cold copper (sigma 4.5e9 S/m, the paper) is 1/Q_box x sqrt(sigma_lossy / 4.5e9). Which mode is the chip's circuit is read off the
mode list (a mode that sits on the die, with a high Q in the PEC box) and from the field maps; the script lists them all, strongest box participation first.
"""
import csv
import math
import os
import sys

RUNS = "D:/microwave-package/runs"
SIGMA_COLD_COPPER = 4.5e9
SIGMA_LOSSY = 1e6


def modes(run, combo):
    path = f"{RUNS}/{run}/models/{combo}/results.csv"
    with open(path, encoding="utf-8") as handle:
        return sorted((float(r["freq_ghz"]), float(r["q"])) for r in csv.DictReader(handle))


def combos(run):
    base = f"{RUNS}/{run}/models"
    return sorted(d for d in os.listdir(base) if os.path.exists(f"{base}/{d}/results.csv"))


def main(args):
    lossy, pec = args[0], args[1]
    wanted = args[2:] or [c for c in combos(lossy) if c in combos(pec)]
    scale = math.sqrt(SIGMA_LOSSY / SIGMA_COLD_COPPER)
    for combo in wanted:
        a, b = modes(lossy, combo), modes(pec, combo)
        rows = []
        for fa, qa in a:
            fb, qb = min(b, key=lambda m: abs(m[0] - fa))
            if abs(fb - fa) / fa > 0.005:
                continue
            inv = 1 / qa - 1 / qb
            rows.append((fa, qa, fb, qb, inv, inv * scale))
        rows.sort(key=lambda r: -r[4])
        print(f"{combo}: {len(a)} modes (lossy box), {len(b)} (perfect-E box), {len(rows)} matched")
        print(f"   {'f GHz':>8} {'Q lossy':>9} {'Q PEC':>10} {'1/Q box':>10} {'cold Cu 1/Q':>12}")
        for fa, qa, fb, qb, inv, cold in rows:
            print(f"   {fa:8.4f} {qa:9.1f} {qb:10.1f} {inv:10.2e} {cold:12.2e}")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(sys.argv[1:])

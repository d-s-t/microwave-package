"""Launch-study table: one line per run in .ai_agent/tools/analysis/launch_runs.json that has a result.

    python .ai_agent/tools/launch_report.py

Band-mean S11 (dB), worst S11, near-launch |Gamma| and first time-domain peak, and the change against the
baseline of the same substrate. The gate for a baseline is the rule in launch_runs.json: near peak within
+-0.02 ns of the full run's, |Gamma| within 15 %, no far peak (a peak with |Gamma| > 0.1 near the far time).
"""
import glob
import json
import os
import re
import sys
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PLAN_PATH = os.path.join(HERE, "..", "reports", "launch_runs.json")
PLAN = json.load(open(PLAN_PATH, encoding="utf-8"))
RUNS = os.path.join(HERE, "..", "..", "runs")
BANDS = ("2-10", "10-17", "17-20")
SUBSTRATE = {"TMM": "TMM 10i", "RO3003": "RO3003", "RO4003": "RO4003"}


def sync():
    """--sync: take the run id of each launch run from the posting logs (launch_post*.out; the newest line of
    a name wins) and keep it only if the run folder exists (a deleted run is dropped)."""
    seen = {}
    for path in sorted(glob.glob(os.path.join(HERE, "launch_post*_20261029.out")), key=os.path.getmtime):
        raw = open(path, "rb").read()
        text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", errors="replace")
        for line in text.splitlines():  # PowerShell's *> redirect writes UTF-16
            match = re.match(r"(\w+) -> (run_\d+_\d+)", line.strip().lstrip("﻿"))
            if match:
                seen[match.group(1)] = match.group(2)
    for entry in PLAN["runs"]:
        run = seen.get(entry["name"], entry["run"])
        entry["run"] = run if run and os.path.isdir(os.path.join(RUNS, run)) else None
    with open(PLAN_PATH, "w", encoding="utf-8") as handle:
        json.dump(PLAN, handle, indent=2)
        handle.write("\n")
    print("synced:", {e["id"]: e["run"] for e in PLAN["runs"]})


def relabel(base="http://127.0.0.1:5000"):
    """--relabel: 'L4: launch study - TMM 10i, taper 0.5 mm' on every run that has an id."""
    for entry in PLAN["runs"]:
        if not entry["run"]:
            continue
        label = f"{entry['id']}: launch study - {SUBSTRATE[entry['substrate']]}, {entry['lever']}"[:80]
        data = urllib.parse.urlencode({"label": label}).encode()
        try:
            urllib.request.urlopen(urllib.request.Request(f"{base}/runs/{entry['run']}/label", data=data, method="POST"), timeout=30).close()
            print("labelled", entry["run"], "->", label)
        except Exception as exc:  # noqa: BLE001
            print("label failed", entry["run"], exc)


def summary(run):
    path = os.path.join(RUNS, run or "-", "models", "default", "launch_summary.json")
    if not (run and os.path.isfile(path)):
        return None
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def shares(run):
    """Share of the 2-20 GHz points with S11 at or below -10 dB and at or below -6 dB."""
    import csv
    path = os.path.join(RUNS, run, "models", "default", "results.csv")
    with open(path, encoding="utf-8") as handle:
        values = [float(row["s11_db"]) for row in csv.DictReader(handle)]
    return (100.0 * sum(v <= -10 for v in values) / len(values), 100.0 * sum(v <= -6 for v in values) / len(values))


def near_peak(data):
    peaks = data.get("tdr_peaks") or []
    return peaks[0] if peaks else {"t_ns": float("nan"), "gamma": float("nan")}


def gate(sub, data):
    t = PLAN["targets"][sub]
    peak = near_peak(data)
    dt = abs(peak["t_ns"] - t["near_t_ns"])
    dg = abs(peak["gamma"] - t["near_gamma"]) / t["near_gamma"]
    far = [p for p in data["tdr_peaks"] if abs(p["t_ns"] - t["far_t_ns"]) < 0.06 and p["gamma"] > 0.1]
    ok = dt <= 0.02 and dg <= 0.15 and not far
    return ok, f"near {peak['t_ns']:.4f} ns (target {t['near_t_ns']}), |G| {peak['gamma']:.3f} (target {t['near_gamma']}, {dg * 100:.0f} % off), far peak {'YES' if far else 'none'}"


def main():
    base = {}
    for entry in PLAN["runs"]:
        data = summary(entry["run"])
        if data and entry["lever"].startswith("baseline"):
            base[entry["substrate"]] = data
    print(f"{'id':4} {'run':20} {'lever':30} {'S11 2-10':>9} {'10-17':>7} {'17-20':>7} {'worst':>12} {'<=-10':>6} {'<=-6':>5} {'near |G|':>9} {'t ns':>7}   change vs baseline (dB; |G|)")
    for entry in PLAN["runs"]:
        data = summary(entry["run"])
        head = f"{entry['id']:4} {str(entry['run'] or '-')[4:]:20} {entry['lever']:30}"
        if data is None:
            print(head, "pending" if entry["run"] else "not created")
            continue
        means = [data["s11_mean_db"][b] for b in BANDS]
        peak = near_peak(data)
        s10, s6 = shares(entry["run"])
        line = (f"{head} {means[0]:9.2f} {means[1]:7.2f} {means[2]:7.2f} "
                f"{data['s11_max_db']:6.2f}@{data['s11_max_at_ghz']:<5.2f} {s10:5.0f}% {s6:4.0f}% {peak['gamma']:9.3f} {peak['t_ns']:7.4f}")
        ref = base.get(entry["substrate"])
        if ref and not entry["lever"].startswith("baseline"):
            diffs = [data["s11_mean_db"][b] - ref["s11_mean_db"][b] for b in BANDS]
            line += "   " + " / ".join(f"{d:+.2f}" for d in diffs) + f"; {peak['gamma'] - near_peak(ref)['gamma']:+.3f}"
        print(line)
    print("\nGate (baselines):")
    for entry in PLAN["runs"]:
        data = summary(entry["run"])
        if data and entry["lever"].startswith("baseline"):
            ok, text = gate(entry["substrate"], data)
            print(f"  {entry['id']} {entry['substrate']:7} {'PASS' if ok else 'FAIL'}  {text}")


if __name__ == "__main__":
    if "--sync" in sys.argv:
        sync()
    if "--relabel" in sys.argv:
        relabel()
    main()

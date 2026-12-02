"""Create runs in the live web app from a spec file, with EVERY form field explicit.

Why: the web form opens on the latest run's settings (carry-over), and an unticked
checkbox is simply absent from a POST. The 2026-10-22 chip compare was made from a form
that carried over "no wire bonds" and "finite-conductivity box", so the chip was not
connected to the board (S21 about -50 dB). Here nothing is inherited.

Usage:
    python queue_runs.py SPEC.json [--base http://127.0.0.1:5000] [--only NAME ...] [--dry-run] [--gap 15]

A run lists: name, label, preset (quick|converged), params {name: "value or a,b,c"},
substrate (mat_pcb), and optionally bare (true = no chip), screws, vents.
"""
import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

# Same as the converged reference run_20261020_150512 and the quick depth run
# run_20261021_141838 (their run_config.json analysis_settings).
BASE_SETTINGS = {
    "modes": 20, "min_freq_safety_factor": 0.1,
    "f_start_ghz": 2.0, "f_stop_ghz": 20.0, "sweep_points": 73,
    "coarse_sweep": "on", "fine_windows": "off", "fine_halfwidth_linewidths": 0.5,
    "fine_points_per_linewidth": 20.0, "fine_margin_percent": 1.0, "fine_q_fallback": 200.0,
    "fine_max_points": 2000, "fine_windows_manual": "", "adapt_at": "f_stop",
    "port_impedance_ohm": 50.0, "reference_plane": "connector", "which_line": "board",
    "section_length_mm": 3.0, "section_half_width_mm": 1.5, "line_gap_mm": 0.0,
    "line_f_start_ghz": 1.0, "line_f_stop_ghz": 26.0, "line_points": 53, "line_delta_s": 0.02,
    "line_z0_ohm": 50.0, "line_tolerance_ohm": 2.5, "line_port_ohm": 50.0, "line_modes": 1,
    "poll_seconds": 10.0, "box_conductivity": 100000000.0,
}
PRESETS = {  # microwave_package/solver_presets.py
    "quick": {"max_passes": 4, "min_passes": 1, "min_converged": 1, "max_delta_s": 0.05, "max_delta_f": 5.0},
    "converged": {"max_passes": 99, "min_passes": 3, "min_converged": 2, "max_delta_s": 0.02, "max_delta_f": 3.0},
}
MATERIALS = {
    "mat_box": "aluminum", "mat_pcb": "Rogers TMM 10i (tm)", "mat_chip": "silicon",
    "mat_vacuum": "vacuum", "mat_conductor_pcb": "copper", "mat_conductor_chip": "niobium",
    "mat_wirebond": "aluminum",
}
# Checkboxes that must be TICKED (present in the POST) for the reference runs.
TICKED = ["student_version", "use_altium", "perfect_e_box", "perfect_e_conductors", "include_wirebonds"]


def build_form(run):
    preset = PRESETS[run["preset"]]
    pairs = [("label", run["label"][:80]), ("solution_type", "DrivenModal"), ("aedt_version", "")]
    for key, value in {**BASE_SETTINGS, **preset, **run.get("settings", {})}.items():
        pairs.append((key, "" if value is None else str(value)))
    materials = {**MATERIALS, **({"mat_pcb": run["substrate"]} if run.get("substrate") else {}), **run.get("materials", {})}
    for key, value in materials.items():
        pairs.append((key, value))
    for key in TICKED:
        if key not in run.get("unticked", ()):       # 2026-11-08: a run may leave a box unticked (finite-conductivity box, no wirebonds)
            pairs.append((key, "on"))
    # NOT sent on purpose: run_both (no eigenmode pair), graphical.
    for name, spec in run.get("params", {}).items():
        pairs.append((f"range_{name}", str(spec)))
    if run.get("bare"):
        pairs.append(("no_chip", "1"))
    if run.get("screws", True):
        pairs.append(("screws_on", "1"))
    if run.get("vents", False):
        pairs.append(("vents_on", "1"))
    return pairs


def post_run(base, run):
    data = urllib.parse.urlencode(build_form(run)).encode()
    req = urllib.request.Request(base + "/runs/new", data=data, method="POST")
    with urllib.request.urlopen(req, timeout=120) as resp:  # follows the redirect
        final = resp.geturl()
    parsed = urllib.parse.urlparse(final)
    query = urllib.parse.parse_qs(parsed.query)
    if "error" in query:
        raise RuntimeError(query["error"][0])
    return parsed.path.rsplit("/", 1)[-1]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("spec")
    ap.add_argument("--base", default="http://127.0.0.1:5000")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--gap", type=float, default=15.0, help="seconds between creating runs")
    args = ap.parse_args(argv)
    spec = json.load(open(args.spec, encoding="utf-8"))
    runs = [r for r in spec["runs"] if not args.only or r["name"] in args.only]
    for i, run in enumerate(runs):
        if args.dry_run:
            print(run["name"], json.dumps(build_form(run)))
            continue
        try:
            run_id = post_run(args.base, run)
        except (urllib.error.URLError, RuntimeError) as exc:
            print(f"FAILED {run['name']}: {exc}")
            return 1
        print(f"{run['name']} -> {run_id}", flush=True)
        if i < len(runs) - 1:
            time.sleep(args.gap)
    return 0


if __name__ == "__main__":
    sys.exit(main())

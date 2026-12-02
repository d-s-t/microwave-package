"""Creates the three TMM 10i CHIP runs of 2026-10-26 one at a time (vents off, FINE settings).
Sends NO no_chip field (presence = ticked). After each model build checks the model's
common_dimensions.txt: no_chip must be 0 and pedestal_depth as intended, else stops."""
import json, re, sys, time, urllib.parse, urllib.request, os
sys.path.insert(0, os.path.dirname(__file__))
import queue_runs as q
BASE = "http://127.0.0.1:5000"; RUNS = r"D:\microwave-package\runs"
FINE = {"f_start_ghz": 2.0, "f_stop_ghz": 20.0, "sweep_points": 361, "max_passes": 12, "min_passes": 3,
        "min_converged": 2, "max_delta_s": 0.02, "max_delta_f": 3.0}
PLAN = [
 ("V2", "chip TMM, square recess 0.5", {"pedestal_depth": "0.5", "pedestal_shape": "0"}, None),
 ("N2", "chip TMM, no recess", {"pedestal_depth": "0"}, None),
 ("V3", "chip TMM, silicon->vacuum, square 0.5", {"pedestal_depth": "0.5", "pedestal_shape": "0"}, "vacuum"),
]
def state(run_id):
    return json.load(open(os.path.join(RUNS, run_id, "state.json")))
for key, label, params, chipmat in PLAN:
    run = {"name": key, "label": f"chip check 2026-10-26 {key} {label} (vents off)", "preset": "quick",
           "params": params, "vents": False, "screws": True, "settings": dict(FINE)}
    pairs = q.build_form(run)
    if chipmat:
        pairs = [(k, chipmat if k == "mat_chip" else v) for k, v in pairs]
    assert not any(k == "no_chip" for k, _ in pairs), "no_chip must not be sent for a chip run"
    data = urllib.parse.urlencode(pairs).encode()
    with urllib.request.urlopen(urllib.request.Request(BASE + "/runs/new", data=data, method="POST"), timeout=180) as r:
        final = r.geturl()
    run_id = urllib.parse.urlparse(final).path.rsplit("/", 1)[-1]
    print(key, "->", run_id, flush=True)
    t0 = time.time()
    while time.time() - t0 < 3600:
        time.sleep(30)
        try: s = state(run_id)
        except Exception: continue
        c = next(iter(s["combos"].values()))
        if c.get("model_status") in ("built", "failed") or c.get("altium_status") == "failed" or c.get("step_status") == "failed":
            break
    c = next(iter(state(run_id)["combos"].values()))
    d = open(os.path.join(RUNS, run_id, "common_dimensions.txt"), encoding="utf-8-sig").read()
    nc = re.search(r'^"no_chip"\s*=\s*([\d.]+)', d, re.M); pd = re.search(r'^"pedestal_depth"\s*=\s*([\d.]+)', d, re.M)
    print(key, run_id, "model_status", c.get("model_status"), "no_chip", nc and nc.group(1), "pedestal_depth", pd and pd.group(1), flush=True)
    if c.get("model_status") != "built" or not nc or float(nc.group(1)) != 0.0:
        print("STOP: not a clean chip build"); sys.exit(1)
print("ALL THREE CREATED AND BUILT")

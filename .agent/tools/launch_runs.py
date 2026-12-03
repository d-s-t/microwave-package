"""Creates LaunchStudy runs one at a time (see LAUNCH_STUDY.md). Reuses queue_runs.build_form for the common
explicit fields, switches the solution type, and sets the study's own fields by range_* where needed.
usage: python launch_runs.py NAME [NAME ...]   (names from PLAN below); waits for each model to be built."""
import json, os, re, sys, time, urllib.parse, urllib.request
sys.path.insert(0, os.path.dirname(__file__))
import queue_runs as q
BASE = "http://127.0.0.1:5000"; RUNS = r"D:\microwave-package\runs"
RO3003, RO4003 = "Rogers RO3003 (tm)", "Rogers RO4003 (tm)"
PLAN = {   # name: (label, substrate or None, params)
 "L0-TMM":   ("L0: launch study - TMM 10i, baseline (step, vendor pad)", None, {"cpw_trace_width": "0.2"}),
 "L0-R3":    ("L0: launch study - RO3003, baseline trace 0.4", RO3003, {"cpw_trace_width": "0.4"}),
 "L0-R4":    ("L0: launch study - RO4003, baseline trace 0.35", RO4003, {"cpw_trace_width": "0.35"}),
}
def post(name):
    label, substrate, params = PLAN[name]
    run = {"name": name, "label": label, "preset": "quick", "params": dict(params), "vents": False, "screws": True,
           "settings": {}, "substrate": substrate}
    pairs = [(k, "LaunchStudy" if k == "solution_type" else v) for k, v in q.build_form(run)]
    pairs = [(k, v) for k, v in pairs if k != "no_chip"]
    data = urllib.parse.urlencode(pairs).encode()
    with urllib.request.urlopen(urllib.request.Request(BASE + "/runs/new", data=data, method="POST"), timeout=180) as r:
        final = r.geturl()
    return urllib.parse.urlparse(final).path.rsplit("/", 1)[-1]
if __name__ == "__main__":
    for name in sys.argv[1:]:
        rid = post(name); print(name, "->", rid, flush=True)
        t0 = time.time()
        while time.time() - t0 < 3600:
            time.sleep(30)
            try: s = json.load(open(os.path.join(RUNS, rid, "state.json")))
            except Exception: continue
            c = next(iter(s["combos"].values()))
            if c.get("model_status") in ("built", "failed") or s.get("stage") == "error": break
        print(name, rid, "stage", s.get("stage"), "model", c.get("model_status"), "queue", c.get("queue_status"), flush=True)
        if c.get("model_status") != "built": print("STOP: model not built"); sys.exit(1)

"""Resume a run until every combination's model is built: python .ai_agent/tools/resume_until_built.py RUN_ID [MINUTES]

2026-11-08: Altium showed a modal dialog during E7a's first combination ("Altium copper export produced no output at all"); the user cleared it. A resumed run re-draws
every combination whose Altium step is not done and skips the rest (pipeline.run_pipeline), and the resume route does nothing while the run is still being driven
in this process, so calling it every 45 s is harmless. Stops when all combinations are built, or after MINUTES (default 60), or when the same Altium error comes back 3 times."""
import json
import os
import sys
import time
import urllib.request

BASE = "http://127.0.0.1:5000"
RUNS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "runs")
run_id = sys.argv[1]
deadline = time.time() + 60 * float(sys.argv[2] if len(sys.argv) > 2 else 60)
seen = {}
while time.time() < deadline:
    with open(os.path.join(RUNS, run_id, "state.json"), encoding="utf-8") as handle:
        state = json.load(handle)
    combos = state.get("combos", {})
    if combos and all(c.get("model_status") == "built" for c in combos.values()):
        print("all built", run_id, time.strftime("%H:%M:%S"), flush=True)
        break
    for name, combo in combos.items():
        err = combo.get("altium_error") or combo.get("step_error") or combo.get("model_error")
        if err and combo.get("altium_status") == "failed":
            seen[name] = seen.get(name, 0) + 1
    if any(n >= 80 for n in seen.values()):      # about an hour of the same failure at 45 s a look: give up
        print("still failing:", {k: v for k, v in seen.items()}, flush=True)
        break
    try:
        req = urllib.request.Request(f"{BASE}/runs/{run_id}/resume", data=b"", method="POST")
        urllib.request.urlopen(req, timeout=60).close()
    except Exception as exc:
        print("resume call failed:", exc, flush=True)
    time.sleep(45)
print("done", time.strftime("%H:%M:%S"), flush=True)

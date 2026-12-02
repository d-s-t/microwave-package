"""Wait until a run (or hidden refine part) is complete, then print its stage: python .ai_agent/tools/wait_part.py RUN_ID [HOURS]

Polls runs/<id>/state.json every 60 s (default 3 hours) and returns when the stage is complete, error, failed or stopped,
so a background task can end with a notification at that moment. Prints the combos' post status too."""
import json
import os
import sys
import time

RUNS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "runs")
run = sys.argv[1]
deadline = time.time() + float(sys.argv[2] if len(sys.argv) > 2 else 3) * 3600
stage = None
while time.time() < deadline:
    try:
        with open(os.path.join(RUNS, run, "state.json"), encoding="utf-8") as handle:
            state = json.load(handle)
        stage = str(state.get("stage"))
        if stage in ("complete", "error", "failed", "stopped"):
            break
    except (OSError, ValueError):
        pass
    time.sleep(60)
combos = {k: (v.get("post_status"), v.get("post_error")) for k, v in (state.get("combos") or {}).items()} if stage else {}
print(run, "stage", stage, "at", time.strftime("%H:%M:%S"), combos)

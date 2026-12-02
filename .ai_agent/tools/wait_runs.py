"""wait_runs.py RUN [RUN ...] [--hours H]: exit when every run (or part) has a terminal stage, or after H hours (default 4); prints the stages."""
import json
import sys
import time

RUNS = "D:/microwave-package/runs"
args = sys.argv[1:]
hours = 4.0
if "--hours" in args:
    i = args.index("--hours")
    hours = float(args[i + 1])
    del args[i:i + 2]
deadline = time.time() + hours * 3600


def stage(run):
    try:
        with open(f"{RUNS}/{run}/state.json", encoding="utf-8") as handle:
            return str(json.load(handle).get("stage"))
    except (OSError, ValueError):
        return "?"


while time.time() < deadline:
    stages = {r: stage(r) for r in args}
    if all(s in ("complete", "error", "stopped") for s in stages.values()):
        break
    time.sleep(90)
print(time.strftime("%H:%M"), {r[-24:]: stage(r) for r in args}, flush=True)

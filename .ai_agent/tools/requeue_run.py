"""Bring a run back to life after its worker task failed and the task file was moved back to pending (by hand or here).

    python .ai_agent/tools/requeue_run.py <run_id> [--move-task]  [--resume]

A run treats 'failed' as final: its monitor ends, and moving the task file back to A:\\pending does not revive it. This
resets the run's combos that are marked failed back to 'pending' (the task id is unchanged, the monitor finds the task in
whatever queue folder it is in), and with --resume asks the web app to drive the run again, so the result is fetched and
post-processed when the worker is done. --move-task also moves the task file from A:\\failed to A:\\pending.
Only use it on a run that has no live driver (stage complete / error / stopped). Prints what it did.
"""
import json
import os
import shutil
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = os.path.join(HERE, "..", "..", "runs")
QUEUE = "A:\\"


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    run_id = args[0]
    state_path = os.path.join(RUNS, run_id, "state.json")
    with open(state_path, encoding="utf-8") as handle:
        state = json.load(handle)
    changed = []
    for combo_id, combo in state.get("combos", {}).items():
        task = combo.get("task_id")
        if not task or combo.get("queue_status") != "failed":
            continue
        failed_file = os.path.join(QUEUE, "failed", task + ".task.json")
        pending_file = os.path.join(QUEUE, "pending", task + ".task.json")
        if "--move-task" in flags and os.path.exists(failed_file) and not os.path.exists(pending_file):
            shutil.move(failed_file, pending_file)
            print(f"moved {task}.task.json: failed -> pending")
        combo["queue_status"] = "pending"
        combo["post_status"] = None
        combo["post_error"] = None
        changed.append(combo_id)
    if not changed:
        print("nothing to reset: no combo of", run_id, "is marked failed")
        return 0
    state["stage"] = "postprocessing"
    state.pop("queue_paused", None)
    tmp = state_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(state, handle, indent=2)
    os.replace(tmp, state_path)
    print("reset to pending:", changed, "| run stage ->", state["stage"])
    if "--resume" in flags:
        request = urllib.request.Request(f"http://127.0.0.1:5000/runs/{run_id}/resume", data=b"", method="POST")
        urllib.request.urlopen(request, timeout=120).close()
        print("resume requested")
    return 0


if __name__ == "__main__":
    sys.exit(main())

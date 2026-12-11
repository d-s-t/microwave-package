"""One compact status block for the weekend heartbeat (cheap to read; no tokens spent while it runs).

    python status_check.py [--since run_20261023] [--base http://127.0.0.1:5000] [--resume-failed]

Prints: clock, desktop session (locked or not), A: share and worker heartbeat/queue, the heavy
apps, the web app, and one line per run since --since. Add "ATTENTION:" lines for anything that
needs action. --resume-failed POSTs /runs/<id>/resume for runs whose stage says failed/stopped,
but only when the desktop is unlocked, A: is reachable and the worker heartbeat is fresh.
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request

QUEUE_UNC = r"\\132.64.80.109\.ansys_analyze_queue"
CANCELLED_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cancelled_runs.txt")


def cancelled_ids():
    """Runs the user (or the plan) cancelled on purpose: shown, never reported as failed, never resumed."""
    try:
        with open(CANCELLED_FILE, encoding="utf-8") as handle:
            return {line.split("#")[0].strip() for line in handle if line.split("#")[0].strip()}
    except OSError:
        return set()


def sh(cmd, timeout=40):
    try:
        return subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True,
                              text=True, timeout=timeout).stdout
    except Exception as exc:  # noqa: BLE001
        return f"ERR {exc}"


def desktop():
    out = sh(
        "$q=(qwinsta 2>$null) -join '|'; $p=Get-CimInstance Win32_Process | "
        "Select-Object Name,SessionId; "
        "$sess=@($p | Where-Object {$_.Name -eq 'explorer.exe'} | ForEach-Object {$_.SessionId}); "
        "$lock=@($p | Where-Object {$_.Name -eq 'LogonUI.exe'} | ForEach-Object {$_.SessionId}); "
        "$apps=($p | Where-Object {$_.Name -match '^(SLDWORKS|ansysedt|ansysedtsv|X2)\\.exe$' -or $_.Name -eq 'X2.EXE'} | "
        "ForEach-Object {$_.Name+':s'+$_.SessionId}) -join ','; "
        "'explorer_sessions='+($sess -join ',')+';logonui_sessions='+($lock -join ',')+';apps='+$apps+';q='+($q -replace '\\s+',' ')")
    info = dict(item.split("=", 1) for item in out.strip().split(";") if "=" in item)
    exp = {s for s in info.get("explorer_sessions", "").split(",") if s}
    lock = {s for s in info.get("logonui_sessions", "").split(",") if s}
    user_sessions = {s for s in exp}
    locked = bool(user_sessions & lock) or not user_sessions
    return locked, info


def queue():
    ok = os.path.isdir("A:\\") or os.path.isdir(QUEUE_UNC)
    root = "A:\\" if os.path.isdir("A:\\") else QUEUE_UNC
    hb = None
    counts = {}
    if ok:
        p = os.path.join(root, "_logs", "worker_status.json")
        if os.path.exists(p):
            hb = (dt.datetime.now().timestamp() - os.stat(p).st_mtime) / 60.0
        for name in ("pending", "in_progress", "_held"):
            d = os.path.join(root, name)
            if name == "_held":
                # one folder per run: count the task files in them (empty folders are left-overs of holds)
                counts[name] = sum(len([f for f in files if f.endswith(".task.json")]) for _, _, files in os.walk(d)) if os.path.isdir(d) else None
            else:
                counts[name] = len(os.listdir(d)) if os.path.isdir(d) else None
    return ok, hb, counts


def worker_log_state():
    """(minutes since the worker log was last written, its last non-empty line) or (None, '').
    worker_status.json changes only when a task starts or ends, so a long solve looks 'stale' there;
    the log tells a long solve (last line 'Solving design setup') from a hang in post-processing
    (2026-10-29: silent for 30 min after 'PostProcessor class has been initialized')."""
    root = "A:\\" if os.path.isdir("A:\\") else QUEUE_UNC
    path = os.path.join(root, "_logs", "ansys_analyze_worker.log")
    try:
        age = (dt.datetime.now().timestamp() - os.stat(path).st_mtime) / 60.0
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 4096))
            tail = handle.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return None, ""
    last = next((line for line in reversed(tail) if line.strip()), "")
    return age, last


RUNS_DIR =os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "runs")


def waiting_in_done(run_id):
    """Task ids of a run that the worker already finished (task file in A:\\done) while the run
    still waits for them: the driving process died (web app restart) and only a resume fetches
    the result. A run at stage 'postprocessing' with failed 0 looks healthy otherwise."""
    root = "A:\\" if os.path.isdir("A:\\") else QUEUE_UNC
    try:
        with open(os.path.join(RUNS_DIR, run_id, "state.json"), encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return []
    found = []
    for combo in state.get("combos", {}).values():
        task = combo.get("task_id")
        if (task and combo.get("queue_status") in ("pending", "in_progress", "queued")
                and os.path.exists(os.path.join(root, "done", task + ".task.json"))):
            found.append(task)
    return found


def hidden_parts(since):
    """Parts of other runs (refinements, eigenmode runs): runs.json does not list them, their state is on disk.
    Yields (run_id, parent_id, state) for the ones newer than `since`."""
    if not os.path.isdir(RUNS_DIR):
        return
    for run_id in sorted(os.listdir(RUNS_DIR)):
        if run_id < since:
            continue
        folder = os.path.join(RUNS_DIR, run_id)
        try:
            with open(os.path.join(folder, "run_config.json"), encoding="utf-8") as handle:
                config = json.load(handle)
            with open(os.path.join(folder, "state.json"), encoding="utf-8") as handle:
                state = json.load(handle)
        except (OSError, ValueError):
            continue
        parent = config.get("part_of") or config.get("refines_run_id") or config.get("driven_run_id")
        if parent:
            yield run_id, parent, state


def webapp(base):
    try:
        with urllib.request.urlopen(base + "/runs.json", timeout=15) as r:
            data = json.load(r)
        if isinstance(data, dict):
            return data.get("runs", [])
        return data if isinstance(data, list) else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:5000")
    ap.add_argument("--since", default="run_20261023")
    ap.add_argument("--resume-failed", action="store_true")
    args = ap.parse_args()
    blocker = os.path.join(os.path.dirname(os.path.abspath(__file__)), "NO_AUTO_RESUME")
    if args.resume_failed and os.path.exists(blocker):
        # e.g. the worker's AEDT cannot start: resubmitted tasks would only fail again and the worker's
        # repeated AEDT launches get in the way of whoever is repairing it
        print("note: auto-resume is OFF (file NO_AUTO_RESUME exists):", open(blocker, encoding="utf-8").read().strip()[:150])
        args.resume_failed = False
    attention = []
    print("time", dt.datetime.now().strftime("%a %Y-%m-%d %H:%M"))
    locked, info = desktop()
    print("desktop", "LOCKED/none" if locked else "unlocked", "| apps:", info.get("apps", "") or "none")
    if locked:
        # Launch-only runs (AEDT only) still build while it is locked; full-model builds and refines may not.
        print("note: desktop locked/disconnected -> only launch-study builds are safe to start")
    qok, hb, counts = queue()
    print("queue A:", "reachable" if qok else "UNREACHABLE", "| worker heartbeat age min:",
          None if hb is None else round(hb, 1), "| tasks:", counts)
    log_age, log_last = worker_log_state() if qok else (None, "")
    solving = "Solving design setup" in log_last
    if qok:
        print("worker log: last write", None if log_age is None else round(log_age, 1), "min ago |",
              log_last[11:150] if len(log_last) > 11 else log_last)
    if not qok:
        attention.append("queue share A: not reachable")
    elif (hb is None or hb > 15) and not solving:
        attention.append(f"worker heartbeat stale ({hb})")
    if qok and counts.get("in_progress") and log_age is not None and log_age > 10 and not solving:
        attention.append(f"worker looks HUNG: log silent {log_age:.0f} min with a task in progress; last line: {log_last[11:130]}")
    if counts.get("_held"):
        attention.append(f"{counts['_held']} task(s) held in A:\\_held - release them (POST /runs/<id>/queue/release)")
    runs = webapp(args.base)
    if runs is None:
        print("webapp DOWN")
        attention.append("web app is not answering")
        runs = []
    else:
        print("webapp up,", len(runs), "runs listed")
    resumable = []
    stuck = []
    cancelled = cancelled_ids()
    for r in runs:
        if not r["run_id"].startswith(args.since[:12]) and r["run_id"] < args.since:
            continue
        stage = r.get("stage")
        line = (f"  {r['run_id']} [{stage}] done {r.get('done')}/{r.get('total')} failed {r.get('failed')} "
                f"| {r.get('label', '')[:60]}")
        print(line + ("  (cancelled on purpose)" if r["run_id"] in cancelled else ""))
        if r["run_id"] in cancelled:
            continue
        if r.get("failed") or str(stage).lower() in ("failed", "stopped", "error"):
            attention.append(f"{r['run_id']} stage={stage} failed={r.get('failed')}")
            resumable.append(r["run_id"])
        elif str(stage).lower() != "complete" and qok and waiting_in_done(r["run_id"]):
            attention.append(f"{r['run_id']} stage={stage}: worker finished its task (A:\\done), result not fetched -> resume")
            stuck.append(r["run_id"])
    for part_id, parent, state in hidden_parts(args.since):
        stage = str(state.get("stage"))
        combos = state.get("combos", {})
        done = sum(1 for c in combos.values() if c.get("post_status") == "done")
        print(f"  {part_id} [{stage}] part of {parent}, done {done}/{len(combos)}" + ("  (cancelled on purpose)" if part_id in cancelled else ""))
        if part_id in cancelled:
            continue
        if stage.lower() in ("failed", "stopped", "error"):
            attention.append(f"{part_id} (part of {parent}) stage={stage}")
            resumable.append(part_id)
        elif stage.lower() != "complete" and qok and waiting_in_done(part_id):
            attention.append(f"{part_id} (part of {parent}) stage={stage}: result waiting in A:\\done -> resume")
            stuck.append(part_id)
    if args.resume_failed and qok:
        # a finished task waiting in done/ needs only a fetch, which does not use the desktop
        for rid in stuck:
            try:
                req = urllib.request.Request(f"{args.base}/runs/{rid}/resume", data=b"", method="POST")
                urllib.request.urlopen(req, timeout=60).close()
                print("  resumed (result was waiting in done/)", rid)
            except Exception as exc:  # noqa: BLE001
                print("  resume failed", rid, exc)
    if args.resume_failed and resumable and not locked and qok and hb is not None and hb <= 15:
        for rid in resumable:
            try:
                req = urllib.request.Request(f"{args.base}/runs/{rid}/resume", data=b"", method="POST")
                urllib.request.urlopen(req, timeout=60).close()
                print("  resumed", rid)
            except Exception as exc:  # noqa: BLE001
                print("  resume failed", rid, exc)
    for a in attention:
        print("ATTENTION:", a)
    if not attention:
        print("all clear")


if __name__ == "__main__":
    sys.exit(main())

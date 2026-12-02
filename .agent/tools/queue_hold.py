"""Hold the waiting 'driven_*' task files out of the worker queue while the 'launch_*' tasks run, then give them back.
Why: the worker is FIFO and one task at a time; short launch-study tasks wait behind hours of chip runs.
Safe for the pipelines: the client monitor counts a missing task file as 'unknown' (not done/failed) and keeps waiting.
Log: queue_hold.log next to this file. Undo by hand: move A:\_held\*.task.json back to A:\pending."""
import glob, os, shutil, sys, time
Q = os.environ.get("ANSYS_ANALYZE_QUEUE_PATH") or r"A:"
PENDING, INPROG, DONE, FAILED = (os.path.join(Q, d) for d in ("pending", "in_progress", "done", "failed"))
HELD = os.path.join(Q, "_held")
LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "queue_hold.log")
def log(m):
    line = time.strftime("%H:%M:%S ") + m
    print(line, flush=True)
    open(LOG, "a", encoding="utf-8").write(line + "\n")
def launch_left():
    return [p for d in (PENDING, INPROG) for p in glob.glob(os.path.join(d, "launch_*.task.json"))]
os.makedirs(HELD, exist_ok=True)
held = []
for p in sorted(glob.glob(os.path.join(PENDING, "driven_*.task.json"))):
    dst = os.path.join(HELD, os.path.basename(p)); shutil.move(p, dst); held.append(dst); log(f"held {os.path.basename(p)}")
log(f"{len(held)} task(s) held; waiting for {len(launch_left())} launch task(s)")
t0 = time.time(); quiet = 0
while True:
    time.sleep(30)
    left = launch_left()
    # give back when no launch task is pending/in progress (checked twice in a row), or after 12 h as a failsafe
    quiet = quiet + 1 if not left else 0
    if quiet >= 2 or time.time() - t0 > 12 * 3600:
        for dst in held:
            back = os.path.join(PENDING, os.path.basename(dst))
            if os.path.exists(dst) and not os.path.exists(back):
                shutil.move(dst, back); log(f"returned {os.path.basename(dst)}")
        log("done: all held tasks returned" if quiet >= 2 else "failsafe: returned after 12 h"); break

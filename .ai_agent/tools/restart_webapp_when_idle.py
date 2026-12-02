"""Restart the web app as soon as no model is being built, without stopping the drivers of the running jobs.

    python .ai_agent/tools/restart_webapp_when_idle.py

The web app is a process of its own (start_webapp_detached.cmd); each run's driver is a child of it that survives the web app being killed, and the new instance
recognises it as driven elsewhere. So only the python that LISTENS on port 5000 is killed (never its tree), then the start script runs again. It waits first
until no run of November has a model being built (Altium drawing or HFSS model build), because a restart in the middle of a build is the one thing that must not happen.
Prints what it did and which driver pids are alive afterwards; exits 0 when the web app answers again.
"""
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
RUNS = os.path.join(REPO, "runs")
TERMINAL = ("complete", "error", "stopped")


def building():
    for run in os.listdir(RUNS):
        if not run.startswith("run_202611"):
            continue
        try:
            with open(os.path.join(RUNS, run, "state.json"), encoding="utf-8") as handle:
                state = json.load(handle)
        except (OSError, ValueError):
            continue
        if str(state.get("stage")) in TERMINAL:
            continue
        for combo in state.get("combos", {}).values():
            if isinstance(combo, dict) and (combo.get("model_status") == "building" or combo.get("altium_status") == "running"):
                return run
    return None


def listening_pid(port=5000):
    out = subprocess.run(["netstat", "-ano"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        if re.search(rf":{port}\s+\S+\s+LISTENING\s+(\d+)", line):
            return int(re.search(r"LISTENING\s+(\d+)", line).group(1))
    return None


def alive(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True).stdout
    return str(pid) in out


while True:
    busy = building()
    if not busy:
        break
    print(time.strftime("%H:%M:%S"), "waiting, a model is being built in", busy, flush=True)
    time.sleep(30)

pid = listening_pid()
print(time.strftime("%H:%M:%S"), "web app pid", pid, flush=True)
if pid:
    subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)       # never /T: the drivers are its children
    time.sleep(3)
# no pipes: the web app starts in a console that would inherit them, and run() would then wait for its end
subprocess.run(["cmd", "/c", os.path.join(REPO, ".ai_agent", "tools", "start_webapp_detached.cmd")], cwd=REPO,
               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(60):
    time.sleep(2)
    try:
        urllib.request.urlopen("http://127.0.0.1:5000/runs.json", timeout=10).close()
        break
    except OSError:
        pass
else:
    raise SystemExit("the web app did not come back")
print(time.strftime("%H:%M:%S"), "web app back, pid", listening_pid(), flush=True)
for run in sorted(os.listdir(RUNS)):
    if not run.startswith("run_202611"):
        continue
    path = os.path.join(RUNS, run, "driver.json")
    try:
        with open(path, encoding="utf-8") as handle:
            driver = json.load(handle)
        with open(os.path.join(RUNS, run, "state.json"), encoding="utf-8") as handle:
            stage = json.load(handle).get("stage")
    except (OSError, ValueError):
        continue
    if str(stage) not in TERMINAL:
        print(run, "stage", stage, "driver pid", driver.get("pid"), "alive" if alive(driver.get("pid")) else "DEAD", flush=True)

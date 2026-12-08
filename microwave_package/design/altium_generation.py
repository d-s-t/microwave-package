"""
The Altium half of geometry generation: hand a parameter set to a
DelphiScript running inside Altium, wait for it to say it is finished,
and report what it produced.

Altium has no COM server, so this drives it the only way there is --
launching X2.EXE with a ScriptingSystem process. Three facts learned in
`base_parts/altium/spikes` shape everything here:

  * The launcher is not the script. X2.EXE forwards the process to the
    Altium instance already running and the stub exits immediately, so
    its exit code says nothing at all about whether the script ran. The
    only trustworthy completion signal is a sentinel file the script
    writes itself.

  * There is no headless mode. A parse error inside the script raises a
    MODAL DIALOG that waits for a human forever; a runtime error parks
    it in the debugger. Either way the script never returns, which is
    why every call here is bounded by a timeout rather than a wait.

  * A cold start is slow and a warm one is not -- roughly a minute
    against three seconds -- because a warm session is reused rather
    than replaced. The first call of a sweep gets a much longer budget
    than the rest.

And one learned from a sweep that lost its first combination to a script
an earlier run had given up on:

  * Giving up on a script does not stop it, and Altium does not hold a
    new one back until it ends. A script launched while another is
    running waits in its launcher only until the running one next lets
    Windows messages through -- closing a document is enough -- and is
    then run right there, nested inside it. Watched on AD26: a second
    generator started as the first closed its package board, drew and
    saved its own, and handed back to the first, which finished by
    saving over the second's chip. So nothing new is launched until the
    earlier script's report says it has ended -- see `_wait_until_idle`.

Parameters cross the boundary as a flat `key=value` text file.
DelphiScript has no JSON parser, and inventing one in Pascal to save a
few characters would be the wrong trade.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import psutil

logger = logging.getLogger("microwave_package")

# Where Altium is installed. The version segment moves with upgrades, so
# the search is ordered newest-first rather than pinned.
_ALTIUM_ROOTS = (
    r"C:\Program Files\Altium",
    r"C:\Program Files (x86)\Altium",
)

# A cold start pays for loading Altium itself; a warm one does not.
COLD_START_TIMEOUT = 420.0
WARM_TIMEOUT = 120.0
POLL_SECONDS = 2.0

# How long a launch waits for Altium to finish a script launched before
# it: the same budget that script had to run in, over again. Past that it
# is sitting on a dialog more often than it is merely slow. A report
# nobody has written for this long is taken to belong to a script that
# is no longer running at all -- stopped by hand at a dialog, say.
BUSY_TIMEOUT = WARM_TIMEOUT
# How often that wait asks again with a fresh launcher -- see
# `_wait_until_idle` for why it is not left to one.
PROBE_RETRY = 30.0
# A free Altium takes the ping in about a second; a wait longer than
# this is worth a line in the run log.
PING_PATIENCE = 5.0

# One Altium job at a time within this process. The web app runs each
# run's pipeline in a thread of its own, and two runs drawing layouts at
# once share one params.txt, one set of reports and one generated/
# folder: the second's parameters land while the first's script has yet
# to read them. Reentrant, because a job holds it across `run_script`,
# which takes it as well.
_ALTIUM_IN_USE = threading.RLock()


def find_altium_exe() -> Optional[str]:
    """Path of the newest installed X2.EXE, or None if Altium is absent."""
    candidates = []
    for root in _ALTIUM_ROOTS:
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            exe = os.path.join(root, name, "X2.EXE")
            if os.path.isfile(exe):
                candidates.append((name, exe))
    if not candidates:
        return None
    # "AD26" sorts after "AD25" lexicographically, which is what we want.
    return sorted(candidates)[-1][1]


def altium_is_running() -> bool:
    """Whether a session is already up -- decides the timeout budget, and
    whether there can be an earlier script to wait for. Never used to
    skip a launch: the process forwards itself either way."""
    try:
        return bool(_altium_processes())
    except Exception:
        return False


def write_params(path: str, values: Dict[str, float], extra: Optional[Dict[str, str]] = None) -> None:
    """Write the parameter file the DelphiScript reads.

    Flat `key=value` lines, millimetres throughout, matching what
    `default.txt` holds -- no unit conversion anywhere in this path,
    because a conversion that exists in one direction only is how
    geometry quietly ends up a thousand times too large.
    """
    lines = [
        "# Written by microwave_package.altium_generation -- do not edit by hand.",
        "# All lengths in millimetres.",
    ]
    for name in sorted(values):
        lines.append(f"{name}={values[name]!r}")
    for name, value in sorted((extra or {}).items()):
        lines.append(f"{name}={value}")
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def read_sentinel(path: str) -> Dict[str, str]:
    """Parse the script's `key=value` report. Missing -> empty.

    Never opened where it lies: the report is copied, and the copy read
    (see `_snapshot`). A file that cannot be copied is treated exactly
    like a missing one -- see `run_script` for why holding this file open
    for any longer than that is something to avoid rather than to retry.
    """
    result: Dict[str, str] = {}
    content = _snapshot(path)
    if content is None:
        return result
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        result[key.strip()] = value.strip()
    return result


def _snapshot(path: str) -> Optional[str]:
    """What the file holds, read without this process ever holding it open.

    Delphi's SaveToFile takes the report EXCLUSIVELY, so a handle open on
    it as the script writes a progress line fails that write, and a
    failed write inside Altium is a modal dialog ("EFCreateError: Cannot
    create file ...generate_report.txt"). An `open()` and `read()` hold
    the file for microseconds -- unless the thread doing it is held up
    between opening and closing. PyAEDT drives AEDT through a PyDLL,
    which keeps Python's lock for the whole of each call, so while the
    AEDT stage is inside one, a read that has just opened the report
    cannot get back to close it, and the file stays open for as long as
    that call lasts: seconds. That is the dialog a sweep hit.

    CopyFileW opens, copies and closes the file within one call that
    needs none of Python's locks, so nothing on this side can stretch
    that. The copy is this call's own, and is read at leisure.
    """
    if os.name != "nt":
        try:
            with open(path, "rb") as f:
                return f.read().decode("utf-8", errors="replace")
        except OSError:
            return None

    import ctypes
    import tempfile

    try:
        handle, copy = tempfile.mkstemp(prefix="altium_report_", suffix=".txt")
        os.close(handle)
    except OSError:
        return None
    try:
        if not ctypes.windll.kernel32.CopyFileW(os.fspath(path), copy, False):
            return None  # missing, a directory, or the script writing it
        with open(copy, "rb") as f:
            return f.read().decode("utf-8", errors="replace")
    except OSError:
        # The copy is ours, but a scanner can still be holding it. Like a
        # report that cannot be copied: the caller polls again.
        return None
    finally:
        with contextlib.suppress(OSError):
            os.remove(copy)


def _fingerprint(path: str):
    """Size and modification time, or None if the file is not there.

    Deliberately `stat` rather than a read: it says whether the script
    has written anything since the last look without opening the file.
    """
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


def _clear_sentinel(path: str, timeout: float = 30.0) -> bool:
    """Remove the previous call's report, waiting for Altium to let go.

    A stale sentinel would be read as this call's result within
    microseconds of starting, so it has to go -- but the script that
    wrote it may still have it open, and on Windows that refuses the
    delete.

    A delete going through does NOT show that script has finished: it
    only holds the file for the instant each progress line is written,
    and writes it again, whole, on the next. That is `_wait_until_idle`'s
    job, and it has been done before this is called.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            if os.path.exists(path):
                os.remove(path)
            return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.25)


def resolve_script(script_path: str) -> str:
    """The copy of `script_path` that Altium should run: the same script
    with every "<ALTIUM_DIR>" written out as this checkout's ALTIUM_DIR.
    Returns its path.

    The scripts name the files they read and write by absolute path,
    because DelphiScript has no way to ask where it was loaded from --
    and an absolute path committed to the repo is one machine's, so on
    every other checkout the first write is a modal "Cannot create file"
    dialog. The sources say "<ALTIUM_DIR>" instead, and this fills it in.

    The placeholder always sits inside a quoted Pascal string, so a quote
    in the folder name is doubled, the way Pascal escapes one -- left
    alone, it would end the string and the script would not even parse.

    The copy is rewritten only when it would change: Altium may still be
    reading an earlier one, and the next launch waits for that anyway.
    """
    from .. import paths

    source = Path(script_path)
    folder = str(paths.ALTIUM_DIR).replace("'", "''")
    text = source.read_bytes().replace(b"<ALTIUM_DIR>", folder.encode("mbcs"))
    target = paths.ALTIUM_RESOLVED_DIR / source.name
    if not target.is_file() or target.read_bytes() != text:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text)
    return str(target)


def _launch(exe: str, script_path: str, procedure: str) -> subprocess.Popen:
    """Hand `procedure` from `script_path` to Altium. Returns the launcher.

    With Altium already running, what comes back is a stub that forwards
    the request and exits once Altium takes it: at once if Altium is
    free, and otherwise not before a running script next lets messages
    through, or a dialog closes. With Altium not running, it is Altium
    itself, and it does not exit at all.
    """
    argument = (
        f'-RScriptingSystem:RunScriptFile(FileName="{script_path}"'
        f'|ProcName="{procedure}")'
    )
    # Passed as ONE verbatim command string, not as a list. Given a
    # list, Windows applies MSVC quoting rules and escapes the quotes
    # this argument depends on; Altium then sees a broken FileName and
    # resolves the wreckage against its working directory, producing a
    # doubled drive letter. It fails as a modal dialog, so the mistake
    # costs a full timeout every time.
    return subprocess.Popen('"' + exe + '" ' + argument, close_fds=True)


def _altium_processes() -> Dict[int, Optional[float]]:
    """Every X2.EXE running, as pid -> start time (epoch seconds), or
    None for one whose start time could not be read."""
    return {
        p.pid: p.info["create_time"]
        for p in psutil.process_iter(["name", "create_time"])
        if (p.info["name"] or "").upper() == "X2.EXE"
    }


def _is_launcher_stub(launcher: subprocess.Popen) -> bool:
    """Whether `launcher` is a stub forwarding to an Altium that was
    already running, rather than Altium itself.

    Only a stub may ever be killed: killing Altium would take whatever
    the operator has open in it along with it. Told apart by age, since a
    stub always has an older X2.EXE to forward to and Altium never does.
    A start time that cannot be read proves nothing, so it never makes
    anything a stub.
    """
    processes = _altium_processes()
    born = processes.get(launcher.pid)
    if born is None:
        return False
    return any(
        started is not None and started < born
        for pid, started in processes.items()
        if pid != launcher.pid
    )


def _withdraw(launcher: subprocess.Popen) -> bool:
    """Take back a request Altium has not started yet. True if it did.

    Killing a stub that is still waiting withdraws its request: tried
    against AD26, the script it carried never ran. A stub that has
    already exited has handed its script over, and nothing takes that
    back.
    """
    if launcher.poll() is not None or not _is_launcher_stub(launcher):
        return False
    launcher.kill()
    try:
        launcher.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass
    return True


def _still_running(report: str) -> bool:
    """Whether the script that writes `report` may not have finished.

    Every script here writes `stage=start` the moment it starts and
    `stage=end` as its very last act, so a report without the end is a
    script still going -- or one that never will be: stopped by hand at a
    dialog, or run by an Altium that has since closed. Those two are told
    apart by age. One nobody has written for BUSY_TIMEOUT is taken to be
    from a script that is no longer running, and one written before this
    Altium started cannot be from a script in it.

    A report written in the last POLL_SECONDS is being written, and is
    not opened -- see `run_script` for why that matters.
    """
    try:
        written = os.stat(report).st_mtime
    except OSError:
        return False
    age = time.time() - written
    if age < POLL_SECONDS:
        return True
    if read_sentinel(report).get("stage") == "end" or age >= BUSY_TIMEOUT:
        return False
    # The oldest X2.EXE is Altium itself; every other one is a stub. No
    # Altium, nothing running; one whose start is unknown, assume it may be.
    processes = _altium_processes()
    if not processes:
        return False
    known = [started for started in processes.values() if started is not None]
    return not known or written >= min(known)


def _wait_until_idle(
    exe: str, reports, timeout: float, log: Callable[[str], None],
) -> Optional[str]:
    """Wait for Altium to finish whatever it is already running.

    Returns None once it has, or a sentence saying why it has not.

    Asked in two halves, because neither is enough alone.

    First, the reports. A script given up on carries on inside Altium,
    and one launched behind it does not wait for it to end: it runs the
    moment the first lets a message through, nested inside it. Its own
    report is the only thing that says when it has really finished.

    Then Ping.pas, which does nothing: its stub exits only once Altium
    takes it, and Altium takes nothing while it is sitting on a dialog --
    or running a script that has no report yet, such as one that failed
    to parse. About a second when Altium is free.

    Every PROBE_RETRY seconds the ping's stub is withdrawn and a fresh one
    sent. A stub already waiting when a dialog in Altium was closed was
    seen to stay stuck for a minute and a half after it had gone -- and
    to hold up a second stub behind it -- while one sent after the dialog
    closed got through at once. A ping, being a no-op, is also the one
    request that costs nothing if a withdrawal comes too late to stop it.
    """
    from .. import paths

    started = time.monotonic()
    deadline = started + timeout
    # Said once for each half, so a dialog found after a long wait on a
    # report still gets named in the log.
    said = set()

    def waiting(half, what):
        if half not in said:
            log(f"{what} -- waiting up to {timeout:.0f}s before launching another.")
            said.add(half)

    while True:
        running = [r for r in reports if _still_running(r)]
        if not running:
            break
        names = " and ".join(os.path.basename(r) for r in running)
        if time.monotonic() >= deadline:
            return (
                f"an earlier Altium script was still running after {timeout:.0f}s "
                f"({names} has not reached its end). Nothing was launched; if "
                "Altium is showing a dialog, it is waiting for you."
            )
        waiting("reports", f"An earlier Altium script is still running ({names} has not reached its end)")
        time.sleep(POLL_SECONDS)

    # However long that took, the ping gets one full try.
    deadline = max(deadline, time.monotonic() + PROBE_RETRY)
    while True:
        probe = _launch(exe, str(paths.ALTIUM_PING), "Ping")
        retry_at = min(time.monotonic() + PROBE_RETRY, deadline)
        while probe.poll() is None and time.monotonic() < retry_at:
            if time.monotonic() - started > PING_PATIENCE:
                waiting("ping", "Altium is not taking scripts yet")
            time.sleep(0.25)
        # A stub that exited by itself was taken; one that is not a stub
        # at all started a fresh Altium, which has nothing before it.
        if not _withdraw(probe):
            if said:
                log(f"Altium is free again after {time.monotonic() - started:.0f}s.")
            return None
        if time.monotonic() >= deadline:
            return (
                f"Altium would not take a script for {time.monotonic() - started:.0f}s "
                "-- most likely it is showing a dialog, which is waiting for you. "
                "Nothing was launched."
            )


@contextlib.contextmanager
def _one_at_a_time(log: Callable[[str], None]):
    """Hold Altium for one job -- see `_ALTIUM_IN_USE`."""
    if not _ALTIUM_IN_USE.acquire(blocking=False):
        log("Altium is drawing another run's layout -- waiting for it to finish.")
        _ALTIUM_IN_USE.acquire()
    try:
        yield
    finally:
        _ALTIUM_IN_USE.release()


def run_script(
    script_path: str,
    procedure: str,
    sentinel_path: str,
    timeout: Optional[float] = None,
    log: Callable[[str], None] = logger.info,
) -> Tuple[bool, Dict[str, str]]:
    """Run `procedure` from `script_path` inside Altium and wait for it
    to finish. Returns (ok, report).

    Completion means the sentinel file exists and its last line says the
    script reached its end -- not that any process exited. A script that
    dies on a modal dialog leaves a partial sentinel, and that partial
    content is returned, because how far it got is the only diagnostic
    Altium leaves behind.

    Nothing is launched until Altium has finished what it was already
    running. A script this gave up on is still running, and one launched
    behind it runs nested inside it, against the same parameter file,
    report and boards -- while this side reads the first one's report as
    its own. From the sweep that prompted it: a first combination failed
    with no output at all because the previous run's script was still
    going, and every launch after it piled up behind that one.
    """
    exe = find_altium_exe()
    if exe is None:
        raise RuntimeError(
            "Altium Designer not found -- looked for X2.EXE under "
            + " and ".join(_ALTIUM_ROOTS)
        )
    from .. import paths

    # The ping is launched too, and a script Altium cannot find is a
    # dialog -- the very thing the ping is there to catch.
    for script in (script_path, paths.ALTIUM_PING):
        if not os.path.isfile(script):
            raise FileNotFoundError(f"Altium script not found: {script}")

    with _one_at_a_time(log):
        warm = altium_is_running()
        if warm:
            # Every script of ours, not just this one: an export launched
            # while an abandoned generator is still drawing reads a board
            # that is half one combination and half the next.
            reports = {sentinel_path} | {str(p) for p in (
                paths.ALTIUM_GENERATE_REPORT, paths.ALTIUM_COPPER_REPORT,
                paths.ALTIUM_MEASURE_REPORT, paths.ALTIUM_MANUFACTURING_REPORT,
            )}
            busy = _wait_until_idle(exe, sorted(reports), BUSY_TIMEOUT, log)
            if busy:
                log(busy)
                return False, {"error": busy}

        if not _clear_sentinel(sentinel_path):
            return False, {"error": (
                f"the previous script still has {os.path.basename(sentinel_path)} open. "
                "Altium is most likely sitting on a dialog -- look at its window."
            )}

        if timeout is None:
            timeout = WARM_TIMEOUT if warm else COLD_START_TIMEOUT

        log(f"Launching Altium: {procedure} (timeout {timeout:.0f}s)")
        launcher = _launch(exe, resolve_script(script_path), procedure)

        # The report is only opened once it has stopped changing, and this
        # is the reason why. The script rewrites it from scratch on every
        # progress line (`Say`), and Delphi's SaveToFile takes the file
        # EXCLUSIVELY: a handle held on this side at that moment does not
        # slow the script down, it fails its write -- and a failed write
        # inside Altium is a modal dialog waiting for a human who is not
        # there. So while the script is working the file is left alone
        # entirely, and what eventually gets read is a file nobody is
        # writing. It costs one poll interval to notice the end, which is
        # nothing next to what it avoids.
        #
        # It matters more than it used to: with Altium, SolidWorks and AEDT
        # all working at once, a read that used to take microseconds can sit
        # behind the other two's disk traffic for far longer.
        deadline = time.monotonic() + timeout
        written = None
        while time.monotonic() < deadline:
            time.sleep(POLL_SECONDS)
            fingerprint = _fingerprint(sentinel_path)
            settled = fingerprint is not None and fingerprint == written
            written = fingerprint
            if not settled:
                continue
            report = read_sentinel(sentinel_path)
            if report.get("stage") == "end":
                ok = report.get("ok", "1") == "1"
                log(f"Altium script finished ({'ok' if ok else 'reported a failure'}).")
                return ok, report

        # Only a script that never started can be taken back. One that
        # did carries on after this returns; the next launch waits for it.
        # And only when Altium was already up: otherwise what was launched
        # is Altium itself, however old any other X2.EXE looks.
        if warm and _withdraw(launcher):
            reason = (
                f"Altium never started {procedure} -- it was busy with something "
                f"else for all {timeout:.0f}s, so the request was withdrawn."
            )
            log(reason)
            return False, {"error": reason}

        partial = read_sentinel(sentinel_path)
        if partial:
            log(
                "Altium script timed out. It got as far as: "
                + ", ".join(f"{k}={v}" for k, v in partial.items())
            )
        else:
            log("Altium script timed out having written nothing at all.")
        log("Altium is still running it; the next launch will wait for it to finish.")
        return False, partial


# --- assembling what the generator needs -------------------------------
#
# The equation file holds drawn dimensions. The layout generator needs a
# few things that are derived rather than drawn -- above all the CPW gap,
# which is solved for 50 ohm rather than typed, and solved separately per
# substrate because Rogers and silicon do not behave alike.

def build_params(
    values: Dict[str, float],
    mat_pcb: str = "Rogers TMM 10i (tm)",
    mat_chip: str = "silicon",
    target_z0: float = 50.0,
) -> Dict[str, float]:
    """Equation-file values plus the derived geometry Altium needs.

    Adds `pcb_cpw_gap` and `chip_cpw_gap`, each solved for `target_z0`
    on its own substrate with its own metal thickness. Both are recorded
    rather than recomputed downstream, so the run keeps a record of the
    geometry it actually built.

    The board's gap is solved for the line under the lid: the relief
    channel's depth is the ceiling over the trace (`constraints.lid_cover`).
    The chip's is solved with the lid's relief over the die and the air under it
    (`constraints.chip_cover`): `cpw.solve_chip_gap_for_z0` adds the partial
    capacitances and scales by the factor HFSS's chip check reads against it
    (see `cpw.CHIP_HFSS_IMPEDANCE_FACTOR`).

    The die's line has its own width (`chip_trace_width`, the board's
    `cpw_trace_width` when a set of values has none): the same trace on a 0.381
    mm silicon die is a different line from the one on the board, and a width
    that suits the board (0.4 mm on RT/duroid 5880) is not a CPW on silicon at
    all. It is recorded in the result, since the generator draws the die with it.

    Adds the die's opening too -- its size, its depth, and whether it
    goes through. Decided here rather than in the DelphiScript so that
    the script only draws, and so that HFSS, which asks `cavity.plan`
    the same question, cannot get a different answer.
    """
    from . import cavity, constraints, cpw, pcb_outline, smp

    out = dict(values)
    # The connector land pattern travels with the parameters so the
    # vendor's numbers live in one place rather than being retyped into
    # the DelphiScript.
    out.update(smp.as_parameters())
    # The board's corner radius, resolved here as HFSS resolves it (see
    # pcb_outline.corner_radius_of), so the DelphiScript rounds the outline
    # it is handed with the same radius the model clips to.
    out["pcb_corner_radius"] = pcb_outline.corner_radius_of(values)
    trace = values["cpw_trace_width"]
    chip_trace = constraints.chip_trace(values)
    out["chip_trace_width"] = chip_trace

    out["pcb_cpw_gap"] = cpw.solve_gap_for_z0(
        trace_width=trace,
        substrate_height=values["pcb_width"],
        eps_r=cpw.permittivity_of(mat_pcb),
        z0=target_z0,
        conductor_thickness=values.get("copper_thickness", 0.0),
        **constraints.lid_cover(values),
    )
    if values.get("no_chip", 0.0) > 0.5:
        # A bare board has no die, so there is no chip line to solve a gap
        # for -- and solving one anyway failed a trace width the board
        # itself can carry. The board's own gap stands in; nothing draws it.
        out["chip_cpw_gap"] = out["pcb_cpw_gap"]
    else:
        out["chip_cpw_gap"] = cpw.solve_chip_gap_for_z0(
            trace_width=chip_trace,
            substrate_height=values["chip_width"],
            eps_r=cpw.permittivity_of(mat_chip),
            z0=target_z0,
            conductor_thickness=values.get("chip_metal_thickness", 0.0),
            **constraints.chip_cover(values),
        )
        if constraints.chip_taper_on(values):
            # The die's line widens to the bond pads. Each station's gap is solved
            # on its own width; the script draws the stations as it is handed them.
            def gap_for(width):
                return cpw.solve_chip_gap_for_z0(
                    trace_width=width,
                    substrate_height=values["chip_width"],
                    eps_r=cpw.permittivity_of(mat_chip),
                    z0=target_z0,
                    conductor_thickness=values.get("chip_metal_thickness", 0.0),
                    **constraints.chip_cover(values),
                )
            stations = constraints.chip_taper_stations(values, gap_for)
            out["chip_pad_trace_width"] = constraints.chip_pad_trace(values)
            out["chip_pad_gap"] = stations[0][2]
            out["chip_taper_n"] = len(stations)
            for i, (x, width, gap) in enumerate(stations):
                out[f"chip_taper_x{i}"] = x
                out[f"chip_taper_w{i}"] = width
                out[f"chip_taper_g{i}"] = gap
    out["target_z0"] = target_z0
    out.update(cavity.as_parameters(cavity.plan(values)))
    if _get_port_count(values) > 2:
        out["port_pitch"] = _get_port_pitch(values)
    return out


# --- multi-port layout sidecar (`ports.txt`) --------------------------
#
# For `port_count == 2` the DelphiScript builds the classic 2-half-plane
# board untouched. For 4-sided multi-port boards (`port_count` in (6, 8)),
# Python computes the exact per-port launches, straight + 45 deg mitered
# CPW traces, hole-free single-contour top ground polygons, chip launch
# stubs, and via-fence / stitching candidates from `design.smp.port_layout`
# and hands them to `GenerateFromParams.pas` in a flat pipe-delimited
# `ports.txt` file beside `bonds.txt`. That keeps DelphiScript free of
# fragile 2D polygon/fanout math and guarantees every top-ground region
# has a single exterior contour (lossless through `ExportCopper.pas`'s
# `GetMainContour`).

SUPPORTED_PORT_COUNTS = (2, 6, 8)
DEFAULT_PORT_PITCH = 8.0
VOID_STEPS = 32
CHIP_STUB_LENGTH = 0.8
_GAP_TOLERANCE = 0.001
_SCREW_BLOCK_MARGIN = 0.5


@dataclass(frozen=True)
class _FallbackPortSpec:
    """Matches `design.smp.PortSpec` when running standalone before merge."""
    port_id: int
    designator: str
    side: str
    x: float
    y: float
    angle_deg: float
    inboard_dir: Tuple[float, float]
    launch_x: float
    launch_y: float
    inner_x: float
    inner_y: float
    finger_x: float
    finger_y: float
    chip_pad_x: float
    chip_pad_y: float
    chip_edge_x: float
    chip_edge_y: float
    fanout_waypoints: Tuple[Tuple[float, float], ...]


def _get_port_count(values: Dict[str, float]) -> int:
    from . import smp

    if hasattr(smp, "port_count_of"):
        return int(smp.port_count_of(values))
    return int(round(values.get("port_count", 2)))


def _get_port_pitch(values: Dict[str, float]) -> float:
    from . import smp

    if hasattr(smp, "port_pitch_of"):
        return float(smp.port_pitch_of(values))
    return float(values.get("port_pitch", DEFAULT_PORT_PITCH))


def _fallback_port_layout(values: Dict[str, float]) -> List[_FallbackPortSpec]:
    """4-sided port layout matching the `design.smp.port_layout` contract."""
    from . import constraints, smp

    port_count = int(round(values.get("port_count", 2)))
    if port_count not in SUPPORTED_PORT_COUNTS:
        raise ValueError(
            f"unsupported port_count={port_count}; expected one of {SUPPORTED_PORT_COUNTS}"
        )
    pitch = float(values.get("port_pitch", DEFAULT_PORT_PITCH))
    half_l = float(values.get("pcb_length", 50.0)) / 2.0
    half_s = float(values.get("pcb_side", 25.0)) / 2.0
    port_space = float(values.get("port_space", 6.0))
    chip_l = float(values.get("chip_length", 6.3))
    chip_s = float(values.get("chip_side", 6.3))
    chip_half_l = chip_l / 2.0
    chip_half_s = chip_s / 2.0
    bonding_clr = float(values.get("bonding_clearence", 0.6))
    cav_clr = float(values.get("cavity_clearance", 0.1))
    launch_clr = constraints.launch_clearance(values)
    bond_pad_l = float(values.get("bond_pad_length", 0.3))
    no_chip = values.get("no_chip", 0.0) > 0.5
    f_offset = constraints.finger_offset(bonding_clr, cav_clr)
    taper_on = constraints.chip_taper_on(values)
    sig_pad_l = constraints.chip_signal_pad_length(values)

    if port_count == 2:
        placements = [
            ("-x", 0.0, False),
            ("+x", 0.0, False),
        ]
    elif port_count == 6:
        placements = [
            ("-x", 0.0, False),
            ("+x", 0.0, False),
            ("-y", -pitch / 2.0, True),
            ("-y", +pitch / 2.0, True),
            ("+y", -pitch / 2.0, True),
            ("+y", +pitch / 2.0, True),
        ]
    else:  # 8
        placements = [
            ("-x", -pitch / 2.0, True),
            ("-x", +pitch / 2.0, True),
            ("+x", -pitch / 2.0, True),
            ("+x", +pitch / 2.0, True),
            ("-y", -pitch / 2.0, True),
            ("-y", +pitch / 2.0, True),
            ("+y", -pitch / 2.0, True),
            ("+y", +pitch / 2.0, True),
        ]

    side_meta = {
        "-x": (90.0, (+1.0, 0.0), half_l, chip_half_l, chip_s),
        "+x": (270.0, (-1.0, 0.0), half_l, chip_half_l, chip_s),
        "-y": (180.0, (0.0, +1.0), half_s, chip_half_s, chip_l),
        "+y": (0.0, (0.0, -1.0), half_s, chip_half_s, chip_l),
    }

    def to_xy(side: str, n: float, t: float) -> Tuple[float, float]:
        if side == "-x":
            return (-n, t)
        if side == "+x":
            return (n, t)
        if side == "-y":
            return (t, -n)
        return (t, n)

    ports: List[_FallbackPortSpec] = []
    for idx, (side, t_launch, is_paired) in enumerate(placements, start=1):
        angle_deg, inboard_dir, h_n, chip_half_n, chip_tang_span = side_meta[side]
        n_origin = h_n - port_space + smp.OUTER_V
        n_launch = n_origin - smp.SIGNAL_V
        n_inner = n_origin - smp.INNER_V
        n_finger = chip_half_n + f_offset
        n_chip_edge = chip_half_n - constraints.CHIP_COPPER_INSET
        n_chip_pad = (
            n_chip_edge - sig_pad_l / 2.0 if taper_on else chip_half_n - bond_pad_l
        )

        if is_paired:
            t_mag = min(pitch / 2.0, chip_tang_span / 4.0)
            t_chip = -t_mag if t_launch < 0.0 else +t_mag
        else:
            t_chip = 0.0

        if no_chip:
            n_end = 0.0 if port_count == 2 else chip_half_n
        else:
            n_end = chip_half_n + cav_clr

        n_hi = n_inner - launch_clr
        n_lo = chip_half_n + bonding_clr
        dt = abs(t_launch - t_chip)
        available = n_hi - n_lo

        if dt < 1e-9:
            nt_pts = [(n_launch, t_launch), (n_end, t_chip)]
        elif available >= dt - 1e-9:
            n_mid = (n_hi + n_lo) / 2.0
            nt_pts = [
                (n_launch, t_launch),
                (n_mid + dt / 2.0, t_launch),
                (n_mid - dt / 2.0, t_chip),
                (n_end, t_chip),
            ]
        elif available > 1e-9:
            m = available / 2.0
            n_mid = (n_hi + n_lo) / 2.0
            step_sign = 1.0 if t_chip > t_launch else -1.0
            nt_pts = [
                (n_launch, t_launch),
                (n_hi, t_launch),
                (n_mid, t_launch + step_sign * m),
                (n_mid, t_chip - step_sign * m),
                (n_lo, t_chip),
                (n_end, t_chip),
            ]
        else:
            n_mid = (n_hi + n_lo) / 2.0
            nt_pts = [
                (n_launch, t_launch),
                (n_mid, t_launch),
                (n_mid, t_chip),
                (n_end, t_chip),
            ]

        ox, oy = to_xy(side, n_origin, t_launch)
        lx, ly = to_xy(side, n_launch, t_launch)
        ix_p, iy_p = to_xy(side, n_inner, t_launch)
        fx, fy = to_xy(side, n_finger, t_chip)
        cpx, cpy = to_xy(side, n_chip_pad, t_chip)
        cex, cey = to_xy(side, n_chip_edge, t_chip)
        waypoints = tuple(to_xy(side, n_val, t_val) for n_val, t_val in nt_pts)

        ports.append(_FallbackPortSpec(
            port_id=idx,
            designator=f"J{idx}",
            side=side,
            x=ox,
            y=oy,
            angle_deg=angle_deg,
            inboard_dir=inboard_dir,
            launch_x=lx,
            launch_y=ly,
            inner_x=ix_p,
            inner_y=iy_p,
            finger_x=fx,
            finger_y=fy,
            chip_pad_x=cpx,
            chip_pad_y=cpy,
            chip_edge_x=cex,
            chip_edge_y=cey,
            fanout_waypoints=waypoints,
        ))
    return ports


def _get_port_layout(values: Dict[str, float]) -> Sequence[Any]:
    from . import smp

    if hasattr(smp, "port_layout"):
        return list(smp.port_layout(values))
    return _fallback_port_layout(values)


def _dedup_points(points: Sequence[Tuple[float, float]],
                  closed: bool = True,
                  tol: float = 1e-5) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    for pt in points:
        if not out or math.hypot(pt[0] - out[-1][0], pt[1] - out[-1][1]) > tol:
            out.append((float(pt[0]), float(pt[1])))
    if closed:
        while len(out) > 2 and math.hypot(out[0][0] - out[-1][0], out[0][1] - out[-1][1]) <= tol:
            out.pop()
    return out


def _signed_area(points: Sequence[Tuple[float, float]]) -> float:
    n = len(points)
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * area


def _offset_polyline(
    waypoints: Sequence[Tuple[float, float]],
    offset: float,
    side_sign: float,
) -> List[Tuple[float, float]]:
    """Exact mitered parallel offset of a polyline.

    `side_sign > 0` offsets to the RIGHT of the directed polyline (`(dy, -dx)`);
    `side_sign < 0` offsets to the LEFT (`(-dy, dx)`).
    """
    pts = _dedup_points(waypoints, closed=False, tol=1e-9)
    if len(pts) < 2:
        return list(pts)

    normals: List[Tuple[float, float]] = []
    for i in range(len(pts) - 1):
        dx = pts[i + 1][0] - pts[i][0]
        dy = pts[i + 1][1] - pts[i][1]
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-12:
            normals.append((0.0, 0.0))
        elif side_sign > 0.0:
            normals.append((dy / seg_len, -dx / seg_len))
        else:
            normals.append((-dy / seg_len, dx / seg_len))

    out: List[Tuple[float, float]] = [
        (pts[0][0] + offset * normals[0][0], pts[0][1] + offset * normals[0][1])
    ]
    for i in range(1, len(pts) - 1):
        u0 = normals[i - 1]
        u1 = normals[i]
        denom = 1.0 + u0[0] * u1[0] + u0[1] * u1[1]
        if denom < 1e-6:
            out.append((pts[i][0] + offset * u0[0], pts[i][1] + offset * u0[1]))
            out.append((pts[i][0] + offset * u1[0], pts[i][1] + offset * u1[1]))
        else:
            mx = offset * (u0[0] + u1[0]) / denom
            my = offset * (u0[1] + u1[1]) / denom
            out.append((pts[i][0] + mx, pts[i][1] + my))
    out.append((pts[-1][0] + offset * normals[-1][0], pts[-1][1] + offset * normals[-1][1]))
    return out


def _board_corner_points(
    cx: float,
    cy: float,
    arrive_horizontal: bool,
    half_l: float,
    half_s: float,
    pcb_r: float,
    screw_u: float,
    screw_v: float,
    screw_block_s: float,
) -> List[Tuple[float, float]]:
    """Exact match for `AddPlaneCorner` / `AddCorner` in GenerateFromParams.pas."""
    sx = 1.0 if cx > 0.0 else -1.0
    sy = 1.0 if cy > 0.0 else -1.0
    if screw_block_s > 0.0 and abs(abs(cx) - half_l) < 1e-4 and abs(abs(cy) - half_s) < 1e-4:
        xn = sx * (abs(screw_u) - screw_block_s)
        yn = sy * (abs(screw_v) - screw_block_s)
        if arrive_horizontal:
            return [(xn, cy), (xn, yn), (cx, yn)]
        return [(cx, yn), (xn, yn), (xn, cy)]
    if pcb_r > 0.0 and abs(abs(cx) - half_l) < 1e-4 and abs(abs(cy) - half_s) < 1e-4:
        cu = cx - sx * pcb_r
        cv = cy - sy * pcb_r
        pts: List[Tuple[float, float]] = []
        for k in range(9):
            theta = (math.pi / 2.0) * (k if arrive_horizontal else (8 - k)) / 8.0
            pts.append((cu + sx * pcb_r * math.sin(theta), cv + sy * pcb_r * math.cos(theta)))
        return pts
    return [(cx, cy)]


def _perimeter_coord(port: Any, half_l: float, half_s: float) -> float:
    """CCW perimeter coordinate from `(-half_l, -half_s)`."""
    if port.side == "-y":
        return port.x + half_l
    if port.side == "+x":
        return 2.0 * half_l + (port.y + half_s)
    if port.side == "+y":
        return 2.0 * half_l + 2.0 * half_s + (half_l - port.x)
    return 4.0 * half_l + 2.0 * half_s + (half_s - port.y)


def _port_board_point(port: Any, half_l: float, half_s: float) -> Tuple[float, float]:
    if port.side == "-x":
        return (-half_l, port.y)
    if port.side == "+x":
        return (half_l, port.y)
    if port.side == "-y":
        return (port.x, -half_s)
    return (port.x, half_s)


def _port_edge_chain(
    port: Any,
    side_sign: float,
    half_l: float,
    half_s: float,
    gnd_inner: float,
    void_r: float,
    slot_half: float,
    land_half: float,
    pull_edge: float,
    pull_reach: float,
) -> List[Tuple[float, float]]:
    """Boundary chain along one side of a port from the board edge to the inner end.

    `side_sign = +1.0` follows the RIGHT side looking inboard (port A's side
    facing the next port CCW); `side_sign = -1.0` follows the LEFT side (port B's
    side facing the previous port CW).
    """
    ox, oy = float(port.x), float(port.y)
    ix, iy = float(port.inboard_dir[0]), float(port.inboard_dir[1])
    if side_sign > 0.0:
        sx, sy = iy, -ix
    else:
        sx, sy = -iy, ix

    def to_world(n_loc: float, t_loc: float) -> Tuple[float, float]:
        return (ox + n_loc * ix + t_loc * sx, oy + n_loc * iy + t_loc * sy)

    def to_local(wx: float, wy: float) -> Tuple[float, float]:
        dx, dy = wx - ox, wy - oy
        return (dx * ix + dy * iy, dx * sx + dy * sy)

    chain: List[Tuple[float, float]] = [_port_board_point(port, half_l, half_s)]

    # Anti-pad circular arc from back of void (theta = pi) to escape slot mouth.
    x_slot = math.sqrt(max(0.0, void_r * void_r - slot_half * slot_half))
    theta_slot = math.atan2(slot_half, x_slot)
    for i in range(VOID_STEPS + 1):
        theta = math.pi + (theta_slot - math.pi) * i / VOID_STEPS
        chain.append(to_world(void_r * math.cos(theta), void_r * math.sin(theta)))

    chain.append(to_world(land_half, slot_half))

    has_pull = (
        pull_edge > gnd_inner
        and pull_edge < slot_half
        and pull_reach > land_half
    )
    n_start = pull_reach if has_pull else land_half

    # Compute exact mitered offset of the fanout polyline on this side.
    raw_offset = _offset_polyline(port.fanout_waypoints, gnd_inner, side_sign)
    local_offset = [to_local(px, py) for px, py in raw_offset]

    # Join launch keep-out cleanly to the offset polyline without backtracking
    # if an inside 45 deg miter pulls O_1 slightly outboard of n_start.
    if len(local_offset) >= 2 and local_offset[1][0] < n_start - 1e-6 and len(local_offset) >= 3:
        n1, t1 = local_offset[1]
        n2, t2 = local_offset[2]
        dn = n2 - n1
        dt = t2 - t1
        if abs(dn) > 1e-9:
            t_at_start = t1 + dt * (n_start - n1) / dn
            if has_pull:
                if t_at_start <= pull_edge + 1e-9:
                    chain.append(to_world(land_half, pull_edge))
                    chain.append(to_world(pull_reach, pull_edge))
                    chain.append(to_world(n_start, max(t_at_start, gnd_inner)))
                elif abs(dt) > 1e-9:
                    n_at_pull = n1 + dn * (pull_edge - t1) / dt
                    if n_at_pull >= land_half - 1e-9:
                        chain.append(to_world(land_half, pull_edge))
                        chain.append(to_world(max(n_at_pull, land_half), pull_edge))
                    else:
                        t_at_land = t1 + dt * (land_half - n1) / dn
                        chain.append(to_world(land_half, max(t_at_land, pull_edge)))
                else:
                    chain.append(to_world(land_half, pull_edge))
                    chain.append(to_world(pull_reach, pull_edge))
            else:
                if t_at_start <= slot_half + 1e-9:
                    chain.append(to_world(land_half, max(t_at_start, gnd_inner)))
                elif abs(dt) > 1e-9:
                    n_at_slot = n1 + dn * (slot_half - t1) / dt
                    chain.append(to_world(max(n_at_slot, land_half), slot_half))
            for px, py in raw_offset[2:]:
                chain.append((px, py))
            return _dedup_points(chain, closed=False)

    if has_pull:
        chain.append(to_world(land_half, pull_edge))
        chain.append(to_world(pull_reach, pull_edge))
        chain.append(to_world(pull_reach, gnd_inner))
    else:
        chain.append(to_world(land_half, gnd_inner))

    for (n_val, _t_val), (px, py) in zip(local_offset[1:], raw_offset[1:]):
        if n_val >= n_start - 1e-6:
            chain.append((px, py))
    return _dedup_points(chain, closed=False)


def _point_to_segment_dist(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float,
) -> float:
    dx, dy = x2 - x1, y2 - y1
    seg_sq = dx * dx + dy * dy
    if seg_sq < 1e-18:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _build_package_regions(
    ports: Sequence[Any],
    half_l: float,
    half_s: float,
    inner_half_l: float,
    inner_half_s: float,
    pcb_r: float,
    screw_u: float,
    screw_v: float,
    screw_block_s: float,
    gnd_inner: float,
    void_r: float,
    slot_half: float,
    land_half: float,
    pull_edge: float,
    pull_reach: float,
    no_chip: bool,
) -> List[List[Tuple[float, float]]]:
    """Decompose the 4-sided top ground plane into N hole-free CCW sectors."""
    ordered = sorted(ports, key=lambda p: _perimeter_coord(p, half_l, half_s))
    n_ports = len(ordered)
    corner_between = {
        ("-y", "+x"): (+half_l, -half_s, True, +inner_half_l, -inner_half_s),
        ("+x", "+y"): (+half_l, +half_s, False, +inner_half_l, +inner_half_s),
        ("+y", "-x"): (-half_l, +half_s, True, -inner_half_l, +inner_half_s),
        ("-x", "-y"): (-half_l, -half_s, False, -inner_half_l, -inner_half_s),
    }

    regions: List[List[Tuple[float, float]]] = []
    for i in range(n_ports):
        port_a = ordered[i]
        port_b = ordered[(i + 1) % n_ports]
        chain_a = _port_edge_chain(
            port_a, +1.0, half_l, half_s, gnd_inner, void_r, slot_half,
            land_half, pull_edge, pull_reach,
        )
        chain_b = _port_edge_chain(
            port_b, -1.0, half_l, half_s, gnd_inner, void_r, slot_half,
            land_half, pull_edge, pull_reach,
        )

        poly: List[Tuple[float, float]] = [chain_a[0]]
        if port_a.side != port_b.side:
            cx, cy, arrive_h, icx, icy = corner_between[(port_a.side, port_b.side)]
            poly.extend(_board_corner_points(
                cx, cy, arrive_h, half_l, half_s, pcb_r, screw_u, screw_v, screw_block_s,
            ))
        poly.extend(chain_b)
        if port_a.side != port_b.side:
            _cx, _cy, _ah, icx, icy = corner_between[(port_a.side, port_b.side)]
            poly.append((icx, icy))
        poly.extend(reversed(chain_a[1:]))
        poly = _dedup_points(poly, closed=True)
        if _signed_area(poly) < 0.0:
            poly.reverse()
        regions.append(poly)

    if no_chip and inner_half_l > gnd_inner + 0.05 and inner_half_s > gnd_inner + 0.05:
        il = inner_half_l - gnd_inner
        is_ = inner_half_s - gnd_inner
        regions.append([(-il, -is_), (il, -is_), (il, is_), (-il, is_)])

    return regions


def _build_chip_copper(
    ports: Sequence[Any],
    chip_half_l: float,
    chip_half_s: float,
    chip_trace: float,
    chip_gap: float,
) -> Tuple[List[Tuple[float, float, float, float, float]], List[List[Tuple[float, float]]]]:
    """4-sided die launch stubs and single-contour notched coplanar ground."""
    from . import constraints

    copper_l = chip_half_l - constraints.CHIP_COPPER_INSET
    copper_s = chip_half_s - constraints.CHIP_COPPER_INSET
    gnd_inner = chip_trace / 2.0 + chip_gap

    # Cap stub length so perpendicular notches near corners never collide.
    max_t_x = max((abs(p.chip_edge_y) for p in ports if p.side in ("-x", "+x")), default=0.0)
    max_t_y = max((abs(p.chip_edge_x) for p in ports if p.side in ("-y", "+y")), default=0.0)
    safe_stub_x = copper_l - (max_t_y + 2.0 * gnd_inner + 0.05) if max_t_y > 0 else copper_l * 0.4
    safe_stub_y = copper_s - (max_t_x + 2.0 * gnd_inner + 0.05) if max_t_x > 0 else copper_s * 0.4
    stub_len = min(CHIP_STUB_LENGTH, 0.35 * min(copper_l, copper_s), safe_stub_x, safe_stub_y)
    stub_len = max(0.35, stub_len)
    notch_depth = stub_len + gnd_inner

    traces: List[Tuple[float, float, float, float, float]] = []
    for p in ports:
        ix, iy = float(p.inboard_dir[0]), float(p.inboard_dir[1])
        x1, y1 = float(p.chip_edge_x), float(p.chip_edge_y)
        x2, y2 = x1 + stub_len * ix, y1 + stub_len * iy
        traces.append((x1, y1, x2, y2, chip_trace))

    # Build one single hole-free CCW polygon around the die copper perimeter
    # with rectangular CPW clearance notches bitten out at every launch stub.
    poly: List[Tuple[float, float]] = []

    # Bottom edge (-y): x from -copper_l to +copper_l
    poly.append((-copper_l, -copper_s))
    for p in sorted((p for p in ports if p.side == "-y"), key=lambda p: p.chip_edge_x):
        tx = float(p.chip_edge_x)
        poly.extend([
            (tx - gnd_inner, -copper_s),
            (tx - gnd_inner, -copper_s + notch_depth),
            (tx + gnd_inner, -copper_s + notch_depth),
            (tx + gnd_inner, -copper_s),
        ])

    # Right edge (+x): y from -copper_s to +copper_s
    poly.append((copper_l, -copper_s))
    for p in sorted((p for p in ports if p.side == "+x"), key=lambda p: p.chip_edge_y):
        ty = float(p.chip_edge_y)
        poly.extend([
            (copper_l, ty - gnd_inner),
            (copper_l - notch_depth, ty - gnd_inner),
            (copper_l - notch_depth, ty + gnd_inner),
            (copper_l, ty + gnd_inner),
        ])

    # Top edge (+y): x from +copper_l down to -copper_l
    poly.append((copper_l, copper_s))
    for p in sorted((p for p in ports if p.side == "+y"), key=lambda p: -p.chip_edge_x):
        tx = float(p.chip_edge_x)
        poly.extend([
            (tx + gnd_inner, copper_s),
            (tx + gnd_inner, copper_s - notch_depth),
            (tx - gnd_inner, copper_s - notch_depth),
            (tx - gnd_inner, copper_s),
        ])

    # Left edge (-x): y from +copper_s down to -copper_s
    poly.append((-copper_l, copper_s))
    for p in sorted((p for p in ports if p.side == "-x"), key=lambda p: -p.chip_edge_y):
        ty = float(p.chip_edge_y)
        poly.extend([
            (-copper_l, ty + gnd_inner),
            (-copper_l + notch_depth, ty + gnd_inner),
            (-copper_l + notch_depth, ty - gnd_inner),
            (-copper_l, ty - gnd_inner),
        ])

    poly = _dedup_points(poly, closed=True)
    return traces, [poly]


def _build_multiport_vias(
    ports: Sequence[Any],
    package_traces: Sequence[Tuple[float, float, float, float, float]],
    params: Dict[str, float],
) -> Tuple[List[Tuple[float, float]], List[Tuple[float, float]]]:
    """Flanking via fences along all N CPW traces + symmetric 2D ground stitching."""
    from . import constraints, smp

    if params.get("vias_off", 0.0) > 0.5:
        return [], []

    via_dia = float(params.get("via_diameter", 0.3))
    via_step = float(params.get("via_max_spacing", 0.8))
    via_clear = float(params.get("via_gnd_clearance", 0.15))
    via_min_gap = float(params.get("via_min_spacing", 0.2))
    if via_step <= 0.0:
        return [], []

    half_l = float(params.get("pcb_length", 50.0)) / 2.0
    half_s = float(params.get("pcb_side", 25.0)) / 2.0
    pcb_r = float(params.get("pcb_corner_radius", 0.0))
    trace = float(params.get("cpw_trace_width", 0.2))
    gap = float(params.get("pcb_cpw_gap", 0.27))
    corridor = trace / 2.0 + gap + via_clear
    fence_offset = corridor + via_dia / 2.0

    no_chip = params.get("no_chip", 0.0) > 0.5
    cav_half_l = 0.0 if no_chip else float(params.get("cavity_length", params.get("chip_length", 6.3))) / 2.0
    cav_half_s = 0.0 if no_chip else float(params.get("cavity_side", params.get("chip_side", 6.3))) / 2.0

    screws_on = params.get("screws_on", 0.0) > 0.5
    screw_inset = float(params.get("screw_inset", 3.5))
    screw_u = half_l - screw_inset
    screw_v = half_s - screw_inset
    screw_keep_r = float(params.get("screw_keepout_diameter", 3.0)) / 2.0 if screws_on else 0.0

    void_r = float(params.get("smp_void_r", smp.VOID_RADIUS))
    land_half = float(params.get("smp_land_half", smp.GROUND_LAND_HALF))
    slot_half = float(params.get("smp_slot_half", smp.SLOT_HALF_U))
    launch_clr = float(params.get("launch_clearance", constraints.DEFAULT_LAUNCH_CLEARANCE))
    sig_half_w = float(params.get("smp_sig_half_w", smp.SIGNAL_HALF_W))
    sig_v = float(params.get("smp_sig_v", smp.SIGNAL_V))
    sig_half_l = float(params.get("smp_sig_half_l", smp.SIGNAL_HALF_L))
    pull_edge = sig_half_w + launch_clr if sig_half_w > 0.0 else 0.0
    pull_reach = sig_v + sig_half_l + launch_clr if sig_half_w > 0.0 else 0.0

    edge_pad = via_dia / 2.0 + via_min_gap - _GAP_TOLERANCE
    trace_reach = corridor + via_dia / 2.0 - _GAP_TOLERANCE
    void_reach = void_r + edge_pad
    screw_reach = screw_keep_r + edge_pad
    via_box = via_dia + via_min_gap - _GAP_TOLERANCE
    cell_size = max(via_box, 1e-3)
    buckets: Dict[Tuple[int, int], List[Tuple[float, float]]] = {}

    def record_via(x: float, y: float) -> None:
        key = (int(math.floor(x / cell_size)), int(math.floor(y / cell_size)))
        buckets.setdefault(key, []).append((x, y))

    def clear_of_edge(pos: float, half: float) -> bool:
        return abs(pos) + edge_pad <= half

    def site_ok(x: float, y: float) -> bool:
        if not (clear_of_edge(x, half_l) and clear_of_edge(y, half_s)):
            return False
        if pcb_r > 0.0 and abs(x) > half_l - pcb_r and abs(y) > half_s - pcb_r:
            reach = math.hypot(abs(x) - (half_l - pcb_r), abs(y) - (half_s - pcb_r))
            if reach + edge_pad > pcb_r:
                return False
        if (cav_half_l > 0.0 or cav_half_s > 0.0):
            if abs(x) < cav_half_l + edge_pad and abs(y) < cav_half_s + edge_pad:
                return False
        if screw_keep_r > 0.0:
            if math.hypot(abs(x) - screw_u, abs(y) - screw_v) < screw_reach:
                return False
        for x1, y1, x2, y2, _w in package_traces:
            if _point_to_segment_dist(x, y, x1, y1, x2, y2) < trace_reach:
                return False
        for p in ports:
            dx, dy = x - p.x, y - p.y
            if dx * dx + dy * dy < void_reach * void_reach:
                return False
            ix, iy = p.inboard_dir
            n_loc = dx * ix + dy * iy
            t_loc = abs(-dx * iy + dy * ix)
            if n_loc >= 0.0:
                if n_loc < land_half + edge_pad and t_loc < slot_half + edge_pad:
                    return False
                if pull_edge > 0.0 and n_loc < pull_reach + edge_pad and t_loc < pull_edge + edge_pad:
                    return False
        cx = int(math.floor(x / cell_size))
        cy = int(math.floor(y / cell_size))
        for dx_c in (-1, 0, 1):
            for dy_c in (-1, 0, 1):
                for px, py in buckets.get((cx + dx_c, cy + dy_c), ()):
                    if abs(x - px) <= via_box and abs(y - py) <= via_box:
                        return False
        return True

    # Pass 1: flanking via fences along both sides of every port's CPW polyline.
    shield_vias: List[Tuple[float, float]] = []
    for p in ports:
        for side_sign in (+1.0, -1.0):
            fence_line = _offset_polyline(p.fanout_waypoints, fence_offset, side_sign)
            accum = 0.0
            for i in range(len(fence_line) - 1):
                x1, y1 = fence_line[i]
                x2, y2 = fence_line[i + 1]
                seg_len = math.hypot(x2 - x1, y2 - y1)
                if seg_len < 1e-9:
                    continue
                ux, uy = (x2 - x1) / seg_len, (y2 - y1) / seg_len
                s = 0.0 if accum == 0.0 else (via_step - accum)
                while s <= seg_len + 1e-9:
                    vx = x1 + ux * min(s, seg_len)
                    vy = y1 + uy * min(s, seg_len)
                    if site_ok(vx, vy):
                        record_via(vx, vy)
                        shield_vias.append((vx, vy))
                    s += via_step
                accum = (accum + seg_len) % via_step

    # Pass 2: symmetric 2D staggered ground-plane stitching lattice.
    stitch_vias: List[Tuple[float, float]] = []
    k = 0
    while True:
        row_y = k * via_step
        if not clear_of_edge(row_y, half_s):
            break
        row_shift = (via_step / 2.0) if (k % 2 == 1) else 0.0
        col_x = row_shift
        while clear_of_edge(col_x, half_l):
            xs = (col_x,) if col_x == 0.0 else (col_x, -col_x)
            ys = (row_y,) if row_y == 0.0 else (row_y, -row_y)
            for vx in xs:
                for vy in ys:
                    if site_ok(vx, vy):
                        record_via(vx, vy)
                        stitch_vias.append((vx, vy))
            col_x += via_step
        k += 1

    return shield_vias, stitch_vias


def build_ports_plan(values: Dict[str, float], params: Dict[str, float]) -> Dict[str, Any]:
    """Complete precomputed geometry for a 4-sided multi-port board."""
    from . import constraints, smp

    ports = list(_get_port_layout(values))
    port_count = len(ports)
    half_l = float(params.get("pcb_length", values.get("pcb_length", 50.0))) / 2.0
    half_s = float(params.get("pcb_side", values.get("pcb_side", 25.0))) / 2.0
    pcb_r = float(params.get("pcb_corner_radius", 0.0))
    trace = float(params.get("cpw_trace_width", values.get("cpw_trace_width", 0.2)))
    gap = float(params["pcb_cpw_gap"])
    gnd_inner = trace / 2.0 + gap

    no_chip = params.get("no_chip", values.get("no_chip", 0.0)) > 0.5
    chip_half_l = float(params.get("chip_length", values.get("chip_length", 6.3))) / 2.0
    chip_half_s = float(params.get("chip_side", values.get("chip_side", 6.3))) / 2.0
    if no_chip:
        inner_half_l, inner_half_s = chip_half_l, chip_half_s
    else:
        inner_half_l = float(params.get("cavity_length", chip_half_l * 2.0)) / 2.0
        inner_half_s = float(params.get("cavity_side", chip_half_s * 2.0)) / 2.0

    screws_on = params.get("screws_on", values.get("screws_on", 0.0)) > 0.5
    screw_inset = float(params.get("screw_inset", values.get("screw_inset", 3.5)))
    screw_u = half_l - screw_inset
    screw_v = half_s - screw_inset
    screw_keep_r = float(params.get("screw_keepout_diameter", 3.0)) / 2.0 if screws_on else 0.0
    screw_block_s = screw_keep_r + _SCREW_BLOCK_MARGIN if screws_on else 0.0

    void_r = float(params.get("smp_void_r", smp.VOID_RADIUS))
    slot_half = float(params.get("smp_slot_half", smp.SLOT_HALF_U))
    land_half = float(params.get("smp_land_half", smp.GROUND_LAND_HALF))
    launch_clr = float(params.get("launch_clearance", constraints.DEFAULT_LAUNCH_CLEARANCE))
    sig_half_w = float(params.get("smp_sig_half_w", smp.SIGNAL_HALF_W))
    sig_v = float(params.get("smp_sig_v", smp.SIGNAL_V))
    sig_half_l = float(params.get("smp_sig_half_l", smp.SIGNAL_HALF_L))
    pull_edge = sig_half_w + launch_clr if sig_half_w > 0.0 else 0.0
    pull_reach = sig_v + sig_half_l + launch_clr if sig_half_w > 0.0 else 0.0

    package_traces: List[Tuple[float, float, float, float, float]] = []
    for p in ports:
        wps = p.fanout_waypoints
        for i in range(len(wps) - 1):
            x1, y1 = wps[i]
            x2, y2 = wps[i + 1]
            if math.hypot(x2 - x1, y2 - y1) > 1e-9:
                package_traces.append((float(x1), float(y1), float(x2), float(y2), trace))

    package_regions = _build_package_regions(
        ports, half_l, half_s, inner_half_l, inner_half_s, pcb_r,
        screw_u, screw_v, screw_block_s, gnd_inner, void_r, slot_half,
        land_half, pull_edge, pull_reach, no_chip,
    )

    if no_chip:
        chip_traces: List[Tuple[float, float, float, float, float]] = []
        chip_regions: List[List[Tuple[float, float]]] = []
    else:
        chip_trace = float(params.get("chip_trace_width", trace))
        chip_gap = float(params["chip_cpw_gap"])
        chip_traces, chip_regions = _build_chip_copper(
            ports, chip_half_l, chip_half_s, chip_trace, chip_gap,
        )

    shield_vias, stitch_vias = _build_multiport_vias(ports, package_traces, params)

    return {
        "port_count": port_count,
        "ports": ports,
        "package_traces": package_traces,
        "package_regions": package_regions,
        "chip_traces": chip_traces,
        "chip_regions": chip_regions,
        "shield_vias": shield_vias,
        "stitch_vias": stitch_vias,
    }


def _fmt_mm(val: float) -> str:
    return f"{val:.6f}"


def format_ports_file(plan: Dict[str, Any]) -> str:
    """Serialize a multi-port plan into the flat pipe-delimited `ports.txt` format."""
    lines = [
        "# multi-port PCB layout, millimetres, relative to board centre",
        "# port|designator|side|origin_x|origin_y|rotation_deg|inboard_dx|inboard_dy|launch_x|launch_y",
        "# trace|board|x1|y1|x2|y2|width",
        "# region|board|x1,y1,x2,y2,...",
        "# via|kind|x|y",
    ]
    for p in plan["ports"]:
        lines.append(
            f"port|{p.designator}|{p.side}|{_fmt_mm(p.x)}|{_fmt_mm(p.y)}|"
            f"{_fmt_mm(p.angle_deg)}|{_fmt_mm(p.inboard_dir[0])}|{_fmt_mm(p.inboard_dir[1])}|"
            f"{_fmt_mm(p.launch_x)}|{_fmt_mm(p.launch_y)}"
        )
    for x1, y1, x2, y2, w in plan["package_traces"]:
        lines.append(
            f"trace|package|{_fmt_mm(x1)}|{_fmt_mm(y1)}|{_fmt_mm(x2)}|{_fmt_mm(y2)}|{_fmt_mm(w)}"
        )
    for poly in plan["package_regions"]:
        coords = ",".join(f"{_fmt_mm(x)},{_fmt_mm(y)}" for x, y in poly)
        lines.append(f"region|package|{coords}")
    for x1, y1, x2, y2, w in plan["chip_traces"]:
        lines.append(
            f"trace|chip|{_fmt_mm(x1)}|{_fmt_mm(y1)}|{_fmt_mm(x2)}|{_fmt_mm(y2)}|{_fmt_mm(w)}"
        )
    for poly in plan["chip_regions"]:
        coords = ",".join(f"{_fmt_mm(x)},{_fmt_mm(y)}" for x, y in poly)
        lines.append(f"region|chip|{coords}")
    for vx, vy in plan["shield_vias"]:
        lines.append(f"via|shield|{_fmt_mm(vx)}|{_fmt_mm(vy)}")
    for vx, vy in plan["stitch_vias"]:
        lines.append(f"via|stitch|{_fmt_mm(vx)}|{_fmt_mm(vy)}")
    return "\n".join(lines) + "\n"


def write_ports_file(path: str, plan: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(format_ports_file(plan))


def read_ports_file(path: str) -> Dict[str, Any]:
    """Parse a `ports.txt` sidecar written by `write_ports_file`."""
    ports: List[Dict[str, Any]] = []
    package_traces: List[Tuple[float, float, float, float, float]] = []
    package_regions: List[List[Tuple[float, float]]] = []
    chip_traces: List[Tuple[float, float, float, float, float]] = []
    chip_regions: List[List[Tuple[float, float]]] = []
    shield_vias: List[Tuple[float, float]] = []
    stitch_vias: List[Tuple[float, float]] = []

    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            fields = line.split("|")
            kind = fields[0]
            if kind == "port":
                ports.append({
                    "designator": fields[1],
                    "side": fields[2],
                    "x": float(fields[3]),
                    "y": float(fields[4]),
                    "angle_deg": float(fields[5]),
                    "inboard_dir": (float(fields[6]), float(fields[7])),
                    "launch_x": float(fields[8]),
                    "launch_y": float(fields[9]),
                })
            elif kind == "trace":
                rec = (float(fields[2]), float(fields[3]), float(fields[4]),
                       float(fields[5]), float(fields[6]))
                if fields[1] == "package":
                    package_traces.append(rec)
                elif fields[1] == "chip":
                    chip_traces.append(rec)
            elif kind == "region":
                nums = [float(v) for v in fields[2].split(",") if v != ""]
                poly = [(nums[i], nums[i + 1]) for i in range(0, len(nums), 2)]
                if fields[1] == "package":
                    package_regions.append(poly)
                elif fields[1] == "chip":
                    chip_regions.append(poly)
            elif kind == "via":
                pt = (float(fields[2]), float(fields[3]))
                if fields[1] == "shield":
                    shield_vias.append(pt)
                elif fields[1] == "stitch":
                    stitch_vias.append(pt)
    return {
        "port_count": len(ports),
        "ports": ports,
        "package_traces": package_traces,
        "package_regions": package_regions,
        "chip_traces": chip_traces,
        "chip_regions": chip_regions,
        "shield_vias": shield_vias,
        "stitch_vias": stitch_vias,
    }


# --- measuring the connector footprint --------------------------------


def measure_footprint(
    footprint: Optional[str] = None,
    library: Optional[str] = None,
    out: Optional[str] = None,
    log: Callable[[str], None] = logger.info,
) -> Tuple[bool, str]:
    """Read the connector footprint out of its library and record it.

    Run this when the connector changes, not on every sweep: it opens
    Altium, and its output is a source file that is committed. `design.smp`
    reads that file and derives everything the board around the launch is
    drawn from -- the envelope, the anti-pad, the escape slot.

    It exists because a PcbLib is a compiled compound document that only
    Altium can open. The alternative was reading numbers off a vendor
    drawing and retyping them, which is how this project ended up with a
    launch missing its anti-pad the first time.

    `footprint`, `library` and `out` default to the ones `design.smp`
    and `paths` name, which is what you want for a re-measure. Give
    `out` to size up a candidate connector without overwriting the one
    the boards are currently built from.

    Bootstrapping a connector that has never been measured means passing
    `footprint` explicitly: `design.smp` cannot be imported at all until
    the file this produces exists, which is the price of it having no
    second copy of the numbers to fall back on.
    """
    from .. import paths

    source = library or str(paths.ALTIUM_SMP_LIBRARY)
    if footprint is None:
        from . import smp

        footprint = smp.FOOTPRINT
    target = footprint
    if not os.path.isfile(source):
        return False, f"no connector library at {source}"

    with _one_at_a_time(log):
        # The measurer reads its inputs from the same parameter file as
        # everything else, so there is one wire format across this boundary
        # rather than a second one for this script alone.
        write_params(
            str(paths.ALTIUM_PARAMS_FILE), {},
            extra={
                "smp_library": source,
                "smp_footprint": target,
                "smp_measured": out or str(paths.ALTIUM_SMP_FOOTPRINT_FILE),
            },
        )

        log(f"Measuring {target} in {os.path.basename(source)}...")
        ok, report = run_script(
            str(paths.ALTIUM_FOOTPRINT_MEASURER), "MeasureFootprint",
            str(paths.ALTIUM_MEASURE_REPORT), log=log,
        )
        if not ok:
            return False, _describe(report, "Altium footprint measurement")

    log(
        f"Measured {report.get('pads', '?')} pads, "
        f"{report.get('copper_regions', '?')} copper shapes and "
        f"{report.get('bodies', '?')} 3D bodies into "
        f"{out or paths.ALTIUM_SMP_FOOTPRINT_FILE}."
    )
    return True, ""


# --- the per-combination stage ----------------------------------------

def generate_for_combo(
    combo_dir: str,
    values: Dict[str, float],
    materials: Optional[Dict[str, str]] = None,
    log: Callable[[str], None] = logger.info,
) -> Tuple[bool, str]:
    """Regenerate the boards for one combination and leave a copper.txt
    in `combo_dir`. Returns (ok, reason).

    Two Altium calls rather than one: the generator writes the boards,
    then the exporter reads them back and dumps their copper. Keeping
    them separate means a layout can be regenerated and inspected
    without an export, and -- more usefully when something breaks -- the
    report says which of the two failed.

    A failure here is returned rather than raised. One combination whose
    layout cannot be built should be recorded and skipped, exactly as a
    failed STEP already is, not abort the whole sweep.
    """
    from . import constraints
    from .. import paths

    # Cheaper to refuse here than to let Altium build a board that is
    # quietly wrong -- and the message names the parameter to change.
    materials = materials or {}
    reason = constraints.check_layout(values, materials.get("mat_pcb"), materials.get("mat_chip"))
    if reason:
        return False, f"layout cannot be built: {reason}"
    try:
        params = build_params(
            values,
            mat_pcb=materials.get("mat_pcb", "Rogers TMM 10i (tm)"),
            mat_chip=materials.get("mat_chip", "silicon"),
        )
    except (ValueError, KeyError) as exc:
        # One combination whose gap cannot be solved is that combination's
        # failure, not the run's: it used to escape as an exception and end
        # the whole sweep.
        return False, f"layout cannot be built: {exc}"
    from . import smp

    # Held from the parameter file to the copy out of generated/:
    # every file in between is shared with whichever job runs next.
    with _one_at_a_time(log):
        write_params(
            str(paths.ALTIUM_PARAMS_FILE), params,
            extra={
                "out_dir": str(paths.ALTIUM_OUT_DIR),
                # The launch is placed from the vendor library rather than
                # drawn, so the generator needs to be told where that library
                # is and which of its nine footprints this part is.
                "smp_library": str(paths.ALTIUM_SMP_LIBRARY),
                "smp_footprint": smp.FOOTPRINT,
            },
        )

        # The bond layout is computed once and shared: Altium places the pads
        # from it and HFSS builds the wires from it, so the two cannot drift
        # apart when a parameter changes.
        from . import bonds as bond_layout

        os.makedirs(paths.ALTIUM_OUT_DIR, exist_ok=True)
        bond_layout.write_file(
            str(paths.ALTIUM_BONDS_FILE),
            bond_layout.layout(values, params["pcb_cpw_gap"], params["chip_cpw_gap"],
                               params.get("chip_pad_gap")),
        )

        ports_file = paths.ALTIUM_OUT_DIR / "ports.txt"
        if _get_port_count(values) > 2:
            write_ports_file(str(ports_file), build_ports_plan(values, params))
        else:
            with contextlib.suppress(OSError):
                if ports_file.is_file():
                    ports_file.unlink()

        ok, report = run_script(
            str(paths.ALTIUM_GENERATOR), "GenerateFromParams",
            str(paths.ALTIUM_GENERATE_REPORT), log=log,
        )
        if not ok:
            return False, _describe(report, "Altium layout generation")

        incomplete = _missing_features(report)
        if incomplete:
            return False, f"Altium built an incomplete board: {incomplete}"

        ok, report = run_script(
            str(paths.ALTIUM_COPPER_EXPORTER), "ExportCopper",
            str(paths.ALTIUM_COPPER_REPORT), log=log,
        )
        if not ok:
            return False, _describe(report, "Altium copper export")

        source = paths.ALTIUM_OUT_DIR / "copper.txt"
        if not source.is_file():
            return False, "Altium reported success but wrote no copper.txt"

        os.makedirs(combo_dir, exist_ok=True)
        _keep_board(combo_dir)
        for name, path in (
            ("copper.txt", source),
            ("bonds.txt", paths.ALTIUM_BONDS_FILE),
            ("ports.txt", ports_file),
        ):
            if not os.path.isfile(path):
                continue
            with open(path, "r", encoding="utf-8") as src:
                content = src.read()
            with open(os.path.join(combo_dir, name), "w", encoding="utf-8") as dst:
                dst.write(content)
        destination = os.path.join(combo_dir, "copper.txt")

        # The copper belongs to this combination, so it is kept with it
        # rather than left in the shared output folder to be overwritten by
        # the next combination.
        log(f"Copper for this combination written to {destination}")
        return True, ""


# --- telling one board from another -----------------------------------
#
# A sweep over something the boards do not depend on -- the pedestal is
# box's, not the board's -- would otherwise have Altium draw the same two
# boards once per combination, a minute or more each. So a board is
# identified by everything that decides it, and a combination whose board
# is one already drawn copies that one's copper instead.

_PARAM_READ = re.compile(r"ParamOf\(\s*\w+\s*,\s*'(\w+)'")


def _names_the_generator_reads(script: str) -> set:
    """Every parameter GenerateFromParams.pas asks for by name.

    Read from the script itself rather than listed here, so a parameter
    the script starts using is part of the board's identity from then on
    without anyone having to remember to add it.
    """
    try:
        with open(script, encoding="utf-8", errors="replace") as handle:
            return set(_PARAM_READ.findall(handle.read()))
    except OSError:
        return set()


def _file_digest(path) -> str:
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        return ""


def board_fingerprint(values: Dict[str, float],
                      materials: Optional[Dict[str, str]] = None) -> Optional[str]:
    """What decides this combination's boards, as one string; None if unknown.

    The parameters the generator reads, after the same derivation
    `generate_for_combo` gives it (the solved CPW gaps, the die's opening);
    the bond layout, which is computed here rather than in Altium and also
    goes into bonds.txt; the connector footprint the script places; and
    the two scripts' own contents. Two combinations with the same
    fingerprint get the same copper.txt and bonds.txt.
    """
    from .. import paths
    from . import bonds as bond_layout, smp

    read = _names_the_generator_reads(str(paths.ALTIUM_GENERATOR))
    if not read:
        return None
    materials = materials or {}
    try:
        params = build_params(
            values,
            mat_pcb=materials.get("mat_pcb", "Rogers TMM 10i (tm)"),
            mat_chip=materials.get("mat_chip", "silicon"),
        )
        bond_list = bond_layout.layout(values, params["pcb_cpw_gap"], params["chip_cpw_gap"],
                               params.get("chip_pad_gap"))
    except Exception:
        return None
    identity = {
        "params": {name: params[name] for name in sorted(read) if name in params},
        "bonds": [[b.kind, b.pcb_x, b.pcb_y, b.chip_x, b.chip_y] for b in bond_list],
        "footprint": [str(paths.ALTIUM_SMP_LIBRARY), smp.FOOTPRINT],
        "scripts": [_file_digest(paths.ALTIUM_GENERATOR), _file_digest(paths.ALTIUM_COPPER_EXPORTER)],
    }
    if _get_port_count(values) > 2:
        ports = _get_port_layout(values)
        identity["ports"] = [
            [p.designator, p.side, p.x, p.y, p.angle_deg, list(p.fanout_waypoints)]
            for p in ports
        ]
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode("utf-8")).hexdigest()


def _keep_board(combo_dir: str) -> None:
    """Keep the package board Altium just saved with its combination.

    `generated/` is shared and rewritten by the next combination, so
    without this the only record of a board was its copper.txt -- enough
    for HFSS, not for sending the board to be made. The chip board is not
    kept: it stands in for a part that is bought.
    """
    from .. import paths

    source = paths.ALTIUM_OUT_DIR / "package.PcbDoc"
    if source.is_file():
        shutil.copyfile(source, os.path.join(combo_dir, "package.PcbDoc"))


def copy_layout(source_dir: str, combo_dir: str) -> bool:
    """Give `combo_dir` the copper.txt and bonds.txt already drawn in
    `source_dir`, and the board itself if it kept one. Returns False if
    the source has no copper to give."""
    if not os.path.isfile(os.path.join(source_dir, "copper.txt")):
        return False
    os.makedirs(combo_dir, exist_ok=True)
    board = os.path.join(source_dir, "package.PcbDoc")
    if os.path.isfile(board):
        shutil.copyfile(board, os.path.join(combo_dir, "package.PcbDoc"))
    for name in ("copper.txt", "bonds.txt", "ports.txt"):
        source = os.path.join(source_dir, name)
        if os.path.isfile(source):
            with open(source, "r", encoding="utf-8") as src:
                content = src.read()
            with open(os.path.join(combo_dir, name), "w", encoding="utf-8") as dst:
                dst.write(content)
    return True


def _missing_features(report: Dict[str, str]) -> str:
    """What the generator said it could not build, or "" if it built it all.

    `run_script` only answers "did the script reach its end", and the
    generator is written to reach its end whatever happens -- every
    feature is guarded separately precisely so that one failure does not
    take the rest of the board with it. That is the right behaviour for
    the script and the wrong place to stop reading.

    Written after a run where the parameter file, produced by a stale
    process, named no connector library. The generator said so --
    `smp_library=NOT_CONFIGURED`, `package_ports=NO_LAUNCH_PLACED` --
    saved a board with no launch on it, and the sweep carried that board
    forward without a word. It only surfaced two stages later, as a
    parse error with nothing to do with connectors.

    So: a board missing a feature is a failed combination, recorded and
    skipped like any other, rather than a model of something nobody
    meant to simulate.
    """
    problems = []

    ports_report = report.get("package_ports")
    if ports_report == "NO_LAUNCH_PLACED":
        why = report.get("smp_library") or report.get("smp_footprint") or "unknown"
        problems.append(f"no connector was placed ({why})")
    elif ports_report in ("FAIL", "NO_PORTS_FILE", "0"):
        problems.append(f"the connectors failed ({ports_report})")

    # A bare board (no_chip) deliberately has no die, opening or bonds:
    # the script reports those as "skipped", and only the board is held
    # to account.
    bare = report.get("no_chip") == "1"
    for key, feature in (
        ("package_body", "the package's copper"),
        ("chip_body", "the die's copper"),
        ("package_cavity", "the die's opening"),
        ("package_bond_pads", "the board's bond fingers"),
        ("chip_bond_pads", "the die's bond pads"),
    ):
        if bare and key != "package_body":
            continue
        value = report.get(key)
        if value is None:
            problems.append(f"{feature} was never reported on")
        elif value in ("FAIL", "0"):
            problems.append(f"{feature} failed")

    # With the corner screws on, the board needs its four holes.
    if report.get("screws_on") == "1":
        holes = report.get("package_screw_holes")
        if holes is None:
            problems.append("the screw holes were never reported on")
        elif holes != "4":
            problems.append("the screw holes failed")

    # The cavity is only a cutout if Altium agreed it was one. A Kind
    # that did not take leaves a plain copper region on the keep-out
    # layer, which looks like a cutout in the tree and is not one.
    if report.get("cavity_kind_readback") in ("WRONG", "unreadable"):
        problems.append("the die's opening is not the kind of region it was set to")

    return "; ".join(problems)


def _describe(report: Dict[str, str], what: str) -> str:
    """Turn a partial sentinel into a sentence worth reading on the run
    page. How far the script got is the only diagnostic Altium gives."""
    if not report:
        return f"{what} produced no output at all -- Altium may be showing a modal dialog."
    if report.get("error"):
        return f"{what} failed: {report['error']}"
    reached = ", ".join(f"{k}={v}" for k, v in report.items())
    return f"{what} did not finish. It got as far as: {reached}"


# --- fabrication outputs -------------------------------------------------

def export_manufacturing(pcbdoc: str, out_dir: str, name: str,
                         log: Callable[[str], None] = logger.info) -> Dict[str, str]:
    """Have Altium write the fabrication formats that only it writes --
    ODB++, IPC-2581 and a STEP of the bare board, and its own Gerber/drill
    set -- for `pcbdoc`, by running an Output Job in a throwaway project.

    Finished files land in `out_dir` as `<name>_pcb_odb.zip`,
    `<name>_pcb_ipc2581.xml`, `<name>_pcb.STEP` and `<name>_pcb_altium_fab.zip`
    (Altium's own Gerber and drill files, mask, paste and legend included).
    Returns {format: "ok" or the reason}; raises RuntimeError if the script
    did not run at all. A format Altium could not write is reported, not
    fatal: the rest of the set is still worth having.
    """
    from .. import paths
    from . import outjob

    os.makedirs(out_dir, exist_ok=True)
    work = os.path.join(out_dir, "_altium_export")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(os.path.join(work, "out"))
    # Altium opens a project of its own making, around a copy of the
    # board: the document is closed again afterwards, and this keeps the
    # combination's file out of it.
    board_copy = os.path.join(work, "package.PcbDoc")
    shutil.copyfile(pcbdoc, board_copy)
    project = os.path.join(work, "export.PrjPcb")
    job = os.path.join(work, "export.OutJob")
    with open(project, "w", encoding="utf-8", newline="") as f:
        f.write(outjob.project_text("package.PcbDoc", "export.OutJob"))
    with open(job, "w", encoding="utf-8", newline="") as f:
        f.write(outjob.text(os.path.join(work, "out")))
    write_params(str(paths.ALTIUM_MANUFACTURING_PARAMS), {}, extra={
        "pcb": board_copy, "project": project, "outjob": job,
    })
    with _one_at_a_time(log):
        ok, report = run_script(
            str(paths.ALTIUM_MANUFACTURING_EXPORTER), "ExportManufacturing",
            str(paths.ALTIUM_MANUFACTURING_REPORT), log=log,
        )
        if not ok:
            raise RuntimeError(_describe(report, "Altium fabrication export"))

    results = collect_outputs(work, out_dir, name)
    for key, state in results.items():
        log(f"Altium {key}: {state}")
    shutil.rmtree(work, ignore_errors=True)
    return results


def collect_outputs(work: str, out_dir: str, name: str) -> Dict[str, str]:
    """Sort what the Output Job wrote under `work` into the named files in
    `out_dir`. Returns {format: "ok" or "not written"}.

    Altium puts each output in its own folder under "Project Outputs for
    <project>" next to the project (whatever folder the job names is not
    used): ExportSTEP, Gerber, IPC2581, NC Drill and ODB.
    """
    import zipfile

    root = work
    for entry in os.listdir(work):
        if entry.lower().startswith("project outputs") and os.path.isdir(os.path.join(work, entry)):
            root = os.path.join(work, entry)
    sections = {entry.lower(): os.path.join(root, entry) for entry in os.listdir(root)
                if os.path.isdir(os.path.join(root, entry))}

    def files_in(section: str) -> List[str]:
        folder = sections.get(section)
        found = []
        if folder:
            for base, _dirs, names in os.walk(folder):
                found += [os.path.join(base, n) for n in names]
        return found

    def zip_of(destination: str, folders: List[str]) -> bool:
        members = []
        for folder in folders:
            for walked, _dirs, names in os.walk(folder):
                members += [os.path.join(walked, n) for n in names]
        if not members:
            return False
        temporary = destination + ".part"
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for full in members:
                archive.write(full, os.path.relpath(full, root))
        os.replace(temporary, destination)
        return True

    results: Dict[str, str] = {}
    steps = [f for f in files_in("exportstep") if f.lower().endswith((".step", ".stp"))]
    if steps:
        shutil.copyfile(max(steps, key=os.path.getsize), os.path.join(out_dir, f"{name}_pcb.STEP"))
    results["step"] = "ok" if steps else "not written"

    ipc = files_in("ipc2581")
    if ipc:
        shutil.copyfile(max(ipc, key=os.path.getsize), os.path.join(out_dir, f"{name}_pcb_ipc2581.xml"))
    results["ipc2581"] = "ok" if ipc else "not written"

    odb_folder = sections.get("odb")
    results["odb"] = "ok" if odb_folder and zip_of(os.path.join(out_dir, f"{name}_pcb_odb.zip"),
                                                    [odb_folder]) else "not written"

    fab = [sections[k] for k in ("gerber", "nc drill") if k in sections]
    results["fab"] = "ok" if fab and zip_of(os.path.join(out_dir, f"{name}_pcb_altium_fab.zip"),
                                             fab) else "not written"
    return results


def _head(path: str, size: int = 400) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(size)
    except OSError:
        return ""

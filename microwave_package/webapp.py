"""
Web UI for the eigenmode-analysis client pipeline: configure a parameter
sweep (reading available parameters straight from the shared SolidWorks
equations file), start or resume a run, and watch its live status --
STEP generation, AEDT build+queue, worker analysis, and the final plot
-- without touching a terminal.

Run with:
    python -m microwave_package.webapp
then open http://127.0.0.1:5000/

Each run's pipeline executes in a background thread inside this process
(see `_start_pipeline_thread`), so the page can poll its live progress;
closing the browser tab does NOT stop it -- only restarting this process
does (an interrupted run resumes from wherever it left off, same as the
CLI's --resume).
"""
from __future__ import annotations

import datetime as _dt
import glob
import itertools
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import traceback
from typing import Dict, Optional

import pandas as pd
from flask import (Flask, Response, jsonify, redirect, render_template, request,
                   send_file, send_from_directory, url_for)
from markupsafe import Markup

from ansys_analyze_common import queue_common

from . import paths, pipeline, pipeline_child
from .design import parameter_meta
from .design import equations as eq
from .design.sweep import SweepParameter, expand_values, split_swept_and_fixed
from .hfss import aedt_session, model_builder, registry, viewer_parts
from .hfss.driven import ports, tdr
from .hfss.driven import windows as fine_windows
# The chip |E| heatmap is an eigenmode picture end to end -- the export,
# the .fld files and the plot -- so the one route that shows it reaches
# into that solver directly rather than the registry pretending every
# solver has a view like it.
from .hfss.eigenmode import fields as eigenmode_fields
from .workflow import (compare, companion, cutlines, saved_compares, field_images, manufacturing, plotting, queue_hold, resilient_io,
                       run_facets, run_manager, smith, solver_status, tdr_queue)
from .workflow.run_manager import Run

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s", stream=sys.stdout)
logger = logging.getLogger("microwave_package")

app = Flask(__name__)


# -- display helpers -----------------------------------------------------
# The pipeline's internal stage names, mapped to something readable and a
# colour kind ("ok"/"busy"/"bad"/"muted") the .pill class understands.
_STAGE_DISPLAY = {
    "created": ("Created", "muted"),
    "eigenmodes": ("Solving eigenmodes first (step 1 of 2)", "busy"),
    "generating_and_queuing": ("Building geometry", "busy"),
    "geometry_ready": ("Waiting for the queue", "busy"),
    "monitoring": ("Analysing", "busy"),
    "postprocessing": ("Post-processing", "busy"),
    "waiting_for_worker": ("Waiting for the worker", "busy"),
    "solving_on_worker": ("Solving on the worker", "busy"),
    "plotting": ("Plotting results", "busy"),
    "complete": ("Complete", "ok"),
    "stopped": ("Stopped", "muted"),
    "error": ("Error", "bad"),
}


def _shown_run(run):
    """The part of a run whose progress the page shows right now.

    A run that asks for eigenmodes AND S-parameters is solved in two
    steps, eigenmodes first, and is one run to the person looking: while
    the first step is going the page shows that step's phases, and then
    its own.
    """
    if run.state.get("stage") == "eigenmodes":
        return companion.prerequisite_of(run) or run
    return run


_HFSS_PHASE_KEYS = frozenset({"model", "verify", "upload", "analysis", "download", "results"})


def _is_cad_pcb_only(run_or_settings) -> bool:
    settings = (run_or_settings.analysis_settings
                if hasattr(run_or_settings, "analysis_settings")
                else (run_or_settings or {}))
    return pipeline.is_cad_pcb_only(settings)


def _phase_states(run_or_settings, combo: dict) -> dict:
    settings = (run_or_settings.analysis_settings
                if hasattr(run_or_settings, "analysis_settings")
                else (run_or_settings or {}))
    use_altium = settings.get("use_altium", True)
    states = run_manager.phase_states(combo, use_altium)
    if pipeline.is_cad_pcb_only(settings):
        for key in _HFSS_PHASE_KEYS:
            states[key] = "skipped"
    return states


def _progress_for(state: dict, analysis_settings: Optional[dict] = None) -> Dict[str, object]:
    """Run progress, matching `run_manager.progress_of` for normal runs and
    hiding/skipping the HFSS phases for CAD+PCB-only (`skip_hfss`) runs."""
    if not pipeline.is_cad_pcb_only(analysis_settings):
        return run_manager.progress_of(state, analysis_settings)

    combos = state.get("combos", {})
    use_altium = (analysis_settings or {}).get("use_altium", True)
    counted = {key: {"done": 0, "running": 0, "waiting": 0, "failed": 0}
               for key in run_manager.PHASE_KEYS}
    done = failed = skipped = 0

    for combo in combos.values():
        states = _phase_states(analysis_settings, combo)
        overall = run_manager.combo_state(states)
        if overall == "skipped":
            skipped += 1
            continue
        for key, value in states.items():
            if value in counted[key]:
                counted[key][value] += 1
        if overall == "failed":
            failed += 1
        elif overall == "done":
            done += 1

    grand_total = len(combos)
    total = grand_total - skipped
    phases = [
        {
            "key": phase["key"], "label": phase["label"], "what": phase["what"],
            "parallel": bool(phase.get("parallel")), "total": total,
            **counted[phase["key"]],
            "pending": total - sum(counted[phase["key"]].values()),
        }
        for phase in run_manager.PHASES
        if phase["key"] not in _HFSS_PHASE_KEYS and (use_altium or phase["key"] != "layout")
    ]
    return {
        "total": total,
        "done": done,
        "failed": failed,
        "skipped": skipped,
        "pending": total - done - failed,
        "grand_total": grand_total,
        "phases": phases,
    }


def _is_complete(run) -> bool:
    if not _is_cad_pcb_only(run):
        return run.is_complete
    combos = run.state.get("combos", {})
    return bool(combos) and all(
        run_manager.combo_state(_phase_states(run, combo)) in ("done", "skipped")
        for combo in combos.values()
    )


def _stage_display(stage: Optional[str], failed: int = 0, *, cad_pcb_only: bool = False) -> dict:
    if cad_pcb_only:
        if stage == "complete":
            if failed:
                return {"label": f"Complete · CAD+PCB only · {failed} failed", "kind": "busy"}
            return {"label": "Complete · CAD+PCB only", "kind": "ok"}
        if stage == "generating_and_queuing":
            return {"label": "Building CAD & PCB", "kind": "busy"}
    label, kind = _STAGE_DISPLAY.get(
        stage, ((stage or "unknown").replace("_", " ").capitalize(), "muted")
    )
    # A finished run that lost some combinations is not a clean "Complete"
    # -- flag it amber so the pill does not read green over an all-red bar.
    if stage == "complete" and failed:
        return {"label": f"Complete · {failed} failed", "kind": "busy"}
    return {"label": label, "kind": kind}


# What a stalled run was doing, in words: its live stage, as the stage text says it.
_STALLED_WORDS = {
    "eigenmodes": "solving eigenmodes",
    "generating_and_queuing": "building geometry",
    "geometry_ready": "waiting for the queue",
    "monitoring": "analysing",
    "postprocessing": "post-processing",
    "waiting_for_worker": "waiting for the worker",
    "solving_on_worker": "solving on the worker",
    "plotting": "plotting results",
}


_LOOK_UP = object()


def _going(run_id: str, stage: Optional[str], elsewhere=_LOOK_UP) -> bool:
    """Whether a run is going: its stage is a live one, and something drives it --
    its pipeline thread in this process, or another live process holding its driver
    claim. `elsewhere` is the pid `_driven_elsewhere` found, when the caller already
    has it; otherwise it is looked up here.

    A run in a live stage that nothing drives is stalled: it is not going, whatever
    its stage says. The run list and the run page both decide with this one rule.
    """
    if stage not in run_manager.ACTIVE_STAGES:
        return False
    if elsewhere is _LOOK_UP:
        elsewhere = _driven_elsewhere(run_id)
    return _is_running(run_id) or bool(elsewhere)


def _run_stage_display(stage: Optional[str], failed: int, going: bool,
                       shown: Optional[str] = None, *, cad_pcb_only: bool = False) -> dict:
    """A run's stage pill. A live stage that nothing drives reads "Stalled", with
    the stage it was in; every other stage reads as `_stage_display` says.

    `shown` is the stage the page words (run_manager.displayed_stage): a run
    stored as "postprocessing" while its analyses are on the worker shows
    "Waiting for the worker" or "Solving on the worker". Stalling is still
    decided by the stored stage."""
    if shown is None:
        shown = stage
    if stage in run_manager.ACTIVE_STAGES and not going:
        return {"label": f"Stalled (was {_STALLED_WORDS[shown]})", "kind": "muted"}
    return _stage_display(shown, failed, cad_pcb_only=cad_pcb_only)


def _parse_dt(value):
    if isinstance(value, _dt.datetime):
        return value
    try:
        return _dt.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _run_id_dt(run_id: str):
    """The timestamp baked into a `run_YYYYmmdd_HHMMSS` id -- the fallback
    for runs whose config predates the stored `created_at`."""
    try:
        return _dt.datetime.strptime(run_id, "run_%Y%m%d_%H%M%S")
    except (TypeError, ValueError):
        return None


def _fmt_dt(dt) -> str:
    return dt.strftime("%d %b %Y, %H:%M").lstrip("0") if dt else ""


def _fmt_ago(dt) -> str:
    if not dt:
        return ""
    secs = max((_dt.datetime.now() - dt).total_seconds(), 0)
    if secs < 45:
        return "just now"
    if secs < 2700:
        return f"{round(secs / 60)} min ago"
    if secs < 86400:
        return f"{round(secs / 3600)} h ago"
    if secs < 2592000:
        return f"{round(secs / 86400)} d ago"
    return dt.strftime("%d %b %Y")


def _fmt_dur(delta) -> str:
    if not delta:
        return ""
    secs = int(delta.total_seconds())
    if secs < 60:
        return f"{secs}s"
    mins, secs = divmod(secs, 60)
    if mins < 60:
        return f"{mins}m"
    hrs, mins = divmod(mins, 60)
    if hrs < 24:
        return f"{hrs}h {mins}m"
    days, hrs = divmod(hrs, 24)
    return f"{days}d {hrs}h"


def _run_started(run):
    return _parse_dt(run.created_at) or _run_id_dt(run.run_id)


def _run_name(run) -> str:
    """What a run is called on the page: its label, or when it started."""
    return run.label or _fmt_dt(_run_started(run)) or run.run_id


# In-process registry of running pipeline threads, keyed by run_id -- so
# "resume" can tell whether a run is already active, and so a run
# survives navigating away from its status page.
_active_threads: Dict[str, threading.Thread] = {}
_stop_events: Dict[str, threading.Event] = {}


# The command that drives a run, given its id as the last argument. It runs in
# a process of its own (see pipeline_child.py): the build's native calls hold
# the interpreter lock, which would otherwise stop this web app answering.
PIPELINE_COMMAND = [sys.executable, "-m", "microwave_package.pipeline_child"]
_PACKAGE_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _start_pipeline_thread(run: Run) -> None:
    # Deliberately does not touch the share: a run has to be startable
    # with the queue offline, because the geometry is built here and
    # only the handoff needs the network.
    stop_event = threading.Event()
    _stop_events[run.run_id] = stop_event

    # Clear any error left over from a previous failed attempt at this
    # run, so a stale traceback doesn't linger on the page while this
    # (re)start is in progress.
    run.state.pop("error", None)
    run.save()

    def _target():
        # This thread only waits on the pipeline process. Waiting releases
        # the interpreter lock, so this thread costs the web app nothing.
        pipeline_child.clear_stop_request(run)
        process = subprocess.Popen(
            PIPELINE_COMMAND + [run.run_id], cwd=_PACKAGE_PARENT)
        while True:
            try:
                returncode = process.wait(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if stop_event.is_set():
                    open(os.path.join(run.run_dir, pipeline_child.STOP_FILE), "w").close()
        if returncode != 0:
            # The process records its own crashes; this catches one that
            # got no further than that (killed, or a crash of its own).
            current = Run.load(run.run_id)
            if current.state.get("stage") != "error":
                current.state["stage"] = "error"
                current.state["error"] = (
                    f"The pipeline process exited with code {returncode}. "
                    "Its console output is in the server's console.")
                current.save()

    thread = threading.Thread(target=_target, daemon=True, name=f"pipeline-{run.run_id}")
    _active_threads[run.run_id] = thread
    # A Driven run finishes its paired Eigenmode run first, on this same
    # thread -- so that one is being driven here too, and must say so.
    prerequisite = run.config.get(companion.EIGEN_LINK)
    if prerequisite:
        _active_threads[prerequisite] = thread
        _stop_events[prerequisite] = stop_event
    thread.start()


def _is_running(run_id: str) -> bool:
    thread = _active_threads.get(run_id)
    return thread is not None and thread.is_alive()


def _driven_elsewhere(run_id: str) -> Optional[int]:
    """The pid of another process on this machine that is driving the run
    -- the command line, or another copy of this app -- or None.

    _is_running only knows this process's own threads, so without this a
    run going on elsewhere looked idle here and offered a Resume that
    would have had two processes driving it at once.
    """
    if _is_running(run_id):
        return None
    return Run(run_id).driven_elsewhere()


def _is_stopping(run_id: str) -> bool:
    """Stop asked for, but the run has not got there yet.

    There is always a gap: none of SolidWorks, Altium or AEDT can be
    interrupted mid-call, so a stop lands when each of them next comes
    back. Worth saying on the page rather than leaving the button looking
    like it did nothing.
    """
    stop_event = _stop_events.get(run_id)
    if stop_event is not None and stop_event.is_set() and _is_running(run_id):
        return True
    # A run driven by a process that outlived this app: its stop is the file.
    return bool(_driven_elsewhere(run_id)) and os.path.exists(
        os.path.join(Run(run_id).run_dir, pipeline_child.STOP_FILE))


_XML_DECLARATION = re.compile(r"^\s*<\?xml.*?\?>\s*", re.S)
_ROOT_SIZE_ATTRS = re.compile(r'\s(?:width|height)="[^"]*"')


def _parameter_drawings() -> Dict[str, Markup]:
    """Parameter name -> inline SVG markup for its drawing.

    The SVGs are embedded in the page rather than linked as <img>, because
    they draw themselves in `currentColor`: inlined they follow the page's
    text colour and so stay visible in both the light and dark themes,
    whereas inside an <img> they would render black on any background.

    The fixed millimetre width/height the exporter writes on the root <svg>
    is dropped as well, so CSS decides how big each one is drawn.
    """
    directory = paths.PARAMETER_DRAWINGS_DIR
    if not directory.is_dir():
        return {}

    drawings: Dict[str, Markup] = {}
    for svg in sorted(directory.glob("*.svg")):
        try:
            markup = _XML_DECLARATION.sub("", svg.read_text(encoding="utf-8"))
        except OSError:
            logger.warning("Could not read parameter drawing %s", svg)
            continue
        end_of_root_tag = markup.find(">")
        if end_of_root_tag != -1:
            markup = (
                _ROOT_SIZE_ATTRS.sub("", markup[:end_of_root_tag])
                + markup[end_of_root_tag:]
            )
        drawings[svg.stem] = Markup(markup)
    return drawings


def _latest_run_id() -> Optional[str]:
    runs = Run.list_runs()  # newest first
    return runs[0]["run_id"] if runs else None


def _ticked(name: str, values: dict, parameters: dict) -> bool:
    """Whether a yes/no parameter's tick starts ticked: what the run the
    form starts from pinned for it, else what the equation file says -- so
    the form opens on the same board the equation file would build."""
    pinned = values.get(name)
    if pinned is not None:
        return float(pinned) > 0.5
    if name == parameter_meta.NO_CHIP_PARAM:
        # a run that never pinned it was built with a chip (see new_run)
        return False
    return float(parameters.get(name, 0)) > 0.5


def _form_starting_point(from_run: Optional[str], combo_id: Optional[str]):
    """The analysis settings and per-parameter values to open the form with.

    Opens on the defaults. Settings come from a run only when `from_run`
    names one (the "Load its settings" button); `combo_id` then starts
    from one combination of that run (its own values on top of whatever
    that run had pinned), which is the way to take a single point from a
    sweep and build a new sweep around it. Carrying over the latest run
    silently is what let old settings leak into new runs (issue #98).

    Returns (settings, values, loaded_from_run_id).
    """
    run_id = from_run
    if not run_id:
        return dict(pipeline.DEFAULT_ANALYSIS_SETTINGS), {}, None
    try:
        run = Run.load(run_id)
    except (OSError, ValueError, KeyError):
        logger.warning("Could not load settings from run %s", run_id)
        return dict(pipeline.DEFAULT_ANALYSIS_SETTINGS), {}, None

    settings = {**pipeline.DEFAULT_ANALYSIS_SETTINGS, **run.config.get("analysis_settings", {})}
    values = run.starting_values()
    if combo_id:
        combo = run.state.get("combos", {}).get(combo_id)
        if combo:
            values = {**run.parameter_defaults, **combo.get("params", {})}
    return settings, values, run_id


def _solve_settings_from_form(form) -> dict:
    """The solution type the form picked, and that type's own settings.

    The form renders BOTH types' controls and hides the one that does not
    apply, so a submission always carries values for settings this run
    will never use. Only the chosen type's fields are read back -- the
    others keep whatever the defaults say, which is what makes switching
    an existing run's solution type land on real numbers rather than on
    whatever was last left in a hidden box.

    A field the form did not send, or sent unparseably, falls back to its
    default rather than failing the whole submission: the run is
    recoverable from a wrong number and not from a form that will not
    submit.
    """
    default_type = pipeline.DEFAULT_ANALYSIS_SETTINGS["solution_type"]
    solution_type = form.get("solution_type") or default_type
    if not registry.is_known(solution_type):
        logger.warning("Unknown solution type %r from the form; using the default.", solution_type)
        solution_type = default_type

    settings = {"solution_type": solution_type, **registry.all_defaults()}
    # A pair solves both types, so both types' controls count.
    both = "run_both" in form and solution_type not in registry.standalone_types()
    settings["run_both"] = both
    fields = [f for t in registry.solution_types() for f in registry.get(t["value"]).all_fields]         if both else registry.get(solution_type).all_fields
    for field in fields:
        raw = form.get(field["name"])
        if raw is None or raw == "":
            continue
        try:
            settings[field["name"]] = registry.coerce(field, raw)
        except (TypeError, ValueError):
            logger.warning(
                "Ignoring %s=%r from the form: not a valid %s. Using %r.",
                field["name"], raw, field["kind"], field["default"],
            )
    # On-chip routing pairs apply to the Altium die layout regardless of
    # solution type (Eigenmode, DrivenModal, or CAD+PCB-only).
    if "chip_connections" in form:
        settings["chip_connections"] = form.get("chip_connections", "").strip()
    if settings.get("reference_plane") == ports.REFERENCE_PLANE_CONNECTOR:
        settings["launch_connectors"] = ports.CONNECTORS_KEPT
    return settings


def _material_choice(form, key: str) -> str:
    """One material dropdown's value off the form.

    The form posts `model_builder.CUSTOM_MATERIAL` for "Custom..." and the
    typed name in `<key>_custom` alongside it -- see the `material_field`
    macro in index.html. Anything else is one of the curated options
    (or, for an older submission bypassing the dropdown entirely, any
    other string) and is used as-is. A blank submission falls back to
    the material model_builder would fall back to anyway.
    """
    raw = form.get(key)
    if raw == model_builder.CUSTOM_MATERIAL:
        raw = form.get(f"{key}_custom", "")
    return (raw or "").strip() or model_builder.MATERIAL_FALLBACKS[key]


def _positive_float(raw, default: float) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if value > 0 else default


def _materials_from_form(form) -> dict:
    """Every material/boundary setting the form carries, by key.

    Split out from `new_run` so the dropdown-vs-custom-box handling can
    be tested without going through the route -- the same reasoning as
    `_solve_settings_from_form` below.
    """
    wirebond = form.get("mat_wirebond")
    if wirebond not in model_builder.WIREBOND_MATERIALS:
        wirebond = model_builder.MATERIAL_FALLBACKS["mat_wirebond"]
    return {
        "mat_box": _material_choice(form, "mat_box"),
        "mat_pcb": _material_choice(form, "mat_pcb"),
        "mat_chip": _material_choice(form, "mat_chip"),
        "mat_vacuum": _material_choice(form, "mat_vacuum"),
        "perfect_e_box": "perfect_e_box" in form,
        "box_conductivity": _positive_float(
            form.get("box_conductivity"), model_builder.DEFAULT_BOX_CONDUCTIVITY),
        "mat_conductor_pcb": _material_choice(form, "mat_conductor_pcb"),
        "mat_conductor_chip": _material_choice(form, "mat_conductor_chip"),
        "perfect_e_conductors": "perfect_e_conductors" in form,
        # Closed choice (see model_builder.WIREBOND_MATERIALS), so there is
        # no matching "<key>_custom" box for this one.
        "mat_wirebond": wirebond,
        "include_wirebonds": "include_wirebonds" in form,
    }


# What the run list's filter drop-downs offer besides the substrates and the
# solution types, which are read off the runs themselves. Value, then label.
_FILTER_CHOICES = {
    "chip": [("bare", "No chip (bare board)"), ("chip", "With chip")],
    "pedestal": [("flat", "No pedestal (flat floor)"), ("recess", "Pedestal recess")],
    "shape": [("square", "Square"), ("circle", "Circle")],
    "stage": [("complete", "Complete"), ("running", "Running"), ("failed", "Failed"),
              ("unconverged", "Sweep not converged"),
              ("stopped", "Stopped"), ("stalled", "Stalled"), ("created", "Not started")],
}


# What a hidden part is doing, in the words the page shows (run_manager.part_state
# gives the key). A refined solve and an eigenmode run word it differently; each
# entry is (refined solve, eigenmodes, the pill's colour).
_PART_WORDS = {
    "solving": ("refined solve solving on the worker", "eigenmodes solving on the worker", "busy"),
    "queued": ("refined solve queued", "eigenmodes queued", "busy"),
    "paused": ("refined solve paused", "eigenmodes paused", "muted"),
    "reading": ("reading results", "reading results", "busy"),
    "waiting": ("refined solve waiting for the queue", "eigenmodes waiting for the queue", "busy"),
    "stopped": ("stopped", "stopped", "muted"),
    "failed": ("failed", "failed", "bad"),
    "preparing": ("refined solve being prepared", "eigenmodes being prepared", "busy"),
    "starting": ("refined solve starting", "eigenmodes starting", "busy"),
    "complete": ("complete", "complete", "ok"),
}


# How many of the newest runs the run list always shows. The others are folded
# away behind "Show N more", unless one of them is running or has a part going.
RECENT_ROWS = 3

# A part that failed or stopped gets a row for this long after its state was
# last written. Older ones are listed on their run's page only.
PART_RECENT_SECONDS = 3 * 24 * 60 * 60


def _part_shown(part: dict, now: float) -> bool:
    """Whether a part gets a row of its own on the run list: one that is still
    going, or one that failed or stopped in the last few days. A part that is
    complete is only a note on its run."""
    if part["state"] in ("failed", "stopped"):
        return now - part["updated"] <= PART_RECENT_SECONDS
    return part["state"] != "complete"


def _fine_windows_text(text: str) -> str:
    """A refined solve's fine windows, shortened: "8 ranges 2.05-19.25 GHz"."""
    try:
        found = fine_windows.parse_manual(text)
    except ValueError:
        return "custom ranges"
    if not found:
        return ""
    count = len(found)
    span = f"{min(w.lo for w in found):g}-{max(w.hi for w in found):g} GHz"
    return f"{count} range{'' if count == 1 else 's'} {span}"


def _field_word(state: str) -> str:
    """A field image part's words: a refined solve's, with its own name."""
    return _PART_WORDS.get(state, _PART_WORDS["starting"])[0].replace("refined solve", "field image")


def _part_solver(part: dict) -> str:
    """A refined solve's verdict (workflow/solver_status.py). A field image part's
    is read from its exports (workflow/field_images.py), failed when none came out.
    An eigenmode part's solve feeds no S-parameters, so it has none here."""
    if part["kind"] == "field":
        return field_images.verdict(Run(part["run_id"]).run_dir)
    if part["kind"] != "refinement":
        return "unknown"
    done = part["state"] in run_manager.DONE_PART_STATES
    return solver_status.run_status(Run(part["run_id"]).run_dir, may_write=done)["verdict"]


def _part_view(owner_id: str, part: dict) -> dict:
    """One hidden part (run_manager.part_record) as the run list and its JSON
    show it: its label, what it is doing in words, its colour, its progress,
    and the link its row follows -- the parent's refine section, its field images,
    or for an eigenmode run the parent's settings, where its part is described. A
    refined solve whose sweep did not converge says so on its row."""
    eigen = part["kind"] == "eigen"
    field = part["kind"] == "field"
    terminated = part["kind"] == "eigenmodes"
    windows = "" if eigen or field or terminated else _fine_windows_text(part.get("windows", ""))
    refined_word, eigen_word, tone = _PART_WORDS.get(part["state"], _PART_WORDS["starting"])
    if eigen:
        label, word = "eigenmodes", eigen_word
    elif terminated:
        label, word = "terminated eigenmodes", eigen_word
    elif field:
        label, word = f"field image at {part['frequency_ghz']} GHz", _field_word(part["state"])
    else:
        label = f"refined solve: {windows}" if windows else "refined solve"
        word = refined_word
    solver = _part_solver(part)
    anchor = ("settings" if eigen else "field-images" if field
              else "eigenmodes" if terminated else "refine")
    return {
        "run_id": part["run_id"],
        "kind": part["kind"],
        "state": part["state"],
        "complete": part["state"] == "complete",
        "label": label,
        "windows": windows,
        "word": word,
        "tone": tone,
        "done": part["done"],
        "total": part["total"],
        "failed": part["failed"],
        "solver_status": solver,
        # The "sweep did not converge" badge is about a refined solve's sweep only.
        "unconverged": part["kind"] == "refinement" and solver == "failed",
        "href": url_for("run_status", run_id=owner_id, _anchor=anchor),
    }


def _runs_for_display(runs: list) -> list:
    """`Run.list_runs()` rows with the run-list's presentation fields added:
    a friendly name, a relative time, a humanised stage, the one-line
    "what it swept" summary, whether it has results to compare, and the
    words the filter matches on (`facets`, see workflow/run_facets.py)."""
    view = []
    now = _dt.datetime.now().timestamp()
    for r in runs:
        started = _parse_dt(r.get("created_at")) or _run_id_dt(r["run_id"])
        date_text = _fmt_dt(started)
        name = r["label"] or date_text or r["run_id"]
        stage = r.get("stage")
        going = _going(r["run_id"], stage)
        stalled = stage in run_manager.ACTIVE_STAGES and not going
        run_dir = Run(r["run_id"]).run_dir
        cad_pcb_only = False
        progress_override = None
        config_path = os.path.join(run_dir, "run_config.json")
        if os.path.isfile(config_path):
            try:
                cfg = Run._read_json(config_path)
                asettings = cfg.get("analysis_settings") or {}
                if pipeline.is_cad_pcb_only(asettings):
                    cad_pcb_only = True
                    progress_override = _progress_for(Run.load(r["run_id"]).state, asettings)
            except (OSError, ValueError):
                pass
        row_data = {**r, **(progress_override or {})}
        # The run's own combinations: a refined solve has a row of its own (see _part_view).
        solver = ("unknown" if cad_pcb_only
                  else solver_status.run_status(run_dir, may_write=not going)["verdict"])
        facets = run_facets.run_facets(
            r.get("facet_inputs") or {}, run_dir,
            stage="stalled" if stalled else stage, failed=row_data.get("failed", 0),
            unconverged=solver == "failed")
        facets["search"] = " ".join(
            part for part in dict.fromkeys([name, r["label"], r["run_id"], date_text]) if part).lower()
        raw_parts = r.get("parts") or []
        part_views = [_part_view(r["run_id"], part) for part in raw_parts]
        # A part still going, or one that failed or stopped lately, is a row of
        # its own under this run; a finished refined solve is only a note on it.
        open_parts = [part_view for part_view, part in zip(part_views, raw_parts)
                      if _part_shown(part, now) and not part_view["complete"]]
        view.append({
            # the inputs the facets were made from, and the raw parts, stay here:
            # /runs.json carries the parts as _part_view shapes them
            **{k: v for k, v in row_data.items() if k not in ("facet_inputs", "parts")},
            "cad_pcb_only": cad_pcb_only,
            "open_parts": open_parts,
            "refined_done": sum(1 for part_view in part_views
                                if part_view["kind"] == "refinement" and part_view["complete"]),
            "field_done": sum(1 for part_view in part_views
                              if part_view["kind"] == "field" and part_view["complete"]),
            # Going: its live stage is driven, or a part of it is going. Such a run
            # is shown by default, whatever its place in the list. A run in a live
            # stage that nothing drives is stalled, and is not going.
            "active": going or any(
                part["state"] not in run_manager.DONE_PART_STATES for part in open_parts),
            "stalled": stalled,
            # Whether its sweeps converged, in words: ok, warning, failed or unknown.
            "solver_status": solver,
            "name": name,
            "started_at": started.strftime("%Y-%m-%dT%H:%M:%S") if started else "",
            "date_text": date_text,
            "started_ago": _fmt_ago(started),
            "stage_display": _run_stage_display(stage, row_data.get("failed", 0), going,
                                                shown=r.get("stage_shown"),
                                                cad_pcb_only=cad_pcb_only),
            "swept_text": ", ".join(f'{s["label"]} ×{s["n"]}' for s in r["swept"]),
            "has_results": os.path.isfile(
                os.path.join(Run(r["run_id"]).plots_dir, plotting.RESULTS_FILENAME)),
            "facets": facets,
        })
    return view


def _run_filter_options(runs: list) -> dict:
    """What each of the run list's filter drop-downs offers, as (value, label)
    pairs. The substrates and solution types are the ones the runs have, so a
    list of runs that never used a substrate does not offer it."""
    substrates = sorted({r["facets"]["substrate"] for r in runs if r["facets"]["substrate"]})
    present = {word for r in runs for word in r["facets"]["solution"].split()}
    solutions = [s["value"] for s in registry.solution_types() if s["value"] in present]
    solutions += sorted(present - set(solutions))
    return {
        "substrate": [(name, name) for name in substrates],
        "solution": [(value, run_facets.solution_label(value)) for value in solutions],
        **_FILTER_CHOICES,
    }


def _cutline_view(record: dict) -> dict:
    return {**record, "date_text": _fmt_dt(_parse_dt(record.get("at")))}


def _cutlines_for_display() -> list:
    return [_cutline_view(c) for c in cutlines.list_cutlines()]


def _interleave_history(runs: list, cutline_rows: list, recent_rows: int = RECENT_ROWS) -> list:
    """Merge newest-first runs and cutlines chronologically for the run table.

    Each cutline is placed immediately before the first run whose timestamp is
    older than or equal to the cutline's `at` (and after newer runs); cutlines
    older than all runs go at the bottom. Any cutline that lands past the last
    default-visible run when runs are folded behind "Show N more" is marked
    `extra=True` so it folds away with the older runs.
    """
    runs_more = sum(1 for i, run in enumerate(runs) if i >= recent_rows and not run["active"])
    has_visible_after = [False] * (len(runs) + 1)
    for i in range(len(runs) - 1, -1, -1):
        is_visible = i < recent_rows or bool(runs[i]["active"])
        has_visible_after[i] = is_visible or has_visible_after[i + 1]

    items = []
    r_idx = 0
    c_idx = 0
    while c_idx < len(cutline_rows) and r_idx < len(runs):
        run = runs[r_idx]
        cutline = cutline_rows[c_idx]
        run_at = run.get("started_at") or ""
        if not run_at or run_at <= cutline["at"]:
            items.append({
                "kind": "cutline",
                "cutline": cutline,
                "extra": runs_more > 0 and not has_visible_after[r_idx],
            })
            c_idx += 1
        else:
            items.append({
                "kind": "run",
                "run": run,
                "extra": r_idx >= recent_rows and not run["active"],
            })
            r_idx += 1
    while r_idx < len(runs):
        run = runs[r_idx]
        items.append({
            "kind": "run",
            "run": run,
            "extra": r_idx >= recent_rows and not run["active"],
        })
        r_idx += 1
    while c_idx < len(cutline_rows):
        items.append({
            "kind": "cutline",
            "cutline": cutline_rows[c_idx],
            "extra": runs_more > 0,
        })
        c_idx += 1
    return items


@app.route("/runs.json")
def runs_json():
    """The run list's live data. The index page polls this to keep each
    run's progress bar, stage, filter words and cutlines current without
    reloading the form."""
    return jsonify(
        runs=_runs_for_display(Run.list_runs()),
        cutlines=_cutlines_for_display(),
    )


@app.route("/")
def index():
    content = eq.read_file(str(paths.DEFAULT_EQUATIONS_FILE))
    parameters = eq.get_numeric_parameters(content)
    runs = _runs_for_display(Run.list_runs())
    cutlines_list = _cutlines_for_display()
    saved_list = saved_compares.listing()
    settings, values, loaded_from = _form_starting_point(
        request.args.get("from_run"), request.args.get("combo")
    )
    return render_template(
        "index.html",
        saved_list=[{**c, "date_text": _fmt_dt(_dt.datetime.fromtimestamp(c.get("saved_at", 0)))}
                    for c in saved_list],
        compare_tags=saved_compares.tags_by_run(saved_list),
        parameters=parameters,
        groups=parameter_meta.grouped(parameters),
        runs=runs,
        cutlines=cutlines_list,
        history_rows=_interleave_history(runs, cutlines_list),
        run_filter=_run_filter_options(runs),
        recent_rows=RECENT_ROWS,
        # What "Show N more" folds away: every run past the newest few, unless it is running.
        runs_more=sum(1 for i, run in enumerate(runs) if i >= RECENT_ROWS and not run["active"]),
        # Any run with tasks held out of the worker queue, for the banner.
        held_runs=[r for r in runs if r.get("held")],
        # Ticked on arrival: the comparison page's "change the selection"
        # comes back here with the runs it was showing.
        compare_ids=set(filter(None, request.args.get("compare", "").split(","))),
        # The saved comparison whose runs are being changed: the run list
        # sends its id back with the new selection, so the page can update it.
        editing_saved=saved_compares.get(request.args.get("saved", "")),
        max_compare=compare.MAX_RUNS,
        drawings=_parameter_drawings(),
        meta=parameter_meta,
        settings=settings,
        values={name: parameter_meta.format_value(name, value) for name, value in values.items()},
        loaded_from=loaded_from,
        loaded_combo=request.args.get("combo"),
        has_no_chip_param=parameter_meta.NO_CHIP_PARAM in parameters,
        no_chip_ticked=_ticked("no_chip", values, parameters),
        screws_ticked=_ticked("screws_on", values, parameters),
        has_screws_param=parameter_meta.SCREWS_PARAM in parameters,
        vents_ticked=_ticked("vents_on", values, parameters),
        has_vents_param=parameter_meta.VENTS_PARAM in parameters,
        vias_off_ticked=_ticked("vias_off", values, parameters),
        has_vias_off_param=parameter_meta.VIAS_OFF_PARAM in parameters,
        solution_types=registry.solution_types(),
        standalone_types=registry.standalone_types(),
        # Both types' controls are rendered and the form hides the one
        # that does not apply, so switching solution type is instant
        # rather than a round-trip. Only the chosen type's values are read
        # back -- see _solve_settings_from_form.
        solve_fields={
            t["value"]: registry.get(t["value"]).fields for t in registry.solution_types()
        },
        shared_solve_fields=registry.SHARED,
        current_solution_type=registry.solution_type_of(settings),
        material_options=model_builder.MATERIAL_OPTIONS,
        wirebond_materials=model_builder.WIREBOND_MATERIALS,
        custom_material=model_builder.CUSTOM_MATERIAL,
        default_box_conductivity=model_builder.DEFAULT_BOX_CONDUCTIVITY,
    )


@app.route("/runs/new", methods=["POST"])
def new_run():
    # A filled-in box means "use this"; an empty one leaves the parameter
    # at the equation file's value. A box holding a single value pins that
    # value for the whole run, and only boxes holding more than one value
    # become sweep dimensions. The names come from the equations file
    # rather than the form, so only real parameters count.
    content = eq.read_file(str(paths.DEFAULT_EQUATIONS_FILE))
    available = eq.get_numeric_parameters(content)
    requested = []
    for name in available:
        if name in parameter_meta.BOOLEAN_PARAMETERS:
            continue  # driven by its own control (a tick box on the form)
        spec = request.form.get(f"range_{name}", "").strip()
        if not spec:
            continue
        try:
            values = expand_values(spec)
        except ValueError as exc:
            logger.warning("Ignoring %s=%r: %s", name, spec, exc)
            continue
        if values:
            # The box is filled in using the unit the form shows, which
            # for the sub-millimetre parameters is micrometres -- convert
            # back to the millimetres the equations file speaks before
            # anything downstream sees the numbers.
            values = [parameter_meta.to_model(name, value) for value in values]
            requested.append(SweepParameter(name=name, values=values))

    # The "Bare board" tick pins no_chip for the whole run, both ways: an
    # unticked box pins 0, so a chip run never depends on the equation file's
    # current value (see step_generation.check_baseline). A form field is
    # present only when ticked, so the unticked case is simply absent here.
    if parameter_meta.NO_CHIP_PARAM in available:
        requested.append(SweepParameter(
            name=parameter_meta.NO_CHIP_PARAM,
            values=[1.0 if "no_chip" in request.form else 0.0]))
    if parameter_meta.NO_CHIP_PARAM in available and "no_chip" in request.form:
        # A bare board with no pedestal asked for keeps the box's floor flat:
        # zero is the value the box has always rebuilt cleanly with. A typed
        # pedestal depth still wins, and a bare board with a recess is refused
        # when the run is made (see constraints.check_recess_copper).
        if "pedestal_depth" in available and not any(
                p.name == "pedestal_depth" for p in requested):
            requested.append(SweepParameter(name="pedestal_depth", values=[0.0]))

    # The "Corner screws" tick pins screws_on for the run, both ways: the
    # equation file's own value is 1 now, so an unticked box has to say 0
    # or the run quietly gets screws it was not asked for.
    if parameter_meta.SCREWS_PARAM in available:
        requested.append(SweepParameter(
            name=parameter_meta.SCREWS_PARAM,
            values=[1.0 if "screws_on" in request.form else 0.0]))

    # Same for the vent grooves: on in the equation file, so unticked says 0.
    if parameter_meta.VENTS_PARAM in available:
        requested.append(SweepParameter(
            name=parameter_meta.VENTS_PARAM,
            values=[1.0 if "vents_on" in request.form else 0.0]))

    # Vias off: ticked means no vias at all; unticked pins 0 so the run says so.
    if parameter_meta.VIAS_OFF_PARAM in available:
        requested.append(SweepParameter(
            name=parameter_meta.VIAS_OFF_PARAM,
            values=[1.0 if "vias_off" in request.form else 0.0]))

    sweep_params, parameter_defaults = split_swept_and_fixed(requested)
    if not sweep_params and not parameter_defaults:
        return redirect(url_for("index"))

    solve_settings = _solve_settings_from_form(request.form)
    settings = {
        **solve_settings,
        "skip_hfss": "skip_hfss" in request.form,
        "skip_verify": "skip_verify" in request.form,
        "aedt_version": request.form.get("aedt_version") or None,
        "student_version": "student_version" in request.form,
        "graphical": "graphical" in request.form,
        "poll_seconds": float(request.form.get("poll_seconds", 10.0)),
        "use_altium": "use_altium" in request.form,
        "materials": _materials_from_form(request.form),
    }
    # A driven run needs two real ports to have an S21 at all, and
    # port_count is geometry rather than an analysis setting -- so it is
    # checked here, before a sweep's worth of STEP files get built for
    # models that could never be given ports. A pair is checked for both.
    try:
        run = pipeline.create_run(sweep_params, settings, parameter_defaults)
    except ValueError as complaint:
        return redirect(url_for("index", error=str(complaint)))
    label = request.form.get("label", "").strip()[:80]
    if label:
        run.config["label"] = label
        run.save()
    _start_pipeline_thread(run)
    return redirect(url_for("run_status", run_id=run.run_id))


@app.route("/runs/<run_id>/stop", methods=["POST"])
def stop_run(run_id):
    """Ask a running pipeline to stop.

    Cooperative, not a kill: each stage finishes the combination it is in
    the middle of -- there is no way to interrupt a SolidWorks rebuild or
    an HFSS import part-way -- records it, and the thread ends. Nothing
    already built is lost, and Resume picks the run back up exactly where
    it stopped.
    """
    stop_event = _stop_events.get(run_id)
    if stop_event is not None and _is_running(run_id):
        stop_event.set()
        logger.info("Stop requested for run %s.", run_id)
    elif (driver := _driven_elsewhere(run_id)) is not None:
        # The pipeline process outlives a restart of this app, and it watches
        # the run's folder for this file (see pipeline_child).
        open(os.path.join(Run(run_id).run_dir, pipeline_child.STOP_FILE), "w").close()
        logger.info("Stop requested for run %s, driven by process %s.", run_id, driver)
    return redirect(url_for("run_status", run_id=run_id))


@app.route("/runs/<run_id>/resume", methods=["POST"])
def resume_run(run_id):
    elsewhere = _driven_elsewhere(run_id)
    if elsewhere:
        return redirect(url_for(
            "run_status", run_id=run_id,
            error=f"This run is already going in another process ({elsewhere}). "
                  "Stop it there first, then resume it here.",
        ))
    if not _is_running(run_id):
        run = Run.load(run_id)
        _start_pipeline_thread(run)
    return redirect(url_for("run_status", run_id=run_id))


# One pause or resume at a time: two presses cannot interleave their moves.
_queue_action_lock = threading.Lock()


@app.route("/runs/<run_id>/queue/hold", methods=["POST"])
def hold_queue(run_id):
    """Pause a run: hold the tasks of its that have not started out of the
    worker queue, so the worker takes other runs' tasks first. See
    workflow/queue_hold.py."""
    return _queue_action(run_id, "hold")


@app.route("/runs/<run_id>/queue/release", methods=["POST"])
def release_queue(run_id):
    """Resume a run's queue: give its held tasks back to the worker, in the
    places they were in."""
    return _queue_action(run_id, "release")


def _queue_action(run_id: str, action: str):
    try:
        run = Run.load(run_id)
        if run.parent_id:
            # A part (eigenmode run, refinement) is paused with its run.
            run = Run.load(run.parent_id)
    except (OSError, ValueError):
        return redirect(url_for("index", error=f"Could not read run {run_id} to change its queue."))
    with _queue_action_lock:
        if _is_running(run.run_id) or _driven_elsewhere(run.run_id):
            # The process driving the run applies it, as it applies a stop.
            queue_hold.write_request(run.run_dir, action)
            return redirect(url_for("run_status", run_id=run.run_id, notice=(
                "The run is going: the process driving it applies the pause within a few seconds. "
                "Reload this page to see it." if action == "hold" else
                "The run is going: the process driving it applies the resume within a few seconds. "
                "Reload this page to see it.")))
        return _apply_queue_action_here(run, action)


def _apply_queue_action_here(run, action: str):
    """Pause or resume a run that this process is not driving.

    The run and each of its parts are handled one at a time: a part that
    another process drives (a refinement has a process of its own) is not
    written from here -- its folder gets the request, and that process applies
    it. Anything else is changed here, since nothing else is writing it.
    """
    try:
        queue = resilient_io.queue_from_env("ANSYS_ANALYZE_QUEUE_PATH")
    except EnvironmentError as exc:
        return redirect(url_for("run_status", run_id=run.run_id, error=str(exc)))
    reports, asked = [], []
    for each in [run, *companion.parts_of(run)]:
        if each is not run and (_is_running(each.run_id) or _driven_elsewhere(each.run_id)):
            queue_hold.write_request(each.run_dir, action)
            asked.append(each.run_id)
            continue
        queue_hold.take_request(each.run_dir)  # a request left by a driver that has gone is out of date
        if action == "hold":
            reports.append(queue_hold.hold_run(each, queue))
        else:
            reports.append(queue_hold.release_run(each, queue))
    errors = [report["error"] for report in reports if report["error"]]
    if errors:
        return redirect(url_for("run_status", run_id=run.run_id, error=errors[0]))
    message = queue_hold.describe(reports, action)
    if asked:
        message += (f" {len(asked)} part(s) of this run are driven by their own process, which "
                    "applies this within a few seconds.")
    logger.info("Run %s: %s", run.run_id, message)
    return redirect(url_for("run_status", run_id=run.run_id, notice=message))


def _queue_view(run) -> dict:
    """What the run page says about its queued tasks, for the run and its parts."""
    if _is_cad_pcb_only(run):
        return {
            "queue_paused": False,
            "held_total": 0,
            "held_ids": [],
            "held_hidden": 0,
            "can_pause": False,
            "request_pending": False,
        }
    runs = [run, *companion.parts_of(run)]
    held_ids = sorted(cid for cid, combo in run.state["combos"].items()
                      if combo.get("queue_status") == "held")
    return {
        "queue_paused": run.queue_paused,
        "held_total": sum(run_manager.held_count(each.state) for each in runs),
        "held_ids": held_ids[:MAX_HELD_LISTED],
        "held_hidden": max(len(held_ids) - MAX_HELD_LISTED, 0),
        # Also before any task is queued: a run still being built can be paused
        # in advance, and the tasks queued from then on are held.
        "can_pause": not run.is_complete,
        "request_pending": queue_hold.request_pending(run.run_dir),
    }


@app.route("/runs/<run_id>/label", methods=["POST"])
def set_run_label(run_id):
    """Give a run a human name (or clear it with an empty box). Stored on
    the run's config so it shows in the run list and as the page title."""
    try:
        run = Run.load(run_id)
    except (OSError, ValueError):
        return redirect(url_for("index"))
    run.config["label"] = request.form.get("label", "").strip()[:80]
    run.save_config()
    return redirect(url_for("run_status", run_id=run_id))


# How many skipped combinations the run page lists individually. A sweep
# that oversteps the geometry can skip tens of thousands, and rendering a
# row for each one costs far more than it tells you -- they all say the
# same few things. The count and a sample carry the same information.
MAX_SKIPPED_ROWS = 100

# How many held task combinations the run page names (the count is always right).
MAX_HELD_LISTED = 20


def _phase_meta() -> list:
    """The phase list the page draws with -- names only, no server-side
    plumbing. All of them, including a phase this run does not use, so a
    position in the per-combination string always means the same thing."""
    return [
        {
            "key": phase["key"], "label": phase["label"], "what": phase["what"],
            "parallel": bool(phase.get("parallel")),
            # What to call a phase that is waiting on something other than
            # this machine -- "Queued", not "Analysis".
            "waiting_label": phase.get("waiting_label"),
        }
        for phase in run_manager.PHASES
    ]


def _phase_csv(run, combo: dict) -> str:
    """One combination's phases, in `run_manager.PHASES` order, as the one
    string the page needs.

    Comma-separated rather than an object per combination: this goes out
    on every poll for every combination, and a sweep can have thousands.
    The page splits it and paints one segment per phase.
    """
    states = _phase_states(run, combo)
    return ",".join(states[key] for key in run_manager.PHASE_KEYS)


def _combo_rows(run) -> dict:
    """The combinations to render, split into the ones being built and a
    capped sample of the ones skipped for not fitting."""
    combos = run.state.get("combos", {})
    buildable, skipped = {}, {}
    for combo_id, combo in combos.items():
        (skipped if combo.get("skip_reason") else buildable)[combo_id] = combo
    return {
        "buildable": buildable,
        # Kept beside the combinations rather than inside them: those are
        # the live state dicts, and anything put in one is written back
        # into state.json the next time a stage records progress.
        "phases": {combo_id: _phase_csv(run, combo) for combo_id, combo in buildable.items()},
        "skipped_sample": dict(itertools.islice(skipped.items(), MAX_SKIPPED_ROWS)),
        "skipped_total": len(skipped),
        "skipped_hidden": max(len(skipped) - MAX_SKIPPED_ROWS, 0),
        "total": len(combos),
    }


def _yes_no(value) -> str:
    return "yes" if value else "no"


def _aedt_rows(settings: dict) -> list:
    """What the run asked AEDT for, beyond the solver's own settings: the
    student licence, whether the window is shown, and the solver preset (see
    solver_presets). A run that did not record one says so."""
    recorded = compare.NOT_RECORDED
    rows = []
    if pipeline.is_cad_pcb_only(settings):
        rows.append(compare.SettingRow("Solve", "Execution mode", ["CAD+PCB only (no AEDT / remote HFSS)"]))
    rows.extend([
        compare.SettingRow("Solve", "Student version", [
            _yes_no(settings["student_version"]) if "student_version" in settings else recorded]),
        compare.SettingRow("Solve", "Graphical (AEDT window)", [
            _yes_no(settings["graphical"]) if "graphical" in settings else recorded]),
        compare.SettingRow("Solve", "Skip local AEDT verify", [
            _yes_no(settings["skip_verify"]) if "skip_verify" in settings else recorded]),
        compare.SettingRow("Solve", "Solver preset", [
            (settings["solver_preset"] or "none") if "solver_preset" in settings else recorded]),
        compare.SettingRow("Solve", "Settings changed from the preset", [
            (", ".join(settings["solver_overrides"]) or "none")
            if "solver_overrides" in settings else recorded]),
    ])
    return rows


def _settings_sections(run) -> dict:
    """The "Settings of this run" section: each table as (label, value) rows.

    Materials and the solver come from the comparison page's own rows, so the
    two pages agree on what a run was made with. A pair also shows its
    eigenmode part's solver settings, since those are what its modes came from.
    """
    rows = compare.single_run_rows(run)

    def table(group, rows_of):
        found = []
        for row in rows_of:
            if row.group != group:
                continue
            value = ", ".join(row.values) or "none"  # a text setting left blank
            if row.label == "Solution type":
                # the name the new-run form gives it, not the code name
                value = run_facets.solution_label(row.values[0])
            found.append({"label": row.label, "value": value})
        return found

    sections = {
        "materials": table("Materials", rows),
        "solver": table("Solve", rows) + table("Solve", _aedt_rows(run.analysis_settings)),
        "eigen": [],
    }
    eigen = companion.prerequisite_of(run)
    if eigen is not None:
        sections["eigen"] = table("Solve", compare.single_run_rows(eigen))
    return sections


# A combination's verdict, and the run's, in words and a colour kind.
_COMBO_SOLVER_WORDS = {
    "ok": ("OK", "ok"),
    "warning": ("Warning", "busy"),
    "failed": ("Sweep did not converge", "bad"),
    "unknown": ("No solver profile", "muted"),
}
_RUN_SOLVER_WORDS = {
    "ok": ("Every sweep converged", "ok"),
    "warning": ("Warning", "busy"),
    "failed": ("Sweep did not converge", "bad"),
    "unknown": ("No solver profile found", "muted"),
}


def _solver_view(status: dict) -> dict:
    """What the run page's "Solver status" block and results banner show, from a
    run's solver status (workflow/solver_status.py): the verdict in words, the
    amber note for a warning, and one row per combination."""
    verdict = status["verdict"]
    text, tone = _RUN_SOLVER_WORDS[verdict]
    labels = [label for combo in status["combos"].values() for label in combo["messages"]]
    amber = ""
    if verdict == "warning":
        amber = ("Adaptive passes not converged" if solver_status.ADAPTIVE_NOT_CONVERGED in labels
                 else next((label for label in labels if label in solver_status.WARNING_LABELS), ""))
    rows = []
    for combo_id, combo in status["combos"].items():
        row_text, row_tone = _COMBO_SOLVER_WORDS[combo["verdict"]]
        error = combo["last_s_matrix_error"]
        rows.append({
            "combo_id": combo_id, "text": row_text, "tone": row_tone,
            "messages": "; ".join(combo["messages"]),
            "basis": combo["basis_elements"],
            "last_error": None if error is None else f"{error:.3f}%",
            "above": combo["points_above_0db"],
            "more_power": combo["points_more_power_out"],
        })
    return {"verdict": verdict, "text": text, "tone": tone, "amber": amber,
            "unconverged": verdict == "failed", "rows": rows}


@app.route("/runs/<run_id>")
def run_status(run_id):
    run = Run.load(run_id)
    if run.parent_id:
        # A hidden part (its eigenmodes, or a refinement): shown on its run's page.
        return redirect(url_for("run_status", run_id=run.parent_id))
    shown = _shown_run(run)
    plot_exists = os.path.exists(os.path.join(run.plots_dir, plotting.PLOT_FILENAME))
    df = _results_frame(run)
    options = plotting.axis_options(df, run.sweep_param_names) if df is not None else []
    filters = plotting.filter_options(df, run.sweep_param_names) if df is not None else []
    # Which columns the plot opens on depends on what the run solved --
    # an eigenmode sweep and an S-parameter band are read along different
    # axes. plotting decides; this only passes the answer to the page.
    axes = plotting.default_axes(
        df if df is not None else pd.DataFrame(), run.sweep_param_names,
        registry.solution_type_of(run.config.get("analysis_settings", {})),
    )

    stage = run.state.get("stage")
    cad_pcb_only = _is_cad_pcb_only(run)
    progress = _progress_for(shown.state, shown.analysis_settings)
    run_is_complete = _is_complete(run)
    started = _run_started(run)
    try:
        updated = _dt.datetime.fromtimestamp(os.path.getmtime(run.state_path))
    except OSError:
        updated = None
    # state.json stops being rewritten once the run settles, so its mtime
    # is a good enough "finished at" for the elapsed time.
    duration = updated - started if (started and updated and stage in ("complete", "error")) else None
    elsewhere = _driven_elsewhere(run_id)
    going = _going(run_id, stage, elsewhere)

    inputs = run_manager.facet_inputs(run.config)
    geometry = [
        {"label": row.label, "text": ", ".join(row.values), "source": ""}
        for row in compare.single_run_rows(run) if row.group == "Geometry source"
    ] + run_facets.geometry_rows(inputs, run.run_dir)

    tdr_df = pd.DataFrame() if cad_pcb_only else tdr.load_run_tdr(run)
    tdr_ready = not tdr_df.empty
    tdr_combos = tdr.available_combos(tdr_df) if tdr_ready else []
    tdr_ports = tdr.available_ports(tdr_df) if tdr_ready else []
    tdr_can_generate, _ = (False, None) if cad_pcb_only else tdr_queue.can_generate_tdr(run)
    tdr_job = None if cad_pcb_only else tdr_queue.QUEUE.get(run.run_id)
    smith_options = [] if cad_pcb_only else _smith_options(df)
    plot_kinds = _run_plot_kinds(plot_exists, smith_options, tdr_ready, tdr_can_generate)
    tdr_busy = bool(tdr_job and tdr_job.get("state") in ("queued", "running"))
    default_plot_kind = (
        "tdr" if (tdr_busy and any(k["value"] == "tdr" for k in plot_kinds))
        else (plot_kinds[0]["value"] if plot_kinds else "cartesian")
    )
    title_chips = list(run_facets.title_chips(inputs, run.run_dir))
    if cad_pcb_only:
        title_chips.append("CAD+PCB only (no HFSS)")
    layout_previews = [
        {"combo_id": cid, "url": url_for("combo_layout_image", run_id=run.run_id, combo_id=cid)}
        for cid, combo in shown.state.get("combos", {}).items()
        if not combo.get("skip_reason")
        and os.path.isfile(os.path.join(shown.combo_path(cid), "layout.png"))
    ]

    return render_template(
        "run_status.html",
        run=run,
        cad_pcb_only=cad_pcb_only,
        run_is_complete=run_is_complete,
        layout_previews=layout_previews,
        compare_tags=saved_compares.tags_by_run().get(run.run_id, []),
        run_name=_run_name(run),
        title_chips=title_chips,
        settings=_settings_sections(run),
        solver=_solver_view(solver_status.run_status(run.run_dir, may_write=not going)),
        geometry=geometry,
        pair_note=_pair_note(run),
        line_checks=_line_checks(run),
        launch_summaries=_launch_summaries(run),
        eigenmodes=companion.eigenmode_table(run),
        has_fine=df is not None and plotting.has_fine_data(df),
        views=plotting.VIEWS,
        refine=_refine_panel(run),
        field_panel=_field_panel(run),
        eigen_panel=_eigen_panel(run),
        rows=_combo_rows(shown),
        phases=_phase_meta(),
        is_running=_is_running(run_id) or bool(elsewhere),
        is_stopping=_is_stopping(run_id),
        driven_elsewhere=elsewhere,
        plot_exists=plot_exists,
        plot_kinds=plot_kinds,
        default_plot_kind=default_plot_kind,
        tdr_ready=tdr_ready,
        tdr_combos=tdr_combos,
        tdr_ports=tdr_ports,
        tdr_can_generate=tdr_can_generate,
        tdr_job=tdr_job,
        progress=progress,
        stage_display=_run_stage_display(stage, progress["failed"], going,
                                         shown=run_manager.displayed_stage(stage, run.state.get("combos")),
                                         cad_pcb_only=cad_pcb_only),
        started_text=_fmt_dt(started),
        updated_text=_fmt_ago(updated),
        duration_text=_fmt_dur(duration),
        meta=parameter_meta,
        has_common_dimensions=os.path.exists(os.path.join(run.run_dir, "common_dimensions.txt")),
        axis_options=options,
        y_group_options=plotting.sparam_group_options(df) if df is not None else [],
        smith_options=smith_options,
        default_x=axes["x"],
        default_y=axes["y"],
        default_color=axes["color"] or "",
        disk_usage_mb=_run_disk_usage(run) / (1024 * 1024),
        heatmap_combos=_chip_field_combos(companion.prerequisite_of(run) or run),
        step_viewer_available=_step_viewer_available(),
        filter_options=filters,
        # A finished run's combination table is a record rather than
        # something to watch, so it starts folded away -- with hundreds of
        # rows it otherwise buries the results underneath it.
        combos_open=not run_is_complete,
        queue=_queue_view(run),
    )


def _line_checks(run) -> list:
    """The verdict of each combination of a line-impedance run, for its page:
    pass or fail, the impedance range, and the gap that was solved against the
    gap the analytic calculation gives. `[]` for any other kind of run."""
    if registry.solution_type_of(run.analysis_settings) != "LineImpedance":
        return []
    checks = []
    for combo_id in run.state.get("combos", {}):
        path = os.path.join(run.combo_path(combo_id), "line_check.json")
        try:
            with open(path, encoding="utf-8") as handle:
                verdict = json.load(handle)
        except (OSError, ValueError):
            continue
        verdict["combo_id"] = combo_id
        checks.append(verdict)
    return checks


def _launch_summaries(run) -> list:
    """What each combination of a launch-study run came to, for its page: the S11
    levels and the time-domain read of the launch (`launch_summary.json`).
    `[]` for any other kind of run, and for combinations not yet read back."""
    if registry.solution_type_of(run.analysis_settings) != "LaunchStudy":
        return []
    found = []
    for combo_id in run.state.get("combos", {}):
        path = os.path.join(run.combo_path(combo_id), "launch_summary.json")
        try:
            with open(path, encoding="utf-8") as handle:
                summary = json.load(handle)
        except (OSError, ValueError):
            continue
        summary["combo_id"] = combo_id
        peaks = summary.get("tdr_peaks") or []
        summary["first_peak"] = peaks[0] if peaks else None
        found.append(summary)
    return found


def _pair_note(run) -> Optional[str]:
    """One line saying what a run that solves both is doing, or None."""
    if not run.config.get(companion.EIGEN_LINK):
        return None
    return ("Solves the eigenmodes and the S-parameters of every combination on the same "
            "geometry: eigenmodes first, then the S-parameter sweep with fine frequency "
            "windows around each mode. The modes are marked on the S21 plot and listed "
            "under the results.")


def _refine_panel(run) -> Optional[dict]:
    """What the run page's refine panel needs, or None when the run has
    nothing to refine: it must be a driven run with some finished
    combinations. Also lists the refinements already made from it -- they
    belong to this run, so they are listed here, not in the run list."""
    if _is_cad_pcb_only(run) or registry.solution_type_of(run.analysis_settings) != "DrivenModal":
        return None
    children = []
    for child in companion.refinements_of(run):
        # What the refined solve is doing, from its combinations (not its stage
        # name, which reads "postprocessing" while the worker is still solving it).
        view = _part_view(run.run_id, run_manager.part_record(child.run_id, child.config, child.state))
        children.append({
            "run_id": child.run_id, "word": view["word"], "tone": view["tone"],
            "complete": view["complete"], "unconverged": view["unconverged"],
            "ranges": child.analysis_settings.get("fine_windows_manual", ""),
            "combos": list(child.state["combos"]),
            "running": _is_running(child.run_id),
            "error": child.state.get("error"),
        })
    return {
        "combos": companion.refinable_combos(run),
        "children": children,
        # The section opens by itself while a refined solve is still going.
        "open": any(not child["complete"] for child in children),
        "has_modes": bool(companion.eigenmode_table(run)),
    }


def _eigen_panel(run) -> Optional[dict]:
    """What the run page's "Eigenmodes of this model" section needs, or None for a run
    that is not a driven one. Lists the eigenmode parts made from it with their modes
    (frequency and Q, read from each part's own results); opens while one is going."""
    if _is_cad_pcb_only(run) or registry.solution_type_of(run.analysis_settings) != "DrivenModal":
        return None
    settings = run.analysis_settings
    parts, opened = [], False
    for child in companion.eigenmode_parts(run):
        record = run_manager.part_record(child.run_id, child.config, child.state)
        view = _part_view(run.run_id, record)
        opened = opened or record["state"] not in run_manager.DONE_PART_STATES
        modes = []
        for combo_id in child.state.get("combos", {}):
            for index, (freq, q) in enumerate(companion.modes_of(child, combo_id), start=1):
                modes.append({"combo_id": combo_id, "mode": index, "freq_ghz": freq, "q": q})
        parts.append({
            "run_id": child.run_id, "word": view["word"], "tone": view["tone"],
            "complete": view["complete"], "running": _is_running(child.run_id),
            "error": child.state.get("error"), "combos": list(child.state["combos"]),
            "modes_asked": child.analysis_settings.get("modes"),
            "min_ghz": child.analysis_settings.get("eigen_min_ghz"), "modes": modes,
        })
    return {
        "combos": companion.refinable_combos(run),
        "parts": parts,
        "open": opened,
        "max_modes": companion.MAX_EIGEN_MODES,
        "default_min": settings.get("f_start_ghz") or 0,
        "impedance": settings.get("port_impedance_ohm") or 50.0,
    }


def _field_panel(run) -> Optional[dict]:
    """What the run page's field images section needs, or None when the run has
    nothing to draw from: it must be a driven run. Also lists the field image
    parts already made from it, each with its pictures, or the worker's error for
    an export that did not come out. The section opens by itself while a part is
    going, or has finished in the last few days."""
    if _is_cad_pcb_only(run) or registry.solution_type_of(run.analysis_settings) != "DrivenModal":
        return None
    now = _dt.datetime.now().timestamp()
    parts, opened = [], False
    for child in companion.field_image_parts(run):
        try:
            updated = os.path.getmtime(child.state_path)
        except OSError:
            updated = 0.0
        record = run_manager.part_record(child.run_id, child.config, child.state, updated)
        view = _part_view(run.run_id, record)
        going = record["state"] not in run_manager.DONE_PART_STATES
        finished_lately = view["state"] in ("complete", "failed") and now - updated <= PART_RECENT_SECONDS
        opened = opened or going or finished_lately
        results = []
        for combo in field_images.part_exports(field_images.read_summary(child.run_dir)):
            exports = [{**export,
                        "symbol": field_images.QUANTITY_NAMES.get(export.get("quantity"), ("", ""))[0],
                        "url": url_for("field_image_file", run_id=child.run_id, filename=export["image"])
                        if export.get("image") else None}
                       for export in combo.get("exports", [])]
            results.append({"combo_id": combo["combo_id"], "problem": combo.get("problem"), "exports": exports})
        parts.append({
            "run_id": child.run_id,
            "label": view["label"],
            "word": view["word"],
            "tone": view["tone"],
            "complete": view["complete"],
            "running": _is_running(child.run_id) or bool(_driven_elsewhere(child.run_id)),
            "error": child.state.get("error"),
            "combos": list(child.state["combos"]),
            "results": results,
        })
    return {
        "combos": companion.refinable_combos(run),
        "parts": parts,
        "open": opened,
    }


@app.route("/runs/<run_id>/refine", methods=["POST"])
def refine_run(run_id):
    """Start a refinement: re-solve chosen combinations of this driven run
    over finer frequency ranges, as a new run linked to this one."""
    run = Run.load(run_id)
    if _is_cad_pcb_only(run):
        return redirect(url_for(
            "run_status", run_id=run_id,
            error="Remote HFSS refinement is disabled for CAD+PCB-only runs.",
        ))
    try:
        child = companion.create_refinement(
            run, request.form.get("ranges", ""), request.form.getlist("combo"))
    except ValueError as complaint:
        return redirect(url_for("run_status", run_id=run_id, error=str(complaint)))
    _start_pipeline_thread(child)
    return redirect(url_for("run_status", run_id=run_id) + "#refine")


@app.route("/runs/<run_id>/field-images", methods=["POST"])
def field_images_run(run_id):
    """Start a field image part: solve chosen combinations of this driven run at
    one frequency, and draw their fields from what the worker exports."""
    run = Run.load(run_id)
    if _is_cad_pcb_only(run):
        return redirect(url_for(
            "run_status", run_id=run_id,
            error="Remote HFSS field images are disabled for CAD+PCB-only runs.",
        ))
    try:
        child = companion.create_field_images(
            run, request.form.get("frequency", ""), request.form.getlist("combo"),
            request.form.getlist("quantity"))
    except ValueError as complaint:
        return redirect(url_for("run_status", run_id=run_id, error=str(complaint)) + "#field-images")
    _start_pipeline_thread(child)
    return redirect(url_for("run_status", run_id=run_id) + "#field-images")


@app.route("/runs/<run_id>/eigenmodes", methods=["POST"])
def eigenmodes_run(run_id):
    """Start an eigenmode part: the same model as this driven run, solved for its modes
    with the ports' load put back as terminations."""
    run = Run.load(run_id)
    if _is_cad_pcb_only(run):
        return redirect(url_for(
            "run_status", run_id=run_id,
            error="Remote HFSS eigenmode solves are disabled for CAD+PCB-only runs.",
        ))
    try:
        child = companion.create_eigenmode_part(
            run, request.form.getlist("combo"), request.form.get("modes", companion.MAX_EIGEN_MODES),
            request.form.get("min_ghz"))
    except ValueError as complaint:
        return redirect(url_for("run_status", run_id=run_id, error=str(complaint)) + "#eigenmodes")
    _start_pipeline_thread(child)
    return redirect(url_for("run_status", run_id=run_id) + "#eigenmodes")


@app.route("/runs/<run_id>/field-images/<filename>")
def field_image_file(run_id, filename):
    """One picture a field image part drew (a PNG in its field_images folder)."""
    run = Run.load(run_id)
    return send_from_directory(field_images.images_dir(run.run_dir), filename, mimetype="image/png")


@app.route("/runs/<run_id>/mode-ranges.json")
def mode_ranges_json(run_id):
    """The refine ranges for the eigenmodes between `lo` and `hi` GHz of the
    chosen combinations, to fill the form's ranges box."""
    run = Run.load(run_id)

    def number(name):
        try:
            return float(request.args[name])
        except (KeyError, ValueError):
            return None

    combos = request.args.getlist("combo") or companion.refinable_combos(run)
    return jsonify({"ranges": companion.mode_ranges(run, combos, number("lo"), number("hi"))})


def _run_disk_usage(run) -> int:
    total = 0
    for folder, _, files in os.walk(run.run_dir):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(folder, name))
            except OSError:
                pass
    return total


def _combo_project_file(run, combo_id: str) -> Optional[str]:
    """The .aedt project for a combination, once one has been built (it is
    created when the model is queued, so it exists from `queue_status` on).
    Uses `run.combo_path(combo_id)` so read-only lookups never create empty
    combo folders, and falls back to any .aedt in the combo folder if the
    naming ever drifts."""
    combo = run.state.get("combos", {}).get(combo_id, {})
    candidate_dirs = []
    analysis_dir = combo.get("analysis_dir")
    if analysis_dir and os.path.isdir(analysis_dir):
        candidate_dirs.append(analysis_dir)
    combo_path = run.combo_path(combo_id)
    if os.path.isdir(combo_path) and combo_path not in candidate_dirs:
        candidate_dirs.append(combo_path)

    for folder in candidate_dirs:
        for name in (f"{combo_id}.aedt", f"{run.run_id}__{combo_id}.aedt"):
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate):
                return candidate
        matches = sorted(glob.glob(os.path.join(folder, "*.aedt")))
        if matches:
            return matches[0]

    recorded = combo.get("project_path")
    if recorded and os.path.isfile(recorded):
        return recorded
    return None


@app.route("/runs/<run_id>/combos/<combo_id>/open-aedt", methods=["POST"])
def open_combo_in_aedt(run_id, combo_id):
    """Open one combination's AEDT project in a visible AEDT window on this
    machine. The web UI only ever binds to localhost, so "this machine" is
    also the one with AEDT installed and the one the user is sitting at."""
    try:
        run = Run.load(run_id)
    except (OSError, ValueError):
        return jsonify(ok=False, error="run not found"), 404
    if combo_id not in run.state.get("combos", {}):
        return jsonify(ok=False, error="unknown combination"), 404

    project_file = _combo_project_file(run, combo_id)
    if not project_file:
        return jsonify(ok=False, error="no AEDT project has been built for this combination yet"), 404

    settings = run.analysis_settings or {}
    try:
        result = aedt_session.open_project_in_gui_aedt(
            project_file,
            aedt_version=settings.get("aedt_version"),
            student_version=settings.get("student_version", True),
            log=logger.info,
        )
    except aedt_session.UnsupportedPlatformError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    except model_builder.AedtBusyError as exc:
        logger.info("Refusing to open %s in AEDT while busy: %s", project_file, exc)
        return jsonify(ok=False, error=str(exc)), 409
    except (OSError, RuntimeError) as exc:
        logger.warning("Could not open %s in AEDT: %s", project_file, exc)
        return jsonify(ok=False, error=f"could not launch AEDT ({exc})"), 500

    logger.info(
        "Opened %s in AEDT (combo %s of run %s, mode=%s)",
        project_file, combo_id, run_id, result.get("mode"),
    )
    return jsonify(ok=True, path=project_file, mode=result.get("mode"))


def _clear_queued_task(queue, task_id: str) -> None:
    """Remove one task from the queue, wherever it has got to.

    `queue_common.remove_task` clears a FAILED task and the task's
    project folder, which is most of the job and not all of it: a task
    still waiting in `pending`, or one the worker has already picked up
    into `in_progress`, is left behind by it. That is worth more than
    tidiness -- a task belonging to a run that no longer exists is the
    worker spending hours on results nobody can read, and the run page
    that would have shown them is gone.

    A task the worker is in the middle of is removed too. It will fail
    on its own missing file, which is the right outcome: the run it
    belonged to does not exist any more.
    """
    queue_common.remove_task(queue, task_id)  # failed/*.task.json + projects/<task_id>
    for folder in (queue.pending, queue.in_progress, queue.done, queue.failed):
        task_file = os.path.join(folder, f"{task_id}.task.json")
        for path in (task_file, task_file + ".error.log"):
            if not os.path.exists(path):
                continue
            try:
                os.remove(path)
            except OSError as exc:
                logger.warning("Could not remove %s: %s", path, exc)


@app.route("/runs/<run_id>/delete", methods=["POST"])
def delete_run(run_id):
    """Delete a run's folder, and any queue files its tasks still have.

    Guarded three ways, because there is no undo: the page asks first,
    the form has to come back with the run's own id typed in, and a run
    that is still going is refused outright.
    """
    # Every refusal below says so on the page it returns to. Redirecting
    # in silence is indistinguishable from a button that does nothing,
    # and the only account of what happened was a line in the server log
    # nobody watching the browser would ever see.
    if _is_running(run_id) or _driven_elsewhere(run_id):
        logger.warning("Refusing to delete run %s -- it is still running.", run_id)
        return redirect(url_for(
            "run_status", run_id=run_id,
            error="This run is still going. Stop it first, then delete it.",
        ))

    if request.form.get("confirm_run_id", "").strip() != run_id:
        logger.warning("Refusing to delete run %s -- confirmation did not match.", run_id)
        return redirect(url_for(
            "run_status", run_id=run_id,
            error=f"Nothing was deleted -- the confirmation did not match {run_id}.",
        ))

    try:
        run = Run.load(run_id)
    except (OSError, ValueError):
        logger.warning("Cannot load run %s to delete it.", run_id)
        return redirect(url_for("index", error=f"Could not read run {run_id} to delete it."))

    # anything of this run's still sitting in the queue goes too, so
    # deleting a run really does leave nothing behind
    # Lazily, so deleting a run still works with the share down (or for a
    # CAD+PCB-only run with no queue configured): the per-task removals below
    # already tolerate failing individually.
    try:
        queue = resilient_io.queue_from_env("ANSYS_ANALYZE_QUEUE_PATH")
    except EnvironmentError:
        queue = None
    # Its eigenmode run and refinements are parts of it and go with it.
    for each in [*companion.parts_of(run), run]:
        if queue is not None:
            for combo in each.state.get("combos", {}).values():
                task_id = combo.get("task_id")
                if not task_id:
                    continue
                try:
                    _clear_queued_task(queue, task_id)
                except OSError as exc:
                    logger.warning("Could not clear queue files for task %s: %s", task_id, exc)
            try:
                queue_hold.remove_held(queue, each.run_id)
            except OSError as exc:
                logger.warning("Could not clear the held tasks of run %s: %s", each.run_id, exc)
        shutil.rmtree(each.run_dir, ignore_errors=True)
    logger.info("Deleted run %s", run_id)
    return redirect(url_for("index"))


@app.route("/runs/<run_id>/common_dimensions.txt")
def run_common_dimensions(run_id):
    run = Run.load(run_id)
    return send_from_directory(run.run_dir, "common_dimensions.txt", mimetype="text/plain")


@app.route("/runs/<run_id>/status.json")
def run_status_json(run_id):
    """What the run page polls every few seconds.

    Each combination goes out as one short string -- its phases, in
    order -- and only for combinations that can still change: a skipped
    one never will, and its parameters and reason were already rendered
    into the page. Sending the whole state instead meant a large sweep
    re-sent megabytes on every poll.
    """
    run = Run.load(run_id)
    if run.parent_id:
        run = Run.load(run.parent_id)
        run_id = run.run_id
    shown = _shown_run(run)
    cad_pcb_only = _is_cad_pcb_only(run)
    prog = _progress_for(shown.state, shown.analysis_settings)
    elsewhere = _driven_elsewhere(run_id)
    stage = run.state.get("stage")
    return jsonify({
        "run_id": run.run_id,
        "cad_pcb_only": cad_pcb_only,
        "stage": stage,
        "stage_display": _run_stage_display(stage, prog["failed"], _going(run_id, stage, elsewhere),
                                            shown=run_manager.displayed_stage(stage, run.state.get("combos")),
                                            cad_pcb_only=cad_pcb_only),
        "progress": prog,
        "error": run.state.get("error"),
        "is_running": _is_running(run_id) or bool(elsewhere),
        "is_stopping": _is_stopping(run_id),
        "driven_elsewhere": elsewhere,
        # so the page can reload itself once, when the plot first appears
        "plot_ready": os.path.exists(os.path.join(run.plots_dir, plotting.PLOT_FILENAME)),
        "tdr_ready": False if cad_pcb_only else tdr.has_tdr(run),
        "tdr_job": None if cad_pcb_only else tdr_queue.QUEUE.get(run.run_id),
        "combos": {
            combo_id: _phase_csv(shown, combo)
            for combo_id, combo in shown.state["combos"].items()
            if not combo.get("skip_reason")
        },
    })


def _read_results_csv(run):
    csv_path = os.path.join(run.plots_dir, plotting.RESULTS_FILENAME)
    if not os.path.exists(csv_path):
        return None
    try:
        df = pd.read_csv(csv_path)
    except (OSError, ValueError):
        logger.warning("Could not read results for run %s", run.run_id)
        return None
    # Results from before the distortion option was removed still have its columns.
    return df.drop(columns=[c for c in df.columns if parameter_meta.is_retired(c)])


def _results_frame(run):
    """This run's combined results table, or None if it has none yet.

    A run that has been refined also carries its refinements' rows: the
    fine data sits in the same table as the broad data, told apart by the
    `sweep` column (and `refinement`, which says which run), so the plot
    can show either or both.
    """
    df = _read_results_csv(run)
    if df is None:
        return None
    children = []
    for child in companion.refinements_of(run):
        fine = _read_results_csv(child)
        if fine is not None and not fine.empty:
            children.append(fine.assign(**{plotting.REFINEMENT_COLUMN: child.run_id}))
    if children:
        df = pd.concat([df, *children], ignore_index=True)
    return df


def _smith_options(df) -> list:
    """The reflection ports a Smith chart can show for this table, for the
    plot picker. Empty -- so no Smith option at all -- when there are none,
    as for an eigenmode-only run."""
    if df is None:
        return []
    return [
        {"value": port, "label": smith.PORT_LABELS.get(port, port.upper())}
        for port in smith.available_ports(df)
    ]


def _run_plot_kinds(plot_exists: bool, smith_options: list, tdr_ready: bool, tdr_can_generate: bool) -> list:
    """Plot modes offered on a run's Results section."""
    kinds = []
    if plot_exists:
        kinds.append({"value": "cartesian", "label": "Cartesian"})
        if smith_options:
            kinds.append({"value": "smith", "label": "Smith chart"})
    if tdr_ready or tdr_can_generate:
        kinds.append({"value": "tdr", "label": "TDR"})
    return kinds


def _port_impedance_ohm(run) -> float:
    """The reference a run's S-parameters were computed against, for the
    ohm readout of a Smith chart. Matches the solver's own default."""
    return float(run.analysis_settings.get("port_impedance_ohm", 50.0))


def _plot_filters(args) -> Dict[str, list]:
    """The results filter, read out of the plot URL.

    One `f_<column>` per swept parameter (and `f_mode` for a run with
    several modes), holding the values still
    ticked (`f_chip_width=0.25,0.5`). A parameter with no entry is
    not filtered, which is what leaving every box ticked means.
    """
    filters = {}
    for key, value in args.items(multi=False):
        if not key.startswith("f_"):
            continue
        filters[key[2:]] = [v for v in value.split(",") if v != ""]
    return filters


@app.route("/runs/<run_id>/plot")
def run_plot(run_id):
    """The figure itself, rendered for the requested axes and theme.

    Served as its own document so the run page can embed it in an iframe
    and swap axes by reloading just the figure, rather than rebuilding
    the whole page (the embedded plotly.js is far and away the largest
    thing on it).
    """
    if request.args.get("view") == "tdr":
        return run_tdr_plot(run_id)

    run = Run.load(run_id)
    df = _results_frame(run)
    if df is None:
        return send_from_directory(run.plots_dir, plotting.PLOT_FILENAME)

    df = plotting.apply_filters(df, _plot_filters(request.args))
    if plotting.has_sparameters(df):
        df = plotting.apply_view(df, request.args.get("data", plotting.VIEW_BOTH))
        if df.empty:
            return Response(
                "<!doctype html><meta charset='utf-8'>"
                "<p style='font:14px system-ui;color:#888;padding:2rem;text-align:center'>"
                "No fine-range data for this selection yet -- refine the run, or pick another view.</p>",
                mimetype="text/html")
    if df.empty:
        return Response(
            "<!doctype html><meta charset='utf-8'>"
            "<p style='font:14px system-ui;color:#888;padding:2rem;text-align:center'>"
            "Every point is filtered out -- tick a value back on to see the plot.</p>",
            mimetype="text/html",
        )

    if request.args.get("view") == "smith":
        return Response(smith.smith_html(
            df,
            port=request.args.get("port", smith.DEFAULT_PORT),
            reference_ohm=_port_impedance_ohm(run),
            dark=request.args.get("theme") == "dark",
            plotlyjs_src=url_for("plotly_js"),
        ), mimetype="text/html")

    solution_type = registry.solution_type_of(run.config.get("analysis_settings", {}))
    axes = plotting.default_axes(df, run.sweep_param_names, solution_type)
    html = plotting.figure_html(
        df,
        run.sweep_param_names,
        x=request.args.get("x") or axes["x"],
        y=request.args.get("y") or axes["y"],
        color=request.args.get("color", axes["color"]) or None,
        solution_type=solution_type,
        dark=request.args.get("theme") == "dark",
        plotlyjs_src=url_for("plotly_js"),
        mode_markers=(companion.mode_markers(run, df["combo_id"].unique())
                      if plotting.has_sparameters(df) and "combo_id" in df.columns else None),
        run_configs={None: run.config},
    )
    return Response(html, mimetype="text/html")


def _chip_field_file(run, combo_id: str) -> Optional[str]:
    """The chip's exported field samples for one combination, if post-
    processing got that far. It lands in the per-mode folder, whose name
    depends on the setup, so it is searched for rather than assumed."""
    pattern = os.path.join(run.combo_path(combo_id), "*", "chip_mag_E.fld")
    matches = sorted(glob.glob(pattern))
    return matches[0] if matches else None


def _chip_field_combos(run) -> list:
    """Combinations that have chip field data to draw.

    Only a post-processed combination can have any, so the state is
    filtered before the filesystem is touched at all: a sweep with
    thousands of combinations was otherwise costing one glob each on
    every page load, and (through `combo_dir`) leaving an empty folder
    behind for every combination it looked at.
    """
    return [
        combo_id for combo_id, combo in run.state.get("combos", {}).items()
        if combo.get("post_status") == "done" and _chip_field_file(run, combo_id)
    ]


def _chip_field_entries(run, combo_ids) -> list:
    """Top-face samples per combination, ready to draw."""
    entries = []
    for combo_id in combo_ids:
        path = _chip_field_file(run, combo_id)
        if not path:
            continue
        try:
            points = eigenmode_fields.read_field_points(path)
        except OSError:
            logger.warning("Could not read %s", path)
            continue
        if not points:
            continue
        axis = eigenmode_fields.thin_axis(points)
        highest = max(c[axis] for c, _ in points)
        extent = highest - min(c[axis] for c, _ in points)
        band = extent * 0.02
        top = [(c, v) for c, v in points if c[axis] >= highest - band]
        entries.append({"label": combo_id, "points": top or points, "axis": axis})
    return entries


@app.route("/runs/<run_id>/heatmap")
def run_heatmap(run_id):
    """Chip top-face |E|, for one combination or all of them at once."""
    run = Run.load(run_id)
    run = companion.prerequisite_of(run) or run   # the fields are the eigenmode part's
    wanted = request.args.get("combo") or "all"
    available = _chip_field_combos(run)
    combos = available if wanted == "all" else [c for c in available if c == wanted]

    # "All variants" is capped: each panel is a full interpolated
    # surface, so a sweep with hundreds of them would be tens of
    # megabytes and unreadable. Pick one from the list to see it alone.
    note = None
    if len(combos) > eigenmode_fields.MAX_HEATMAP_PANELS:
        note = (f"Showing {eigenmode_fields.MAX_HEATMAP_PANELS} of {len(combos)} variants -- "
                f"pick one from the list above to see it on its own.")
        combos = combos[:eigenmode_fields.MAX_HEATMAP_PANELS]

    html = eigenmode_fields.chip_heatmap_html(
        _chip_field_entries(run, combos),
        dark=request.args.get("theme") == "dark",
        plotlyjs_src=url_for("plotly_js"),
        note=note,
    )
    return Response(html, mimetype="text/html")


@app.route("/plotly.js")
def plotly_js():
    """Plotly itself, served once and cached.

    The figure is re-rendered on every axis change, and inlining the
    library into each render means re-sending several megabytes each
    time. Served from here it is fetched once per browser session. It
    comes out of the installed plotly package, so this still works with
    no internet connection.
    """
    from plotly.offline import get_plotlyjs

    response = Response(get_plotlyjs(), mimetype="application/javascript")
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


# The STEP viewer's third-party files, served from microwave_package/vendor/
# (see fetch_vendor.py). Only these names are servable, and the .wasm has
# to go out as application/wasm or the browser refuses to stream-compile it.
_VENDOR_MIME = {
    "three.module.min.js": "application/javascript",
    "OrbitControls.js": "application/javascript",
    "occt-import-js.js": "application/javascript",
    "occt-import-js.wasm": "application/wasm",
}


def _step_viewer_available() -> bool:
    """Whether fetch_vendor.py has been run -- the "3D view" button is
    hidden until it has."""
    return all((paths.VENDOR_DIR / name).is_file() for name in _VENDOR_MIME)


@app.route("/vendor/<name>")
def vendor_file(name):
    if name not in _VENDOR_MIME:
        return Response("not found", status=404)
    response = send_from_directory(str(paths.VENDOR_DIR), name, mimetype=_VENDOR_MIME[name])
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


# The STEP files a combination has, by part: the two the 3D view draws from.
STEP_PARTS = ("box", "lid_inside")


def _step_file(run, combo_id: str, part: str) -> Optional[str]:
    """Where one part's STEP file is, or None when the combination has none.

    The path the run recorded is used while it exists. Otherwise the file
    is found in the combination's folder by its name: a run moved to another
    disk records paths that no longer exist. The box alone falls back to the
    single assembly STEP of a run exported before the parts were split, and
    that fallback never picks up the lid's file.
    """
    recorded = (run.state["combos"][combo_id].get("step_paths") or {}).get(part)
    if recorded and os.path.exists(recorded):
        return recorded
    folder = run.combo_path(combo_id)
    if part == "box":
        matches = sorted(glob.glob(os.path.join(folder, "*_box.STEP"))) or [
            path for path in sorted(glob.glob(os.path.join(folder, "*.STEP")))
            if not path.endswith("_lid_inside.STEP")]
    else:
        matches = sorted(glob.glob(os.path.join(folder, f"*_{part}.STEP")))
    return matches[0] if matches else None


@app.route("/runs/<run_id>/combos/<combo_id>/step")
def combo_step_file(run_id, combo_id):
    """The raw STEP file of one part of a combination, for the in-browser
    3D view: the box by default, or `?part=lid_inside` for the lid."""
    try:
        run = Run.load(run_id)
    except (OSError, ValueError):
        return Response("run not found", status=404)
    if combo_id not in run.state.get("combos", {}):
        return Response("unknown combination", status=404)
    part = request.args.get("part", "box")
    if part not in STEP_PARTS:
        return Response("unknown part", status=404)
    step_path = _step_file(run, combo_id, part)
    if not step_path:
        return Response(f"no {part} STEP file for this combination", status=404)

    folder, filename = os.path.split(step_path)
    return send_from_directory(folder, filename, mimetype="model/step")


def _board_for(run, combo_id: str):
    """(board, note) for one combination: the PCB and the die, worked out
    from its dimensions.txt (see hfss/viewer_parts), or None with a note
    saying why they are not drawn."""
    path = os.path.join(run.combo_path(combo_id), "dimensions.txt")
    if not os.path.isfile(path):
        return None, "No dimensions.txt for this combination, so the PCB and the die are not drawn."
    try:
        with open(path, "r", encoding="utf-8") as f:
            values = eq.get_numeric_parameters(f.read())
    except (OSError, ValueError) as exc:
        return None, f"dimensions.txt could not be read ({exc}), so the PCB and the die are not drawn."
    return viewer_parts.board(values), None


@app.route("/runs/<run_id>/combos/<combo_id>/parts.json")
def combo_parts(run_id, combo_id):
    """What the 3D view draws for one combination: where its STEP files are,
    and the PCB and die from its dimensions. Whatever a run lacks is left
    out, with a note saying so."""
    try:
        run = Run.load(run_id)
    except (OSError, ValueError):
        return jsonify(ok=False, error="run not found"), 404
    if combo_id not in run.state.get("combos", {}):
        return jsonify(ok=False, error="unknown combination"), 404

    box = _step_file(run, combo_id, "box")
    lid = _step_file(run, combo_id, "lid_inside")
    notes = []
    # A run exported before the parts were split has one assembly STEP, which
    # may already hold the board and the die and the lid. Show that file as it
    # is, and draw nothing of our own on top of it.
    legacy = box is not None and not box.endswith("_box.STEP")
    if legacy:
        notes.append("This run predates the split: its one STEP is the whole assembly, shown as it is.")
        lid = None
        board = None
    else:
        board, note = _board_for(run, combo_id)
        if note:
            notes.append(note)
    return jsonify(
        combo_id=combo_id,
        box_url=url_for("combo_step_file", run_id=run_id, combo_id=combo_id) if box else None,
        lid_url=(url_for("combo_step_file", run_id=run_id, combo_id=combo_id, part="lid_inside")
                 if lid else None),
        board=board,
        notes=notes,
    )


# -- manufacturing files ---------------------------------------------------
# What a machine shop and a PCB fab need for one combination, listed in a
# panel on the run page and generated on demand. See workflow/manufacturing.

def _pipeline_busy() -> bool:
    """Whether any run of this process is driving SolidWorks/Altium/AEDT.
    A manufacturing job opens the same programs and the same base parts,
    and two same-named SolidWorks documents cannot be open at once."""
    return any(thread.is_alive() for thread in _active_threads.values())


def _manufacturing_target(run_id, combo_id):
    """(run, None) or (None, error response) for a manufacturing route."""
    try:
        run = Run.load(run_id)
    except (OSError, ValueError):
        return None, (jsonify(ok=False, error="run not found"), 404)
    if combo_id not in run.state.get("combos", {}):
        return None, (jsonify(ok=False, error="unknown combination"), 404)
    return run, None


@app.route("/runs/<run_id>/combos/<combo_id>/manufacturing.json")
def combo_manufacturing(run_id, combo_id):
    run, error = _manufacturing_target(run_id, combo_id)
    if error:
        return error
    groups = manufacturing.listing(run, combo_id)
    for group in groups:
        for entry in group["files"]:
            entry["url"] = (url_for("combo_manufacturing_file", run_id=run_id, combo_id=combo_id,
                                    key=entry["key"]) if entry["exists"] else None)
    return jsonify(
        combo_id=combo_id,
        groups=groups,
        generate_url=url_for("combo_manufacturing_generate", run_id=run_id, combo_id=combo_id),
        run_busy=_pipeline_busy(),
    )


@app.route("/runs/<run_id>/combos/<combo_id>/manufacturing/generate", methods=["POST"])
def combo_manufacturing_generate(run_id, combo_id):
    run, error = _manufacturing_target(run_id, combo_id)
    if error:
        return error
    group = (request.get_json(silent=True) or request.form or {}).get("group")
    if group not in manufacturing.GROUPS:
        return jsonify(ok=False, error="unknown group"), 400
    can, why = manufacturing.can_generate(run, combo_id, group)
    if not can:
        return jsonify(ok=False, error=why), 409
    if _pipeline_busy():
        return jsonify(ok=False, error="a run is using SolidWorks/Altium right now -- "
                                       "try again when it has finished"), 409
    started = manufacturing.JOBS.start(
        run_id, combo_id, group,
        lambda log: manufacturing.make_group(run, combo_id, group, log),
    )
    if not started:
        return jsonify(ok=False, error="already being generated"), 409
    return jsonify(ok=True), 202


@app.route("/runs/<run_id>/combos/<combo_id>/manufacturing/<key>")
def combo_manufacturing_file(run_id, combo_id, key):
    run, error = _manufacturing_target(run_id, combo_id)
    if error:
        return error
    spec = manufacturing.SPECS.get(key)
    if spec is None:
        return Response("unknown file", status=404)
    path = manufacturing.path_of(run, combo_id, key)
    if path is None:
        return Response("not generated yet", status=404)
    return send_file(path, mimetype=spec.mime, as_attachment=True,
                     download_name=manufacturing.download_name(run, combo_id, key))


@app.route("/runs/<run_id>/combos/<combo_id>/layout.png")
def combo_layout_image(run_id, combo_id):
    """The top-view PCB layout preview PNG rendered for a combination, if present."""
    try:
        run = Run.load(run_id)
    except (OSError, ValueError):
        return Response("run not found", status=404)
    if combo_id not in run.state.get("combos", {}):
        return Response("unknown combination", status=404)
    folder = run.combo_path(combo_id)
    if not os.path.isfile(os.path.join(folder, "layout.png")):
        return Response("no layout preview for this combination", status=404)
    return send_from_directory(folder, "layout.png", mimetype="image/png")


@app.route("/runs/<run_id>/combos/<combo_id>/details.json")
def combo_details(run_id, combo_id):
    """Everything the run page's combination window shows.

    Fetched per click rather than embedded in the page: a sweep can have
    hundreds of combinations, and only the one you actually clicked is
    ever needed.
    """
    try:
        run = Run.load(run_id)
    except (OSError, ValueError):
        return jsonify(error="run not found"), 404
    combo = run.state.get("combos", {}).get(combo_id)
    if combo is None:
        return jsonify(error="unknown combination"), 404

    def described(source):
        return [
            {
                "label": parameter_meta.label_for(name),
                "value": parameter_meta.format_value(name, value),
                "unit": parameter_meta.unit_for(name) or "",
            }
            for name, value in source.items()
        ]

    results = []
    df = _results_frame(run)
    if df is not None and "combo_id" in df.columns:
        rows = df[df["combo_id"] == combo_id]
        for _, row in rows.iterrows():
            values = []
            for column, label in plotting.result_fields().items():
                if column in row and pd.notna(row[column]):
                    values.append({"label": label, "value": f"{float(row[column]):.6g}"})
            results.append({"mode": int(row["mode"]) if pd.notna(row.get("mode")) else None,
                            "values": values})

    has_project = _combo_project_file(run, combo_id) is not None
    has_layout = os.path.isfile(os.path.join(run.combo_path(combo_id), "layout.png"))
    states = _phase_states(run, combo)
    return jsonify({
        "combo_id": combo_id,
        "swept": described(combo.get("params", {})),
        "pinned": described(run.parameter_defaults),
        # Every phase, in order, with the word for what it is doing --
        # the same eight the row's bar is made of, spelled out.
        "status": [
            {"label": phase["label"], "what": phase["what"], "state": states[phase["key"]]}
            for phase in run_manager.PHASES
        ],
        "skip_reason": combo.get("skip_reason"),
        "altium_error": combo.get("altium_error"),
        # None once its results are in: whatever went wrong before a retry
        # succeeded is history, not something to show beside "Done".
        "error": None if combo.get("post_status") == "done" else (
            combo.get("post_error") or combo.get("verify_error")
            or combo.get("model_error") or combo.get("step_error")),
        "results": results,
        "actions": {
            "parts_url": (url_for("combo_parts", run_id=run_id, combo_id=combo_id)
                          if _step_viewer_available() and combo.get("step_status") == "done" else None),
            "layout_url": (url_for("combo_layout_image", run_id=run_id, combo_id=combo_id)
                           if has_layout else None),
            "aedt_url": (url_for("open_combo_in_aedt", run_id=run_id, combo_id=combo_id)
                         if has_project else None),
            "start_url": url_for("index", from_run=run_id, combo=combo_id),
            "manufacturing_url": url_for("combo_manufacturing", run_id=run_id, combo_id=combo_id),
            "heatmap": bool(combo.get("post_status") == "done" and _chip_field_file(run, combo_id)),
        },
    })


@app.route("/runs/<run_id>/results.csv")
def run_results_csv(run_id):
    """The results table as the plot has it: for a run that was refined, the
    refinements' rows are in it too, told apart by the `sweep` column."""
    run = Run.load(run_id)
    df = _results_frame(run)
    if df is None:
        return send_from_directory(run.plots_dir, plotting.RESULTS_FILENAME, as_attachment=True)
    return Response(df.to_csv(index=False), mimetype="text/csv", headers={
        "Content-Disposition": f"attachment; filename={plotting.RESULTS_FILENAME}"})


@app.route("/runs/<run_id>/eigenmodes.csv")
def run_eigenmodes_csv(run_id):
    rows = companion.eigenmode_table(Run.load(run_id))
    return Response(pd.DataFrame(rows).to_csv(index=False), mimetype="text/csv", headers={
        "Content-Disposition": "attachment; filename=eigenmodes.csv"})


def _wants_json() -> bool:
    return (
        request.is_json
        or "application/json" in request.headers.get("Accept", "")
        or request.args.get("format") == "json"
    )


@app.route("/runs/<run_id>/tdr/generate", methods=["POST"])
def generate_tdr(run_id):
    """Queue a solved driven run for PyAEDT TDR extraction (FIFO + AEDT lock)."""
    try:
        run = Run.load(run_id)
    except (OSError, ValueError):
        if _wants_json():
            return jsonify(ok=False, error="run not found"), 404
        return redirect(url_for("index", error=f"Run {run_id} was not found."))

    if _is_cad_pcb_only(run):
        msg = "TDR extraction is disabled for CAD+PCB-only runs (no HFSS solve)."
        if _wants_json():
            return jsonify(ok=False, error=msg), 409
        return redirect(url_for("run_status", run_id=run_id, error=msg))

    if _is_running(run_id) or _driven_elsewhere(run_id):
        msg = "This run is currently running a pipeline build; try again once it finishes."
        if _wants_json():
            return jsonify(ok=False, error=msg), 409
        return redirect(url_for("run_status", run_id=run_id, error=msg))

    can, reason = tdr_queue.can_generate_tdr(run)
    if not can:
        if _wants_json():
            return jsonify(ok=False, error=reason), 409
        return redirect(url_for("run_status", run_id=run_id, error=reason))

    accepted, job = tdr_queue.QUEUE.enqueue(run.run_id)
    if _wants_json():
        return jsonify(ok=True, accepted=accepted, job=job), 202
    return redirect(url_for("run_status", run_id=run_id))


@app.route("/runs/<run_id>/tdr/plot")
def run_tdr_plot(run_id):
    """Render the run's PyAEDT TDR curves as a Plotly HTML document."""
    run = Run.load(run_id)
    df = tdr.load_run_tdr(run)
    html = tdr.tdr_html(
        df,
        combo=request.args.get("combo", "all"),
        port=request.args.get("port", "all"),
        reference_ohm=_port_impedance_ohm(run),
        dark=request.args.get("theme") == "dark",
        plotlyjs_src=url_for("plotly_js"),
    )
    return Response(html, mimetype="text/html")


@app.route("/runs/<run_id>/tdr.csv")
def run_tdr_csv(run_id):
    """Combined per-combination PyAEDT TDR CSV for this run."""
    run = Run.load(run_id)
    df = tdr.load_run_tdr(run)
    if df.empty:
        return Response("No TDR data available for this run.", status=404)
    return Response(df.to_csv(index=False), mimetype="text/csv", headers={
        "Content-Disposition": f"attachment; filename={tdr.TDR_CSV_FILENAME}"})


# -- comparing runs ----------------------------------------------------------
# A run id as Run.create makes them. Anything else in a comparison URL is
# dropped rather than joined onto a path.
_RUN_ID = re.compile(r"[A-Za-z0-9_\-]+")


def _requested_run_ids(args) -> list:
    """The run ids a comparison URL names, each once, oldest first.

    Read both as repeated `runs=` -- what the run list's checkboxes send
    -- and as one comma-separated `runs=`, which is how the comparison
    page links to itself. A run id is its start time, so sorted is oldest
    first: the first run made is the one the others are measured against.
    """
    wanted = []
    for value in args.getlist("runs"):
        for run_id in value.split(","):
            run_id = run_id.strip()
            if _RUN_ID.fullmatch(run_id) and run_id not in wanted:
                wanted.append(run_id)
    return sorted(wanted)


def _compared_runs(args):
    """The runs a comparison URL asks for, ready to compare -- and what to
    say about any that could not be."""
    notes, runs = [], []
    # oldest first unless `order=id,id,...` (the page's drag and drop) says otherwise
    ids = _requested_run_ids(args)
    wanted = [r for r in args.get("order", "").split(",") if r in ids]
    ids = list(dict.fromkeys(wanted + ids))
    for run_id in ids:
        try:
            runs.append(Run.load(run_id))
        except (OSError, ValueError):
            logger.warning("Cannot load run %s to compare it.", run_id)
            notes.append(f"{run_id} could not be read, so it is not in this comparison.")
    if len(runs) > compare.MAX_RUNS:
        notes.append(f"A comparison takes up to {compare.MAX_RUNS} runs, so the "
                     f"{len(runs) - compare.MAX_RUNS} most recent were left out.")
        runs = runs[:compare.MAX_RUNS]
    # `n_<run id>=name`: what this comparison calls a run (see compare.compared)
    aliases = {key[2:]: value for key, value in args.items(multi=False)
               if key.startswith("n_") and _RUN_ID.fullmatch(key[2:])}
    entries = compare.compared(
        runs, [_run_name(run) for run in runs], [_results_frame(run) for run in runs], aliases)
    return entries, notes


def _saved_args(args):
    """A comparison URL's arguments -- or, for `?saved=<id>` with no runs
    of its own, the runs and names that saved comparison holds."""
    saved = saved_compares.get(args.get("saved", ""))
    if saved is None:
        return args, saved
    from werkzeug.datastructures import MultiDict
    if args.getlist("runs"):
        # The saved comparison with its runs changed (added, removed): the
        # runs asked for, and the names it gave to those of them it knew.
        merged = MultiDict(args)
        for run_id, name in saved["names"].items():
            if "n_" + run_id not in merged:
                merged["n_" + run_id] = name
        return merged, saved
    merged = MultiDict(args)
    merged.setlist("runs", [",".join(saved["runs"])])
    merged["order"] = ",".join(saved["runs"])
    for run_id, name in saved["names"].items():
        merged["n_" + run_id] = name
    return merged, saved


def _compared_view(entry) -> dict:
    """One compared run, as the comparison page's key lists it."""
    run = entry.run
    results = entry.results if entry.has_results else None
    return {
        "run_id": entry.run_id,
        "letter": entry.letter,
        "name": entry.name,
        "title": entry.title,
        "own_title": entry.own_title or entry.title,
        "renamed": bool(entry.own_title),
        "slot": entry.slot,
        "url": url_for("run_status", run_id=entry.run_id),
        "started_text": _fmt_dt(_run_started(run)),
        "solution_type": registry.solution_type_of(run.analysis_settings),
        "swept_text": ", ".join(
            f'{parameter_meta.label_for(p["name"])} ×{len(p.get("values", []))}'
            for p in run.config.get("sweep_params", [])),
        "rows": len(results) if results is not None else 0,
        "combos": results["combo_id"].nunique() if results is not None and "combo_id" in results else 0,
    }


def _compare_plot_kinds(has_results: bool, smith_options: list, tdr_ready: bool) -> list:
    """Plot modes offered on the comparison page's Plot section."""
    kinds = []
    if has_results:
        kinds.append({"value": "cartesian", "label": "Cartesian"})
        if smith_options:
            kinds.append({"value": "smith", "label": "Smith chart"})
    if tdr_ready:
        kinds.append({"value": "tdr", "label": "TDR"})
    return kinds


@app.route("/compare")
def compare_runs():
    """Several runs on one page: what they were made with and where that
    differs, their numbers point by point, and their results in one plot.

    Opened from the run list with the runs ticked. Everything below the
    settings works on the runs that have results; one that has none yet
    is still listed, and its settings still compared.
    """
    args, saved = _saved_args(request.args)
    entries, notes = _compared_runs(args)
    runs = [entry.run for entry in entries]
    swept = compare.swept_names(runs)
    others = compare.other_names(entries, swept)
    df = compare.combined_results(entries)
    tdr_df, _ = compare.combined_tdr(entries)
    tdr_ports = tdr.available_ports(tdr_df) if not tdr_df.empty else []
    tdr_ready = bool(tdr_ports)

    solution_types = list(dict.fromkeys(registry.solution_type_of(r.analysis_settings) for r in runs))
    if len(solution_types) > 1:
        notes.append(
            f"These runs solved different things ({', '.join(solution_types)}). Their results "
            "share a column only where the name is the same, which is not always the same meaning."
        )
    notes += [f"{entry.name} has no results yet, so only its settings are compared here."
              for entry in entries if not entry.has_results]
    if len(entries) == 1:
        notes.append("There is only one run here -- tick another on the run list to compare it with.")

    differing, shared = compare.setting_rows(runs, held=[entry.held for entry in entries])
    axes = (compare.default_axes(df, swept, solution_types[0]) if not df.empty
            else {"x": None, "y": None, "color": None})
    table, table_note = compare.side_by_side(df, entries, swept)
    runs_param = ",".join(entry.run_id for entry in entries)
    views = [_compared_view(entry) for entry in entries]

    smith_options = _smith_options(df) if not df.empty else []
    plot_kinds = _compare_plot_kinds(not df.empty, smith_options, tdr_ready)
    saved_options = dict((saved or {}).get("options", {}))
    url_view = request.args.get("view", "").strip()
    if url_view in ("cartesian", "smith", "tdr"):
        saved_options["kind"] = url_view
    url_tdr_port = request.args.get("tdr_port", "").strip()
    if url_tdr_port:
        saved_options["tdr_port"] = url_tdr_port
    url_port = request.args.get("port", "").strip()
    if url_port:
        if url_view == "tdr" and not url_tdr_port:
            saved_options["tdr_port"] = url_port
        else:
            saved_options["port"] = url_port

    valid_kinds = [k["value"] for k in plot_kinds]
    requested_kind = saved_options.get("kind", "")
    if requested_kind in ("s11", "s22"):
        requested_kind = "smith"
    default_plot_kind = (
        requested_kind if requested_kind in valid_kinds
        else (valid_kinds[0] if valid_kinds else "cartesian")
    )
    valid_smith_ports = [o["value"] for o in smith_options]
    requested_smith_port = (
        saved_options.get("kind") if saved_options.get("kind") in ("s11", "s22")
        else saved_options.get("port", "all")
    )
    default_smith_port = requested_smith_port if requested_smith_port in valid_smith_ports else "all"
    requested_tdr_port = saved_options.get("tdr_port", "all")
    default_tdr_port = requested_tdr_port if requested_tdr_port in tdr_ports else "all"

    return render_template(
        "compare.html",
        entries=views,
        entries_by_id={view["run_id"]: view for view in views},
        symbols=plotting.RUN_SYMBOLS,
        notes=notes,
        differing=differing,
        shared=shared,
        unknown_values=(compare.NOT_RECORDED, compare.NOT_APPLICABLE),
        has_results=not df.empty,
        axis_options=plotting.axis_options(df, swept, others) if not df.empty else [],
        y_group_options=plotting.sparam_group_options(df) if not df.empty else [],
        smith_options=smith_options,
        plot_kinds=plot_kinds,
        default_plot_kind=default_plot_kind,
        default_smith_port=default_smith_port,
        tdr_ready=tdr_ready,
        tdr_ports=tdr_ports,
        default_tdr_port=default_tdr_port,
        default_x=axes["x"],
        default_y=axes["y"],
        default_color=axes["color"] or "",
        filter_options=plotting.filter_options(df, swept, others, with_runs=False) if not df.empty else [],
        run_id_column=plotting.RUN_ID_COLUMN,
        run_column=plotting.RUN_COLUMN,
        table=table,
        table_note=table_note,
        palette=plotting.RUN_COLOURS,
        runs_param=runs_param,
        change_url=url_for("index", compare=runs_param, **({"saved": saved["id"]} if saved else {})) + "#runs",
        saved=saved,
        saved_options=saved_options,
        saved_list=saved_compares.listing(),
    )


@app.route("/compare/saved", methods=["POST"])
def compare_saved_create():
    """Save the comparison on the page (or, with an `id`, update that one)."""
    body = request.get_json(silent=True) or {}
    try:
        saved = saved_compares.save(body.get("name", ""), body, body.get("id"))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    return jsonify(saved)


@app.route("/compare/saved/<compare_id>/rename", methods=["POST"])
def compare_saved_rename(compare_id):
    body = request.get_json(silent=True) or {}
    saved = saved_compares.rename(compare_id, body.get("name", ""))
    if saved is None:
        return jsonify(error="No such saved comparison, or an empty name."), 400
    return jsonify(saved)


@app.route("/compare/saved/<compare_id>/delete", methods=["POST"])
def compare_saved_delete(compare_id):
    if not saved_compares.delete(compare_id):
        return jsonify(error="No such saved comparison."), 404
    return jsonify(ok=True)


def _cutline_payload():
    if request.is_json:
        data = request.get_json(silent=True)
        if data is not None:
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data
        return {}
    return request.form


def _wants_html_redirect() -> bool:
    return not _wants_json() and "text/html" in request.headers.get("Accept", "")


@app.route("/cutlines", methods=["GET"])
def cutlines_list():
    return jsonify(cutlines=_cutlines_for_display())


@app.route("/cutlines", methods=["POST"])
def cutlines_create():
    try:
        body = _cutline_payload()
        record = cutlines.create_cutline(body.get("message"), at=body.get("at"))
    except ValueError as error:
        if _wants_html_redirect():
            return redirect(url_for("index", error=str(error)) + "#runs")
        return jsonify(error=str(error)), 400
    if _wants_html_redirect():
        return redirect(url_for("index") + "#runs")
    return jsonify(_cutline_view(record)), 201


@app.route("/cutlines/<cutline_id>", methods=["POST", "PATCH", "PUT"])
def cutlines_update(cutline_id):
    try:
        body = _cutline_payload()
        kwargs = {}
        if "message" in body:
            kwargs["message"] = body.get("message")
        if "at" in body:
            kwargs["at"] = body.get("at")
        record = cutlines.update_cutline(cutline_id, **kwargs)
    except ValueError as error:
        if _wants_html_redirect():
            return redirect(url_for("index", error=str(error)) + "#runs")
        return jsonify(error=str(error)), 400
    if record is None:
        if _wants_html_redirect():
            return redirect(url_for("index", error="No such cutline.") + "#runs")
        return jsonify(error="No such cutline."), 404
    if _wants_html_redirect():
        return redirect(url_for("index") + "#runs")
    return jsonify(_cutline_view(record))


@app.route("/cutlines/<cutline_id>/delete", methods=["POST"])
@app.route("/cutlines/<cutline_id>", methods=["DELETE"])
def cutlines_delete(cutline_id):
    if not cutlines.delete_cutline(cutline_id):
        if _wants_html_redirect():
            return redirect(url_for("index", error="No such cutline.") + "#runs")
        return jsonify(error="No such cutline."), 404
    if _wants_html_redirect():
        return redirect(url_for("index") + "#runs")
    return jsonify(ok=True)


@app.route("/compare/plot")
def compare_plot():
    """The comparison's figure, for the axes, filter and theme asked for --
    the comparison page's counterpart of `run_plot`."""
    entries, _ = _compared_runs(request.args)
    dark = request.args.get("theme") == "dark"
    if request.args.get("view") == "tdr":
        scheme = "dark" if dark else "light"
        tdr_df, missing = compare.combined_tdr(entries)
        if tdr_df.empty:
            return Response(
                tdr._empty_html("None of these runs has TDR data yet.", scheme),
                mimetype="text/html",
            )
        tdr_df = plotting.apply_filters(tdr_df, _plot_filters(request.args))
        if tdr_df.empty:
            return Response(
                tdr._empty_html(
                    "Every point is filtered out -- tick a value back on to see the plot.",
                    scheme,
                ),
                mimetype="text/html",
            )
        port = request.args.get("tdr_port") or request.args.get("port") or "all"
        note_parts = []
        if missing:
            note_parts.append(f"No TDR data yet for {', '.join(missing)}.")
        missing_port = compare.runs_without_tdr_port(tdr_df, port)
        if missing_port:
            port_label = tdr.port_label_from_column(port)
            note_parts.append(f"No {port_label} TDR data for {', '.join(missing_port)}.")
        references = {_port_impedance_ohm(entry.run) for entry in entries}
        reference_ohm = _port_impedance_ohm(entries[0].run) if entries else tdr.DEFAULT_REFERENCE_OHM
        if len(references) > 1:
            note_parts.append(
                f"Reference line uses {reference_ohm:g} ohm (the first run's port impedance)."
            )
        return Response(tdr.tdr_html(
            tdr_df,
            port=port,
            reference_ohm=reference_ohm,
            dark=dark,
            plotlyjs_src=url_for("plotly_js"),
            run_colours=plotting.run_colours([entry.name for entry in entries], dark),
            note=" ".join(note_parts) if note_parts else None,
        ), mimetype="text/html")

    df = compare.combined_results(entries)
    if df.empty:
        return Response(
            "<!doctype html><meta charset='utf-8'>"
            "<p style='font:14px system-ui;color:#888;padding:2rem;text-align:center'>"
            "None of these runs has results to plot yet.</p>",
            mimetype="text/html",
        )
    swept = compare.swept_names(entry.run for entry in entries)
    # the first run's solver, as the page itself opens on
    solution_type = registry.solution_type_of(entries[0].run.analysis_settings)
    # What the page opens on, for any axis the URL leaves out. An empty
    # `color` is the "(none)" choice, which is not the same as no choice.
    axes = compare.default_axes(df, swept, solution_type)
    x, y = request.args.get("x") or axes["x"], request.args.get("y") or axes["y"]
    color = request.args.get("color", axes["color"]) or None

    df = plotting.apply_filters(df, _plot_filters(request.args))
    if df.empty:
        return Response(
            "<!doctype html><meta charset='utf-8'>"
            "<p style='font:14px system-ui;color:#888;padding:2rem;text-align:center'>"
            "Every point is filtered out -- tick a value back on to see the plot.</p>",
            mimetype="text/html",
        )

    if request.args.get("view") == "smith":
        # Γ is referenced to each run's own port impedance already, so only
        # the ohm readout depends on it: the first run's is used, and says so.
        references = {_port_impedance_ohm(entry.run) for entry in entries}
        smith_note = None
        if len(references) > 1:
            smith_note = (f"These runs have different port impedances; the ohm readout uses "
                          f"{_port_impedance_ohm(entries[0].run):g} ohm, the first run's.")
        return Response(smith.smith_html(
            df,
            port=request.args.get("port", smith.DEFAULT_PORT),
            reference_ohm=_port_impedance_ohm(entries[0].run),
            dark=dark,
            plotlyjs_src=url_for("plotly_js"),
            run_colours=plotting.run_colours([entry.name for entry in entries], dark),
            note=smith_note,
        ), mimetype="text/html")

    off_axes = compare.runs_off_axes(df, x, None if y in plotting.SPARAM_PAIR_GROUPS else y)
    html = plotting.figure_html(
        df,
        swept,
        x=x,
        y=y,
        color=color,
        solution_type=solution_type,
        dark=dark,
        plotlyjs_src=url_for("plotly_js"),
        other_param_names=compare.other_names(entries, swept),
        # `symbol` missing: the shape follows the run; empty: one shape for all
        symbol=request.args.get("symbol"),
        # every compared run, hidden or not, so each keeps its own colour
        run_colours=plotting.run_colours([entry.name for entry in entries], dark),
        note=(f"Nothing from {', '.join(off_axes)} on these axes -- "
              f"{'it has' if len(off_axes) == 1 else 'they have'} no values for them."
              if off_axes else None),
        run_configs={entry.run_id: entry.run.config for entry in entries},
    )
    return Response(html, mimetype="text/html")


@app.route("/compare/results.csv")
def compare_results_csv():
    """Every compared run's results in one CSV, each row saying which run."""
    entries, _ = _compared_runs(request.args)
    df = compare.combined_results(entries)
    if not df.empty:
        first = [plotting.RUN_ID_COLUMN, plotting.RUN_COLUMN]
        df = df[first + [column for column in df.columns if column not in first]]
    name = "comparison_" + "-".join(entry.run_id.removeprefix("run_") for entry in entries)
    # With a byte-order mark, because Excel reads a CSV without one in the
    # system code page -- and every run's name here has a "·" in it.
    return Response(
        "﻿" + df.to_csv(index=False), mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
    )


def main() -> None:
    # 5000 unless PORT says otherwise, so a second instance can be run
    # beside one that is already serving without having to stop it.
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", 5000)), debug=False)


if __name__ == "__main__":
    main()

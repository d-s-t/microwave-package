"""
FIFO AEDT job queue for generating PyAEDT TDR data on existing solved runs.

Older DrivenModal / LaunchStudy runs that finished before TDR extraction was
part of post-processing still have their solved ``.aedt`` project files on
disk. Clicking "Generate TDR" in the web UI enqueues the run here so HTTP
requests return at once, jobs execute strictly one at a time in FIFO order,
and each combo's AEDT access enters ``model_builder.one_aedt_at_a_time`` with
``save=False`` so solved projects on disk are never overwritten or collided
with.
"""
from __future__ import annotations

import glob
import logging
import os
import queue as queue_module
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from ..hfss import model_builder, registry
from ..hfss.driven import tdr
from . import stages
from .run_manager import Run

logger = logging.getLogger("microwave_package")


def combo_project_and_dir(run, combo_id: str) -> Optional[Tuple[str, str]]:
    """Return ``(project_file, output_dir)`` for a combination's ``.aedt``, or None.

    Uses ``run.combo_path(combo_id)`` rather than ``combo_dir`` so checking
    never creates empty directories on disk.
    """
    combo = run.state.get("combos", {}).get(combo_id, {})
    candidate_dirs = []
    if combo.get("analysis_dir") and os.path.isdir(combo["analysis_dir"]):
        candidate_dirs.append(combo["analysis_dir"])
    combo_path = run.combo_path(combo_id)
    if os.path.isdir(combo_path) and combo_path not in candidate_dirs:
        candidate_dirs.append(combo_path)

    expected_names = [
        f"{run.run_id}__{combo_id}.aedt",
        f"{combo_id}.aedt",
    ]
    for folder in candidate_dirs:
        for name in expected_names:
            candidate = os.path.join(folder, name)
            if os.path.isfile(candidate):
                return candidate, folder
        matches = sorted(glob.glob(os.path.join(folder, "*.aedt")))
        if matches:
            return matches[0], folder
    return None


def eligible_combos(run) -> List[Tuple[str, str, str]]:
    """Solved combinations with an ``.aedt`` project ready for TDR extraction.

    Returns ``[(combo_id, project_file, output_dir), ...]`` in run order.
    """
    solver = registry.for_settings(run.analysis_settings)
    if solver.hfss_type != "DrivenModal":
        return []
    found: List[Tuple[str, str, str]] = []
    for combo_id, combo in run.state.get("combos", {}).items():
        if combo.get("skip_reason"):
            continue
        if combo.get("post_status") != "done" and combo.get("queue_status") != "done":
            continue
        located = combo_project_and_dir(run, combo_id)
        if located is not None:
            project_file, out_dir = located
            found.append((combo_id, project_file, out_dir))
    return found


def can_generate_tdr(run) -> Tuple[bool, Optional[str]]:
    """Whether ``run`` can enter the TDR queue, and why not if False."""
    solver = registry.for_settings(run.analysis_settings)
    if solver.hfss_type != "DrivenModal":
        return False, "TDR is only available for DrivenModal runs."
    if not eligible_combos(run):
        return False, "No solved .aedt project files found for this run."
    return True, None


@model_builder.one_aedt_at_a_time
def extract_combo_tdr(
    project_file: str,
    out_dir: str,
    analysis_settings: dict,
    solution_type: str,
    log: Callable[[str], None] = logger.info,
) -> Optional[str]:
    """Open one solved ``.aedt`` under the AEDT lock, extract TDR, close with ``save=False``."""
    from ansys.aedt.core import Hfss

    kwargs = {
        "project": project_file,
        "version": model_builder.aedt_version_for(analysis_settings.get("aedt_version")),
        "new_desktop": False,
        "student_version": analysis_settings.get("student_version", True),
        "non_graphical": True,
        "remove_lock": True,
    }
    design_name = model_builder.design_name_in_project(project_file)
    if design_name:
        kwargs["design"] = design_name
    if solution_type:
        kwargs["solution_type"] = solution_type

    hfss = Hfss(**kwargs)
    try:
        return tdr.extract_and_save_tdr(hfss, out_dir=out_dir, log=log)
    finally:
        model_builder.close_project_safely(hfss, log=log, save=False)


class TdrQueue:
    """In-process FIFO queue + single daemon worker for AEDT TDR extraction."""

    def __init__(self, extractor: Callable[..., Optional[str]] = extract_combo_tdr) -> None:
        self._lock = threading.Lock()
        self._jobs: Dict[str, dict] = {}
        self._queue: "queue_module.Queue[str]" = queue_module.Queue()
        self._thread: Optional[threading.Thread] = None
        self._extractor = extractor

    def get(self, run_id: str) -> Optional[dict]:
        """Return a snapshot of ``run_id``'s latest TDR job state, or None."""
        with self._lock:
            job = self._jobs.get(run_id)
            return dict(job) if job else None

    def enqueue(self, run_id: str) -> Tuple[bool, dict]:
        """Queue ``run_id`` for FIFO TDR extraction.

        Returns ``(accepted, job_snapshot)``. ``accepted`` is False if the run
        is already ``queued`` or ``running`` (returning the existing job).
        """
        with self._lock:
            current = self._jobs.get(run_id)
            if current and current["state"] in ("queued", "running"):
                return False, dict(current)
            job = {
                "run_id": run_id,
                "state": "queued",
                "message": "Queued for AEDT",
                "error": None,
                "done": 0,
                "total": 0,
                "queued_at": time.time(),
                "started_at": None,
                "finished_at": None,
            }
            self._jobs[run_id] = job
            self._ensure_worker_locked()
            self._queue.put(run_id)
            return True, dict(job)

    def _ensure_worker_locked(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(
                target=self._worker_loop, daemon=True, name="tdr-aedt-queue"
            )
            self._thread.start()

    def _update(self, run_id: str, **fields) -> None:
        with self._lock:
            job = self._jobs.get(run_id)
            if job is not None:
                job.update(fields)

    def _worker_loop(self) -> None:
        while True:
            run_id = self._queue.get()
            try:
                self._process_run(run_id)
            except Exception as exc:  # never kill the shared worker thread
                logger.exception("TDR queue worker failed unexpectedly for %s", run_id)
                self._update(
                    run_id,
                    state="error",
                    error=str(exc) or exc.__class__.__name__,
                    message="TDR generation failed",
                    finished_at=time.time(),
                )
            finally:
                self._queue.task_done()

    def _process_run(self, run_id: str) -> None:
        self._update(run_id, state="running", started_at=time.time(), message="Inspecting run")
        run = Run.load(run_id)
        targets = eligible_combos(run)
        if not targets:
            self._update(
                run_id,
                state="error",
                error="No solved .aedt project files found for this run.",
                message="No solved .aedt files found",
                finished_at=time.time(),
            )
            return

        settings = run.analysis_settings
        solution_type = registry.for_settings(settings).hfss_type
        total = len(targets)
        self._update(run_id, total=total, done=0, message=f"Starting TDR (0/{total})")

        def log(msg: str) -> None:
            logger.info("tdr-queue %s: %s", run_id, msg)
            self._update(run_id, message=msg)

        errors: List[str] = []
        done_count = 0
        with stages._com_on_this_thread():
            for combo_id, project_file, out_dir in targets:
                if tdr.combo_tdr_path(run, combo_id) is not None:
                    done_count += 1
                    self._update(
                        run_id,
                        done=done_count,
                        message=f"{combo_id}: TDR already on disk ({done_count}/{total})",
                    )
                    continue
                self._update(
                    run_id,
                    message=f"Extracting TDR for {combo_id} ({done_count}/{total})",
                )
                try:
                    self._extractor(project_file, out_dir, settings, solution_type, log)
                    done_count += 1
                    self._update(
                        run_id,
                        done=done_count,
                        message=f"Extracted TDR for {combo_id} ({done_count}/{total})",
                    )
                except Exception as exc:
                    logger.exception("TDR extraction failed for %s/%s", run_id, combo_id)
                    errors.append(f"{combo_id}: {exc}")

        if errors and not tdr.has_tdr(run):
            self._update(
                run_id,
                state="error",
                error="; ".join(errors),
                message="TDR generation failed",
                finished_at=time.time(),
            )
            return

        msg = (
            f"TDR ready ({done_count}/{total})"
            if not errors
            else f"TDR ready ({done_count}/{total}; {len(errors)} failed)"
        )
        self._update(
            run_id,
            state="done",
            error="; ".join(errors) if errors else None,
            message=msg,
            finished_at=time.time(),
        )


QUEUE = TdrQueue()

"""
Shared AEDT session detection, GUI reuse, and safe GUI project opening.

Why this exists
---------------
1. On Windows, calling ``os.startfile(project_file)`` hands the ``.aedt``
   file to the single-instance ``ansysedtsv.exe`` / ``ansysedt.exe``
   handler. If an invisible headless (``-ng``) AEDT instance left over
   from a pipeline build, post-process, or TDR run is still running,
   Windows silently routes the file open to that invisible ``-ng``
   process so NO GUI window ever appears.
2. Conversely, when the user already has a visible GUI AEDT window open,
   PyAEDT callers (model build, validation, post-processing, TDR) used to
   hardcode ``non_graphical=not graphical`` (``True`` by default), which
   tries to start a second headless AEDT instead of attaching to the
   already-open GUI instance (which exposes a live gRPC port and accepts
   ``Hfss(..., new_desktop=False, non_graphical=False, close_on_exit=False)``).

This module centralizes:
- Discovering running AEDT processes and distinguishing GUI vs headless
  (``-ng`` / ``-nongraphical``) sessions using command-line tokens.
- Resolving ``Hfss(...)`` kwargs so all callers automatically reuse an
  open GUI AEDT session when present, with ``close_on_exit=False`` so
  cleanup closes only the project we opened and never the user's desktop.
- Safely shutting down an idle headless (``-ng``) AEDT session under the
  machine-wide AEDT lock before launching a visible GUI window.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import os
import re
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("microwave_package")

AEDT_STUDENT_EXECUTABLES = frozenset({"ansysedtsv.exe", "ansysedtsv"})
AEDT_FULL_EXECUTABLES = frozenset({"ansysedt.exe", "ansysedt"})
AEDT_ALL_EXECUTABLES = AEDT_STUDENT_EXECUTABLES | AEDT_FULL_EXECUTABLES

# Exact flag tokens AEDT accepts for non-graphical / headless mode.
# Checked per-token (not substring on a joined command line) so a project
# path containing "-ng" (e.g. "long-ng-trace.aedt") is never misclassified.
NON_GRAPHICAL_FLAGS = frozenset({
    "-ng",
    "--ng",
    "-nongraphical",
    "--nongraphical",
    "-non-graphical",
    "--non-graphical",
})

_VERSION_PATH_RE = re.compile(r"(?:^|[\\/])v(\d{3})(?:[\\/]|$)|(?:^|[\\/\s])(20\d{2}\.\d)", re.IGNORECASE)


class UnsupportedPlatformError(RuntimeError):
    """Raised when an OS-specific GUI launch operation is not available."""


@dataclass(frozen=True)
class AedtProcess:
    """One running AEDT desktop process discovered on this machine."""

    pid: int
    name: str
    cmdline: Tuple[str, ...]
    non_graphical: bool
    student_version: bool
    grpc_port: Optional[int] = None


@dataclass(frozen=True)
class AedtSessionState:
    """Running AEDT processes partitioned into GUI and headless sessions."""

    gui_processes: Tuple[AedtProcess, ...] = ()
    headless_processes: Tuple[AedtProcess, ...] = ()

    @property
    def has_gui(self) -> bool:
        return bool(self.gui_processes)

    @property
    def has_headless(self) -> bool:
        return bool(self.headless_processes)

    @property
    def headless_only(self) -> bool:
        return self.has_headless and not self.has_gui

    @property
    def any_running(self) -> bool:
        return self.has_gui or self.has_headless


def _is_non_graphical_cmdline(cmdline: Sequence[str]) -> bool:
    """True when `cmdline` carries an explicit AEDT non-graphical flag token."""
    return any(token.strip().lower() in NON_GRAPHICAL_FLAGS for token in cmdline if token)


def _extract_grpc_port(cmdline: Sequence[str]) -> Optional[int]:
    """Parse `-grpcsrv <port>` / `-grpcsrv <host>:<port>` / `-grpcsrv=<port>` from argv."""
    tokens = [t.strip() for t in cmdline if t]
    for idx, token in enumerate(tokens):
        low = token.lower()
        value: Optional[str] = None
        if low in ("-grpcsrv", "--grpcsrv") and idx + 1 < len(tokens):
            value = tokens[idx + 1]
        elif low.startswith("-grpcsrv=") or low.startswith("--grpcsrv="):
            value = token.split("=", 1)[1]
        if value:
            port_part = value.rsplit(":", 1)[-1]
            if port_part.isdigit():
                port = int(port_part)
                if port > 0:
                    return port
    return None


def _normalize_version_tokens(version: Optional[str]) -> Optional[Tuple[str, str]]:
    """Return `(dotted, short_three_digit)` for a version like '2025.2' or '2025.2SV'."""
    if not version:
        return None
    cleaned = re.sub(r"[A-Za-z]+$", "", str(version)).strip()
    if not cleaned:
        return None
    if "." in cleaned:
        short = cleaned[-4:].replace(".", "")
        return cleaned, short
    if len(cleaned) == 3 and cleaned.isdigit():
        return f"20{cleaned[:2]}.{cleaned[2]}", cleaned
    return cleaned, cleaned


def _version_matches_cmdline(version: Optional[str], cmdline: Sequence[str]) -> bool:
    """Whether `cmdline` belongs to `version` (or carries no version marker at all)."""
    tokens = _normalize_version_tokens(version)
    if tokens is None:
        return True
    dotted, short = tokens
    exe_path = cmdline[0] if cmdline else ""
    markers = _VERSION_PATH_RE.findall(exe_path)
    if not markers:
        # No version directory in argv[0] (e.g. bare executable name) -- do not
        # drop a real session on a missing path prefix.
        return True
    for short_match, dotted_match in markers:
        if short_match and short_match == short:
            return True
        if dotted_match and dotted_match == dotted:
            return True
    return False


def _target_executables(student_version: Optional[bool]) -> frozenset:
    if student_version is True:
        return AEDT_STUDENT_EXECUTABLES
    if student_version is False:
        return AEDT_FULL_EXECUTABLES
    return AEDT_ALL_EXECUTABLES


def _list_via_psutil(
    version: Optional[str] = None,
    student_version: Optional[bool] = None,
) -> List[AedtProcess]:
    import psutil

    targets = _target_executables(student_version)
    found: List[AedtProcess] = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            info = proc.info
            name = (info.get("name") or "").strip()
            if name.lower() not in targets:
                continue
            cmdline_raw = info.get("cmdline")
            if not cmdline_raw:
                try:
                    cmdline_raw = proc.cmdline()
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    cmdline_raw = None
            if not cmdline_raw:
                # Cannot inspect command line safely -- never guess GUI vs -ng.
                continue
            cmdline = tuple(str(arg) for arg in cmdline_raw)
            if not _version_matches_cmdline(version, cmdline):
                continue
            is_student = name.lower() in AEDT_STUDENT_EXECUTABLES
            found.append(
                AedtProcess(
                    pid=int(info["pid"]),
                    name=name,
                    cmdline=cmdline,
                    non_graphical=_is_non_graphical_cmdline(cmdline),
                    student_version=is_student,
                    grpc_port=_extract_grpc_port(cmdline),
                )
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    found.sort(key=lambda p: p.pid)
    return found


def _list_via_pyaedt_active_sessions(
    version: Optional[str] = None,
    student_version: Optional[bool] = None,
) -> List[AedtProcess]:
    """Fallback session discovery using PyAEDT's `active_sessions()`."""
    try:
        from ansys.aedt.core.desktop import active_sessions
    except Exception:
        return []

    sv_choices = [student_version] if student_version is not None else [True, False]
    seen: Dict[int, AedtProcess] = {}
    for sv in sv_choices:
        exe_name = "ansysedtsv.exe" if sv else "ansysedt.exe"
        for ng in (False, True):
            try:
                sessions = active_sessions(
                    version=version,
                    student_version=sv,
                    non_graphical=ng,
                ) or {}
            except Exception:
                continue
            for pid, port in sessions.items():
                pid_int = int(pid)
                port_int = int(port) if isinstance(port, int) and port > 0 else None
                seen[pid_int] = AedtProcess(
                    pid=pid_int,
                    name=exe_name,
                    cmdline=(exe_name, "-ng") if ng else (exe_name,),
                    non_graphical=ng,
                    student_version=sv,
                    grpc_port=port_int,
                )
    return sorted(seen.values(), key=lambda p: p.pid)


def list_aedt_processes(
    version: Optional[str] = None,
    student_version: Optional[bool] = None,
) -> List[AedtProcess]:
    """Discover running AEDT processes and classify each as GUI or headless (-ng)."""
    try:
        return _list_via_psutil(version=version, student_version=student_version)
    except ImportError:
        return _list_via_pyaedt_active_sessions(version=version, student_version=student_version)
    except Exception as exc:
        logger.debug("psutil AEDT scan failed (%s); falling back to PyAEDT active_sessions.", exc)
        return _list_via_pyaedt_active_sessions(version=version, student_version=student_version)


def aedt_session_state(
    version: Optional[str] = None,
    student_version: Optional[bool] = None,
) -> AedtSessionState:
    """Snapshot running AEDT sessions partitioned into GUI and headless lists."""
    processes = list_aedt_processes(version=version, student_version=student_version)
    gui = tuple(p for p in processes if not p.non_graphical)
    headless = tuple(p for p in processes if p.non_graphical)
    return AedtSessionState(gui_processes=gui, headless_processes=headless)


def resolve_non_graphical(
    graphical: bool,
    version: Optional[str] = None,
    student_version: bool = True,
    log: Callable[[str], None] = logger.info,
) -> bool:
    """Decide `non_graphical` for a PyAEDT `Hfss(...)` call.

    - If the caller already requested `graphical=True`, returns `False`.
    - If an open GUI AEDT session is already running for this edition/version,
      returns `False` so PyAEDT attaches to and reuses that GUI instance
      instead of spawning a duplicate headless `-ng` instance.
    - Otherwise returns `True` (normal headless operation).
    """
    if graphical:
        return False
    state = aedt_session_state(version=version, student_version=student_version)
    if state.has_gui:
        pids = ", ".join(str(p.pid) for p in state.gui_processes)
        log(f"Reusing open GUI AEDT session (PID {pids}) instead of starting a headless instance.")
        return False
    return True


def hfss_open_kwargs(
    project: str,
    aedt_version: Optional[str],
    student_version: bool = True,
    graphical: bool = False,
    solution_type: Optional[str] = None,
    design: Optional[str] = None,
    remove_lock: bool = True,
    log: Callable[[str], None] = logger.info,
) -> Dict[str, Any]:
    """Build consistent kwargs for `ansys.aedt.core.Hfss(...)`.

    Always attaches to an existing desktop (`new_desktop=False`) and never
    closes the desktop on process exit (`close_on_exit=False`), so reusing
    an open GUI AEDT never closes the user's window or their other projects.
    """
    from . import model_builder

    resolved_version = model_builder.aedt_version_for(aedt_version)
    non_graphical = resolve_non_graphical(
        graphical=graphical,
        version=resolved_version,
        student_version=student_version,
        log=log,
    )
    kwargs: Dict[str, Any] = {
        "project": project,
        "version": resolved_version,
        "new_desktop": False,
        "student_version": student_version,
        "non_graphical": non_graphical,
        "close_on_exit": False,
        "remove_lock": remove_lock,
    }
    if solution_type:
        kwargs["solution_type"] = solution_type
    if design:
        kwargs["design"] = design
    return kwargs


def _clear_cached_pyaedt_desktop(pid: int) -> None:
    """Drop a terminated PID from PyAEDT's in-process `_desktop_sessions` cache if loaded."""
    desktop_mod = sys.modules.get("ansys.aedt.core.desktop")
    if desktop_mod is None:
        return
    sessions = getattr(desktop_mod, "_desktop_sessions", None)
    if isinstance(sessions, dict):
        sessions.pop(pid, None)


def _wait_for_pid_exit(pid: int, timeout: float) -> bool:
    """Wait up to `timeout` seconds for `pid` to exit. Returns True if exited."""
    try:
        import psutil
    except ImportError:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = [p for p in list_aedt_processes() if p.pid == pid]
            if not remaining:
                return True
            time.sleep(0.25)
        return not any(p.pid == pid for p in list_aedt_processes())

    try:
        proc = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return True
    try:
        proc.wait(timeout=timeout)
        return True
    except psutil.TimeoutExpired:
        return not proc.is_running()
    except psutil.NoSuchProcess:
        return True


def _is_still_headless_aedt(pid: int) -> bool:
    """Re-verify that `pid` is still a headless (-ng) AEDT process before terminating."""
    try:
        import psutil
        proc = psutil.Process(pid)
        name = (proc.name() or "").strip().lower()
        if name not in AEDT_ALL_EXECUTABLES:
            return False
        cmdline = proc.cmdline()
        return _is_non_graphical_cmdline(cmdline)
    except Exception:
        return False


def _release_headless_via_pyaedt(
    proc: AedtProcess,
    version: Optional[str],
    log: Callable[[str], None],
) -> None:
    """Ask a specific headless (-ng) AEDT process to quit cleanly via PyAEDT Desktop."""
    try:
        from ansys.aedt.core import desktop as desktop_mod
    except Exception as exc:
        log(f"PyAEDT Desktop unavailable for graceful shutdown of PID {proc.pid} ({exc}).")
        return

    cached = getattr(desktop_mod, "_desktop_sessions", {})
    desktop = cached.get(proc.pid) if isinstance(cached, dict) else None
    if desktop is None:
        try:
            desktop = desktop_mod.Desktop(
                version=version,
                non_graphical=True,
                new_desktop=False,
                close_on_exit=False,
                student_version=proc.student_version,
                aedt_process_id=proc.pid,
                port=proc.grpc_port or 0,
            )
        except Exception as exc:
            log(f"Could not attach to headless AEDT PID {proc.pid} via PyAEDT ({exc}).")
            return

    connected_pid = getattr(desktop, "aedt_process_id", None)
    if connected_pid is not None and int(connected_pid) != proc.pid:
        # Safety guard: never close a different AEDT instance (e.g. a GUI window).
        log(
            f"PyAEDT attached to PID {connected_pid} instead of headless PID {proc.pid}; "
            "detaching without closing it."
        )
        try:
            desktop.release_desktop(close_projects=False, close_on_exit=False)
        except Exception:
            pass
        return

    try:
        desktop.release_desktop(close_projects=True, close_on_exit=True)
    except Exception as exc:
        log(f"Graceful PyAEDT release of headless PID {proc.pid} raised ({exc}).")


def shutdown_headless_aedt(
    processes: Sequence[AedtProcess],
    version: Optional[str] = None,
    graceful_timeout: float = 8.0,
    terminate_timeout: float = 5.0,
    log: Callable[[str], None] = logger.info,
) -> bool:
    """Cleanly shut down idle headless (-ng) AEDT process(es) and wait for exit.

    Never touches any process whose `non_graphical` flag is False. Returns True
    once every targeted headless process has exited.
    """
    headless = [p for p in processes if p.non_graphical]
    if not headless:
        return True

    all_stopped = True
    for proc in headless:
        log(f"Shutting down idle headless AEDT (PID {proc.pid}) before launching GUI AEDT.")
        _release_headless_via_pyaedt(proc, version=version, log=log)

        exited = _wait_for_pid_exit(proc.pid, graceful_timeout)
        if not exited and _is_still_headless_aedt(proc.pid):
            log(f"Headless AEDT PID {proc.pid} still running after graceful release; terminating.")
            try:
                import psutil
                p = psutil.Process(proc.pid)
                p.terminate()
                exited = _wait_for_pid_exit(proc.pid, terminate_timeout)
                if not exited and _is_still_headless_aedt(proc.pid):
                    log(f"Headless AEDT PID {proc.pid} did not exit after terminate; forcing kill.")
                    p.kill()
                    exited = _wait_for_pid_exit(proc.pid, 2.0)
            except Exception as exc:
                log(f"Could not terminate headless AEDT PID {proc.pid}: {exc}")
                exited = _wait_for_pid_exit(proc.pid, 0.5)

        _clear_cached_pyaedt_desktop(proc.pid)
        if not exited:
            all_stopped = False

    return all_stopped


def open_project_in_gui_aedt(
    project_file: str,
    aedt_version: Optional[str] = None,
    student_version: bool = True,
    log: Callable[[str], None] = logger.info,
) -> Dict[str, Any]:
    """Open `project_file` in a visible GUI AEDT window on this machine.

    Acquires the machine-wide AEDT lock non-blockingly so we never collide
    with an active model build, validation, post-processing, or TDR job:
      - Busy (lock held): raises `model_builder.AedtBusyError`.
      - No AEDT running: launches GUI AEDT via `os.startfile(project_file)`.
      - GUI AEDT already running (no headless): opens inside that visible
        GUI window via `os.startfile(project_file)`.
      - Idle headless (-ng) AEDT running: cleanly shuts down the idle
        headless process(es), waits for exit, and then launches/opens via
        `os.startfile(project_file)` so a real visible GUI window appears.
    """
    from . import model_builder

    opener = getattr(os, "startfile", None)
    if opener is None:
        raise UnsupportedPlatformError("opening a project is only supported on Windows")

    with model_builder.try_aedt_lock("open_combo_in_aedt"):
        state = aedt_session_state(version=None, student_version=None)
        if state.has_headless:
            resolved_version = model_builder.aedt_version_for(aedt_version)
            pids = ", ".join(str(p.pid) for p in state.headless_processes)
            log(
                f"Idle headless AEDT running (PID {pids}); shutting it down so "
                f"{os.path.basename(project_file)} opens in a visible GUI window."
            )
            stopped = shutdown_headless_aedt(
                state.headless_processes,
                version=resolved_version,
                log=log,
            )
            if not stopped:
                raise RuntimeError(
                    f"Could not close the idle headless AEDT process (PID {pids}). "
                    "Close it and try again."
                )
            mode = "existing_gui" if state.has_gui else "restarted_gui"
        elif state.has_gui:
            pids = ", ".join(str(p.pid) for p in state.gui_processes)
            log(f"Opening {os.path.basename(project_file)} in already-open GUI AEDT (PID {pids}).")
            mode = "existing_gui"
        else:
            log(f"Launching GUI AEDT for {os.path.basename(project_file)}.")
            mode = "launched_gui"

        opener(project_file)
        return {"ok": True, "path": project_file, "mode": mode}

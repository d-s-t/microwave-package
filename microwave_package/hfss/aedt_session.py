"""
Shared AEDT session detection, GUI reuse, and safe GUI project opening.

Why this exists
---------------
1. On Windows, calling ``os.startfile(project_file)`` hands the ``.aedt``
   file to ``ansysedtsv.exe`` / ``ansysedt.exe``:
   - If an invisible headless (``-ng``) AEDT instance left over from a
     pipeline build, post-process, or TDR run is still running, Windows
     silently routes the file open to that invisible ``-ng`` process so
     NO GUI window ever appears.
   - If a visible GUI AEDT window is already open, ``ansysedtsv.exe "%1"``
     spawns a brand-new ``ansysedtsv.exe`` process instead of opening
     the project inside the existing GUI window.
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
  machine-wide AEDT lock before launching a visible GUI window, and
  opening/activating subsequent projects inside an already-open GUI AEDT
  window via PyAEDT ``Desktop``.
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


def _clean_pyaedt_version(version: Optional[str]) -> Optional[str]:
    """Return a clean dotted AEDT version (e.g. '2025.2') safe for `Desktop(version=...)`."""
    tokens = _normalize_version_tokens(version)
    return tokens[0] if tokens else None


def _extract_version_from_cmdline(cmdline: Sequence[str]) -> Optional[str]:
    """Extract a dotted AEDT version (e.g. '2025.2') from argv[0] if present."""
    if not cmdline:
        return None
    for short_match, dotted_match in _VERSION_PATH_RE.findall(cmdline[0]):
        if dotted_match:
            return dotted_match
        if short_match and len(short_match) == 3 and short_match.isdigit():
            return f"20{short_match[:2]}.{short_match[2]}"
    return None


def _rank_gui_processes(
    processes: Sequence[AedtProcess],
    version: Optional[str],
    student_version: bool,
) -> List[AedtProcess]:
    """Order running GUI processes: matching version+edition first, then fallback."""
    clean_ver = _clean_pyaedt_version(version)
    return sorted(
        processes,
        key=lambda p: (
            not _version_matches_cmdline(clean_ver, p.cmdline),
            p.student_version != student_version,
            p.pid,
        ),
    )


def _find_open_project_name(odesktop: Any, project_file: str) -> Optional[str]:
    """Return the AEDT project name if `project_file` is already open in `odesktop`.

    Uses `odesktop.GetProjectList()` first (matching PyAEDT's `Desktop.load_project`)
    and never invokes `GetPath()` on inactive `oProject` handles, because AEDT
    logs ``Script macro error: The project is not activated`` when `GetPath()` is
    called on a non-active project.
    """
    target_stem = os.path.splitext(os.path.basename(os.path.abspath(project_file)))[0]

    get_list = getattr(odesktop, "GetProjectList", None)
    if callable(get_list):
        try:
            names = [n for n in list(get_list() or ()) if isinstance(n, str) and n]
        except Exception:
            names = []
        if names:
            for name in names:
                if name.lower() == target_stem.lower():
                    return name
            return None

    get_projects = getattr(odesktop, "GetProjects", None)
    if callable(get_projects):
        try:
            projects = list(get_projects() or ())
        except Exception:
            projects = []
        for proj in projects:
            try:
                name = proj.GetName()
            except Exception:
                continue
            if isinstance(name, str) and name.lower() == target_stem.lower():
                return name

    return None


def _attach_gui_desktop(
    proc: AedtProcess,
    requested_version: Optional[str],
    log: Callable[[str], None],
) -> Any:
    """Attach a PyAEDT `Desktop` handle to a running GUI AEDT process."""
    from ansys.aedt.core import Desktop

    cmdline_ver = _extract_version_from_cmdline(proc.cmdline)
    clean_req = _clean_pyaedt_version(requested_version)
    primary_ver = cmdline_ver or clean_req

    attempts: List[Tuple[Optional[str], int]] = [(primary_ver, proc.grpc_port or 0)]
    if proc.grpc_port:
        attempts.append((primary_ver, 0))
    if clean_req and cmdline_ver and clean_req != cmdline_ver:
        attempts.append((clean_req, proc.grpc_port or 0))
        if proc.grpc_port:
            attempts.append((clean_req, 0))

    last_exc: Optional[Exception] = None
    for idx, (ver, port) in enumerate(attempts):
        try:
            return Desktop(
                version=ver,
                non_graphical=False,
                new_desktop=False,
                close_on_exit=False,
                student_version=proc.student_version,
                port=port,
                aedt_process_id=proc.pid,
            )
        except Exception as exc:
            last_exc = exc
            if idx + 1 < len(attempts):
                log(
                    f"PyAEDT Desktop attach attempt (PID {proc.pid}, version={ver}, port={port}) "
                    f"failed ({exc}); trying fallback."
                )
    assert last_exc is not None
    raise last_exc


def _editor_name_for_design(odesign: Any) -> str:
    """Return the AEDT editor name to focus for `odesign` (defaults to '3D Modeler')."""
    get_type = getattr(odesign, "GetDesignType", None)
    if callable(get_type):
        try:
            dtype = get_type()
        except Exception:
            dtype = None
        if isinstance(dtype, str):
            if dtype in ("HFSS 3D Layout Design", "HFSS3DLayout"):
                return "Layout"
            if dtype in ("Circuit Design", "Twin Builder", "Maxwell Circuit", "EMIT"):
                return "SchematicEditor"
            if dtype in ("ModelCreation", "RMxprt"):
                return "Machine"
    return "3D Modeler"


def _focus_project_design(odesktop: Any, proj: Any, log: Callable[[str], None]) -> None:
    """Activate `proj`'s first (or active) design and focus its editor viewport."""
    if proj is None:
        get_active_proj = getattr(odesktop, "GetActiveProject", None)
        if callable(get_active_proj):
            try:
                proj = get_active_proj()
            except Exception:
                proj = None
    if proj is None:
        return

    try:
        odesign = None
        design_name: Optional[str] = None

        # Prefer GetTopDesignList() on the already-activated project rather than
        # probing GetActiveDesign() before a design is selected.
        get_top = getattr(proj, "GetTopDesignList", None)
        if callable(get_top):
            try:
                for entry in list(get_top() or ()):
                    if isinstance(entry, str) and entry.strip():
                        design_name = entry.strip().rsplit(";", 1)[-1]
                        break
            except Exception:
                design_name = None

        if design_name is None:
            get_active_design = getattr(proj, "GetActiveDesign", None)
            if callable(get_active_design):
                try:
                    candidate = get_active_design()
                except Exception:
                    candidate = None
                if candidate is not None:
                    get_name = getattr(candidate, "GetName", None)
                    raw_name = get_name() if callable(get_name) else None
                    if isinstance(raw_name, str) and raw_name:
                        odesign = candidate
                        design_name = raw_name

        if design_name:
            set_active_design = getattr(proj, "SetActiveDesign", None)
            if callable(set_active_design):
                activated = set_active_design(design_name)
                if activated is not None:
                    odesign = activated

        if odesign is not None:
            set_active_editor = getattr(odesign, "SetActiveEditor", None)
            if callable(set_active_editor):
                set_active_editor(_editor_name_for_design(odesign))
    except Exception as exc:
        log(f"Could not focus active design editor ({exc}).")


_LOCK_PID_RE = re.compile(r"(?:DesktopProcessID\s*=\s*|pid\s+)(\d+)", re.IGNORECASE)
_LOCK_IP_RE = re.compile(r"(?:IPAddress\s*=\s*'([^']+)'|ip\s+([^\s']+))", re.IGNORECASE)


def _local_ip_addresses() -> set[str]:
    """Return IP addresses/host tokens belonging to this machine (best-effort)."""
    ips: set[str] = {"127.0.0.1", "::1", "localhost"}
    try:
        import socket

        ips.add(socket.gethostname().lower())
        _, _, host_ips = socket.gethostbyname_ex(socket.gethostname())
        ips.update(ip.lower() for ip in host_ips if ip)
    except Exception:
        pass
    try:
        import psutil

        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                if addr.address:
                    ips.add(addr.address.split("%", 1)[0].lower())
    except Exception:
        pass
    return ips


def _is_live_aedt_pid(pid: int, known_pids: Sequence[int]) -> bool:
    """True when `pid` is currently a running AEDT desktop process on this machine."""
    if pid in known_pids:
        return True
    try:
        import psutil

        proc = psutil.Process(pid)
        if not proc.is_running():
            return False
        name = (proc.name() or "").strip().lower()
        return name in AEDT_ALL_EXECUTABLES
    except Exception:
        return False


def _prepare_project_for_open(
    project_file: str,
    known_aedt_pids: Sequence[int],
    log: Callable[[str], None],
) -> None:
    """Remove a stale `.aedt.lock` before `OpenProject`, refusing if held by a live AEDT."""
    lock_path = f"{os.path.abspath(project_file)}.lock"
    if not os.path.exists(lock_path):
        return

    try:
        with open(lock_path, "r", encoding="utf-8", errors="replace") as handle:
            content = handle.read(8192)
    except OSError as exc:
        raise RuntimeError(
            f"{os.path.basename(project_file)} has an unreadable lock file ({exc})."
        ) from exc

    pid_match = _LOCK_PID_RE.search(content)
    ip_match = _LOCK_IP_RE.search(content)
    lock_pid = int(pid_match.group(1)) if pid_match else None
    lock_ip = (ip_match.group(1) or ip_match.group(2)) if ip_match else None

    if lock_ip and lock_ip.strip().lower() not in _local_ip_addresses():
        holder = f"{lock_ip}" + (f" (PID {lock_pid})" if lock_pid is not None else "")
        raise RuntimeError(
            f"{os.path.basename(project_file)} is locked by another machine ({holder}). "
            "Close it there before opening."
        )

    if lock_pid is not None and _is_live_aedt_pid(lock_pid, known_aedt_pids):
        raise RuntimeError(
            f"{os.path.basename(project_file)} is locked by running AEDT PID {lock_pid}."
        )

    if lock_pid is None:
        log(
            f"Lock file {os.path.basename(lock_path)} has no identifiable PID; "
            "leaving it in place for AEDT to validate."
        )
        return

    try:
        os.remove(lock_path)
        log(
            f"Removed stale project lock {os.path.basename(lock_path)} "
            f"(left by exited PID {lock_pid})."
        )
    except OSError as exc:
        raise RuntimeError(
            f"Could not remove stale project lock {os.path.basename(lock_path)} ({exc})."
        ) from exc


def _find_pid_windows(pid: int) -> List[Tuple[bool, Any, str]]:
    """Return `[(is_unowned, hwnd, title), ...]` for visible titled windows of `pid`."""
    if os.name != "nt" or not pid:
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
    except Exception:
        return []

    GW_OWNER = 4
    try:
        results: List[Tuple[bool, Any, str]] = []
        enum_proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def _callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            win_pid = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
            if int(win_pid.value) != int(pid):
                return True
            length = int(user32.GetWindowTextLengthW(hwnd))
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True
            is_unowned = user32.GetWindow(hwnd, GW_OWNER) == 0
            results.append((is_unowned, hwnd, title))
            return True

        cb = enum_proc(_callback)
        user32.EnumWindows(cb, 0)
        return results
    except Exception:
        return []


def _bring_hwnd_to_front(hwnd: Any) -> bool:
    """Restore and focus a specific Win32 window handle (best-effort)."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
    except Exception:
        return False

    SW_SHOW = 5
    SW_RESTORE = 9

    try:
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, SW_SHOW)

        fg_hwnd = user32.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            user32.SetFocus(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        return True
    except Exception:
        return False


def _bring_pid_window_to_front(pid: int) -> bool:
    """Best-effort Windows helper to restore and foreground the main window of `pid`."""
    candidates = _find_pid_windows(pid)
    if not candidates:
        return False
    hwnd = next((h for unowned, h, _title in candidates if unowned), candidates[0][1])
    return _bring_hwnd_to_front(hwnd)


def _is_main_aedt_window_title(title: str) -> bool:
    """True when `title` identifies the main AEDT desktop frame (not just a splash screen)."""
    low = (title or "").lower()
    return "electronics desktop" in low


def _is_pid_running(pid: int) -> bool:
    """True while OS process `pid` is still alive."""
    try:
        import psutil

        return psutil.pid_exists(pid)
    except Exception:
        return True


def _watch_and_foreground_pid(
    pid: int,
    timeout: float = 25.0,
    interval: float = 0.4,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
    is_running_fn: Callable[[int], bool] = _is_pid_running,
    find_windows_fn: Callable[[int], List[Tuple[bool, Any, str]]] = _find_pid_windows,
    bring_hwnd_fn: Callable[[Any], bool] = _bring_hwnd_to_front,
) -> bool:
    """Poll until newly launched GUI `pid` opens its main window and bring it to front."""
    deadline = monotonic_fn() + timeout
    last_hwnd: Any = None
    while monotonic_fn() < deadline:
        if not is_running_fn(pid):
            return last_hwnd is not None
        windows = find_windows_fn(pid)
        if windows:
            # Prefer main desktop window, then unowned top-level window.
            ranked = sorted(
                windows,
                key=lambda item: (
                    not _is_main_aedt_window_title(item[2]),
                    not item[0],
                ),
            )
            _unowned, hwnd, title = ranked[0]
            if hwnd != last_hwnd:
                bring_hwnd_fn(hwnd)
                last_hwnd = hwnd
            if _is_main_aedt_window_title(title):
                return True
        sleep_fn(interval)
    return last_hwnd is not None


def _start_foreground_watcher(pid: int) -> None:
    """Spawn a daemon thread that foregrounds a newly launched AEDT GUI once ready."""
    import threading

    if os.name != "nt" or not isinstance(pid, int) or pid <= 0:
        return
    thread = threading.Thread(
        target=_watch_and_foreground_pid,
        args=(pid,),
        daemon=True,
        name=f"aedt-fg-{pid}",
    )
    thread.start()


def _find_aedt_executable(
    version: Optional[str],
    student_version: bool,
) -> Optional[str]:
    """Locate the GUI AEDT executable (`ansysedtsv.exe` or `ansysedt.exe`) on disk."""
    exe_name = "ansysedtsv.exe" if student_version else "ansysedt.exe"
    candidate_dirs: List[str] = []

    tokens = _normalize_version_tokens(version)
    clean_ver, short_ver = tokens if tokens else (None, None)

    try:
        from ansys.aedt.core.internal.aedt_versions import aedt_versions

        installed = dict(getattr(aedt_versions, "installed_versions", {}) or {})
    except Exception:
        installed = {}

    if installed:
        preferred_keys: List[str] = []
        if clean_ver:
            if student_version:
                preferred_keys.extend([f"{clean_ver}SV", clean_ver])
            else:
                preferred_keys.extend([clean_ver, f"{clean_ver}CL", f"{clean_ver}SV"])
        for key in preferred_keys:
            path = installed.get(key)
            if path and path not in candidate_dirs:
                candidate_dirs.append(path)
        for key in sorted(installed.keys(), reverse=True):
            is_sv = key.upper().endswith("SV")
            if is_sv == student_version:
                path = installed[key]
                if path and path not in candidate_dirs:
                    candidate_dirs.append(path)
        for key in sorted(installed.keys(), reverse=True):
            path = installed[key]
            if path and path not in candidate_dirs:
                candidate_dirs.append(path)

    env_keys = sorted(
        (k for k in os.environ if k.upper().startswith("ANSYSEM_ROOT")),
        reverse=True,
    )
    if short_ver:
        exact_env = f"ANSYSEM_ROOT{short_ver}"
        if exact_env in os.environ:
            env_keys = [exact_env] + [k for k in env_keys if k != exact_env]
    for env_key in env_keys:
        root_dir = os.environ.get(env_key)
        if root_dir and root_dir not in candidate_dirs:
            candidate_dirs.append(root_dir)

    for folder in candidate_dirs:
        exe_path = os.path.join(folder, exe_name)
        if os.path.isfile(exe_path):
            return exe_path

    if os.name == "nt":
        try:
            import shlex
            import winreg

            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, ".aedt") as ext_key:
                prog_id, _ = winreg.QueryValueEx(ext_key, None)
            if prog_id:
                with winreg.OpenKey(
                    winreg.HKEY_CLASSES_ROOT, f"{prog_id}\\shell\\open\\command"
                ) as cmd_key:
                    cmd_str, _ = winreg.QueryValueEx(cmd_key, None)
                if cmd_str:
                    parts = shlex.split(cmd_str, posix=False)
                    if parts:
                        assoc_exe = parts[0].strip('"').strip("'")
                        if os.path.isfile(assoc_exe):
                            return assoc_exe
        except Exception:
            pass

    return None


def _launch_gui_aedt(
    project_file: str,
    version: Optional[str],
    student_version: bool,
    log: Callable[[str], None],
) -> Optional[int]:
    """Launch a fresh visible GUI AEDT detached from the web app's Job Object."""
    import subprocess

    abs_project = os.path.abspath(project_file)
    exe = _find_aedt_executable(version, student_version)
    if exe:
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        base_flags = new_group | detached
        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": True,
        }
        try:
            proc = subprocess.Popen(
                [exe, abs_project],
                creationflags=breakaway | base_flags,
                **popen_kwargs,
            )
        except OSError as exc:
            log(f"AEDT launch with CREATE_BREAKAWAY_FROM_JOB failed ({exc}); retrying detached.")
            proc = subprocess.Popen(
                [exe, abs_project],
                creationflags=base_flags,
                **popen_kwargs,
            )
        pid = getattr(proc, "pid", None)
        if isinstance(pid, int) and pid > 0:
            _start_foreground_watcher(pid)
        return pid

    opener = getattr(os, "startfile", None)
    if opener is None:
        raise UnsupportedPlatformError("opening a project is only supported on Windows")
    opener(project_file)
    return None


def _activate_and_focus_project(
    odesktop: Any,
    proj: Any,
    project_file: str,
    mode: str,
    pid: int,
    log: Callable[[str], None],
) -> Dict[str, Any]:
    _focus_project_design(odesktop, proj, log)
    restore = getattr(odesktop, "RestoreWindow", None)
    if callable(restore):
        try:
            restore()
        except Exception as exc:
            log(f"RestoreWindow raised ({exc}).")
    _bring_pid_window_to_front(pid)
    return {"ok": True, "path": project_file, "mode": mode}


def _open_or_activate_in_gui_aedt(
    project_file: str,
    gui_processes: Sequence[AedtProcess],
    resolved_version: Optional[str],
    student_version: bool,
    log: Callable[[str], None],
) -> Dict[str, Any]:
    """Open or activate `project_file` inside an already-running GUI AEDT window."""
    abs_project = os.path.abspath(project_file)
    candidates = _rank_gui_processes(gui_processes, resolved_version, student_version)
    known_pids = tuple(p.pid for p in gui_processes)

    # When more than one GUI AEDT is open, first check whether any of them
    # already holds `project_file` open before trying OpenProject elsewhere.
    if len(candidates) > 1:
        for proc in candidates:
            desktop = None
            try:
                desktop = _attach_gui_desktop(proc, resolved_version, log)
                odesktop = desktop.odesktop
                if odesktop is None:
                    continue
                open_name = _find_open_project_name(odesktop, abs_project)
                if open_name:
                    log(
                        f"Project {open_name} is already open in GUI AEDT (PID {proc.pid}); "
                        "activating it."
                    )
                    proj = odesktop.SetActiveProject(open_name)
                    return _activate_and_focus_project(
                        odesktop, proj, project_file, "gui_activated", proc.pid, log
                    )
            except Exception as exc:
                log(f"Could not inspect open projects in GUI AEDT PID {proc.pid}: {exc}")
            finally:
                if desktop is not None:
                    try:
                        desktop.release_desktop(close_projects=False, close_on_exit=False)
                    except Exception as exc:
                        log(f"Warning: releasing PyAEDT Desktop handle for PID {proc.pid} raised ({exc}).")

    last_exc: Optional[Exception] = None
    for proc in candidates:
        desktop = None
        try:
            desktop = _attach_gui_desktop(proc, resolved_version, log)
            odesktop = desktop.odesktop
            if odesktop is None:
                raise RuntimeError(f"PyAEDT returned no odesktop handle for GUI AEDT PID {proc.pid}.")

            if len(candidates) == 1:
                open_name = _find_open_project_name(odesktop, abs_project)
                if open_name:
                    log(
                        f"Project {open_name} is already open in GUI AEDT (PID {proc.pid}); "
                        "activating it."
                    )
                    proj = odesktop.SetActiveProject(open_name)
                    return _activate_and_focus_project(
                        odesktop, proj, project_file, "gui_activated", proc.pid, log
                    )

            _prepare_project_for_open(abs_project, known_pids, log)
            log(
                f"Opening {os.path.basename(abs_project)} in already-open GUI AEDT "
                f"(PID {proc.pid})."
            )
            proj = odesktop.OpenProject(abs_project)
            if proj is False:
                raise RuntimeError(f"AEDT refused to open {abs_project}.")
            return _activate_and_focus_project(
                odesktop, proj, project_file, "gui_reused", proc.pid, log
            )
        except Exception as exc:
            last_exc = exc
            log(f"Could not open {os.path.basename(abs_project)} in GUI AEDT PID {proc.pid}: {exc}")
        finally:
            if desktop is not None:
                try:
                    desktop.release_desktop(close_projects=False, close_on_exit=False)
                except Exception as exc:
                    log(f"Warning: releasing PyAEDT Desktop handle for PID {proc.pid} raised ({exc}).")

    if isinstance(last_exc, (OSError, RuntimeError)):
        raise last_exc
    raise RuntimeError(str(last_exc) if last_exc is not None else "failed to attach to GUI AEDT")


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
      - No AEDT running: clears any stale `.aedt.lock` and launches GUI AEDT
        detached from the web app's Job Object (falling back to `os.startfile`).
      - GUI AEDT already running: attaches via PyAEDT `Desktop` (never spawning a
        second process), clears any stale `.aedt.lock`, opens or activates the
        project and its design editor, brings the window to the foreground, and
        detaches leaving the GUI window open.
      - Idle headless (-ng) AEDT running: cleanly shuts down the idle
        headless process(es), waits for exit, and then launches a detached
        GUI AEDT (or attaches if a GUI AEDT is also open).
    """
    from . import model_builder

    opener = getattr(os, "startfile", None)
    if opener is None:
        raise UnsupportedPlatformError("opening a project is only supported on Windows")

    with model_builder.try_aedt_lock("open_combo_in_aedt"):
        resolved_version = model_builder.aedt_version_for(aedt_version)
        state = aedt_session_state(version=None, student_version=None)
        if state.has_headless:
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

        if state.has_gui:
            return _open_or_activate_in_gui_aedt(
                project_file,
                state.gui_processes,
                resolved_version=resolved_version,
                student_version=student_version,
                log=log,
            )

        _prepare_project_for_open(project_file, (), log)
        mode = "restarted_gui" if state.has_headless else "launched_gui"
        log(f"Launching GUI AEDT for {os.path.basename(project_file)}.")
        _launch_gui_aedt(project_file, resolved_version, student_version, log)
        return {"ok": True, "path": project_file, "mode": mode}

"""Incrementally sync saved compares and their runs (plus sub-runs) via robocopy.

Reads all ``*.json`` files in ``--compares-dir``, collects every run ID from
``"runs"``, transitively discovers all linked sub-runs (via ``run_config.json``
parent/child links and ``<run_id>_*`` directory prefixes), and runs ``robocopy``
to incrementally sync ``saved_compares/*.json`` and each selected run directory
to ``--dest``.

Usage:
    python scripts/sync_saved_compares.py --dest /path/to/export
    python scripts/sync_saved_compares.py --dry-run
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import subprocess
import sys
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DEFAULT_THREADS = 8

# Link fields stored in a parent run's run_config.json pointing to child sub-runs.
_PARENT_TO_CHILD_SINGLE = ("eigen_run_id",)
_PARENT_TO_CHILD_LIST = ("refined_by", "field_image_parts", "eigenmode_parts")

# Link fields stored in a child sub-run's run_config.json pointing to its parent run.
_CHILD_TO_PARENT_SINGLE = ("part_of", "refines_run_id", "driven_run_id", "eigen_of")


@dataclass
class SyncPlan:
    """Discovered saved compares, parent runs, transitive sub-runs, and missing runs."""

    compare_files: List[Path] = field(default_factory=list)
    parent_runs: List[str] = field(default_factory=list)
    sub_runs: List[str] = field(default_factory=list)
    missing_runs: List[str] = field(default_factory=list)

    @property
    def selected_runs(self) -> List[str]:
        missing = set(self.missing_runs)
        ordered = [r for r in self.parent_runs if r not in missing]
        ordered.extend(self.sub_runs)
        return ordered


@dataclass
class SyncStats:
    """Summary of discovery and robocopy execution."""

    compares_total: int = 0
    compare_names: List[str] = field(default_factory=list)
    parent_runs: List[str] = field(default_factory=list)
    sub_runs: List[str] = field(default_factory=list)
    missing_runs: List[str] = field(default_factory=list)
    commands_run: int = 0
    commands_failed: int = 0
    failed_commands: List[Tuple[List[str], int]] = field(default_factory=list)
    dry_run: bool = False


def _read_json_dict(path: Path) -> Optional[dict]:
    """Read a JSON object from *path*, returning None if missing, unreadable, or invalid."""
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _build_subrun_index(runs_dir: Path) -> Tuple[Set[str], Dict[str, Set[str]]]:
    """Index available run directories and all parent -> child links in *runs_dir*."""
    available: Set[str] = set()
    children_by_parent: Dict[str, Set[str]] = {}

    if not runs_dir.is_dir():
        return available, children_by_parent

    with os.scandir(runs_dir) as it:
        for entry in it:
            if entry.is_dir():
                available.add(entry.name)

    for run_id in sorted(available):
        cfg = _read_json_dict(runs_dir / run_id / "run_config.json")
        if not cfg:
            continue

        for key in _PARENT_TO_CHILD_SINGLE:
            child_id = cfg.get(key)
            if isinstance(child_id, str) and child_id:
                children_by_parent.setdefault(run_id, set()).add(child_id)

        for key in _PARENT_TO_CHILD_LIST:
            child_ids = cfg.get(key)
            if isinstance(child_ids, list):
                for child_id in child_ids:
                    if isinstance(child_id, str) and child_id:
                        children_by_parent.setdefault(run_id, set()).add(child_id)

        for key in _CHILD_TO_PARENT_SINGLE:
            parent_id = cfg.get(key)
            if isinstance(parent_id, str) and parent_id:
                children_by_parent.setdefault(parent_id, set()).add(run_id)

    return available, children_by_parent


def discover_sync_plan(compares_dir: Path, runs_dir: Path) -> SyncPlan:
    """Discover saved compare files, parent runs, transitive sub-runs, and missing runs."""
    plan = SyncPlan()

    if compares_dir.is_dir():
        compare_paths = sorted(
            p for p in compares_dir.iterdir()
            if p.is_file()
            and p.suffix.lower() == ".json"
            and not fnmatch.fnmatch(p.name, "~$*")
        )
    else:
        compare_paths = []

    plan.compare_files = compare_paths

    seen_parents: Set[str] = set()
    for compare_path in compare_paths:
        data = _read_json_dict(compare_path)
        if not data:
            continue
        runs = data.get("runs")
        if not isinstance(runs, list):
            continue
        for run_id in runs:
            if isinstance(run_id, str) and run_id and run_id not in seen_parents:
                seen_parents.add(run_id)
                plan.parent_runs.append(run_id)

    available, children_by_parent = _build_subrun_index(runs_dir)
    sorted_available = sorted(available)

    queue: deque[str] = deque()
    discovered: Set[str] = set()

    for run_id in plan.parent_runs:
        if run_id in available:
            discovered.add(run_id)
            queue.append(run_id)
        else:
            plan.missing_runs.append(run_id)

    sub_runs_set: Set[str] = set()
    while queue:
        current = queue.popleft()
        candidates: Set[str] = set(children_by_parent.get(current, ()))
        prefix = f"{current}_"
        for candidate in sorted_available:
            if candidate.startswith(prefix):
                candidates.add(candidate)

        for child_id in sorted(candidates):
            if child_id not in available or child_id in discovered:
                continue
            discovered.add(child_id)
            if child_id not in seen_parents:
                sub_runs_set.add(child_id)
            queue.append(child_id)

    plan.sub_runs = sorted(sub_runs_set)
    return plan


def default_runs_dir() -> Path:
    """Return the default runs directory from MICROWAVE_RUNS_PATH or repo-relative runs/."""
    env_val = os.environ.get("MICROWAVE_RUNS_PATH", "").strip()
    return Path(env_val) if env_val else PROJECT_ROOT / "runs"


def default_compares_dir() -> Path:
    """Return the default saved_compares directory from MICROWAVE_COMPARES_PATH or repo-relative saved_compares/."""
    env_val = os.environ.get("MICROWAVE_COMPARES_PATH", "").strip()
    return Path(env_val) if env_val else PROJECT_ROOT / "saved_compares"


def default_dest_dir() -> Optional[Path]:
    """Return the default destination directory from MICROWAVE_SYNC_DEST, or None if unset."""
    env_val = os.environ.get("MICROWAVE_SYNC_DEST", "").strip()
    return Path(env_val) if env_val else None


def build_robocopy_commands(
    plan: SyncPlan,
    runs_dir: Path,
    compares_dir: Path,
    dest_dir: Path,
    *,
    dry_run: bool = False,
    skip_aedtresults: bool = False,
    prune: bool = False,
    threads: int = DEFAULT_THREADS,
) -> List[List[str]]:
    """Build ordered robocopy command argv lists for saved_compares and selected runs."""
    commands: List[List[str]] = []

    compares_cmd = [
        "robocopy",
        str(compares_dir),
        str(dest_dir / "saved_compares"),
        "*.json",
        "/XO",
        "/FFT",
        "/R:2",
        "/W:3",
        "/NP",
    ]
    if prune:
        compares_cmd.append("/PURGE")
    if dry_run:
        compares_cmd.append("/L")
    commands.append(compares_cmd)

    for run_id in plan.selected_runs:
        run_cmd = [
            "robocopy",
            str(runs_dir / run_id),
            str(dest_dir / "runs" / run_id),
            "/MIR" if prune else "/E",
            "/XO",
            "/FFT",
            f"/MT:{threads}",
            "/R:2",
            "/W:3",
            "/NP",
            "/XF",
            "*.aedt.lock",
            "*.tmp",
            "~$*",
            "/XD",
            ".incoming",
        ]
        if skip_aedtresults:
            run_cmd.append("*.aedtresults")
        if dry_run:
            run_cmd.append("/L")
        commands.append(run_cmd)

    return commands


def sync_saved_compares(
    runs_dir: Optional[Path] = None,
    compares_dir: Optional[Path] = None,
    dest_dir: Optional[Path] = None,
    *,
    dry_run: bool = False,
    skip_aedtresults: bool = False,
    prune: bool = False,
    threads: int = DEFAULT_THREADS,
) -> SyncStats:
    """Discover saved compares + runs/sub-runs and execute robocopy commands."""
    runs_dir = default_runs_dir() if runs_dir is None else Path(runs_dir)
    compares_dir = default_compares_dir() if compares_dir is None else Path(compares_dir)
    if dest_dir is None:
        dest_dir = default_dest_dir()
    if dest_dir is None:
        raise ValueError("Destination directory is required: pass --dest or set MICROWAVE_SYNC_DEST.")
    dest_dir = Path(dest_dir)

    plan = discover_sync_plan(compares_dir=compares_dir, runs_dir=runs_dir)
    stats = SyncStats(
        compares_total=len(plan.compare_files),
        compare_names=[p.name for p in plan.compare_files],
        parent_runs=list(plan.parent_runs),
        sub_runs=list(plan.sub_runs),
        missing_runs=list(plan.missing_runs),
        dry_run=dry_run,
    )

    commands = build_robocopy_commands(
        plan,
        runs_dir=runs_dir,
        compares_dir=compares_dir,
        dest_dir=dest_dir,
        dry_run=dry_run,
        skip_aedtresults=skip_aedtresults,
        prune=prune,
        threads=threads,
    )

    for cmd in commands:
        print(subprocess.list2cmdline(cmd), flush=True)
        result = subprocess.run(cmd, check=False)
        stats.commands_run += 1
        # Robocopy exit codes 0..7 indicate success; >= 8 indicates failure.
        if result.returncode < 0 or result.returncode >= 8:
            stats.commands_failed += 1
            stats.failed_commands.append((cmd, result.returncode))

    return stats


def format_summary(stats: SyncStats, compares_dir: Path, dest_dir: Path) -> str:
    """Format a concise human-readable summary of the sync operation."""
    action = "Dry run" if stats.dry_run else "Sync complete"
    lines: List[str] = [
        f"=== {action}: {compares_dir} -> {dest_dir} ===",
        f"Saved compares ({stats.compares_total}): {', '.join(stats.compare_names) or '(none)'}",
        f"Parent runs ({len(stats.parent_runs)}): {', '.join(stats.parent_runs) or '(none)'}",
        f"Sub-runs discovered ({len(stats.sub_runs)}): {', '.join(stats.sub_runs) or '(none)'}",
        f"Missing runs ({len(stats.missing_runs)}): {', '.join(stats.missing_runs) or 'none'}",
        f"Robocopy commands run: {stats.commands_run}, failed: {stats.commands_failed}",
    ]
    if stats.failed_commands:
        for cmd, code in stats.failed_commands:
            lines.append(f"  FAILED (exit {code}): {subprocess.list2cmdline(cmd)}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    runs_default = default_runs_dir()
    compares_default = default_compares_dir()
    dest_default = default_dest_dir()
    parser = argparse.ArgumentParser(
        description="Incrementally sync saved_compares and their runs (with sub-runs) via robocopy."
    )
    parser.add_argument(
        "--runs-dir",
        type=Path,
        default=runs_default,
        help=f"Source runs directory (default: MICROWAVE_RUNS_PATH or {runs_default})",
    )
    parser.add_argument(
        "--compares-dir",
        type=Path,
        default=compares_default,
        help=f"Source saved_compares directory (default: MICROWAVE_COMPARES_PATH or {compares_default})",
    )
    parser.add_argument(
        "--dest",
        type=Path,
        default=dest_default,
        help="Destination root directory (default: MICROWAVE_SYNC_DEST env var).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Pass /L to robocopy so no files are copied or deleted.",
    )
    parser.add_argument(
        "--skip-aedtresults",
        action="store_true",
        help="Exclude *.aedtresults folders via robocopy /XD (default: False).",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="Pass /PURGE (compares) and /MIR (runs) to delete extra destination files (default: False).",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=DEFAULT_THREADS,
        help=f"Robocopy /MT thread count per run (1-128, default: {DEFAULT_THREADS}).",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.dest is None:
        parser.error("Destination directory is required: pass --dest or set MICROWAVE_SYNC_DEST.")
    if not (1 <= args.threads <= 128):
        parser.error("--threads must be between 1 and 128.")
    stats = sync_saved_compares(
        runs_dir=args.runs_dir,
        compares_dir=args.compares_dir,
        dest_dir=args.dest,
        dry_run=args.dry_run,
        skip_aedtresults=args.skip_aedtresults,
        prune=args.prune,
        threads=args.threads,
    )
    print(format_summary(stats, compares_dir=args.compares_dir, dest_dir=args.dest))
    return 0 if stats.commands_failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

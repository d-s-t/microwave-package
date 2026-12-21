"""Incrementally sync saved compares and their runs (plus sub-runs) to a backup/export folder.

Reads all ``*.json`` files in ``--compares-dir``, collects every run ID from
``"runs"``, transitively discovers all linked sub-runs (via ``run_config.json``
parent/child links and ``<run_id>_*`` directory prefixes), and incrementally
copies ``saved_compares/*.json`` and each selected run directory to ``--dest``.

Usage:
    python scripts/sync_saved_compares.py --dest /path/to/export
    python scripts/sync_saved_compares.py --dry-run
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shutil
import stat
import sys
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

PROJECT_ROOT = Path(__file__).resolve().parents[1]

MTIME_TOLERANCE_SECONDS = 2.0

EXCLUDE_PATTERNS = (
    "*.aedt.lock",
    ".incoming",
    "*.tmp",
    "~$*",
)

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
    """Counts and byte totals recorded during a sync (or dry run)."""

    compares_total: int = 0
    compare_names: List[str] = field(default_factory=list)
    compares_copied: int = 0
    compares_skipped: int = 0
    parent_runs: List[str] = field(default_factory=list)
    sub_runs: List[str] = field(default_factory=list)
    missing_runs: List[str] = field(default_factory=list)
    files_copied: int = 0
    files_skipped: int = 0
    bytes_copied: int = 0
    pruned_items: int = 0
    dry_run: bool = False
    planned_copies: List[Tuple[Path, Path, int]] = field(default_factory=list)
    planned_prunes: List[Path] = field(default_factory=list)


def is_excluded(name: str, skip_aedtresults: bool = False) -> bool:
    """Return True if a file or directory name matches an excluded artifact pattern."""
    for pattern in EXCLUDE_PATTERNS:
        if fnmatch.fnmatch(name, pattern):
            return True
    if skip_aedtresults and fnmatch.fnmatch(name, "*.aedtresults"):
        return True
    return False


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
            if p.is_file() and p.suffix.lower() == ".json" and not is_excluded(p.name)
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


def _fs_path(p: Path) -> str:
    """Return a filesystem path string, using Windows extended-length syntax when >= 240 chars."""
    if os.name != "nt":
        return str(p)
    raw = str(p)
    if raw.startswith("\\\\?\\"):
        return raw
    resolved = str(p.resolve())
    if resolved.startswith("\\\\?\\"):
        return resolved
    if len(resolved) < 240:
        return resolved
    if resolved.startswith("\\\\"):
        return "\\\\?\\UNC\\" + resolved[2:]
    return "\\\\?\\" + resolved


def needs_copy(src: Path, dst: Path, mtime_tolerance: float = MTIME_TOLERANCE_SECONDS) -> bool:
    """Return True if *dst* is missing or differs from *src* in size or mtime."""
    try:
        dst_stat = os.stat(_fs_path(dst))
    except OSError:
        return True
    if not stat.S_ISREG(dst_stat.st_mode):
        return True
    try:
        src_stat = os.stat(_fs_path(src))
    except OSError:
        return True
    if src_stat.st_size != dst_stat.st_size:
        return True
    if abs(src_stat.st_mtime - dst_stat.st_mtime) > mtime_tolerance:
        return True
    return False


def copy_file_atomic(src: Path, dst: Path) -> None:
    """Copy *src* to *dst* preserving metadata via a same-directory temporary file."""
    os.makedirs(_fs_path(dst.parent), exist_ok=True)
    tmp = dst.parent / f".s{os.getpid()}.tmp"
    src_fs = _fs_path(src)
    dst_fs = _fs_path(dst)
    tmp_fs = _fs_path(tmp)
    try:
        shutil.copy2(src_fs, tmp_fs)
        os.replace(tmp_fs, dst_fs)
    finally:
        if os.path.exists(tmp_fs):
            try:
                os.unlink(tmp_fs)
            except OSError:
                pass


def _iter_run_files(
    run_dir: Path, skip_aedtresults: bool = False
) -> Iterable[Tuple[Path, Path]]:
    """Yield ``(src_file, rel_path)`` pairs under *run_dir*, pruning excluded entries."""
    for root, dirnames, filenames in os.walk(run_dir):
        dirnames[:] = sorted(
            d for d in dirnames if not is_excluded(d, skip_aedtresults=skip_aedtresults)
        )
        root_path = Path(root)
        for filename in sorted(filenames):
            if is_excluded(filename, skip_aedtresults=skip_aedtresults):
                continue
            src_file = root_path / filename
            yield src_file, src_file.relative_to(run_dir)


def _sync_single_file(src: Path, dst: Path, stats: SyncStats, dry_run: bool) -> bool:
    """Copy *src* -> *dst* if needed, updating *stats*. Returns True if copied/planned."""
    if not needs_copy(src, dst):
        stats.files_skipped += 1
        return False

    size = os.stat(_fs_path(src)).st_size
    if dry_run:
        stats.planned_copies.append((src, dst, size))
    else:
        copy_file_atomic(src, dst)
    stats.files_copied += 1
    stats.bytes_copied += size
    return True


def _prune_compares(
    dest_compares: Path, expected_names: Set[str], stats: SyncStats, dry_run: bool
) -> None:
    """Remove files/dirs in *dest_compares* not present in *expected_names*."""
    if not dest_compares.is_dir():
        return
    for entry in sorted(dest_compares.iterdir(), key=lambda p: p.name):
        if entry.name in expected_names:
            continue
        stats.pruned_items += 1
        if dry_run:
            stats.planned_prunes.append(entry)
        elif entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()


def _prune_runs(
    dest_runs: Path,
    selected_runs: Set[str],
    expected_rel_files_by_run: Dict[str, Set[Path]],
    stats: SyncStats,
    dry_run: bool,
) -> None:
    """Remove unselected run folders and stale/excluded files inside selected runs."""
    if not dest_runs.is_dir():
        return

    for entry in sorted(dest_runs.iterdir(), key=lambda p: p.name):
        if entry.name not in selected_runs:
            stats.pruned_items += 1
            if dry_run:
                stats.planned_prunes.append(entry)
            elif entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            continue

        if not entry.is_dir():
            continue

        expected_rel = expected_rel_files_by_run.get(entry.name, set())
        expected_dirs: Set[Path] = set()
        for rel in expected_rel:
            for parent in rel.parents:
                if parent != Path("."):
                    expected_dirs.add(parent)

        for root, dirnames, filenames in os.walk(entry, topdown=False):
            root_path = Path(root)
            for filename in sorted(filenames):
                file_path = root_path / filename
                rel_path = file_path.relative_to(entry)
                if rel_path not in expected_rel:
                    stats.pruned_items += 1
                    if dry_run:
                        stats.planned_prunes.append(file_path)
                    else:
                        os.unlink(_fs_path(file_path))

            for dirname in sorted(dirnames):
                dir_path = root_path / dirname
                rel_dir = dir_path.relative_to(entry)
                if rel_dir not in expected_dirs:
                    # Only prune if it is now empty (or in dry-run, contains no kept files)
                    if dry_run:
                        has_kept = any(
                            f == rel_dir or rel_dir in f.parents for f in expected_rel
                        )
                        if not has_kept:
                            stats.pruned_items += 1
                            stats.planned_prunes.append(dir_path)
                    else:
                        try:
                            if not any(dir_path.iterdir()):
                                dir_path.rmdir()
                                stats.pruned_items += 1
                        except OSError:
                            pass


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


def sync_saved_compares(
    runs_dir: Optional[Path] = None,
    compares_dir: Optional[Path] = None,
    dest_dir: Optional[Path] = None,
    *,
    dry_run: bool = False,
    skip_aedtresults: bool = False,
    prune: bool = False,
) -> SyncStats:
    """Sync saved compares and all referenced runs + sub-runs to *dest_dir*."""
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

    dest_compares = dest_dir / "saved_compares"
    dest_runs = dest_dir / "runs"

    for compare_src in plan.compare_files:
        compare_dst = dest_compares / compare_src.name
        copied = _sync_single_file(compare_src, compare_dst, stats, dry_run=dry_run)
        if copied:
            stats.compares_copied += 1
        else:
            stats.compares_skipped += 1

    expected_rel_files_by_run: Dict[str, Set[Path]] = {}
    for run_id in plan.selected_runs:
        src_run = runs_dir / run_id
        dst_run = dest_runs / run_id
        rel_files: Set[Path] = set()
        for src_file, rel_path in _iter_run_files(src_run, skip_aedtresults=skip_aedtresults):
            rel_files.add(rel_path)
            _sync_single_file(src_file, dst_run / rel_path, stats, dry_run=dry_run)
        expected_rel_files_by_run[run_id] = rel_files

    if prune:
        _prune_compares(
            dest_compares,
            {p.name for p in plan.compare_files},
            stats,
            dry_run=dry_run,
        )
        _prune_runs(
            dest_runs,
            set(plan.selected_runs),
            expected_rel_files_by_run,
            stats,
            dry_run=dry_run,
        )

    return stats


def format_summary(stats: SyncStats, compares_dir: Path, dest_dir: Path) -> str:
    """Format a concise human-readable summary of the sync operation."""
    mb = stats.bytes_copied / (1024 * 1024)
    action = "Dry run" if stats.dry_run else "Sync complete"
    lines: List[str] = [
        f"=== {action}: {compares_dir} -> {dest_dir} ===",
        f"Saved compares ({stats.compares_total}): {', '.join(stats.compare_names) or '(none)'} "
        f"[{stats.compares_copied} {'to copy' if stats.dry_run else 'copied'}, "
        f"{stats.compares_skipped} unchanged]",
        f"Parent runs ({len(stats.parent_runs)}): {', '.join(stats.parent_runs) or '(none)'}",
        f"Sub-runs discovered ({len(stats.sub_runs)}): {', '.join(stats.sub_runs) or '(none)'}",
        f"Files {'to copy' if stats.dry_run else 'copied'}: {stats.files_copied} "
        f"({mb:.2f} MB), skipped (unchanged): {stats.files_skipped}",
    ]
    if stats.pruned_items or stats.planned_prunes:
        verb = "to prune" if stats.dry_run else "pruned"
        lines.append(f"Items {verb}: {stats.pruned_items}")
    if stats.missing_runs:
        lines.append(
            f"Missing runs ({len(stats.missing_runs)}): {', '.join(stats.missing_runs)}"
        )
    else:
        lines.append("Missing runs: none")

    if stats.dry_run:
        if stats.planned_copies:
            lines.append("Files to copy:")
            for _src, dst, size in stats.planned_copies:
                lines.append(f"  + {dst} ({size / (1024 * 1024):.3f} MB)")
        if stats.planned_prunes:
            lines.append("Items to prune:")
            for target in stats.planned_prunes:
                lines.append(f"  - {target}")

    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    runs_default = default_runs_dir()
    compares_default = default_compares_dir()
    dest_default = default_dest_dir()
    parser = argparse.ArgumentParser(
        description="Incrementally sync saved_compares and their runs (with sub-runs) to destination."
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
        help="Show compares, runs, sub-runs, files, and MB to copy without writing.",
    )
    parser.add_argument(
        "--skip-aedtresults",
        action="store_true",
        help="Skip *.aedtresults folders when syncing runs (default: False).",
    )
    parser.add_argument(
        "--prune",
        action="store_true",
        help="Delete extra compares, unselected runs, and stale destination files (default: False).",
    )
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    """CLI entrypoint."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.dest is None:
        parser.error("Destination directory is required: pass --dest or set MICROWAVE_SYNC_DEST.")
    stats = sync_saved_compares(
        runs_dir=args.runs_dir,
        compares_dir=args.compares_dir,
        dest_dir=args.dest,
        dry_run=args.dry_run,
        skip_aedtresults=args.skip_aedtresults,
        prune=args.prune,
    )
    print(format_summary(stats, compares_dir=args.compares_dir, dest_dir=args.dest))
    return 0


if __name__ == "__main__":
    sys.exit(main())

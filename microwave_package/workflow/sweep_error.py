"""
The interpolation error of a frequency sweep, at the frequencies HFSS solved.

An interpolating sweep solves a handful of frequencies directly (the "basis
elements") and fits the rest. HFSS keeps no error for the fitted points, but
its profile says, for every basis frequency it added, the S-matrix error the
fit had there before the point was added ("Basis Element # 7, Frequency:
17.5125GHz; S Matrix Error = 107.940%"). That is the only per-frequency error
there is, and it is what the plots draw when asked to.

A sweep that failed and was started again (after an out-of-memory failure,
say) writes its basis elements twice, numbered from 1 each time; the last
attempt is the one whose result was kept, so it is the one read here.
"""
from __future__ import annotations

import glob
import os
import re
from typing import Dict, List, Optional, Tuple

PROFILE_GLOB = os.path.join("*.aedtresults", "*.results", "*.profile")
# The sweep's own error tolerance (HFSS's InterpTolerance) when the project does
# not say: HFSS's default, which this package's sweeps use.
DEFAULT_TOLERANCE_PCT = 0.5

_BASIS = re.compile(r"Basis Element # (\d+), Frequency: ([\d.]+)\s*([MGk]?Hz);\s*([^\']*)")
_ERROR = re.compile(r"S Matrix Error\s*=\s*([\d.]+)%")
_TO_GHZ = {"Hz": 1e-9, "kHz": 1e-6, "MHz": 1e-3, "GHz": 1.0}

_memo: Dict[str, Tuple[Tuple[int, int], List[Dict[str, float]]]] = {}


def read_profile(text: str) -> List[Dict[str, float]]:
    """`{freq_ghz, error_pct}` for each basis frequency of the profile's last
    sweep attempt that has an error, in the order HFSS added them. A basis
    element with no error (the first two, and the last, which only confirms the
    sweep converged) is left out."""
    attempts: List[List[Dict[str, float]]] = []
    for line in text.splitlines():
        found = _BASIS.search(line)
        if not found:
            continue
        number = int(found.group(1))
        if number == 1 or not attempts:
            attempts.append([])
        error = _ERROR.search(found.group(4))
        if error:
            attempts[-1].append({
                "freq_ghz": float(found.group(2)) * _TO_GHZ[found.group(3)],
                "error_pct": float(error.group(1)),
            })
    return next((a for a in reversed(attempts) if a), [])


def read_file(path: str) -> List[Dict[str, float]]:
    """`read_profile` of a profile file, read again only when the file changes."""
    try:
        info = os.stat(path)
    except OSError:
        return []
    version = (info.st_size, info.st_mtime_ns)
    memo = _memo.get(path)
    if memo is not None and memo[0] == version:
        return memo[1]
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            points = read_profile(handle.read())
    except OSError:
        points = []
    _memo[path] = (version, points)
    return points


def combo_errors(combo_dir: str) -> List[Dict[str, float]]:
    """The errors of every sweep of one combination (a refinement adds sweeps
    over fine windows), sorted by frequency. Empty when there is no profile."""
    points: List[Dict[str, float]] = []
    for path in sorted(glob.glob(os.path.join(glob.escape(combo_dir), PROFILE_GLOB))):
        points += read_file(path)
    return sorted(points, key=lambda p: p["freq_ghz"])


def run_errors(run, combo_ids, run_name: Optional[str] = None) -> List[Dict[str, object]]:
    """Every wanted combination's errors as `{combo_id, freq_ghz, error_pct}`
    (plus `run` when the plot compares runs), for drawing on a plot."""
    markers: List[Dict[str, object]] = []
    for combo_id in combo_ids:
        for point in combo_errors(run.combo_path(str(combo_id))):
            marker = {"combo_id": combo_id, **point}
            if run_name is not None:
                marker["run"] = run_name
            markers.append(marker)
    return markers

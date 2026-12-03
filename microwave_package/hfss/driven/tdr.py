"""
PyAEDT-backed Time-Domain Reflectometry (TDR) extraction and Plotly rendering.

Queries HFSS directly for ``TDRZ(<port>)`` in the Time domain on a solved
DrivenModal frequency sweep, saves a per-combination ``tdr.csv`` alongside the
project, and renders interactive Plotly HTML figures (light and dark themes)
with a 50-ohm reference line for the web UI.
"""
from __future__ import annotations

import html
import logging
import os
import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from ...workflow import plotting
from . import results

logger = logging.getLogger("microwave_package")

TDR_CSV_FILENAME = "tdr.csv"
DEFAULT_MAXIMUM_TIME_S = 1.0e-9
DEFAULT_STEP_TIME_S = 2.0e-12
DEFAULT_REFERENCE_OHM = 50.0

_TIME_SCALE_TO_NS: Dict[str, float] = {
    "s": 1e9,
    "sec": 1e9,
    "second": 1e9,
    "seconds": 1e9,
    "ms": 1e6,
    "us": 1e3,
    "µs": 1e3,
    "ns": 1.0,
    "ps": 1e-3,
    "fs": 1e-6,
}

_TDR_COL_PREFIX = "tdrz_"
_TDR_COL_SUFFIX = "_ohm"


def tdr_column(port_name: str) -> str:
    """The CSV column name for one port's TDR impedance in ohms."""
    clean = re.sub(r"[^A-Za-z0-9_]+", "_", str(port_name).strip()).strip("_")
    return f"{_TDR_COL_PREFIX}{clean}{_TDR_COL_SUFFIX}"


def port_label_from_column(column: str) -> str:
    """Human-readable port label from a ``tdrz_<port>_ohm`` column name."""
    if column.startswith(_TDR_COL_PREFIX) and column.endswith(_TDR_COL_SUFFIX):
        return column[len(_TDR_COL_PREFIX):-len(_TDR_COL_SUFFIX)]
    return column


def tdr_columns(df: pd.DataFrame) -> List[str]:
    """All ``tdrz_*_ohm`` columns present in ``df``, in column order."""
    return [
        c for c in df.columns
        if isinstance(c, str) and c.startswith(_TDR_COL_PREFIX) and c.endswith(_TDR_COL_SUFFIX)
    ]


def _parse_excitation_ports(raw_excitations: Optional[Sequence[str]]) -> List[str]:
    """Filter ``hfss.excitation_names`` down to the run's numbered ports.

    Keeps run ports such as ``port_1``, ``port_2``, ``1``, ``2``, or gap port
    pairs ``port_1_a`` / ``port_1_b``, while ignoring non-numbered connector
    termination ports (``connector_load_a`` / ``connector_load_b``).
    """
    if not raw_excitations:
        return []
    seen = set()
    numbered: List[Tuple[int, str]] = []
    for raw in raw_excitations:
        base = str(raw).split(":", 1)[0].strip()
        if not base or base in seen:
            continue
        match = results._PORT_NAME.match(base)
        if not match:
            continue
        seen.add(base)
        numbered.append((int(match.group(2)), base))
    numbered.sort(key=lambda item: (item[0], item[1]))
    return [name for _, name in numbered]


def discover_port_names(hfss) -> Tuple[List[str], bool]:
    """Return ``(port_names, from_project)`` for ``hfss``.

    Reads ``hfss.excitation_names`` when available; falls back to
    ``["port_1", "port_2"]`` if empty or unavailable.
    """
    try:
        raw = list(getattr(hfss, "excitation_names", None) or [])
    except Exception:
        raw = []
    parsed = _parse_excitation_ports(raw)
    if parsed:
        return parsed, True
    return ["port_1", "port_2"], False


def _solution_name_for_tdr(hfss, setup=None) -> str:
    """Pick the broad frequency sweep solution for TDR extraction."""
    if setup is None:
        setup_names = list(getattr(hfss, "setup_names", None) or [])
        if setup_names:
            setup = hfss.get_setup(setup_names[0])
    if setup is not None:
        try:
            broad = results._broad_solution_name(hfss, setup)
            if broad:
                return broad
        except Exception:
            pass
    nominal = getattr(hfss, "nominal_sweep", None)
    if nominal:
        return str(nominal)
    raise RuntimeError("No broad frequency sweep solution available for TDR extraction.")


def _time_axis_ns(data, fallback_values: Optional[Sequence[float]] = None) -> List[float]:
    """Convert the solution data's time sweep axis to nanoseconds."""
    raw = getattr(data, "primary_sweep_values", None)
    if raw is None or len(raw) == 0:
        raw = fallback_values
    if raw is None or len(raw) == 0:
        raise RuntimeError("TDR solution data returned no time points.")
    values = [float(v) for v in raw]

    units_map = getattr(data, "units_sweeps", None) or {}
    primary = getattr(data, "primary_sweep", None)
    unit = units_map.get(primary) if primary else None
    if not unit:
        unit = units_map.get("Time")

    if unit is not None and str(unit).strip():
        scale = _TIME_SCALE_TO_NS.get(str(unit).strip().lower())
        if scale is None:
            raise RuntimeError(
                f"TDR time axis is in {unit!r}, which cannot be converted to ns. "
                f"Known units: {sorted(_TIME_SCALE_TO_NS)}."
            )
    else:
        max_abs = max((abs(v) for v in values), default=0.0)
        scale = 1e9 if 0.0 < max_abs < 1e-4 else 1.0
    return [v * scale for v in values]


def _query_tdr_data(
    hfss,
    port_names: List[str],
    solution_name: str,
    maximum_time_s: float,
    step_time_s: float,
):
    return hfss.post.get_solution_data(
        expressions=[f"TDRZ({p})" for p in port_names],
        setup_sweep_name=solution_name,
        domain="Time",
        primary_sweep_variable="Time",
        context={"maximum_time": maximum_time_s, "step_time": step_time_s},
    )


def extract_tdr(
    hfss,
    setup=None,
    *,
    maximum_time_s: float = DEFAULT_MAXIMUM_TIME_S,
    step_time_s: float = DEFAULT_STEP_TIME_S,
    log: Callable[[str], None] = logger.info,
) -> pd.DataFrame:
    """Extract real ``TDRZ(<port>)`` traces in nanoseconds from an open HFSS project."""
    solution_name = _solution_name_for_tdr(hfss, setup=setup)
    port_names, from_project = discover_port_names(hfss)

    data = None
    try:
        data = _query_tdr_data(hfss, port_names, solution_name, maximum_time_s, step_time_s)
    except Exception:
        if from_project or port_names == ["port_1"]:
            raise
        port_names = ["port_1"]
        data = _query_tdr_data(hfss, port_names, solution_name, maximum_time_s, step_time_s)

    if data is None and not from_project and port_names != ["port_1"]:
        port_names = ["port_1"]
        data = _query_tdr_data(hfss, port_names, solution_name, maximum_time_s, step_time_s)

    if data is None:
        raise RuntimeError(f"No TDR solution data returned for {solution_name}.")

    extracted: Dict[str, List[float]] = {}
    fallback_x: Optional[List[float]] = None
    for port in port_names:
        expr = f"TDRZ({port})"
        try:
            xs, ys = data.get_expression_data(expression=expr, formula="real")
        except Exception as exc:
            log(f"WARNING: could not read {expr} from {solution_name}: {exc}")
            continue
        ys_list = [float(v) for v in ys]
        if not ys_list:
            continue
        if fallback_x is None and xs is not None and len(xs) == len(ys_list):
            fallback_x = [float(v) for v in xs]
        extracted[port] = ys_list

    if not extracted:
        raise RuntimeError(
            f"No TDRZ traces could be extracted from {solution_name} for ports {port_names}."
        )

    time_ns = _time_axis_ns(data, fallback_values=fallback_x)
    table: Dict[str, List[float]] = {"time_ns": time_ns}
    kept_ports: List[str] = []
    for port, values in extracted.items():
        if len(values) != len(time_ns):
            log(
                f"WARNING: TDRZ({port}) returned {len(values)} sample(s) for "
                f"{len(time_ns)} time points; dropping it."
            )
            continue
        table[tdr_column(port)] = values
        kept_ports.append(port)

    if not kept_ports:
        raise RuntimeError(f"TDRZ length mismatch on {solution_name} ({len(time_ns)} time points).")

    return pd.DataFrame(table)


def extract_and_save_tdr(
    hfss,
    setup=None,
    out_dir: Optional[str] = None,
    log: Callable[[str], None] = logger.info,
    **kwargs,
) -> Optional[str]:
    """Extract TDR from ``hfss`` and write ``tdr.csv`` into ``out_dir``."""
    df = extract_tdr(hfss, setup=setup, log=log, **kwargs)
    if df.empty or not out_dir:
        return None
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, TDR_CSV_FILENAME)
    df.to_csv(path, index=False)
    ports_desc = ", ".join(port_label_from_column(c) for c in tdr_columns(df))
    log(f"TDR written to {TDR_CSV_FILENAME} ({len(df)} time points, ports: {ports_desc}).")
    return path


def combo_tdr_path(run, combo_id: str) -> Optional[str]:
    """Path to ``tdr.csv`` for ``combo_id`` if it exists on disk, else None."""
    combo = run.state.get("combos", {}).get(combo_id, {})
    candidates = []
    if combo.get("analysis_dir"):
        candidates.append(combo["analysis_dir"])
    candidates.append(run.combo_path(combo_id))
    for folder in candidates:
        if not folder:
            continue
        candidate = os.path.join(folder, TDR_CSV_FILENAME)
        if os.path.isfile(candidate):
            return candidate
    return None


def has_tdr(run) -> bool:
    """Whether any combination of ``run`` has saved TDR CSV data on disk."""
    for combo_id in run.state.get("combos", {}):
        if combo_tdr_path(run, combo_id) is not None:
            return True
    return False


def load_run_tdr(run) -> pd.DataFrame:
    """Load and combine per-combination ``tdr.csv`` files for ``run``."""
    frames: List[pd.DataFrame] = []
    for combo_id in run.state.get("combos", {}):
        path = combo_tdr_path(run, combo_id)
        if not path:
            continue
        try:
            df = pd.read_csv(path)
        except (OSError, ValueError):
            logger.warning("Could not read TDR CSV %s", path)
            continue
        if df.empty or "time_ns" not in df.columns:
            continue
        df = df.copy()
        df.insert(0, "combo_id", combo_id)
        frames.append(df)
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True)


def available_combos(df: pd.DataFrame) -> List[str]:
    """Distinct combination IDs present in ``df``, in appearance order."""
    if df.empty or "combo_id" not in df.columns:
        return []
    return [str(v) for v in pd.unique(df["combo_id"].dropna())]


def available_ports(df: pd.DataFrame) -> List[str]:
    """Port labels present in ``df`` (e.g. ``["port_1", "port_2"]``)."""
    return [port_label_from_column(col) for col in tdr_columns(df) if df[col].notna().any()]


def tdr_html(
    df: pd.DataFrame,
    *,
    combo: str = "all",
    port: str = "all",
    reference_ohm: float = DEFAULT_REFERENCE_OHM,
    dark: bool = False,
    plotlyjs_src: Optional[str] = None,
    note: Optional[str] = None,
) -> str:
    """Render TDR impedance vs. time (ns) as Plotly HTML (light or dark theme)."""
    scheme = "dark" if dark else "light"
    if df is None or df.empty or "time_ns" not in df.columns:
        return _empty_html("No TDR data available for this run.", scheme)

    filtered = df
    if combo and combo != "all" and "combo_id" in filtered.columns:
        filtered = filtered[filtered["combo_id"].astype(str) == str(combo)]

    cols = [c for c in tdr_columns(filtered) if filtered[c].notna().any()]
    if port and port != "all":
        wanted_col = port if port in cols else tdr_column(port)
        cols = [c for c in cols if c == wanted_col]

    if filtered.empty or not cols:
        return _empty_html("No TDR data matches the selected combination/port filter.", scheme)

    palette = plotting.RUN_COLOURS["dark" if dark else "light"]
    template = "plotly_dark" if dark else "plotly_white"
    figure = go.Figure()

    if "combo_id" in filtered.columns:
        groups = [(str(cid), grp) for cid, grp in filtered.groupby("combo_id", sort=False)]
    else:
        groups = [("", filtered)]

    trace_index = 0
    for cid, grp in groups:
        grp = grp.sort_values("time_ns", kind="stable")
        time_ns = pd.to_numeric(grp["time_ns"], errors="coerce").to_numpy(float)
        time_ps = time_ns * 1e3
        for col in cols:
            port_label = port_label_from_column(col)
            z_vals = pd.to_numeric(grp[col], errors="coerce").to_numpy(float)
            mask = np.isfinite(time_ns) & np.isfinite(z_vals)
            if not mask.any():
                continue
            name = f"{cid} · {port_label}" if cid else port_label
            colour = palette[trace_index % len(palette)]
            trace_index += 1
            custom = np.column_stack([time_ps[mask]])
            figure.add_trace(
                go.Scatter(
                    x=time_ns[mask],
                    y=z_vals[mask],
                    mode="lines",
                    name=name,
                    line=dict(color=colour, width=2.0),
                    customdata=custom,
                    hovertemplate=(
                        "t = %{x:.4f} ns (%{customdata[0]:.1f} ps)<br>"
                        "Z = %{y:.2f} &Omega;"
                        "<extra>" + html.escape(name) + "</extra>"
                    ),
                )
            )

    if trace_index == 0:
        return _empty_html("No finite TDR samples to plot.", scheme)

    ref_colour = "#9ca3af" if dark else "#6b7280"
    figure.add_hline(
        y=float(reference_ohm),
        line_dash="dash",
        line_width=1.2,
        line_color=ref_colour,
        annotation_text=f"{reference_ohm:g} \u03a9",
        annotation_position="top right",
    )

    figure.update_layout(
        template=template,
        xaxis_title="Time (ns)",
        yaxis_title="TDR Impedance (\u03a9)",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=60, r=30, t=35, b=55),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, title_text=""),
        showlegend=True,
    )

    if not plotlyjs_src:
        return figure.to_html(include_plotlyjs=True, full_html=True)

    fragment = figure.to_html(include_plotlyjs=False, full_html=False)
    note_html = f"<p class='note'>{html.escape(note)}</p>" if note else ""
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<script src='{plotlyjs_src}'></script>"
        "<style>html,body{margin:0;padding:0;background:transparent;"
        f"color-scheme:{scheme}}}"
        ".note{font:13px system-ui,sans-serif;color:#888;margin:.5rem .8rem 0}</style>"
        f"</head><body>{note_html}{fragment}</body></html>"
    )


def _empty_html(message: str, scheme: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        f"<style>html,body{{margin:0;padding:0;background:transparent;color-scheme:{scheme}}}</style>"
        "</head><body>"
        "<p style='font:14px system-ui,sans-serif;color:#888;padding:2rem;text-align:center'>"
        f"{html.escape(message)}</p></body></html>"
    )

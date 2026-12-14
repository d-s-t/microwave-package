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
import math
import os
import re
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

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


def sort_tdr_columns(cols: Sequence[str]) -> List[str]:
    """Order ``tdrz_*_ohm`` columns naturally by port number, preserving order for others."""
    def _key(item: Tuple[int, str]):
        idx, col = item
        label = port_label_from_column(col)
        match = results._PORT_NAME.match(label)
        if match:
            return (0, int(match.group(2)), label)
        return (1, idx, label)

    return [col for _, col in sorted(enumerate(cols), key=_key)]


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


_COMBO_DASHES = ("solid", "dash", "dot", "dashdot", "longdash", "longdashdot")


def _build_multi_run_figure(
    filtered: pd.DataFrame,
    cols: List[str],
    *,
    run_col: str,
    reference_ohm: float,
    dark: bool,
    run_colours: Optional[Dict[str, str]],
) -> Optional[go.Figure]:
    """Build a multi-run TDR figure: one panel for a single port, or subplots per port."""
    palette = plotting.RUN_COLOURS["dark" if dark else "light"]
    template = "plotly_dark" if dark else "plotly_white"
    ref_colour = "#9ca3af" if dark else "#6b7280"

    has_run_id = plotting.RUN_ID_COLUMN in filtered.columns and run_col != plotting.RUN_ID_COLUMN
    if has_run_id:
        run_groups = [
            (str(rid), str(rlabel), grp)
            for (rid, rlabel), grp in filtered.groupby([plotting.RUN_ID_COLUMN, run_col], sort=False)
        ]
    else:
        run_groups = [
            (str(rlabel), str(rlabel), grp)
            for rlabel, grp in filtered.groupby(run_col, sort=False)
        ]

    series_list = []
    for run_index, (run_id, run_label, run_grp) in enumerate(run_groups):
        default_colour = palette[run_index % len(palette)]
        colour = default_colour
        if run_colours:
            colour = run_colours.get(run_label) or run_colours.get(run_id) or default_colour

        if "combo_id" in run_grp.columns:
            combo_groups = [(str(cid), cgrp) for cid, cgrp in run_grp.groupby("combo_id", sort=False)]
        else:
            combo_groups = [("", run_grp)]
        multi_combo = len(combo_groups) > 1

        for combo_idx, (cid, cgrp) in enumerate(combo_groups):
            name = f"{run_label} · {cid}" if (multi_combo and cid) else run_label
            dash = _COMBO_DASHES[combo_idx % len(_COMBO_DASHES)]
            cgrp_sorted = cgrp.sort_values("time_ns", kind="stable")
            time_ns = pd.to_numeric(cgrp_sorted["time_ns"], errors="coerce").to_numpy(float)
            time_ps = time_ns * 1e3
            series_list.append((name, colour, dash, cgrp_sorted, time_ns, time_ps))

    if len(cols) == 1:
        col = cols[0]
        port_label = port_label_from_column(col)
        figure = go.Figure()
        trace_count = 0
        for name, colour, dash, cgrp_sorted, time_ns, time_ps in series_list:
            z_vals = pd.to_numeric(cgrp_sorted[col], errors="coerce").to_numpy(float)
            mask = np.isfinite(time_ns) & np.isfinite(z_vals)
            if not mask.any():
                continue
            trace_count += 1
            custom = np.column_stack([time_ps[mask]])
            figure.add_trace(
                go.Scatter(
                    x=time_ns[mask],
                    y=z_vals[mask],
                    mode="lines",
                    name=name,
                    legendgroup=name,
                    showlegend=True,
                    line=dict(color=colour, width=2.0, dash=dash),
                    customdata=custom,
                    hovertemplate=(
                        "t = %{x:.4f} ns (%{customdata[0]:.1f} ps)<br>"
                        "Z = %{y:.2f} &Omega;"
                        "<extra>" + html.escape(name) + " (" + html.escape(port_label) + ")</extra>"
                    ),
                )
            )
        if trace_count == 0:
            return None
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
        return figure

    if len(cols) <= 4:
        nrows, ncols = 1, len(cols)
    else:
        ncols = min(4, math.ceil(len(cols) / 2))
        nrows = math.ceil(len(cols) / ncols)

    figure = make_subplots(
        rows=nrows,
        cols=ncols,
        subplot_titles=[port_label_from_column(c) for c in cols],
        shared_yaxes=True,
        horizontal_spacing=0.06,
        vertical_spacing=0.14 if nrows > 1 else 0.08,
    )
    seen_names: set = set()
    trace_count = 0
    for idx, col in enumerate(cols):
        r = idx // ncols + 1
        c = idx % ncols + 1
        port_label = port_label_from_column(col)
        for name, colour, dash, cgrp_sorted, time_ns, time_ps in series_list:
            z_vals = pd.to_numeric(cgrp_sorted[col], errors="coerce").to_numpy(float)
            mask = np.isfinite(time_ns) & np.isfinite(z_vals)
            if not mask.any():
                continue
            first = name not in seen_names
            seen_names.add(name)
            trace_count += 1
            custom = np.column_stack([time_ps[mask]])
            figure.add_trace(
                go.Scatter(
                    x=time_ns[mask],
                    y=z_vals[mask],
                    mode="lines",
                    name=name,
                    legendgroup=name,
                    showlegend=first,
                    line=dict(color=colour, width=2.0, dash=dash),
                    customdata=custom,
                    hovertemplate=(
                        "t = %{x:.4f} ns (%{customdata[0]:.1f} ps)<br>"
                        "Z = %{y:.2f} &Omega;"
                        "<extra>" + html.escape(name) + " (" + html.escape(port_label) + ")</extra>"
                    ),
                ),
                row=r,
                col=c,
            )
        figure.add_hline(
            y=float(reference_ohm),
            line_dash="dash",
            line_width=1.2,
            line_color=ref_colour,
            annotation_text=f"{reference_ohm:g} \u03a9",
            annotation_position="top right",
            row=r,
            col=c,
        )
        figure.update_xaxes(title_text="Time (ns)", row=r, col=c)
        if c == 1:
            figure.update_yaxes(title_text="TDR Impedance (\u03a9)", row=r, col=c)

    if trace_count == 0:
        return None

    figure.update_layout(
        template=template,
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        margin=dict(l=60, r=30, t=65, b=55),
        legend=dict(orientation="h", yanchor="bottom", y=1.08, xanchor="left", x=0, title_text=""),
        showlegend=True,
    )
    return figure


def tdr_html(
    df: pd.DataFrame,
    *,
    combo: str = "all",
    port: str = "all",
    reference_ohm: float = DEFAULT_REFERENCE_OHM,
    dark: bool = False,
    plotlyjs_src: Optional[str] = None,
    run_colours: Optional[Dict[str, str]] = None,
    note: Optional[str] = None,
) -> str:
    """Render TDR impedance vs. time (ns) as Plotly HTML (light or dark theme).

    Supports both single-run TDR tables and combined multi-run comparison tables
    carrying ``plotting.RUN_COLUMN`` (with consistent per-run colours via
    ``run_colours`` and side-by-side per-port subplots when ``port="all"``).
    """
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

    run_col = (
        plotting.RUN_COLUMN if plotting.RUN_COLUMN in filtered.columns
        else (plotting.RUN_ID_COLUMN if plotting.RUN_ID_COLUMN in filtered.columns else None)
    )
    if run_col is not None:
        figure = _build_multi_run_figure(
            filtered,
            cols,
            run_col=run_col,
            reference_ohm=reference_ohm,
            dark=dark,
            run_colours=run_colours,
        )
        if figure is None:
            return _empty_html("No finite TDR samples to plot.", scheme)
    else:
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

    note_html = f"<p class='note'>{html.escape(note)}</p>" if note else ""
    if not plotlyjs_src:
        if not note_html:
            return figure.to_html(include_plotlyjs=True, full_html=True)
        fragment = figure.to_html(include_plotlyjs=True, full_html=False)
        return (
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<style>html,body{margin:0;padding:0;background:transparent;"
            f"color-scheme:{scheme}}}"
            ".note{font:13px system-ui,sans-serif;color:#888;margin:.5rem .8rem 0}</style>"
            f"</head><body>{note_html}{fragment}</body></html>"
        )

    fragment = figure.to_html(include_plotlyjs=False, full_html=False)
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

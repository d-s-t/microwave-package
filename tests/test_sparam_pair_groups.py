"""Tests for S-parameter pair-group Y-axis selection ("All connected pairs (dB)"
and "All disconnected pairs (dB)") across plotting, single-run pages, and
compare pages.

Run: python -m unittest tests/test_sparam_pair_groups.py -v
"""
import base64
import json
import re
import struct
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from microwave_package import paths, webapp
from microwave_package.workflow import compare, plotting, saved_compares
from tests.test_compare_runs import RunsOnDisk, make_run, modes, settings


def _sparam_rows(port_count: int, freqs=(5.0, 6.0), combo_id="default", **extra):
    """Build synthetic lower+upper S-parameter result rows for `port_count` ports."""
    rows = []
    for fi, freq in enumerate(freqs):
        row = {
            "freq_ghz": freq,
            "solution_type": "DrivenModal",
            "combo_id": combo_id,
            **extra,
        }
        for i in range(1, port_count + 1):
            for j in range(1, port_count + 1):
                if i == j:
                    row[f"s{i}{j}_db"] = -15.0 - 0.1 * i - fi
                else:
                    hi, lo = max(i, j), min(i, j)
                    row[f"s{i}{j}_db"] = -(10.0 * hi + lo + 0.5 * fi)
                row[f"s{i}{j}_deg"] = float(10 * i + j)
        rows.append(row)
    return rows


def _decode_plotly_array(val):
    if isinstance(val, list):
        return val
    if isinstance(val, dict) and "bdata" in val and val.get("dtype") == "f8":
        raw = base64.b64decode(val["bdata"])
        return list(struct.unpack(f"<{len(raw) // 8}d", raw))
    return val


def _extract_plotly_traces(html_text: str):
    """Extract the `Plotly.newPlot(...)` trace dicts from rendered HTML."""
    marker = "Plotly.newPlot("
    idx = html_text.rfind(marker)
    if idx == -1:
        raise AssertionError("Plotly.newPlot call not found in HTML")
    # Plotly.newPlot(div_id, data_json, layout_json, ...)
    first_bracket = html_text.find("[", idx)
    depth = 0
    in_str = False
    escape = False
    end = None
    for pos in range(first_bracket, len(html_text)):
        ch = html_text[pos]
        if escape:
            escape = False
            continue
        if ch == "\\" and in_str:
            escape = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                end = pos + 1
                break
    if end is None:
        raise AssertionError("Could not parse Plotly data JSON array")
    return json.loads(html_text[first_bracket:end])


def _select_html(page: str, select_id: str) -> str:
    match = re.search(rf'id="{re.escape(select_id)}"[^>]*>(.*?)</select>', page, re.S)
    if not match:
        raise AssertionError(f'<select id="{select_id}"> not found')
    return match.group(1)


class ClassifyTransmissionColumnsTests(unittest.TestCase):
    @staticmethod
    def _all_sparam_cols(port_count: int):
        cols = ["freq_ghz", "combo_id"]
        for i in range(1, port_count + 1):
            for j in range(1, port_count + 1):
                cols.append(f"s{i}{j}_db")
                cols.append(f"s{i}{j}_deg")
        return cols

    def test_2port_connected_excludes_reflections_and_s12(self):
        cols = self._all_sparam_cols(2)
        config = {
            "parameter_defaults": {"port_count": 2.0, "no_chip": 0.0},
            "analysis_settings": {"chip_connections": ""},
        }
        conn, disc = plotting.classify_transmission_columns(cols, config)
        self.assertEqual(conn, ["s21_db"])
        self.assertEqual(disc, [])

    def test_2port_bare_board_forces_1_2_connected(self):
        cols = self._all_sparam_cols(2)
        config = {
            "parameter_defaults": {"port_count": 2.0, "no_chip": 1.0},
            "analysis_settings": {"chip_connections": "none"},
        }
        conn, disc = plotting.classify_transmission_columns(cols, config)
        self.assertEqual(conn, ["s21_db"])
        self.assertEqual(disc, [])

    def test_6port_splits(self):
        cols = self._all_sparam_cols(6)
        all_lower = [f"s{i}{j}_db" for i in range(1, 7) for j in range(1, i)]
        self.assertEqual(len(all_lower), 15)

        cases = [
            ("1-2,3-4,5-6", ["s21_db", "s43_db", "s65_db"]),
            ("1-2", ["s21_db"]),
            ("3-6", ["s63_db"]),
            ("none", []),
        ]
        for spec, expected_conn in cases:
            with self.subTest(chip_connections=spec):
                config = {
                    "parameter_defaults": {"port_count": 6.0},
                    "analysis_settings": {"chip_connections": spec},
                }
                conn, disc = plotting.classify_transmission_columns(cols, config)
                self.assertEqual(conn, expected_conn)
                self.assertEqual(disc, [c for c in all_lower if c not in expected_conn])
                for c in (*conn, *disc):
                    i, j = int(c[1]), int(c[2])
                    self.assertGreater(i, j)
                self.assertNotIn("s12_db", conn + disc)
                for p in range(1, 7):
                    self.assertNotIn(f"s{p}{p}_db", conn + disc)

    def test_8port_splits_and_inferred_port_count(self):
        cols = self._all_sparam_cols(8)
        all_lower = [f"s{i}{j}_db" for i in range(1, 9) for j in range(1, i)]
        self.assertEqual(len(all_lower), 28)

        for spec, expected_conn in (
            ("1-2,6-8", ["s21_db", "s86_db"]),
            ("1-4", ["s41_db"]),
            ("none", []),
        ):
            with self.subTest(chip_connections=spec):
                # Omit port_count in parameter_defaults to verify inference from columns
                config = {
                    "parameter_defaults": {},
                    "analysis_settings": {"chip_connections": spec},
                }
                conn, disc = plotting.classify_transmission_columns(cols, config)
                self.assertEqual(conn, expected_conn)
                self.assertEqual(disc, [c for c in all_lower if c not in expected_conn])
                for p in range(1, 9):
                    self.assertNotIn(f"s{p}{p}_db", conn + disc)

    def test_reflection_columns_2_6_8_port(self):
        for port_count in (2, 6, 8):
            with self.subTest(port_count=port_count):
                cols = self._all_sparam_cols(port_count)
                # Reverse order + duplicate to verify sorting and deduplication
                reversed_cols = list(reversed(cols)) + ["s11_db"]
                self.assertEqual(
                    plotting.reflection_columns(reversed_cols),
                    [f"s{i}{i}_db" for i in range(1, port_count + 1)],
                )

    def test_classify_reflection_columns(self):
        cols_6 = self._all_sparam_cols(6)
        for spec, expected_conn, expected_disc in (
            ("1-2", ["s11_db", "s22_db"], ["s33_db", "s44_db", "s55_db", "s66_db"]),
            ("3-6", ["s33_db", "s66_db"], ["s11_db", "s22_db", "s44_db", "s55_db"]),
            ("1-2,3-4,5-6", ["s11_db", "s22_db", "s33_db", "s44_db", "s55_db", "s66_db"], []),
            ("none", [], ["s11_db", "s22_db", "s33_db", "s44_db", "s55_db", "s66_db"]),
        ):
            with self.subTest(port_count=6, chip_connections=spec):
                cfg = {"parameter_defaults": {"port_count": 6.0}, "analysis_settings": {"chip_connections": spec}}
                conn, disc = plotting.classify_reflection_columns(cols_6, cfg)
                self.assertEqual(conn, expected_conn)
                self.assertEqual(disc, expected_disc)

        cols_8 = self._all_sparam_cols(8)
        all_8 = [f"s{i}{i}_db" for i in range(1, 9)]
        for spec, expected_conn in (
            ("1-4", ["s11_db", "s44_db"]),
            ("none", []),
        ):
            with self.subTest(port_count=8, chip_connections=spec):
                cfg = {"parameter_defaults": {"port_count": 8.0}, "analysis_settings": {"chip_connections": spec}}
                conn, disc = plotting.classify_reflection_columns(cols_8, cfg)
                self.assertEqual(conn, expected_conn)
                self.assertEqual(disc, [c for c in all_8 if c not in expected_conn])

        cols_2 = self._all_sparam_cols(2)
        cfg_bare = {"parameter_defaults": {"port_count": 2.0, "no_chip": 1.0}, "analysis_settings": {"chip_connections": "none"}}
        conn_2, disc_2 = plotting.classify_reflection_columns(cols_2, cfg_bare)
        self.assertEqual(conn_2, ["s11_db", "s22_db"])
        self.assertEqual(disc_2, [])

    def test_group_options_and_axis_options_unchanged(self):
        df = pd.DataFrame(_sparam_rows(6))
        self.assertTrue(plotting.has_transmission_pairs(df))
        self.assertTrue(plotting.has_reflections(df))
        self.assertEqual(
            plotting.sparam_group_options(df),
            [
                {"value": plotting.CONNECTED_PAIRS_DB, "label": "All connected pairs (dB)", "kind": "result"},
                {"value": plotting.DISCONNECTED_PAIRS_DB, "label": "All disconnected pairs (dB)", "kind": "result"},
                {"value": plotting.CONNECTED_REFLECTIONS_DB, "label": "All connected reflections (dB)", "kind": "result"},
                {"value": plotting.DISCONNECTED_REFLECTIONS_DB, "label": "All disconnected reflections (dB)", "kind": "result"},
                {"value": plotting.REFLECTIONS_DB, "label": "All reflections (dB)", "kind": "result"},
            ],
        )
        ax_values = [o["value"] for o in plotting.axis_options(df, [])]
        self.assertNotIn(plotting.CONNECTED_PAIRS_DB, ax_values)
        self.assertNotIn(plotting.DISCONNECTED_PAIRS_DB, ax_values)
        self.assertNotIn(plotting.CONNECTED_REFLECTIONS_DB, ax_values)
        self.assertNotIn(plotting.DISCONNECTED_REFLECTIONS_DB, ax_values)
        self.assertNotIn(plotting.REFLECTIONS_DB, ax_values)

        eigen_df = pd.DataFrame(modes([5.1, 5.2]))
        self.assertFalse(plotting.has_transmission_pairs(eigen_df))
        self.assertFalse(plotting.has_reflections(eigen_df))
        self.assertEqual(plotting.sparam_group_options(eigen_df), [])

        refl_only = pd.DataFrame({"freq_ghz": [5.0], "s11_db": [-10.0], "s22_db": [-12.0]})
        self.assertFalse(plotting.has_transmission_pairs(refl_only))
        self.assertTrue(plotting.has_reflections(refl_only))
        self.assertEqual(
            plotting.sparam_group_options(refl_only),
            [{"value": plotting.REFLECTIONS_DB, "label": "All reflections (dB)", "kind": "result"}],
        )

        self.assertEqual(
            plotting.label_for_column(plotting.CONNECTED_PAIRS_DB, []),
            "All connected pairs (dB)",
        )
        self.assertEqual(
            plotting.label_for_column(plotting.DISCONNECTED_PAIRS_DB, []),
            "All disconnected pairs (dB)",
        )
        self.assertEqual(
            plotting.label_for_column(plotting.CONNECTED_REFLECTIONS_DB, []),
            "All connected reflections (dB)",
        )
        self.assertEqual(
            plotting.label_for_column(plotting.DISCONNECTED_REFLECTIONS_DB, []),
            "All disconnected reflections (dB)",
        )
        self.assertEqual(
            plotting.label_for_column(plotting.REFLECTIONS_DB, []),
            "All reflections (dB)",
        )

    def test_default_axes_for_driven_runs_and_compares(self):
        # 1-combo driven run -> x="freq_ghz", y="sparam_connected_db", color=None
        single_df = pd.DataFrame(_sparam_rows(6, freqs=(5.0, 6.0), combo_id="default"))
        self.assertEqual(
            plotting.default_axes(single_df, [], "DrivenModal"),
            {"x": "freq_ghz", "y": plotting.CONNECTED_PAIRS_DB, "color": None},
        )

        # multi-combo driven sweep -> x="freq_ghz", y="sparam_connected_db", color="combo_id"
        multi_df = pd.DataFrame(
            _sparam_rows(6, freqs=(5.0, 6.0), combo_id="c1")
            + _sparam_rows(6, freqs=(5.0, 6.0), combo_id="c2")
        )
        self.assertEqual(
            plotting.default_axes(multi_df, ["pedestal_depth"], "DrivenModal"),
            {"x": "freq_ghz", "y": plotting.CONNECTED_PAIRS_DB, "color": "combo_id"},
        )

        # driven compare -> x="freq_ghz", y="sparam_connected_db", color="run"
        cmp_a = pd.DataFrame(_sparam_rows(2, freqs=(5.0, 6.0), combo_id="default"))
        cmp_a[plotting.RUN_ID_COLUMN] = "r1"
        cmp_a[plotting.RUN_COLUMN] = "A · r1"
        cmp_b = pd.DataFrame(_sparam_rows(6, freqs=(5.0, 6.0), combo_id="default"))
        cmp_b[plotting.RUN_ID_COLUMN] = "r2"
        cmp_b[plotting.RUN_COLUMN] = "B · r2"
        cmp_df = pd.concat([cmp_a, cmp_b], ignore_index=True, sort=False)
        self.assertEqual(
            compare.default_axes(cmp_df, [], "DrivenModal"),
            {"x": "freq_ghz", "y": plotting.CONNECTED_PAIRS_DB, "color": plotting.RUN_COLUMN},
        )

        # reflection-only (no transmission pairs) -> falls back to y="s11_db"
        refl_only = pd.DataFrame({
            "freq_ghz": [5.0, 6.0],
            "s11_db": [-10.0, -12.0],
            "s22_db": [-11.0, -13.0],
            "combo_id": ["default", "default"],
            "solution_type": ["DrivenModal", "DrivenModal"],
        })
        self.assertEqual(
            plotting.default_axes(refl_only, [], "DrivenModal"),
            {"x": "freq_ghz", "y": "s11_db", "color": None},
        )

    def test_plot_results_passes_run_config_for_static_html(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            saved_root = paths.RUNS_ROOT
            paths.RUNS_ROOT = tmpdir
            try:
                run = make_run(
                    "run_20261201_020001",
                    pinned={"port_count": 6.0},
                    analysis={**settings(), "solution_type": "DrivenModal", "chip_connections": "3-6"},
                    results=_sparam_rows(6, freqs=(5.0, 6.0)),
                    label="static 6-port",
                )
                df = pd.DataFrame(_sparam_rows(6, freqs=(5.0, 6.0)))
                plot_path = plotting.plot_results(df, run, [])
                self.assertIsNotNone(plot_path)
                html_text = Path(plot_path).read_text(encoding="utf-8")
                traces = _extract_plotly_traces(html_text)
                self.assertEqual([t["name"] for t in traces], ["S63"])
            finally:
                paths.RUNS_ROOT = saved_root


class FigureHtmlPairGroupsTests(unittest.TestCase):
    def test_single_run_connected_and_disconnected(self):
        df = pd.DataFrame(_sparam_rows(6, freqs=(5.0, 6.0)))
        cfg = {
            "parameter_defaults": {"port_count": 6.0},
            "analysis_settings": {"chip_connections": "1-2,3-4,5-6"},
        }
        html_conn = plotting.figure_html(
            df,
            [],
            x="freq_ghz",
            y=plotting.CONNECTED_PAIRS_DB,
            plotlyjs_src="/plotly.js",
            run_configs={None: cfg},
        )
        traces = _extract_plotly_traces(html_conn)
        self.assertEqual([t["name"] for t in traces], ["S21", "S43", "S65"])
        for t in traces:
            self.assertIn("Pair=", t["hovertemplate"])
            self.assertIn("All connected pairs (dB)", t["hovertemplate"])
            self.assertEqual(_decode_plotly_array(t["x"]), [5.0, 6.0])
        compact = html_conn.replace(" ", "")
        self.assertNotIn('"itemclick":false', compact)
        self.assertNotIn('"itemdoubleclick":false', compact)

        html_disc = plotting.figure_html(
            df,
            [],
            x="freq_ghz",
            y=plotting.DISCONNECTED_PAIRS_DB,
            plotlyjs_src="/plotly.js",
            run_configs={None: cfg},
        )
        disc_traces = _extract_plotly_traces(html_disc)
        self.assertEqual(len(disc_traces), 12)
        self.assertNotIn("S21", [t["name"] for t in disc_traces])
        self.assertNotIn("S43", [t["name"] for t in disc_traces])
        self.assertNotIn("S65", [t["name"] for t in disc_traces])

    def test_single_run_reflections_2_6_8_port_and_empty_state(self):
        for port_count in (2, 6, 8):
            with self.subTest(port_count=port_count):
                df = pd.DataFrame(_sparam_rows(port_count, freqs=(5.0, 6.0)))
                html_refl = plotting.figure_html(
                    df,
                    [],
                    x="freq_ghz",
                    y=plotting.REFLECTIONS_DB,
                    plotlyjs_src="/plotly.js",
                    run_configs={None: {"parameter_defaults": {"port_count": float(port_count)}}},
                )
                traces = _extract_plotly_traces(html_refl)
                self.assertEqual([t["name"] for t in traces], [f"S{i}{i}" for i in range(1, port_count + 1)])
                for t in traces:
                    self.assertIn("Pair=", t["hovertemplate"])
                    self.assertIn("All reflections (dB)", t["hovertemplate"])
                compact = html_refl.replace(" ", "")
                self.assertNotIn('"itemclick":false', compact)
                self.assertNotIn('"itemdoubleclick":false', compact)

        trans_only = pd.DataFrame({"freq_ghz": [5.0, 6.0], "combo_id": ["default", "default"], "s21_db": [-1.0, -2.0]})
        empty_refl = plotting.figure_html(
            trans_only, [], x="freq_ghz", y=plotting.REFLECTIONS_DB, dark=True
        )
        self.assertIn("No reflections in this selection.", empty_refl)
        self.assertIn("background:transparent", empty_refl)
        self.assertIn("color-scheme:dark", empty_refl)

    def test_single_run_connected_and_disconnected_reflections(self):
        df = pd.DataFrame(_sparam_rows(6, freqs=(5.0, 6.0)))
        cfg = {"parameter_defaults": {"port_count": 6.0}, "analysis_settings": {"chip_connections": "3-6"}}
        html_conn = plotting.figure_html(
            df, [], x="freq_ghz", y=plotting.CONNECTED_REFLECTIONS_DB, plotlyjs_src="/plotly.js", run_configs={None: cfg}
        )
        self.assertEqual([t["name"] for t in _extract_plotly_traces(html_conn)], ["S33", "S66"])

        html_disc = plotting.figure_html(
            df, [], x="freq_ghz", y=plotting.DISCONNECTED_REFLECTIONS_DB, plotlyjs_src="/plotly.js", run_configs={None: cfg}
        )
        self.assertEqual([t["name"] for t in _extract_plotly_traces(html_disc)], ["S11", "S22", "S44", "S55"])

        none_cfg = {"parameter_defaults": {"port_count": 6.0}, "analysis_settings": {"chip_connections": "none"}}
        empty_conn = plotting.figure_html(
            df, [], x="freq_ghz", y=plotting.CONNECTED_REFLECTIONS_DB, dark=True, run_configs={None: none_cfg}
        )
        self.assertIn("No connected reflections in this selection.", empty_conn)

        full_cfg = {"parameter_defaults": {"port_count": 6.0}, "analysis_settings": {"chip_connections": "1-2,3-4,5-6"}}
        empty_disc = plotting.figure_html(
            df, [], x="freq_ghz", y=plotting.DISCONNECTED_REFLECTIONS_DB, dark=False, run_configs={None: full_cfg}
        )
        self.assertIn("No disconnected reflections in this selection.", empty_disc)

    def test_compare_reflections_and_missing_run_note(self):
        df_a = pd.DataFrame(_sparam_rows(2))
        df_a[plotting.RUN_ID_COLUMN] = "run_a"
        df_a[plotting.RUN_COLUMN] = "A · 2-port"

        df_b = pd.DataFrame(_sparam_rows(6))
        df_b[plotting.RUN_ID_COLUMN] = "run_b"
        df_b[plotting.RUN_COLUMN] = "B · 6-port"

        df_c = pd.DataFrame(modes([5.1, 5.2]))
        df_c[plotting.RUN_ID_COLUMN] = "run_c"
        df_c[plotting.RUN_COLUMN] = "C · eigenmode"

        combined = pd.concat([df_a, df_b, df_c], ignore_index=True, sort=False)
        colours = plotting.run_colours(["A · 2-port", "B · 6-port", "C · eigenmode"], dark=False)
        html = plotting.figure_html(
            combined,
            [],
            x="freq_ghz",
            y=plotting.REFLECTIONS_DB,
            color=plotting.RUN_COLUMN,
            plotlyjs_src="/plotly.js",
            run_colours=colours,
        )
        self.assertIn("No reflections for C · eigenmode.", html)
        traces = _extract_plotly_traces(html)
        expected_names = [
            "A · 2-port — S11",
            "A · 2-port — S22",
            "B · 6-port — S11",
            "B · 6-port — S22",
            "B · 6-port — S33",
            "B · 6-port — S44",
            "B · 6-port — S55",
            "B · 6-port — S66",
        ]
        self.assertEqual([t["name"] for t in traces], expected_names)
        for t in traces:
            run_part = t["name"].split(" — ")[0]
            self.assertEqual(t["line"]["color"], colours[run_part])
            self.assertIn("Run=", t["hovertemplate"])
            self.assertIn("Pair=", t["hovertemplate"])
            self.assertIn("All reflections (dB)=", t["hovertemplate"])
            self.assertNotIn("_sparam_trace", t["hovertemplate"])

    def test_single_run_color_by_swept_param_sets_line_dash_by_pair(self):
        rows = _sparam_rows(6, freqs=(5.0, 6.0), pedestal_depth=0.5, combo_id="d05") + _sparam_rows(
            6, freqs=(5.0, 6.0), pedestal_depth=1.0, combo_id="d10"
        )
        df = pd.DataFrame(rows)
        cfg = {
            "parameter_defaults": {"port_count": 6.0},
            "analysis_settings": {"chip_connections": "1-2,3-4"},
        }
        html = plotting.figure_html(
            df,
            ["pedestal_depth"],
            x="freq_ghz",
            y=plotting.CONNECTED_PAIRS_DB,
            color="pedestal_depth",
            plotlyjs_src="/plotly.js",
            run_configs={None: cfg},
        )
        traces = _extract_plotly_traces(html)
        self.assertEqual(len(traces), 4)
        dashes = {t["line"].get("dash") for t in traces}
        self.assertEqual(len(dashes), 2)

    def test_single_run_empty_state_and_mode_markers(self):
        df = pd.DataFrame(_sparam_rows(6, freqs=(5.0, 6.0)))
        none_cfg = {
            "parameter_defaults": {"port_count": 6.0},
            "analysis_settings": {"chip_connections": "none"},
        }
        empty_conn = plotting.figure_html(
            df, [], x="freq_ghz", y=plotting.CONNECTED_PAIRS_DB, dark=True, run_configs={None: none_cfg}
        )
        self.assertIn("No connected port pairs in this selection.", empty_conn)
        self.assertIn("background:transparent", empty_conn)
        self.assertIn("color-scheme:dark", empty_conn)

        two_port_df = pd.DataFrame(_sparam_rows(2, freqs=(5.0, 6.0)))
        two_port_cfg = {"parameter_defaults": {"port_count": 2.0}, "analysis_settings": {"chip_connections": "1-2"}}
        empty_disc = plotting.figure_html(
            two_port_df, [], x="freq_ghz", y=plotting.DISCONNECTED_PAIRS_DB, dark=False, run_configs={None: two_port_cfg}
        )
        self.assertIn("No disconnected port pairs in this selection.", empty_disc)
        self.assertIn("color-scheme:light", empty_disc)

        # Mode markers strip preserved
        with_modes = plotting.figure_html(
            two_port_df,
            [],
            x="freq_ghz",
            y=plotting.CONNECTED_PAIRS_DB,
            plotlyjs_src="/plotly.js",
            mode_markers=[{"combo_id": "default", "freq_ghz": 5.5, "q": 1200.0}],
            run_configs={None: two_port_cfg},
        )
        traces = _extract_plotly_traces(with_modes)
        self.assertIn("Eigenmodes", [t["name"] for t in traces])

    def test_compare_heterogeneous_chip_connections_and_missing_run_note(self):
        # Run A: 2-port (no port_count pinned), Run B: 6-port 1-2,3-4,5-6, Run C: 6-port 3-6, Run D: 6-port none
        df_a = pd.DataFrame(_sparam_rows(2))
        df_a[plotting.RUN_ID_COLUMN] = "run_a"
        df_a[plotting.RUN_COLUMN] = "A · 2-port"

        df_b = pd.DataFrame(_sparam_rows(6))
        df_b[plotting.RUN_ID_COLUMN] = "run_b"
        df_b[plotting.RUN_COLUMN] = "B · 6-port (1-2,3-4,5-6)"

        df_c = pd.DataFrame(_sparam_rows(6))
        df_c[plotting.RUN_ID_COLUMN] = "run_c"
        df_c[plotting.RUN_COLUMN] = "C · 6-port (3-6)"

        df_d = pd.DataFrame(_sparam_rows(6))
        df_d[plotting.RUN_ID_COLUMN] = "run_d"
        df_d[plotting.RUN_COLUMN] = "D · 6-port (none)"

        combined = pd.concat([df_a, df_b, df_c, df_d], ignore_index=True, sort=False)
        run_names = [
            "A · 2-port",
            "B · 6-port (1-2,3-4,5-6)",
            "C · 6-port (3-6)",
            "D · 6-port (none)",
        ]
        colours = plotting.run_colours(run_names, dark=False)
        run_configs = {
            "run_a": {"parameter_defaults": {}, "analysis_settings": {}},
            "run_b": {"parameter_defaults": {"port_count": 6.0}, "analysis_settings": {"chip_connections": "1-2,3-4,5-6"}},
            "run_c": {"parameter_defaults": {"port_count": 6.0}, "analysis_settings": {"chip_connections": "3-6"}},
            "run_d": {"parameter_defaults": {"port_count": 6.0}, "analysis_settings": {"chip_connections": "none"}},
        }

        html = plotting.figure_html(
            combined,
            [],
            x="freq_ghz",
            y=plotting.CONNECTED_PAIRS_DB,
            color=plotting.RUN_COLUMN,
            plotlyjs_src="/plotly.js",
            run_colours=colours,
            run_configs=run_configs,
        )
        self.assertIn("No connected pairs for D · 6-port (none).", html)
        traces = _extract_plotly_traces(html)
        expected_names = [
            "A · 2-port — S21",
            "B · 6-port (1-2,3-4,5-6) — S21",
            "B · 6-port (1-2,3-4,5-6) — S43",
            "B · 6-port (1-2,3-4,5-6) — S65",
            "C · 6-port (3-6) — S63",
        ]
        self.assertEqual([t["name"] for t in traces], expected_names)
        for t in traces:
            run_part = t["name"].split(" — ")[0]
            self.assertEqual(t["line"]["color"], colours[run_part])
            self.assertIn("Run=", t["hovertemplate"])
            self.assertIn("Pair=", t["hovertemplate"])
            self.assertIn("Frequency (GHz)=", t["hovertemplate"])
            self.assertIn("All connected pairs (dB)=", t["hovertemplate"])
            self.assertNotIn("_sparam_trace", t["hovertemplate"])
            self.assertNotIn("_line", t["hovertemplate"])

        compact = html.replace(" ", "")
        self.assertNotIn('"itemclick":false', compact)
        self.assertNotIn('"itemdoubleclick":false', compact)

        # color=None -> colored by pair, dashed by run
        html_no_color = plotting.figure_html(
            combined,
            [],
            x="freq_ghz",
            y=plotting.CONNECTED_PAIRS_DB,
            color=None,
            plotlyjs_src="/plotly.js",
            run_colours=colours,
            run_configs=run_configs,
        )
        no_color_traces = _extract_plotly_traces(html_no_color)
        self.assertGreaterEqual(len(no_color_traces), 5)
        self.assertIn("Pair=", no_color_traces[0]["hovertemplate"])


class WebappPairGroupsTests(RunsOnDisk):
    def setUp(self):
        super().setUp()
        saved = paths.SAVED_COMPARES_DIR
        paths.SAVED_COMPARES_DIR = Path(tempfile.mkdtemp(prefix="saved_"))
        self.addCleanup(setattr, paths, "SAVED_COMPARES_DIR", saved)
        self.client = webapp.app.test_client()

    def _driven_analysis(self, chip_connections: str):
        s = settings()
        s["solution_type"] = "DrivenModal"
        s["chip_connections"] = chip_connections
        return s

    def test_run_status_and_plot_endpoints(self):
        make_run(
            "run_20261201_000001",
            pinned={"port_count": 6.0},
            analysis=self._driven_analysis("1-2,3-4,5-6"),
            results=_sparam_rows(6),
            label="6-port connected",
        )
        # Create dummy saved plot HTML so plot_exists is True on run_status
        plot_file = Path(paths.RUNS_ROOT) / "run_20261201_000001" / "plots" / plotting.PLOT_FILENAME
        plot_file.write_text("<html></html>", encoding="utf-8")

        page = self.client.get("/runs/run_20261201_000001").get_data(as_text=True)
        x_select = _select_html(page, "axis-x")
        y_select = _select_html(page, "axis-y")
        c_select = _select_html(page, "axis-color")
        self.assertIn('value="sparam_connected_db"', y_select)
        self.assertIn("All connected pairs (dB)", y_select)
        self.assertIn('value="sparam_disconnected_db"', y_select)
        self.assertIn("All disconnected pairs (dB)", y_select)
        self.assertIn('value="sparam_connected_reflections_db"', y_select)
        self.assertIn("All connected reflections (dB)", y_select)
        self.assertIn('value="sparam_disconnected_reflections_db"', y_select)
        self.assertIn("All disconnected reflections (dB)", y_select)
        self.assertIn('value="sparam_reflections_db"', y_select)
        self.assertIn("All reflections (dB)", y_select)
        self.assertNotIn("sparam_connected_db", x_select)
        self.assertNotIn("sparam_connected_reflections_db", x_select)
        self.assertNotIn("sparam_reflections_db", x_select)
        self.assertNotIn("sparam_connected_db", c_select)
        self.assertNotIn("sparam_disconnected_reflections_db", c_select)
        self.assertNotIn("sparam_reflections_db", c_select)
        self.assertIn("canSwap", page)

        conn_resp = self.client.get("/runs/run_20261201_000001/plot?y=sparam_connected_db")
        self.assertEqual(conn_resp.status_code, 200)
        conn_traces = _extract_plotly_traces(conn_resp.get_data(as_text=True))
        self.assertEqual([t["name"] for t in conn_traces], ["S21", "S43", "S65"])

        conn_combo_color = self.client.get("/runs/run_20261201_000001/plot?y=sparam_connected_db&color=combo_id")
        self.assertEqual(conn_combo_color.status_code, 200)
        combo_color_traces = _extract_plotly_traces(conn_combo_color.get_data(as_text=True))
        self.assertEqual([t["name"] for t in combo_color_traces], ["default, S21", "default, S43", "default, S65"])

        disc_resp = self.client.get("/runs/run_20261201_000001/plot?y=sparam_disconnected_db")
        self.assertEqual(disc_resp.status_code, 200)
        disc_traces = _extract_plotly_traces(disc_resp.get_data(as_text=True))
        self.assertEqual(len(disc_traces), 12)

        conn_refl_resp = self.client.get("/runs/run_20261201_000001/plot?y=sparam_connected_reflections_db&color=")
        self.assertEqual(conn_refl_resp.status_code, 200)
        self.assertEqual(
            [t["name"] for t in _extract_plotly_traces(conn_refl_resp.get_data(as_text=True))],
            ["S11", "S22", "S33", "S44", "S55", "S66"],
        )

        disc_refl_resp = self.client.get("/runs/run_20261201_000001/plot?y=sparam_disconnected_reflections_db&color=")
        self.assertEqual(disc_refl_resp.status_code, 200)
        self.assertIn("No disconnected reflections in this selection.", disc_refl_resp.get_data(as_text=True))

        refl_resp = self.client.get("/runs/run_20261201_000001/plot?y=sparam_reflections_db&color=")
        self.assertEqual(refl_resp.status_code, 200)
        refl_traces = _extract_plotly_traces(refl_resp.get_data(as_text=True))
        self.assertEqual([t["name"] for t in refl_traces], ["S11", "S22", "S33", "S44", "S55", "S66"])

    def test_eigenmode_run_hides_pair_group_options(self):
        make_run(
            "run_20261201_000002",
            analysis=settings(),
            results=modes([5.1, 5.2]),
            label="eigen",
        )
        plot_file = Path(paths.RUNS_ROOT) / "run_20261201_000002" / "plots" / plotting.PLOT_FILENAME
        plot_file.write_text("<html></html>", encoding="utf-8")

        page = self.client.get("/runs/run_20261201_000002").get_data(as_text=True)
        y_select = _select_html(page, "axis-y")
        self.assertNotIn("sparam_connected_db", y_select)
        self.assertNotIn("sparam_disconnected_db", y_select)
        self.assertNotIn("sparam_reflections_db", y_select)

    def test_compare_routes_and_saved_compare_roundtrip(self):
        r1 = "run_20261201_010001"
        r2 = "run_20261201_010002"
        r3 = "run_20261201_010003"
        make_run(
            r1,
            pinned={"port_count": 6.0},
            analysis=self._driven_analysis("1-2,3-4,5-6"),
            results=_sparam_rows(6),
            label="6-port full",
        )
        make_run(
            r2,
            pinned={"port_count": 6.0},
            analysis=self._driven_analysis("3-6"),
            results=_sparam_rows(6),
            label="6-port 3-6",
        )
        make_run(
            r3,
            pinned={"port_count": 6.0},
            analysis=self._driven_analysis("none"),
            results=_sparam_rows(6),
            label="6-port none",
        )
        runs_arg = f"{r1},{r2},{r3}"
        page = self.client.get(f"/compare?runs={runs_arg}").get_data(as_text=True)
        x_select = _select_html(page, "axis-x")
        y_select = _select_html(page, "axis-y")
        c_select = _select_html(page, "axis-color")
        s_select = _select_html(page, "axis-symbol")
        self.assertIn('value="sparam_connected_db"', y_select)
        self.assertIn('value="sparam_disconnected_db"', y_select)
        self.assertIn('value="sparam_connected_reflections_db"', y_select)
        self.assertIn('value="sparam_disconnected_reflections_db"', y_select)
        self.assertIn('value="sparam_reflections_db"', y_select)
        for other in (x_select, c_select, s_select):
            self.assertNotIn("sparam_connected_db", other)
            self.assertNotIn("sparam_disconnected_db", other)
            self.assertNotIn("sparam_connected_reflections_db", other)
            self.assertNotIn("sparam_disconnected_reflections_db", other)
            self.assertNotIn("sparam_reflections_db", other)
        self.assertIn("canSwap", page)

        conn_resp = self.client.get(f"/compare/plot?runs={runs_arg}&y=sparam_connected_db")
        self.assertEqual(conn_resp.status_code, 200)
        conn_html = conn_resp.get_data(as_text=True)
        self.assertIn("No connected pairs for C · 6-port none.", conn_html)
        conn_traces = _extract_plotly_traces(conn_html)
        self.assertEqual(
            [t["name"] for t in conn_traces],
            [
                "A · 6-port full — S21",
                "A · 6-port full — S43",
                "A · 6-port full — S65",
                "B · 6-port 3-6 — S63",
            ],
        )
        compact = conn_html.replace(" ", "")
        self.assertNotIn('"itemclick":false', compact)
        self.assertNotIn('"itemdoubleclick":false', compact)

        disc_resp = self.client.get(f"/compare/plot?runs={runs_arg}&y=sparam_disconnected_db")
        self.assertEqual(disc_resp.status_code, 200)
        disc_traces = _extract_plotly_traces(disc_resp.get_data(as_text=True))
        # Run A has 12 disconnected, Run B has 14, Run C has 15
        self.assertEqual(len(disc_traces), 12 + 14 + 15)

        refl_resp = self.client.get(f"/compare/plot?runs={runs_arg}&y=sparam_reflections_db")
        self.assertEqual(refl_resp.status_code, 200)
        refl_html = refl_resp.get_data(as_text=True)
        refl_traces = _extract_plotly_traces(refl_html)
        # Each of the 3 6-port runs has 6 diagonal reflections
        self.assertEqual(len(refl_traces), 18)
        refl_compact = refl_html.replace(" ", "")
        self.assertNotIn('"itemclick":false', refl_compact)
        self.assertNotIn('"itemdoubleclick":false', refl_compact)

        conn_refl_resp = self.client.get(f"/compare/plot?runs={runs_arg}&y=sparam_connected_reflections_db")
        self.assertEqual(conn_refl_resp.status_code, 200)
        conn_refl_html = conn_refl_resp.get_data(as_text=True)
        self.assertIn("No connected reflections for C · 6-port none.", conn_refl_html)
        self.assertEqual(
            [t["name"] for t in _extract_plotly_traces(conn_refl_html)],
            [
                "A · 6-port full — S11",
                "A · 6-port full — S22",
                "A · 6-port full — S33",
                "A · 6-port full — S44",
                "A · 6-port full — S55",
                "A · 6-port full — S66",
                "B · 6-port 3-6 — S33",
                "B · 6-port 3-6 — S66",
            ],
        )

        disc_refl_resp = self.client.get(f"/compare/plot?runs={runs_arg}&y=sparam_disconnected_reflections_db")
        self.assertEqual(disc_refl_resp.status_code, 200)
        disc_refl_html = disc_refl_resp.get_data(as_text=True)
        self.assertIn("No disconnected reflections for A · 6-port full.", disc_refl_html)
        self.assertEqual(
            [t["name"] for t in _extract_plotly_traces(disc_refl_html)],
            [
                "B · 6-port 3-6 — S11",
                "B · 6-port 3-6 — S22",
                "B · 6-port 3-6 — S44",
                "B · 6-port 3-6 — S55",
                "C · 6-port none — S11",
                "C · 6-port none — S22",
                "C · 6-port none — S33",
                "C · 6-port none — S44",
                "C · 6-port none — S55",
                "C · 6-port none — S66",
            ],
        )

        # Save and reopen a comparison with y = sparam_connected_db
        saved_reply = self.client.post(
            "/compare/saved",
            json={
                "name": "connected pairs view",
                "runs": [r1, r2, r3],
                "options": {"x": "freq_ghz", "y": plotting.CONNECTED_PAIRS_DB, "color": "run"},
            },
        )
        self.assertEqual(saved_reply.status_code, 200)
        saved_id = saved_reply.get_json()["id"]
        reopened = self.client.get(f"/compare?saved={saved_id}").get_data(as_text=True)
        self.assertIn(f'"y": "{plotting.CONNECTED_PAIRS_DB}"', reopened)

    def test_compare_sbs_quantity_picks_scalar_default_when_default_y_is_virtual(self):
        r1 = "run_20261201_030001"
        r2 = "run_20261201_030002"
        # One frequency point per combo so side_by_side table builds instead of returning curve note
        rows_1 = _sparam_rows(2, freqs=(5.0,), pedestal_depth=0.5, combo_id="c1")
        rows_2 = _sparam_rows(2, freqs=(5.0,), pedestal_depth=0.5, combo_id="c1")
        make_run(r1, sweep=[("pedestal_depth", [0.5])], analysis=self._driven_analysis("1-2"), results=rows_1, label="a")
        make_run(r2, sweep=[("pedestal_depth", [0.5])], analysis=self._driven_analysis("1-2"), results=rows_2, label="b")
        page = self.client.get(f"/compare?runs={r1},{r2}").get_data(as_text=True)
        sbs_select = _select_html(page, "sbs-quantity")
        self.assertIn('<option value="s21_db" selected>', sbs_select)
        self.assertNotIn("sparam_connected_db", sbs_select)


if __name__ == "__main__":
    unittest.main()

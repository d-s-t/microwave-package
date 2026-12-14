"""Tests for PyAEDT-backed TDR extraction, CSV export, and Plotly rendering.

Run: python -m unittest tests/test_pyaedt_tdr.py
"""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pandas as pd

from microwave_package.hfss.driven import results as driven_results
from microwave_package.hfss.driven import tdr


class _FakeSetup:
    def __init__(self, name="Setup_1", is_solved=True):
        self.name = name
        self.is_solved = is_solved


class _FakeTdrData:
    def __init__(self, time_values, unit, series_by_expr, primary_sweep="Time"):
        self.primary_sweep = primary_sweep
        self.primary_sweep_values = list(time_values)
        self.units_sweeps = {primary_sweep: unit} if unit is not None else {}
        self._series = dict(series_by_expr)

    def get_expression_data(self, expression, formula="real"):
        if formula != "real" or expression not in self._series:
            raise KeyError(expression)
        return self.primary_sweep_values, self._series[expression]


class _FakePost:
    def __init__(self, data_by_call=None, s_data=None, available=None):
        self.calls = []
        self._data_by_call = data_by_call
        self._s_data = s_data
        self._available = available or ["S(port_1,port_1)", "S(port_2,port_1)", "S(port_1,port_2)", "S(port_2,port_2)"]

    def available_report_quantities(self, solution=None):
        return list(self._available)

    def get_solution_data(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs.get("domain") == "Time":
            if callable(self._data_by_call):
                return self._data_by_call(kwargs)
            return self._data_by_call
        return self._s_data


class _FakeHfss:
    def __init__(self, sweeps, excitations=None, post=None, nominal_sweep=None):
        self.existing_analysis_sweeps = list(sweeps)
        self.excitation_names = excitations
        self.post = post
        self.nominal_sweep = nominal_sweep
        self.setup_names = ["Setup_1"]

    def get_setup(self, name):
        return _FakeSetup(name=name, is_solved=True)

    def export_touchstone(self, **_kwargs):
        return False


class TestLegacyCustomTdrRemoved(unittest.TestCase):
    def test_unneeded_deconvolution_files_are_removed(self):
        root = Path(__file__).resolve().parent.parent
        self.assertFalse((root / "microwave_package" / "workflow" / "tdr.py").exists())
        self.assertFalse((root / "microwave_package" / "workflow" / "tdr_validation.py").exists())
        self.assertFalse((root / "tests" / "test_tdr.py").exists())


class TestPortDiscovery(unittest.TestCase):
    def test_ignores_connector_terminations_and_sorts_numbered_ports(self):
        hfss = _FakeHfss([], excitations=["connector_load_b", "port_2:1", "connector_load_a", "port_1:1"])
        ports, from_project = tdr.discover_port_names(hfss)
        self.assertTrue(from_project)
        self.assertEqual(ports, ["port_1", "port_2"])

    def test_supports_numeric_and_gap_ports(self):
        ports_num, _ = tdr.discover_port_names(_FakeHfss([], excitations=["2", "1"]))
        self.assertEqual(ports_num, ["1", "2"])

        ports_gap, _ = tdr.discover_port_names(
            _FakeHfss([], excitations=["port_2_b", "port_1_a", "connector_load_a", "port_1_b", "port_2_a"])
        )
        self.assertEqual(ports_gap, ["port_1_a", "port_1_b", "port_2_a", "port_2_b"])

    def test_falls_back_to_port_1_and_port_2_when_empty(self):
        ports, from_project = tdr.discover_port_names(_FakeHfss([], excitations=[]))
        self.assertFalse(from_project)
        self.assertEqual(ports, ["port_1", "port_2"])


class TestPyAedtTdrExtraction(unittest.TestCase):
    def test_extracts_time_ns_from_seconds_and_writes_csv(self):
        tdr_data = _FakeTdrData(
            [0.0, 2e-12, 4e-12],
            "s",
            {"TDRZ(port_1)": [50.0, 52.5, 49.0], "TDRZ(port_2)": [50.0, 48.0, 51.0]},
        )
        post = _FakePost(data_by_call=tdr_data)
        hfss = _FakeHfss(
            ["Setup_1 : LastAdaptive", "Setup_1 : Sweep_1"],
            excitations=["port_1", "port_2", "connector_load_a"],
            post=post,
        )

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = tdr.extract_and_save_tdr(hfss, out_dir=tmp, log=lambda _m: None)
            self.assertEqual(csv_path, os.path.join(tmp, tdr.TDR_CSV_FILENAME))
            df = pd.read_csv(csv_path)

        self.assertEqual(list(df.columns), ["time_ns", "tdrz_port_1_ohm", "tdrz_port_2_ohm"])
        self.assertAlmostEqual(df["time_ns"].iloc[1], 0.002)
        self.assertAlmostEqual(df["tdrz_port_1_ohm"].iloc[1], 52.5)
        self.assertAlmostEqual(df["tdrz_port_2_ohm"].iloc[1], 48.0)

        call = post.calls[0]
        self.assertEqual(call["expressions"], ["TDRZ(port_1)", "TDRZ(port_2)"])
        self.assertEqual(call["setup_sweep_name"], "Setup_1 : Sweep_1")
        self.assertEqual(call["domain"], "Time")
        self.assertEqual(call["primary_sweep_variable"], "Time")
        self.assertEqual(call["context"], {"maximum_time": 1.0e-9, "step_time": 2.0e-12})

    def test_converts_picoseconds_and_infers_seconds_when_unit_missing(self):
        ps_data = _FakeTdrData([0.0, 20.0, 500.0], "ps", {"TDRZ(1)": [50.0, 55.0, 50.0]})
        df_ps = tdr.extract_tdr(
            _FakeHfss(["Setup_1 : Sweep_1"], excitations=["1"], post=_FakePost(ps_data))
        )
        self.assertEqual(list(df_ps.columns), ["time_ns", "tdrz_1_ohm"])
        self.assertAlmostEqual(df_ps["time_ns"].iloc[2], 0.5)

        bare_s_data = _FakeTdrData([0.0, 1e-10, 5e-10], None, {"TDRZ(port_1)": [50.0, 60.0, 50.0]})
        df_s = tdr.extract_tdr(
            _FakeHfss(["Setup_1 : Sweep_1"], excitations=["port_1"], post=_FakePost(bare_s_data))
        )
        self.assertAlmostEqual(df_s["time_ns"].iloc[2], 0.5)

    def test_falls_back_to_nominal_sweep_and_single_port(self):
        def responder(kwargs):
            if kwargs["expressions"] == ["TDRZ(port_1)", "TDRZ(port_2)"]:
                return None
            return _FakeTdrData([0.0, 0.1], "ns", {"TDRZ(port_1)": [50.0, 53.0]})

        post = _FakePost(data_by_call=responder)
        hfss = _FakeHfss(
            ["Setup_1 : Fine_1"],
            excitations=None,
            post=post,
            nominal_sweep="Setup_1 : Fine_1",
        )
        df = tdr.extract_tdr(hfss, log=lambda _m: None)
        self.assertEqual(list(df.columns), ["time_ns", "tdrz_port_1_ohm"])
        self.assertEqual(post.calls[-1]["setup_sweep_name"], "Setup_1 : Fine_1")

    def test_unknown_time_unit_raises(self):
        bad_data = _FakeTdrData([1.0, 2.0], "furlongs", {"TDRZ(port_1)": [50.0, 51.0]})
        hfss = _FakeHfss(["Setup_1 : Sweep_1"], excitations=["port_1"], post=_FakePost(bad_data))
        with self.assertRaises(RuntimeError):
            tdr.extract_tdr(hfss)


class TestDrivenResultsIntegration(unittest.TestCase):
    def test_read_results_writes_tdr_csv_and_survives_tdr_failure(self):
        class _SData:
            primary_sweep = "Freq"
            primary_sweep_values = [1.0, 2.0]
            units_sweeps = {"Freq": "GHz"}

            def get_expression_data(self, expression, formula):
                return self.primary_sweep_values, [-10.0, -12.0] if formula == "db20" else [0.0, 0.1]

        tdr_data = _FakeTdrData([0.0, 0.05], "ns", {"TDRZ(port_1)": [50.0, 54.0]})
        post = _FakePost(data_by_call=tdr_data, s_data=_SData())
        hfss = _FakeHfss(["Setup_1 : Sweep_1"], excitations=["port_1"], post=post)

        with tempfile.TemporaryDirectory() as tmp:
            rows = driven_results.read_results(hfss, ["Setup_1"], {}, tmp, lambda _m: None)
            self.assertEqual(len(rows), 2)
            self.assertTrue(os.path.isfile(os.path.join(tmp, tdr.TDR_CSV_FILENAME)))

        # Failure in TDR extraction must warn only, never fail S-parameter extraction.
        logs = []
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(tdr, "extract_and_save_tdr", side_effect=RuntimeError("no time domain")):
            rows = driven_results.read_results(hfss, ["Setup_1"], {}, tmp, logs.append)
        self.assertEqual(len(rows), 2)
        self.assertTrue(any("WARNING: could not extract TDR" in m for m in logs))


class TestTdrPlotlyRenderer(unittest.TestCase):
    def _sample_df(self):
        return pd.DataFrame({
            "combo_id": ["c1", "c1", "c2", "c2"],
            "time_ns": [0.0, 0.1, 0.0, 0.1],
            "tdrz_port_1_ohm": [50.0, 56.0, 50.0, 44.0],
            "tdrz_port_2_ohm": [50.0, 52.0, 50.0, 48.0],
        })

    def test_renders_light_and_dark_themes_with_50_ohm_reference(self):
        df = self._sample_df()
        light = tdr.tdr_html(df, dark=False, plotlyjs_src="/plotly.js")
        dark = tdr.tdr_html(df, dark=True, plotlyjs_src="/plotly.js")

        self.assertIn("color-scheme:light", light)
        self.assertIn('"paper_bgcolor":"white"', light)
        self.assertIn("color-scheme:dark", dark)
        self.assertIn('"paper_bgcolor":"rgb(17,17,17)"', dark)
        self.assertIn("c1 \\u00b7 port_1", light)
        self.assertIn("c2 \\u00b7 port_2", light)
        self.assertIn("50 \\u03a9", light)
        self.assertIn("rgba(0,0,0,0)", light)

    def test_filters_by_combo_and_port(self):
        df = self._sample_df()
        html = tdr.tdr_html(df, combo="c2", port="port_2", plotlyjs_src="/plotly.js")
        self.assertIn("c2 \\u00b7 port_2", html)
        self.assertNotIn("c1 \\u00b7 port_1", html)
        self.assertNotIn("c2 \\u00b7 port_1", html)

    def test_empty_data_returns_clean_message(self):
        html = tdr.tdr_html(pd.DataFrame())
        self.assertIn("No TDR data", html)


class TestMultiRunTdrRenderer(unittest.TestCase):
    def _multi_run_df(self):
        return pd.DataFrame({
            "run_id": ["r1", "r1", "r2", "r2", "r2", "r2"],
            "run": ["A · base", "A · base", "B · sweep", "B · sweep", "B · sweep", "B · sweep"],
            "combo_id": ["default", "default", "c1", "c1", "c2", "c2"],
            "time_ns": [0.0, 0.1, 0.0, 0.1, 0.0, 0.1],
            "tdrz_port_1_ohm": [50.0, 55.0, 50.0, 52.0, 50.0, 46.0],
            "tdrz_port_2_ohm": [50.0, 49.0, 50.0, 51.0, 50.0, 47.0],
        })

    def test_all_ports_renders_side_by_side_subplots_with_run_colours_and_clean_labels(self):
        from microwave_package.workflow import plotting

        df = self._multi_run_df()
        colours = plotting.run_colours(["A · base", "B · sweep"], dark=False)
        html = tdr.tdr_html(
            df,
            port="all",
            dark=False,
            plotlyjs_src="/plotly.js",
            run_colours=colours,
            note="No TDR data yet for C · third.",
        )

        # Side-by-side subplots for port_1 and port_2, each with a 50 ohm dashed reference line.
        self.assertIn('"xaxis2"', html)
        self.assertIn("port_1", html)
        self.assertIn("port_2", html)
        self.assertEqual(html.count("50 \\u03a9"), 2)

        # Single-combo run uses bare run label; multi-combo run appends combo_id.
        self.assertIn('"name":"A \\u00b7 base"', html)
        self.assertNotIn("A \\u00b7 base \\u00b7 default", html)
        self.assertIn('"name":"B \\u00b7 sweep \\u00b7 c1"', html)
        self.assertIn('"name":"B \\u00b7 sweep \\u00b7 c2"', html)

        # Consistent per-run colours and shared legendgroup across subplots.
        self.assertIn(colours["A · base"], html)
        self.assertIn(colours["B · sweep"], html)
        self.assertIn('"legendgroup":"A \\u00b7 base"', html)
        self.assertIn("No TDR data yet for C · third.", html)

    def test_single_port_renders_single_panel_in_dark_theme(self):
        from microwave_package.workflow import plotting

        df = self._multi_run_df()
        colours = plotting.run_colours(["A · base", "B · sweep"], dark=True)
        html = tdr.tdr_html(
            df,
            port="port_1",
            dark=True,
            plotlyjs_src="/plotly.js",
            run_colours=colours,
        )

        self.assertNotIn('"xaxis2"', html)
        self.assertIn("color-scheme:dark", html)
        self.assertIn('"paper_bgcolor":"rgb(17,17,17)"', html)
        self.assertIn(colours["A · base"], html)
        self.assertIn(colours["B · sweep"], html)
        self.assertIn("(port_1)", html)
        self.assertNotIn("(port_2)", html)
        self.assertEqual(html.count("50 \\u03a9"), 1)

    def test_run_keeps_its_assigned_colour_when_earlier_run_is_absent(self):
        from microwave_package.workflow import plotting

        df = pd.DataFrame({
            "run_id": ["r2", "r2"],
            "run": ["B · only-tdr", "B · only-tdr"],
            "combo_id": ["default", "default"],
            "time_ns": [0.0, 0.1],
            "tdrz_port_1_ohm": [50.0, 53.0],
        })
        colours = plotting.run_colours(["A · no-tdr", "B · only-tdr"], dark=False)
        html = tdr.tdr_html(df, run_colours=colours, note="No TDR data yet for A <no-tdr>.")

        self.assertIn(colours["B · only-tdr"], html)
        self.assertNotIn(colours["A · no-tdr"], html)
        self.assertIn("No TDR data yet for A &lt;no-tdr&gt;.", html)

    def test_six_port_multi_run_renders_multi_row_subplot_grid(self):
        data = {
            "run_id": ["r1", "r1"],
            "run": ["A · sixport", "A · sixport"],
            "combo_id": ["default", "default"],
            "time_ns": [0.0, 0.1],
        }
        for i in range(1, 7):
            data[f"tdrz_port_{i}_ohm"] = [50.0, 50.0 + i]
        html = tdr.tdr_html(pd.DataFrame(data), port="all", plotlyjs_src="/plotly.js")
        self.assertIn('"xaxis6"', html)
        self.assertEqual(html.count("50 \\u03a9"), 6)


if __name__ == "__main__":
    unittest.main()

"""Tests for AEDT-queued TDR generation and the web UI TDR endpoints.

Run: python -m unittest tests/test_tdr_webapp.py
"""
import logging
import os
import shutil
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

import pandas as pd

from microwave_package import paths, pipeline, webapp
from microwave_package.design.sweep import SweepParameter
from microwave_package.hfss import aedt_session, model_builder
from microwave_package.hfss.driven import tdr
from microwave_package.hfss.launch import LAUNCH_STUDY
from microwave_package.workflow import tdr_queue
from microwave_package.workflow.run_manager import Run


def _make_driven_run(solution_type="DrivenModal", combo_post_done=True, with_aedt=True, with_tdr=False):
    settings = {**pipeline.DEFAULT_ANALYSIS_SETTINGS, "solution_type": solution_type}
    run = Run.create([SweepParameter(name="pedestal_depth", values=[0.0, 0.5])], settings, {})
    for cid in list(run.state["combos"]):
        cdir = run.combo_dir(cid)
        if combo_post_done:
            run.update_combo(cid, queue_status="done", post_status="done", analysis_dir=cdir)
        if with_aedt:
            with open(os.path.join(cdir, f"{run.run_id}__{cid}.aedt"), "w", encoding="utf-8") as handle:
                handle.write("$begin 'HFSSModel'\n\tName='HFSSDesign1'\n$end 'HFSSModel'\n")
        if with_tdr:
            pd.DataFrame({
                "time_ns": [0.0, 0.1, 0.2],
                "tdrz_port_1_ohm": [50.0, 54.0, 50.0],
                "tdrz_port_2_ohm": [50.0, 48.0, 50.0],
            }).to_csv(os.path.join(cdir, tdr.TDR_CSV_FILENAME), index=False)
    run.state["stage"] = "complete"
    run.save()
    return Run.load(run.run_id)


class TestTdrQueue(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        saved_runs = paths.RUNS_ROOT
        paths.RUNS_ROOT = tempfile.mkdtemp(prefix="runs_tdr_")
        self.addCleanup(setattr, paths, "RUNS_ROOT", saved_runs)
        self.addCleanup(shutil.rmtree, paths.RUNS_ROOT, ignore_errors=True)

        lock_dir = tempfile.mkdtemp(prefix="aedt_lock_")
        self.addCleanup(shutil.rmtree, lock_dir, ignore_errors=True)
        patcher = mock.patch.dict(
            os.environ,
            {model_builder.AEDT_LOCK_ENV: os.path.join(lock_dir, "aedt_session.lock")},
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_fifo_ordering_and_non_overlapping_execution(self):
        run_a = _make_driven_run()
        run_b = _make_driven_run()
        order = []
        active = 0
        overlap = False
        gate = threading.Event()

        def fake_extract(project_file, out_dir, _settings, _solution_type, _log):
            nonlocal active, overlap
            if order == []:
                gate.wait(timeout=2.0)
            active += 1
            if active > 1:
                overlap = True
            order.append(os.path.basename(project_file))
            pd.DataFrame({"time_ns": [0.0, 0.1], "tdrz_port_1_ohm": [50.0, 52.0]}).to_csv(
                os.path.join(out_dir, tdr.TDR_CSV_FILENAME), index=False
            )
            time.sleep(0.02)
            active -= 1

        q = tdr_queue.TdrQueue(extractor=fake_extract)
        accepted_a, job_a = q.enqueue(run_a.run_id)
        accepted_a_dup, _ = q.enqueue(run_a.run_id)
        accepted_b, _ = q.enqueue(run_b.run_id)
        self.assertTrue(accepted_a)
        self.assertFalse(accepted_a_dup)
        self.assertTrue(accepted_b)
        self.assertEqual(job_a["state"], "queued")
        gate.set()

        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            ja = q.get(run_a.run_id)
            jb = q.get(run_b.run_id)
            if ja and jb and ja["state"] == "done" and jb["state"] == "done":
                break
            time.sleep(0.02)

        self.assertFalse(overlap)
        self.assertEqual(q.get(run_a.run_id)["state"], "done")
        self.assertEqual(q.get(run_b.run_id)["state"], "done")
        self.assertTrue(order[0].startswith(run_a.run_id))
        self.assertTrue(order[-1].startswith(run_b.run_id))

    def test_extract_combo_tdr_uses_lock_and_closes_without_saving(self):
        run = _make_driven_run()
        cid = next(iter(run.state["combos"]))
        project_file, out_dir = tdr_queue.combo_project_and_dir(run, cid)

        fake_hfss = mock.MagicMock()
        with mock.patch("ansys.aedt.core.Hfss", return_value=fake_hfss) as hfss_cls, \
                mock.patch.object(tdr, "extract_and_save_tdr", side_effect=RuntimeError("boom")), \
                mock.patch.object(model_builder, "close_project_safely") as close_mock, \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch.object(aedt_session, "aedt_session_state",
                                  return_value=aedt_session.AedtSessionState()):
            with self.assertRaises(RuntimeError):
                tdr_queue.extract_combo_tdr(
                    project_file, out_dir, run.analysis_settings, "DrivenModal", log=lambda _m: None
                )

        hfss_cls.assert_called_once()
        kwargs = hfss_cls.call_args.kwargs
        self.assertEqual(kwargs["project"], project_file)
        self.assertEqual(kwargs["design"], "HFSSDesign1")
        self.assertFalse(kwargs["new_desktop"])
        self.assertTrue(kwargs["non_graphical"])
        self.assertFalse(kwargs["close_on_exit"])
        self.assertTrue(kwargs["remove_lock"])
        close_mock.assert_called_once()
        self.assertIs(close_mock.call_args.args[0], fake_hfss)
        self.assertFalse(close_mock.call_args.kwargs["save"])

    def test_can_generate_tdr_accepts_driven_and_launch_and_rejects_eigenmode(self):
        driven = _make_driven_run("DrivenModal")
        launch = _make_driven_run(LAUNCH_STUDY)
        eigen = _make_driven_run("Eigenmode")
        unsolved = _make_driven_run("DrivenModal", combo_post_done=False)

        self.assertEqual(tdr_queue.can_generate_tdr(driven)[0], True)
        self.assertEqual(tdr_queue.can_generate_tdr(launch)[0], True)
        self.assertEqual(tdr_queue.can_generate_tdr(eigen)[0], False)
        self.assertEqual(tdr_queue.can_generate_tdr(unsolved)[0], False)


class TestTdrWebappRoutes(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        saved_runs = paths.RUNS_ROOT
        paths.RUNS_ROOT = tempfile.mkdtemp(prefix="runs_web_tdr_")
        self.addCleanup(setattr, paths, "RUNS_ROOT", saved_runs)
        self.addCleanup(shutil.rmtree, paths.RUNS_ROOT, ignore_errors=True)
        self.client = webapp.app.test_client()

    def test_yellow_generate_button_shown_only_when_tdr_missing(self):
        run = _make_driven_run("DrivenModal", with_tdr=False)
        with mock.patch.object(webapp, "tdr_queue", wraps=tdr_queue):
            page = self.client.get(f"/runs/{run.run_id}").get_data(as_text=True)
        self.assertIn('class="tdr-generate"', page)
        self.assertIn("Generate TDR", page)
        self.assertNotIn('id="tdr-frame"', page)
        self.assertIn('id="plot-frame"', page)

        eigen = _make_driven_run("Eigenmode", with_tdr=False)
        eigen_page = self.client.get(f"/runs/{eigen.run_id}").get_data(as_text=True)
        self.assertNotIn('id="tdr-generate-btn"', eigen_page)

    def test_tdr_integrated_into_main_plot_and_routes_when_tdr_exists(self):
        run = _make_driven_run("DrivenModal", with_tdr=True)
        page = self.client.get(f"/runs/{run.run_id}").get_data(as_text=True)
        self.assertNotIn('id="tdr-generate-btn"', page)
        self.assertNotIn('<h2 id="tdr">TDR</h2>', page)
        self.assertNotIn('id="tdr-frame"', page)
        self.assertIn('id="plot-frame"', page)
        self.assertIn(f"/runs/{run.run_id}/tdr.csv", page)
        self.assertIn('data-plot-for="tdr"', page)

        plot_resp = self.client.get(f"/runs/{run.run_id}/tdr/plot?theme=dark&port=port_1")
        self.assertEqual(plot_resp.status_code, 200)
        plot_html = plot_resp.get_data(as_text=True)
        self.assertIn("color-scheme:dark", plot_html)
        self.assertIn('"paper_bgcolor":"rgb(17,17,17)"', plot_html)
        self.assertIn("50 \\u03a9", plot_html)
        self.assertIn("port_1", plot_html)
        self.assertNotIn("port_2", plot_html)

        via_main_plot = self.client.get(f"/runs/{run.run_id}/plot?view=tdr&port=port_1")
        self.assertEqual(via_main_plot.status_code, 200)
        self.assertIn("port_1", via_main_plot.get_data(as_text=True))

        csv_resp = self.client.get(f"/runs/{run.run_id}/tdr.csv")
        self.assertEqual(csv_resp.status_code, 200)
        csv_text = csv_resp.get_data(as_text=True)
        self.assertIn("combo_id,time_ns,tdrz_port_1_ohm,tdrz_port_2_ohm", csv_text)

    def test_driven_run_defaults_to_freq_s21_combo_and_bullet_plot_selector(self):
        import re

        run = _make_driven_run("DrivenModal", with_tdr=True)
        os.makedirs(run.plots_dir, exist_ok=True)
        rows = []
        for cid in run.state["combos"]:
            for f in (1.0, 2.0, 3.0):
                rows.append({
                    "freq_ghz": f,
                    "s11_db": -15.0,
                    "s11_deg": 0.0,
                    "s21_db": -0.5,
                    "s21_deg": -20.0,
                    "s22_db": -16.0,
                    "s22_deg": 5.0,
                    "combo_id": cid,
                    "pedestal_depth": 0.0 if "0" in cid else 0.5,
                    "solution_type": "DrivenModal",
                })
        pd.DataFrame(rows).to_csv(os.path.join(run.plots_dir, "all_results.csv"), index=False)
        with open(os.path.join(run.plots_dir, "modes_scatter_plot.html"), "w", encoding="utf-8") as handle:
            handle.write("<html></html>")

        page = self.client.get(f"/runs/{run.run_id}").get_data(as_text=True)

        # Bullet select (radio group) placed just above parameter options.
        self.assertIn('id="plot-kind-picker"', page)
        self.assertLess(page.index('id="plot-kind-picker"'), page.index('id="plot-options"'))
        self.assertRegex(page, r'<input type="radio" name="plot-kind" value="cartesian"[^>]*checked')
        self.assertIn('<input type="radio" name="plot-kind" value="smith"', page)
        self.assertIn('<input type="radio" name="plot-kind" value="tdr"', page)

        # Default X=freq_ghz, Y=sparam_connected_db, Color=combo_id (multi-combo), with autocomplete=off.
        x_block = re.search(r'<select id="axis-x"[^>]*>.*?</select>', page, re.S).group(0)
        y_block = re.search(r'<select id="axis-y"[^>]*>.*?</select>', page, re.S).group(0)
        c_block = re.search(r'<select id="axis-color"[^>]*>.*?</select>', page, re.S).group(0)
        self.assertIn('autocomplete="off"', x_block)
        self.assertIn('autocomplete="off"', y_block)
        self.assertIn('autocomplete="off"', c_block)
        self.assertIn('<option value="freq_ghz" selected>', x_block)
        self.assertIn('<option value="sparam_connected_db" selected>', y_block)
        self.assertIn('<option value="combo_id" selected>', c_block)

        # Relevant options visibility: Cartesian active; Smith & TDR option groups hidden initially.
        self.assertRegex(page, r'<span class="plot-opt-group" data-plot-for="cartesian"\s*>')
        self.assertRegex(page, r'<span class="plot-opt-group" data-plot-for="smith"[^>]*hidden')
        self.assertRegex(page, r'<span class="plot-opt-group" data-plot-for="tdr"[^>]*hidden')
        self.assertIn('id="smith-port"', page)
        self.assertIn('<option value="all" selected>All ports</option>', page)

        # Direct /plot with no query args also defaults to freq_ghz, sparam_connected_db, combo_id.
        plot_html = self.client.get(f"/runs/{run.run_id}/plot").get_data(as_text=True)
        self.assertIn("All connected pairs (dB)", plot_html)
        self.assertIn("Frequency (GHz)", plot_html)

    def test_compare_page_uses_bullet_plot_selector_and_s21_default(self):
        import re

        run_a = _make_driven_run("DrivenModal", with_tdr=False)
        run_b = _make_driven_run("DrivenModal", with_tdr=False)
        for run in (run_a, run_b):
            os.makedirs(run.plots_dir, exist_ok=True)
            pd.DataFrame([
                {"freq_ghz": 1.0, "s11_db": -15.0, "s11_deg": 0.0, "s21_db": -0.4, "s21_deg": -10.0,
                 "s22_db": -14.0, "s22_deg": 0.0, "combo_id": "c1", "pedestal_depth": 0.0,
                 "solution_type": "DrivenModal"},
                {"freq_ghz": 2.0, "s11_db": -12.0, "s11_deg": 10.0, "s21_db": -0.8, "s21_deg": -20.0,
                 "s22_db": -11.0, "s22_deg": 5.0, "combo_id": "c1", "pedestal_depth": 0.0,
                 "solution_type": "DrivenModal"},
            ]).to_csv(os.path.join(run.plots_dir, "all_results.csv"), index=False)

        page = self.client.get(f"/compare?runs={run_a.run_id},{run_b.run_id}").get_data(as_text=True)
        self.assertIn('id="plot-kind-picker"', page)
        self.assertLess(page.index('id="plot-kind-picker"'), page.index('id="plot-options"'))
        self.assertIn('<input type="radio" name="plot-kind" value="cartesian"', page)
        self.assertIn('<input type="radio" name="plot-kind" value="smith"', page)
        self.assertIn('id="smith-port"', page)
        x_block = re.search(r'<select id="axis-x"[^>]*>.*?</select>', page, re.S).group(0)
        y_block = re.search(r'<select id="axis-y"[^>]*>.*?</select>', page, re.S).group(0)
        self.assertIn('<option value="freq_ghz" selected>', x_block)
        self.assertIn('<option value="sparam_connected_db" selected>', y_block)
        self.assertRegex(page, r'<span class="plot-opt-group" data-plot-for="smith"[^>]*hidden')

    def test_generate_tdr_post_and_status_json(self):
        run = _make_driven_run("DrivenModal", with_tdr=False)
        fake_queue = tdr_queue.TdrQueue(extractor=lambda *_args: None)
        with mock.patch.object(webapp, "tdr_queue", new=types.SimpleNamespace(
            QUEUE=fake_queue,
            can_generate_tdr=tdr_queue.can_generate_tdr,
        )):
            with mock.patch.object(fake_queue, "enqueue", return_value=(True, {
                "run_id": run.run_id, "state": "queued", "message": "Queued for AEDT", "error": None
            })) as enq:
                resp = self.client.post(
                    f"/runs/{run.run_id}/tdr/generate",
                    headers={"Accept": "application/json"},
                )
            self.assertEqual(resp.status_code, 202)
            payload = resp.get_json()
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["job"]["state"], "queued")
            enq.assert_called_once_with(run.run_id)

            status_resp = self.client.get(f"/runs/{run.run_id}/status.json")
            self.assertEqual(status_resp.status_code, 200)
            status_data = status_resp.get_json()
            self.assertFalse(status_data["tdr_ready"])
            self.assertIn("tdr_job", status_data)

    def test_generate_tdr_refuses_when_pipeline_is_running_or_missing_tdr_csv(self):
        run = _make_driven_run("DrivenModal", with_tdr=False)
        with mock.patch.object(webapp, "_is_running", return_value=True):
            resp = self.client.post(
                f"/runs/{run.run_id}/tdr/generate",
                headers={"Accept": "application/json"},
            )
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(self.client.get(f"/runs/{run.run_id}/tdr.csv").status_code, 404)


def _make_compare_driven_run(
    run_id,
    *,
    label="",
    with_results=True,
    with_tdr=False,
    tdr_ports=("port_1", "port_2"),
    combos=(("default", {}),),
    sweep=(),
    port_impedance_ohm=50.0,
):
    settings = {
        **pipeline.DEFAULT_ANALYSIS_SETTINGS,
        "solution_type": "DrivenModal",
        "port_impedance_ohm": port_impedance_ohm,
    }
    run = Run(run_id)
    run.config = {
        "sweep_params": [{"name": n, "values": list(vs)} for n, vs in sweep],
        "parameter_defaults": {},
        "analysis_settings": settings,
        "created_at": "2026-12-14T10:00:00",
        "label": label,
    }
    run.state = {
        "stage": "complete",
        "combos": {
            cid: {"params": dict(params), "queue_status": "done", "post_status": "done"}
            for cid, params in combos
        },
    }
    run.save()

    if with_results:
        os.makedirs(run.plots_dir, exist_ok=True)
        rows = []
        for cid, params in combos:
            for f in (1.0, 2.0):
                rows.append({
                    "freq_ghz": f,
                    "s11_db": -15.0,
                    "s11_deg": 0.0,
                    "s21_db": -0.4,
                    "s21_deg": -10.0,
                    "s22_db": -14.0,
                    "s22_deg": 0.0,
                    "combo_id": cid,
                    "solution_type": "DrivenModal",
                    **params,
                })
        pd.DataFrame(rows).to_csv(os.path.join(run.plots_dir, "all_results.csv"), index=False)

    if with_tdr:
        for idx, (cid, _params) in enumerate(combos):
            cdir = run.combo_dir(cid)
            run.update_combo(cid, analysis_dir=cdir)
            table = {"time_ns": [0.0, 0.1, 0.2]}
            for p_idx, pname in enumerate(tdr_ports, start=1):
                table[tdr.tdr_column(pname)] = [50.0, 50.0 + p_idx + idx, 50.0]
            pd.DataFrame(table).to_csv(os.path.join(cdir, tdr.TDR_CSV_FILENAME), index=False)
        run.save()

    return Run.load(run_id)


class TestCompareTdrWebapp(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        saved_runs = paths.RUNS_ROOT
        paths.RUNS_ROOT = tempfile.mkdtemp(prefix="runs_cmp_tdr_")
        self.addCleanup(setattr, paths, "RUNS_ROOT", saved_runs)
        self.addCleanup(shutil.rmtree, paths.RUNS_ROOT, ignore_errors=True)

        saved_cmp = paths.SAVED_COMPARES_DIR
        paths.SAVED_COMPARES_DIR = tempfile.mkdtemp(prefix="saved_cmp_tdr_")
        self.addCleanup(setattr, paths, "SAVED_COMPARES_DIR", saved_cmp)
        self.addCleanup(shutil.rmtree, paths.SAVED_COMPARES_DIR, ignore_errors=True)

        self.client = webapp.app.test_client()

    def test_compare_hides_tdr_option_when_no_run_has_tdr(self):
        _make_compare_driven_run("run_20261214_000001", label="alpha", with_tdr=False)
        _make_compare_driven_run("run_20261214_000002", label="beta", with_tdr=False)

        page = self.client.get("/compare?runs=run_20261214_000001,run_20261214_000002").get_data(as_text=True)
        self.assertIn('<input type="radio" name="plot-kind" value="cartesian"', page)
        self.assertIn('<input type="radio" name="plot-kind" value="smith"', page)
        self.assertNotIn('<input type="radio" name="plot-kind" value="tdr"', page)
        self.assertNotIn('id="tdr-port"', page)

    def test_compare_shows_tdr_option_and_url_params_select_tdr_and_port(self):
        import re

        _make_compare_driven_run("run_20261214_000001", label="alpha", with_tdr=False)
        _make_compare_driven_run("run_20261214_000002", label="beta", with_tdr=True)

        # Default opening: Cartesian selected, TDR radio offered, TDR controls hidden.
        page = self.client.get("/compare?runs=run_20261214_000001,run_20261214_000002").get_data(as_text=True)
        self.assertRegex(page, r'<input type="radio" name="plot-kind" value="cartesian"[^>]*checked')
        self.assertIn('<input type="radio" name="plot-kind" value="tdr"', page)
        self.assertRegex(page, r'<span class="plot-opt-group" data-plot-for="tdr"[^>]*hidden')
        self.assertIn('id="tdr-port"', page)
        tdr_select = re.search(r'<select id="tdr-port"[^>]*>.*?</select>', page, re.S).group(0)
        self.assertIn('<option value="all" selected>All ports</option>', tdr_select)
        self.assertIn('<option value="port_1" >port_1</option>', tdr_select)
        self.assertIn('<option value="port_2" >port_2</option>', tdr_select)

        # Direct URL with view=tdr&tdr_port=port_2 selects TDR radio, reveals TDR controls, hides Cartesian/Smith.
        tdr_page = self.client.get(
            "/compare?runs=run_20261214_000001,run_20261214_000002&view=tdr&tdr_port=port_2"
        ).get_data(as_text=True)
        self.assertRegex(tdr_page, r'<input type="radio" name="plot-kind" value="tdr"[^>]*checked')
        self.assertRegex(tdr_page, r'<span class="plot-opt-group" data-plot-for="cartesian"[^>]*hidden')
        self.assertRegex(tdr_page, r'<span class="plot-opt-group" data-plot-for="smith"[^>]*hidden')
        self.assertRegex(tdr_page, r'<span class="plot-opt-group" data-plot-for="tdr"\s*>')
        tdr_select_2 = re.search(r'<select id="tdr-port"[^>]*>.*?</select>', tdr_page, re.S).group(0)
        self.assertIn('<option value="port_2" selected>port_2</option>', tdr_select_2)

    def test_compare_plot_view_tdr_traces_colours_missing_note_aliases_and_ports(self):
        from microwave_package.workflow import plotting

        _make_compare_driven_run("run_20261214_000001", label="no tdr", with_tdr=False)
        _make_compare_driven_run("run_20261214_000002", label="has both", with_tdr=True, tdr_ports=("port_1", "port_2"))
        _make_compare_driven_run("run_20261214_000003", label="one port", with_tdr=True, tdr_ports=("port_1",))

        runs_q = "runs=run_20261214_000001,run_20261214_000002,run_20261214_000003"
        resp = self.client.get(f"/compare/plot?{runs_q}&view=tdr&n_run_20261214_000002=CustomB")
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)

        # Both ports rendered side-by-side with 50 ohm lines.
        self.assertIn('"xaxis2"', html)
        self.assertEqual(html.count("50 \\u03a9"), 2)

        # Custom alias for run B and original label for run C; slot colours match RUN_COLOURS[1] and [2].
        self.assertIn("B \\u00b7 CustomB", html)
        self.assertIn("C \\u00b7 one port", html)
        self.assertIn(plotting.RUN_COLOURS["light"][1], html)
        self.assertIn(plotting.RUN_COLOURS["light"][2], html)
        self.assertNotIn(plotting.RUN_COLOURS["light"][0], html)

        # Missing-TDR note lists run A.
        self.assertIn("No TDR data yet for A · no tdr.", html)

        # Single-port request (port_2): single panel, notes both missing-TDR run A and missing-port run C.
        resp_p2 = self.client.get(f"/compare/plot?{runs_q}&view=tdr&tdr_port=port_2&theme=dark")
        self.assertEqual(resp_p2.status_code, 200)
        html_p2 = resp_p2.get_data(as_text=True)
        self.assertNotIn('"xaxis2"', html_p2)
        self.assertIn("color-scheme:dark", html_p2)
        self.assertIn(plotting.RUN_COLOURS["dark"][1], html_p2)
        self.assertIn("No TDR data yet for A · no tdr.", html_p2)
        self.assertIn("No port_2 TDR data for C · one port.", html_p2)

    def test_compare_plot_view_tdr_filters_multi_combo_sweep_and_handles_tdr_only_runs(self):
        _make_compare_driven_run(
            "run_20261214_000010",
            label="swept",
            with_results=False,
            with_tdr=True,
            sweep=[("pedestal_depth", [0.0, 0.5])],
            combos=(("d0", {"pedestal_depth": 0.0}), ("d05", {"pedestal_depth": 0.5})),
        )
        # Even without all_results.csv, /compare offers TDR and /compare/plot?view=tdr renders.
        page = self.client.get("/compare?runs=run_20261214_000010").get_data(as_text=True)
        self.assertIn('id="plot-frame"', page)
        self.assertIn('id="tdr-port"', page)

        all_html = self.client.get("/compare/plot?runs=run_20261214_000010&view=tdr").get_data(as_text=True)
        self.assertIn("A \\u00b7 swept \\u00b7 d0", all_html)
        self.assertIn("A \\u00b7 swept \\u00b7 d05", all_html)

        filtered = self.client.get(
            "/compare/plot?runs=run_20261214_000010&view=tdr&f_pedestal_depth=0.5"
        ).get_data(as_text=True)
        self.assertNotIn("A \\u00b7 swept \\u00b7 d0\"", filtered)
        self.assertIn("A \\u00b7 swept", filtered)

    def test_saved_comparison_persists_tdr_view_and_port(self):
        import re

        _make_compare_driven_run("run_20261214_000020", label="first", with_tdr=True)
        _make_compare_driven_run("run_20261214_000021", label="second", with_tdr=True)

        reply = self.client.post("/compare/saved", json={
            "name": "tdr check",
            "runs": ["run_20261214_000020", "run_20261214_000021"],
            "names": {"run_20261214_000020": "Ref"},
            "options": {"kind": "tdr", "tdr_port": "port_1"},
        })
        self.assertEqual(reply.status_code, 200)
        saved = reply.get_json()
        self.assertEqual(saved["options"]["kind"], "tdr")
        self.assertEqual(saved["options"]["tdr_port"], "port_1")

        page = self.client.get(f"/compare?saved={saved['id']}").get_data(as_text=True)
        self.assertRegex(page, r'<input type="radio" name="plot-kind" value="tdr"[^>]*checked')
        self.assertRegex(page, r'<span class="plot-opt-group" data-plot-for="cartesian"[^>]*hidden')
        self.assertRegex(page, r'<span class="plot-opt-group" data-plot-for="tdr"\s*>')
        tdr_select = re.search(r'<select id="tdr-port"[^>]*>.*?</select>', page, re.S).group(0)
        self.assertIn('<option value="port_1" selected>port_1</option>', tdr_select)


if __name__ == "__main__":
    unittest.main()

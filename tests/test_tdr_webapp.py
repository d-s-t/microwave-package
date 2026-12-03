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
from microwave_package.hfss import model_builder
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
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"):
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

        eigen = _make_driven_run("Eigenmode", with_tdr=False)
        eigen_page = self.client.get(f"/runs/{eigen.run_id}").get_data(as_text=True)
        self.assertNotIn('id="tdr-generate-btn"', eigen_page)

    def test_tdr_section_and_routes_when_tdr_exists(self):
        run = _make_driven_run("DrivenModal", with_tdr=True)
        page = self.client.get(f"/runs/{run.run_id}").get_data(as_text=True)
        self.assertNotIn('id="tdr-generate-btn"', page)
        self.assertIn('<h2 id="tdr">TDR</h2>', page)
        self.assertIn('id="tdr-frame"', page)
        self.assertIn(f"/runs/{run.run_id}/tdr.csv", page)

        plot_resp = self.client.get(f"/runs/{run.run_id}/tdr/plot?theme=dark&port=port_1")
        self.assertEqual(plot_resp.status_code, 200)
        plot_html = plot_resp.get_data(as_text=True)
        self.assertIn("color-scheme:dark", plot_html)
        self.assertIn('"paper_bgcolor":"rgb(17,17,17)"', plot_html)
        self.assertIn("50 \\u03a9", plot_html)
        self.assertIn("port_1", plot_html)
        self.assertNotIn("port_2", plot_html)

        csv_resp = self.client.get(f"/runs/{run.run_id}/tdr.csv")
        self.assertEqual(csv_resp.status_code, 200)
        csv_text = csv_resp.get_data(as_text=True)
        self.assertIn("combo_id,time_ns,tdrz_port_1_ohm,tdrz_port_2_ohm", csv_text)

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


if __name__ == "__main__":
    unittest.main()

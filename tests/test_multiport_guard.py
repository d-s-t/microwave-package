"""Tests for the remote HFSS port-count safety guard and opt-in CAD+PCB-only mode.

Supported port counts (2, 6, 8) are allowed to run both on remote HFSS
(Eigenmode, DrivenModal, and paired runs) and in opt-in CAD+PCB-only mode
(`skip_hfss=True`). Unsupported port counts (e.g. 0, 1, 3, 4, 5, 7) and any
CAD+PCB-only run must NEVER reach remote HFSS (`queue_common.write_task_atomically`),
and `port_count == 2` default behavior stays 100% unchanged.

Run: python -m unittest tests.test_multiport_guard
"""
import logging
import os
import tempfile
import unittest
from unittest import mock

from ansys_analyze_common import queue_common

from microwave_package import paths, pipeline, webapp
from microwave_package.design import altium_generation, step_generation
from microwave_package.design.sweep import SweepParameter
from microwave_package.hfss import model_builder, registry
from microwave_package.hfss.driven import DRIVEN_MODAL
from microwave_package.hfss.eigenmode import EIGENMODE
from microwave_package.workflow import stages
from microwave_package.workflow.run_manager import Run


def _settings(**overrides):
    return {**pipeline.DEFAULT_ANALYSIS_SETTINGS, **overrides}


class _RunsRootCase(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        saved_runs = paths.RUNS_ROOT
        paths.RUNS_ROOT = tempfile.mkdtemp(prefix="runs_mp_")
        self.addCleanup(setattr, paths, "RUNS_ROOT", saved_runs)


class TestEigenmodeValidateGuard(unittest.TestCase):
    def test_supported_port_counts_and_empty_pass(self):
        eigen = registry.get(EIGENMODE)
        for ok in ([2], [2.0], [6], [8], [2, 6, 8], []):
            self.assertIsNone(eigen.validate(ok), f"expected pass for {ok}")

    def test_unsupported_port_counts_blocked_when_hfss_enabled(self):
        eigen = registry.get(EIGENMODE)
        for bad in ([0], [1], [3], [4], [5], [7], [2, 4], [6, 7]):
            complaint = eigen.validate(bad)
            self.assertIsNotNone(complaint, f"expected block for {bad}")
            self.assertIn("2 ports", complaint)
            for value in bad:
                if value not in (2, 6, 8):
                    self.assertIn(str(value), complaint)

    def test_any_port_count_allowed_when_skip_hfss_enabled(self):
        eigen = registry.get(EIGENMODE)
        self.assertIsNone(eigen.validate([4], skip_hfss=True))
        self.assertIsNone(eigen.validate([6], skip_hfss=True))
        self.assertIsNone(eigen.validate([8], skip_hfss=True))
        self.assertIsNone(eigen.validate([2, 6, 8], skip_hfss=True))


class TestQueueModelHardGuard(_RunsRootCase):
    def _make_queue(self):
        root = tempfile.mkdtemp(prefix="queue_mp_")
        queue = queue_common.QueuePaths(root=root)
        queue.ensure_exist()
        return queue

    def test_blocks_unsupported_port_counts_in_combo_params_for_eigenmode_and_driven(self):
        queue = self._make_queue()
        for solution_type in (EIGENMODE, DRIVEN_MODAL):
            for port_count in (0.0, 1.0, 3.0, 4.0, 5.0, 7.0):
                run = Run.create(
                    [SweepParameter(name="port_count", values=[port_count])],
                    _settings(solution_type=solution_type, run_both=False, skip_hfss=False),
                    {},
                )
                combo_id = next(iter(run.state["combos"]))
                with mock.patch.object(queue_common, "write_task_atomically") as write_task, \
                        mock.patch.object(queue_common, "copy_project_to_queue") as copy_proj:
                    with self.assertRaises(ValueError) as ctx:
                        model_builder.queue_model(
                            combo_id, {}, run, queue, {"vacuum": "vacuum"}, log=lambda _m: None,
                        )
                    self.assertIn("port_count", str(ctx.exception))
                    write_task.assert_not_called()
                    copy_proj.assert_not_called()
                self.assertIsNone(run.state["combos"][combo_id].get("handoff_status"))
                self.assertIsNone(run.state["combos"][combo_id].get("task_id"))

    def test_blocks_unsupported_port_counts_in_parameter_defaults(self):
        queue = self._make_queue()
        for port_count in (4.0, 7.0):
            run = Run.create(
                [SweepParameter(name="pedestal_depth", values=[0.0])],
                _settings(solution_type=EIGENMODE, run_both=False, skip_hfss=False),
                {"port_count": port_count},
            )
            combo_id = next(iter(run.state["combos"]))
            with mock.patch.object(queue_common, "write_task_atomically") as write_task:
                with self.assertRaises(ValueError):
                    model_builder.queue_model(
                        combo_id, {}, run, queue, {"vacuum": "vacuum"}, log=lambda _m: None,
                    )
                write_task.assert_not_called()

    def test_blocks_unsupported_port_count_in_on_disk_dimensions_txt(self):
        queue = self._make_queue()
        run = Run.create(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            _settings(solution_type=EIGENMODE, run_both=False, skip_hfss=False),
            {},
        )
        combo_id = next(iter(run.state["combos"]))
        dim_path = os.path.join(run.combo_dir(combo_id), "dimensions.txt")
        with open(dim_path, "w", encoding="utf-8") as handle:
            handle.write('"port_count" = 4\n')
        with mock.patch.object(queue_common, "write_task_atomically") as write_task:
            with self.assertRaises(ValueError) as ctx:
                model_builder.queue_model(
                    combo_id, {}, run, queue, {"vacuum": "vacuum"}, log=lambda _m: None,
                )
            self.assertIn("4", str(ctx.exception))
            write_task.assert_not_called()

    def test_blocks_skip_hfss_and_local_geometry_only_even_for_supported_ports(self):
        queue = self._make_queue()
        for port_count in (2.0, 6.0, 8.0):
            for flag in ("skip_hfss", "local_geometry_only"):
                run = Run.create(
                    [SweepParameter(name="pedestal_depth", values=[0.0])],
                    _settings(solution_type=EIGENMODE, run_both=False, **{flag: True}),
                    {"port_count": port_count},
                )
                combo_id = next(iter(run.state["combos"]))
                with mock.patch.object(queue_common, "write_task_atomically") as write_task:
                    with self.assertRaises(ValueError) as ctx:
                        model_builder.queue_model(
                            combo_id, {}, run, queue, {"vacuum": "vacuum"}, log=lambda _m: None,
                        )
                    self.assertIn("CAD+PCB-only", str(ctx.exception))
                    write_task.assert_not_called()

    def test_supported_port_counts_2_6_8_queue_normally(self):
        queue = self._make_queue()
        for port_count in (2.0, 6.0, 8.0):
            run = Run.create(
                [SweepParameter(name="pedestal_depth", values=[0.0])],
                _settings(solution_type=DRIVEN_MODAL, run_both=False, skip_hfss=False),
                {"port_count": port_count},
            )
            combo_id = next(iter(run.state["combos"]))
            proj = model_builder.project_file_for(run, combo_id)
            os.makedirs(os.path.dirname(proj), exist_ok=True)
            with open(proj, "w", encoding="utf-8") as handle:
                handle.write("$begin 'HFSSModel'\n\tName='HFSSDesign1'\n$end 'HFSSModel'\n")
            with mock.patch.object(queue_common, "copy_project_to_queue", return_value="projects/t1/p.aedt"), \
                    mock.patch.object(queue_common, "write_task_atomically", return_value="pending/t1.task.json") as write_task, \
                    mock.patch.object(queue_common, "write_local_marker"):
                model_builder.queue_model(
                    combo_id, {}, run, queue, {"vacuum": "vacuum"}, log=lambda _m: None,
                )
                write_task.assert_called_once()
            self.assertEqual(run.state["combos"][combo_id]["handoff_status"], "done")
            self.assertEqual(run.state["combos"][combo_id]["queue_status"], "pending")


class TestCreateRunOptInAndGuard(_RunsRootCase):
    def test_port_count_6_and_8_allow_hfss_by_default_and_respect_opt_in_skip_hfss(self):
        for port_count in (6.0, 8.0):
            hfss_run = pipeline.create_run(
                [SweepParameter(name="pedestal_depth", values=[0.0])],
                _settings(solution_type=DRIVEN_MODAL, run_both=True, skip_hfss=False),
                {"port_count": port_count},
            )
            self.assertFalse(pipeline.is_cad_pcb_only(hfss_run.analysis_settings))
            self.assertFalse(hfss_run.analysis_settings["skip_hfss"])
            self.assertTrue(hfss_run.analysis_settings["run_both"])
            self.assertIn("eigen_run_id", hfss_run.config)

            cad_run = pipeline.create_run(
                [SweepParameter(name="pedestal_depth", values=[0.0])],
                _settings(solution_type=EIGENMODE, run_both=True, skip_hfss=True),
                {"port_count": port_count},
            )
            self.assertTrue(pipeline.is_cad_pcb_only(cad_run.analysis_settings))
            self.assertTrue(cad_run.analysis_settings["skip_hfss"])
            self.assertFalse(cad_run.analysis_settings["run_both"])
            self.assertNotIn("eigen_run_id", cad_run.config)
            notes = " ".join(cad_run.config.get("notes") or [])
            self.assertIn("CAD+PCB-only", notes)

    def test_swept_supported_multiport_allows_hfss_by_default(self):
        run = pipeline.create_run(
            [SweepParameter(name="port_count", values=[2.0, 6.0, 8.0])],
            _settings(solution_type=EIGENMODE, run_both=False, skip_hfss=False),
            {},
        )
        self.assertFalse(run.analysis_settings["skip_hfss"])
        self.assertEqual(len(run.state["combos"]), 3)

    def test_unsupported_port_counts_blocked_for_eigenmode_and_driven_when_hfss_enabled(self):
        for bad in (1.0, 4.0, 7.0):
            for sol in (EIGENMODE, DRIVEN_MODAL):
                before = set(os.listdir(paths.RUNS_ROOT))
                with self.assertRaisesRegex(ValueError, "2 ports"):
                    pipeline.create_run(
                        [SweepParameter(name="port_count", values=[bad])],
                        _settings(solution_type=sol, run_both=False, skip_hfss=False),
                        {},
                    )
                self.assertEqual(set(os.listdir(paths.RUNS_ROOT)), before)

    def test_port_count_two_default_behavior_unchanged(self):
        run = pipeline.create_run(
            [SweepParameter(name="pedestal_depth", values=[0.0, 1.0])],
            _settings(),
            {},
        )
        self.assertFalse(pipeline.is_cad_pcb_only(run.analysis_settings))
        self.assertFalse(run.analysis_settings["skip_hfss"])
        self.assertFalse(run.analysis_settings["run_both"])
        self.assertEqual(registry.solution_type_of(run.analysis_settings), DRIVEN_MODAL)
        self.assertNotIn("eigen_run_id", run.config)

        paired = pipeline.create_run(
            [SweepParameter(name="pedestal_depth", values=[0.0, 1.0])],
            _settings(run_both=True),
            {},
        )
        self.assertIn("eigen_run_id", paired.config)

    def test_port_count_two_explicit_skip_hfss_creates_single_run(self):
        run = pipeline.create_run(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            _settings(run_both=True, skip_hfss=True),
            {},
        )
        self.assertTrue(run.analysis_settings["skip_hfss"])
        self.assertFalse(run.analysis_settings["run_both"])
        self.assertNotIn("eigen_run_id", run.config)

    def test_cli_flags_set_skip_hfss(self):
        for flag in ("--skip-hfss", "--cad-pcb-only"):
            with mock.patch("sys.argv", ["pipeline", flag]):
                args = pipeline.parse_args()
            self.assertTrue(pipeline.build_analysis_settings(args)["skip_hfss"])
        with mock.patch("sys.argv", ["pipeline"]):
            args = pipeline.parse_args()
        self.assertFalse(pipeline.build_analysis_settings(args)["skip_hfss"])


class TestPipelineExecutionAndGuards(_RunsRootCase):
    def _fake_sw_session(self, built_combos):
        class FakeSession:
            @classmethod
            def open(cls, equations_path, part_paths, log=None):
                return cls()

            def build(self, combo_id, content, combo_dir, log=None):
                built_combos.append(combo_id)
                os.makedirs(combo_dir, exist_ok=True)
                with open(os.path.join(combo_dir, "dimensions.txt"), "w", encoding="utf-8") as h:
                    h.write(content)
                box = os.path.join(combo_dir, f"{combo_id}_box.STEP")
                lid = os.path.join(combo_dir, f"{combo_id}_lid_inside.STEP")
                for path in (box, lid):
                    with open(path, "w", encoding="utf-8") as h:
                        h.write("ISO-10303-21;")
                return {"box": box, "lid_inside": lid}, None

            def close(self, log=None):
                pass

        return FakeSession

    def test_multiport_6_and_8_run_cleanly_in_cad_pcb_only_mode_without_hfss(self):
        for port_count in (6.0, 8.0):
            run = pipeline.create_run(
                [SweepParameter(name="pedestal_depth", values=[0.0])],
                _settings(solution_type=EIGENMODE, run_both=True, skip_hfss=True),
                {"port_count": port_count},
            )
            combo_id = next(iter(run.state["combos"]))
            sw_built = []
            altium_built = []

            def fake_altium(combo_dir, values, materials=None, log=None):
                altium_built.append((combo_id, values.get("port_count")))
                os.makedirs(combo_dir, exist_ok=True)
                with open(os.path.join(combo_dir, "copper.txt"), "w", encoding="utf-8") as h:
                    h.write("# stub copper\n")
                with open(os.path.join(combo_dir, "package.PcbDoc"), "w", encoding="utf-8") as h:
                    h.write("PCB")
                return True, None

            with mock.patch.object(step_generation, "Session", self._fake_sw_session(sw_built)), \
                    mock.patch.object(step_generation, "write_common_dimensions"), \
                    mock.patch.object(altium_generation, "generate_for_combo", side_effect=fake_altium), \
                    mock.patch.object(model_builder, "build_model") as build_model, \
                    mock.patch.object(model_builder, "queue_model") as queue_model, \
                    mock.patch.object(queue_common, "write_task_atomically") as write_task, \
                    mock.patch.object(pipeline, "_QueueProbe") as queue_probe, \
                    mock.patch.object(pipeline, "monitor_run") as monitor_run:
                logs = []
                pipeline.run_pipeline(run, queue=None, log=logs.append)

            self.assertEqual(run.state["stage"], "complete")
            combo = run.state["combos"][combo_id]
            self.assertEqual(combo["step_status"], "done")
            self.assertEqual(combo["altium_status"], "done")
            self.assertIsNone(combo.get("model_status"))
            self.assertIsNone(combo.get("task_id"))
            self.assertEqual(sw_built, [combo_id])
            self.assertEqual(altium_built, [(combo_id, port_count)])
            build_model.assert_not_called()
            queue_model.assert_not_called()
            write_task.assert_not_called()
            queue_probe.assert_not_called()
            monitor_run.assert_not_called()
            self.assertTrue(any("CAD+PCB-only mode" in line for line in logs))

    def test_bypassed_unsupported_port_count_run_is_hard_blocked_in_run_stages(self):
        """Even if a Run with an unsupported port_count (e.g. 4 or 7) and skip_hfss=False
        is created directly via Run.create (bypassing create_run), _run_stages must raise
        BEFORE probing the queue, running AEDT, or calling write_task_atomically."""
        queue = queue_common.QueuePaths(root=tempfile.mkdtemp(prefix="queue_block_"))
        for port_count in (4.0, 7.0):
            run = Run.create(
                [SweepParameter(name="port_count", values=[port_count])],
                _settings(solution_type=EIGENMODE, run_both=False, skip_hfss=False),
                {},
            )
            with mock.patch.object(pipeline, "_QueueProbe") as queue_probe, \
                    mock.patch.object(stages, "run_local_stages") as run_local, \
                    mock.patch.object(queue_common, "write_task_atomically") as write_task:
                with self.assertRaises(ValueError) as ctx:
                    pipeline._run_stages(run, queue, log=lambda _m: None)
                self.assertIn("port_count", str(ctx.exception))
                queue_probe.assert_not_called()
                run_local.assert_not_called()
                write_task.assert_not_called()

    def test_handoff_guard_blocks_if_dimensions_turn_unsupported_mid_run(self):
        """If a combo's dimensions.txt ends up with an unsupported port_count (e.g. 4)
        after local stages, pipeline.handoff must refuse before touching the remote queue."""
        queue = queue_common.QueuePaths(root=tempfile.mkdtemp(prefix="queue_handoff_"))
        run = Run.create(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            _settings(solution_type=EIGENMODE, run_both=False, skip_hfss=False),
            {"port_count": 2.0},
        )
        combo_id = next(iter(run.state["combos"]))

        def tamper_and_handoff(r, *, handoff, **_kwargs):
            with open(os.path.join(r.combo_dir(combo_id), "dimensions.txt"), "w", encoding="utf-8") as h:
                h.write('"port_count" = 4\n')
            handoff(combo_id, {"vacuum": "vacuum"})

        with mock.patch.object(stages, "run_local_stages", side_effect=tamper_and_handoff), \
                mock.patch.object(pipeline, "monitor_run"), \
                mock.patch.object(queue_common, "write_task_atomically") as write_task:
            with self.assertRaises(ValueError) as ctx:
                pipeline._run_stages(run, queue, log=lambda _m: None)
            self.assertIn("4", str(ctx.exception))
            write_task.assert_not_called()

    def test_aedt_stage_blocks_unsupported_dimensions_before_model_build(self):
        run = Run.create(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            _settings(solution_type=EIGENMODE, run_both=False, skip_hfss=False),
            {},
        )
        combo_id = next(iter(run.state["combos"]))
        with open(os.path.join(run.combo_dir(combo_id), "dimensions.txt"), "w", encoding="utf-8") as h:
            h.write('"port_count" = 7\n')
        handoff = mock.Mock()
        stage = stages._AedtStage(run, run.analysis_settings, handoff, log=lambda _m: None)
        with mock.patch.object(model_builder, "build_model") as build_model:
            with self.assertRaises(ValueError) as ctx:
                stage.build(combo_id)
            self.assertIn("7", str(ctx.exception))
            build_model.assert_not_called()
            handoff.assert_not_called()

    def test_pipeline_child_runs_cad_pcb_only_without_queue_env(self):
        """Web-launched CAD+PCB-only runs must succeed in pipeline_child.main
        even when ANSYS_ANALYZE_QUEUE_PATH is unset."""
        from microwave_package import pipeline_child

        run = pipeline.create_run(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            _settings(solution_type=EIGENMODE, run_both=True, skip_hfss=True),
            {"port_count": 6.0},
        )
        saved_env = os.environ.pop("ANSYS_ANALYZE_QUEUE_PATH", None)
        try:
            seen_queues = []

            def fake_run_pipeline(loaded_run, queue, log=None, stop_event=None):
                seen_queues.append(queue)
                loaded_run.set_stage("complete")

            with mock.patch.object(pipeline, "run_pipeline", side_effect=fake_run_pipeline), \
                    mock.patch.object(pipeline_child, "watch_for_queue_requests") as watch_q, \
                    mock.patch.object(pipeline_child, "apply_queue_request") as apply_q:
                rc = pipeline_child.main(run.run_id)

            self.assertEqual(rc, 0)
            self.assertEqual(seen_queues, [None])
            watch_q.assert_not_called()
            apply_q.assert_not_called()
            self.assertEqual(Run.load(run.run_id).state["stage"], "complete")
        finally:
            if saved_env is not None:
                os.environ["ANSYS_ANALYZE_QUEUE_PATH"] = saved_env


class TestWebappCadPcbOnlyAndMultiport(_RunsRootCase):
    def setUp(self):
        super().setUp()
        self.client = webapp.app.test_client()

    def test_index_renders_skip_hfss_and_chip_connections_opt_in(self):
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('name="skip_hfss"', html)
        self.assertIn('name="chip_connections"', html)
        self.assertNotIn('id="multiport-hfss-note"', html)
        self.assertNotIn('id="skip-hfss" value="1"\n    checked', html)

    def test_new_run_with_port_count_6_and_8_allows_hfss_and_supports_opt_in_cad_pcb_only(self):
        for ports in ("6", "8"):
            with mock.patch.object(webapp, "_start_pipeline_thread") as started:
                resp = self.client.post("/runs/new", data={
                    "range_port_count": ports,
                    "range_pedestal_depth": "0",
                    "solution_type": DRIVEN_MODAL,
                    "run_both": "on",
                    "use_altium": "on",
                })
            self.assertEqual(resp.status_code, 302)
            started.assert_called_once()
            run = started.call_args[0][0]
            self.assertFalse(run.analysis_settings["skip_hfss"])
            self.assertTrue(run.analysis_settings["run_both"])
            self.assertIn("eigen_run_id", run.config)

            with mock.patch.object(webapp, "_start_pipeline_thread") as started_cad:
                resp_cad = self.client.post("/runs/new", data={
                    "range_port_count": ports,
                    "range_pedestal_depth": "0",
                    "solution_type": EIGENMODE,
                    "run_both": "on",
                    "skip_hfss": "1",
                    "use_altium": "on",
                })
            self.assertEqual(resp_cad.status_code, 302)
            started_cad.assert_called_once()
            cad_run = started_cad.call_args[0][0]
            self.assertTrue(cad_run.analysis_settings["skip_hfss"])
            self.assertFalse(cad_run.analysis_settings["run_both"])
            self.assertNotIn("eigen_run_id", cad_run.config)

    def test_new_run_with_port_count_2_keeps_hfss_enabled_by_default(self):
        with mock.patch.object(webapp, "_start_pipeline_thread") as started:
            resp = self.client.post("/runs/new", data={
                "range_pedestal_depth": "0",
                "solution_type": EIGENMODE,
                "run_both": "on",
                "use_altium": "on",
            })
        self.assertEqual(resp.status_code, 302)
        run = started.call_args[0][0]
        self.assertFalse(run.analysis_settings["skip_hfss"])
        self.assertTrue(run.analysis_settings["run_both"])
        self.assertIn("eigen_run_id", run.config)

    def test_run_status_and_json_show_cad_pcb_only_state_and_block_hfss_actions(self):
        run = pipeline.create_run(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            _settings(solution_type=EIGENMODE, run_both=True, skip_hfss=True),
            {"port_count": 6.0},
        )
        combo_id = next(iter(run.state["combos"]))
        combo_dir = run.combo_dir(combo_id)
        with open(os.path.join(combo_dir, "layout.png"), "wb") as handle:
            handle.write(b"\x89PNG\r\n\x1a\n")
        run.update_combo(
            combo_id,
            altium_status="done",
            step_status="done",
            step_paths={"box": os.path.join(combo_dir, "b.STEP"),
                        "lid_inside": os.path.join(combo_dir, "l.STEP")},
        )
        run.set_stage("complete")

        page = self.client.get(f"/runs/{run.run_id}").get_data(as_text=True)
        self.assertIn("CAD + PCB only mode (no remote HFSS)", page)
        self.assertIn("Complete · CAD+PCB only", page)
        self.assertIn("Layout preview", page)
        self.assertNotIn('id="resume-form"', page)
        self.assertNotIn("Pause queue", page)
        self.assertNotIn('id="refine"', page)
        self.assertNotIn('id="field-images"', page)
        self.assertNotIn('id="eigenmodes"', page)

        # Layout preview image route works.
        with self.client.get(f"/runs/{run.run_id}/combos/{combo_id}/layout.png") as img_resp:
            self.assertEqual(img_resp.status_code, 200)
            self.assertEqual(img_resp.mimetype, "image/png")

        # Status JSON reports CAD+PCB-only progress and skips HFSS phases.
        status_data = self.client.get(f"/runs/{run.run_id}/status.json").get_json()
        self.assertTrue(status_data["cad_pcb_only"])
        self.assertEqual(status_data["progress"]["done"], 1)
        self.assertEqual(status_data["progress"]["total"], 1)
        self.assertEqual(
            [p["key"] for p in status_data["progress"]["phases"]],
            ["layout", "geometry"],
        )
        self.assertEqual(status_data["combos"][combo_id], "done,done,skipped,skipped,skipped,skipped,skipped,skipped")

        # /runs.json reports 1/1 done and CAD+PCB-only pill (and preserves PR #160 payload shape).
        runs_payload = self.client.get("/runs.json").get_json()
        runs_data = runs_payload["runs"] if isinstance(runs_payload, dict) else runs_payload
        entry = next(r for r in runs_data if r["run_id"] == run.run_id)
        self.assertEqual(entry["done"], 1)
        self.assertEqual(entry["total"], 1)
        self.assertEqual(entry["stage_display"]["label"], "Complete · CAD+PCB only")

        # Remote HFSS child-run routes are refused on CAD+PCB-only runs.
        for endpoint in ("refine", "field-images", "eigenmodes"):
            with mock.patch.object(webapp, "_start_pipeline_thread") as started:
                r = self.client.post(f"/runs/{run.run_id}/{endpoint}", data={})
            self.assertEqual(r.status_code, 302)
            self.assertIn("disabled", r.headers["Location"])
            started.assert_not_called()

        tdr_r = self.client.post(f"/runs/{run.run_id}/tdr/generate",
                                 headers={"Accept": "application/json"})
        self.assertEqual(tdr_r.status_code, 409)

    def test_cad_pcb_only_generates_local_gerber_fab_drawing_and_layout_preview(self):
        import shutil
        from microwave_package.workflow import manufacturing

        fixture_dir = os.path.join(os.path.dirname(__file__), "fixtures", "layout_image")
        run = pipeline.create_run(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            _settings(solution_type=EIGENMODE, run_both=False, skip_hfss=True),
            {},
        )
        combo_id = next(iter(run.state["combos"]))
        combo_dir = run.combo_dir(combo_id)
        for fname in ("dimensions.txt", "copper.txt", "bonds.txt"):
            shutil.copy(os.path.join(fixture_dir, fname), os.path.join(combo_dir, fname))
        with open(os.path.join(combo_dir, "package.PcbDoc"), "w", encoding="utf-8") as handle:
            handle.write("PCB")

        pipeline._generate_local_pcb_outputs(run, log=lambda _m: None)

        self.assertIsNotNone(manufacturing.path_of(run, combo_id, "pcb_gerber"))
        self.assertIsNotNone(manufacturing.path_of(run, combo_id, "pcb_drill"))
        self.assertIsNotNone(manufacturing.path_of(run, combo_id, "pcb_fab_drawing"))
        self.assertIsNotNone(manufacturing.path_of(run, combo_id, "pcb_project"))
        self.assertTrue(os.path.isfile(os.path.join(combo_dir, "layout.png")))


if __name__ == "__main__":
    unittest.main()

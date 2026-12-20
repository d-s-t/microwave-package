"""Tests for the three stage queues that drain at the same time.

The scheduling is what is tested, not the programs: none of Altium,
SolidWorks or AEDT is started here. What has to be right is that two
lanes really do work at once, that a combination only reaches the third
when BOTH of its halves have landed, that a combination whose half
failed is dropped rather than half-built, and that a program that cannot
be used at all takes the run down on the caller's thread instead of
being retried once per combination.

Run: python -m unittest discover -s tests
"""
import logging
import os
import tempfile
import threading
import unittest

from microwave_package.workflow import stages


class FakeRun:
    """Just enough of Run for the per-combination bookkeeping."""

    def __init__(self, *combo_ids, **fields):
        self.state = {"combos": {cid: dict(fields) for cid in combo_ids}}
        self._lock = threading.Lock()

    def update_combo(self, combo_id, **fields):
        with self._lock:
            self.state["combos"][combo_id].update(fields)


def drain(lane, combo_ids):
    """Run one lane over `combo_ids` and wait for it to finish."""
    lane.start()
    for combo_id in combo_ids:
        lane.submit(combo_id)
    lane.seal()
    lane.thread.join(timeout=10)


class TestOneLane(unittest.TestCase):
    def setUp(self):
        # A lane logs the traceback of a program that could not be used,
        # which is the point of it -- but not something the test output
        # needs to carry.
        logging.disable(logging.ERROR)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_combinations_are_worked_in_the_order_they_were_given(self):
        """Each program drives one shared document, so its own queue is
        strictly sequential however many lanes there are."""
        seen = []
        lane = stages._Lane("test", lambda combo_id: seen.append(combo_id) or True)
        drain(lane, ["c1", "c2", "c3"])
        self.assertEqual(seen, ["c1", "c2", "c3"])

    def test_it_closes_when_it_runs_out_of_work(self):
        closed = threading.Event()
        lane = stages._Lane("test", lambda _c: True, close=closed.set)
        drain(lane, ["c1"])
        self.assertTrue(closed.is_set())

    def test_a_program_that_cannot_be_used_stops_the_lane(self):
        """An exception is the program failing, not a combination: it is
        kept for the coordinator rather than repeated per combination."""
        tried = []

        def work(combo_id):
            tried.append(combo_id)
            raise RuntimeError("SolidWorks is not installed")

        lane = stages._Lane("test", work)
        drain(lane, ["c1", "c2", "c3"])
        self.assertEqual(tried, ["c1"])
        self.assertIsInstance(lane.error, RuntimeError)

    def test_it_still_closes_after_a_program_fails(self):
        closed = threading.Event()
        lane = stages._Lane("test", lambda _c: 1 / 0, close=closed.set)
        drain(lane, ["c1"])
        self.assertTrue(closed.is_set())

    def test_a_stop_is_acted_on_between_combinations(self):
        """No program can be interrupted mid-call, so the one in flight
        finishes and nothing after it is started."""
        stop_event = threading.Event()
        seen = []

        def work(combo_id):
            seen.append(combo_id)
            stop_event.set()
            return True

        lane = stages._Lane("test", work, stop_event=stop_event)
        drain(lane, ["c1", "c2", "c3"])
        self.assertEqual(seen, ["c1"])
        self.assertIsNone(lane.error)


class TestComOnALanesThread(unittest.TestCase):
    """Windows requires COM to be initialised on every thread that uses
    it, and a lane is its own thread -- two of the three programs are
    driven over COM from one. Without that the first SolidWorks call
    fails with "CoInitialize has not been called", which reads like
    SolidWorks not being installed rather than like a threading mistake.
    """

    def test_a_lane_can_drive_com(self):
        try:
            import win32com.client
        except ImportError:
            self.skipTest("pywin32 is Windows-only; nothing drives COM without it")

        outcome = []

        def work(_combo_id):
            try:
                # Any COM object will do -- this one ships with Windows.
                # What is being tested is that COM answers at all here.
                win32com.client.Dispatch("Scripting.Dictionary")
                outcome.append(None)
            except Exception as exc:
                outcome.append(exc)
            return True

        drain(stages._Lane("test", work), ["c1"])
        self.assertEqual(outcome, [None], f"COM was not usable on the lane's thread: {outcome}")


class TestTwoLanesAtOnce(unittest.TestCase):
    def test_they_really_do_run_at_the_same_time(self):
        """The whole point. Both lanes are made to wait for the other to
        have started, which can only happen if they overlap -- a
        sequential arrangement would deadlock and time out here.
        """
        both_started = threading.Barrier(2, timeout=10)

        def work(_combo_id):
            both_started.wait()
            return True

        first = stages._Lane("first", work)
        second = stages._Lane("second", work)
        for lane in (first, second):
            lane.start()
            lane.submit("c1")
            lane.seal()
        for lane in (first, second):
            lane.thread.join(timeout=10)
            self.assertFalse(lane.thread.is_alive())
            self.assertIsNone(lane.error)


class TestTheGate(unittest.TestCase):
    """A model needs both the copper and the solid, and the two arrive in
    whatever order their programs finish them."""

    def setUp(self):
        self.released = []
        self.gate = stages._Gate(2, self.released.append)

    def test_one_half_is_not_enough(self):
        self.gate.report("c1", True)
        self.assertEqual(self.released, [])

    def test_both_halves_release_it_once(self):
        self.gate.report("c1", True)
        self.gate.report("c1", True)
        self.assertEqual(self.released, ["c1"])

    def test_the_order_the_halves_land_in_does_not_matter(self):
        self.gate.report("c1", True)
        self.gate.report("c2", True)
        self.gate.report("c2", True)
        self.gate.report("c1", True)
        self.assertEqual(self.released, ["c2", "c1"])

    def test_a_failed_half_drops_the_combination(self):
        """Nothing to build a model from -- and the stage that failed has
        already recorded why."""
        self.gate.report("c1", False)
        self.gate.report("c1", True)
        self.assertEqual(self.released, [])

    def test_one_dependency_releases_immediately(self):
        """A run with Altium off has only SolidWorks in front of AEDT."""
        released = []
        gate = stages._Gate(1, released.append)
        gate.report("c1", True)
        self.assertEqual(released, ["c1"])


class TestClearingStaleProgress(unittest.TestCase):
    """A run killed mid-combination left that combination marked as being
    worked on. Nothing is working on it now."""

    def test_in_flight_markers_are_cleared(self):
        run = FakeRun("c1", altium_status="running", step_status="running",
                      model_status="building", verify_status="verifying",
                      post_status="running")
        stages.clear_stale_progress(run)
        for field in stages.BUSY_FIELDS:
            self.assertIsNone(run.state["combos"]["c1"][field], field)

    def test_finished_work_is_left_alone(self):
        run = FakeRun("c1", altium_status="done", step_status="done",
                      model_status="built", verify_status="done", post_status="failed")
        stages.clear_stale_progress(run)
        combo = run.state["combos"]["c1"]
        self.assertEqual(combo["altium_status"], "done")
        self.assertEqual(combo["step_status"], "done")
        self.assertEqual(combo["model_status"], "built")
        self.assertEqual(combo["verify_status"], "done")
        self.assertEqual(combo["post_status"], "failed")


class TestTheLanesTogether(unittest.TestCase):
    """Two upstream lanes feeding a third through the gate -- the shape
    `run_local_stages` builds, without any of the programs."""

    def build(self, layout_fails=()):
        self.modelled = []
        self.abort = threading.Event()
        aedt = stages._Lane("AEDT", lambda c: self.modelled.append(c) or True,
                            abort=self.abort)
        gate = stages._Gate(2, aedt.submit)
        upstream = [
            stages._Lane("Altium", lambda c: c not in layout_fails,
                         on_finished=gate.report, abort=self.abort),
            stages._Lane("SolidWorks", lambda _c: True,
                         on_finished=gate.report, abort=self.abort),
        ]
        return upstream, aedt

    def run_all(self, upstream, aedt, combo_ids):
        for lane in (*upstream, aedt):
            lane.start()
        for combo_id in combo_ids:
            for lane in upstream:
                lane.submit(combo_id)
        for lane in upstream:
            lane.seal()
            lane.thread.join(timeout=10)
        aedt.seal()
        aedt.thread.join(timeout=10)

    def test_every_combination_reaches_the_model_stage(self):
        upstream, aedt = self.build()
        self.run_all(upstream, aedt, ["c1", "c2", "c3"])
        self.assertEqual(sorted(self.modelled), ["c1", "c2", "c3"])

    def test_a_combination_whose_layout_failed_is_never_modelled(self):
        upstream, aedt = self.build(layout_fails={"c2"})
        self.run_all(upstream, aedt, ["c1", "c2", "c3"])
        self.assertEqual(sorted(self.modelled), ["c1", "c3"])


class TestResumingARunFromBeforeTheSplitParts(unittest.TestCase):
    """A run exported before box and lid_inside were separate STEP files
    recorded one `step_path`. Its geometry is useless to the model
    builder now, but only matters for a combination that still needs a
    model built."""

    class FakeSession:
        def __init__(self):
            self.built = []

        def build(self, combo_id, content, combo_dir, log=None):
            self.built.append(combo_id)
            return {"box": "b.STEP", "lid_inside": "l.STEP"}, None

    def _stage(self, run):
        stage = stages._SolidWorksStage(run, "", {}, "eq.txt", {}, log=lambda _m: None)
        stage._session = self.FakeSession()
        run.combo_dir = lambda combo_id: "."
        return stage

    def test_a_combination_still_to_be_modelled_is_re_exported(self):
        run = FakeRun("c1", step_status="done", step_path="c1.STEP", params={})
        stage = self._stage(run)
        self.assertTrue(stage.build("c1"))
        self.assertEqual(stage._session.built, ["c1"])
        self.assertEqual(run.state["combos"]["c1"]["step_paths"]["lid_inside"], "l.STEP")

    def test_a_combination_already_handed_over_is_left_alone(self):
        run = FakeRun("c1", step_status="done", step_path="c1.STEP", params={}, task_id="t1")
        stage = self._stage(run)
        self.assertTrue(stage.build("c1"))
        self.assertEqual(stage._session.built, [])

    def test_a_built_model_that_will_be_reused_is_left_alone(self):
        with tempfile.NamedTemporaryFile(suffix=".aedt", delete=False) as project:
            pass
        self.addCleanup(os.remove, project.name)
        run = FakeRun("c1", step_status="done", step_path="c1.STEP", params={},
                      model_status="built", object_names={"vacuum": "vacuum"},
                      project_path=project.name)
        stage = self._stage(run)
        self.assertTrue(stage.build("c1"))
        self.assertEqual(stage._session.built, [])

    def test_a_built_model_whose_project_is_gone_is_re_exported(self):
        """The AEDT stage will rebuild it, and needs STEP files it can use."""
        run = FakeRun("c1", step_status="done", step_path="c1.STEP", params={},
                      model_status="built", object_names={"vacuum": "vacuum"},
                      project_path="no/such/project.aedt")
        stage = self._stage(run)
        self.assertTrue(stage.build("c1"))
        self.assertEqual(stage._session.built, ["c1"])

    def test_a_current_combination_is_not_re_exported(self):
        run = FakeRun("c1", step_status="done", params={},
                      step_paths={"box": "b.STEP", "lid_inside": "l.STEP"})
        stage = self._stage(run)
        self.assertTrue(stage.build("c1"))
        self.assertEqual(stage._session.built, [])


class TestSealingAnIdleLane(unittest.TestCase):
    def test_a_lane_given_nothing_finishes(self):
        """It waits on its queue, so something has to tell it no more is
        coming -- otherwise a run with nothing to do never ends."""
        lane = stages._Lane("test", lambda _c: True).start()
        lane.seal()
        lane.thread.join(timeout=10)
        self.assertFalse(lane.thread.is_alive())

    def test_sealing_is_safe_to_repeat(self):
        lane = stages._Lane("test", lambda _c: True).start()
        lane.seal()
        lane.seal()
        lane.thread.join(timeout=10)
        self.assertFalse(lane.thread.is_alive())


class TestAedtStageVerifyProgression(unittest.TestCase):
    """Live progression through building -> verifying -> done / failed / skipped."""

    def _run_with_build(self, validate_fn, *, settings=None):
        import types
        from unittest import mock
        from microwave_package.hfss import model_builder

        tmp = tempfile.mkdtemp(prefix="aedt_verify_prog_")
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
        combo_dir = os.path.join(tmp, "c1")
        os.makedirs(combo_dir, exist_ok=True)
        with open(os.path.join(combo_dir, "dimensions.txt"), "w", encoding="utf-8") as handle:
            handle.write('"no_chip"= 0\n')

        snapshots = []

        class RecordingRun:
            run_id = "run_test"
            config = {}
            parameter_defaults = {}

            def __init__(self):
                self.state = {"combos": {"c1": {"params": {}, "step_paths": {}}}}

            def combo_dir(self, _cid):
                return combo_dir

            def update_combo(self, combo_id, **fields):
                self.state["combos"][combo_id].update(fields)
                snapshots.append(dict(self.state["combos"][combo_id]))

        run = RecordingRun()
        fake_hfss = mock.MagicMock()
        fake_hfss.project_name = "run_test__c1"
        fake_hfss.modeler.object_names = []
        fake_hfss.boundaries = []
        fake_hfss.modeler.oeditor.GetObjectsInGroup.return_value = []
        fake_hfss.odesktop.GetAutoSaveEnabled.return_value = False
        fake_solver = types.SimpleNamespace(
            hfss_type="DrivenModal",
            build_model=lambda *_a, **_k: ({"vacuum": "vacuum"}, ["1"]),
        )
        handoff = mock.Mock()
        validate_calls = []

        def observed_validate(*_args, **_kwargs):
            validate_calls.append(True)
            snapshots.append(("during_validate", dict(run.state["combos"]["c1"])))
            return validate_fn()

        from microwave_package.hfss import aedt_session

        stage_settings = dict(settings) if settings is not None else {
            "solution_type": "DrivenModal", "skip_verify": False,
        }
        stage = stages._AedtStage(run, stage_settings, handoff, lambda _m: None)
        with mock.patch.dict(os.environ, {model_builder.AEDT_LOCK_ENV: os.path.join(tmp, "aedt_session.lock")}), \
                mock.patch("ansys.aedt.core.Hfss", return_value=fake_hfss), \
                mock.patch.object(model_builder.registry, "for_settings", return_value=fake_solver), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch.object(aedt_session, "aedt_session_state",
                                  return_value=aedt_session.AedtSessionState()), \
                mock.patch.object(model_builder, "validate_saved_model", side_effect=observed_validate):
            ok = stage.build("c1")
        return ok, run, snapshots, handoff, validate_calls

    def test_build_then_verify_success_transitions(self):
        ok, run, snapshots, handoff, validate_calls = self._run_with_build(
            lambda: None, settings={"solution_type": "DrivenModal", "skip_verify": False},
        )
        self.assertTrue(ok)
        self.assertEqual(len(validate_calls), 1)
        handoff.assert_called_once_with("c1", {"vacuum": "vacuum"})
        during = next(item[1] for item in snapshots if isinstance(item, tuple) and item[0] == "during_validate")
        self.assertEqual(during["model_status"], "built")
        self.assertEqual(during["verify_status"], "verifying")
        final = run.state["combos"]["c1"]
        self.assertEqual(final["model_status"], "built")
        self.assertEqual(final["verify_status"], "done")
        self.assertIsNone(final["verify_error"])

    def test_verify_failure_keeps_model_built_and_records_verify_failed(self):
        ok, run, _snapshots, handoff, validate_calls = self._run_with_build(
            lambda: "dielectric bodies overlap",
            settings={"solution_type": "DrivenModal", "skip_verify": False},
        )
        self.assertFalse(ok)
        self.assertEqual(len(validate_calls), 1)
        handoff.assert_not_called()
        final = run.state["combos"]["c1"]
        self.assertEqual(final["model_status"], "built")
        self.assertEqual(final["verify_status"], "failed")
        self.assertEqual(final["verify_error"], "dielectric bodies overlap")

    def test_skip_verify_true_skips_validation_and_proceeds_to_handoff(self):
        from microwave_package import pipeline

        for settings in (
            dict(pipeline.DEFAULT_ANALYSIS_SETTINGS),
            {"solution_type": "DrivenModal"},
            {"solution_type": "DrivenModal", "skip_verify": True},
        ):
            ok, run, _snapshots, handoff, validate_calls = self._run_with_build(
                lambda: "should not be called",
                settings=settings,
            )
            self.assertTrue(ok)
            self.assertEqual(validate_calls, [])
            handoff.assert_called_once_with("c1", {"vacuum": "vacuum"})
            final = run.state["combos"]["c1"]
            self.assertEqual(final["model_status"], "built")
            self.assertEqual(final["verify_status"], "skipped")
            self.assertIsNone(final["verify_error"])


if __name__ == "__main__":
    unittest.main()

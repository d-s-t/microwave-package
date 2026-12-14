"""Tests for GitHub Issue #163: AEDT GUI session reuse and 'Open in AEDT'.

All tests mock PyAEDT and OS process inspection / os.startfile so nothing
touches or disturbs any live AEDT window on the host machine.

Run: python -m unittest tests/test_aedt_open_and_reuse.py
"""
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

from microwave_package import paths, pipeline, webapp
from microwave_package.design.sweep import SweepParameter
from microwave_package.hfss import aedt_session, model_builder
from microwave_package.hfss.aedt_session import AedtProcess, AedtSessionState
from microwave_package.hfss.driven import tdr
from microwave_package.workflow import postprocess, tdr_queue
from microwave_package.workflow.run_manager import Run

ROOT = Path(__file__).resolve().parent.parent

GUI_PROC = AedtProcess(
    pid=4812,
    name="ansysedtsv.exe",
    cmdline=(r"C:\Program Files\ANSYS Inc\v252\AnsysEM\ansysedtsv.exe", r"D:\runs\run__default.aedt"),
    non_graphical=False,
    student_version=True,
    grpc_port=None,
)

HEADLESS_PROC = AedtProcess(
    pid=9001,
    name="ansysedtsv.exe",
    cmdline=(r"C:\Program Files\ANSYS Inc\v252\AnsysEM\ansysedtsv.exe", "-ng", "-grpcsrv", "50052"),
    non_graphical=True,
    student_version=True,
    grpc_port=50052,
)

LOCK_HOLDER_SCRIPT = """
import os, sys, time
from microwave_package.hfss import model_builder

@model_builder.one_aedt_at_a_time
def hold(seconds):
    print("held", os.getpid(), flush=True)
    time.sleep(seconds)

hold(float(sys.argv[1]))
"""


def _fake_psutil_proc(pid, name, cmdline):
    proc = mock.MagicMock()
    proc.info = {"pid": pid, "name": name, "cmdline": cmdline}
    proc.cmdline.return_value = cmdline
    proc.name.return_value = name
    return proc


class TestAedtSessionDetection(unittest.TestCase):
    def test_distinguishes_gui_vs_headless_and_ignores_ng_in_paths(self):
        procs = [
            _fake_psutil_proc(
                4812,
                "ansysedtsv.exe",
                [r"C:\Program Files\ANSYS Inc\v252\AnsysEM\ansysedtsv.exe", r"D:\runs\long-ng-trace\r__c.aedt"],
            ),
            _fake_psutil_proc(
                9001,
                "ansysedtsv.exe",
                [r"C:\Program Files\ANSYS Inc\v252\AnsysEM\ansysedtsv.exe", "-ng", "-grpcsrv", "127.0.0.1:50052"],
            ),
            _fake_psutil_proc(
                9002,
                "ansysedt.exe",
                [r"C:\Program Files\ANSYS Inc\v252\AnsysEM\ansysedt.exe", "-NonGraphical", "-grpcsrv=50053"],
            ),
            _fake_psutil_proc(1234, "python.exe", ["python.exe", "webapp.py"]),
        ]
        with mock.patch("psutil.process_iter", return_value=procs):
            all_state = aedt_session.aedt_session_state(version="2025.2", student_version=None)
            sv_state = aedt_session.aedt_session_state(version="2025.2", student_version=True)
            full_state = aedt_session.aedt_session_state(version="2025.2", student_version=False)
            other_ver = aedt_session.aedt_session_state(version="2024.1", student_version=None)

        self.assertEqual([p.pid for p in all_state.gui_processes], [4812])
        self.assertEqual([p.pid for p in all_state.headless_processes], [9001, 9002])
        self.assertEqual(all_state.headless_processes[0].grpc_port, 50052)
        self.assertEqual(all_state.headless_processes[1].grpc_port, 50053)
        self.assertTrue(all_state.has_gui)
        self.assertTrue(all_state.has_headless)
        self.assertFalse(all_state.headless_only)

        self.assertEqual([p.pid for p in sv_state.gui_processes], [4812])
        self.assertEqual([p.pid for p in sv_state.headless_processes], [9001])

        self.assertEqual(full_state.gui_processes, ())
        self.assertEqual([p.pid for p in full_state.headless_processes], [9002])
        self.assertTrue(full_state.headless_only)

        self.assertFalse(other_ver.any_running)

    def test_fallback_to_pyaedt_active_sessions_when_psutil_fails(self):
        def fake_active_sessions(version=None, student_version=False, non_graphical=None):
            if student_version and non_graphical is False:
                return {4812: 50051}
            if student_version and non_graphical is True:
                return {9001: 50052}
            return {}

        with mock.patch.object(aedt_session, "_list_via_psutil", side_effect=ImportError("no psutil")), \
                mock.patch("ansys.aedt.core.desktop.active_sessions", side_effect=fake_active_sessions):
            state = aedt_session.aedt_session_state(version="2025.2", student_version=True)

        self.assertEqual([p.pid for p in state.gui_processes], [4812])
        self.assertEqual(state.gui_processes[0].grpc_port, 50051)
        self.assertEqual([p.pid for p in state.headless_processes], [9001])
        self.assertEqual(state.headless_processes[0].grpc_port, 50052)


class TestReuseOpenGuiAedt(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.tmp = tempfile.mkdtemp(prefix="aedt_reuse_test_")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        lock_file = os.path.join(self.tmp, "aedt_session.lock")
        patcher = mock.patch.dict(os.environ, {model_builder.AEDT_LOCK_ENV: lock_file})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_resolve_non_graphical_reuses_gui_and_defaults_headless_otherwise(self):
        messages = []
        with mock.patch.object(aedt_session, "aedt_session_state",
                               return_value=AedtSessionState(gui_processes=(GUI_PROC,))):
            self.assertFalse(
                aedt_session.resolve_non_graphical(
                    graphical=False, version="2025.2", student_version=True, log=messages.append
                )
            )
        self.assertTrue(any("4812" in m for m in messages), messages)

        with mock.patch.object(aedt_session, "aedt_session_state",
                               return_value=AedtSessionState(headless_processes=(HEADLESS_PROC,))):
            self.assertTrue(
                aedt_session.resolve_non_graphical(graphical=False, version="2025.2", student_version=True)
            )
            self.assertFalse(
                aedt_session.resolve_non_graphical(graphical=True, version="2025.2", student_version=True)
            )

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=AedtSessionState()):
            self.assertTrue(
                aedt_session.resolve_non_graphical(graphical=False, version="2025.2", student_version=True)
            )

    def test_validate_saved_model_reuses_gui_and_closes_only_its_project(self):
        proj = os.path.join(self.tmp, "run_1__c1.aedt")
        with open(proj, "w", encoding="utf-8") as handle:
            handle.write("$begin 'HFSSModel'\n\tName='HFSSDesign1'\n$end 'HFSSModel'\n")

        fake_hfss = mock.MagicMock()
        fake_hfss.project_name = "run_1__c1"
        fake_hfss.modeler.object_names = []
        fake_hfss.modeler.solid_objects = []
        fake_hfss.modeler.oeditor.GetObjectsInGroup.return_value = []
        fake_hfss.validate_simple.return_value = True

        for has_gui, expected_ng in ((True, False), (False, True)):
            state = AedtSessionState(gui_processes=(GUI_PROC,)) if has_gui else AedtSessionState()
            fake_hfss.reset_mock()
            with mock.patch("ansys.aedt.core.Hfss", return_value=fake_hfss) as hfss_cls, \
                    mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                    mock.patch.object(aedt_session, "aedt_session_state", return_value=state):
                err = model_builder.validate_saved_model(
                    proj, "DrivenModal", "2025.2", student_version=True, graphical=False, log=lambda _m: None
                )
            self.assertIsNone(err)
            kwargs = hfss_cls.call_args.kwargs
            self.assertEqual(kwargs["non_graphical"], expected_ng)
            self.assertFalse(kwargs["new_desktop"])
            self.assertFalse(kwargs["close_on_exit"])
            fake_hfss.close_project.assert_called_once_with(name="run_1__c1", save=False)
            fake_hfss.release_desktop.assert_not_called()

    def test_build_model_reuses_open_gui_aedt_and_leaves_desktop_open(self):
        combo_dir = os.path.join(self.tmp, "c1")
        os.makedirs(combo_dir)
        run = types.SimpleNamespace(
            run_id="run_1",
            config={},
            state={"combos": {"c1": {}}},
            combo_dir=lambda _cid: combo_dir,
            update_combo=lambda *_a, **_k: None,
        )
        fake_hfss = mock.MagicMock()
        fake_hfss.project_name = "run_1__c1"
        fake_hfss.modeler.object_names = []
        fake_hfss.boundaries = []
        fake_hfss.modeler.oeditor.GetObjectsInGroup.return_value = []
        fake_hfss.odesktop.GetAutoSaveEnabled.return_value = False

        fake_solver = types.SimpleNamespace(
            hfss_type="DrivenModal",
            build_model=lambda *_a, **_k: ({"vacuum": "vacuum"}, ["1"]),
        )
        for has_gui, expected_ng in ((True, False), (False, True)):
            state = AedtSessionState(gui_processes=(GUI_PROC,)) if has_gui else AedtSessionState()
            fake_hfss.reset_mock()
            with mock.patch("ansys.aedt.core.Hfss", return_value=fake_hfss) as hfss_cls, \
                    mock.patch.object(model_builder.registry, "for_settings", return_value=fake_solver), \
                    mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                    mock.patch.object(model_builder, "validate_saved_model", return_value=None), \
                    mock.patch.object(aedt_session, "aedt_session_state", return_value=state):
                result = model_builder.build_model(
                    "c1", {}, "", run, {"solution_type": "DrivenModal"}, "2025.2",
                    student_version=True, graphical=False, log=lambda _m: None,
                )
            self.assertEqual(result, {"vacuum": "vacuum"})
            kwargs = hfss_cls.call_args.kwargs
            self.assertEqual(kwargs["non_graphical"], expected_ng)
            self.assertFalse(kwargs["new_desktop"])
            self.assertFalse(kwargs["close_on_exit"])
            fake_hfss.close_project.assert_called_once_with(name="run_1__c1", save=True)
            fake_hfss.release_desktop.assert_not_called()

    def test_postprocess_task_reuses_open_gui_aedt(self):
        fake_hfss = mock.MagicMock()
        fake_hfss.project_name = "run_1__c1"
        fake_hfss.setup_names = ["Setup1"]
        fake_solver = types.SimpleNamespace(value="DrivenModal", read_results=lambda *_a, **_k: [{"freq_ghz": 5.0}])
        task = {
            "project_file": os.path.join(self.tmp, "run_1__c1.aedt"),
            "output_dir": self.tmp,
            "solution_type": "DrivenModal",
            "design_name": "HFSSDesign1",
        }
        for has_gui, expected_ng in ((True, False), (False, True)):
            state = AedtSessionState(gui_processes=(GUI_PROC,)) if has_gui else AedtSessionState()
            fake_hfss.reset_mock()
            with mock.patch("ansys.aedt.core.Hfss", return_value=fake_hfss) as hfss_cls, \
                    mock.patch.object(postprocess.registry, "get", return_value=fake_solver), \
                    mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                    mock.patch.object(aedt_session, "aedt_session_state", return_value=state):
                out = postprocess.postprocess_task(
                    task, aedt_version="2025.2", student_version=True, graphical=False, log=lambda _m: None
                )
            self.assertEqual(out["row_count"], 1)
            kwargs = hfss_cls.call_args.kwargs
            self.assertEqual(kwargs["non_graphical"], expected_ng)
            self.assertFalse(kwargs["new_desktop"])
            self.assertFalse(kwargs["close_on_exit"])
            fake_hfss.close_project.assert_called_once_with(name="run_1__c1", save=True)
            fake_hfss.release_desktop.assert_not_called()

    def test_extract_combo_tdr_reuses_open_gui_aedt(self):
        proj = os.path.join(self.tmp, "run_1__c1.aedt")
        with open(proj, "w", encoding="utf-8") as handle:
            handle.write("$begin 'HFSSModel'\n\tName='HFSSDesign1'\n$end 'HFSSModel'\n")
        fake_hfss = mock.MagicMock()
        fake_hfss.project_name = "run_1__c1"

        with mock.patch("ansys.aedt.core.Hfss", return_value=fake_hfss) as hfss_cls, \
                mock.patch.object(tdr, "extract_and_save_tdr", return_value="ok"), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch.object(aedt_session, "aedt_session_state",
                                  return_value=AedtSessionState(gui_processes=(GUI_PROC,))):
            tdr_queue.extract_combo_tdr(
                proj, self.tmp, {"aedt_version": "2025.2", "student_version": True, "graphical": False},
                "DrivenModal", log=lambda _m: None,
            )
        kwargs = hfss_cls.call_args.kwargs
        self.assertFalse(kwargs["non_graphical"])
        self.assertFalse(kwargs["new_desktop"])
        self.assertFalse(kwargs["close_on_exit"])
        fake_hfss.close_project.assert_called_once_with(name="run_1__c1", save=False)
        fake_hfss.release_desktop.assert_not_called()


class TestShutdownHeadlessSafety(unittest.TestCase):
    def test_never_touches_gui_processes(self):
        with mock.patch.object(aedt_session, "_release_headless_via_pyaedt") as release_mock:
            ok = aedt_session.shutdown_headless_aedt([GUI_PROC], version="2025.2", log=lambda _m: None)
        self.assertTrue(ok)
        release_mock.assert_not_called()

    def test_detaches_without_closing_if_pyaedt_connects_to_different_pid(self):
        fake_desktop = mock.MagicMock()
        fake_desktop.aedt_process_id = GUI_PROC.pid  # wrong PID!
        with mock.patch("ansys.aedt.core.desktop.Desktop", return_value=fake_desktop), \
                mock.patch("ansys.aedt.core.desktop._desktop_sessions", {}):
            aedt_session._release_headless_via_pyaedt(HEADLESS_PROC, version="2025.2", log=lambda _m: None)
        fake_desktop.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

    def test_graceful_shutdown_closes_matching_headless_and_clears_cache(self):
        fake_desktop = mock.MagicMock()
        fake_desktop.aedt_process_id = HEADLESS_PROC.pid
        sessions = {HEADLESS_PROC.pid: fake_desktop}
        with mock.patch("ansys.aedt.core.desktop.Desktop", return_value=fake_desktop), \
                mock.patch("ansys.aedt.core.desktop._desktop_sessions", sessions), \
                mock.patch.object(aedt_session, "_wait_for_pid_exit", return_value=True):
            ok = aedt_session.shutdown_headless_aedt([HEADLESS_PROC], version="2025.2", log=lambda _m: None)
        self.assertTrue(ok)
        fake_desktop.release_desktop.assert_called_once_with(close_projects=True, close_on_exit=True)
        self.assertNotIn(HEADLESS_PROC.pid, sessions)

    def test_falls_back_to_terminate_if_graceful_times_out(self):
        fake_psutil_proc = mock.MagicMock()
        with mock.patch.object(aedt_session, "_release_headless_via_pyaedt"), \
                mock.patch.object(aedt_session, "_wait_for_pid_exit", side_effect=[False, True]), \
                mock.patch.object(aedt_session, "_is_still_headless_aedt", return_value=True), \
                mock.patch("psutil.Process", return_value=fake_psutil_proc):
            ok = aedt_session.shutdown_headless_aedt([HEADLESS_PROC], version="2025.2", log=lambda _m: None)
        self.assertTrue(ok)
        fake_psutil_proc.terminate.assert_called_once()


class TestComboProjectFileAndOpenInAedt(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        saved_runs = paths.RUNS_ROOT
        paths.RUNS_ROOT = tempfile.mkdtemp(prefix="runs_open_aedt_")
        self.addCleanup(setattr, paths, "RUNS_ROOT", saved_runs)
        self.addCleanup(shutil.rmtree, paths.RUNS_ROOT, ignore_errors=True)

        lock_dir = tempfile.mkdtemp(prefix="aedt_lock_open_")
        self.addCleanup(shutil.rmtree, lock_dir, ignore_errors=True)
        self.lock_file = os.path.join(lock_dir, "aedt_session.lock")
        patcher = mock.patch.dict(os.environ, {model_builder.AEDT_LOCK_ENV: self.lock_file})
        patcher.start()
        self.addCleanup(patcher.stop)

        self.client = webapp.app.test_client()
        self.run = Run.create(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            dict(pipeline.DEFAULT_ANALYSIS_SETTINGS),
        )
        self.combo_id = next(iter(self.run.state["combos"]))

    def _create_project_file(self, filename=None):
        cdir = self.run.combo_dir(self.combo_id)
        name = filename or f"{self.run.run_id}__{self.combo_id}.aedt"
        path = os.path.join(cdir, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("$begin 'AnsoftProject'\n$end 'AnsoftProject'\n")
        return path

    def test_combo_project_file_uses_combo_path_without_creating_folders_and_falls_back(self):
        # Before the combo directory exists, _combo_project_file must NOT create it.
        combo_path = self.run.combo_path(self.combo_id)
        self.assertFalse(os.path.exists(combo_path))
        self.assertIsNone(webapp._combo_project_file(self.run, self.combo_id))
        self.assertFalse(os.path.exists(combo_path))

        # Fallback to any .aedt in combo_path works even on a run object with only combo_path.
        custom = self._create_project_file("renamed_project.aedt")
        minimal_run = types.SimpleNamespace(
            run_id=self.run.run_id,
            state=self.run.state,
            combo_path=self.run.combo_path,
        )
        self.assertEqual(webapp._combo_project_file(minimal_run, self.combo_id), custom)

    def test_open_aedt_state_1_no_aedt_running_launches_detached_gui_and_clears_stale_lock(self):
        project = self._create_project_file()
        lock_file = f"{project}.lock"
        with open(lock_file, "w", encoding="utf-8") as handle:
            handle.write("$begin 'ConnectionParameters'\n\tDesktopProcessID=999999\n\tIPAddress='127.0.0.1'\n$end 'ConnectionParameters'\n")
        fake_exe = r"C:\Program Files\ANSYS Inc\v252\AnsysEM\ansysedtsv.exe"
        fake_proc = mock.MagicMock(pid=7711)
        breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=AedtSessionState()), \
                mock.patch.object(aedt_session, "shutdown_headless_aedt") as shutdown_mock, \
                mock.patch.object(aedt_session, "_is_live_aedt_pid", return_value=False), \
                mock.patch.object(aedt_session, "_find_aedt_executable", return_value=fake_exe), \
                mock.patch.object(aedt_session, "_start_foreground_watcher") as watcher_mock, \
                mock.patch("subprocess.Popen", return_value=fake_proc) as popen_mock, \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["path"], project)
        self.assertEqual(data["mode"], "launched_gui")
        self.assertFalse(os.path.exists(lock_file))
        shutdown_mock.assert_not_called()
        startfile_mock.assert_not_called()
        popen_mock.assert_called_once()
        self.assertEqual(popen_mock.call_args.args[0], [fake_exe, os.path.abspath(project)])
        self.assertEqual(
            popen_mock.call_args.kwargs["creationflags"],
            breakaway | new_group | detached,
        )
        self.assertTrue(popen_mock.call_args.kwargs["close_fds"])
        watcher_mock.assert_called_once_with(7711)

    def test_launch_gui_aedt_falls_back_when_breakaway_disallowed_or_exe_missing(self):
        project = self._create_project_file()
        fake_exe = r"C:\Program Files\ANSYS Inc\v252\AnsysEM\ansysedtsv.exe"
        new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
        detached = getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        fake_proc = mock.MagicMock(pid=7722)

        with mock.patch.object(aedt_session, "_find_aedt_executable", return_value=fake_exe), \
                mock.patch.object(aedt_session, "_start_foreground_watcher") as watcher_mock, \
                mock.patch("subprocess.Popen", side_effect=[PermissionError("job limit"), fake_proc]) as popen_mock, \
                mock.patch("os.startfile", create=True) as startfile_mock:
            pid = aedt_session._launch_gui_aedt(project, "2025.2", True, lambda _m: None)

        self.assertEqual(pid, 7722)
        self.assertEqual(popen_mock.call_count, 2)
        self.assertEqual(popen_mock.call_args_list[1].kwargs["creationflags"], new_group | detached)
        watcher_mock.assert_called_once_with(7722)
        startfile_mock.assert_not_called()

        with mock.patch.object(aedt_session, "_find_aedt_executable", return_value=None), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            pid2 = aedt_session._launch_gui_aedt(project, "2025.2", True, lambda _m: None)
        self.assertIsNone(pid2)
        startfile_mock.assert_called_once_with(project)

    def test_watch_and_foreground_pid_handles_splash_then_main_window_and_exit(self):
        now = [0.0]

        def fake_monotonic():
            return now[0]

        def fake_sleep(dt):
            now[0] += dt

        # Poll 1: no window yet; Poll 2: splash screen; Poll 3: main desktop window.
        windows_seq = iter([
            [],
            [(True, 101, "ANSYS Splash")],
            [(True, 202, "Ansys Electronics Desktop Student 2025 R2 - run_1")],
        ])
        focused = []

        ok = aedt_session._watch_and_foreground_pid(
            7711,
            timeout=10.0,
            interval=0.4,
            sleep_fn=fake_sleep,
            monotonic_fn=fake_monotonic,
            is_running_fn=lambda _pid: True,
            find_windows_fn=lambda _pid: next(windows_seq),
            bring_hwnd_fn=lambda hwnd: focused.append(hwnd) or True,
        )
        self.assertTrue(ok)
        self.assertEqual(focused, [101, 202])

        # Stops early if the process exits before opening any window.
        now[0] = 0.0
        focused2 = []
        ok2 = aedt_session._watch_and_foreground_pid(
            7711,
            timeout=10.0,
            interval=0.4,
            sleep_fn=fake_sleep,
            monotonic_fn=fake_monotonic,
            is_running_fn=lambda _pid: False,
            find_windows_fn=lambda _pid: [],
            bring_hwnd_fn=lambda hwnd: focused2.append(hwnd) or True,
        )
        self.assertFalse(ok2)
        self.assertEqual(focused2, [])

    def test_open_aedt_state_2_gui_aedt_running_opens_new_project_via_pyaedt(self):
        project = self._create_project_file()
        state = AedtSessionState(gui_processes=(GUI_PROC,))
        fake_design = mock.MagicMock()
        fake_design.GetDesignType.return_value = "HFSS"
        fake_proj = mock.MagicMock()
        fake_proj.GetActiveDesign.return_value = None
        fake_proj.GetTopDesignList.return_value = ["Inst;HFSSDesign1"]
        fake_proj.SetActiveDesign.return_value = fake_design

        fake_odesktop = mock.MagicMock()
        fake_odesktop.GetProjects.return_value = []
        fake_odesktop.GetProjectList.return_value = []
        fake_odesktop.OpenProject.return_value = fake_proj
        fake_desktop = mock.MagicMock()
        fake_desktop.odesktop = fake_odesktop

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(aedt_session, "shutdown_headless_aedt") as shutdown_mock, \
                mock.patch.object(aedt_session, "_bring_pid_window_to_front", return_value=True) as front_mock, \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", return_value=fake_desktop) as desktop_cls, \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["path"], project)
        self.assertEqual(data["mode"], "gui_reused")
        shutdown_mock.assert_not_called()
        startfile_mock.assert_not_called()

        desktop_cls.assert_called_once_with(
            version="2025.2",
            non_graphical=False,
            new_desktop=False,
            close_on_exit=False,
            student_version=True,
            port=0,
            aedt_process_id=GUI_PROC.pid,
        )
        fake_odesktop.OpenProject.assert_called_once_with(os.path.abspath(project))
        fake_odesktop.SetActiveProject.assert_not_called()
        fake_proj.SetActiveDesign.assert_called_once_with("HFSSDesign1")
        fake_design.SetActiveEditor.assert_called_once_with("3D Modeler")
        fake_odesktop.RestoreWindow.assert_called_once()
        front_mock.assert_called_once_with(GUI_PROC.pid)
        fake_desktop.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

    def test_open_aedt_state_2b_gui_aedt_project_already_open_activates_without_reopen(self):
        project = self._create_project_file()
        stem = os.path.splitext(os.path.basename(project))[0]
        state = AedtSessionState(gui_processes=(GUI_PROC,))

        fake_design = mock.MagicMock()
        fake_design.GetName.return_value = "HFSSDesign1"
        fake_design.GetDesignType.return_value = "HFSS"

        fake_open_proj = mock.MagicMock()
        fake_open_proj.GetName.return_value = stem
        fake_open_proj.GetTopDesignList.return_value = ["HFSSDesign1"]
        fake_open_proj.GetActiveDesign.return_value = fake_design
        fake_open_proj.SetActiveDesign.return_value = fake_design

        fake_odesktop = mock.MagicMock()
        fake_odesktop.GetProjects.return_value = [fake_open_proj]
        fake_odesktop.GetProjectList.return_value = ["other_inactive_proj", stem]
        fake_odesktop.SetActiveProject.return_value = fake_open_proj
        fake_desktop = mock.MagicMock()
        fake_desktop.odesktop = fake_odesktop

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(aedt_session, "_bring_pid_window_to_front", return_value=True) as front_mock, \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", return_value=fake_desktop), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "gui_activated")
        startfile_mock.assert_not_called()
        fake_odesktop.GetProjects.assert_not_called()
        fake_open_proj.GetPath.assert_not_called()
        fake_open_proj.GetActiveDesign.assert_not_called()
        fake_odesktop.SetActiveProject.assert_called_once_with(stem)
        fake_odesktop.OpenProject.assert_not_called()
        fake_open_proj.SetActiveDesign.assert_called_once_with("HFSSDesign1")
        fake_design.SetActiveEditor.assert_called_once_with("3D Modeler")
        fake_odesktop.RestoreWindow.assert_called_once()
        front_mock.assert_called_once_with(GUI_PROC.pid)
        fake_desktop.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

    def test_open_aedt_state_2c_avoids_touching_inactive_projects_and_supports_fallbacks(self):
        project = self._create_project_file()
        stem = os.path.splitext(os.path.basename(project))[0]
        state = AedtSessionState(gui_processes=(GUI_PROC,))

        # 1) When GetProjectList() has only another project, open without touching GetProjects().
        fake_odesktop = mock.MagicMock()
        fake_odesktop.GetProjectList.return_value = ["some_other_project"]
        fake_desktop = mock.MagicMock()
        fake_desktop.odesktop = fake_odesktop

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", return_value=fake_desktop), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["mode"], "gui_reused")
        fake_odesktop.GetProjects.assert_not_called()
        fake_odesktop.SetActiveProject.assert_not_called()
        fake_odesktop.OpenProject.assert_called_once_with(os.path.abspath(project))
        startfile_mock.assert_not_called()

        # 2) When GetProjectList() is empty, fall back to GetProjects()->GetName() without GetPath().
        matched_proj = mock.MagicMock()
        matched_proj.GetName.return_value = stem
        fake_odesktop.reset_mock()
        fake_desktop.reset_mock()
        fake_odesktop.GetProjects.return_value = [matched_proj]
        fake_odesktop.GetProjectList.return_value = []

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", return_value=fake_desktop), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["mode"], "gui_activated")
        matched_proj.GetPath.assert_not_called()
        fake_odesktop.SetActiveProject.assert_called_once_with(stem)
        fake_odesktop.OpenProject.assert_not_called()
        startfile_mock.assert_not_called()

    def test_open_aedt_state_2d_open_error_still_releases_desktop_and_returns_500(self):
        self._create_project_file()
        state = AedtSessionState(gui_processes=(GUI_PROC,))
        fake_odesktop = mock.MagicMock()
        fake_odesktop.GetProjects.return_value = []
        fake_odesktop.GetProjectList.return_value = []
        fake_odesktop.OpenProject.side_effect = RuntimeError("project locked by another user")
        fake_desktop = mock.MagicMock()
        fake_desktop.odesktop = fake_odesktop

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", return_value=fake_desktop), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 500)
        data = resp.get_json()
        self.assertFalse(data["ok"])
        self.assertIn("locked", data["error"])
        startfile_mock.assert_not_called()
        fake_desktop.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

    def test_open_aedt_state_2e_version_edition_fallback_and_stale_port_retry(self):
        project = self._create_project_file()
        other_gui = AedtProcess(
            pid=5100,
            name="ansysedt.exe",
            cmdline=(r"C:\Program Files\ANSYS Inc\v241\AnsysEM\ansysedt.exe", "-grpcsrv", "50099"),
            non_graphical=False,
            student_version=False,
            grpc_port=50099,
        )
        state = AedtSessionState(gui_processes=(other_gui,))
        fake_odesktop = mock.MagicMock()
        fake_odesktop.GetProjects.return_value = []
        fake_odesktop.GetProjectList.return_value = []
        fake_desktop = mock.MagicMock()
        fake_desktop.odesktop = fake_odesktop

        # First call with stale port 50099 fails; fallback with port=0 succeeds.
        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2SV"), \
                mock.patch("ansys.aedt.core.Desktop", side_effect=[RuntimeError("stale port"), fake_desktop]) as desktop_cls, \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["mode"], "gui_reused")
        startfile_mock.assert_not_called()
        self.assertEqual(desktop_cls.call_count, 2)
        self.assertEqual(desktop_cls.call_args_list[0].kwargs["version"], "2024.1")
        self.assertFalse(desktop_cls.call_args_list[0].kwargs["student_version"])
        self.assertEqual(desktop_cls.call_args_list[0].kwargs["port"], 50099)
        self.assertEqual(desktop_cls.call_args_list[1].kwargs["version"], "2024.1")
        self.assertEqual(desktop_cls.call_args_list[1].kwargs["port"], 0)
        fake_odesktop.OpenProject.assert_called_once_with(os.path.abspath(project))
        fake_desktop.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

    def test_open_aedt_state_3c_both_headless_and_gui_shuts_headless_then_reuses_gui(self):
        project = self._create_project_file()
        state = AedtSessionState(gui_processes=(GUI_PROC,), headless_processes=(HEADLESS_PROC,))
        fake_odesktop = mock.MagicMock()
        fake_odesktop.GetProjects.return_value = []
        fake_odesktop.GetProjectList.return_value = []
        fake_desktop = mock.MagicMock()
        fake_desktop.odesktop = fake_odesktop

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(aedt_session, "shutdown_headless_aedt", return_value=True) as shutdown_mock, \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", return_value=fake_desktop), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["mode"], "gui_reused")
        shutdown_mock.assert_called_once()
        startfile_mock.assert_not_called()
        fake_odesktop.OpenProject.assert_called_once_with(os.path.abspath(project))
        fake_desktop.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

    def test_open_aedt_removes_stale_local_lock_before_open_project(self):
        project = self._create_project_file()
        lock_file = f"{project}.lock"
        with open(lock_file, "w", encoding="utf-8") as handle:
            handle.write(
                "$begin 'ConnectionParameters'\n"
                "\tDesktopProcessID=999999\n"
                "\tIPAddress='127.0.0.1'\n"
                "\tGRPCPort=50051\n"
                "$end 'ConnectionParameters'\n"
            )
        state = AedtSessionState(gui_processes=(GUI_PROC,))
        fake_odesktop = mock.MagicMock()
        fake_odesktop.GetProjects.return_value = []
        fake_odesktop.GetProjectList.return_value = []
        fake_desktop = mock.MagicMock()
        fake_desktop.odesktop = fake_odesktop

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(aedt_session, "_is_live_aedt_pid", return_value=False), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", return_value=fake_desktop), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["mode"], "gui_reused")
        self.assertFalse(os.path.exists(lock_file))
        startfile_mock.assert_not_called()
        fake_odesktop.OpenProject.assert_called_once_with(os.path.abspath(project))
        fake_desktop.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

    def test_open_aedt_refuses_to_remove_lock_held_by_live_or_remote_aedt(self):
        project = self._create_project_file()
        lock_file = f"{project}.lock"
        state = AedtSessionState(gui_processes=(GUI_PROC,))
        fake_odesktop = mock.MagicMock()
        fake_odesktop.GetProjects.return_value = []
        fake_odesktop.GetProjectList.return_value = []
        fake_desktop = mock.MagicMock()
        fake_desktop.odesktop = fake_odesktop

        # 1) Held by a live local AEDT PID -> kept on disk, OpenProject not called.
        with open(lock_file, "w", encoding="utf-8") as handle:
            handle.write("$begin 'ConnectionParameters'\n\tDesktopProcessID=4812\n\tIPAddress='127.0.0.1'\n$end 'ConnectionParameters'\n")
        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", return_value=fake_desktop), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")
        self.assertEqual(resp.status_code, 500)
        self.assertIn("4812", resp.get_json()["error"])
        self.assertTrue(os.path.exists(lock_file))
        fake_odesktop.OpenProject.assert_not_called()
        startfile_mock.assert_not_called()
        fake_desktop.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

        # 2) Held by another machine IP -> kept on disk, OpenProject not called.
        fake_desktop.reset_mock()
        with open(lock_file, "w", encoding="utf-8") as handle:
            handle.write("$begin 'ConnectionParameters'\n\tDesktopProcessID=999999\n\tIPAddress='10.20.30.40'\n$end 'ConnectionParameters'\n")
        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(aedt_session, "_local_ip_addresses", return_value={"127.0.0.1", "localhost"}), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", return_value=fake_desktop), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")
        self.assertEqual(resp.status_code, 500)
        self.assertIn("10.20.30.40", resp.get_json()["error"])
        self.assertTrue(os.path.exists(lock_file))
        fake_odesktop.OpenProject.assert_not_called()
        startfile_mock.assert_not_called()
        fake_desktop.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

    def test_open_aedt_checks_all_gui_windows_and_activates_match_in_second_gui(self):
        project = self._create_project_file()
        stem = os.path.splitext(os.path.basename(project))[0]
        second_gui = AedtProcess(
            pid=4999,
            name="ansysedtsv.exe",
            cmdline=(r"C:\Program Files\ANSYS Inc\v252\AnsysEM\ansysedtsv.exe",),
            non_graphical=False,
            student_version=True,
            grpc_port=50055,
        )
        state = AedtSessionState(gui_processes=(GUI_PROC, second_gui))

        odesktop_1 = mock.MagicMock()
        odesktop_1.GetProjects.return_value = []
        odesktop_1.GetProjectList.return_value = []
        desktop_1 = mock.MagicMock(odesktop=odesktop_1)

        open_proj = mock.MagicMock()
        open_proj.GetName.return_value = stem
        open_proj.GetPath.return_value = os.path.dirname(os.path.abspath(project))
        odesktop_2 = mock.MagicMock()
        odesktop_2.GetProjects.return_value = [open_proj]
        odesktop_2.GetProjectList.return_value = [stem]
        odesktop_2.SetActiveProject.return_value = open_proj
        desktop_2 = mock.MagicMock(odesktop=odesktop_2)

        def fake_desktop_ctor(**kwargs):
            return desktop_1 if kwargs["aedt_process_id"] == GUI_PROC.pid else desktop_2

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("ansys.aedt.core.Desktop", side_effect=fake_desktop_ctor), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.get_json()["mode"], "gui_activated")
        odesktop_1.OpenProject.assert_not_called()
        odesktop_2.SetActiveProject.assert_called_once_with(stem)
        startfile_mock.assert_not_called()
        desktop_1.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)
        desktop_2.release_desktop.assert_called_once_with(close_projects=False, close_on_exit=False)

    def test_open_aedt_state_3_idle_headless_shuts_down_then_opens_gui(self):
        project = self._create_project_file()
        state = AedtSessionState(headless_processes=(HEADLESS_PROC,))
        events = []

        def fake_shutdown(procs, version=None, log=None):
            events.append(("shutdown", [p.pid for p in procs]))
            return True

        def fake_launch(path, version, sv, log):
            events.append(("launch", path))
            return 8801

        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(aedt_session, "shutdown_headless_aedt", side_effect=fake_shutdown), \
                mock.patch.object(aedt_session, "_launch_gui_aedt", side_effect=fake_launch), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"):
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "restarted_gui")
        self.assertEqual(events, [("shutdown", [HEADLESS_PROC.pid]), ("launch", project)])

    def test_open_aedt_state_3b_headless_shutdown_failure_returns_500_not_200(self):
        self._create_project_file()
        state = AedtSessionState(headless_processes=(HEADLESS_PROC,))
        with mock.patch.object(aedt_session, "aedt_session_state", return_value=state), \
                mock.patch.object(aedt_session, "shutdown_headless_aedt", return_value=False), \
                mock.patch.object(model_builder, "aedt_version_for", return_value="2025.2"), \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 500)
        data = resp.get_json()
        self.assertFalse(data["ok"])
        self.assertIn("9001", data["error"])
        startfile_mock.assert_not_called()

    def test_open_aedt_state_4_busy_in_another_thread_returns_409(self):
        self._create_project_file()
        acquired = threading.Event()
        release = threading.Event()

        @model_builder.one_aedt_at_a_time
        def busy_job():
            acquired.set()
            release.wait(timeout=5.0)

        worker = threading.Thread(target=busy_job)
        worker.start()
        try:
            self.assertTrue(acquired.wait(timeout=5.0))
            with mock.patch.object(aedt_session, "shutdown_headless_aedt") as shutdown_mock, \
                    mock.patch("os.startfile", create=True) as startfile_mock:
                resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")
        finally:
            release.set()
            worker.join(timeout=5.0)

        self.assertEqual(resp.status_code, 409)
        data = resp.get_json()
        self.assertFalse(data["ok"])
        self.assertIn("busy", data["error"].lower())
        shutdown_mock.assert_not_called()
        startfile_mock.assert_not_called()

    def test_open_aedt_state_4_busy_in_another_process_returns_409(self):
        self._create_project_file()
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        proc = subprocess.Popen(
            [sys.executable, "-c", LOCK_HOLDER_SCRIPT, "5.0"],
            cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)
            proc.stdout.close()
            proc.stderr.close()
        self.addCleanup(stop)

        line = proc.stdout.readline().split()
        self.assertEqual(line[:1], ["held"], proc.stderr.read() if line[:1] != ["held"] else "")
        holder_pid = line[1]

        with mock.patch.object(aedt_session, "shutdown_headless_aedt") as shutdown_mock, \
                mock.patch("os.startfile", create=True) as startfile_mock:
            resp = self.client.post(f"/runs/{self.run.run_id}/combos/{self.combo_id}/open-aedt")

        self.assertEqual(resp.status_code, 409)
        data = resp.get_json()
        self.assertFalse(data["ok"])
        self.assertIn("busy", data["error"].lower())
        self.assertIn(holder_pid, data["error"])
        shutdown_mock.assert_not_called()
        startfile_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()

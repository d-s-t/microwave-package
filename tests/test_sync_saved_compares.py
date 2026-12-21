"""Unit tests for scripts/sync_saved_compares.py.

Run: python -m unittest tests.test_sync_saved_compares
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import sync_saved_compares as sync


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _write_file(path: Path, content: bytes = b"data") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


class SyncSavedComparesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="sync_compares_")
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.runs_dir = root / "runs"
        self.compares_dir = root / "saved_compares"
        self.dest_dir = root / "dest"
        self.runs_dir.mkdir()
        self.compares_dir.mkdir()
        self.dest_dir.mkdir()

    def _make_run(self, run_id: str, config: dict | None = None, files: dict[str, bytes] | None = None) -> Path:
        run_dir = self.runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        _write_json(run_dir / "run_config.json", config or {})
        _write_json(run_dir / "state.json", {"stage": "complete", "combos": {}})
        for rel, content in (files or {}).items():
            _write_file(run_dir / rel, content)
        return run_dir

    def test_saved_compare_discovery_and_missing_runs(self) -> None:
        self._make_run("run_A", files={"plots/s21.png": b"pngA"})
        self._make_run("run_B", files={"tdr/default_fit.csv": b"csvB"})
        self._make_run("run_unrelated", files={"plots/unused.png": b"unused"})

        _write_json(self.compares_dir / "cmp_111111111111.json", {"runs": ["run_A", "run_B"]})
        _write_json(
            self.compares_dir / "cmp_222222222222.json",
            {"runs": ["run_B", "run_missing"]},
        )
        _write_file(self.compares_dir / "cmp_temp.json.tmp", b"{}")
        _write_file(self.compares_dir / "~$cmp_lock.json", b"{}")

        plan = sync.discover_sync_plan(compares_dir=self.compares_dir, runs_dir=self.runs_dir)

        self.assertEqual([p.name for p in plan.compare_files], ["cmp_111111111111.json", "cmp_222222222222.json"])
        self.assertEqual(plan.parent_runs, ["run_A", "run_B", "run_missing"])
        self.assertEqual(plan.missing_runs, ["run_missing"])
        self.assertEqual(plan.selected_runs, ["run_A", "run_B"])

    def test_transitive_subrun_discovery_via_part_of_links_and_prefix(self) -> None:
        self._make_run(
            "run_20261116_125751",
            config={
                "refined_by": ["run_20261116_125751_fine1", "run_deleted_fine"],
                "field_image_parts": ["run_20261116_125751_field1"],
                "eigenmode_parts": ["run_20261116_125751_eigenmodes1"],
                "eigen_run_id": "run_paired_eigen",
            },
        )
        self._make_run("run_paired_eigen", config={"driven_run_id": "run_20261116_125751"})
        self._make_run(
            "run_legacy_refine",
            config={"part_of": "run_20261116_125751", "refines_run_id": "run_20261116_125751"},
        )
        self._make_run("run_grandchild_field", config={"part_of": "run_legacy_refine"})
        self._make_run("run_20261116_125751_fine3", config={})
        self._make_run("run_eigen_child", config={"eigen_of": "run_20261116_125751"})
        self._make_run("run_grandchild_field_extra", config={})
        self._make_run("run_20261116_125751_field1", config={"part_of": "run_20261116_125751"})
        self._make_run(
            "run_20261116_125751_eigenmodes1",
            config={"part_of": "run_20261116_125751", "eigen_of": "run_20261116_125751"},
        )
        self._make_run("run_20261116_125751_fine1", config={"part_of": "run_20261116_125751"})

        _write_json(self.compares_dir / "cmp_abc123def456.json", {"runs": ["run_20261116_125751"]})

        plan = sync.discover_sync_plan(compares_dir=self.compares_dir, runs_dir=self.runs_dir)

        expected_subs = sorted([
            "run_20261116_125751_eigenmodes1",
            "run_20261116_125751_field1",
            "run_20261116_125751_fine1",
            "run_20261116_125751_fine3",
            "run_eigen_child",
            "run_grandchild_field",
            "run_grandchild_field_extra",
            "run_legacy_refine",
            "run_paired_eigen",
        ])
        self.assertEqual(plan.sub_runs, expected_subs)
        self.assertEqual(plan.missing_runs, [])

    def test_build_robocopy_commands_flags(self) -> None:
        self._make_run("run_1")
        self._make_run("run_1_fine1", config={"part_of": "run_1"})
        _write_json(self.compares_dir / "cmp_000000000001.json", {"runs": ["run_1", "run_missing"]})
        plan = sync.discover_sync_plan(compares_dir=self.compares_dir, runs_dir=self.runs_dir)

        # Default flags
        cmds = sync.build_robocopy_commands(
            plan, runs_dir=self.runs_dir, compares_dir=self.compares_dir, dest_dir=self.dest_dir
        )
        self.assertEqual(len(cmds), 3)
        self.assertEqual(
            cmds[0],
            [
                "robocopy",
                str(self.compares_dir),
                str(self.dest_dir / "saved_compares"),
                "*.json",
                "/XO",
                "/FFT",
                "/R:2",
                "/W:3",
                "/NP",
            ],
        )
        self.assertEqual(
            cmds[1],
            [
                "robocopy",
                str(self.runs_dir / "run_1"),
                str(self.dest_dir / "runs" / "run_1"),
                "/E",
                "/XO",
                "/FFT",
                "/MT:8",
                "/R:2",
                "/W:3",
                "/NP",
                "/XF",
                "*.aedt.lock",
                "*.tmp",
                "~$*",
                "/XD",
                ".incoming",
            ],
        )
        self.assertEqual(cmds[2][1], str(self.runs_dir / "run_1_fine1"))

        # --dry-run, --skip-aedtresults, --prune, --threads 16
        opts_cmds = sync.build_robocopy_commands(
            plan,
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
            dry_run=True,
            skip_aedtresults=True,
            prune=True,
            threads=16,
        )
        self.assertEqual(
            opts_cmds[0],
            [
                "robocopy",
                str(self.compares_dir),
                str(self.dest_dir / "saved_compares"),
                "*.json",
                "/XO",
                "/FFT",
                "/R:2",
                "/W:3",
                "/NP",
                "/PURGE",
                "/L",
            ],
        )
        self.assertEqual(
            opts_cmds[1],
            [
                "robocopy",
                str(self.runs_dir / "run_1"),
                str(self.dest_dir / "runs" / "run_1"),
                "/MIR",
                "/XO",
                "/FFT",
                "/MT:16",
                "/R:2",
                "/W:3",
                "/NP",
                "/XF",
                "*.aedt.lock",
                "*.tmp",
                "~$*",
                "/XD",
                ".incoming",
                "*.aedtresults",
                "/L",
            ],
        )

    def test_robocopy_exit_codes_0_to_7_succeed_and_8_or_higher_fail(self) -> None:
        self._make_run("run_1")
        self._make_run("run_1_field1", config={"part_of": "run_1"})
        _write_json(self.compares_dir / "cmp_000000000002.json", {"runs": ["run_1"]})

        # Exit codes 0, 1, 7 are all valid robocopy successes
        with mock.patch.object(
            sync.subprocess,
            "run",
            side_effect=[
                subprocess.CompletedProcess(["robocopy"], 0),
                subprocess.CompletedProcess(["robocopy"], 1),
                subprocess.CompletedProcess(["robocopy"], 7),
            ],
        ) as mock_run:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = sync.main([
                    "--runs-dir", str(self.runs_dir),
                    "--compares-dir", str(self.compares_dir),
                    "--dest", str(self.dest_dir),
                    "--dry-run",
                ])

        self.assertEqual(rc, 0)
        self.assertEqual(mock_run.call_count, 3)
        out = buf.getvalue()
        self.assertIn("Robocopy commands run: 3, failed: 0", out)
        self.assertIn("/L", out)

        # Exit code >= 8 marks command as failed and returns exit code 1
        with mock.patch.object(
            sync.subprocess,
            "run",
            side_effect=[
                subprocess.CompletedProcess(["robocopy"], 1),
                subprocess.CompletedProcess(["robocopy"], 8),
                subprocess.CompletedProcess(["robocopy"], 0),
            ],
        ):
            fail_buf = io.StringIO()
            with contextlib.redirect_stdout(fail_buf):
                fail_rc = sync.main([
                    "--runs-dir", str(self.runs_dir),
                    "--compares-dir", str(self.compares_dir),
                    "--dest", str(self.dest_dir),
                ])

        self.assertEqual(fail_rc, 1)
        fail_out = fail_buf.getvalue()
        self.assertIn("Robocopy commands run: 3, failed: 1", fail_out)
        self.assertIn("FAILED (exit 8)", fail_out)

    def test_env_var_defaults_and_missing_dest_usage_error(self) -> None:
        self._make_run("run_env")
        _write_json(self.compares_dir / "cmp_env123456789.json", {"runs": ["run_env"]})

        stderr_buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MICROWAVE_SYNC_DEST", None)
            with contextlib.redirect_stderr(stderr_buf), self.assertRaises(SystemExit) as ctx:
                sync.main([
                    "--runs-dir", str(self.runs_dir),
                    "--compares-dir", str(self.compares_dir),
                ])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("MICROWAVE_SYNC_DEST", stderr_buf.getvalue())

        stdout_buf = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {
                "MICROWAVE_RUNS_PATH": str(self.runs_dir),
                "MICROWAVE_COMPARES_PATH": str(self.compares_dir),
                "MICROWAVE_SYNC_DEST": str(self.dest_dir),
            },
        ), mock.patch.object(
            sync.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["robocopy"], 1),
        ) as mock_run:
            with contextlib.redirect_stdout(stdout_buf):
                rc = sync.main(["--threads", "4"])

        self.assertEqual(rc, 0)
        self.assertEqual(mock_run.call_count, 2)
        run_cmd = mock_run.call_args_list[1].args[0]
        self.assertIn("/MT:4", run_cmd)
        self.assertEqual(run_cmd[1], str(self.runs_dir / "run_env"))
        self.assertEqual(run_cmd[2], str(self.dest_dir / "runs" / "run_env"))


if __name__ == "__main__":
    unittest.main()

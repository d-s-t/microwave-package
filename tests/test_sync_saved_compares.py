"""Unit tests for scripts/sync_saved_compares.py.

Run: python -m unittest tests.test_sync_saved_compares
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import sync_saved_compares as sync


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _write_file(path: Path, content: bytes = b"data", mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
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
        # Non-json / temp compare artifacts must be ignored
        _write_file(self.compares_dir / "cmp_temp.json.tmp", b"{}")
        _write_file(self.compares_dir / "~$cmp_lock.json", b"{}")

        stats = sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
        )

        self.assertEqual(stats.compares_total, 2)
        self.assertEqual(stats.parent_runs, ["run_A", "run_B", "run_missing"])
        self.assertEqual(stats.missing_runs, ["run_missing"])
        self.assertTrue((self.dest_dir / "saved_compares" / "cmp_111111111111.json").is_file())
        self.assertTrue((self.dest_dir / "saved_compares" / "cmp_222222222222.json").is_file())
        self.assertFalse((self.dest_dir / "saved_compares" / "cmp_temp.json.tmp").exists())
        self.assertFalse((self.dest_dir / "saved_compares" / "~$cmp_lock.json").exists())
        self.assertTrue((self.dest_dir / "runs" / "run_A" / "plots" / "s21.png").is_file())
        self.assertTrue((self.dest_dir / "runs" / "run_B" / "tdr" / "default_fit.csv").is_file())
        self.assertFalse((self.dest_dir / "runs" / "run_unrelated").exists())

    def test_transitive_subrun_discovery_via_part_of_links_and_prefix(self) -> None:
        # Parent run with paired eigen, field, refinement, eigenmode_parts, and legacy links
        self._make_run(
            "run_20261116_125751",
            config={
                "refined_by": ["run_20261116_125751_fine1", "run_deleted_fine"],
                "field_image_parts": ["run_20261116_125751_field1"],
                "eigenmode_parts": ["run_20261116_125751_eigenmodes1"],
            },
            files={"models/default/results.csv": b"broad"},
        )
        # Child via part_of + refines_run_id (non-prefixed name to prove config link works)
        self._make_run(
            "run_legacy_refine",
            config={"part_of": "run_20261116_125751", "refines_run_id": "run_20261116_125751"},
            files={"models/default/results.csv": b"fine"},
        )
        # Second-hop transitive child via part_of -> run_legacy_refine
        self._make_run(
            "run_grandchild_field",
            config={"part_of": "run_legacy_refine"},
            files={"field_images/E_substrate_mid.png": b"field-png"},
        )
        # Child via directory prefix only (empty run_config.json, like fine3/fine4 on disk)
        self._make_run(
            "run_20261116_125751_fine3",
            config={},
            files={"models/default/results.csv": b"fine3"},
        )
        # Child via eigen_of without prefix
        self._make_run(
            "run_eigen_child",
            config={"eigen_of": "run_20261116_125751"},
            files={"models/default/results.csv": b"eigen"},
        )
        # Sibling prefix that belongs to the grandchild (transitive prefix)
        self._make_run(
            "run_grandchild_field_extra",
            config={},
            files={"field_images/summary.json": b"{}"},
        )
        # Prefixed child listed in config
        self._make_run(
            "run_20261116_125751_field1",
            config={"part_of": "run_20261116_125751"},
            files={"field_images/H.png": b"H"},
        )
        self._make_run(
            "run_20261116_125751_eigenmodes1",
            config={"part_of": "run_20261116_125751", "eigen_of": "run_20261116_125751"},
            files={"models/default/results.csv": b"eig1"},
        )
        self._make_run(
            "run_20261116_125751_fine1",
            config={"part_of": "run_20261116_125751"},
            files={"models/default/results.csv": b"fine1"},
        )

        _write_json(self.compares_dir / "cmp_abc123def456.json", {"runs": ["run_20261116_125751"]})

        stats = sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
        )

        expected_subs = sorted([
            "run_20261116_125751_eigenmodes1",
            "run_20261116_125751_field1",
            "run_20261116_125751_fine1",
            "run_20261116_125751_fine3",
            "run_eigen_child",
            "run_grandchild_field",
            "run_grandchild_field_extra",
            "run_legacy_refine",
        ])
        self.assertEqual(stats.sub_runs, expected_subs)
        self.assertEqual(stats.missing_runs, [])
        for sub_id in expected_subs:
            self.assertTrue((self.dest_dir / "runs" / sub_id).is_dir(), f"Missing {sub_id}")
        self.assertTrue(
            (self.dest_dir / "runs" / "run_grandchild_field" / "field_images" / "E_substrate_mid.png").is_file()
        )

    def test_incremental_skips_unchanged_and_updates_modified_and_new_subruns(self) -> None:
        t0 = 1_700_000_000.0
        run_dir = self._make_run("run_1", files={"models/c1/results.csv": b"v1"})
        os.utime(run_dir / "models" / "c1" / "results.csv", (t0, t0))
        _write_json(self.compares_dir / "cmp_000000000001.json", {"runs": ["run_1"]})

        first = sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
        )
        self.assertGreater(first.files_copied, 0)
        self.assertEqual(first.files_skipped, 0)

        # Second sync with nothing changed skips every file
        second = sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
        )
        self.assertEqual(second.files_copied, 0)
        self.assertEqual(second.files_skipped, first.files_copied)

        # Shift destination mtime by 1.5s (within 2s FAT/SMB tolerance) -> still skipped
        dst_csv = self.dest_dir / "runs" / "run_1" / "models" / "c1" / "results.csv"
        os.utime(dst_csv, (t0 + 1.5, t0 + 1.5))
        within_tol = sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
        )
        self.assertEqual(within_tol.files_copied, 0)

        # Modify source file and add a new sub-run -> only changed + new files are copied
        _write_file(run_dir / "models" / "c1" / "results.csv", b"v2-updated", mtime=t0 + 10.0)
        self._make_run(
            "run_1_field1",
            config={"part_of": "run_1"},
            files={"field_images/plot.png": b"new-field"},
        )

        third = sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
        )
        self.assertEqual(third.sub_runs, ["run_1_field1"])
        # 1 updated csv + 3 files in run_1_field1 (run_config.json, state.json, field_images/plot.png)
        self.assertEqual(third.files_copied, 4)
        self.assertEqual(dst_csv.read_bytes(), b"v2-updated")
        self.assertEqual(
            (self.dest_dir / "runs" / "run_1_field1" / "field_images" / "plot.png").read_bytes(),
            b"new-field",
        )

    def test_excludes_lock_and_temp_artifacts_and_respects_skip_aedtresults(self) -> None:
        self._make_run(
            "run_1",
            files={
                "models/c1/proj.aedt": b"aedt-data",
                "models/c1/proj.aedt.lock": b"lock",
                "models/c1/.incoming/partial.s2p": b"incoming",
                "models/c1/scratch.tmp": b"tmp",
                "models/c1/~$proj.aedt": b"office-temp",
                "models/c1/proj.aedtresults/mesh.dat": b"results-data",
            },
        )
        _write_json(self.compares_dir / "cmp_000000000002.json", {"runs": ["run_1"]})

        # Default: skip_aedtresults=False -> copies .aedtresults, excludes lock/temp/.incoming
        stats_full = sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
        )
        self.assertGreater(stats_full.files_copied, 0)
        c1_dst = self.dest_dir / "runs" / "run_1" / "models" / "c1"
        self.assertTrue((c1_dst / "proj.aedt").is_file())
        self.assertTrue((c1_dst / "proj.aedtresults" / "mesh.dat").is_file())
        self.assertFalse((c1_dst / "proj.aedt.lock").exists())
        self.assertFalse((c1_dst / ".incoming").exists())
        self.assertFalse((c1_dst / "scratch.tmp").exists())
        self.assertFalse((c1_dst / "~$proj.aedt").exists())

        # With skip_aedtresults=True into a fresh dest -> .aedtresults is omitted
        dest_no_res = self.dest_dir.parent / "dest_no_res"
        sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=dest_no_res,
            skip_aedtresults=True,
        )
        self.assertTrue((dest_no_res / "runs" / "run_1" / "models" / "c1" / "proj.aedt").is_file())
        self.assertFalse((dest_no_res / "runs" / "run_1" / "models" / "c1" / "proj.aedtresults").exists())

    def test_dry_run_writes_nothing_and_reports_plan(self) -> None:
        self._make_run("run_1", files={"models/c1/results.csv": b"0123456789"})
        self._make_run("run_1_fine1", config={"part_of": "run_1"}, files={"plots/f.png": b"abc"})
        _write_json(self.compares_dir / "cmp_000000000003.json", {"runs": ["run_1"]})

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = sync.main([
                "--runs-dir", str(self.runs_dir),
                "--compares-dir", str(self.compares_dir),
                "--dest", str(self.dest_dir),
                "--dry-run",
            ])

        self.assertEqual(rc, 0)
        self.assertEqual(list(self.dest_dir.iterdir()), [])
        output = buf.getvalue()
        self.assertIn("Dry run", output)
        self.assertIn("cmp_000000000003.json", output)
        self.assertIn("run_1", output)
        self.assertIn("run_1_fine1", output)
        self.assertIn("MB", output)

    def test_prune_disabled_by_default_and_deletes_only_when_requested(self) -> None:
        self._make_run("run_1", files={"models/c1/keep.txt": b"keep"})
        _write_json(self.compares_dir / "cmp_000000000004.json", {"runs": ["run_1"]})

        # Pre-populate destination with stale compare, stale run, stale file in run_1, and top-level README.txt
        _write_file(self.dest_dir / "README.txt", b"do-not-delete")
        _write_json(self.dest_dir / "saved_compares" / "cmp_stale.json", {"runs": []})
        _write_file(self.dest_dir / "runs" / "run_stale" / "state.json", b"{}")
        _write_file(self.dest_dir / "runs" / "run_1" / "models" / "c1" / "stale.txt", b"old")

        # Default (prune=False): preserves everything extra
        sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
        )
        self.assertTrue((self.dest_dir / "saved_compares" / "cmp_stale.json").is_file())
        self.assertTrue((self.dest_dir / "runs" / "run_stale").is_dir())
        self.assertTrue((self.dest_dir / "runs" / "run_1" / "models" / "c1" / "stale.txt").is_file())

        # --dry-run --prune: counts prunes without deleting
        dry_stats = sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
            dry_run=True,
            prune=True,
        )
        self.assertEqual(dry_stats.pruned_items, 3)
        self.assertTrue((self.dest_dir / "saved_compares" / "cmp_stale.json").is_file())
        self.assertTrue((self.dest_dir / "runs" / "run_stale").is_dir())
        self.assertTrue((self.dest_dir / "runs" / "run_1" / "models" / "c1" / "stale.txt").is_file())

        # --prune: deletes stale compare, unselected run, and stale file inside run_1; preserves README.txt
        prune_stats = sync.sync_saved_compares(
            runs_dir=self.runs_dir,
            compares_dir=self.compares_dir,
            dest_dir=self.dest_dir,
            prune=True,
        )
        self.assertEqual(prune_stats.pruned_items, 3)
        self.assertFalse((self.dest_dir / "saved_compares" / "cmp_stale.json").exists())
        self.assertFalse((self.dest_dir / "runs" / "run_stale").exists())
        self.assertFalse((self.dest_dir / "runs" / "run_1" / "models" / "c1" / "stale.txt").exists())
        self.assertTrue((self.dest_dir / "runs" / "run_1" / "models" / "c1" / "keep.txt").is_file())
        self.assertTrue((self.dest_dir / "README.txt").is_file())

    def test_env_var_defaults_and_missing_dest_usage_error(self) -> None:
        self._make_run("run_env", files={"plots/p.png": b"env-ok"})
        _write_json(self.compares_dir / "cmp_env123456789.json", {"runs": ["run_env"]})

        # Without --dest or MICROWAVE_SYNC_DEST -> fails cleanly with usage error (exit code 2)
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

        # With MICROWAVE_SYNC_DEST, MICROWAVE_RUNS_PATH, MICROWAVE_COMPARES_PATH -> uses env vars
        stdout_buf = io.StringIO()
        with mock.patch.dict(
            os.environ,
            {
                "MICROWAVE_RUNS_PATH": str(self.runs_dir),
                "MICROWAVE_COMPARES_PATH": str(self.compares_dir),
                "MICROWAVE_SYNC_DEST": str(self.dest_dir),
            },
        ):
            with contextlib.redirect_stdout(stdout_buf):
                rc = sync.main([])

        self.assertEqual(rc, 0)
        self.assertTrue((self.dest_dir / "saved_compares" / "cmp_env123456789.json").is_file())
        self.assertTrue((self.dest_dir / "runs" / "run_env" / "plots" / "p.png").is_file())

    @unittest.skipUnless(os.name == "nt", "Windows extended-length paths apply only on Windows")
    def test_fs_path_handles_short_drive_unc_and_already_prefixed(self) -> None:
        short = self.dest_dir / "short.txt"
        self.assertEqual(sync._fs_path(short), str(short.resolve()))

        long_drive = Path("C:\\" + ("a" * 130) + "\\" + ("b" * 130) + "\\file.dat")
        drive_fs = sync._fs_path(long_drive)
        self.assertTrue(drive_fs.startswith("\\\\?\\C:\\"))
        self.assertFalse(drive_fs.startswith("\\\\?\\\\\\?\\"))

        long_unc = Path("\\\\server\\share\\" + ("c" * 130) + "\\" + ("d" * 130) + "\\file.dat")
        unc_fs = sync._fs_path(long_unc)
        self.assertTrue(unc_fs.startswith("\\\\?\\UNC\\server\\share\\"))

        prefixed = Path("\\\\?\\C:\\" + ("e" * 250) + "\\file.dat")
        self.assertEqual(sync._fs_path(prefixed), str(prefixed))

    def test_copy_file_atomic_and_sync_with_long_path_over_250_chars(self) -> None:
        # Build nested directories so the destination path exceeds 250 (and 260) chars
        deep_rel = (
            Path("models")
            / ("combo_" + "x" * 70)
            / ("sub_" + "y" * 70)
            / ("matrixReordering_1x1_CotreeOff_SMatrixOnly_Sparse_" + "z" * 40 + ".dat")
        )
        src_file = self.runs_dir / "run_long" / deep_rel
        dst_file = self.dest_dir / "runs" / "run_long" / deep_rel
        self.assertGreater(len(str(dst_file.resolve())), 260)

        os.makedirs(sync._fs_path(src_file.parent), exist_ok=True)
        with open(sync._fs_path(src_file), "wb") as handle:
            handle.write(b"long-path-payload")
        # Register LIFO cleanups using _fs_path so TemporaryDirectory.cleanup() won't hit MAX_PATH.
        self.addCleanup(lambda p=src_file: os.path.exists(sync._fs_path(p)) and os.unlink(sync._fs_path(p)))
        self.addCleanup(lambda p=dst_file: os.path.exists(sync._fs_path(p)) and os.unlink(sync._fs_path(p)))

        sync.copy_file_atomic(src_file, dst_file)

        with open(sync._fs_path(dst_file), "rb") as handle:
            self.assertEqual(handle.read(), b"long-path-payload")
        tmp_leftover = dst_file.parent / f".s{os.getpid()}.tmp"
        self.assertFalse(os.path.exists(sync._fs_path(tmp_leftover)))
        self.assertFalse(sync.needs_copy(src_file, dst_file))


if __name__ == "__main__":
    unittest.main()

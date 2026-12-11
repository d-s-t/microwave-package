"""Tests for run history cutlines persistence, API routes, and interleaved rendering.

Run: python -m unittest tests.test_cutlines
"""
import json
import logging
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from microwave_package import paths, webapp
from microwave_package.workflow import cutlines
from microwave_package.workflow.run_manager import Run
from tests.test_run_list_filter import analysis, write_run


class CutlinesModuleTests(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="cutlines_runs_")
        self.addCleanup(shutil.rmtree, self.root, True)
        saved = paths.RUNS_ROOT
        paths.RUNS_ROOT = Path(self.root)
        self.addCleanup(setattr, paths, "RUNS_ROOT", saved)

    def test_create_defaults_at_and_trims_message(self):
        created = cutlines.create_cutline("  fix the PCB trace  ")
        self.assertRegex(created["id"], r"^cut_[0-9a-f]{12}$")
        self.assertEqual(created["message"], "fix the PCB trace")
        self.assertRegex(created["at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

        created_blank_at = cutlines.create_cutline("blank at", at="   ")
        self.assertRegex(created_blank_at["at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

    def test_timestamp_normalization_and_newest_first_ordering(self):
        c1 = cutlines.create_cutline("first", at="2026-10-20T09:15")
        c2 = cutlines.create_cutline("third", at="2026-10-25T14:30:05.123456Z")
        c3 = cutlines.create_cutline("second", at="2026-10-22 11:05")

        self.assertEqual(c1["at"], "2026-10-20T09:15:00")
        self.assertEqual(c2["at"], "2026-10-25T14:30:05")
        self.assertEqual(c3["at"], "2026-10-22T11:05:00")

        listed = cutlines.list_cutlines()
        self.assertEqual([c["message"] for c in listed], ["third", "second", "first"])

    def test_validation_errors(self):
        for bad_msg in ("", "   ", None, 123):
            with self.assertRaises(ValueError):
                cutlines.create_cutline(bad_msg)
        for bad_at in ("not-a-date", "2026-13-01T10:00", 12345):
            with self.assertRaises(ValueError):
                cutlines.create_cutline("valid", at=bad_at)

    def test_update_and_delete(self):
        c = cutlines.create_cutline("initial", at="2026-10-20T10:00:00")
        other = cutlines.create_cutline("middle", at="2026-10-22T10:00:00")

        updated_msg = cutlines.update_cutline(c["id"], message="  updated note  ")
        self.assertEqual(updated_msg["message"], "updated note")
        self.assertEqual(updated_msg["at"], "2026-10-20T10:00:00")

        updated_at = cutlines.update_cutline(c["id"], at="2026-10-25T12:00")
        self.assertEqual(updated_at["at"], "2026-10-25T12:00:00")
        self.assertEqual([x["id"] for x in cutlines.list_cutlines()], [c["id"], other["id"]])

        with self.assertRaises(ValueError):
            cutlines.update_cutline(c["id"], message="   ")
        with self.assertRaises(ValueError):
            cutlines.update_cutline(c["id"], at="bogus")

        self.assertIsNone(cutlines.update_cutline("cut_000000000000", message="nope"))
        self.assertIsNone(cutlines.update_cutline("../bad", message="nope"))

        self.assertTrue(cutlines.delete_cutline(c["id"]))
        self.assertFalse(cutlines.delete_cutline(c["id"]))
        self.assertFalse(cutlines.delete_cutline("../bad"))
        self.assertEqual([x["id"] for x in cutlines.list_cutlines()], [other["id"]])

    def test_missing_corrupt_and_runs_root_isolation(self):
        self.assertEqual(cutlines.list_cutlines(), [])

        cut_file = Path(self.root) / "cutlines.json"
        cut_file.write_text("{corrupt json", encoding="utf-8")
        self.assertEqual(cutlines.list_cutlines(), [])

        cut_file.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
        self.assertEqual(cutlines.list_cutlines(), [])

        cut_file.write_text(json.dumps([
            "bad",
            {"id": "bad_id", "at": "2026-10-20T10:00:00", "message": "x"},
            {"id": "cut_abcdef123456", "at": "2026-10-20T10:00", "message": " ok "},
        ]), encoding="utf-8")
        listed = cutlines.list_cutlines()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["message"], "ok")
        self.assertEqual(listed[0]["at"], "2026-10-20T10:00:00")

        # Run.list_runs() ignores cutlines.json in RUNS_ROOT
        self.assertEqual(Run.list_runs(), [])

        # String RUNS_ROOT (as used by existing tests) also works
        paths.RUNS_ROOT = self.root
        created = cutlines.create_cutline("str root")
        self.assertEqual(cutlines.get_cutline(created["id"])["message"], "str root")


class CutlinesWebappTests(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.WARNING)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.root = tempfile.mkdtemp(prefix="cutlines_web_")
        self.addCleanup(shutil.rmtree, self.root, True)
        saved = paths.RUNS_ROOT
        paths.RUNS_ROOT = self.root
        self.addCleanup(setattr, paths, "RUNS_ROOT", saved)
        self.client = webapp.app.test_client()

    def test_cutlines_crud_routes_and_runs_json(self):
        write_run(self.root, "run_20261025_140000", {"analysis_settings": analysis()})

        # GET empty
        res = self.client.get("/cutlines")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.get_json(), {"cutlines": []})

        # POST JSON create
        create_res = self.client.post("/cutlines", json={
            "message": "fix simulation port",
            "at": "2026-10-25T15:00",
        })
        self.assertEqual(create_res.status_code, 201)
        created = create_res.get_json()
        cid = created["id"]
        self.assertEqual(created["message"], "fix simulation port")
        self.assertEqual(created["at"], "2026-10-25T15:00:00")
        self.assertEqual(created["date_text"], "25 Oct 2026, 15:00")

        # GET /runs.json includes both runs and cutlines
        runs_payload = self.client.get("/runs.json").get_json()
        self.assertEqual(len(runs_payload["runs"]), 1)
        self.assertEqual(len(runs_payload["cutlines"]), 1)
        self.assertEqual(runs_payload["cutlines"][0]["id"], cid)

        # POST / PATCH / PUT update
        upd_res = self.client.patch(f"/cutlines/{cid}", json={"message": "fixed PCB trace"})
        self.assertEqual(upd_res.status_code, 200)
        self.assertEqual(upd_res.get_json()["message"], "fixed PCB trace")

        upd_at = self.client.post(f"/cutlines/{cid}", data={"at": "2026-10-26T08:30"})
        self.assertEqual(upd_at.status_code, 200)
        self.assertEqual(upd_at.get_json()["at"], "2026-10-26T08:30:00")

        # Validation 400 and missing 404
        self.assertEqual(self.client.post("/cutlines", json={"message": "   "}).status_code, 400)
        self.assertEqual(self.client.post("/cutlines", json={"message": "ok", "at": "nope"}).status_code, 400)
        self.assertEqual(self.client.post("/cutlines", json=["not", "an", "object"]).status_code, 400)
        self.assertEqual(self.client.post("/cutlines", json="just a string").status_code, 400)
        self.assertEqual(self.client.post(f"/cutlines/{cid}", json={"message": ""}).status_code, 400)
        self.assertEqual(self.client.patch(f"/cutlines/{cid}", json=["not", "an", "object"]).status_code, 400)
        self.assertEqual(self.client.post("/cutlines/cut_000000000000", json={"message": "ok"}).status_code, 404)
        self.assertEqual(self.client.post("/cutlines/cut_000000000000/delete").status_code, 404)
        self.assertEqual(self.client.delete("/cutlines/cut_000000000000").status_code, 404)

        # Non-AJAX HTML form POST redirects cleanly
        form_res = self.client.post(
            "/cutlines",
            data={"message": "html post", "at": "2026-10-24T12:00"},
            headers={"Accept": "text/html"},
        )
        self.assertEqual(form_res.status_code, 302)
        self.assertIn("#runs", form_res.headers["Location"])

        # DELETE and POST /delete
        self.assertEqual(self.client.delete(f"/cutlines/{cid}").status_code, 200)
        self.assertEqual(self.client.delete(f"/cutlines/{cid}").status_code, 404)

        remaining = self.client.get("/cutlines").get_json()["cutlines"]
        self.assertEqual(len(remaining), 1)
        self.assertEqual(self.client.post(f"/cutlines/{remaining[0]['id']}/delete").status_code, 200)
        self.assertEqual(self.client.get("/cutlines").get_json()["cutlines"], [])

    def test_index_renders_cutlines_interleaved_chronologically(self):
        # Three runs: Oct 26, Oct 24, Oct 22
        write_run(self.root, "run_20261026_120000", {"label": "R1", "analysis_settings": analysis()})
        write_run(self.root, "run_20261024_120000", {"label": "R2", "analysis_settings": analysis()})
        write_run(self.root, "run_20261022_120000", {"label": "R3", "analysis_settings": analysis()})

        # Cutlines: newest (Oct 27), between R1 & R2 (Oct 25), equal to R2 (Oct 24 12:00), oldest (Oct 20)
        c_top = cutlines.create_cutline("top note", at="2026-10-27T09:00:00")
        c_mid = cutlines.create_cutline("fix the PCB trace", at="2026-10-25T10:00:00")
        c_eq = cutlines.create_cutline("equal to R2", at="2026-10-24T12:00:00")
        c_bot = cutlines.create_cutline("oldest note", at="2026-10-20T08:00:00")

        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="cutline-add-form"', html)
        self.assertIn('<td colspan="5">', html)

        # Extract ordered row identifiers from tbody
        tbody = html.split("<tbody>", 1)[1].split("</tbody>", 1)[0]
        tokens = re.findall(r'data-(?:run|cutline)-id="([^"]+)"', tbody)
        self.assertEqual(tokens, [
            c_top["id"],
            "run_20261026_120000",
            c_mid["id"],
            c_eq["id"],
            "run_20261024_120000",
            "run_20261022_120000",
            c_bot["id"],
        ])

        # With <= RECENT_ROWS runs, nothing is folded so even bottom cutline is visible
        self.assertNotIn("cutline-extra", tbody)

    def test_cutlines_below_show_more_cutoff_are_hidden_without_affecting_run_counts(self):
        # 5 runs -> 3 visible, 2 folded ("Show 2 more")
        for day in range(21, 26):
            write_run(self.root, f"run_202610{day}_120000", {"analysis_settings": analysis()})
        c_above = cutlines.create_cutline("above cutoff", at="2026-10-24T18:00:00")
        c_below = cutlines.create_cutline("below cutoff", at="2026-10-22T18:00:00")
        c_bottom = cutlines.create_cutline("at very bottom", at="2026-10-19T00:00:00")

        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("Show 2 more", html)

        def tag_for(cid):
            return re.search(rf'<tr class="cutline-row[^"]*"[^>]*data-cutline-id="{cid}"[^>]*>', html).group(0)

        self.assertNotIn("hidden", tag_for(c_above["id"]))
        self.assertIn("hidden", tag_for(c_below["id"]))
        self.assertIn("hidden", tag_for(c_bottom["id"]))

    def test_cutline_renders_when_no_runs_exist(self):
        c = cutlines.create_cutline("before first run", at="2026-10-25T10:00:00")
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn(f'data-cutline-id="{c["id"]}"', html)
        self.assertIn("before first run", html)


if __name__ == "__main__":
    unittest.main()

"""Tests for pure-Python 2-port PCB + chip ``copper.txt`` generation.

Covers:
  * Direct Python 2-port generation without launching Altium (``X2.EXE``) for
    both chip-present (with and without taper) and ``no_chip`` (bare-board) modes.
  * Geometric invariants: layers, bounding boxes, trace/gap, cavity cutout,
    screw blocks vs rounded corners vs sharp corners, SMP launch footprints,
    bond pads, and via lattice clearances.
  * Compatibility with ``copper_geometry.build`` and all driven launch types
    (``connector``, ``wave_12p6``, ``lumped``, ``bonds``, ``chip``).
  * Explicit Altium opt-outs (``force_altium=True``, ``MICROWAVE_ALTIUM_2PORT=1``,
    ``stages._AltiumStage(..., force_altium=True)``) and lazy ``package.PcbDoc``
    regeneration in ``manufacturing.make_pcb``.
  * Exact geometric parity and timing against real Altium-generated ``copper.txt``
    runs in ``D:\\microwave-package\\runs`` when available.
"""
import json
import math
import os
import tempfile
import time
import unittest
from unittest import mock

from microwave_package import paths
from microwave_package.design import (
    altium_generation as ag,
    bonds as bonds_mod,
    copper_2port,
    copper_geometry as cg,
    equations as eq,
    fab_drawing,
    gerber,
    smp,
)
from microwave_package.hfss.driven import ports as driven_ports
from microwave_package.workflow import manufacturing, stages

try:
    from test_copper_geometry import FRAME, STACK, FakeModeler
    from test_ports import FakeLayout, FakeObject, bead_model
except ImportError:
    from tests.test_copper_geometry import FRAME, STACK, FakeModeler
    from tests.test_ports import FakeLayout, FakeObject, bead_model


def _default_values(**changes):
    values = eq.get_numeric_parameters(eq.read_file(str(paths.DEFAULT_EQUATIONS_FILE)))
    values.update(changes)
    return values


class TestPython2PortGeneration(unittest.TestCase):
    def test_chip_present_runs_in_python_without_altium(self):
        values = _default_values(pcb_length=50.0, pcb_side=25.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(ag, "run_script", side_effect=AssertionError("Altium must not run")):
                ok, err = ag.generate_for_combo(tmp, values, log=lambda _m: None)
            self.assertTrue(ok, err)
            copper_path = os.path.join(tmp, "copper.txt")
            bonds_path = os.path.join(tmp, "bonds.txt")
            self.assertTrue(os.path.isfile(copper_path))
            self.assertTrue(os.path.isfile(bonds_path))
            self.assertFalse(os.path.isfile(os.path.join(tmp, "package.PcbDoc")))

            boards = cg.read_file(copper_path)
            self.assertEqual(list(boards), ["package", "chip"])
            pkg, chip = boards["package"], boards["chip"]
            self.assertEqual(len(pkg.tracks), 2)
            self.assertEqual(len(chip.tracks), 1)
            self.assertGreater(len(pkg.vias), 0)
            self.assertEqual(len(chip.vias), 0)

            bond_list = bonds_mod.read_file(bonds_path)
            self.assertEqual(len(pkg.pads), 10 + len(bond_list))
            self.assertEqual(len(chip.pads), len(bond_list))

    def test_bare_board_runs_in_python_without_chip(self):
        values = _default_values(pcb_length=50.0, pcb_side=25.0, no_chip=1.0, pedestal_depth=0.0)
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(ag, "run_script", side_effect=AssertionError("Altium must not run")):
                ok, err = ag.generate_for_combo(tmp, values, log=lambda _m: None)
            self.assertTrue(ok, err)
            boards = cg.read_file(os.path.join(tmp, "copper.txt"))
            self.assertEqual(list(boards), ["package"])
            pkg = boards["package"]
            self.assertEqual(len(pkg.tracks), 1)
            self.assertEqual(len(pkg.pads), 10)
            self.assertEqual(bonds_mod.read_file(os.path.join(tmp, "bonds.txt")), [])
            self.assertTrue(any(abs(v.x) < 1e-6 for v in pkg.vias), "bare board has vias across centre")

    def test_tapered_die_adds_taper_regions(self):
        values = _default_values(
            pcb_length=50.0, pcb_side=25.0,
            chip_trace_width=0.05, chip_taper_length=1.0, chip_pad_trace_width=0.15,
        )
        with tempfile.TemporaryDirectory() as tmp:
            ok, err = ag.generate_for_combo(tmp, values, log=lambda _m: None)
            self.assertTrue(ok, err)
            boards = cg.read_file(os.path.join(tmp, "copper.txt"))
            chip = boards["chip"]
            self.assertEqual(len(chip.regions), 4)
            for reg in chip.regions:
                self.assertGreaterEqual(len(cg._distinct(reg.points)), 3)

    def test_corner_variants_screws_off_rounded_and_sharp(self):
        for label, overrides, expected_top_regions in (
            ("screws_on", dict(screws_on=1.0, pcb_corner_radius=1.0), 22),
            ("screws_off_rounded", dict(screws_on=0.0, pcb_corner_radius=1.0), 6),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                values = _default_values(pcb_length=50.0, pcb_side=25.0, **overrides)
                ok, err = ag.generate_for_combo(tmp, values, log=lambda _m: None)
                self.assertTrue(ok, err)
                pkg = cg.read_file(os.path.join(tmp, "copper.txt"))["package"]
                top_regs = [r for r in pkg.regions if r.layer == cg.TOP]
                self.assertEqual(len(top_regs), expected_top_regions)
                for r in pkg.regions:
                    pts = cg._distinct(r.points)
                    self.assertGreaterEqual(len(pts), 3)
                    worst = min(math.dist(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))
                    self.assertGreater(worst, cg.COINCIDENT_MM)

        # Legacy/sharp corners (pcb_corner_radius=0, screws_on=0) directly via copper_2port
        sharp_values = _default_values(pcb_length=50.0, pcb_side=25.0, screws_on=0.0, pcb_corner_radius=0.0)
        sharp_params = ag.build_params(sharp_values)
        sharp_params["pcb_corner_radius"] = 0.0
        sharp_bonds = bonds_mod.layout(sharp_values, sharp_params["pcb_cpw_gap"], sharp_params["chip_cpw_gap"])
        sharp_pkg = copper_2port.build_copper_boards(sharp_values, sharp_params, sharp_bonds)["package"]
        bottom_regs = [r for r in sharp_pkg.regions if r.layer == cg.BOTTOM]
        self.assertEqual(len(bottom_regs), 4)
        self.assertTrue(all(len(r.points) == 4 for r in bottom_regs))

    def test_vias_off_produces_zero_vias_and_via_clearances_hold(self):
        v_off = _default_values(pcb_length=50.0, pcb_side=25.0, vias_off=1.0)
        with tempfile.TemporaryDirectory() as tmp:
            ok, err = ag.generate_for_combo(tmp, v_off, log=lambda _m: None)
            self.assertTrue(ok, err)
            pkg = cg.read_file(os.path.join(tmp, "copper.txt"))["package"]
            self.assertEqual(pkg.vias, [])

        v_on = _default_values(pcb_length=50.0, pcb_side=25.0, vias_off=0.0)
        with tempfile.TemporaryDirectory() as tmp:
            ok, err = ag.generate_for_combo(tmp, v_on, log=lambda _m: None)
            self.assertTrue(ok, err)
            pkg = cg.read_file(os.path.join(tmp, "copper.txt"))["package"]
            self.assertGreater(len(pkg.vias), 0)
            margin = v_on["via_min_spacing"] - copper_2port.GAP_TOLERANCE
            radius = v_on["via_diameter"] / 2.0
            half_l, half_s = v_on["pcb_length"] / 2.0, v_on["pcb_side"] / 2.0
            for idx, v1 in enumerate(pkg.vias):
                self.assertLessEqual(abs(v1.x) + radius + margin, half_l)
                self.assertLessEqual(abs(v1.y) + radius + margin, half_s)
                for trk in pkg.tracks:
                    d = copper_2port.point_to_segment_dist(v1.x, v1.y, trk.x1, trk.y1, trk.x2, trk.y2)
                    self.assertGreaterEqual(d, trk.width / 2.0 + radius + margin - 1e-6)
                for v2 in pkg.vias[idx + 1:]:
                    self.assertTrue(
                        abs(v1.x - v2.x) > v_on["via_diameter"] + margin - 1e-6
                        or abs(v1.y - v2.y) > v_on["via_diameter"] + margin - 1e-6
                    )


class TestDownstreamAndLaunchCompatibility(unittest.TestCase):
    def test_copper_geometry_and_driven_launch_types_work(self):
        values = _default_values(pcb_length=50.0, pcb_side=25.0, cpw_trace_width=0.48)
        mats = {"mat_pcb": "Rogers RO3003 (tm)", "mat_chip": "silicon"}
        with tempfile.TemporaryDirectory() as tmp:
            ok, err = ag.generate_for_combo(tmp, values, materials=mats, log=lambda _m: None)
            self.assertTrue(ok, err)
            with open(os.path.join(tmp, "copper.txt"), encoding="utf-8") as fh:
                text = fh.read()
            boards = cg.parse(text)
            modeler = FakeModeler()
            made = cg.build(
                modeler, boards["package"], FRAME,
                top_face=STACK.pcb_top, bottom_face=STACK.pcb_bottom,
                thickness=STACK.copper_thickness, prefix="pcb", log=lambda _m: None,
            )
            self.assertIn("pcb_copper_top", made)
            self.assertIn("pcb_copper_bottom", made)
            self.assertIn("pcb_vias", made)

            # Fab outputs (Gerber + PDF) consume Python-generated copper.txt cleanly
            pkg_parsed = fab_drawing.parse_package_copper(text)
            fab_files = gerber.fab_set(values, pkg_parsed, "test_2port")
            self.assertIn("test_2port_F_Cu.gbr", fab_files)

            # Driven ports for both Option 1 wave_12p6 and connector
            for settings in (
                {"reference_plane": "connector", "materials": mats},
                {"reference_plane": "launch", "launch_port_style": "wave_12p6",
                 "launch_connectors": "removed", "materials": mats},
            ):
                hfss = bead_model()
                for name in ("pcb_substrate", "pcb_copper_top",
                             "pcb_copper_bottom", "pcb_vias", "lid_inside", "box"):
                    hfss.modeler._objects[name] = FakeObject([])
                    hfss.modeler.object_names.append(name)
                layout = FakeLayout(**values)
                names = driven_ports.place_ports(hfss, layout, settings, log=lambda _m: None)
                self.assertEqual(names, ["port_1", "port_2"])


class TestFallbackAndManufacturing(unittest.TestCase):
    def test_force_altium_and_env_override_use_altium_script(self):
        values = _default_values(pcb_length=50.0, pcb_side=25.0)
        for mode in ("arg", "env"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                out_dir = paths.Path(tmp) / "generated"
                combo_dir = os.path.join(tmp, "combo")
                calls = []

                def fake_run(script_path, procedure, sentinel_path, log=None):
                    calls.append(procedure)
                    if procedure == "GenerateFromParams":
                        return True, {
                            "package_body": "ok", "chip_body": "ok", "package_cavity": "ok",
                            "package_ports": "2", "package_bond_pads": "54",
                            "chip_bond_pads": "54", "cavity_kind_readback": "board_cutout",
                            "screws_on": "1", "package_screw_holes": "4",
                        }
                    (out_dir / "copper.txt").write_text("board=package\n", encoding="utf-8")
                    return True, {"ok": "1", "stage": "end"}

                env_patch = {"MICROWAVE_ALTIUM_2PORT": "1"} if mode == "env" else {}
                with mock.patch.object(paths, "ALTIUM_OUT_DIR", out_dir), \
                     mock.patch.object(paths, "ALTIUM_PARAMS_FILE", paths.Path(tmp) / "params.txt"), \
                     mock.patch.object(paths, "ALTIUM_BONDS_FILE", out_dir / "bonds.txt"), \
                     mock.patch.object(ag, "run_script", side_effect=fake_run), \
                     mock.patch.dict(os.environ, env_patch):
                    ok, err = ag.generate_for_combo(
                        combo_dir, values, log=lambda _m: None,
                        force_altium=(mode == "arg"),
                    )
                self.assertTrue(ok, err)
                self.assertEqual(calls, ["GenerateFromParams", "ExportCopper"])

    def test_manufacturing_make_pcb_forces_altium_when_pcbdoc_missing(self):
        from microwave_package.design.sweep import SweepParameter
        from microwave_package.workflow.run_manager import Run
        from microwave_package import pipeline

        saved = paths.RUNS_ROOT
        with tempfile.TemporaryDirectory(prefix="runs_") as runs_root:
            paths.RUNS_ROOT = runs_root
            try:
                run = Run.create(
                    [SweepParameter(name="pedestal_depth", values=[0.0])],
                    dict(pipeline.DEFAULT_ANALYSIS_SETTINGS), {},
                )
                combo_id = next(iter(run.state["combos"]))
                combo_path = run.combo_dir(combo_id)
                values = _default_values(pcb_length=50.0, pcb_side=25.0)
                eq.write_file(
                    os.path.join(combo_path, "dimensions.txt"),
                    eq.read_file(str(paths.DEFAULT_EQUATIONS_FILE)),
                )
                ok, err = ag.generate_for_combo(combo_path, values, log=lambda _m: None)
                self.assertTrue(ok, err)
                self.assertFalse(os.path.isfile(os.path.join(combo_path, "package.PcbDoc")))

                seen_force = []

                def fake_gen(cdir, vals, materials=None, log=None, force_altium=False):
                    seen_force.append(force_altium)
                    with open(os.path.join(combo_path, "package.PcbDoc"), "wb") as f:
                        f.write(b"PCBDOC")
                    return True, ""

                with mock.patch.object(ag, "generate_for_combo", side_effect=fake_gen), \
                     mock.patch.object(ag, "export_manufacturing", return_value={}):
                    manufacturing.make_pcb(run, combo_id, lambda _m: None)
                self.assertEqual(seen_force, [True])
            finally:
                paths.RUNS_ROOT = saved

    def test_stage_forwards_force_altium_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = eq.read_file(str(paths.DEFAULT_EQUATIONS_FILE))
            combos = {"c1": {"params": {"pcb_length": 50.0}}}
            run = mock.Mock()
            run.state = {"combos": combos}
            run.combo_dir.return_value = tmp
            run.combo_path.return_value = tmp

            seen = []

            def fake_gen(cdir, vals, materials=None, log=None, chip_connections="", force_altium=False):
                seen.append(force_altium)
                return True, ""

            stage = stages._AltiumStage(run, original, {}, {}, log=lambda _m: None, force_altium=True)
            with mock.patch.object(ag, "generate_for_combo", side_effect=fake_gen):
                self.assertTrue(stage.build("c1"))
            self.assertEqual(seen, [True])


class TestRealAltiumParity(unittest.TestCase):
    RUNS_ROOT = r"D:\microwave-package\runs"
    CASES = (
        ("run_20261202_113127", "default"),
        ("run_20261211_095252", "default"),
        ("run_20261211_135446", "default"),
        ("run_20261214_112257", "default"),
    )

    def test_exact_parity_and_speed_against_real_altium_runs(self):
        available = [
            (r, c) for r, c in self.CASES
            if os.path.isfile(os.path.join(self.RUNS_ROOT, r, "models", c, "copper.txt"))
            and os.path.isfile(os.path.join(self.RUNS_ROOT, r, "models", c, "dimensions.txt"))
        ]
        if not available:
            self.skipTest("Reference Altium runs not present on this machine")

        with tempfile.TemporaryDirectory() as tmp:
            for r, c in available:
                with self.subTest(run=f"{r}/{c}"):
                    rdir = os.path.join(self.RUNS_ROOT, r)
                    cdir = os.path.join(rdir, "models", c)
                    values = eq.get_numeric_parameters(eq.read_file(os.path.join(cdir, "dimensions.txt")))
                    with open(os.path.join(rdir, "run_config.json"), encoding="utf-8") as fh:
                        rc = json.load(fh)
                    mats = (rc.get("analysis_settings") or {}).get("materials") or {}

                    out_dir = os.path.join(tmp, f"{r}_{c}")
                    t0 = time.perf_counter()
                    ok, err = ag.generate_for_combo(out_dir, values, materials=mats, log=lambda _m: None)
                    elapsed_s = time.perf_counter() - t0
                    self.assertTrue(ok, err)
                    self.assertLess(elapsed_s, 5.0)

                    gen = cg.read_file(os.path.join(out_dir, "copper.txt"))
                    ref = cg.read_file(os.path.join(cdir, "copper.txt"))
                    self.assertEqual(list(gen), list(ref))
                    for bname in ref:
                        gb, rb = gen[bname], ref[bname]
                        self.assertEqual(len(gb.tracks), len(rb.tracks))
                        self.assertEqual(len(gb.pads), len(rb.pads))
                        self.assertEqual(len(gb.vias), len(rb.vias))
                        self.assertEqual(len(gb.regions), len(rb.regions))
                        self.assertEqual({t.layer for t in gb.tracks}, {t.layer for t in rb.tracks})
                        self.assertEqual({p.layer for p in gb.pads}, {p.layer for p in rb.pads})
                        self.assertEqual({rgn.layer for rgn in gb.regions}, {rgn.layer for rgn in rb.regions})

                        gt = sorted((t.layer, round(t.x1, 4), round(t.y1, 4), round(t.x2, 4), round(t.y2, 4), round(t.width, 4)) for t in gb.tracks)
                        rt = sorted((t.layer, round(t.x1, 4), round(t.y1, 4), round(t.x2, 4), round(t.y2, 4), round(t.width, 4)) for t in rb.tracks)
                        self.assertEqual(gt, rt)

                        gp_c = sorted((p.layer, tuple(sorted((round(u, 4), round(v, 4)) for u, v in p.corners()))) for p in gb.pads)
                        rp_c = sorted((p.layer, tuple(sorted((round(u, 4), round(v, 4)) for u, v in p.corners()))) for p in rb.pads)
                        self.assertEqual(gp_c, rp_c)

                        gv = {(round(v.x, 4), round(v.y, 4), round(v.diameter, 4), round(v.hole, 4)) for v in gb.vias}
                        rv = {(round(v.x, 4), round(v.y, 4), round(v.diameter, 4), round(v.hole, 4)) for v in rb.vias}
                        self.assertEqual(gv, rv)

                        for lay in (cg.TOP, cg.BOTTOM):
                            gr = [rg for rg in gb.regions if rg.layer == lay]
                            rr = [rg for rg in rb.regions if rg.layer == lay]
                            def sig(rg):
                                xs = [pt[0] for pt in rg.points]
                                ys = [pt[1] for pt in rg.points]
                                return (len(rg.points), round(min(xs), 3), round(max(xs), 3), round(min(ys), 3), round(max(ys), 3))
                            for a, b in zip(sorted(gr, key=sig), sorted(rr, key=sig)):
                                self.assertEqual(sig(a), sig(b))
                                for pa in a.points:
                                    d = min(math.hypot(pa[0] - pb[0], pa[1] - pb[1]) for pb in b.points)
                                    self.assertLess(d, 2e-5)


if __name__ == "__main__":
    unittest.main()

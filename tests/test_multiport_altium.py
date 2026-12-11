"""Tests for 4-sided 6-port and 8-port Altium PCB generation.

Covers:
  * Parameter & `ports.txt` sidecar table generation and round-trip parsing.
  * Delegation to `design.smp.port_layout` when present (single source of truth).
  * 2D geometry invariants for 6-port and 8-port boards (36x36, 40x40, 50x36,
    bare board, screws on/off): trace angles (0/45/90 deg), non-self-intersecting
    hole-free CCW top ground sectors, anti-pad/trace/cavity/screw clearances,
    chip launch stubs + notched ground, and flanking via fences + 2D stitching.
  * DelphiScript template resolution, syntax guards, and arity checks for
    `GenerateFromParams.pas` and `VerifyGenerated.pas`.
  * 100% backwards compatibility for `port_count=2`.

Run: python -m unittest tests.test_multiport_altium
"""
import math
import os
import re
import tempfile
import unittest
from dataclasses import dataclass
from unittest import mock

from microwave_package import paths
from microwave_package.design import altium_generation as ag
from microwave_package.design import constraints, equations as eq, smp


def default_values(**changes):
    values = eq.get_numeric_parameters(eq.read_file(str(paths.DEFAULT_EQUATIONS_FILE)))
    values.update(changes)
    return values


def _strip_pascal_comments(text: str) -> str:
    return re.sub(r"\{[^}]*\}", " ", text)


def _segments_intersect(a, b, c, d, eps=1e-9) -> bool:
    """True if closed segments ab and cd properly intersect (excluding shared endpoints)."""
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1 = orient(a, b, c)
    o2 = orient(a, b, d)
    o3 = orient(c, d, a)
    o4 = orient(c, d, b)
    if (o1 > eps and o2 < -eps or o1 < -eps and o2 > eps) and (
        o3 > eps and o4 < -eps or o3 < -eps and o4 > eps
    ):
        return True
    return False


def _polygon_is_simple(pts) -> bool:
    n = len(pts)
    if n < 3:
        return False
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            c, d = pts[j], pts[(j + 1) % n]
            if _segments_intersect(a, b, c, d):
                return False
    return True


def _point_in_polygon(x: float, y: float, pts) -> bool:
    inside = False
    n = len(pts)
    j = n - 1
    for i in range(n):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / (yj - yi) + xi
        ):
            inside = not inside
        j = i
    return inside


def _point_in_any(x: float, y: float, regions) -> bool:
    return any(_point_in_polygon(x, y, poly) for poly in regions)


class TestMultiPortSidecar(unittest.TestCase):
    def test_six_port_placements_match_contract(self):
        values = default_values(port_count=6, pcb_length=50.0, pcb_side=36.0, port_pitch=8.0)
        params = ag.build_params(values)
        self.assertEqual(params["port_pitch"], 8.0)
        plan = ag.build_ports_plan(values, params)

        self.assertEqual(plan["port_count"], 6)
        ports = plan["ports"]
        self.assertEqual([p.designator for p in ports], ["J1", "J2", "J3", "J4", "J5", "J6"])
        self.assertEqual([p.side for p in ports], ["-x", "+x", "-y", "-y", "+y", "+y"])
        self.assertEqual([p.angle_deg for p in ports], [90.0, 270.0, 180.0, 180.0, 0.0, 0.0])

        # Normal origin distance: H_n - port_space + OUTER_V (OUTER_V = -2.6)
        ox_x = 25.0 - 6.0 + smp.OUTER_V
        ox_y = 18.0 - 6.0 + smp.OUTER_V
        self.assertAlmostEqual(ports[0].x, -ox_x, places=6)
        self.assertAlmostEqual(ports[0].y, 0.0, places=6)
        self.assertAlmostEqual(ports[1].x, +ox_x, places=6)
        self.assertAlmostEqual(ports[1].y, 0.0, places=6)
        self.assertAlmostEqual(ports[2].x, -4.0, places=6)
        self.assertAlmostEqual(ports[2].y, -ox_y, places=6)
        self.assertAlmostEqual(ports[3].x, +4.0, places=6)
        self.assertAlmostEqual(ports[3].y, -ox_y, places=6)
        self.assertAlmostEqual(ports[4].x, -4.0, places=6)
        self.assertAlmostEqual(ports[4].y, +ox_y, places=6)
        self.assertAlmostEqual(ports[5].x, +4.0, places=6)
        self.assertAlmostEqual(ports[5].y, +ox_y, places=6)

    def test_eight_port_placements_match_contract(self):
        values = default_values(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)
        params = ag.build_params(values)
        plan = ag.build_ports_plan(values, params)

        self.assertEqual(plan["port_count"], 8)
        ports = plan["ports"]
        self.assertEqual([p.designator for p in ports], [f"J{i}" for i in range(1, 9)])
        self.assertEqual([p.side for p in ports], ["-x", "-x", "+x", "+x", "-y", "-y", "+y", "+y"])
        self.assertEqual([p.angle_deg for p in ports], [90.0, 90.0, 270.0, 270.0, 180.0, 180.0, 0.0, 0.0])

        # Every side has paired +/-P/2 tangential coordinates.
        self.assertAlmostEqual(ports[0].y, -4.0, places=6)
        self.assertAlmostEqual(ports[1].y, +4.0, places=6)
        self.assertAlmostEqual(ports[2].y, -4.0, places=6)
        self.assertAlmostEqual(ports[3].y, +4.0, places=6)
        self.assertAlmostEqual(ports[4].x, -4.0, places=6)
        self.assertAlmostEqual(ports[5].x, +4.0, places=6)
        self.assertAlmostEqual(ports[6].x, -4.0, places=6)
        self.assertAlmostEqual(ports[7].x, +4.0, places=6)

    def test_ports_file_round_trips_losslessly(self):
        values = default_values(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)
        params = ag.build_params(values)
        plan = ag.build_ports_plan(values, params)

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "ports.txt")
            ag.write_ports_file(path, plan)
            parsed = ag.read_ports_file(path)

        self.assertEqual(parsed["port_count"], 8)
        self.assertEqual([p["designator"] for p in parsed["ports"]], [f"J{i}" for i in range(1, 9)])
        self.assertEqual(len(parsed["package_traces"]), len(plan["package_traces"]))
        self.assertEqual(len(parsed["package_regions"]), len(plan["package_regions"]))
        self.assertEqual(len(parsed["chip_traces"]), len(plan["chip_traces"]))
        self.assertEqual(len(parsed["chip_regions"]), len(plan["chip_regions"]))
        self.assertEqual(len(parsed["shield_vias"]), len(plan["shield_vias"]))
        self.assertEqual(len(parsed["stitch_vias"]), len(plan["stitch_vias"]))
        for a, b in zip(parsed["ports"], plan["ports"]):
            self.assertAlmostEqual(a["x"], b.x, places=5)
            self.assertAlmostEqual(a["y"], b.y, places=5)
            self.assertAlmostEqual(a["angle_deg"], b.angle_deg, places=5)

    def test_delegates_to_smp_port_layout_when_available(self):
        values = default_values(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)
        expected = ag._fallback_port_layout(values)
        calls = []

        def fake_port_layout(v):
            calls.append(v)
            return expected

        with mock.patch.object(smp, "port_layout", fake_port_layout, create=True):
            got = ag._get_port_layout(values)
        self.assertEqual(len(calls), 1)
        self.assertEqual(got, expected)

    def test_board_fingerprint_distinguishes_port_count_and_pitch(self):
        v2 = default_values(port_count=2, pcb_length=40.0, pcb_side=40.0)
        v6_a = default_values(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)
        v6_b = default_values(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=10.0)
        v8 = default_values(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)

        fp2 = ag.board_fingerprint(v2)
        fp6a = ag.board_fingerprint(v6_a)
        fp6b = ag.board_fingerprint(v6_b)
        fp8 = ag.board_fingerprint(v8)
        self.assertEqual(len({fp2, fp6a, fp6b, fp8}), 4)

    def test_missing_features_reports_multiport_failures_and_passes_valid_n(self):
        good = {
            "package_body": "ok",
            "chip_body": "ok",
            "package_cavity": "ok",
            "package_ports": "8",
            "package_bond_pads": "80",
            "chip_bond_pads": "80",
            "cavity_kind_readback": "board_cutout",
        }
        self.assertEqual(ag._missing_features(good), "")
        self.assertEqual(ag._missing_features(dict(good, package_ports="6")), "")
        for bad in ("NO_PORTS_FILE", "FAIL", "0"):
            with self.subTest(bad=bad):
                msg = ag._missing_features(dict(good, package_ports=bad))
                self.assertIn("connector", msg)

    def test_generate_for_combo_writes_and_copies_ports_txt_for_multiport_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = paths.Path(tmp) / "generated"
            combo6 = os.path.join(tmp, "combo6")
            combo2 = os.path.join(tmp, "combo2")

            def fake_run_script(script_path, procedure, sentinel_path, log=None):
                if procedure == "GenerateFromParams":
                    return True, {
                        "package_body": "ok",
                        "chip_body": "ok",
                        "package_cavity": "ok",
                        "package_ports": "6",
                        "package_bond_pads": "60",
                        "chip_bond_pads": "60",
                        "cavity_kind_readback": "board_cutout",
                        "screws_on": "1",
                        "package_screw_holes": "4",
                    }
                (out_dir / "copper.txt").write_text("board=package\n", encoding="utf-8")
                return True, {"ok": "1", "stage": "end"}

            with mock.patch.object(paths, "ALTIUM_OUT_DIR", out_dir), \
                 mock.patch.object(paths, "ALTIUM_PARAMS_FILE", paths.Path(tmp) / "params.txt"), \
                 mock.patch.object(paths, "ALTIUM_BONDS_FILE", out_dir / "bonds.txt"), \
                 mock.patch.object(constraints, "check_layout", return_value=None), \
                 mock.patch.object(ag, "run_script", side_effect=fake_run_script):
                ok6, err6 = ag.generate_for_combo(
                    combo6,
                    default_values(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0),
                )
                self.assertTrue(ok6, err6)
                self.assertTrue(os.path.isfile(os.path.join(combo6, "ports.txt")))
                self.assertEqual(ag.read_ports_file(os.path.join(combo6, "ports.txt"))["port_count"], 6)

                # copy_layout also copies ports.txt
                combo6_copy = os.path.join(tmp, "combo6_copy")
                self.assertTrue(ag.copy_layout(combo6, combo6_copy))
                self.assertTrue(os.path.isfile(os.path.join(combo6_copy, "ports.txt")))

                # Switching back to port_count=2 removes stale ports.txt
                ok2, err2 = ag.generate_for_combo(combo2, default_values(port_count=2))
                self.assertTrue(ok2, err2)
                self.assertFalse((out_dir / "ports.txt").exists())
                self.assertFalse(os.path.isfile(os.path.join(combo2, "ports.txt")))


class TestMultiPortGeometry(unittest.TestCase):
    CONFIGS = (
        ("6port_50x36", dict(port_count=6, pcb_length=50.0, pcb_side=36.0, port_pitch=8.0)),
        ("6port_40x40", dict(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)),
        ("6port_36x36_jog", dict(port_count=6, pcb_length=36.0, pcb_side=36.0, port_pitch=8.0)),
        ("8port_40x40", dict(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)),
        ("8port_36x36_jog", dict(port_count=8, pcb_length=36.0, pcb_side=36.0, port_pitch=8.0)),
        ("8port_50x36", dict(port_count=8, pcb_length=50.0, pcb_side=36.0, port_pitch=8.0)),
        ("8port_no_screws", dict(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0, screws_on=0.0)),
        ("6port_bare", dict(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0, no_chip=1.0)),
        ("8port_bare", dict(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0, no_chip=1.0)),
    )

    def test_all_traces_use_only_0_45_90_degree_segments(self):
        for label, overrides in self.CONFIGS:
            with self.subTest(config=label):
                values = default_values(**overrides)
                params = ag.build_params(values)
                plan = ag.build_ports_plan(values, params)
                self.assertGreaterEqual(len(plan["package_traces"]), plan["port_count"])
                for x1, y1, x2, y2, w in plan["package_traces"]:
                    self.assertAlmostEqual(w, values["cpw_trace_width"])
                    angle = abs(math.degrees(math.atan2(y2 - y1, x2 - x1))) % 90.0
                    valid = min(angle, abs(angle - 45.0), abs(angle - 90.0)) < 1e-4
                    self.assertTrue(valid, f"{label}: non-45deg segment ({x1},{y1})->({x2},{y2})")

    def test_top_ground_sectors_are_simple_ccw_and_clear_all_keepouts(self):
        for label, overrides in self.CONFIGS:
            with self.subTest(config=label):
                values = default_values(**overrides)
                params = ag.build_params(values)
                plan = ag.build_ports_plan(values, params)
                n_ports = plan["port_count"]
                no_chip = values.get("no_chip", 0.0) > 0.5
                expected_regions = n_ports + (1 if no_chip else 0)
                self.assertEqual(len(plan["package_regions"]), expected_regions)

                half_l = values["pcb_length"] / 2.0
                half_s = values["pcb_side"] / 2.0
                gnd_inner = values["cpw_trace_width"] / 2.0 + params["pcb_cpw_gap"]
                void_r = params["smp_void_r"]
                cav_l = 0.0 if no_chip else params["cavity_length"] / 2.0
                cav_s = 0.0 if no_chip else params["cavity_side"] / 2.0
                screws_on = values.get("screws_on", 0.0) > 0.5
                screw_u = half_l - values["screw_inset"]
                screw_v = half_s - values["screw_inset"]
                screw_r = values["screw_keepout_diameter"] / 2.0

                for idx, poly in enumerate(plan["package_regions"]):
                    self.assertGreater(ag._signed_area(poly), 0.1, f"{label} sector {idx} non-CCW")
                    self.assertTrue(_polygon_is_simple(poly), f"{label} sector {idx} self-intersects")
                    for px, py in poly:
                        self.assertLessEqual(abs(px), half_l + 1e-6)
                        self.assertLessEqual(abs(py), half_s + 1e-6)

                # Every launch anti-pad centre and interior must be free of ground copper.
                for p in plan["ports"]:
                    self.assertFalse(_point_in_any(p.x, p.y, plan["package_regions"]),
                                     f"{label}: ground covers launch {p.designator} origin")
                    self.assertFalse(_point_in_any(p.launch_x, p.launch_y, plan["package_regions"]),
                                     f"{label}: ground covers launch {p.designator} signal pad")
                    # Point behind launch (between void and board edge) MUST have copper.
                    ix, iy = p.inboard_dir
                    bx = p.x - (void_r + 1.0) * ix
                    by = p.y - (void_r + 1.0) * iy
                    if abs(bx) < half_l - 0.1 and abs(by) < half_s - 0.1:
                        # Offset slightly off the seam line between adjacent sectors.
                        sx, sy = iy * 0.2, -ix * 0.2
                        self.assertTrue(
                            _point_in_any(bx + sx, by + sy, plan["package_regions"]),
                            f"{label}: missing ground behind {p.designator}",
                        )

                # Every trace midpoint and CPW gap must be free of ground copper.
                for x1, y1, x2, y2, _w in plan["package_traces"]:
                    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
                    self.assertFalse(_point_in_any(mx, my, plan["package_regions"]),
                                     f"{label}: ground covers trace midpoint ({mx},{my})")
                    dx, dy = x2 - x1, y2 - y1
                    seg_len = math.hypot(dx, dy)
                    nx, ny = -dy / seg_len, dx / seg_len
                    # Inside gap -> NO copper; outside gap -> copper!
                    for sign in (-1.0, 1.0):
                        gx = mx + sign * (gnd_inner - 0.05) * nx
                        gy = my + sign * (gnd_inner - 0.05) * ny
                        self.assertFalse(_point_in_any(gx, gy, plan["package_regions"]),
                                         f"{label}: ground intrudes into CPW gap at ({gx},{gy})")

                # Cavity centre must be clear when chip is present.
                if not no_chip:
                    self.assertFalse(_point_in_any(0.0, 0.0, plan["package_regions"]))
                    self.assertFalse(_point_in_any(cav_l - 0.1, cav_s - 0.1, plan["package_regions"]))

                # Corner screw keep-out centres must be clear of ground sectors (notched out).
                if screws_on:
                    for sx in (-1.0, 1.0):
                        for sy in (-1.0, 1.0):
                            self.assertFalse(
                                _point_in_any(sx * screw_u, sy * screw_v, plan["package_regions"]),
                                f"{label}: screw centre not notched out",
                            )
                            self.assertFalse(
                                _point_in_any(sx * (screw_u - screw_r + 0.1), sy * screw_v,
                                              plan["package_regions"]),
                            )

    def test_chip_stubs_and_notched_ground_polygon(self):
        for port_count in (6, 8):
            with self.subTest(port_count=port_count):
                values = default_values(port_count=port_count, pcb_length=40.0, pcb_side=40.0)
                params = ag.build_params(values)
                plan = ag.build_ports_plan(values, params)

                self.assertEqual(len(plan["chip_traces"]), port_count)
                self.assertEqual(len(plan["chip_regions"]), 1)
                chip_poly = plan["chip_regions"][0]
                self.assertGreater(ag._signed_area(chip_poly), 10.0)
                self.assertTrue(_polygon_is_simple(chip_poly))
                # Centre of die is solid coplanar ground.
                self.assertTrue(_point_in_polygon(0.0, 0.0, chip_poly))
                # Every stub midpoint is clear of die ground.
                for x1, y1, x2, y2, _w in plan["chip_traces"]:
                    self.assertFalse(_point_in_polygon((x1 + x2) / 2.0, (y1 + y2) / 2.0, chip_poly))

    def test_vias_clear_all_traces_voids_cavity_screws_and_each_other(self):
        for label, overrides in self.CONFIGS:
            with self.subTest(config=label):
                values = default_values(**overrides)
                params = ag.build_params(values)
                plan = ag.build_ports_plan(values, params)
                shield = plan["shield_vias"]
                stitch = plan["stitch_vias"]
                self.assertGreater(len(shield), 0, f"{label}: no flanking shield vias")
                self.assertGreater(len(stitch), 0, f"{label}: no stitching vias")

                via_dia = values["via_diameter"]
                via_clear = values["via_gnd_clearance"]
                via_min = values["via_min_spacing"]
                corridor = values["cpw_trace_width"] / 2.0 + params["pcb_cpw_gap"] + via_clear
                half_l = values["pcb_length"] / 2.0
                half_s = values["pcb_side"] / 2.0
                void_r = params["smp_void_r"]
                no_chip = values.get("no_chip", 0.0) > 0.5
                cav_l = 0.0 if no_chip else params["cavity_length"] / 2.0
                cav_s = 0.0 if no_chip else params["cavity_side"] / 2.0
                screws_on = values.get("screws_on", 0.0) > 0.5
                screw_u = half_l - values["screw_inset"]
                screw_v = half_s - values["screw_inset"]
                screw_r = values["screw_keepout_diameter"] / 2.0

                all_vias = shield + stitch
                for vx, vy in all_vias:
                    self.assertLessEqual(abs(vx) + via_dia / 2.0 + via_min - 0.002, half_l)
                    self.assertLessEqual(abs(vy) + via_dia / 2.0 + via_min - 0.002, half_s)
                    if not no_chip:
                        in_cav = (abs(vx) < cav_l + via_dia / 2.0 + via_min - 0.002
                                  and abs(vy) < cav_s + via_dia / 2.0 + via_min - 0.002)
                        self.assertFalse(in_cav, f"{label}: via ({vx},{vy}) in cavity keep-out")
                    if screws_on:
                        d_screw = math.hypot(abs(vx) - screw_u, abs(vy) - screw_v)
                        self.assertGreaterEqual(d_screw, screw_r + via_dia / 2.0 + via_min - 0.002)
                    for x1, y1, x2, y2, _w in plan["package_traces"]:
                        d_seg = ag._point_to_segment_dist(vx, vy, x1, y1, x2, y2)
                        self.assertGreaterEqual(d_seg, corridor + via_dia / 2.0 - 0.002,
                                                f"{label}: via ({vx},{vy}) intrudes on CPW corridor")
                    for p in plan["ports"]:
                        d_void = math.hypot(vx - p.x, vy - p.y)
                        self.assertGreaterEqual(d_void, void_r + via_dia / 2.0 + via_min - 0.002,
                                                f"{label}: via ({vx},{vy}) in {p.designator} anti-pad")

                # Check every pair respects via_diameter + via_min_spacing (Chebyshev box).
                min_box = via_dia + via_min - 0.002
                cell = max(min_box, 1e-3)
                seen = {}
                for x1, y1 in all_vias:
                    cx = int(math.floor(x1 / cell))
                    cy = int(math.floor(y1 / cell))
                    for dx_c in (-1, 0, 1):
                        for dy_c in (-1, 0, 1):
                            for x2, y2 in seen.get((cx + dx_c, cy + dy_c), ()):
                                self.assertFalse(
                                    abs(x1 - x2) < min_box and abs(y1 - y2) < min_box,
                                    f"{label}: vias ({x1},{y1}) and ({x2},{y2}) collide",
                                )
                    seen.setdefault((cx, cy), []).append((x1, y1))

                # Every port must have flanking shield vias near its fanout trace.
                fence_dist = corridor + via_dia / 2.0
                for p in plan["ports"]:
                    wps = p.fanout_waypoints
                    near = [
                        (vx, vy) for vx, vy in shield
                        if min(
                            ag._point_to_segment_dist(vx, vy, wps[k][0], wps[k][1],
                                                      wps[k + 1][0], wps[k + 1][1])
                            for k in range(len(wps) - 1)
                        ) <= fence_dist + 0.05
                    ]
                    self.assertGreaterEqual(len(near), 2, f"{label}: port {p.designator} lacks via fence")

    def test_vias_off_produces_zero_vias_in_multiport_plan(self):
        values = default_values(port_count=8, pcb_length=40.0, pcb_side=40.0, vias_off=1.0)
        params = ag.build_params(values)
        plan = ag.build_ports_plan(values, params)
        self.assertEqual(plan["shield_vias"], [])
        self.assertEqual(plan["stitch_vias"], [])


class TestDelphiScriptMultiPort(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gen_raw = paths.ALTIUM_GENERATOR.read_text(encoding="utf-8", errors="replace")
        cls.gen_code = _strip_pascal_comments(cls.gen_raw)
        cls.ver_path = paths.ALTIUM_DIR / "VerifyGenerated.pas"
        cls.ver_raw = cls.ver_path.read_text(encoding="utf-8", errors="replace")
        cls.ver_code = _strip_pascal_comments(cls.ver_raw)

    def test_no_nested_pascal_block_comments_or_continue(self):
        for name, raw, code in (
            ("GenerateFromParams.pas", self.gen_raw, self.gen_code),
            ("VerifyGenerated.pas", self.ver_raw, self.ver_code),
        ):
            with self.subTest(script=name):
                depth = 0
                for ch in raw:
                    if ch == "{":
                        depth += 1
                        self.assertEqual(depth, 1, f"{name}: nested '{{' inside comment")
                    elif ch == "}":
                        depth -= 1
                        self.assertEqual(depth, 0, f"{name}: unmatched '}}'")
                self.assertEqual(depth, 0, f"{name}: unclosed comment")
                self.assertIsNone(re.search(r"\bContinue\b", code, re.I),
                                  f"{name}: Continue breaks AD26 DelphiScript parser")

    def test_template_resolution_for_both_scripts(self):
        with mock.patch.object(paths, "ALTIUM_RESOLVED_DIR",
                               paths.Path(tempfile.mkdtemp()) / "resolved"):
            for script in (paths.ALTIUM_GENERATOR, self.ver_path):
                with self.subTest(script=script.name):
                    resolved = ag.resolve_script(str(script))
                    with open(resolved, "rb") as f:
                        text = f.read()
                    self.assertNotIn(b"<ALTIUM_DIR>", text)
                    self.assertIn(str(paths.ALTIUM_DIR).encode("mbcs"), text)

    def test_generator_supports_multiport_without_stacking_j2(self):
        self.assertIn("ParamOf(P, 'port_pitch', 8.0)", self.gen_code)
        self.assertIn("MultiPortOn   := Round(PortCount) > 2;", self.gen_code)
        for routine in (
            "Procedure AddPolygonRegion(",
            "Procedure BuildMultiPortCopper(",
            "Function TryViaMultiPort(",
            "Procedure AddMultiPortViaLattice(",
            "Function AddSmpLaunchAt(",
        ):
            self.assertIn(routine, self.gen_code)
        # Multi-port branch reads ports.txt and places every port with AddSmpLaunchAt.
        self.assertIn("AddSmpLaunchAt(", self.gen_code)
        self.assertIn("Field(Line, 2)", self.gen_code)
        self.assertIn("Abs(PcbY - ChipY) > Abs(PcbX - ChipX)", self.gen_code)

    def test_generator_new_procedure_calls_match_declared_arity(self):
        def close_paren(text, open_at):
            depth = 0
            for i in range(open_at, len(text)):
                if text[i] == "(":
                    depth += 1
                elif text[i] == ")":
                    depth -= 1
                    if depth == 0:
                        return i
            raise ValueError("unbalanced parentheses")

        def split_top(text, sep):
            items, depth, cur = [], 0, ""
            for ch in text:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                if ch == sep and depth == 0:
                    items.append(cur.strip())
                    cur = ""
                else:
                    cur += ch
            items.append(cur.strip())
            return items

        for kind, name in (
            ("Procedure", "AddPolygonRegion"),
            ("Procedure", "BuildMultiPortCopper"),
            ("Function", "TryViaMultiPort"),
            ("Procedure", "AddMultiPortViaLattice"),
            ("Function", "AddSmpLaunchAt"),
        ):
            head = re.search(rf"{kind}\s+{name}\(", self.gen_code)
            self.assertIsNotNone(head, f"missing definition of {name}")
            groups = split_top(self.gen_code[head.end():close_paren(self.gen_code, head.end() - 1)], ";")
            declared = sum(len(g.split(":")[0].split(",")) for g in groups)
            calls = [
                split_top(self.gen_code[m.end():close_paren(self.gen_code, m.end() - 1)], ",")
                for m in re.finditer(rf"(?<!{kind} )\b{name}\(", self.gen_code)
            ]
            self.assertGreater(len(calls), 0, f"{name} is never called")
            for args in calls:
                self.assertEqual(len(args), declared, f"{name} called with {len(args)} args, expected {declared}")

    def test_verify_generated_checks_n_connectors_and_nets(self):
        self.assertIn("ParamOf(P, 'port_count', 2.0)", self.ver_code)
        self.assertIn("eComponentObject", self.ver_code)
        self.assertIn("_components=", self.ver_code)
        self.assertIn("_designators=", self.ver_code)
        self.assertIn("_nets=", self.ver_code)
        self.assertIn("_ports_expected=", self.ver_code)
        self.assertIn("_ports_ok=1", self.ver_code)
        self.assertIn("_ports_ok=0", self.ver_code)
        self.assertIn("NoChip", self.ver_code)

    def test_tally_declared_before_multiport_via_lattice(self):
        # DelphiScript resolves procedures top-down; Tally must precede AddMultiPortViaLattice.
        tally_pos = self.gen_code.index("Procedure Tally(")
        lattice_pos = self.gen_code.index("Procedure AddMultiPortViaLattice(")
        self.assertLess(tally_pos, lattice_pos)

    def test_via_obstructed_uses_segment_distance_for_tracks(self):
        # 45-degree fanout tracks must not use axis-aligned BoundingRectangle in ViaObstructed.
        via_fn_start = self.gen_code.index("Function ViaObstructed(")
        via_fn_end = self.gen_code.index("Function TryVia(", via_fn_start)
        via_fn = self.gen_code[via_fn_start:via_fn_end]
        self.assertIn("If Prim.ObjectId = eTrackObject Then", via_fn)
        self.assertIn("CoordToMMs(Trk.X1)", via_fn)
        self.assertIn("CoordToMMs(Trk.Width)", via_fn)


if __name__ == "__main__":
    unittest.main()

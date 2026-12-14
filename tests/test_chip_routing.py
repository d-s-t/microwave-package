"""Tests for general non-crossing planar chip routing (`chip_connections`).

Covers:
  * Parsing and normalization (`parse_chip_connections`).
  * Perimeter CCW ordering and planarity validation (`validate_chip_connections`).
  * Exhaustive geometric verification across ALL 20 full non-crossing matchings
    on 2-, 6-, and 8-port dies plus partial matchings (`1-2,6-8`, nested chords,
    stubs, rectangular dies, wider CPW gaps):
      - strictly 0 / 90 / +-45 deg trace segments,
      - continuous paths from die copper edge through bond pads,
      - >= trace_w + 2*gap + 0.15 mm clearance between distinct traces,
      - exact k + 1 hole-free, simple, non-self-intersecting CCW ground faces,
      - exact trace_w/2 + gap CPW gap clearance around every trace & stub.
  * Integration with `altium_generation` (`build_ports_plan`, `ports.txt`
    round-trip, `board_fingerprint`, and `generate_for_combo`).

Run: python -m unittest tests.test_chip_routing
"""
import math
import os
import tempfile
import unittest
from unittest import mock

from microwave_package import paths
from microwave_package.design import altium_generation as ag
from microwave_package.design import chip_routing as cr
from microwave_package.design import constraints, equations as eq, smp


def default_values(**changes):
    values = eq.get_numeric_parameters(eq.read_file(str(paths.DEFAULT_EQUATIONS_FILE)))
    values.update(changes)
    return values


def _all_noncrossing_matchings(order):
    if not order:
        return [[]]
    first = order[0]
    out = []
    for k in range(1, len(order), 2):
        partner = order[k]
        pair = (min(first, partner), max(first, partner))
        for ml in _all_noncrossing_matchings(order[1:k]):
            for mr in _all_noncrossing_matchings(order[k + 1:]):
                out.append(sorted([pair] + ml + mr))
    return out


def _segments_intersect(a, b, c, d, eps=1e-9) -> bool:
    def orient(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    o1, o2 = orient(a, b, c), orient(a, b, d)
    o3, o4 = orient(c, d, a), orient(c, d, b)
    return (
        ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps))
        and ((o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps))
    )


def _polygon_is_simple(pts) -> bool:
    n = len(pts)
    if n < 3:
        return False
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            if _segments_intersect(a, b, pts[j], pts[(j + 1) % n]):
                return False
    return True


def _seg_seg_dist(a1, a2, b1, b2) -> float:
    if _segments_intersect(a1, a2, b1, b2):
        return 0.0
    return min(
        cr._point_to_segment_dist(a1[0], a1[1], b1[0], b1[1], b2[0], b2[1]),
        cr._point_to_segment_dist(a2[0], a2[1], b1[0], b1[1], b2[0], b2[1]),
        cr._point_to_segment_dist(b1[0], b1[1], a1[0], a1[1], a2[0], a2[1]),
        cr._point_to_segment_dist(b2[0], b2[1], a1[0], a1[1], a2[0], a2[1]),
    )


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


def _trace_components(traces):
    n = len(traces)
    adj = [set() for _ in range(n)]
    for i in range(n):
        a1, a2 = (traces[i][0], traces[i][1]), (traces[i][2], traces[i][3])
        for j in range(i + 1, n):
            b1, b2 = (traces[j][0], traces[j][1]), (traces[j][2], traces[j][3])
            if min(
                math.hypot(a1[0] - b1[0], a1[1] - b1[1]),
                math.hypot(a1[0] - b2[0], a1[1] - b2[1]),
                math.hypot(a2[0] - b1[0], a2[1] - b1[1]),
                math.hypot(a2[0] - b2[0], a2[1] - b2[1]),
            ) < 1e-5:
                adj[i].add(j)
                adj[j].add(i)
    comp = [-1] * n
    cid = 0
    for i in range(n):
        if comp[i] >= 0:
            continue
        stack = [i]
        comp[i] = cid
        while stack:
            u = stack.pop()
            for v in adj[u]:
                if comp[v] < 0:
                    comp[v] = cid
                    stack.append(v)
        cid += 1
    return comp


class TestParseChipConnections(unittest.TestCase):
    def test_defaults_for_none_empty_and_none_keyword(self):
        self.assertEqual(cr.parse_chip_connections(None, 2), [(1, 2)])
        self.assertEqual(cr.parse_chip_connections("", 2), [(1, 2)])
        self.assertEqual(cr.parse_chip_connections("   ", 2), [(1, 2)])
        self.assertEqual(cr.parse_chip_connections("none", 2), [])
        self.assertEqual(cr.parse_chip_connections("NONE", 2), [])

        for pc in (6, 8):
            self.assertEqual(cr.parse_chip_connections(None, pc), [])
            self.assertEqual(cr.parse_chip_connections("", pc), [])
            self.assertEqual(cr.parse_chip_connections("None", pc), [])

    def test_parses_normalizes_and_sorts_pairs(self):
        self.assertEqual(
            cr.parse_chip_connections("6-5, 2-1, 4-3", 6),
            [(1, 2), (3, 4), (5, 6)],
        )
        self.assertEqual(
            cr.parse_chip_connections("8-6, 1-2", 8),
            [(1, 2), (6, 8)],
        )

    def test_rejects_malformed_out_of_range_self_loop_and_duplicates(self):
        for bad, pc in (
            ("1", 6),
            ("1-2,", 6),
            ("a-b", 6),
            ("1-2-3", 6),
            ("0-1", 6),
            ("1-7", 6),
            ("1-9", 8),
            ("3-3", 6),
            ("1-2,2-3", 6),
            ("1-2,1-2", 6),
            ("1-2", 4),
        ):
            with self.subTest(bad=bad, port_count=pc):
                with self.assertRaises(ValueError):
                    cr.parse_chip_connections(bad, pc)


class TestValidateChipConnections(unittest.TestCase):
    def test_ccw_perimeter_order_matches_physical_ports(self):
        p6 = smp.port_layout({"port_count": 6.0})
        o6 = cr.perimeter_port_order(p6)
        idx1 = o6.index(1)
        self.assertEqual(o6[idx1:] + o6[:idx1], [1, 3, 4, 2, 6, 5])

        p8 = smp.port_layout({"port_count": 8.0})
        o8 = cr.perimeter_port_order(p8)
        idx1 = o8.index(1)
        self.assertEqual(o8[idx1:] + o8[:idx1], [1, 5, 6, 3, 4, 8, 7, 2])

    def test_accepts_non_crossing_sets(self):
        for pc, spec in (
            (2, None),
            (2, ""),
            (2, "1-2"),
            (2, "none"),
            (6, None),
            (6, ""),
            (6, "none"),
            (6, "1-2,3-4,5-6"),
            (6, "1-5,2-6,3-4"),
            (6, "1-3,2-6,4-5"),
            (8, None),
            (8, "none"),
            (8, "1-2,6-8"),
            (8, "1-5,2-7,3-6,4-8"),
            (8, "1-3,2-4,5-6,7-8"),
            (8, "1-8,2-7,3-4,5-6"),
            (8, "1-4,5-3,2-8"),
        ):
            with self.subTest(port_count=pc, spec=spec):
                self.assertIsNone(cr.validate_chip_connections(pc, spec))

    def test_rejects_crossing_chords_and_bad_inputs(self):
        for pc, spec in (
            (6, "1-2,3-5"),
            (6, "1-4,2-3"),
            (6, "1-6,2-5"),
            (8, "1-4,2-3"),
            (8, "1-6,5-3"),
            (8, "1-8,2-6"),
            (8, "5-8,6-7"),
        ):
            with self.subTest(port_count=pc, spec=spec):
                err = cr.validate_chip_connections(pc, spec)
                self.assertIsNotNone(err)
                self.assertIn("cross", err.lower())

        self.assertIsNotNone(cr.validate_chip_connections(4, "1-2"))
        self.assertIsNotNone(cr.validate_chip_connections(6, "1-7"))
        self.assertIsNotNone(cr.validate_chip_connections(6, "1-2,2-3"))


class TestRouteChipCopperGeometry(unittest.TestCase):
    def _assert_geometry_valid(self, ports, chip_half_l, chip_half_s, trace_w, gap, spec, label=""):
        pairs = cr.parse_chip_connections(spec, len(ports))
        traces, regions = cr.route_chip_copper(ports, chip_half_l, chip_half_s, trace_w, gap, spec)

        copper_l = chip_half_l - constraints.CHIP_COPPER_INSET
        copper_s = chip_half_s - constraints.CHIP_COPPER_INSET
        gnd_inner = trace_w / 2.0 + gap
        min_pitch = trace_w + 2.0 * gap + cr.MIN_GROUND_STRIP

        # Exact k + 1 hole-free ground faces.
        self.assertEqual(len(regions), len(pairs) + 1, f"{label}: wrong face count")
        self.assertGreater(len(traces), 0, f"{label}: no traces generated")

        # Every segment is strictly 0 / 90 / +-45 deg and carries trace_w.
        for x1, y1, x2, y2, w in traces:
            self.assertAlmostEqual(w, trace_w)
            ang = abs(math.degrees(math.atan2(y2 - y1, x2 - x1))) % 90.0
            self.assertLess(
                min(ang, abs(ang - 45.0), abs(ang - 90.0)),
                1e-4,
                f"{label}: non-45deg segment ({x1},{y1})->({x2},{y2})",
            )

        # Every port's die edge and bond pad lie on a trace segment.
        for p in ports:
            d_edge = min(
                cr._point_to_segment_dist(p.chip_edge_x, p.chip_edge_y, x1, y1, x2, y2)
                for x1, y1, x2, y2, _w in traces
            )
            d_pad = min(
                cr._point_to_segment_dist(p.chip_pad_x, p.chip_pad_y, x1, y1, x2, y2)
                for x1, y1, x2, y2, _w in traces
            )
            self.assertLess(d_edge, 1e-5, f"{label}: port {p.port_id} edge not on trace")
            self.assertLess(d_pad, 1e-5, f"{label}: port {p.port_id} bond pad not on trace")

        # Distinct trace components are separated by >= min_pitch.
        comp = _trace_components(traces)
        expected_nets = len(pairs) + (len(ports) - 2 * len(pairs))
        self.assertEqual(len(set(comp)), expected_nets, f"{label}: unexpected net count")
        for i in range(len(traces)):
            for j in range(i + 1, len(traces)):
                if comp[i] == comp[j]:
                    continue
                d = _seg_seg_dist(
                    (traces[i][0], traces[i][1]), (traces[i][2], traces[i][3]),
                    (traces[j][0], traces[j][1]), (traces[j][2], traces[j][3]),
                )
                self.assertGreaterEqual(
                    d, min_pitch - 5e-3,
                    f"{label}: traces too close ({d:.4f} < {min_pitch:.4f})",
                )

        # Ground faces: CCW, simple, in bounds, and clear of every trace by gnd_inner.
        for ridx, poly in enumerate(regions):
            self.assertGreater(cr._signed_area(poly), 1e-4, f"{label} face {ridx} non-CCW")
            self.assertTrue(_polygon_is_simple(poly), f"{label} face {ridx} self-intersects")
            for px, py in poly:
                self.assertLessEqual(abs(px), copper_l + 1e-5)
                self.assertLessEqual(abs(py), copper_s + 1e-5)
            for k in range(len(poly)):
                p1, p2 = poly[k], poly[(k + 1) % len(poly)]
                for x1, y1, x2, y2, _w in traces:
                    d = _seg_seg_dist(p1, p2, (x1, y1), (x2, y2))
                    self.assertGreaterEqual(
                        d, gnd_inner - 2e-3,
                        f"{label} face {ridx}: gap violation {d:.4f} < {gnd_inner:.4f}",
                    )

        # No trace midpoint falls inside any ground polygon.
        for x1, y1, x2, y2, _w in traces:
            mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            self.assertFalse(
                any(_point_in_polygon(mx, my, poly) for poly in regions),
                f"{label}: trace midpoint ({mx},{my}) covered by ground",
            )

        return traces, regions

    def test_six_port_12_34_56_layout_shape(self):
        ports = smp.port_layout({"port_count": 6.0})
        traces, regions = self._assert_geometry_valid(
            ports, 3.15, 3.15, 0.2, 0.17, "1-2,3-4,5-6", "6p_1-2,3-4,5-6",
        )
        # 1-2 is a straight horizontal line across y = 0.
        self.assertTrue(
            any(
                abs(x1 + 3.0) < 1e-5 and abs(x2 - 3.0) < 1e-5
                and abs(y1) < 1e-5 and abs(y2) < 1e-5
                for x1, y1, x2, y2, _w in traces
            ),
            "1-2 should be a straight horizontal trace across y=0",
        )
        self.assertEqual(len(regions), 4)

    def test_eight_port_12_68_layout_shape(self):
        ports = smp.port_layout({"port_count": 8.0})
        traces, regions = self._assert_geometry_valid(
            ports, 3.15, 3.15, 0.2, 0.17, "1-2,6-8", "8p_1-2,6-8",
        )
        # 6-8 is a straight vertical trace along x = +1.575.
        self.assertTrue(
            any(
                abs(x1 - 1.575) < 1e-5 and abs(x2 - 1.575) < 1e-5
                and abs(y1 + 3.0) < 1e-5 and abs(y2 - 3.0) < 1e-5
                for x1, y1, x2, y2, _w in traces
            ),
            "6-8 should be a straight vertical trace at x=+1.575",
        )
        # 1-2 stays on the left half (x < 0) and 3,4,5,7 are stubs.
        self.assertEqual(len(regions), 3)

    def test_all_noncrossing_full_matchings_on_2_6_and_8_ports(self):
        for pc in (2, 6, 8):
            ports = smp.port_layout({"port_count": float(pc)})
            order = cr.perimeter_port_order(ports)
            for matching in _all_noncrossing_matchings(order):
                spec = ",".join(f"{a}-{b}" for a, b in matching)
                with self.subTest(port_count=pc, spec=spec):
                    self._assert_geometry_valid(
                        ports, 3.15, 3.15, 0.2, 0.17, spec, f"{pc}p_{spec}",
                    )

    def test_partial_nested_and_rectangular_die_cases(self):
        p8 = smp.port_layout({"port_count": 8.0})
        for spec in ("none", "1-2,6-8", "5-3", "1-4,5-3,2-8", "1-8", "1-3,7-8", "2-6,3-4"):
            with self.subTest(spec=spec):
                self._assert_geometry_valid(p8, 3.15, 3.15, 0.2, 0.17, spec, f"8p_{spec}")

        # Wider gap (e.g. sapphire) and non-square rectangular die.
        p6 = smp.port_layout({"port_count": 6.0})
        self._assert_geometry_valid(p6, 3.15, 3.15, 0.2, 0.22, "1-2,3-4,5-6", "6p_gap022")

        p8_rect = smp.port_layout({"port_count": 8.0, "chip_length": 8.0, "chip_side": 6.3})
        self._assert_geometry_valid(p8_rect, 4.0, 3.15, 0.2, 0.20, "1-2,6-8", "8p_rect")

    def test_crossing_connections_raise_value_error(self):
        p6 = smp.port_layout({"port_count": 6.0})
        with self.assertRaises(ValueError):
            cr.route_chip_copper(p6, 3.15, 3.15, 0.2, 0.17, "1-2,3-5")


class TestAltiumGenerationChipConnections(unittest.TestCase):
    def test_ports_txt_carries_routed_chip_traces_and_faces(self):
        for pc, spec, expected_faces in (
            (6, "1-2,3-4,5-6", 4),
            (8, "1-2,6-8", 3),
        ):
            with self.subTest(port_count=pc, spec=spec):
                values = default_values(port_count=pc, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)
                params = ag.build_params(values)
                plan = ag.build_ports_plan(values, params, chip_connections=spec)
                self.assertEqual(len(plan["chip_regions"]), expected_faces)
                with tempfile.TemporaryDirectory() as tmp:
                    path = os.path.join(tmp, "ports.txt")
                    ag.write_ports_file(path, plan)
                    parsed = ag.read_ports_file(path)
                self.assertEqual(len(parsed["chip_regions"]), expected_faces)
                self.assertEqual(len(parsed["chip_traces"]), len(plan["chip_traces"]))

    def test_board_fingerprint_tracks_chip_connections_without_changing_2port_default(self):
        v2 = default_values(port_count=2)
        self.assertEqual(ag.board_fingerprint(v2), ag.board_fingerprint(v2, chip_connections=None))
        self.assertEqual(ag.board_fingerprint(v2), ag.board_fingerprint(v2, chip_connections=""))
        self.assertEqual(ag.board_fingerprint(v2), ag.board_fingerprint(v2, chip_connections="1-2"))

        v8 = default_values(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)
        fp_stubs = ag.board_fingerprint(v8)
        fp_none = ag.board_fingerprint(v8, chip_connections="none")
        fp_12_68 = ag.board_fingerprint(v8, chip_connections="1-2,6-8")
        fp_corners = ag.board_fingerprint(v8, chip_connections="1-5,2-7,3-6,4-8")
        self.assertEqual(fp_stubs, fp_none)
        self.assertEqual(len({fp_stubs, fp_12_68, fp_corners}), 3)

    def test_generate_for_combo_validates_and_writes_chip_connections(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = paths.Path(tmp) / "generated"
            combo_bad = os.path.join(tmp, "bad")
            combo_ok = os.path.join(tmp, "ok")

            def fake_run_script(script_path, procedure, sentinel_path, log=None):
                if procedure == "GenerateFromParams":
                    return True, {
                        "package_body": "ok",
                        "chip_body": "ok",
                        "package_cavity": "ok",
                        "package_ports": "8",
                        "package_bond_pads": "80",
                        "chip_bond_pads": "80",
                        "cavity_kind_readback": "board_cutout",
                        "screws_on": "1",
                        "package_screw_holes": "4",
                    }
                (out_dir / "copper.txt").write_text("board=package\n", encoding="utf-8")
                return True, {"ok": "1", "stage": "end"}

            v8 = default_values(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)
            with mock.patch.object(paths, "ALTIUM_OUT_DIR", out_dir), \
                 mock.patch.object(paths, "ALTIUM_PARAMS_FILE", paths.Path(tmp) / "params.txt"), \
                 mock.patch.object(paths, "ALTIUM_BONDS_FILE", out_dir / "bonds.txt"), \
                 mock.patch.object(constraints, "check_layout", return_value=None), \
                 mock.patch.object(ag, "run_script", side_effect=fake_run_script) as run_mock:
                ok_bad, msg_bad = ag.generate_for_combo(combo_bad, v8, chip_connections="1-4,2-3")
                self.assertFalse(ok_bad)
                self.assertIn("cross", msg_bad.lower())
                self.assertEqual(run_mock.call_count, 0)

                ok_good, msg_good = ag.generate_for_combo(combo_ok, v8, chip_connections="1-2,6-8")
                self.assertTrue(ok_good, msg_good)
                parsed = ag.read_ports_file(os.path.join(combo_ok, "ports.txt"))
                self.assertEqual(len(parsed["chip_regions"]), 3)


if __name__ == "__main__":
    unittest.main()

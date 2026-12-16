"""Unit tests for 4-sided multi-port (2, 6, 8 ports) design geometry,
wirebonds, 2D constraints, copper builder, Gerber, and fabrication drawing.

Covers:
- base_parts/default.txt and parameter_meta.py (port_pitch, 2-port defaults intact)
- design/smp.py (PortSpec, 2/6/8-port placement, 0/90/+-45 deg fanout, SMP windows)
- design/bonds.py (4-sided GSG signal + ground bonds, corner clearance, file round-trip)
- design/constraints.py (2D window-screw, window-window, launch-screw, fanout, die checks)
- design/copper_geometry.py (vertical & 45-deg tracks via sweep, rotated SMP pads, zero warnings)
- design/gerber.py & design/fab_drawing.py (rotated footprints, vertical & 45-deg CPW tracks)

Run: python -m unittest tests.test_multiport_design
"""
import math
import os
import re
import tempfile
import unittest

from microwave_package import paths
from microwave_package.design import (
    altium_generation as ag,
    bonds,
    constraints,
    copper_geometry as cg,
    equations as eq,
    fab_drawing,
    gerber,
    parameter_meta,
    smp,
)
from microwave_package.workflow import simple_pdf
from tests.test_copper_geometry import FRAME, STACK, FakeModeler

TMM = "Rogers TMM 10i (tm)"
RO3003 = "Rogers RO3003 (tm)"


def defaults(**overrides):
    values = eq.get_numeric_parameters(eq.read_file(str(paths.DEFAULT_EQUATIONS_FILE)))
    values.update(overrides)
    return values


def _build_multiport_copper(values):
    """Synthesise a representative package BoardCopper text from smp.port_layout:
    all N rotated SMP signal/ground pads, multi-segment 0/90/45-deg fanout tracks,
    and rotated vendor ground land regions."""
    ports = smp.port_layout(values)
    trace = values.get("cpw_trace_width", 0.2)
    half_l = values.get("pcb_length", 50.0) / 2.0
    half_s = values.get("pcb_side", 25.0) / 2.0
    lines = ["# synthetic multi-port copper", "board=package"]
    for p in ports:
        # Signal pad (0.48 x 1.4 in library frame, rotated by angle_deg)
        lines.append(f"pad|top|{p.launch_x}|{p.launch_y}|0.48|1.4|{p.angle_deg}")
        # Four 0.5x0.5 ground pads in rotated frame
        ang = math.radians(p.angle_deg)
        c, s = math.cos(ang), math.sin(ang)
        for gu, gv in ((-2.0, -2.0), (2.0, -2.0), (-2.0, 2.0), (2.0, 2.0)):
            gx = p.x + gu * c - gv * s
            gy = p.y + gu * s + gv * c
            lines.append(f"pad|top|{gx:.6f}|{gy:.6f}|0.5|0.5|{p.angle_deg}")
        # Fanout polyline tracks
        for (x1, y1), (x2, y2) in zip(p.fanout_waypoints, p.fanout_waypoints[1:]):
            lines.append(f"track|top|{x1}|{y1}|{x2}|{y2}|{trace}")
    lines.append("via|0|6.0|0.3|0.15")
    lines.append("via|6.0|0|0.3|0.15")
    lines.append(
        f"region|bottom|{-half_l},{-half_s},{half_l},{-half_s},"
        f"{half_l},{half_s},{-half_l},{half_s}"
    )
    return "\n".join(lines) + "\n"


class TestMultiportParameters(unittest.TestCase):
    def test_default_txt_preserves_two_port_defaults_and_adds_port_pitch(self):
        v = defaults()
        self.assertEqual(v["port_count"], 2)
        self.assertEqual(v["pcb_length"], 40.0)
        self.assertEqual(v["pcb_side"], 25.0)
        self.assertEqual(v["pcb_width"], 0.508)
        self.assertEqual(v["pedestal_depth"], 2.0)
        self.assertEqual(v["cpw_trace_width"], 0.48)
        self.assertEqual(v["port_space"], 6.0)
        self.assertEqual(v["port_pitch"], 8.0)

    def test_default_txt_port_lines_stay_under_400_characters(self):
        with open(paths.DEFAULT_EQUATIONS_FILE, encoding="utf-8") as f:
            for line in f:
                if line.startswith('"port_'):
                    self.assertLessEqual(len(line.rstrip("\r\n")), 400, line[:40])

    def test_parameter_meta_labels_and_groups_port_pitch(self):
        self.assertIn("port_pitch", parameter_meta.LABELS)
        self.assertEqual(parameter_meta.unit_for("port_pitch"), parameter_meta.MILLIMETRE)
        self.assertIsNone(parameter_meta.unit_for("port_count"))
        groups = {g["title"]: g["names"] for g in parameter_meta.grouped(defaults())}
        self.assertIn("port_pitch", groups["Ports and clearances"])
        self.assertIn("port_count", groups["Ports and clearances"])


class TestPortLayout(unittest.TestCase):
    def test_two_port_matches_legacy_launch_math_exactly(self):
        v = defaults()
        ports = smp.port_layout(v)
        self.assertEqual(len(ports), 2)
        j1, j2 = ports
        self.assertEqual((j1.port_id, j1.designator, j1.side), (1, "J1", "-x"))
        self.assertEqual((j2.port_id, j2.designator, j2.side), (2, "J2", "+x"))
        self.assertEqual((j1.angle_deg, j2.angle_deg), (90.0, 270.0))
        self.assertEqual((j1.inboard_dir, j2.inboard_dir), ((1.0, 0.0), (-1.0, 0.0)))

        half_l = v["pcb_length"] / 2.0
        origin = smp.launch_origin(half_l, v["port_space"])
        centre = smp.launch_centre(half_l, v["port_space"])
        inner = smp.launch_inner_edge(half_l, v["port_space"])
        self.assertAlmostEqual(j1.x, -origin)
        self.assertAlmostEqual(j2.x, origin)
        self.assertEqual((j1.y, j2.y), (0.0, 0.0))
        self.assertAlmostEqual(j1.launch_x, -centre)
        self.assertAlmostEqual(j2.launch_x, centre)
        self.assertAlmostEqual(j1.inner_x, -inner)
        self.assertAlmostEqual(j2.inner_x, inner)
        # Straight 2-point trace from launch centre to die opening (3.15 + 0.1 = 3.25)
        self.assertEqual(len(j1.fanout_waypoints), 2)
        self.assertAlmostEqual(j1.fanout_waypoints[-1][0], -3.25)
        self.assertAlmostEqual(j2.fanout_waypoints[-1][0], 3.25)

    def test_six_port_places_one_on_pm_x_and_two_on_pm_y(self):
        v = defaults(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)
        ports = smp.port_layout(v)
        self.assertEqual([p.designator for p in ports], ["J1", "J2", "J3", "J4", "J5", "J6"])
        self.assertEqual([p.side for p in ports], ["-x", "+x", "-y", "-y", "+y", "+y"])
        self.assertEqual([p.angle_deg for p in ports], [90.0, 270.0, 180.0, 180.0, 0.0, 0.0])
        self.assertEqual(
            [p.inboard_dir for p in ports],
            [(1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, 1.0), (0.0, -1.0), (0.0, -1.0)],
        )
        # J1/J2 at y=0; J3/J4 on -y at x=-4,+4; J5/J6 on +y at x=-4,+4
        self.assertEqual((ports[0].y, ports[1].y), (0.0, 0.0))
        self.assertEqual((ports[2].x, ports[3].x), (-4.0, 4.0))
        self.assertEqual((ports[4].x, ports[5].x), (-4.0, 4.0))
        origin = smp.launch_origin(20.0, 6.0)
        self.assertAlmostEqual(ports[2].y, -origin)
        self.assertAlmostEqual(ports[4].y, origin)

    def test_eight_port_places_two_on_every_side(self):
        v = defaults(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=8.0)
        ports = smp.port_layout(v)
        self.assertEqual(len(ports), 8)
        self.assertEqual([p.designator for p in ports], [f"J{i}" for i in range(1, 9)])
        self.assertEqual(
            [p.side for p in ports],
            ["-x", "-x", "+x", "+x", "-y", "-y", "+y", "+y"],
        )
        self.assertEqual(
            [p.angle_deg for p in ports],
            [90.0, 90.0, 270.0, 270.0, 180.0, 180.0, 0.0, 0.0],
        )
        # 4-way symmetry: every port's launch distance from origin is identical on a square board
        radii = {round(math.hypot(p.x, p.y), 6) for p in ports}
        self.assertEqual(len(radii), 1)

    def test_unsupported_port_count_raises(self):
        for bad in (1, 3, 4, 5, 10):
            with self.assertRaises(ValueError):
                smp.port_layout(defaults(port_count=bad))

    def test_fanout_segments_are_strictly_0_90_or_45_degrees(self):
        for n, size in ((2, 50.0), (6, 40.0), (6, 36.0), (8, 40.0), (8, 36.0)):
            v = defaults(port_count=n, pcb_length=size, pcb_side=size if n > 2 else 25.0)
            for p in smp.port_layout(v):
                self.assertEqual(p.fanout_waypoints[0], (p.launch_x, p.launch_y))
                for (x1, y1), (x2, y2) in zip(p.fanout_waypoints, p.fanout_waypoints[1:]):
                    dx, dy = abs(x2 - x1), abs(y2 - y1)
                    is_ortho = dx < 1e-7 or dy < 1e-7
                    is_45 = abs(dx - dy) < 1e-7
                    self.assertTrue(
                        is_ortho or is_45,
                        f"{p.designator} on {size}mm ({n}p) non-45/90 segment: ({x1},{y1})->({x2},{y2})",
                    )

    def test_40x40_uses_pure_45_jog_and_36x36_uses_45_90_45_mitered_jog(self):
        p40 = smp.port_layout(defaults(port_count=8, pcb_length=40.0, pcb_side=40.0))[0]
        p36 = smp.port_layout(defaults(port_count=8, pcb_length=36.0, pcb_side=36.0))[0]
        self.assertEqual(len(p40.fanout_waypoints), 4)
        self.assertEqual(len(p36.fanout_waypoints), 6)

    def test_large_die_with_matching_pitch_produces_straight_fanout(self):
        v = defaults(port_count=8, pcb_length=50.0, pcb_side=50.0,
                     chip_length=20.0, chip_side=20.0, port_pitch=8.0)
        for p in smp.port_layout(v):
            self.assertEqual(len(p.fanout_waypoints), 2)

    def test_smp_windows_match_legacy_plus_x_window(self):
        v = defaults()
        legacy = constraints.smp_window(v)
        wins = smp.smp_windows(v)
        self.assertEqual(len(wins), 2)
        plus_x = next(w for w in wins if w["side"] == "+x")
        self.assertAlmostEqual(plus_x["x0"], legacy["xi"])
        self.assertAlmostEqual(plus_x["x1"], legacy["xo"])
        self.assertAlmostEqual(plus_x["y0"], -legacy["hw"])
        self.assertAlmostEqual(plus_x["y1"], legacy["hw"])
        self.assertAlmostEqual(plus_x["r"], legacy["r"])


class TestMultiportBonds(unittest.TestCase):
    def _gap(self, values):
        return ag.build_params(values)["pcb_cpw_gap"]

    def _pad_boxes(self, values, bond_list):
        """Die-side pad boxes (x0, x1, y0, y1, kind) for 4-sided radially oriented pads."""
        half_len = values["bond_pad_length"] / 2.0
        half_w = values["bond_pad_width"] / 2.0
        half_sig = values["cpw_trace_width"] / 4.0
        for b in bond_list:
            is_y = abs(b.pcb_y - b.chip_y) > abs(b.pcb_x - b.chip_x)
            ht = half_sig if b.kind == bonds.SIGNAL else half_w
            if is_y:
                yield (b.chip_x - ht, b.chip_x + ht, b.chip_y - half_len, b.chip_y + half_len, b.kind)
            else:
                yield (b.chip_x - half_len, b.chip_x + half_len, b.chip_y - ht, b.chip_y + ht, b.kind)

    def test_six_port_has_12_signal_wires_and_gsg_ground_on_all_four_sides(self):
        v = defaults(port_count=6, pcb_length=40.0, pcb_side=40.0)
        gap = self._gap(v)
        all_bonds = bonds.layout(v, gap)
        sigs = [b for b in all_bonds if b.kind == bonds.SIGNAL]
        gnds = [b for b in all_bonds if b.kind == bonds.GROUND]
        self.assertEqual(len(sigs), 12)
        half_l, half_s = v["chip_length"] / 2.0, v["chip_side"] / 2.0
        # 2 signal wires on -x, 2 on +x, 4 on -y, 4 on +y
        self.assertEqual(sum(1 for b in sigs if b.pcb_x < -half_l), 2)
        self.assertEqual(sum(1 for b in sigs if b.pcb_x > half_l), 2)
        self.assertEqual(sum(1 for b in sigs if b.pcb_y < -half_s), 4)
        self.assertEqual(sum(1 for b in sigs if b.pcb_y > half_s), 4)
        # Ground bonds exist on all 4 sides
        self.assertGreater(sum(1 for b in gnds if b.pcb_x < -half_l), 4)
        self.assertGreater(sum(1 for b in gnds if b.pcb_x > half_l), 4)
        self.assertGreater(sum(1 for b in gnds if b.pcb_y < -half_s), 4)
        self.assertGreater(sum(1 for b in gnds if b.pcb_y > half_s), 4)

    def test_eight_port_has_16_signal_wires_and_no_overhang_or_corner_overlap(self):
        v = defaults(port_count=8, pcb_length=40.0, pcb_side=40.0)
        gap = self._gap(v)
        all_bonds = bonds.layout(v, gap)
        sigs = [b for b in all_bonds if b.kind == bonds.SIGNAL]
        self.assertEqual(len(sigs), 16)
        copper_edge = v["chip_length"] / 2.0 - constraints.CHIP_COPPER_INSET

        boxes = list(self._pad_boxes(v, all_bonds))
        for x0, x1, y0, y1, kind in boxes:
            self.assertLessEqual(max(abs(x0), abs(x1)), copper_edge + 1e-9, f"{kind} overhangs x")
            self.assertLessEqual(max(abs(y0), abs(y1)), copper_edge + 1e-9, f"{kind} overhangs y")

        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                overlap = (
                    a[0] < b[1] - 1e-9 and b[0] < a[1] - 1e-9
                    and a[2] < b[3] - 1e-9 and b[2] < a[3] - 1e-9
                )
                if overlap:
                    self.assertEqual(
                        (a[4], b[4]), (bonds.SIGNAL, bonds.SIGNAL),
                        f"pads overlap: {a} vs {b}",
                    )

    def test_eight_port_signal_bonds_land_on_every_port_die_pad(self):
        v = defaults(port_count=8, pcb_length=40.0, pcb_side=40.0)
        ports = smp.port_layout(v)
        sigs = [b for b in bonds.layout(v, self._gap(v)) if b.kind == bonds.SIGNAL]
        for port in ports:
            near = [
                b for b in sigs
                if math.hypot(b.chip_x - port.chip_pad_x, b.chip_y - port.chip_pad_y)
                < v["cpw_trace_width"] / 2.0 + 1e-6
            ]
            self.assertEqual(len(near), 2, f"expected 2 signal bonds on {port.designator}")

    def test_file_round_trip_and_bare_board_for_multiport(self):
        v = defaults(port_count=8, pcb_length=40.0, pcb_side=40.0)
        original = bonds.layout(v, self._gap(v))
        path = os.path.join(tempfile.mkdtemp(), "bonds.txt")
        bonds.write_file(path, original)
        self.assertEqual(bonds.read_file(path), original)
        # Bare board has no bonds
        bare = dict(v, no_chip=1.0, pedestal_depth=0.0)
        self.assertEqual(bonds.layout(bare, self._gap(bare)), [])


class TestMultiportConstraints(unittest.TestCase):
    def test_valid_2_6_8_port_boards_pass_all_checks(self):
        cases = [
            defaults(port_count=2),
            defaults(port_count=6, pcb_length=50.0, pcb_side=36.0),
            defaults(port_count=6, pcb_length=36.0, pcb_side=36.0),
            defaults(port_count=6, pcb_length=40.0, pcb_side=40.0),
            defaults(port_count=8, pcb_length=36.0, pcb_side=36.0),
            defaults(port_count=8, pcb_length=40.0, pcb_side=40.0),
            defaults(port_count=6, pcb_length=40.0, pcb_side=40.0, no_chip=1.0, pedestal_depth=0.0),
            defaults(port_count=8, pcb_length=40.0, pcb_side=40.0, no_chip=1.0, pedestal_depth=0.0),
        ]
        for v in cases:
            with self.subTest(n=v["port_count"], L=v["pcb_length"], S=v["pcb_side"], nc=v["no_chip"]):
                self.assertIsNone(constraints.check_layout(v, RO3003))
                self.assertIsNone(constraints.check_smp_window(v))

    def test_unsupported_port_count_and_nonpositive_pitch_are_refused(self):
        for bad in (1, 3, 4, 10, 2.5):
            reason = constraints.check_layout(defaults(port_count=bad), RO3003)
            self.assertIsNotNone(reason)
            self.assertIn("port_count", reason)
        reason = constraints.check_layout(
            defaults(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=0.0), RO3003
        )
        self.assertIsNotNone(reason)
        self.assertIn("port_pitch", reason)

    def test_50x25_with_six_ports_and_default_port_space_is_refused(self):
        """pcb_side=25 (half=12.5) cannot hold a +-y SMP window/launch outside the die."""
        reason = constraints.check_layout(defaults(port_count=6), RO3003)
        self.assertIsNotNone(reason)
        self.assertIn("pcb_side", reason)

    def test_tight_port_pitch_colliding_adjacent_windows_is_refused(self):
        """Two 5.6 mm windows need at least 6.05 mm pitch for 0.45 mm lid clearance."""
        v = defaults(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=5.8)
        reason = constraints.check_smp_window(v)
        self.assertIsNotNone(reason)
        self.assertIn("port_pitch", reason)
        self.assertIsNotNone(constraints.check_layout(v, RO3003))

    def test_wide_port_pitch_colliding_with_corner_screws_is_refused(self):
        """Pushing paired ports outward hits the M2 corner screw countersink/keep-out."""
        # On 40x40 6-port, +-y windows at x=+-14.0 reach within 0.18 mm of the (16.5, 16.5) countersink.
        v = defaults(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=28.0)
        win_reason = constraints.check_smp_window(v)
        self.assertIsNotNone(win_reason)
        self.assertIn("countersink", win_reason)
        # With port_space=2.0 the PCB launch land also overlaps the corner screw keep-out block.
        v_pcb = defaults(port_count=8, pcb_length=40.0, pcb_side=40.0, port_pitch=26.0, port_space=2.0)
        screw_reason = constraints.check_screws(v_pcb, 0.17)
        self.assertIsNotNone(screw_reason)
        self.assertIn("SMP launch", screw_reason)

    def test_perpendicular_window_collision_on_small_square_board_is_refused(self):
        v = defaults(port_count=8, pcb_length=32.0, pcb_side=32.0, port_space=6.0, port_pitch=8.0)
        reason = constraints.check_smp_window(v)
        self.assertIsNotNone(reason)
        self.assertIn("SMP window", reason)

    def test_tight_fanout_band_on_narrow_six_port_board_is_refused(self):
        """50x25 with port_space=2.0 puts launch_inner - clear at 4.10 mm vs bonding 3.75 mm
        (0.35 mm free < trace + 2*gap), so the paired +-y fanout cannot fit."""
        v = defaults(port_count=6, pcb_length=50.0, pcb_side=25.0, port_space=2.0, port_pitch=8.0)
        reason = constraints.check_layout(v, RO3003)
        self.assertIsNotNone(reason)
        self.assertIn("fanout", reason)

    def test_tiny_die_refused_for_eight_port_ground_bond_room(self):
        v = defaults(
            port_count=8, pcb_length=40.0, pcb_side=40.0,
            chip_length=2.2, chip_side=2.2, pedestal_size=2.0, pedestal_corner_radius=0.5,
        )
        reason = constraints.check_layout(v, RO3003)
        self.assertIsNotNone(reason)
        self.assertIn("die", reason)

    def test_multiport_layout_catches_overlapping_smp_ground_lands(self):
        v = defaults(port_count=6, pcb_length=40.0, pcb_side=40.0, port_pitch=4.5)
        reason = constraints.check_multiport_layout(v, 0.17)
        self.assertIsNotNone(reason)
        self.assertIn("SMP footprints", reason)

    def test_screw_keepout_colliding_with_fanout_trace_is_caught(self):
        v = defaults(
            port_count=8, pcb_length=36.0, pcb_side=36.0,
            port_space=6.0, port_pitch=16.0, screw_inset=6.0, screw_keepout_diameter=6.0,
        )
        reason = constraints.check_screws(v, 0.17)
        self.assertIsNotNone(reason)
        self.assertTrue("screw" in reason and ("SMP" in reason or "fanout" in reason), reason)


class TestMultiportExports(unittest.TestCase):
    def test_copper_geometry_handles_vertical_and_45_deg_tracks_without_warnings(self):
        board = cg.BoardCopper(
            name="package",
            tracks=[
                cg.Track(cg.TOP, 0.0, -10.0, 0.0, -3.25, 0.2),    # vertical (90 deg)
                cg.Track(cg.TOP, 4.0, 7.0, 2.0, 5.0, 0.2),        # 45-degree fanout
                cg.Track(cg.BOTTOM, -4.0, -7.0, -2.0, -5.0, 0.2), # 45-degree on bottom
            ],
            pads=[
                cg.Pad(cg.TOP, 0.0, 11.5, 0.48, 1.4, 0.0),
                cg.Pad(cg.TOP, -11.5, 0.0, 0.48, 1.4, 90.0),
                cg.Pad(cg.TOP, 0.0, -11.5, 0.48, 1.4, 180.0),
                cg.Pad(cg.TOP, 11.5, 0.0, 0.48, 1.4, 270.0),
            ],
        )
        modeler = FakeModeler()
        messages = []
        created = cg.build(
            modeler, board, FRAME,
            top_face=STACK.pcb_top, bottom_face=STACK.pcb_bottom,
            thickness=STACK.copper_thickness, prefix="pcb", log=messages.append,
        )
        self.assertIn("pcb_copper_top", created)
        self.assertIn("pcb_copper_bottom", created)
        self.assertEqual(modeler.thickened, [], "must sweep explicitly, never call thicken_sheet")
        self.assertFalse([m for m in messages if "WARNING" in m], messages)
        # 1 vertical track + 4 quarter-turn rotated pads => 5 boxes
        self.assertEqual(len(modeler.boxes), 5)
        # 2 diagonal tracks swept explicitly: +thickness on top, -thickness on bottom
        sweep_ys = [vec[1] for _name, vec in modeler.swept]
        self.assertIn(STACK.copper_thickness, sweep_ys)
        self.assertIn(-STACK.copper_thickness, sweep_ys)
        # Round caps only on the 2 diagonal tracks (4 cylinders total), 0 on the vertical track
        self.assertEqual(len(modeler.cylinders), 4)

    def test_copper_geometry_builds_full_eight_port_board_cleanly(self):
        v = defaults(port_count=8, pcb_length=40.0, pcb_side=40.0)
        boards = cg.parse(_build_multiport_copper(v))
        modeler, messages = FakeModeler(), []
        created = cg.build(
            modeler, boards["package"], FRAME,
            top_face=STACK.pcb_top, bottom_face=STACK.pcb_bottom,
            thickness=STACK.copper_thickness, prefix="pcb", log=messages.append,
        )
        self.assertEqual(sorted(created), ["pcb_copper_bottom", "pcb_copper_top", "pcb_vias"])
        self.assertEqual(modeler.thickened, [])
        self.assertFalse([m for m in messages if "WARNING" in m], messages)

    def test_gerber_handles_vertical_45_deg_tracks_and_rotated_pads(self):
        v = defaults(port_count=8, pcb_length=40.0, pcb_side=40.0)
        text = _build_multiport_copper(v)
        # Add an arbitrary 45-deg pad and a region with coincident vertices
        text += "pad|top|5|5|0.4|0.8|45\n"
        text += "region|top|1,1,2,1,2,1,2,2,1,2,1,1\n"
        copper = fab_drawing.parse_package_copper(text)

        files = gerber.fab_set(v, copper, "eight_port")
        self.assertEqual(
            sorted(files),
            [
                "eight_port_B_Cu.gbr",
                "eight_port_Edge_Cuts.gbr",
                "eight_port_F_Cu.gbr",
                "eight_port_NPTH.drl",
                "eight_port_PTH.drl",
            ],
        )
        top = files["eight_port_F_Cu.gbr"]
        # Both 0/180 deg (0.48x1.4) and 90/270 deg (1.4x0.48) SMP pad apertures exist
        self.assertIn("R,0.48X1.4", top)
        self.assertIn("R,1.4X0.48", top)
        # Diagonal 45-deg tracks use a circular aperture of cpw_trace_width (0.48 mm)
        self.assertIn("C,0.48", top)
        # Vertical & horizontal stubs + 45-deg pad + top region all emit G36..G37 regions
        self.assertGreater(top.count("G36*"), 16)
        self.assertEqual(top.count("G36*"), top.count("G37*"))
        self.assertTrue(top.rstrip().endswith("M02*"))

    def test_fab_drawing_builds_valid_legible_pdf_for_six_and_eight_ports(self):
        for n in (6, 8):
            v = defaults(port_count=n, pcb_length=40.0, pcb_side=40.0)
            copper = fab_drawing.parse_package_copper(_build_multiport_copper(v))
            doc = fab_drawing.build(v, TMM, copper, "run_mp", f"ports_{n}")
            page = doc.pages[0]
            ops = "\n".join(page._ops)
            self.assertIn(f"{n} SMP ports", ops)
            # All text stays on A3 sheet and >= MIN_TEXT_PT
            pt = simple_pdf.PT_PER_MM
            for op in page._ops:
                m = re.match(r"BT /F\d ([\d.]+) Tf ([\d.\-]+) ([\d.\-]+) Td", op)
                if m:
                    self.assertGreaterEqual(float(m.group(1)), fab_drawing.MIN_TEXT_PT - 0.01)
                    self.assertTrue(0 <= float(m.group(2)) / pt <= page.width, op)
                    self.assertTrue(0 <= float(m.group(3)) / pt <= page.height, op)
            data = doc.to_bytes()
            self.assertTrue(data.startswith(b"%PDF-1.4"))
            self.assertTrue(data.rstrip().endswith(b"%%EOF"))


if __name__ == "__main__":
    unittest.main()

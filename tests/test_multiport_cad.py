"""Multi-port (2, 6, 8) SolidWorks drawing layout and lid builder unit tests.

Pure Python tests (no SolidWorks COM required). Verifies:
- port_count=2 lid and box layouts stay 100% backwards-compatible with existing
  drawing templates (`base_parts/lid_inside.layout.json`, `box.layout.json`);
- port_count=6 and port_count=8 lid_layout, relief_sections, and measure_relief
  handle 4-sided paired windows, port_pitch, fanout relief pockets, and 1.0 mm
  launch steps cleanly across 36x36, 40x40, and 50x36 boards;
- box_layout keeps views on the ISO A3 sheet and keeps section floor picks clear
  of corner screw bores on compact square multi-port boards;
- base_parts/add_multiport_lid.py analytical volume deltas, suppression logic,
  and temporary equation generation match the 4-sided geometry contract.

Run: python -m unittest tests.test_multiport_cad
"""
import importlib.util
import math
import os
import tempfile
import unittest

from microwave_package import paths
from microwave_package.design import solidworks_drawing as sd
from microwave_package.design import solidworks_template as tpl

BASE_VALUES = {
    "pcb_length": 50.0,
    "pcb_side": 25.0,
    "wall_width": 1.0,
    "wing_length": 5.0,
    "wing_width": 1.0,
    "pedestal_depth": 0.5,
    "no_chip": 0.0,
    "screws_on": 1.0,
    "screw_inset": 3.5,
    "screw_clearance_diameter": 2.3,
    "screw_tap_diameter": 1.6,
    "screw_engagement": 3.0,
    "port_count": 2.0,
    "port_pitch": 8.0,
    "port_length": 5.1,
    "port_width": 5.1,
    "port_space": 6.0,
    "smp_window_extra": 0.25,
    "smp_window_radius": 1.0,
    "chip_length": 6.3,
    "chip_side": 6.3,
    "bonding_clearence": 0.6,
    "bond_height": 0.2,
    "route_width": 1.2,
    "route_clearence": 0.3,
    "lid_width": 1.5,
}
MEASURED = {"channel": 0.3, "end": 0.4, "pocket": 0.4}


def expected_values(view):
    return [round(d.expected, 3) for d in view.dims if d.expected is not None]


def load_add_multiport_lid():
    path = os.path.join(str(paths.BASE_PARTS_DIR), "add_multiport_lid.py")
    spec = importlib.util.spec_from_file_location("add_multiport_lid", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_add_channeled_lid():
    path = os.path.join(str(paths.BASE_PARTS_DIR), "add_channeled_lid.py")
    spec = importlib.util.spec_from_file_location("add_channeled_lid", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _RayProbeModel:
    """Minimal mock of SolidWorks ModelDoc2 for testing `measure_relief`."""

    def __init__(self, depth_fn):
        self.depth_fn = depth_fn
        self.probes = []
        self._pt = None
        self.Extension = self
        self.SelectionManager = self

    def ClearSelection2(self, flag):
        self._pt = None

    def SelectByRay(self, x, y, z, dx, dy, dz, radius, kind, append, mark, option):
        u, v = round(x * 1000.0, 4), round(z * 1000.0, 4)
        self.probes.append((u, v))
        d = self.depth_fn(u, v)
        self._pt = None if d is None else d / 1000.0
        return d is not None

    def GetSelectedObjectCount2(self, mark):
        return 0 if self._pt is None else 1

    def GetSelectionPoint2(self, index, mark):
        return (0.0, self._pt, 0.0)


class TestTwoPortUnchanged(unittest.TestCase):
    def test_2port_lid_layout_keeps_template_ids_and_cuts(self):
        layout = sd.lid_layout(BASE_VALUES, 1.5, MEASURED)
        views = {v.key: v for v in layout}
        self.assertEqual(views["sec_g"].section_at, 13.65 / 2.0)
        self.assertEqual(views["sec_g"].scale, 2.5)
        self.assertEqual(views["sec_g_detail"].detail_at, (0.45, 0.0))
        self.assertEqual(views["sec_h_detail"].detail_at, (0.45, 0.0))
        self.assertEqual(len(views["inner"].dims), 8)

    def test_2port_measure_relief_is_backwards_compatible_without_values(self):
        m = _RayProbeModel(lambda u, v: {6.95: 0.3, 13.4: 0.4, 2.0: 0.4}.get(round(u, 2)))
        found = sd.measure_relief(m, 13.9)
        self.assertEqual(found, {"channel": 0.3, "end": 0.4, "pocket": 0.4})
        self.assertEqual(m.probes, [(6.95, 0.0), (13.4, 0.0), (2.0, 2.0)])

    def test_2port_box_layout_keeps_default_floor_pick(self):
        views = {v.key: v for v in sd.box_layout(BASE_VALUES, 4.951)}
        self.assertEqual(views["sec_a"].dims[0].a[0], -15.0)
        self.assertEqual(views["sec_b"].dims[1].b[0], -15.0)


class TestSixPortLidLayout(unittest.TestCase):
    def views(self, L=40.0, S=40.0, **over):
        vals = {**BASE_VALUES, "port_count": 6.0, "pcb_length": L, "pcb_side": S, **over}
        return {v.key: v for v in sd.lid_layout(vals, 1.5, MEASURED)}

    def test_inner_face_dimensions_both_axes_pitch_and_relief_width(self):
        # 40x40: outer = 20 - 6 + 0.25 = 14.25, inner = 14.25 - 5.6 = 8.65
        # Channeled lid replaces 9.2 mm wide pocket with 1.2 mm route_width on +/-y straight leg.
        views = self.views(40.0, 40.0)
        vals = expected_values(views["inner"])
        for exp in (40.0, 17.3, 28.5, 5.6, 1.2, 8.0):
            self.assertIn(exp, vals)
        self.assertEqual(vals.count(1.2), 2)
        self.assertNotIn(9.2, vals)

    def test_asymmetric_50x36_dimensions_distinct_x_and_y_window_spans(self):
        # X: outer = 25 - 6 + 0.25 = 19.25 (2x=38.5), inner = 13.65 (2x=27.3)
        # Y: outer = 18 - 6 + 0.25 = 12.25 (2x=24.5), inner = 6.65 (2x=13.3);
        # +/-y 36 mm side has no straight upper leg >= 0.2 mm, so 9.2 mm pocket dim is dropped.
        views = self.views(50.0, 36.0)
        vals = expected_values(views["inner"])
        for exp in (50.0, 36.0, 27.3, 38.5, 13.3, 24.5, 8.0, 1.2):
            self.assertIn(exp, vals)
        self.assertNotIn(9.2, vals)

    def test_sec_g_stays_clear_of_chip_pocket_and_launch_step_on_36x36(self):
        # 36x36: chip_pocket_x = 3.75, inner_x = 6.65, launch step starts at 5.65
        views = self.views(36.0, 36.0)
        cut_g = views["sec_g"].section_at
        self.assertGreater(cut_g, 3.75)
        self.assertLess(cut_g, 5.65)
        self.assertAlmostEqual(cut_g, 4.70, places=6)
        self.assertEqual(views["sec_g_detail"].detail_at[1], 0.0)
        self.assertEqual(views["sec_h_detail"].detail_at[1], 0.0)

    def test_6port_declines_2port_template_on_50x36(self):
        sidecar = tpl.load_sidecar("lid_inside")
        self.assertIsNotNone(sidecar)
        vals = {**BASE_VALUES, "port_count": 6.0, "pcb_length": 50.0, "pcb_side": 36.0}
        layout = sd.lid_layout(vals, 1.5, MEASURED)
        ok, _why = tpl.usable(layout, sidecar)
        self.assertFalse(ok)

    def test_6port_measure_relief_probes_channel_end_and_pocket(self):
        vals = {**BASE_VALUES, "port_count": 6.0, "pcb_length": 36.0, "pcb_side": 36.0}
        m = _RayProbeModel(lambda u, v: 0.3 if abs(u - 4.7) < 0.01 else 0.4)
        found = sd.measure_relief(m, 6.65, values=vals)
        self.assertEqual(found, {"channel": 0.3, "end": 0.4, "pocket": 0.4})
        self.assertEqual(m.probes, [(4.7, 0.0), (6.15, 0.0), (2.0, 2.0)])

    def test_all_dimension_ids_unique_and_details_inside_sheet(self):
        for L, S in ((36.0, 36.0), (40.0, 40.0), (50.0, 36.0)):
            views = self.views(L, S)
            for key, view in views.items():
                ids = [d.id for d in view.dims]
                self.assertEqual(len(ids), len(set(ids)), f"{L}x{S} {key}")
                if key.endswith("_detail"):
                    radius = view.scale * view.detail_radius / 1000.0
                    self.assertGreater(view.x - radius, sd.MARGIN)
                    self.assertLess(view.x + radius, sd.SHEET_W - sd.MARGIN)
                    if view.x + radius > 0.26:
                        self.assertGreater(view.y - radius, 0.06)


class TestEightPortLidLayout(unittest.TestCase):
    def views(self, L=40.0, S=40.0, **over):
        vals = {**BASE_VALUES, "port_count": 8.0, "pcb_length": L, "pcb_side": S, **over}
        return {v.key: v for v in sd.lid_layout(vals, 1.5, MEASURED)}

    def test_inner_face_dimensions_paired_windows_pitch_and_relief_pocket(self):
        views_8 = self.views(40.0, 40.0, port_pitch=8.0)
        vals_8 = expected_values(views_8["inner"])
        self.assertEqual(vals_8.count(8.0), 2)
        self.assertIn(1.2, vals_8)
        self.assertNotIn(9.2, vals_8)

        views_10 = self.views(40.0, 40.0, port_pitch=10.0)
        vals_10 = expected_values(views_10["inner"])
        # pitch=10.0 appears twice (X-pair and Y-pair); wide 11.2 dim is replaced by 1.2 channel width
        # on the straight upper leg [7.2943, 7.6500].
        self.assertEqual(vals_10.count(10.0), 2)
        self.assertNotIn(11.2, vals_10)
        self.assertIn(1.2, vals_10)
        for exp in (40.0, 17.3, 28.5, 5.6):
            self.assertIn(exp, vals_10)

    def test_sec_g_and_sec_h_target_channel_and_paired_launch_step(self):
        # 40x40, pitch=8.0 -> straight upper leg [7.1360, 7.6500] -> sec_g at 7.3930, y = 4.0
        views_40 = self.views(40.0, 40.0)
        self.assertAlmostEqual(views_40["sec_g"].section_at, 7.393014, places=5)
        self.assertAlmostEqual(views_40["sec_g_detail"].detail_at[1], 4.0, places=6)
        self.assertAlmostEqual(views_40["sec_h_detail"].detail_at[1], 4.0, places=6)

        # 36x36, pitch=8.0 -> straight span 0.19 < 0.2 mm -> sec_g at mid_x=5.125 (> nb1=5.00, y=4.0)
        views_36 = self.views(36.0, 36.0)
        cut_g = views_36["sec_g"].section_at
        self.assertGreater(cut_g, 4.6)
        self.assertLess(cut_g, 5.65)
        self.assertAlmostEqual(cut_g, 5.125, places=6)
        self.assertAlmostEqual(views_36["sec_g_detail"].detail_at[1], 4.0, places=6)
        self.assertAlmostEqual(views_36["sec_h_detail"].detail_at[1], 4.0, places=6)

        # Both 40x40 and 36x36 sec_g_detail carry channel width (1.2) + depth (0.3 +- 0.02)
        for views in (views_40, views_36):
            g_widths = [d for d in views["sec_g_detail"].dims if d.kind == "v"]
            self.assertEqual([d.expected for d in g_widths], [1.2])
            g_depths = [d for d in views["sec_g_detail"].dims if d.kind == "h"]
            self.assertEqual(len(g_depths), 1)
            self.assertEqual(g_depths[0].expected, 0.3)
            self.assertEqual(g_depths[0].tolerance, sd.RELIEF_TOLERANCE)
            h_widths = [d for d in views["sec_h_detail"].dims if d.kind == "v"]
            self.assertEqual([d.expected for d in h_widths], [1.2])
            h_deeps = [d for d in views["sec_h_detail"].dims if d.group == "deep"]
            self.assertEqual([d.expected for d in h_deeps], [0.4])

    def test_8port_measure_relief_probes_channel_and_paired_launch(self):
        # 40x40 pitch=8: straight upper leg probe (7.3930, 4.0), launch (8.15, 4.0), pocket (2.0, 2.0)
        vals_8 = {**BASE_VALUES, "port_count": 8.0, "pcb_length": 40.0, "pcb_side": 40.0, "port_pitch": 8.0}
        cut_8, lat_8 = sd._lid_channel_probe(vals_8, 8.65)
        self.assertAlmostEqual(cut_8, 7.393014, places=5)
        self.assertAlmostEqual(lat_8, 4.0, places=6)
        m8 = _RayProbeModel(lambda u, v: 0.3 if abs(u - cut_8) < 0.01 and abs(v - 4.0) < 0.01 else 0.4)
        found8 = sd.measure_relief(m8, 8.65, values=vals_8)
        self.assertEqual(found8, {"channel": 0.3, "end": 0.4, "pocket": 0.4})
        self.assertEqual(m8.probes, [(round(cut_8, 4), 4.0), (8.15, 4.0), (2.0, 2.0)])

        # 40x40 pitch=9: dn=2.65, nb1=7.00, straight upper leg [7.2660, 7.65] -> mid=7.4580, lat=4.5
        vals_9 = {**BASE_VALUES, "port_count": 8.0, "pcb_length": 40.0, "pcb_side": 40.0, "port_pitch": 9.0}
        cut_9, lat_9 = sd._lid_channel_probe(vals_9, 8.65)
        self.assertAlmostEqual(cut_9, 7.458017, places=5)
        self.assertAlmostEqual(lat_9, 4.5, places=6)
        m9 = _RayProbeModel(lambda u, v: 0.3 if abs(u - cut_9) < 0.01 and abs(v - 4.5) < 0.01 else 0.4)
        found9 = sd.measure_relief(m9, 8.65, values=vals_9)
        self.assertEqual(found9, {"channel": 0.3, "end": 0.4, "pocket": 0.4})
        self.assertEqual(m9.probes, [(round(cut_9, 4), 4.5), (8.15, 4.5), (2.0, 2.0)])

        # 40x40 pitch=10: straight upper leg [7.2944, 7.6500] -> mid=7.4722, lat=5.0
        vals_10 = {**BASE_VALUES, "port_count": 8.0, "pcb_length": 40.0, "pcb_side": 40.0, "port_pitch": 10.0}
        cut_10, lat_10 = sd._lid_channel_probe(vals_10, 8.65)
        self.assertAlmostEqual(cut_10, 7.472196, places=5)
        self.assertAlmostEqual(lat_10, 5.0, places=6)

        # 36x36 pitch=8: straight upper leg span < 0.2 mm -> mid_x=5.125 (> nb1=5.00), lat=4.0
        vals_36 = {**BASE_VALUES, "port_count": 8.0, "pcb_length": 36.0, "pcb_side": 36.0, "port_pitch": 8.0}
        cut_36, lat_36 = sd._lid_channel_probe(vals_36, 6.65)
        self.assertAlmostEqual(cut_36, 5.125, places=6)
        self.assertAlmostEqual(lat_36, 4.0, places=6)

    def test_all_8port_views_have_unique_ids_and_fit_sheet(self):
        for L, S in ((36.0, 36.0), (40.0, 40.0), (50.0, 36.0)):
            views = self.views(L, S)
            for key, view in views.items():
                ids = [d.id for d in view.dims]
                self.assertEqual(len(ids), len(set(ids)), f"{L}x{S} {key}")
                if not view.rotated and not key.endswith("_detail"):
                    width = view.scale * view.extent[0] / 1000.0
                    self.assertLess(view.x + width / 2, sd.SHEET_W - sd.MARGIN, f"{L}x{S} {key}")
                    self.assertGreater(view.x - width / 2, sd.MARGIN, f"{L}x{S} {key}")
                if view.rotated and not key.endswith("_detail"):
                    # rotated section: extent[0] (side) runs vertically on the sheet
                    height = view.scale * view.extent[0] / 1000.0
                    self.assertLess(height, 0.070, f"{L}x{S} {key} would crowd adjacent sections")


class TestMultiportBoxLayout(unittest.TestCase):
    def test_box_layout_fits_sheet_and_clears_screw_bore_on_compact_square_boards(self):
        for L, S in ((36.0, 36.0), (40.0, 40.0), (50.0, 36.0)):
            vals = {**BASE_VALUES, "port_count": 8.0, "pcb_length": L, "pcb_side": S}
            views = {v.key: v for v in sd.box_layout(vals, 4.951)}
            screw_x = -(L / 2.0 - 3.5)
            floor_pick = views["sec_a"].dims[0].a[0]
            # Floor pick must stay strictly clear of the M2 tap bore (radius 0.8 mm)
            self.assertGreater(abs(floor_pick - screw_x), 2.0, f"{L}x{S}")
            self.assertLess(floor_pick, -3.5, f"{L}x{S}")
            for view in views.values():
                width = view.scale * view.extent[0] / 1000.0
                self.assertLess(view.x + width / 2 + 0.03, sd.SHEET_W - sd.MARGIN, f"{L}x{S} {view.key}")
                self.assertGreater(view.x - width / 2 - 0.02, sd.MARGIN, f"{L}x{S} {view.key}")


class TestAddMultiportLidMath(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_add_multiport_lid()

    def test_expected_delta_2_to_6_on_40x40(self):
        v = {**BASE_VALUES, "pcb_length": 40.0, "pcb_side": 40.0}
        # 4 windows: 4 * (5.6^2 - (4 - pi)*1^2) * 1.5 = 183.009556
        # Relief_Y: 2 * (8.0 + 1.2) * (8.65 - 3.75) * 0.3 = 27.048
        # Relief_End_Y extra: 4 * 1.0 * 1.2 * (0.4 - 0.3) = 0.48
        a_win = 5.6 ** 2 - (4.0 - math.pi)
        expected = -(4.0 * a_win * 1.5 + 2.0 * 9.2 * 4.90 * 0.3 + 4.0 * 1.2 * 0.1)
        self.assertAlmostEqual(self.mod.expected_delta_2_to_6(v), expected, places=6)

    def test_expected_delta_6_to_8_accounts_for_relief_corner_overlap(self):
        v = {**BASE_VALUES, "pcb_length": 40.0, "pcb_side": 40.0}
        a_win = 5.6 ** 2 - (4.0 - math.pi)
        restored = 2.0 * a_win * 1.5 + 2.0 * 1.2 * 4.90 * 0.3 + 2.0 * 1.2 * 0.1
        # Overlap between Relief_X8 (|y| <= 4.6) and Relief_Y (|x| <= 4.6) outside chip pocket (3.75):
        # 4 squares of (4.6 - 3.75)^2 = 4 * 0.85^2 = 2.89 mm^2 at depth 0.3 mm -> 0.867 mm^3
        overlap = 4.0 * (4.6 - 3.75) ** 2 * 0.3
        cut = 4.0 * a_win * 1.5 + 2.0 * 9.2 * 4.90 * 0.3 - overlap + 4.0 * 1.2 * 0.1
        self.assertAlmostEqual(self.mod.expected_delta_6_to_8(v), restored - cut, places=6)

    def test_deeper_route_clearence_zeroes_launch_step_extra_delta(self):
        v_03 = {**BASE_VALUES, "pcb_length": 40.0, "pcb_side": 40.0, "route_clearence": 0.3}
        v_05 = {**BASE_VALUES, "pcb_length": 40.0, "pcb_side": 40.0, "route_clearence": 0.5}
        # At route_clearence = 0.5 (> 0.4), Relief_End_Y adds zero extra volume beyond Relief_Y
        a_win = 5.6 ** 2 - (4.0 - math.pi)
        exp_05 = -(4.0 * a_win * 1.5 + 2.0 * 9.2 * 4.90 * 0.5)
        self.assertAlmostEqual(self.mod.expected_delta_2_to_6(v_05), exp_05, places=6)
        self.assertLess(self.mod.expected_delta_2_to_6(v_05), self.mod.expected_delta_2_to_6(v_03))

    def test_write_temp_equations_injects_port_pitch_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            dst = os.path.join(tmp, "out.txt")
            self.mod.write_temp_equations(
                str(paths.DEFAULT_EQUATIONS_FILE), dst,
                {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 8},
                port_pitch=9.5,
            )
            with open(dst, encoding="utf-8") as f:
                text = f.read()
            self.assertIn('"pcb_length"= 40.0', text)
            self.assertIn('"pcb_side"= 40.0', text)
            self.assertIn('"port_count"= 8', text)
            self.assertIn('"port_pitch"= 9.5', text)
            # Keep every new equation line under SolidWorks' 400-char import limit
            for line in text.splitlines():
                if line.lstrip().startswith('"port_pitch"'):
                    self.assertLessEqual(len(line), 400)


class TestAddChanneledLidMath(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_add_channeled_lid()
        cls.multi = load_add_multiport_lid()

    def test_40x40_channel_polygon_area_and_exact_open_to_channeled_deltas(self):
        v = {**BASE_VALUES, "pcb_length": 40.0, "pcb_side": 40.0, "launch_clearance": 0.2}
        poly = self.mod.channel_polygon_quadrant(v, "y")
        self.assertEqual(len(poly), 8)
        # 4*area matches 28.341446 mm^2 (launch-step end included up to xi=8.65)
        area4 = 4.0 * self.mod.channel_polygon_area(v, "y")
        self.assertAlmostEqual(area4, 28.341445866022838, places=6)

        d6 = self.mod.expected_delta_open_to_channeled(v, 6)
        d8 = self.mod.expected_delta_open_to_channeled(v, 8)
        self.assertAlmostEqual(d6, 18.545566, places=4)
        self.assertAlmostEqual(d8, 36.224132, places=4)
        self.assertAlmostEqual(self.mod.expected_volume_40x40_6p(v=v), 2046.1343, delta=2e-4)
        self.assertAlmostEqual(self.mod.expected_volume_40x40_8p(v=v), 1949.4151, delta=2e-4)

    def test_channeled_step_deltas_consistent_with_open_deltas(self):
        for L, S, extra in (
            (40.0, 40.0, {}),
            (36.0, 36.0, {}),
            (50.0, 36.0, {}),
            (40.0, 40.0, {"port_pitch": 10.0}),
            (40.0, 40.0, {"route_width": 1.4}),
            (40.0, 40.0, {"route_clearence": 0.25}),
        ):
            v = {**BASE_VALUES, "pcb_length": L, "pcb_side": S, "launch_clearance": 0.2, **extra}
            d26_open = self.multi.expected_delta_2_to_6(v)
            d68_open = self.multi.expected_delta_6_to_8(v)
            d_o2c_6 = self.mod.expected_delta_open_to_channeled(v, 6)
            d_o2c_8 = self.mod.expected_delta_open_to_channeled(v, 8)
            self.assertAlmostEqual(
                self.mod.expected_delta_2_to_6_channeled(v),
                d26_open + d_o2c_6,
                places=6,
            )
            self.assertAlmostEqual(
                self.mod.expected_delta_6_to_8_channeled(v),
                d68_open + (d_o2c_8 - d_o2c_6),
                places=6,
            )

    def test_clamping_preserves_end_segments_and_full_channel_width(self):
        for L, S, pitch in ((40.0, 40.0, 8.0), (36.0, 36.0, 8.0), (50.0, 36.0, 8.0), (40.0, 40.0, 10.0)):
            v = {**BASE_VALUES, "pcb_length": L, "pcb_side": S, "port_pitch": pitch, "launch_clearance": 0.2}
            for axis in ("y", "x"):
                p = self.mod.channel_params(v, axis=axis)
                self.assertLessEqual(p["n_b1"] + p["miter"], p["xi"] - 0.05 + 1e-9)
                self.assertGreater(p["n_b2"] - p["miter"], p["cp"] + 0.05)
                # Perpendicular width between outer and inner diagonal walls equals route_width
                dn = p["n_b1"] - p["n_b2"]
                dt = p["dt"]
                width_diag = 2.0 * (p["hw"] * dn + p["miter"] * dt) / math.hypot(dt, dn)
                self.assertAlmostEqual(width_diag, v["route_width"], places=6)

    def test_suppression_equations_and_normalize_lhs(self):
        self.assertEqual(
            self.mod.SUPPRESS_CHANNELS_Y,
            'IIF ( "port_count" > 5 , IIF ( "no_chip" > 0.5 , 1 , 0 ) , 1 )',
        )
        self.assertEqual(
            self.mod.SUPPRESS_CHANNELS_X8,
            'IIF ( "port_count" > 7 , IIF ( "no_chip" > 0.5 , 1 , 0 ) , 1 )',
        )
        self.assertEqual(self.mod.SUPPRESS_LEGACY_OPEN, "1")
        self.assertEqual(self.mod.normalize_lhs('"Relief_Y@lid_inside.Part"=0'), "Relief_Y")
        self.assertEqual(self.mod.normalize_lhs('"Relief_X8\uff20lid_inside.Part"=0'), "Relief_X8")

    def test_chip_to_bare_channeled_and_quadrant_symmetry(self):
        import importlib.util
        no_chip_path = os.path.join(str(paths.BASE_PARTS_DIR), "add_no_chip_lid_cut.py")
        spec = importlib.util.spec_from_file_location("add_no_chip_lid_cut", no_chip_path)
        no_chip_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(no_chip_mod)

        v = {**BASE_VALUES, "pcb_length": 40.0, "pcb_side": 40.0, "chip_pocket_radius": 1.0, "launch_clearance": 0.2}
        for pc in (6, 8):
            self.assertAlmostEqual(
                self.mod.expected_delta_chip_to_bare_channeled(v, pc),
                no_chip_mod.expected_delta_chip_to_bare(v, pc) - self.mod.expected_delta_open_to_channeled(v, pc),
                places=6,
            )
        q_pp = self.mod.channel_polygon_xy(v, axis="x", sx=1, sy=1)
        q_np = self.mod.channel_polygon_xy(v, axis="x", sx=-1, sy=1)
        self.assertEqual(q_np, [(-x, y) for x, y in q_pp])


if __name__ == "__main__":
    unittest.main()

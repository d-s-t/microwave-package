"""Bare-board (`no_chip = 1`) lid geometry math and SolidWorks drawing layout tests.

Pure Python (no SolidWorks COM required). Verifies:
- `base_parts/add_no_chip_lid_cut.py` analytical chip-to-bare volume deltas for
  2-port, 6-port, and 8-port lids, equation LHS normalization, and nested IIF
  guards;
- `solidworks_drawing.lid_layout`, `relief_sections`, and `measure_relief` omit
  the chip pocket dimension, Section K / Detail O, and pocket ray probe when
  `no_chip > 0.5`, while keeping `no_chip = 0` untouched;
- `solidworks_template` classifies `sec_k` / `sec_k_detail` as `views_gone` and
  the chip-pocket width dim as `absent` on a 2-port bare board so the existing
  2-port drawing template remains usable.

Run: python -m unittest tests.test_no_chip_lid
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
    "pedestal_depth": 0.0,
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
    "chip_pocket_radius": 1.0,
    "bonding_clearence": 0.6,
    "bond_height": 0.2,
    "route_width": 1.2,
    "route_clearence": 0.3,
    "lid_width": 1.5,
}
MEASURED_CHIP = {"channel": 0.3, "end": 0.4, "pocket": 0.4}
MEASURED_BARE = {"channel": 0.3, "end": 0.4}


def load_add_no_chip_lid():
    path = os.path.join(str(paths.BASE_PARTS_DIR), "add_no_chip_lid_cut.py")
    spec = importlib.util.spec_from_file_location("add_no_chip_lid_cut", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _RayProbeModel:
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


class TestAddNoChipLidMath(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_add_no_chip_lid()

    def test_chip_pocket_volume_matches_rounded_7p5_square(self):
        # 7.5 x 7.5 mm minus 4 corner fillets of R=1.0 mm, depth 0.4 mm
        expected = (7.5 * 7.5 - (4.0 - math.pi) * 1.0 ** 2) * 0.4
        self.assertAlmostEqual(self.mod.chip_pocket_volume(BASE_VALUES), expected, places=6)

    def test_expected_delta_2port_chip_to_bare(self):
        # Restores 0.4 mm chip pocket, cuts 7.5 x 1.2 x 0.3 mm center channel
        v_pocket = (7.5 * 7.5 - (4.0 - math.pi)) * 0.4
        v_center = 7.5 * 1.2 * 0.3
        self.assertAlmostEqual(
            self.mod.expected_delta_chip_to_bare(BASE_VALUES, 2),
            v_pocket - v_center,
            places=6,
        )

    def test_expected_delta_6port_chip_to_bare(self):
        v = {**BASE_VALUES, "pcb_length": 40.0, "pcb_side": 40.0}
        v_pocket = (7.5 * 7.5 - (4.0 - math.pi)) * 0.4
        # Added relief area = 2*3.75*1.2 + 2*3.75*9.2 - 9.2*1.2 = 9.0 + 69.0 - 11.04 = 66.96 mm^2
        added = (7.5 * 1.2 + 7.5 * 9.2 - 9.2 * 1.2) * 0.3
        self.assertAlmostEqual(
            self.mod.expected_delta_chip_to_bare(v, 6),
            v_pocket - added,
            places=6,
        )

    def test_expected_delta_8port_chip_to_bare(self):
        v = {**BASE_VALUES, "pcb_length": 40.0, "pcb_side": 40.0}
        v_pocket = (7.5 * 7.5 - (4.0 - math.pi)) * 0.4
        # Because (port_pitch + route_width)/2 = 4.6 >= 3.75, the full 7.5x7.5 square
        # (including its R1 corners) is cut to route_clearence = 0.3 mm
        added = 7.5 * 7.5 * 0.3
        self.assertAlmostEqual(
            self.mod.expected_delta_chip_to_bare(v, 8),
            v_pocket - added,
            places=6,
        )

    def test_normalize_lhs_strips_quotes_part_suffix_and_fullwidth_at(self):
        self.assertEqual(
            self.mod.normalize_lhs('"D1@Sketch17@lid_inside.Part"=IIF(...)'),
            "D1@Sketch17",
        )
        self.assertEqual(
            self.mod.normalize_lhs('"D2\uff20Sketch14"=3.75'),
            "D2@Sketch14",
        )
        self.assertEqual(
            self.mod.normalize_lhs('"Cut-Extrude14"= IIF ( "no_chip" > 0.5 , 1 , 0 )'),
            "Cut-Extrude14",
        )

    def test_guard2_and_write_temp_equations(self):
        expr = self.mod.guard2('"port_count" < 7', '"no_chip" > 0.5', '"route_width" / 2', 0.6)
        self.assertEqual(
            expr,
            'IIF ( "port_count" < 7 , IIF ( "no_chip" > 0.5 , "route_width" / 2 , 0.6 ) , 0.6 )',
        )
        with tempfile.TemporaryDirectory() as tmp:
            dst = os.path.join(tmp, "eq.txt")
            self.mod.write_temp_equations(
                str(paths.DEFAULT_EQUATIONS_FILE), dst,
                {"pcb_length": 150.0, "no_chip": 1},
            )
            with open(dst, encoding="utf-8") as f:
                text = f.read()
            self.assertIn('"pcb_length"= 150.0', text)
            self.assertIn('"no_chip"= 1', text)


class TestBareBoardLidDrawing(unittest.TestCase):
    def test_2port_bare_lid_omits_chip_pocket_dim_and_sec_k_keeping_other_ids(self):
        chip = {v.key: v for v in sd.lid_layout(BASE_VALUES, 1.5, MEASURED_CHIP)}
        bare = {v.key: v for v in sd.lid_layout({**BASE_VALUES, "no_chip": 1.0}, 1.5, MEASURED_BARE)}

        self.assertIn("sec_k", chip)
        self.assertIn("sec_k_detail", chip)
        self.assertNotIn("sec_k", bare)
        self.assertNotIn("sec_k_detail", bare)
        self.assertEqual(bare["sec_g_detail"].detail_label, "M")
        self.assertEqual(bare["sec_h_detail"].detail_label, "N")

        # Chip pocket width dim is dropped from inner face; all remaining dim IDs match
        self.assertEqual(len(chip["inner"].dims), 8)
        self.assertEqual(len(bare["inner"].dims), 7)
        chip_ids = [d.id for d in chip["inner"].dims]
        bare_ids = [d.id for d in bare["inner"].dims]
        self.assertEqual(bare_ids, [i for i in chip_ids if i != "inner:h.above.0.1"])

    def test_2port_bare_lid_uses_2port_template_and_drops_pocket_views_cleanly(self):
        chip_layout = sd.lid_layout(BASE_VALUES, 1.5, MEASURED_CHIP)
        names = {v.key: "View " + v.key for v in chip_layout}
        placed = {(v.key, d.id): f"D{i}@{names[v.key]}" for v in chip_layout for i, d in enumerate(v.dims)}
        sidecar = tpl.make_sidecar("lid_inside", "lid_inside.SLDPRT", chip_layout, names, placed)

        bare_layout = sd.lid_layout({**BASE_VALUES, "no_chip": 1.0}, 1.5, MEASURED_BARE)
        ok, why = tpl.usable(bare_layout, sidecar)
        self.assertTrue(ok, why)
        plan = tpl.classify_dims(bare_layout, sidecar)
        self.assertEqual(plan["views_gone"], ["sec_k", "sec_k_detail"])
        self.assertEqual(plan["absent"], ["inner|inner:h.above.0.1"])

    def test_6port_and_8port_bare_lids_omit_chip_pocket_and_keep_sec_g_clear(self):
        for pc in (6.0, 8.0):
            chip = {v.key: v for v in sd.lid_layout(
                {**BASE_VALUES, "port_count": pc, "pcb_length": 40.0, "pcb_side": 40.0, "no_chip": 0.0},
                1.5, MEASURED_CHIP,
            )}
            bare = {v.key: v for v in sd.lid_layout(
                {**BASE_VALUES, "port_count": pc, "pcb_length": 40.0, "pcb_side": 40.0, "no_chip": 1.0},
                1.5, MEASURED_BARE,
            )}
            self.assertNotIn("sec_k", bare)
            self.assertNotIn("sec_k_detail", bare)
            self.assertEqual(len(bare["inner"].dims), len(chip["inner"].dims) - 1)
            # On 6-port and 8-port bare boards, Relief_Y_Bare spans |x| <= (pitch + rw)/2 = 4.6 mm;
            # sec_g must sit strictly beyond 4.6 mm and before the launch step at 7.65 mm.
            self.assertGreater(bare["sec_g"].section_at, 4.6)
            self.assertLess(bare["sec_g"].section_at, 7.65)
            self.assertAlmostEqual(bare["sec_g"].section_at, (4.6 + 7.65) / 2.0, places=6)

    def test_measure_relief_skips_pocket_probe_when_bare(self):
        vals_2p = {**BASE_VALUES, "no_chip": 1.0}
        m2 = _RayProbeModel(lambda u, v: 0.3 if abs(u - 6.825) < 0.01 else 0.4)
        found2 = sd.measure_relief(m2, 13.65, values=vals_2p)
        self.assertEqual(found2, {"channel": 0.3, "end": 0.4})
        self.assertEqual(m2.probes, [(6.825, 0.0), (13.15, 0.0)])

        vals_6p = {**BASE_VALUES, "port_count": 6.0, "pcb_length": 40.0, "pcb_side": 40.0, "no_chip": 1.0}
        m6 = _RayProbeModel(lambda u, v: 0.3 if abs(u - 6.125) < 0.01 else 0.4)
        found6 = sd.measure_relief(m6, 8.65, values=vals_6p)
        self.assertEqual(found6, {"channel": 0.3, "end": 0.4})
        self.assertEqual(m6.probes, [(6.125, 0.0), (8.15, 0.0)])


if __name__ == "__main__":
    unittest.main()

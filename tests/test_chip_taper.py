"""The die's taper: a narrow line that widens to the bond pads, 50 ohm all along."""
import unittest

from microwave_package.design import altium_generation, bonds, constraints, cpw

VALUES = {
    "chip_length": 6.3, "chip_side": 6.3, "chip_width": 0.381, "cpw_trace_width": 0.2,
    "pcb_width": 0.508, "chip_trace_width": 0.05, "chip_taper_length": 1.0,
    "chip_pad_trace_width": 0.15, "bonding_clearence": 1.0, "cavity_clearance": 0.1,
    "bond_pad_width": 0.15, "bond_pad_length": 0.3, "bond_pad_pitch": 0.4,
}


def gap_for(width):
    return cpw.solve_chip_gap_for_z0(trace_width=width, substrate_height=0.381,
                                     eps_r=cpw.permittivity_of("silicon"))


class TestTaperStations(unittest.TestCase):
    def test_off_by_default(self):
        self.assertFalse(constraints.chip_taper_on({**VALUES, "chip_taper_length": 0.0}))
        self.assertFalse(constraints.chip_taper_on({"chip_trace_width": 0.2}))
        self.assertEqual(constraints.chip_pad_trace({"chip_trace_width": 0.2}), 0.2)

    def test_not_for_a_bare_board(self):
        self.assertFalse(constraints.chip_taper_on({**VALUES, "no_chip": 1.0}))

    def test_stations_run_from_the_pads_inward(self):
        st = constraints.chip_taper_stations(VALUES, gap_for)
        self.assertEqual(len(st), constraints.TAPER_STEPS + 1)
        self.assertAlmostEqual(st[0][0], 3.15 - constraints.CHIP_COPPER_INSET - 0.15)
        self.assertAlmostEqual(st[0][1], 0.15)
        self.assertAlmostEqual(st[-1][1], 0.05)
        self.assertAlmostEqual(st[0][0] - st[-1][0], 1.0)
        self.assertTrue(all(a[0] > b[0] and a[1] > b[1] and a[2] > b[2] for a, b in zip(st, st[1:])))

    def test_every_station_is_50_ohm(self):
        for _x, width, gap in constraints.chip_taper_stations(VALUES, gap_for):
            z = cpw.z0_die(width, gap, 0.381, cpw.permittivity_of("silicon")) * cpw.CHIP_HFSS_IMPEDANCE_FACTOR
            self.assertAlmostEqual(z, 50.0, delta=0.05)


class TestTaperInTheParameters(unittest.TestCase):
    def test_build_params_carries_the_stations(self):
        params = altium_generation.build_params(VALUES)
        n = int(params["chip_taper_n"])
        self.assertEqual(n, constraints.TAPER_STEPS + 1)
        self.assertAlmostEqual(params["chip_taper_g0"], params["chip_pad_gap"])
        self.assertAlmostEqual(params[f"chip_taper_g{n - 1}"], params["chip_cpw_gap"], places=9)

    def test_no_taper_no_stations(self):
        params = altium_generation.build_params({**VALUES, "chip_taper_length": 0.0})
        self.assertNotIn("chip_taper_n", params)


class TestTaperBonds(unittest.TestCase):
    def test_signal_wires_tile_the_pad_width(self):
        params = altium_generation.build_params(VALUES)
        layout = bonds.layout(VALUES, params["pcb_cpw_gap"], params["chip_cpw_gap"], params["chip_pad_gap"])
        wires = [b for b in layout if b.kind == bonds.SIGNAL]
        self.assertTrue(all(abs(abs(b.chip_y) - 0.15 / 4.0) < 1e-9 for b in wires))

    def test_ground_bonds_clear_the_wide_end(self):
        params = altium_generation.build_params(VALUES)
        layout = bonds.layout(VALUES, params["pcb_cpw_gap"], params["chip_cpw_gap"], params["chip_pad_gap"])
        edge = 0.15 / 2 + params["chip_pad_gap"]
        nearest = min(abs(b.chip_y) for b in layout if b.kind == bonds.GROUND and abs(b.chip_x) > 2.0)
        self.assertGreater(nearest - 0.15 / 2, edge)


    def test_the_signal_pad_is_a_square_at_the_copper_edge(self):
        params = altium_generation.build_params(VALUES)
        layout = bonds.layout(VALUES, params["pcb_cpw_gap"], params["chip_cpw_gap"], params["chip_pad_gap"])
        wire = next(b for b in layout if b.kind == bonds.SIGNAL and b.chip_x > 0)
        self.assertAlmostEqual(constraints.chip_signal_pad_length(VALUES), 0.15)
        self.assertAlmostEqual(wire.chip_x, 3.15 - constraints.CHIP_COPPER_INSET - 0.075)


class TestTaperChecks(unittest.TestCase):
    def test_a_good_taper_passes(self):
        self.assertIsNone(constraints.check_chip_line(VALUES, "silicon", board_gap=0.2))

    def test_too_long_is_refused(self):
        msg = constraints.check_chip_line({**VALUES, "chip_taper_length": 5.0}, "silicon", board_gap=0.2)
        self.assertIn("taper", msg)

    def test_pad_narrower_than_the_line_is_refused(self):
        msg = constraints.check_chip_line({**VALUES, "chip_pad_trace_width": 0.04}, "silicon", board_gap=0.2)
        self.assertIn("at least", msg)


if __name__ == "__main__":
    unittest.main()

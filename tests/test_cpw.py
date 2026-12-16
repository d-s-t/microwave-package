"""Tests for the 50 ohm CPW solver.

Run: python -m unittest discover -s tests
"""
import math
import time
import unittest

from microwave_package.design import cpw, cpw_fem


class TestEllipticIntegral(unittest.TestCase):
    """K(k) underpins every impedance number, so it is pinned first."""

    def test_known_values(self):
        # Abramowitz & Stegun table values.
        self.assertAlmostEqual(cpw.complete_elliptic_k(0.0), math.pi / 2, places=12)
        self.assertAlmostEqual(cpw.complete_elliptic_k(0.5), 1.6857503548, places=9)
        self.assertAlmostEqual(cpw.complete_elliptic_k(0.9), 2.2805491384, places=9)

    def test_rejects_out_of_range(self):
        for bad in (-0.1, 1.0, 1.5):
            with self.assertRaises(ValueError):
                cpw.complete_elliptic_k(bad)


class TestZ0(unittest.TestCase):
    def test_thin_film_chip_geometry_is_50_ohm(self):
        """10 um trace / 6 um gap on silicon is a standard published 50 ohm
        thin-film CPW -- the strongest independent check available."""
        z0 = cpw.z0_gcpw(trace_width=0.010, gap=0.006, substrate_height=0.381, eps_r=11.9)
        self.assertAlmostEqual(z0, 50.0, delta=0.5)

    def test_impedance_rises_with_gap(self):
        """Monotonicity is what makes the bisection in solve_gap_for_z0 valid."""
        z = [cpw.z0_gcpw(0.2, g, 0.381, 9.8) for g in (0.05, 0.1, 0.2, 0.4, 0.8, 1.6)]
        self.assertEqual(z, sorted(z))

    def test_wide_trace_approaches_microstrip(self):
        """With the slots opened right up, the coplanar grounds stop
        mattering and the line is just microstrip over the backing plane."""
        z0 = cpw.z0_gcpw(0.5, 50.0, 0.381, 9.8)
        self.assertTrue(40.0 < z0 < 55.0, f"expected a microstrip-like value, got {z0}")

    def test_rejects_nonpositive_dimensions(self):
        for args in ((0.0, 0.1, 0.381, 9.8), (0.2, 0.0, 0.381, 9.8), (0.2, 0.1, -1.0, 9.8)):
            with self.assertRaises(ValueError):
                cpw.z0_gcpw(*args)


class TestSolveGap(unittest.TestCase):
    def test_solution_round_trips(self):
        """Whatever the solver returns must reproduce 50 ohm when fed back."""
        for eps_r, widths in ((9.8, (0.15, 0.2, 0.3)), (11.9, (0.05, 0.1, 0.2))):
            for w in widths:
                gap = cpw.solve_gap_for_z0(w, 0.381, eps_r)
                z0 = cpw.z0_gcpw(w, gap, 0.381, eps_r)
                self.assertAlmostEqual(z0, 50.0, places=6, msg=f"w={w}, eps_r={eps_r}")

    def test_denser_substrate_needs_a_wider_gap(self):
        """A higher permittivity means more capacitance per unit length and
        so a lower impedance for a given geometry -- the slots have to open
        further to climb back to 50 ohm."""
        rogers = cpw.solve_gap_for_z0(0.2, 0.381, 9.8)
        silicon = cpw.solve_gap_for_z0(0.2, 0.381, 11.9)
        self.assertGreater(silicon, rogers)

    def test_unreachable_target_is_refused_with_a_useful_message(self):
        """A trace that wide is microstrip-dominated and saturates below
        50 ohm -- the solver must say so rather than return a bad gap."""
        with self.assertRaises(ValueError) as ctx:
            cpw.solve_gap_for_z0(0.5, 0.381, 9.8)
        self.assertIn("unreachable", str(ctx.exception))
        self.assertIn("trace width", str(ctx.exception))

    def test_non_default_target_impedance(self):
        gap = cpw.solve_gap_for_z0(0.1, 0.381, 9.8, z0=75.0)
        self.assertAlmostEqual(cpw.z0_gcpw(0.1, gap, 0.381, 9.8), 75.0, places=6)


class TestWidestSlot(unittest.TestCase):
    """A trace too wide for a CPW on its substrate can level off just over
    50 ohm and then have a root at an absurd gap: the 0.4 mm trace the board
    carries, on the 0.381 mm silicon die, "solved" to 28.8 mm, which put the
    die's ground planes 29 mm from its line (the chip-board runs of the box
    study). The solve looks no wider than a couple of substrate thicknesses."""

    def test_a_trace_that_only_reaches_50_ohm_at_an_absurd_gap_is_refused(self):
        with self.assertRaises(ValueError) as ctx:
            cpw.solve_gap_for_z0(0.4, 0.381, 11.9, conductor_thickness=0.0002)
        self.assertIn("unreachable", str(ctx.exception))

    def test_the_bug_is_what_the_old_bracket_found(self):
        """Its impedance is 50.9 ohm at a 100 mm gap, so the old bracket held a root."""
        self.assertGreater(cpw.z0_gcpw(0.4, 100.0, 0.381, 11.9, 0.0002), 50.0)
        gap = cpw.solve_gap_for_z0(0.4, 0.381, 11.9, conductor_thickness=0.0002, gap_bounds=(1e-4, 100.0))
        self.assertTrue(20.0 < gap < 40.0, gap)

    def test_the_widest_slot_is_two_substrate_thicknesses(self):
        self.assertEqual(cpw.MAX_GAP_PER_HEIGHT, 2.0)
        with self.assertRaisesRegex(ValueError, r"0\.0001\.\.0\.762 mm"):
            cpw.solve_gap_for_z0(0.4, 0.381, 11.9)

    def test_real_cpws_are_well_inside_it(self):
        """Every board and die in use sits at under 1.3 thicknesses."""
        for eps_r, trace in ((9.8, 0.2), (11.9, 0.2), (2.2, 0.5), (4.4, 0.4), (10.2, 0.2)):
            gap = cpw.solve_gap_for_z0(trace, 0.381, eps_r, conductor_thickness=0.035)
            self.assertLess(gap / 0.381, 1.3, (eps_r, trace, gap))

    def test_bounds_can_still_be_given(self):
        gap = cpw.solve_gap_for_z0(0.2, 0.381, 9.8, gap_bounds=(0.05, 0.5))
        self.assertTrue(0.05 < gap < 0.5)


class TestConductorThickness(unittest.TestCase):
    """35 um of copper across a ~100 um gap is not a perturbation: the metal's
    sidewalls face each other across the slot and add their own capacitance.
    It is the parallel-plate term t/gap, with a fitted fringe on top, and it
    belongs to the air side of the line only."""

    def test_zero_thickness_is_the_ideal_case(self):
        ideal = cpw.z0_gcpw(0.2, 0.1, 0.381, 9.8)
        explicit = cpw.z0_gcpw(0.2, 0.1, 0.381, 9.8, conductor_thickness=0.0)
        self.assertEqual(ideal, explicit)
        self.assertEqual(cpw.sidewall_ratio(0.1, 0.0), 0.0)

    def test_sidewall_term_is_the_parallel_plate_field_plus_a_fringe(self):
        # t/gap, plus 0.09 * (1 - exp(-t / 10 um)); 35 um across a 100 um slot.
        self.assertAlmostEqual(cpw.sidewall_ratio(0.1, 0.035),
                               0.35 + 0.09 * (1.0 - math.exp(-3.5)), places=9)
        # Thick metal on a narrow slot is nothing but two plates: the fringe is a
        # constant and t/gap grows without bound.
        self.assertAlmostEqual(cpw.sidewall_ratio(0.1, 1.0), 10.0 + 0.09, places=4)

    def test_the_fringe_dies_away_with_the_metal(self):
        """The chip's 200 nm film is drawn as a sheet: it has no edge to fringe at."""
        self.assertLess(cpw.sidewall_ratio(0.006, 0.0002) - 0.0002 / 0.006, 0.003)

    def test_thicker_metal_lowers_impedance(self):
        """The sidewalls add capacitance, so the same drawn geometry measures lower."""
        thin = cpw.z0_gcpw(0.2, 0.3, 0.381, 9.8, conductor_thickness=0.0)
        thick = cpw.z0_gcpw(0.2, 0.3, 0.381, 9.8, conductor_thickness=0.035)
        self.assertLess(thick, thin)

    def test_thicker_metal_needs_a_wider_gap_for_50_ohm(self):
        ideal = cpw.solve_gap_for_z0(0.2, 0.381, 9.8, conductor_thickness=0.0)
        real = cpw.solve_gap_for_z0(0.2, 0.381, 9.8, conductor_thickness=0.035)
        self.assertGreater(real, ideal * 0.9)
        self.assertLess(cpw.z0_gcpw(0.2, ideal, 0.381, 9.8, conductor_thickness=0.035),
                        cpw.z0_gcpw(0.2, ideal, 0.381, 9.8))

    def test_ignoring_thickness_would_miss_50_ohm(self):
        """The regression this term exists to prevent: build the zero-thickness
        gap in 1 oz copper and the line comes out 12 % low. (A 2-D field solve of
        the same cross-section, base_parts/cpw_fd_check.py, agrees; the formula
        this replaced said 40 ohm here and asked for a gap that was too wide.)"""
        ideal_gap = cpw.solve_gap_for_z0(0.2, 0.381, 9.8, conductor_thickness=0.0)
        actual = cpw.z0_gcpw(0.2, ideal_gap, 0.381, 9.8, conductor_thickness=0.035)
        self.assertTrue(42.0 < actual < 46.0, actual)

    def test_the_sidewall_field_is_in_the_air_so_it_does_not_scale_with_eps_r(self):
        """What the metal adds to the capacitance is the same on a 2.2 board and a 9.8
        one (in air-side units), so the impedance falls by a similar fraction on both.
        A shift of the trace edges, as this module used to make, falls 2-3 times as
        far on the low-permittivity board than the field solve says it does."""
        fall = {}
        for eps_r in (2.2, 9.8):
            fall[eps_r] = 1.0 - (cpw.z0_gcpw(0.4, 0.15, 0.381, eps_r, 0.035)
                                 / cpw.z0_gcpw(0.4, 0.15, 0.381, eps_r, 0.0))
        self.assertTrue(0.05 < fall[9.8] < 0.15 and 0.05 < fall[2.2] < 0.15, fall)
        self.assertLess(abs(fall[2.2] - fall[9.8]), 0.05)
        self.assertGreater(fall[2.2], fall[9.8])    # more of a 2.2 board's capacitance is in the air

    def test_solution_round_trips_with_thickness(self):
        gap = cpw.solve_gap_for_z0(0.2, 0.381, 9.8, conductor_thickness=0.035)
        z0 = cpw.z0_gcpw(0.2, gap, 0.381, 9.8, conductor_thickness=0.035)
        self.assertAlmostEqual(z0, 50.0, places=6)

    def test_thin_film_chip_metal_barely_matters(self):
        """200 nm on the chip should move the gap by ~1 um, not more."""
        ideal = cpw.solve_gap_for_z0(0.1, 0.381, 11.9, conductor_thickness=0.0)
        real = cpw.solve_gap_for_z0(0.1, 0.381, 11.9, conductor_thickness=0.0002)
        self.assertLess(abs(real - ideal), 0.005)

    def test_metal_thicker_than_the_gap_is_no_longer_refused(self):
        """The formula this replaced closed the slot when the metal was thicker
        than its correction allowed. The sidewall term has no such limit (it
        is the parallel-plate field, which only gets stronger): a 35 um film on
        a 20 um slot is simply a low impedance."""
        thin = cpw.z0_gcpw(0.2, 0.02, 0.381, 9.8, conductor_thickness=0.0)
        thick = cpw.z0_gcpw(0.2, 0.02, 0.381, 9.8, conductor_thickness=0.035)
        self.assertTrue(0.0 < thick < thin)

    def test_negative_thickness_is_refused(self):
        with self.assertRaises(ValueError):
            cpw.z0_gcpw(0.2, 0.1, 0.381, 9.8, conductor_thickness=-0.01)


class TestCover(unittest.TestCase):
    """The lid sits on the board's copper, so the line has a metal ceiling
    `cover_height` over the trace: the line that is actually built."""

    def test_no_cover_is_the_open_top_line(self):
        explicit = cpw.z0_gcpw(0.4, 0.111, 0.381, 2.2, 0.035, cover_height=None)
        self.assertEqual(cpw.z0_gcpw(0.4, 0.111, 0.381, 2.2, 0.035), explicit)

    def test_a_high_cover_reduces_to_the_open_line(self):
        for eps_r, trace, gap in ((2.2, 0.4, 0.111), (9.8, 0.2, 0.27), (4.4, 0.3, 0.15)):
            open_top = cpw.z0_gcpw(trace, gap, 0.381, eps_r, 0.035)
            very_high = cpw.z0_gcpw(trace, gap, 0.381, eps_r, 0.035, cover_height=1.0e5)
            self.assertAlmostEqual(very_high, open_top, places=4, msg=(eps_r, trace))

    def test_a_lower_cover_gives_a_lower_impedance(self):
        heights = (3.0, 1.0, 0.5, 0.3, 0.2, 0.1, 0.05)
        for eps_r in (2.2, 9.8):
            z = [cpw.z0_gcpw(0.3, 0.15, 0.381, eps_r, 0.035, cover_height=h) for h in heights]
            self.assertEqual(z, sorted(z, reverse=True), eps_r)
            self.assertLess(z[0], cpw.z0_gcpw(0.3, 0.15, 0.381, eps_r, 0.035))

    def test_the_cover_matters_more_on_a_low_permittivity_board(self):
        """On 5880 the air above the line is most of its capacitance, on TMM 10i a fifth:
        the same cover costs the 5880 line more of its impedance."""
        drop = {}
        for eps_r in (2.2, 9.8):
            open_top = cpw.z0_gcpw(0.3, 0.15, 0.381, eps_r, 0.035)
            covered = cpw.z0_gcpw(0.3, 0.15, 0.381, eps_r, 0.035, cover_height=0.2)
            drop[eps_r] = 1.0 - covered / open_top
        self.assertGreater(drop[2.2], drop[9.8])

    def test_a_cover_close_enough_to_short_the_line_gives_a_low_impedance_not_an_error(self):
        z = cpw.z0_gcpw(0.4, 0.111, 0.381, 2.2, 0.035, cover_height=1.0e-9)
        self.assertTrue(0.0 < z < 20.0, z)

    def test_nonpositive_cover_is_refused(self):
        for bad in (0.0, -0.1):
            with self.assertRaises(ValueError):
                cpw.z0_gcpw(0.4, 0.111, 0.381, 2.2, 0.035, cover_height=bad)

    def test_impedance_still_rises_with_the_gap_under_a_cover(self):
        """Monotonicity is what keeps the bisection valid."""
        z = [cpw.z0_gcpw(0.4, g, 0.381, 2.2, 0.035, cover_height=0.2) for g in (0.03, 0.06, 0.1, 0.2, 0.4, 0.8)]
        self.assertEqual(z, sorted(z))


class TestSolveUnderACover(unittest.TestCase):
    CANDIDATE = dict(trace_width=0.4, substrate_height=0.381, eps_r=2.2, conductor_thickness=0.035)

    def test_the_candidate_gap_is_sane(self):
        """RT/duroid 5880, 0.4 mm trace, a 1.0 mm channel 200 um deep -- the board the box study
        found by trial to be clean to 20 GHz. The old closed-form solve gave 94.3 um (which Q2D
        measured at 50.29 ohm); the 2-D FEM solve lands at 91.4 um (50.00 ohm)."""
        gap = cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=0.2, channel_width=1.0)
        self.assertAlmostEqual(gap, 0.0914, delta=0.0005)
        self.assertAlmostEqual(
            cpw.z0_gcpw(0.4, gap, 0.381, 2.2, 0.035, cover_height=0.2, channel_width=1.0),
            50.0,
            places=4,
        )

    def test_a_lower_cover_needs_a_wider_gap(self):
        gaps = [cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=h) for h in (1.0, 0.5, 0.3, 0.2, 0.15)]
        self.assertEqual(gaps, sorted(gaps))

    def test_a_high_cover_gives_the_open_gap(self):
        open_gap = cpw.solve_gap_for_z0(**self.CANDIDATE)
        self.assertAlmostEqual(cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=1.0e5), open_gap, places=6)
        # 55.2 um open (2-D FEM; closed form gave 56.7 um, old perturbation formula 111 um)
        self.assertAlmostEqual(open_gap, 0.0552, delta=0.001)

    def test_a_cover_too_close_cannot_reach_50_ohm(self):
        """The default 40 um relief over a 0.4 mm trace on 5880 is a 25 ohm line at any gap."""
        with self.assertRaises(cpw.ReliefChannelError) as ctx:
            cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=0.04, channel_width=0.5)
        self.assertEqual(ctx.exception.kind, "shallow")
        self.assertIn("unreachable", str(ctx.exception))
        # ... and it says how deep would do
        self.assertTrue(0.10 < ctx.exception.min_height < 0.14, ctx.exception.min_height)
        gap = cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=ctx.exception.min_height * 1.02)
        self.assertLess(gap, cpw.MAX_GAP_PER_HEIGHT * 0.381)

    def test_a_channel_that_does_not_clear_the_cpw_is_refused(self):
        """The 91 um gap makes the CPW 0.583 mm across; the walls need 0.1 mm outside each slot."""
        with self.assertRaises(cpw.ReliefChannelError) as ctx:
            cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=0.2, channel_width=0.7)
        err = ctx.exception
        self.assertEqual(err.kind, "narrow")
        self.assertAlmostEqual(err.gap, 0.0914, delta=0.0005)
        self.assertAlmostEqual(err.needed_width, 0.4 + 2 * err.gap + 0.2, places=9)

    def test_the_channel_width_limit_is_exactly_trace_plus_two_gaps_plus_two_clearances(self):
        planar_gap = cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=0.2)
        needed_planar = 0.4 + 2 * planar_gap + 2 * cpw.wall_clearance(0.2)
        # Just below the planar limit is refused, and needed_width strictly exceeds channel_width.
        with self.assertRaises(cpw.ReliefChannelError) as ctx:
            cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=0.2, channel_width=needed_planar - 1e-4)
        self.assertEqual(ctx.exception.kind, "narrow")
        self.assertGreater(ctx.exception.needed_width, needed_planar - 1e-4)
        # Just above the wall-loaded limit passes and keeps wall clearance outside both slots.
        tight_wc = needed_planar + 0.003
        tight_gap = cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=0.2, channel_width=tight_wc)
        self.assertLessEqual(0.4 + 2 * tight_gap + 2 * cpw.wall_clearance(0.2), tight_wc)
        # Wide channel converges back to the planar-cover gap.
        wide_gap = cpw.solve_gap_for_z0(**self.CANDIDATE, cover_height=0.2, channel_width=2.0)
        self.assertAlmostEqual(wide_gap, planar_gap, delta=2e-4)

    def test_a_channel_needs_a_depth(self):
        with self.assertRaises(ValueError):
            cpw.solve_gap_for_z0(**self.CANDIDATE, channel_width=1.0)

    def test_walls_stand_a_tenth_of_a_millimetre_out_or_half_the_depth(self):
        self.assertEqual(cpw.wall_clearance(0.04), 0.1)
        self.assertEqual(cpw.wall_clearance(0.2), 0.1)
        self.assertEqual(cpw.wall_clearance(0.5), 0.25)

    def test_the_open_top_unreachable_error_is_still_a_plain_value_error(self):
        with self.assertRaises(ValueError) as ctx:
            cpw.solve_gap_for_z0(0.5, 0.381, 9.8, conductor_thickness=0.0)
        self.assertNotIsInstance(ctx.exception, cpw.ReliefChannelError)

    def test_min_cover_height_is_the_edge_of_what_a_usable_slot_reaches(self):
        widest = cpw.MAX_GAP_PER_HEIGHT * 0.381
        height = cpw.min_cover_height(0.4, 0.381, 2.2, conductor_thickness=0.035)
        # 2-D FEM finds ~131 um (closed-form underestimated at 118 um on shallow covers)
        self.assertAlmostEqual(height, 0.131, delta=0.002)
        self.assertGreaterEqual(cpw.z0_gcpw(0.4, widest, 0.381, 2.2, 0.035, height), 50.0 - 1e-3)
        self.assertLess(cpw.z0_gcpw(0.4, widest, 0.381, 2.2, 0.035, height * 0.97), 50.0)


class TestAgainstAedt2DExtractor(unittest.TestCase):
    """ANSYS's own 2D Extractor on the same cross-sections (base_parts/cpw_q2d_check.py, run
    2026-10-11, AEDT 2025 R2): Z0 = sqrt(L/C) of the copper as a solid under a lid with its channel.
    These are recorded numbers, so the test needs no AEDT."""

    # (eps_r, trace, gap, channel width or None, relief or None, Z0 by Q2D)
    Q2D = [
        (2.2, 0.4, 0.111, None, None, 62.39),     # open top: the old solve called this 50 ohm
        (2.2, 0.4, 0.111, 1.0, 0.2, 51.99),
        (2.2, 0.4, 0.0943, 1.0, 0.2, 50.29),
        (2.2, 0.4, 0.111, 1.0, 0.3, 56.52),
        (9.8, 0.2, 0.271, None, None, 54.55),     # open top: the old solve called this 50 ohm
        (9.8, 0.2, 0.2474, 1.2, 0.3, 50.15),
        (2.2, 0.5, 0.1063, 1.2, 0.3, 50.38),
        (2.2, 0.45, 0.129, 1.0, 0.2, 50.17),
    ]

    def test_the_formula_is_within_two_and_a_half_percent_of_aedt(self):
        for eps_r, trace, gap, channel, relief, z_q2d in self.Q2D:
            z = cpw.z0_gcpw(trace, gap, 0.381, eps_r, 0.035, cover_height=relief, channel_width=channel)
            tol = 0.003 if relief is not None else 0.008
            self.assertAlmostEqual(z, z_q2d, delta=tol * z_q2d, msg=(eps_r, trace, gap, relief))
            # The closed-form approximation remains within 2.5 % too.
            z_an = cpw.z0_gcpw_analytic(trace, gap, 0.381, eps_r, 0.035, cover_height=relief)
            self.assertAlmostEqual(z_an, z_q2d, delta=0.025 * z_q2d, msg=(eps_r, trace, gap, relief))

    def test_the_old_open_top_gaps_were_not_50_ohm_to_aedt(self):
        self.assertGreater(62.39, 55.0)     # 5880, 111 um, nothing over it
        self.assertGreater(54.55, 52.0)     # TMM 10i, 271 um, nothing over it

    def test_the_gaps_this_solve_gives_are_50_ohm_to_aedt(self):
        """The old analytic gaps read 50.15 to 50.38 ohm in AEDT Q2D; the 2-D FEM solve
        narrows each gap slightly to remove that +0.15..+0.38 ohm offset and hit 50.00 ohm."""
        for eps_r, trace, channel, relief, old_gap, z_q2d in (
            (2.2, 0.4, 1.0, 0.2, 0.0943, 50.29), (9.8, 0.2, 1.2, 0.3, 0.2474, 50.15),
            (2.2, 0.5, 1.2, 0.3, 0.1063, 50.38), (2.2, 0.45, 1.0, 0.2, 0.129, 50.17),
        ):
            # 2-D FEM reproduces Q2D on the old analytic gaps to < 0.15 ohm
            z_old = cpw.z0_gcpw(trace, old_gap, 0.381, eps_r, 0.035,
                                cover_height=relief, channel_width=channel)
            self.assertAlmostEqual(z_old, z_q2d, delta=0.15, msg=(eps_r, trace))
            # Solving for 50.0 ohm with 2-D FEM narrows the gap to eliminate the +0.15..0.38 ohm offset
            gap = cpw.solve_gap_for_z0(trace, 0.381, eps_r, conductor_thickness=0.035,
                                       cover_height=relief, channel_width=channel)
            self.assertLess(gap, old_gap)
            self.assertAlmostEqual(
                cpw.z0_gcpw(trace, gap, 0.381, eps_r, 0.035, cover_height=relief, channel_width=channel),
                50.0,
                places=4,
            )


class TestPermittivityLookup(unittest.TestCase):
    def test_known_materials_match_the_hfss_names(self):
        self.assertEqual(cpw.permittivity_of("Rogers TMM 10i (tm)"), 9.8)
        self.assertEqual(cpw.permittivity_of("silicon"), 11.9)

    def test_unknown_material_names_itself_in_the_error(self):
        with self.assertRaises(KeyError) as ctx:
            cpw.permittivity_of("unobtainium")
        self.assertIn("unobtainium", str(ctx.exception))


class TestChipGapCalibration(unittest.TestCase):
    """The die's gap is solved by partial capacitances (`z0_die`) for the target over
    `CHIP_HFSS_IMPEDANCE_FACTOR`. These pin it to the HFSS Line impedance solves of
    2026-11-25 and 2026-12-01 (runs/chip_gap_study): the gap HFSS reads as 50 ohm
    (linear fit of mean Z over three gaps) against the formula's."""

    SILICON = dict(substrate_height=0.381, eps_r=11.9, conductor_thickness=0.0002)
    DEFAULT = dict(cover_height=0.3, air_below=0.5, **SILICON)

    def test_the_default_die_gap_is_near_the_hfss_gap(self):
        # HFSS: 124.7 um at 0.5 mm of air (fit over 100-140 um).
        self.assertAlmostEqual(cpw.solve_chip_gap_for_z0(0.2, **self.DEFAULT), 0.1247, delta=0.004)

    def test_a_50_um_trace_gap_is_near_the_hfss_gap(self):
        # HFSS: 27.8 um (2 mm of air, three gaps 27-33 um).
        gap = cpw.solve_chip_gap_for_z0(0.05, cover_height=0.3, air_below=2.0, **self.SILICON)
        self.assertAlmostEqual(gap, 0.0278, delta=0.003)

    def test_the_gap_does_not_follow_the_air_much_past_the_die_thickness(self):
        shallow = cpw.solve_chip_gap_for_z0(0.2, cover_height=0.3, air_below=1.0, **self.SILICON)
        deep = cpw.solve_chip_gap_for_z0(0.2, cover_height=0.3, air_below=4.0, **self.SILICON)
        self.assertAlmostEqual(shallow, deep, delta=0.004)

    def test_the_formula_times_the_factor_is_the_target(self):
        gap = cpw.solve_chip_gap_for_z0(0.2, **self.DEFAULT)
        z = cpw.z0_die(0.2, gap, 0.381, 11.9, 0.0002, 0.3, 0.5)
        self.assertAlmostEqual(z * cpw.CHIP_HFSS_IMPEDANCE_FACTOR, 50.0, places=6)

    def test_a_lower_lid_needs_a_wider_gap(self):
        low = cpw.solve_chip_gap_for_z0(0.2, cover_height=0.15, air_below=0.5, **self.SILICON)
        high = cpw.solve_chip_gap_for_z0(0.2, cover_height=0.6, air_below=0.5, **self.SILICON)
        self.assertGreater(low, high)

    def test_the_factor_is_about_2_percent(self):
        self.assertAlmostEqual(cpw.CHIP_HFSS_IMPEDANCE_FACTOR, 1.025, places=3)

    def test_the_target_is_still_an_argument(self):
        self.assertGreater(cpw.solve_chip_gap_for_z0(0.2, z0=60.0, **self.DEFAULT),
                           cpw.solve_chip_gap_for_z0(0.2, z0=50.0, **self.DEFAULT))

    def test_an_unreachable_target_raises(self):
        with self.assertRaises(ValueError):
            cpw.solve_chip_gap_for_z0(0.8, **self.DEFAULT)


class TestTwoDFemSolver(unittest.TestCase):
    """Direct tests of the 2-D graded-grid FEM solver (`cpw_fem`) and its
    integration into `cpw.z0_gcpw` / `cpw.solve_gap_for_z0`."""

    RO3003 = dict(
        trace_width=0.48,
        substrate_height=0.508,
        eps_r=3.0,
        conductor_thickness=0.035,
        cover_height=0.3,
        channel_width=1.2,
    )

    def test_ro3003_default_board_removes_analytic_offset(self):
        """On RO3003 (0.48 mm trace, h=0.508 mm, 1.2 x 0.3 mm lid), the old
        closed-form solve gave 122.91 um (50.45 ohm in exact 2-D FEM); the new
        solve lands at ~118.3 um, which reads 50.00 ohm on a 0.5 um fine grid."""
        old_gap = 0.12290648
        self.assertAlmostEqual(
            cpw.z0_gcpw_analytic(0.48, old_gap, 0.508, 3.0, 0.035, cover_height=0.3),
            50.0,
            places=3,
        )
        z_old_fem = cpw.z0_gcpw(gap=old_gap, **self.RO3003)
        self.assertAlmostEqual(z_old_fem, 50.43, delta=0.06)

        gap = cpw.solve_gap_for_z0(**self.RO3003)
        self.assertAlmostEqual(gap, 0.1183, delta=0.0005)
        self.assertAlmostEqual(cpw.z0_gcpw(gap=gap, **self.RO3003), 50.0, places=4)
        # Verify against a 2x finer reference grid (0.5 um cell, growth 1.2).
        z_fine, ee_fine = cpw_fem.characteristic_impedance(
            gap=gap, smallest_cell=0.0005, growth=1.2, **self.RO3003
        )
        self.assertAlmostEqual(z_fine, 50.0, delta=0.05)
        self.assertAlmostEqual(cpw.eps_eff_gcpw(gap=gap, **self.RO3003), ee_fine, delta=0.005)
        self.assertAlmostEqual(ee_fine, 1.798, delta=0.005)

    def test_default_grid_matches_fine_reference_across_standard_boards(self):
        boards = [
            (0.48, 0.508, 3.0, 0.035, 0.3, 1.2),   # RO3003
            (0.40, 0.381, 2.2, 0.035, 0.2, 1.0),   # RT/duroid 5880
            (0.20, 0.381, 9.8, 0.035, 0.3, 1.2),   # TMM 10i
            (0.40, 0.508, 3.55, 0.035, 0.3, 1.2),  # RO4003
        ]
        for w, h, eps, t, hc, wc in boards:
            gap = cpw.solve_gap_for_z0(
                w, h, eps, conductor_thickness=t, cover_height=hc, channel_width=wc
            )
            z_fine, _ = cpw_fem.characteristic_impedance(
                w, gap, h, eps, t, cover_height=hc, channel_width=wc,
                smallest_cell=0.0005, growth=1.2,
            )
            self.assertAlmostEqual(z_fine, 50.0, delta=0.06, msg=(w, h, eps))

    def test_channel_sidewalls_load_the_line_when_brought_closer(self):
        z_wide = cpw.z0_gcpw(0.4, 0.1, 0.381, 2.2, 0.035, cover_height=0.2, channel_width=2.0)
        z_tight = cpw.z0_gcpw(0.4, 0.1, 0.381, 2.2, 0.035, cover_height=0.2, channel_width=0.7)
        self.assertLess(z_tight, z_wide)

    def test_wall_loaded_boundary_error_reports_strictly_larger_needed_width(self):
        # Just above the planar-cover limit, walls at wall_clearance load the line
        # slightly and push the required channel width a fraction of a um wider.
        planar_gap = cpw.solve_gap_for_z0(0.4, 0.381, 2.2, conductor_thickness=0.035, cover_height=0.2)
        needed_planar = 0.4 + 2.0 * planar_gap + 2.0 * cpw.wall_clearance(0.2)
        with self.assertRaises(cpw.ReliefChannelError) as ctx:
            cpw.solve_gap_for_z0(
                0.4, 0.381, 2.2, conductor_thickness=0.035,
                cover_height=0.2, channel_width=needed_planar + 1e-6,
            )
        self.assertEqual(ctx.exception.kind, "narrow")
        self.assertGreater(ctx.exception.needed_width, needed_planar + 1e-6)

    def test_cache_makes_repeated_solves_instant_and_identical(self):
        cpw.clear_cache()
        t0 = time.perf_counter()
        g1 = cpw.solve_gap_for_z0(**self.RO3003)
        cold_s = time.perf_counter() - t0
        t1 = time.perf_counter()
        g2 = cpw.solve_gap_for_z0(**self.RO3003)
        warm_s = time.perf_counter() - t1
        self.assertEqual(g1, g2)
        self.assertLess(cold_s, 1.0)
        self.assertLess(warm_s, 0.005)

    def test_cpw_fem_rejects_invalid_inputs(self):
        with self.assertRaises(ValueError):
            cpw_fem.characteristic_impedance(0.4, 0.1, 0.381, 2.2, 0.035, cover_height=0.2, channel_width=0.4)
        with self.assertRaises(ValueError):
            cpw_fem.characteristic_impedance(0.4, 0.1, 0.381, 2.2, 0.035, cover_height=None, channel_width=1.0)
        with self.assertRaises(ValueError):
            cpw_fem.characteristic_impedance(0.4, 0.1, 0.381, 2.2, 0.035, smallest_cell=0.0)


if __name__ == "__main__":
    unittest.main()

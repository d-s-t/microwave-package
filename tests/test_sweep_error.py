import os
import unittest

import pandas as pd

from microwave_package.workflow import plotting, sweep_error

NL = chr(10)


def line(number, freq, text):
    return ("\t\t\t\tProfileItem('', 0, 0, 0, 0, 0, 'I(1, 0, \'Basis Element # %d, Frequency: %s; %s\')', false, true)"
            % (number, freq, text))


FIRST_FAILED = NL.join([
    line(1, "20GHz", "Additional basis points are needed before the interpolation error can be computed."),
    line(2, "100MHz", "Additional basis points are needed before the interpolation error can be computed."),
    line(3, "10GHz", "S Matrix Error = 328.912%"),
    line(4, "5GHz", "S Matrix Error =  60.303%"),
    "ProfileFootnote('I(1, 0, \'Interpolating sweep did NOT converge\')', 0)",
    # the retry replays the points it had, numbered from 1 again, and adds more
    line(1, "20GHz", "Additional basis points are needed before the interpolation error can be computed."),
    line(2, "100MHz", "Additional basis points are needed before the interpolation error can be computed."),
    line(3, "10GHz", "S Matrix Error = 328.912%"),
    line(4, "5GHz", "S Matrix Error =  60.303%"),
    line(5, "16.890625GHz", "S Matrix Error =   0.673%"),
    line(6, "19.6890625GHz", "Scattering matrix quantities converged; Passive within tolerance"),
])


class TestReadingTheProfile(unittest.TestCase):
    def test_the_last_attempt_gives_its_errors_in_ghz(self):
        points = sweep_error.read_profile(FIRST_FAILED)
        self.assertEqual([(round(p["freq_ghz"], 6), p["error_pct"]) for p in points],
                         [(10.0, 328.912), (5.0, 60.303), (16.890625, 0.673)])

    def test_elements_with_no_error_are_left_out_and_mhz_is_converted(self):
        text = line(1, "100MHz", "S Matrix Error = 1.5%") + NL + line(2, "20GHz", "Scattering matrix quantities converged")
        self.assertEqual(sweep_error.read_profile(text), [{"freq_ghz": 0.1, "error_pct": 1.5}])

    def test_a_profile_with_none_gives_nothing(self):
        self.assertEqual(sweep_error.read_profile("nothing here"), [])


class TestOnThePlot(unittest.TestCase):
    def frame(self):
        return pd.DataFrame([{"combo_id": c, "freq_ghz": f, "s21_db": -f, "s11_db": -1.0}
                             for c in ("a", "b") for f in (4.0, 6.0, 9.0)])

    def draw(self, errors, **kwargs):
        return plotting.figure_html(self.frame(), [], x="freq_ghz", y="s21_db", solution_type="DrivenModal",
                                    sweep_errors=errors, plotlyjs_src="plotly.js", **kwargs)

    def test_the_errors_of_the_shown_combinations_get_a_strip_with_hover_text(self):
        html = self.draw([{"combo_id": "a", "freq_ghz": 5.0, "error_pct": 12.5},
                          {"combo_id": "gone", "freq_ghz": 6.0, "error_pct": 99.0},
                          {"combo_id": "a", "freq_ghz": 50.0, "error_pct": 77.0}])
        self.assertIn("sweep error 12.5 % at 5.0000 GHz", html)
        self.assertNotIn("99", html.split("sweep error 12.5")[1][:400])  # not-shown combination
        self.assertNotIn("sweep error 77", html)  # outside the drawn range
        self.assertIn("Sweep error", html)

    def test_nothing_is_drawn_when_not_asked_for(self):
        self.assertNotIn("sweep error", self.draw(None))

    def test_the_error_strip_sits_with_the_mode_strip_without_clashing(self):
        html = self.draw([{"combo_id": "a", "freq_ghz": 5.0, "error_pct": 0.2}],
                         mode_markers=[{"combo_id": "a", "freq_ghz": 6.9, "q": 10.0}])
        self.assertIn("eigenmode", html)
        self.assertIn("sweep error 0.2 %", html)

    def test_a_comparison_matches_errors_to_their_own_run(self):
        frame = self.frame()
        frame[plotting.RUN_COLUMN] = ["A"] * 3 + ["B"] * 3
        frame[plotting.RUN_ID_COLUMN] = ["r1"] * 3 + ["r2"] * 3
        html = plotting.figure_html(
            frame, [], x="freq_ghz", y="s21_db", solution_type="DrivenModal", plotlyjs_src="plotly.js",
            sweep_errors=[{"combo_id": "a", "run": "A", "freq_ghz": 5.0, "error_pct": 3.0},
                          {"combo_id": "a", "run": "B", "freq_ghz": 5.0, "error_pct": 4.0}])
        self.assertIn("sweep error 3 % at 5.0000 GHz", html)  # run A has combination a
        self.assertNotIn("sweep error 4 %", html)  # run B only has combination b


if __name__ == "__main__":
    unittest.main()

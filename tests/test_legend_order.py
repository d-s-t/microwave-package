import re
import unittest

import pandas as pd

from microwave_package.workflow import plotting


def frame(compared=False):
    rows = []
    for depth in (2.0, 3.0, 1.0, 4.0, 0.5, 0.2):   # the order the rows reach the plot
        for freq in (1, 2, 3):
            for shape in (1.0, 0.0):
                row = {"combo_id": f"d{depth}s{shape}", "freq_ghz": freq, "s21_db": -freq * depth,
                       "s11_db": -5.0, "pedestal_depth": depth, "pedestal_shape": shape}
                if compared:
                    row[plotting.RUN_COLUMN] = "A"
                    row[plotting.RUN_ID_COLUMN] = "r1"
                rows.append(row)
    return pd.DataFrame(rows)


def trace_names(html):
    return [n for n in re.findall(r'"name":"([^"]+)"', html) if n[0].isdigit() or n[0] in "sc"]


class TestTheTracesAreInOrder(unittest.TestCase):
    def draw(self, df, **kwargs):
        return plotting.figure_html(df, ["pedestal_depth", "pedestal_shape"], x="freq_ghz", y="s21_db",
                                    solution_type="DrivenModal", **kwargs)

    def test_colours_go_by_ascending_value(self):
        names = trace_names(self.draw(frame(), color="pedestal_depth"))
        depths = [float(n) for n in dict.fromkeys(n for n in names if n[0].isdigit())]
        self.assertEqual(depths, [0.2, 0.5, 1.0, 2.0, 3.0, 4.0])

    def test_a_comparison_orders_each_shape_by_ascending_colour(self):
        html = self.draw(frame(True), color="pedestal_depth", symbol="pedestal_shape",
                         run_colours={"A": "#123456"})
        names = [n for n in re.findall(r'"name":"([^"]+)"', html) if ", " in n]
        self.assertEqual(names, [f"{d}, {shape}" for shape in ("square", "circle")
                                 for d in ("0.2", "0.5", "1.0", "2.0", "3.0", "4.0")])


if __name__ == "__main__":
    unittest.main()

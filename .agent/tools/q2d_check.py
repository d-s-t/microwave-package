"""AEDT 2D Extractor check of the CPW impedance (UNTESTED -- written before the token was granted).

Needs the tools token: it starts its own AEDT (the Student licence runs one at a time).
Run with the project's venv, from anywhere:

    .venv\\Scripts\\python.exe q2d_check.py [case_index ...]

For each case it builds the cross-section in a Q2D design (bottom ground, substrate, copper
trace and coplanar grounds, and for the covered cases the lid as a ceiling plus channel walls),
solves at 1 GHz, exports C and L, and prints Z0 = sqrt(L/C) beside the numbers from
cpw_fd_check.py (finite element), cpw_bem_check.py (open top) and cpw.py.
"""
import math
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = r"C:\Users\david\Projects\microwave-package\.claude\worktrees\suspicious-banach-5ebdcd"
sys.path.insert(0, REPO)
sys.path.insert(0, os.path.join(REPO, "base_parts"))

H, T = 0.381, 0.035
# (label, material, eps_r, trace, gap, channel width or None for open top, relief)
CASES = [
    ("5880 0.4 mm, 111 um gap, open top", "Rogers RT/duroid 5880 (tm)", 2.2, 0.4, 0.111, None, None),
    ("5880 0.4 mm, 111 um gap, lid 1.0 mm x 200 um", "Rogers RT/duroid 5880 (tm)", 2.2, 0.4, 0.111, 1.0, 0.2),
    ("5880 0.4 mm, 94 um gap, lid 1.0 mm x 200 um (the new candidate gap)", "Rogers RT/duroid 5880 (tm)", 2.2, 0.4, 0.0943, 1.0, 0.2),
    ("5880 0.4 mm, 111 um gap, lid 1.0 mm x 300 um", "Rogers RT/duroid 5880 (tm)", 2.2, 0.4, 0.111, 1.0, 0.3),
    ("TMM 10i 0.2 mm, 271 um gap, open top", "Rogers TMM 10i (tm)", 9.8, 0.2, 0.271, None, None),
    ("TMM 10i 0.2 mm, 247 um gap, default lid 1.2 mm x 300 um", "Rogers TMM 10i (tm)", 9.8, 0.2, 0.2474, 1.2, 0.3),
    ("5880 0.4 mm, 111 um gap, old default lid 0.5 mm x 40 um", "Rogers RT/duroid 5880 (tm)", 2.2, 0.4, 0.111, 0.5, 0.04),
]


def reference_numbers(eps, trace, gap, channel, relief):
    import cpw_fd_check as fd
    from microwave_package.design import cpw
    out = {"formula": cpw.z0_gcpw(trace, gap, H, eps, T, cover_height=relief)}
    out["fd"] = fd.characteristic_impedance(trace, gap, H, eps, T, channel or 12.0, relief or 12.0)[0]
    if channel is None:
        import cpw_bem_check as bem
        out["bem"] = bem.solve(trace, gap, H, eps, T)[0]
    return out


def build_case(q2d, material, trace, gap, channel, relief):
    """The cross-section in the XY plane: x across the line, y up. Millimetres."""
    m = q2d.modeler
    m.model_units = "mm"
    half = 4.0                      # half-width of everything (the box side is far away)
    a, b = trace / 2.0, trace / 2.0 + gap

    ground = m.create_rectangle([-half, -H - T, 0], [2 * half, T], name="bottom_ground", material="copper")
    m.create_rectangle([-half, -H, 0], [2 * half, H], name="substrate", material=material)
    signal = m.create_rectangle([-a, 0, 0], [trace, T], name="trace", material="copper")
    left = m.create_rectangle([-half, 0, 0], [half - b, T], name="ground_left", material="copper")
    right = m.create_rectangle([b, 0, 0], [half - b, T], name="ground_right", material="copper")
    grounds = [ground, left, right]
    if channel is not None:
        top = T + relief
        # the lid: a ceiling over the channel, and walls either side of it that rest on the copper
        grounds.append(m.create_rectangle([-half, top, 0], [2 * half, 1.0], name="lid_ceiling", material="copper"))
        wall = half - channel / 2.0
        grounds.append(m.create_rectangle([-half, T, 0], [wall, relief], name="lid_wall_left", material="copper"))
        grounds.append(m.create_rectangle([channel / 2.0, T, 0], [wall, relief], name="lid_wall_right", material="copper"))
    q2d.assign_single_conductor(assignment=[signal], name="signal", conductor_type="SignalLine",
                                solve_option="SolveInside", units="mm")
    q2d.assign_single_conductor(assignment=grounds, name="gnd", conductor_type="ReferenceGround",
                                solve_option="SolveInside", units="mm")


def main(indices):
    from ansys.aedt.core import Q2d
    from microwave_package.hfss import model_builder

    version = model_builder.aedt_version_for(None)
    folder = tempfile.mkdtemp(prefix="q2d_check_")
    project = os.path.join(folder, "q2d_check.aedt")
    q2d = None
    results = []
    try:
        for index in indices:
            label, material, eps, trace, gap, channel, relief = CASES[index]
            if q2d is None:
                q2d = Q2d(project=project, design=f"case{index}", solution_type="Open", version=version,
                          non_graphical=True, new_desktop=True, student_version=True)
            else:
                q2d.insert_design(f"case{index}")
            build_case(q2d, material, trace, gap, channel, relief)
            setup = q2d.create_setup("Setup1")
            setup.props["AdaptiveFreq"] = "1GHz"
            setup.update()
            q2d.analyze_setup("Setup1")
            files = {}
            for kind, unit_args in (("C", {}), ("AC RL", {})):
                path = os.path.join(folder, f"case{index}_{kind.replace(' ', '')}.txt")
                q2d.export_matrix_data(path, problem_type=kind, freq="1", freq_unit="GHz", **unit_args)
                files[kind] = path
            ref = reference_numbers(eps, trace, gap, channel, relief)
            print(f"\n=== case {index}: {label}")
            print("reference (ohm):", {k: round(v, 2) for k, v in ref.items()})
            for kind, path in files.items():
                print(f"--- {kind} matrix ({path})")
                print(open(path).read())
            results.append((index, files, ref))
    finally:
        if q2d is not None:
            q2d.release_desktop()
    print("\nWork folder:", folder)
    print("Z0 = sqrt(L/C): take the signal conductor's self L (nH/m, 'AC RL') and C (pF/m, 'C'); "
          "Z0 = sqrt(L*1e-9 / (C*1e-12)).")


if __name__ == "__main__":
    wanted = [int(x) for x in sys.argv[1:]] or list(range(len(CASES)))
    main(wanted)

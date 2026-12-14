"""
Suppresses the center chip-window pocket (`Cut-Extrude14`) in
`base_parts/lid_inside.SLDPRT` when `no_chip > 0.5` and replaces the
chip-bounded relief cuts (`Relief_X26`, `Relief_Y`, `Relief_X8`) with
continuous center-spanning relief channels (`Relief_X26_Bare`, `Relief_Y_Bare`,
`Relief_X8_Bare`) at depth `route_clearence`.

Run once on a machine with SolidWorks installed and no conflicting documents
open:

    python base_parts/add_no_chip_lid_cut.py [--no-save]

Why both changes are required:
  1. `Cut-Extrude14` cuts the 7.5 x 7.5 x 0.4 mm (`bond_height * 2`) center
     chip pocket (using the inner contour `Sketch1<11>` before `Mirror1`). On
     a bare board (`no_chip = 1`), leaving `Cut-Extrude14` active raises the
     lid ceiling from `route_clearence` (0.3 mm) to 0.4 mm over the middle
     7.5 mm of the CPW, creating a ~53 ohm impedance bump in the TDR.
  2. `Relief_X26`, `Relief_Y`, and `Relief_X8` each consist of two rectangles
     whose inner edges stop at `chip_half + bonding_clearence` (3.75 mm).
     Suppressing `Cut-Extrude14` alone would leave solid lid metal spanning
     [-3.75, +3.75] mm directly on top of the bare-board CPW signal trace!
  3. Replacing those split cuts with single continuous rectangles spanning
     `-xi .. +xi` when `no_chip > 0.5` produces a seamless, uniform relief
     channel with zero coincident seam edges and no dependence on `chip_length`,
     `chip_side`, or `bonding_clearence` (so compact bare boards such as 30x25
     where `xi < 3.75` also rebuild cleanly without inverted sketch dims).

Geometry contract:
  - `no_chip <= 0.5`: 100% identical to the existing multi-port lid across
    2-port, 6-port, and 8-port (`Cut-Extrude14` and `Relief_*` active, all
    `Relief_*_Bare` suppressed).
  - `no_chip > 0.5`:
    - `Cut-Extrude14` (and legacy `Cut-Extrude8`) suppressed.
    - `port_count == 2`: `Relief_X26_Bare` cuts `[-xi_x, +xi_x] x [-rw/2, +rw/2]`
      at depth `route_clearence`.
    - `port_count == 6`: `Relief_X26_Bare` + `Relief_Y_Bare` (`[-(P+rw)/2,
      +(P+rw)/2] x [-xi_y, +xi_y]`), uniform depth `route_clearence`.
    - `port_count == 8`: `Relief_X8_Bare` (`[-xi_x, +xi_x] x [-(P+rw)/2,
      +(P+rw)/2]`) + `Relief_Y_Bare`, uniform depth `route_clearence`.

Every check (baseline volume identity at `no_chip=0`, exact analytical volume
deltas and ray-probed ceiling heights for `no_chip=1` across 2/6/8-port and
50x25, 150x25, 30x25, 40x40, 36x36, plus dynamic `route_clearence` sweep) runs
in memory before saving. A failed check leaves `lid_inside.SLDPRT` untouched.
This script never calls `app.ExitApp()` and refuses to proceed if SolidWorks
already has open documents.
"""
import argparse
import math
import os
import re
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from microwave_package.design import equations as eq  # noqa: E402
from microwave_package.design import step_generation as sg  # noqa: E402

INPUT_DIM_ON_CREATE = 10   # swInputDimValOnCreate: suppresses Modify pop-up
MM = 0.001
SWSKETCH_LINE = 0
DEFAULT_PORT_PITCH = 8.0   # mm
TOL = 1e-3                 # mm
VOLUME_TOL = 1e-2          # mm^3
DEPTH_TOL = 2e-3           # mm

BARE_FEATURES = ("Relief_X26_Bare", "Relief_Y_Bare", "Relief_X8_Bare")
REQUIRED_EXISTING = ("Cut-Extrude14", "Relief_Y", "Relief_X26", "Relief_X8")

SUPPRESS_CHIP_POCKET = 'IIF ( "no_chip" > 0.5 , 1 , 0 )'
SUPPRESS_ROUTE_CHIP = 'IIF ( "no_chip" > 0.5 , 1 , IIF ( "route_chip_clearence" > 0 , 0 , 1 ) )'

SUPPRESS_RELIEF_Y = 'IIF ( "port_count" > 5 , IIF ( "no_chip" > 0.5 , 1 , 0 ) , 1 )'
SUPPRESS_RELIEF_X26 = 'IIF ( "port_count" < 7 , IIF ( "no_chip" > 0.5 , 1 , 0 ) , 1 )'
SUPPRESS_RELIEF_X8 = 'IIF ( "port_count" > 7 , IIF ( "no_chip" > 0.5 , 1 , 0 ) , 1 )'

SUPPRESS_RELIEF_X26_BARE = 'IIF ( "port_count" < 7 , IIF ( "no_chip" > 0.5 , 0 , 1 ) , 1 )'
SUPPRESS_RELIEF_Y_BARE = 'IIF ( "port_count" > 5 , IIF ( "no_chip" > 0.5 , 0 , 1 ) , 1 )'
SUPPRESS_RELIEF_X8_BARE = 'IIF ( "port_count" > 7 , IIF ( "no_chip" > 0.5 , 0 , 1 ) , 1 )'

FULLWIDTH_AT = "\uff20"


def guard2(cond1, cond2, expr, safe_val):
    """Nested SolidWorks IIF guard: evaluates `expr` only when both `cond1` and
    `cond2` hold; otherwise evaluates to `safe_val`."""
    return f"IIF ( {cond1} , IIF ( {cond2} , {expr} , {safe_val:g} ) , {safe_val:g} )"


def chip_pocket_volume(v):
    """Exact volume (mm^3) removed by `Cut-Extrude14` (7.5 x 7.5 mm rounded
    center pocket of depth `2 * bond_height`)."""
    cp_x = v["chip_length"] / 2.0 + v["bonding_clearence"]
    cp_y = v["chip_side"] / 2.0 + v["bonding_clearence"]
    r = v["chip_pocket_radius"]
    depth = 2.0 * v["bond_height"]
    area = (2.0 * cp_x) * (2.0 * cp_y) - (4.0 - math.pi) * r ** 2
    return area * depth


def expected_delta_chip_to_bare(v, port_count):
    """Exact volume change (mm^3) going from `no_chip = 0` to `no_chip = 1` at
    the same board size and `port_count` (2, 6, or 8), assuming `xi >= cp` and
    `(port_pitch + route_width) / 2 <= xi` (so SMP launch steps at `xi - 1..xi`
    do not overlap the center pocket or perpendicular relief)."""
    cp_x = v["chip_length"] / 2.0 + v["bonding_clearence"]
    cp_y = v["chip_side"] / 2.0 + v["bonding_clearence"]
    rw = v["route_width"]
    d_ch = v["route_clearence"]
    pitch = v.get("port_pitch", DEFAULT_PORT_PITCH)
    w_fan = pitch + rw

    restored_pocket = chip_pocket_volume(v)

    if port_count == 2:
        # Center channel [-cp_x, +cp_x] x [-rw/2, +rw/2] added at depth d_ch.
        added_relief_area = (2.0 * cp_x) * rw
    elif port_count == 6:
        # Relief_X26_Bare + Relief_Y_Bare add the center cross inside |x|<=cp_x
        # and |y|<=cp_y, minus the portion of [-w_fan/2, w_fan/2] x [-rw/2, rw/2]
        # that overlaps with Relief_X26 outside |x|=cp_x.
        # Algebraically:
        #   chip_area = 2*(xi_x - cp_x)*rw + 2*(xi_y - cp_y)*w_fan
        #   bare_area = 2*xi_x*rw + 2*xi_y*w_fan - w_fan*rw
        #   bare - chip = 2*cp_x*rw + 2*cp_y*w_fan - w_fan*rw
        added_relief_area = 2.0 * cp_x * rw + 2.0 * cp_y * w_fan - w_fan * rw
    elif port_count == 8:
        # chip_area = 2*(xi_x - cp_x)*w_fan + 2*(xi_y - cp_y)*w_fan
        #             - 4 * max(0, w_fan/2 - cp_x) * max(0, w_fan/2 - cp_y)
        # bare_area = 2*xi_x*w_fan + 2*xi_y*w_fan - w_fan^2
        ov_x = max(0.0, w_fan / 2.0 - cp_x)
        ov_y = max(0.0, w_fan / 2.0 - cp_y)
        added_relief_area = (
            2.0 * cp_x * w_fan
            + 2.0 * cp_y * w_fan
            - w_fan ** 2
            + 4.0 * ov_x * ov_y
        )
    else:
        raise ValueError(f"unsupported port_count {port_count}")

    return restored_pocket - added_relief_area * d_ch


def normalize_lhs(equation_text):
    """Canonical LHS identifier of a SolidWorks equation without quotes, spaces,
    or `@part.Part` suffix."""
    lhs = equation_text.replace(FULLWIDTH_AT, "@").split("=", 1)[0].strip().strip('"')
    lhs = re.sub(r"@[^@]+\.Part$", "", lhs, flags=re.IGNORECASE)
    return lhs.strip()


def write_temp_equations(base_default_path, dst_path, overrides, port_pitch=DEFAULT_PORT_PITCH):
    """Write a temporary equations file based on `base_default_path` with overrides."""
    with open(base_default_path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    out = []
    has_pitch = False
    merged = dict(overrides)
    if port_pitch is not None and "port_pitch" not in merged:
        merged["port_pitch"] = port_pitch
    for line in lines:
        replaced = False
        stripped = line.lstrip()
        if stripped.startswith('"port_pitch"'):
            has_pitch = True
        for k, v in merged.items():
            if stripped.startswith(f'"{k}"'):
                comment = ""
                if "'" in line:
                    comment = "\t" + line[line.index("'"):].rstrip("\r\n")
                out.append(f'"{k}"= {v}{comment}\n')
                replaced = True
                break
        if not replaced:
            out.append(line)
    if not has_pitch and port_pitch is not None:
        out.append(
            f'\n"port_pitch"= {port_pitch}\t\' centre-to-centre spacing between paired SMP ports on the same edge\n'
        )
    with open(dst_path, "w", encoding="utf-8", newline="\n") as f:
        f.writelines(out)


def _null():
    import pythoncom
    import win32com.client
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def _feature_names(m):
    out = []
    f = m.FirstFeature
    while f is not None:
        out.append(f.Name)
        f = f.GetNextFeature
    return out


def _feature_errors(m):
    import pythoncom
    import win32com.client
    errs = []
    f = m.FirstFeature
    while f is not None:
        w = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
        c = f.GetErrorCode2(w)
        if c:
            errs.append((f.Name, f.GetTypeName2, c, bool(w.value)))
        f = f.GetNextFeature
    return errs


def _set_or_add_equation(em, lhs_name, full_equation, solve=False):
    """Replace an existing equation matching `lhs_name` (ignoring `@part.Part`
    suffixes), or append it."""
    for i in range(em.GetCount):
        if normalize_lhs(em.Equation(i)) == lhs_name:
            em.Delete(i)
            em.Add2(i, full_equation, solve)
            return
    em.Add2(-1, full_equation, solve)


def _update_existing_relief_guards(em):
    """Wrap existing `Relief_Y` (Sketch14), `Relief_X26` (Sketch17), and
    `Relief_X8` (Sketch20) sketch dimension equations with `no_chip < 0.5` so
    compact bare boards (e.g. 30x25 where xi < cp) never evaluate inverted
    sketch dimensions on suppressed features."""
    # Pattern: "D<n>@Sketch<k>..." = IIF ( <port_cond> , <expr> , <safe> )
    iif_re = re.compile(
        r'^\s*IIF\s*\(\s*("port_count"\s*[<>]\s*\d+)\s*,\s*(.+?)\s*,\s*([0-9.]+)\s*\)\s*$'
    )
    target_sketches = {"Sketch14", "Sketch17", "Sketch20"}
    updated = 0
    for i in range(em.GetCount):
        raw = em.Equation(i)
        lhs_norm = normalize_lhs(raw)
        if "@" not in lhs_norm:
            continue
        _dim, sketch = lhs_norm.split("@", 1)
        if sketch not in target_sketches:
            continue
        rhs = raw.split("=", 1)[1]
        m = iif_re.match(rhs)
        if not m:
            raise RuntimeError(f"unexpected equation format for {lhs_norm}: {raw!r}")
        port_cond, expr, safe = m.group(1), m.group(2), m.group(3)
        lhs_orig = raw.split("=", 1)[0].strip()
        new_eq = f'{lhs_orig}=IIF ( {port_cond} , IIF ( "no_chip" < 0.5 , {expr} , {safe} ) , {safe} )'
        em.Delete(i)
        em.Add2(i, new_eq, False)
        updated += 1
    if updated != 24:
        raise RuntimeError(f"expected 24 sketch dimension equations across Sketch14/17/20, updated {updated}")
    print(f"updated {updated} sketch dimension guards on Sketch14/Sketch17/Sketch20", flush=True)


def _line_ends(seg):
    a, b = seg.GetStartPoint2, seg.GetEndPoint2
    return (a.X / MM, a.Y / MM), (b.X / MM, b.Y / MM)


def _find_line(segs, x1, y1, x2, y2):
    for s in segs:
        if s.GetType != SWSKETCH_LINE:
            continue
        p, q = _line_ends(s)
        if (abs(p[0] - x1) < TOL and abs(p[1] - y1) < TOL and abs(q[0] - x2) < TOL and abs(q[1] - y2) < TOL) or (
            abs(q[0] - x1) < TOL and abs(q[1] - y1) < TOL and abs(p[0] - x2) < TOL and abs(p[1] - y2) < TOL
        ):
            return s
    raise RuntimeError(f"sketch line ({x1}, {y1})->({x2}, {y2}) not found")


class _BareReliefBuilder:
    def __init__(self, model):
        self.m = model
        self.sm = model.SketchManager
        self.fm = model.FeatureManager
        self.em = model.GetEquationMgr

    def equation(self, text):
        self.em.Add2(-1, text, False)

    def new_sketch_on_top(self):
        before = _feature_names(self.m)
        self.m.ClearSelection2(True)
        if not self.m.Extension.SelectByID2("Top Plane", "PLANE", 0, 0, 0, False, 0, _null(), 0):
            raise RuntimeError("could not select Top Plane")
        self.sm.InsertSketch(True)
        if self.sm.ActiveSketch is None:
            raise RuntimeError("could not open sketch on Top Plane")
        return before

    def leave_sketch(self, before):
        self.m.ClearSelection2(True)
        self.sm.InsertSketch(True)
        new = [n for n in _feature_names(self.m) if n not in before and n.startswith("Sketch")]
        if len(new) != 1:
            raise RuntimeError(f"expected one new sketch, found {new}")
        return new[0]

    def dim_origin_to_line(self, line, horizontal, expr):
        m = self.m
        m.ClearSelection2(True)
        if not m.Extension.SelectByID2("Point1@Origin", "EXTSKETCHPOINT", 0, 0, 0, False, 0, _null(), 0):
            raise RuntimeError("could not select Point1@Origin")
        line.Select4(True, _null())
        add = m.AddHorizontalDimension2 if horizontal else m.AddVerticalDimension2
        disp = add(0.02, 0.02, 0)
        m.ClearSelection2(True)
        if disp is None:
            raise RuntimeError(f"could not add origin-to-line dimension for {expr}")
        self.equation(f'"{disp.GetDimension2(0).FullName}"={expr}')

    def add_centered_rect(self, half_x, half_y, eq_x, eq_y):
        """Draw a rectangle [-half_x..+half_x] x [-half_y..+half_y] (mm) with
        all four sides dimensioned as positive distances from Origin."""
        x1, x2 = -half_x, half_x
        y1, y2 = -half_y, half_y
        sm, m = self.sm, self.m
        pts = [(x1, y1, x2, y1), (x2, y1, x2, y2), (x2, y2, x1, y2), (x1, y2, x1, y1)]
        sm.AddToDB = True
        for a in pts:
            sm.CreateLine(a[0] * MM, a[1] * MM, 0, a[2] * MM, a[3] * MM, 0)
        sm.AddToDB = False
        segs = list(sm.ActiveSketch.GetSketchSegments)
        bottom = _find_line(segs, x1, y1, x2, y1)
        right = _find_line(segs, x2, y1, x2, y2)
        top = _find_line(segs, x2, y2, x1, y2)
        left = _find_line(segs, x1, y2, x1, y1)

        for pair, kind in (((bottom, top), "sgHORIZONTAL2D"), ((left, right), "sgVERTICAL2D")):
            m.ClearSelection2(True)
            for seg in pair:
                seg.Select4(True, _null())
            m.SketchAddConstraints(kind)
        m.ClearSelection2(True)

        self.dim_origin_to_line(left, horizontal=True, expr=eq_x)
        self.dim_origin_to_line(right, horizontal=True, expr=eq_x)
        self.dim_origin_to_line(bottom, horizontal=False, expr=eq_y)
        self.dim_origin_to_line(top, horizontal=False, expr=eq_y)

    def cut_from_top(self, sketch_name, feature_name, depth_mm, depth_expr, suppress_expr, flip_dir=True):
        m = self.m
        feat = None
        for direction in (flip_dir, not flip_dir):
            m.ClearSelection2(True)
            if not m.Extension.SelectByID2(sketch_name, "SKETCH", 0, 0, 0, False, 0, _null(), 0):
                raise RuntimeError(f"could not select {sketch_name} for {feature_name}")
            feat = self.fm.FeatureCut4(
                True, False, direction, 0, 0, depth_mm * MM, 0,
                False, False, False, False, 0, 0, False, False, False, False, False,
                True, True, False, False, False, 0, 0, False, False,
            )
            if feat is not None:
                break
        if feat is None:
            raise RuntimeError(f"FeatureCut4 failed for {feature_name}")
        feat.Name = feature_name
        self.equation(f'"D1@{feature_name}"={depth_expr}')
        self.equation(f'"{feature_name}"={suppress_expr}')
        m.ClearSelection2(True)
        return feat


def _volume_and_bodies(m):
    ok = m.ForceRebuild3(False)
    mp = m.Extension.CreateMassProperty
    bodies = m.GetBodies2(0, False)
    nb = len(bodies) if bodies else 0
    return bool(ok), mp.Volume * 1e9, nb


def _ray_depth_mm(m, u_mm, v_mm):
    """Fire a vertical ray upward from below the inner face (y = -10 mm) at
    (X = u_mm, Z = v_mm) and return the Y height (mm) of the first hit face."""
    m.ClearSelection2(True)
    try:
        hit = m.Extension.SelectByRay(
            u_mm * MM, -0.01, v_mm * MM, 0.0, 1.0, 0.0, 1e-5, 2, False, 0, 0
        )
        sel = m.SelectionManager
        if not hit or sel.GetSelectedObjectCount2(-1) == 0:
            return None
        return round(sel.GetSelectionPoint2(1, -1)[1] / MM, 4)
    finally:
        m.ClearSelection2(True)


def _verify_case(m, em, base_default, tmp_dir, label, overrides,
                 expected_delta=None, ref_vol=None, ray_checks=None):
    eq_file = os.path.join(tmp_dir, "verify.txt")
    pitch = overrides.get("port_pitch", DEFAULT_PORT_PITCH)
    write_temp_equations(base_default, eq_file, overrides, port_pitch=pitch)
    em.FilePath = eq_file
    em.UpdateValuesFromExternalEquationFile
    ok, vol, nb = _volume_and_bodies(m)
    errs = _feature_errors(m)
    bb = m.GetPartBox(True)
    x_span = round((bb[3] - bb[0]) / MM, 3)
    y_span = round((bb[4] - bb[1]) / MM, 3)
    z_span = round((bb[5] - bb[2]) / MM, 3)
    msg = f"  [{label:32s}] rebuild={ok} bodies={nb} errs={len(errs)} vol={vol:11.4f} mm3 box={x_span:g}x{y_span:g}x{z_span:g}"
    if expected_delta is not None and ref_vol is not None:
        actual_delta = vol - ref_vol
        err = abs(actual_delta - expected_delta)
        msg += f" delta={actual_delta:+.4f} (exp {expected_delta:+.4f}, err {err:.4f})"
        print(msg, flush=True)
        if not ok or nb != 1 or errs or err > VOLUME_TOL:
            raise RuntimeError(
                f"verification failed for {label}: rebuild={ok}, bodies={nb}, errs={errs}, err={err:.4f} mm3"
            )
    else:
        print(msg, flush=True)
        if not ok or nb != 1 or errs:
            raise RuntimeError(f"verification failed for {label}: rebuild={ok}, bodies={nb}, errs={errs}")

    if ray_checks:
        for (u, v), exp_d in ray_checks:
            got = _ray_depth_mm(m, u, v)
            if got is None or abs(got - exp_d) > DEPTH_TOL:
                raise RuntimeError(
                    f"ray probe failed for {label} at ({u}, {v}): got {got} mm, expected {exp_d} mm"
                )
        probes_str = ", ".join(f"({u:g},{v:g})={exp_d:g}mm" for (u, v), exp_d in ray_checks)
        print(f"      ray probes OK: {probes_str}", flush=True)
    return vol


def main():
    import pythoncom
    import win32com.client

    ap = argparse.ArgumentParser()
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args()

    root = os.path.dirname(os.path.abspath(__file__))
    part = os.path.join(root, "lid_inside.SLDPRT")
    default_eq = os.path.join(root, "default.txt")
    base_vals = eq.get_numeric_parameters(eq.read_file(default_eq))
    base_vals.setdefault("port_pitch", DEFAULT_PORT_PITCH)

    pythoncom.CoInitialize()
    app = win32com.client.Dispatch("SldWorks.Application")
    open_docs = list(app.GetDocuments or [])
    if open_docs:
        titles = [d.GetTitle for d in open_docs]
        sys.exit(
            f"SolidWorks has {len(open_docs)} open document(s) ({titles}); "
            "refusing to modify lid_inside.SLDPRT while documents are open."
        )

    was_input_dim = app.GetUserPreferenceToggle(INPUT_DIM_ON_CREATE)
    app.SetUserPreferenceToggle(INPUT_DIM_ON_CREATE, False)
    m = None
    tmp_dir = tempfile.mkdtemp(prefix="no_chip_lid_")
    try:
        m, err = sg.open_and_activate_part(app, part)
        if not m:
            sys.exit(err)
        if os.path.normcase(m.GetPathName) != os.path.normcase(part):
            sys.exit(f"opened {m.GetPathName}, not {part} -- nothing was changed")

        existing = _feature_names(m)
        if any(f in existing for f in BARE_FEATURES):
            sys.exit("lid_inside.SLDPRT already has bare-board relief features -- nothing was changed")
        missing = [f for f in REQUIRED_EXISTING if f not in existing]
        if missing:
            sys.exit(f"lid_inside.SLDPRT is missing expected features {missing} -- nothing was changed")

        em = m.GetEquationMgr
        # Record untouched 2-port no_chip=0 baseline volume on default.txt
        em.FilePath = default_eq
        em.UpdateValuesFromExternalEquationFile
        ok0, v0, nb0 = _volume_and_bodies(m)
        print(f"baseline 2-port 50x25 no_chip=0: rebuild={ok0} bodies={nb0} vol={v0:.6f} mm3", flush=True)
        if not ok0 or nb0 != 1:
            sys.exit("baseline lid_inside.SLDPRT failed rebuild -- nothing was changed")

        # 1. Suppress Cut-Extrude14 (and legacy Cut-Extrude8) when no_chip > 0.5,
        #    and gate Relief_Y / Relief_X26 / Relief_X8 (plus their sketch dims) to no_chip < 0.5.
        _set_or_add_equation(em, "Cut-Extrude14", f'"Cut-Extrude14"={SUPPRESS_CHIP_POCKET}')
        _set_or_add_equation(em, "Cut-Extrude8", f'"Cut-Extrude8"={SUPPRESS_ROUTE_CHIP}')
        _set_or_add_equation(em, "Relief_Y", f'"Relief_Y"={SUPPRESS_RELIEF_Y}')
        _set_or_add_equation(em, "Relief_X26", f'"Relief_X26"={SUPPRESS_RELIEF_X26}')
        _set_or_add_equation(em, "Relief_X8", f'"Relief_X8"={SUPPRESS_RELIEF_X8}')
        _update_existing_relief_guards(em)

        # 2. Switch temporarily to 40x40, port_count=8, no_chip=1 so all existing
        #    relief cuts and Cut-Extrude14 are suppressed and the underside is
        #    solid across the center before cutting the 3 new bare-board features.
        eq_build = os.path.join(tmp_dir, "build_40x40_8p_bare.txt")
        write_temp_equations(
            default_eq, eq_build,
            {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 8, "no_chip": 1, "port_pitch": DEFAULT_PORT_PITCH},
            port_pitch=DEFAULT_PORT_PITCH,
        )
        em.FilePath = eq_build
        em.UpdateValuesFromExternalEquationFile
        _ = em.EvaluateAll
        ok_b, v_b, nb_b = _volume_and_bodies(m)
        print(f"40x40 8-port no_chip=1 (before bare cuts): rebuild={ok_b} bodies={nb_b} vol={v_b:.4f} mm3", flush=True)
        if not ok_b or nb_b != 1:
            sys.exit("failed rebuild before adding bare relief features -- nothing was changed")

        # 3. Build the 3 seamless bare-board relief cuts on Top Plane.
        #    Order matters while building:
        #      - Relief_X26_Bare cuts into solid center (1.2 mm wide along X)
        #      - Relief_Y_Bare cuts solid material outside |y| <= 0.6 along Y
        #      - Relief_X8_Bare cuts solid material outside |x| <= 4.6 along X
        b = _BareReliefBuilder(m)
        eq_xi_x26 = guard2('"port_count" < 7', '"no_chip" > 0.5',
                           '"pcb_length" / 2 - "port_space" - "port_length" - "smp_window_extra"', 8.65)
        eq_rw_half = guard2('"port_count" < 7', '"no_chip" > 0.5', '"route_width" / 2', 0.6)

        eq_xi_y = guard2('"port_count" > 5', '"no_chip" > 0.5',
                         '"pcb_side" / 2 - "port_space" - "port_length" - "smp_window_extra"', 8.65)
        eq_fan_y = guard2('"port_count" > 5', '"no_chip" > 0.5', '"port_pitch" / 2 + "route_width" / 2', 4.6)

        eq_xi_x8 = guard2('"port_count" > 7', '"no_chip" > 0.5',
                          '"pcb_length" / 2 - "port_space" - "port_length" - "smp_window_extra"', 8.65)
        eq_fan_x8 = guard2('"port_count" > 7', '"no_chip" > 0.5', '"port_pitch" / 2 + "route_width" / 2', 4.6)

        print("building Relief_X26_Bare...", flush=True)
        before = b.new_sketch_on_top()
        b.add_centered_rect(8.65, 0.6, eq_xi_x26, eq_rw_half)
        sk_x26_bare = b.leave_sketch(before)
        b.cut_from_top(sk_x26_bare, "Relief_X26_Bare", 0.3, '"route_clearence"', SUPPRESS_RELIEF_X26_BARE)

        print("building Relief_Y_Bare...", flush=True)
        before = b.new_sketch_on_top()
        b.add_centered_rect(4.6, 8.65, eq_fan_y, eq_xi_y)
        sk_y_bare = b.leave_sketch(before)
        b.cut_from_top(sk_y_bare, "Relief_Y_Bare", 0.3, '"route_clearence"', SUPPRESS_RELIEF_Y_BARE)

        print("building Relief_X8_Bare...", flush=True)
        before = b.new_sketch_on_top()
        b.add_centered_rect(8.65, 4.6, eq_xi_x8, eq_fan_x8)
        sk_x8_bare = b.leave_sketch(before)
        b.cut_from_top(sk_x8_bare, "Relief_X8_Bare", 0.3, '"route_clearence"', SUPPRESS_RELIEF_X8_BARE)

        _ = em.EvaluateAll
        print("all 3 bare-board relief features built; running verification matrix...", flush=True)

        # 4. Verification matrix: exact volume deltas + ray-probed heights!
        print("\n=== VERIFICATION MATRIX ===", flush=True)
        # 2-port 50x25: chip vs bare
        vals_50x25 = {**base_vals, "pcb_length": 50.0, "pcb_side": 25.0}
        v_50_chip = _verify_case(
            m, em, default_eq, tmp_dir, "50x25 2p no_chip=0",
            {"pcb_length": 50.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 0},
            ray_checks=[((0.0, 0.0), 0.4), ((2.0, 2.0), 0.4), ((6.825, 0.0), 0.3)],
        )
        _verify_case(
            m, em, default_eq, tmp_dir, "50x25 2p no_chip=1",
            {"pcb_length": 50.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 1},
            expected_delta=expected_delta_chip_to_bare(vals_50x25, 2),
            ref_vol=v_50_chip,
            ray_checks=[
                ((0.0, 0.0), 0.3),
                ((2.0, 0.0), 0.3),
                ((3.75, 0.0), 0.3),
                ((6.825, 0.0), 0.3),
                ((2.0, 2.0), 0.0),
            ],
        )

        # 2-port 150x25 (the TDR board!): chip vs bare
        vals_150x25 = {**base_vals, "pcb_length": 150.0, "pcb_side": 25.0}
        v_150_chip = _verify_case(
            m, em, default_eq, tmp_dir, "150x25 2p no_chip=0",
            {"pcb_length": 150.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 0},
            ray_checks=[((0.0, 0.0), 0.4), ((2.0, 2.0), 0.4), ((30.0, 0.0), 0.3)],
        )
        _verify_case(
            m, em, default_eq, tmp_dir, "150x25 2p no_chip=1",
            {"pcb_length": 150.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 1},
            expected_delta=expected_delta_chip_to_bare(vals_150x25, 2),
            ref_vol=v_150_chip,
            ray_checks=[
                ((0.0, 0.0), 0.3),
                ((3.75, 0.0), 0.3),
                ((30.0, 0.0), 0.3),
                ((2.0, 2.0), 0.0),
            ],
        )

        # Compact bare board 30x25 where xi_x = 3.65 < cp_x = 3.75
        _verify_case(
            m, em, default_eq, tmp_dir, "30x25 2p no_chip=1 (xi<cp)",
            {"pcb_length": 30.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 1},
            ray_checks=[((0.0, 0.0), 0.3), ((2.0, 0.0), 0.3), ((2.0, 2.0), 0.0)],
        )

        # Dynamic route_clearence = 0.5 on 50x25 bare board
        vals_50_d05 = {**vals_50x25, "route_clearence": 0.5}
        v_50_d05_chip = _verify_case(
            m, em, default_eq, tmp_dir, "50x25 2p rc=0.5 no_chip=0",
            {"pcb_length": 50.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 0, "route_clearence": 0.5},
        )
        _verify_case(
            m, em, default_eq, tmp_dir, "50x25 2p rc=0.5 no_chip=1",
            {"pcb_length": 50.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 1, "route_clearence": 0.5},
            expected_delta=expected_delta_chip_to_bare(vals_50_d05, 2),
            ref_vol=v_50_d05_chip,
            ray_checks=[((0.0, 0.0), 0.5), ((6.825, 0.0), 0.5), ((2.0, 2.0), 0.0)],
        )

        # Multi-port (2, 6, 8) on 40x40 and 36x36: chip vs bare
        for label_sz, L, S in (("40x40", 40.0, 40.0), ("36x36", 36.0, 36.0)):
            vals = {**base_vals, "pcb_length": L, "pcb_side": S, "port_pitch": DEFAULT_PORT_PITCH}
            for pc in (2, 6, 8):
                v_chip = _verify_case(
                    m, em, default_eq, tmp_dir, f"{label_sz} {pc}p no_chip=0",
                    {"pcb_length": L, "pcb_side": S, "port_count": pc, "no_chip": 0},
                    ray_checks=[((0.0, 0.0), 0.4), ((2.0, 2.0), 0.4)],
                )
                probes = [((0.0, 0.0), 0.3)]
                if pc == 2:
                    probes.append(((2.0, 2.0), 0.0))
                else:
                    # Inside Relief_Y_Bare cross, ceiling is uniform route_clearence (0.3 mm), not 0.4 mm
                    probes.append(((2.0, 2.0), 0.3))
                _verify_case(
                    m, em, default_eq, tmp_dir, f"{label_sz} {pc}p no_chip=1",
                    {"pcb_length": L, "pcb_side": S, "port_count": pc, "no_chip": 1},
                    expected_delta=expected_delta_chip_to_bare(vals, pc),
                    ref_vol=v_chip,
                    ray_checks=probes,
                )

        # 5. Restore default.txt (50x25, 2-port, no_chip=0) and verify bit-for-bit volume identity
        em.FilePath = default_eq
        em.UpdateValuesFromExternalEquationFile
        ok_f, v_final, nb_final = _volume_and_bodies(m)
        errs_f = _feature_errors(m)
        diff = abs(v_final - v0)
        print(
            f"\nrestored default 50x25 2p no_chip=0: rebuild={ok_f} bodies={nb_final} "
            f"errs={len(errs_f)} vol={v_final:.6f} mm3 (diff={diff:.6f} mm3)",
            flush=True,
        )
        if not ok_f or nb_final != 1 or errs_f or diff > 1e-3:
            sys.exit(
                f"default volume changed by {v_final - v0:+.6f} mm3 (errs={errs_f}) -- nothing was saved"
            )

        if not args.no_save:
            e = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            w = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            print("saved", m.Save3(1, e, w), e.value, w.value, flush=True)
        else:
            print("--no-save: nothing written", flush=True)
    finally:
        if m is not None:
            app.CloseDoc(os.path.basename(part))
        app.SetUserPreferenceToggle(INPUT_DIM_ON_CREATE, was_input_dim)
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()

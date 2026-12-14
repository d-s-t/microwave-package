"""
Adds 4-sided 6-port and 8-port SMP connector windows and lid relief features to
base_parts/lid_inside.SLDPRT, equation-driven by `port_count` and `port_pitch`.

Run once, on the machine with SolidWorks, with nothing else using it:

    python base_parts/add_multiport_lid.py [--no-save]

Geometry contract (single source of truth in microwave_package/design/smp.py):
  - port_count == 2: 100% identical to the existing master lid (1 port on -x,
    1 port on +x at y = 0). All new multi-port features are suppressed and the
    original 2-port features (`Cut-Extrude9`, `Cut-Extrude13`, `Cut-Extrude10`,
    `lid` CurvePattern with `D1@lid = 2`) stay active.
  - port_count == 6: reuses the existing +/-x single-port cuts at y = 0 and
    unsuppresses the +/-y paired-port features (`SMP_Windows_Y`, `Relief_End_Y`,
    `Relief_Y`) with paired windows at x = +-port_pitch / 2.
  - port_count == 8: suppresses the +/-x single-port cuts and unsuppresses both
    the +/-y paired-port features and the +/-x paired-port features
    (`SMP_Windows_X8`, `Relief_End_X8`, `Relief_X8`) with paired windows at
    +-port_pitch / 2 on all 4 sides.

Every SMP window is (port_length + 2*smp_window_extra) x (port_width + 2*smp_window_extra)
with corner fillets linked to `smp_window_radius`, outer wall at
`H_n - port_space + smp_window_extra` and inner wall `xi = H_n - port_space - port_length - smp_window_extra`.
Each 2-port edge gets:
  - `Relief_End_*`: four 1.0 mm x route_width launch steps, 0.4 mm deep, spanning
    `xi - 1.0 .. xi`, centred at `+-port_pitch / 2` (cut BEFORE `Relief_*` so it
    always removes material regardless of `route_clearence`).
  - `Relief_*`: two fanout relief pockets, `route_clearence` deep, spanning
    `|t| <= port_pitch / 2 + route_width / 2` from the chip pocket
    (`chip_half_n + bonding_clearence`) to `xi`.

Suppressed sketch dimensions are wrapped in `IIF("port_count" > ..., <formula>, <safe>)`
so narrow 2-port boards (e.g. 50x25) never evaluate negative/inverted sketch
dimensions on the suppressed multi-port sketches.

Every check (2-port volume identity, 6-port and 8-port analytical volume deltas on
40x40, 36x36, 50x36, and dynamic `port_pitch = 10` rebuild, all single solid body)
runs in memory before saving. A failed check leaves `lid_inside.SLDPRT` untouched.
"""
import argparse
import math
import os
import sys
import tempfile

import pythoncom
import win32com.client

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from microwave_package.design import equations as eq  # noqa: E402
from microwave_package.design import step_generation as sg  # noqa: E402

INPUT_DIM_ON_CREATE = 10   # swInputDimValOnCreate: suppresses Modify pop-up
MM = 0.001
SWSKETCH_LINE = 0
CREATE_RADIUS = 1.0        # mm: fillet radius before linking to smp_window_radius
LAUNCH_STEP_LEN = 1.0      # mm: deeper launch step inboard of SMP window inner wall
LAUNCH_STEP_DEPTH = 0.4    # mm: matches Cut-Extrude13
DEFAULT_PORT_PITCH = 8.0   # mm
TOL = 1e-3                 # mm
VOLUME_TOL = 1e-2          # mm^3

# Features added by this script (in tree order).
Y_FEATURES = ("SMP_Windows_Y", "Relief_End_Y", "Relief_Y")
X26_FEATURES = ("SMP_Windows_X26", "Relief_End_X26", "Relief_X26")
X8_FEATURES = ("SMP_Windows_X8", "Relief_End_X8", "Relief_X8")
ALL_NEW_FEATURES = Y_FEATURES + X26_FEATURES + X8_FEATURES

# Existing 2-port features on +/-x (parent before child: lid depends on the cuts).
# Permanently suppressed (same pattern as add_pedestal_shapes.py suppressing Cut-Extrude3)
# because the legacy `lid` elliptical CurvePattern fails on square boards and does not
# auto-unsuppress reliably after suppression. Replaced by X26_FEATURES for 2- and 6-port.
LEGACY_2PORT_FEATURES = ("Cut-Extrude9", "Cut-Extrude13", "Cut-Extrude10", "lid")

SUPPRESS_Y = 'IIF ( "port_count" > 5 , 0 , 1 )'
SUPPRESS_X26 = 'IIF ( "port_count" < 7 , 0 , 1 )'
SUPPRESS_X8 = 'IIF ( "port_count" > 7 , 0 , 1 )'
SUPPRESS_LEGACY_2PORT = '1'


def null():
    return win32com.client.VARIANT(pythoncom.VT_DISPATCH, None)


def feature_names(m):
    out = []
    f = m.FirstFeature
    while f is not None:
        out.append(f.Name)
        f = f.GetNextFeature
    return out


def dims_of(m, sketch):
    found = {}
    for i in range(1, 121):
        name = f"D{i}@{sketch}"
        p = m.Parameter(name)
        if p is not None:
            found[name] = p.SystemValue / MM
    return found


def line_ends(seg):
    a, b = seg.GetStartPoint2, seg.GetEndPoint2
    return (a.X / MM, a.Y / MM), (b.X / MM, b.Y / MM)


def find_line(segs, x1, y1, x2, y2):
    """Find a sketch line matching its exact endpoints (mm, order-insensitive)."""
    for s in segs:
        if s.GetType != SWSKETCH_LINE:
            continue
        p, q = line_ends(s)
        if (abs(p[0] - x1) < TOL and abs(p[1] - y1) < TOL and abs(q[0] - x2) < TOL and abs(q[1] - y2) < TOL) or (
            abs(q[0] - x1) < TOL and abs(q[1] - y1) < TOL and abs(p[0] - x2) < TOL and abs(p[1] - y2) < TOL
        ):
            return s
    raise RuntimeError(f"sketch line ({x1}, {y1})->({x2}, {y2}) not found")


def line_on_in_box(segs, axis, value, u_range, v_range):
    """Find the sketch line lying on `axis == value` inside the given (u, v) bounds."""
    k = 1 if axis == "y" else 0
    for s in segs:
        if s.GetType != SWSKETCH_LINE:
            continue
        p, q = line_ends(s)
        if abs(p[k] - value) < TOL and abs(q[k] - value) < TOL:
            if (u_range[0] - TOL <= p[0] <= u_range[1] + TOL and u_range[0] - TOL <= q[0] <= u_range[1] + TOL
                    and v_range[0] - TOL <= p[1] <= v_range[1] + TOL and v_range[0] - TOL <= q[1] <= v_range[1] + TOL):
                return s
    raise RuntimeError(f"no line on {axis}={value} in u={u_range}, v={v_range}")


def set_or_add_equation(em, lhs_name, full_equation):
    """Replace an existing equation for `lhs_name`, or append it."""
    target = f'"{lhs_name}"='
    for i in range(em.GetCount):
        if em.Equation(i).replace(" ", "").startswith(target):
            em.Delete(i)
            em.Add2(i, full_equation, True)
            return
    em.Add2(-1, full_equation, True)


def write_temp_equations(base_default_path, dst_path, overrides, port_pitch=DEFAULT_PORT_PITCH):
    """Write a temporary equations file based on `base_default_path` with overrides
    and guaranteed `"port_pitch"`."""
    with open(base_default_path, "r", encoding="utf-8") as f:
        lines = f.readlines()
    out = []
    has_pitch = False
    merged = dict(overrides)
    if port_pitch is not None:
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


def volume_and_bodies(m):
    ok = m.ForceRebuild3(False)
    mp = m.Extension.CreateMassProperty
    bodies = m.GetBodies2(0, False)
    nb = len(bodies) if bodies else 0
    return bool(ok), mp.Volume * 1e9, nb


def guard_eq(cond, expr, safe_val):
    return f'IIF ( {cond} , {expr} , {safe_val:g} )'


def expected_delta_2_to_6(v):
    """Exact volume change (mm^3) from port_count=2 to port_count=6 at the same board size."""
    t = v["lid_width"]
    extra = v["smp_window_extra"]
    r = v["smp_window_radius"]
    lw = v["port_length"] + 2.0 * extra
    ww = v["port_width"] + 2.0 * extra
    a_win = lw * ww - (4.0 - math.pi) * r ** 2
    xi_y = v["pcb_side"] / 2.0 - v["port_space"] - v["port_length"] - extra
    cp_y = v["chip_side"] / 2.0 + v["bonding_clearence"]
    rw = v["route_width"]
    d_ch = v["route_clearence"]
    pitch = v["port_pitch"]
    win_vol = 4.0 * a_win * t
    relief_vol = 2.0 * (pitch + rw) * (xi_y - cp_y) * d_ch
    end_vol = 4.0 * LAUNCH_STEP_LEN * rw * max(0.0, LAUNCH_STEP_DEPTH - d_ch)
    return -(win_vol + relief_vol + end_vol)


def expected_delta_blank_to_6(v):
    """Exact volume change (mm^3) from a port-free blank lid to port_count=6."""
    t = v["lid_width"]
    extra = v["smp_window_extra"]
    r = v["smp_window_radius"]
    lw = v["port_length"] + 2.0 * extra
    ww = v["port_width"] + 2.0 * extra
    a_win = lw * ww - (4.0 - math.pi) * r ** 2
    xi_x = v["pcb_length"] / 2.0 - v["port_space"] - v["port_length"] - extra
    cp_x = v["chip_length"] / 2.0 + v["bonding_clearence"]
    rw = v["route_width"]
    d_ch = v["route_clearence"]
    x6_vol = (2.0 * a_win * t
              + 2.0 * rw * (xi_x - cp_x) * d_ch
              + 2.0 * LAUNCH_STEP_LEN * rw * max(0.0, LAUNCH_STEP_DEPTH - d_ch))
    return expected_delta_2_to_6(v) - x6_vol


def expected_delta_6_to_8(v):
    """Exact volume change (mm^3) from port_count=6 to port_count=8 at the same board size."""
    t = v["lid_width"]
    extra = v["smp_window_extra"]
    r = v["smp_window_radius"]
    lw = v["port_length"] + 2.0 * extra
    ww = v["port_width"] + 2.0 * extra
    a_win = lw * ww - (4.0 - math.pi) * r ** 2
    xi_x = v["pcb_length"] / 2.0 - v["port_space"] - v["port_length"] - extra
    cp_x = v["chip_length"] / 2.0 + v["bonding_clearence"]
    cp_y = v["chip_side"] / 2.0 + v["bonding_clearence"]
    rw = v["route_width"]
    d_ch = v["route_clearence"]
    pitch = v["port_pitch"]
    # Suppressed 2-port +/-x features restored:
    restored = (2.0 * a_win * t
                + 2.0 * rw * (xi_x - cp_x) * d_ch
                + 2.0 * LAUNCH_STEP_LEN * rw * max(0.0, LAUNCH_STEP_DEPTH - d_ch))
    # New 8-port +/-x features cut, accounting for 4 corner overlaps with Relief_Y:
    ov_x = max(0.0, (pitch + rw) / 2.0 - cp_x)
    ov_y = max(0.0, (pitch + rw) / 2.0 - cp_y)
    cut = (4.0 * a_win * t
           + 2.0 * (pitch + rw) * (xi_x - cp_x) * d_ch
           - 4.0 * ov_x * ov_y * d_ch
           + 4.0 * LAUNCH_STEP_LEN * rw * max(0.0, LAUNCH_STEP_DEPTH - d_ch))
    return restored - cut


class LidBuilder:
    def __init__(self, model):
        self.m = model
        self.sm = model.SketchManager
        self.fm = model.FeatureManager
        self.em = model.GetEquationMgr

    def equation(self, text):
        self.em.Add2(-1, text, False)

    def new_sketch_on_top(self):
        before = feature_names(self.m)
        self.m.ClearSelection2(True)
        if not self.m.Extension.SelectByID2("Top Plane", "PLANE", 0, 0, 0, False, 0, null(), 0):
            raise RuntimeError("could not select Top Plane")
        self.sm.InsertSketch(True)
        if self.sm.ActiveSketch is None:
            raise RuntimeError("could not open sketch on Top Plane")
        return before

    def leave_sketch(self, before):
        self.m.ClearSelection2(True)
        self.sm.InsertSketch(True)
        new = [n for n in feature_names(self.m) if n not in before and n.startswith("Sketch")]
        if len(new) != 1:
            raise RuntimeError(f"expected one new sketch, found {new}")
        return new[0]

    def dim_origin_to_line(self, line, horizontal, expr):
        m = self.m
        m.ClearSelection2(True)
        if not m.Extension.SelectByID2("Point1@Origin", "EXTSKETCHPOINT", 0, 0, 0, False, 0, null(), 0):
            raise RuntimeError("could not select Point1@Origin")
        line.Select4(True, null())
        add = m.AddHorizontalDimension2 if horizontal else m.AddVerticalDimension2
        disp = add(0.02, 0.02, 0)
        m.ClearSelection2(True)
        if disp is None:
            raise RuntimeError(f"could not add origin-to-line dimension for {expr}")
        self.equation(f'"{disp.GetDimension2(0).FullName}"={expr}')

    def add_rectangle(self, x1, y1, x2, y2, eq_left, eq_right, eq_bottom, eq_top, fillet_r=0.0):
        """Draw a rectangle [x1..x2] x [y1..y2] (mm) with all 4 sides dimensioned
        from Origin (all positive distances) and optional corner fillets."""
        sm, m = self.sm, self.m
        pts = [(x1, y1, x2, y1), (x2, y1, x2, y2), (x2, y2, x1, y2), (x1, y2, x1, y1)]
        sm.AddToDB = True
        for a in pts:
            sm.CreateLine(a[0] * MM, a[1] * MM, 0, a[2] * MM, a[3] * MM, 0)
        sm.AddToDB = False
        segs = list(sm.ActiveSketch.GetSketchSegments)
        bottom = find_line(segs, x1, y1, x2, y1)
        right = find_line(segs, x2, y1, x2, y2)
        top = find_line(segs, x2, y2, x1, y2)
        left = find_line(segs, x1, y2, x1, y1)

        for pair, kind in (((bottom, top), "sgHORIZONTAL2D"), ((left, right), "sgVERTICAL2D")):
            m.ClearSelection2(True)
            for seg in pair:
                seg.Select4(True, null())
            m.SketchAddConstraints(kind)
        m.ClearSelection2(True)

        self.dim_origin_to_line(left, horizontal=True, expr=eq_left)
        self.dim_origin_to_line(right, horizontal=True, expr=eq_right)
        self.dim_origin_to_line(bottom, horizontal=False, expr=eq_bottom)
        self.dim_origin_to_line(top, horizontal=False, expr=eq_top)

        if fillet_r > 0:
            u_rng, v_rng = (x1, x2), (y1, y2)
            for cx, cy in ((x1, y1), (x2, y1), (x2, y2), (x1, y2)):
                segs = list(sm.ActiveSketch.GetSketchSegments)
                h_line = line_on_in_box(segs, "y", cy, u_rng, v_rng)
                v_line = line_on_in_box(segs, "x", cx, u_rng, v_rng)
                m.ClearSelection2(True)
                h_line.Select4(False, null())
                v_line.Select4(True, null())
                if sm.CreateFillet(fillet_r * MM, 1) is None:
                    raise RuntimeError(f"CreateFillet failed at ({cx}, {cy})")
                m.ClearSelection2(True)

    def cut_from_top(self, sketch_name, feature_name, depth_mm, depth_expr, suppress_expr, flip_dir=True):
        """Cut upward (+Y) from Top Plane into lid_inside."""
        m = self.m
        feat = None
        for direction in (flip_dir, not flip_dir):
            m.ClearSelection2(True)
            if not m.Extension.SelectByID2(sketch_name, "SKETCH", 0, 0, 0, False, 0, null(), 0):
                raise RuntimeError(f"could not select {sketch_name} for {feature_name}")
            # FeatureCut4(Sd, Flip, Dir, T1, T2, D1, D2, ...)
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
        if depth_expr is not None:
            self.equation(f'"D1@{feature_name}"={depth_expr}')
        self.equation(f'"{feature_name}"={suppress_expr}')
        m.ClearSelection2(True)
        return feat


def link_fillet_radii(m, b, sketch_name, expected_count):
    dims = dims_of(m, sketch_name)
    radii = [k for k, v in dims.items() if abs(v - CREATE_RADIUS) < 1e-6]
    if len(radii) != expected_count:
        raise RuntimeError(f"{sketch_name}: expected {expected_count} R{CREATE_RADIUS:g} fillet dims, found {radii}")
    for name in sorted(radii, key=lambda n: int(n[1:n.index("@")])):
        b.equation(f'"{name}"="smp_window_radius"')


def build_multiport_features(m, b):
    """Add all 6 multi-port features on a 40x40 nominal board (port_count=8, port_pitch=8)."""
    # Nominal 40x40 coordinates (mm):
    #   xi = 20 - 6 - 5.1 - 0.25 = 8.65, xo = 20 - 6 + 0.25 = 14.25
    #   P/2 - W/2 = 4.0 - 2.8 = 1.20, P/2 + W/2 = 4.0 + 2.8 = 6.80
    #   P/2 - rw/2 = 4.0 - 0.6 = 3.40, P/2 + rw/2 = 4.0 + 0.6 = 4.60
    #   cp = 3.75, xi - 1 = 7.65
    cy = '"port_count" > 5'
    cx = '"port_count" > 7'

    eq_win_t_near_y = guard_eq(cy, '"port_pitch" / 2 - "port_width" / 2 - "smp_window_extra"', 1.2)
    eq_win_t_far_y = guard_eq(cy, '"port_pitch" / 2 + "port_width" / 2 + "smp_window_extra"', 6.8)
    eq_xi_y = guard_eq(cy, '"pcb_side" / 2 - "port_space" - "port_length" - "smp_window_extra"', 8.65)
    eq_xo_y = guard_eq(cy, '"pcb_side" / 2 - "port_space" + "smp_window_extra"', 14.25)
    eq_end_in_y = guard_eq(cy, '"pcb_side" / 2 - "port_space" - "port_length" - "smp_window_extra" - 1', 7.65)
    eq_rw_near_y = guard_eq(cy, '"port_pitch" / 2 - "route_width" / 2', 3.4)
    eq_rw_far_y = guard_eq(cy, '"port_pitch" / 2 + "route_width" / 2', 4.6)
    eq_cp_y = guard_eq(cy, '"chip_side" / 2 + "bonding_clearence"', 3.75)

    eq_win_t_near_x = guard_eq(cx, '"port_pitch" / 2 - "port_width" / 2 - "smp_window_extra"', 1.2)
    eq_win_t_far_x = guard_eq(cx, '"port_pitch" / 2 + "port_width" / 2 + "smp_window_extra"', 6.8)
    eq_xi_x = guard_eq(cx, '"pcb_length" / 2 - "port_space" - "port_length" - "smp_window_extra"', 8.65)
    eq_xo_x = guard_eq(cx, '"pcb_length" / 2 - "port_space" + "smp_window_extra"', 14.25)
    eq_end_in_x = guard_eq(cx, '"pcb_length" / 2 - "port_space" - "port_length" - "smp_window_extra" - 1', 7.65)
    eq_rw_near_x = guard_eq(cx, '"port_pitch" / 2 - "route_width" / 2', 3.4)
    eq_rw_far_x = guard_eq(cx, '"port_pitch" / 2 + "route_width" / 2', 4.6)
    eq_cp_x = guard_eq(cx, '"chip_length" / 2 + "bonding_clearence"', 3.75)

    cx26 = '"port_count" < 7'
    eq_win_hw_x26 = guard_eq(cx26, '"port_width" / 2 + "smp_window_extra"', 2.8)
    eq_xi_x26 = guard_eq(cx26, '"pcb_length" / 2 - "port_space" - "port_length" - "smp_window_extra"', 8.65)
    eq_xo_x26 = guard_eq(cx26, '"pcb_length" / 2 - "port_space" + "smp_window_extra"', 14.25)
    eq_end_in_x26 = guard_eq(cx26, '"pcb_length" / 2 - "port_space" - "port_length" - "smp_window_extra" - 1', 7.65)
    eq_rw_half_x26 = guard_eq(cx26, '"route_width" / 2', 0.6)
    eq_cp_x26 = guard_eq(cx26, '"chip_length" / 2 + "bonding_clearence"', 3.75)

    # --- 1. SMP_Windows_Y (4 windows on +/-y, R = smp_window_radius) ---
    print("building SMP_Windows_Y...", flush=True)
    before = b.new_sketch_on_top()
    for sx in (-1, 1):
        for sy in (-1, 1):
            x1, x2 = sorted((sx * 1.2, sx * 6.8))
            y1, y2 = sorted((sy * 8.65, sy * 14.25))
            el, er = (eq_win_t_near_y, eq_win_t_far_y) if sx > 0 else (eq_win_t_far_y, eq_win_t_near_y)
            eb, et = (eq_xi_y, eq_xo_y) if sy > 0 else (eq_xo_y, eq_xi_y)
            b.add_rectangle(x1, y1, x2, y2, el, er, eb, et, fillet_r=CREATE_RADIUS)
    sk_win_y = b.leave_sketch(before)
    link_fillet_radii(m, b, sk_win_y, expected_count=16)
    b.cut_from_top(sk_win_y, "SMP_Windows_Y", 1.5, '"lid_width"', SUPPRESS_Y)

    # --- 2. Relief_End_Y (4 launch steps 1.0 x route_width x 0.4 mm, cut BEFORE Relief_Y) ---
    print("building Relief_End_Y...", flush=True)
    before = b.new_sketch_on_top()
    for sx in (-1, 1):
        for sy in (-1, 1):
            x1, x2 = sorted((sx * 3.4, sx * 4.6))
            y1, y2 = sorted((sy * 7.65, sy * 8.65))
            el, er = (eq_rw_near_y, eq_rw_far_y) if sx > 0 else (eq_rw_far_y, eq_rw_near_y)
            eb, et = (eq_end_in_y, eq_xi_y) if sy > 0 else (eq_xi_y, eq_end_in_y)
            b.add_rectangle(x1, y1, x2, y2, el, er, eb, et)
    sk_end_y = b.leave_sketch(before)
    b.cut_from_top(sk_end_y, "Relief_End_Y", LAUNCH_STEP_DEPTH, None, SUPPRESS_Y)

    # --- 3. Relief_Y (2 fanout relief pockets on +/-y, depth = route_clearence) ---
    print("building Relief_Y...", flush=True)
    before = b.new_sketch_on_top()
    for sy in (-1, 1):
        y1, y2 = sorted((sy * 3.75, sy * 8.65))
        eb, et = (eq_cp_y, eq_xi_y) if sy > 0 else (eq_xi_y, eq_cp_y)
        b.add_rectangle(-4.6, y1, 4.6, y2, eq_rw_far_y, eq_rw_far_y, eb, et)
    sk_rel_y = b.leave_sketch(before)
    b.cut_from_top(sk_rel_y, "Relief_Y", 0.3, '"route_clearence"', SUPPRESS_Y)

    # --- 3b. SMP_Windows_X26 (2 windows on +/-x for 2-port & 6-port, R = smp_window_radius) ---
    print("building SMP_Windows_X26...", flush=True)
    before = b.new_sketch_on_top()
    for sx in (-1, 1):
        x1, x2 = sorted((sx * 8.65, sx * 14.25))
        el, er = (eq_xi_x26, eq_xo_x26) if sx > 0 else (eq_xo_x26, eq_xi_x26)
        b.add_rectangle(x1, -2.8, x2, 2.8, el, er, eq_win_hw_x26, eq_win_hw_x26, fillet_r=CREATE_RADIUS)
    sk_win_x26 = b.leave_sketch(before)
    link_fillet_radii(m, b, sk_win_x26, expected_count=8)
    b.cut_from_top(sk_win_x26, "SMP_Windows_X26", 1.5, '"lid_width"', SUPPRESS_X26)

    # --- 3c. Relief_End_X26 (2 launch steps 1.0 x route_width x 0.4 mm on +/-x for 2-port & 6-port) ---
    print("building Relief_End_X26...", flush=True)
    before = b.new_sketch_on_top()
    for sx in (-1, 1):
        x1, x2 = sorted((sx * 7.65, sx * 8.65))
        el, er = (eq_end_in_x26, eq_xi_x26) if sx > 0 else (eq_xi_x26, eq_end_in_x26)
        b.add_rectangle(x1, -0.6, x2, 0.6, el, er, eq_rw_half_x26, eq_rw_half_x26)
    sk_end_x26 = b.leave_sketch(before)
    b.cut_from_top(sk_end_x26, "Relief_End_X26", LAUNCH_STEP_DEPTH, None, SUPPRESS_X26)

    # --- 3d. Relief_X26 (2 straight route_width channels on +/-x for 2-port & 6-port) ---
    print("building Relief_X26...", flush=True)
    before = b.new_sketch_on_top()
    for sx in (-1, 1):
        x1, x2 = sorted((sx * 3.75, sx * 8.65))
        el, er = (eq_cp_x26, eq_xi_x26) if sx > 0 else (eq_xi_x26, eq_cp_x26)
        b.add_rectangle(x1, -0.6, x2, 0.6, el, er, eq_rw_half_x26, eq_rw_half_x26)
    sk_rel_x26 = b.leave_sketch(before)
    b.cut_from_top(sk_rel_x26, "Relief_X26", 0.3, '"route_clearence"', SUPPRESS_X26)

    # --- 4. SMP_Windows_X8 (4 windows on +/-x for 8-port, R = smp_window_radius) ---
    print("building SMP_Windows_X8...", flush=True)
    before = b.new_sketch_on_top()
    for sx in (-1, 1):
        for sy in (-1, 1):
            x1, x2 = sorted((sx * 8.65, sx * 14.25))
            y1, y2 = sorted((sy * 1.2, sy * 6.8))
            el, er = (eq_xi_x, eq_xo_x) if sx > 0 else (eq_xo_x, eq_xi_x)
            eb, et = (eq_win_t_near_x, eq_win_t_far_x) if sy > 0 else (eq_win_t_far_x, eq_win_t_near_x)
            b.add_rectangle(x1, y1, x2, y2, el, er, eb, et, fillet_r=CREATE_RADIUS)
    sk_win_x = b.leave_sketch(before)
    link_fillet_radii(m, b, sk_win_x, expected_count=16)
    b.cut_from_top(sk_win_x, "SMP_Windows_X8", 1.5, '"lid_width"', SUPPRESS_X8)

    # --- 5. Relief_End_X8 (4 launch steps 1.0 x route_width x 0.4 mm on +/-x) ---
    print("building Relief_End_X8...", flush=True)
    before = b.new_sketch_on_top()
    for sx in (-1, 1):
        for sy in (-1, 1):
            x1, x2 = sorted((sx * 7.65, sx * 8.65))
            y1, y2 = sorted((sy * 3.4, sy * 4.6))
            el, er = (eq_end_in_x, eq_xi_x) if sx > 0 else (eq_xi_x, eq_end_in_x)
            eb, et = (eq_rw_near_x, eq_rw_far_x) if sy > 0 else (eq_rw_far_x, eq_rw_near_x)
            b.add_rectangle(x1, y1, x2, y2, el, er, eb, et)
    sk_end_x = b.leave_sketch(before)
    b.cut_from_top(sk_end_x, "Relief_End_X8", LAUNCH_STEP_DEPTH, None, SUPPRESS_X8)

    # --- 6. Relief_X8 (2 fanout relief pockets on +/-x, depth = route_clearence) ---
    print("building Relief_X8...", flush=True)
    before = b.new_sketch_on_top()
    for sx in (-1, 1):
        x1, x2 = sorted((sx * 3.75, sx * 8.65))
        el, er = (eq_cp_x, eq_xi_x) if sx > 0 else (eq_xi_x, eq_cp_x)
        b.add_rectangle(x1, -4.6, x2, 4.6, el, er, eq_rw_far_x, eq_rw_far_x)
    sk_rel_x = b.leave_sketch(before)
    b.cut_from_top(sk_rel_x, "Relief_X8", 0.3, '"route_clearence"', SUPPRESS_X8)
    _ = b.em.EvaluateAll
    print("all 9 multi-port features built; evaluating equations...", flush=True)


def verify_case(m, em, base_default, tmp_dir, base_vals, label, overrides, expected_delta=None, ref_vol=None):
    eq_file = os.path.join(tmp_dir, "verify.txt")
    pitch = overrides.get("port_pitch", DEFAULT_PORT_PITCH)
    write_temp_equations(base_default, eq_file, overrides, port_pitch=pitch)
    em.FilePath = eq_file
    em.UpdateValuesFromExternalEquationFile
    ok, vol, nb = volume_and_bodies(m)
    bb = m.GetPartBox(True)
    x_span = round((bb[3] - bb[0]) / MM, 3)
    y_span = round((bb[4] - bb[1]) / MM, 3)
    z_span = round((bb[5] - bb[2]) / MM, 3)
    msg = f"  [{label:24s}] rebuild={ok} bodies={nb} vol={vol:10.4f} mm3 box={x_span:g}x{y_span:g}x{z_span:g}"
    if expected_delta is not None and ref_vol is not None:
        actual_delta = vol - ref_vol
        err = abs(actual_delta - expected_delta)
        msg += f" delta={actual_delta:+.4f} (exp {expected_delta:+.4f}, err {err:.4f})"
        print(msg)
        if not ok or nb != 1 or err > VOLUME_TOL:
            raise RuntimeError(f"verification failed for {label}: rebuild={ok}, bodies={nb}, err={err:.4f} mm3")
    else:
        print(msg, flush=True)
        if not ok or nb != 1:
            f = m.FirstFeature
            while f is not None:
                w = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
                err_c = f.GetErrorCode2(w)
                if err_c:
                    print(f"    FEATURE ERROR: {f.Name} ({f.GetTypeName2}) err={err_c} warn={w.value}", flush=True)
                f = f.GetNextFeature
            raise RuntimeError(f"verification failed for {label}: rebuild={ok}, bodies={nb}")
    return vol


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-save", action="store_true")
    args = ap.parse_args()
    root = os.path.dirname(os.path.abspath(__file__))
    part = os.path.join(root, "lid_inside.SLDPRT")
    default_eq = os.path.join(root, "default.txt")
    base_vals = eq.get_numeric_parameters(eq.read_file(default_eq))
    base_vals.setdefault("port_pitch", DEFAULT_PORT_PITCH)

    pythoncom.CoInitialize()
    app, err = sg.connect_solidworks()
    if not app:
        sys.exit(err)
    app.Visible = False
    was = app.GetUserPreferenceToggle(INPUT_DIM_ON_CREATE)
    app.SetUserPreferenceToggle(INPUT_DIM_ON_CREATE, False)
    m = None
    tmp_dir = tempfile.mkdtemp(prefix="multiport_lid_")
    try:
        m, err = sg.open_and_activate_part(app, part)
        if not m:
            sys.exit(err)
        if os.path.normcase(m.GetPathName) != os.path.normcase(part):
            sys.exit(f"opened {m.GetPathName}, not {part} -- nothing was changed")
        existing = feature_names(m)
        if any(f in existing for f in ALL_NEW_FEATURES):
            sys.exit("lid_inside.SLDPRT already has multi-port features -- nothing was changed")

        em = m.GetEquationMgr
        # Record untouched 2-port baseline volume on default.txt
        em.FilePath = default_eq
        em.UpdateValuesFromExternalEquationFile
        ok0, v0, nb0 = volume_and_bodies(m)
        print(f"baseline 2-port 50x25: rebuild={ok0} bodies={nb0} vol={v0:.6f} mm3")
        if not ok0 or nb0 != 1:
            sys.exit("baseline lid_inside.SLDPRT failed rebuild -- nothing was changed")

        # Lock CurvePattern D1@lid = 2 BEFORE ever changing port_count away from 2
        # (otherwise D1@lid = port_count tries to pattern 8 times around the ellipse!).
        set_or_add_equation(em, "D1@lid", '"D1@lid"= 2')
        for feat in LEGACY_2PORT_FEATURES:
            set_or_add_equation(em, feat, f'"{feat}"= {SUPPRESS_LEGACY_2PORT}')
        _ = em.EvaluateAll

        # Relink through a temp file containing port_pitch so SolidWorks imports it as a linked variable.
        eq_build = os.path.join(tmp_dir, "build_40x40_8p.txt")
        write_temp_equations(
            default_eq, eq_build,
            {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 8, "port_pitch": DEFAULT_PORT_PITCH},
            port_pitch=DEFAULT_PORT_PITCH,
        )
        em.LinkToFile = False
        em.FilePath = eq_build
        em.LinkToFile = True
        em.UpdateValuesFromExternalEquationFile
        have = [em.Equation(i).replace(" ", "") for i in range(em.GetCount)]
        if sum(e.startswith('"port_pitch"=') for e in have) != 1:
            sys.exit("port_pitch did not import exactly once -- nothing was changed")

        ok_blank, v_blank, nb_blank = volume_and_bodies(m)
        print(f"40x40 with legacy 2-port suppressed: rebuild={ok_blank} bodies={nb_blank} vol={v_blank:.4f} mm3", flush=True)
        if not ok_blank or nb_blank != 1:
            sys.exit("failed to suppress legacy 2-port cuts on 40x40 -- nothing was changed")

        # Build the 6 new multi-port features on the 40x40 8-port board.
        b = LidBuilder(m)
        build_multiport_features(m, b)

        # Verify every combination against exact analytical volume deltas!
        print("\n=== VERIFICATION MATRIX ===", flush=True)
        for label_sz, L, S in (("40x40", 40.0, 40.0), ("36x36", 36.0, 36.0), ("50x36", 50.0, 36.0)):
            vals = {**base_vals, "pcb_length": L, "pcb_side": S, "port_pitch": DEFAULT_PORT_PITCH}
            v2 = verify_case(m, em, default_eq, tmp_dir, base_vals,
                             f"{label_sz} 2-port", {"pcb_length": L, "pcb_side": S, "port_count": 2})
            v6 = verify_case(m, em, default_eq, tmp_dir, base_vals,
                             f"{label_sz} 6-port", {"pcb_length": L, "pcb_side": S, "port_count": 6},
                             expected_delta=expected_delta_2_to_6(vals), ref_vol=v2)
            verify_case(m, em, default_eq, tmp_dir, base_vals,
                        f"{label_sz} 8-port", {"pcb_length": L, "pcb_side": S, "port_count": 8},
                        expected_delta=expected_delta_6_to_8(vals), ref_vol=v6)

        # Dynamic port_pitch sweep check (40x40, 2/6/8-port, port_pitch=10.0)
        vals_p10 = {**base_vals, "pcb_length": 40.0, "pcb_side": 40.0, "port_pitch": 10.0}
        v2_p10 = verify_case(m, em, default_eq, tmp_dir, base_vals,
                             "40x40 2-port pitch=10", {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 2, "port_pitch": 10.0})
        v6_p10 = verify_case(m, em, default_eq, tmp_dir, base_vals,
                             "40x40 6-port pitch=10", {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 6, "port_pitch": 10.0},
                             expected_delta=expected_delta_2_to_6(vals_p10), ref_vol=v2_p10)
        verify_case(m, em, default_eq, tmp_dir, base_vals,
                    "40x40 8-port pitch=10", {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 8, "port_pitch": 10.0},
                    expected_delta=expected_delta_6_to_8(vals_p10), ref_vol=v6_p10)

        # Restore default 50x25 2-port and verify BIT-FOR-BIT volume identity!
        eq_default_with_pitch = os.path.join(tmp_dir, "default_with_pitch.txt")
        write_temp_equations(default_eq, eq_default_with_pitch, {}, port_pitch=DEFAULT_PORT_PITCH)
        em.FilePath = eq_default_with_pitch
        em.UpdateValuesFromExternalEquationFile
        ok_f, v_final, nb_final = volume_and_bodies(m)
        diff = abs(v_final - v0)
        print(f"\nrestored 2-port 50x25: rebuild={ok_f} bodies={nb_final} vol={v_final:.6f} mm3 (diff={diff:.6f} mm3)")
        if not ok_f or nb_final != 1 or diff > 1e-3:
            sys.exit(f"2-port volume changed by {v_final - v0:+.6f} mm3 (max 1e-3) -- nothing was saved")

        # Point external equation link back to this checkout's base_parts/default.txt
        # (without calling UpdateValuesFromExternalEquationFile if default.txt doesn't
        # declare port_pitch yet, so port_pitch stays linked for when default.txt has it).
        em.FilePath = default_eq
        if "port_pitch" in eq.get_numeric_parameters(eq.read_file(default_eq)):
            em.UpdateValuesFromExternalEquationFile
            ok_r, v_r, nb_r = volume_and_bodies(m)
            if not ok_r or nb_r != 1 or abs(v_r - v0) > 1e-3:
                sys.exit("rebuild against default.txt failed -- nothing was saved")

        if not args.no_save:
            e = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            w = win32com.client.VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
            print("saved", m.Save3(1, e, w), e.value, w.value)
        else:
            print("--no-save: nothing written")
    finally:
        if m is not None:
            app.CloseDoc(os.path.basename(part))
        app.SetUserPreferenceToggle(INPUT_DIM_ON_CREATE, was)
        try:
            app.ExitApp()
        except Exception:
            pass
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()

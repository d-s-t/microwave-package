"""
Replaces the wide open multi-port fanout pockets (`Relief_Y` and `Relief_X8`) in
`base_parts/lid_inside.SLDPRT` with individual `route_width`-wide mitered
45-degree dogleg channels (`Relief_Channels_Y` and `Relief_Channels_X8`) matching
the PCB fanout traces in `microwave_package/design/smp.py`.

Run once on a machine with SolidWorks installed and no conflicting documents
open:

    python base_parts/add_channeled_lid.py [--no-save]

Geometry contract:
  - `port_count == 2` (`no_chip = 0` and `no_chip = 1`): bit-for-bit identical
    to the existing lid (`err < 1e-3 mm^3`).
  - `no_chip > 0.5`: bare-board features (`Relief_X26_Bare`, `Relief_Y_Bare`,
    `Relief_X8_Bare`) stay active and untouched; `Relief_Channels_Y` and
    `Relief_Channels_X8` are suppressed.
  - `port_count == 6` (`no_chip <= 0.5`): `Relief_Y` stays permanently
    suppressed (`= 1`) and `Relief_Channels_Y` cuts 4 individual mitered
    dogleg channels on +/-y at depth `route_clearence`.
  - `port_count == 8` (`no_chip <= 0.5`): `Relief_Y` and `Relief_X8` stay
    permanently suppressed (`= 1`), and both `Relief_Channels_Y` and
    `Relief_Channels_X8` cut 4+4 individual mitered dogleg channels at depth
    `route_clearence`.

Every check (2-port `no_chip=0/1` volume identity, `40x40` 6-port/8-port exact
target volumes and open-to-channeled deltas, ray-probed channel floors and
solid aluminum islands, dynamic `36x36`, `50x36`, `port_pitch=10`,
`route_width=1.4`, `route_clearence=0.25`, and `no_chip=1` bare-board 6p/8p
rebuilds) runs in memory before saving. A failed check leaves `lid_inside.SLDPRT`
untouched. This script never calls `app.ExitApp()` and refuses to proceed if
SolidWorks already has open documents.
"""
import argparse
import itertools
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
SMP_LENGTH = 6.2           # mm: smp.INNER_V - smp.OUTER_V
LAUNCH_CLEARANCE = 0.2     # mm: default launch_clearance
LAUNCH_STEP_LEN = 1.0      # mm: deeper launch step inboard of SMP window inner wall
LAUNCH_STEP_DEPTH = 0.4    # mm: matches Relief_End_*
DEFAULT_PORT_PITCH = 8.0   # mm
MIN_END_SEG = 0.05         # mm: minimum end-cap vertical/horizontal leg beside bend
CHAMFER_RATIO = math.sqrt(2.0) - 1.0
TOL = 1e-3                 # mm
VOLUME_TOL = 2e-2          # mm^3
IDENTITY_TOL = 1e-3        # mm^3
DEPTH_TOL = 2e-3           # mm

EXPECTED_OPEN_VOL_40X40_6P = 2027.5888
EXPECTED_OPEN_VOL_40X40_8P = 1913.1910
EXPECTED_CHAN_VOL_40X40_6P = 2046.1343
EXPECTED_CHAN_VOL_40X40_8P = 1949.4151

CHANNEL_FEATURES = ("Relief_Channels_Y", "Relief_Channels_X8")
LEGACY_OPEN_FEATURES = ("Relief_Y", "Relief_X8")
REQUIRED_EXISTING = (
    "SMP_Windows_Y", "Relief_End_Y", "Relief_Y",
    "SMP_Windows_X26", "Relief_End_X26", "Relief_X26",
    "SMP_Windows_X8", "Relief_End_X8", "Relief_X8",
    "Relief_X26_Bare", "Relief_Y_Bare", "Relief_X8_Bare",
)

SUPPRESS_CHANNELS_Y = 'IIF ( "port_count" > 5 , IIF ( "no_chip" > 0.5 , 1 , 0 ) , 1 )'
SUPPRESS_CHANNELS_X8 = 'IIF ( "port_count" > 7 , IIF ( "no_chip" > 0.5 , 1 , 0 ) , 1 )'
SUPPRESS_LEGACY_OPEN = "1"

FULLWIDTH_AT = "\uff20"


def guard2(cond1, cond2, expr, safe_val):
    """Nested SolidWorks IIF guard: evaluates `expr` only when both `cond1` and
    `cond2` hold; otherwise evaluates to `safe_val`."""
    return f"IIF ( {cond1} , IIF ( {cond2} , {expr} , {safe_val:g} ) , {safe_val:g} )"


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


def channel_params(v, axis="y"):
    """Compute exact 8-vertex dogleg parameters (mm) in local `(t, n)` coords
    for `axis='y'` (`+/-y` edges) or `axis='x'` (`+/-x` edges)."""
    if axis == "y":
        half_n = float(v["pcb_side"]) / 2.0
        chip_half_n = float(v["chip_side"]) / 2.0
        chip_tang = float(v["chip_length"])
    elif axis == "x":
        half_n = float(v["pcb_length"]) / 2.0
        chip_half_n = float(v["chip_length"]) / 2.0
        chip_tang = float(v["chip_side"])
    else:
        raise ValueError(f"unsupported axis {axis!r}")

    pitch = float(v.get("port_pitch", DEFAULT_PORT_PITCH))
    t_launch = pitch / 2.0
    t_chip = chip_tang / 4.0
    hw = float(v["route_width"]) / 2.0
    extra = float(v.get("smp_window_extra", 0.25))
    lc = float(v.get("launch_clearance", LAUNCH_CLEARANCE))

    cp = chip_half_n + float(v["bonding_clearence"])
    xi = half_n - float(v["port_space"]) - float(v["port_length"]) - extra
    n_hi = half_n - float(v["port_space"]) - SMP_LENGTH - lc
    avail = n_hi - cp
    dt = t_launch - t_chip
    dn = min(dt, avail - 2.0 * hw)
    n_mid = 0.5 * (n_hi + cp)
    n_b1 = n_mid + 0.5 * dn
    n_b2 = n_mid - 0.5 * dn
    miter = hw * (math.hypot(dt, dn) - dn) / dt if abs(dt) > 1e-9 else 0.0
    return {
        "t_launch": t_launch,
        "t_chip": t_chip,
        "hw": hw,
        "cp": cp,
        "xi": xi,
        "n_hi": n_hi,
        "avail": avail,
        "dt": dt,
        "n_b1": n_b1,
        "n_b2": n_b2,
        "miter": miter,
    }


def channel_polygon_quadrant(v, axis="y"):
    """8-vertex dogleg polygon in quadrant `(+1, +1)` in local `(t, n)` coords."""
    p = channel_params(v, axis=axis)
    tl, tc, hw = p["t_launch"], p["t_chip"], p["hw"]
    xi, cp, nb1, nb2, m = p["xi"], p["cp"], p["n_b1"], p["n_b2"], p["miter"]
    return [
        (tl + hw, xi),
        (tl + hw, nb1 - m),
        (tc + hw, nb2 - m),
        (tc + hw, cp),
        (tc - hw, cp),
        (tc - hw, nb2 + m),
        (tl - hw, nb1 + m),
        (tl - hw, xi),
    ]


def channel_polygon_xy(v, axis="y", sx=1, sy=1):
    """8-vertex dogleg polygon in board `(x, y)` coordinates for `(sx, sy)`."""
    quad = channel_polygon_quadrant(v, axis=axis)
    if axis == "y":
        return [(sx * t, sy * n) for t, n in quad]
    if axis == "x":
        return [(sx * n, sy * t) for t, n in quad]
    raise ValueError(f"unsupported axis {axis!r}")


def _polygon_area(pts):
    area = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * abs(area)


def channel_polygon_area(v, axis="y"):
    """Exact area (mm^2) of one quadrant's 8-vertex dogleg channel polygon."""
    return _polygon_area(channel_polygon_quadrant(v, axis=axis))


def expected_delta_open_to_channeled(v, port_count):
    """Exact volume change (mm^3) from the old wide open pockets (`Relief_Y` /
    `Relief_X8`) to individual mitered channels (`Relief_Channels_Y` /
    `Relief_Channels_X8`) at `no_chip = 0`."""
    extra = float(v.get("smp_window_extra", 0.25))
    rw = float(v["route_width"])
    d_ch = float(v["route_clearence"])
    pitch = float(v.get("port_pitch", DEFAULT_PORT_PITCH))
    w_fan = pitch + rw

    xi_y = float(v["pcb_side"]) / 2.0 - float(v["port_space"]) - float(v["port_length"]) - extra
    cp_y = float(v["chip_side"]) / 2.0 + float(v["bonding_clearence"])
    a_ch_y = channel_polygon_area(v, "y")

    if port_count == 6:
        old_area = 2.0 * w_fan * (xi_y - cp_y)
        new_area = 4.0 * a_ch_y
    elif port_count == 8:
        xi_x = float(v["pcb_length"]) / 2.0 - float(v["port_space"]) - float(v["port_length"]) - extra
        cp_x = float(v["chip_length"]) / 2.0 + float(v["bonding_clearence"])
        ov_x = max(0.0, w_fan / 2.0 - cp_x)
        ov_y = max(0.0, w_fan / 2.0 - cp_y)
        old_area = 2.0 * w_fan * (xi_y - cp_y) + 2.0 * w_fan * (xi_x - cp_x) - 4.0 * ov_x * ov_y
        new_area = 4.0 * a_ch_y + 4.0 * channel_polygon_area(v, "x")
    else:
        raise ValueError(f"unsupported port_count {port_count}")

    return (old_area - new_area) * d_ch


def expected_delta_2_to_6_channeled(v):
    """Exact volume change (mm^3) from port_count=2 to channeled port_count=6
    (`no_chip = 0`) at the same board size."""
    t = float(v["lid_width"])
    extra = float(v.get("smp_window_extra", 0.25))
    r = float(v["smp_window_radius"])
    lw = float(v["port_length"]) + 2.0 * extra
    ww = float(v["port_width"]) + 2.0 * extra
    a_win = lw * ww - (4.0 - math.pi) * r ** 2
    rw = float(v["route_width"])
    d_ch = float(v["route_clearence"])

    win_vol = 4.0 * a_win * t
    relief_vol = 4.0 * channel_polygon_area(v, "y") * d_ch
    end_vol = 4.0 * LAUNCH_STEP_LEN * rw * max(0.0, LAUNCH_STEP_DEPTH - d_ch)
    return -(win_vol + relief_vol + end_vol)


def expected_delta_6_to_8_channeled(v):
    """Exact volume change (mm^3) from channeled port_count=6 to channeled
    port_count=8 (`no_chip = 0`) at the same board size."""
    t = float(v["lid_width"])
    extra = float(v.get("smp_window_extra", 0.25))
    r = float(v["smp_window_radius"])
    lw = float(v["port_length"]) + 2.0 * extra
    ww = float(v["port_width"]) + 2.0 * extra
    a_win = lw * ww - (4.0 - math.pi) * r ** 2
    xi_x = float(v["pcb_length"]) / 2.0 - float(v["port_space"]) - float(v["port_length"]) - extra
    cp_x = float(v["chip_length"]) / 2.0 + float(v["bonding_clearence"])
    rw = float(v["route_width"])
    d_ch = float(v["route_clearence"])

    restored = (
        2.0 * a_win * t
        + 2.0 * rw * (xi_x - cp_x) * d_ch
        + 2.0 * LAUNCH_STEP_LEN * rw * max(0.0, LAUNCH_STEP_DEPTH - d_ch)
    )
    cut = (
        4.0 * a_win * t
        + 4.0 * channel_polygon_area(v, "x") * d_ch
        + 4.0 * LAUNCH_STEP_LEN * rw * max(0.0, LAUNCH_STEP_DEPTH - d_ch)
    )
    return restored - cut


def expected_delta_chip_to_bare_channeled(v, port_count):
    """Exact volume change (mm^3) going from channeled `no_chip = 0` to
    bare-board `no_chip = 1` for `port_count` in (6, 8)."""
    cp_x = float(v["chip_length"]) / 2.0 + float(v["bonding_clearence"])
    cp_y = float(v["chip_side"]) / 2.0 + float(v["bonding_clearence"])
    r_cp = float(v.get("chip_pocket_radius", 1.0))
    pocket_area = (2.0 * cp_x) * (2.0 * cp_y) - (4.0 - math.pi) * r_cp ** 2
    restored_pocket = pocket_area * 2.0 * float(v["bond_height"])

    extra = float(v.get("smp_window_extra", 0.25))
    xi_x = float(v["pcb_length"]) / 2.0 - float(v["port_space"]) - float(v["port_length"]) - extra
    xi_y = float(v["pcb_side"]) / 2.0 - float(v["port_space"]) - float(v["port_length"]) - extra
    rw = float(v["route_width"])
    d_ch = float(v["route_clearence"])
    pitch = float(v.get("port_pitch", DEFAULT_PORT_PITCH))
    w_fan = pitch + rw

    if port_count == 6:
        bare_area = 2.0 * xi_x * rw + 2.0 * xi_y * w_fan - w_fan * rw
        chan_area = 2.0 * (xi_x - cp_x) * rw + 4.0 * channel_polygon_area(v, "y")
    elif port_count == 8:
        bare_area = 2.0 * xi_x * w_fan + 2.0 * xi_y * w_fan - w_fan ** 2
        chan_area = 4.0 * channel_polygon_area(v, "y") + 4.0 * channel_polygon_area(v, "x")
    else:
        raise ValueError(f"unsupported port_count {port_count}")

    return restored_pocket - (bare_area - chan_area) * d_ch


def _default_40x40_values():
    default_eq = os.path.join(os.path.dirname(os.path.abspath(__file__)), "default.txt")
    vals = eq.get_numeric_parameters(eq.read_file(default_eq))
    vals.setdefault("port_pitch", DEFAULT_PORT_PITCH)
    vals["pcb_length"] = 40.0
    vals["pcb_side"] = 40.0
    return vals


def expected_volume_40x40_6p(open_6p_vol=EXPECTED_OPEN_VOL_40X40_6P, v=None):
    """Expected channeled 40x40 6-port volume (mm^3) from the open-pocket baseline."""
    vals = _default_40x40_values() if v is None else v
    return open_6p_vol + expected_delta_open_to_channeled(vals, 6)


def expected_volume_40x40_8p(open_8p_vol=EXPECTED_OPEN_VOL_40X40_8P, v=None):
    """Expected channeled 40x40 8-port volume (mm^3) from the open-pocket baseline."""
    vals = _default_40x40_values() if v is None else v
    return open_8p_vol + expected_delta_open_to_channeled(vals, 8)


# --- SolidWorks COM builders & verification ---------------------------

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
    for i in range(em.GetCount):
        if normalize_lhs(em.Equation(i)) == lhs_name:
            em.Delete(i)
            em.Add2(i, full_equation, solve)
            return
    em.Add2(-1, full_equation, solve)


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
    raise RuntimeError(f"sketch line ({x1:.4f}, {y1:.4f})->({x2:.4f}, {y2:.4f}) not found")


def _axis_equation_prefix(axis):
    return "ch_y" if axis == "y" else "ch_x"


def _add_channel_global_equations(em, axis):
    """Register 10 flat guarded SolidWorks global variables for one axis pair."""
    pfx = _axis_equation_prefix(axis)
    cond_port = '"port_count" > 5' if axis == "y" else '"port_count" > 7'
    cond_chip = '"no_chip" < 0.5'
    if axis == "y":
        pcb_n, chip_n, chip_t = '"pcb_side"', '"chip_side"', '"chip_length"'
    else:
        pcb_n, chip_n, chip_t = '"pcb_length"', '"chip_length"', '"chip_side"'

    eqs = [
        (f"{pfx}_xi", guard2(cond_port, cond_chip, f'{pcb_n} / 2 - "port_space" - "port_length" - "smp_window_extra"', 8.65)),
        (f"{pfx}_cp", guard2(cond_port, cond_chip, f'{chip_n} / 2 + "bonding_clearence"', 3.75)),
        (f"{pfx}_tl", guard2(cond_port, cond_chip, '"port_pitch" / 2', 4.0)),
        (f"{pfx}_tc", guard2(cond_port, cond_chip, f'{chip_t} / 4', 1.575)),
        (f"{pfx}_hw", guard2(cond_port, cond_chip, '"route_width" / 2', 0.6)),
        (f"{pfx}_nhi", guard2(cond_port, cond_chip, f'{pcb_n} / 2 - "port_space" - {SMP_LENGTH:g} - "launch_clearance"', 7.60)),
        (f"{pfx}_dn", f'IIF ( ( "{pfx}_tl" - "{pfx}_tc" ) < ( "{pfx}_nhi" - "{pfx}_cp" - 2 * "{pfx}_hw" ) , "{pfx}_tl" - "{pfx}_tc" , "{pfx}_nhi" - "{pfx}_cp" - 2 * "{pfx}_hw" )'),
        (f"{pfx}_nb1", f'( "{pfx}_nhi" + "{pfx}_cp" ) / 2 + "{pfx}_dn" / 2'),
        (f"{pfx}_nb2", f'( "{pfx}_nhi" + "{pfx}_cp" ) / 2 - "{pfx}_dn" / 2'),
        (f"{pfx}_miter", f'"{pfx}_hw" * ( sqr ( ( "{pfx}_tl" - "{pfx}_tc" ) ^ 2 + "{pfx}_dn" ^ 2 ) - "{pfx}_dn" ) / ( "{pfx}_tl" - "{pfx}_tc" )'),
    ]
    for name, rhs in eqs:
        _set_or_add_equation(em, name, f'"{name}"={rhs}', solve=False)


def _print_channel_globals(em, verbose=False):
    vals = []
    for i in range(em.GetCount):
        raw = em.Equation(i)
        lhs = normalize_lhs(raw)
        if lhs.startswith("ch_y_") or lhs.startswith("ch_x_"):
            vals.append(f"{lhs}={em.Value(i):.4f}")
            if verbose and lhs.endswith("_dn"):
                print(f"    [{i}] status={em.Status} eq={raw!r}", flush=True)
    print("  evaluated channel globals: " + ", ".join(vals), flush=True)


class _ChannelBuilder:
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

    def dim_origin_to_entity(self, entity, horizontal, expr, text_pos=(0.02, 0.02), fallback_xy=None):
        m = self.m
        m.ClearSelection2(True)
        if not m.Extension.SelectByID2("Point1@Origin", "EXTSKETCHPOINT", 0, 0, 0, False, 0, _null(), 0):
            raise RuntimeError("could not select Point1@Origin")
        ok = entity.Select4(True, _null())
        if not ok and fallback_xy is not None:
            ok = m.Extension.SelectByID2("", "SKETCHPOINT", fallback_xy[0] * MM, fallback_xy[1] * MM, 0, True, 0, _null(), 0)
        if not ok:
            raise RuntimeError(f"could not select target entity for {expr}")
        add = m.AddHorizontalDimension2 if horizontal else m.AddVerticalDimension2
        disp = add(text_pos[0], text_pos[1], 0)
        m.ClearSelection2(True)
        if disp is None:
            raise RuntimeError(f"could not add origin dimension for {expr}")
        self.equation(f'"{disp.GetDimension2(0).FullName}"={expr}')

    def dim_segment_length(self, seg, horizontal, expr, text_pos=(0.02, 0.02)):
        m = self.m
        m.ClearSelection2(True)
        if not seg.Select4(False, _null()):
            raise RuntimeError(f"could not select segment for {expr}")
        add = m.AddHorizontalDimension2 if horizontal else m.AddVerticalDimension2
        disp = add(text_pos[0], text_pos[1], 0)
        m.ClearSelection2(True)
        if disp is None:
            raise RuntimeError(f"could not add segment length dimension for {expr}")
        self.equation(f'"{disp.GetDimension2(0).FullName}"={expr}')

    def add_dogleg_quadrant(self, vals, axis, sx, sy):
        """Draw and fully constrain one 8-vertex dogleg channel polygon."""
        sm, m = self.sm, self.m
        pfx = _axis_equation_prefix(axis)
        pts = channel_polygon_xy(vals, axis=axis, sx=sx, sy=sy)

        sm.AddToDB = True
        for i in range(len(pts)):
            x1, y1 = pts[i]
            x2, y2 = pts[(i + 1) % len(pts)]
            sm.CreateLine(x1 * MM, y1 * MM, 0, x2 * MM, y2 * MM, 0)
        sm.AddToDB = False

        segs = list(sm.ActiveSketch.GetSketchSegments)
        seg_outer_hi = _find_line(segs, *pts[0], *pts[1])
        seg_outer_lo = _find_line(segs, *pts[2], *pts[3])
        seg_bot_cap = _find_line(segs, *pts[3], *pts[4])
        seg_inner_lo = _find_line(segs, *pts[4], *pts[5])
        seg_inner_hi = _find_line(segs, *pts[6], *pts[7])
        seg_top_cap = _find_line(segs, *pts[7], *pts[0])

        if axis == "y":
            cap_kind, leg_kind = "sgHORIZONTAL2D", "sgVERTICAL2D"
            t_horiz, n_horiz = True, False
        else:
            cap_kind, leg_kind = "sgVERTICAL2D", "sgHORIZONTAL2D"
            t_horiz, n_horiz = False, True

        m.ClearSelection2(True)
        for seg in (seg_top_cap, seg_bot_cap):
            seg.Select4(True, _null())
        m.SketchAddConstraints(cap_kind)
        m.ClearSelection2(True)
        for seg in (seg_outer_hi, seg_outer_lo, seg_inner_lo, seg_inner_hi):
            seg.Select4(True, _null())
        m.SketchAddConstraints(leg_kind)
        m.ClearSelection2(True)

        tpos = (sx * 0.015, sy * 0.015)
        # 4 tangential-leg lines
        self.dim_origin_to_entity(seg_outer_hi, t_horiz, f'"{pfx}_tl" + "{pfx}_hw"', tpos)
        self.dim_origin_to_entity(seg_outer_lo, t_horiz, f'"{pfx}_tc" + "{pfx}_hw"', tpos)
        self.dim_origin_to_entity(seg_inner_lo, t_horiz, f'"{pfx}_tc" - "{pfx}_hw"', tpos)
        self.dim_origin_to_entity(seg_inner_hi, t_horiz, f'"{pfx}_tl" - "{pfx}_hw"', tpos)

        # 2 normal end-cap lines
        self.dim_origin_to_entity(seg_top_cap, n_horiz, f'"{pfx}_xi"', tpos)
        self.dim_origin_to_entity(seg_bot_cap, n_horiz, f'"{pfx}_cp"', tpos)

        # 4 direct segment-length dimensions on the 4 leg lines
        self.dim_segment_length(seg_outer_hi, n_horiz, f'"{pfx}_xi" - "{pfx}_nb1" + "{pfx}_miter"', tpos)
        self.dim_segment_length(seg_inner_hi, n_horiz, f'"{pfx}_xi" - "{pfx}_nb1" - "{pfx}_miter"', tpos)
        self.dim_segment_length(seg_outer_lo, n_horiz, f'"{pfx}_nb2" - "{pfx}_miter" - "{pfx}_cp"', tpos)
        self.dim_segment_length(seg_inner_lo, n_horiz, f'"{pfx}_nb2" + "{pfx}_miter" - "{pfx}_cp"', tpos)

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


_APPLY_SEQ = itertools.count(1)


def _apply_overrides(m, em, base_default, tmp_dir, overrides):
    eq_file = os.path.join(tmp_dir, f"verify_{next(_APPLY_SEQ)}.txt")
    pitch = overrides.get("port_pitch", DEFAULT_PORT_PITCH)
    write_temp_equations(base_default, eq_file, overrides, port_pitch=pitch)
    em.FilePath = eq_file
    em.UpdateValuesFromExternalEquationFile
    _ = em.EvaluateAll
    _ = em.EvaluateAll
    return _volume_and_bodies(m)


def _verify_case(m, em, base_default, tmp_dir, label, overrides,
                 expected_vol=None, expected_delta=None, ref_vol=None,
                 vol_tol=VOLUME_TOL, ray_checks=None):
    ok, vol, nb = _apply_overrides(m, em, base_default, tmp_dir, overrides)
    errs = _feature_errors(m)
    bb = m.GetPartBox(True)
    x_span = round((bb[3] - bb[0]) / MM, 3)
    y_span = round((bb[4] - bb[1]) / MM, 3)
    z_span = round((bb[5] - bb[2]) / MM, 3)
    msg = (
        f"  [{label:34s}] rebuild={ok} bodies={nb} errs={len(errs)} "
        f"vol={vol:10.4f} mm3 box={x_span:g}x{y_span:g}x{z_span:g}"
    )
    if expected_vol is not None:
        v_err = abs(vol - expected_vol)
        msg += f" (exp {expected_vol:.4f}, err {v_err:.4f})"
    else:
        v_err = 0.0
    if expected_delta is not None and ref_vol is not None:
        actual_delta = vol - ref_vol
        d_err = abs(actual_delta - expected_delta)
        msg += f" delta={actual_delta:+.4f} (exp {expected_delta:+.4f}, err {d_err:.4f})"
    else:
        d_err = 0.0
    print(msg, flush=True)
    if errs:
        print(f"    FEATURE ERRORS: {errs}", flush=True)
        _print_channel_globals(em, verbose=True)
    if expected_vol is not None and v_err > vol_tol:
        raise RuntimeError(f"volume mismatch for {label}: got {vol:.4f}, expected {expected_vol:.4f}")
    if expected_delta is not None and ref_vol is not None and d_err > vol_tol:
        raise RuntimeError(f"delta mismatch for {label}: got {actual_delta:+.4f}, expected {expected_delta:+.4f}")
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
    tmp_dir = tempfile.mkdtemp(prefix="channeled_lid_")
    try:
        m, err = sg.open_and_activate_part(app, part)
        if not m:
            sys.exit(err)
        if os.path.normcase(m.GetPathName) != os.path.normcase(part):
            sys.exit(f"opened {m.GetPathName}, not {part} -- nothing was changed")

        existing = _feature_names(m)
        if any(f in existing for f in CHANNEL_FEATURES):
            sys.exit("lid_inside.SLDPRT already has channeled relief features -- nothing was changed")
        missing = [f for f in REQUIRED_EXISTING if f not in existing]
        if missing:
            sys.exit(f"lid_inside.SLDPRT is missing expected features {missing} -- nothing was changed")

        em = m.GetEquationMgr
        em.AutomaticSolveOrder = True
        # Record baselines before suppressing legacy Relief_Y / Relief_X8.
        em.FilePath = default_eq
        em.UpdateValuesFromExternalEquationFile
        _ = em.EvaluateAll
        ok0, v0_default, nb0 = _volume_and_bodies(m)
        errs0 = _feature_errors(m)
        print(f"baseline default.txt 2p no_chip=0: rebuild={ok0} bodies={nb0} errs={len(errs0)} vol={v0_default:.6f} mm3", flush=True)
        if not ok0 or nb0 != 1 or errs0:
            sys.exit("baseline lid_inside.SLDPRT failed rebuild -- nothing was changed")

        v0_50_chip = _verify_case(
            m, em, default_eq, tmp_dir, "baseline 2p 50x25 no_chip=0",
            {"pcb_length": 50.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 0},
        )
        v0_50_bare = _verify_case(
            m, em, default_eq, tmp_dir, "baseline 2p 50x25 no_chip=1",
            {"pcb_length": 50.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 1},
        )
        v_open_6p = _verify_case(
            m, em, default_eq, tmp_dir, "open 6p 40x40 no_chip=0",
            {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 6, "no_chip": 0},
            expected_vol=EXPECTED_OPEN_VOL_40X40_6P,
        )
        v_open_8p = _verify_case(
            m, em, default_eq, tmp_dir, "open 8p 40x40 no_chip=0",
            {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 8, "no_chip": 0},
            expected_vol=EXPECTED_OPEN_VOL_40X40_8P,
        )

        # 1. Permanently suppress legacy wide pockets Relief_Y and Relief_X8.
        for feat in LEGACY_OPEN_FEATURES:
            _set_or_add_equation(em, feat, f'"{feat}"={SUPPRESS_LEGACY_OPEN}', solve=False)

        # 2. Switch to 40x40 8-port no_chip=0 to build the 2 new channeled features.
        _add_channel_global_equations(em, "y")
        _add_channel_global_equations(em, "x")
        print("added 20 flat channel global equations; evaluating...", flush=True)
        _ = em.EvaluateAll
        print("em.EvaluateAll finished for channel globals.", flush=True)
        vals_40_build = {**base_vals, "pcb_length": 40.0, "pcb_side": 40.0, "port_count": 8, "no_chip": 0}
        ok_pre, v_pre, nb_pre = _apply_overrides(
            m, em, default_eq, tmp_dir,
            {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 8, "no_chip": 0},
        )
        _print_channel_globals(em)
        print(f"40x40 8p pre-channel build state: rebuild={ok_pre} bodies={nb_pre} vol={v_pre:.4f} mm3", flush=True)
        if not ok_pre or nb_pre != 1:
            sys.exit("failed rebuild before adding channeled relief features -- nothing was changed")

        b = _ChannelBuilder(m)
        for axis, feat_name, suppress_eq in (
            ("y", "Relief_Channels_Y", SUPPRESS_CHANNELS_Y),
            ("x", "Relief_Channels_X8", SUPPRESS_CHANNELS_X8),
        ):
            print(f"building {feat_name}...", flush=True)
            before = b.new_sketch_on_top()
            for sx in (-1, 1):
                for sy in (-1, 1):
                    b.add_dogleg_quadrant(vals_40_build, axis, sx, sy)
            sk = b.leave_sketch(before)
            b.cut_from_top(sk, feat_name, 0.3, '"route_clearence"', suppress_eq)

        _ = em.EvaluateAll
        print("channeled features built; running verification matrix...", flush=True)

        # 3. Full verification matrix before saving.
        print("\n=== VERIFICATION MATRIX ===", flush=True)
        _verify_case(
            m, em, default_eq, tmp_dir, "50x25 2p no_chip=0 identity",
            {"pcb_length": 50.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 0},
            expected_vol=v0_50_chip, vol_tol=IDENTITY_TOL,
        )
        _verify_case(
            m, em, default_eq, tmp_dir, "50x25 2p no_chip=1 identity",
            {"pcb_length": 50.0, "pcb_side": 25.0, "port_count": 2, "no_chip": 1},
            expected_vol=v0_50_bare, vol_tol=IDENTITY_TOL,
        )

        # 40x40 6-port & 8-port exact targets, open-to-channeled deltas, and ray probes
        vals_40 = {**base_vals, "pcb_length": 40.0, "pcb_side": 40.0}
        v_40_6 = _verify_case(
            m, em, default_eq, tmp_dir, "40x40 6p no_chip=0",
            {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 6, "no_chip": 0},
            expected_vol=EXPECTED_CHAN_VOL_40X40_6P,
            expected_delta=expected_delta_open_to_channeled(vals_40, 6),
            ref_vol=v_open_6p,
            ray_checks=[
                ((6.825, 0.0), 0.3),
                ((4.0, 7.393), 0.3),
                ((2.7875, 5.675), 0.3),
                ((0.0, 5.7), 0.0),
                ((8.15, 0.0), 0.4),
                ((4.0, 8.15), 0.4),
                ((0.0, 0.0), 0.4),
                ((2.0, 2.0), 0.4),
            ],
        )
        v_40_8 = _verify_case(
            m, em, default_eq, tmp_dir, "40x40 8p no_chip=0",
            {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 8, "no_chip": 0},
            expected_vol=EXPECTED_CHAN_VOL_40X40_8P,
            expected_delta=expected_delta_open_to_channeled(vals_40, 8),
            ref_vol=v_open_8p,
            ray_checks=[
                ((7.393, 4.0), 0.3),
                ((5.675, 2.7875), 0.3),
                ((4.0, 7.393), 0.3),
                ((2.7875, 5.675), 0.3),
                ((0.0, 5.7), 0.0),
                ((5.7, 0.0), 0.0),
                ((8.15, 4.0), 0.4),
                ((4.0, 8.15), 0.4),
                ((0.0, 0.0), 0.4),
                ((2.0, 2.0), 0.4),
            ],
        )

        # Bare-board 6p & 8p on 40x40 (verify Relief_*_Bare untouched)
        _verify_case(
            m, em, default_eq, tmp_dir, "40x40 6p no_chip=1 (bare)",
            {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 6, "no_chip": 1},
            expected_delta=expected_delta_chip_to_bare_channeled(vals_40, 6),
            ref_vol=v_40_6,
            ray_checks=[((0.0, 0.0), 0.3), ((2.0, 2.0), 0.3), ((0.0, 5.7), 0.3)],
        )
        _verify_case(
            m, em, default_eq, tmp_dir, "40x40 8p no_chip=1 (bare)",
            {"pcb_length": 40.0, "pcb_side": 40.0, "port_count": 8, "no_chip": 1},
            expected_delta=expected_delta_chip_to_bare_channeled(vals_40, 8),
            ref_vol=v_40_8,
            ray_checks=[((0.0, 0.0), 0.3), ((2.0, 2.0), 0.3), ((0.0, 5.7), 0.3), ((5.7, 0.0), 0.3)],
        )

        # Dynamic rebuild matrix (36x36, 50x36, port_pitch=10, route_width=1.4, route_clearence=0.25)
        dynamic_cases = [
            ("36x36", {"pcb_length": 36.0, "pcb_side": 36.0}),
            ("50x36", {"pcb_length": 50.0, "pcb_side": 36.0}),
            ("40x40 pitch=10", {"pcb_length": 40.0, "pcb_side": 40.0, "port_pitch": 10.0}),
            ("40x40 rw=1.4", {"pcb_length": 40.0, "pcb_side": 40.0, "route_width": 1.4}),
            ("40x40 rc=0.25", {"pcb_length": 40.0, "pcb_side": 40.0, "route_clearence": 0.25}),
        ]
        for label_dyn, dyn_ov in dynamic_cases:
            vals_dyn = {**base_vals, **dyn_ov}
            v2 = _verify_case(
                m, em, default_eq, tmp_dir, f"{label_dyn} 2p",
                {**dyn_ov, "port_count": 2, "no_chip": 0},
            )
            v6 = _verify_case(
                m, em, default_eq, tmp_dir, f"{label_dyn} 6p",
                {**dyn_ov, "port_count": 6, "no_chip": 0},
                expected_delta=expected_delta_2_to_6_channeled(vals_dyn),
                ref_vol=v2,
            )
            _verify_case(
                m, em, default_eq, tmp_dir, f"{label_dyn} 8p",
                {**dyn_ov, "port_count": 8, "no_chip": 0},
                expected_delta=expected_delta_6_to_8_channeled(vals_dyn),
                ref_vol=v6,
            )

        # 4. Restore default.txt link and re-verify 2-port identity before saving.
        em.FilePath = default_eq
        em.UpdateValuesFromExternalEquationFile
        _ = em.EvaluateAll
        ok_f, v_final, nb_final = _volume_and_bodies(m)
        errs_f = _feature_errors(m)
        diff = abs(v_final - v0_default)
        print(
            f"\nrestored default.txt 2p no_chip=0: rebuild={ok_f} bodies={nb_final} "
            f"errs={len(errs_f)} vol={v_final:.6f} mm3 (diff={diff:.6f} mm3)",
            flush=True,
        )
        if not ok_f or nb_final != 1 or errs_f or diff > IDENTITY_TOL:
            sys.exit(
                f"default volume changed by {v_final - v0_default:+.6f} mm3 (errs={errs_f}) -- nothing was saved"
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

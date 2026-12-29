"""
Geometry constraints for one combination, and the check that decides whether
it can be built.

Each check returns None when the combination is fine, or one sentence naming
the parameter to change. `check_layout` runs them all, in order; the run page
shows the reason on the combination's row.
"""
from __future__ import annotations

import math
from typing import Dict, Optional

from . import parameter_meta, pedestal


def _fmt(value: float) -> str:
    return f"{value:g}"


# --- layout feasibility ----------------------------------------------
#
# The checks below are run at run creation, so an impossible combination is
# never handed to SolidWorks. They are also run again by `check_layout` just
# before Altium. They exist for the same reason: it is much better to say
# "the via fence does not fit" up front than to let the generator produce a
# board that is quietly wrong.

# How far the die's own copper is pulled back from the die's physical
# edge -- MUST MATCH ChipCopperInset in base_parts/altium/
# GenerateFromParams.pas. It lives as a duplicated constant rather than
# a shared import because the Pascal side cannot read a Python module;
# both copies carry this same cross-reference so a change to one is a
# reminder to change the other.
CHIP_COPPER_INSET = 0.15

# How far short of via_min_spacing a gap may fall and still count as
# meeting it -- MUST MATCH GapTolerance in base_parts/altium/
# GenerateFromParams.pas, duplicated for the same reason as
# CHIP_COPPER_INSET above. Without it the rule below would disagree with
# the generator on exactly the boards that meet it exactly: 0.4 + 0.2
# comes out a hair over 0.6 in floating point, so 0.4 mm vias, 0.2 mm
# apart, every 0.6 mm would be refused here and built fine there.
VIA_GAP_TOLERANCE = 0.001
# How much wider than the trace the lid's relief channel has to be (mm).
ROUTE_MARGIN = 0.1
# The narrowest CPW gap the layout accepts (mm). Below it the model solves but
# the line carries no signal (an 86 um gap on RT/duroid 5880 read S11 0 dB,
# S21 -91 dB; 111 um transmitted) and it is under what most PCB fabs etch.
# The cause, found with a 94 um gap (box study B22): AEDT cannot unite the
# board's copper ("would not unite the pieces of 'pcb_copper_top'"), so it is
# left in pieces with no conductor material and the validation then refuses
# the model; a 129 um gap on the same board built. Swapping the 94 um
# ground-plane regions for the 111 um ones made it build, so the trigger is in
# the planes around the launch, not the vias, pads or die. The 86 um board is
# very likely the same failure with the checks not yet there to catch it.
MIN_CPW_GAP = 0.1
# How far the ground is pulled back from the SMP signal pad when the equations
# file does not say (mm) -- MUST MATCH the `launch_clearance` default in
# GenerateFromParams.pas. Chosen from the HFSS sweep in reports/PRE_MANUFACTURING.md.
DEFAULT_LAUNCH_CLEARANCE = 0.2


def launch_clearance(values: Dict[str, float]) -> float:
    """The ground keep-out round the SMP signal pad, `launch_clearance`."""
    return values.get("launch_clearance", DEFAULT_LAUNCH_CLEARANCE)


def pad_ground_edge(values: Dict[str, float], gap: float) -> float:
    """How far from the line's axis the top ground starts beside the SMP signal
    pad: the CPW's own gap edge, or `launch_clearance` off the pad's edge when
    that is further out. The pad is wider than the trace, so the gap edge alone
    leaves only gap - (pad - trace) / 2 of copper-to-copper clearance."""
    from . import smp

    return max(values.get("cpw_trace_width", 0.0) / 2.0 + gap,
               smp.SIGNAL_HALF_W + launch_clearance(values))


def pad_ground_clearance(values: Dict[str, float], gap: float) -> float:
    """The copper-to-copper distance from the SMP signal pad to the ground
    beside it, as the generator draws it (keep-out included)."""
    from . import smp

    return pad_ground_edge(values, gap) - smp.SIGNAL_HALF_W


def check_launch_clearance(values: Dict[str, float], gap: float) -> Optional[str]:
    """Why the ground beside the SMP signal pad is too close to it, or None.

    The pad is wider than the trace, and the ground edge follows the trace, so
    without a keep-out the clearance is the line's gap minus half the
    difference (71 um for a 0.4 mm trace with a 111 um gap on the 0.48 mm pad).
    The generator pulls the ground back to `launch_clearance` off the pad; that
    has to be at least MIN_CPW_GAP, the same floor as the line's own gap.
    """
    from . import smp

    clearance = pad_ground_clearance(values, gap)
    if clearance < MIN_CPW_GAP - VIA_GAP_TOLERANCE / 10.0:
        trace = values.get("cpw_trace_width", 0.0)
        bare = gap - (2.0 * smp.SIGNAL_HALF_W - trace) / 2.0
        return (
            f"the ground beside the {_fmt(2.0 * smp.SIGNAL_HALF_W)} mm SMP signal pad is only "
            f"{clearance * 1000.0:.0f} um from it (launch_clearance = "
            f"{launch_clearance(values) * 1000.0:.0f} um; without a keep-out the {gap * 1000.0:.0f} um "
            f"gap of a {_fmt(trace)} mm trace would leave {bare * 1000.0:.0f} um), under the "
            f"{_fmt(MIN_CPW_GAP * 1000.0)} um minimum -- raise launch_clearance to at least "
            f"{_fmt(MIN_CPW_GAP)} mm"
        )
    return None


def lid_cover(values: Dict[str, float]) -> Dict[str, float]:
    """The lid over the trace, as the keyword arguments `cpw.solve_gap_for_z0`
    takes: `cover_height` (the relief channel's depth, `route_clearence`) and
    `channel_width` (`route_width`). Empty when the values carry no lid, so a
    caller with only a board still gets an open-top line.

    The lid rests on the board's top copper, so the ceiling over the trace is
    the channel's depth above the copper, and the CPW has to fit the channel's
    width: this is the line that is built, and the one the gap is solved for.
    """
    width = values.get("route_width")
    depth = values.get("route_clearence")
    if not width or depth is None:
        return {}
    return {"cover_height": depth, "channel_width": width}


def chip_cover(values: Dict[str, float]) -> Dict[str, float]:
    """What the die's line sits between, as the keyword arguments
    `cpw.solve_chip_gap_for_z0` takes: `cover_height` (the lid's relief depth over
    the die, `route_chip_clearence`, or `route_clearence` when that is 0 -- as the
    line check builds it) and `air_below` (`pedestal_depth`). Keys the values lack
    are left out, which leaves that side open."""
    out = {}
    depth = values.get("route_chip_clearence") or values.get("route_clearence")
    if depth:
        out["cover_height"] = depth
    if values.get("pedestal_depth") is not None:
        out["air_below"] = values["pedestal_depth"]
    return out


def chip_trace(values: Dict[str, float]) -> float:
    """The width of the die's own signal trace: `chip_trace_width`, or the
    board's `cpw_trace_width` for values that have no such parameter (runs
    from before the die's line had a width of its own)."""
    return values.get("chip_trace_width") or values.get("cpw_trace_width", 0.2)


# The die's taper (opt-in: `chip_taper_length` > 0). The line the die carries is
# narrow (`chip_trace_width`, say 50 um) and widens to `chip_pad_trace_width` at the
# bond pads, the gap solved for 50 ohm at every width on the way.
DEFAULT_CHIP_PAD_TRACE = 0.15
# How far in from the die's copper edge the pad width is held before the taper
# starts (mm). The signal bond pad fills it, so with the pad width at 0.15 mm the
# pad is a 0.15 mm square (two wires, each on a half-width pad).
DEFAULT_CHIP_PAD_SECTION = 0.15
TAPER_STEPS = 8


def chip_taper_on(values: Dict[str, float]) -> bool:
    """Whether the die's line widens to its bond pads."""
    return (values.get("chip_taper_length") or 0.0) > 0.0 and not values.get("no_chip", 0.0) > 0.5


def chip_pad_trace(values: Dict[str, float]) -> float:
    """The width of the die's signal copper where the bonds land: the pad width
    with the taper on, the line's own width without it."""
    if chip_taper_on(values):
        return values.get("chip_pad_trace_width") or DEFAULT_CHIP_PAD_TRACE
    return chip_trace(values)


def chip_signal_pad_length(values: Dict[str, float]) -> float:
    """How long the die's signal bond pads are (along the line): the pad
    section's length with the taper on, so the pad is not longer than the copper it
    sits on; the ordinary bond pad length without."""
    if chip_taper_on(values):
        return values.get("chip_pad_section") or DEFAULT_CHIP_PAD_SECTION
    return values.get("bond_pad_length", 0.3)


def chip_taper_start(values: Dict[str, float]) -> float:
    """|x| (mm from the die's centre) where the pad-width section ends and the
    taper begins."""
    section = values.get("chip_pad_section") or DEFAULT_CHIP_PAD_SECTION
    return values.get("chip_length", 6.3) / 2.0 - CHIP_COPPER_INSET - section


def chip_taper_stations(values: Dict[str, float], gap_for) -> list:
    """The taper's stations, from the pad end inward: `(|x|, trace width, gap)`.

    The width goes linearly with x, and `gap_for(width)` is the 50 ohm gap at
    that width, so the line is 50 ohm all along and only the field pattern
    changes (a CPW whose width and gap change together keeps its impedance, and
    the reflection left comes from how fast the fields have to rearrange)."""
    start = chip_taper_start(values)
    length = values["chip_taper_length"]
    wide, narrow = chip_pad_trace(values), chip_trace(values)
    out = []
    for i in range(TAPER_STEPS + 1):
        t = i / TAPER_STEPS
        width = wide + (narrow - wide) * t
        out.append((start - length * t, width, gap_for(width)))
    return out


def _relief_reason(exc, values: Dict[str, float]) -> str:
    """The layout check's sentence for a lid channel the solve refused."""
    trace = values["cpw_trace_width"]
    width = values.get("route_width", 0.0)
    depth = values.get("route_clearence", 0.0)
    if exc.kind == "narrow":
        return (
            f"the lid's relief channel is route_width = {_fmt(width)} mm wide, but a {_fmt(trace)} mm "
            f"trace under a {depth * 1000.0:.0f} um relief needs {exc.gap * 1000.0:.0f} um gaps for 50 ohm, "
            f"a CPW {trace + 2.0 * exc.gap:.2f} mm across, and the channel's walls have to stand "
            f"{(exc.needed_width - trace - 2.0 * exc.gap) / 2.0:.2f} mm outside it or they sit over the "
            f"slots and pull the line well under 50 ohm -- raise route_width to at least "
            f"{exc.needed_width:.2f} mm"
        )
    reach = (f" -- deepen route_clearence to at least {exc.min_height * 1000.0:.0f} um, or narrow "
             f"cpw_trace_width" if exc.min_height else " -- narrow cpw_trace_width")
    return (
        f"the lid's relief is only {depth * 1000.0:.0f} um deep (route_clearence), which puts the lid so "
        f"close over a {_fmt(trace)} mm trace that the line stays under 50 ohm whatever the gap{reach}"
    )


def check_via_grid(values: Dict[str, float]) -> Optional[str]:
    """Why this combination's via grid would come out sparser than asked
    for, or None if it will not.

    The ground-plane fill and the shield fence both step candidate vias
    every via_max_spacing, and the generator refuses any candidate that
    would sit closer than via_min_spacing, edge to edge, to a via already
    placed (TryVia and ViaObstructed in GenerateFromParams.pas). So two
    neighbouring grid points can both be placed only if

        via_diameter + via_min_spacing  <=  via_max_spacing

    When they cannot, the generator does not fail. It skips every other
    candidate across the whole fill and fence and carries on, and the
    board comes out with at least twice the spacing its parameters say.
    Nothing in the results would show that anything went wrong.

    Checked when a run is created, as well as by `check_layout` just
    before Altium, so a sweep over the via parameters skips these
    combinations up front rather than building their solids first.
    """
    if parameter_meta.vias_are_off(values):
        return None  # no vias are placed, so there is no grid to be sparse
    dia = values.get("via_diameter", 0.0)
    step = values.get("via_max_spacing", 0.0)
    min_gap = values.get("via_min_spacing", 0.0)
    edge_clr = values.get("via_edge_clearance", min_gap)
    stitch_step = values.get("via_stitch_spacing", step)
    needed = dia + min_gap
    if edge_clr < 0:
        return f"via_edge_clearance is {_fmt(edge_clr)} mm -- clearance to the board edge must be non-negative"
    if stitch_step < 0:
        return f"via_stitch_spacing is {_fmt(stitch_step)} mm -- it must be 0 (fence only) or positive"
    if step <= 0:
        # Not a sparse grid but no grid: the generator lays its rows out
        # a step apart, and a step of nothing leaves no via on the board.
        # The sum below does not catch it when the via has no size either.
        return f"via_max_spacing is {_fmt(step)} mm -- it is the step the vias are laid out by, and must be positive"
    if step - dia < min_gap - VIA_GAP_TOLERANCE:
        return (
            f"a {_fmt(dia)} mm via (via_diameter) plus the {_fmt(min_gap)} mm between vias "
            f"(via_min_spacing) needs grid points {_fmt(needed)} mm apart, but "
            f"via_max_spacing is {_fmt(step)} mm -- the generator would skip every other via "
            f"across the ground fill and shield fence, at least doubling the real spacing. "
            f"Raise via_max_spacing to at least {_fmt(needed)} mm, or reduce via_diameter "
            f"or via_min_spacing"
        )
    if stitch_step > 0 and stitch_step - dia < min_gap - VIA_GAP_TOLERANCE:
        return (
            f"a {_fmt(dia)} mm via (via_diameter) plus the {_fmt(min_gap)} mm between vias "
            f"(via_min_spacing) needs grid points {_fmt(needed)} mm apart, but "
            f"via_stitch_spacing is {_fmt(stitch_step)} mm -- the generator would skip every "
            f"other stitching via, at least doubling the real spacing. "
            f"Set via_stitch_spacing to 0 (fence only) or at least {_fmt(needed)} mm, or "
            f"reduce via_diameter or via_min_spacing"
        )
    return None


def finger_offset(bonding_clearence: float, cavity_clearance: float) -> float:
    """How far past the die's edge the board's bond finger sits.

    `bonding_clearence` is not that distance. It is how far out from the
    die the LID has to stay clear, so that closing the package does not
    put metal on the wires -- which is why the SolidWorks equations file
    drives the chip lid from it. The finger belongs INSIDE that, not on
    its edge: a finger at the outer edge lands every wire against the
    very surface the clearance was reserved to hold away from it.

    So the finger goes in the middle. The middle of WHAT is the part
    that is easy to get wrong, and did get wrong once: the band runs
    from the edge of the PCB's opening out to
    `chip_half + bonding_clearence`, NOT from the die's own edge. The
    die sits in a pocket cut `cavity_clearance` wider than it is, so the
    innermost slice of the die-to-lid gap is over a hole -- there is no
    board there for a finger to sit on, and centring on the die's edge
    aims at thin air. Splitting the difference between the opening and
    the lid's limit puts equal metal on both sides of the pad, which is
    what the parameter is for.

    That also asks the least of `bonding_clearence` that geometry
    allows: the band has to be wider than the pad, and no more, so

        bonding_clearence > bond_pad_length + cavity_clearance

    It lives here rather than in `bonds` because `bonds` already imports
    this module for CHIP_COPPER_INSET, and the checks below need the
    same number. One definition, so a finger and the rule that says it
    fits cannot drift apart.
    """
    return (cavity_clearance + bonding_clearence) / 2.0



def check_port_count(values: Dict[str, float]) -> Optional[str]:
    """Why `port_count` (or `port_pitch` for multi-port layouts) cannot be built, or None."""
    from . import smp

    raw = float(values.get("port_count", 2))
    rounded = int(round(raw))
    if abs(raw - rounded) > 1e-9 or rounded not in smp.SUPPORTED_PORT_COUNTS:
        supported = ", ".join(str(n) for n in smp.SUPPORTED_PORT_COUNTS)
        return (
            f"port_count {_fmt(raw)} is not supported -- use {supported}"
        )
    if rounded > 2:
        pitch = smp.port_pitch_of(values)
        if pitch <= 0.0:
            return (
                f"port_pitch {_fmt(pitch)} mm must be positive for a {rounded}-port layout"
            )
    return None


def _rrect_point_gap(x: float, y: float, w: Dict[str, float]) -> float:
    """Signed distance, mm, from point (x, y) outside a rounded-corner window
    `w` (`x0, x1, y0, y1, r`) to its outline (negative if inside)."""
    r = w["r"]
    dx = max(w["x0"] + r - x, 0.0, x - (w["x1"] - r))
    dy = max(w["y0"] + r - y, 0.0, y - (w["y1"] - r))
    return math.hypot(dx, dy) - r


def _rrect_pair_gap(a: Dict[str, float], b: Dict[str, float]) -> float:
    """Signed distance, mm, between two rounded-corner windows (negative if overlapping)."""
    ra, rb = a["r"], b["r"]
    dx = max((a["x0"] + ra) - (b["x1"] - rb), (b["x0"] + rb) - (a["x1"] - ra), 0.0)
    dy = max((a["y0"] + ra) - (b["y1"] - rb), (b["y0"] + rb) - (a["y1"] - ra), 0.0)
    return math.hypot(dx, dy) - (ra + rb)


def _point_segment_distance(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    """Minimum Euclidean distance from point (px, py) to segment (ax, ay)-(bx, by)."""
    dx, dy = bx - ax, by - ay
    len2 = dx * dx + dy * dy
    if len2 <= 1e-18:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _segments_intersect(
    a1: tuple, a2: tuple, b1: tuple, b2: tuple
) -> bool:
    """Whether closed 2D segments a1-a2 and b1-b2 intersect."""
    def cross(o, p, q):
        return (p[0] - o[0]) * (q[1] - o[1]) - (p[1] - o[1]) * (q[0] - o[0])

    def on_seg(o, p, q):
        return (
            min(o[0], q[0]) - 1e-12 <= p[0] <= max(o[0], q[0]) + 1e-12
            and min(o[1], q[1]) - 1e-12 <= p[1] <= max(o[1], q[1]) + 1e-12
        )

    d1, d2 = cross(b1, b2, a1), cross(b1, b2, a2)
    d3, d4 = cross(a1, a2, b1), cross(a1, a2, b2)
    if ((d1 > 1e-12 and d2 < -1e-12) or (d1 < -1e-12 and d2 > 1e-12)) and (
        (d3 > 1e-12 and d4 < -1e-12) or (d3 < -1e-12 and d4 > 1e-12)
    ):
        return True
    if abs(d1) <= 1e-12 and on_seg(b1, a1, b2):
        return True
    if abs(d2) <= 1e-12 and on_seg(b1, a2, b2):
        return True
    if abs(d3) <= 1e-12 and on_seg(a1, b1, a2):
        return True
    if abs(d4) <= 1e-12 and on_seg(a1, b2, a2):
        return True
    return False


def _segment_segment_distance(a1: tuple, a2: tuple, b1: tuple, b2: tuple) -> float:
    """Minimum Euclidean distance between two 2D segments."""
    if _segments_intersect(a1, a2, b1, b2):
        return 0.0
    return min(
        _point_segment_distance(a1[0], a1[1], b1[0], b1[1], b2[0], b2[1]),
        _point_segment_distance(a2[0], a2[1], b1[0], b1[1], b2[0], b2[1]),
        _point_segment_distance(b1[0], b1[1], a1[0], a1[1], a2[0], a2[1]),
        _point_segment_distance(b2[0], b2[1], a1[0], a1[1], a2[0], a2[1]),
    )


def _segment_box_distance(
    a: tuple, b: tuple, x0: float, y0: float, x1: float, y1: float
) -> float:
    """Minimum Euclidean distance between segment a-b and axis-aligned box [x0,x1]x[y0,y1]."""
    for px, py in (a, b):
        if x0 <= px <= x1 and y0 <= py <= y1:
            return 0.0
    edges = (
        ((x0, y0), (x1, y0)),
        ((x1, y0), (x1, y1)),
        ((x1, y1), (x0, y1)),
        ((x0, y1), (x0, y0)),
    )
    return min(_segment_segment_distance(a, b, e1, e2) for e1, e2 in edges)


def check_screws(values: Dict[str, float], gap: float) -> Optional[str]:
    """Why the four corner screws do not fit this board, or None if they do
    (or if `screws_on` is off).

    Each screw is a hole in the PCB with a copper keep-out round it, so
    nothing on the board may come within that circle. The vias are not on
    this list: the generator keeps them out of the circle by itself. What
    cannot move is the CPW, the connector's launch and, on a board with a
    die, the die and the bond fingers round it.
    """
    from . import screws as screw_plan, smp

    screws = screw_plan.plan(values)
    if screws is None:
        return None

    def get(name: str, default: float = 0.0) -> float:
        return values.get(name, default)

    inset = get("screw_inset", 2.5)
    clear = screws.clearance_diameter
    sink = screw_plan.COUNTERSINK_DIAMETER
    if clear < screw_plan.SCREW_DIAMETER + 0.1:
        return (f"screw_clearance_diameter {_fmt(clear)} mm leaves no room for an "
                f"{_fmt(screw_plan.SCREW_DIAMETER)} mm screw -- increase it")
    if clear >= sink:
        return (f"screw_clearance_diameter {_fmt(clear)} mm is as wide as the {_fmt(sink)} mm "
                f"countersink, so the head would have nothing to sit on -- reduce it")
    if screws.tap_diameter >= screw_plan.SCREW_DIAMETER:
        return (f"screw_tap_diameter {_fmt(screws.tap_diameter)} mm is not smaller than the "
                f"{_fmt(screw_plan.SCREW_DIAMETER)} mm screw, so there would be no thread to cut")
    if screws.keepout_diameter < clear:
        return (f"screw_keepout_diameter {_fmt(screws.keepout_diameter)} mm is smaller than the "
                f"{_fmt(clear)} mm hole it is meant to keep copper out of")
    if screws.engagement < screw_plan.MIN_ENGAGEMENT:
        return (f"screw_engagement {_fmt(screws.engagement)} mm is under the "
                f"{_fmt(screw_plan.MIN_ENGAGEMENT)} mm a thread needs to hold anything")
    if inset - clear / 2.0 < screw_plan.EDGE_MARGIN:
        return (f"screw_inset {_fmt(inset)} mm leaves only {_fmt(inset - clear / 2.0)} mm between "
                f"the PCB hole and the board edge, under the {_fmt(screw_plan.EDGE_MARGIN)} mm "
                f"a router needs -- increase screw_inset or reduce screw_clearance_diameter")
    if inset - sink / 2.0 < 0.2:
        return (f"screw_inset {_fmt(inset)} mm puts the {_fmt(sink)} mm countersink within "
                f"{_fmt(inset - sink / 2.0)} mm of the lid's edge -- increase screw_inset "
                f"to at least {_fmt(sink / 2.0 + 0.2)} mm")

    # the stack: lid on top, floor below
    lid = get("lid_width", 1.0)
    if lid < screws.min_lid_thickness:
        return (f"lid_width {_fmt(lid)} mm is under the {_fmt(screws.min_lid_thickness)} mm the "
                f"countersunk head needs ({_fmt(screw_plan.HEAD_HEIGHT)} mm of head plus "
                f"{_fmt(screw_plan.MIN_LID_SEAT)} mm of lid under it) -- increase lid_width")
    half_length = get("pcb_length") / 2.0
    half_side = get("pcb_side") / 2.0
    u, v = half_length - inset, half_side - inset
    if u <= 0 or v <= 0:
        return (f"screw_inset {_fmt(inset)} mm is more than half the board -- the screws "
                f"would cross over. Reduce screw_inset or enlarge pcb_length/pcb_side")
    # The ground plane gives up a square round each screw, out to the
    # board's corner (see screws.block_half), and the keep-out sits inside
    # it. That square is what has to stay clear of everything else on the
    # board, so it is what is tested -- not just the circle.
    s = screw_plan.block_half(screws)
    x_in, y_in = u - s, v - s       # the square's inner edges, from the centre

    # the CPW and its gaps run down the middle
    corridor = get("cpw_trace_width") / 2.0 + gap
    port_count = smp.port_count_of(values)
    if port_count == 2:
        if y_in < corridor:
            return (f"the copper the plane gives up round a screw reaches {_fmt(y_in)} mm from the "
                    f"centre line but the CPW gap extends to {_fmt(corridor)} mm -- widen pcb_side or "
                    f"increase screw_inset / reduce screw_keepout_diameter")

        # the connector's launch at each end. Both it and the square run out
        # to the board's end, so only the way across matters.
        launch_inner = smp.launch_inner_edge(half_length, get("port_space"))
        if y_in < smp.GROUND_LAND_HALF:
            return (f"the copper the plane gives up round a screw reaches {_fmt(y_in)} mm from the "
                    f"centre line but the SMP launch (from {_fmt(launch_inner)} mm to the board's end) "
                    f"is {_fmt(smp.GROUND_LAND_HALF)} mm either side -- widen pcb_side, or increase "
                    f"screw_inset / reduce screw_keepout_diameter")
    else:
        reason = check_port_count(values)
        if reason:
            return reason
        ports = smp.port_layout(values)
        land_half = smp.GROUND_LAND_HALF
        keepout_r = screws.keepout_diameter / 2.0
        for su, sv in screws.positions:
            bx0, bx1 = (x_in, half_length) if su > 0 else (-half_length, -x_in)
            by0, by1 = (y_in, half_side) if sv > 0 else (-half_side, -y_in)
            for port in ports:
                lx0, lx1 = port.x - land_half, port.x + land_half
                ly0, ly1 = port.y - land_half, port.y + land_half
                if lx1 > bx0 and lx0 < bx1 and ly1 > by0 and ly0 < by1:
                    return (
                        f"the copper the plane gives up round the screw at ({_fmt(su)}, {_fmt(sv)}) mm "
                        f"collides with SMP launch {port.designator} on side {port.side} -- enlarge "
                        f"pcb_length/pcb_side, adjust port_pitch or port_space, or reduce "
                        f"screw_inset / screw_keepout_diameter"
                    )
                pts = port.fanout_waypoints
                for a, b in zip(pts, pts[1:]):
                    if _point_segment_distance(su, sv, a[0], a[1], b[0], b[1]) < keepout_r + corridor:
                        return (
                            f"the screw keep-out at ({_fmt(su)}, {_fmt(sv)}) mm collides with the CPW "
                            f"fanout trace of {port.designator} -- enlarge pcb_length/pcb_side, "
                            f"adjust port_pitch, or reduce screw_inset / screw_keepout_diameter"
                        )
                    if _segment_box_distance(a, b, bx0, by0, bx1, by1) < corridor:
                        return (
                            f"the copper the plane gives up round the screw at ({_fmt(su)}, {_fmt(sv)}) mm "
                            f"reaches the CPW fanout trace of {port.designator} -- enlarge "
                            f"pcb_length/pcb_side, adjust port_pitch, or reduce screw_inset / "
                            f"screw_keepout_diameter"
                        )

    # the die and the bond fingers round it
    if not parameter_meta.is_bare_board(values):
        reach_u = get("chip_length") / 2.0 + get("bonding_clearence")
        reach_v = get("chip_side") / 2.0 + get("bonding_clearence")
        if x_in < reach_u and y_in < reach_v:
            return (f"the copper the plane gives up round a screw runs into the die and its bond "
                    f"fingers (out to {_fmt(reach_u)} x {_fmt(reach_v)} mm from the centre) -- "
                    f"enlarge the board, or reduce chip size or bonding_clearence")
    return None


def ground_bond_start(values: Dict[str, float], board_gap: float, chip_gap: Optional[float] = None,
                      chip_pad_gap: Optional[float] = None) -> float:
    """How far from the line's axis the edge of the first ground bond pad at a
    feedline end has to be: beyond the wider of the board's and the die's CPW
    (trace / 2 + gap), plus the setback the via fence uses. `bonds.layout` and
    the layout check both use this, so what is placed is what was checked."""
    clearance = values.get("via_gnd_clearance", 0.15)
    edge = values.get("cpw_trace_width", 0.2) / 2.0 + board_gap
    if chip_gap is not None:
        edge = max(edge, chip_trace(values) / 2.0 + chip_gap)
    if chip_pad_gap is not None and chip_taper_on(values):
        # the taper's wide end is where the ground bonds are
        edge = max(edge, chip_pad_trace(values) / 2.0 + chip_pad_gap)
    return edge + clearance


def check_chip_line(values: Dict[str, float], mat_chip: Optional[str], board_gap: float) -> Optional[str]:
    """Why the die's CPW cannot be built, or None if it can: a 50 ohm gap
    for the die's trace on the die's silicon that is a real CPW, and room
    on the die's copper for the ground bonds beside it."""
    from . import cpw

    def get(name: str, default: float = 0.0) -> float:
        return values.get(name, default)

    trace = chip_trace(values)
    if trace <= 0:
        return "chip_trace_width must be positive"
    try:
        chip_gap = cpw.solve_chip_gap_for_z0(
            trace_width=trace,
            substrate_height=get("chip_width", 0.381),
            eps_r=cpw.permittivity_of(mat_chip or "silicon"),
            conductor_thickness=get("chip_metal_thickness"),
            **chip_cover(values),
        )
    except ValueError as exc:
        return (
            f"no 50 ohm CPW for a {_fmt(trace)} mm trace on the {_fmt(get('chip_width', 0.381))} mm die: "
            f"{exc} -- reduce chip_trace_width (the die's own trace; it does not have to equal "
            f"the board's cpw_trace_width)"
        )

    pad_gap = None
    if chip_taper_on(values):
        def gap_for(width):
            return cpw.solve_chip_gap_for_z0(
                trace_width=width,
                substrate_height=get("chip_width", 0.381),
                eps_r=cpw.permittivity_of(mat_chip or "silicon"),
                conductor_thickness=get("chip_metal_thickness"),
                **chip_cover(values),
            )
        try:
            stations = chip_taper_stations(values, gap_for)
        except ValueError as exc:
            return (f"no 50 ohm CPW along the die's taper: {exc} -- reduce chip_pad_trace_width "
                    f"or turn the taper off (chip_taper_length = 0)")
        pad_gap = stations[0][2]
        if get("chip_pad_trace_width", DEFAULT_CHIP_PAD_TRACE) < trace:
            return "chip_pad_trace_width must be at least chip_trace_width: the taper widens toward the pads"
        if stations[-1][0] <= trace:
            return (f"the die's taper ({_fmt(get('chip_taper_length'))} mm) runs past the die's centre; "
                    f"shorten chip_taper_length to under {_fmt(chip_taper_start(values))} mm")

    copper_half_s = get("chip_side") / 2.0 - CHIP_COPPER_INSET
    copper_half_l = get("chip_length") / 2.0 - CHIP_COPPER_INSET
    pad = get("bond_pad_width")
    gnd_start = ground_bond_start(values, board_gap, chip_gap, pad_gap)
    need = gnd_start + pad

    from . import smp
    port_count = smp.port_count_of(values)
    if port_count == 2:
        if need > copper_half_s:
            return (
                f"the die's CPW (a {_fmt(trace)} mm trace with {chip_gap * 1000.0:.0f} um gaps) and the "
                f"board's leave the ground bonds no room: they start {need - pad:.3f} mm from the line and "
                f"need {_fmt(pad)} mm more, but the die's copper ends {copper_half_s:.3f} mm out -- "
                f"reduce chip_trace_width, or widen chip_side"
            )
        return None

    reason = check_port_count(values)
    if reason:
        return reason
    pitch = smp.port_pitch_of(values)
    # Check every edge that carries ports (1-port edge or 2-port edge).
    ports = smp.port_layout(values)
    by_side: Dict[str, list] = {}
    for port in ports:
        by_side.setdefault(port.side, []).append(port)
    for side, side_ports in by_side.items():
        is_x = side in ("-x", "+x")
        tang_name = "chip_side" if is_x else "chip_length"
        tang_span = get(tang_name, 6.3)
        copper_half_t = copper_half_s if is_x else copper_half_l
        if len(side_ports) == 1:
            if need > copper_half_t:
                return (
                    f"the die's CPW on side {side} leaves the ground bonds no room: they need "
                    f"{need:.3f} mm from the line, but the die's copper ends {copper_half_t:.3f} mm out -- "
                    f"reduce chip_trace_width, or widen {tang_name}"
                )
        else:
            t_chip = min(pitch / 2.0, tang_span / 4.0)
            if t_chip < gnd_start + pad / 2.0:
                return (
                    f"the two die signal pads on side {side} (at +-{t_chip:.3f} mm) leave no room for a "
                    f"ground bond between them (each needs {gnd_start:.3f} mm clearance plus {_fmt(pad)} mm "
                    f"pad) -- enlarge {tang_name}, raise port_pitch, or reduce chip_trace_width"
                )
            if t_chip + need > copper_half_t:
                return (
                    f"the outer die signal pads on side {side} (at +-{t_chip:.3f} mm) leave no room on the "
                    f"die's copper (ending at {copper_half_t:.3f} mm) for flanking ground bonds (needing "
                    f"{t_chip + need:.3f} mm) -- enlarge {tang_name} or reduce chip_trace_width"
                )
    return None


# --- box cavity corners ------------------------------------------------
#
# The box cavity's four vertical inside corners are milled, so each is a
# fillet of `cavity_corner_radius` (base_parts/add_cavity_radius.py links the
# box's radius dimensions to it). The lid plug is cut to the same outline, so
# it takes the same radius and, with zero clearance, sits exactly in the
# cavity. The cavity is cut to the PCB outline: box_length = pcb_length +
# 2 * wall_width, so its inside is pcb_length by pcb_side, and the PCB edge
# sits on the wall.
#
# A PCB with a sharp corner cannot sit in a cavity with a rounded one. With
# the PCB's edge `g` inside the wall on each side, its corner (radius r) fits
# the cavity's (radius R) only if r >= R - (2 + sqrt 2) * g. That follows from
# the two arcs centred on the same diagonal: the PCB arc's centre is
# sqrt(2) * (R - g - r) from the cavity arc's, and the PCB arc must stay
# inside the cavity arc, so sqrt(2) * (R - g - r) + r <= R. Checked by
# sampling the outlines at R = 0.5, 1, 1.5 and g = 0, 0.05, 0.1: the fit
# fails just below the bound and holds at it.
#
# The gap is 0 today, so the PCB's corner radius has to equal the cavity's.
# `cavity_clearance` is NOT this gap: it is the die's play in the PCB opening.
CAVITY_RADIUS_PARAM = "cavity_corner_radius"
PCB_RADIUS_PARAM = "pcb_corner_radius"
DEFAULT_CAVITY_RADIUS = 1.0
PCB_WALL_GAP = 0.0                              # mm, PCB edge to the cavity wall
PCB_RADIUS_TOLERANCE = 1e-6                     # mm

# The factor in the bound above: sqrt(2) / (sqrt(2) - 1) = 2 + sqrt(2).
PCB_GAP_FACTOR = 2.0 + math.sqrt(2.0)


def pcb_corner_floor(cavity_radius: float, wall_gap: float = PCB_WALL_GAP) -> float:
    """The smallest corner radius a PCB can have and still clear a cavity
    corner of `cavity_radius`, with its edge `wall_gap` inside the wall."""
    return max(0.0, cavity_radius - PCB_GAP_FACTOR * wall_gap)


# The SMP connector windows in the lid (see smp_window). The window is the old 5.1 mm
# square grown by smp_window_extra on each side, about its centre, and its corners are
# R smp_window_radius arcs (the 1 mm end mill cannot cut a sharp inside corner). The
# connector housing (5.0 mm square in plan, its four corners cut back 0.42 mm; AEDT,
# 2026-10-22) sits in the window.
SMP_WINDOW_EXTRA_PARAM = "smp_window_extra"
DEFAULT_SMP_WINDOW_EXTRA = 0.25
SMP_WINDOW_RADIUS_PARAM = "smp_window_radius"
DEFAULT_SMP_WINDOW_RADIUS = 1.0
# The least lid the housing keeps inside its window, at the corners, the ends and the sides.
SMP_WINDOW_MIN_CLEARANCE = 0.15
SMP_HOUSING_SIZE = 5.0            # mm, in plan (x and z)
SMP_HOUSING_CUT = 0.42            # mm, each plan corner cut back this much at 45 degrees
# The least lid kept between the SMP window and the route channel's corner arcs, the outside
# edge and every screw countersink, in mm. A design choice, not a fact of the lid, and the user
# may overrule it. 0.45 mm (lowered from 0.5 mm on 2026-10-22).
SMP_WINDOW_LID_CLEARANCE = 0.45


def smp_window(values: Dict[str, float]) -> Dict[str, float]:
    """The +x SMP connector window in the lid's frame, mm: its outer wall `xo`, inner wall
    `xi`, the z walls at +-`hw`, its length and width, and the corner radius `r`. The old
    window was 13.9 .. 19.0 by +-2.55 (5.1 mm square); each side grows by
    `smp_window_extra` about the centre, so the default 0.25 gives 13.65 .. 19.25 by +-2.80."""
    extra = float(values.get(SMP_WINDOW_EXTRA_PARAM, DEFAULT_SMP_WINDOW_EXTRA))
    xo = values.get("pcb_length", 50.0) / 2.0 - values.get("port_space", 6.0) + extra
    length = values.get("port_length", 5.1) + 2.0 * extra
    width = values.get("port_width", 5.1) + 2.0 * extra
    return {"xo": xo, "xi": xo - length, "hw": width / 2.0, "length": length, "width": width,
            "r": float(values.get(SMP_WINDOW_RADIUS_PARAM, DEFAULT_SMP_WINDOW_RADIUS))}


def _window_clearance(x: float, z: float, w: Dict[str, float]) -> float:
    """Least lid, mm, from the point (x, z), inside the window, to its outline: the flat walls,
    or the R arc where the point lies in a corner."""
    z = abs(z)
    r = w["r"]
    if z > w["hw"] - r and (x < w["xi"] + r or x > w["xo"] - r):
        cx = w["xi"] + r if x < w["xi"] + r else w["xo"] - r
        return r - math.hypot(x - cx, z - (w["hw"] - r))
    return min(x - w["xi"], w["xo"] - x, w["hw"] - z)


def _window_gap(x: float, z: float, w: Dict[str, float]) -> float:
    """Lid, mm, from the point (x, z), outside the window, to its outline. The window is the
    core rectangle [xi + r, xo - r] x [-(hw - r), hw - r] grown by r."""
    r = w["r"]
    dx = max(w["xi"] + r - x, 0.0, x - (w["xo"] - r))
    dz = max(abs(z) - (w["hw"] - r), 0.0)
    return math.hypot(dx, dz) - r


def smp_window_clearances(values: Dict[str, float]) -> Dict[str, float]:
    """Least lid, mm, between the +x connector housing and its window, by part. `corners`:
    the four cut-back housing corners against the R arcs. `ends`: the housing's two end faces
    against the flat outer and inner walls. `sides`: its long faces against the flat z walls.
    The housing's corners are the only points on the arcs (the flat parts are the walls), and
    the least clearance along an edge of the housing is at one of its ends, because the arc
    is convex: the distance to its centre is convex along the edge."""
    w = smp_window(values)
    outer = values.get("pcb_length", 50.0) / 2.0 - values.get("port_space", 6.0)
    inner = outer - SMP_HOUSING_SIZE
    half = SMP_HOUSING_SIZE / 2.0
    corners = [_window_clearance(x, z, w) for x, z in (
        (outer, half - SMP_HOUSING_CUT), (outer - SMP_HOUSING_CUT, half),
        (inner + SMP_HOUSING_CUT, half), (inner, half - SMP_HOUSING_CUT))]
    return {"corners": min(corners),
            "ends": min(w["xo"] - outer, inner - w["xi"]),
            "sides": w["hw"] - half}


def check_smp_window(values: Dict[str, float]) -> Optional[str]:
    """Why the SMP connector windows in the lid cannot be milled, or None.

    The window is the old 5.1 mm square grown by smp_window_extra on each side, with R
    smp_window_radius corners. It must hold the 5.0 x 5.0 mm connector housing with
    SMP_WINDOW_MIN_CLEARANCE of lid to spare at its corners, ends and sides, and keep
    SMP_WINDOW_LID_CLEARANCE of lid from the route channel's corner arcs, the outside edge,
    every screw countersink, and (for multi-port layouts) every adjacent SMP window.
    """
    reason = check_port_count(values)
    if reason:
        return reason

    extra = float(values.get(SMP_WINDOW_EXTRA_PARAM, DEFAULT_SMP_WINDOW_EXTRA))
    if extra < 0:
        return (f"smp_window_extra {_fmt(extra)} mm is negative: the window grows from the 5.1 mm "
                f"square by that much on each side, so it cannot be smaller than that")
    radius = float(values.get(SMP_WINDOW_RADIUS_PARAM, DEFAULT_SMP_WINDOW_RADIUS))
    if radius <= 0:
        return ("smp_window_radius must be above 0: the window corners are milled with a 1 mm end "
                "mill, and a zero radius is not cut (a SolidWorks fillet cannot be zero)")
    w = smp_window(values)
    half_side = min(w["length"], w["width"]) / 2.0
    if radius >= half_side:
        return (f"smp_window_radius {_fmt(radius)} mm is not less than half the window's side "
                f"({_fmt(half_side)} mm) -- reduce it")
    clear = smp_window_clearances(values)
    for part in ("corners", "ends", "sides"):
        if clear[part] < SMP_WINDOW_MIN_CLEARANCE - 1e-9:
            return (f"the SMP window is too small for the connector housing: it leaves {clear[part]:.3f} mm "
                    f"at the housing's {part}, under {_fmt(SMP_WINDOW_MIN_CLEARANCE)} mm -- raise "
                    f"smp_window_extra (now {_fmt(extra)} mm)")
    # The channel's end sits on the flat inner wall, between the corner arcs, which start at
    # z = hw - r. A channel wider than that leaves the wall too soon and runs into an arc.
    half_channel = values.get("route_width", 1.2) / 2.0
    if half_channel > w["hw"] - radius - SMP_WINDOW_LID_CLEARANCE:
        return (f"the route channel (route_width {_fmt(2 * half_channel)} mm) reaches the SMP window's corner "
                f"arcs, leaving under {_fmt(SMP_WINDOW_LID_CLEARANCE)} mm of lid -- reduce route_width or "
                f"smp_window_extra")
    from . import screws, smp

    countersink = screws.COUNTERSINK_DIAMETER / 2.0
    plan = screws.plan(values)
    port_count = smp.port_count_of(values)
    if port_count == 2:
        for u, v in (list(plan.positions) if plan is not None else []):
            gap = _window_gap(abs(u), abs(v), w) - countersink
            if gap < SMP_WINDOW_LID_CLEARANCE:
                return (f"the SMP window leaves {_fmt(gap)} mm to the screw countersink at ({_fmt(u)}, {_fmt(v)}) mm, "
                        f"under {_fmt(SMP_WINDOW_LID_CLEARANCE)} mm -- reduce smp_window_extra or screw_inset")
        edge = min(values.get("pcb_length", 50.0) / 2.0 - w["xo"], values.get("pcb_side", 25.0) / 2.0 - w["hw"])
        if edge < SMP_WINDOW_LID_CLEARANCE:
            return (f"the SMP window leaves {_fmt(edge)} mm of lid to the outside edge, under "
                    f"{_fmt(SMP_WINDOW_LID_CLEARANCE)} mm -- reduce smp_window_extra")
        return None

    half_l = values.get("pcb_length", 50.0) / 2.0
    half_s = values.get("pcb_side", 25.0) / 2.0
    windows = smp.smp_windows(values)

    for win in windows:
        if plan is not None:
            for u, v in plan.positions:
                gap = _rrect_point_gap(u, v, win) - countersink
                if gap < SMP_WINDOW_LID_CLEARANCE - 1e-9:
                    return (
                        f"SMP window {win['designator']} (side {win['side']}) leaves {gap:.3f} mm to the "
                        f"screw countersink at ({_fmt(u)}, {_fmt(v)}) mm, under "
                        f"{_fmt(SMP_WINDOW_LID_CLEARANCE)} mm -- enlarge pcb_length/pcb_side, reduce "
                        f"port_pitch, smp_window_extra or screw_inset"
                    )
        edge = min(half_l - win["x1"], win["x0"] + half_l, half_s - win["y1"], win["y0"] + half_s)
        if edge < SMP_WINDOW_LID_CLEARANCE - 1e-9:
            return (
                f"SMP window {win['designator']} (side {win['side']}) leaves {edge:.3f} mm of lid to the "
                f"board edge, under {_fmt(SMP_WINDOW_LID_CLEARANCE)} mm -- enlarge pcb_length/pcb_side, "
                f"adjust port_space or port_pitch, or reduce smp_window_extra"
            )
        if not parameter_meta.is_bare_board(values):
            is_x = win["side"] in ("-x", "+x")
            chip_half_n = values.get("chip_length" if is_x else "chip_side", 6.3) / 2.0
            pocket_edge = chip_half_n + values.get("bonding_clearence", 0.6)
            if win["xi"] <= pocket_edge + 1e-9:
                axis_param = "pcb_length" if is_x else "pcb_side"
                return (
                    f"SMP window {win['designator']} (side {win['side']}) inner wall at {win['xi']:.3f} mm "
                    f"reaches the chip pocket at {pocket_edge:.3f} mm -- enlarge {axis_param}, reduce "
                    f"port_space, bonding_clearence or smp_window_extra"
                )

    for i in range(len(windows)):
        for j in range(i + 1, len(windows)):
            wi, wj = windows[i], windows[j]
            gap = _rrect_pair_gap(wi, wj)
            if gap < SMP_WINDOW_LID_CLEARANCE - 1e-9:
                if wi["side"] == wj["side"]:
                    return (
                        f"adjacent SMP windows {wi['designator']} and {wj['designator']} on side "
                        f"{wi['side']} leave only {gap:.3f} mm of lid between them, under "
                        f"{_fmt(SMP_WINDOW_LID_CLEARANCE)} mm -- raise port_pitch or reduce smp_window_extra"
                    )
                return (
                    f"SMP windows {wi['designator']} ({wi['side']}) and {wj['designator']} ({wj['side']}) "
                    f"leave only {gap:.3f} mm of lid between them, under {_fmt(SMP_WINDOW_LID_CLEARANCE)} mm "
                    f"-- enlarge pcb_length/pcb_side, reduce port_pitch, port_space or smp_window_extra"
                )
    return None


def check_multiport_layout(values: Dict[str, float], gap: float) -> Optional[str]:
    """2D layout clearances specific to 4-sided multi-port boards (port_count > 2):
    launch-to-finger/fanout room on all 4 sides, pairwise SMP PCB ground-land
    clearances, pairwise fanout trace clearances, and trace-vs-die-opening clearances."""
    from . import cavity as cavity_plan, smp

    reason = check_port_count(values)
    if reason:
        return reason
    if smp.port_count_of(values) == 2:
        return None

    ports = smp.port_layout(values)
    bare = parameter_meta.is_bare_board(values)
    trace = float(values.get("cpw_trace_width", 0.2))
    port_space = float(values.get("port_space", 6.0))
    bonding_clear = float(values.get("bonding_clearence", 0.6))
    cav_clear = float(values.get("cavity_clearance", 0.1))
    launch_clear = launch_clearance(values)
    span = finger_offset(bonding_clear, cav_clear)
    half_l = float(values.get("pcb_length", 50.0)) / 2.0
    half_s = float(values.get("pcb_side", 25.0)) / 2.0

    # 1. Per-port normal room: launch vs centre (bare) or bond finger & fanout (chip).
    for port in ports:
        is_x = port.side in ("-x", "+x")
        axis_param = "pcb_length" if is_x else "pcb_side"
        half_n = half_l if is_x else half_s
        launch_inner = smp.launch_inner_edge(half_n, port_space)
        if bare:
            if launch_inner <= 0.0:
                return (
                    f"SMP launch {port.designator} on side {port.side} reaches past the middle of "
                    f"the board -- enlarge {axis_param}, or move connectors out with port_space"
                )
            continue

        chip_half_n = float(values.get("chip_length" if is_x else "chip_side", 6.3)) / 2.0
        finger_n = chip_half_n + span
        n_hi = launch_inner - launch_clear
        if finger_n >= n_hi:
            return (
                f"on side {port.side}, the bond fingers reach {_fmt(finger_n)} mm but SMP launch "
                f"{port.designator} starts at {_fmt(n_hi)} mm -- enlarge {axis_param}, reduce "
                f"bonding_clearence, or move connectors out with port_space"
            )
        t_launch = port.y if is_x else port.x
        t_chip = port.chip_pad_y if is_x else port.chip_pad_x
        dt = abs(t_launch - t_chip)
        if dt > 1e-9:
            n_lo = chip_half_n + bonding_clear
            avail = n_hi - n_lo
            min_jog_band = trace + 2.0 * gap
            if avail < min_jog_band - 1e-9:
                return (
                    f"on side {port.side}, only {avail:.3f} mm is free between the chip bonding "
                    f"clearance ({n_lo:.3f} mm) and SMP launch {port.designator} ({n_hi:.3f} mm) "
                    f"for the CPW fanout (needs at least {min_jog_band:.3f} mm) -- enlarge "
                    f"{axis_param}, reduce port_space or bonding_clearence, or adjust port_pitch"
                )

    # 2. Pairwise SMP PCB ground lands (5.2 x 5.2 mm squares) must not overlap.
    land_half = smp.GROUND_LAND_HALF
    for i in range(len(ports)):
        for j in range(i + 1, len(ports)):
            pa, pb = ports[i], ports[j]
            dx = max(abs(pa.x - pb.x) - 2.0 * land_half, 0.0)
            dy = max(abs(pa.y - pb.y) - 2.0 * land_half, 0.0)
            land_gap = math.hypot(dx, dy)
            if land_gap < MIN_CPW_GAP - 1e-9:
                return (
                    f"SMP footprints {pa.designator} ({pa.side}) and {pb.designator} ({pb.side}) "
                    f"are only {land_gap:.3f} mm apart, under {_fmt(MIN_CPW_GAP)} mm -- enlarge "
                    f"pcb_length/pcb_side, raise port_pitch, or reduce port_space"
                )

    # 3. Pairwise fanout CPW trace separation (2D segment-to-segment distance).
    min_trace_sep = trace + 2.0 * gap + MIN_CPW_GAP
    for i in range(len(ports)):
        for j in range(i + 1, len(ports)):
            pa, pb = ports[i], ports[j]
            pts_a, pts_b = pa.fanout_waypoints, pb.fanout_waypoints
            best = math.inf
            for a1, a2 in zip(pts_a, pts_a[1:]):
                for b1, b2 in zip(pts_b, pts_b[1:]):
                    best = min(best, _segment_segment_distance(a1, a2, b1, b2))
            if best < min_trace_sep - 1e-9:
                return (
                    f"CPW fanout traces of {pa.designator} ({pa.side}) and {pb.designator} "
                    f"({pb.side}) come within {best:.3f} mm (centre-to-centre), under the "
                    f"{min_trace_sep:.3f} mm needed for trace + gaps -- enlarge pcb_length/pcb_side, "
                    f"raise port_pitch, or reduce port_space"
                )

    # 4. No fanout trace segment may cut into the interior of the die opening.
    if not bare:
        opening = cavity_plan.plan(values)
        eps = 1e-4
        if opening.half_length > eps and opening.half_side > eps:
            ox0, ox1 = -(opening.half_length - eps), opening.half_length - eps
            oy0, oy1 = -(opening.half_side - eps), opening.half_side - eps
            for port in ports:
                pts = port.fanout_waypoints
                for a, b in zip(pts, pts[1:]):
                    if _segment_box_distance(a, b, ox0, oy0, ox1, oy1) == 0.0:
                        return (
                            f"CPW fanout trace of {port.designator} ({port.side}) cuts across the "
                            f"die opening -- enlarge pcb_length/pcb_side or reduce port_space"
                        )
    return None


def check_cavity_corners(values: Dict[str, float], wall_gap: float = PCB_WALL_GAP) -> Optional[str]:
    """Why the box cavity's corners cannot be built, or None if they can.

    Applies to every combination, the bare board included: the box has its
    cavity whether or not there is a die. The PCB's own corner radius is
    `pcb_corner_radius` where the equations file has one, and the cavity
    radius where it does not (its default).
    """
    radius = float(values.get(CAVITY_RADIUS_PARAM, DEFAULT_CAVITY_RADIUS))
    if radius <= 0:
        return ("cavity_corner_radius must be above 0: the box cavity is milled with a fillet at "
                "each inside corner, and a fillet cannot have zero radius (a square cavity is not "
                "built). A 1 mm end mill cuts corners of 1 mm radius or more")
    half_side = min(values.get("pcb_length", 50.0), values.get("pcb_side", 25.0)) / 2.0
    if radius >= half_side:
        return (f"cavity_corner_radius {_fmt(radius)} mm is not less than half the cavity's smaller "
                f"side ({_fmt(half_side)} mm) -- reduce it")
    pcb_radius = float(values.get(PCB_RADIUS_PARAM, radius))
    pcb_half_side = min(values.get("pcb_length", 50.0), values.get("pcb_side", 25.0)) / 2.0
    if pcb_radius >= pcb_half_side:
        return (f"{parameter_meta.label_for(PCB_RADIUS_PARAM)} {_fmt(pcb_radius)} mm is not less "
                f"than half the PCB's smaller side ({_fmt(pcb_half_side)} mm) -- reduce it")
    floor = pcb_corner_floor(radius, wall_gap)
    if pcb_radius < floor - PCB_RADIUS_TOLERANCE:
        return (f"{parameter_meta.label_for(PCB_RADIUS_PARAM)} {_fmt(pcb_radius)} mm is under the "
                f"{_fmt(floor)} mm the {_fmt(radius)} mm cavity corner needs: the PCB's sharp-cornered "
                f"edge would poke into the cavity's rounded corner -- raise pcb_corner_radius to at "
                f"least {_fmt(floor)} mm, or reduce cavity_corner_radius")
    return None


# --- the recess under the die, and the vents ---------------------------------
#
# The board's bottom copper has a hole the size of the die's opening, blind or
# through (`cavity.Cavity.cuts_bottom_copper`, `copper_geometry.clear_cavity_area`),
# so a pedestal recess under the die lies under that hole and no copper is drawn
# over it. Two recesses cannot be closed that way and are refused: one on a bare
# board, whose bottom copper is whole (a sealed air void under the ground plane),
# and one wider than the hole, which would leave copper over air at its edge. AEDT
# imports the box unchanged, so neither can be closed with a skin of box metal.
# Vents are refused in every run: simulations stay vent-free (VENTING.md).

VENTS_REFUSAL = ("Vents are cut after manufacturing and simulations stay vent-free: "
                 "untick vents_on")


def check_recess_copper(values: Dict[str, float]) -> Optional[str]:
    """Why a pedestal recess under the die cannot be built on this combination, or None.

    The rule is the copper cut's own decision (`cavity.Cavity.cuts_bottom_copper`),
    not a copy of the thickness comparison. Run where a run is created, for every
    combination (`run_manager.geometry_refusal`), and checked against a parent's own
    values for a refinement or field image (`companion`).
    """
    from . import cavity as cavity_plan

    depth = values.get("pedestal_depth", 0.0)
    if depth <= 0:
        return None
    opening = cavity_plan.plan(values)
    if opening.cuts_bottom_copper:
        return _recess_wider_than_hole(values, opening)
    return (f"pedestal_depth {_fmt(depth)} mm on a bare board (no_chip): a bare board has no die "
            f"opening, so its whole bottom copper lies over the recess as a sealed air void under "
            f"the ground plane -- set pedestal_depth to 0 (a thicker board does not help without an "
            f"opening)")


def _recess_wider_than_hole(values: Dict[str, float], opening) -> Optional[str]:
    """A recess under a die must lie inside the hole in the copper, or copper overhangs it."""
    from . import pedestal

    width = pedestal.recess_size(values)
    hole = 2.0 * min(opening.half_length, opening.half_side)
    if width <= hole + 1e-9:
        return None
    name = "pedestal_diameter" if pedestal.shape(values) == pedestal.CIRCLE else "pedestal_size"
    return (f"{name} {_fmt(width)} mm is wider than the die's opening ({_fmt(hole)} mm): the bottom "
            f"copper has a hole only as big as the opening, so copper would lie over the edge of the "
            f"recess with air under it -- reduce {name}, or widen the opening with cavity_clearance")


def check_vents(values: Dict[str, float]) -> Optional[str]:
    """Why a combination with vents cannot be built, or None.

    Vents are cut in the box after manufacturing, and the simulations stay vent-free:
    the model cuts no groove and adds no skin, and AEDT refuses a groove under the
    bottom copper. So a combination with `vents_on` set is refused, whatever its copper.
    """
    if float(values.get(parameter_meta.VENTS_PARAM, 0.0)) > 0.5:
        return VENTS_REFUSAL
    return None


def check_layout(values: Dict[str, float], mat_pcb: Optional[str] = None,
                 mat_chip: Optional[str] = None) -> Optional[str]:
    """Why this combination's layout cannot be built, or None if it can.

    `mat_pcb` is the run's PCB material: the CPW gap is solved from its
    permittivity, so a check made with another one refuses boards that can be
    built and accepts ones that cannot. Left out, it is the default RO3003.
    `mat_chip` is the die's, likewise (default silicon).

    The gap is solved for the line under the lid (`lid_cover`), so a relief
    channel too shallow to reach 50 ohm, or too narrow to hold the CPW with
    its walls clear of the slots, is refused here too.

    Returns a sentence naming the parameter to change, in the same style
    as the other checks in this module.
    """
    def get(name: str, default: float = 0.0) -> float:
        return values.get(name, default)

    reason = check_port_count(values)
    if reason:
        return reason

    trace = get("cpw_trace_width")
    if trace <= 0:
        return "cpw_trace_width must be positive"

    half_side = get("pcb_side") / 2.0
    half_length = get("pcb_length") / 2.0
    via_dia = get("via_diameter")

    # Already checked when the run was created. Checked again here so
    # a run from before that check, or a combination that reaches the
    # generator some other way, still cannot quietly build a sparse grid.
    reason = check_via_grid(values)
    if reason:
        return reason

    # The lid sits directly on the board's top copper, and the relief channel
    # it has over the trace (route_width wide) is all that keeps it off the
    # trace. A channel no wider than the trace puts the lid's walls on the
    # trace's edges, which shorts the line to the box: the model solves, and
    # reads as a line with no transmission (S11 0 dB, S21 -90 dB at 2 GHz).
    route_width = get("route_width")
    if route_width and route_width < trace + ROUTE_MARGIN:
        return (
            f"the lid's relief channel is route_width = {_fmt(route_width)} mm wide but the trace is "
            f"{_fmt(trace)} mm: with less than {_fmt(ROUTE_MARGIN)} mm to spare the lid lands on the "
            f"trace edges and shorts it -- raise route_width to at least "
            f"{_fmt(trace + ROUTE_MARGIN)} mm or narrow cpw_trace_width"
        )
    relief = values.get("route_clearence")
    if route_width and relief is not None and relief <= 0:
        return (
            f"the lid's relief is route_clearence = {_fmt(relief)} mm deep: the lid would rest on the "
            f"trace and short it -- give the relief a depth (a few hundred um; the 50 ohm solve says "
            f"how much it needs)"
        )

    # The CPW gap is solved rather than drawn, so the first thing that
    # can fail is the solve itself: too wide a trace over a thin
    # substrate is microstrip-dominated and cannot reach 50 ohm at any
    # gap. Better to say so here than to let the solver raise mid-sweep.
    #
    # The lid is part of the line: the solve takes the channel's depth as the
    # ceiling over the trace, and refuses a channel that is too shallow to
    # reach 50 ohm or too narrow for the CPW it comes to.
    from . import cpw

    try:
        gap = cpw.solve_gap_for_z0(
            trace_width=trace,
            substrate_height=get("pcb_width", 0.381),
            eps_r=cpw.permittivity_of(mat_pcb or "Rogers RO3003 (tm)"),
            conductor_thickness=get("copper_thickness"),
            **lid_cover(values),
        )
    except cpw.ReliefChannelError as exc:
        return _relief_reason(exc, values)
    except ValueError as exc:
        return f"no 50 ohm geometry for this trace width: {exc}"
    if gap < MIN_CPW_GAP:
        return (
            f"the 50 ohm CPW gap for a {_fmt(trace)} mm trace on this substrate is only "
            f"{gap * 1000.0:.0f} um, under the {_fmt(MIN_CPW_GAP * 1000.0)} um minimum (AEDT could not "
            f"unite the copper of a board with a 94 um gap, and one with 86 um did not transmit; it "
            f"is also below what most fabs etch) -- "
            f"widen cpw_trace_width"
        )

    reason = check_launch_clearance(values, gap)
    if reason:
        return reason

    # The fence sits outside the gap, and needs its own diameter of room
    # before the board edge -- plus via_edge_clearance (falling back to
    # via_min_spacing for older runs), because the generator keeps a via
    # that far from the routed board edge. The fence is the first row of
    # the lattice every other via is laid out from, so a board it does
    # not fit on gets no vias at all, not a short fence.
    edge_clr = values.get("via_edge_clearance", get("via_min_spacing"))
    fence_edge = trace / 2.0 + gap + get("via_gnd_clearance") + via_dia + edge_clr
    if not parameter_meta.vias_are_off(values) and fence_edge - VIA_GAP_TOLERANCE > half_side:
        return (
            f"the via fence needs {_fmt(fence_edge)} mm either side of the centre line "
            f"(including via_edge_clearance to the board edge) but only {_fmt(half_side)} mm "
            f"is available -- reduce via_diameter, via_gnd_clearance, via_edge_clearance or "
            f"cpw_trace_width, or widen pcb_side"
        )

    # Checked once the board's own gap is known, ahead of the die's rules:
    # a screw that cannot fit is a plainer thing to be told than the
    # die-and-bonds arithmetic after it.
    reason = check_screws(values, gap) if not parameter_meta.is_bare_board(values) else None
    if reason:
        return reason
    from . import venting
    reason = venting.check(values)
    if reason:
        return reason

    # The box cavity's rounded corners, and the PCB's corners that have to
    # fit inside them. Before the bare-board return below: the cavity is
    # there with or without a die (see check_cavity_corners).
    reason = check_cavity_corners(values)
    if reason:
        return reason
    # The lid's SMP windows hold the connector housing and keep clear of the channel, the edge
    # and the screws.
    reason = check_smp_window(values)
    if reason:
        return reason

    # A bare board has no die: no opening, no bond fingers and nothing
    # to keep clear of them, so the room a die would need is not asked
    # for. The connector launch still has to fit on the board.
    if parameter_meta.is_bare_board(values):
        from . import smp

        if smp.port_count_of(values) == 2:
            if smp.launch_inner_edge(half_length, get("port_space")) <= 0.0:
                return (
                    "the SMP launch reaches past the middle of the board -- lengthen "
                    "pcb_length, or move the connectors out with port_space"
                )
        else:
            reason = check_multiport_layout(values, gap)
            if reason:
                return reason
        # A bare board's recess is refused when its run is made (see
        # check_recess_copper); its shape and size are checked here as for a die board.
        reason = pedestal.check(values)
        if reason:
            return reason
        return check_screws(values, gap)

    # The die's own line. Its gap is solved on the silicon, for its own trace
    # (`chip_trace_width`): a trace that is a CPW on the board can be no CPW at
    # all on a 0.381 mm die, where 0.4 mm of trace levels off just over 50
    # ohm and the old solve put the ground 29 mm away. And the ground bonds
    # land beside the gap, on copper, so the die has to have the room.
    reason = check_chip_line(values, mat_chip, board_gap=gap)
    if reason:
        return reason

    # The recess's rounded corners must fit its legs, and the legs must hold
    # the die clear of its play (see design/pedestal.py).
    reason = pedestal.check(values)
    if reason:
        return reason

    # The die's opening, which everything below has to keep out of. It
    # is cut larger than the die by cavity_clearance, so "clears the
    # die" and "clears the hole the die sits in" are no longer the same
    # statement -- and the second is the one that matters.
    from . import cavity as cavity_plan

    opening = cavity_plan.plan(values)

    if get("cavity_clearance") < 0:
        return (
            "cavity_clearance is negative, which would cut the opening SMALLER than "
            "the die -- there would be nowhere for it to go. Use 0 for an exact fit, "
            "or a positive value for the wiggle room a milled edge actually needs"
        )

    # The coplanar ground planes are each drawn as one region with the
    # opening stepped out of their inner edge. An opening reaching the
    # copper edge would cut a plane in two, which one region cannot be,
    # so the generator would fall back to leaving copper across the hole.
    if opening.half_side >= half_side:
        return (
            f"the die's opening reaches {_fmt(opening.half_side)} mm across the feedline "
            f"but the PCB only offers {_fmt(half_side)} mm -- reduce chip_side or "
            f"cavity_clearance, or widen pcb_side"
        )
    if opening.half_length >= half_length:
        return (
            f"the die's opening reaches {_fmt(opening.half_length)} mm along the feedline "
            f"but the PCB only offers {_fmt(half_length)} mm -- reduce chip_length or "
            f"cavity_clearance, or lengthen pcb_length"
        )

    # The bond fingers sit on the board, so they have to be clear of the
    # opening -- not merely clear of the die. `finger_offset` already
    # centres them between the opening and the lid's limit, so what is
    # left to check is whether that gap was ever wide enough for the pad
    # in the first place. On 2-port boards a pad is bond_pad_length across
    # at the feedline ends and bond_pad_width across along the sides; on
    # 4-sided multi-port boards every edge carries radially oriented pads
    # of bond_pad_length across the opening.
    from . import smp

    port_count = smp.port_count_of(values)
    side_pad = get("bond_pad_width") if port_count == 2 else get("bond_pad_length")
    side_pad_name = "bond_pad_width" if port_count == 2 else "bond_pad_length"
    for span, pad, extent, axis, pad_name in (
        (get("chip_length") / 2.0, get("bond_pad_length"),
         opening.half_length, "along the feedline", "bond_pad_length"),
        (get("chip_side") / 2.0, side_pad,
         opening.half_side, "across the feedline", side_pad_name),
    ):
        offset = finger_offset(get("bonding_clearence"), get("cavity_clearance"))
        finger_inner = span + offset - pad / 2.0
        if finger_inner <= extent:
            return (
                f"the bond fingers reach in to {_fmt(finger_inner)} mm {axis}, but the "
                f"die's opening already extends to {_fmt(extent)} mm, so they would hang "
                f"over it -- there is only {_fmt(get('bonding_clearence') - get('cavity_clearance'))} "
                f"mm of board between the opening and the lid's limit and the pad is "
                f"{_fmt(pad)} mm, so bonding_clearence wants to be more than "
                f"{_fmt(pad + get('cavity_clearance'))} mm here; increase it, or reduce "
                f"cavity_clearance or {pad_name}"
            )

    # Bond fingers sit between the die and the launch, and must not run
    # into either. The launch extent comes from the connector's own land
    # pattern, not from port_length -- that parameter describes the
    # aperture in the box wall, not this footprint.
    if port_count == 2:
        finger_x = (get("chip_length") / 2.0
                    + finger_offset(get("bonding_clearence"), get("cavity_clearance")))
        # The ground keep-out round the signal pad reaches launch_clearance past it.
        launch_inner = smp.launch_inner_edge(half_length, get("port_space")) - launch_clearance(values)
        if finger_x >= launch_inner:
            return (
                f"the bond fingers reach {_fmt(finger_x)} mm but the SMP launch starts at "
                f"{_fmt(launch_inner)} mm -- reduce bonding_clearence, or move the "
                f"connector out with port_space"
            )
    else:
        reason = check_multiport_layout(values, gap)
        if reason:
            return reason

    # The die-side bond lands at chip_length/2 - bond_pad_length (see
    # bonds.layout). The die's own copper stops CHIP_COPPER_INSET short
    # of the edge -- see GenerateFromParams.pas's ChipCopperInset, which
    # this must match -- so a bond_pad_length smaller than that inset
    # would land the wire on bare substrate rather than on copper.
    if get("bond_pad_length") <= CHIP_COPPER_INSET:
        return (
            f"bond_pad_length ({_fmt(get('bond_pad_length'))} mm) is not larger than the "
            f"{_fmt(CHIP_COPPER_INSET)} mm the die's own copper is pulled back from its edge "
            f"-- the bond would land on bare substrate instead of on copper. Increase "
            f"bond_pad_length"
        )

    return None

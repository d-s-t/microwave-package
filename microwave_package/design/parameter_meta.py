"""
How each sweep parameter is presented in the web UI: a readable name, a
unit, the order and grouping it appears in, and -- for the sub-millimetre
ones -- the conversion between what you type and what the model stores.

The equation-file names and their millimetre values are the source of
truth everywhere else. Nothing here changes the geometry: SolidWorks
always reads and writes millimetres, exactly as `base_parts/default.txt`
holds them. Micrometres exist only at the edges of the system -- the
form, the combination ids, and the results table -- because 0.381 is a
worse thing to read and type than 381.

To rename or regroup something, edit LABELS and GROUPS. The keys are
equation-file names and must keep matching `base_parts/default.txt` (and
the drawing named after each one in `base_parts/parameters_visual/`).
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

# Equation-file name -> what the web UI calls it.
LABELS: Dict[str, str] = {
    # cavity and chip
    "pcb_length": "PCB length (along feedline)",
    "pcb_side": "PCB width (across feedline)",
    "chip_length": "Chip length (along feedline)",
    "chip_side": "Chip width (across feedline)",
    "pcb_width": "PCB thickness",
    "chip_width": "Chip thickness",
    "cavity_clearance": "Cavity clearance to chip",
    "pedestal_depth": "Pedestal depth",
    # ports and clearances
    "port_count": "Number of ports",
    "port_length": "Port length",
    "port_width": "Port width",
    "port_space": "Port distance from edge",
    "port_pitch": "Port pitch (same edge)",
    "chip_leg": "Chip support leg height",
    "pedestal_size": "Pedestal recess size (square side)",
    "pedestal_diameter": "Pedestal recess diameter (circle)",
    "pedestal_shape": "Pedestal recess shape (0 square, 1 circle)",
    "pedestal_corner_radius": "Pedestal recess corner radius (square)",
    "chip_pocket_radius": "Chip window corner radius (lid)",
    "smp_window_extra": "SMP window growth per side (lid)",
    "smp_window_radius": "SMP window corner radius (lid)",
    "bonding_clearence": "Wire-bond clearance",
    "route_width": "Lid relief width",
    "route_clearence": "Lid relief depth",
    "route_chip_clearence": "Lid relief clearance to chip",
    # additional
    "wall_width": "Box wall thickness",
    "cavity_corner_radius": "Box cavity corner radius",
    "pcb_corner_radius": "PCB corner radius",
    "wing_length": "Mounting wing length",
    "wing_width": "Mounting wing width",
    # transmission line, shielding and bonds
    "cpw_trace_width": "CPW trace width",
    "chip_trace_width": "Chip CPW trace width",
    "chip_taper_length": "Chip taper length (0 = none)",
    "chip_pad_trace_width": "Chip trace width at the bond pads",
    "chip_pad_section": "Chip pad-width section length",
    "vias_off": "Vias off (no vias at all)",
    "via_diameter": "Via diameter",
    "via_max_spacing": "Shield fence via spacing",
    "via_stitch_spacing": "Ground stitching via spacing (0 = fence only)",
    "via_gnd_clearance": "Via fence setback from gap",
    "via_min_spacing": "Minimum via spacing",
    "via_edge_clearance": "Via clearance to board edge",
    "launch_clearance": "Ground clearance round the SMP pad",
    "launch_pad_width": "Launch signal pad width (0 = vendor's)",
    "launch_pad_length": "Launch signal pad length (0 = vendor's)",
    "launch_taper_length": "Launch taper length, pad to trace",
    "launch_void_radius": "Launch anti-pad void radius (0 = vendor's)",
    "launch_relief_depth": "Lid relief depth over the launch (0 = the line's)",
    "launch_bottom_cutout_radius": "Cutout radius in the bottom ground under the pad (0 = none)",
    "bond_pad_length": "Bond pad length",
    "bond_pad_width": "Bond pad width",
    "bond_pad_pitch": "Bond pad pitch",
    "bond_height": "Bond loop height",
    "bond_wire_diameter": "Bond wire diameter",
    # metallisation
    "copper_thickness": "PCB copper thickness",
    "chip_metal_thickness": "Chip metal thickness",
    "no_chip": "Bare board (no chip)",
    "screws_on": "Corner screws",
    "screw_inset": "Screw inset from PCB edge",
    "lid_width": "Lid thickness at the screws",
    "screw_length": "Screw length (0 = from the stack)",
    "screw_clearance_diameter": "Screw clearance hole (lid, PCB)",
    "screw_tap_diameter": "Screw tap-drill hole (box)",
    "screw_keepout_diameter": "Copper keep-out round the screw",
    "screw_engagement": "Thread engagement in the box floor",
    "vent_width": "Vent groove width",
    "vent_depth": "Vent groove depth (below the floor top)",
}

# Shown, typed, and reported in micrometres instead of millimetres.
# These are the sub-millimetre dimensions, where "381" beats "0.381".
MICRON_PARAMETERS = {
    "pcb_width", "chip_width", "route_clearence", "chip_leg",
    "copper_thickness", "chip_metal_thickness",
    "via_gnd_clearance", "via_min_spacing", "via_edge_clearance", "bond_wire_diameter", "cavity_clearance",
    "launch_clearance",
}

# Counts rather than lengths: no unit at all.
INTEGER_PARAMETERS = {"port_count", "pedestal_shape"}

# On/off flags in the equations file (a plain 0 or 1). The form gives
# these their own named control instead of a value-or-range box, so they
# are left out of the parameter groups below.

# The bare-board flag: 1 builds only the PCB and its connectors -- a CPW
# straight from one SMP to the other, with no die, opening, pedestal,
# bond pads or wire bonds. It is a plain on/off pinned for the whole
# run, never swept.
NO_CHIP_PARAM = "no_chip"

# The corner-screws flag: 1 adds four M2 countersunk screws at the PCB's
# corners, with their holes in the lid, the PCB and the box floor. A plain
# on/off pinned for the whole run, like no_chip. Its dimensions are swept
# like any other parameter -- see SCREW_GEOMETRY_PARAMETERS.
SCREWS_PARAM = "screws_on"

# The vents flag: 1 cuts the narrow grooves that let the pedestal recess and
# the screw bores breathe out of the box's side (see design.venting). A plain
# on/off pinned for the whole run; the groove's size is swept like any other.
VENTS_PARAM = "vents_on"

# The vias-off flag: 1 places no vias at all -- neither the CPW's shield fence
# nor the ground-plane stitching -- so the board's TDR or fields can be read
# without them. A plain on/off pinned for the whole run; the via_* parameters
# are then unused (and not checked).
VIAS_OFF_PARAM = "vias_off"

BOOLEAN_PARAMETERS = {NO_CHIP_PARAM, SCREWS_PARAM, VENTS_PARAM, VIAS_OFF_PARAM}

# The value each on/off flag is pinned to on every run that does not ask for
# it otherwise (the web form's untick, or a command line that names no
# switch). Pinned explicitly so no run's geometry depends on whatever the
# shared equations file happens to hold at the time -- see
# step_generation.check_baseline. Must equal the committed base_parts/default.txt
# (checked by tests/test_switch_pins.py).
# Vents are off: they are cut after the box is made (decided 2026-11-08).
SWITCH_PINS = {NO_CHIP_PARAM: 0.0, SCREWS_PARAM: 1.0, VENTS_PARAM: 0.0, VIAS_OFF_PARAM: 0.0}

# Parameters this project no longer has. The distortion option (no_distortion,
# and the distortion_radius / distortion_x / distortion_y geometry under it) and the
# optional SMP corner reliefs (smp_relief_on, smp_relief_radius, smp_relief_inset)
# were removed, so no run creates them any more. Old runs still store them in their
# config, state and results, so they are dropped on read (run_manager.Run.load,
# compare) and never reach the form, the sweep or a plot. Old folders and files
# are left as they were.
RETIRED_PARAMETERS = frozenset({
    "no_distortion", "distortion_radius", "distortion_x", "distortion_y",
    "smp_relief_on", "smp_relief_radius", "smp_relief_inset",
})


def is_retired(name: str) -> bool:
    return name in RETIRED_PARAMETERS

VENT_GEOMETRY_PARAMETERS = ["vent_width", "vent_depth"]

SCREW_GEOMETRY_PARAMETERS = [
    "screw_inset", "screw_clearance_diameter", "screw_tap_diameter",
    "screw_keepout_diameter", "screw_engagement", "screw_length",
]


def vias_are_off(values) -> bool:
    """Whether this combination's values ask for a board with no vias."""
    try:
        return float(values.get(VIAS_OFF_PARAM, 0)) > 0.5
    except (TypeError, ValueError):
        return False


def is_bare_board(values) -> bool:
    """Whether this combination's values ask for the board without a chip."""
    try:
        return float(values.get(NO_CHIP_PARAM, 0)) > 0.5
    except (TypeError, ValueError):
        return False

MILLIMETRE = "mm"
MICROMETRE = "µm"
MICRONS_PER_MM = 1000.0

# The order the form lists parameters in, and how they are split up. The
# first group is what actually moves the eigenmodes; the last is folded
# away behind a disclosure arrow because it never does.
GROUPS: List[dict] = [
    {
        "title": "Cavity and chip",
        "hint": "These set the resonant volume and how it is loaded -- the parameters "
                "that move the eigenmodes.",
        "collapsed": False,
        "names": [
            "pcb_length", "pcb_side",
            "chip_length", "chip_side",
            "pcb_width", "chip_width",
            "cavity_clearance",
            "pedestal_depth", "pedestal_size", "pedestal_diameter", "pedestal_shape",
        ],
    },
    {
        "title": "Ports and clearances",
        "hint": "Coupling apertures and the local features around the chip and the "
                "signal routes. The lid's relief channel (width and depth) is part of the "
                "CPW: the gap is solved for the line with the lid's ceiling over it, and a "
                "channel too shallow or too narrow for that line is refused.",
        "collapsed": False,
        "names": [
            "port_count", "port_length", "port_width", "port_space", "port_pitch",
            "chip_leg", "pedestal_corner_radius", "chip_pocket_radius", "smp_window_extra", "smp_window_radius",
            "bonding_clearence",
            "route_width", "route_clearence", "route_chip_clearence",
        ],
    },
    {
        "title": "Transmission line and shielding",
        "hint": "The CPW itself, the vias that shield its fence and stitch the ground planes "
                "elsewhere, and the bonds across to the chip. The CPW gap is absent on purpose: "
                "it is solved for 50 ohm from the trace width, substrate, copper thickness and "
                "the lid's relief depth rather than typed.",
        "collapsed": False,
        "names": [
            "cpw_trace_width", "chip_trace_width",
            "chip_taper_length", "chip_pad_trace_width", "chip_pad_section",
            "via_diameter", "via_max_spacing", "via_stitch_spacing", "via_gnd_clearance",
            "via_min_spacing", "via_edge_clearance",
            "launch_clearance",
            "bond_pad_length", "bond_pad_width", "bond_pad_pitch",
            "bond_height", "bond_wire_diameter",
        ],
    },
    {
        "title": "Launch study (LaunchStudy runs only)",
        "hint": "Levers of the SMP launch that the launch study draws itself: the signal pad, a "
                "taper from the pad to the trace, the radius of the void in the top ground round "
                "the connector, and a deeper lid relief over the launch. The package's own board "
                "does not read them. A pad or void other than the vendor's footprint is a custom "
                "footprint. 0 means the vendor's (or, for the relief, the line's).",
        "collapsed": True,
        "names": [
            "launch_pad_width", "launch_pad_length", "launch_taper_length",
            "launch_void_radius", "launch_relief_depth", "launch_bottom_cutout_radius",
        ],
    },
    {
        "title": "Metallisation",
        "hint": "Conductor thicknesses. These matter more than they look: 35 um of copper "
                "across a ~100 um gap pulls the CPW impedance down by about 10 ohm, "
                "which is why the 50 ohm gap is solved with the thickness rather than "
                "without it.",
        "collapsed": False,
        "names": ["copper_thickness", "chip_metal_thickness"],
    },
    {
        "title": "Additional parameters",
        "hint": "Mechanical features and margins that do not affect the interior fields.",
        "collapsed": True,
        "names": ["wall_width", "cavity_corner_radius", "pcb_corner_radius", "lid_width", "wing_length", "wing_width"],
    },
    {
        "title": "Corner screws",
        "hint": "The four M2 countersunk screws at the PCB corners and the holes for them. "
                "Only used when the Corner screws box above is ticked.",
        "collapsed": True,
        "names": SCREW_GEOMETRY_PARAMETERS,
    },
    {
        "title": "Vent grooves",
        "hint": "The narrow grooves in the box floor that let trapped air out to the box's "
                "side (the pedestal recess, the screw bores). Far below cutoff, below the "
                "board's ground plane. Only used when Vent grooves is ticked.",
        "collapsed": True,
        "names": VENT_GEOMETRY_PARAMETERS,
    },
]

def label_for(name: str) -> str:
    """The UI name for a parameter, falling back to the raw name so a
    parameter added to the equations file still shows up (unlabelled)
    instead of disappearing from the form."""
    return LABELS.get(name, name)


def is_micron(name: str) -> bool:
    return name in MICRON_PARAMETERS


def is_integer(name: str) -> bool:
    """Whether the displayed value is a whole number: counts and boolean
    flags always, and micrometres because that is the point of using them."""
    return name in INTEGER_PARAMETERS or name in BOOLEAN_PARAMETERS or is_micron(name)


def unit_for(name: str) -> Optional[str]:
    if name in INTEGER_PARAMETERS or name in BOOLEAN_PARAMETERS:
        return None
    return MICROMETRE if is_micron(name) else MILLIMETRE


def to_display(name: str, value):
    """Millimetres (what the model holds) -> what the UI shows."""
    if value is None:
        return None
    return float(value) * MICRONS_PER_MM if is_micron(name) else float(value)


def to_model(name: str, value):
    """What the UI shows -> millimetres (what the model holds)."""
    if value is None:
        return None
    return float(value) / MICRONS_PER_MM if is_micron(name) else float(value)


def _render(name: str, display_value: float) -> str:
    """Whole numbers where the parameter calls for them, but never at the
    cost of the actual value: 0.3815 mm still reads as 381.5 rather than
    being silently rounded to 382."""
    if is_integer(name) and abs(display_value - round(display_value)) < 1e-9:
        return str(int(round(display_value)))
    return f"{display_value:g}"


def format_value(name: str, value) -> str:
    """Render a millimetre value the way this parameter should read."""
    if value is None:
        return ""
    try:
        return _render(name, to_display(name, value))
    except (TypeError, ValueError):
        return str(value)


def combo_id_value(name: str, value) -> str:
    """The value as it appears in a combination id / folder name.

    Micrometre parameters carry a `um` suffix: a bare "381" sitting next
    to "pcb_length-40" would read as millimetres months later.
    """
    text = format_value(name, value)
    return f"{text}um" if is_micron(name) else text


def combo_id_part(name: str, value) -> str:
    """One parameter's filesystem-safe piece of a combination id.

    Usually `name-value` (e.g. "pcb_length-40", "chip_width-381um").
    """
    safe_name = re.sub(r"[^A-Za-z0-9_]+", "_", name)
    safe_value = re.sub(r"[^A-Za-z0-9.]+", "_", combo_id_value(name, value))
    return f"{safe_name}-{safe_value}"


def column_name(name: str) -> str:
    """Results-table column for a parameter, tagged with its unit when
    that is not the millimetres the rest of the pipeline uses."""
    return f"{name}_um" if is_micron(name) else name


# A parameter whose numbers are choices: what each number is called, so a
# filter or a plot offers "square" and "circle", not 0 and 1.
VALUE_NAMES = {"pedestal_shape": {0: "square", 1: "circle"}}
_PLAIN_LABELS = {"pedestal_shape": "Pedestal recess shape"}


def value_name(name: str, value) -> Optional[str]:
    """What a choice parameter's value is called, or None for any other parameter."""
    try:
        return VALUE_NAMES.get(name, {}).get(int(round(float(value))))
    except (TypeError, ValueError):
        return None


def axis_label(name: str) -> str:
    if name in _PLAIN_LABELS:  # the numbers are named wherever they are shown
        return _PLAIN_LABELS[name]
    unit = unit_for(name)
    return f"{label_for(name)} ({unit})" if unit else label_for(name)


def grouped(names) -> List[dict]:
    """The parameters that exist, in display order and split into groups.

    Anything in the equations file that GROUPS does not mention is added
    to the last group, so a newly added parameter is still reachable in
    the form rather than silently missing. Two kinds are left out here
    because the form gives them their own place: boolean flags (see
    BOOLEAN_PARAMETERS), which get a named control rather than a
    value-or-range box.
    """
    remaining = [n for n in names if n not in BOOLEAN_PARAMETERS and not is_retired(n)]
    result = []
    for group in GROUPS:
        present = [n for n in group["names"] if n in remaining]
        for n in present:
            remaining.remove(n)
        result.append({**group, "names": present})
    if remaining and result:
        result[-1]["names"] = result[-1]["names"] + remaining
    return [g for g in result if g["names"]]

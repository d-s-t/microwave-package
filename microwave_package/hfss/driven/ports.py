"""
Where a driven run's two ports go, and how they are made.

An eigenmode run has no ports at all -- it is source-free. A driven run
has to be told where the signal enters and leaves, and that choice is not
a detail: it fixes the reference plane, and an S11 referenced at the
connector is a different number from an S11 referenced at the CPW. So the
run picks where, and this module builds it: the two below, plus `bonds` and
`chip`. `bonds` is the `launch` kind of lumped port moved in to just outboard
of the wire bonds, on the PCB. `chip` is a pair of gap ports across the die's
CPW, trace to coplanar ground, inboard of the bonds.

**`connector`** -- a wave port across the SMP's air bore, just above the
bead. `github.com/d-s-t/wr-smp-connector` reconstructs the bead as a
Ø0.9 mm centre post inside a Ø4.4 mm LCP insulator (50.2 ohm, the
datasheet's number), topped by a short Ø2.0 mm air bore around the
Ø0.6 mm pin. The bead's own top face is not a coax cross-section -- it
is the step from the Ø4.4 insulator to the Ø2.0 bore, split into several
faces -- so the port goes in the bore instead, which is a plain air coax
(about 72 ohm, renormalised to the port impedance). Everything from
there down -- the bead, SMD tab, land pattern, CPW -- is inside the
measurement.

The connector stands well above the box, whose vacuum stops at its
ceiling, so the bore is not otherwise in the model: `_bore_section`
adds the short air section between the bead and the port, and closes it
with a thin PEC annulus, because a wave port has to be on the outside
of the solved region. The empty barrel above stays out of the solve: it
is the unmated stub a real measurement has a plug in, and its
resonances would be an artefact of the model, not something the bench
sees.

**`launch`** -- a lumped port under the CPW trace, spanning the substrate
from the backing ground plane up to the trace, placed just inboard of
where the land pattern stops (`smp.launch_inner_edge`). The connector and
its launch are outboard of it.

**Every plane but `connector` terminates the connectors.** Each one still
gets its bore and a wave port, named `connector_load_a`/`_b`, which is
not one of the run's two ports: an S-matrix is defined with every other
port terminated in its own impedance, so the S21 between the run's ports
is measured with both connectors matched -- as a VNA or a load leaves
them on the bench. Without it the bead's top face, which stands above the
model's air, is the model's outer boundary, and HFSS makes an outer
boundary a perfect conductor: it shorted each pin to its shell, and the
line to ground. A chip-plane run saw that short as S11 = 0 dB and S21 =
-30 dB at 0.1 GHz.

**A lumped or gap port is a tap, not an end.** The line is not cut at
it: it runs on past each port to the terminated connector. At low
frequency that is four matched branches meeting at one node, so the run's
S11 and S21 both start at -1/2 and +1/2 -- -6 dB each -- however good
the line is, and the rest of the band is read against that. (A chip run
gave -0.503 and +0.497 at 0.1 GHz.) What these planes are for is
comparing where features come from: a notch the connector plane shows and
the chip plane does not is made outside the die.

No option changes the board. The connectors are placed either way and
the cavity is the same cavity; beyond the excitation, the only difference
is which bore ports are reported and which are terminations. An eigenmode
run has no ports at all, so its optional connector termination
(`connector_termination_ohm`) is an impedance boundary across the same bore,
built by `eigenmode/terminations.py`, rather than a port.

Port 1 is always the -x end of the board and port 2 the +x end, matching
`place_connectors`' own index-to-end convention, so S21 always runs the
same direction from run to run.
"""
from __future__ import annotations

import logging
import math
from typing import Any, Dict, List

from ...design import bonds, constraints, cpw, parameter_meta, smp
from ..registry import PortPlacementError


logger = logging.getLogger("microwave_package")

# The two reference planes, as the run's `reference_plane` setting spells
# them and as the form offers them. They live here rather than with the
# solver's other settings because the help text is a description of what
# this module builds, and the two should not be able to drift apart.
REFERENCE_PLANE_CONNECTOR = "connector"
REFERENCE_PLANE_LAUNCH = "launch"
REFERENCE_PLANE_BONDS = "bonds"
REFERENCE_PLANE_CHIP = "chip"

REFERENCE_PLANES = [
    {
        "value": REFERENCE_PLANE_CONNECTOR,
        "label": "Connector -- wave port in the SMP bore",
        "help": "Includes the connector transition and the launch. The port "
                "sits across the air bore just above the vendor bead, with the "
                "barrel above it capped off. Closest to what a VNA sees at "
                "the connector.",
    },
    {
        "value": REFERENCE_PLANE_LAUNCH,
        "label": "Launch -- CPW wave port inboard of the connector",
        "help": "Defaults to a PEC-backed CPW wave port 0.2 mm inboard of "
                "the launch (12.6 mm on the 50 mm board), which isolates the "
                "CPW + cavity + bonds without a lumped tap discontinuity. "
                "Can also be switched to a lumped tap via Launch port style.",
    },
    {
        "value": REFERENCE_PLANE_BONDS,
        "label": "Bond fingers -- lumped port on the PCB, just before the wire bonds",
        "help": "The port sits under the CPW trace a little outboard of the "
                "bond fingers, through the substrate to the backing ground. "
                "The connectors are terminated in the port impedance; the line "
                "runs on past each port to them, so each port is a tap and "
                "even a perfect line reads S11 = S21 = -6 dB at low frequency.",
    },
    {
        "value": REFERENCE_PLANE_CHIP,
        "label": "Chip -- gap ports from the die's trace to its ground",
        "help": "The die has no backing ground, so the port goes from the "
                "trace to the coplanar ground around it, across both gaps, a "
                "little inboard of where the bonds land. The connectors are "
                "terminated in the port impedance; the line runs on past each "
                "port, through the bonds and the board, to them, so each port "
                "is a tap and even a perfect line reads S11 = S21 = -6 dB at "
                "low frequency.",
    },
]

DEFAULT_REFERENCE_PLANE = REFERENCE_PLANE_CONNECTOR

# What the connectors are for the planes that terminate them (every plane
# but `connector`). "kept" is the real connector with a matched port in its
# bore; the other two take the connector out of the measurement, so the
# line runs on past the lumped port to a board edge with nothing behind it.
CONNECTORS_KEPT = "kept"
CONNECTORS_VACUUM = "vacuum"
CONNECTORS_REMOVED = "removed"
CONNECTORS_DIELECTRIC = "dielectric"
CONNECTOR_MODES = [
    {"value": CONNECTORS_KEPT, "label": "Kept, terminated",
     "help": "The real connectors, each with a matched port in its bore."},
    {"value": CONNECTORS_VACUUM, "label": "Vacuum (ignored)",
     "help": "Every connector body (pin, shell, bead) becomes vacuum and no "
             "termination is made. Launch-type planes only."},
    {"value": CONNECTORS_REMOVED, "label": "Removed (ignored)",
     "help": "Every connector body is deleted before the air region is cut, so the "
             "air fills where they were, and no termination is made. Launch-type planes only."},
    {"value": CONNECTORS_DIELECTRIC, "label": "Non-conductive (ignored)",
     "help": "Every connector body becomes Teflon (eps 2.1), "
             "so nothing conducts there, and no termination is made. "
             "Launch-type planes only."},
]

# The up axis in assembly coordinates. The SolidWorks assembly has Y
# normal to the board (copper_geometry.Frame maps Altium's w to Y), and
# `place_connectors` stands each connector up so its mating direction is
# +Y as well.
UP = 1
# Along the feedline. Frame maps Altium's u to X.
ALONG = 0

# The air bore right above the bead, from the reconstruction in
# github.com/d-s-t/wr-smp-connector: a Ø2.0 bore, 0.25 mm tall, around
# the Ø0.6 pin, before the barrel opens out to Ø3.2. The port goes
# halfway up it and the cap stops short of the step.
BORE_RADIUS = 1.00
BORE_PORT_HEIGHT = 0.125
BORE_CAP_HEIGHT = 0.10

# What the port face should measure: pin inside, bore outside. Only a
# sanity check on what is measured off the real face, so a re-split of
# the vendor model that moves the pin is reported rather than silent.
_EXPECTED_OUTER_RADIUS = BORE_RADIUS
_EXPECTED_INNER_RADIUS = 0.30
_RADIUS_TOLERANCE = 0.05


def place_ports(hfss, layout, analysis_settings: Dict[str, Any], log=logger.info) -> List[str]:
    """Create the driven run's ports and return their names, port 1 first.

    `layout` is the `LayoutContext` `build_layout` returns -- None when
    the combination has no copper file, which also means no connectors
    were placed and there is nothing to attach a port to either way.

    Only a driven run has ports at all: a solver without them leaves
    `place_ports` at the registry's default, which builds nothing.
    """
    if layout is None:
        raise PortPlacementError(
            "A driven run needs ports, and this combination has no layout to put "
            "them on (no copper.txt -- the run was built with --no-altium, or "
            "layout generation failed). Either turn the Altium stage back on or "
            "use an Eigenmode run."
        )

    expected_count = smp.port_count_of(layout.values)
    if expected_count not in smp.SUPPORTED_PORT_COUNTS:
        raise PortPlacementError(
            f"A driven run needs a supported port_count ({smp.SUPPORTED_PORT_COUNTS}) to "
            f"report S21 / S-parameters; got port_count={expected_count}. "
            "Check port_count in the parameters."
        )

    plane = analysis_settings.get("reference_plane", DEFAULT_REFERENCE_PLANE)
    impedance = float(analysis_settings.get("port_impedance_ohm", 50.0))

    # The bond-finger and chip planes are defined by the die's bonds. A
    # bare board (no_chip) has neither, so say so rather than failing
    # later on an empty bond list. The connector plane is the clean
    # through-line reference for it; launch is the CPW-side alternative.
    if parameter_meta.is_bare_board(layout.values) and plane in (
        REFERENCE_PLANE_BONDS, REFERENCE_PLANE_CHIP,
    ):
        raise PortPlacementError(
            f"The {plane!r} reference plane sits at the die's wire bonds, and this is a "
            f"bare board (no_chip) with no die or bonds. Use the 'connector' reference "
            f"plane (the through-line from SMP to SMP) or 'launch'."
        )

    connectors = analysis_settings.get("launch_connectors", CONNECTORS_KEPT) or CONNECTORS_KEPT
    if connectors not in {m["value"] for m in CONNECTOR_MODES}:
        raise PortPlacementError(f"Unknown launch_connectors {connectors!r}.")
    if connectors != CONNECTORS_KEPT and plane == REFERENCE_PLANE_CONNECTOR:
        raise PortPlacementError(
            "launch_connectors other than 'kept' needs a lumped plane (launch, bonds or chip): "
            "the connector plane's port is in the connector."
        )
    if plane != REFERENCE_PLANE_CONNECTOR and plane in {p["value"] for p in REFERENCE_PLANES}:
        if connectors == CONNECTORS_KEPT:
            _terminate_connectors(hfss, impedance, log=log)
        else:
            _neutralise_connectors(hfss, connectors, log=log)

    if plane == REFERENCE_PLANE_CONNECTOR:
        names = _connector_wave_ports(hfss, impedance, log=log)
    elif plane == REFERENCE_PLANE_LAUNCH:
        names = _launch_ports(hfss, layout, impedance, analysis_settings, log=log)
    elif plane == REFERENCE_PLANE_BONDS:
        names = _bond_finger_ports(hfss, layout, impedance, log=log)
    elif plane == REFERENCE_PLANE_CHIP:
        names = _chip_ports(hfss, layout, impedance, log=log)
    else:
        raise PortPlacementError(
            f"Unknown reference plane {plane!r}. Known: "
            f"{[p['value'] for p in REFERENCE_PLANES]}."
        )

    if len(names) != expected_count:
        raise PortPlacementError(
            f"A driven run needs {expected_count} ports to report S21 / S-parameters; the "
            f"{plane!r} reference plane produced {len(names)}: {names}. "
            "Check port_count in the parameters."
        )
    if len(names) == 2:
        log(f"Ports for this driven run ({plane} reference plane): {names[0]} = port 1, {names[1]} = port 2.")
    else:
        summary = ", ".join(f"{name} = port {idx}" for idx, name in enumerate(names, start=1))
        log(f"Ports for this driven run ({plane} reference plane, {len(names)} ports): {summary}.")
    return names


# --- the connector reference plane ------------------------------------

def _measurement_port_name(index: str) -> str:
    return f"port_{index}"


def _neutralise_connectors(hfss, mode: str, log) -> None:
    """Nothing to build: the connector bodies already took their material
    when they were placed (model_builder.CONNECTOR_NEUTRAL_MATERIAL). Only
    the termination is skipped."""
    if mode != CONNECTORS_REMOVED and not [n for n in hfss.modeler.object_names if n.startswith("connector_")]:
        raise PortPlacementError("No connector_* bodies in the model to ignore.")
    log(f"Connectors ignored ({mode}); no connector termination is made.")


def _termination_name(index: str) -> str:
    """`connector_load_a` for connector 1 and so on: letters, not numbers,
    so the results reader never takes a termination for one of the run's
    numbered ports."""
    return f"connector_load_{chr(ord('a') + int(index) - 1)}"


def _terminate_connectors(hfss, impedance: float, log) -> List[str]:
    """A matched wave port in each connector's bore, for planes that
    excite the line somewhere else. See the module docstring."""
    try:
        names = _connector_wave_ports(hfss, impedance, log=log, name_for=_termination_name)
    except PortPlacementError as exc:
        log(f"WARNING: the connectors could not be terminated ({exc}) -- their bead tops "
            "are a perfect-conductor boundary, which shorts each pin to its shell.")
        return []
    log(f"Connectors terminated in {impedance:g} ohm by {', '.join(names)}, which are not reported.")
    return names


def _connector_wave_ports(hfss, impedance: float, log,
                          name_for=_measurement_port_name) -> List[str]:
    """A PEC-backed wave port across each SMP connector's air bore.

    `name_for` names each from its connector's index: the run's own ports
    by default, or terminations (`_terminate_connectors`)."""
    beads = sorted(
        (
            name for name in hfss.modeler.object_names
            if name.startswith("connector_") and name.endswith("_dielectric")
        ),
        key=lambda name: int(name.split("_")[1]),
    )
    if not beads:
        raise PortPlacementError(
            "No connector bead bodies (connector_N_dielectric) in the model, so "
            "there is no coax cross-section to put a wave port on. The SMP model "
            "either did not import or did not split into three bodies -- see the "
            "build log above. Use the 'launch' reference plane instead, which "
            "does not need the connector."
        )
    vacuum = next((n for n in hfss.modeler.object_names if n.lower() == "vacuum"), None)

    names: List[str] = []
    for bead in beads:
        index = bead.split("_")[1]
        centre = f"connector_{index}_center"
        if centre not in hfss.modeler.object_names:
            raise PortPlacementError(
                f"{bead} has no {centre} beside it, so there is no centre conductor "
                "to put the port's inner edge on."
            )
        port_name = name_for(index)
        air = _bore_section(hfss, bead, centre, vacuum, port_name, log=log)
        face = _bore_top_face(hfss, air)
        inner, outer = _annulus_radii(face, air, log=log)
        start, stop = _radial_integration_line(face, inner, outer)
        try:
            port = hfss.wave_port(
                assignment=face.id,
                integration_line=[start, stop],
                modes=1,
                impedance=impedance,
                name=port_name,
                renormalize=True,
            )
        except Exception as exc:
            raise PortPlacementError(
                f"Could not create a wave port on top of {air} (id {face.id}, "
                f"centre {face.center}): {exc}"
            ) from exc
        if not port:
            raise PortPlacementError(f"HFSS refused a wave port on top of {air}.")
        log(
            f"Wave port {port_name} across connector_{index}'s bore: annulus "
            f"r={inner:.3f}..{outer:.3f} mm at height {face.center[UP]:.3f} mm, "
            f"renormalised to {impedance} ohm."
        )
        names.append(port_name)
    return names


def _bore_top_face(hfss, air: str):
    """The air bore's highest flat face: where its port, or its termination, goes."""
    return max(
        (f for f in hfss.modeler[air].faces if f.is_planar),
        key=lambda f: f.center[UP],
    )


def _bore_section(hfss, bead: str, centre: str, vacuum, port_name: str, log, cap: bool = True) -> str:
    """Model the air bore just above the bead and close it; return the air body.

    Two annuli stacked on the bead's top face, both cut to fit between
    the pin and the bore wall:

    * `<port>_bore` -- vacuum, solved, BORE_PORT_HEIGHT tall. The
      connector stands well above the box, and the model's vacuum stops
      at the box ceiling, so without this the bore is not in the model at
      all and there is no air coax to put a port on. Its top face is the
      port.
    * `<port>_cap` -- PEC, BORE_CAP_HEIGHT tall, right above it. A wave
      port has to be on the outside of the solved region -- HFSS solves
      its 2D mode as if the guide ran on forever behind it -- and the
      cap guarantees that even in a box tall enough for its vacuum to
      reach the bore. It also leaves the empty barrel above out of the
      solve: that is the unmated stub a real measurement has a plug in.

    The port sits in the plain Ø2.0 air section above the bead, whose top
    face is the highest flat face of the bead body. The pin is Ø0.6 there,
    so the port sees a uniform air coax, and the bead's step out to Ø4.4
    is BORE_PORT_HEIGHT below it -- inside the measurement, as the
    connector transition is meant to be.

    With `cap=False` the bore is left open at the top, so that top face is
    the boundary of the solved region. An eigenmode termination puts an
    impedance boundary on it instead (eigenmode/terminations.py).
    """
    top = _mating_end_face(hfss, bead).center[UP]
    along, across = _connector_axis(hfss, bead, top)
    outer = f"connector_{bead.split('_')[1]}_outer"
    conductors = [body for body in (centre, outer) if body in hfss.modeler.object_names]

    layers = [(f"{port_name}_bore", top, BORE_PORT_HEIGHT, "vacuum")]
    if cap:
        layers.append((f"{port_name}_cap", top + BORE_PORT_HEIGHT, BORE_CAP_HEIGHT, "pec"))
    bodies = []
    for name, bottom, height, material in layers:
        # Drawn wider than the bore and cut back by both conductors, so
        # each meets the pin and the bore wall exactly -- no sliver
        # between them and no metal overlap, whatever the true radii are.
        body = hfss.modeler.create_cylinder(
            orientation="Y", origin=[along, bottom, across], radius=BORE_RADIUS + 0.1,
            height=height, name=name, material=material,
        )
        if not body:
            raise PortPlacementError(f"Could not create {name} for the connector's air bore.")
        body.solve_inside = material != "pec"
        hfss.modeler.subtract(name, conductors, keep_originals=True)
        bodies.append(name)
    if vacuum is not None:
        hfss.modeler.subtract(vacuum, bodies, keep_originals=True)
    closing = f"closed by {bodies[1]} above it" if cap else "open at its top"
    log(f"{bodies[0]}: air bore from {top:.3f} to {top + BORE_PORT_HEIGHT:.3f} mm, {closing}.")
    return bodies[0]


def _connector_axis(hfss, bead: str, top: float) -> tuple:
    """The connector's axis, as its (along, across) position.

    Not a bounding box: the centre conductor's includes the SMD tab
    running off to one side, and the bead's the tab's slot. The bead's
    top carries at least one face that is an exact annulus about the
    axis -- two full circles, area pi*(R^2 - r^2) -- and its centroid is
    the axis.
    """
    across = [axis for axis in range(3) if axis not in (UP, ALONG)][0]
    for face in hfss.modeler[bead].faces:
        if not face.is_planar or abs(face.center[UP] - top) > 1e-6:
            continue
        lengths = [edge.length for edge in face.edges]
        if len(lengths) != 2 or not all(lengths):
            continue
        r, big_r = sorted(length / (2.0 * math.pi) for length in lengths)
        if abs(face.area - math.pi * (big_r ** 2 - r ** 2)) < 0.01 * face.area:
            return face.center[ALONG], face.center[across]
    raise PortPlacementError(
        f"{bead}'s top has no annular face to find the connector's axis from; "
        "the connector model is not the one this code expects."
    )


def _mating_end_face(hfss, bead: str):
    """The bead's flat end face on the mating side -- the topmost one.

    The bead is a right circular annulus standing on the board with its
    mating direction up (`place_connectors` rotates it there). Its only
    planar faces are therefore its two flat ends -- the inner and outer
    walls are cylinders -- and the one toward the mating end is simply
    the higher of the two.

    The upper face is the right one because the lower face's far side is
    the connector's SMD layer -- ground pad, void ring and an off-axis
    centre tab -- which is neither axisymmetric nor a clean coax
    cross-section. The upper face's far side is the outer conductor's
    shoulder and the air bore, which is.

    Faces are told apart by `is_planar` rather than by their normals:
    PyAEDT computes a face normal from two of its vertices, and an
    annulus bounded by two circles does not reliably have two usable ones
    -- a circular edge carries a single seam vertex, and two seam
    vertices at the same angle are radially parallel, so the cross
    product that would give the normal collapses. `is_planar` asks AEDT
    for the face centre instead, which succeeds for exactly the flat
    faces and fails for the curved ones.
    """
    flat_ends = [face for face in hfss.modeler[bead].faces if face.is_planar]
    if len(flat_ends) < 2:
        raise PortPlacementError(
            f"{bead} has {len(flat_ends)} planar face(s), expected 2 (the annulus' "
            "two flat ends). Either the connector was not stood upright or the "
            "vendor split produced a bead this code does not recognise."
        )
    return max(flat_ends, key=lambda face: face.center[UP])


def _annulus_radii(face, bead: str, log) -> tuple:
    """The coax cross-section's inner and outer radii, in millimetres.

    Measured off the face rather than taken from the datasheet, so the
    port always matches the geometry actually being solved. The two
    bounding circles' circumferences give both radii directly; the face
    area is an independent check on the pair, since an annulus of these
    radii has area pi*(R^2 - r^2) and anything else means the face is not
    the annulus this code thinks it is.
    """
    circumferences = sorted(edge.length for edge in face.edges if edge.length)
    if len(circumferences) != 2:
        raise PortPlacementError(
            f"{bead}'s port face has {len(circumferences)} edges, expected 2 "
            "(the inner and outer circles of an annulus). It is not the coax "
            "cross-section this code expects."
        )
    inner, outer = (length / (2.0 * math.pi) for length in circumferences)

    expected_area = math.pi * (outer ** 2 - inner ** 2)
    if face.area and abs(face.area - expected_area) > 0.02 * expected_area:
        raise PortPlacementError(
            f"{bead}'s port face measures r={inner:.3f}, R={outer:.3f} mm from "
            f"its edges but has area {face.area:.4f} mm^2, not the "
            f"{expected_area:.4f} mm^2 an annulus of those radii would have. The face "
            "is not a plain annulus, so a coax wave port on it would not mean what "
            "this code says it means."
        )

    for measured, expected, what in (
        (outer, _EXPECTED_OUTER_RADIUS, "outer"),
        (inner, _EXPECTED_INNER_RADIUS, "inner"),
    ):
        if abs(measured - expected) > _RADIUS_TOLERANCE:
            log(
                f"WARNING: {bead}'s {what} radius measures {measured:.3f} mm, not the "
                f"{expected:.3f} mm the vendor reconstruction documents. The port is "
                "built to the measured geometry, but the connector model may have "
                "changed under it."
            )
    return inner, outer


def _radial_integration_line(face, inner: float, outer: float) -> tuple:
    """Where the port's voltage is measured: straight across the annulus.

    A coax's TEM mode has its E field along the radius, so the line runs
    from the centre conductor to the outer one. Which radial direction is
    arbitrary -- the mode is axisymmetric -- so it goes along the board's
    across-axis, the one that is neither the up axis nor the feedline.

    Without this, Zpi has no voltage to integrate and the port impedance
    HFSS renormalises to is not the one this reference plane is chosen
    for.
    """
    across = [axis for axis in range(3) if axis not in (UP, ALONG)][0]
    start = list(face.center)
    stop = list(face.center)
    start[across] += inner
    stop[across] += outer
    return start, stop


RLC_PREFIX = "term_"


def _attach_lumped(hfss, sheet: str, start, stop, ohm: float, name: str, as_rlc: bool,
                   where: str) -> None:
    """Put the excitation on one lumped sheet: a lumped port, or -- for an Eigenmode
    run, which has no ports -- a lumped RLC of `ohm` ohms along the same integration
    line, which is the same load the port renormalises to."""
    try:
        if as_rlc:
            made = hfss.assign_lumped_rlc_to_sheet(
                assignment=sheet, start_direction=[list(start), list(stop)],
                name=RLC_PREFIX + name, rlc_type="Parallel", resistance=ohm,
            )
        else:
            made = hfss.lumped_port(
                assignment=sheet, integration_line=[start, stop], impedance=ohm,
                name=name, renormalize=True,
            )
    except Exception as exc:
        raise PortPlacementError(f"Could not create {where}: {exc}") from exc
    if not made:
        raise PortPlacementError(f"HFSS refused {where}.")


def terminate_lumped_plane(hfss, layout, analysis_settings: Dict[str, Any], log=logger.info) -> List[str]:
    """For an Eigenmode run: the driven run's 50 ohm at each of its lumped planes.

    An eigenmode solve has no ports, so each lumped port of the driven model
    becomes a lumped RLC (resistance only) on the same sheet and integration
    line. Returns the boundary names. The connector plane has no lumped sheets
    (its termination is the bore boundary, eigenmode/terminations.py).
    """
    expected_count = smp.port_count_of(layout.values)
    if expected_count not in smp.SUPPORTED_PORT_COUNTS:
        raise PortPlacementError(
            f"A driven run needs a supported port_count ({smp.SUPPORTED_PORT_COUNTS}) to "
            f"report S21 / S-parameters; got port_count={expected_count}. "
            "Check port_count in the parameters."
        )

    plane = analysis_settings.get("reference_plane", DEFAULT_REFERENCE_PLANE)
    impedance = float(analysis_settings.get("port_impedance_ohm", 50.0))
    if layout is None:
        raise PortPlacementError("An eigenmode termination needs the layout to put its sheets on.")
    if plane == REFERENCE_PLANE_LAUNCH:
        names = _launch_lumped_ports(hfss, layout, impedance, log=log, as_rlc=True)
    elif plane == REFERENCE_PLANE_BONDS:
        names = _bond_finger_ports(hfss, layout, impedance, log=log, as_rlc=True)
    elif plane == REFERENCE_PLANE_CHIP:
        names = _chip_ports(hfss, layout, impedance, log=log, as_rlc=True)
    else:
        return []
    log(f"Eigenmode terminations ({plane} plane): lumped RLC {impedance:g} ohm at "
        f"{', '.join(names)}, in place of the driven run's lumped ports.")
    return [RLC_PREFIX + n for n in names]


# --- the launch reference plane ---------------------------------------

LAUNCH_STYLE_WAVE_12P6 = "wave_12p6"
LAUNCH_STYLE_LUMPED = "lumped"
LAUNCH_STYLE_LUMPED_12P0_CUT = "lumped_12p0_cut"
LAUNCH_STYLE_LUMPED_12P8_CUT = "lumped_12p8_cut"

DEFAULT_LAUNCH_PORT_STYLE = LAUNCH_STYLE_WAVE_12P6

# Table of launch-plane port configurations:
#   kind: "lumped" or "wave"
#   x_mm: fixed distance from board centre (None = derive from smp.launch_inner_edge)
#   inboard_mm: offset inboard from smp.launch_inner_edge when x_mm is None
#   cut_outboard_mm: length of signal trace to cut outboard of the port (0 = leave unbroken)
LAUNCH_PORT_SPECS: Dict[str, Dict[str, Any]] = {
    LAUNCH_STYLE_WAVE_12P6: {"kind": "wave", "x_mm": None, "inboard_mm": 0.2, "cut_outboard_mm": 0.0},
    LAUNCH_STYLE_LUMPED: {"kind": "lumped", "x_mm": None, "inboard_mm": 0.0, "cut_outboard_mm": 0.0},
    LAUNCH_STYLE_LUMPED_12P0_CUT: {"kind": "lumped", "x_mm": 12.0, "inboard_mm": 0.0, "cut_outboard_mm": 0.5},
    LAUNCH_STYLE_LUMPED_12P8_CUT: {"kind": "lumped", "x_mm": None, "inboard_mm": 0.0, "cut_outboard_mm": 1.6},
}

LAUNCH_PORT_STYLES = [
    {"value": LAUNCH_STYLE_WAVE_12P6, "label": "PEC-backed CPW wave port at 12.6 mm (default)"},
    {"value": LAUNCH_STYLE_LUMPED, "label": "Lumped tap at launch"},
    {"value": LAUNCH_STYLE_LUMPED_12P0_CUT, "label": "Lumped port at 12.0 mm (via plane, stub cut)"},
    {"value": LAUNCH_STYLE_LUMPED_12P8_CUT, "label": "Lumped port at launch (12.8 mm, stub cut)"},
]

WAVE_PORT_HALF_WIDTH_MM = 1.5
WAVE_PORT_CAP_THICKNESS_MM = 0.4
WAVE_PORT_LID_EMBED_MM = 0.1


def _launch_anchors(layout, spec: Dict[str, Any]) -> List[tuple]:
    """Per-port launch anchors `(port_id, side, u, v, nx, ny)` in Altium board mm.

    Uses `smp.port_layout(layout.values)` so 2-, 6-, and 8-port boards place
    every port on the correct side (`-x`, `+x`, `-y`, `+y`) and slot offset.
    """
    anchors: List[tuple] = []
    inboard_mm = float(spec.get("inboard_mm", 0.0))
    fixed_x = spec.get("x_mm")
    for port in smp.port_layout(layout.values):
        nx, ny = port.inboard_dir
        if fixed_x is not None:
            if port.side in ("-x", "+x"):
                u, v = -nx * float(fixed_x), port.inner_y
            else:
                u, v = port.inner_x, -ny * float(fixed_x)
        else:
            u = port.inner_x + nx * inboard_mm
            v = port.inner_y + ny * inboard_mm
        anchors.append((port.port_id, port.side, u, v, nx, ny))
    return anchors


def _launch_ports(hfss, layout, impedance: float, analysis_settings: Dict[str, Any],
                  log, as_rlc: bool = False) -> List[str]:
    """Place the launch-plane ports according to `launch_port_style`."""
    style = analysis_settings.get("launch_port_style") or DEFAULT_LAUNCH_PORT_STYLE
    spec = LAUNCH_PORT_SPECS.get(style)
    if spec is None:
        raise PortPlacementError(
            f"Unknown launch_port_style {style!r}. Known: {list(LAUNCH_PORT_SPECS)}."
        )
    anchors = _launch_anchors(layout, spec)

    if spec["kind"] == "wave":
        if as_rlc:
            raise PortPlacementError("Eigenmode termination cannot use a wave-port launch style.")
        return _launch_wave_ports(hfss, layout, impedance, anchors, analysis_settings, log=log)

    if spec["cut_outboard_mm"] > 0 and not as_rlc:
        _cut_outboard_trace(hfss, layout, anchors, spec["cut_outboard_mm"], log=log)
    return _lumped_ports(
        hfss, layout, impedance, anchors,
        layout.stack.pcb_bottom, layout.stack.pcb_top, log=log, as_rlc=as_rlc,
    )


def _cut_outboard_trace(hfss, layout, anchors: List[tuple], cut_length: float, log) -> None:
    """Cut a short gap in `pcb_copper_top` immediately outboard of each launch port
    so a lumped port ends the trace instead of leaving an open-circuited stub."""
    if "pcb_copper_top" not in hfss.modeler.object_names:
        return
    frame, stack = layout.frame, layout.stack
    trace_width = layout.values.get("cpw_trace_width", 0.2)
    cut_half_v = trace_width / 2.0 + 0.06  # clears 0.48 mm trace without touching +/-0.363 mm ground
    y_lo = stack.pcb_top - 0.01
    y_hi = stack.pcb_copper_top + 0.01
    tools = []
    for port_id, side, u, v, nx, ny in anchors:
        if side in ("-x", "+x"):
            u1, u2 = u, u - nx * cut_length
            v1, v2 = v - cut_half_v, v + cut_half_v
        else:
            u1, u2 = u - cut_half_v, u + cut_half_v
            v1, v2 = v, v - ny * cut_length
        origin, sizes = frame.box(u1, v1, u2, v2, y_lo, y_hi - y_lo)
        name = f"_launch_stub_cut_{port_id}"
        box = hfss.modeler.create_box(origin=origin, sizes=sizes, name=name)
        if box:
            tools.append(name)
    if tools:
        hfss.modeler.subtract("pcb_copper_top", tools, keep_originals=False)
        log(f"Cut {cut_length:g} mm of signal trace outboard of {len(tools)} launch port(s).")


def _pcb_cpw_gap(layout, analysis_settings: Dict[str, Any]) -> float:
    """Solve the PCB's 50 ohm CPW gap for positioning the wave port's integration line."""
    materials = analysis_settings.get("materials") or {}
    mat_pcb = materials.get("mat_pcb", "Rogers RO3003 (tm)")
    eps_r = cpw.permittivity_of(mat_pcb)
    values = layout.values
    trace = values.get("cpw_trace_width", 0.48)
    height = values.get("pcb_width", layout.stack.pcb_top - layout.stack.pcb_bottom)
    metal = values.get("copper_thickness", layout.stack.copper_thickness)
    return cpw.solve_gap_for_z0(
        trace_width=trace, substrate_height=height, eps_r=eps_r,
        z0=float(analysis_settings.get("port_impedance_ohm", 50.0)),
        conductor_thickness=metal, **constraints.lid_cover(values),
    )


def _launch_wave_ports(hfss, layout, impedance: float, anchors: List[tuple],
                       analysis_settings: Dict[str, Any], log) -> List[str]:
    """PEC-backed internal CPW wave ports at each launch anchor (`-x`, `+x`, `-y`, `+y`)."""
    frame, stack, values = layout.frame, layout.stack, layout.values
    trace = values.get("cpw_trace_width", 0.48)
    gap = _pcb_cpw_gap(layout, analysis_settings)
    half_w = WAVE_PORT_HALF_WIDTH_MM
    relief = values.get("route_clearence", 0.3)
    y_lo = stack.pcb_bottom - stack.copper_thickness
    y_hi = stack.pcb_copper_top + relief + WAVE_PORT_LID_EMBED_MM
    y_mid = (stack.pcb_top + stack.pcb_copper_top) / 2.0

    caps: List[str] = []
    names: List[str] = []
    for port_id, side, u, v, nx, ny in anchors:
        port_name = f"port_{port_id}"
        if side in ("-x", "+x"):
            u1, u2 = u, u - nx * WAVE_PORT_CAP_THICKNESS_MM
            v1, v2 = v - half_w, v + half_w
        else:
            u1, u2 = u - half_w, u + half_w
            v1, v2 = v, v - ny * WAVE_PORT_CAP_THICKNESS_MM
        origin, sizes = frame.box(u1, v1, u2, v2, y_lo, y_hi - y_lo)
        cap = hfss.modeler.create_box(
            origin=origin,
            sizes=sizes,
            name=f"{port_name}_cap",
            material="pec",
        )
        if not cap:
            raise PortPlacementError(f"Could not create PEC backing block for {port_name}.")
        cap.solve_inside = False
        caps.append(cap.name)

    for target in ("vacuum", "pcb_substrate"):
        if caps and target in hfss.modeler.object_names:
            hfss.modeler.subtract(target, caps, keep_originals=True)

    # Subtract surrounding metal bodies from each PEC cap so HFSS never sees
    # conductor-on-conductor solid intersections (material override only handles
    # metal-in-dielectric). Match all via block bodies (`pcb_vias`, `pcb_vias_2`, ...)
    # and skip conductors whose bounding box cannot reach a given cap.
    conductors = [
        name for name in hfss.modeler.object_names
        if name in ("pcb_copper_top", "pcb_copper_bottom", "lid_inside", "box")
        or name == "pcb_vias"
        or name.startswith("pcb_vias_")
    ]
    if conductors:
        def _bbox(obj_name: str):
            try:
                box = getattr(hfss.modeler[obj_name], "bounding_box", None)
                return box if box is not None and len(box) == 6 else None
            except Exception:
                return None

        cond_boxes = {name: _bbox(name) for name in conductors}
        for cap_name in caps:
            cap_box = _bbox(cap_name)
            if cap_box is None:
                tools = conductors
            else:
                tools = [
                    name for name in conductors
                    if cond_boxes[name] is None or all(
                        cap_box[i] < cond_boxes[name][i + 3] and cond_boxes[name][i] < cap_box[i + 3]
                        for i in range(3)
                    )
                ]
            if tools:
                hfss.modeler.subtract(cap_name, tools, keep_originals=True)

    for port_id, side, u, v, _nx, _ny in anchors:
        port_name = f"port_{port_id}"
        if side in ("-x", "+x"):
            sheet = hfss.modeler.create_rectangle(
                orientation="YZ",
                origin=[frame.x_offset + u, y_lo, frame.z_offset - (v + half_w)],
                sizes=[y_hi - y_lo, 2.0 * half_w],
                name=f"{port_name}_sheet",
            )
            start = frame.point(u, v + trace / 2.0 + gap, y_mid)
            stop = frame.point(u, v + trace / 2.0, y_mid)
        else:
            sheet = hfss.modeler.create_rectangle(
                orientation="XY",
                origin=[frame.x_offset + (u - half_w), y_lo, frame.z_offset - v],
                sizes=[2.0 * half_w, y_hi - y_lo],
                name=f"{port_name}_sheet",
            )
            start = frame.point(u + trace / 2.0 + gap, v, y_mid)
            stop = frame.point(u + trace / 2.0, v, y_mid)
        if not sheet:
            raise PortPlacementError(f"Could not create wave port sheet for {port_name}.")
        try:
            made = hfss.wave_port(
                assignment=sheet.name, integration_line=[start, stop],
                modes=1, impedance=impedance, name=port_name, renormalize=True,
            )
        except Exception as exc:
            raise PortPlacementError(
                f"Could not create wave port {port_name} at ({u:.3f}, {v:.3f}) mm ({side}): {exc}"
            ) from exc
        if not made:
            raise PortPlacementError(
                f"HFSS refused wave port {port_name} at ({u:.3f}, {v:.3f}) mm ({side})."
            )
        log(
            f"CPW wave port {port_name} ({side}) at ({u:.3f}, {v:.3f}) mm: "
            f"{2 * half_w:g} mm wide, PEC-backed, renormalised to {impedance:g} ohm."
        )
        names.append(port_name)
    return names


def _launch_lumped_ports(hfss, layout, impedance: float, log, as_rlc: bool = False) -> List[str]:
    """A lumped port under the trace at each end of the CPW.

    Placed just inboard of the launch, through the substrate. See
    `_lumped_ports` for what the sheet is.
    """
    anchors = _launch_anchors(layout, LAUNCH_PORT_SPECS[LAUNCH_STYLE_LUMPED])
    return _lumped_ports(
        hfss, layout, impedance, anchors,
        layout.stack.pcb_bottom, layout.stack.pcb_top, log=log, as_rlc=as_rlc,
    )


# How far a port stands clear of the bond pad it is placed next to, so
# the pad's copper is not part of the port's own cross-section.
PAD_SETBACK = 0.2


def _signal_bond_ends(layout) -> tuple:
    """The signal bonds' landing x on the board and on the die, magnitudes.

    Taken from the same `bonds.layout` the pads and the wires are drawn
    from, so a port placed against them follows the bonds when a
    parameter moves them. The gap does not enter the signal bonds.
    """
    signal = [b for b in bonds.layout(layout.values, gap=0.0) if b.kind == bonds.SIGNAL]
    return abs(signal[0].pcb_x), abs(signal[0].chip_x)


def _bond_finger_ports(hfss, layout, impedance: float, log, as_rlc: bool = False) -> List[str]:
    """Lumped ports on the PCB's CPW, just outboard of the bond fingers."""
    pad = layout.values.get("bond_pad_length", 0.3)
    setback = pad / 2.0 + PAD_SETBACK
    anchors = []
    for port in smp.port_layout(layout.values):
        nx, ny = port.inboard_dir
        u = port.finger_x - nx * setback
        v = port.finger_y - ny * setback
        anchors.append((port.port_id, port.side, u, v, nx, ny))
    return _lumped_ports(
        hfss, layout, impedance, anchors,
        layout.stack.pcb_bottom, layout.stack.pcb_top, log=log, as_rlc=as_rlc,
    )


def _chip_ports(hfss, layout, impedance: float, log, as_rlc: bool = False) -> List[str]:
    """Gap ports across the die's CPW, just inboard of where the bonds land.

    The die has no backing ground -- its underside is not a conductor --
    so the line's ground is the coplanar copper either side of the trace,
    and the excitation goes from the trace to that. A CPW has two gaps,
    each carrying half of the mode, so each end gets one port across each
    gap: both integration lines point ground to trace, both ports are
    driven alike, and the pair is one port as far as the results go
    (see `results.combined_s_parameters`).

    Each gap port is built to twice the run's port impedance: two of them
    in parallel are one port of the run's impedance, which is what the
    combined S-parameters are referenced to.
    """
    reach = layout.chip_ground_offset
    if reach is None:
        raise PortPlacementError(
            "The die has no copper in this layout, so there is no CPW to put a port "
            "across. Use another reference plane."
        )
    if constraints.chip_taper_on(layout.values):
        raise PortPlacementError(
            "The 'chip' reference plane is not placed for a tapered die yet (the port would "
            "land on the taper). Use the 'launch' plane."
        )
    trace_width = constraints.chip_pad_trace(layout.values)
    if smp.port_count_of(layout.values) > 2 and reach <= trace_width / 2.0:
        chip_height = layout.values.get(
            "chip_width", layout.stack.chip_top - layout.stack.chip_bottom
        )
        chip_metal = layout.values.get("chip_metal_thickness", layout.stack.chip_metal_thickness)
        solved_gap = cpw.solve_chip_gap_for_z0(
            trace_width=trace_width,
            substrate_height=chip_height,
            eps_r=cpw.permittivity_of("silicon"),
            z0=impedance,
            conductor_thickness=chip_metal,
        )
        reach = trace_width / 2.0 + solved_gap
    pad = layout.values.get("bond_pad_length", 0.3)
    setback = pad / 2.0 + PAD_SETBACK
    anchors = []
    for port in smp.port_layout(layout.values):
        nx, ny = port.inboard_dir
        u = port.chip_pad_x + nx * setback
        v = port.chip_pad_y + ny * setback
        anchors.append((port.port_id, port.side, u, v, nx, ny))
    return _gap_ports(
        hfss, layout, impedance, anchors, reach, log=log, as_rlc=as_rlc,
    )


# Names of the two gap ports at one end, in the order they are built.
GAP_SIDES = ("a", "b")


def _gap_ports(hfss, layout, impedance: float, anchors: List[tuple],
               ground_offset: float, log, as_rlc: bool = False) -> List[str]:
    """Two gap ports per end across a CPW's gaps; returns the ends' names.

    A sheet lies flat in the die's top plane, from the trace's edge to the
    ground's edge across one gap, `ground_offset - trace/2` wide and as
    long along the line as that is wide. Its integration line runs from the
    ground to the trace, so the two gaps' ports push the same way: the
    even mode a CPW carries, not the slotline mode.

    The ends are named for the pair -- port_1..port_N -- with the two
    gap ports `port_N_a` and `port_N_b`.
    """
    frame, stack = layout.frame, layout.stack
    # the die's own trace, not the board's: they are different lines
    # (with the taper on, the ports sit on the pad-width section: its width, and the
    # ground offset the caller read there)
    trace_width = constraints.chip_pad_trace(layout.values)
    gap = ground_offset - trace_width / 2.0
    if gap <= 0:
        raise PortPlacementError(
            f"The die's ground starts {ground_offset:.3f} mm from the trace's axis, which "
            f"is inside the {trace_width:.3f} mm trace: there is no gap to put a port across."
        )
    # Half a film's thickness up, so the sheet's edges meet the metal's
    # sides when it is drawn as a solid, and its face when it is a sheet.
    height = stack.chip_top + stack.chip_metal_thickness / 2.0

    names: List[str] = []
    for port_id, side, u, v, _nx, _ny in anchors:
        end = f"port_{port_id}"
        for side_label, across in zip(GAP_SIDES, (1.0, -1.0)):
            name = f"{end}_{side_label}"
            if side in ("-x", "+x"):
                # Altium's v across the line; the sheet runs from the trace's
                # edge to the ground's edge on this side.
                trace_edge = v + across * trace_width / 2.0
                ground_edge = v + across * ground_offset
                _low_v, high_v = sorted((trace_edge, ground_edge))
                # frame.point flips v into z, so the sheet's low corner is
                # at the high v.
                origin = frame.point(u - gap / 2.0, high_v, height)
                start = frame.point(u, ground_edge, height)
                stop = frame.point(u, trace_edge, height)
            else:
                # Altium's u across the line; v runs along the line.
                trace_edge = u + across * trace_width / 2.0
                ground_edge = u + across * ground_offset
                low_u, _high_u = sorted((trace_edge, ground_edge))
                origin = frame.point(low_u, v + gap / 2.0, height)
                start = frame.point(ground_edge, v, height)
                stop = frame.point(trace_edge, v, height)
            sheet = hfss.modeler.create_rectangle(
                orientation="XZ",
                origin=origin,
                # The XZ plane's two sizes run along X then Z.
                sizes=[gap, gap],
                name=f"{name}_sheet",
            )
            if not sheet:
                raise PortPlacementError(f"Could not create the gap port sheet for {name}.")
            _attach_lumped(
                hfss, sheet.name, start, stop, 2.0 * impedance, name, as_rlc,
                where=f"a gap port on {sheet.name} at ({u:.3f}, {v:.3f}) mm ({side})",
            )
        log(
            f"Gap ports {end}_a / {end}_b ({side}) at ({u:.3f}, {v:.3f}) mm: {gap:.3f} mm "
            f"across each gap of the die's CPW, trace to ground, each {2.0 * impedance:g} ohm "
            f"so that the pair is {impedance:g} ohm."
        )
        names.append(end)
    return names


def _lumped_ports(hfss, layout, impedance: float, anchors: List[tuple],
                  bottom: float, top: float, log, as_rlc: bool = False) -> List[str]:
    """A lumped port under the trace at each port anchor (`-x`, `+x`, `-y`, `+y`).

    The sheet stands in the transverse plane at `(u, v)`, spanning from
    `bottom` (the backing ground) up to `top` (the trace's underside), and
    the trace's width across. Both of its horizontal edges therefore land
    on metal, which is what a lumped port needs; the vertical edges are
    free in the dielectric, as they are for the ordinary microstrip port
    this is shaped like.

    The CPW here is conductor-backed -- there is a ground plane on the
    underside of the board, not just the coplanar grounds -- so the mode
    this excites is the one the line actually carries.
    """
    frame = layout.frame
    trace_width = layout.values.get("cpw_trace_width", 0.2)
    height = top - bottom

    names: List[str] = []
    for port_id, side, u, v, _nx, _ny in anchors:
        port_name = f"port_{port_id}"
        if side in ("-x", "+x"):
            # frame.point maps Altium (u, v, w) to assembly (x, y, z); the
            # corner the rectangle grows from is the low one in both spanned
            # axes, hence +trace/2 in v (lowest z) and the bottom face up.
            origin = frame.point(u, v + trace_width / 2.0, bottom)
            orientation = "YZ"
            sizes = [height, trace_width]
        else:
            origin = frame.point(u - trace_width / 2.0, v, bottom)
            orientation = "XY"
            sizes = [trace_width, height]
        sheet = hfss.modeler.create_rectangle(
            orientation=orientation,
            origin=origin,
            sizes=sizes,
            name=f"{port_name}_sheet",
        )
        if not sheet:
            raise PortPlacementError(f"Could not create the port sheet for {port_name}.")

        # Ground plane up to the trace: the reference conductor first, so
        # every port's positive terminal is the signal line.
        start = frame.point(u, v, bottom)
        stop = frame.point(u, v, top)
        _attach_lumped(
            hfss, sheet.name, start, stop, impedance, port_name, as_rlc,
            where=f"a lumped port on {sheet.name} at ({u:.3f}, {v:.3f}) mm ({side})",
        )
        log(
            f"Lumped port {port_name} ({side}) at ({u:.3f}, {v:.3f}) mm: "
            f"{trace_width:.3f} mm across the trace, {height:.3f} mm "
            f"from the ground below it, renormalised to {impedance} ohm."
        )
        names.append(port_name)
    return names

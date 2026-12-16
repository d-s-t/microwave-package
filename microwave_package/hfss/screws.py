"""
The corner screws in the HFSS model: the holes they sit in, and the screws.

Everything geometric is decided by `design.screws`; this only builds it.
The screws are the vendor's ISO 10642 M2 models (base_parts/screws), not a
drawing of them: each is imported, shortened to length, and moved onto its
corner. The holes are cut here, in the imported box and lid_inside and in
the board built by `copper_geometry`, as well as being in the SolidWorks
parts, so the model carries them whatever the parts do.

Two deliberate choices:

* The hole in the box is cut to the screw's own diameter, not the tap
  drill. The thread is a surface this model does not resolve, and a screw
  overlapping the metal it is threaded into is an overlap of two
  conductors that validation refuses. The model's thread crests touch the
  hole's wall, and nothing overlaps.
* The lid's countersink is cut to the head's own cone, continued up to the
  lid's top face, so the head sits flush and shares its surface; below the
  cone the lid's clearance hole is wider than the shank, leaving the small
  air gap there is on the bench.
"""
from __future__ import annotations

import logging
from typing import List, Optional

from .. import paths
from ..design import screws as screw_plan

logger = logging.getLogger("microwave_package")

# Lets a cutting tool stand proud of the face it cuts through, so the cut
# does not leave a film of zero thickness on that face.
OVERSHOOT = 0.05


def model_path(length: int) -> str:
    return str(paths.BASE_PARTS_DIR / "screws" / f"Screw_ISO_10642_M2x{length}_A2.STEP")


def _hole_tool(modeler, frame, u, v, radius, bottom, top, name):
    """A cylinder along the up axis, from `bottom` to `top`."""
    tool = modeler.create_cylinder(
        orientation="Y", origin=frame.point(u, v, bottom),
        radius=radius, height=top - bottom,
    )
    tool.name = name
    return tool.name


def _countersink_tool(modeler, frame, u, v, screws, lid_top, lid_bottom, name):
    """The lid's hole: the clearance cylinder all the way through, and the
    90 degree cone that continues the head's, from the clearance diameter
    up to the countersink diameter at the top face."""
    clear_r = screws.clearance_diameter / 2.0
    depth = screws.countersink_depth
    bore = _hole_tool(modeler, frame, u, v, clear_r,
                      lid_bottom - OVERSHOOT, lid_top, f"{name}_bore")
    cone = modeler.create_cone(
        orientation="Y", origin=frame.point(u, v, lid_top - depth),
        bottom_radius=clear_r, top_radius=screw_plan.COUNTERSINK_DIAMETER / 2.0, height=depth,
    )
    cone.name = f"{name}_cone"
    modeler.unite([bore, cone.name])
    return bore


def _import_screw(hfss, length: int, name: str, log) -> str:
    """Import one vendor model and return the name it was given."""
    before = set(hfss.modeler.object_names)
    hfss.modeler.import_3d_cad(model_path(length))
    new = [n for n in hfss.modeler.object_names if n not in before]
    if not new:
        raise ValueError(f"importing {model_path(length)} produced no body")
    if len(new) > 1:
        hfss.modeler.unite(new)
    hfss.modeler[new[0]].name = name
    return name


def _import_and_trim_screw(hfss, model: int, trim: float, tag: str, log) -> None:
    """Import one vendor screw model, trim its tip to length at the origin."""
    _import_screw(hfss, model, tag, log)
    if trim > 1e-6:
        cutter = hfss.modeler.create_box(
            origin=[-3.0, -2.0, -3.0],
            sizes=[6.0, trim + 2.0, 6.0],
        )
        cutter.name = f"{tag}_trim"
        hfss.modeler.subtract(tag, [cutter.name], keep_originals=False)


def _duplicate_screw(modeler, source: str, target: str, delta: List[float], log) -> bool:
    """Clone `source` by `delta` via `duplicate_along_line` (no clipboard Copy/Paste)."""
    dup = getattr(modeler, "duplicate_along_line", None)
    if dup is None:
        return False
    before = set(modeler.object_names)
    try:
        result = dup(source, delta, clones=2, attach=False, duplicate_assignment=False)
    except Exception as exc:  # noqa: BLE001
        log(f"WARNING: could not duplicate {source} for {target} ({exc}); importing separately.")
        return False

    added = [n for n in modeler.object_names if n not in before]
    if not added and isinstance(result, tuple) and len(result) > 1 and result[1]:
        added = list(result[1])
    ok = result[0] if isinstance(result, tuple) else bool(result)
    if not ok or len(added) != 1:
        log(f"WARNING: duplicating {source} for {target} produced {added!r}; importing separately.")
        return False
    modeler[added[0]].name = target
    return True


def _lid_needs_countersink(modeler, frame, u: float, v: float, screws,
                           lid_bottom: float, lid_top: float) -> bool:
    """True unless `lid_inside` already carries the clearance bore and countersink
    at `(u, v)` (e.g. SolidWorks `lid_inside.STEP` already cuts 2.3 mm / 4.28 mm CSK)."""
    probe = getattr(modeler, "get_bodynames_from_position", None)
    if probe is None:
        return True

    clear_r = screws.clearance_diameter / 2.0
    bore_r = max(0.0, clear_r - 0.02)
    bore_w = lid_bottom + min(0.05, max(1e-4, (lid_top - lid_bottom) / 4.0))

    dz = min(0.05, max(1e-4, screws.countersink_depth / 3.0))
    cone_r = max(0.0, screw_plan.COUNTERSINK_DIAMETER / 2.0 - 2.0 * dz)
    cone_w = lid_top - dz

    points = [(u, v, (lid_bottom + lid_top) / 2.0)]
    for du, dv in ((bore_r, 0.0), (-bore_r, 0.0), (0.0, bore_r), (0.0, -bore_r)):
        points.append((u + du, v + dv, bore_w))
    for du, dv in ((cone_r, 0.0), (-cone_r, 0.0), (0.0, cone_r), (0.0, -cone_r)):
        points.append((u + du, v + dv, cone_w))

    for pu, pv, pw in points:
        try:
            names = probe(frame.point(pu, pv, pw))
        except Exception:  # noqa: BLE001 -- unknown: cut, as before
            return True
        if names and "lid_inside" in names:
            return True
    return False


def build_screws(hfss, frame, stack, values, log=logger.info) -> Optional[List[str]]:
    """Cut the holes and stand the four screws up. Returns their names, or
    None when `screws_on` is off.

    `lid_inside.STEP` already carries SolidWorks's 2.3 mm clearance bore and
    4.28 mm countersink, so `lid_inside` is cut only when a corner still has
    metal inside the bore/countersink (legacy STEPs or widened clearance).
    `box.STEP` carries only the 1.6 mm tap drill and is cut to the 2.0 mm screw
    shank so the screw never overlaps `box`; `pcb_substrate` is built solid and
    cut to `screw_clearance_diameter`. Copper keep-outs are already in `copper.txt`.

    The vendor screw STEP is imported and trimmed once (`screw_1`) and cloned
    to the remaining corners via `duplicate_along_line`. Raises ValueError,
    naming what to change, if the lid is too thin for the head, the screw is
    longer than any model, or it would come out of the box.
    """
    screws = screw_plan.plan(values)
    if screws is None:
        return None
    modeler = hfss.modeler

    lid = modeler["lid_inside"].bounding_box
    lid_bottom, lid_top = lid[1], lid[4]
    if lid_top - lid_bottom < screws.min_lid_thickness - 1e-6:
        raise ValueError(
            f"lid_inside is {lid_top - lid_bottom:.3f} mm thick, under the "
            f"{screws.min_lid_thickness:.2f} mm the countersunk head needs "
            f"({screw_plan.HEAD_HEIGHT:g} mm of head plus {screw_plan.MIN_LID_SEAT:g} mm of lid "
            f"under it) -- increase lid_width and rebuild the lid"
        )

    # The board rests on the floor, so the floor's top is the board's
    # underside; the hole goes right through, so the tip is flush with the
    # box's underside.
    floor_top = stack.pcb_bottom
    length = screw_plan.length_for(screws, lid_top, floor_top)
    tip = lid_top - length
    box_bottom = modeler["box"].bounding_box[1]
    if tip < box_bottom - 0.01:
        raise ValueError(
            f"a {length:.2f} mm screw would come out {box_bottom - tip:.2f} mm below the box's "
            f"underside -- the floor is thinner than screw_length expects; reduce screw_length "
            f"or raise screw_engagement"
        )
    model = screw_plan.model_length(length)
    trim = model - length
    log(f"Corner screws: {length:.2f} mm long (head top at {lid_top:.3f} mm, tip at {tip:.3f} mm), "
        f"from the M2x{model} model" + (f" cut {trim:.2f} mm shorter." if trim > 1e-6 else "."))

    shank_r = screw_plan.SCREW_DIAMETER / 2.0
    clear_r = screws.clearance_diameter / 2.0

    box_holes: List[str] = []
    pcb_holes: List[str] = []
    lid_sinks: List[str] = []
    for index, (u, v) in enumerate(screws.positions, start=1):
        tag = f"screw_{index}"
        # box: down from the floor top to the tip, at the screw's own diameter
        box_holes.append(_hole_tool(modeler, frame, u, v, shank_r, tip, floor_top, f"{tag}_box_hole"))
        # board: the clearance hole through the substrate
        pcb_holes.append(_hole_tool(modeler, frame, u, v, clear_r,
                                    stack.pcb_bottom - OVERSHOOT, stack.pcb_top + OVERSHOOT,
                                    f"{tag}_pcb_hole"))
        # lid: clearance bore and countersink only when not already present in STEP
        if _lid_needs_countersink(modeler, frame, u, v, screws, lid_bottom, lid_top):
            lid_sinks.append(_countersink_tool(modeler, frame, u, v, screws, lid_top, lid_bottom, f"{tag}_sink"))

    modeler.subtract("box", box_holes, keep_originals=False)
    modeler.subtract("pcb_substrate", pcb_holes, keep_originals=False)
    cut_parts = ["box", "pcb_substrate"]
    if lid_sinks:
        modeler.subtract("lid_inside", lid_sinks, keep_originals=False)
        cut_parts.append("lid_inside")

    # Import and trim the first screw once at the origin (tip at Y = 0, flat top
    # at Y = model), move it onto corner 1, then clone it onto the remaining corners.
    names: List[str] = []
    first_u, first_v = screws.positions[0]
    first_tag = "screw_1"
    _import_and_trim_screw(hfss, model, trim, first_tag, log)
    x1, _, z1 = frame.point(first_u, first_v, 0.0)
    modeler.move([first_tag], [x1, lid_top - model, z1])
    names.append(first_tag)

    cloned = 0
    for index, (u, v) in enumerate(screws.positions[1:], start=2):
        tag = f"screw_{index}"
        xk, _, zk = frame.point(u, v, 0.0)
        if _duplicate_screw(modeler, first_tag, tag, [xk - x1, 0.0, zk - z1], log):
            cloned += 1
        else:
            _import_and_trim_screw(hfss, model, trim, tag, log)
            modeler.move([tag], [xk, lid_top - model, zk])
        names.append(tag)

    skipped_lid = "" if lid_sinks else " (lid_inside already had matching holes)"
    clone_note = f", cloned {cloned}" if cloned else ""
    log(f"Cut the screw holes in {', '.join(cut_parts)}{skipped_lid}; "
        f"placed {', '.join(names)} (imported once{clone_note}).")
    return names
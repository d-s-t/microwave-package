"""
Where the wire bonds go.

Bonds are drawn twice over: Altium places the pads they land on, and
HFSS builds the wires themselves. If each worked the positions out for
itself they would drift apart the first time a parameter changed, and a
bond landing next to its pad rather than on it is the kind of thing that
looks fine in a tree and is wrong in a field solve. So the layout is
computed once, here, and written to a file both sides read.

The arrangement:

  * The signal is bonded at each end of the feedline, with TWO wires
    rather than one. A single wire is an inductance in series with the
    line; two in parallel roughly halve it.

  * The ground is bonded all the way round the die, not only at the
    feedline ends. The die sits in a pocket surrounded by ground, and
    leaving three sides unbonded leaves the die's ground referenced only
    through the two ends.

  * Ground bonds keep clear of the CPW gap by `via_gnd_clearance` -- the
    same setback the via fence uses. Landing them at the gap edge puts
    metal where the field between line and ground is strongest.

  * The board-side fingers sit midway between the edge of the PCB's
    opening and the limit `bonding_clearence` sets for the lid -- not
    on that limit, and not measured from the die's own edge, which is
    inside the hole. See `constraints.finger_offset`.

  * Every pad lands WHOLLY on the die's copper, and no two pads touch.
    See `_row` for why that needs saying.

There is deliberately no "number of bonds" parameter. The count follows
from the die size and the pad pitch, which is how it works on the bench:
you fit as many as the perimeter takes.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional

from . import parameter_meta
from .constraints import CHIP_COPPER_INSET, chip_pad_trace, chip_signal_pad_length, chip_taper_on, finger_offset, ground_bond_start

SIGNAL = "signal"
GROUND = "ground"

# Wires per signal bond, at each end of the line.
SIGNAL_WIRES = 2


@dataclass(frozen=True)
class Bond:
    """One wire, from a pad on the board to a pad on the die."""
    kind: str
    pcb_x: float
    pcb_y: float
    chip_x: float
    chip_y: float


def _frange(start: float, limit: float, step: float) -> List[float]:
    """Positions from `start`, none of them past `limit`."""
    out = []
    x = start
    while x <= limit + 1e-9:
        out.append(x)
        x += step
    return out


def _row(limit: float, pitch: float) -> List[float]:
    """A row of positions on `pitch`, centred, none of them past `limit`.

    Centred rather than started from one end: the die side is rarely a
    whole number of pitches, and a row grown from one end puts the
    leftover at the other, so the pads sit off-centre and the last one
    hangs over the edge.
    """
    if limit < 0 or pitch <= 0:
        return []
    count = int(math.floor(2.0 * limit / pitch + 1e-9)) + 1
    first = -pitch * (count - 1) / 2.0
    return [first + i * pitch for i in range(count)]


def _ground_positions_for_edge(centers: List[float], limit: float, gnd_clear: float,
                               pitch: float) -> List[float]:
    """Tangential ground-bond positions along one die edge inside [-limit, +limit],
    keeping clear of every signal pad centre in `centers` by at least `gnd_clear`."""
    if limit < 0 or pitch <= 0:
        return []
    if not centers:
        return _row(limit, pitch)

    centers = sorted(centers)
    # Symmetric 1-port edge (centre at 0): mirror outward from the CPW gap.
    if len(centers) == 1 and abs(centers[0]) < 1e-9:
        out: List[float] = []
        for t in _frange(gnd_clear, limit, pitch):
            out.append(-t)
            out.append(t)
        return out

    # Symmetric 2-port edge (centres at -t0, +t0): centred row between them,
    # plus mirrored outward rows toward each corner.
    if len(centers) == 2 and abs(centers[0] + centers[1]) < 1e-9:
        t0 = abs(centers[1])
        out = []
        inner_limit = t0 - gnd_clear
        if inner_limit >= -1e-9:
            out.extend(_row(max(inner_limit, 0.0), pitch))
        for t in _frange(t0 + gnd_clear, limit, pitch):
            out.append(-t)
            out.append(t)
        return out

    # General fallback: split [-limit, +limit] around every exclusion interval.
    intervals: List[tuple] = [(-limit, limit)]
    for c in centers:
        lo_ex, hi_ex = c - gnd_clear, c + gnd_clear
        updated: List[tuple] = []
        for a, b in intervals:
            if hi_ex <= a or lo_ex >= b:
                updated.append((a, b))
            else:
                if a < lo_ex:
                    updated.append((a, lo_ex))
                if hi_ex < b:
                    updated.append((hi_ex, b))
        intervals = updated

    out = []
    for a, b in intervals:
        if b < a - 1e-9:
            continue
        mid = (a + b) / 2.0
        half = (b - a) / 2.0
        out.extend(mid + offset for offset in _row(half, pitch))
    return out


def layout(values: Dict[str, float], gap: float, chip_gap: Optional[float] = None,
           chip_pad_gap: Optional[float] = None) -> List[Bond]:
    """Every bond on the package, board pad to die pad.

    `gap` is the board's solved CPW gap, and `chip_gap` the die's (which has
    its own trace, `chip_trace_width`); the wider of the two lines decides how
    far out the ground bonds have to start at the feedline ends, and each
    signal pad sits on its own line's centre conductor.

    The bare board (`no_chip`) has no die to bond to, so no bonds.
    """
    if parameter_meta.is_bare_board(values):
        return []

    from . import smp

    # `span` below is the finger's own offset from the die's edge. It is
    # NOT bonding_clearence: that is where the lid has to stay clear to,
    # and the finger goes midway between the opening and it.
    chip_half_l = values.get("chip_length", 6.3) / 2.0
    chip_half_s = values.get("chip_side", 6.3) / 2.0
    span = finger_offset(values.get("bonding_clearence", 1.0),
                         values.get("cavity_clearance", 0.1))
    pitch = values.get("bond_pad_pitch", 0.4)
    pad_w = values.get("bond_pad_width", 0.15)
    inset = values.get("bond_pad_length", 0.3)
    trace = values.get("cpw_trace_width", 0.2)
    # the die's signal copper where the wires land: its pad width when the line tapers
    die_trace = chip_pad_trace(values)

    bonds: List[Bond] = []

    # Where the die's copper actually stops. The substrate is the die's
    # real size, but its metal is pulled in by CHIP_COPPER_INSET, so
    # this -- not the die edge -- is what a pad has to stay inside.
    copper_half_l = chip_half_l - CHIP_COPPER_INSET
    copper_half_s = chip_half_s - CHIP_COPPER_INSET

    port_count = smp.port_count_of(values)
    if port_count == 2:
        # A pad is drawn `inset` along x by `pad_w` along y whichever edge it
        # sits on, so a row's own bound depends on which way it runs.
        #
        # Rows used to run to the die edge in both directions, which put the
        # last pad of every row over the edge of the die's copper: the pads
        # nearest each corner hung 0.07-0.20 mm out into bare silicon, and
        # one corner pad reached past the die outline itself. United with the
        # ground plane that reads as four ragged, notched corners, and the
        # wire on the overhanging pad lands on substrate, not metal.
        end_limit = copper_half_s - pad_w / 2.0

        # The side rows stop a full pitch short of the end rows' line. Bound
        # only by the copper edge they would still reach x = 2.85 while the
        # end pads span 2.70..3.00 -- overlapping pads at all four corners,
        # which is the same ragged outline by another route.
        side_limit = min(chip_half_l - inset - pitch, copper_half_l - inset / 2.0)

        # --- the two feedline ends -----------------------------------------
        for sign in (-1.0, 1.0):
            pcb_x = sign * (chip_half_l + span)
            chip_x = sign * (chip_half_l - inset)

            # Signal: two wires side by side, both on the centre conductor --
            # the board's at the board end, the die's at the die end.
            offset = trace / 4.0
            chip_offset = die_trace / 4.0
            # With the taper on, the die's signal pad fills the pad section at the
            # copper's edge, shorter than the ground pads (see chip_signal_pad_length).
            signal_x = sign * (copper_half_l - chip_signal_pad_length(values) / 2.0) if chip_taper_on(values) else chip_x
            for wire in (-1.0, 1.0):
                bonds.append(Bond(SIGNAL, pcb_x, wire * offset, signal_x, wire * chip_offset))

            # Ground: out beyond the gap, then every pitch toward the corner.
            first = ground_bond_start(values, gap, chip_gap, chip_pad_gap) + pad_w / 2.0
            for y in _frange(first, end_limit, pitch):
                for side in (-1.0, 1.0):
                    bonds.append(Bond(GROUND, pcb_x, side * y, chip_x, side * y))

        # --- the two long sides --------------------------------------------
        # Nothing here is near the line, so these are ground the whole way.
        for sign in (-1.0, 1.0):
            pcb_y = sign * (chip_half_s + span)
            chip_y = sign * (chip_half_s - inset)
            for x in _row(side_limit, pitch):
                bonds.append(Bond(GROUND, x, pcb_y, x, chip_y))

        return bonds

    # --- 4-sided multi-port layout (6-port, 8-port) ------------------------
    # On 4-sided packages, every edge carries radially oriented pads (length
    # `inset` along the edge normal, width `pad_w` along the edge tangent), so
    # every edge stops short of the perpendicular edge's pad band at all four
    # corners. Each port gets two parallel signal wires flanked by ground bonds.
    ports = smp.port_layout(values)
    by_side: Dict[str, List[smp.PortSpec]] = {"-x": [], "+x": [], "-y": [], "+y": []}
    for port in ports:
        by_side[port.side].append(port)

    gnd_clear = ground_bond_start(values, gap, chip_gap, chip_pad_gap) + pad_w / 2.0
    offset = trace / 4.0
    chip_offset = die_trace / 4.0
    taper_on = chip_taper_on(values)
    sig_pad_len = chip_signal_pad_length(values)

    for side in ("-x", "+x", "-y", "+y"):
        is_x = side in ("-x", "+x")
        sign = -1.0 if side.startswith("-") else 1.0
        chip_half_n = chip_half_l if is_x else chip_half_s
        chip_half_t = chip_half_s if is_x else chip_half_l
        copper_half_n = copper_half_l if is_x else copper_half_s
        copper_half_t = copper_half_s if is_x else copper_half_l

        pcb_n = sign * (chip_half_n + span)
        chip_n = sign * (chip_half_n - inset)
        signal_n = sign * (copper_half_n - sig_pad_len / 2.0) if taper_on else chip_n

        def make_bond(kind: str, pn: float, pt: float, cn: float, ct: float) -> Bond:
            if is_x:
                return Bond(kind, pn, pt, cn, ct)
            return Bond(kind, pt, pn, ct, cn)

        side_ports = by_side[side]
        centers: List[float] = []
        for port in side_ports:
            t_c = port.chip_pad_y if is_x else port.chip_pad_x
            centers.append(t_c)
            for wire in (-1.0, 1.0):
                bonds.append(make_bond(
                    SIGNAL, pcb_n, t_c + wire * offset,
                    signal_n, t_c + wire * chip_offset,
                ))

        # Stop short of the perpendicular edge's pad band (chip_half_t - 1.5*inset)
        # and stay wholly inside the die's copper.
        edge_limit = min(chip_half_t - inset - pitch, copper_half_t - pad_w / 2.0)
        for t in _ground_positions_for_edge(centers, edge_limit, gnd_clear, pitch):
            bonds.append(make_bond(GROUND, pcb_n, t, chip_n, t))

    return bonds


def write_file(path: str, bonds: List[Bond]) -> None:
    """Write the layout for Altium and HFSS to share.

    One record per line: `kind|pcb_x|pcb_y|chip_x|chip_y`, millimetres,
    relative to the board centre.
    """
    lines = [
        "# wire bonds, millimetres, relative to the board centre",
        "# kind|pcb_x|pcb_y|chip_x|chip_y",
    ]
    for b in bonds:
        lines.append(f"{b.kind}|{b.pcb_x!r}|{b.pcb_y!r}|{b.chip_x!r}|{b.chip_y!r}")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def read_file(path: str) -> List[Bond]:
    bonds = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            kind, px, py, cx, cy = line.split("|")
            bonds.append(Bond(kind, float(px), float(py), float(cx), float(cy)))
    return bonds

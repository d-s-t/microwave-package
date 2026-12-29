"""Pure-Python 2-port PCB and chip ``copper.txt`` generation.

Reproduces the 2-port copper geometry built by
``base_parts/altium/GenerateFromParams.pas`` and exported by
``base_parts/altium/ExportCopper.pas`` so parameter sweeps can generate
``copper.txt`` directly in Python without launching Altium (``X2.EXE``).
Altium remains available for multi-port boards and for lazy
``package.PcbDoc`` generation in ``workflow/manufacturing.py``.
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional, Sequence, Tuple

from . import bonds as bonds_mod
from . import copper_geometry as cg
from . import smp

Point = Tuple[float, float]
BBox = Tuple[float, float, float, float]

VOID_STEPS = 32
GAP_TOLERANCE = 0.001
SCREW_BLOCK_MARGIN = 0.5
CHIP_COPPER_INSET = 0.15


def _fmt_mm(val: float) -> str:
    """Format a millimetre coordinate concisely without trailing zeros."""
    rounded = round(float(val), 6)
    if rounded == 0.0:
        rounded = 0.0
    text = f"{rounded:.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def corner_points(
    cx: float,
    cy: float,
    arrive_horizontal: bool,
    half_l: float,
    half_s: float,
    pcb_r: float,
) -> List[Point]:
    """Corner points for a PCB outline vertex, rounding when on the board corner."""
    if pcb_r > 0.0 and abs(abs(cx) - half_l) < 1e-4 and abs(abs(cy) - half_s) < 1e-4:
        sx = 1.0 if cx > 0.0 else -1.0
        sy = 1.0 if cy > 0.0 else -1.0
        cu = cx - sx * pcb_r
        cv = cy - sy * pcb_r
        pts: List[Point] = []
        for k in range(9):
            theta = (math.pi / 2.0) * (k if arrive_horizontal else (8 - k)) / 8.0
            pts.append((cu + sx * pcb_r * math.sin(theta), cv + sy * pcb_r * math.cos(theta)))
        return pts
    return [(cx, cy)]


def plane_corner_points(
    cx: float,
    cy: float,
    arrive_horizontal: bool,
    half_l: float,
    half_s: float,
    pcb_r: float,
    screw_u: float,
    screw_v: float,
    screw_block_s: float,
) -> List[Point]:
    """Exact match for ``AddPlaneCorner`` / ``AddCorner`` in GenerateFromParams.pas."""
    if screw_block_s > 0.0 and abs(abs(cx) - half_l) < 1e-4 and abs(abs(cy) - half_s) < 1e-4:
        sx = 1.0 if cx > 0.0 else -1.0
        sy = 1.0 if cy > 0.0 else -1.0
        xn = sx * (abs(screw_u) - screw_block_s)
        yn = sy * (abs(screw_v) - screw_block_s)
        if arrive_horizontal:
            return [(xn, cy), (xn, yn), (cx, yn)]
        return [(cx, yn), (xn, yn), (xn, cy)]
    return corner_points(cx, cy, arrive_horizontal, half_l, half_s, pcb_r)


def point_to_segment_dist(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float,
) -> float:
    """Minimum Euclidean distance from (px, py) to line segment (x1, y1)-(x2, y2)."""
    dx, dy = x2 - x1, y2 - y1
    seg_sq = dx * dx + dy * dy
    if seg_sq < 1e-18:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _rect_region(
    layer: str,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    pkg_half_l: float,
    pkg_half_s: float,
    pcb_r: float,
    screw_u: float,
    screw_v: float,
    screw_block_s: float,
) -> cg.Region:
    pts: List[Point] = []
    pts.extend(plane_corner_points(x1, y1, False, pkg_half_l, pkg_half_s, pcb_r, screw_u, screw_v, screw_block_s))
    pts.extend(plane_corner_points(x2, y1, True, pkg_half_l, pkg_half_s, pcb_r, screw_u, screw_v, screw_block_s))
    pts.extend(plane_corner_points(x2, y2, False, pkg_half_l, pkg_half_s, pcb_r, screw_u, screw_v, screw_block_s))
    pts.extend(plane_corner_points(x1, y2, True, pkg_half_l, pkg_half_s, pcb_r, screw_u, screw_v, screw_block_s))
    return cg.Region(layer, tuple(pts))


def _ground_plane(
    side: float,
    copper_half_l: float,
    copper_half_s: float,
    gnd_inner: float,
    launch_x: float,
    void_r: float,
    slot_half: float,
    land_half: float,
    cav_half_l: float,
    cav_half_s: float,
    pull_edge: float,
    pull_reach: float,
    pkg_half_l: float,
    pkg_half_s: float,
    pcb_r: float,
    screw_u: float,
    screw_v: float,
    screw_block_s: float,
    taper_stations: Sequence[Tuple[float, float, float]] = (),
) -> cg.Region:
    """Build one coplanar ground plane matching ``AddGroundPlane`` in GenerateFromParams.pas."""
    has_launch = (
        launch_x > 0.0
        and void_r > gnd_inner
        and void_r < copper_half_s
        and void_r > slot_half
        and land_half < launch_x
    )
    has_cavity = (
        cav_half_l > 0.0
        and cav_half_s > gnd_inner
        and cav_half_s < copper_half_s
        and cav_half_l < copper_half_l
    )
    if has_launch and cav_half_l >= launch_x - land_half:
        has_cavity = False

    has_pull = (
        has_launch
        and pull_edge > gnd_inner
        and pull_edge < slot_half
        and pull_reach > land_half
        and pull_reach < launch_x
    )
    if has_pull and has_cavity and cav_half_l >= launch_x - pull_reach:
        has_cavity = False

    has_taper = bool(taper_stations) and (not has_launch) and (not has_cavity)
    pts: List[Point] = []
    if has_taper:
        pts.append((-copper_half_l, side * (taper_stations[0][1] / 2.0 + taper_stations[0][2])))
        for tx, tw, tg in taper_stations:
            pts.append((-tx, side * (tw / 2.0 + tg)))
    else:
        pts.append((-copper_half_l, side * gnd_inner))

    if has_launch:
        x_out = math.sqrt(void_r * void_r - gnd_inner * gnd_inner)
        x_slot = math.sqrt(void_r * void_r - slot_half * slot_half)
        a1 = math.pi / 2.0 - math.atan(-x_out / gnd_inner)
        a2 = math.pi / 2.0 - math.atan(x_slot / slot_half)
        for i in range(VOID_STEPS + 1):
            ang = a1 + (a2 - a1) * i / VOID_STEPS
            pts.append((-launch_x + void_r * math.cos(ang), side * void_r * math.sin(ang)))
        pts.append((-launch_x + land_half, side * slot_half))
        if has_pull:
            pts.append((-launch_x + land_half, side * pull_edge))
            pts.append((-launch_x + pull_reach, side * pull_edge))
            pts.append((-launch_x + pull_reach, side * gnd_inner))
        else:
            pts.append((-launch_x + land_half, side * gnd_inner))

    if has_cavity:
        pts.append((-cav_half_l, side * gnd_inner))
        pts.append((-cav_half_l, side * cav_half_s))
        pts.append((cav_half_l, side * cav_half_s))
        pts.append((cav_half_l, side * gnd_inner))

    if has_launch:
        if has_pull:
            pts.append((launch_x - pull_reach, side * gnd_inner))
            pts.append((launch_x - pull_reach, side * pull_edge))
            pts.append((launch_x - land_half, side * pull_edge))
        else:
            pts.append((launch_x - land_half, side * gnd_inner))
        pts.append((launch_x - land_half, side * slot_half))
        for i in range(VOID_STEPS + 1):
            ang = (math.pi - a2) + (a2 - a1) * i / VOID_STEPS
            pts.append((launch_x + void_r * math.cos(ang), side * void_r * math.sin(ang)))

    if has_taper:
        for tx, tw, tg in reversed(taper_stations):
            pts.append((tx, side * (tw / 2.0 + tg)))
        pts.append((copper_half_l, side * (taper_stations[0][1] / 2.0 + taper_stations[0][2])))
    else:
        pts.append((copper_half_l, side * gnd_inner))

    pts.extend(plane_corner_points(
        copper_half_l, side * copper_half_s, False,
        pkg_half_l, pkg_half_s, pcb_r, screw_u, screw_v, screw_block_s,
    ))
    pts.extend(plane_corner_points(
        -copper_half_l, side * copper_half_s, True,
        pkg_half_l, pkg_half_s, pcb_r, screw_u, screw_v, screw_block_s,
    ))
    return cg.Region(cg.TOP, tuple(pts))


def _screw_block_regions(
    pkg_half_l: float,
    pkg_half_s: float,
    pcb_r: float,
    screw_u: float,
    screw_v: float,
    screw_keep_r: float,
    screw_block_s: float,
) -> List[cg.Region]:
    """Quadrant copper blocks around the four corner screws on top and bottom."""
    regions: List[cg.Region] = []
    ea, eb = pkg_half_l - screw_u, pkg_half_s - screw_v
    for sx in (-1.0, 1.0):
        for sy in (-1.0, 1.0):
            cx_s, cy_s = sx * screw_u, sy * screw_v
            for layer in (cg.TOP, cg.BOTTOM):
                for q in range(4):
                    qa = -1.0 if (q == 0 or q == 2) else 1.0
                    qb = -1.0 if q < 2 else 1.0
                    la = screw_block_s if qa < 0.0 else ea
                    lb = screw_block_s if qb < 0.0 else eb
                    pts: List[Point] = []
                    for k in range(9):
                        phi = (math.pi / 2.0) * k / 8.0
                        a = qa * screw_keep_r * math.sin(phi)
                        b = qb * screw_keep_r * math.cos(phi)
                        pts.append((cx_s + sx * a, cy_s + sy * b))
                    pts.append((cx_s + sx * qa * la, cy_s))
                    pts.extend(corner_points(
                        cx_s + sx * qa * la, cy_s + sy * qb * lb, False,
                        pkg_half_l, pkg_half_s, pcb_r,
                    ))
                    pts.append((cx_s, cy_s + sy * qb * lb))
                    regions.append(cg.Region(layer, tuple(pts)))
    return regions


def _smp_launch_primitives(smp_origin: float) -> Tuple[List[cg.Pad], List[cg.Region], List[BBox]]:
    """Place both SMP launch footprints from ``smp.PADS`` and ``smp.GROUND_LAND``."""
    pads: List[cg.Pad] = []
    regions: List[cg.Region] = []
    comp_bboxes: List[BBox] = []
    for sign, rot_deg in ((-1.0, 90.0), (1.0, 270.0)):
        ox = sign * smp_origin
        for u, v, su, sv in smp.PADS:
            px = ox - sign * v
            py = sign * u
            pads.append(cg.Pad(cg.TOP, px, py, su, sv, rot_deg))
        pts = tuple((ox - sign * v, sign * u) for u, v in smp.GROUND_LAND)
        regions.append(cg.Region(cg.TOP, pts))
        xs = [pt[0] for pt in pts]
        ys = [pt[1] for pt in pts]
        comp_bboxes.append((min(xs), max(xs), min(ys), max(ys)))
    return pads, regions, comp_bboxes


def _place_via_lattice(
    params: Dict[str, float],
    half_l: float,
    half_s: float,
    pcb_r: float,
    trace_half_l: float,
    smp_origin: float,
    void_r: float,
    pull_edge: float,
    pull_reach: float,
    cav_half_l: float,
    cav_half_s: float,
    screw_u: float,
    screw_v: float,
    screw_keep_r: float,
    corridor: float,
    tracks: Sequence[cg.Track],
    pads: Sequence[cg.Pad],
    comp_bboxes: Sequence[BBox],
) -> List[cg.Via]:
    """Place shielding fence + ground-plane stitching vias matching ``AddViaLattice``."""
    if float(params.get("vias_off", 0.0)) > 0.5:
        return []
    via_dia = float(params.get("via_diameter", 0.3))
    via_step = float(params.get("via_max_spacing", 0.8))
    stitch_step = float(params.get("via_stitch_spacing", via_step))
    via_min_gap = float(params.get("via_min_spacing", 0.2))
    via_edge_clear = float(params.get("via_edge_clearance", via_min_gap))
    if via_step <= 0.0:
        return []

    fence_y = corridor + via_dia / 2.0
    board_edge_pad = via_dia / 2.0 + via_edge_clear - GAP_TOLERANCE
    half_obs = via_dia / 2.0 + via_min_gap - GAP_TOLERANCE
    corridor_lim = corridor + via_dia / 2.0 - GAP_TOLERANCE
    void_reach = void_r + half_obs
    screw_reach = screw_keep_r + half_obs

    obstacle_bboxes: List[BBox] = list(comp_bboxes)
    for pad in pads:
        cs = pad.corners()
        xs = [u for u, _v in cs]
        ys = [v for _u, v in cs]
        obstacle_bboxes.append((min(xs), max(xs), min(ys), max(ys)))

    via_box = via_dia + via_min_gap - GAP_TOLERANCE
    cell_size = max(via_box, 1e-3)
    buckets: Dict[Tuple[int, int], List[Point]] = {}
    vias: List[cg.Via] = []

    def clear_of_edge(pos: float, half: float) -> bool:
        return abs(pos) + board_edge_pad <= half

    def try_via(x: float, y: float) -> None:
        if not (clear_of_edge(x, half_l) and clear_of_edge(y, half_s)):
            return
        if pcb_r > 0.0 and abs(x) > half_l - pcb_r and abs(y) > half_s - pcb_r:
            reach = math.hypot(abs(x) - (half_l - pcb_r), abs(y) - (half_s - pcb_r))
            if reach + board_edge_pad > pcb_r:
                return
        if (cav_half_l > 0.0 or cav_half_s > 0.0):
            if abs(x) < cav_half_l + half_obs and abs(y) < cav_half_s + half_obs:
                return
        if abs(x) < trace_half_l and abs(y) < corridor_lim:
            return
        if smp_origin > 0.0:
            if math.hypot(x - smp_origin, y) < void_reach or math.hypot(x + smp_origin, y) < void_reach:
                return
        if pull_edge > 0.0 and smp_origin > 0.0:
            if (
                abs(x) < smp_origin
                and smp_origin - abs(x) < pull_reach + half_obs
                and abs(y) < pull_edge + half_obs
            ):
                return
        if screw_keep_r > 0.0:
            if math.hypot(abs(x) - screw_u, abs(y) - screw_v) < screw_reach:
                return
        for trk in tracks:
            if point_to_segment_dist(x, y, trk.x1, trk.y1, trk.x2, trk.y2) < trk.width / 2.0 + half_obs:
                return
        for left, right, bottom, top in obstacle_bboxes:
            if x + half_obs >= left and x - half_obs <= right and y + half_obs >= bottom and y - half_obs <= top:
                return
        cx_b = int(math.floor(x / cell_size))
        cy_b = int(math.floor(y / cell_size))
        for dx_c in (-1, 0, 1):
            for dy_c in (-1, 0, 1):
                for px, py in buckets.get((cx_b + dx_c, cy_b + dy_c), ()):
                    if (
                        x + half_obs >= px - via_dia / 2.0
                        and x - half_obs <= px + via_dia / 2.0
                        and y + half_obs >= py - via_dia / 2.0
                        and y - half_obs <= py + via_dia / 2.0
                    ):
                        return
        buckets.setdefault((cx_b, cy_b), []).append((x, y))
        vias.append(cg.Via(x, y, via_dia, via_dia / 2.0))

    if stitch_step == via_step:
        stagger = False
        k = 0
        row_y = fence_y
        while clear_of_edge(row_y, half_s):
            row_shift = via_step / 2.0 if stagger else 0.0
            col_x = row_shift
            while clear_of_edge(col_x, half_l):
                for sx in (0, 1):
                    for sy in (0, 1):
                        if sx == 0 or col_x > 0.0:
                            try_via(col_x if sx == 0 else -col_x, row_y if sy == 0 else -row_y)
                col_x += via_step
            k += 1
            row_y = fence_y + k * via_step
            stagger = not stagger

        col_x = via_step / 2.0
        while clear_of_edge(col_x, half_l):
            if col_x >= smp_origin + void_r:
                for sx in (0, 1):
                    try_via(col_x if sx == 0 else -col_x, 0.0)
            col_x += via_step
    else:
        # Pass 1: flanking shield fence along the CPW traces at via_step.
        if clear_of_edge(fence_y, half_s):
            col_x = 0.0
            while clear_of_edge(col_x, half_l) and col_x <= trace_half_l:
                for sx in (0, 1):
                    for sy in (0, 1):
                        if sx == 0 or col_x > 0.0:
                            try_via(col_x if sx == 0 else -col_x, fence_y if sy == 0 else -fence_y)
                col_x += via_step

        # Pass 2: bulk ground-plane stitching rows and behind-launch strip at stitch_step.
        if stitch_step > 0.0:
            stagger = False
            k = 0
            row_y = fence_y
            while clear_of_edge(row_y, half_s):
                row_shift = stitch_step / 2.0 if stagger else 0.0
                col_x = row_shift
                while clear_of_edge(col_x, half_l):
                    for sx in (0, 1):
                        for sy in (0, 1):
                            if sx == 0 or col_x > 0.0:
                                try_via(col_x if sx == 0 else -col_x, row_y if sy == 0 else -row_y)
                    col_x += stitch_step
                k += 1
                row_y = fence_y + k * stitch_step
                stagger = not stagger

            col_x = stitch_step / 2.0
            while clear_of_edge(col_x, half_l):
                if col_x >= smp_origin + void_r:
                    for sx in (0, 1):
                        try_via(col_x if sx == 0 else -col_x, 0.0)
                col_x += stitch_step

    return vias


def build_copper_boards(
    values: Dict[str, float],
    params: Dict[str, float],
    bond_list: Sequence[bonds_mod.Bond],
) -> Dict[str, cg.BoardCopper]:
    """Build 2-port ``package`` (and ``chip`` when not ``no_chip``) copper records."""
    half_l = float(params.get("pcb_length", values.get("pcb_length", 26.0))) / 2.0
    half_s = float(params.get("pcb_side", values.get("pcb_side", 10.0))) / 2.0
    pcb_r = float(params.get("pcb_corner_radius", 0.0))
    trace = float(params.get("cpw_trace_width", values.get("cpw_trace_width", 0.2)))
    gap = float(params["pcb_cpw_gap"])

    chip_half_l = float(params.get("chip_length", values.get("chip_length", 6.3))) / 2.0
    chip_half_s = float(params.get("chip_side", values.get("chip_side", 6.3))) / 2.0
    chip_gap = float(params.get("chip_cpw_gap", gap))
    chip_trace = float(params.get("chip_trace_width", trace))

    taper_n = int(round(float(params.get("chip_taper_n", 0.0))))
    taper_stations: List[Tuple[float, float, float]] = []
    if taper_n >= 2:
        taper_stations = [
            (
                float(params[f"chip_taper_x{i}"]),
                float(params[f"chip_taper_w{i}"]),
                float(params[f"chip_taper_g{i}"]),
            )
            for i in range(taper_n)
        ]

    pad_w = float(params.get("bond_pad_length", values.get("bond_pad_length", 0.3)))
    pad_h = float(params.get("bond_pad_width", values.get("bond_pad_width", 0.15)))
    if taper_stations:
        chip_pad_trace = float(params.get("chip_pad_trace_width", chip_trace))
        chip_signal_w = float(params.get("chip_pad_section", 0.15))
    else:
        chip_pad_trace = chip_trace
        chip_signal_w = pad_w

    port_space = float(params.get("port_space", values.get("port_space", 1.5)))
    void_r = float(params.get("smp_void_r", smp.VOID_RADIUS))
    slot_half = float(params.get("smp_slot_half", smp.SLOT_HALF_U))
    land_half = float(params.get("smp_land_half", smp.GROUND_LAND_HALF))
    smp_outer_v = float(params.get("smp_outer_v", smp.OUTER_V))
    smp_sig_v = float(params.get("smp_sig_v", smp.SIGNAL_V))
    launch_clear = float(params.get("launch_clearance", 0.2))
    smp_sig_half_w = float(params.get("smp_sig_half_w", 0.0))
    if smp_sig_half_w > 0.0:
        pull_edge = smp_sig_half_w + launch_clear
        pull_reach = smp_sig_v + float(params.get("smp_sig_half_l", smp.SIGNAL_HALF_L)) + launch_clear
    else:
        pull_edge = 0.0
        pull_reach = 0.0

    no_chip = float(params.get("no_chip", values.get("no_chip", 0.0))) > 0.5
    if no_chip:
        cav_half_l, cav_half_s = 0.0, 0.0
    else:
        cav_half_l = float(params.get("cavity_length", chip_half_l * 2.0)) / 2.0
        cav_half_s = float(params.get("cavity_side", chip_half_s * 2.0)) / 2.0

    screws_on = float(params.get("screws_on", values.get("screws_on", 0.0))) > 0.5
    if screws_on:
        screw_inset = float(params.get("screw_inset", values.get("screw_inset", 3.5)))
        screw_u = half_l - screw_inset
        screw_v = half_s - screw_inset
        screw_keep_r = float(params.get("screw_keepout_diameter", 3.0)) / 2.0
        screw_block_s = screw_keep_r + SCREW_BLOCK_MARGIN
    else:
        screw_u = screw_v = screw_keep_r = screw_block_s = 0.0

    smp_origin = half_l - port_space + smp_outer_v
    trace_half_l = smp_origin - smp_sig_v
    fill_half_l = smp_origin - smp_outer_v
    gnd_inner = trace / 2.0 + gap

    pkg_tracks: List[cg.Track] = []
    if cav_half_l > 0.0 and cav_half_l < trace_half_l:
        pkg_tracks.append(cg.Track(cg.TOP, -trace_half_l, 0.0, -cav_half_l, 0.0, trace))
        pkg_tracks.append(cg.Track(cg.TOP, cav_half_l, 0.0, trace_half_l, 0.0, trace))
    else:
        pkg_tracks.append(cg.Track(cg.TOP, -trace_half_l, 0.0, trace_half_l, 0.0, trace))

    pkg_regions: List[cg.Region] = [
        _ground_plane(
            side, half_l, half_s, gnd_inner, smp_origin, void_r, slot_half, land_half,
            cav_half_l, cav_half_s, pull_edge, pull_reach,
            half_l, half_s, pcb_r, screw_u, screw_v, screw_block_s,
        )
        for side in (1.0, -1.0)
    ]

    if fill_half_l < half_l:
        pkg_regions.append(_rect_region(
            cg.TOP, -half_l, -gnd_inner, -fill_half_l, gnd_inner,
            half_l, half_s, pcb_r, screw_u, screw_v, screw_block_s,
        ))
        pkg_regions.append(_rect_region(
            cg.TOP, fill_half_l, -gnd_inner, half_l, gnd_inner,
            half_l, half_s, pcb_r, screw_u, screw_v, screw_block_s,
        ))

    if cav_half_l <= 0.0:
        pkg_regions.append(_rect_region(
            cg.BOTTOM, -half_l, -half_s, half_l, half_s,
            half_l, half_s, pcb_r, screw_u, screw_v, screw_block_s,
        ))
    else:
        if cav_half_l < half_l:
            pkg_regions.append(_rect_region(
                cg.BOTTOM, -half_l, -half_s, -cav_half_l, half_s,
                half_l, half_s, pcb_r, screw_u, screw_v, screw_block_s,
            ))
            pkg_regions.append(_rect_region(
                cg.BOTTOM, cav_half_l, -half_s, half_l, half_s,
                half_l, half_s, pcb_r, screw_u, screw_v, screw_block_s,
            ))
        if cav_half_s < half_s:
            strip_half_l = min(cav_half_l, half_l)
            pkg_regions.append(_rect_region(
                cg.BOTTOM, -strip_half_l, -half_s, strip_half_l, -cav_half_s,
                half_l, half_s, pcb_r, screw_u, screw_v, screw_block_s,
            ))
            pkg_regions.append(_rect_region(
                cg.BOTTOM, -strip_half_l, cav_half_s, strip_half_l, half_s,
                half_l, half_s, pcb_r, screw_u, screw_v, screw_block_s,
            ))

    if screw_keep_r > 0.0:
        pkg_regions.extend(_screw_block_regions(
            half_l, half_s, pcb_r, screw_u, screw_v, screw_keep_r, screw_block_s,
        ))

    smp_pads, smp_regions, comp_bboxes = _smp_launch_primitives(smp_origin)
    pkg_pads: List[cg.Pad] = list(smp_pads)
    pkg_regions.extend(smp_regions)

    if not no_chip:
        for b in bond_list:
            use_h = (trace / 2.0) if b.kind == bonds_mod.SIGNAL else pad_h
            pkg_pads.append(cg.Pad(cg.TOP, b.pcb_x, b.pcb_y, pad_w, use_h, 0.0))

    via_clear = float(params.get("via_gnd_clearance", 0.15))
    corridor = trace / 2.0 + gap + via_clear
    pkg_vias = _place_via_lattice(
        params, half_l, half_s, pcb_r, trace_half_l, smp_origin, void_r,
        pull_edge, pull_reach, cav_half_l, cav_half_s,
        screw_u, screw_v, screw_keep_r, corridor,
        pkg_tracks, pkg_pads, comp_bboxes,
    )

    boards: Dict[str, cg.BoardCopper] = {
        "package": cg.BoardCopper(
            name="package",
            tracks=pkg_tracks,
            vias=pkg_vias,
            pads=pkg_pads,
            regions=pkg_regions,
        )
    }

    if not no_chip:
        cop_l = chip_half_l - CHIP_COPPER_INSET
        cop_s = chip_half_s - CHIP_COPPER_INSET
        chip_tracks = [cg.Track(cg.TOP, -cop_l, 0.0, cop_l, 0.0, chip_trace)]
        chip_regions: List[cg.Region] = []
        if taper_stations:
            for sign in (-1.0, 1.0):
                pts: List[Point] = [(sign * cop_l, taper_stations[0][1] / 2.0)]
                for tx, tw, _tg in taper_stations:
                    pts.append((sign * tx, tw / 2.0))
                for tx, tw, _tg in reversed(taper_stations):
                    pts.append((sign * tx, -tw / 2.0))
                pts.append((sign * cop_l, -taper_stations[0][1] / 2.0))
                chip_regions.append(cg.Region(cg.TOP, tuple(pts)))
        chip_gnd_inner = chip_trace / 2.0 + chip_gap
        for side in (1.0, -1.0):
            chip_regions.append(_ground_plane(
                side, cop_l, cop_s, chip_gnd_inner,
                0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0,
                half_l, half_s, 0.0, 0.0, 0.0, 0.0,
                taper_stations=taper_stations,
            ))
        chip_pads = [
            cg.Pad(
                cg.TOP, b.chip_x, b.chip_y,
                chip_signal_w if b.kind == bonds_mod.SIGNAL else pad_w,
                (chip_pad_trace / 2.0) if b.kind == bonds_mod.SIGNAL else pad_h,
                0.0,
            )
            for b in bond_list
        ]
        boards["chip"] = cg.BoardCopper(
            name="chip",
            tracks=chip_tracks,
            vias=[],
            pads=chip_pads,
            regions=chip_regions,
        )

    return boards


def format_copper_file(boards: Dict[str, cg.BoardCopper]) -> str:
    """Serialize ``BoardCopper`` objects to the ``copper.txt`` plain-text format."""
    lines = ["# copper geometry, millimetres, relative to board centre"]
    for name, board in boards.items():
        lines.append(f"board={name}")
        for pad in board.pads:
            lines.append(
                f"pad|{pad.layer}|{_fmt_mm(pad.x)}|{_fmt_mm(pad.y)}|"
                f"{_fmt_mm(pad.xsize)}|{_fmt_mm(pad.ysize)}|{_fmt_mm(pad.rotation)}"
            )
        for via in board.vias:
            lines.append(
                f"via|{_fmt_mm(via.x)}|{_fmt_mm(via.y)}|"
                f"{_fmt_mm(via.diameter)}|{_fmt_mm(via.hole)}"
            )
        for trk in board.tracks:
            lines.append(
                f"track|{trk.layer}|{_fmt_mm(trk.x1)}|{_fmt_mm(trk.y1)}|"
                f"{_fmt_mm(trk.x2)}|{_fmt_mm(trk.y2)}|{_fmt_mm(trk.width)}"
            )
        for reg in board.regions:
            coords = ",".join(f"{_fmt_mm(x)},{_fmt_mm(y)}" for x, y in reg.points)
            lines.append(f"region|{reg.layer}|{coords}")
    return "\n".join(lines) + "\n"


def generate_copper_text(
    values: Dict[str, float],
    params: Dict[str, float],
    bond_list: Sequence[bonds_mod.Bond],
) -> str:
    """Build and serialize 2-port ``copper.txt`` content directly in Python."""
    return format_copper_file(build_copper_boards(values, params, bond_list))

"""General non-crossing planar CPW routing on the die (`chip.PcbDoc`).

Supports arbitrary non-crossing port-to-port connection sets (`chip_connections`)
on 2-, 6-, and 8-port dies (e.g. ``"1-2,3-4,5-6"`` or ``"1-2,6-8"``), using:

  * Strictly 0 / 90 / +-45 degree 50-ohm CPW traces starting straight from
    each port's die copper edge ``(chip_edge_x, chip_edge_y)`` through its
    bond pad ``(chip_pad_x, chip_pad_y)``.
  * Guaranteed ``>= trace_w + 2*gap + 0.15 mm`` centre-to-centre separation
    between distinct traces (at least 0.15 mm solid ground strip between CPW
    gaps), plus short ``~0.8 mm`` launch stubs for unconnected ports.
  * Exact hole-free, simple, non-self-intersecting CCW top ground copper
    polygons (exactly ``k + 1`` simply-connected faces for ``k`` non-crossing
    chords, with rectangular CPW notches for unconnected stubs), so
    ``ExportCopper.pas`` exports every ground island losslessly via
    ``GetMainContour``.
"""
from __future__ import annotations

import heapq
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from . import constraints, smp

DEFAULT_STUB_LENGTH = 0.8
MIN_STUB_LENGTH = 0.45
MIN_GROUND_STRIP = 0.15

_PAIR_RE = re.compile(r"^\s*(\d+)\s*-\s*(\d+)\s*$")

# 8 octilinear grid directions in CCW order: E, NE, N, NW, W, SW, S, SE.
_DIRS: Tuple[Tuple[int, int], ...] = (
    (1, 0),
    (1, 1),
    (0, 1),
    (-1, 1),
    (-1, 0),
    (-1, -1),
    (0, -1),
    (1, -1),
)
_SQRT2 = math.sqrt(2.0)


def parse_chip_connections(
    spec: Optional[str],
    port_count: int,
) -> List[Tuple[int, int]]:
    """Parse a ``chip_connections`` specification into sorted normalized pairs.

    * ``None`` or ``""`` -> ``[(1, 2)]`` when ``port_count == 2``, else ``[]``.
    * ``"none"`` (case-insensitive) -> ``[]``.
    * ``"1-2,3-4,5-6"`` -> ``[(1, 2), (3, 4), (5, 6)]``.

    Raises ``ValueError`` on invalid syntax, out-of-range port IDs, self-loops,
    or duplicate port assignments.
    """
    if port_count not in smp.SUPPORTED_PORT_COUNTS:
        raise ValueError(
            f"unsupported port_count={port_count}; supported values are {smp.SUPPORTED_PORT_COUNTS}"
        )
    if spec is None:
        return [(1, 2)] if port_count == 2 else []
    text = str(spec).strip()
    if not text:
        return [(1, 2)] if port_count == 2 else []
    if text.lower() == "none":
        return []

    pairs: List[Tuple[int, int]] = []
    used: Dict[int, Tuple[int, int]] = {}
    for raw_token in text.split(","):
        token = raw_token.strip()
        m = _PAIR_RE.match(token)
        if not m:
            raise ValueError(
                f"invalid chip_connections entry {raw_token!r}; expected pairs like '1-2,3-4' or 'none'"
            )
        a, b = int(m.group(1)), int(m.group(2))
        if a < 1 or a > port_count or b < 1 or b > port_count:
            raise ValueError(
                f"chip_connections pair '{a}-{b}' references a port outside 1..{port_count}"
            )
        if a == b:
            raise ValueError(f"chip_connections cannot connect port {a} to itself ('{a}-{b}')")
        pair = (min(a, b), max(a, b))
        for p in pair:
            if p in used:
                other = used[p]
                raise ValueError(
                    f"chip_connections uses port {p} more than once "
                    f"(in '{other[0]}-{other[1]}' and '{pair[0]}-{pair[1]}')"
                )
            used[p] = pair
        pairs.append(pair)

    return sorted(pairs)


def perimeter_port_order(ports: Sequence[Any]) -> List[int]:
    """Port IDs in strict counter-clockwise order around the die perimeter."""
    ordered = sorted(ports, key=lambda p: math.atan2(float(p.chip_edge_y), float(p.chip_edge_x)))
    return [int(p.port_id) for p in ordered]


def _chords_cross(pos: Dict[int, int], p1: Tuple[int, int], p2: Tuple[int, int]) -> bool:
    a1, b1 = sorted((pos[p1[0]], pos[p1[1]]))
    a2, b2 = sorted((pos[p2[0]], pos[p2[1]]))
    return (a1 < a2 < b1 < b2) or (a2 < a1 < b2 < b1)


def _check_planarity(
    connections: Sequence[Tuple[int, int]],
    ccw_order: Sequence[int],
) -> Optional[str]:
    pos = {pid: idx for idx, pid in enumerate(ccw_order)}
    for i in range(len(connections)):
        for j in range(i + 1, len(connections)):
            c1, c2 = connections[i], connections[j]
            if _chords_cross(pos, c1, c2):
                return (
                    f"chip_connections '{c1[0]}-{c1[1]}' and '{c2[0]}-{c2[1]}' cross "
                    f"on the die perimeter (CCW port order: {list(ccw_order)})"
                )
    return None


def validate_chip_connections(
    port_count: int,
    spec: Optional[str],
) -> Optional[str]:
    """Validate ``chip_connections`` syntax, port bounds, uniqueness, and planarity.

    Returns ``None`` when valid and non-crossing, or a clear human-readable error
    message describing what is wrong.
    """
    if port_count not in smp.SUPPORTED_PORT_COUNTS:
        return (
            f"unsupported port_count={port_count}; "
            f"supported values are {smp.SUPPORTED_PORT_COUNTS}"
        )
    try:
        pairs = parse_chip_connections(spec, port_count)
    except ValueError as exc:
        return str(exc)

    if len(pairs) <= 1:
        return None

    ports = smp.port_layout({"port_count": float(port_count)})
    return _check_planarity(pairs, perimeter_port_order(ports))


# --- geometry helpers -------------------------------------------------

def _dedup_points(
    points: Sequence[Tuple[float, float]],
    closed: bool = True,
    tol: float = 1e-6,
) -> List[Tuple[float, float]]:
    out: List[Tuple[float, float]] = []
    for pt in points:
        if not out or math.hypot(pt[0] - out[-1][0], pt[1] - out[-1][1]) > tol:
            out.append((float(pt[0]), float(pt[1])))
    if closed:
        while len(out) > 2 and math.hypot(out[0][0] - out[-1][0], out[0][1] - out[-1][1]) <= tol:
            out.pop()
    return out


def _simplify_collinear(
    points: Sequence[Tuple[float, float]],
    tol: float = 1e-7,
) -> List[Tuple[float, float]]:
    pts = _dedup_points(points, closed=False, tol=1e-7)
    if len(pts) <= 2:
        return pts
    out: List[Tuple[float, float]] = [pts[0]]
    for pt in pts[1:]:
        while len(out) >= 2:
            ax, ay = out[-2]
            bx, by = out[-1]
            cx, cy = pt
            v1x, v1y = bx - ax, by - ay
            v2x, v2y = cx - bx, cy - by
            l1 = math.hypot(v1x, v1y)
            l2 = math.hypot(v2x, v2y)
            if l1 < 1e-9 or l2 < 1e-9:
                out.pop()
                continue
            cross = abs(v1x * v2y - v1y * v2x) / (l1 * l2)
            dot = (v1x * v2x + v1y * v2y) / (l1 * l2)
            if cross < tol and dot > 0.0:
                out.pop()
            else:
                break
        out.append(pt)
    return out


def _signed_area(points: Sequence[Tuple[float, float]]) -> float:
    n = len(points)
    if n < 3:
        return 0.0
    area = 0.0
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * area


def _point_to_segment_dist(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float,
) -> float:
    dx, dy = x2 - x1, y2 - y1
    seg_sq = dx * dx + dy * dy
    if seg_sq < 1e-18:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _offset_polyline(
    waypoints: Sequence[Tuple[float, float]],
    offset: float,
    side_sign: float,
) -> List[Tuple[float, float]]:
    """Exact mitered parallel offset of a polyline.

    ``side_sign < 0`` offsets to the LEFT of the directed polyline (``(-dy, dx)``);
    ``side_sign > 0`` offsets to the RIGHT (``(dy, -dx)``).
    """
    pts = _simplify_collinear(waypoints)
    if len(pts) < 2:
        return list(pts)

    normals: List[Tuple[float, float]] = []
    for i in range(len(pts) - 1):
        dx = pts[i + 1][0] - pts[i][0]
        dy = pts[i + 1][1] - pts[i][1]
        seg_len = math.hypot(dx, dy)
        if side_sign > 0.0:
            normals.append((dy / seg_len, -dx / seg_len))
        else:
            normals.append((-dy / seg_len, dx / seg_len))

    out: List[Tuple[float, float]] = [
        (pts[0][0] + offset * normals[0][0], pts[0][1] + offset * normals[0][1])
    ]
    for i in range(1, len(pts) - 1):
        u0 = normals[i - 1]
        u1 = normals[i]
        denom = 1.0 + u0[0] * u1[0] + u0[1] * u1[1]
        if denom < 1e-6:
            out.append((pts[i][0] + offset * u0[0], pts[i][1] + offset * u0[1]))
            out.append((pts[i][0] + offset * u1[0], pts[i][1] + offset * u1[1]))
        else:
            mx = offset * (u0[0] + u1[0]) / denom
            my = offset * (u0[1] + u1[1]) / denom
            out.append((pts[i][0] + mx, pts[i][1] + my))
    out.append((pts[-1][0] + offset * normals[-1][0], pts[-1][1] + offset * normals[-1][1]))
    return _dedup_points(out, closed=False)


def _dir_index(dx: float, dy: float) -> int:
    sx = 0 if abs(dx) < 1e-9 else (1 if dx > 0 else -1)
    sy = 0 if abs(dy) < 1e-9 else (1 if dy > 0 else -1)
    return _DIRS.index((sx, sy))


def _perimeter_s(x: float, y: float, copper_l: float, copper_s: float) -> float:
    """CCW arc length along the die copper rectangle boundary from (-copper_l, -copper_s)."""
    tol = 1e-3
    if abs(y + copper_s) <= tol and -copper_l - tol <= x <= copper_l + tol:
        return max(0.0, min(2.0 * copper_l, x + copper_l))
    if abs(x - copper_l) <= tol and -copper_s - tol <= y <= copper_s + tol:
        return 2.0 * copper_l + max(0.0, min(2.0 * copper_s, y + copper_s))
    if abs(y - copper_s) <= tol and -copper_l - tol <= x <= copper_l + tol:
        return 2.0 * copper_l + 2.0 * copper_s + max(0.0, min(2.0 * copper_l, copper_l - x))
    if abs(x + copper_l) <= tol and -copper_s - tol <= y <= copper_s + tol:
        return 4.0 * copper_l + 2.0 * copper_s + max(0.0, min(2.0 * copper_s, copper_s - y))
    raise ValueError(f"point ({x:.6f}, {y:.6f}) does not lie on die copper boundary")


# --- octilinear planar A* router --------------------------------------

def _choose_grid_step(ports: Sequence[Any], copper_l: float, copper_s: float) -> float:
    """Choose a uniform square grid step ``h`` (~0.075 mm) aligned to paired port axes."""
    tang_vals = []
    for p in ports:
        t = abs(float(p.chip_edge_y)) if p.side in ("-x", "+x") else abs(float(p.chip_edge_x))
        if t > 1e-6:
            tang_vals.append(t)
    if tang_vals:
        t_ref = min(tang_vals)
        n_div = max(12, int(round(t_ref / 0.075)))
        return t_ref / n_div
    n_div = max(20, int(round(min(copper_l, copper_s) / 0.075)))
    return min(copper_l, copper_s) / n_div


def _port_entry_and_prefix(
    port: Any,
    entry_len: float,
    h: float,
) -> Tuple[Tuple[int, int], int, List[Tuple[float, float]]]:
    """Grid entry cell, entry direction index, and exact prefix from die copper edge."""
    ex, ey = float(port.chip_edge_x), float(port.chip_edge_y)
    ix, iy = float(port.inboard_dir[0]), float(port.inboard_dir[1])
    dir_idx = _dir_index(ix, iy)

    # First travel straight inward by at least entry_len, snapping along the normal axis.
    if abs(ix) > 0.5:
        nx_raw = ex + ix * entry_len
        gx = int(math.ceil(nx_raw / h)) if ix > 0 else int(math.floor(nx_raw / h))
        gy = int(round(ey / h))
        px_grid, py_grid = gx * h, gy * h
        err = py_grid - ey
        if abs(err) < 1e-7:
            return (gx, gy), dir_idx, [(ex, ey), (px_grid, ey)]
        # Exact 45-degree micro-jog onto the grid line if die is non-square.
        step = abs(err)
        x_jog = px_grid - ix * step
        return (gx, gy), dir_idx, [(ex, ey), (x_jog, ey), (px_grid, py_grid)]
    else:
        ny_raw = ey + iy * entry_len
        gy = int(math.ceil(ny_raw / h)) if iy > 0 else int(math.floor(ny_raw / h))
        gx = int(round(ex / h))
        px_grid, py_grid = gx * h, gy * h
        err = px_grid - ex
        if abs(err) < 1e-7:
            return (gx, gy), dir_idx, [(ex, ey), (ex, py_grid)]
        step = abs(err)
        y_jog = py_grid - iy * step
        return (gx, gy), dir_idx, [(ex, ey), (ex, y_jog), (px_grid, py_grid)]


def _segment_clear_of_obstacles(
    x1: float, y1: float, x2: float, y2: float,
    blocked_segments: Sequence[Tuple[float, float, float, float, float]],
    blocked_boxes: Sequence[Tuple[float, float, float, float]],
) -> bool:
    """Check whether a straight segment clears all blocked segments and boxes."""
    length = math.hypot(x2 - x1, y2 - y1)
    n_samples = max(2, int(math.ceil(length / 0.05)))
    for k in range(n_samples + 1):
        t = k / n_samples
        px = x1 + t * (x2 - x1)
        py = y1 + t * (y2 - y1)
        for bx0, by0, bx1, by1 in blocked_boxes:
            if bx0 < px < bx1 and by0 < py < by1:
                return False
        for sx1, sy1, sx2, sy2, min_d in blocked_segments:
            if _point_to_segment_dist(px, py, sx1, sy1, sx2, sy2) < min_d - 1e-6:
                return False
    return True


def _route_one_chord_astar(
    start_cell: Tuple[int, int],
    start_dir: int,
    goal_cell: Tuple[int, int],
    goal_arrival_dir: int,
    h: float,
    copper_l: float,
    copper_s: float,
    wall_margin: float,
    gnd_inner: float,
    blocked_segments: Sequence[Tuple[float, float, float, float, float]],
    blocked_boxes: Sequence[Tuple[float, float, float, float]],
) -> Optional[List[Tuple[float, float]]]:
    """Octilinear A* with +-45 deg turns only and minimum miter run length."""
    max_gx = int(math.floor((copper_l - wall_margin) / h + 1e-9))
    max_gy = int(math.floor((copper_s - wall_margin) / h + 1e-9))
    min_gx, min_gy = -max_gx, -max_gy

    # Ensure endpoints themselves are inside the bounding box.
    min_gx = min(min_gx, start_cell[0], goal_cell[0])
    max_gx = max(max_gx, start_cell[0], goal_cell[0])
    min_gy = min(min_gy, start_cell[1], goal_cell[1])
    max_gy = max(max_gy, start_cell[1], goal_cell[1])

    # Precompute obstacle grid + gentle repulsion cost near walls/obstacles.
    # A cell is valid if it clears wall_margin (or is an endpoint cell),
    # all blocked_boxes, and all blocked_segments.
    allowed: Dict[Tuple[int, int], float] = {}
    soft_band = 0.25
    for gx in range(min_gx, max_gx + 1):
        x = gx * h
        for gy in range(min_gy, max_gy + 1):
            y = gy * h
            is_end = (gx, gy) == start_cell or (gx, gy) == goal_cell
            if not is_end:
                if abs(x) > copper_l - wall_margin + 1e-7 or abs(y) > copper_s - wall_margin + 1e-7:
                    continue
                hit = False
                for bx0, by0, bx1, by1 in blocked_boxes:
                    if bx0 < x < bx1 and by0 < y < by1:
                        hit = True
                        break
                if hit:
                    continue
                min_slack = min(copper_l - wall_margin - abs(x), copper_s - wall_margin - abs(y))
                for sx1, sy1, sx2, sy2, min_d in blocked_segments:
                    d = _point_to_segment_dist(x, y, sx1, sy1, sx2, sy2)
                    if d < min_d - 1e-6:
                        hit = True
                        break
                    slack = d - min_d
                    if slack < min_slack:
                        min_slack = slack
                if hit:
                    continue
                penalty = 0.08 * h * max(0.0, (soft_band - min_slack) / soft_band)
                allowed[(gx, gy)] = penalty
            else:
                allowed[(gx, gy)] = 0.0

    if start_cell not in allowed or goal_cell not in allowed:
        return None

    # Minimum steps along a segment after a turn before allowing another turn
    # in the same direction (prevents inside-miter self-intersection on 90-deg
    # mitered bends). Two 45-deg bends in the same direction need segment length
    # >= 2 * gnd_inner * tan(22.5 deg) ~= 0.8284 * gnd_inner; using 1.15 * gnd_inner
    # gives crisp microwave miters and guarantees non-self-intersecting offsets.
    min_same_ortho = max(3, int(math.ceil(1.15 * gnd_inner / h)))
    min_same_diag = max(2, int(math.ceil(1.15 * gnd_inner / (h * _SQRT2))))
    min_opp = 2
    cap_run = max(min_same_ortho, min_same_diag, min_opp)

    bend_cost = 0.65 * h

    def octile(cx: int, cy: int) -> float:
        dx = abs(cx - goal_cell[0])
        dy = abs(cy - goal_cell[1])
        return h * (max(dx, dy) + (_SQRT2 - 1.0) * min(dx, dy))

    # State: (gx, gy, dir_idx, last_turn, run_steps)
    # last_turn in (-1, 0, +1): direction of the previous 45-deg turn.
    start_state = (start_cell[0], start_cell[1], start_dir, 0, cap_run)
    g_score: Dict[Tuple[int, int, int, int, int], float] = {start_state: 0.0}
    parent: Dict[Tuple[int, int, int, int, int], Optional[Tuple[int, int, int, int, int]]] = {
        start_state: None
    }
    heap: List[Tuple[float, float, Tuple[int, int, int, int, int]]] = [
        (octile(start_cell[0], start_cell[1]), 0.0, start_state)
    ]

    goal_state: Optional[Tuple[int, int, int, int, int]] = None
    while heap:
        _f, g_cur, state = heapq.heappop(heap)
        if g_cur > g_score.get(state, float("inf")) + 1e-12:
            continue
        gx, gy, d_idx, last_turn, run = state
        if (gx, gy) == goal_cell and d_idx == goal_arrival_dir:
            goal_state = state
            break

        is_diag = (d_idx % 2) == 1
        need_same = min_same_diag if is_diag else min_same_ortho

        for turn in (0, -1, 1):
            if turn != 0:
                if last_turn == turn and run < need_same:
                    continue
                if last_turn == -turn and run < min_opp:
                    continue
            nd = (d_idx + turn) % 8
            ddx, ddy = _DIRS[nd]
            ngx, ngy = gx + ddx, gy + ddy
            cell_pen = allowed.get((ngx, ngy))
            if cell_pen is None:
                continue
            # Also block diagonal corner-cutting across two blocked orthogonal cells.
            if (nd % 2) == 1:
                if (gx + ddx, gy) not in allowed or (gx, gy + ddy) not in allowed:
                    continue
            step_cost = (h * _SQRT2 if (nd % 2) == 1 else h) + cell_pen
            if turn != 0:
                step_cost += bend_cost
                new_turn = turn
                new_run = 1
            else:
                new_turn = last_turn
                new_run = min(cap_run, run + 1)

            nxt = (ngx, ngy, nd, new_turn, new_run)
            ng = g_cur + step_cost
            if ng + 1e-12 < g_score.get(nxt, float("inf")):
                g_score[nxt] = ng
                parent[nxt] = state
                heapq.heappush(heap, (ng + octile(ngx, ngy), ng, nxt))

    if goal_state is None:
        return None

    cells: List[Tuple[float, float]] = []
    cur: Optional[Tuple[int, int, int, int, int]] = goal_state
    while cur is not None:
        cells.append((cur[0] * h, cur[1] * h))
        cur = parent[cur]
    cells.reverse()
    return _simplify_collinear(cells)


def _chord_span(
    ccw_pos: Dict[int, int],
    n_ports: int,
    pair: Tuple[int, int],
) -> int:
    """Shorter perimeter hop count between two ports (innermost chords have smallest span)."""
    i, j = ccw_pos[pair[0]], ccw_pos[pair[1]]
    d = (j - i) % n_ports
    return min(d, n_ports - d)


def _stub_box(
    port: Any,
    stub_len: float,
    pad_t: float,
    pad_n: float,
) -> Tuple[float, float, float, float]:
    """Axis-aligned keep-out box around a port's launch stub."""
    ex, ey = float(port.chip_edge_x), float(port.chip_edge_y)
    ix, iy = float(port.inboard_dir[0]), float(port.inboard_dir[1])
    tip_x = ex + ix * (stub_len + pad_n)
    tip_y = ey + iy * (stub_len + pad_n)
    if abs(ix) > 0.5:
        return (min(ex, tip_x), ey - pad_t, max(ex, tip_x), ey + pad_t)
    return (ex - pad_t, min(ey, tip_y), ex + pad_t, max(ey, tip_y))


def _route_all_chords(
    ports: Sequence[Any],
    connections: Sequence[Tuple[int, int]],
    copper_l: float,
    copper_s: float,
    gnd_inner: float,
    min_pitch: float,
    stub_lengths: Dict[int, float],
    wall_margin: float,
    entry_len: float,
) -> Optional[Dict[Tuple[int, int], List[Tuple[float, float]]]]:
    """Route all chords innermost-first; returns {pair: polyline} or None if blocked."""
    port_by_id = {int(p.port_id): p for p in ports}
    ccw_order = perimeter_port_order(ports)
    ccw_pos = {pid: i for i, pid in enumerate(ccw_order)}
    n_ports = len(ports)

    ordered_pairs = sorted(
        connections,
        key=lambda pr: (_chord_span(ccw_pos, n_ports, pr), pr[0], pr[1]),
    )
    h = _choose_grid_step(ports, copper_l, copper_s)

    routed_polylines: Dict[Tuple[int, int], List[Tuple[float, float]]] = {}
    routed_segments: List[Tuple[float, float, float, float, float]] = []

    connected_ids = {pid for pair in connections for pid in pair}

    for pair in ordered_pairs:
        p_u = port_by_id[pair[0]]
        p_v = port_by_id[pair[1]]

        # Build keep-out boxes for all OTHER ports (unconnected stubs & not-yet-routed entries).
        boxes: List[Tuple[float, float, float, float]] = []
        for other in ports:
            oid = int(other.port_id)
            if oid in pair:
                continue
            if oid in connected_ids:
                # Reserve entry launch corridor for other routed ports.
                boxes.append(_stub_box(other, entry_len, min_pitch, min_pitch - 0.05))
            else:
                # Reserve unconnected stub + its ground notch + ground strip + trace gap.
                sl = stub_lengths[oid]
                boxes.append(_stub_box(other, sl, min_pitch, min_pitch))

        # Fast path: opposite-side directly aligned straight chord (0 bends!).
        opposite = (
            (p_u.side == "-x" and p_v.side == "+x")
            or (p_u.side == "+x" and p_v.side == "-x")
            or (p_u.side == "-y" and p_v.side == "+y")
            or (p_u.side == "+y" and p_v.side == "-y")
        )
        aligned = (
            (p_u.side in ("-x", "+x") and abs(float(p_u.chip_edge_y) - float(p_v.chip_edge_y)) < 1e-7)
            or (p_u.side in ("-y", "+y") and abs(float(p_u.chip_edge_x) - float(p_v.chip_edge_x)) < 1e-7)
        )
        if opposite and aligned:
            ux, uy = float(p_u.chip_edge_x), float(p_u.chip_edge_y)
            vx, vy = float(p_v.chip_edge_x), float(p_v.chip_edge_y)
            if _segment_clear_of_obstacles(ux, uy, vx, vy, routed_segments, boxes):
                poly = [(ux, uy), (vx, vy)]
                routed_polylines[pair] = poly
                routed_segments.append((ux, uy, vx, vy, min_pitch))
                continue

        start_cell, start_dir, prefix_u = _port_entry_and_prefix(p_u, entry_len, h)
        goal_cell, v_in_dir, prefix_v = _port_entry_and_prefix(p_v, entry_len, h)
        # Arriving at goal_cell heading OUTWARD toward port v's edge is opposite of v's inboard dir.
        goal_arrival_dir = (v_in_dir + 4) % 8

        mid = _route_one_chord_astar(
            start_cell, start_dir, goal_cell, goal_arrival_dir,
            h, copper_l, copper_s, wall_margin, gnd_inner,
            routed_segments, boxes,
        )
        if mid is None:
            return None

        full = _simplify_collinear(prefix_u + mid + list(reversed(prefix_v)))
        routed_polylines[pair] = full
        for i in range(len(full) - 1):
            routed_segments.append((full[i][0], full[i][1], full[i + 1][0], full[i + 1][1], min_pitch))

    return routed_polylines


# --- planar half-edge ground polygon decomposition --------------------

def _stub_notch_points(
    port: Any,
    stub_len: float,
    gnd_inner: float,
    copper_l: float,
    copper_s: float,
) -> Tuple[float, List[Tuple[float, float]]]:
    """CCW perimeter coordinate and 4-point rectangular CPW notch for an unconnected stub."""
    notch = stub_len + gnd_inner
    if port.side == "-y":
        tx = float(port.chip_edge_x)
        pts = [
            (tx - gnd_inner, -copper_s),
            (tx - gnd_inner, -copper_s + notch),
            (tx + gnd_inner, -copper_s + notch),
            (tx + gnd_inner, -copper_s),
        ]
        return _perimeter_s(tx, -copper_s, copper_l, copper_s), pts
    if port.side == "+x":
        ty = float(port.chip_edge_y)
        pts = [
            (copper_l, ty - gnd_inner),
            (copper_l - notch, ty - gnd_inner),
            (copper_l - notch, ty + gnd_inner),
            (copper_l, ty + gnd_inner),
        ]
        return _perimeter_s(copper_l, ty, copper_l, copper_s), pts
    if port.side == "+y":
        tx = float(port.chip_edge_x)
        pts = [
            (tx + gnd_inner, copper_s),
            (tx + gnd_inner, copper_s - notch),
            (tx - gnd_inner, copper_s - notch),
            (tx - gnd_inner, copper_s),
        ]
        return _perimeter_s(tx, copper_s, copper_l, copper_s), pts
    # "-x"
    ty = float(port.chip_edge_y)
    pts = [
        (-copper_l, ty + gnd_inner),
        (-copper_l + notch, ty + gnd_inner),
        (-copper_l + notch, ty - gnd_inner),
        (-copper_l, ty - gnd_inner),
    ]
    return _perimeter_s(-copper_l, ty, copper_l, copper_s), pts


def _decompose_ground_faces(
    routed_polylines: Sequence[List[Tuple[float, float]]],
    unconnected_ports: Sequence[Any],
    stub_lengths: Dict[int, float],
    copper_l: float,
    copper_s: float,
    gnd_inner: float,
) -> List[List[Tuple[float, float]]]:
    """Partition the die copper rectangle into ``k + 1`` hole-free CCW faces."""
    perim = 4.0 * copper_l + 4.0 * copper_s

    # Perimeter features encountered while walking CCW: 4 rectangle corners + stub notches.
    corners: List[Tuple[float, List[Tuple[float, float]]]] = [
        (0.0, [(-copper_l, -copper_s)]),
        (2.0 * copper_l, [(copper_l, -copper_s)]),
        (2.0 * copper_l + 2.0 * copper_s, [(copper_l, copper_s)]),
        (4.0 * copper_l + 2.0 * copper_s, [(-copper_l, copper_s)]),
    ]
    features: List[Tuple[float, List[Tuple[float, float]]]] = list(corners)
    for p in unconnected_ports:
        s_stub, notch_pts = _stub_notch_points(
            p, stub_lengths[int(p.port_id)], gnd_inner, copper_l, copper_s,
        )
        features.append((s_stub, notch_pts))

    # Zero routed chords -> 1 single notched rectangle.
    if not routed_polylines:
        features.sort(key=lambda item: item[0])
        poly: List[Tuple[float, float]] = []
        for _s, pts in features:
            poly.extend(pts)
        poly = _dedup_points(poly, closed=True)
        if _signed_area(poly) < 0.0:
            poly.reverse()
        return [poly]

    # Build the 2k directed interior half-edges, each with its face on the LEFT.
    # For chord A -> B:
    #   * left_offset(A -> B): enters interior at A_left, exits to boundary at B_left.
    #   * reversed(right_offset(A -> B)): enters at B_right, exits at A_right.
    half_edges: List[Dict[str, Any]] = []
    for chord in routed_polylines:
        left_pts = _offset_polyline(chord, gnd_inner, side_sign=-1.0)
        right_pts = list(reversed(_offset_polyline(chord, gnd_inner, side_sign=+1.0)))
        for pts in (left_pts, right_pts):
            s_in = _perimeter_s(pts[0][0], pts[0][1], copper_l, copper_s)
            s_out = _perimeter_s(pts[-1][0], pts[-1][1], copper_l, copper_s)
            half_edges.append({"pts": pts, "s_in": s_in, "s_out": s_out})

    def ccw_dist(s_from: float, s_to: float) -> float:
        d = (s_to - s_from) % perim
        return d if d > 1e-7 else perim

    # For each half-edge, its CCW perimeter walk from s_out hits the very next
    # half-edge entry s_in with minimum positive CCW distance.
    next_edge: List[int] = []
    for i, he in enumerate(half_edges):
        best_j = min(
            range(len(half_edges)),
            key=lambda j: ccw_dist(he["s_out"], half_edges[j]["s_in"]),
        )
        next_edge.append(best_j)

    def walk_perimeter(s_from: float, s_to: float) -> List[Tuple[float, float]]:
        span = ccw_dist(s_from, s_to)
        hits: List[Tuple[float, List[Tuple[float, float]]]] = []
        for s_feat, pts in features:
            d = (s_feat - s_from) % perim
            if 1e-6 < d < span - 1e-6:
                hits.append((d, pts))
        hits.sort(key=lambda item: item[0])
        out: List[Tuple[float, float]] = []
        for _d, pts in hits:
            out.extend(pts)
        return out

    visited = [False] * len(half_edges)
    faces: List[List[Tuple[float, float]]] = []
    for start in range(len(half_edges)):
        if visited[start]:
            continue
        poly_pts: List[Tuple[float, float]] = []
        cur = start
        while not visited[cur]:
            visited[cur] = True
            he = half_edges[cur]
            poly_pts.extend(he["pts"])
            nxt = next_edge[cur]
            poly_pts.extend(walk_perimeter(he["s_out"], half_edges[nxt]["s_in"]))
            cur = nxt
        poly_pts = _dedup_points(poly_pts, closed=True)
        if _signed_area(poly_pts) < 0.0:
            poly_pts.reverse()
        if len(poly_pts) >= 3 and _signed_area(poly_pts) > 1e-6:
            faces.append(poly_pts)

    return faces


# --- main entry point -------------------------------------------------

def route_chip_copper(
    ports: Sequence[Any],
    chip_half_l: float,
    chip_half_s: float,
    trace_w: float,
    gap: float,
    connections: Optional[Union[str, Sequence[Tuple[int, int]]]] = None,
) -> Tuple[List[Tuple[float, float, float, float, float]], List[List[Tuple[float, float]]]]:
    """Route planar 50-ohm CPW traces and hole-free ground polygons on the die.

    Parameters
    ----------
    ports:
        Sequence of ``smp.PortSpec`` objects (length 2, 6, or 8).
    chip_half_l, chip_half_s:
        Physical die half-dimensions (mm). Copper is inset by
        ``constraints.CHIP_COPPER_INSET`` (0.15 mm) on all 4 sides.
    trace_w, gap:
        Die CPW signal trace width and gap (mm).
    connections:
        Either a ``chip_connections`` string (e.g. ``"1-2,3-4,5-6"``, ``"none"``,
        ``""``, ``None``) or an already-parsed sequence of ``(a, b)`` port pairs.

    Returns
    -------
    (traces, regions)
        * ``traces``: list of ``(x1, y1, x2, y2, width)`` top-layer track segments
          (strictly 0 / 90 / +-45 deg) covering all routed pairs and unconnected
          launch stubs.
        * ``regions``: list of hole-free, simple, CCW top-layer ground polygons
          (each a list of ``(x, y)`` mm vertices).
    """
    port_count = len(ports)
    if connections is None or isinstance(connections, str):
        pairs = parse_chip_connections(connections, port_count)
    else:
        pairs = []
        used = set()
        for a, b in connections:
            if a < 1 or a > port_count or b < 1 or b > port_count or a == b:
                raise ValueError(f"invalid chip connection ({a}, {b}) for {port_count} ports")
            if a in used or b in used:
                raise ValueError(f"duplicate port in chip_connections: ({a}, {b})")
            used.add(a)
            used.add(b)
            pairs.append((min(a, b), max(a, b)))
        pairs.sort()

    err = _check_planarity(pairs, perimeter_port_order(ports))
    if err:
        raise ValueError(err)

    copper_l = float(chip_half_l) - constraints.CHIP_COPPER_INSET
    copper_s = float(chip_half_s) - constraints.CHIP_COPPER_INSET
    gnd_inner = float(trace_w) / 2.0 + float(gap)
    min_pitch = float(trace_w) + 2.0 * float(gap) + MIN_GROUND_STRIP

    connected_ids = {pid for pair in pairs for pid in pair}
    unconnected_ports = [p for p in ports if int(p.port_id) not in connected_ids]

    # Default unconnected stub length (capped so perpendicular notches clear
    # corners and leave at least MIN_GROUND_STRIP to any straight orthogonal
    # trace aligned with perpendicular ports).
    max_t_x = max((abs(float(p.chip_edge_y)) for p in ports if p.side in ("-x", "+x")), default=0.0)
    max_t_y = max((abs(float(p.chip_edge_x)) for p in ports if p.side in ("-y", "+y")), default=0.0)
    safe_stub_x = copper_l - (max_t_y + min_pitch) if max_t_y > 0 else copper_l * 0.4
    safe_stub_y = copper_s - (max_t_x + min_pitch) if max_t_x > 0 else copper_s * 0.4
    base_stub = max(
        0.35,
        min(DEFAULT_STUB_LENGTH, 0.35 * min(copper_l, copper_s), safe_stub_x, safe_stub_y),
    )

    routed: Optional[Dict[Tuple[int, int], List[Tuple[float, float]]]] = None
    chosen_stubs: Dict[int, float] = {int(p.port_id): base_stub for p in unconnected_ports}

    if not pairs:
        routed = {}
    else:
        # Try clean generous margins first; if a deeply nested layout needs tighter
        # room near walls or enclosed stubs, relax gracefully while always keeping
        # >= min_pitch between distinct traces and >= bond_pad_length on stubs.
        attempts = [
            (base_stub, gnd_inner + MIN_GROUND_STRIP, 0.42),
            (min(base_stub, 0.60), gnd_inner + MIN_GROUND_STRIP, 0.38),
            (min(base_stub, MIN_STUB_LENGTH), gnd_inner + MIN_GROUND_STRIP, 0.35),
            (min(base_stub, MIN_STUB_LENGTH), gnd_inner + 0.08, 0.32),
        ]
        for stub_l, wall_m, entry_l in attempts:
            stub_map = {int(p.port_id): stub_l for p in unconnected_ports}
            candidate = _route_all_chords(
                ports, pairs, copper_l, copper_s, gnd_inner, min_pitch,
                stub_map, wall_m, entry_l,
            )
            if candidate is not None:
                routed = candidate
                chosen_stubs = stub_map
                break

    if routed is None:
        raise ValueError(
            f"unable to route chip_connections={pairs} on {2*chip_half_l:g} x {2*chip_half_s:g} mm "
            f"die with trace={trace_w:g} mm, gap={gap:g} mm (minimum pitch {min_pitch:.3f} mm)"
        )

    traces: List[Tuple[float, float, float, float, float]] = []
    ordered_polylines: List[List[Tuple[float, float]]] = []
    for pair in pairs:
        poly = routed[pair]
        ordered_polylines.append(poly)
        for i in range(len(poly) - 1):
            x1, y1 = poly[i]
            x2, y2 = poly[i + 1]
            if math.hypot(x2 - x1, y2 - y1) > 1e-9:
                traces.append((x1, y1, x2, y2, float(trace_w)))

    for p in unconnected_ports:
        sl = chosen_stubs[int(p.port_id)]
        ix, iy = float(p.inboard_dir[0]), float(p.inboard_dir[1])
        x1, y1 = float(p.chip_edge_x), float(p.chip_edge_y)
        x2, y2 = x1 + sl * ix, y1 + sl * iy
        traces.append((x1, y1, x2, y2, float(trace_w)))

    regions = _decompose_ground_faces(
        ordered_polylines, unconnected_ports, chosen_stubs,
        copper_l, copper_s, gnd_inner,
    )
    return traces, regions

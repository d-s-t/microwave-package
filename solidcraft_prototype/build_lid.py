"""SolidCraft prototype for the channeled multi-port microwave package lid.

Builds 40x40 6-port and 8-port channeled lids matching `base_parts/lid_inside.SLDPRT`
using parameters read from `base_parts/default.txt`, exports `.STEP` and `.sc` via
`solidcraft-cli`, times each build, checks volume & bounding box against the
verified SolidWorks ground truth, and optionally exports a 2D drawing PDF/SVG.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
from microwave_package.design import equations as eq  # noqa: E402

SMP_LENGTH = 6.2          # mm: smp.INNER_V - smp.OUTER_V
LAUNCH_CLEARANCE = 0.2    # mm: default launch_clearance
LAUNCH_STEP_LEN = 1.0     # mm: deeper launch step inboard of SMP window inner wall
LAUNCH_STEP_DEPTH = 0.4   # mm: matches Relief_End_*
DEFAULT_PORT_PITCH = 8.0  # mm
HEAD_HEIGHT = 1.14
SCREW_DIAMETER = 2.0
COUNTERSINK_DIAMETER = SCREW_DIAMETER + 2.0 * HEAD_HEIGHT  # 4.28 mm

SW_GROUND_TRUTH_MM3 = {
    6: 2046.1343,
    8: 1949.4151,
}


def load_params(port_count: int, pcb_length: float = 40.0, pcb_side: float = 40.0) -> dict[str, float]:
    text = (REPO_ROOT / "base_parts" / "default.txt").read_text(encoding="utf-8")
    v = eq.get_numeric_parameters(text)
    v["port_count"] = float(port_count)
    v["pcb_length"] = float(pcb_length)
    v["pcb_side"] = float(pcb_side)
    v["no_chip"] = 0.0
    v.setdefault("port_pitch", DEFAULT_PORT_PITCH)
    v.setdefault("smp_window_extra", 0.25)
    v.setdefault("smp_window_radius", 1.0)
    v.setdefault("chip_pocket_radius", 1.0)
    v.setdefault("cavity_corner_radius", 1.0)
    v.setdefault("launch_clearance", LAUNCH_CLEARANCE)
    v.setdefault("screw_inset", 3.5)
    v.setdefault("screw_clearance_diameter", 2.3)
    return v


def channel_polygon_quadrant(v: dict[str, float], axis: str) -> list[tuple[float, float]]:
    if axis == "y":
        half_n = v["pcb_side"] / 2.0
        chip_half_n = v["chip_side"] / 2.0
        chip_tang = v["chip_length"]
    elif axis == "x":
        half_n = v["pcb_length"] / 2.0
        chip_half_n = v["chip_length"] / 2.0
        chip_tang = v["chip_side"]
    else:
        raise ValueError(axis)

    pitch = v["port_pitch"]
    t_launch = pitch / 2.0
    t_chip = chip_tang / 4.0
    hw = v["route_width"] / 2.0
    extra = v["smp_window_extra"]
    lc = v["launch_clearance"]

    cp = chip_half_n + v["bonding_clearence"]
    xi = half_n - v["port_space"] - v["port_length"] - extra
    n_hi = half_n - v["port_space"] - SMP_LENGTH - lc
    avail = n_hi - cp
    dt = t_launch - t_chip
    dn = min(dt, avail - 2.0 * hw)
    n_mid = 0.5 * (n_hi + cp)
    n_b1 = n_mid + 0.5 * dn
    n_b2 = n_mid - 0.5 * dn
    miter = hw * (math.hypot(dt, dn) - dn) / dt if abs(dt) > 1e-9 else 0.0
    return [
        (t_launch + hw, xi),
        (t_launch + hw, n_b1 - miter),
        (t_chip + hw, n_b2 - miter),
        (t_chip + hw, cp),
        (t_chip - hw, cp),
        (t_chip - hw, n_b2 + miter),
        (t_launch - hw, n_b1 + miter),
        (t_launch - hw, xi),
    ]


def rounded_rect_pts(cx: float, cy: float, w: float, h: float, r: float, cmds: list[dict], name: str, z_offset: str | float, distance: str | float, operation: str = "cut") -> None:
    """Create a sketch with a centered rounded rectangle (sketch rectangle + 4 fillets) and extrude."""
    cmds.append({"command": "sketch.create", "params": {"plane": "XZ", "offset": z_offset, "name": f"{name}_sk"}})
    # Draw rounded rectangle directly using polyline + arc corners so it never depends on fillet edge picks
    hw, hh = w / 2.0, h / 2.0
    # Use sketch.rectangle.center + sketch.fillet or explicit closed polyline of lines + 3-pt arcs?
    # Simplest rock-solid path: sharp rectangle extrude + solid.fillet on the 4 vertical edges!
    cmds.append({
        "command": "sketch.rectangle.center",
        "params": {"center": [cx, cy], "corner": [cx + hw, cy + hh]},
    })
    cmds.append({"command": "sketch.finish", "params": {}})
    cmds.append({
        "command": "solid.extrude",
        "params": {"distance": distance, "operation": operation, "name": name},
    })


def add_rounded_rect_sketch(cmds: list[dict], name: str, cx: float, cy: float, w: float, h: float, r: float, z_offset: float, distance: float, operation: str = "cut", direction: str = "positive") -> None:
    """Extrude a rounded rectangle on the XZ plane (Y-up: normal = +Y) built from 4 lines + 4 arcs."""
    hw, hh = w / 2.0, h / 2.0
    r = max(0.0, min(r, hw - 1e-4, hh - 1e-4))
    cmds.append({"command": "sketch.create", "params": {"plane": "XZ", "offset": z_offset, "name": f"{name}_sk"}})
    if r <= 0.0:
        cmds.append({
            "command": "sketch.rectangle.center",
            "params": {"center": [cx, cy], "corner": [cx + hw, cy + hh]},
        })
    else:
        k = r * (1.0 - math.sqrt(0.5))
        # 4 straight segments
        segs = [
            [[cx - hw + r, cy - hh], [cx + hw - r, cy - hh]],
            [[cx + hw, cy - hh + r], [cx + hw, cy + hh - r]],
            [[cx + hw - r, cy + hh], [cx - hw + r, cy + hh]],
            [[cx - hw, cy + hh - r], [cx - hw, cy - hh + r]],
        ]
        for pts in segs:
            cmds.append({"command": "sketch.line", "params": {"points": pts}})
        # 4 quarter arcs (start, mid, end)
        arcs = [
            [[cx + hw - r, cy - hh], [cx + hw - k, cy - hh + k], [cx + hw, cy - hh + r]],
            [[cx + hw, cy + hh - r], [cx + hw - k, cy + hh - k], [cx + hw - r, cy + hh]],
            [[cx - hw + r, cy + hh], [cx - hw + k, cy + hh - k], [cx - hw, cy + hh - r]],
            [[cx - hw, cy - hh + r], [cx - hw + k, cy - hh + k], [cx - hw + r, cy - hh]],
        ]
        for p0, pm, p1 in arcs:
            cmds.append({"command": "sketch.arc.three_point", "params": {"start": p0, "through": pm, "end": p1}})
    cmds.append({"command": "sketch.finish", "params": {}})
    cmds.append({
        "command": "solid.extrude",
        "params": {"distance": distance, "operation": operation, "direction": direction, "name": name},
    })


def build_commands(v: dict[str, float], port_count: int) -> list[dict]:
    pcb_l = v["pcb_length"]
    pcb_s = v["pcb_side"]
    lid_w = v["lid_width"]
    extra = v["smp_window_extra"]
    win_l = v["port_length"] + 2.0 * extra
    win_w = v["port_width"] + 2.0 * extra
    win_r = v["smp_window_radius"]
    cav_r = v["cavity_corner_radius"]
    cp_r = v["chip_pocket_radius"]
    cp_x = v["chip_length"] / 2.0 + v["bonding_clearence"]
    cp_y = v["chip_side"] / 2.0 + v["bonding_clearence"]
    rw = v["route_width"]
    d_ch = v["route_clearence"]
    bond_h = v["bond_height"]
    pitch = v["port_pitch"]
    port_space = v["port_space"]
    screw_inset = v["screw_inset"]
    screw_d = v["screw_clearance_diameter"]
    cs_d = COUNTERSINK_DIAMETER

    cmds: list[dict] = [
        {"command": "parameters.add", "params": {"name": "pcb_length", "expression": f"{pcb_l} mm"}},
        {"command": "parameters.add", "params": {"name": "pcb_side", "expression": f"{pcb_s} mm"}},
        {"command": "parameters.add", "params": {"name": "lid_width", "expression": f"{lid_w} mm"}},
        {"command": "parameters.add", "params": {"name": "route_width", "expression": f"{rw} mm"}},
        {"command": "parameters.add", "params": {"name": "route_clearence", "expression": f"{d_ch} mm"}},
    ]

    # 1. Outer lid body with rounded corners (Z = 0..lid_width)
    add_rounded_rect_sketch(cmds, "LidBody", 0.0, 0.0, pcb_l, pcb_s, cav_r, 0.0, lid_w, operation="new")

    # 2. Central blind chip pocket (2 * bond_height deep from bottom Z = 0)
    add_rounded_rect_sketch(cmds, "ChipPocket", 0.0, 0.0, 2.0 * cp_x, 2.0 * cp_y, cp_r, 0.0, 2.0 * bond_h, operation="cut")

    # 3. Four corner M2 countersunk screw holes (through + 90 deg countersink from top Y = lid_width)
    sx_pos = pcb_l / 2.0 - screw_inset
    sz_pos = pcb_s / 2.0 - screw_inset
    for i, (sx, sz) in enumerate(((sx_pos, sz_pos), (-sx_pos, sz_pos), (sx_pos, -sz_pos), (-sx_pos, -sz_pos)), 1):
        cmds.append({
            "command": "solid.hole",
            "params": {
                "position": [sx, lid_w, sz],
                "diameter": screw_d,
                "type": "countersink",
                "cs_diameter": cs_d,
                "cs_angle": 90,
                "name": f"ScrewHole_{i}",
            },
        })

    # 4. SMP windows (through-cuts)
    x_win_c = pcb_l / 2.0 - port_space - v["port_length"] / 2.0
    y_win_c = pcb_s / 2.0 - port_space - v["port_length"] / 2.0
    smp_windows: list[tuple[str, float, float, float, float]] = []
    # +/-X paired ports (4 ports for 8p; 2 centered ports for 6p)
    if port_count == 8:
        for sx in (1, -1):
            for sy in (1, -1):
                smp_windows.append((f"SMP_X_{sx}_{sy}", sx * x_win_c, sy * (pitch / 2.0), win_l, win_w))
    else:
        for sx in (1, -1):
            smp_windows.append((f"SMP_X_{sx}", sx * x_win_c, 0.0, win_l, win_w))
    # +/-Y paired ports (4 ports for both 6p and 8p)
    for sy in (1, -1):
        for sx in (1, -1):
            smp_windows.append((f"SMP_Y_{sx}_{sy}", sx * (pitch / 2.0), sy * y_win_c, win_w, win_l))

    for wname, cx, cy, wl, ww in smp_windows:
        add_rounded_rect_sketch(cmds, wname, cx, cy, wl, ww, win_r, 0.0, lid_w + 0.1, operation="cut")

    # 5. Relief channels (cut from Y = 0 upward by route_clearence on XZ plane)
    xi_x = pcb_l / 2.0 - port_space - v["port_length"] - extra
    xi_y = pcb_s / 2.0 - port_space - v["port_length"] - extra
    if port_count == 6:
        # Straight X channels for centered +/-X ports
        for sx in (1, -1):
            x_in = sx * cp_x
            x_out = sx * xi_x
            pts = [[x_in, -rw / 2.0], [x_out, -rw / 2.0], [x_out, rw / 2.0], [x_in, rw / 2.0]]
            cmds.append({"command": "sketch.create", "params": {"plane": "XZ", "offset": 0.0, "name": f"ChX_{sx}_sk"}})
            cmds.append({"command": "sketch.line", "params": {"points": pts, "closed": True}})
            cmds.append({"command": "sketch.finish", "params": {}})
            cmds.append({"command": "solid.extrude", "params": {"distance": d_ch, "operation": "cut", "name": f"ChX_{sx}"}})
            # Deeper launch step (1.0 mm inboard of SMP window inner wall, depth 0.4 mm)
            x_s1 = sx * (xi_x - LAUNCH_STEP_LEN)
            spts = [[x_s1, -rw / 2.0], [x_out, -rw / 2.0], [x_out, rw / 2.0], [x_s1, rw / 2.0]]
            cmds.append({"command": "sketch.create", "params": {"plane": "XZ", "offset": 0.0, "name": f"StepX_{sx}_sk"}})
            cmds.append({"command": "sketch.line", "params": {"points": spts, "closed": True}})
            cmds.append({"command": "sketch.finish", "params": {}})
            cmds.append({"command": "solid.extrude", "params": {"distance": LAUNCH_STEP_DEPTH, "operation": "cut", "name": f"StepX_{sx}"}})
    else:
        # 4 mitered dogleg X channels for 8-port
        quad_x = channel_polygon_quadrant(v, "x")
        for sx in (1, -1):
            for sy in (1, -1):
                pts = [[sx * n, sy * t] for t, n in quad_x]
                cmds.append({"command": "sketch.create", "params": {"plane": "XZ", "offset": 0.0, "name": f"ChX_{sx}_{sy}_sk"}})
                cmds.append({"command": "sketch.line", "params": {"points": pts, "closed": True}})
                cmds.append({"command": "sketch.finish", "params": {}})
                cmds.append({"command": "solid.extrude", "params": {"distance": d_ch, "operation": "cut", "name": f"ChX_{sx}_{sy}"}})
                x_s1 = sx * (xi_x - LAUNCH_STEP_LEN)
                x_out = sx * xi_x
                yc = sy * (pitch / 2.0)
                spts = [[x_s1, yc - rw / 2.0], [x_out, yc - rw / 2.0], [x_out, yc + rw / 2.0], [x_s1, yc + rw / 2.0]]
                cmds.append({"command": "sketch.create", "params": {"plane": "XZ", "offset": 0.0, "name": f"StepX_{sx}_{sy}_sk"}})
                cmds.append({"command": "sketch.line", "params": {"points": spts, "closed": True}})
                cmds.append({"command": "sketch.finish", "params": {}})
                cmds.append({"command": "solid.extrude", "params": {"distance": LAUNCH_STEP_DEPTH, "operation": "cut", "name": f"StepX_{sx}_{sy}"}})

    # 4 mitered dogleg Y channels (both 6p and 8p)
    quad_y = channel_polygon_quadrant(v, "y")
    for sx in (1, -1):
        for sy in (1, -1):
            pts = [[sx * t, sy * n] for t, n in quad_y]
            cmds.append({"command": "sketch.create", "params": {"plane": "XZ", "offset": 0.0, "name": f"ChY_{sx}_{sy}_sk"}})
            cmds.append({"command": "sketch.line", "params": {"points": pts, "closed": True}})
            cmds.append({"command": "sketch.finish", "params": {}})
            cmds.append({"command": "solid.extrude", "params": {"distance": d_ch, "operation": "cut", "name": f"ChY_{sx}_{sy}"}})
            y_s1 = sy * (xi_y - LAUNCH_STEP_LEN)
            y_out = sy * xi_y
            xc = sx * (pitch / 2.0)
            spts = [[xc - rw / 2.0, y_s1], [xc + rw / 2.0, y_s1], [xc + rw / 2.0, y_out], [xc - rw / 2.0, y_out]]
            cmds.append({"command": "sketch.create", "params": {"plane": "XZ", "offset": 0.0, "name": f"StepY_{sx}_{sy}_sk"}})
            cmds.append({"command": "sketch.line", "params": {"points": spts, "closed": True}})
            cmds.append({"command": "sketch.finish", "params": {}})
            cmds.append({"command": "solid.extrude", "params": {"distance": LAUNCH_STEP_DEPTH, "operation": "cut", "name": f"StepY_{sx}_{sy}"}})

    cmds.append({"command": "inspect.measure", "params": {}})
    return cmds


def run_build(cli_exe: str, out_dir: Path, port_count: int, export_drawing: bool = False) -> dict:
    v = load_params(port_count)
    cmds = build_commands(v, port_count)
    script_path = out_dir / f"lid_{port_count}port.json"
    step_path = out_dir / f"lid_{port_count}port.step"
    sc_path = out_dir / f"lid_{port_count}port.sc"
    json_out = out_dir / f"lid_{port_count}port_result.json"

    script_path.write_text(json.dumps({"commands": cmds}, indent=2), encoding="utf-8")

    t0 = time.perf_counter()
    proc = subprocess.run(
        [
            cli_exe, "run", str(script_path),
            "--out", str(step_path),
            "--save", str(sc_path),
            "--results", "--timings",
            "--json-out", str(json_out),
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    elapsed = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(
            f"solidcraft-cli failed ({proc.returncode}) for {port_count}-port:\n"
            f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2000:]}"
        )

    res = json.loads(json_out.read_text(encoding="utf-8"))
    measure = res["results"][-1]
    bodies = measure.get("bodies") or []
    vol = float(measure.get("total_volume_mm3") or (bodies[0]["volume_mm3"] if bodies else 0.0))
    target = SW_GROUND_TRUTH_MM3[port_count]
    diff = vol - target

    info = {
        "port_count": port_count,
        "elapsed_s": round(elapsed, 3),
        "cli_total_ms": res.get("total_ms"),
        "volume_mm3": round(vol, 4),
        "sw_target_mm3": target,
        "delta_mm3": round(diff, 4),
        "bodies": len(bodies),
        "step_bytes": step_path.stat().st_size if step_path.exists() else 0,
        "bbox": bodies[0].get("bbox") if bodies else None,
        "com": bodies[0].get("center_of_mass") if bodies else None,
        "faces": bodies[0].get("faces") if bodies else None,
    }

    if export_drawing:
        pdf_path = out_dir / f"lid_{port_count}port_drawing.pdf"
        svg_path = out_dir / f"lid_{port_count}port_drawing.svg"
        d_script = out_dir / f"lid_{port_count}port_drawing.json"
        # In Y-up world coordinates, "front" looks along -Z (at X-Y edge),
        # while "top" looks down along -Y? Let's test front/back/iso clearly!
        d_cmds = [
            {"command": "drawing.create", "params": {"reply": "short", "first_sheet_name": "Sheet1"}},
            {"command": "drawing.view.base", "params": {"sheet": "Sheet1", "view": "front", "scale": "3:1", "position_mm": [110, 190]}},
            {"command": "drawing.view.base", "params": {"sheet": "Sheet1", "view": "back", "scale": "3:1", "position_mm": [275, 190]}},
            {"command": "drawing.view.base", "params": {"sheet": "Sheet1", "view": "iso", "scale": "2:1", "position_mm": [110, 75]}},
            {"command": "drawing.export", "params": {"path": str(pdf_path), "format": "pdf"}},
            {"command": "drawing.export", "params": {"sheet": "Sheet1", "path": str(svg_path), "format": "svg"}},
        ]
        d_script.write_text(json.dumps({"commands": d_cmds}, indent=2), encoding="utf-8")
        dt0 = time.perf_counter()
        dproc = subprocess.run(
            [cli_exe, "run", str(d_script), "--in", str(sc_path), "--results"],
            capture_output=True, text=True, timeout=180,
        )
        info["drawing_elapsed_s"] = round(time.perf_counter() - dt0, 3)
        info["drawing_rc"] = dproc.returncode
        info["drawing_pdf_bytes"] = pdf_path.stat().st_size if pdf_path.exists() else 0
        info["drawing_svg_bytes"] = svg_path.stat().st_size if svg_path.exists() else 0
        if dproc.returncode != 0:
            info["drawing_error"] = (dproc.stderr or dproc.stdout)[-1000:]

    return info


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", required=True, help="Path to solidcraft-cli.exe")
    parser.add_argument("--out-dir", default=str(Path(__file__).parent / "out"))
    parser.add_argument("--drawing", action="store_true")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for pc in (6, 8):
        results.append(run_build(args.cli, out_dir, pc, export_drawing=(args.drawing and pc == 6)))
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()

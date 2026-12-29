"""Tests for decoupled via_edge_clearance and via_stitch_spacing."""
from __future__ import annotations

import math

import pytest

from microwave_package.design import (
    altium_generation,
    bonds,
    constraints,
    copper_2port,
    equations,
    parameter_meta,
    smp,
)


def _base_default_values() -> dict[str, float]:
    with open("base_parts/default.txt", "r", encoding="utf-8") as fh:
        return equations.get_numeric_parameters(fh.read())


def _multiport_params(port_count: int = 6, **overrides: float) -> tuple[dict[str, float], dict[str, float]]:
    values = _base_default_values()
    values.update({
        "port_count": float(port_count),
        "pcb_length": 40.0,
        "pcb_side": 40.0,
        "pcb_corner_radius": 1.0,
        "pcb_width": 0.508,
        "cpw_trace_width": 0.48,
        "via_diameter": 0.3,
        "via_max_spacing": 0.8,
        "via_stitch_spacing": 0.8,
        "via_gnd_clearance": 0.15,
        "via_min_spacing": 0.2,
        "via_edge_clearance": 0.5,
        "no_chip": 0.0,
        "screws_on": 1.0,
    })
    values.update(overrides)
    params = dict(values)
    params["pcb_cpw_gap"] = 0.11832
    params["chip_cpw_gap"] = 0.11832
    params["cavity_length"] = 6.5
    params["cavity_side"] = 6.5
    params["smp_void_r"] = smp.VOID_RADIUS
    params["smp_land_half"] = smp.GROUND_LAND_HALF
    params["smp_slot_half"] = smp.SLOT_HALF_U
    params["smp_sig_half_w"] = smp.SIGNAL_HALF_W
    params["smp_sig_v"] = smp.SIGNAL_V
    params["smp_sig_half_l"] = smp.SIGNAL_HALF_L
    return values, params


def _assert_edge_and_corner_clearance(
    coords: list[tuple[float, float]],
    via_dia: float,
    half_l: float,
    half_s: float,
    pcb_r: float,
    min_edge_clr: float,
) -> None:
    tol = 1e-3 + 1e-6  # match _GAP_TOLERANCE (1 um)
    pad_r = via_dia / 2.0
    for x, y in coords:
        dx = half_l - abs(x) - pad_r
        dy = half_s - abs(y) - pad_r
        assert dx >= min_edge_clr - tol, f"via ({x}, {y}) too close to X edge: {dx:.4f} < {min_edge_clr}"
        assert dy >= min_edge_clr - tol, f"via ({x}, {y}) too close to Y edge: {dy:.4f} < {min_edge_clr}"
        if pcb_r > 0.0 and abs(x) > half_l - pcb_r and abs(y) > half_s - pcb_r:
            reach = math.hypot(abs(x) - (half_l - pcb_r), abs(y) - (half_s - pcb_r))
            corner_clr = pcb_r - reach - pad_r
            assert corner_clr >= min_edge_clr - tol, (
                f"via ({x}, {y}) too close to corner: {corner_clr:.4f} < {min_edge_clr}"
            )


def _twoport_params(**overrides: float) -> tuple[dict[str, float], dict[str, float]]:
    values = _base_default_values()
    values.update({
        "port_count": 2.0,
        "pcb_length": 40.0,
        "pcb_side": 25.0,
        "pcb_corner_radius": 1.0,
        "pcb_width": 0.508,
        "cpw_trace_width": 0.48,
        "via_diameter": 0.3,
        "via_max_spacing": 0.8,
        "via_stitch_spacing": 0.8,
        "via_gnd_clearance": 0.15,
        "via_min_spacing": 0.2,
        "via_edge_clearance": 0.5,
        "no_chip": 1.0,
        "screws_on": 1.0,
    })
    values.update(overrides)
    params = dict(values)
    params["pcb_cpw_gap"] = 0.11832
    params["cavity_length"] = 0.0
    params["cavity_side"] = 0.0
    return values, params


def test_default_txt_contains_new_via_parameters():
    v = _base_default_values()
    assert v["via_stitch_spacing"] == pytest.approx(0.8)
    assert v["via_edge_clearance"] == pytest.approx(0.5)
    assert "via_stitch_spacing" in parameter_meta.LABELS
    assert "via_edge_clearance" in parameter_meta.LABELS
    assert "via_edge_clearance" in parameter_meta.MICRON_PARAMETERS


@pytest.mark.parametrize("port_count", [6, 8])
def test_multiport_edge_clearance_enforced(port_count: int):
    values, params = _multiport_params(port_count=port_count, via_edge_clearance=0.5)
    plan = altium_generation.build_ports_plan(values, params)
    all_vias = list(plan["shield_vias"]) + list(plan["stitch_vias"])
    assert all_vias
    _assert_edge_and_corner_clearance(all_vias, 0.3, 20.0, 20.0, 1.0, 0.5)


def test_multiport_fence_only_and_coarse_stitch():
    v_full, p_full = _multiport_params(port_count=8, via_stitch_spacing=0.8)
    full = altium_generation.build_ports_plan(v_full, p_full)

    v_fence, p_fence = _multiport_params(port_count=8, via_stitch_spacing=0.0)
    fence_only = altium_generation.build_ports_plan(v_fence, p_fence)

    v_coarse, p_coarse = _multiport_params(port_count=8, via_stitch_spacing=3.5)
    coarse = altium_generation.build_ports_plan(v_coarse, p_coarse)

    assert len(fence_only["stitch_vias"]) == 0
    assert fence_only["shield_vias"] == full["shield_vias"]
    assert coarse["shield_vias"] == full["shield_vias"]
    assert 0 < len(coarse["stitch_vias"]) < len(full["stitch_vias"]) / 4
    assert len(full["stitch_vias"]) > 500


def test_multiport_backward_compat_omitted_params():
    values, params = _multiport_params(port_count=6)
    del params["via_edge_clearance"]
    del params["via_stitch_spacing"]
    del values["via_edge_clearance"]
    del values["via_stitch_spacing"]
    plan_omitted = altium_generation.build_ports_plan(values, params)

    v_eq, p_eq = _multiport_params(port_count=6, via_edge_clearance=0.2, via_stitch_spacing=0.8)
    plan_explicit = altium_generation.build_ports_plan(v_eq, p_eq)

    assert plan_omitted["shield_vias"] == plan_explicit["shield_vias"]
    assert plan_omitted["stitch_vias"] == plan_explicit["stitch_vias"]


def test_twoport_edge_clearance_and_stitch_modes():
    v_full, p_full = _twoport_params(via_edge_clearance=0.5, via_stitch_spacing=0.8)
    full_vias = copper_2port.build_copper_boards(v_full, p_full, [])["package"].vias
    _assert_edge_and_corner_clearance([(via.x, via.y) for via in full_vias], 0.3, 20.0, 12.5, 1.0, 0.5)

    v_fence, p_fence = _twoport_params(via_edge_clearance=0.5, via_stitch_spacing=0.0)
    fence_vias = copper_2port.build_copper_boards(v_fence, p_fence, [])["package"].vias
    assert fence_vias
    fence_ys = {round(abs(via.y), 4) for via in fence_vias}
    assert len(fence_ys) == 1  # only the CPW shield fence row

    v_coarse, p_coarse = _twoport_params(via_edge_clearance=0.5, via_stitch_spacing=3.5)
    coarse_vias = copper_2port.build_copper_boards(v_coarse, p_coarse, [])["package"].vias
    assert len(fence_vias) < len(coarse_vias) < len(full_vias) / 2
    _assert_edge_and_corner_clearance([(via.x, via.y) for via in coarse_vias], 0.3, 20.0, 12.5, 1.0, 0.5)


def test_twoport_backward_compat_omitted_params():
    v_om, p_om = _twoport_params()
    del v_om["via_edge_clearance"]
    del v_om["via_stitch_spacing"]
    del p_om["via_edge_clearance"]
    del p_om["via_stitch_spacing"]
    vias_om = [(v.x, v.y) for v in copper_2port.build_copper_boards(v_om, p_om, [])["package"].vias]

    v_ex, p_ex = _twoport_params(via_edge_clearance=0.2, via_stitch_spacing=0.8)
    vias_ex = [(v.x, v.y) for v in copper_2port.build_copper_boards(v_ex, p_ex, [])["package"].vias]
    assert vias_om == vias_ex


def test_constraints_validate_via_edge_and_stitch():
    v = _base_default_values()
    assert constraints.check_via_grid(v) is None

    v_neg_edge = dict(v, via_edge_clearance=-0.1)
    assert "via_edge_clearance" in (constraints.check_via_grid(v_neg_edge) or "")

    v_neg_stitch = dict(v, via_stitch_spacing=-0.5)
    assert "via_stitch_spacing" in (constraints.check_via_grid(v_neg_stitch) or "")

    v_zero_stitch = dict(v, via_stitch_spacing=0.0)
    assert constraints.check_via_grid(v_zero_stitch) is None

    v_sparse_stitch = dict(v, via_diameter=0.3, via_min_spacing=0.2, via_stitch_spacing=0.4)
    assert "via_stitch_spacing" in (constraints.check_via_grid(v_sparse_stitch) or "")

    # Narrow board where fence fits with 0.2 mm edge clearance but violates 0.5 mm
    v_narrow = dict(v, pcb_side=2.6, via_edge_clearance=0.5, no_chip=1.0, screws_on=0.0)
    reason = constraints.check_layout(v_narrow)
    assert reason is not None and "via_edge_clearance" in reason

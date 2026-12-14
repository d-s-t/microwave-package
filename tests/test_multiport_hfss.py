"""End-to-end unit tests for 6-port and 8-port HFSS support (Step 4B).

Covers:
- 3D SMP connector placement and Y-axis rotation on all 4 sides (-x, +x, -y, +y),
  object_names tracking, and vacuum carving for 6- and 8-port models.
- DrivenModal excitations on 6- and 8-port boards: connector wave ports,
  PEC-backed CPW launch wave ports (YZ for +-x, XY for +-y), launch lumped ports
  with outboard trace cuts, bond-finger lumped ports, chip gap ports (12/16
  sheets), and Eigenmode lumped RLC terminations.
- N-port S-parameter extraction, Touchstone v1.0 (.s6p / .s8p without spurious
  _all_ports), reduced N-port Touchstone when terminations or gap pairs exist,
  TDR, Smith chart (S11..S88), plotting axis discovery, and N-port solver_status
  passivity checks.
- chip_connections validation (planar non-crossing chords, syntax, duplicates,
  self-loops, out-of-range), CLI flag, Altium stage forwarding, webapp form
  submission, and remote-queue gating for (2, 6, 8) vs unsupported port counts.

Never starts SolidWorks, Altium, AEDT, or writes to the remote HFSS queue.

Run: python -m unittest tests.test_multiport_hfss
"""
from __future__ import annotations

import csv
import logging
import math
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

import pandas as pd

from microwave_package import paths, pipeline, webapp
from microwave_package.design import altium_generation, copper_geometry as cg, smp
from microwave_package.design.sweep import SweepParameter
from microwave_package.hfss import model_builder, registry
from microwave_package.hfss.driven import DRIVEN_MODAL, ports, results as driven_results, tdr
from microwave_package.hfss.eigenmode import EIGENMODE
from microwave_package.workflow import plotting, smith, solver_status, stages
from microwave_package.workflow.run_manager import Run


# --- fakes for 3D connector placement and HFSS ports ------------------

class _ConnectorBody:
    """Tracks rigid-body rotations (about X and Y) and translations on a bbox."""

    def __init__(self, name: str, bbox, owner=None):
        self._name = name
        self._owner = owner
        self.bounding_box = list(bbox)
        self.material_name = None
        self.solve_inside = True
        self.rotations = []
        self.moves = []

    @property
    def name(self) -> str:
        return self._name

    @name.setter
    def name(self, value: str) -> None:
        old = self._name
        self._name = value
        if self._owner is not None and old in self._owner._objects:
            self._owner._objects.pop(old)
            self._owner._objects[value] = self

    def _corners(self):
        x0, y0, z0, x1, y1, z1 = self.bounding_box
        return [
            (x, y, z)
            for x in (x0, x1)
            for y in (y0, y1)
            for z in (z0, z1)
        ]

    def _set_from_corners(self, pts):
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        zs = [p[2] for p in pts]
        self.bounding_box = [min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)]

    def rotate(self, axis: str, angle: float):
        self.rotations.append((axis, float(angle)))
        rad = math.radians(float(angle))
        c, s = math.cos(rad), math.sin(rad)
        out = []
        for x, y, z in self._corners():
            if axis == "X":
                out.append((x, y * c - z * s, y * s + z * c))
            elif axis == "Y":
                out.append((x * c + z * s, y, -x * s + z * c))
            elif axis == "Z":
                out.append((x * c - y * s, x * s + y * c, z))
            else:
                raise ValueError(axis)
        self._set_from_corners(out)

    def move(self, vector):
        dx, dy, dz = (float(v) for v in vector)
        self.moves.append([dx, dy, dz])
        x0, y0, z0, x1, y1, z1 = self.bounding_box
        self.bounding_box = [x0 + dx, y0 + dy, z0 + dz, x1 + dx, y1 + dy, z1 + dz]


class _ConnectorModeler:
    """Minimal PyAEDT modeler stub for `place_connectors`, materials, and vacuum carve."""

    # Vendor STEP extents in connector coordinates: Xs=[-3.30, 2.50], Ys=[-2.50, 2.50], Zs=[0.0, 5.50].
    _IMPORT_BOXES = {
        "center": [-3.30, -0.40, 0.0, 0.45, 0.40, 5.10],
        "dielectric": [-2.20, -2.20, 0.2, 2.20, 2.20, 1.80],
        "outer": [-2.50, -2.50, 0.0, 2.50, 2.50, 5.50],
    }

    def __init__(self):
        self._objects = {}
        self._import_count = 0
        self.subtractions = []
        self.vacuum = _ConnectorBody("vacuum", [-30.0, 0.0, -30.0, 30.0, 10.0, 30.0], owner=self)
        self._objects["vacuum"] = self.vacuum

    @property
    def object_names(self):
        return list(self._objects.keys())

    @property
    def solid_objects(self):
        return list(self._objects.values())

    def __getitem__(self, name):
        return self._objects[name]

    def import_3d_cad(self, _path, **_kwargs):
        self._import_count += 1
        suffix = f"_{self._import_count}" if self._import_count > 1 else ""
        for part, bbox in self._IMPORT_BOXES.items():
            raw_name = f"SMP_{part}_conductor{suffix}" if part != "dielectric" else f"SMP_dielectric{suffix}"
            self._objects[raw_name] = _ConnectorBody(raw_name, bbox, owner=self)
        return True

    def rotate(self, assignment, axis, angle):
        for name in assignment:
            self._objects[name].rotate(axis, angle)
        return True

    def move(self, assignment, vector):
        for name in assignment:
            self._objects[name].move(vector)
        return True

    def subtract(self, blank, tools, keep_originals=True):
        self.subtractions.append((blank, list(tools), keep_originals))
        return True


class _ConnectorHfss:
    def __init__(self):
        self.modeler = _ConnectorModeler()
        self.materials = SimpleNamespace(
            material_keys={"brass", "lcp", "vacuum", "pec"},
            exists_material=lambda name: name in {"brass", "lcp", "vacuum", "pec"},
        )
        self.boundaries = []

    def assign_perfecte_to_sheets(self, **kwargs):
        self.boundaries.append(kwargs)
        return True

    def assign_material(self, assignment, material):
        names = [assignment] if isinstance(assignment, str) else list(assignment)
        for name in names:
            self.modeler[name].material_name = material
        return True


def _multiport_values(port_count: int, **extra):
    return {
        "port_count": float(port_count),
        "port_pitch": 8.0,
        "pcb_length": 50.0,
        "pcb_side": 50.0,
        "port_space": 6.0,
        "cpw_trace_width": 0.48,
        "pcb_width": 0.508,
        "copper_thickness": 0.035,
        "route_clearence": 0.3,
        "chip_length": 6.3,
        "chip_side": 6.3,
        "chip_width": 0.525,
        "chip_trace_width": 0.2,
        "chip_metal_thickness": 0.0002,
        "bonding_clearence": 0.6,
        "cavity_clearance": 0.1,
        "bond_pad_length": 0.3,
        **extra,
    }


def _multiport_layout(port_count: int, **extra):
    values = _multiport_values(port_count, **extra)
    return SimpleNamespace(
        frame=cg.Frame(x_offset=25.0, z_offset=25.0),
        stack=cg.Stack(
            pcb_bottom=1.0, pcb_top=1.508,
            chip_bottom=0.983, chip_top=1.508,
            copper_thickness=0.035, chip_metal_thickness=0.0002,
        ),
        chip_ground_offset=0.27,
        values=values,
    )


def _annulus_faces(prefix_id, top_height, bottom_height, inner=0.45, outer=2.20, along=0.0, across=0.0):
    circ = (2.0 * math.pi * inner, 2.0 * math.pi * outer)
    area = math.pi * (outer ** 2 - inner ** 2)
    mid = (top_height + bottom_height) / 2.0
    mk_edge = lambda length: SimpleNamespace(length=length)
    return [
        SimpleNamespace(id=prefix_id + 1, center=[along, top_height, across],
                        edges=[mk_edge(c) for c in circ], area=area, is_planar=True),
        SimpleNamespace(id=prefix_id + 2, center=[along, bottom_height, across],
                        edges=[mk_edge(c) for c in circ], area=area, is_planar=True),
        SimpleNamespace(id=prefix_id + 3, center=[along, mid, across],
                        edges=[], area=None, is_planar=False),
    ]


class _PortModeler:
    def __init__(self, objects):
        self._objects = dict(objects)
        self.object_names = list(objects)
        self.rectangles = []
        self.boxes = []
        self.cylinders = []
        self.subtractions = []

    def __getitem__(self, name):
        return self._objects[name]

    def create_box(self, origin, sizes, name, material=None):
        self.boxes.append({"origin": list(origin), "sizes": list(sizes), "name": name, "material": material})
        body = SimpleNamespace(faces=[], name=name, material=material, solve_inside=True)
        self._objects[name] = body
        self.object_names.append(name)
        return body

    def create_cylinder(self, orientation, origin, radius, height, name, material):
        self.cylinders.append({"orientation": orientation, "origin": list(origin),
                               "radius": radius, "height": height, "name": name, "material": material})
        along, bottom, across = origin
        faces = _annulus_faces(
            1000 * (len(self.cylinders) + 1), bottom + height, bottom,
            inner=0.30, outer=1.00, along=along, across=across,
        )
        body = SimpleNamespace(faces=faces, name=name, material=material, solve_inside=True)
        self._objects[name] = body
        self.object_names.append(name)
        return body

    def subtract(self, blank, tools, keep_originals):
        self.subtractions.append((blank, list(tools), keep_originals))
        return True

    def create_rectangle(self, orientation, origin, sizes, name):
        self.rectangles.append({
            "orientation": orientation, "origin": list(origin), "sizes": list(sizes), "name": name,
        })
        return SimpleNamespace(name=name)


class _PortHfss:
    def __init__(self, port_count: int):
        layout = _multiport_layout(port_count)
        objects = {"vacuum": SimpleNamespace(faces=[]), "pcb_substrate": SimpleNamespace(faces=[]),
                   "pcb_copper_top": SimpleNamespace(faces=[])}
        for spec in smp.port_layout(layout.values):
            pt = layout.frame.point(spec.x, spec.y, 1.543)
            objects[f"connector_{spec.port_id}_dielectric"] = SimpleNamespace(
                faces=_annulus_faces(100 * spec.port_id, 2.5, 1.543, along=pt[0], across=pt[2])
            )
            objects[f"connector_{spec.port_id}_center"] = SimpleNamespace(faces=[])
            objects[f"connector_{spec.port_id}_outer"] = SimpleNamespace(faces=[])
        self.modeler = _PortModeler(objects)
        self.wave_ports = []
        self.lumped_ports = []
        self.lumped_rlcs = []

    def wave_port(self, **kwargs):
        self.wave_ports.append(kwargs)
        return True

    def lumped_port(self, **kwargs):
        self.lumped_ports.append(kwargs)
        return True

    def assign_lumped_rlc_to_sheet(self, **kwargs):
        self.lumped_rlcs.append(kwargs)
        return True


# --- 1. 3D SMP connector placement tests ------------------------------

class TestMultiportConnectorPlacement(unittest.TestCase):
    def _place(self, port_count: int):
        hfss = _ConnectorHfss()
        layout = _multiport_layout(port_count)
        board_top = layout.stack.pcb_copper_top
        placed = model_builder.place_connectors(
            hfss,
            layout.frame,
            board_top=board_top,
            half_length=layout.values["pcb_length"] / 2.0,
            port_space=layout.values["port_space"],
            count=port_count,
            log=lambda _m: None,
            values=layout.values,
            half_side=layout.values["pcb_side"] / 2.0,
        )
        return hfss, layout, placed

    def test_six_and_eight_connectors_placed_oriented_and_aligned_on_all_four_sides(self):
        for port_count in (6, 8):
            hfss, layout, placed = self._place(port_count)
            self.assertEqual(len(placed), port_count * 3)
            specs = smp.port_layout(layout.values)
            half_len = layout.values["pcb_length"] / 2.0
            half_side = layout.values["pcb_side"] / 2.0
            port_space = layout.values["port_space"]
            board_top = layout.stack.pcb_copper_top

            for spec in specs:
                i = spec.port_id
                center = hfss.modeler[f"connector_{i}_center"]
                outer = hfss.modeler[f"connector_{i}_outer"]
                bead = hfss.modeler[f"connector_{i}_dielectric"]

                # Combined bbox across the 3 bodies of connector i.
                x0 = min(b.bounding_box[0] for b in (center, outer, bead))
                y0 = min(b.bounding_box[1] for b in (center, outer, bead))
                z0 = min(b.bounding_box[2] for b in (center, outer, bead))
                x1 = max(b.bounding_box[3] for b in (center, outer, bead))
                y1 = max(b.bounding_box[4] for b in (center, outer, bead))
                z1 = max(b.bounding_box[5] for b in (center, outer, bead))

                # Underside rests on board_top.
                self.assertAlmostEqual(y0, board_top, places=6)
                self.assertGreater(y1, board_top + 5.0)

                # Pin tab extends 3.30 mm inboard from connector axis while outer shell
                # stops 2.50 mm outboard: check both outer face alignment AND pin-inboard side!
                outer_x = half_len - port_space
                outer_y = half_side - port_space
                if spec.side == "+x":
                    self.assertAlmostEqual(x1, layout.frame.x_offset + outer_x, places=6)
                    self.assertAlmostEqual((z0 + z1) / 2.0, layout.frame.z_offset - spec.y, places=6)
                    self.assertLess(center.bounding_box[0], outer.bounding_box[0])  # pin toward -X
                elif spec.side == "-x":
                    self.assertAlmostEqual(x0, layout.frame.x_offset - outer_x, places=6)
                    self.assertAlmostEqual((z0 + z1) / 2.0, layout.frame.z_offset - spec.y, places=6)
                    self.assertGreater(center.bounding_box[3], outer.bounding_box[3])  # pin toward +X
                elif spec.side == "+y":
                    # board +y maps to assembly -Z; inboard is board -y = assembly +Z.
                    self.assertAlmostEqual(z0, layout.frame.z_offset - outer_y, places=6)
                    self.assertAlmostEqual((x0 + x1) / 2.0, layout.frame.x_offset + spec.x, places=6)
                    self.assertGreater(center.bounding_box[5], outer.bounding_box[5])  # pin toward +Z
                elif spec.side == "-y":
                    # board -y maps to assembly +Z; inboard is board +y = assembly -Z.
                    self.assertAlmostEqual(z1, layout.frame.z_offset + outer_y, places=6)
                    self.assertAlmostEqual((x0 + x1) / 2.0, layout.frame.x_offset + spec.x, places=6)
                    self.assertLess(center.bounding_box[2], outer.bounding_box[2])  # pin toward -Z

    def test_two_port_placement_remains_identical_to_legacy_model_alignment(self):
        hfss, layout, placed = self._place(2)
        self.assertEqual(len(placed), 6)
        outer_x = layout.values["pcb_length"] / 2.0 - layout.values["port_space"]
        # Port 1 on -x, Port 2 on +x, centred on z_offset.
        c1 = [hfss.modeler[f"connector_1_{p}"] for p in ("center", "outer", "dielectric")]
        c2 = [hfss.modeler[f"connector_2_{p}"] for p in ("center", "outer", "dielectric")]
        self.assertAlmostEqual(min(b.bounding_box[0] for b in c1), layout.frame.x_offset - outer_x, places=6)
        self.assertAlmostEqual(max(b.bounding_box[3] for b in c2), layout.frame.x_offset + outer_x, places=6)

    def test_materials_assignment_and_vacuum_carving_cover_all_6_and_8_connectors(self):
        for port_count in (6, 8):
            hfss, _layout, _placed = self._place(port_count)
            objects_dict = model_builder.assign_materials_and_boundaries(
                hfss,
                {"perfect_e_box": True, "perfect_e_conductors": True},
                log=lambda _m: None,
            )
            # Legacy keys preserved AND every individual connector body recorded.
            self.assertIn("connector", objects_dict)
            self.assertIn("connector_dielectric", objects_dict)
            for i in range(1, port_count + 1):
                self.assertIn(f"connector_{i}_center", objects_dict)
                self.assertIn(f"connector_{i}_outer", objects_dict)
                self.assertIn(f"connector_{i}_dielectric", objects_dict)
                self.assertEqual(
                    hfss.modeler[f"connector_{i}_dielectric"].material_name,
                    model_builder.CONNECTOR_DIELECTRIC_MATERIAL,
                )
                self.assertTrue(hfss.modeler[f"connector_{i}_dielectric"].solve_inside)
                self.assertFalse(hfss.modeler[f"connector_{i}_center"].solve_inside)
                self.assertFalse(hfss.modeler[f"connector_{i}_outer"].solve_inside)

            model_builder.carve_vacuum(hfss, objects_dict, log=lambda _m: None)
            self.assertEqual(len(hfss.modeler.subtractions), 1)
            blank, tools, keep = hfss.modeler.subtractions[0]
            self.assertEqual(blank, "vacuum")
            self.assertTrue(keep)
            for i in range(1, port_count + 1):
                self.assertIn(f"connector_{i}_dielectric", tools)


# --- 2. 6-port & 8-port HFSS ports tests ------------------------------

class TestMultiportExcitations(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.INFO)
        self.addCleanup(logging.disable, logging.NOTSET)

    def test_connector_wave_ports_for_6_and_8_ports_in_numeric_order(self):
        for port_count in (6, 8):
            hfss = _PortHfss(port_count)
            layout = _multiport_layout(port_count)
            names = ports.place_ports(
                hfss, layout,
                {"solution_type": DRIVEN_MODAL, "reference_plane": ports.REFERENCE_PLANE_CONNECTOR,
                 "port_impedance_ohm": 50.0},
            )
            expected = [f"port_{i}" for i in range(1, port_count + 1)]
            self.assertEqual(names, expected)
            self.assertEqual([w["name"] for w in hfss.wave_ports], expected)

    def test_launch_wave_ports_use_yz_on_x_sides_and_xy_on_y_sides_with_outboard_caps(self):
        for port_count in (6, 8):
            hfss = _PortHfss(port_count)
            layout = _multiport_layout(port_count)
            names = ports.place_ports(
                hfss, layout,
                {
                    "solution_type": DRIVEN_MODAL,
                    "reference_plane": ports.REFERENCE_PLANE_LAUNCH,
                    "launch_port_style": ports.LAUNCH_STYLE_WAVE_12P6,
                    "launch_connectors": ports.CONNECTORS_REMOVED,
                    "port_impedance_ohm": 50.0,
                    "materials": {"mat_pcb": "Rogers RO3003 (tm)"},
                },
            )
            expected = [f"port_{i}" for i in range(1, port_count + 1)]
            self.assertEqual(names, expected)
            self.assertEqual(len(hfss.wave_ports), port_count)
            self.assertEqual(len(hfss.modeler.boxes), port_count)
            self.assertEqual(len(hfss.modeler.rectangles), port_count)

            specs = smp.port_layout(layout.values)
            for spec, box, rect, wp in zip(specs, hfss.modeler.boxes, hfss.modeler.rectangles, hfss.wave_ports):
                nx, ny = spec.inboard_dir
                u = spec.inner_x + nx * 0.2
                v = spec.inner_y + ny * 0.2
                start, stop = wp["integration_line"]
                if spec.side in ("-x", "+x"):
                    self.assertEqual(rect["orientation"], "YZ")
                    x_port = layout.frame.x_offset + u
                    self.assertAlmostEqual(rect["origin"][0], x_port, places=6)
                    # Cap sits strictly outboard of x_port.
                    cap_mid_x = box["origin"][0] + box["sizes"][0] / 2.0
                    self.assertGreater((x_port - cap_mid_x) * nx, 0.0)
                    # Integration line is transverse (along Z) at constant X and Y.
                    self.assertAlmostEqual(start[0], x_port, places=6)
                    self.assertAlmostEqual(stop[0], x_port, places=6)
                    self.assertNotAlmostEqual(start[2], stop[2])
                else:
                    self.assertEqual(rect["orientation"], "XY")
                    z_port = layout.frame.z_offset - v
                    self.assertAlmostEqual(rect["origin"][2], z_port, places=6)
                    self.assertAlmostEqual(rect["sizes"][0], 2.0 * ports.WAVE_PORT_HALF_WIDTH_MM, places=6)
                    # Cap sits strictly outboard of z_port (outboard board -ny -> assembly +ny).
                    cap_mid_z = box["origin"][2] + box["sizes"][2] / 2.0
                    self.assertGreater((cap_mid_z - z_port) * ny, 0.0)
                    # Integration line is transverse (along X) at constant Z and Y.
                    self.assertAlmostEqual(start[2], z_port, places=6)
                    self.assertAlmostEqual(stop[2], z_port, places=6)
                    self.assertNotAlmostEqual(start[0], stop[0])

            # Verify every PEC cap is pairwise disjoint (stays clear of paired ports at +-port_pitch/2)
            # and every cap was subtracted from vacuum & pcb_substrate and had conductors subtracted from it.
            for idx_a in range(len(hfss.modeler.boxes)):
                a = hfss.modeler.boxes[idx_a]
                ax0, ay0, az0 = a["origin"]
                ax1, ay1, az1 = ax0 + a["sizes"][0], ay0 + a["sizes"][1], az0 + a["sizes"][2]
                for idx_b in range(idx_a + 1, len(hfss.modeler.boxes)):
                    b = hfss.modeler.boxes[idx_b]
                    bx0, by0, bz0 = b["origin"]
                    bx1, by1, bz1 = bx0 + b["sizes"][0], by0 + b["sizes"][1], bz0 + b["sizes"][2]
                    separated = (ax1 <= bx0 - 1.0) or (bx1 <= ax0 - 1.0) or (az1 <= bz0 - 1.0) or (bz1 <= az0 - 1.0)
                    self.assertTrue(separated, f"caps {a['name']} and {b['name']} are not cleanly separated")

            sub_by_blank = {blank: tools for blank, tools, _keep in hfss.modeler.subtractions}
            expected_caps = [f"port_{i}_cap" for i in range(1, port_count + 1)]
            self.assertEqual(sub_by_blank.get("vacuum"), expected_caps)
            self.assertEqual(sub_by_blank.get("pcb_substrate"), expected_caps)
            for cap_name in expected_caps:
                self.assertIn("pcb_copper_top", sub_by_blank.get(cap_name, []))

    def test_launch_lumped_cut_and_bond_finger_ports_on_6_and_8_ports(self):
        for port_count in (6, 8):
            hfss = _PortHfss(port_count)
            layout = _multiport_layout(port_count)
            names = ports.place_ports(
                hfss, layout,
                {
                    "solution_type": DRIVEN_MODAL,
                    "reference_plane": ports.REFERENCE_PLANE_LAUNCH,
                    "launch_port_style": ports.LAUNCH_STYLE_LUMPED_12P8_CUT,
                    "launch_connectors": ports.CONNECTORS_REMOVED,
                    "port_impedance_ohm": 50.0,
                },
            )
            self.assertEqual(names, [f"port_{i}" for i in range(1, port_count + 1)])
            self.assertEqual(len(hfss.lumped_ports), port_count)
            self.assertEqual(len(hfss.modeler.boxes), port_count)  # outboard trace cuts

            hfss_bonds = _PortHfss(port_count)
            bond_names = ports.place_ports(
                hfss_bonds, layout,
                {
                    "solution_type": DRIVEN_MODAL,
                    "reference_plane": ports.REFERENCE_PLANE_BONDS,
                    "launch_connectors": ports.CONNECTORS_KEPT,
                    "port_impedance_ohm": 50.0,
                },
            )
            self.assertEqual(bond_names, [f"port_{i}" for i in range(1, port_count + 1)])
            self.assertEqual(len(hfss_bonds.lumped_ports), port_count)
            # Every connector is terminated with connector_load_a..f/h.
            expected_loads = [f"connector_load_{chr(ord('a') + i)}" for i in range(port_count)]
            self.assertEqual([w["name"] for w in hfss_bonds.wave_ports], expected_loads)

    def test_chip_gap_ports_and_eigenmode_terminations_for_6_and_8_ports(self):
        for port_count in (6, 8):
            hfss = _PortHfss(port_count)
            layout = _multiport_layout(port_count)
            # Exercise the 8-port fallback where y=0 is solid ground (chip_ground_offset <= trace/2).
            if port_count == 8:
                layout.chip_ground_offset = 0.0
            names = ports.place_ports(
                hfss, layout,
                {
                    "solution_type": DRIVEN_MODAL,
                    "reference_plane": ports.REFERENCE_PLANE_CHIP,
                    "launch_connectors": ports.CONNECTORS_REMOVED,
                    "port_impedance_ohm": 50.0,
                },
            )
            self.assertEqual(names, [f"port_{i}" for i in range(1, port_count + 1)])
            self.assertEqual(len(hfss.lumped_ports), port_count * 2)
            self.assertTrue(all(p["impedance"] == 100.0 for p in hfss.lumped_ports))
            self.assertTrue(all(r["orientation"] == "XZ" for r in hfss.modeler.rectangles))

            # Eigenmode lumped RLC termination builds 2*N RLC boundaries on the chip plane.
            hfss_eig = _PortHfss(port_count)
            rlcs = ports.terminate_lumped_plane(
                hfss_eig, layout,
                {"reference_plane": ports.REFERENCE_PLANE_CHIP, "port_impedance_ohm": 50.0},
            )
            self.assertEqual(len(rlcs), port_count)
            self.assertEqual(len(hfss_eig.lumped_rlcs), port_count * 2)

    def test_unsupported_port_counts_are_refused(self):
        for bad in (0, 1, 3, 4, 5, 7):
            hfss = _PortHfss(2)
            layout = _multiport_layout(bad)
            with self.assertRaises(ports.PortPlacementError):
                ports.place_ports(
                    hfss, layout,
                    {"solution_type": DRIVEN_MODAL, "reference_plane": ports.REFERENCE_PLANE_LAUNCH,
                     "launch_connectors": ports.CONNECTORS_REMOVED, "port_impedance_ohm": 50.0},
                )


# --- 3. N-port results, Touchstone, TDR, Smith, plotting, solver_status -

class TestMultiportResultsAndPostProcessing(unittest.TestCase):
    def _available(self, port_names):
        return {f"S({a},{b})" for a in port_names for b in port_names}

    def test_wanted_expressions_for_6_and_8_ports(self):
        for n in (6, 8):
            names = [f"port_{i}" for i in range(1, n + 1)]
            wanted = driven_results._wanted_expressions(self._available(names))
            keys = [k for _expr, k in wanted]
            # N reflections + N*(N-1)/2 lower-triangle transmissions.
            expected_count = n + n * (n - 1) // 2
            self.assertEqual(len(wanted), expected_count)
            for i in range(1, n + 1):
                self.assertIn(f"s{i}{i}", keys)
                for j in range(1, i):
                    self.assertIn(f"s{i}{j}", keys)
                    self.assertNotIn(f"s{j}{i}", keys)

    def test_export_touchstone_omits_all_ports_for_plain_6_and_8_port_runs(self):
        for n in (6, 8):
            port_names = [f"port_{i}" for i in range(1, n + 1)]
            available = self._available(port_names)
            exported = []

            class FakeHfss:
                existing_analysis_sweeps = ["Setup_1 : Sweep_1"]
                excitation_names = port_names
                post = SimpleNamespace(available_report_quantities=lambda solution=None: list(available))

                def export_touchstone(self, setup, sweep, output_file):
                    exported.append(output_file)
                    return True

            with tempfile.TemporaryDirectory() as tmp:
                path = driven_results.export_touchstone(
                    FakeHfss(), SimpleNamespace(name="Setup_1"), tmp, log=lambda _m: None,
                )
            self.assertEqual(os.path.basename(path), f"Setup_1_Sweep_1.s{n}p")
            self.assertEqual(exported, [path])

    def test_export_touchstone_uses_all_ports_when_terminations_exist_and_writes_reduced_sNp(self):
        n = 6
        run_ports = [f"port_{i}" for i in range(1, n + 1)]
        load_ports = [f"connector_load_{chr(ord('a') + i)}" for i in range(n)]
        available = self._available(run_ports + load_ports)
        freqs = [2.0, 4.0]

        class FakeData:
            primary_sweep = "Freq"
            primary_sweep_values = freqs
            units_sweeps = {"Freq": "GHz"}

            def get_expression_data(self, expression, formula):
                if expression == "S(port_2,port_1)":
                    return freqs, [0.9, 0.8] if formula == "re" else [0.0, 0.0]
                return freqs, [0.05, 0.05] if formula == "re" else [0.0, 0.0]

        exported = []

        class FakeHfss:
            existing_analysis_sweeps = ["Setup_1 : Sweep_1"]
            excitation_names = run_ports + load_ports
            post = SimpleNamespace(
                available_report_quantities=lambda solution=None: list(available),
                get_solution_data=lambda **kwargs: FakeData(),
            )

            def get_setup(self, name):
                return SimpleNamespace(name=name, is_solved=True)

            def export_touchstone(self, setup, sweep, output_file):
                exported.append(output_file)
                with open(output_file, "w", encoding="utf-8") as h:
                    h.write("# GHz S RI R 50\n")
                return True

        with tempfile.TemporaryDirectory() as tmp:
            rows = driven_results.read_results(
                FakeHfss(), ["Setup_1"], task={}, out_dir=tmp, log=lambda _m: None,
            )
            self.assertEqual(os.path.basename(exported[0]), "Setup_1_Sweep_1_all_ports.s12p")
            reduced_path = os.path.join(tmp, "Setup_1_Sweep_1.s6p")
            self.assertTrue(os.path.isfile(reduced_path))
            with open(reduced_path, encoding="utf-8") as handle:
                ts_lines = [ln for ln in handle.read().splitlines() if ln and not ln.startswith("!")]
            self.assertTrue(ts_lines[0].startswith("# GHz S RI R 50"))
            # 6-port Touchstone: each of the 6 rows splits into 2 lines (4 + 2 complex pairs),
            # so 12 lines per frequency * 2 frequencies = 24 data lines.
            self.assertEqual(len(ts_lines) - 1, 24)
            # First data line has freq + 4 pairs = 9 tokens; continuation has 2 pairs = 4 tokens.
            self.assertEqual(len(ts_lines[1].split()), 9)
            self.assertEqual(len(ts_lines[2].split()), 4)

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["touchstone"], "Setup_1_Sweep_1.s6p")
        self.assertIn("s66_db", rows[0])
        self.assertIn("s65_db", rows[0])
        self.assertIn("s21_db", rows[0])

    def test_solver_status_checks_all_6_and_8_port_columns_and_passivity(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Passive 6-port table -> 0 bad.
            p_ok = os.path.join(tmp, "ok6.csv")
            cols = ["freq_ghz", "s11_db", "s22_db", "s33_db", "s44_db", "s55_db", "s66_db",
                    "s21_db", "s31_db", "s41_db", "s51_db", "s61_db", "s65_db"]
            with open(p_ok, "w", newline="", encoding="utf-8") as h:
                w = csv.DictWriter(h, fieldnames=cols)
                w.writeheader()
                w.writerow({c: (-20.0 if c != "freq_ghz" else 5.0) for c in cols})
            res_ok = solver_status.read_results(p_ok)
            self.assertEqual(res_ok["bad"], 0)
            self.assertEqual(res_ok["more_power_out"], 0)

            # Non-passive driving port 6 via reciprocal s61 + s65 + s66 > 1.02.
            p_bad = os.path.join(tmp, "bad6.csv")
            with open(p_bad, "w", newline="", encoding="utf-8") as h:
                w = csv.DictWriter(h, fieldnames=cols)
                w.writeheader()
                row = {c: (-40.0 if c != "freq_ghz" else 5.0) for c in cols}
                row["s66_db"] = -3.0   # 0.501
                row["s65_db"] = -3.0   # 0.501
                row["s61_db"] = -6.0   # 0.251 -> sum = 1.253 > 1.02
                w.writerow(row)
                row2 = {c: (-40.0 if c != "freq_ghz" else 6.0) for c in cols}
                row2["s66_db"] = 0.5   # > 0 dB
                w.writerow(row2)
            res_bad = solver_status.read_results(p_bad)
            self.assertEqual(res_bad["more_power_out"], 2)
            self.assertEqual(res_bad["above_0db"], 1)
            self.assertEqual(res_bad["bad"], 2)

    def test_smith_plotting_and_tdr_support_6_and_8_ports(self):
        data = {"freq_ghz": [2.0, 5.0, 8.0], "combo_id": ["c1", "c1", "c1"], "solution_type": ["DrivenModal"] * 3}
        for i in range(1, 9):
            data[f"s{i}{i}_db"] = [-15.0 - i, -12.0 - i, -10.0 - i]
            data[f"s{i}{i}_deg"] = [10.0 * i, -20.0 * i, 5.0 * i]
        data["s87_db"] = [-1.2, -1.5, -1.8]
        data["s87_deg"] = [-45.0, -90.0, -135.0]
        df = pd.DataFrame(data)

        self.assertTrue(plotting.has_sparameters(df))
        self.assertEqual(smith.available_ports(df), [f"s{i}{i}" for i in range(1, 9)])
        self.assertIn("plotly", smith.smith_html(df, port="s88"))

        opts = {o["value"]: o["label"] for o in plotting.axis_options(df, [])}
        self.assertEqual(opts["s88_db"], "S88 (dB)")
        self.assertEqual(opts["s87_db"], "S87 (dB)")
        self.assertEqual(opts["s87_deg"], "S87 phase (deg)")
        self.assertEqual(plotting.label_for_column("s65_db", []), "S65 (dB)")
        html = plotting.figure_html(df, [], x="freq_ghz", y="s87_db", solution_type=DRIVEN_MODAL)
        self.assertIn('"mode":"lines"', html)

        # TDR discovers port_1..port_8 and ignores connector_load_a..h.
        fake_tdr_hfss = SimpleNamespace(
            excitation_names=[f"port_{i}:1" for i in range(8, 0, -1)]
            + [f"connector_load_{chr(ord('a') + i)}:1" for i in range(8)]
        )
        names, from_project = tdr.discover_port_names(fake_tdr_hfss)
        self.assertTrue(from_project)
        self.assertEqual(names, [f"port_{i}" for i in range(1, 9)])
        tdr_df = pd.DataFrame({
            "combo_id": ["c1", "c1"],
            "time_ns": [0.0, 0.5],
            **{tdr.tdr_column(p): [50.0, 51.0 + idx] for idx, p in enumerate(names)},
        })
        self.assertEqual(tdr.available_ports(tdr_df), names)
        self.assertIn("port_8", tdr.tdr_html(tdr_df))


# --- 4. chip_connections validation, CLI, stages, and webapp ----------

class TestChipConnectionsAndPipelineWiring(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        saved_runs = paths.RUNS_ROOT
        paths.RUNS_ROOT = tempfile.mkdtemp(prefix="runs_cc_")
        self.addCleanup(setattr, paths, "RUNS_ROOT", saved_runs)

    def test_validate_chip_connections_accepts_planar_and_rejects_crossing_or_invalid(self):
        # Valid specs
        self.assertIsNone(pipeline.validate_chip_connections(6, ""))
        self.assertIsNone(pipeline.validate_chip_connections(6, "none"))
        self.assertIsNone(pipeline.validate_chip_connections(6, "NONE"))
        self.assertIsNone(pipeline.validate_chip_connections(6, "1-2,3-4,5-6"))
        self.assertIsNone(pipeline.validate_chip_connections(8, "1-2,6-8"))
        self.assertIsNone(pipeline.validate_chip_connections(2, "1-2"))

        # Invalid syntax, range, duplicate, self-loop
        for port_count, bad in (
            (6, "1-2,"),
            (6, "abc"),
            (6, "1-1"),
            (6, "1-7"),
            (6, "0-2"),
            (6, "1-2,2-3"),
            (2, "1-3"),
            # Crossing chords on 6-port [1,3,4,2,6,5] and 8-port [1,5,6,3,4,8,7,2]
            (6, "1-6,3-5"),
            (8, "1-3,5-8"),
        ):
            err = pipeline.validate_chip_connections(port_count, bad)
            self.assertIsNotNone(err, f"expected rejection for port_count={port_count}, spec={bad!r}")

    def test_create_run_validates_chip_connections_before_creating_folders(self):
        before = set(os.listdir(paths.RUNS_ROOT))
        with self.assertRaises(ValueError):
            pipeline.create_run(
                [SweepParameter(name="pedestal_depth", values=[0.0])],
                {**pipeline.DEFAULT_ANALYSIS_SETTINGS, "solution_type": DRIVEN_MODAL,
                 "run_both": False, "chip_connections": "1-6,3-5"},
                {"port_count": 6.0},
            )
        self.assertEqual(set(os.listdir(paths.RUNS_ROOT)), before)

        run = pipeline.create_run(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            {**pipeline.DEFAULT_ANALYSIS_SETTINGS, "solution_type": DRIVEN_MODAL,
             "run_both": False, "chip_connections": "1-2,3-4,5-6"},
            {"port_count": 6.0},
        )
        self.assertEqual(run.analysis_settings["chip_connections"], "1-2,3-4,5-6")
        self.assertFalse(run.analysis_settings["skip_hfss"])

    def test_cli_parses_chip_connections(self):
        args = pipeline.parse_args(["--chip-connections", "1-2,3-4,5-6"])
        settings = pipeline.build_analysis_settings(args)
        self.assertEqual(settings["chip_connections"], "1-2,3-4,5-6")

    def test_altium_stage_forwards_chip_connections_when_accepted_by_signature(self):
        run = Run.create(
            [SweepParameter(name="pedestal_depth", values=[0.0])],
            {**pipeline.DEFAULT_ANALYSIS_SETTINGS, "solution_type": DRIVEN_MODAL,
             "run_both": False, "chip_connections": "1-2,6-8"},
            {"port_count": 8.0},
        )
        combo_id = next(iter(run.state["combos"]))
        seen = {}

        def fp_with_cc(values, materials=None, chip_connections=""):
            seen["fp"] = chip_connections
            return "fp-1"

        def gen_with_cc(combo_dir, values, materials=None, log=None, chip_connections=""):
            seen["gen"] = chip_connections
            return True, None

        stage = stages._AltiumStage(
            run, '"port_count" = 8\n"pedestal_depth" = 0\n',
            {"port_count": 8.0}, {}, lambda _m: None, chip_connections="1-2,6-8",
        )
        with mock.patch.object(altium_generation, "board_fingerprint", side_effect=fp_with_cc), \
                mock.patch.object(altium_generation, "generate_for_combo", side_effect=gen_with_cc):
            self.assertTrue(stage.build(combo_id))
        self.assertEqual(seen, {"fp": "1-2,6-8", "gen": "1-2,6-8"})

    def test_webapp_reads_and_validates_chip_connections(self):
        client = webapp.app.test_client()
        with mock.patch.object(webapp, "_start_pipeline_thread") as started:
            resp = client.post("/runs/new", data={
                "range_port_count": "6",
                "range_pedestal_depth": "0",
                "solution_type": EIGENMODE,
                "chip_connections": "1-2,3-4,5-6",
                "use_altium": "on",
            })
        self.assertEqual(resp.status_code, 302)
        started.assert_called_once()
        run = started.call_args[0][0]
        self.assertEqual(run.analysis_settings["chip_connections"], "1-2,3-4,5-6")
        self.assertFalse(run.analysis_settings["skip_hfss"])

        # Crossing chip_connections is rejected cleanly before starting a run.
        with mock.patch.object(webapp, "_start_pipeline_thread") as started_bad:
            resp_bad = client.post("/runs/new", data={
                "range_port_count": "6",
                "range_pedestal_depth": "0",
                "solution_type": DRIVEN_MODAL,
                "chip_connections": "1-6,3-5",
                "use_altium": "on",
            })
        self.assertEqual(resp_bad.status_code, 302)
        self.assertIn("error=", resp_bad.headers["Location"])
        started_bad.assert_not_called()


if __name__ == "__main__":
    unittest.main()

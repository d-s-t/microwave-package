"""Unit tests for AEDT build-flow speedups across model_builder, screws,
copper_geometry, and driven ports.

Run: python -m unittest tests.test_aedt_build_speedups
"""
from __future__ import annotations

import logging
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from microwave_package.design import copper_geometry as cg, pcb_outline as po, smp
from microwave_package.hfss import model_builder
from microwave_package.hfss.driven import ports


class _CloneCapableConnectorBody:
    """Tracks X/Y rotations, translations, and material assignments."""

    def __init__(self, name: str, bbox, owner=None):
        self._name = name
        self._owner = owner
        self.bounding_box = list(bbox)
        self.material_name = None
        self.solve_inside = True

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
        return [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]

    def _set_from_corners(self, pts):
        self.bounding_box = [
            min(p[0] for p in pts), min(p[1] for p in pts), min(p[2] for p in pts),
            max(p[0] for p in pts), max(p[1] for p in pts), max(p[2] for p in pts),
        ]

    def rotate(self, axis: str, angle: float):
        import math
        rad = math.radians(float(angle))
        c, s = math.cos(rad), math.sin(rad)
        out = []
        for x, y, z in self._corners():
            if axis == "X":
                out.append((x, y * c - z * s, y * s + z * c))
            elif axis == "Y":
                out.append((x * c + z * s, y, -x * s + z * c))
            else:
                raise ValueError(axis)
        self._set_from_corners(out)

    def move(self, vector):
        dx, dy, dz = (float(v) for v in vector)
        x0, y0, z0, x1, y1, z1 = self.bounding_box
        self.bounding_box = [x0 + dx, y0 + dy, z0 + dz, x1 + dx, y1 + dy, z1 + dz]


class _CloneCapableConnectorModeler:
    _IMPORT_BOXES = {
        "center": [-3.30, -0.40, 0.0, 0.45, 0.40, 5.10],
        "dielectric": [-2.20, -2.20, 0.2, 2.20, 2.20, 1.80],
        "outer": [-2.50, -2.50, 0.0, 2.50, 2.50, 5.50],
    }

    def __init__(self, *, allow_dup=True):
        self._objects = {}
        self.imports = []
        self.duplicates = []
        self._n = 0
        if not allow_dup:
            self.duplicate_along_line = None

    @property
    def object_names(self):
        return list(self._objects.keys())

    def __getitem__(self, name):
        return self._objects[name]

    def import_3d_cad(self, path, **_kwargs):
        self.imports.append(path)
        self._n += 1
        suffix = f"_{self._n}" if self._n > 1 else ""
        for part, bbox in self._IMPORT_BOXES.items():
            raw = f"SMP_{part}_conductor{suffix}" if part != "dielectric" else f"SMP_dielectric{suffix}"
            self._objects[raw] = _CloneCapableConnectorBody(raw, bbox, owner=self)
        return True

    def duplicate_along_line(self, assignment, vector, clones=2, attach=False,
                             duplicate_assignment=True, **_kwargs):
        self.duplicates.append((list(assignment), list(vector), clones, attach))
        dx, dy, dz = (float(v) for v in vector)
        self._n += 1
        added = []
        for name in assignment:
            src = self._objects[name]
            x0, y0, z0, x1, y1, z1 = src.bounding_box
            clone_name = f"{name}_{self._n}"
            body = _CloneCapableConnectorBody(
                clone_name, [x0 + dx, y0 + dy, z0 + dz, x1 + dx, y1 + dy, z1 + dz], owner=self,
            )
            body.material_name = src.material_name
            body.solve_inside = src.solve_inside
            self._objects[clone_name] = body
            added.append(clone_name)
        return True, added

    def rotate(self, assignment, axis, angle):
        for name in assignment:
            self._objects[name].rotate(axis, angle)
        return True

    def move(self, assignment, vector):
        for name in assignment:
            self._objects[name].move(vector)
        return True


class TestConnectorCloning(unittest.TestCase):
    def setUp(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)

    def _run_place(self, port_count: int, *, allow_dup: bool):
        modeler = _CloneCapableConnectorModeler(allow_dup=allow_dup)
        hfss = SimpleNamespace(
            modeler=modeler,
            materials=SimpleNamespace(exists_material=lambda _n: True),
        )
        values = {
            "port_count": float(port_count),
            "port_pitch": 8.0,
            "pcb_length": 50.0,
            "pcb_side": 50.0 if port_count > 2 else 25.0,
            "port_space": 6.0,
        }
        frame = cg.Frame(x_offset=values["pcb_length"] / 2.0, z_offset=values["pcb_side"] / 2.0)
        placed = model_builder.place_connectors(
            hfss, frame, board_top=1.543,
            half_length=values["pcb_length"] / 2.0,
            port_space=values["port_space"],
            count=port_count, log=lambda _m: None,
            values=values, half_side=values["pcb_side"] / 2.0,
        )
        return hfss, placed

    def test_place_connectors_imports_once_and_matches_per_port_import_exactly(self):
        for port_count in (2, 6, 8):
            hfss_cloned, placed_cloned = self._run_place(port_count, allow_dup=True)
            hfss_direct, placed_direct = self._run_place(port_count, allow_dup=False)

            self.assertEqual(len(hfss_cloned.modeler.imports), 1)
            self.assertEqual(len(hfss_cloned.modeler.duplicates), port_count - 1)
            self.assertEqual(len(hfss_direct.modeler.imports), port_count)
            self.assertEqual(placed_cloned, placed_direct)

            for name in placed_direct:
                c_body = hfss_cloned.modeler[name]
                d_body = hfss_direct.modeler[name]
                for a, b in zip(c_body.bounding_box, d_body.bounding_box):
                    self.assertAlmostEqual(a, b, places=6, msg=f"{port_count}-port {name}")
                self.assertEqual(c_body.material_name, d_body.material_name)
                self.assertEqual(c_body.solve_inside, d_body.solve_inside)


class TestBuildLayoutSkipsViaFacesLogging(unittest.TestCase):
    def test_build_layout_never_queries_faces_on_via_bodies(self):
        class ViaFaceTrap:
            def __init__(self, name):
                self.name = name
                self.volume = 1.0
                self.bounding_box = [0.0, 0.0, 0.0, 1.0, 0.5, 1.0]
                self.solve_inside = False

            @property
            def faces(self):
                if "via" in self.name:
                    raise AssertionError(f"expensive .faces accessed on {self.name}")
                return [1, 2]

        class RecordingModeler:
            def __init__(self):
                self._objs = {
                    "box": ViaFaceTrap("box"),
                    "lid_inside": ViaFaceTrap("lid_inside"),
                    "pcb_copper_top": ViaFaceTrap("pcb_copper_top"),
                    "pcb_vias": ViaFaceTrap("pcb_vias"),
                    "pcb_vias_2": ViaFaceTrap("pcb_vias_2"),
                }
                self._objs["box"].bounding_box = [0.0, 0.0, 0.0, 52.0, 6.0, 27.0]
                self._objs["lid_inside"].bounding_box = [0.0, 3.4, 0.0, 52.0, 4.9, 27.0]
                self.solid_objects = [self._objs["box"], self._objs["lid_inside"]]
                self.oeditor = SimpleNamespace(GetObjectsInGroup=lambda _g: [])

            @property
            def object_names(self):
                return list(self._objs)

            def __getitem__(self, name):
                return self._objs[name]

            def create_box(self, origin, sizes, **_kw):
                b = ViaFaceTrap("vacuum")
                b.bounding_box = [origin[0], origin[1], origin[2],
                                  origin[0] + sizes[0], origin[1] + sizes[1], origin[2] + sizes[2]]
                self._objs["vacuum"] = b
                return b

            def move(self, _names, _vec):
                return True

        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "copper.txt"), "w", encoding="utf-8") as f:
                f.write("board=package\nvia|0|0|0.3|0.15\n")
            logs = []
            hfss = SimpleNamespace(modeler=RecordingModeler())
            dims = '"pcb_length" = 50\n"pcb_side" = 25\n"pcb_width" = 0.508\n"no_chip" = 1\n"screws_on" = 0\n'
            with mock.patch.object(model_builder, "clip_to_outline"), \
                 mock.patch.object(cg, "build_substrates", return_value=["pcb_substrate"]), \
                 mock.patch.object(cg, "build", return_value={
                     "pcb_copper_top": ["pcb_copper_top"],
                     "pcb_vias": ["pcb_vias", "pcb_vias_2"],
                 }), \
                 mock.patch.object(cg, "clear_cavity_area"), \
                 mock.patch.object(model_builder, "place_connectors", return_value=[]):
                model_builder.build_layout(hfss, tmp, dims, ["lid_inside"], log=logs.append)

            self.assertTrue(any("2 via body/bodies (pcb_vias..pcb_vias_2)" in m for m in logs))


class TestLaunchWavePortsMultiBlockVias(unittest.TestCase):
    def test_subtracts_only_overlapping_via_blocks_and_matches_all_pcb_vias_names(self):
        values = {
            "port_count": 2.0,
            "pcb_length": 50.0,
            "pcb_side": 25.0,
            "port_space": 6.0,
            "cpw_trace_width": 0.48,
            "pcb_width": 0.508,
            "copper_thickness": 0.035,
            "route_clearence": 0.3,
        }
        layout = SimpleNamespace(
            frame=cg.Frame(x_offset=25.0, z_offset=12.5),
            stack=cg.Stack(pcb_bottom=1.0, pcb_top=1.508, chip_bottom=1.0, chip_top=1.508,
                           copper_thickness=0.035, chip_metal_thickness=0.0002),
            values=values,
        )
        anchors = ports._launch_anchors(layout, ports.LAUNCH_PORT_SPECS[ports.LAUNCH_STYLE_WAVE_12P6])
        p1_x = layout.frame.point(anchors[0][2], anchors[0][3], 0.0)[0]
        p2_x = layout.frame.point(anchors[1][2], anchors[1][3], 0.0)[0]

        class Modeler:
            def __init__(self):
                self._objs = {
                    "vacuum": SimpleNamespace(bounding_box=[0, 0, 0, 50, 5, 25], faces=[]),
                    "pcb_substrate": SimpleNamespace(bounding_box=[0, 1, 0, 50, 1.508, 25], faces=[]),
                    "pcb_copper_top": SimpleNamespace(bounding_box=[0, 1.508, 0, 50, 1.543, 25], faces=[]),
                    "pcb_vias": SimpleNamespace(bounding_box=[p1_x - 0.5, 1.0, 11.5, p1_x + 0.5, 1.508, 13.5], faces=[]),
                    "pcb_vias_2": SimpleNamespace(bounding_box=[20.0, 1.0, 20.0, 24.0, 1.508, 24.0], faces=[]),
                    "pcb_vias_3": SimpleNamespace(bounding_box=[p2_x - 0.5, 1.0, 11.5, p2_x + 0.5, 1.508, 13.5], faces=[]),
                }
                self.object_names = list(self._objs)
                self.subtractions = []

            def __getitem__(self, name):
                return self._objs[name]

            def create_box(self, origin, sizes, name, material=None):
                bbox = [origin[0], origin[1], origin[2],
                        origin[0] + sizes[0], origin[1] + sizes[1], origin[2] + sizes[2]]
                body = SimpleNamespace(name=name, bounding_box=bbox, material=material, solve_inside=False)
                self._objs[name] = body
                self.object_names.append(name)
                return body

            def subtract(self, blank, tools, keep_originals=True):
                self.subtractions.append((blank, list(tools), keep_originals))
                return True

            def create_rectangle(self, orientation, origin, sizes, name):
                return SimpleNamespace(name=name)

        hfss = SimpleNamespace(modeler=Modeler(), wave_port=lambda **_kw: True)
        names = ports._launch_ports(
            hfss, layout, 50.0, {"launch_port_style": ports.LAUNCH_STYLE_WAVE_12P6}, log=lambda _m: None,
        )
        self.assertEqual(names, ["port_1", "port_2"])
        cap1_tools = next(t for b, t, _ in hfss.modeler.subtractions if b == "port_1_cap")
        cap2_tools = next(t for b, t, _ in hfss.modeler.subtractions if b == "port_2_cap")
        self.assertIn("pcb_vias", cap1_tools)
        self.assertNotIn("pcb_vias_2", cap1_tools)
        self.assertNotIn("pcb_vias_3", cap1_tools)
        self.assertIn("pcb_vias_3", cap2_tools)
        self.assertNotIn("pcb_vias_2", cap2_tools)
        self.assertNotIn("pcb_vias", cap2_tools)


class TestRoundedCornerViaFalsePositive(unittest.TestCase):
    def test_realistic_corner_vias_do_not_trigger_clip_to_outline_while_planes_do(self):
        # Mimic real boards: vias sit inside the 1 mm corner square but >0.25 mm clear of the arc,
        # while the rounded ground plane reaches the corner square (where 5 nm ExportCopper rounding
        # can protrude past the exact SolidWorks box cavity arc) and must still be clipped.
        hl, hs, r = 25.0, 12.5, 1.0
        vias = [
            cg.Via(24.0, 11.863, 0.3, 0.15),
            cg.Via(-24.0, 11.863, 0.3, 0.15),
            cg.Via(24.0, -11.863, 0.3, 0.15),
            cg.Via(-24.0, -11.863, 0.3, 0.15),
        ]
        # Quantized 5-decimal-place rounded plane (as ExportCopper writes it).
        pts = tuple((round(u, 5), round(v, 5)) for u, v in po.outline_points(hl, hs, r, steps=8))
        board = cg.BoardCopper(
            name="package",
            vias=vias,
            regions=[cg.Region("top", pts)],
        )
        self.assertEqual(cg.copper_reaching_corners(board, hl, hs, r), (True, False))


if __name__ == "__main__":
    unittest.main()

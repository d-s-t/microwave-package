"""Line-impedance check of the die's CPW, driven from Python on this PC's AEDT (no worker queue):
for each (pedestal depth, gap) build the section like the pipeline does (hfss/line/build.py), solve it and
append the mean Zo over the band to chip_gap_study/results.jsonl.

python chip_gap_study.py --depths 0.5 1 2 --gaps 0.105 0.12 0.135 [--half-width 1.5] [--tag base]
Nothing outside .ai_agent/local/chip_gap_study is written. Combinations already in results.jsonl are skipped."""
import argparse, json, os, sys, time, traceback
sys.path.insert(0, "D:/microwave-package")
from microwave_package.design import equations as eq
from microwave_package.hfss import model_builder, registry
from microwave_package.hfss.line import build, impedance
from microwave_package.hfss.driven import results as driven_results

ap = argparse.ArgumentParser()
ap.add_argument("--depths", nargs="+", type=float, required=True)
ap.add_argument("--gaps", nargs="+", type=float, required=True)
ap.add_argument("--half-width", type=float, default=1.5)
ap.add_argument("--length", type=float, default=2.0)
ap.add_argument("--tag", default="base")
ap.add_argument("--graphical", action="store_true")
args = ap.parse_args()

ROOT = "D:/microwave-package/.ai_agent/local/chip_gap_study"
RESULTS = os.path.join(ROOT, "results.jsonl")
content0 = open("D:/microwave-package/base_parts/default.txt", encoding="utf-8-sig").read()
materials = {"mat_box": "aluminum", "mat_pcb": "Rogers TMM 10i (tm)", "mat_chip": "silicon", "mat_vacuum": "vacuum",
             "perfect_e_box": True, "box_conductivity": 1e8, "mat_conductor_pcb": "copper",
             "mat_conductor_chip": "niobium", "perfect_e_conductors": True, "mat_wirebond": "aluminum",
             "include_wirebonds": True}


def settings_for(gap):
    return {"which_line": "chip", "section_length_mm": args.length, "section_half_width_mm": args.half_width,
            "line_gap_mm": gap, "line_f_start_ghz": 1.0, "line_f_stop_ghz": 20.0, "line_points": 53,
            "line_delta_s": 0.02, "line_z0_ohm": 50.0, "line_tolerance_ohm": 2.5, "line_port_ohm": 50.0,
            "line_modes": 1, "max_passes": 99, "min_passes": 3, "min_converged": 2, "materials": materials}


def done():
    try:
        return {(r["tag"], r["depth"], r["gap"]) for r in map(json.loads, open(RESULTS))}
    except OSError:
        return set()


from ansys.aedt.core import Hfss
for depth in args.depths:
    for gap in args.gaps:
        if (args.tag, depth, gap) in done():
            print("skip", depth, gap); continue
        name = f"{args.tag}_d{depth:g}_g{gap:g}"
        folder = os.path.join(ROOT, name); os.makedirs(folder, exist_ok=True)
        content = eq.set_parameter(content0, "pedestal_depth", depth)
        settings = settings_for(gap)
        t0 = time.time(); row = {"tag": args.tag, "depth": depth, "gap": gap, "half_width": args.half_width,
                                 "length": args.length}
        hfss = None
        try:
            hfss = Hfss(project=os.path.join(folder, name + ".aedt"), version="2025.2", solution_type="Modal",
                        new_desktop=False, student_version=True, non_graphical=not args.graphical, remove_lock=True)
            hfss.change_material_override(True)
            model_builder._pin_mesher(hfss, print)
            if hfss.modeler.object_names:
                hfss.modeler.delete(hfss.modeler.object_names)
            build.build_model(hfss, name, folder, content, None, settings, log=print)
            hfss.save_project()
            hfss.analyze_setup(build.SETUP_NAME)
            setup = hfss.get_setup(build.SETUP_NAME)
            rows = driven_results.get_sparameter_results(hfss, setup, print)
            rows = impedance.derive_rows(rows, z_ref=50.0)
            verdict = impedance.evaluate(rows, 50.0, 2.5)
            row.update({k: verdict.get(k) for k in ("mean_ohm", "min_ohm", "max_ohm", "points")})
            row["freq_ghz"] = [r["freq_ghz"] for r in rows]; row["z0"] = [r.get("z0_ohm") for r in rows]
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"; traceback.print_exc()
        finally:
            if hfss is not None:
                try:
                    hfss.save_project(); hfss.release_desktop(close_projects=True, close_desktop=False)
                except Exception:
                    pass
        row["seconds"] = round(time.time() - t0)
        with open(RESULTS, "a") as h:
            h.write(json.dumps(row) + "\n")
        print("DONE", name, row.get("mean_ohm"), row.get("error"), row["seconds"], "s", flush=True)

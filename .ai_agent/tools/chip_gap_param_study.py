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
ap.add_argument("--depth", type=float, default=0.5)
ap.add_argument("--materials", nargs="+", default=["silicon"])
ap.add_argument("--heights", nargs="+", type=float, default=[0.381, 0.55])
ap.add_argument("--traces", nargs="+", type=float, default=[0.1, 0.2, 0.3])
ap.add_argument("--rel-gaps", nargs="+", type=float, default=[0.85, 1.0, 1.15])
ap.add_argument("--covers", nargs="+", type=float, default=[0.3])
ap.add_argument("--sinh", action="store_true")
ap.add_argument("--half-width", type=float, default=1.5)
ap.add_argument("--length", type=float, default=2.0)
ap.add_argument("--tag", default="base")
ap.add_argument("--graphical", action="store_true")
args = ap.parse_args()

ROOT = "D:/microwave-package/.ai_agent/local/chip_gap_study"
ROOT = ROOT + "/param_study"
os.makedirs(ROOT, exist_ok=True)
RESULTS = os.path.join(ROOT, "results.jsonl")
from microwave_package.design import cpw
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
        return {(r["tag"], r["mat"], r["height"], r["trace"], r["gap"], r.get("cover", 0.3)) for r in map(json.loads, open(RESULTS))}
    except OSError:
        return set()


from ansys.aedt.core import Hfss
import itertools
import math
_r = cpw._k_ratio


def sinh_z(w, g, h, d, er, cov):
    a = w / 2; b = a + g
    kt = lambda H: math.tanh(math.pi * a / 2 / H) / math.tanh(math.pi * b / 2 / H)
    ks = math.sinh(math.pi * a / 2 / h) / math.sinh(math.pi * b / 2 / h)
    top = _r(kt(cov)); low = _r(kt(h + d)); lay = (er - 1) * _r(ks)
    return 376.7303 / (2 * math.sqrt((top + low + lay) * (top + low)))


def sinh_gap(w, h, d, er, cov):
    lo, hi = 1e-3, 0.8
    for _ in range(60):
        m = (lo + hi) / 2
        if sinh_z(w, m, h, d, er, cov) < 50: lo = m
        else: hi = m
    return m


for mat, hgt, trace, cover in itertools.product(args.materials, args.heights, args.traces, args.covers):
    eps = cpw.permittivity_of(mat)
    g0 = cpw.solve_gap_for_z0(trace_width=trace, substrate_height=hgt, eps_r=eps, z0=50.0 / cpw.CHIP_HFSS_IMPEDANCE_FACTOR, conductor_thickness=0.0002)
    depth = args.depth
    if args.sinh:
        g0 = sinh_gap(trace, hgt, depth, eps, cover)
    for rel in args.rel_gaps:
        gap = round(g0 * rel, 5)
        materials["mat_chip"] = mat
        if (args.tag, mat, hgt, trace, gap, cover) in done():
            print("skip", depth, gap); continue
        name = f"{args.tag}_c{cover:g}_d{depth:g}_p_{mat.split()[0].replace('(','')}_h{hgt:g}_w{trace:g}_g{gap*1000:.0f}"
        folder = os.path.join(ROOT, name); os.makedirs(folder, exist_ok=True)
        content = eq.set_parameter(content0, "pedestal_depth", depth)
        content = eq.set_parameter(content, "chip_width", hgt)
        content = eq.set_parameter(content, "chip_trace_width", trace)
        content = eq.set_parameter(content, "route_clearence", cover)
        settings = settings_for(gap); settings["materials"] = dict(materials)
        t0 = time.time(); row = {"tag": args.tag, "mat": mat, "eps_r": eps, "height": hgt, "trace": trace, "g_analytic_openfactor": g0, "depth": depth, "cover": cover, "gap": gap, "half_width": args.half_width,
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

"""Open a run's HFSS model in AEDT (graphical), hide the box and show the PCB on the XZ plane.

Usage: python show_pcb.py RUN_ID [--hide box ...] [--probe]
Connects to an already open AEDT session when there is one (new_desktop=False), else starts one.
The student version is used, as in the pipeline. Nothing is saved or solved.
"""
import argparse, glob, os, sys
from ansys.aedt.core import Hfss

ap = argparse.ArgumentParser()
ap.add_argument("run")
ap.add_argument("--hide", nargs="*", default=["box"])
ap.add_argument("--view", default="front")
ap.add_argument("--w", type=int, default=0)
ap.add_argument("--h", type=int, default=0)
ap.add_argument("--tag", default="")
ap.add_argument("--probe", action="store_true")
args = ap.parse_args()

folder = os.path.join("D:/microwave-package/runs", args.run, "models", "default")
project = glob.glob(os.path.join(folder, "*.aedt"))[0]
hfss = Hfss(project=project, version="2025.2", new_desktop=False, student_version=True,
            non_graphical=False, remove_lock=True)
names = list(hfss.modeler.object_names)
print("objects:", names)
if args.probe:
    sys.exit()
hidden = [n for n in args.hide if n in names]
for n in hidden:  # hidden in the AEDT view: fully transparent (the scripting API has no "hide" call); nothing is saved
    hfss.modeler[n].transparency = 1.0
print("hidden:", hidden)
try:  # look down the Y axis, so the board (which lies in the XZ plane) is seen face-on
    hfss.modeler.oeditor.SetTopDownViewDirectionForActiveView("+Y")
except Exception as exc:  # noqa: BLE001
    print("view direction not set:", exc)
hfss.modeler.fit_all()
out = os.path.join("D:/microwave-package/reports/images", args.run + "_pcb_xz_" + args.view + args.tag + ".png")
hfss.post.export_model_picture(full_name=out, orientation=args.view, selections=[n for n in names if n not in hidden], show_axis=True, show_grid=False, show_ruler=True, width=args.w, height=args.h)
print("picture:", out)

"""Create the 4th TDR run: the settings of run_20261120_162927 plus vias_off (2026-11-22)."""
import json, sys, urllib.parse, urllib.request
sys.path.insert(0, "D:/microwave-package")
from microwave_package.design import parameter_meta as pm
src = json.load(open("D:/microwave-package/runs/run_20261120_162927/run_config.json", encoding="utf-8"))
a = src["analysis_settings"]
pairs = [("label", "long trace for TDR - no chip, no vias")]
for k, v in a.items():
    if k in ("materials", "use_altium", "student_version", "graphical", "run_both"):
        continue
    pairs.append((k, "" if v is None else str(v)))
for k, v in a["materials"].items():
    if isinstance(v, bool):
        if v: pairs.append((k, "on"))
    else:
        pairs.append((k, str(v)))
for k in ("use_altium", "student_version"):
    if a.get(k): pairs.append((k, "on"))
bools = pm.BOOLEAN_PARAMETERS
for name, val in src["parameter_defaults"].items():
    if name in ("no_chip", "screws_on", "vents_on"):
        if val > 0.5: pairs.append((name, "1"))
    elif name not in bools:
        pairs.append((f"range_{name}", f"{pm.to_display(name, val):g}"))
pairs.append(("vias_off", "1"))
if "--dry" in sys.argv:
    print(pairs); sys.exit()
req = urllib.request.Request("http://127.0.0.1:5000/runs/new", data=urllib.parse.urlencode(pairs).encode(), method="POST")
with urllib.request.urlopen(req, timeout=180) as r:
    print(r.geturl())

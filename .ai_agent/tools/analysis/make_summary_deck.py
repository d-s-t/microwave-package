"""Build summary_PI_2026-10-29.pptx: the short summary of the simulations (the long version is progress_PI_2026-10-29.pptx).

    python .ai_agent/tools/analysis/make_summary_deck.py

Uses the system Python (matplotlib, python-pptx, numpy, scipy). It reuses the helpers, colours and data
loaders of make_progress_deck.py (imported, not copied), so both decks read the same run files.

Reads (read-only): runs/<id>/models/default/results.csv, launch_summary.json, run_config.json, AEDT project
material entries; .ai_agent/tools/analysis/progress_runs.json, launch_runs.json; figures/*.png.
Writes: summary_PI_2026-10-29.pptx and copies of the CSVs used under data/ (as the progress deck does).

Rules of this deck: a number that is not computed here or quoted from a named file does not appear;
anything that needs a number we do not have is a PLACEHOLDER; anything resting on runs C2 or C3 carries the
PROVISIONAL tag.
"""

import csv
import json
import re
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.util import Inches, Pt

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import make_progress_deck as P  # noqa: E402  (helpers, colours, loaders; its build() does not run on import)
import notch_analysis as NA  # noqa: E402  (the dip fit used on slide 8)
import pole_fit as PF  # noqa: E402  (pole, width and port coupling of the 6.8-6.9 GHz resonances, slides 8 and 21)
import eigen_loss_compare as EL  # noqa: E402  (mode lists of eigenmode runs and the wall-loss rule, slide 24)

P.DATE_TAG = ""
OUT = HERE / "summary_PI_2026-10-29.pptx"
FIG = HERE / "figures"
RUNS = P.REPO / "runs"

GREEN = RGBColor(0x2F, 0x9E, 0x44)
AMBER_TAG = RGBColor(0xF2, 0xA5, 0x41)
GREY_FILL = RGBColor(0xF2, 0xF2, 0xF2)
GREY_LINE = RGBColor(0x8A, 0x8F, 0x98)
PROV_TEXT = "PROVISIONAL (sweep did not converge, see slide 11)"
DATE = "2026-10-29"
EIGEN_RUN = "run_20261102_150449"   # eigenmode, TMM 10i bare board, flat floor, 50 ohm connector loads (10 modes)
DIE_WINDOW_RUN = "run_20261102_122404_fine2"   # 0.5 MHz window of the flat-floor chip run around the 6.84 GHz die mode
FLAT_CHIP_RUN = "run_20261102_122404"          # RO3003, chip, flat floor, fine grid
LINE_CHECK_RUN = "run_20261102_154045"         # die-line impedance, one run, five recess depths
DEPTH_RUNS = {"0.2": "run_20261102_144226", "0.3": "run_20261102_144657", "0.4": "run_20261102_145057", "0.5": "run_20261030_023845"}   # RO3003, chip, square recess
WINDOW_928_RUN = "run_20261030_023845_fine3"   # 0.5 MHz window 9.26-9.30 GHz of the RO3003 chip run with the 0.5 mm square recess (run 14)
FIELD_6843 = {"flat": "run_20261102_122404_field1", "recess": "run_20261030_023845_field2"}   # field exports at 6.843 GHz of runs 36 and 14
FIELD_6898_RUN = "run_20261025_142208_field2"  # field export at 6.8977 GHz of run 2 (TMM 10i bare board)
E7_LOSSY_RUN, E7_PEC_RUN = "run_20261108_131003", "run_20261108_132434"   # chip line as a resonator, box of 1e6 S/m and perfect-E box; flat floor and 0.5 mm recess
E6_RUN = "run_20261108_134946"                 # eigenmode of the five RO3003 chip designs (flat floor, square recess 0.2-0.5 mm): silicon die, wirebonds, perfect-E box, 50 ohm loads
T1_RUN, T2_RUN = "run_20261108_140756", "run_20261108_141226"   # RO3003, chip, square recess 0.5 mm on 0.254 mm (trace 0.4) and 0.508 mm (trace 0.5) boards, fine
E10C_RUN = "run_20261109_143923"   # eigenmodes of the T3 design (0.508 mm board, blind pocket, bottom plane kept): settings of run 55
L13_RUN = "run_20261109_144323"   # launch-only study, RO3003 on a 0.508 mm board, trace 0.5 mm
N14_RUN = "run_20261109_143523_fine1"   # fine window 6.6-7.2 GHz (4 MHz steps) of run 61
N15_RUN = "run_20261109_143523_fine2"   # fine window 8.8-9.4 GHz (4 MHz steps) of run 61: the notch at 9.03 GHz
FIELD1_RUN = "run_20261109_143523_field1"   # field export of run 61 at 9.05 GHz
FIELD2_RUN = "run_20261109_143523_field2"   # field export of run 61 at 9.027 GHz, the centre of the notch
A2W_RUN = "run_20261109_143523_fine3"   # fine window 8.8-9.4 GHz of run 61's design with the bottom copper cut away under the die (built before PR 124)
A2L_RUN = "run_20261109_143523_fine4"   # the same, 6.6-7.2 GHz
TMM1_RUN = "run_20261109_144353"   # TMM 10i on the 0.381 mm board, chip, square recess 0.5 mm, trace 0.2 mm, fine: the repeat of run 10 (adaptive passes stopped at 4.4 % against 2 %; the sweep converged and is passive)
T3_RUN = "run_20261109_143523"   # T2 repeated with the model fix (PR #124): the bottom copper plane kept under the blind pocket, 0.508 mm board, trace 0.5 mm, fine
E8A_RUN, E8B_RUN = "run_20261108_165143", "run_20261108_170213"  # as E7a (box 1e6 S/m, sapphire die, no wirebonds): square recess 1, 2, 3 mm / circle recess 0.5 mm, from 8.5 GHz
E8C_RUN = "run_20261109_113821"  # the perfect-wall counterpart of E8A_RUN (box walls perfect E): square recess 1, 2, 3 mm, from 8.5 GHz


def band_mean(rid, key, lo=5.0, hi=9.0):
    """Mean S11 or S21 (dB) of a run over the closed band lo-hi GHz (the target band is 5-9 GHz)."""
    d = P.load_results(rid)
    m = (d["freq_ghz"] >= lo - 1e-9) & (d["freq_ghz"] <= hi + 1e-9)
    return float(d[key][m].mean())


def die_line_z0(depth, lo=5.0, hi=9.0):
    """Mean |Z0| (ohm) of the chip's line over lo-hi GHz at one recess depth of the line-check run."""
    with open(RUNS / LINE_CHECK_RUN / "models" / f"pedestal_depth-{depth}" / "results.csv", newline="", encoding="utf-8") as fh:
        vals = [float(r["z0_abs_ohm"]) for r in csv.DictReader(fh) if r["z0_abs_ohm"] and lo <= float(r["freq_ghz"]) <= hi]
    return sum(vals) / len(vals)


# ---------- small helpers for this deck ----------

def tag(slide, x, y, label, fill, color=P.WHITE, w=None):
    """A small rounded label, e.g. DONE, PENDING, PROVISIONAL."""
    w = w or (0.13 * len(label) + 0.35)
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(0.3))
    shape.name = f"Tag {label[:12]}"
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.fill.background()
    tf = shape.text_frame
    tf.margin_left = tf.margin_right = Inches(0.06)
    tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = label
    r.font.size = Pt(11)
    r.font.bold = True
    r.font.name = P.FONT
    r.font.color.rgb = color
    return shape


def done_tag(slide, x, y):
    return tag(slide, x, y, "DONE", GREEN)


def pending_tag(slide, x, y):
    return tag(slide, x, y, "PENDING", AMBER_TAG, color=P.INK)


def provisional_tag(slide, x, y):
    return tag(slide, x, y, PROV_TEXT, AMBER_TAG, color=P.INK, w=4.9)


def placeholder(slide, x, y, w, h, what, source):
    """Dashed grey box with an amber PENDING tag at its top-left: what goes there, and where it comes from."""
    box = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    box.name = "Placeholder"
    box.fill.solid()
    box.fill.fore_color.rgb = GREY_FILL
    box.line.color.rgb = GREY_LINE
    box.line.width = Pt(1.25)
    box.line.dash_style = MSO_LINE_DASH_STYLE.DASH
    pending_tag(slide, x + 0.15, y + 0.12)
    text = slide.shapes.add_textbox(Inches(x + 0.15), Inches(y + 0.45), Inches(w - 0.3), Inches(h - 0.5))
    text.name = "Placeholder text"
    tf = text.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = 0
    p = tf.paragraphs[0]
    r = p.add_run()
    r.text = what
    r.font.size = Pt(13)
    r.font.bold = True
    r.font.name = P.FONT
    r.font.color.rgb = P.INK
    p2 = tf.add_paragraph()
    p2.space_before = Pt(4)
    r2 = p2.add_run()
    r2.text = f"Comes from: {source}"
    r2.font.size = Pt(12)
    r2.font.italic = True
    r2.font.name = P.FONT
    r2.font.color.rgb = P.MUTED


def status_row(slide, y, tags, body, prov=False, h=0.82):
    """One line of slide 2: its status tags stacked on the left, the statement on the right."""
    ty = y + 0.05
    for lab in tags:
        if lab == "DONE":
            done_tag(slide, 0.6, ty)
        else:
            pending_tag(slide, 0.6, ty)
        ty += 0.36
    text = P.text(slide, 2.15, y, 10.6, h - 0.1, [body], size=15, name="Statement", space=0)
    if prov:
        provisional_tag(slide, 2.15, y + h - 0.38)
    return y + h


notes = P.notes


def neg(v, digits=1):
    """A number with a true minus sign: the ASCII hyphen lets a line break after it."""
    return f"{v:.{digits}f}".replace("-", "−")


# ---------- data (all computed here or read from the named files) ----------

def chip_check_results():
    """Chip minus bare for the three pairs in progress_runs.json, checked against the printed values."""
    out = {}
    for p in P.CFG["chip_pairs"]:
        if p["status"] != "ok":
            continue
        res = P.chip_pair(p)
        P.check_chip(p["tag"], res)
        out[p["tag"]] = res
    return out


def scan_runs():
    """Every run folder with S-parameter results: points above 0 dB, non-passive points, largest values."""
    rows = []
    for csv_path in sorted(RUNS.glob("run_*/models/*/results.csv")):
        with open(csv_path, encoding="utf-8") as fh:
            header = fh.readline()
            if "s11_db" not in header:
                continue
            fh.seek(0)
            data = list(csv.DictReader(fh))
        f = np.array([float(r["freq_ghz"]) for r in data])
        a = np.array([[float(r[k]) for k in ("s11_db", "s21_db", "s22_db", "s12_db")] for r in data])
        s = 10 ** (a / 20)
        passive_bad = np.maximum(s[:, 0] ** 2 + s[:, 1] ** 2, s[:, 3] ** 2 + s[:, 2] ** 2) > P.PASSIVE_TOL
        above0 = a.max(axis=1) > 0
        rows.append({
            "run": csv_path.parents[2].name, "n": len(f),
            "above0": int(above0.sum()), "f_above0": (float(f[above0].min()), float(f[above0].max())) if above0.any() else None,
            "nonpassive": int(passive_bad.sum()),
            "max11": float(a[:, 0].max()), "max21": float(a[:, 1].max()),
        })
    return rows


def profile_of(rid):
    """HFSS solver profile of a run: distinct basis points, last adaptive pass's Max Mag. Delta S (%), S-matrix error range (%)."""
    path = sorted(RUNS.glob(f"{rid}/models/default/*.aedtresults/*.results/*.profile"))[0]
    text = path.read_text(encoding="utf-8", errors="replace")
    errs = [float(x) for x in re.findall(r"S Matrix Error =\s*([0-9.]+)%", text)]
    deltas = [float(x) for x in re.findall(r"Max Mag\. Delta S\\', ([0-9.]+)", text)]
    return {"basis": len({int(x) for x in re.findall(r"Basis Element # (\d+)", text)}),
            "last_delta": 100 * deltas[-1], "err": (min(errs), max(errs))}


def dip_metrics(rid, lo=6.85, hi=6.95):
    """Lowest S21 in the window, and the median S21 around it (outside +-0.01 GHz) for the depth below its surroundings."""
    d = P.load_results(rid)
    f, s = d["freq_ghz"], d["s21_db"]
    m = (f >= lo) & (f <= hi)
    i = np.argmin(np.where(m, s, 1e9))
    around = m & (np.abs(f - f[i]) > 0.01)
    return {"run": rid, "f": float(f[i]), "s21": float(s[i]), "surr": float(np.median(s[around])),
            "step_mhz": float(np.median(np.diff(f[m]))) * 1000, "points": int(m.sum())}


def peak_in(rid, lo, hi):
    """Lowest S21 point between lo and hi GHz in an old run (its frequency, depth)."""
    d = P.load_results(rid)
    f, s = d["freq_ghz"], d["s21_db"]
    m = (f >= lo) & (f <= hi)
    i = np.argmin(np.where(m, s, 1e9))
    return float(f[i]), float(s[i])


def eigen_mode_near(rid, lo, hi):
    with open(RUNS / rid / "models" / "default" / "results.csv", newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if lo <= float(r["freq_ghz"]) <= hi and r["skipped"] == "True"]
    best = min(rows, key=lambda r: abs(float(r["freq_ghz"]) - (lo + hi) / 2))
    return float(best["freq_ghz"]), float(best["q"])


def loss_stats(rid):
    d = P.load_results(rid)
    s11, s21 = 10 ** (d["s11_db"] / 20), 10 ** (d["s21_db"] / 20)
    loss = 100 * (1 - s11 ** 2 - s21 ** 2)
    return float(loss.mean()), float(loss.min()), float(loss.max())


def settings_of(rid):
    cfg = json.loads((RUNS / rid / "run_config.json").read_text(encoding="utf-8"))["analysis_settings"]
    return {"points": cfg["sweep_points"], "max_passes": cfg["max_passes"], "min_passes": cfg["min_passes"],
            "min_converged": cfg["min_converged"], "max_delta_s": cfg["max_delta_s"]}


def near_t(entry_id):
    return launch_summary(entry_id)[1]["tdr_peaks"][0]["t_ns"]


def launch_summary(entry_id):
    entry = next(e for e in P.LAUNCH["runs"] if e["id"] == entry_id)
    summ = json.loads((RUNS / entry["run"] / "models" / "default" / "launch_summary.json").read_text(encoding="utf-8"))
    return entry, summ


# ---------- slides ----------

def field_peak(rid, name):
    """Largest |E| (V/m) in an exported field file (models/default/fields/<name>.fld); NaN points are skipped."""
    vals = []
    path = RUNS / rid / "models" / "default" / "fields" / f"{name}.fld"
    for line in open(path, encoding="utf-8", errors="replace"):
        parts = line.split()
        if len(parts) == 4 and parts[0][0] in "-0123456789":
            try:
                vals.append(float(parts[3]))
            except ValueError:
                pass
    arr = np.array(vals)
    return float(arr[np.isfinite(arr)].max())


def field_means(rid, name="substrate_mid_E", half_mm=3.125):
    """Mean |E| (V/m) over the die footprint (a square of side 2 x half_mm centred on the origin) and over a piece of the CPW line (4 to 12 mm from the centre,
    within 0.3 mm of the axis) in an exported field file. The .fld columns are x, z, y (metres) and |E|; NaN points are skipped."""
    cols = []
    for line in open(RUNS / rid / "models" / "default" / "fields" / f"{name}.fld", encoding="utf-8", errors="replace"):
        parts = line.split()
        if len(parts) == 4 and parts[0][0] in "-0123456789":
            try:
                cols.append((float(parts[0]) * 1e3, float(parts[2]) * 1e3, float(parts[3])))
            except ValueError:
                pass
    x, y, v = np.array(cols).T
    ok = np.isfinite(v)
    die = ok & (np.abs(x) < half_mm) & (np.abs(y) < half_mm)
    on_line = ok & (np.abs(y) < 0.3) & (x > 4) & (x < 12)
    return float(v[die].mean()), float(v[on_line].mean())


def e7_modes(combo):
    """The chip-line eigenmode runs (box of 1e6 S/m and perfect-E box): the modes of one pedestal depth with Q > 1000 in the perfect-E box that have a partner
    in the lossy run (within 0.5 %, each lossy mode takes its nearest perfect-E mode, as eigen_loss_compare.py does), with the wall loss 1/Q(lossy) - 1/Q(perfect)
    and the Q that cold-copper walls (4.5e9 S/m) would set."""
    lossy, pec = EL.modes(E7_LOSSY_RUN, combo), EL.modes(E7_PEC_RUN, combo)
    scale = (EL.SIGMA_LOSSY / EL.SIGMA_COLD_COPPER) ** 0.5
    out = []
    for fa, qa in lossy:
        fb, qb = min(pec, key=lambda m: abs(m[0] - fa))
        if abs(fb - fa) / fa > 0.005 or qb <= 1000:
            continue
        inv = 1 / qa - 1 / qb
        out.append({"f": fb, "q_pec": qb, "inv": inv, "q_cold": 1 / (inv * scale)})
    return sorted(out, key=lambda m: m["f"])


def wall_modes(lossy_run, pec_run, combo):
    """Like e7_modes for any pair of runs: the modes of one design with Q > 1000 in the perfect-wall run that have a partner in the lossy run (within 0.5 %),
    with the lossy Q, the wall loss 1/Q(lossy) - 1/Q(perfect) and the Q that cold-copper walls (4.5e9 S/m) would set."""
    lossy, pec = EL.modes(lossy_run, combo), EL.modes(pec_run, combo)
    scale = (EL.SIGMA_LOSSY / EL.SIGMA_COLD_COPPER) ** 0.5
    out = []
    for fa, qa in lossy:
        fb, qb = min(pec, key=lambda m: abs(m[0] - fa))
        if abs(fb - fa) / fa > 0.005 or qb <= 1000:
            continue
        inv = 1 / qa - 1 / qb
        out.append({"f": fb, "q_lossy": qa, "q_pec": qb, "inv": inv, "q_cold": 1 / (inv * scale)})
    return sorted(out, key=lambda m: m["f"])



def fig_window_928():
    """The 9.26-9.30 GHz window of the RO3003 chip run (0.5 mm recess): solved points and the fitted pole (pole_fit.py)."""
    f, data = PF.read(WINDOW_928_RUN, 9.26, 9.30)
    grid, db, pole_f = PF.model_db(f, data)
    fig, ax = plt.subplots(figsize=(6.2, 4.2))
    ax.plot(f, 20 * np.log10(np.abs(data["s21"])), "o", color="#1E5FBF", ms=4, label="solved points (0.5 MHz steps)")
    ax.plot(grid, db, "-", color="#1E5FBF", lw=1.5, label="fitted pole")
    ax.axvline(pole_f, color="#999", lw=0.8, ls=":")
    P.style_ax(ax, "Frequency (GHz)", "S21 (dB)")
    ax.legend(fontsize=9, frameon=False, loc="center right")
    ax.set_title("RO3003 with chip, 0.5 mm recess: the mode near 9.28 GHz", fontsize=10, loc="left", color="#222")
    fig.tight_layout()
    return P.save(fig, "summary_window_928.png")


def chip_modes_lossy(run, combo, f_min=8.0, q_min=100.0):
    """Modes of a lossy-box eigenmode run above f_min with Q above q_min: the modes of the chip line (the line ripple modes have Q of 15-60)."""
    return [(f_, q_) for f_, q_ in EL.modes(run, combo) if f_ >= f_min and q_ > q_min]


def band_stats(rid, lo=5.0, hi=9.0):
    """5-9 GHz mean and worst case of S11 and S21 (dB) of a driven run, and its S21 dips in 4-10 GHz (prominence above 0.25 dB) as (GHz, dB)."""
    from scipy.signal import find_peaks
    d = P.load_results(rid)
    f, s11, s21 = d["freq_ghz"], d["s11_db"], d["s21_db"]
    m = (f >= lo - 1e-9) & (f <= hi + 1e-9)
    w = (f >= 4.0) & (f <= 10.0)
    pk, _ = find_peaks(-s21[w], prominence=0.25)
    return {"s11": float(s11[m].mean()), "s21": float(s21[m].mean()), "s11_worst": float(s11[m].max()), "s21_worst": float(s21[m].min()),
            "dips": [(float(f[w][i]), float(s21[w][i])) for i in pk], "n": len(f),
            "pmax": float((10 ** (s11 / 10) + 10 ** (s21 / 10)).max()), "above0": int(((s11 > 0) | (s21 > 0)).sum())}


def fig_thickness(series, pending=()):
    """S11 and S21 of the RO3003 chip designs on the candidate boards (the 5-9 GHz band shaded). A series is (label, run, colour) or (label, run, colour, line style);
    `pending` are the labels of curves that are not solved yet (grey dotted legend entries only)."""
    fig, axes = plt.subplots(2, 1, figsize=(6.4, 4.7), sharex=True)
    for item in series:
        label, rid, color = item[:3]
        ls = item[3] if len(item) > 3 else "-"
        d = P.load_results(rid)
        axes[0].plot(d["freq_ghz"], d["s11_db"], color=color, lw=1.1, ls=ls, label=label)
        axes[1].plot(d["freq_ghz"], d["s21_db"], color=color, lw=1.1, ls=ls)
    for label in pending:
        axes[0].plot([], [], color="#8A8F98", lw=1.4, ls=":", label=label)
    for ax, yl in zip(axes, ("S11 (dB)", "S21 (dB)")):
        P.style_ax(ax, "", yl)
        ax.axvspan(5, 9, color="#DDE6F7", alpha=0.7, lw=0)
    axes[1].set_xlabel("Frequency (GHz)")
    axes[0].legend(fontsize=8, frameon=False, loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=2)
    fig.tight_layout(rect=(0, 0, 1, 0.93))
    return P.save(fig, "summary_thickness.png")


def fig_tmm_pair(bare_rid, chip_rid):
    """S21 of TMM 10i with and without the chip (square recess 0.5 mm, 361 points), 2-10 and 10-20 GHz."""
    fig, axes = plt.subplots(2, 1, figsize=(6.4, 5.4))
    bare, chip = P.load_results(bare_rid), P.load_results(chip_rid)
    for ax, (lo, hi, ylo) in zip(axes, ((2, 10, -20), (10, 20, -60))):
        ax.plot(bare["freq_ghz"], bare["s21_db"], color="#1E5FBF", lw=2.2, label="bare board (run 2)")
        ax.plot(chip["freq_ghz"], chip["s21_db"], color="#D9480F", lw=1.2, label="with chip (run 64)")
        ax.set_xlim(lo, hi)
        ax.set_ylim(ylo, 2)
        P.style_ax(ax, "Frequency (GHz)" if hi == 20 else "", "S21 (dB)")
    axes[0].legend(fontsize=9, frameon=False, loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=2)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    return P.save(fig, "summary_tmm_pair.png")


def fig_a2_window(kept_rid, opened_rid, f_notch):
    """S11 and S21 of the 0.020 in design in 8.8-9.4 GHz (4 MHz steps): bottom copper kept (run 66) and opened under the die (run 69)."""
    fig, axes = plt.subplots(2, 1, figsize=(6.4, 4.9), sharex=True)
    for rid, color, label in ((kept_rid, "#2C9F6B", "bottom copper kept (run 66)"), (opened_rid, "#8E6BBF", "bottom copper opened under the die (run 69)")):
        d = P.load_results(rid)
        axes[0].plot(d["freq_ghz"], d["s11_db"], color=color, lw=1.5, label=label)
        axes[1].plot(d["freq_ghz"], d["s21_db"], color=color, lw=1.5)
    for ax, yl in zip(axes, ("S11 (dB)", "S21 (dB)")):
        P.style_ax(ax, "", yl)
        ax.axvspan(8.8, 9.0, color="#DDE6F7", alpha=0.7, lw=0)       # the end of the 5-9 GHz band
        ax.axvline(f_notch, color="#8A8F98", lw=0.9, ls=":")
    axes[1].set_xlabel("Frequency (GHz)")
    axes[0].legend(fontsize=9, frameon=False, loc="lower center", bbox_to_anchor=(0.5, 1.0), ncol=1)
    fig.tight_layout(rect=(0, 0, 1, 0.9))
    return P.save(fig, "summary_a2_window.png")


def fig_box_modes_summary():
    """Lowest box mode against PCB length (values from RESULTS_CONCLUSIONS.md), without the date."""
    length = [40, 45, 50, 55, 60, 65, 70]
    f1 = [4.25, 3.49, 2.97, 2.57, 2.27, 2.02, 1.83]
    fig, ax = plt.subplots(figsize=(6.2, 4.4))
    ax.plot(length, f1, "o-", color="#1E2761", lw=2.4, ms=8)
    for x, y in zip(length, f1):
        ax.annotate(f"{y:.2f}", (x, y), textcoords="offset points", xytext=(0, 9), ha="center", fontsize=11)
    ax.set_ylim(0, 5)
    ax.set_xlim(37, 73)
    P.style_ax(ax, "PCB length (mm)", "Lowest box mode (GHz)")
    ax.set_title("Eigenmode sweep, 25 mm wide board (older design)", fontsize=12, loc="left", color="#222")
    return P.save(fig, "summary_box_modes.png")


def fig_pole_modes():
    """The 6.9 GHz mode on TMM 10i (bare, with the chip) and on RO3003 (bare): solved points and the fitted pole (pole_fit.py)."""
    fig, (top, bottom) = plt.subplots(2, 1, figsize=(5.7, 5.6), sharex=True, gridspec_kw={"height_ratios": [2.2, 1]})
    series = [(top, "TMM 10i bare (2 MHz steps)", "run_20261025_142208_fine1", (6.865, 6.935), "#1E5FBF"),
              (top, "TMM 10i with chip (4 MHz)", "run_20261026_121722_fine2", (6.865, 6.935), "#E8743B"),
              (bottom, "RO3003 bare (4 MHz steps)", "run_20261025_143807_fine1", (6.865, 6.935), "#2C9F6B")]
    for ax, label, run, (lo, hi), color in series:
        f, data = PF.read(run, lo, hi)
        a = PF.analyse(f, data)
        grid, db, pole_f = PF.model_db(f, data)
        ax.plot(f, 20 * np.log10(np.abs(data["s21"])), "o", color=color, ms=3.6)
        ax.plot(grid, db, "-", color=color, lw=1.4, label=label)
    f, data = PF.read("run_20261025_141347_fine1", 6.89, 6.91)
    top.plot(f, 20 * np.log10(np.abs(data["s21"])), ".", color="#111", ms=3, label="TMM 10i bare (0.5 MHz)")
    for ax in (top, bottom):
        P.style_ax(ax, "", "S21 (dB)")
        ax.axvline(6.9, color="#999", lw=0.8, ls=":")
        ax.legend(fontsize=7.5, loc="lower left", frameon=False)
    bottom.set_xlabel("Frequency (GHz)")
    bottom.set_xlim(6.86, 6.94)
    top.set_title("The 6.9 GHz mode: dots are solved points, lines the fitted pole", fontsize=10, loc="left", color="#222")
    bottom.text(0.99, 0.05, "different vertical scale", transform=bottom.transAxes, ha="right", va="bottom", fontsize=7.5, color="#666")
    fig.tight_layout()
    return P.save(fig, "summary_pole_modes.png")


def fig_launch_summary(groups):
    """S11 of the launch-only baselines and sweeps per substrate group; the legend numbers are the table lines 24-35."""
    fig, axes = plt.subplots(2, 1, figsize=(4.9, 4.1), sharex=True)
    for ax, (k, rows) in zip(axes, groups.items()):
        i = 0
        for e in rows:
            if e["status"] != "done":
                continue
            is_base = e["entry"]["lever"].startswith("baseline")
            color = "#222222" if is_base else P.LINE_COLORS[i]
            i += 0 if is_base else 1
            num = 23 + int(e["entry"]["id"][1:])
            ax.plot(e["res"]["freq_ghz"], e["res"]["s11_db"], color=color, lw=2.4 if is_base else 1.3,
                    label=f"{num} " + e["entry"]["lever"].replace("ground void radius", "void").replace("bottom cutout radius", "cutout").replace(" mm", "mm"))
        ax.set_xlim(2, 20)
        ax.set_ylim(-35, 0)
        ax.set_title(k, fontsize=12, loc="left", color="#222")
        P.style_ax(ax, xl="Frequency (GHz)" if k == list(groups)[-1] else "", yl="S11 (dB)")
        ax.legend(fontsize=8, frameon=False, loc="lower left", ncol=2)
    fig.tight_layout()
    return P.save(fig, "summary_launch_groups.png")


ANON_RULES = [
    (r"\brun run_", "run_"),
    (r"run_20261109_143523_fine1", "run 65"),
    (r"run_20261109_143523_fine2", "run 66"),
    (r"run_20261109_143523_field1", "run 67"),
    (r"run_20261109_143523_field2", "run 68"),
    (r"run_20261109_143523_fine3", "run 69"),
    (r"run_20261109_143523_fine4", "run 70"),
    (r"run_20261030_023845_fine3", "run 49"),
    (r"run_20261025_142208_field2", "run 50"),
    (r"run_20261102_122404_field1", "run 51"),
    (r"run_20261030_023845_field2", "run 52"),
    (r"run_20261108_131003", "run 53"),
    (r"run_20261108_132434", "run 54"),
    (r"run_20261108_134946", "run 55"),
    (r"run_20261108_140756", "run 56"),
    (r"run_20261108_141226", "run 57"),
    (r"run_20261108_165143", "run 58"),
    (r"run_20261108_170213", "run 59"),
    (r"run_20261109_113821", "run 60"),
    (r"run_20261109_143523", "run 61"),
    (r"run_20261109_144323", "run 62"),
    (r"run_20261109_143923", "run 63"),
    (r"run_20261109_144353", "run 64"),
    (r"run_20261026_121722_field1", "run 20"),
    (r"run_20261025_143807_field1", "run 18"),
    (r"run_20261025_142208_field1", "run 19"),
    (r"run_20261025_142208_fine1", "run 15"),
    (r"run_20261026_121722_fine2", "run 16"),
    (r"run_20261025_143807_fine1", "run 17"),
    (r"run_20261026_121722_fine1", "the refined solve of run 10"),
    (r"run_20261026_122222_fine[0-9]", "the refined solves of run 11"),
    (r"run_20261013_124916_eigen", "the eigenmode solve of run 21"),
    (r"run_20261013_124916", "run 21"),
    (r"run_20261013_111501", "run 22"),
    (r"run_20261011_135243", "run 23"),
    (r"run_20261030_024245", "run 13"),
    (r"run_20261030_023845", "run 14"),
    (r"run_20261026_132921", "the RO4003 chip run"),
    (r"run_20261026_122623", "the vacuum-chip run"),
    (r"run_20261026_122222", "run 11"),
    (r"run_20261026_121722", "run 10"),
    (r"run_20261026_132451", "run 12"),
    (r"run_20261025_141347", "run 1"),
    (r"run_20261025_143407", "run 3"),
    (r"run_20261025_142208", "run 2"),
    (r"run_20261025_143807", "run 4"),
    (r"run_20261025_144208", "run 5"),
    (r"run_20261025_144609", "run 6"),
    (r"run_20261025_145007", "run 7"),
    (r"run_20261025_145407", "run 8"),
    (r"run_20261025_145807", "run 9"),
    (r"run_2026\d{4}_\d{6}\w*", "an older run"),
    (r"\bC2 vs C1\b", "run 10 vs run 2"),
    (r"\bC3 vs C0\b", "run 11 vs run 1"),
    (r"\bC5 vs M3\b", "run 12 vs run 5"),
    (r"\bC6 vs M6\b", "the RO4003 chip run vs run 8"),
    (r"\bC0\b", "run 1"), (r"\bC1\b", "run 2"), (r"\bC2\b", "run 10"), (r"\bC3\b", "run 11"),
    (r"\bC5\b", "run 12"), (r"\bC6\b", "the RO4003 chip run"),
    (r"\bM1\b", "run 3"), (r"\bM2\b", "run 4"), (r"\bM3\b", "run 5"), (r"\bM4\b", "run 6"),
    (r"\bM5\b", "run 7"), (r"\bM6\b", "run 8"), (r"\bM7\b", "run 9"),
    (r"\bR1\b", "run 13"), (r"\bR2\b", "run 14"),
    (r"\bN1\b", "run 15"), (r"\bN2\b", "run 16"), (r"\bN3\b", "run 17"),
    (r"E0-E4", "the dropped one-change runs"), (r"E1-E4", "the dropped one-change runs"),
    (r"\bE0\b", "the dropped eigenmode run"), (r"\bE[1-4]\b", "a dropped one-change run"),
    (r"runs T1, T2", "new runs"), (r"\bT[12]\b", "a new run"),
    (r"\b9-13 Oct\b", "older runs"), (r"\b13 Oct and 25 Oct\b", "older and current"),
    (r"\b13 Oct\b", "older design"), (r"\b11 Oct\b", "older design"), (r"\b21 Oct\b", "older design"),
    (r"\b25 Oct\b", "current design"),
    (r"\s*\(\d{4}-\d{2}-\d{2}\)", ""),
    (r"(?<![\w_-])\d{4}-\d{2}-\d{2}(?![\w-])", ""),
]


def _anon_text(text):
    for pat, rep_ in ANON_RULES:
        text = re.sub(pat, rep_, text)
    text = re.sub(r"\bL(\d{1,2})\b", lambda m: f"launch run {23 + int(m.group(1))}" if 1 <= int(m.group(1)) <= 12 else m.group(0), text)
    text = re.sub(r"\b(run \d+) \(\1\)", r"\1", text)  # "R1 (run_...)" became "run 13 (run 13)"
    return text


def anonymise(prs):
    """Numbers instead of run ids and internal codes on every slide, table and speaker note; no dates."""
    def fix_tf(tf):
        for para in tf.paragraphs:
            for run in para.runs:
                if run.text:
                    run.text = _anon_text(run.text)
    for slide in prs.slides:
        for shape in list(slide.shapes):
            if shape.name == "Date":
                shape._element.getparent().remove(shape._element)
                continue
            if shape.has_text_frame:
                fix_tf(shape.text_frame)
            if shape.has_table:
                header = [c.text for c in shape.table.rows[0].cells]
                keep = header.index("Run ID") if "Run ID" in header else -1  # the run table is where IDs belong
                for row in shape.table.rows:
                    for j, cell in enumerate(row.cells):
                        if j != keep:
                            fix_tf(cell.text_frame)
        if slide.has_notes_slide:
            fix_tf(slide.notes_slide.notes_text_frame)


def build():
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    n = 0

    subs = {s["key"]: s for s in P.CFG["substrates"]}
    ro_flat = P.load_results(subs["RO3003"]["flat"])
    tmm_flat = P.load_results(subs["TMM"]["flat"])
    ro_p11, _ = P.ripple_peaks(ro_flat, prom11=0.5)
    tmm_p11, _ = P.ripple_peaks(tmm_flat, prom11=2.0)
    ro_period, _ = P.ripple_period(ro_p11)
    tmm_period, _ = P.ripple_period(tmm_p11)
    eps_ro, eps_tmm = subs["RO3003"]["eps_eff_assumed"], subs["TMM"]["eps_eff_assumed"]
    len_ro = P.C_MM_NS / (2 * ro_period * np.sqrt(eps_ro))
    len_tmm = P.C_MM_NS / (2 * tmm_period * np.sqrt(eps_tmm))
    loss_ro, loss_ro_min, loss_ro_max = loss_stats(subs["RO3003"]["flat"])
    loss_tmm, _, _ = loss_stats(subs["TMM"]["flat"])

    chips = chip_check_results()
    c2, c5, c6 = chips["C2 vs C1"], chips["C5 vs M3"], chips["C6 vs M6"]
    bare_tmm = P.chip_band_means(P.load_s2p(subs["TMM"]["flat"]), P.load_s2p(subs["TMM"]["flat"])["mask"])
    recess_max = {}
    for s in P.CFG["substrates"]:
        bands = {k: P.band_means(P.decimate(P.load_results(s[k]))) for k in ("flat", "square", "circle")}
        recess_max[s["key"]] = max(abs(bands[sh][i][j] - bands["flat"][i][j]) for sh in ("square", "circle") for i in range(4) for j in (0, 1))

    # launch
    base_L = {"TMM": "L1", "RO3003": "L2"}
    met = {}
    for e in P.LAUNCH["runs"]:
        entry, summ = launch_summary(e["id"])
        met[e["id"]] = P.launch_metrics(entry["run"], summ)
    gates = {i: P.launch_load(next(e for e in P.LAUNCH["runs"] if e["id"] == i))["gate"] for i in ("L1", "L2", "L3")}
    n_gate = sum(1 for g in gates.values() if g["passed"])

    # dips
    dip_tmm = dip_metrics("run_20261025_142208_fine1")
    dip_chip = dip_metrics("run_20261026_121722_fine2")
    dip_ro = dip_metrics("run_20261025_143807_fine1")
    pole = {k: PF.analyse(*PF.read(run, lo, hi)) for k, (run, lo, hi) in (
        ("W", ("run_20261025_141347_fine1", 6.89, 6.91)), ("N1", ("run_20261025_142208_fine1", 6.865, 6.935)),
        ("N2", ("run_20261026_121722_fine2", 6.865, 6.935)), ("N3", ("run_20261025_143807_fine1", 6.865, 6.935)))}
    eig_f, eig_q = eigen_mode_near(EIGEN_RUN, 6.8, 7.0)
    die_fit = PF.analyse(*PF.read(DIE_WINDOW_RUN, 6.83, 6.86))
    depth_m11 = {d: band_mean(r, "s11_db") for d, r in DEPTH_RUNS.items()}
    depth_m21 = {d: band_mean(r, "s21_db") for d, r in DEPTH_RUNS.items()}
    flat_m11, flat_m21 = band_mean(FLAT_CHIP_RUN, "s11_db"), band_mean(FLAT_CHIP_RUN, "s21_db")
    depth_spread = max(max(depth_m11.values()) - min(depth_m11.values()), max(depth_m21.values()) - min(depth_m21.values()))
    z0_by_depth = {d: die_line_z0(d) for d in ("0", "0.2", "0.3", "0.4", "0.5")}
    with open(RUNS / EIGEN_RUN / "models" / "default" / "results.csv", newline="", encoding="utf-8") as fh:
        eig_modes = sorted((float(r["freq_ghz"]), float(r["q"])) for r in csv.DictReader(fh))
    box_modes = [(f_, q_) for f_, q_ in eig_modes if q_ > 1000]
    ripple_modes = [(f_, q_) for f_, q_ in eig_modes if q_ <= 1000 and f_ <= 13.0]
    dip_broad_c2 = P.load_results("run_20261026_121722")
    c2_at_690 = float(dip_broad_c2["s21_db"][np.argmin(np.abs(dip_broad_c2["freq_ghz"] - 6.9))])
    old13_f, old13_s = peak_in("run_20261013_124916", 7.1, 7.3)
    eig13_f, eig13_q = eigen_mode_near("run_20261013_124916_eigen", 7.1, 7.3)

    # non-convergence scan
    scan = scan_runs()
    flagged = [r for r in scan if r["above0"] > 0 or r["nonpassive"] > 0]
    others = [r for r in scan if r not in flagged]
    other_max11 = max(r["max11"] for r in others)
    other_max21 = max(r["max21"] for r in others)
    c2_row = next(r for r in scan if r["run"] == "run_20261026_121722")
    c3_row = next(r for r in scan if r["run"] == "run_20261026_122222")
    assert all(r["above0"] == 0 and r["nonpassive"] == 0 for r in others), "an unflagged run has points above 0 dB"
    t_stats = {"0.254": band_stats(T1_RUN), "0.381": band_stats(DEPTH_RUNS["0.5"]), "0.508": band_stats(T3_RUN), "tmm": band_stats(TMM1_RUN)}
    tmm_bare = band_stats("run_20261025_142208")   # TMM 10i, bare board, square recess 0.5 mm, fine (run 2): the partner of run 64
    c2_m = band_stats("run_20261026_121722")       # run 10, the non-converged chip run that run 64 repeats
    prof64 = profile_of(TMM1_RUN)
    c64 = P.chip_pair({"bare": "run_20261025_142208", "chip": TMM1_RUN})   # chip minus bare, run 64 against run 2
    assert t_stats["tmm"]["above0"] == 0 and t_stats["tmm"]["pmax"] < 1.0, "run 64 is not passive"
    n15 = PF.analyse(*PF.read(N15_RUN, 8.96, 9.12))     # the notch at 9.03 GHz of the 0.020 in design (run 66, 4 MHz steps)
    d14, d15 = P.load_results(N14_RUN), P.load_results(N15_RUN)
    m14 = (d14["freq_ghz"] >= 6.78) & (d14["freq_ghz"] <= 6.88)
    n14_floor = float(d14["s21_db"][m14].min())          # lowest S21 where the flat floor's die mode was (run 65)
    n15_s11 = float(d15["s11_db"][int(np.argmin(d15["s21_db"]))])   # S11 at the bottom of the notch (sampled)
    i9 = int(np.argmin(np.abs(d15["freq_ghz"] - 9.0)))
    n15_edge = (float(d15["s21_db"][i9]), float(d15["s11_db"][i9]))   # S21 and S11 at the band edge, 9.000 GHz
    assert abs(n15["f0"] - 9.027) < 0.002 and 20 < n15["gamma"] < 30 and -13 < n15["depth_db"] < -10.5, "the 9.03 GHz notch is not what the text says"
    assert n14_floor > -1.0, "a notch near 6.84 GHz in the 0.020 in design"
    t_open = band_stats(T2_RUN)   # run 57: bottom copper cut away under the die (the opened-copper option)
    assert t_open["above0"] == 0 and t_open["pmax"] < 1.0 and not any(8.8 < f_ < 9.4 for f_, _ in t_open["dips"]), "run 57 is not passive or has a dip near 9 GHz"
    a2w = P.load_results(A2W_RUN)                                       # run 69: the A2 fine window, bottom copper cut away under the die
    a2_i = int(np.argmin(np.abs(a2w["freq_ghz"] - n15["f0"])))
    a2_at = (float(a2w["s21_db"][a2_i]), float(a2w["s11_db"][a2_i]))   # S21, S11 at the grid point nearest the copper-kept notch
    a2_box = float(a2w["s21_db"][(a2w["freq_ghz"] >= 9.25) & (a2w["freq_ghz"] <= 9.31)].min())
    assert float(a2w["s21_db"][a2w["freq_ghz"] <= 9.25].min()) > -1.0, "the A2 window has a notch below 9.25 GHz"
    assert int(((a2w["s11_db"] > 0) | (a2w["s21_db"] > 0)).sum()) == 0, "run 69 has points above 0 dB"
    a2l_ok = (RUNS / A2L_RUN / "models" / "default" / "results.csv").exists()   # run 70: the same design, 6.6-7.2 GHz
    if a2l_ok:
        a2l = P.load_results(A2L_RUN)
        a2l_floor = float(a2l["s21_db"][(a2l["freq_ghz"] >= 6.78) & (a2l["freq_ghz"] <= 6.88)].min())
        a2l_box = float(a2l["s21_db"].min())
        assert a2l_floor > -1.5, "the 6.84 GHz die mode is back in the A2 window (run 70)"

    # ---- 1 Title
    n += 1
    s = prs.slides.add_slide(prs.slide_layouts[6])
    bg = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, prs.slide_height)
    bg.name = "Background"
    bg.fill.solid()
    bg.fill.fore_color.rgb = P.NAVY
    bg.line.fill.background()
    P.text(s, 0.8, 2.0, 11.7, 1.8, ["Cryogenic microwave package:", "summary of the simulations"], size=42, color=P.WHITE, bold=True, name="Title", space=0)
    P.text(s, 0.8, 4.0, 11.7, 0.9, ["RO3003 is the focus; TMM 10i runs validate the method"], size=24, color=P.ICE, name="Subtitle")
    notes(s, "Short summary of the simulations. The long version is the progress deck (same folder). "
             "Every number is computed by make_summary_deck.py from the run files or quoted from a named file on the slide or in its notes.")

    # ---- 2 Status
    n += 1
    s = P.new_slide(prs, "RO3003 is the substrate to build on; the TMM runs check that we simulate correctly", n, size=26)
    y = 1.4
    y = status_row(s, y, ["DONE"], "RO3003 matches the line best (launch reflection |Γ| "
                   f"{met['L2']['near_g']:.3f} against {met['L1']['near_g']:.3f} on TMM 10i, {met['L13']['near_g']:.3f} on the 0.020 in board) and has the smallest S21 ripple. "
                   "Quick and launch-only runs.", h=0.72)
    y = status_row(s, y, ["DONE"], "The chip is not what causes the S11 mismatch. RO3003 fine runs with and without the chip: "
                   "done, both converged and passive. TMM 10i (run 64 against run 2): done, converged sweep, passive; "
                   f"the chip changes its 5-9 GHz means by {abs(t_stats['tmm']['s11'] - tmm_bare['s11']):.2f} dB (S11) and {abs(t_stats['tmm']['s21'] - tmm_bare['s21']):.2f} dB (S21).", h=0.9)
    y = status_row(s, y, ["DONE"], "The RO3003 launch needs no change; the TMM 10i launch needs a 0.5-1 mm taper "
                   "(12 launch-only runs). Three candidate boards (slides 3 and 27): TMM 10i and RO3003 on 0.015 in, RO3003 on its standard 0.020 in. "
                   f"5-9 GHz mean S11 on RO3003: {neg(t_stats['0.381']['s11'])} dB at 0.015 in, {neg(t_stats['0.508']['s11'])} dB at 0.020 in (with a notch at {n15['f0']:.2f} GHz just above the band, slide 13); TMM 10i: {neg(t_stats['tmm']['s11'])} dB (run 64).", h=1.0)
    y = status_row(s, y, ["DONE"], "A recess under the die removes a resonance in the 5-9 GHz band: on a flat floor the chip run has a mode at "
                   f"{die_fit['f0']:.3f} GHz ({die_fit['gamma']:.0f} MHz wide, S21 down to {die_fit['sampled_db']:.0f} dB); every recess from 0.2 to 0.5 mm removes it, "
                   f"and the depth changes the 5-9 GHz means by at most {depth_spread:.2f} dB (backup slides 20 and 21).", h=1.0)
    y = status_row(s, y, ["DONE", "PENDING"], f"The 6.9 GHz dip is a mode of the box, there without the chip: {pole['W']['f0']:.3f} GHz on TMM 10i, {pole['N2']['f0']:.3f} with the chip, "
                   f"{pole['N3']['f0']:.3f} on RO3003; {abs(pole['N1']['depth_db']):.0f} dB deep on TMM 10i but {abs(pole['N3']['depth_db']):.1f} dB on RO3003. "
                   f"An eigenmode run finds it at {eig_f:.3f} GHz. The driven field maps show the line's wave, not this mode (slide 9). Pending: what moved it from 7.2 GHz.", h=1.12)
    y = status_row(s, y, ["DONE"], "S11 and S21 above 0 dB are non-converged sweeps, found in two TMM chip runs (run 10, run 11). "
                   "Convergence flag: live in the web app. Run 64 repeats run 10 with a converged sweep: passive, no point above 0 dB (slide 11).", h=0.82)
    notes(s, "Each line is backed by the slide named in its notes. Line 1: launch_summary.json of L1 and L2 (near-launch |Γ|); the S21 ripple on slide 5. "
             "Line 2: the RO3003 fine pair (run_20261030_024245 bare, run_20261030_023845 with chip; slide 6, computed from their s2p files) and the TMM chip pair (run_20261109_144353 against the bare run_20261025_142208, 361-point sweeps, 5-9 GHz means from results.csv; the older pair C2 vs C1 is provisional, slide 11). "
             "Line 3: launch_summary.json of L1, L4, L5 (TMM) and L2, L11, L12 (RO3003); slide 7; the three candidate boards: runs 14 and 61 (closed 5-9 GHz band, slide 27) and run_20261109_144353 (TMM 10i, closed 5-9 GHz band). "
             f"Line 4: backup slides 20 and 21: the flat-floor chip run (run_20261102_122404) has a mode at {die_fit['f0']:.4f} GHz in its 0.5 MHz window (run_20261102_122404_fine2), lowest sample {die_fit['sampled_db']:.1f} dB; "
             f"the 5-9 GHz means (closed band) of the four recess runs differ by at most {depth_spread:.2f} dB (S11 {min(depth_m11.values()):.2f} to {max(depth_m11.values()):.2f}, S21 {min(depth_m21.values()):.2f} to {max(depth_m21.values()):.2f} dB). "
             "Line 5: slide 8 (pole fits of the refined windows; the eigenmode run of the bare TMM board); the first field maps are on slide 9; the geometry change (what moved it from 7.2 GHz) is pending, dropped for now (slide 12). "
             "Line 6: slide 11 (results.csv of every solve with S-parameters); the convergence flag is live in the web app (PR #116).")

    # ---- 3 Why RO3003
    n += 1
    s = P.new_slide(prs, "Three candidate boards: RO3003 beats TMM 10i on 0.015 in; on its standard 0.020 in it is better still, with one notch just above the band", n, size=22)
    rows = [["Quantity", "TMM 10i, 0.015 in", "RO3003, 0.015 in, not standard", "RO3003, 0.020 in", "Source"],
            ["Thickness", "0.381 mm", "0.381 mm", "0.508 mm", "run 61 for the 0.508 mm board"],
            ["Standard thickness?", "yes", "NOT STANDARD", "yes", "Rogers datasheets"],
            ["Relative permittivity", "9.8", "3.0", "3.0", "AEDT Materials; datasheet design 9.9 / 3.00"],
            ["Loss tangent used in the model", "0.0020", "0.0013", "0.0013", "AEDT Materials; datasheet 0.0020 / 0.0010"],
            ["CPW trace for 50 ohm", "0.2 mm", "0.4 mm", "0.5 mm", "progress_runs.json; run 61"],
            ["Near-launch |Γ| of the launch alone", f"{met['L1']['near_g']:.3f}", f"{met['L2']['near_g']:.3f}", f"{met['L13']['near_g']:.3f}", "launch-only runs 24, 25 and 62"],
            ["5-9 GHz mean S11 / S21", f"{neg(t_stats['tmm']['s11'])} / {neg(t_stats['tmm']['s21'], 2)} dB", f"{neg(t_stats['0.381']['s11'])} / {neg(t_stats['0.381']['s21'], 2)} dB",
             f"{neg(t_stats['0.508']['s11'])} / {neg(t_stats['0.508']['s21'], 2)} dB", "runs 64, 14 and 61 (slide 27)"],
            ["S21 ripple period", f"{tmm_period:.2f} GHz", f"{ro_period:.2f} GHz", "not run", "slide 5 (bare flat runs)"],
            ["Thermal expansion x / y / z (ppm/°C)", "19 / 19 / 20", "17 / 16 / 25", "17 / 16 / 25", "Rogers datasheets, standard properties tables"]]
    P.table(s, 0.5, 1.4, 12.3, rows, [2.9, 2.0, 2.4, 2.0, 3.0], size=12, row_h=0.41, first_col_bold=True)
    P.text(s, 0.5, 5.8, 12.3, 1.5, [
        "Every TMM 10i against RO3003 comparison in this deck is on the same 0.015 in board. RO3003 is not made in 0.015 in (its standard thicknesses are 0.005, 0.010, 0.020, 0.030 and 0.060 in); TMM 10i is, and 0.015 in matches the die.",
        "Thermal expansion: RO3003 measured from -55 to 288 °C, TMM 10i from 0 to 140 °C (Rogers datasheets). RO3003's in-plane value is matched to copper. The datasheets give no cryogenic value.",
    ], size=12, bullets=True, space=5, name="Body")
    notes(s, "5-9 GHz means (chip, square recess 0.5 mm, 361 points, closed band): band_stats of run_20261109_144353 (TMM 10i, trace 0.2 mm), run_20261030_023845 (run 14) and run_20261109_143523 (run 61). Three columns: TMM 10i and RO3003 on the same 0.381 mm (0.015 in) board, and RO3003 on the standard 0.508 mm (0.020 in) board of run 61 (trace 0.5 mm, from its dimensions.txt). The near-launch reflection of the 0.508 mm board is from the launch-only run 62 (trace 0.5 mm, launch_summary.json of L13: |Γ| 0.287 at 0.018 ns); no bare-board run exists for its ripple period. Standard thicknesses: Rogers datasheets (RO3003 0.127, 0.254, 0.508, 0.762, 1.524 mm = 0.005, 0.010, 0.020, 0.030, 0.060 in; TMM 10i 0.381 mm = 0.015 in among others). Permittivity and loss tangent: the AEDT project files of run_20261025_143807 (RO3003: permittivity 3, dielectric_loss_tangent 0.0013) and run_20261025_141347 (TMM 10i: 9.8, 0.002), Library 'Materials'. "
             "The Rogers datasheets give a design permittivity of 3.00 (RO3003) and 9.9 (TMM 10i; 9.80 process) and a dissipation factor of 0.0010 (RO3003) and 0.0020 (TMM 10i) at 10 GHz; the runs use the AEDT entries. "
             f"Trace: progress_runs.json. Launch: launch_summary.json of L2 (|Γ| {met['L2']['near_g']:.3f} at {near_t('L2'):.3f} ns) and L1 ({met['L1']['near_g']:.3f} at {near_t('L1'):.3f} ns). "
             f"Ripple period: ripple_period of the bare flat runs (run_20261025_143807 and run_20261025_141347, same as slide 5); the earlier draft said 3.3 and 2.0 GHz, the computed values are {ro_period:.2f} and {tmm_period:.2f}. "
             "Thermal expansion: Rogers RO3000 Series datasheet, standard properties table (RO3003: x 17, y 16, z 25 ppm/°C, -55 to 288 °C, IPC TM-650 2.4.41) and Rogers TMM datasheet, revised 2022 "
             "(TMM 10i: x 19, y 19, z 20 ppm/K, 0 to 140 °C, ASTM E831). The Rogers product pages of RO3003 and TMM 10i give the same values; the TMM 10i page states the range -55 to 288 °C, the PDF datasheet 0 to 140 °C. "
             "Neither the datasheets nor the product pages give a cryogenic value.")

    # ---- 4 How
    n += 1
    s = P.new_slide(prs, "The simulations are HFSS driven runs, checked against a launch-only model and the TMM 10i runs", n, size=24)
    P.text(s, 0.6, 1.55, 12.1, 5.0, [
        "HFSS DrivenModal, 2-20 GHz, wave ports at both SMP connectors; solved on the remote worker.",
        "Presets: quick = 0.25 GHz grid (73 points); fine = 0.05 GHz grid (361 points). Refined solves add narrow windows at 0.002-0.01 GHz steps.",
        f"Convergence settings (run_config.json): quick accepts 1 converged pass of at most 4; fine needs {settings_of(subs['TMM']['flat'])['min_converged']} of at most {settings_of(subs['TMM']['flat'])['max_passes']}.",
        f"The launch-only model reproduces the near-launch reflection of the full runs: {n_gate} of 3 baselines pass the gate (slide 7).",
        "We check every sweep for passivity and for points above 0 dB (slide 11); an automatic convergence flag on each run is live in the web app.",
        "The TMM 10i runs are the validation set: they show the method works; the design decisions rest on RO3003.",
    ], size=17, bullets=True, space=12, name="Body")
    notes(s, "Presets and grids: the run_config.json of run_20261025_143807 (quick, 73 points, max passes 4, min converged 1) and run_20261025_141347 (fine, 361 points, max passes 12, min converged 2, max delta S 0.02). "
             "Refined windows: run_20261025_142208_fine1 (0.002 GHz), run_20261026_121722_fine2 (0.004), run_20261025_143807_fine1 (0.004), run_20261026_121722_fine1 (0.005). "
             f"Launch gate: launch_summary.json of L1-L3 through launch_runs.json; {n_gate} of 3 pass. "
             "Passivity: power sums of the four S-parameters, the threshold of chip_compare.py (1.02). "
             "Worker logs: ansys_analyze_worker.log lists task starts and ends only.")

    # ---- 5 Ripple
    n += 1
    s = P.new_slide(prs, "The S21 ripple is a standing wave between the two SMP launches, and it is smallest on RO3003", n, size=24)
    P.picture(s, FIG / "prog_ripple.png", 0.6, 1.5, w=6.4, alt="S21 and S11 of the bare RO3003 run with the ripple peaks marked")
    P.caption(s, 0.6, 5.85, 6.4, "RO3003, bare flat, quick (run_20261025_143807); ripple peaks as on progress slide 7.", h=0.5)
    P.text(s, 7.3, 1.55, 5.4, 5.0, [
        f"Period {ro_period:.2f} GHz on RO3003, {tmm_period:.2f} GHz on TMM 10i.",
        f"Both give about 32 mm between the reflections ({len_ro:.1f} and {len_tmm:.1f} mm, with the assumed eps_eff 2.0 and 5.4).",
        "The line itself is 50 ohm; the 0.4 mm RO3003 trace and the 0.2 mm TMM 10i trace are solved for it.",
        f"Loss is small: on average {loss_ro:.1f} % of the incident power on RO3003 (range {loss_ro_min:.1f}-{loss_ro_max:.1f} %), {loss_tmm:.1f} % on TMM 10i.",
    ], size=17, bullets=True, space=12, name="Body")
    notes(s, f"Ripple period: ripple_period of the peaks in results.csv of run_20261025_143807 (RO3003, bare flat, quick) and run_20261025_141347 (TMM 10i, bare flat, fine), as in make_progress_deck.py. "
             f"Length: c / (2 x period x sqrt(eps_eff)) with the assumed eps_eff 2.0 (RO3003) and 5.4 (TMM 10i); the progress deck gives the same values. "
             f"Loss: 100 x (1 - |S11|^2 - |S21|^2) on the same runs (mean {loss_ro:.2f} % and {loss_tmm:.2f} % for TMM 10i). The TMM figure includes the narrow notches, so its mean is higher.")

    # ---- 6 Chip: RO3003 fine pair is the main figure; the TMM pair moves to backup slide 18
    n += 1
    R1, R2 = "run_20261030_024245", "run_20261030_023845"
    fb, fc = P.load_s2p(R1), P.load_s2p(R2)
    assert len(fb["freq"]) == 361 and len(fc["freq"]) == 361, "fine pair is not the 361-point sweep"
    fine_nonpassive = (int((~fb["mask"]).sum()), int((~fc["mask"]).sum()))
    assert fine_nonpassive == (0, 0), "a fine RO3003 run has non-passive points"
    fine = P.chip_pair({"bare": R1, "chip": R2})
    fine_b = P.chip_band_means(fb, np.ones(len(fb["freq"]), bool))
    fine_c = P.chip_band_means(fc, np.ones(len(fc["freq"]), bool))
    above0 = max(max(P.load_results(R1)[k].max(), P.load_results(R2)[k].max()) for k in ("s11_db", "s21_db"))
    assert above0 <= 0, "a fine RO3003 run has points above 0 dB"
    c5 = chips["C5 vs M3"]
    agree11 = max(abs(a_ - b_) for a_, b_ in zip(c5["d11"], fine["d11"]))
    agree21 = max(abs(a_ - b_) for a_, b_ in zip(c5["d21"], fine["d21"]))
    big11 = int(np.argmax(np.abs(fine["d11"])))
    big21 = int(np.argmax(np.abs(fine["d21"])))
    dip_fb, dip_fc = dip_metrics(R1), dip_metrics(R2)
    s = P.new_slide(prs, "The chip is not what causes the mismatch", n, size=28)
    P.picture(s, FIG / "ro3003_fine_chip_vs_bare_2026-10-30.png", 0.6, 1.45, w=6.4, alt="RO3003 fine grid, S21 and S11 with and without the chip")
    rows = [["Band (GHz)", "S11 bare (dB)", "S11 chip (dB)", "S11 chip - bare", "S21 chip - bare"]]
    for i, nm in enumerate(P.CHIP_BAND_NAMES):
        rows.append([nm, f"{fine_b[i][0]:.2f}", f"{fine_c[i][0]:.2f}", f"{fine['d11'][i]:+.2f}", f"{fine['d21'][i]:+.2f}"])
    b9 = [band_mean(R1, "s11_db"), band_mean(R2, "s11_db"), band_mean(R1, "s21_db"), band_mean(R2, "s21_db")]
    rows.append(["5-9 (target band)", f"{b9[0]:.2f}", f"{b9[1]:.2f}", f"{b9[1] - b9[0]:+.2f}", f"{b9[3] - b9[2]:+.2f}"])
    P.table(s, 7.3, 1.5, 5.4, rows, [1.2, 1.05, 1.05, 1.05, 1.05], size=11, row_h=0.4, first_col_bold=True)
    P.text(s, 7.3, 4.0, 5.4, 2.9, [
        f"Both RO3003 fine runs (square recess, 361 points) converged and are passive: {fine_nonpassive[0]} and {fine_nonpassive[1]} non-passive points, none above 0 dB.",
        f"Largest band change: S11 {fine['d11'][big11]:+.1f} dB ({P.CHIP_BAND_NAMES[big11]}), S21 {fine['d21'][big21]:+.1f} dB ({P.CHIP_BAND_NAMES[big21]}). "
        f"In the 5-9 GHz target band the chip makes S11 {b9[1] - b9[0]:.1f} dB worse ({b9[0]:.1f} to {b9[1]:.1f} dB), still below -10 dB.",
        f"Agrees with the quick-setting RO3003 pair (C5 vs M3) within {agree11:.1f} dB in S11 and {agree21:.1f} dB in S21: the screening conclusion stands.",
        f"The 6.9 GHz dip is on the 0.05 GHz grid of the bare board ({dip_fb['s21']:.1f} dB against {dip_fb['surr']:.1f} beside it), not in the chip run ({dip_fc['s21']:.1f} dB): a dip a few MHz wide is only seen when a grid point lands on it; the refined windows (slide 21) find it with the chip too.",
        "Backup: the TMM 10i pair (slide 18); the recess against a flat floor (19), its depth (20) and the refined 6.9 GHz windows (21).",
    ], size=12, bullets=True, space=6, name="Body")
    notes(s, f"RO3003 fine pair: bare run_20261030_024245 (R1) and chip run run_20261030_023845 (R2), 361 points each, square recess 0.5 mm, from their Touchstone files (Setup_1_Sweep_1.s2p); "
             f"band means and differences by chip_pair and chip_band_means of make_progress_deck.py (half-open bands, as chip_compare.py). Non-passive points: {fine_nonpassive[0]} (bare), {fine_nonpassive[1]} (chip). Largest point above 0 dB in results.csv of both: {above0:.2f} dB. "
             "Solver status 'warning' for both: adaptive passes did not converge, but the interpolating sweep converged and is passive. "
             f"Quick-setting check: C5 vs M3 (run_20261026_132451 against run_20261025_144208): the largest difference from this pair is {agree11:.2f} dB in S11 and {agree21:.2f} dB in S21. "
             f"6.9 GHz dip on the 0.05 GHz grid: bare {dip_fb['s21']:.2f} dB, beside it {dip_fb['surr']:.2f} dB; chip {dip_fc['s21']:.2f} dB (results.csv of R1 and R2). "
             "The 5-9 GHz row is the mean over the closed band 5.00-9.00 GHz (81 points) of results.csv, the others are the half-open bands of the s2p files.")

    # ---- 7 Launch
    n += 1
    launch_groups = {k: [P.launch_load(e) for e in P.LAUNCH["runs"] if e["substrate"] == k] for k in ("TMM", "RO3003")}
    s = P.new_slide(prs, "On RO3003 the launch needs no change; on TMM only a taper helps", n, size=26)
    P.picture(s, fig_launch_summary(launch_groups), 0.6, 1.4, w=5.6, alt="S11 of the launch-only baselines and sweeps per substrate group")
    b1 = met["L1"]
    P.text(s, 6.6, 1.5, 6.2, 4.6, [
        f"RO3003 baseline: at or below -6 dB at every point of 2-20 GHz ({met['L2']['share6']:.0f} %); |Γ| {met['L2']['near_g']:.3f}.",
        f"Trace 0.48 mm and a 0.5 mm taper change nothing: |Γ| {met['L2']['near_g']:.3f} to {met['L11']['near_g']:.3f} and {met['L12']['near_g']:.3f}.",
        f"TMM 10i baseline: {b1['share6']:.0f} % of the 2-20 GHz points at or below -6 dB.",
        f"A 0.5 mm / 1.0 mm taper gives {met['L4']['share6']:.0f} % / {met['L5']['share6']:.0f} %; a 0.30 mm pad is worse ({met['L6']['share6']:.0f} %).",
        f"The narrow reflection at {b1['worst_at']:.2f} GHz is moved, not removed, by any lever (worst S11 {min(met[i]['worst'] for i in ('L4','L5','L6','L7','L8','L9','L10')):.2f} to {max(met[i]['worst'] for i in ('L4','L5','L6','L7','L8','L9','L10')):.2f} dB).",
    ], size=16, bullets=True, space=10, name="Body")
    P.callout(s, 6.6, 5.85, 6.2, 1.0, "Manufacturing caveat", [
        "Pad width, void and bottom cutout are custom footprints: each needs the fabricator's check."], size=12, fill=P.AMBER)
    notes(s, "Share of the 2-20 GHz points at or below -6 dB and worst S11: results.csv of each run (73 points, 0.25 GHz). Near |Γ|: launch_summary.json, launch_gamma_3mm (equal to the first TDR peak in every run). "
             "Run ids: launch_runs.json. Baseline trace 0.2 mm (L1), 0.4 mm (L2). Void baseline 2.3 mm (launch_summary.json void_radius_mm). "
             "Sweeps are computed as in make_progress_deck.py, slide 12; the same numbers as the progress deck's slide 12 and launch_report.py.")

    # ---- 8 Dip
    n += 1
    s = P.new_slide(prs, "The 6.9 GHz dip is a mode of the air cavity in the box", n, size=28)
    P.picture(s, fig_pole_modes(), 0.4, 1.35, w=5.7, alt="The 6.9 GHz mode on TMM 10i bare, TMM 10i with chip and RO3003 bare: solved points and fitted pole")
    def pole_row(label, a):
        return [label, f"{a['f0']:.4f}", f"{a['gamma']:.1f}", f"{round(a['q'], -1):.0f}", f"{a['min_db']:.1f}"]

    rows = [["Refined solve (grid step)", "Pole (GHz)", "Width (MHz)", "Q (loaded)", "S21 bottom (dB)"],
            pole_row("Run 46: TMM 10i bare (0.5 MHz)", pole["W"]),
            pole_row("Run 15: TMM 10i bare (2 MHz)", pole["N1"]),
            pole_row("Run 16: TMM 10i with chip, refined run 10 (4 MHz)", pole["N2"]),
            pole_row("Run 17: RO3003 bare (4 MHz)", pole["N3"])]
    P.table(s, 6.3, 1.45, 6.6, rows, [2.5, 0.9, 0.9, 0.9, 1.4], size=11, row_h=0.4, first_col_bold=True)
    P.text(s, 6.3, 3.6, 6.6, 1.85, [
        f"One mode on both substrates, with and without the chip (runs 46, 15, 17 and 48 are bare boards): poles at {pole['W']['f0']:.4f} (TMM 10i), {pole['N2']['f0']:.4f} (TMM 10i with chip) and {pole['N3']['f0']:.4f} GHz (RO3003). "
        f"An eigenmode run (run 48) finds it at {eig_f:.4f} GHz.",
        f"It loses the same inside on both substrates (internal width {pole['N1']['g_int']:.2f} and {pole['N3']['g_int']:.2f} MHz, Q about {round(pole['N1']['q_int'], -2):.0f}) "
        f"but leaks into the connectors {pole['N1']['g_ext']:.1f} MHz on TMM 10i and {pole['N3']['g_ext']:.1f} MHz on RO3003: the notch is {abs(pole['N1']['depth_db']):.0f} dB deep on TMM 10i and {abs(pole['N3']['depth_db']):.1f} dB on RO3003.",
        f"The same dip sat at 7.18-7.20 GHz in older runs (older box: eigenmode at {eig13_f:.3f} GHz, Q {eig13_q:.0f}); it moved about 4 % lower with the geometry.",
    ], size=12, bullets=True, space=4, name="Body")
    placeholder(s, 6.3, 5.55, 3.2, 1.4, "Which geometry change moved it from 7.2 to 6.9 GHz", "one-change runs, dropped for now (slide 12)")
    P.text(s, 9.7, 5.55, 3.2, 1.4, ["Field maps at 6.9003 GHz (slide 9): the field follows the line and the launches; the mode is not visible yet."],
           size=12, color=P.MUTED, name="Pointer", space=0)
    notes(s, "Each resonance is fitted as one pole on a smooth background (pole_fit.py): S_ij = background + r_ij / (f - f_pole), the same pole in S11, S21 and S22. Width = full width at half maximum of the pole, loaded Q = f0 / width; "
             "the leak into the connectors is |r11| + |r22| (the residues), the internal width is the width minus the leak, and the S21 bottom is the minimum of the fitted S21 on a 0.01 MHz grid, not of the samples. "
             "Checks: the 0.5 MHz window of run 1 (run 46) and the 2 MHz window of run 2 (run 15), two runs of the same board, give the same pole to 0.1 MHz; fits that use every second sample give the same values; sqrt(|r11| |r22|) = |r21|. "
             "Windows: 6.89-6.91 GHz (run 46) and 6.865-6.935 GHz (runs 15-17). An earlier version of this slide gave the width of the dip at half depth, which is not the Q when the level beside the dip differs on its two sides "
             "(TMM bare: -1.6 dB below the dip, -5.5 dB above it). "
             f"Eigenmode run 48 (TMM 10i bare board, flat floor, both connectors loaded with 50 ohm): mode at {eig_f:.4f} GHz, Q {eig_q:.0f}; its Q does not equal the driven loaded Q ({pole['W']['q']:.0f}): "
             f"the loads take about {1000 * eig_f / eig_q - pole['W']['g_int']:.1f} MHz of the mode's width where the driven ports take {pole['W']['g_ext']:.1f} MHz, so the eigenmode gives the frequency, not the coupling. "
             f"Old dip: 13 Oct run_20261013_124916 minimum at {old13_f:.3f} GHz ({old13_s:.1f} dB); eigenmode run_20261013_124916_eigen mode at {eig13_f:.4f} GHz, Q {eig13_q:.0f} (the solve skipped the field read: student licence limit, the frequency and Q are unaffected). "
             f"The broad C2 curve reads {c2_at_690:.2f} dB at 6.90 GHz, so it misses this dip (provisional, slide 11). The mode itself is not yet shown on the current geometry: the field maps on slide 9 do not show it (see there).")

    # ---- 9 Field maps (first worker field export)
    n += 1
    fm_runs = [("RO3003 bare", "run_20261025_143807_field1"), ("TMM 10i bare", "run_20261025_142208_field1"), ("TMM 10i with chip", "run_20261026_121722_field1")]
    fm = {}
    for label, rid in fm_runs:
        summ = json.loads((RUNS / rid / "field_images" / "summary.json").read_text(encoding="utf-8"))
        exports = [e for combo in summ["combos"].values() for e in combo["exports"]]
        fm[rid] = {"freq": summ["frequency_ghz"], "ok": sum(1 for e in exports if e["ok"]), "total": len(exports),
                   "peak_sub": field_peak(rid, "substrate_mid_E"), "peak_vol": field_peak(rid, "vacuum_volume_E")}
    ro, tmm = fm["run_20261025_143807_field1"], fm["run_20261025_142208_field1"]
    tmm_chip = fm["run_20261026_121722_field1"]
    assert all(v["ok"] == v["total"] for v in fm.values()), "a field export failed"
    s = P.new_slide(prs, "Field maps at 6.9003 GHz: the field follows the line and the launches", n, size=26)
    P.picture(s, RUNS / "run_20261025_143807_field1" / "field_images" / "default__substrate_mid_E.png", 0.6, 1.45, w=5.95, alt="RO3003 bare, |E| in the middle of the board plane at 6.9003 GHz")
    P.picture(s, RUNS / "run_20261025_143807_field1" / "field_images" / "default__vacuum_volume_E.png", 6.75, 1.45, w=5.95, alt="RO3003 bare, |E| over the whole cavity at 6.9003 GHz")
    P.caption(s, 0.6, 4.05, 5.95, "RO3003 bare, |E| in the middle of the board plane (run_20261025_143807_field1).", h=0.4)
    P.caption(s, 6.75, 4.05, 5.95, "RO3003 bare, |E| over the whole cavity (same run).", h=0.4)
    P.text(s, 0.6, 4.55, 7.8, 2.4, [
        f"Solved at {ro['freq']:.4f} GHz, 1 W into port 1, mesh adapted at that frequency: |E| peaks at {ro['peak_sub']:.2g} V/m in the middle of the RO3003 board plane.",
        "The field follows the CPW line and the two SMP launches; no separate cavity pattern shows in the board plane or over the whole cavity.",
        f"TMM 10i bare peaks at {tmm['peak_sub']:.2g} V/m in the same place; the chip run at {tmm_chip['peak_sub']:.2g} V/m.",
        "So the maps do not show the box mode. The dip may sit slightly off 6.9003 GHz in this solve, because the mesh is adapted at that frequency.",
    ], size=14, bullets=True, space=6, name="Body")
    P.picture(s, FIG / "field_flat_vs_recess_6p843.png", 8.55, 4.5, w=4.3, alt="|E| in the middle of the board at 6.843 GHz, flat floor and 0.5 mm recess")
    P.caption(s, 8.55, 6.3, 4.3, "The 6.843 GHz die mode does show in the field, and the recess removes it (backup slide 22).", h=0.6)
    notes(s, f"Field exports of the three models at {ro['freq']:.4f} GHz: runs/<id>/field_images/summary.json ({ro['ok']} of {ro['total']} exports ok for RO3003 bare, {tmm['ok']} of {tmm['total']} for TMM bare, {tmm_chip['ok']} of {tmm_chip['total']} for TMM with chip). "
             f"Peak |E| computed from models/default/fields/substrate_mid_E.fld and vacuum_volume_E.fld: RO3003 bare {ro['peak_sub']:.3g} V/m in the board plane ({ro['peak_vol']:.3g} V/m over the whole cavity); "
             f"TMM bare {tmm['peak_sub']:.3g} V/m ({tmm['peak_vol']:.3g}); TMM with chip {tmm_chip['peak_sub']:.3g} V/m ({tmm_chip['peak_vol']:.3g}). "
             "The images are the worker's own renders (default__substrate_mid_E.png, default__vacuum_volume_E.png). "
             "Honest reading: the maps do not show the box mode; the dip may sit slightly off 6.9003 GHz in this solve because the mesh is adapted at that frequency. "
             "Later exports: the 6.8977 GHz box mode of the bare TMM 10i board (run 50) is again dominated by the line's wave; the 6.843 GHz die mode of the RO3003 chip run shows in the field on a flat floor (run 51) and not with a 0.5 mm recess (run 52), slide 22. "
             "The eigenmode field export is not available (the mesh is over the student licence limit).")

    # ---- 10 Box modes
    n += 1
    s = P.new_slide(prs, "Seen from the box: the dimensions of the box set the dips", n, size=28)
    P.picture(s, fig_box_modes_summary(), 0.6, 1.45, w=6.0, alt="Lowest box mode against PCB length, older design")
    P.caption(s, 0.6, 5.85, 6.0, "Older design (25 mm wide board): RESULTS_CONCLUSIONS.md, eigenmode sweep.", h=0.5)
    P.text(s, 7.0, 1.5, 5.8, 5.2, [
        "A longer board lowers the lowest box mode: 4.25 GHz at 40 mm, 1.83 GHz at 70 mm (older design, read it as direction).",
        "Current box, bare board, flat floor, both connectors loaded with 50 ohm (run 48, 10 modes): box modes (Q above 1000) at "
        + ", ".join(f"{f_:.3f} GHz (Q {q_:.0f})" for f_, q_ in box_modes) + ". One is in 5-9 GHz, the next just above it.",
        f"The other {len(ripple_modes)} modes (Q {min(q_ for _, q_ in ripple_modes):.0f}-{max(q_ for _, q_ in ripple_modes):.0f}, {ripple_modes[0][0]:.1f}-{ripple_modes[-1][0]:.1f} GHz) are the line ripple between the two launches.",
        f"The 6.9 GHz mode is at {eig_f:.4f} GHz here and at {pole['W']['f0']:.4f} GHz in the driven run of the same board. Its Q differs (the loads take less of the mode than the driven ports): "
        "the eigenmode says where a mode is, a 0.5 MHz driven window how strongly it shows.",
        "Eigenmode fields cannot be exported on the student licence (mesh over the limit).",
    ], size=14, bullets=True, space=8, name="Body")
    notes(s, "Shortened from progress deck slide 4 (make_progress_deck.py, fig_box_modes; values from RESULTS_CONCLUSIONS.md). "
             f"Run 48 (run_20261102_150449): TMM 10i bare board, flat floor, connector_termination_ohm 50 (an impedance boundary of 260.9 ohm per square on the top of each connector bore), 10 modes from 2.4 GHz, adaptive passes converged; "
             "modes: " + "; ".join(f"{f_:.4f} GHz Q {q_:.0f}" for f_, q_ in eig_modes) + ". "
             f"Driven pole of the same board: {pole['W']['f0']:.4f} GHz, width {pole['W']['gamma']:.2f} MHz (loaded Q {pole['W']['q']:.0f}), leak into the connectors {pole['W']['g_ext']:.2f} MHz, internal width {pole['W']['g_int']:.2f} MHz; "
             f"the eigenmode width is {1000 * eig_f / eig_q:.2f} MHz, so its loads take about {1000 * eig_f / eig_q - pole['W']['g_int']:.1f} MHz where the driven ports take {pole['W']['g_ext']:.1f} MHz (reason not found). "
             f"The 13 Oct eigenmode of the older design is run_20261013_124916_eigen (mode {eig13_f:.4f} GHz, Q {eig13_q:.1f}); the field read of these solves was skipped on the student licence (mesh over the limit), frequency and Q unaffected (csv column 'reason').")

    # ---- 11 Non-convergence
    n += 1
    s = P.new_slide(prs, "S11 and S21 above 0 dB come from sweeps that did not converge", n, size=28)
    pc2, pc3 = profile_of("run_20261026_121722"), profile_of("run_20261026_122222")
    rows = [["Run", "Points above 0 dB", "Largest S11 / S21 (dB)", "Non-passive", "Solver messages (HFSS profile)"],
            ["Run 10: TMM 10i, recess, with chip", f"{c2_row['above0']} ({c2_row['f_above0'][0]:.2f}-{c2_row['f_above0'][1]:.2f} GHz)",
             f"{c2_row['max11']:+.1f} / {c2_row['max21']:+.2f}", f"{c2_row['nonpassive']}",
             f"Adaptive passes did not converge; Interpolating sweep did NOT converge; Sweep Simulation FAILED; Engine Detected Error. Stopped after {pc2['basis']} basis points, last error {pc2['last_delta']:.1f} %."],
            ["Run 11: TMM 10i, flat floor, with chip", f"{c3_row['above0']} ({c3_row['f_above0'][0]:.2f}-{c3_row['f_above0'][1]:.2f} GHz)",
             f"{c3_row['max11']:+.2f} / {c3_row['max21']:+.2f}", f"{c3_row['nonpassive']}",
             f"Last adaptive pass converged, but 2 in a row were requested; Interpolating sweep did NOT converge; Sweep Simulation FAILED; Engine Detected Error. Stopped after {pc3['basis']} basis points, errors {pc3['err'][0]:.0f}-{pc3['err'][1]:.0f} %."],
            [f"The other {len(others)} solves with S-parameters", "0", f"{other_max11:+.2f} / {other_max21:+.2f}", "0",
             "Interpolating sweep converged and is passive; Normal Completion. Exception: 4 older variant solves also print 'did NOT converge'; they stay passive, below 0 dB."]]
    P.table(s, 0.6, 1.45, 12.1, rows, [3.0, 1.55, 1.55, 1.05, 4.95], size=11, row_h=0.42, first_col_bold=True)
    P.text(s, 0.6, 3.95, 12.1, 1.75, [
        f"We read results.csv of all {len(scan)} solves with S-parameters; only C2 and C3 have points above 0 dB or non-passive points.",
        f"The refined solves of the same models (runs 10 and 11, refined windows) have no point above 0 dB and none non-passive; the broad curve of run 10 reads {c2_at_690:.2f} dB at 6.90 GHz, the refined solve {dip_chip['s21']:.1f} dB.",
        "HFSS stops the sweep but still writes the partly interpolated curve; our pipeline took it as complete. The convergence flag is live in the web app.",
        f"The two RO3003 fine runs, with and without the chip, both converged and are passive ({fine_nonpassive[0]} and {fine_nonpassive[1]} non-passive points).",
        "The 'did NOT converge' message alone does not make a curve wrong (4 older solves are passive); the points above 0 dB do. Every number built on C2 or C3 is PROVISIONAL; run 64 repeats C2 with a converged sweep.",
    ], size=12, bullets=True, space=4, name="Body")
    P.callout(s, 0.6, 5.8, 5.9, 1.2, "Repeat of run 10 (run 64): sweep converged", [
        f"The sweep converged and is passive, no point above 0 dB. The adaptive passes ended at {prof64['last_delta']:.1f} % (target 2 %) after {prof64['basis']} basis points.",
        f"5-9 GHz means: S11 {neg(t_stats['tmm']['s11'])} and S21 {neg(t_stats['tmm']['s21'], 2)} dB (run 10: {neg(c2_m['s11'])} and {neg(c2_m['s21'], 2)} dB)."], size=11, fill=P.PALE)
    done_tag(s, 5.4, 5.85)
    P.callout(s, 6.8, 5.8, 5.9, 1.2, "Convergence flag: done", [
        "Live in the web app (PR #116): red 'Sweep did not converge' badge, stage filter, block on the run page."], size=12, fill=P.PALE)
    done_tag(s, 11.2, 5.85)
    notes(s, "Points: results.csv of every solve under runs/run_*/models/*/ with an S-parameter header (the default model and its variants); 'above 0 dB' = any of S11, S21, S12, S22 above 0 dB; non-passive = |S11|^2+|S21|^2 or |S12|^2+|S22|^2 above 1.02 (chip_compare.py). "
             f"C2: {c2_row['above0']} points above 0 dB, largest S11 {c2_row['max11']:.2f} dB, {c2_row['nonpassive']} non-passive. C3: {c3_row['above0']} above 0 dB, largest S11 {c3_row['max11']:.2f} and S21 {c3_row['max21']:.2f} dB, {c3_row['nonpassive']} non-passive. "
             "Solver messages: runs/<id>/models/default/*.aedtresults/*.results/*.profile, the ProfileFootnote lines (solver messages) and the ProfileItem lines (basis points, S-matrix error). "
             f"C2: {pc2['basis']} basis points, last adaptive Max Mag. Delta S {pc2['last_delta']:.2f} % (the brief said 5.3 %; the file gives this value). "
             f"C3: {pc3['basis']} basis points, S-matrix errors {pc3['err'][0]:.1f}-{pc3['err'][1]:.1f} % (the brief said 16-101 %; the file's largest basis error is {pc3['err'][1]:.1f} %). "
             "Four older variant solves also print 'Interpolating sweep did NOT converge' and are passive with no point above 0 dB: run_20261009_211800/models/pcb_length-30, run_20261010_012304/models/route_clearence-200um, run_20261021_115901/models/pedestal_depth-0.75 and pedestal_depth-1. "
             "RO3003 fine runs: run_20261030_024245 and run_20261030_023845, non-passive points from their s2p files. "
             "The convergence flag is PR #116 in the web app (live). "
             f"Run 64 (run_20261109_144353): ProfileFootnotes 'Adaptive Passes did not converge', 'Interpolating sweep converged and is passive', Normal Completion; last adaptive Max Mag. Delta S {prof64['last_delta']:.2f} % (target 2 %), {prof64['basis']} basis points; "
             f"5-9 GHz means from results.csv ({t_stats['tmm']['s11']:.2f} / {t_stats['tmm']['s21']:.2f} dB; run 10 {c2_m['s11']:.2f} / {c2_m['s21']:.2f} dB, which has {c2_m['above0']} points above 0 dB).")

    # ---- 12 Design decisions: what is settled, what is under study
    n += 1
    s = P.new_slide(prs, "Design decisions: three are settled, the pocket shape and depth are under study", n, size=26)
    z0_list = " / ".join(f"{z0_by_depth[d]:.1f}" for d in ("0.2", "0.3", "0.4", "0.5"))
    rows = [["Decision", "Options", "What we know", "Status"],
            ["Pocket shape", "Circle, 6.25 mm diameter; or rounded square, 6.2 mm side, corner radius 1 mm",
             "No difference in the S-parameters. Metal under the chip adds package modes and conductor loss, both falling with the gap under the chip (Lienhard et al., arXiv 1906.05425). "
             "The shape sets how much floor is left under the die: a rim of 8.4 mm² with the circle, 1.5 mm² with the rounded square.",
             "Under study. Done: field maps, eigenmodes and the wall loss of a flat floor and of square recesses to 3 mm (slides 22-26). Not started: the circle's wall loss and the 0.2 mm recess. To be decided from the loss."],
            ["Pocket depth", "0.2, 0.3, 0.4 or 0.5 mm (deeper for the loss curve)",
             f"S-parameters: no difference between depths (5-9 GHz means within {depth_spread:.2f} dB, every depth removes the 6.84 GHz mode, die line {z0_list} ohm). "
             "In the paper the conductor loss saturates only at a gap of about 3 mm; here the wall loss of the chip-line modes changes by at most 20 % from 0.5 to 3 mm (slide 25).",
             "Under study together with the shape; on this measure 0.5 mm is enough (slide 25)."],
            ["Vents", "Grooves or a hole under the pocket and the screw bores, for vacuum and cooldown",
             "Electrically invisible in HFSS: the grooves are far below cutoff.",
             "Decided: added after the box is made; the simulations stay vent-free."],
            ["Plated vias", "Filled with copper (as simulated), capped, or left open",
             "HFSS models the vias as solid copper.",
             "Decided: solid copper, gold-plated over a non-magnetic adhesion layer."],
            ["Tolerance 'error room'", "Clearances in the CAD, or sensitivity runs, or both",
             "The shop is given the nominal dimensions and what must fit in what.",
             "Decided: the shop may adjust the fits slightly for the best match."]]
    P.table(s, 0.5, 1.3, 12.3, rows, [1.45, 2.6, 5.15, 3.1], size=10, row_h=0.72, first_col_bold=True)
    todo = [("DONE", "Field maps, the 9.28 GHz window, eigenmodes of the five designs, the exact wall loss for a flat floor and for depths up to 3 mm, the circle's modes in the lossy box, the 0.254 and 0.508 mm boards, and the eigenmodes and fine windows of the 0.508 mm board (slides 22-27)."),
            ("PENDING", "Not started: the wall loss of the circle and of the 0.2 mm recess (perfect-wall counterparts).")]
    y = 5.95
    for kind, item in todo:
        (done_tag if kind == "DONE" else pending_tag)(s, 0.5, y + 0.05)
        P.text(s, 2.05, y, 10.7, 0.55, [item], size=12, name="Item", space=0)
        y += 0.62
    notes(s, "Pocket shape: pedestal-options-20261021.md (B rounded square 6.2 mm, R 1.0; C circle 6.25 mm; same mean S11 in 2-10 and 10-17 GHz). Rim areas: die 6.25 mm square minus the pocket (circle 30.7 mm², rounded square about 37.5 mm²). "
             "Paper: B. Lienhard et al., Microwave Packaging for Superconducting Qubits, arXiv 1906.05425 (2019), Fig. 2: with a solid pedestal under the chip the simulated S21 shows package modes (5.9 GHz marked) and the E field is enhanced in and near the chip; "
             "with the pedestal drilled out to 3.8 mm they are gone; the conductivity loss of a transmon-like capacitor in a normal-metal package (4.5e9 S/m) is largest at zero gap, saturates at about 3 mm and falls by about three orders of magnitude (Q_cond 4.5e6 with the solid pedestal). "
             f"Pocket depth: runs 37-39 and 14 against run 36 (5-9 GHz closed band; S11 {min(depth_m11.values()):.2f} to {max(depth_m11.values()):.2f} dB, S21 {min(depth_m21.values()):.2f} to {max(depth_m21.values()):.2f} dB over the four depths, flat floor {flat_m11:.2f} / {flat_m21:.2f} dB) "
             f"and the die-line check (run 45): mean |Z0| in 5-9 GHz {z0_by_depth['0.2']:.1f}, {z0_by_depth['0.3']:.1f}, {z0_by_depth['0.4']:.1f}, {z0_by_depth['0.5']:.1f} ohm for 0.2-0.5 mm and {z0_by_depth['0']:.1f} ohm on the flat floor. "
             "Vents (VENTING.md), plated vias and tolerance: decided by the project owner on the day this slide was updated: vents are cut after the box is made (the simulations have no vents); the vias are solid copper, gold-plated over a non-magnetic adhesion layer; "
             "the workshop gets the nominal dimensions and the fit requirements and may adjust slightly. Field maps: runs 18-20 (slide 9) and 50-52 (slide 22); the 9.28 GHz window is run 49 (slide 23); the wall loss of two floors is runs 53 and 54 (slide 24), of three more depths and the circle runs 58 and 59 (slide 25); "
             "eigenmodes of the five designs run 55 (slide 26); the 0.254 and 0.508 mm boards runs 56 and 61 (slide 27). Run 60 is the perfect-wall counterpart of run 58 (slide 25). Not in the table yet: the perfect-wall counterpart of run 59 and more depths and shapes (not started), "
             "the fine windows of the 0.508 mm board are runs 65 and 66 and its eigenmodes run 63 (slide 27). Thermal expansion is on slide 3.")

    # ---- 13 Recommendation, decisions and next steps
    n += 1
    e10 = EL.modes(E10C_RUN, "default")   # eigenmodes of the 0.020 in design (run 63); also used on slides 26 and 27
    e10_in = [(f_, q_) for f_, q_ in e10 if 4.0 <= f_ <= 10.0 and q_ > 1000]
    e10_new, e10_new_q = next((f_, q_) for f_, q_ in e10_in if 8.5 < f_ < 9.1)
    assert not any(6.0 < f_ < 6.85 for f_, _ in e10), "the 0.020 in design has a mode near the 6.81 GHz die mode"
    s = P.new_slide(prs, "We recommend RO3003 on the standard 0.020 in board, with the bottom copper opened under the die: with it kept, the die resonates at 9.03 GHz", n, size=24)
    P.callout(s, 0.5, 1.35, 6.05, 3.25, "Recommendation", [
        "Substrate: RO3003. TMM 10i only checks that we simulate correctly.",
        "Board: 0.020 in (0.508 mm), a standard thickness, trace 0.5 mm; the die sits in a blind pocket, with the bottom copper opened under it.",
        f"5-9 GHz means: S11 {neg(t_open['s11'])} dB and S21 {neg(t_open['s21'], 2)} dB with the copper opened (run 57; {neg(t_stats['0.508']['s11'])} and {neg(t_stats['0.508']['s21'], 2)} dB with it kept, run 61), against {neg(t_stats['0.381']['s11'])} and {neg(t_stats['0.381']['s21'], 2)} dB on 0.015 in (a special order); TMM 10i: {neg(t_stats['tmm']['s11'])} and {neg(t_stats['tmm']['s21'], 2)} dB.",
        f"Why: with the copper kept the die resonates at {n15['f0']:.2f} GHz ({n15['gamma']:.0f} MHz wide, {abs(n15['depth_db']):.1f} dB deep, {(n15['f0'] - 9.0) * 1000:.0f} MHz above the band) and, by an estimate, 10 um of laminate under the die move it 115 MHz. With the copper opened the fine window (run 69) shows no notch there: S21 {neg(a2_at[0], 2)} dB at {n15['f0']:.2f} GHz.",
    ], size=12)
    P.callout(s, 6.75, 1.35, 6.05, 3.25, "To decide", [
        "Board thickness: 0.020 in (standard) with the copper opened under the die (kept, it leaves the 9.03 GHz notch), or 0.015 in (a special order; the manufacturer is not chosen).",
        "Pocket shape and depth (slide 12): with the copper kept the recess sits behind it and does not act; with the copper opened it acts as on 0.015 in, so the study matters for both.",
        "Base material of the box: the loss result of the paper is for copper; our box may be aluminium.",
        "The board manufacturer.",
    ], size=13)
    todo = [("DONE", "The launch-only run (run 62: |Γ| " + f"{met['L13']['near_g']:.3f}" + "), the eigenmodes (run 63), the fine windows (runs 65, 66) and the field maps (runs 67, 68; slide 28) of the 0.020 in board: no notch at 6.84 GHz; a notch at " + f"{n15['f0']:.2f} GHz, {n15['gamma']:.0f} MHz wide, {abs(n15['depth_db']):.1f} dB deep (S11 {neg(n15_s11)} dB), where the die is filled with field."),
            ("DONE", f"The TMM 10i chip run with the recess (run 64): sweep converged and passive, the adaptive passes stopped at {prof64['last_delta']:.1f} % against the 2 % target. 5-9 GHz means S11 {neg(t_stats['tmm']['s11'])} dB, S21 {neg(t_stats['tmm']['s21'], 2)} dB; it fills the TMM 10i column of slides 3 and 27."),
            ("DONE" if a2l_ok else "PENDING", f"The fine windows of the design with the copper opened: 8.8-9.4 GHz (run 69) has no notch at {n15['f0']:.2f} GHz (S21 {neg(a2_at[0], 2)} dB, S11 {neg(a2_at[1])} dB there)"
                                                + (f"; 6.6-7.2 GHz (run 70) has no notch at 6.84 GHz." if a2l_ok else "; 6.6-7.2 GHz (run 70) is queued on the worker, to check that the 6.84 GHz die mode does not come back.")),
            ("PENDING", "Not started: the Altium generator's window in the bottom copper under the pocket (needed to build the opened-copper board), and the perfect-wall counterparts of the circle and of the 0.2 mm recess (pocket study).")]
    y = 4.8
    for kind, item in todo:
        (done_tag if kind == "DONE" else pending_tag)(s, 0.5, y + 0.04)
        P.text(s, 2.05, y, 10.7, 0.5, [item], size=12, name="Item", space=0)
        y += 0.52
    notes(s, "Recommendation: slide 27 (runs 14 and 61: 5-9 GHz means, closed band) and slide 3. The die mode of the flat floor (6.811 GHz in the eigenmodes of run 55, 6.843 GHz driven) is not in the eigenmodes of run 63; "
             f"the mode of run 63 near 9 GHz (Q about 1100) is the notch of the driven run 61: pole fit of run 66 (8.8-9.4 GHz, 4 MHz steps): {n15['f0']:.4f} GHz, {n15['gamma']:.1f} MHz wide (loaded Q {n15['q']:.0f}), {n15['depth_db']:.1f} dB deep (S11 {n15_s11:.1f} dB at the sampled bottom); at the band edge, 9.000 GHz, S21 {n15_edge[0]:.2f} dB and S11 {n15_edge[1]:.1f} dB. Run 65 (6.6-7.2 GHz) has only the 6.896 GHz box mode (S21 {n14_floor:.2f} dB or better between 6.78 and 6.88 GHz). "
             "Estimate of the die mode: f = c / (2 a sqrt(eps_eff)), a = 6.3 mm, eps_eff = (t + g) / (t / 11.9 + g / eps_g) with t = 0.381 mm: 6.90 GHz with the die on metal (eigenmode 6.811, driven 6.843 GHz), 9.10 GHz over g = 0.127 mm of RO3003 (eps 3.0; eigenmode 8.988, driven 9.027 GHz); the estimate is 0.8 % above the driven value in both cases; 115 MHz per 10 um of g. It does not fit the recess designs' modes above 13 GHz, so it is a rough guide. "
             f"Run 57 (bottom copper cut away under the die): 5-9 GHz means {t_open['s11']:.2f} / {t_open['s21']:.2f} dB (S11 / S21), worst {t_open['s11_worst']:.2f} / {t_open['s21_worst']:.2f} dB, no dip in 8.8-9.4 GHz on the 50 MHz grid. Run 69 (fine window 8.8-9.4 GHz of run 61's design built with the bottom copper cut away, 4 MHz steps, model builder before pull request 124; its project has the cut at Y 2.93-3.578 mm): smooth, S21 {a2_at[0]:.2f} dB and S11 {a2_at[1]:.1f} dB at {n15['f0']:.3f} GHz, lowest S21 {a2_box:.2f} dB at the 9.28 GHz box mode. "
             "The refinements of run 57 itself (run_20261108_141226_fine1 and fine2) are not evidence: the pipeline rebuilt them with the corrected builder (copper kept) and they repeat the notch. "
             "The recess in the box floor: in the model of run 61 the bottom copper plane is kept under the blind pocket (pull request 124), so the recess lies behind the ground plane; no run without the recess exists for this board. "
             "Box material: the paper (arXiv 1906.05425) treats a normal-metal (copper) package; the plan names aluminium. Run 64 is the TMM 10i chip run whose sweep converged (slide 11). Queue state as of the day the deck was built.")

    # ---- 13-14 Backup: runs used in this deck; the number is the line of the table
    RUN_LIST = [
        (1, "TMM 10i, bare board, flat floor, fine (361 points)", "run_20261025_141347"),
        (2, "TMM 10i, bare board, square recess 0.5 mm, fine", "run_20261025_142208"),
        (3, "TMM 10i, bare board, circle recess 0.5 mm, fine", "run_20261025_143407"),
        (4, "RO3003, bare board, flat floor, quick (73 points)", "run_20261025_143807"),
        (5, "RO3003, bare board, square recess 0.5 mm, quick", "run_20261025_144208"),
        (6, "RO3003, bare board, circle recess 0.5 mm, quick", "run_20261025_144609"),
        (7, "RO4003, bare board, flat floor, quick", "run_20261025_145007"),
        (8, "RO4003, bare board, square recess 0.5 mm, quick", "run_20261025_145407"),
        (9, "RO4003, bare board, circle recess 0.5 mm, quick", "run_20261025_145807"),
        (10, "TMM 10i, with chip, square recess 0.5 mm, fine (sweep did not converge)", "run_20261026_121722"),
        (11, "TMM 10i, with chip, flat floor, fine (sweep did not converge)", "run_20261026_122222"),
        (12, "RO3003, with chip, square recess 0.5 mm, quick", "run_20261026_132451"),
        (13, "RO3003, bare board, square recess 0.5 mm, fine", "run_20261030_024245"),
        (14, "RO3003, with chip, square recess 0.5 mm, fine", "run_20261030_023845"),
        (15, "refined window 6.8-7.0 GHz of run 2 (2 MHz steps)", "run_20261025_142208_fine1"),
        (16, "refined window 6.5-7.3 GHz of run 10 (4 MHz steps)", "run_20261026_121722_fine2"),
        (17, "refined window 6.6-7.2 GHz of run 4 (4 MHz steps)", "run_20261025_143807_fine1"),
        (18, "field export at 6.9003 GHz of run 4 (RO3003 bare)", "run_20261025_143807_field1"),
        (19, "field export at 6.9003 GHz of run 2 (TMM bare)", "run_20261025_142208_field1"),
        (20, "field export at 6.9003 GHz of run 10 (TMM with chip)", "run_20261026_121722_field1"),
        (21, "older design, TMM 10i, bare board, flat floor, dense sweep near 7.2 GHz", "run_20261013_124916"),
        (22, "older design, TMM 10i, with chip, flat floor", "run_20261013_111501"),
        (23, "older design, TMM 10i, with chip, square recess", "run_20261011_135243"),
    ]
    LAUNCH_LABELS = ["TMM 10i baseline", "RO3003 baseline", "RO4003 baseline", "TMM taper 0.5 mm", "TMM taper 1.0 mm",
                     "TMM pad width 0.30 mm", "TMM ground void radius 2.0 mm", "TMM ground void radius 2.5 mm",
                     "TMM bottom cutout radius 1.0 mm", "TMM bottom cutout radius 1.6 mm", "RO3003 trace 0.48 mm", "RO3003 taper 0.5 mm"]
    for k, lab in enumerate(LAUNCH_LABELS, start=1):
        RUN_LIST.append((23 + k, "launch-only, " + lab, next(e["run"] for e in P.LAUNCH["runs"] if e["id"] == f"L{k}")))
    RUN_LIST.append((36, "RO3003, with chip, flat floor, fine", "run_20261102_122404"))
    for no, depth, rid in ((37, "0.2", "run_20261102_144226"), (38, "0.3", "run_20261102_144657"), (39, "0.4", "run_20261102_145057")):
        RUN_LIST.append((no, f"RO3003, with chip, square recess {depth} mm, fine", rid))
    for no, of, rid in ((40, 36, "run_20261102_122404_fine1"), (41, 37, "run_20261102_144226_fine1"), (42, 38, "run_20261102_144657_fine1"),
                        (43, 39, "run_20261102_145057_fine1"), (44, 14, "run_20261030_023845_fine2")):
        RUN_LIST.append((no, f"refined window 6.6-7.2 GHz of run {of} (4 MHz steps)", rid))
    RUN_LIST.append((45, "die-line impedance against recess depth (line check, flat floor and 0.2-0.5 mm)", LINE_CHECK_RUN))
    RUN_LIST.append((46, "refined window 6.89-6.91 GHz of run 1 (0.5 MHz steps)", "run_20261025_141347_fine1"))
    if (RUNS / DIE_WINDOW_RUN / "models" / "default" / "results.csv").exists():      # solved after the first 20 slides were sent
        RUN_LIST.append((47, "refined window 6.83-6.86 GHz of run 36 (0.5 MHz steps)", DIE_WINDOW_RUN))
    RUN_LIST.append((48, "eigenmode, TMM 10i, bare board, flat floor, both connectors loaded with 50 ohm", EIGEN_RUN))
    RUN_LIST.append((49, "refined window 9.26-9.30 GHz of run 14 (0.5 MHz steps)", WINDOW_928_RUN))
    RUN_LIST.append((50, "field export at 6.8977 GHz of run 2 (TMM bare)", FIELD_6898_RUN))
    RUN_LIST.append((51, "field export at 6.843 GHz of run 36 (RO3003 with chip, flat floor)", FIELD_6843["flat"]))
    RUN_LIST.append((52, "field export at 6.843 GHz of run 14 (RO3003 with chip, square recess 0.5 mm)", FIELD_6843["recess"]))
    RUN_LIST.append((53, "eigenmode, RO3003 chip line as a resonator, box walls 1e6 S/m, no wirebonds, sapphire die; flat floor and recess 0.5 mm", E7_LOSSY_RUN))
    RUN_LIST.append((54, "the same with perfect-E box walls", E7_PEC_RUN))
    RUN_LIST.append((55, "eigenmode, RO3003 with chip, flat floor and square recess 0.2, 0.3, 0.4, 0.5 mm, both connectors loaded with 50 ohm", E6_RUN))
    RUN_LIST.append((56, "RO3003 on a 0.254 mm board, with chip, square recess 0.5 mm, trace 0.4 mm, fine", T1_RUN))
    RUN_LIST.append((57, "RO3003 on a 0.508 mm board, with chip, bottom copper cut away under the die (a model error then, the opened-copper option now), square recess 0.5 mm, trace 0.5 mm, fine", T2_RUN))
    RUN_LIST.append((58, "eigenmode, as run 53 (box walls 1e6 S/m, no wirebonds, sapphire die): square recess 1, 2 and 3 mm, from 8.5 GHz", E8A_RUN))
    RUN_LIST.append((59, "the same with a circle recess 0.5 mm", E8B_RUN))
    RUN_LIST.append((60, "the same as run 58 with perfect-E box walls (its counterpart): square recess 1, 2 and 3 mm", E8C_RUN))
    RUN_LIST.append((61, "RO3003 on a 0.508 mm board, with chip, blind pocket with the bottom plane kept, square recess 0.5 mm, trace 0.5 mm, fine (run 57 with the bottom copper kept)", T3_RUN))

    RUN_LIST.append((62, "launch-only, RO3003 on a 0.508 mm board, trace 0.5 mm (baseline)", L13_RUN))
    RUN_LIST.append((63, "eigenmode, RO3003 with chip on a 0.508 mm board, blind pocket with the bottom plane kept, square recess 0.5 mm, both connectors loaded with 50 ohm (the design of run 61)", E10C_RUN))
    RUN_LIST.append((64, "TMM 10i on a 0.381 mm board, with chip, square recess 0.5 mm, trace 0.2 mm, fine (repeat of run 10, sweep converged)", TMM1_RUN))
    RUN_LIST.append((65, "fine window 6.6-7.2 GHz of run 61 (4 MHz steps)", N14_RUN))
    RUN_LIST.append((66, "fine window 8.8-9.4 GHz of run 61 (4 MHz steps)", N15_RUN))
    RUN_LIST.append((67, "field export of run 61 at 9.05 GHz (|E| and |H| in five planes)", FIELD1_RUN))
    RUN_LIST.append((68, "field export of run 61 at 9.027 GHz, the centre of the notch", FIELD2_RUN))
    RUN_LIST.append((69, "fine window 8.8-9.4 GHz of run 61's design with the bottom copper cut away under the die (4 MHz steps; model builder before pull request 124)", A2W_RUN))
    if (RUNS / A2L_RUN / "models" / "default" / "results.csv").exists():
        RUN_LIST.append((70, "the same, 6.6-7.2 GHz", A2L_RUN))

    def run_row(no, label, rid):
        if rid.endswith(("_field1", "_field2")):
            return [no, label, rid, "1 frequency", "-"]
        if rid in (E7_LOSSY_RUN, E7_PEC_RUN):
            return [no, label, rid, f"{len(EL.modes(rid, 'pedestal_depth-0'))} modes per floor", settings_of(rid)["max_passes"]]
        if rid in (E6_RUN, E8A_RUN, E8B_RUN, E8C_RUN, E10C_RUN):
            combo = "pedestal_depth-0" if rid == E6_RUN else ("pedestal_depth-1" if rid in (E8A_RUN, E8C_RUN) else "default")
            return [no, label, rid, f"{len(EL.modes(rid, combo))} modes per design", settings_of(rid)["max_passes"]]
        if rid == LINE_CHECK_RUN:
            return [no, label, rid, "53 per depth", "-"]
        if rid == EIGEN_RUN:
            with open(RUNS / rid / "models" / "default" / "results.csv", newline="", encoding="utf-8") as fh:
                modes = len(list(csv.DictReader(fh)))
            return [no, label, rid, f"{modes} modes", settings_of(rid)["max_passes"]]
        return [no, label, rid, len(P.load_results(rid)["freq_ghz"]), settings_of(rid)["max_passes"]]

    rows_all = [run_row(*r) for r in RUN_LIST]
    for part, (lo, hi) in enumerate(((1, 24), (25, 48)), start=1):
        s = P.new_slide(prs, f"Backup: runs used in this deck ({part} of 4)", n + 1 if part == 1 else n + 1, size=28)
        n += 1
        block_rows = [["No.", "Label", "Run ID", "Points", "Passes"]] + [r for r in rows_all if lo <= r[0] <= hi]
        P.table(s, 0.6, 1.2, 12.1, block_rows, [0.6, 6.6, 2.9, 1.1, 0.9], size=9, row_h=0.212)
        P.text(s, 0.6, 6.72, 12.1, 0.3, ["The number is the line of this table; the run ID is the folder the results come from."], size=10, color=P.MUTED, name="Note", space=0)
        notes(s, "Numbers are the lines of the table; the run ID of each line is in its Run ID column (the only place in the deck where run IDs appear). "
                 "Points and passes from results.csv and run_config.json (field exports: one frequency). Runs 15-17 are refined windows, 18-20 are field exports of runs 4, 2 and 10 at 6.9003 GHz, 21-23 are older-design runs, 24-35 are the launch-only runs in the order of launch_runs.json, 36 is the RO3003 chip run on a flat floor, "
                 "37-39 are the 0.2, 0.3 and 0.4 mm recess runs, 40-44 are the refined 6.6-7.2 GHz windows of runs 36, 37, 38, 39 and 14, 45 is the die-line check (one run, five recess depths), "
                 "46 and 47 are 0.5 MHz windows of runs 1 and 36, 48 is the eigenmode run (TMM 10i bare board, flat floor, both connectors loaded with 50 ohm; 10 modes). Runs 49-60 are in the third table (slide 30), runs 61-70 in the fourth (slide 31).")

    # ---- 14 Backup solver settings
    n += 1
    s = P.new_slide(prs, "Backup: solver settings", n, size=28)
    q, fi = settings_of(subs["RO3003"]["flat"]), settings_of(subs["TMM"]["flat"])
    rows = [["Setting", "Quick (RO3003 runs)", "Fine (TMM 10i runs)"],
            ["Points, 2-20 GHz", f"{q['points']} (0.25 GHz)", f"{fi['points']} (0.05 GHz)"],
            ["Max adaptive passes", str(q["max_passes"]), str(fi["max_passes"])],
            ["Converged passes needed", str(q["min_converged"]), str(fi["min_converged"])],
            ["Max delta S", str(q["max_delta_s"]), str(fi["max_delta_s"])]]
    P.table(s, 0.6, 1.45, 7.6, rows, [3.2, 2.2, 2.2], size=15, row_h=0.5)
    P.text(s, 8.6, 1.45, 4.1, 4.6, [
        "HFSS DrivenModal, 50 ohm ports at the SMP connectors.",
        "Walls perfect E; wirebonds on; chip niobium on silicon.",
        "Die: 6.3 mm square in the model; the real die is 6.25 mm and the model keeps 0.05 mm of margin.",
        "Refined windows: 0.002-0.005 GHz steps, fine or quick settings as in the table of runs.",
    ], size=14, bullets=True, space=10, name="Body")
    notes(s, "From run_config.json of run_20261025_143807 (quick) and run_20261025_141347 (fine); the walls and wirebond settings are as on progress deck slide 17 (make_progress_deck.py, build, backup 'solver settings').")

    # ---- 15 Backup old vs new dip
    n += 1
    s = P.new_slide(prs, "Backup: the 6.9 GHz dip looks like the 7.2 GHz dip of the older designs", n, size=24)
    P.picture(s, FIG / "notch_old_vs_new_2026-10-29.png", 0.6, 1.4, h=5.5, alt="Dips of the October geometries and the current one, centred on each dip")
    P.text(s, 7.6, 1.5, 5.1, 4.8, [
        f"Older design, bare board (run 21): dip at {old13_f:.4f} GHz, {old13_s:.1f} dB.",
        "Older designs with the chip (runs 22 and 23): the dip stays at about 7.19 GHz (-7.0 and -8.4 dB).",
        f"Current design, bare board (run 15): dip at {dip_tmm['f']:.3f} GHz, {dip_tmm['s21']:.1f} dB.",
        "The chip did not remove the old dip either: it is a property of the box, not of the chip.",
    ], size=15, bullets=True, space=10, name="Body")
    notes(s, "Curves from results.csv of run_20261013_124916 (bare), run_20261013_111501 (13 Oct, chip, minimum at 7.1945 GHz, -7.02 dB), run_20261011_135243 (11 Oct, chip, minimum at 7.1858 GHz, -8.4 dB) and run_20261025_142208_fine1 (current). "
             "Figure made by the notch analysis of 2026-10-29 (.ai_agent/tools/analysis/notch_analysis.py).")

    # ---- 16 Backup TMM chip pair (provisional)
    n += 1
    s = P.new_slide(prs, "Backup: TMM 10i with and without the chip", n, size=26)
    P.picture(s, fig_tmm_pair("run_20261025_142208", TMM1_RUN), 0.6, 1.45, w=5.0, alt="TMM 10i S21 with and without the chip, 0.5 mm square recess, 2-10 and 10-20 GHz")
    agree_c2 = max(abs(c2["d11"][i] - c64["d11"][i]) for i in (0, 1)), max(abs(c2["d21"][i] - c64["d21"][i]) for i in (0, 1))
    P.text(s, 5.9, 1.45, 6.9, 3.7, [
        f"The bare board already has S11 of {bare_tmm[0][0]:.1f} dB (2-6 GHz) and {bare_tmm[1][0]:.1f} dB (6-10 GHz).",
        "TMM 10i, 0.5 mm square recess, chip (run 64) minus bare (run 2), 2-6 / 6-10 / 10-14 / 14-20 GHz: "
        f"S11 {' / '.join(f'{x:+.2f}' for x in c64['d11'])} dB; S21 {' / '.join(f'{x:+.2f}' for x in c64['d21'])} dB.",
        f"The first chip run (run 10) did not converge (slide 11); its pair agrees with this one within {agree_c2[0]:.2f} dB (S11) and {agree_c2[1]:.2f} dB (S21) below 10 GHz.",
        "RO3003, quick settings (C5 vs M3): "
        f"S11 {' / '.join(f'{x:+.1f}' for x in c5['d11'])} dB; S21 {' / '.join(f'{x:+.2f}' for x in c5['d21'])} dB.",
        f"A recess under the board changes the band means by {max(recess_max.values()):.2f} dB or less on any substrate (bare flat runs: TMM 10i, RO3003, RO4003).",
    ], size=16, bullets=True, space=10, name="Body")
    notes(s, "TMM pair: run 64 (run_20261109_144353, chip, converged sweep) against run 2 (run_20261025_142208, bare), both square recess 0.5 mm, 361 points; band differences by chip_pair of make_progress_deck.py. "
             "The older pair C2 vs C1 (run_20261026_121722 merged with run_20261026_121722_fine1, the rule of chip_refined_compare.py, checked to 0.006 dB; run 10 did not converge) is the comparison in the agreement line. "
             "RO3003 pair: C5 vs M3 (run_20261026_132451 against run_20261025_144208), quick settings. "
             "The bare TMM row is the flat-floor run run_20261025_141347 (361 points). The figure plots S21 of run 2 and run 64 on the 0.05 GHz grid; "
             "a dip a few MHz wide is only seen where a grid point lands on it (the 6.9 GHz mode reads -18.0 dB on the bare board and -8.8 dB with the chip; the refined solve of run 10 finds -14.6 dB, slide 8). "
             f"Recess: largest band-mean change of the square and circle recess against the flat floor, from progress_runs.json bare triples: {recess_max['TMM']:.2f} (TMM), {recess_max['RO3003']:.2f} (RO3003), {recess_max['RO4003']:.2f} (RO4003) dB.")

    # ---- 17 Backup: the recess under the chip on RO3003 (flat floor against the 0.5 mm square recess)
    n += 1
    flat_run, recess_run = P.load_results("run_20261102_122404"), P.load_results("run_20261030_023845")
    bm_flat, bm_recess = P.band_means(flat_run), P.band_means(recess_run)

    def whole_band(d, key):
        return float(d[key][(d["freq_ghz"] >= 2 - 1e-9) & (d["freq_ghz"] <= 20 + 1e-9)].mean())

    d11_all = whole_band(recess_run, "s11_db") - whole_band(flat_run, "s11_db")
    d21_all = whole_band(recess_run, "s21_db") - whole_band(flat_run, "s21_db")
    band_d11 = [r[0] - f[0] for f, r in zip(bm_flat, bm_recess)]
    band_d21 = [r[1] - f[1] for f, r in zip(bm_flat, bm_recess)]
    s = P.new_slide(prs, "Backup: a recess under the chip moves the nulls, not the band means", n, size=24)
    P.picture(s, FIG / "ro3003_chip_flat_vs_recess_2026-11-02.png", 0.6, 1.4, w=7.3,
              alt="RO3003 with the chip on the fine grid: S21 and S11 on a flat floor and with a 0.5 mm square recess")
    rows = [["Band (GHz)", "S11 recess - flat (dB)", "S21 recess - flat (dB)"]]
    for (lo, hi), a11, a21 in zip(P.BANDS, band_d11, band_d21):
        rows.append([f"{lo:g}-{hi:g}", f"{a11:+.2f}", f"{a21:+.2f}"])
    rows.append(["2-20", f"{d11_all:+.2f}", f"{d21_all:+.2f}"])
    P.table(s, 8.2, 1.45, 4.5, rows, [1.2, 1.65, 1.65], size=12, row_h=0.4)
    P.text(s, 8.2, 4.05, 4.5, 2.7, [
        "RO3003 with the chip, fine grid, 361 points each: run 36 on a flat floor, run 14 with the 0.5 mm square recess. Both converged and passive.",
        f"Whole band: S11 {d11_all:+.2f} dB, S21 {d21_all:+.2f} dB. By our rule (S21 +0.3 dB or S11 -1.0 dB) this is no improvement.",
        "Wide S11 nulls move up by 0.05-0.3 GHz (3.9 to 4.2, 9.5 to 9.55, 12.7 to 12.95 GHz); the narrow reflection at 17.2 GHz moves to 17.0 GHz.",
        f"S11 is worse below 6 GHz ({band_d11[0]:+.2f} dB) and better above 14 GHz ({band_d11[3]:+.2f} dB). The recess removes a notch at 6.84 GHz (slide 21).",
    ], size=12, bullets=True, space=5, name="Body")
    notes(s, "Run 36 (chip, flat floor) against run 14 (chip, 0.5 mm square recess), both RO3003 on the fine grid; band means as on slide 6 (closed bands, band_means of make_progress_deck.py). "
             "Rule for an improvement: whole-band mean S21 at least 0.3 dB higher or mean S11 at least 1.0 dB lower, the other not worse by more than that. "
             "Figure and verdict from recess_vs_flat_compare.py. Nulls below -25 dB: flat 3.9, 7.5, 9.5, 12.7, 15.65, 15.9 GHz; recess 4.2, 7.5, 9.55, 12.95, 15.65, 15.9, 17.2, 17.65 GHz. "
             "Narrow S21 dips on the 0.05 GHz grid: flat 11.55, 15.7, 17.2, 18.4, 19.75 GHz; recess 17.0, 18.4, 19.5 GHz. The depth sweep and the refined 6.6-7.2 GHz windows are on slides 20 and 21.")

    # ---- 19 Backup: the recess depth (RO3003, chip, flat floor and 0.2-0.5 mm) and the die line
    n += 1
    DEPTHS = [("Flat floor", "run_20261102_122404", "0"), ("0.2 mm", "run_20261102_144226", "0.2"), ("0.3 mm", "run_20261102_144657", "0.3"),
              ("0.4 mm", "run_20261102_145057", "0.4"), ("0.5 mm", "run_20261030_023845", "0.5")]

    s = P.new_slide(prs, "Backup: recess depth 0.2-0.5 mm under the chip: the same gain at every depth", n, size=24)
    P.picture(s, FIG / "ro3003_depth_sweep_2026-11-02.png", 0.6, 1.4, w=7.3,
              alt="RO3003 with the chip on the fine grid: S21 and S11 for a flat floor and for 0.2, 0.3, 0.4 and 0.5 mm square recesses")
    rows = [["5-9 GHz", "S11 (dB)", "S21 (dB)", "Die line (ohm)"]]
    for name, rid, depth in DEPTHS:
        rows.append([name, f"{band_mean(rid, 's11_db'):.2f}", f"{band_mean(rid, 's21_db'):.2f}", f"{die_line_z0(depth):.1f}"])
    P.table(s, 8.2, 1.45, 4.5, rows, [1.2, 1.0, 1.0, 1.3], size=12, row_h=0.4)
    P.text(s, 8.2, 4.05, 4.5, 2.7, [
        "RO3003 with the chip, fine grid, 361 points each (runs 36 to 39 and 14), all passive. Mean over 5-9 GHz; die line = HFSS impedance of the chip's line (run 45).",
        "Every recess from 0.2 to 0.5 mm gives the same small gain over the flat floor in 5-9 GHz; between depths the broad curve changes by less than 0.2 dB.",
        "The depth moves a narrow notch above 14 GHz (14.3, 15.6, 16.45, 17.0 GHz for 0.2 to 0.5 mm).",
        "The die line stays within 50 +-2.5 ohm at every recess depth: no gap correction per depth.",
    ], size=12, bullets=True, space=5, name="Body")
    notes(s, "Mean S11 and S21 over the closed band 5-9 GHz (81 points) of runs 36, 37, 38, 39 and 14, all RO3003 with the chip, fine grid, same settings (depth_sweep_compare.py). "
             "Worst-case S21 in 5-9 GHz is the 6.9 GHz mode at 0.2, 0.3 and 0.4 mm and the ripple near 5.9 GHz for the flat floor and 0.5 mm; the 0.5 mm run's 0.05 GHz grid skipped the 6.9 GHz mode, see slide 21. "
             "Die line: the HFSS line-check of the chip's CPW (width 0.2 mm, gap 0.119 mm, 2-3 mm section) at each depth in one run (45), mean |Z0| over the 8 solved frequencies in 5-9 GHz; "
             "all recess depths lie within 50 +-2.5 ohm from 1 to 16 GHz, the flat floor is about 4 ohm low and is not in tolerance. The spread over the four recess depths (1.7 ohm) is not monotonic, about the noise of the check. "
             "Notches above 14 GHz on the 0.05 GHz grid: 14.3 (0.2 mm), 15.6 (0.3), 16.45 (0.4), 17.0 (0.5) GHz; the flat floor has 11.55, 17.2, 18.4 and 19.75 GHz.")

    # ---- 20 Backup: the refined windows of the five chip runs, each resonance fitted as a pole
    n += 1
    REFINED = [("Flat floor", "run_20261102_122404_fine1"), ("0.2 mm", "run_20261102_144226_fine1"), ("0.3 mm", "run_20261102_144657_fine1"),
               ("0.4 mm", "run_20261102_145057_fine1"), ("0.5 mm", "run_20261030_023845_fine2")]
    mode90 = {name: PF.analyse(*PF.read(rid, 6.865, 6.935)) for name, rid in REFINED}
    die_exists = (RUNS / DIE_WINDOW_RUN / "models" / "default" / "results.csv").exists()
    die_run, die_band, die_step = (DIE_WINDOW_RUN, (6.83, 6.86), "0.5") if die_exists else ("run_20261102_122404_fine1", (6.795, 6.885), "4")
    die = PF.analyse(*PF.read(die_run, *die_band))

    def has_notch(rid):
        a = NA.analyse({f: v for f, v in NA.read(rid).items() if not 6.88 <= f <= 6.92})
        return a["base_db"] - a["min_db"] >= 0.5

    s = P.new_slide(prs, "Backup: refined 6.6-7.2 GHz windows: the recess removes the 6.84 GHz notch", n, size=24)
    P.picture(s, FIG / "ro3003_refined_6p9_2026-11-02.png", 0.6, 1.4, w=7.3,
              alt="RO3003 with the chip, refined 6.6-7.2 GHz windows: S21 and S11 for a flat floor and for 0.2, 0.3, 0.4 and 0.5 mm recesses, whole window and zoom")
    rows = [["Floor", "6.84 GHz notch: bottom, width", "6.90 GHz mode: bottom, width"]]
    for name, rid in REFINED:
        rows.append([name, f"{die['min_db']:.0f} dB, {die['gamma']:.1f} MHz" if has_notch(rid) else "none",
                     f"{mode90[name]['min_db']:.1f} dB, {mode90[name]['gamma']:.1f} MHz"])
    P.table(s, 8.2, 1.4, 4.5, rows, [1.0, 1.75, 1.75], size=11, row_h=0.36)
    widths = [a["gamma"] for a in mode90.values()]
    qs = [a["q"] for a in mode90.values()]
    bottoms = [a["min_db"] for a in mode90.values()]
    P.text(s, 8.2, 3.8, 4.5, 2.9, [
        "Runs 40-44 (4 MHz steps)" + (" and 47 (0.5 MHz steps)" if die_exists else "") + ": each resonance is fitted as a pole, so depth and width do not depend on where the grid points fall.",
        f"Flat floor: a mode at {die['f0']:.4f} GHz, {die['gamma']:.1f} MHz wide, almost lossless (internal Q about {round(min(die['q_int'], 1e6), -3):.0f}) and coupled to the connectors: "
        f"S21 bottom {die['min_db']:.0f} dB from the fit, lowest sample {die['sampled_db']:.1f} dB. Every recess depth removes it.",
        f"The 6.90 GHz mode is in all five: bottom {max(bottoms):.1f} to {min(bottoms):.1f} dB, {min(widths):.1f} to {max(widths):.1f} MHz wide (Q about {round(min(qs), -2):.0f}-{round(max(qs), -2):.0f}), the same at every depth. On TMM 10i it is {abs(pole['N1']['depth_db']):.0f} dB deep (slide 8).",
        "Probable cause of the 6.84 GHz mode (estimate): half-wave resonance of the 6.25 mm silicon die over the floor, about 6.96 GHz.",
    ], size=12, bullets=True, space=5, name="Body")
    done_tag(s, 8.2, 6.82)
    P.text(s, 9.65, 6.74, 3.1, 0.6, ["Eigenmodes of the five designs: slide 26"], size=11, name="Pending", space=0)
    notes(s, "Refined windows of runs 36, 37, 38, 39 and 14 (runs 40-44, 4 MHz steps), " + ("run 47 (0.5 MHz steps, 6.83-6.86 GHz, run 36), " if die_exists else "") +
             "fitted as one pole on a smooth background (pole_fit.py; the same method as slide 8): width = full width at half maximum of the pole, S21 bottom = minimum of the fitted S21 on a 0.01 MHz grid. "
             f"The 4 MHz samples of the flat floor have their lowest point at {PF.analyse(*PF.read('run_20261102_122404_fine1', 6.795, 6.885))['sampled_db']:.1f} dB; the 0.05 GHz run of the flat floor has a point at 6.85 GHz with S21 -0.13 dB, the peak next to the notch. "
             f"Fit of the flat-floor notch from {'run 47' if die_exists else 'run 40'}: pole {die['f0']:.4f} GHz, width {die['gamma']:.2f} MHz, leak into the connectors {die['g_ext']:.2f} MHz, internal width {die['g_int']:.2f} MHz. "
             "6.90 GHz mode: poles at 6.8994-6.9012 GHz; the leak into the connectors 0.18 + 0.18 MHz and the internal width about 1.4 MHz are the same at every depth. "
             "An earlier version of this slide read widths from the dips at half depth and gave 4-5 MHz and Q 1300-1600 for the 6.90 GHz mode: that was a sampling artefact of the 4 MHz steps. "
             "The 0.5 mm broad run missed this mode on its 0.05 GHz grid (-0.5 dB at 6.90 GHz; the refined window gives -2.0 dB at its lowest sample). "
             "Half-wave estimate: c / (2 x 6.25 mm x sqrt(11.9)) = 6.96 GHz; the die size is the chip's 6.25 mm and silicon's relative permittivity 11.9.")

    # ---- 21 Backup: field maps at the 6.843 GHz die mode (runs 51 and 52)
    n += 1
    flat_die, flat_line = field_means(FIELD_6843["flat"])
    rec_die, rec_line = field_means(FIELD_6843["recess"])
    s = P.new_slide(prs, "Backup: at the 6.843 GHz die mode the recess takes the field out of the chip", n, size=24)
    P.picture(s, FIG / "field_flat_vs_recess_6p843.png", 1.75, 1.25, w=9.8,
              alt="|E| in the middle of the board at 6.843 GHz, 1 W in: flat floor (left) and 0.5 mm square recess (right)")
    P.text(s, 0.6, 5.4, 12.1, 1.9, [
        f"Mean |E| over the die footprint (6.25 mm square), 1 W into port 1: {flat_die / 1e3:.1f} kV/m on the flat floor (run 51) and {rec_die / 1e3:.2f} kV/m with the 0.5 mm square recess (run 52), "
        f"{flat_die / rec_die:.0f} times less. On the line the field is the same: {flat_line / 1e3:.1f} and {rec_line / 1e3:.1f} kV/m.",
        "This is the effect shown in the paper (Lienhard et al., arXiv 1906.05425, Fig. 2d): with metal close under the chip the field concentrates in the chip, and a gap under it takes it out.",
        "At the 6.8977 GHz box mode of the bare TMM 10i board (run 50) the driven map is again dominated by the line's wave: that mode is identified by its frequency, the same on both substrates, and by its own eigenmode (slide 8).",
    ], size=12, bullets=True, space=4, name="Body")
    notes(s, "Field exports of runs 51 (RO3003 with chip, flat floor) and 52 (the same with the 0.5 mm square recess) at 6.843 GHz, 1 W into port 1, mesh adapted at that frequency; "
             "models/default/fields/substrate_mid_E.fld (columns x, z, y in metres and |E| in V/m). Mean |E| over the 6.25 mm square centred on the origin in the middle of the board plane, "
             "and over the line from 4 to 12 mm from the centre (a 0.6 mm strip along the axis); both computed by make_summary_deck.py (field_means). "
             "The figure (figures/field_flat_vs_recess_6p843.png) shows the same two maps with the die means in its titles. "
             "Run 50 is a field export of the bare TMM 10i board at 6.8977 GHz, its pole: the map is dominated by the line's wave, as at 6.9003 GHz on slide 9.")

    # ---- 22 Backup: the box mode near 9.28 GHz (run 49)
    n += 1
    a928 = PF.analyse(*PF.read(WINDOW_928_RUN, 9.26, 9.30))
    eig_928 = next((f_, q_) for f_, q_ in box_modes if 9.2 < f_ < 9.4)
    assert abs(a928["min_db"]) < 1.0, "the 9.28 GHz notch is no longer under 1 dB"
    s = P.new_slide(prs, f"Backup: a box mode at {a928['f0']:.3f} GHz, just above the band", n, size=24)
    P.picture(s, fig_window_928(), 0.6, 1.4, w=6.4, alt="S21 of the RO3003 chip run with the 0.5 mm recess near 9.28 GHz: solved points and fitted pole")
    P.text(s, 7.3, 1.5, 5.4, 4.8, [
        "Run 49: a window of 0.5 MHz steps from 9.26 to 9.30 GHz, solved for the RO3003 chip design with the 0.5 mm square recess (run 14).",
        f"The fitted pole is at {a928['f0']:.4f} GHz and {a928['gamma']:.1f} MHz wide (loaded Q about {round(a928['q'], -2):.0f}). S21 is {a928['min_db']:.1f} dB at the bottom and more than 0.5 dB down over {a928['wide_mhz']:.1f} MHz.",
        f"The eigenmode run of the bare TMM 10i board (run 48) has a box mode at {eig_928[0]:.3f} GHz (Q {eig_928[1]:.0f}); this is the same mode.",
        f"It lies {a928['f0'] - 9.0:.2f} GHz above the 9 GHz edge of the band and is a notch of under 1 dB: harmless for 5-9 GHz.",
    ], size=13, bullets=True, space=6, name="Body")
    notes(s, f"Run 49, 81 points, fitted with pole_fit.py (the method of slide 8): pole {a928['f0']:.4f} GHz, width {a928['gamma']:.2f} MHz, leak into the connectors {a928['g_ext']:.2f} MHz, "
             f"internal width {a928['g_int']:.2f} MHz, S21 bottom {a928['min_db']:.2f} dB, lowest sample {a928['sampled_db']:.2f} dB. The eigenmode mode list of run 48 is on slide 10 (modes with Q above 1000).")

    # ---- 23 Backup: the wall loss of the chip-line modes on two floors (runs 53 and 54)
    n += 1
    flat_c, rec_c = "pedestal_depth-0", "pedestal_depth-0.5"
    e7 = {c: e7_modes(c) for c in (flat_c, rec_c)}
    pec_all = {c: EL.modes(E7_PEC_RUN, c) for c in e7}
    rest = {c: [m for m in pec_all[c] if all(abs(m[0] - e["f"]) > 1e-9 for e in e7[c])] for c in e7}
    assert len(e7[flat_c]) == len(e7[rec_c]) == 3 and len(rest[flat_c]) == len(rest[rec_c]), "the E7 mode lists changed shape"
    shifts = [(fa, abs(fb - fa) / fa * 100) for (fa, _), (fb, _) in zip(rest[flat_c], rest[rec_c])]
    shift_hi, shift_lo = max(v for f_, v in shifts if f_ > 5), max(v for f_, v in shifts if f_ < 5)

    def sig2(x):
        return f"{float(f'{x:.2g}'):,.0f}"

    s = P.new_slide(prs, "Backup: the wall loss of three chip-line modes falls to about half with a 0.5 mm recess", n, size=24)
    rows = [["Floor", "Mode (GHz)", "Q, perfect walls", "Wall loss 1/Q, walls of 1e6 S/m", "Q set by cold-copper walls"]]
    for combo, floor in ((flat_c, "Flat floor"), (rec_c, "0.5 mm square recess")):
        for m in e7[combo]:
            rows.append([floor, f"{m['f']:.3f}", sig2(m["q_pec"]), f"{m['inv']:.1e}", sig2(m["q_cold"])])
    P.table(s, 0.6, 1.3, 12.1, rows, [2.6, 1.6, 2.2, 3.2, 2.5], size=12, row_h=0.4)
    P.text(s, 0.6, 4.2, 12.1, 2.3, [
        "Method (the idea of Fig. 2e of Lienhard et al., arXiv 1906.05425): the same model solved twice for its modes, with box walls of 1e6 S/m (run 53) and with perfect walls (run 54). "
        "The wall loss of a mode is 1/Q(lossy walls) - 1/Q(perfect walls); for cold copper (4.5e9 S/m) it is smaller by the square root of the conductivity ratio, a factor "
        f"{(EL.SIGMA_LOSSY / EL.SIGMA_COLD_COPPER) ** 0.5:.3f}.",
        f"Model: the chip line without wirebonds as a resonator, sapphire die (no loss of its own), 50 ohm connector loads, {len(pec_all[flat_c])} modes per floor.",
        f"Only these three modes exist for one floor and not for the other, so the recess moves them; the other {len(rest[flat_c])} modes keep their frequency within {shift_hi:.1f} %, the 3.6 GHz pair within {shift_lo:.1f} %.",
        "The pairing between the floors is tentative until more depths are in. Eigenmode fields cannot be read on this PC (the mesh is over the student licence limit), so the chip's modes are the ones that move with the pocket.",
    ], size=12, bullets=True, space=4, name="Body")
    pending_tag(s, 0.6, 6.62)
    P.text(s, 2.15, 6.55, 10.6, 0.6, ["Run 60 is the perfect-wall counterpart of run 58 (the exact wall loss at depths of 1, 2 and 3 mm is on slide 25). Not started: the circle's counterpart (of run 59), "
                                      "and wave 2: square 0.2 mm, circle 0.2, 1, 2 and 3 mm."], size=12, name="Pending", space=0)
    notes(s, "Runs 53 (box walls of 1e6 S/m, box_conductivity) and 54 (perfect-E walls): RO3003 board, chip line (the die's CPW without wirebonds) as a resonator, sapphire die, 50 ohm connector loads, "
             "flat floor and 0.5 mm square recess, 14 modes each. The modes are matched by eigen_loss_compare.py (each lossy mode takes its nearest perfect-wall mode, within 0.5 %); "
             "the table lists the matched modes with Q above 1000 in the perfect-wall run. Wall loss = 1/Q(lossy) - 1/Q(perfect); the cold-copper column scales it by sqrt(1e6 / 4.5e9) and gives 1/(scaled loss). "
             "The thin-gap box modes (6.9, 9.28, 12 GHz and others) have Q of 12-19 in the 1e6 S/m box and are not matched; they do not depend on the floor in the perfect-wall run (frequencies within 0.1 %). "
             "Paper: B. Lienhard et al., arXiv 1906.05425, Fig. 2e: the conductor loss falls by about three orders of magnitude out to a gap of about 3 mm, so depths of 1, 2 and 3 mm were solved (runs 58 and 60, slide 25): the loss here does not fall in the same way.")

    # ---- 24 Backup: the chip-line modes in the lossy box for recess depths of 0.5 to 3 mm and the circle (runs 53, 58, 59)
    n += 1
    designs = [("Flat floor", E7_LOSSY_RUN, "pedestal_depth-0"), ("Square recess 0.5 mm", E7_LOSSY_RUN, "pedestal_depth-0.5"),
               ("Square recess 1 mm", E8A_RUN, "pedestal_depth-1"), ("Square recess 2 mm", E8A_RUN, "pedestal_depth-2"),
               ("Square recess 3 mm", E8A_RUN, "pedestal_depth-3"), ("Circle recess 0.5 mm", E8B_RUN, "default")]
    lossy_modes = {name: chip_modes_lossy(run, combo) for name, run, combo in designs}
    width_m = max(len(v) for v in lossy_modes.values())
    rows = [["Design"] + [f"Mode {k}: GHz (Q)" for k in range(1, width_m + 1)]]
    for name, _, _ in designs:
        rows.append([name] + [f"{f_:.3f} ({q_:,.0f})" for f_, q_ in lossy_modes[name]] + [""] * (width_m - len(lossy_modes[name])))
    sq = {d: lossy_modes[f"Square recess {d} mm"] for d in ("0.5", "1", "2", "3")}

    def family(modes, lo, hi, f_max=14.0):
        return next((f_, q_) for f_, q_ in modes if lo <= q_ < hi and f_ < f_max)

    fam = {d: [family(sq[d], 1000, 1e9), family(sq[d], 300, 400), family(sq[d], 200, 300)] for d in sq}
    # the exact wall loss: each lossy-box run against its perfect-wall counterpart, per depth and per mode family (told apart by the lossy Q)
    pairs = {"0.5": (E7_LOSSY_RUN, E7_PEC_RUN, "pedestal_depth-0.5"), "1": (E8A_RUN, E8C_RUN, "pedestal_depth-1"),
             "2": (E8A_RUN, E8C_RUN, "pedestal_depth-2"), "3": (E8A_RUN, E8C_RUN, "pedestal_depth-3")}
    wl = {}
    for d, (lossy_run, pec_run, combo) in pairs.items():
        ms = wall_modes(lossy_run, pec_run, combo)
        wl[d] = [next((m for m in ms if lo <= m["q_lossy"] < hi and m["f"] < 14.0), None) for lo, hi in ((1000, 1e9), (300, 400), (200, 300))]

    def inv_row(k):
        return " / ".join(f"{wl[d][k]['inv'] * 1e4:.1f}" if wl[d][k] else "-" for d in ("0.5", "1", "2", "3"))

    falls = []
    for k in range(3):
        last = next(d for d in ("3", "2", "1") if wl[d][k])
        falls.append((wl[last][k]["inv"] / wl["0.5"][k]["inv"] - 1) * 100)
    worst_fall = max(abs(f_) for f_ in falls)
    s = P.new_slide(prs, f"Backup: the wall loss of the chip-line modes changes by at most {worst_fall:.0f} % from a 0.5 mm recess to a deeper one, up to 3 mm", n, size=24)
    P.table(s, 0.6, 1.3, 12.1, rows, [2.9] + [9.2 / width_m] * width_m, size=12, row_h=0.4)
    P.text(s, 0.6, 4.3, 12.1, 2.9, [
        "Same model as slide 24 (runs 53, 58 and 59), now with the perfect-wall counterparts (runs 54 and 60): box walls of 1e6 S/m against perfect walls, sapphire die, no wirebonds. "
        "The table lists the modes of the lossy box from 8 GHz up with Q above 100 (the line ripple has Q of 15-60).",
        f"Wall loss, 1/Q of the lossy box minus 1/Q of the perfect-wall box, in units of 1e-4, for recess depths of 0.5 / 1 / 2 / 3 mm: mode 1 (about 10.4 GHz) {inv_row(0)}; mode 2 (12.2-12.6 GHz) {inv_row(1)}; "
        f"mode 3 (12.3-13.3 GHz) {inv_row(2)} (a dash: no partner in the perfect-wall run). From 0.5 mm to the deepest recess the loss changes by {falls[0]:+.0f}, {falls[1]:+.0f} and {falls[2]:+.0f} %.",
        "In the paper (Fig. 2e) the loss falls by about three orders of magnitude out to a gap of about 3 mm. Here the walls' loss does not: a recess helps (slide 24: the wall loss at 0.5 mm is about half of the flat floor's), "
        f"but a deeper one changes it by at most {worst_fall:.0f} %. Probable reason (estimate): the paper's loss is in the chip's own metal, whose share falls with the gap; here the chip metal has no loss and the box walls carry it.",
        "The circle at 0.5 mm has a different set of modes (" + ", ".join(f"{f_:.2f} GHz, Q {q_:,.0f}" for f_, q_ in lossy_modes["Circle recess 0.5 mm"][:3]) + "); its perfect-wall counterpart is not solved yet.",
    ], size=12, bullets=True, space=4, name="Body")
    notes(s, "Lossy-box eigenmode runs 53 (flat floor and 0.5 mm square recess, 14 modes from 2.4 GHz), 58 (square recess 1, 2 and 3 mm) and 59 (circle recess 0.5 mm), 18 modes each from 8.5 GHz (minimum frequency safety factor 2.8), "
             "and the perfect-wall counterparts 54 (as 53) and 60 (as 58). Modes with Q above 100 and a frequency of 8 GHz or more; the three chip-line modes of the recess designs are told apart by their lossy Q (about 1.6e3, 3.4e2 and 2.6e2). "
             "Wall loss: each lossy mode takes its nearest perfect-wall mode within 0.5 % (as slide 24 and eigen_loss_compare.py), kept when that mode has Q above 1000; 1/Q(lossy) - 1/Q(perfect). "
             "A mode list is cut at 18 modes, so modes of the die above the last listed frequency (about 18 GHz) are not seen. The fields of eigenmodes cannot be read on this PC, so the identity of a mode is inferred from its Q and from how it moves with the depth. "
             "Paper: B. Lienhard et al., arXiv 1906.05425, Fig. 2e.")

    # ---- 25 Backup: eigenmodes of the five designs (run 55)
    n += 1
    e6_designs = [("Flat floor", "pedestal_depth-0"), ("Square recess 0.2 mm", "pedestal_depth-0.2"), ("Square recess 0.3 mm", "pedestal_depth-0.3"),
                  ("Square recess 0.4 mm", "pedestal_depth-0.4"), ("Square recess 0.5 mm", "pedestal_depth-0.5")]
    e6 = {name: EL.modes(E6_RUN, combo) for name, combo in e6_designs}
    inband = {name: [(f_, q_) for f_, q_ in m if 4.0 <= f_ <= 10.0 and q_ > 1000] for name, m in e6.items()}
    above13 = {name: [(f_, q_) for f_, q_ in m if f_ > 13.0 and q_ > 1000] for name, m in e6.items()}
    rows = [["Design", "Modes in 4-10 GHz with Q above 1000: GHz (Q)", "Mode above 13 GHz: GHz (Q)"]]
    for name, _ in e6_designs:
        rows.append([name, "; ".join(f"{f_:.3f} ({sig2(q_)})" for f_, q_ in inband[name]), "; ".join(f"{f_:.2f} ({sig2(q_)})" for f_, q_ in above13[name]) or "none"])
    rows.append(["0.020 in board, recess 0.5 mm (run 63)", "; ".join(f"{f_:.3f} ({sig2(q_)})" for f_, q_ in e10_in), f"none (its list ends at {max(f_ for f_, _ in e10):.1f} GHz)"])
    flat_in = inband["Flat floor"]
    recess_names = [n_ for n_, _ in e6_designs[1:]]
    removed = [(f_, q_) for f_, q_ in flat_in if not all(any(abs(f2 - f_) / f_ < 0.005 for f2, _ in inband[r]) for r in recess_names)]
    kept = [(f_, q_) for f_, q_ in flat_in if (f_, q_) not in removed]
    kept_q = {f_: [q2 for r in recess_names for f2, q2 in inband[r] if abs(f2 - f_) / f_ < 0.005] for f_, _ in kept}
    rising = [above13[r][0] for r in recess_names]

    def q_range(values):
        lo_, hi_ = sig2(min(values)), sig2(max(values))
        return lo_ if lo_ == hi_ else f"{lo_}-{hi_}"
    s = P.new_slide(prs, f"Backup: eigenmodes of six designs: every recess removes the flat floor's 6.81 and 8.02 GHz modes; the 0.020 in board has a new one at {e10_new:.2f} GHz", n, size=22)
    P.table(s, 0.6, 1.4, 12.1, rows, [3.4, 5.8, 2.9], size=12, row_h=0.4)
    P.text(s, 0.6, 4.45, 12.1, 2.6, [
        "Run 55: the RO3003 board with the chip and its wirebonds, perfect-E box, both connectors loaded with 50 ohm, 12 modes from 2.4 GHz. The modes of Q 22-107 are the line ripple between the launches and are not listed.",
        f"The flat floor has {len(flat_in)} modes in 4-10 GHz with Q above 1000. Every recess removes the " + " and ".join(f"{f_:.3f}" for f_, _ in removed) + " GHz modes (Q " + " and ".join(sig2(q_) for _, q_ in removed) + "); "
        "the " + " and ".join(f"{f_:.3f}" for f_, _ in kept) + " GHz box modes stay at every depth with the same Q (" + " and ".join(q_range(kept_q[f_]) for f_, _ in kept) + ").",
        f"Probable cause of the {removed[0][0]:.3f} GHz mode (estimate): the die mode of the driven flat-floor run (slide 21, 6.843 GHz); the eigenmode run finds it {abs(removed[0][0] / 6.843 - 1) * 100:.1f} % lower.",
        "Only the recess designs have a mode above 13 GHz, and it rises with the depth: " + ", ".join(f"{f_:.2f}" for f_, _ in rising) + f" GHz for 0.2-0.5 mm (Q {sig2(min(q_ for _, q_ in rising))}-{sig2(max(q_ for _, q_ in rising))}). "
        "The flat floor's list of 12 modes ends at 12.2 GHz, so the flat floor is not compared above that.",
        f"Run 63, the 0.020 in board (blind pocket, bottom plane kept, the settings of run 55): no mode near 6.81 GHz, so the flat floor's die mode is not there; the box modes at 6.895 and 9.281 GHz keep their frequency and nearly their Q; "
        f"one mode is new, at {e10_new:.3f} GHz (Q {sig2(e10_new_q)}): the notch of the driven run 61 at {n15['f0']:.3f} GHz (slide 27), {(n15['f0'] / e10_new - 1) * 100:.1f} % higher, as the flat floor's driven die mode ({die_fit['f0']:.3f} GHz) is {(die_fit['f0'] / removed[0][0] - 1) * 100:.1f} % above its eigenmode. "
        "Probably the same die mode, moved up by the 0.127 mm of laminate under the die (estimate: half a wavelength across the 6.3 mm die, 6.9 GHz on metal, 9.1 GHz over the laminate).",
    ], size=11, bullets=True, space=3, name="Body")
    notes(s, "Eigenmode run 55, one model per design (flat floor and square recess 0.2, 0.3, 0.4, 0.5 mm): silicon die, niobium chip metal, wirebonds, perfect-E box, 50 ohm connector loads, 12 modes from 2.4 GHz "
             "(minimum frequency safety factor 0.8), 12 adaptive passes at most. Modes of Q above 1000 from the mode lists (results.csv of each design); a flat-floor mode counts as removed when no recess design has a mode within 0.5 % of it. "
             "The 6.811 GHz mode against the driven die mode: 6.8430 GHz on slide 21 (run 47); this is an estimate, the fields of eigenmodes cannot be read on this PC. "
             "Run 63 (eigenmode of the corrected 0.508 mm design of run 61, the same settings as run 55): modes of Q above 1000 in 4-10 GHz as listed; the mode list also has 5.224, 7.463, 10.197 and 12.218 GHz (Q 22-56, the line ripple between the launches) and 10.256 GHz (Q 1900).")

    # ---- 26 Backup: the three candidate boards over 5-9 GHz (runs 14 and 61; the TMM 10i run is pending)
    n += 1
    t1, t14, t3 = t_stats["0.254"], t_stats["0.381"], t_stats["0.508"]
    s = P.new_slide(prs, "Backup: the three candidate boards over 5-9 GHz: TMM 10i and RO3003 on 0.015 in, RO3003 on its standard 0.020 in", n, size=24)
    t_tmm = t_stats["tmm"]
    P.picture(s, fig_thickness([("TMM 10i 0.015 in (run 64)", TMM1_RUN, "#D9480F"), ("RO3003 0.015 in, not standard (run 14)", DEPTH_RUNS["0.5"], "#1E5FBF"),
                                ("RO3003 0.020 in (run 61)", T3_RUN, "#2C9F6B")]),
              0.6, 1.4, w=6.4, alt="S11 and S21 of the chip design on TMM 10i 0.015 in, RO3003 0.015 in and RO3003 0.020 in boards, 2-20 GHz, the 5-9 GHz band shaded")
    P.caption(s, 0.6, 6.15, 6.4, "Blue band: 5-9 GHz (means and worst cases over the closed band). All three runs: the chip, a 0.5 mm square recess, fine grid (0.05 GHz).", h=0.5)
    rows = [["Board", "Mean S11", "Mean S21", "Worst S11", "Worst S21"]]
    for label, st in (("TMM 10i, 0.015 in (run 64)", t_tmm), ("RO3003, 0.015 in, not standard (run 14)", t14), ("RO3003, 0.020 in (run 61)", t3)):
        rows.append([label, f"{st['s11']:.1f} dB", f"{st['s21']:.2f} dB", f"{st['s11_worst']:.1f} dB", f"{st['s21_worst']:.2f} dB"])
    P.table(s, 7.3, 1.4, 5.4, rows, [2.2, 0.8, 0.8, 0.8, 0.8], size=11, row_h=0.46)

    def dips(st):
        return ", ".join(f"{f_:.2f} (−{abs(v):.1f})" for f_, v in st["dips"])

    assert max(t1["pmax"], t14["pmax"], t3["pmax"], t_tmm["pmax"]) < 1.0 and t1["above0"] == t14["above0"] == t3["above0"] == t_tmm["above0"] == 0, "a thickness run is not passive"
    assert t3["s11"] < t14["s11"] and t3["s21"] > t14["s21"] and t3["s11_worst"] < t14["s11_worst"] and t3["s21_worst"] > t14["s21_worst"], "the 0.020 in board is not better on all four numbers"
    dip_hi = next(((f_, v) for f_, v in t3["dips"] if f_ > 9.0), None)
    d3 = P.load_results(T3_RUN)
    s11_hi = float(d3["s11_db"][int(np.argmin(np.abs(d3["freq_ghz"] - dip_hi[0])))]) if dip_hi else None
    P.text(s, 7.3, 3.35, 5.4, 3.0, [
        "RO3003 at 0.020 in is better than at 0.015 in on all four numbers of the table; TMM 10i is the worst of the three on the means. All three runs are passive.",
        "The 0.020 in run also has a 0.5 mm trace (a 0.4 mm trace would leave a gap under the 100 um minimum), so a gain would not come from the thickness alone.",
        (f"Copper kept (run 61): a notch just above the band. The 50 MHz grid shows {neg(dip_hi[1])} dB at {dip_hi[0]:.2f} GHz; the fine window (run 66) shows it at {n15['f0']:.3f} GHz, {n15['gamma']:.0f} MHz wide and {abs(n15['depth_db']):.1f} dB deep (S11 {neg(n15_s11)} dB). "
         "Probably the die's own resonance, moved up from 6.84 GHz by the laminate under the die (estimate, slide 26; field maps, slide 28); no notch at 6.84 GHz (run 65)." if dip_hi else "No resonance above the band on the 50 MHz grid."),
        f"Copper opened under the die (run 57): S11 {neg(t_open['s11'])} dB and S21 {neg(t_open['s21'], 2)} dB, the same within 0.2 dB; its fine window (run 69, slide 29) shows no notch at 9.03 GHz.",
        f"The TMM 10i worst S21 ({neg(t_tmm['s21_worst'])} dB) is the 6.90 GHz box mode (slide 8): only its grid lands on it.",
    ], size=11, bullets=True, space=3, name="Body")
    (done_tag if a2l_ok else pending_tag)(s, 7.3, 6.64)
    P.text(s, 8.85, 6.6, 3.9, 0.5, ["The fine windows of the design with the copper opened (runs 69, 70)." if a2l_ok else "The 6.6-7.2 GHz window of the design with the copper opened (run 70), queued on the worker."],
           size=11, name="Pending", space=0)
    notes(s, f"S21 dips of 4-10 GHz on the 50 MHz grid, GHz (dB): TMM 10i {dips(t_tmm)}; RO3003 0.015 in {dips(t14)}; 0.020 in {dips(t3)}; 0.020 in with the copper opened {dips(t_open)}. "
             f"The 0.010 in board (run 56): S11 {t1['s11']:.2f} dB, S21 {t1['s21']:.2f} dB, the worst of the three RO3003 boards; not a candidate. "
             "Run 14 (0.381 mm = 0.015 in board, trace 0.4 mm, the reference), run 61 (0.508 mm = 0.020 in board, trace 0.5 mm) and run 56 (0.254 mm = 0.010 in board, trace 0.4 mm): RO3003 with the chip, square recess 0.5 mm, 361 points from 2 to 20 GHz. "
             "5-9 GHz means and worst cases from results.csv (closed band); dips: local minima of S21 in 4-10 GHz deeper than 0.25 dB (prominence) on the 0.05 GHz grid. "
             "The grid steps over modes narrower than about 50 MHz: the 6.9 GHz box mode is missed by the grid on runs 14 and 61 (refined windows give -2.5 dB on the 0.381 mm board, slide 21). "
             "Run 61 repeats run 57, the first 0.020 in run, whose model had no copper under the die pocket: for a 0.508 mm board and the 0.381 mm die the design cuts a blind pocket (design/cavity.py, floor 0.127 mm) and the Altium generator keeps the bottom copper plane whole under it, "
             "but the HFSS builder (clear_cavity_area) cut the opening out of both copper layers (run 57's project has a Substract of pcb_copper_bottom by a full-stack cavity_area_cut). Fixed in pull request 124; in run 61 the cut starts at the pocket floor (Y 3.127-3.578 mm against 2.93-3.578 mm). "
             "Run 57 had no resonance at 9.05 GHz and a grid point on the 6.9 GHz mode (-1.43 dB); both differences are the missing copper. TMM 10i on 0.015 in: run 64 (run_20261109_144353, trace 0.2 mm, 361 points), the repeat of run 10 (sweep converged and passive; the adaptive passes stopped at 4.4 % against 2 %); the two earlier TMM chip runs did not converge (slide 11).")

    # ---- 27b Backup: field maps at the 9.03 GHz notch (runs 67 and 68)
    n += 1
    notch_die, notch_line = field_means(FIELD2_RUN)
    shoulder_die, shoulder_line = field_means(FIELD1_RUN)
    assert notch_die > 0.5 * flat_die and rec_die < 0.2 * flat_die, "the die of the 0.508 mm board is not filled at the notch, or the recess run is not empty"
    s21_min = float(d15["s21_db"].min())
    refl, passed = 10 ** (n15_s11 / 10), 10 ** (s21_min / 10)
    s = P.new_slide(prs, "Backup: at the 9.03 GHz notch the die is filled with field, as at the flat floor's 6.84 GHz die mode", n, size=24)
    P.picture(s, FIG / "summary_field_notch.png", 0.5, 1.3, w=5.7,
              alt="|E| in the middle of the board, zoomed on the die: (a) flat floor, 6.843 GHz; (b) 0.381 mm board with a 0.5 mm recess, 6.843 GHz; (c) 0.508 mm board with the bottom copper kept, 9.027 GHz; (d) the same at 9.05 GHz")
    P.text(s, 6.5, 1.35, 6.3, 5.3, [
        f"Mean |E| over the die footprint (6.25 mm square), 1 W into port 1: {flat_die / 1e3:.1f} kV/m on the flat floor at 6.843 GHz (a, run 51), {rec_die / 1e3:.2f} kV/m with the 0.5 mm recess (b, run 52), "
        f"{notch_die / 1e3:.1f} kV/m on the 0.508 mm board with the bottom copper kept at 9.027 GHz (c, run 68) and {shoulder_die / 1e3:.1f} kV/m at 9.05 GHz (d, run 67).",
        "At the notch the die is filled in the same way as at the flat floor's die mode (maps a and c), and the recess empties it (map b). "
        "The notch is the die's own resonance, moved up from 6.84 GHz by the 0.127 mm of laminate under the die (estimate, slide 26).",
        f"In map c the line to the right of the die is nearly dark: at the bottom of the notch {refl * 100:.0f} % of the power is reflected (S11 {neg(n15_s11)} dB), "
        f"{passed * 100:.0f} % passes (S21 {neg(s21_min)} dB) and {(1 - refl - passed) * 100:.0f} % is absorbed in the board and die.",
        "Each map is scaled to its own peak, at the connector end of the line. Grey squares: no field (the via fence). "
        "A map shows where the field is; the eigenmodes (slide 26) and the half-wave estimate identify the mode.",
    ], size=12, bullets=True, space=6, name="Body")
    done_tag(s, 6.5, 6.8)
    notes(s, "Field exports of run 51 (RO3003 with chip, flat floor) and run 52 (the same with the 0.5 mm square recess) at 6.843 GHz, and of run 61 (0.508 mm board, bottom copper kept) at 9.05 GHz (run 67) and 9.027 GHz (run 68, the pole of run 66: 9.0274 GHz), "
             "1 W into port 1, mesh adapted at the frequency; models/default/fields/substrate_mid_E.fld, the plane in the middle of the board (inside the die for both boards). "
             f"Mean |E| over the 6.25 mm square centred on the origin: {flat_die:.0f}, {rec_die:.0f}, {notch_die:.0f} and {shoulder_die:.0f} V/m; on the line (4 to 12 mm from the centre): {flat_line:.0f}, {rec_line:.0f}, {notch_line:.0f} and {shoulder_line:.0f} V/m. "
             f"Power balance at the sampled bottom of the notch (run 66, 9.028 GHz): |S11|^2 {refl:.2f}, |S21|^2 {passed:.2f}, the rest {1 - refl - passed:.2f} is absorbed. "
             "Figure: make_field_figure.py (zoom 13 mm, each panel scaled to its own peak, bilinear display, die square dashed); the grey squares are NaN points of the export (metal). "
             "The picture is the evidence that the field fills the die; the identification as the die mode rests on the frequency, the eigenmode (slide 26) and the half-wave estimate f = c / (2 a sqrt(eps_eff)).")

    # ---- 27c Backup: with the bottom copper opened under the die the notch is gone (runs 66, 69 and 70)
    n += 1
    s = P.new_slide(prs, "Backup: with the bottom copper opened under the die the 9.03 GHz notch is gone", n, size=26)
    P.picture(s, fig_a2_window(N15_RUN, A2W_RUN, n15["f0"]), 0.6, 1.4, w=6.4,
              alt="S11 and S21 of the 0.020 in design between 8.8 and 9.4 GHz: with the bottom copper kept a notch at 9.03 GHz, with it opened under the die a smooth curve; the end of the 5-9 GHz band is shaded")
    a2_bullets = [
        f"Bottom copper kept (run 66): a notch at {n15['f0']:.3f} GHz, {n15['gamma']:.0f} MHz wide and {abs(n15['depth_db']):.1f} dB deep. Opened under the die (run 69): the same window is smooth, "
        f"S21 {neg(a2_at[0], 2)} dB and S11 {neg(a2_at[1])} dB at {n15['f0']:.2f} GHz; the only feature is the 9.28 GHz box mode ({neg(a2_box, 2)} dB on the 4 MHz grid).",
        "Run 69 is run 61's design with a 6.5 mm square window in the bottom copper under the pocket (the 0.127 mm laminate floor stays), built with the model builder as it was before pull request 124. "
        f"The 5-9 GHz means of that geometry from its broad sweep (run 57): S11 {neg(t_open['s11'])} dB, S21 {neg(t_open['s21'], 2)} dB, within 0.2 dB of the copper-kept board.",
        "This is what the explanation predicts: the notch needs a ground plane close under the die (slides 26 and 28).",
    ]
    if a2l_ok:
        a2_bullets.append(f"Its 6.6-7.2 GHz window (run 70): no notch at 6.84 GHz (S21 {neg(a2l_floor, 2)} dB or better between 6.78 and 6.88 GHz), only the 6.90 GHz box mode ({neg(a2l_box, 2)} dB on the 4 MHz grid).")
    P.text(s, 7.3, 1.4, 5.4, 4.9, a2_bullets, size=12, bullets=True, space=6, name="Body")
    (done_tag if a2l_ok else pending_tag)(s, 7.3, 6.6)
    P.text(s, 8.85, 6.5, 3.9, 0.6, ["Both windows of the opened-copper geometry are in." if a2l_ok else "The 6.6-7.2 GHz window (run 70) is queued: is the 6.84 GHz die mode back?"], size=11, name="Pending", space=0)
    notes(s, "Run 66: fine window 8.8-9.4 GHz (4 MHz steps) of run 61. Run 69: the same window of the same design built by a copy of the app at the commit before pull request 124 (git e5bedc3), where clear_cavity_area cuts the full stack for a blind pocket: "
             "its project has cavity_area_cut at Y 2.93 mm, 0.648 mm tall, 6.5 mm square, subtracted from the copper bodies (run 61: Y 3.127 mm, 0.451 mm tall); the board body is the same. "
             "Both converged and passive (solver_status: Adaptive passes converged, sweep converged and passive). The notch of run 66: pole fit 9.0274 GHz, 24.8 MHz wide, -11.8 dB. "
             "Why a new run: the refinements of run 57 (run_20261108_141226_fine1 and fine2) were rebuilt by the pipeline with the corrected builder, so they repeat run 66 (9.028 GHz, -11.67 dB) and say nothing about the opened copper. "
             "The old broad sweep of run 57 (0.05 GHz grid) has no dip from 9 to 14 GHz except the 11.3 GHz one every board has. Run 70: the 6.6-7.2 GHz window of the same geometry.")

    # ---- 27 Backup: runs 49-59 (third part of the table of runs)
    n += 1
    s = P.new_slide(prs, "Backup: runs used in this deck (3 of 4)", n, size=28)
    block_rows = [["No.", "Label", "Run ID", "Points", "Passes"]] + [r for r in rows_all if 49 <= r[0] <= 60]
    P.table(s, 0.6, 1.2, 12.1, block_rows, [0.6, 6.6, 2.5, 1.5, 0.9], size=9, row_h=0.3)
    P.text(s, 0.6, 6.72, 12.1, 0.3, ["Continued from slides 14 and 15: the number is the line of the table; the run ID is the folder the results come from."], size=10, color=P.MUTED, name="Note", space=0)
    notes(s, "Run 49 is the 0.5 MHz window around 9.28 GHz of run 14 (slide 23); 50-52 are field exports (slides 9 and 22); 53 and 54 are the two eigenmode runs of the wall-loss comparison (slide 24), "
             "the same model with box walls of 1e6 S/m and with perfect walls; 55 is the eigenmode run of the five designs (slide 26); 56 and 57 are the 0.254 and 0.508 mm boards (slide 27); "
             "58 and 59 are the lossy-box eigenmode runs of three more depths and the circle (slide 25); 60 is the perfect-wall counterpart of run 58. The points column is the number of modes per floor or design for the eigenmode runs.")

    # ---- 28 Backup: runs 61-68 (fourth part of the table of runs)
    n += 1
    s = P.new_slide(prs, "Backup: runs used in this deck (4 of 4)", n, size=28)
    block_rows = [["No.", "Label", "Run ID", "Points", "Passes"]] + [r for r in rows_all if r[0] >= 61]
    P.table(s, 0.6, 1.2, 12.1, block_rows, [0.6, 6.6, 2.5, 1.5, 0.9], size=9, row_h=0.3)
    P.text(s, 0.6, 6.72, 12.1, 0.3, ["Continued from slides 14, 15 and 30: the number is the line of the table; the run ID is the folder the results come from."], size=10, color=P.MUTED, name="Note", space=0)
    notes(s, "61 repeats run 57 after the model fix (pull request 124: the bottom copper is kept under the blind pocket); 62 is the launch-only run of the 0.508 mm board (slide 3) and 63 its eigenmode run (slide 26); "
             "64 is the TMM 10i chip run with the recess whose sweep converged (slides 2, 3, 11 and 27); 65 and 66 are the fine windows 6.6-7.2 and 8.8-9.4 GHz of run 61 (slides 13 and 27); 67 and 68 are its field exports at 9.05 and 9.027 GHz (slide 28); 69 and 70 are the fine windows 8.8-9.4 and 6.6-7.2 GHz of the same design with the bottom copper cut away under the die (slide 29).")

    anonymise(prs)
    prs.save(OUT)
    print(f"wrote {OUT}")
    print("slides:", len(prs.slides))


if __name__ == "__main__":
    build()

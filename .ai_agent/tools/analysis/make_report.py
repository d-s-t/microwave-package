"""Build chip_effect_2026-10-25.pptx: chip on vs bare board, S11 and S21.

Run from anywhere:  python .ai_agent/tools/analysis/make_report.py

Reads:
  chip_effect_results.json   which runs to use (main pair, pedestal B and C,
                             substrate bare runs, runs that were excluded)
  runs/ and .claude/worktrees/*/runs/   plots/all_results.csv and run_config.json
                             for every listed run, and for every run whose
                             run_config.json has "label": "matrix 2026-10-25"

Writes:
  data/<run_id>/             copy of each used run's all_results.csv and run_config.json
  figures/*.png              charts drawn with matplotlib
  chip_effect_2026-10-25.pptx

Rerun after new runs finish; the deck is rebuilt from scratch each time.
The matrix slide fills itself from labelled runs and says "results pending"
until at least one labelled run has a results CSV.
"""

import csv
import glob
import json
import shutil
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.shapes import MSO_SHAPE  # noqa: E402
from pptx.enum.text import MSO_ANCHOR  # noqa: E402
from pptx.oxml.ns import qn  # noqa: E402
from pptx.util import Emu, Inches, Pt  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FIG = HERE / "figures"
DATA = HERE / "data"
OUT = HERE / "chip_effect_2026-10-25.pptx"
RES = json.loads((HERE / "chip_effect_results.json").read_text(encoding="utf-8"))

NAVY = RGBColor(0x1E, 0x27, 0x61)
CHIP = RGBColor(0xE0, 0x4F, 0x55)
BARE = RGBColor(0x4A, 0x6F, 0xA5)
INK = RGBColor(0x22, 0x22, 0x22)
MUTED = RGBColor(0x5F, 0x63, 0x6B)
PALE = RGBColor(0xEE, 0xF2, 0xFA)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
FONT = "Calibri"

BANDS = [("2-10 GHz", 2.0, 10.0), ("10-17 GHz", 10.0, 17.0), ("17-20 GHz", 17.0, 20.0)]
DATE_TAG = "Data as of 2026-10-25 | stack of 2026-10-18"


# ---------- data ----------

def in_band(f, lo, hi):
    """The first band includes its lower edge (2 GHz); the others start just above it."""
    lower_ok = f >= lo if lo == BANDS[0][1] else f > lo
    return lower_ok and f <= hi


def load_run(rel):
    """Return (run_id, rows) for one run folder; copies its files into data/ once."""
    d = REPO / rel
    csv_path = d / "plots" / "all_results.csv"
    if not csv_path.exists():
        raise FileNotFoundError(f"{rel}: no plots/all_results.csv")
    dest = DATA / d.name
    dest.mkdir(parents=True, exist_ok=True)
    for src in (csv_path, d / "run_config.json"):
        if not (dest / src.name).exists():
            shutil.copy2(src, dest / src.name)
    (dest / "source.txt").write_text(str(d) + "\n", encoding="utf-8")
    with open(csv_path, newline="", encoding="utf-8") as fh:
        rows = []
        for r in csv.DictReader(fh):
            r["freq_ghz"] = float(r["freq_ghz"])
            r["s11_db"] = float(r["s11_db"])
            r["s21_db"] = float(r["s21_db"])
            rows.append(r)
    combos = {r["combo_id"] for r in rows}
    if len(combos) > 1 and "default" in combos:
        rows = [r for r in rows if r["combo_id"] == "default"]
    return d.name, rows


def stats(rows, lo, hi):
    sel = [r for r in rows if in_band(r["freq_ghz"], lo, hi)]
    s11 = [r["s11_db"] for r in sel]
    s21 = [r["s21_db"] for r in sel]
    return {
        "n": len(sel),
        "s11": sum(s11) / len(s11),
        "clean": 100.0 * sum(x > -3.0 for x in s21) / len(s21),
    }


def find_labelled_runs(label):
    """Every run folder whose run_config.json carries the label, with a finished CSV."""
    found = []
    patterns = [REPO / "runs" / "run_*" / "run_config.json",
                REPO / ".claude" / "worktrees" / "*" / "runs" / "run_*" / "run_config.json"]
    for pat in patterns:
        for cfg in glob.glob(str(pat)):
            try:
                c = json.loads(Path(cfg).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if c.get("label") != label:
                continue
            d = Path(cfg).parent
            if (d / "plots" / "all_results.csv").exists():
                found.append(str(d.relative_to(REPO)).replace("\\", "/"))
    return sorted(set(found))


# ---------- figures ----------

def make_figure(fname, panels, ylim_s11=(-40, 0), ylim_s21=(-30, 2)):
    """panels: list of (title, ylabel, series) with series = [(label, rows, color, linestyle)]."""
    fig, axes = plt.subplots(1, len(panels), figsize=(10, 4.4), dpi=200)
    if len(panels) == 1:
        axes = [axes]
    for ax, (title, ylabel, series) in zip(axes, panels):
        for label, rows, color, ls in series:
            color = "#" + str(color)
            ax.plot([r["freq_ghz"] for r in rows],
                    [r["s11_db"] if "S11" in ylabel else r["s21_db"] for r in rows],
                    color=color, linestyle=ls, linewidth=1.4, label=label)
        for x in (10, 17):
            ax.axvline(x, color="#9AA0AC", linestyle=":", linewidth=1)
        if "S21" in ylabel:
            ax.axhline(-3, color="#9AA0AC", linestyle="--", linewidth=0.8)
        ax.set_title(title, fontsize=11, color="#222222", loc="left")
        ax.set_xlabel("Frequency (GHz)", fontsize=9)
        ax.set_ylabel(ylabel, fontsize=9)
        ax.set_xlim(2, 20)
        ax.set_ylim(*(ylim_s11 if "S11" in ylabel else ylim_s21))
        ax.tick_params(labelsize=8)
        ax.grid(True, color="#E6E8EE", linewidth=0.8)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
        ax.legend(fontsize=8, frameon=False, loc="lower left")
    fig.tight_layout()
    path = FIG / fname
    fig.savefig(path, facecolor="white")
    plt.close(fig)
    return path


# ---------- pptx helpers ----------

def new_slide(prs, title):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(0.6), Inches(0.35), Inches(12.1), Inches(0.9))
    box.name = "Title"
    tf = box.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = 0
    run = tf.paragraphs[0].add_run()
    run.text = title
    run.font.size = Pt(30)
    run.font.bold = True
    run.font.name = FONT
    run.font.color.rgb = NAVY
    footer(slide)
    return slide


def footer(slide):
    box = slide.shapes.add_textbox(Inches(0.6), Inches(6.95), Inches(12.1), Inches(0.35))
    box.name = "Footer"
    tf = box.text_frame
    tf.margin_left = tf.margin_right = 0
    run = tf.paragraphs[0].add_run()
    run.text = DATE_TAG
    run.font.size = Pt(10)
    run.font.name = FONT
    run.font.color.rgb = MUTED


def text(slide, x, y, w, h, paras, size=16, color=INK, bold=False, bullets=False, space=6, name="Body"):
    box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    box.name = name
    tf = box.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = 0
    for i, para in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(space)
        r = p.add_run()
        r.text = para
        r.font.size = Pt(size)
        r.font.name = FONT
        r.font.bold = bold
        r.font.color.rgb = color
        if bullets:
            pPr = p._p.get_or_add_pPr()
            pPr.set("marL", str(Emu(Inches(0.25))))
            pPr.set("indent", str(-Emu(Inches(0.25))))
            pPr.append(pPr.makeelement(qn("a:buChar"), {"char": "•"}))
    return box


def callout(slide, x, y, w, h, heading, paras, size=14):
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.name = "Callout"
    shape.adjustments[0] = 0.06
    shape.fill.solid()
    shape.fill.fore_color.rgb = PALE
    shape.line.fill.background()
    shape.shadow.inherit = False
    tf = shape.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0.2)
    tf.margin_top = tf.margin_bottom = Inches(0.15)
    tf.vertical_anchor = MSO_ANCHOR.TOP
    p = tf.paragraphs[0]
    p.space_after = Pt(6)
    r = p.add_run()
    r.text = heading
    r.font.size = Pt(size + 1)
    r.font.bold = True
    r.font.name = FONT
    r.font.color.rgb = NAVY
    for para in paras:
        p = tf.add_paragraph()
        p.space_after = Pt(5)
        r = p.add_run()
        r.text = para
        r.font.size = Pt(size)
        r.font.name = FONT
        r.font.color.rgb = INK
    return shape


def table(slide, x, y, w, rows, col_w, size=13, row_h=0.42, name="Table"):
    shape = slide.shapes.add_table(len(rows), len(rows[0]), Inches(x), Inches(y),
                                   Inches(w), Inches(row_h * len(rows)))
    shape.name = name
    t = shape.table
    for j, wd in enumerate(col_w):
        t.columns[j].width = Inches(wd)
    for i, row in enumerate(rows):
        for j, val in enumerate(row):
            cell = t.cell(i, j)
            cell.text = str(val)
            cell.margin_left = cell.margin_right = Inches(0.07)
            cell.fill.solid()
            cell.fill.fore_color.rgb = NAVY if i == 0 else (PALE if i % 2 == 0 else WHITE)
            for p in cell.text_frame.paragraphs:
                p.font.size = Pt(size)
                p.font.name = FONT
                p.font.bold = i == 0
                p.font.color.rgb = WHITE if i == 0 else INK
    return shape


def notes(slide, body):
    slide.notes_slide.notes_text_frame.text = body


def fmt(v):
    return f"{v:+.2f}" if v is not None else "n/a"


# ---------- build ----------

def build():
    FIG.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)

    chip_id, chip = load_run(RES["main_pair"]["chip"])
    bare_id, bare = load_run(RES["main_pair"]["bare"])
    rep_id, rep = load_run(RES["main_pair"]["chip_repeat"])
    ped = {k: load_run(v) for k, v in RES["pedestal"].items()}
    sub = [(item, *load_run(item["run"])) for item in RES["substrate_bare"]]

    fig_s11 = make_figure("s11_chip_vs_bare.png", [
        ("S11, chip vs bare (TMM 10i, 0.2 mm trace)", "S11 (dB)", [
            ("Bare board", bare, BARE, "-"),
            ("Chip on", chip, CHIP, "-"),
            ("Chip on, repeat", rep, CHIP, ":"),
        ]),
    ])
    fig_s21 = make_figure("s21_chip_vs_bare.png", [
        ("S21, chip vs bare (TMM 10i, 0.2 mm trace)", "S21 (dB)", [
            ("Bare board", bare, BARE, "-"),
            ("Chip on", chip, CHIP, "-"),
            ("Chip on, repeat", rep, CHIP, ":"),
        ]),
    ])
    fig_ped = make_figure("pedestal_B_vs_C.png", [
        ("S11, pedestal B and C", "S11 (dB)", [
            ("B: rounded square 6.2 mm", ped["B"][1], BARE, "-"),
            ("C: circle 6.25 mm", ped["C"][1], CHIP, "-"),
        ]),
        ("S21, pedestal B and C", "S21 (dB)", [
            ("B: rounded square 6.2 mm", ped["B"][1], BARE, "-"),
            ("C: circle 6.25 mm", ped["C"][1], CHIP, "-"),
        ]),
    ])

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # 1 Title
    s = prs.slides.add_slide(prs.slide_layouts[6])
    bg = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, prs.slide_height)
    bg.name = "Background"
    bg.fill.solid()
    bg.fill.fore_color.rgb = NAVY
    bg.line.fill.background()
    text(s, 0.8, 2.2, 11.5, 1.4, ["Does the chip cause the S11 mismatch?"], size=44, color=WHITE, bold=True, name="Title")
    text(s, 0.8, 3.6, 11.5, 1.0,
         ["Chip on vs bare board in the microwave package: S11 and S21, 2-20 GHz"],
         size=22, color=RGBColor(0xCA, 0xDC, 0xFC))
    text(s, 0.8, 5.6, 11.5, 0.6, ["Status report, 2026-10-25 | stack of 2026-10-18"],
         size=14, color=RGBColor(0xCA, 0xDC, 0xFC))
    notes(s, "Source: runs listed on slide 3. Regenerate with .ai_agent/tools/analysis/make_report.py.")

    # 2 Question and setup
    s = new_slide(prs, "The question and the setup")
    text(s, 0.6, 1.4, 6.3, 5.2, [
        "Question: does the die on the CPW line, with its pedestal recess and wirebonds, create the impedance mismatch seen in S11?",
        "Package: aluminium box, lid with a relief channel over the signal trace (1.2 mm lid, 0.3 mm relief).",
        "Boards: TMM 10i (the board that shows the mismatch); RO3003 and RO4003 bare only, for comparison.",
        "Chip: silicon die, 6.3 mm square, on a pedestal recess in the box floor, with wirebonds.",
        "Line: CPW, 0.2 mm trace, gap solved for 50 ohm. 0.381 mm board, 50 x 25 mm.",
    ], size=16, bullets=True, space=10)
    table(s, 7.3, 1.5, 5.4, [
        ["Solver setting", "Value"],
        ["Solution type", "DrivenModal"],
        ["Band and points", "2-20 GHz, 73 points"],
        ["Passes (max, dS)", "4, 0.05"],
        ["Reference plane", "SMP connector"],
        ["Trace / gap", "0.2 mm / solved for 50 ohm"],
        ["Lid / relief", "1.2 mm / 0.3 mm"],
    ], [2.4, 3.0], size=13)
    text(s, 7.3, 4.9, 5.4, 1.2, [
        "The connector launch is the main reflection source in these models. The 0.48 mm pad to 0.2 mm trace step is not isolated.",
    ], size=13, color=MUTED)
    notes(s, "Die size from run defaults (chip_length 6.3 mm). The brief said 6.25 mm; 6.25 mm is the pedestal circle diameter.")

    # 3 What was compared and what is valid
    s = new_slide(prs, "What was compared, and which data is valid")
    table(s, 0.6, 1.4, 12.1, [
        ["Role", "Run", "What it is", "Used?"],
        ["Bare, TMM 10i", "run_20261018_161144", "no_chip = 1, 2-20 GHz, 73 pts, 0.2 mm trace", "Yes, main pair"],
        ["Chip on, TMM 10i", "run_20261018_165006", "same settings, no_chip = 0, default pedestal", "Yes, main pair"],
        ["Chip on, repeat", "run_20261018_185704", "as chip, but min passes 3 and min converged 2", "Yes, repeat"],
        ["Pedestal B and C", "run_20261020_103237 / _150512", "2-20 GHz, 73 pts, max passes 99, dS 0.02", "Own table only"],
        ["Substrate, bare", "run_20261018_162625 / _163903", "RO3003 0.45 mm; RO4003 0.4 mm, bare", "Context only"],
        ["Excluded", "run_20261022_130851 (chip)", "INVALID: S21 about -50 dB, open circuit", "No"],
        ["Excluded", "run_20261022_125543 (bare)", "Valid but 10-14 GHz, 81 pts", "No"],
        ["Excluded", "run_20261005_183834, run_20261009_191045", "Older stack; range, points, passes differ", "No"],
    ], [2.2, 3.6, 4.3, 2.0], size=12, row_h=0.4)
    callout(s, 0.6, 5.3, 12.1, 1.5, "What went wrong on 2026-10-22", [
        "The chip run came out as an open circuit. The web form carried include_wirebonds = False and perfect_e_box = False. The run is not a result and is not used here.",
    ], size=13)
    notes(s, "Chip vs bare differ only in no_chip. The bare run sets pedestal_depth = 0 explicitly; the chip run uses the default 0.5 mm, and the box height stays the same because floor_width + pedestal_depth is fixed with the screws on. chip_trace_width is set on the chip run only; a bare board ignores it.")

    # 4 S11
    main_bands = [(name, stats(bare, lo, hi), stats(chip, lo, hi), stats(rep, lo, hi)) for name, lo, hi in BANDS]
    s = new_slide(prs, "S11: band means match with and without the chip")
    s.shapes.add_picture(str(fig_s11), Inches(0.6), Inches(1.45), width=Inches(7.7))
    rows = [["Band", "Bare", "Chip on", "Chip minus bare"]]
    for name, b, c, _ in main_bands:
        rows.append([name, f"{b['s11']:.2f} dB", f"{c['s11']:.2f} dB", f"{c['s11'] - b['s11']:+.2f} dB"])
    table(s, 8.6, 1.6, 4.1, rows, [1.2, 0.9, 1.0, 1.0], size=12)
    text(s, 8.6, 3.9, 4.1, 2.6, [
        "Mean S11 over each band, dB.",
        "The -7 dB below 10 GHz is there with no chip.",
        "The means hide the notches: the deepest dip is -23.5 dB bare at 3.5 GHz and -41.6 dB with the chip at 3.25 GHz. Point by point the curves differ by up to 26 dB below 10 GHz and 30 dB at 10-17 GHz.",
    ], size=13, color=INK, space=8)
    notes(s, "Bands: 2-10 GHz f <= 10 (33 points), 10-17 GHz 10 < f <= 17 (28), 17-20 GHz f > 17 (12). Mean of S11 in dB over each band.")

    # 5 S21
    s = new_slide(prs, "S21: the chip reshapes the notches above 15 GHz")
    s.shapes.add_picture(str(fig_s21), Inches(0.6), Inches(1.45), width=Inches(7.7))
    rows = [["Band", "Bare, S21 > -3 dB", "Chip on, S21 > -3 dB"]]
    for name, b, c, _ in main_bands:
        rows.append([name, f"{b['clean']:.0f} %", f"{c['clean']:.0f} %"])
    table(s, 8.6, 1.6, 4.1, rows, [1.3, 1.4, 1.4], size=12)
    text(s, 8.6, 3.5, 4.1, 3.0, [
        "Share of points with S21 above -3 dB, per band.",
        "17-20 GHz has 12 points, so one point is 8 %. The chip-on run has 2 clean points there against 1 for bare: a difference of one point.",
        "Below 15 GHz the curves track each other. Above it the chip moves the notches: the deepest 17-20 GHz dip is -31 dB bare and -58 dB with the chip, both at 19.75 GHz.",
    ], size=13, space=8)
    notes(s, "Clean share is the fraction of points with S21 > -3 dB. The 17-20 GHz band has only 12 points.")

    # 6 Chip minus bare, substrate context
    s = new_slide(prs, "Band means differ by at most 0.5 dB; the notches move")
    rows = [["Band", "Bare", "Chip on", "Repeat of chip", "Chip minus bare"]]
    for name, b, c, r in main_bands:
        rows.append([name, f"{b['s11']:.2f}", f"{c['s11']:.2f}", f"{r['s11']:.2f}", f"{c['s11'] - b['s11']:+.2f}"])
    table(s, 0.6, 1.5, 6.3, rows, [1.4, 1.1, 1.2, 1.5, 1.1], size=12)
    text(s, 0.6, 3.6, 6.3, 0.6, ["Mean S11 (dB). The repeat differs from the chip run only in solver passes."],
         size=12, color=MUTED)
    sub_rows = [["Board (bare)", "Trace", "2-10 GHz", "10-17 GHz", "17-20 GHz"]]
    tmm = [("TMM 10i (bare, main pair)", "0.2 mm", bare)]
    for item, sid, srows in sub:
        tmm.append((f"{item['board']} (bare)", f"{item['trace_mm']:.2f} mm", srows))
    for label, trace, srows in tmm:
        vals = [stats(srows, lo, hi)["s11"] for _, lo, hi in BANDS]
        sub_rows.append([label, trace] + [f"{v:.1f} dB" for v in vals])
    table(s, 7.2, 1.5, 5.5, sub_rows, [2.1, 0.8, 0.85, 0.9, 0.85], size=11)
    callout(s, 7.2, 3.8, 5.5, 2.6, "Read this with care", [
        "The RO3003 and RO4003 bare runs are not a clean trace-width test: they change the board and the trace together.",
        "What they do show is that the -7 dB belongs to TMM 10i, not to the package geometry.",
        "The repeat agrees with the chip run within 0.1 dB, but that rests on one pair.",
    ], size=12)
    text(s, 0.6, 4.4, 6.3, 2.2, [
        "Chip minus bare is -0.5 dB at 2-10 GHz, the chip looking slightly better.",
        "Point by point the notches move, so a band mean is the wrong place to look for a chip effect.",
        "The old notes said the chip makes every band worse. That was on the older stack, before the new lid and 0.2 mm trace.",
    ], size=14, bullets=True, space=8)
    notes(s, "The 2026-10-18 runs are on the stack before PRs #93 and #94 (merged 2026-10-22).")

    # 7 Pedestal B vs C
    s = new_slide(prs, "Pedestal shape B vs C: no difference beyond noise")
    s.shapes.add_picture(str(fig_ped), Inches(0.6), Inches(1.45), width=Inches(8.4))
    ped_bands = [(name, stats(ped["B"][1], lo, hi), stats(ped["C"][1], lo, hi)) for name, lo, hi in BANDS]
    rows = [["Band", "B S11", "C S11", "B clean", "C clean"]]
    for name, b, c in ped_bands:
        rows.append([name, f"{b['s11']:.1f} dB", f"{c['s11']:.1f} dB", f"{b['clean']:.0f} %", f"{c['clean']:.0f} %"])
    table(s, 9.2, 1.6, 3.6, rows, [1.0, 0.7, 0.7, 0.6, 0.6], size=10, row_h=0.4)
    text(s, 9.2, 3.7, 3.6, 3.0, [
        "B: rounded square, 6.2 mm, R 1.0 mm. C: circle, 6.25 mm.",
        "Both use the same board and trace, one run each (2026-10-20).",
        "These runs used max passes 99 and dS 0.02, so compare them only with each other, not with the slide 4-6 numbers.",
    ], size=12, space=6)
    notes(s, "Runs run_20261020_103237 (B) and run_20261020_150512 (C). Both logs show repeated 'Error in intersection. Reverting Operation' messages after the model is saved; not yet tied to a cause.")

    # 8 Conclusion and next steps
    s = new_slide(prs, "Conclusion and next steps")
    text(s, 0.6, 1.4, 6.0, 5.2, [
        "The -7 dB below 10 GHz on TMM 10i is present without the chip. The bare board gives about -6.8 dB; the chip gives about -7.3 dB.",
        "Band means change by at most 0.5 dB, but the chip moves individual notches by up to tens of dB, so the band means alone cannot settle the question.",
        "Pedestal shape B and C: no difference beyond noise.",
        "Not shown: whether the die line or the wirebonds cause anything. This pair has no bare-with-wirebonds case, so the data cannot split them.",
    ], size=16, bullets=True, space=12)
    callout(s, 7.0, 1.5, 5.7, 4.9, "Next", [
        "AEDT mock: separate chip impedance from wirebond effects.",
        "Substrate x pedestal matrix: queued 2026-10-25; this slide fills in when runs labelled 'matrix 2026-10-25' finish (slide 9).",
        "Repeat the main pair on the current main (PRs #93 and #94 merged 2026-10-22) to confirm the 0.2 mm result.",
        "A second repeat of the bare board to put a real noise number on the table.",
    ], size=15)
    notes(s, "Conclusions are limited to one bare/chip pair and one repeat on the 2026-10-18 stack.")

    # 9 Matrix placeholder or results
    label = RES["matrix_label"]
    matrix_ids = find_labelled_runs(label)
    matrix_rows = []
    for rel in matrix_ids:
        rid, rows = load_run(rel)
        cfg = json.loads((REPO / rel / "run_config.json").read_text(encoding="utf-8"))
        pd = cfg.get("parameter_defaults", {})
        mat = cfg.get("analysis_settings", {}).get("materials", {}).get("mat_pcb", "?")
        whole = stats(rows, 2.0, 20.0)
        matrix_rows.append([rid, mat, f"{pd.get('pedestal_depth', 'default')}", f"{whole['s11']:.1f} dB",
                            f"{whole['clean']:.0f} %"])
    if not matrix_rows:
        s = new_slide(prs, "Substrate x pedestal matrix: results pending")
        text(s, 0.6, 1.5, 12.1, 2.5, [
            f"Queued 2026-10-25. This slide fills in when runs labelled '{label}' finish.",
            "The matrix runs will be on the newer main, so compare them with each other, not directly with slides 4-6.",
        ], size=18, space=12)
        callout(s, 0.6, 4.2, 12.1, 2.2, "How the label gets there", [
            "Label a run on the web form; the label is written to run_config.json.",
            f"Rerun .ai_agent/tools/analysis/make_report.py once the runs have a results CSV (plots/all_results.csv).",
        ], size=14)
        notes(s, "Placeholder. No runs with the matrix label had a results CSV when this deck was built.")
    else:
        s = new_slide(prs, "Substrate x pedestal matrix: first results")
        table(s, 0.6, 1.5, 12.1, [["Run", "Board", "Pedestal depth", "Mean S11, 2-20 GHz", "S21 > -3 dB"]] + matrix_rows,
              [3.2, 3.0, 2.0, 2.4, 1.5], size=13)
        text(s, 0.6, 1.5 + 0.42 * (len(matrix_rows) + 1) + 0.4, 12.1, 1.5, [
            "Matrix runs are on the newer main, so compare them only with each other.",
        ], size=14, color=MUTED)
        notes(s, f"Runs labelled '{label}': {', '.join(matrix_ids)}")

    prs.save(OUT)
    print(f"wrote {OUT}")
    print(f"matrix runs found: {len(matrix_ids)}")


if __name__ == "__main__":
    build()

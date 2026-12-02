"""Build progress_PI_2026-10-29.pptx (draft 2): progress of the microwave-package project, for the PI.

Run with the SYSTEM Python (it has matplotlib, python-pptx, numpy, scipy; the
project .venv does not):

    python .ai_agent/tools/analysis/make_progress_deck.py

Draft 2 adds the chip result (passivity-screened, from each Touchstone file) and the
launch-only study (launch_runs.json, runs/<id>/models/default/launch_summary.json).

Reads:
  progress_runs.json     which runs go where (substrate triples, chip pairs)
  runs/<id>/models/default/results.csv, run_config.json, state.json   (read-only)
  data/<id>/             copy of each used run's files; used when runs/ lacks the run

Writes:
  data/<id>/             copies (results.csv, run_config.json, source.txt)
  figures/prog_*.png     matplotlib figures
  progress_PI_2026-10-29.pptx

Extending: the chip slide (10) fills itself when results.csv exists for the
runs listed under chip_pairs in progress_runs.json. Add runs or pairs there and
rerun. Every number on a slide is computed here from a CSV or quoted from a
named source file (noted in the speaker notes).
"""

import csv
import json
import shutil
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.patches import Circle, Rectangle  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE  # noqa: E402
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # noqa: E402
from pptx.oxml.ns import qn  # noqa: E402
from pptx.util import Emu, Inches, Pt  # noqa: E402
from scipy.signal import find_peaks  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FIG = HERE / "figures"
DATA = HERE / "data"
OUT = HERE / "progress_PI_2026-10-29.pptx"
CFG = json.loads((HERE / "progress_runs.json").read_text(encoding="utf-8"))

NAVY = RGBColor(0x1E, 0x27, 0x61)
RED = RGBColor(0xE0, 0x4F, 0x55)
BLUE = RGBColor(0x4A, 0x6F, 0xA5)
INK = RGBColor(0x22, 0x22, 0x22)
MUTED = RGBColor(0x5F, 0x63, 0x6B)
PALE = RGBColor(0xEE, 0xF2, 0xFA)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
ICE = RGBColor(0xCA, 0xDC, 0xFC)
AMBER = RGBColor(0xFF, 0xF1, 0xD6)
FONT = "Calibri"
HEX = {"TMM": "#E04F55", "RO3003": "#1E2761", "RO4003": "#4A9A8C"}
DATE_TAG = "Progress update 2026-10-29 | data as of 2026-10-29"
C_MM_NS = 299.792458  # mm per ns

BANDS = [(2.0, 6.0), (6.0, 10.0), (10.0, 14.0), (14.0, 20.0)]
BAND_NAMES = [f"{a:g}-{b:g} GHz" for a, b in BANDS]


# ---------- data ----------

def run_dir(rid):
    return REPO / "runs" / rid


def load_results(rid):
    """DataFrame-like dict of numpy arrays, or None if the run has no results.csv yet."""
    src = run_dir(rid) / "models" / "default" / "results.csv"
    dest = DATA / rid
    if src.exists():
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest / "results.csv")
        for extra in ("run_config.json", "state.json"):
            if (run_dir(rid) / extra).exists():
                shutil.copy2(run_dir(rid) / extra, dest / extra)
        (dest / "source.txt").write_text(str(src) + "\n", encoding="utf-8")
        path = src
    elif (dest / "results.csv").exists():
        path = dest / "results.csv"
    else:
        return None
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    cols = ["freq_ghz", "s11_db", "s11_deg", "s21_db", "s21_deg", "s22_db", "s22_deg"]
    return {c: np.array([float(r[c]) for r in rows]) for c in cols}


def run_info(rid):
    """Label, solver settings and queue state of a run."""
    base = run_dir(rid) if (run_dir(rid) / "run_config.json").exists() else DATA / rid
    cfg = json.loads((base / "run_config.json").read_text(encoding="utf-8"))
    a = cfg["analysis_settings"]
    st = {}
    if (base / "state.json").exists():
        st = json.loads((base / "state.json").read_text(encoding="utf-8"))
    combo = (st.get("combos") or {}).get("default", {})
    return {
        "label": cfg.get("label", ""),
        "created": cfg.get("created_at", "")[:16].replace("T", " "),
        "points": a["sweep_points"], "passes": a["max_passes"], "dS": a["max_delta_s"],
        "min_passes": a["min_passes"],
        "mat_pcb": a["materials"]["mat_pcb"], "mat_chip": a["materials"]["mat_chip"],
        "bonds": a["materials"]["include_wirebonds"], "perfect_e": a["materials"]["perfect_e_box"],
        "no_chip": cfg["parameter_defaults"].get("no_chip"),
        "ped": cfg["parameter_defaults"].get("pedestal_depth"),
        "stage": st.get("stage", "?"), "queue": combo.get("queue_status"),
    }


def decimate(d, step=0.25):
    """Keep the points on the 0.25 GHz grid (the quick runs' grid)."""
    keep = np.isclose((d["freq_ghz"] / step) % 1, 0, atol=1e-6) | np.isclose((d["freq_ghz"] / step) % 1, 1, atol=1e-6)
    return {k: v[keep] for k, v in d.items()}


def band_means(d):
    """Mean S11 and S21 in dB over the four closed bands [lo, hi] (edge points count in both)."""
    f = d["freq_ghz"]
    out = []
    for lo, hi in BANDS:
        m = (f >= lo - 1e-9) & (f <= hi + 1e-9)
        out.append((float(d["s11_db"][m].mean()), float(d["s21_db"][m].mean())))
    return out


def gamma(d, key="s11"):
    return 10 ** (d[key + "_db"] / 20) * np.exp(1j * np.deg2rad(d[key + "_deg"]))


def impulse_response(d, n_pad=1 << 14):
    """Band-limited impulse response of S11: Hann window over the measured band, zero-padded.
    Returns time (ns) and |h| scaled so a lone reflection of coefficient G reads G."""
    f = d["freq_ghz"]
    df = float(np.median(np.diff(f)))
    w = np.hanning(len(f))
    spec = np.zeros(n_pad, complex)
    spec[np.round(f / df).astype(int)] = gamma(d) * w
    h = np.fft.ifft(spec) * n_pad / w.sum()
    t = np.arange(n_pad) / (n_pad * df)
    return t, np.abs(h)


def peak_list(t, env, tmax=1.0, height=0.05):
    sel = t < tmax
    pk, _ = find_peaks(env[sel], height=height)
    return [(float(t[p]), float(env[p])) for p in pk]


def ripple_peaks(d, prom11=0.5, prom21=0.2):
    """S11 maxima (dB) and S21 minima with prominence, for the standing-wave ripple."""
    f = d["freq_ghz"]
    p11, _ = find_peaks(d["s11_db"], prominence=prom11)
    p21, _ = find_peaks(-d["s21_db"], prominence=prom21)
    return f[p11], f[p21]


def ripple_period(peaks, lo=3.0, hi=17.5):
    """Mean spacing of the ripple maxima in [lo, hi] GHz; maxima closer than 0.6 x the upper-quartile
    spacing to the previous kept one are extra features (box-mode notches) and are dropped."""
    pk = np.array([x for x in peaks if lo <= x <= hi])
    med = float(np.percentile(np.diff(pk), 75))
    kept = [pk[0]]
    for x in pk[1:]:
        if x - kept[-1] >= 0.6 * med:
            kept.append(x)
    return float((kept[-1] - kept[0]) / (len(kept) - 1)), kept


# ---------- figures ----------

def style_ax(ax, xl="Frequency (GHz)", yl=""):
    ax.set_xlabel(xl, fontsize=12)
    ax.set_ylabel(yl, fontsize=12)
    ax.tick_params(labelsize=11)
    ax.grid(True, color="#E6E8EE", linewidth=0.8)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)


def save(fig, name):
    path = FIG / name
    fig.savefig(path, facecolor="white", dpi=200)
    plt.close(fig)
    return path


def fig_architecture():
    """Side-section sketch of the package (not to scale)."""
    fig, ax = plt.subplots(figsize=(6.4, 4.3))
    ax.set_xlim(0, 20)
    ax.set_ylim(0, 13.5)
    ax.axis("off")
    ax.add_patch(Rectangle((1.5, 1), 17, 3.2, fc="#9AA3B5", ec="#222"))            # box
    ax.add_patch(Rectangle((2.5, 4.2), 15, 0.7, fc="#D9B76A", ec="#222"))          # board
    ax.add_patch(Rectangle((8.2, 3.2), 3.6, 1.0, fc="white", ec="#222"))           # recess
    ax.add_patch(Rectangle((8.3, 4.9), 3.4, 0.55, fc="#6B7A99", ec="#222"))        # chip
    ax.add_patch(Rectangle((1.5, 4.9), 17, 1.6, fc="#C9CFDB", ec="#222"))          # lid
    ax.add_patch(Rectangle((2.5, 4.9), 15, 0.35, fc="white", ec="none"))           # relief channel
    ax.add_patch(Rectangle((8.3, 4.9), 3.4, 0.55, fc="#6B7A99", ec="#222"))
    for x0, s in ((0.2, 1), (19.8, -1)):                                           # SMP connectors
        ax.add_patch(Rectangle((x0 if s > 0 else x0 - 3.0, 4.2), 3.0, 0.7, fc="#E04F55", ec="#222"))
    ax.plot([7.9, 8.6, 11.4, 12.1], [4.95, 5.9, 5.9, 4.95], color="#1E2761", lw=2)  # wire bond sketch
    for txt, xy, xt in (("Aluminium box", (5.0, 2.6), (4.0, 0.0)), ("CPW board", (4.0, 4.55), (1.0, 8.2)),
                        ("Lid with relief channel", (13.0, 5.8), (10.4, 9.4)), ("Silicon chip + wirebonds", (9.4, 5.9), (1.8, 10.6)),
                        ("Pedestal recess", (10.0, 3.7), (11.8, 0.0)), ("WR-SMP connector", (18.0, 4.55), (14.6, 7.6))):
        ax.annotate(txt, xy=xy, xytext=xt, fontsize=12, color="#222",
                    arrowprops=dict(arrowstyle="-", color="#5F636B", lw=1))
    path = FIG / "prog_architecture.png"
    fig.savefig(path, facecolor="white", dpi=200, bbox_inches="tight", pad_inches=0.05)
    plt.close(fig)
    return path


def fig_box_modes():
    """Lowest box mode against PCB length: RESULTS_CONCLUSIONS.md, eigenmode sweep 0928_163245."""
    length = [40, 45, 50, 55, 60, 65, 70]
    f1 = [4.25, 3.49, 2.97, 2.57, 2.27, 2.02, 1.83]
    fig, ax = plt.subplots(figsize=(6.2, 4.4))
    ax.plot(length, f1, "o-", color="#1E2761", lw=2.4, ms=8)
    for x, y in zip(length, f1):
        ax.annotate(f"{y:.2f}", (x, y), textcoords="offset points", xytext=(0, 9), ha="center", fontsize=11)
    ax.set_ylim(0, 5)
    ax.set_xlim(37, 73)
    style_ax(ax, "PCB length (mm)", "Lowest box mode (GHz)")
    ax.set_title("Eigenmode sweep, 25 mm wide board (older design, 2026-09-28)", fontsize=12, loc="left", color="#222")
    return save(fig, "prog_box_modes.png")


def overlay(series, ycol, ylabel, fname, ylim, figsize=(6.0, 3.6), title=None, xlim=(2, 20)):
    fig, ax = plt.subplots(figsize=figsize)
    for label, d, color, ls, lw in series:
        ax.plot(d["freq_ghz"], d[ycol], color=color, ls=ls, lw=lw, label=label)
    ax.set_xlim(*xlim)
    ax.set_ylim(*ylim)
    style_ax(ax, yl=ylabel)
    ax.legend(fontsize=11, frameon=False, loc="lower left")
    if title:
        ax.set_title(title, fontsize=12, loc="left", color="#222")
    fig.tight_layout()
    return save(fig, fname)


def fig_substrate(subs):
    fig, axes = plt.subplots(1, 2, figsize=(12.1, 3.35))
    for ax, col, yl, yl_lim in ((axes[0], "s11_db", "S11 (dB)", (-35, 0)), (axes[1], "s21_db", "S21 (dB)", (-30, 1))):
        for s in subs:
            d = s["flat_data"]
            ax.plot(d["freq_ghz"], d[col], color=HEX[s["key"]], lw=1.7, label=f"{s['name']} ({s['settings']}, {len(d['freq_ghz'])} pts)")
        ax.set_xlim(2, 20)
        ax.set_ylim(*yl_lim)
        style_ax(ax, yl=yl)
    axes[1].legend(fontsize=11, frameon=False, loc="lower left")
    fig.tight_layout()
    return save(fig, "prog_substrate.png")


def fig_recess(sub):
    fig, ax = plt.subplots(figsize=(7.2, 4.0))
    for key, color, ls in (("flat", "#222222", "-"), ("square", "#E04F55", "-"), ("circle", "#4A6FA5", "--")):
        d = sub[key + "_data"]
        ax.plot(d["freq_ghz"], d["s21_db"], color=color, ls=ls, lw=1.5, label={"flat": "flat floor (no recess)", "square": "square recess", "circle": "circle recess"}[key])
    ax.set_xlim(2, 20)
    ax.set_ylim(-30, 1)
    ax.axvspan(15.2, 16.2, color="#FFF1D6")
    style_ax(ax, yl="S21 (dB)")
    ax.legend(fontsize=11, frameon=False, loc="lower left")
    fig.tight_layout()
    return save(fig, "prog_recess_tmm.png")


def fig_ripple(d, peaks11, peaks21):
    fig, axes = plt.subplots(2, 1, figsize=(7.4, 4.6), sharex=True)
    f = d["freq_ghz"]
    axes[0].plot(f, d["s21_db"], color="#1E2761", lw=2)
    axes[0].plot(peaks21, np.interp(peaks21, f, d["s21_db"]), "v", color="#E04F55", ms=9)
    style_ax(axes[0], xl="", yl="S21 (dB)")
    axes[1].plot(f, d["s11_db"], color="#1E2761", lw=2)
    axes[1].plot(peaks11, np.interp(peaks11, f, d["s11_db"]), "^", color="#E04F55", ms=9)
    style_ax(axes[1], yl="S11 (dB)")
    for x in peaks11:
        axes[0].axvline(x, color="#E04F55", lw=0.8, ls=":")
        axes[1].axvline(x, color="#E04F55", lw=0.8, ls=":")
    axes[0].set_xlim(2, 20)
    fig.tight_layout()
    return save(fig, "prog_ripple.png")


def fig_tdr(subs):
    fig, ax = plt.subplots(figsize=(7.4, 4.3))
    marks = {}
    for s in subs:
        t, env = impulse_response(s["flat_data_dec"] if s["key"] == "TMM" else s["flat_data"])
        sel = t < 0.9
        ax.plot(t[sel], env[sel], color=HEX[s["key"]], lw=2.2, label=f"{s['name']}")
        marks[s["key"]] = peak_list(t, env)
        for tp, hp in marks[s["key"]]:
            if hp > 0.15:
                ax.plot([tp], [hp], "o", color=HEX[s["key"]], ms=7)
    ax.set_xlim(0, 0.9)
    ax.set_ylim(0, 0.55)
    style_ax(ax, "Round-trip time (ns)", "|reflection| (linear)")
    ax.legend(fontsize=11, frameon=False, loc="upper right")
    fig.tight_layout()
    return save(fig, "prog_tdr.png"), marks


def smith_axes(ax):
    th = np.linspace(0, 2 * np.pi, 400)
    ax.plot(np.cos(th), np.sin(th), color="#5F636B", lw=1.2)
    for r in (0.2, 0.5, 1, 2, 5):
        ax.plot(r / (1 + r) + np.cos(th) / (1 + r), np.sin(th) / (1 + r), color="#D5D9E2", lw=0.8)
    for x in (0.2, 0.5, 1, 2, 5):
        for sgn in (1, -1):
            cx, cy, rad = 1.0, sgn / x, 1 / x
            px, py = cx + rad * np.cos(th), cy + rad * np.sin(th)
            m = px ** 2 + py ** 2 <= 1.0001
            ax.plot(np.where(m, px, np.nan), np.where(m, py, np.nan), color="#D5D9E2", lw=0.8)
    ax.axhline(0, color="#D5D9E2", lw=0.8)
    ax.plot([0], [0], "+", color="#5F636B", ms=8)
    ax.set_xlim(-1.05, 1.05)
    ax.set_ylim(-1.05, 1.05)
    ax.set_aspect("equal")
    ax.axis("off")


def fig_smith(subs):
    fig, axes = plt.subplots(1, 2, figsize=(10.4, 5.0))
    sc = None
    for ax, s in zip(axes, [x for x in subs if x["key"] in ("RO3003", "TMM")][::-1]):
        smith_axes(ax)
        d = s["flat_data"]
        g = gamma(d)
        ax.plot(g.real, g.imag, color="#9AA0AC", lw=0.8, zorder=2)
        sc = ax.scatter(g.real, g.imag, c=d["freq_ghz"], cmap="viridis", s=14 if len(g) > 100 else 30, zorder=3, vmin=2, vmax=20)
        ax.set_title(f"{s['name']} (S11, {len(g)} pts)", fontsize=14, color="#222")
    cb = fig.colorbar(sc, ax=axes, fraction=0.03, pad=0.02)
    cb.set_label("Frequency (GHz)", fontsize=12)
    cb.ax.tick_params(labelsize=11)
    return save(fig, "prog_smith.png")


# ---------- pptx helpers (style of make_report.py) ----------

def new_slide(prs, title, number, size=30):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    box = slide.shapes.add_textbox(Inches(0.6), Inches(0.3), Inches(12.1), Inches(1.0))
    box.name = "Title"
    tf = box.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = tf.margin_right = 0
    run = tf.paragraphs[0].add_run()
    run.text = title
    run.font.size = Pt(size)
    run.font.bold = True
    run.font.name = FONT
    run.font.color.rgb = NAVY
    footer(slide, number)
    return slide


def footer(slide, number, color=MUTED):
    box = slide.shapes.add_textbox(Inches(0.6), Inches(7.0), Inches(10.5), Inches(0.3))
    box.name = "Footer"
    tf = box.text_frame
    tf.margin_left = tf.margin_right = 0
    r = tf.paragraphs[0].add_run()
    r.text = DATE_TAG
    r.font.size = Pt(11)
    r.font.name = FONT
    r.font.color.rgb = color
    nb = slide.shapes.add_textbox(Inches(11.7), Inches(7.0), Inches(1.0), Inches(0.3))
    nb.name = "Slide number"
    tf = nb.text_frame
    tf.margin_left = tf.margin_right = 0
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.RIGHT
    r = p.add_run()
    r.text = str(number)
    r.font.size = Pt(11)
    r.font.name = FONT
    r.font.color.rgb = color


def text(slide, x, y, w, h, paras, size=16, color=INK, bold=False, bullets=False, space=8, name="Body", italic=False):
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
        r.font.italic = italic
        r.font.color.rgb = color
        if bullets:
            pPr = p._p.get_or_add_pPr()
            pPr.set("marL", str(Emu(Inches(0.25))))
            pPr.set("indent", str(-Emu(Inches(0.25))))
            pPr.append(pPr.makeelement(qn("a:buChar"), {"char": "•"}))
    return box


def callout(slide, x, y, w, h, heading, paras, size=14, fill=PALE):
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.name = "Callout"
    shape.adjustments[0] = 0.06
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.fill.background()
    shape.shadow.inherit = False
    tf = shape.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = Inches(0.2)
    tf.margin_top = tf.margin_bottom = Inches(0.12)
    tf.vertical_anchor = MSO_ANCHOR.TOP
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.LEFT
    p.space_after = Pt(6)
    r = p.add_run()
    r.text = heading
    r.font.size = Pt(size + 2)
    r.font.bold = True
    r.font.name = FONT
    r.font.color.rgb = NAVY
    for para in paras:
        p = tf.add_paragraph()
        p.alignment = PP_ALIGN.LEFT
        p.space_after = Pt(5)
        r = p.add_run()
        r.text = para
        r.font.size = Pt(size)
        r.font.name = FONT
        r.font.color.rgb = INK
    return shape


def table(slide, x, y, w, rows, col_w, size=14, row_h=0.42, name="Table", first_col_bold=False):
    shape = slide.shapes.add_table(len(rows), len(rows[0]), Inches(x), Inches(y), Inches(w), Inches(row_h * len(rows)))
    shape.name = name
    t = shape.table
    for j, wd in enumerate(col_w):
        t.columns[j].width = Inches(wd)
    for i, row in enumerate(rows):
        t.rows[i].height = Inches(row_h)
        for j, val in enumerate(row):
            cell = t.cell(i, j)
            cell.text = str(val)
            cell.margin_left = cell.margin_right = Inches(0.07)
            cell.margin_top = cell.margin_bottom = Inches(0.03)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            cell.fill.fore_color.rgb = NAVY if i == 0 else (PALE if i % 2 == 0 else WHITE)
            for p in cell.text_frame.paragraphs:
                p.font.size = Pt(size)
                p.font.name = FONT
                p.font.bold = i == 0 or (first_col_bold and j == 0)
                p.font.color.rgb = WHITE if i == 0 else INK
    return shape


def picture(slide, path, x, y, w=None, h=None, name="Figure", alt=""):
    kw = {}
    if w:
        kw["width"] = Inches(w)
    if h:
        kw["height"] = Inches(h)
    pic = slide.shapes.add_picture(str(path), Inches(x), Inches(y), **kw)
    pic.name = name
    pic._element.nvPicPr.cNvPr.set("descr", alt or name)
    return pic


def caption(slide, x, y, w, body, h=0.5):
    return text(slide, x, y, w, h, [body], size=11, color=MUTED, name="Caption", space=0)


def notes(slide, body):
    slide.notes_slide.notes_text_frame.text = body


def box_shape(slide, x, y, w, h, label, fill=PALE, color=NAVY, size=15, bold=True, sub=None):
    shape = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shape.name = "Step"
    shape.adjustments[0] = 0.12
    shape.fill.solid()
    shape.fill.fore_color.rgb = fill
    shape.line.fill.background()
    shape.shadow.inherit = False
    tf = shape.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = MSO_ANCHOR.MIDDLE
    tf.margin_left = tf.margin_right = Inches(0.1)
    p = tf.paragraphs[0]
    p.alignment = PP_ALIGN.CENTER
    r = p.add_run()
    r.text = label
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.name = FONT
    r.font.color.rgb = color
    if sub:
        p2 = tf.add_paragraph()
        p2.alignment = PP_ALIGN.CENTER
        r2 = p2.add_run()
        r2.text = sub
        r2.font.size = Pt(size - 3)
        r2.font.name = FONT
        r2.font.color.rgb = color if fill == NAVY else INK
    return shape


def arrow(slide, x1, y1, x2, y2):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1), Inches(x2), Inches(y2))
    c.name = "Arrow"
    c.line.color.rgb = NAVY
    c.line.width = Pt(2.25)
    ln = c.line._get_or_add_ln()
    ln.append(ln.makeelement(qn("a:tailEnd"), {"type": "triangle", "w": "med", "len": "med"}))
    return c


def db(v):
    return f"{v:.1f}"


# ---------- chip (passivity-screened, from the s2p) and launch-only study ----------

LAUNCH = json.loads((HERE / "launch_runs.json").read_text(encoding="utf-8"))
PASSIVE_TOL = 1.02  # |S11|^2+|S21|^2 (and the port-2 sum) above this is non-physical
CHIP_BANDS = [(2.0, 6.0), (6.0, 10.0), (10.0, 14.0), (14.0, 20.0)]
CHIP_BAND_NAMES = ["2-6 GHz", "6-10 GHz", "10-14 GHz", "14-20 GHz"]
# chip_compare.py output (the manager's numbers): chip minus bare, per band, dS11 and dS21 (dB)
CHIP_EXPECT = {
    "C2": ([0.20, 0.07, -0.98, -0.23], [-0.12, -0.13, 0.16, -3.16]),  # after the re-solve merge (chip_refined_compare.py)
    "C5": ([1.52, -3.41, 2.17, 0.75], [-0.14, 0.26, -0.53, -1.71]),
    "C6": ([1.07, -3.71, 2.08, 1.66], [-0.19, 0.47, -0.79, -1.73]),
}
LINE_COLORS = ["#E04F55", "#4A6FA5", "#4A9A8C", "#F2A541", "#8E6BBF", "#2F9E44", "#D9480F", "#1098AD", "#7F8C8D"]


def load_s2p(rid):
    """Touchstone (MA, GHz) of one run: frequency, |S11| and |S21| in dB, and the passivity mask."""
    src = run_dir(rid) / "models" / "default" / "Setup_1_Sweep_1.s2p"
    (DATA / rid).mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, DATA / rid / "Setup_1_Sweep_1.s2p")
    freq, s11, s21, passive = [], [], [], []
    ma = False
    for line in open(src, encoding="utf-8"):
        line = line.strip()
        if not line or line[0] == "!":
            continue
        if line[0] == "#":
            ma = " MA " in f" {line} "
            continue
        v = [float(x) for x in line.split()]
        assert len(v) == 9, f"{rid}: unexpected s2p line"
        freq.append(round(v[0], 4))
        s11.append(20 * np.log10(max(v[1], 1e-9)))
        s21.append(20 * np.log10(max(v[3], 1e-9)))
        p1 = v[1] ** 2 + v[3] ** 2
        p2 = v[5] ** 2 + v[7] ** 2
        passive.append(max(p1, p2) <= PASSIVE_TOL)
    assert ma, f"{rid}: s2p is not in MA format"
    return {"freq": np.array(freq), "s11_db": np.array(s11), "s21_db": np.array(s21), "mask": np.array(passive)}


def chip_band_means(d, mask):
    """Band means of |S11| and |S21| in dB over the masked points; bands as in chip_compare.py."""
    out = []
    f = d["freq"]
    for lo, hi in CHIP_BANDS:
        sel = mask & (f >= lo) & ((f < hi) | ((hi == 20.0) & (f == 20.0)))
        out.append((float(d["s11_db"][sel].mean()), float(d["s21_db"][sel].mean())))
    return out


def read_points(rid):
    """results.csv of one run as {freq: (s11_db, s21_db, passive)}; the passivity test is chip_refined_compare.py's."""
    src = run_dir(rid) / "models" / "default" / "results.csv"
    (DATA / rid).mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, DATA / rid / "results.csv")
    out = {}
    with open(src, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            f = round(float(row["freq_ghz"]), 4)
            s11, s21 = 10 ** (float(row["s11_db"]) / 20), 10 ** (float(row["s21_db"]) / 20)
            s22, s12 = 10 ** (float(row["s22_db"]) / 20), 10 ** (float(row["s12_db"]) / 20)
            out[f] = (float(row["s11_db"]), float(row["s21_db"]), max(s11 ** 2 + s21 ** 2, s12 ** 2 + s22 ** 2) <= PASSIVE_TOL)
    return out


def chip_data(p):
    """The chip run of a pair. With a refinement part, the part's value replaces the parent's wherever the
    frequency matches the parent's grid (chip_refined_compare.py); otherwise the run's own Touchstone file."""
    if not p.get("part"):
        return load_s2p(p["chip"])
    merged = read_points(p["chip"])
    part = read_points(p["part"])
    merged.update({f: v for f, v in part.items() if f in merged})
    freqs = sorted(merged)
    return {
        "freq": np.array(freqs),
        "s11_db": np.array([merged[f][0] for f in freqs]),
        "s21_db": np.array([merged[f][1] for f in freqs]),
        "mask": np.array([merged[f][2] for f in freqs]),
    }


def chip_pair(p):
    """Chip minus bare, on the points that are passive in both runs (chip_compare.py convention)."""
    b, c = load_s2p(p["bare"]), chip_data(p)
    common = np.intersect1d(b["freq"], c["freq"])
    bi = np.searchsorted(b["freq"], common)
    ci = np.searchsorted(c["freq"], common)
    joint = b["mask"][bi] & c["mask"][ci]
    bd = {"freq": common, "s11_db": b["s11_db"][bi], "s21_db": b["s21_db"][bi]}
    cd = {"freq": common, "s11_db": c["s11_db"][ci], "s21_db": c["s21_db"][ci]}
    rb, rc = chip_band_means(bd, joint), chip_band_means(cd, joint)
    return {
        "n_common": len(common), "n_joint": int(joint.sum()), "n_chip_bad": int((~c["mask"]).sum()),
        "d11": [y[0] - x[0] for x, y in zip(rb, rc)], "d21": [y[1] - x[1] for x, y in zip(rb, rc)],
    }


def check_chip(tag, res):
    """The deck must reproduce chip_compare.py (and chip_refined_compare.py for merged pairs) to the 2 decimals they print."""
    if tag.split()[0] not in CHIP_EXPECT:
        return
    e11, e21 = CHIP_EXPECT[tag.split()[0]]
    for got, exp in zip(res["d11"] + res["d21"], e11 + e21):
        assert abs(got - exp) < 0.006, f"{tag}: computed {got:+.3f} but chip_compare.py gives {exp:+.2f}"


def launch_gate(summ, tgt):
    """Gate of launch_runs.json. The far-peak test is the one in .ai_agent/tools/launch_report.py: a peak within
    0.06 ns of the full run's far time with |Gamma| above 0.1."""
    peaks = summ["tdr_peaks"]
    near = min(peaks, key=lambda p: p["t_ns"])
    near_g = summ["launch_gamma_3mm"]
    t_ok = abs(near["t_ns"] - tgt["near_t_ns"]) <= 0.02
    g_ok = abs(near_g - tgt["near_gamma"]) <= 0.15 * tgt["near_gamma"]
    far = [p for p in peaks if abs(p["t_ns"] - tgt["far_t_ns"]) < 0.06 and p["gamma"] > 0.1]
    return {"near_t": near["t_ns"], "near_g": near_g, "t_ok": t_ok, "g_ok": g_ok,
            "far_ok": not far, "passed": t_ok and g_ok and not far}


def launch_load(entry):
    """Result of one launch-study run; status 'done' only when its summary and results.csv exist."""
    rid = entry["run"]
    out = {"entry": entry, "status": "pending"}
    if rid is None:
        return out
    base = run_dir(rid) / "models" / "default"
    if not ((base / "launch_summary.json").exists() and (base / "results.csv").exists()):
        return out
    summ = json.loads((base / "launch_summary.json").read_text(encoding="utf-8"))
    (DATA / rid).mkdir(parents=True, exist_ok=True)
    shutil.copy2(base / "launch_summary.json", DATA / rid / "launch_summary.json")
    out.update(status="done", summary=summ, res=load_results(rid),
               gate=launch_gate(summ, LAUNCH["targets"][entry["substrate"]]))
    return out


def launch_metrics(rid, summ):
    """Shares of the 2-20 GHz points at or below -6 and -10 dB, worst S11 and its frequency from results.csv; the
    worst S11 must match launch_summary.json, and near |Gamma| is launch_summary.json's launch_gamma_3mm."""
    base = run_dir(rid) / "models" / "default"
    (DATA / rid).mkdir(parents=True, exist_ok=True)
    shutil.copy2(base / "launch_summary.json", DATA / rid / "launch_summary.json")
    with open(base / "results.csv", newline="", encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if 2.0 <= float(r["freq_ghz"]) <= 20.0]
    freq = np.array([float(r["freq_ghz"]) for r in rows])
    s11 = np.array([float(r["s11_db"]) for r in rows])
    i = int(np.argmax(s11))
    assert abs(s11[i] - summ["s11_max_db"]) < 0.01 and abs(freq[i] - summ["s11_max_at_ghz"]) < 0.01, f"{rid}: worst S11 differs from launch_summary.json"
    return {
        "share6": 100 * float(np.mean(s11 <= -6)), "share10": 100 * float(np.mean(s11 <= -10)),
        "worst": float(s11[i]), "worst_at": float(freq[i]), "near_g": summ["launch_gamma_3mm"],
        "bands": summ["s11_mean_db"],
    }


def fig_launch_vs_full(base, full):
    fig, axes = plt.subplots(1, 3, figsize=(12.1, 3.1))
    for ax, k in zip(axes, ("TMM", "RO3003", "RO4003")):
        d = full[k]
        ax.plot(d["freq_ghz"], d["s11_db"], color="#9AA0AC", lw=2.2, label="full bare run")
        e = base[k]
        if e["status"] == "done":
            ax.plot(e["res"]["freq_ghz"], e["res"]["s11_db"], color=HEX[k], lw=1.6, label=f"launch only ({e['entry']['id']})")
        else:
            ax.text(11, -20, "launch run pending", ha="center", fontsize=12, color=MUTED)
        ax.set_title(k, fontsize=12, loc="left", color="#222")
        ax.set_xlim(2, 20)
        ax.set_ylim(-40, 0)
        style_ax(ax, yl="S11 (dB)")
        ax.legend(fontsize=10, frameon=False, loc="lower left")
    fig.tight_layout()
    return save(fig, "prog_launch_vs_full.png")


def fig_launch_groups(groups):
    fig, axes = plt.subplots(2, 1, figsize=(4.9, 4.1), sharex=True)
    for ax, (k, rows) in zip(axes, groups.items()):
        i = 0
        for e in rows:
            if e["status"] != "done":
                continue
            is_base = e["entry"]["lever"].startswith("baseline")
            color = "#222222" if is_base else LINE_COLORS[i]
            i += 0 if is_base else 1
            ax.plot(e["res"]["freq_ghz"], e["res"]["s11_db"], color=color, lw=2.4 if is_base else 1.3,
                    label=f"{e['entry']['id']} {e['entry']['lever']}")
        ax.set_xlim(2, 20)
        ax.set_ylim(-35, 0)
        ax.set_title(k, fontsize=12, loc="left", color="#222")
        style_ax(ax, xl="Frequency (GHz)" if k == list(groups)[-1] else "", yl="S11 (dB)")
        ax.legend(fontsize=8, frameon=False, loc="lower left", ncol=2)
    fig.tight_layout()
    return save(fig, "prog_launch_groups.png")


# ---------- build ----------

def build():
    FIG.mkdir(parents=True, exist_ok=True)
    DATA.mkdir(parents=True, exist_ok=True)

    # ---- substrate triples ----
    subs = CFG["substrates"]
    for s in subs:
        for k in ("flat", "square", "circle"):
            s[k + "_data"] = load_results(s[k])
            assert s[k + "_data"] is not None, f"missing results for {s[k]}"
            s[k + "_info"] = run_info(s[k])
        for k in ("flat", "square", "circle"):
            i = s[k + "_info"]
            assert i["no_chip"] == 1.0 and i["bonds"] and i["perfect_e"], f"{s[k]}: not a bare board with the standard switches"
        s["flat_data_dec"] = decimate(s["flat_data"])
        # like-for-like band means on the 0.25 GHz grid
        s["bands"] = {k: band_means(decimate(s[k + "_data"])) for k in ("flat", "square", "circle")}
        s["bands_full"] = band_means(s["flat_data"])
    sub = {s["key"]: s for s in subs}

    # ---- computed quantities ----
    ripple = {}
    for key in ("RO3003", "TMM"):
        p11, p21 = ripple_peaks(sub[key]["flat_data"], prom11=0.5 if key == "RO3003" else 2.0)
        ripple[key] = (p11, p21)
    ro_p11, ro_p21 = ripple["RO3003"]
    ro_period, ro_kept = ripple_period(ro_p11)
    tmm_p11 = ripple["TMM"][0]
    tmm_period, tmm_kept = ripple_period(tmm_p11)
    tdr_path, tdr_marks = fig_tdr(subs)

    def second_peak(key):
        pk = [p for p in tdr_marks[key] if p[0] > 0.2 and p[1] > 0.15]
        return max(pk, key=lambda p: p[1])

    t_ro3, g_ro3 = second_peak("RO3003")
    t_ro4, g_ro4 = second_peak("RO4003")
    t_tmm, g_tmm = second_peak("TMM")
    first = {k: min(tdr_marks[k], key=lambda p: p[0]) for k in tdr_marks}
    dist = {k: t * C_MM_NS / 2 / np.sqrt(sub[k]["eps_eff_assumed"]) for k, t in (("RO3003", t_ro3), ("RO4003", t_ro4), ("TMM", t_tmm))}
    ripple_L = {"RO3003": C_MM_NS / (2 * ro_period * np.sqrt(sub["RO3003"]["eps_eff_assumed"])),
                "TMM": C_MM_NS / (2 * tmm_period * np.sqrt(sub["TMM"]["eps_eff_assumed"]))}
    bw = 18.0
    res_raw = C_MM_NS / (2 * bw) / np.sqrt(2.0)       # 1/BW round trip, RO3003 eps_eff
    res_hann = 2 * res_raw                            # Hann window roughly doubles the main lobe

    # recess effect
    recess = {}
    for s in subs:
        dmax11 = max(abs(s["bands"][sh][i][0] - s["bands"]["flat"][i][0]) for sh in ("square", "circle") for i in range(4))
        dmax21 = max(abs(s["bands"][sh][i][1] - s["bands"]["flat"][i][1]) for sh in ("square", "circle") for i in range(4))
        recess[s["key"]] = (dmax11, dmax21)

    def notch(d, lo=15.4, hi=16.0):
        m = (d["freq_ghz"] >= lo) & (d["freq_ghz"] <= hi)
        i = np.argmin(d["s21_db"][m])
        return float(d["freq_ghz"][m][i]), float(d["s21_db"][m][i])

    tmm_notch = {k: notch(sub["TMM"][k + "_data"]) for k in ("flat", "square", "circle")}

    # ---- figures ----
    f_arch = fig_architecture()
    f_modes = fig_box_modes()
    f_sub = fig_substrate(subs)
    f_rec = fig_recess(sub["TMM"])
    f_rip = fig_ripple(sub["RO3003"]["flat_data"], ro_p11, ro_p21)
    f_smith = fig_smith(subs)

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    n = 0

    # 1 Title
    n += 1
    s = prs.slides.add_slide(prs.slide_layouts[6])
    bg = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, 0, 0, prs.slide_width, prs.slide_height)
    bg.name = "Background"
    bg.fill.solid()
    bg.fill.fore_color.rgb = NAVY
    bg.line.fill.background()
    text(s, 0.8, 2.1, 11.7, 1.7, ["A cryogenic microwave package:", "simulation progress"], size=44, color=WHITE, bold=True, name="Title", space=0)
    text(s, 0.8, 4.0, 11.7, 1.0, ["Box, CPW board and chip pedestal, 2-20 GHz, HFSS"], size=24, color=ICE)
    text(s, 0.8, 5.8, 11.7, 0.6, ["For Nadav | David | draft 2, 2026-10-29"], size=16, color=ICE)
    notes(s, "Draft 2. Everything is rebuilt from the run files by make_progress_deck.py (system Python). Slide 10 is the chip result: C2 with its re-solve merged; C3 is still re-solve pending. Slides 11-12 are the launch-only study, all 12 runs with results; they update when launch_runs.json changes.")

    # 2 Goal
    n += 1
    s = new_slide(prs, "Goal: a clean 2-20 GHz S21 through a cryogenic package", n)
    picture(s, f_arch, 0.6, 1.7, w=6.7, alt="Schematic cross-section of the package, not to scale")
    caption(s, 0.6, 6.2, 6.7, "Schematic cross-section, not to scale.")
    text(s, 7.6, 1.55, 5.1, 4.8, [
        "Aluminium box and lid, 50 x 25 mm CPW board.",
        "Silicon chip on a pedestal recess, wirebonded to the line.",
        "WR-SMP connectors at both ends.",
        "Wanted: S21 flat to 20 GHz, no notches from box modes.",
        "Machinable: all corners rounded, R of 1 mm or more.",
    ], size=18, bullets=True, space=12)
    notes(s, "The package goes into a cryostat, so the box has to be machinable in aluminium and the line has to be clean across the band. "
             "Earlier studies looked up to 26 GHz; the working band is now 2-20 GHz. Dimensions are the defaults in base_parts/default.txt (README, PRE_MANUFACTURING.md).")

    # 3 Pipeline
    n += 1
    s = new_slide(prs, "One web app turns parameters into a solved HFSS model", n)
    xs = [0.6, 3.1, 5.6, 8.1, 10.6]
    labels = [("Parameters", "web form, one table"), ("Altium + SolidWorks", "board, box, lid"), ("HFSS model", "built by script"), ("Worker solve", "queue on a shared drive"), ("S-parameters", "plots, Touchstone")]
    for i, (x, (lab, sub_)) in enumerate(zip(xs, labels)):
        box_shape(s, x, 1.7, 2.1, 1.35, lab, fill=NAVY if i in (0, 4) else PALE, color=WHITE if i in (0, 4) else NAVY, sub=sub_, size=16)
        if i < 4:
            arrow(s, x + 2.12, 2.37, xs[i + 1] - 0.02, 2.37)
    text(s, 0.6, 3.55, 5.9, 3.2, [
        "Automated: board outline, vias, pads, box, lid, pedestal, wirebonds, ports.",
        "The CPW gap is solved for 50 ohm, never typed (minimum 100 um).",
        "Checks before a run: machinability, lid not shorting the trace.",
    ], size=16, bullets=True, space=10)
    text(s, 6.9, 3.55, 5.8, 3.2, [
        "Three questions per run: box modes (eigenmode), transmission and reflection (driven), line impedance.",
        "Sweeps of any parameter; runs resume after a stop.",
        "Solving is on a remote machine; the web app only submits and reads back.",
    ], size=16, bullets=True, space=10)
    notes(s, "The three programs (Altium, SolidWorks, AEDT) run in parallel on different combinations of one sweep. "
             "Constraints are enforced in design/constraints.py (README, PRE_MANUFACTURING.md). Say that the solves themselves take 20 minutes (quick) to hours (converged).")

    # 4 Box modes
    n += 1
    s = new_slide(prs, "Box dimensions set the notches in S21", n)
    picture(s, f_modes, 0.6, 1.45, w=6.4, alt="Lowest box mode against PCB length")
    caption(s, 0.6, 5.95, 6.4, "Source: RESULTS_CONCLUSIONS.md, eigenmode sweep 0928_163245 (older design generation). Q 125 to 60.")
    text(s, 7.4, 1.5, 5.3, 4.0, [
        "A longer board lowers the lowest mode: 4.25 GHz at 40 mm, 1.83 GHz at 70 mm.",
        "Driven-run notches at 3.73, 9.96, 13.17, 15.55, 17.16 and 18.58 GHz each sit within 0.03 GHz of an eigenmode (box study B1, 2026-10-09).",
        "Notches at 16.75, 18.0 and 25.75 GHz do not move with board size: connector launch, not box.",
    ], size=16, bullets=True, space=10)
    callout(s, 7.4, 5.2, 5.3, 1.65, "Eigenmode vs driven", [
        "Eigenmode: source-free resonances (f, Q). Driven: reflection and transmission with ports.",
        "A dip is a box mode only if an eigenmode sits there.",
    ], size=14)
    notes(s, "Box-mode numbers are from the study of 2026-10-09/10 on older design generations (TMM 10i, earlier lid), so quote them as direction, not as the current design's values. "
             "Perfect-E walls move mode positions by about 1% against finite conductivity 1e8 S/m, but Q drops by a factor 1.3-2.5, so notch depth is exaggerated. Notch depth is not reproducible, position is (to about 0.1 GHz).")

    # 5 Substrate comparison
    n += 1
    s = new_slide(prs, "RO3003 and RO4003 match the line better than TMM 10i", n)
    picture(s, f_sub, 0.6, 1.3, w=12.1, alt="S11 and S21 of the three bare boards, 2-20 GHz")
    rows = [["Band mean (dB)"] + [f"S11 {k}" for k in ("TMM", "RO3003", "RO4003")] + [f"S21 {k}" for k in ("TMM", "RO3003", "RO4003")]]
    for i, bn in enumerate(BAND_NAMES):
        rows.append([bn] + [db(sub[k]["bands"]["flat"][i][0]) for k in ("TMM", "RO3003", "RO4003")] + [db(sub[k]["bands"]["flat"][i][1]) for k in ("TMM", "RO3003", "RO4003")])
    table(s, 0.6, 4.6, 12.1, rows, [2.5, 1.6, 1.6, 1.6, 1.6, 1.6, 1.6], size=14, row_h=0.36, first_col_bold=True)
    caption(s, 0.6, 6.5, 12.1, f"Bare board, flat floor; band means on the 0.25 GHz grid. TMM {sub['TMM']['flat']} (fine, trace 0.2 mm); RO3003 {sub['RO3003']['flat']} (quick, 0.4 mm); RO4003 {sub['RO4003']['flat']} (quick, 0.35 mm).", h=0.45)
    notes(s, "Band means use closed bands [lo, hi] (edge points count in both) on the common 0.25 GHz grid, so TMM (fine run) is decimated to compare with the quick RO runs. "
             f"On the full 361-point TMM grid the S11 means are {', '.join(db(b[0]) for b in sub['TMM']['bands_full'])} and the S21 means {', '.join(db(b[1]) for b in sub['TMM']['bands_full'])}. "
             "Caveats: board material, trace width (each solved for 50 ohm) and solver settings differ between the three runs, so this is a comparison of three designs, not of permittivity alone. Quick settings carry about 0.5 dB error on band-mean S11 (pedestal-depth-20261021.md). One run per case.")

    # 6 Recess
    n += 1
    s = new_slide(prs, "A recess under the board does not change the band means", n)
    picture(s, f_rec, 0.6, 1.35, w=7.2, alt="S21 of the TMM 10i bare board for flat floor, square and circle recess")
    caption(s, 0.6, 5.4, 7.2, f"TMM 10i bare board, fine runs {sub['TMM']['flat']}, {sub['TMM']['square']}, {sub['TMM']['circle']}. Shaded: the notch near 15.7 GHz.", h=0.5)
    rows = [["Max change in band mean", "S11 (dB)", "S21 (dB)"]]
    for k in ("TMM", "RO3003", "RO4003"):
        rows.append([k, f"{recess[k][0]:.2f}", f"{recess[k][1]:.2f}"])
    table(s, 8.2, 1.5, 4.5, rows, [2.3, 1.1, 1.1], size=14, row_h=0.42)
    text(s, 8.2, 3.35, 4.5, 3.4, [
        f"TMM notch at {tmm_notch['flat'][0]:.1f} GHz in all three; depth {tmm_notch['flat'][1]:.0f} dB flat, {tmm_notch['square'][1]:.0f} square, {tmm_notch['circle'][1]:.0f} circle.",
        "On a bare board the recess sits behind the ground copper: a model check, not the chip test.",
    ], size=15, bullets=True, space=10)
    notes(s, "Square (6.2 mm, R 1) and circle (6.25 mm) recess, 0.5 mm deep, against a flat floor; change = largest difference over the four bands 2-6, 6-10, 10-14, 14-20 GHz on the common 0.25 GHz grid. "
             "The notch is the S21 minimum in 15.4-16.0 GHz on the native 0.05 GHz grid. Its position does not change; its depth does, but notch depth is not reproducible between identical runs (position repeats to about 0.1 GHz), so do not read the depth difference as an effect. "
             "The real pocket test is chip-on, pocket against flat floor (slide 10).")

    # 7 Ripple
    n += 1
    s = new_slide(prs, "The S21 ripple is a standing wave between the two connectors", n)
    picture(s, f_rip, 0.6, 1.4, w=7.4, alt="RO3003 S21 and S11 with the S11 maxima marked")
    caption(s, 0.6, 6.05, 7.4, f"RO3003, bare, flat floor, {sub['RO3003']['flat']} (quick). Markers: S21 minima and S11 maxima.", h=0.4)
    text(s, 8.4, 1.5, 4.3, 4.6, [
        f"S11 maxima every {ro_period:.2f} GHz on RO3003; S21 minima at the same frequencies.",
        f"TMM 10i: every {tmm_period:.1f} GHz (S11 maxima, fine run).",
        f"Period = c / (2 L sqrt(eps_eff)): L is about {ripple_L['RO3003']:.0f} mm (RO3003) and {ripple_L['TMM']:.0f} mm (TMM).",
        "Both are estimates: eps_eff is assumed (2.0 and 5.4).",
    ], size=16, bullets=True, space=10)
    notes(s, "Two imperfect launches form a resonator: a wave is reflected at the far connector, again at the near one, and adds in or out of phase. "
             f"S11 maxima on RO3003 at {', '.join(f'{x:g}' for x in ro_p11)} GHz; S21 minima at {', '.join(f'{x:g}' for x in ro_p21)} GHz (the 9.25 GHz minimum has no S11 maximum). "
             "L comes out near 32 mm for both substrates with the assumed effective permittivities (2.0 and 5.4), which is a consistency check, not a measurement. Pads are at +-13.5 mm (27 mm apart); the SMP launches extend further out.")

    # 8 TDR
    n += 1
    s = new_slide(prs, "In the time domain: two reflections, near and far launch", n)
    picture(s, tdr_path, 0.6, 1.4, w=7.4, alt="Band-limited impulse response of S11 for three substrates")
    caption(s, 0.6, 5.95, 7.4, "Impulse response of S11: Hann window over 2-20 GHz, zero-padded. TMM from the 0.25 GHz grid.", h=0.4)
    rows = [["Substrate", "2nd (ns)", "|G|", "mm"]]
    for k in ("TMM", "RO3003", "RO4003"):
        t_, g_ = second_peak(k)
        rows.append([sub[k]["name"], f"{t_:.3f}", f"{g_:.2f}", f"{dist[k]:.1f}"])
    table(s, 8.4, 1.5, 4.3, rows, [1.25, 1.25, 0.65, 1.15], size=13, row_h=0.42)
    text(s, 8.4, 3.5, 4.3, 3.3, [
        "First peak: near launch. Second: far launch (pads are 27 mm apart, the launches reach further out).",
        f"mm = c t / (2 sqrt(eps_eff)) with assumed eps_eff 5.4 / 2.0 / 2.2. Resolution {res_raw:.0f} mm raw, about {res_hann:.0f} mm with the Hann window.",
        f"Time ratio TMM / RO3003 = {t_tmm / t_ro3:.2f}; sqrt(5.4 / 2.0) = {np.sqrt(5.4 / 2.0):.2f}.",
    ], size=14, bullets=True, space=8)
    notes(s, f"Round trip between the two reflections: RO3003 {t_ro3:.3f} ns, RO4003 {t_ro4:.3f} ns, TMM {t_tmm:.3f} ns, i.e. 1/t = {1/t_ro3:.2f}, {1/t_ro4:.2f}, {1/t_tmm:.2f} GHz, equal to the ripple periods of slide 7 (independent of eps_eff). "
             f"Distances with the assumed permittivities: {dist['RO3003']:.1f} / {dist['RO4003']:.1f} / {dist['TMM']:.1f} mm. The signal pads are 27 mm apart (+-13.5 mm); the connector launches reach further out, so about 32 mm is plausible but eps_eff is assumed: with 27 mm, RO3003 would need eps_eff of about 3.1. "
             f"Raw resolution 1/BW gives about {res_raw:.0f} mm one way on RO3003; the Hann window roughly doubles it ({res_hann:.0f} mm). No DC point is available, so absolute reflection levels are approximate.")

    # 9 Smith
    n += 1
    s = new_slide(prs, "On the Smith chart, S11 moves outward as frequency rises", n)
    picture(s, f_smith, 0.6, 1.4, w=8.6, alt="Smith charts of S11 for RO3003 and TMM 10i, coloured by frequency")
    caption(s, 0.6, 5.55, 8.4, "Bare board, flat floor; Gamma = 10^(dB/20) exp(j deg), normalised to 50 ohm. Colour: frequency, 2-20 GHz.", h=0.4)
    g_ro = np.abs(gamma(sub["RO3003"]["flat_data"]))
    g_tm = np.abs(gamma(sub["TMM"]["flat_data"]))
    text(s, 9.4, 1.5, 3.3, 5.0, [
        f"RO3003: |G| from {g_ro[:8].mean():.2f} (2-4 GHz) to {g_ro[-8:].mean():.2f} (18-20 GHz).",
        f"TMM 10i: {g_tm[:40].mean():.2f} to {g_tm[-40:].mean():.2f}.",
        "A larger |G| means a larger mismatch at the launches.",
    ], size=15, bullets=True, space=10)
    notes(s, "Same data as slide 5. |G| is the mean of the linear reflection magnitude over the first and last 2 GHz of the band. "
             "The web app now also draws this chart for any run with S-parameters (PR #102). Port impedance 50 ohm.")

    # 10 Chip: bare board, then chip minus bare (passivity-screened)
    n += 1
    chip_res = []
    for p in CFG["chip_pairs"]:
        if p["status"] != "ok":
            chip_res.append((p, None))
            continue
        ci = run_info(p["chip"])
        assert ci["bonds"] and ci["perfect_e"], f"{p['chip']}: wirebonds/perfect-E off, not a valid chip run"
        res = chip_pair(p)
        check_chip(p["tag"], res)
        chip_res.append((p, res))
    ok = [(p, r) for p, r in chip_res if r is not None]
    c2 = next(r for p, r in ok if p["tag"] == "C2 vs C1")
    assert c2["n_chip_bad"] == 0 and c2["n_joint"] == c2["n_common"], "C2 after the re-solve merge is not fully physical"
    s = new_slide(prs, "The bare board already has the mismatch; the chip is not its cause", n)
    text(s, 0.6, 1.25, 12.1, 0.4, ["Bare board: band-mean S11 (dB), all points"], size=15, color=INK, bold=True, name="Label")
    rows = [["Bare board", *CHIP_BAND_NAMES]]
    for sb in subs:
        bm = chip_band_means(load_s2p(sb["flat"]), load_s2p(sb["flat"])["mask"])
        rows.append([f"{sb['name']} ({sb['settings']}, flat)", *[f"{b[0]:.1f}" for b in bm]])
    table(s, 0.6, 1.62, 12.1, rows, [4.6, 1.875, 1.875, 1.875, 1.875], size=14, row_h=0.36, first_col_bold=True)
    text(s, 0.6, 3.2, 12.1, 0.4, ["Chip minus bare: change in band mean, dB (S11 / S21)"], size=15, color=INK, bold=True, name="Label")
    rows2 = [["Pair", *CHIP_BAND_NAMES]]
    for p, r in ok:
        rows2.append([f"{p['tag']}: {p['what']}", *[f"{a:+.2f} / {b:+.2f}" for a, b in zip(r["d11"], r["d21"])]])
    table(s, 0.6, 3.6, 12.1, rows2, [4.6, 1.875, 1.875, 1.875, 1.875], size=14, row_h=0.36, first_col_bold=True)
    tmm = ok[0][1]
    ro = [x for _, r in ok[1:] for x in r["d11"]]
    ro21 = [x for _, r in ok[1:] for x in r["d21"][2:]]
    text(s, 0.6, 5.42, 12.1, 0.8, [
        f"TMM 10i: the chip moves S11 by {max(abs(x) for x in tmm['d11'][:3]):.2f} dB or less below 14 GHz.",
        f"RO3003 / RO4003 (quick): S11 changes {min(abs(x) for x in ro):.1f}-{max(abs(x) for x in ro):.1f} dB per band; S21 {min(abs(x) for x in ro21):.1f}-{max(abs(x) for x in ro21):.1f} dB above 10 GHz.",
    ], size=15, bullets=True, space=6)
    c3 = next(p for p, _ in chip_res if p["tag"] == "C3 vs C0")
    assert c3["status"] != "ok", "C3 is marked ok but has no check values; re-solve it first"
    callout(s, 0.6, 6.25, 12.1, 0.7, "Not a result yet: C3 (TMM 10i, flat floor), re-solve pending", [
        "The current solve has non-passive points (see the method note), so it is not usable as a chip result. No conclusion drawn.",
    ], size=12, fill=AMBER)
    c2_pair = next(p for p in CFG["chip_pairs"] if p["tag"] == "C2 vs C1")
    n_parent_bad = sum(not v[2] for v in read_points(c2_pair["chip"]).values())
    n_part = len(read_points(c2_pair["part"]))
    notes(s, "Method (chip_compare.py and chip_refined_compare.py): each run's Touchstone (Setup_1_Sweep_1.s2p, MA format) is read; a point is non-passive when |S11|^2+|S21|^2 or |S12|^2+|S22|^2 exceeds 1.02. "
             "Each pair is compared only on frequencies passive in both runs; bands are half-open as in chip_compare.py (2-6, 6-10, 10-14, 14-20 GHz); each value is a mean of dB. "
             "Deltas are checked in the generator against the printed values of chip_compare.py (C5, C6) and chip_refined_compare.py (C2) to 0.006 dB. "
             f"C2 vs C1 (TMM, 0.5 mm square recess, fine): the parent run {c2_pair['chip']} had {n_parent_bad} non-passive points; the refinement part {c2_pair['part']} ({n_part} points, 17.9-18.7 GHz) replaces the parent's values on the 0.05 GHz grid, so {ok[0][1]['n_joint']} of {ok[0][1]['n_common']} points are physical in both runs after the re-solve (results.csv of both runs, merged by chip_refined_compare.py's rule). "
             f"Chip minus bare, C2 vs C1: dS11 {ok[0][1]['d11'][0]:+.2f} / {ok[0][1]['d11'][1]:+.2f} / {ok[0][1]['d11'][2]:+.2f} / {ok[0][1]['d11'][3]:+.2f} dB and dS21 {ok[0][1]['d21'][0]:+.2f} / {ok[0][1]['d21'][1]:+.2f} / {ok[0][1]['d21'][2]:+.2f} / {ok[0][1]['d21'][3]:+.2f} dB (bands 2-6 / 6-10 / 10-14 / 14-20 GHz). "
             "The 14-20 GHz S21 change (-3.16 dB) is a notch that moves, read as a shift, not a level change. "
             "C5 vs M3 and C6 vs M6 (RO3003 and RO4003, quick, 73 points, all passive) are unchanged. "
             "The bare TMM row uses the full 361-point grid (C0 bare, run_20261025_141347), so it differs slightly from slide 5, which uses the 0.25 GHz grid for like-for-like with the quick runs. "
             "Quick settings and a 0.25 GHz grid are for screening only. "
             "C3 vs C0 (run_20261026_122222, parent; refinement part run_20261026_122222_fine1 is still re-solving): the current parent is not usable; no numbers are shown and no conclusion is drawn. "
             "C4 (run_20261026_122623, chip material set to vacuum) is invalid and not shown: the layout generator shrank the die CPW gap from 119 um to 1.7 um, a shorted line (S21 about -50 dB).")

    # 11 Launch-only baselines: does the reduced model reproduce the full package?
    n += 1
    loaded = {e["id"]: launch_load(e) for e in LAUNCH["runs"]}
    base = {k: loaded[{"TMM": "L1", "RO3003": "L2", "RO4003": "L3"}[k]] for k in ("TMM", "RO3003", "RO4003")}
    n_pass = sum(1 for b in base.values() if b["status"] == "done" and b["gate"]["passed"])
    n_pend = sum(1 for b in base.values() if b["status"] != "done")
    full = {k: sub[k]["flat_data"] for k in ("TMM", "RO3003", "RO4003")}
    s = new_slide(prs, f"Launch-only baselines: {n_pass} of 3 pass the gate" + (f", {n_pend} pending" if n_pend else ""), n)
    f_lv = fig_launch_vs_full(base, full)
    picture(s, f_lv, 0.6, 1.35, w=12.1, alt="S11 of the launch-only baseline against the full bare run, three substrates")
    rows = [["Baseline", "Full run compared", "Near peak t (ns): target / launch", "Near |Γ|: target / launch", "Far peak", "Gate"]]
    for k, fid in (("TMM", "141347"), ("RO3003", "143807"), ("RO4003", "145007")):
        b = base[k]
        tgt = LAUNCH["targets"][k]
        if b["status"] == "done":
            g = b["gate"]
            rows.append([f"{b['entry']['id']} {k}, trace {b['summary']['trace_width_mm']:g} mm", fid,
                         f"{tgt['near_t_ns']:.3f} / {g['near_t']:.3f}", f"{tgt['near_gamma']:.3f} / {g['near_g']:.3f}",
                         "absent" if g["far_ok"] else "present", "PASS" if g["passed"] else "FAIL"])
        else:
            rows.append([f"{b['entry']['id']} {k}", fid, f"{tgt['near_t_ns']:.3f} / pending", f"{tgt['near_gamma']:.3f} / pending", "pending", "pending"])
    table(s, 0.6, 4.6, 12.1, rows, [2.9, 1.9, 2.6, 2.3, 1.5, 0.9], size=13, row_h=0.4, first_col_bold=True)
    caption(s, 0.6, 6.25, 12.1, "Gate (launch_runs.json): near peak within 0.02 ns of the full run's, |Γ| within 15 %, no far-launch peak. Overlay: launch S11 on its 0.25 GHz grid; full bare run on its own grid (TMM 0.05 GHz).", h=0.5)
    notes(s, "Launch-only model: one SMP connector and about 20 mm of CPW, matched 50 ohm port on the cut (LAUNCH_STUDY.md). Targets are the full bare runs' first and second TDR reflections on the study's own grid (LAUNCH_STUDY.md, validation table): TMM 141347, RO3003 143807, RO4003 145007. "
             "The near peak is the earliest time-domain peak of the launch run; its |Γ| is the launch_summary's near-launch value within 3 mm. "
             "Far peak: a peak within 0.06 ns of the full run's far time with |Γ| above 0.1, the test in .ai_agent/tools/launch_report.py (launch_runs.json says only 'no far peak'). No far peak in any of the 12 runs. "
             "LAUNCH_STUDY.md also asks |S11| to sit at the midpoint of the full run's ripple maxima and minima. That is not in the gate rule and is not shown here. "
             "Sweeps are read only once their baseline passes. Sources: launch_summary.json (near |Γ|, peaks) and the 0.25 GHz results.csv of L1-L3 (the overlay).")

    # 12 Launch sweeps: what lowers the launch reflection? Ranked by share <= -6 dB, worst S11, near |Gamma|
    n += 1
    met = {e["id"]: launch_metrics(e["run"], loaded[e["id"]]["summary"]) for e in LAUNCH["runs"] if loaded[e["id"]]["status"] == "done"}
    groups = {k: [loaded[e["id"]] for e in LAUNCH["runs"] if e["substrate"] == k] for k in ("TMM", "RO3003")}
    tmm_ids = [e["id"] for e in LAUNCH["runs"] if e["substrate"] == "TMM"]
    ro_ids = [e["id"] for e in LAUNCH["runs"] if e["substrate"] == "RO3003"]
    tmm_sweeps = [i for i in tmm_ids[1:] if i in met]
    ro_sweeps = [i for i in ro_ids[1:] if i in met]
    all_done = len(met) == len(LAUNCH["runs"])
    b1 = met.get("L1")
    findings = []
    if b1 and len(tmm_sweeps) == len(tmm_ids) - 1:
        helps = sorted(i for i in tmm_sweeps if met[i]["share6"] > b1["share6"] and met[i]["near_g"] < b1["near_g"])
        assert helps == ["L4", "L5"], f"the broadband-helping TMM levers are {helps}, not L4 and L5"
        worst_all = [met[i]["worst"] for i in tmm_ids if i in met]
        assert max(worst_all) > -1.0, "a TMM lever removes the narrow reflection; the findings need rewriting"
        title12 = f"Only the TMM taper helps broadband; the {b1['worst_at']:.2f} GHz reflection stays"
        t4, t5 = met["L4"], met["L5"]
        findings.append(f"TMM: the taper lifts the share at or below -6 dB from {b1['share6']:.0f} % to {t4['share6']:.0f} % (0.5 mm) and {t5['share6']:.0f} % (1.0 mm); near |Γ| falls to {t4['near_g']:.3f} and {t5['near_g']:.3f}.")
        findings.append(f"The narrow reflection stays at {t4['worst_at']:.2f} GHz with the taper (worst {t4['worst']:.2f} dB).")
        findings.append(f"Void radius 2.0 / 2.5 mm and cutout 1.0 / 1.6 mm move it to {met['L7']['worst_at']:.2f}, {met['L8']['worst_at']:.2f}, {met['L9']['worst_at']:.2f} and {met['L10']['worst_at']:.2f} GHz. L10 puts 17-20 GHz at {met['L10']['bands']['17-20']:.1f} dB but near |Γ| rises to {met['L10']['near_g']:.3f}.")
        findings.append(f"No TMM lever removes it: worst S11 stays between {min(worst_all):.2f} and {max(worst_all):.2f} dB.")
    else:
        title12 = "What lowers the launch reflection: sweeps pending"
    if len(ro_sweeps) == len(ro_ids) - 1 and "L2" in met:
        dg = max(abs(met[i]["near_g"] - met["L2"]["near_g"]) for i in ro_sweeps)
        assert dg <= 0.01, f"an RO3003 lever changes |Gamma| by {dg:.3f}: the findings need rewriting"
        findings.append(f"RO3003: trace 0.48 mm and taper 0.5 mm change near |Γ| by {dg:.3f} or less; the launch is already fine.")
    s = new_slide(prs, title12, n, size=26)
    f_grp = fig_launch_groups(groups)
    y = 1.3
    hdr = ["Run", "Lever", "≤ −6 dB", "≤ −10 dB", "Worst S11 @ GHz", "Near |Γ|", "Band means 2-10 / 10-17 / 17-20 GHz (dB)"]
    widths = [0.5, 2.2, 0.6, 0.6, 1.2, 1.15, 1.45]
    for k, rows_ in groups.items():
        text(s, 0.6, y, 7.7, 0.3, [f"{k} group"], size=13, color=NAVY, bold=True, name="Label")
        b = next(r for r in rows_ if r["entry"]["lever"].startswith("baseline"))
        ids_sorted = sorted([r for r in rows_ if r is not b], key=lambda r: (r["entry"]["id"] not in met, -met.get(r["entry"]["id"], {}).get("share6", 0),
                                                                          met.get(r["entry"]["id"], {}).get("worst", 0), met.get(r["entry"]["id"], {}).get("near_g", 0)))
        trs = [hdr]
        for r in [b] + ids_sorted:
            e = r["entry"]
            if e["id"] not in met:
                trs.append([e["id"], e["lever"], "pending", "pending", "pending", "pending", "pending"])
                continue
            m = met[e["id"]]
            bm = m["bands"]
            near = f"{m['near_g']:.3f}" if r is b else f"{m['near_g']:.3f} ({m['near_g'] - met[b['entry']['id']]['near_g']:+.3f})"
            trs.append([e["id"], e["lever"], f"{m['share6']:.0f} %", f"{m['share10']:.0f} %", f"{m['worst']:.2f} @ {m['worst_at']:.2f}", near,
                        f"{bm['2-10']:.1f} / {bm['10-17']:.1f} / {bm['17-20']:.1f}"])
        table(s, 0.6, y + 0.32, 7.7, trs, widths, size=10, row_h=0.27, first_col_bold=True)
        y += 0.32 + 0.27 * len(trs) + 0.25
    picture(s, f_grp, 8.55, 1.3, w=4.3, alt="S11 of the launch-only baselines and sweeps, per substrate group")
    if findings:
        text(s, 8.55, 5.05, 4.3, 1.9, findings, size=10, bullets=True, space=4, name="Findings")
    callout(s, 0.6, 6.0, 7.7, 0.85, "Manufacturing caveat", [
        "Pad width, void and bottom cutout are custom footprints (LAUNCH_STUDY.md). Each needs the fabricator's solderability and assembly check.",
    ], size=11, fill=AMBER)
    band_lines = []
    for i in [b1 and "L1"] + tmm_sweeps + ro_sweeps:
        if not i or i not in met:
            continue
        lever = next(e["lever"] for e in LAUNCH["runs"] if e["id"] == i)
        ref = "L1" if i in tmm_ids else "L2"
        d = [met[i]["bands"][k] - met[ref]["bands"][k] for k in ("2-10", "10-17", "17-20")]
        band_lines.append(f"{i} {lever} ({next(e['run'] for e in LAUNCH['runs'] if e['id'] == i)}): band change vs {ref} {d[0]:+.1f} / {d[1]:+.1f} / {d[2]:+.1f} dB")
    notes(s, "Sources, one per number: band means and the worst S11 are from each run's runs/<id>/models/default/launch_summary.json (s11_mean_db, s11_max_db, s11_max_at_ghz); the worst S11 is recomputed from that run's results.csv and must match. "
             "Shares of the 2-20 GHz points at or below -6 dB and -10 dB are computed from results.csv (s11_db, 73 points, 0.25 GHz grid). "
             "Near |Γ| is launch_summary.json launch_gamma_3mm, which equals the first time-domain peak in every run. Cells in parentheses are the change against the group's baseline (near |Γ| only; band changes below). "
             "Ranking: share at or below -6 dB, then worst S11, then near |Γ| (lower is better). The mean of band S11 alone is not used to rank: a narrow near-total reflection at 17.25 GHz only moves with some levers. "
             "The title's claim is asserted in the build: only L4 and L5 raise the share above the baseline's while lowering near |Γ|, and no TMM worst S11 is above -1 dB. "
             "Void radius 2.3 mm is the baseline (launch_summary.json void_radius_mm); the bottom cutout is 0 mm in the baseline. "
             "Cross-check: .ai_agent/tools/launch_report.py prints the same shares, worst S11 and near |Γ| for every run. "
             "Band changes vs the baseline, from launch_summary.json: " + "; ".join(band_lines) + ". "
             "Sweep ids and levers: .ai_agent/tools/analysis/launch_runs.json; physics: LAUNCH_STUDY.md. Taper, pad, void and cutout changes need the manufacturing check on the slide.")

    # 13 Next
    n += 1
    n_runs_done = sum(1 for ld in loaded.values() if ld["status"] == "done")
    n_sweep_all = sum(1 for e in LAUNCH["runs"] if not e["lever"].startswith("baseline"))
    n_sweep_done = sum(1 for e in LAUNCH["runs"] if not e["lever"].startswith("baseline") and e["id"] in met)
    study = "complete" if n_runs_done == len(LAUNCH["runs"]) else "under way"
    s = new_slide(prs, "Next: carry the winning launch into the Altium generator", n)
    if "L4" in met and b1:
        taper = [f"Candidate: 0.5 mm taper (L4), share at or below -6 dB {b1['share6']:.0f} % to {met['L4']['share6']:.0f} %.",
                 f"The {b1['worst_at']:.2f} GHz reflection stays (worst {met['L4']['worst']:.2f} dB): open."]
    else:
        taper = ["Candidate for the Altium generator: the TMM taper (L4, L5), once the sweep results are in."]
    cw = 3.85
    cards = [
        (f"Launch-only study: {study}", [f"Runs with results: {n_runs_done} of {len(LAUNCH['runs'])}.", f"Baselines passing the gate: {n_pass} of 3.", f"Sweeps with results: {n_sweep_done} of {n_sweep_all}."]),
        ("Next: the winning geometry", taper + ["RO3003: baseline already fine (slide 12)."]),
        ("Manufacturing checks", ["Run the PRE_MANUFACTURING.md checklist.", "Pad width, void and cutout need the fabricator's check."]),
    ]
    for i, (head, items) in enumerate(cards):
        callout(s, 0.6 + i * (cw + 0.28), 1.7, cw, 3.7, head, items, size=18)
    notes(s, "Counts from launch_runs.json and the run folders at build time (runs with results.csv and launch_summary.json). The taper and shares are from slide 12 (launch_summary.json and results.csv of runs L1 and L4). "
             "The launch study is the explanation for the TMM 10i reflection on slides 7-9 and the 2-10 GHz S11 gap, not a verified design yet. "
             "The taper is a candidate for the Altium generator, not a decision; the narrow reflection at the baseline's frequency is still open. The launch-only model is validated by the gate on the baselines only.")

    # 14 Decisions
    n += 1
    s = new_slide(prs, "Decisions that are still open", n)
    rows = [["Question", "Where we stand"],
            ["Pocket shape", "Circle or rounded square: no electrical difference beyond noise (B vs C runs, 2026-10-21)"],
            ["Pocket depth", "0.25 mm is easier to mill; same S21 as 0.5 mm within quick-setting error; converged run needed"],
            ["Vents", "Options A-D drawn; B (2 mm groove) recommended; electrically invisible in HFSS"],
            ["Plated vias", "Modelled copper-filled; real fill, cap or vent for the cryostat to decide"],
            ["Tolerance 'error room'", "Allowance for machining tolerance: scope not yet defined"]]
    table(s, 0.6, 1.5, 12.1, rows, [2.9, 9.2], size=15, row_h=0.72, first_col_bold=True)
    notes(s, "Sources: pedestal-options-20261021.md (B vs C within noise), pedestal-depth-20261021.md (0.25 mm candidate, quick settings, one run per depth), VENTING.md (options A-D from the decision figure; vents change modes by under 0.1%), manager notes (vias copper-filled decision of 2026-10-19/20; error room scope undefined). "
             "Ask Nadav for the vias and vent preference; the pocket default is the user's call.")

    # B1 Vent audit
    n += 1
    s = new_slide(prs, "Backup: vents are electrically invisible in HFSS", n)
    rows = [["Pocket", "Closed?", "Route out"],
            ["Lid relief channel over the trace", "no", "into the SMP holes"],
            ["SMP windows in the lid", "no", "open to the top"],
            ["Chip pocket and ring", "no", "joins the channel"],
            ["Pedestal recess in the floor", "yes", "pedestal vent: groove to the side"],
            ["Screw bores", "weak", "screw vents: groove to the side"],
            ["Plated vias", "yes", "open decision"]]
    table(s, 0.6, 1.5, 6.9, rows, [3.2, 0.9, 2.8], size=14, row_h=0.5)
    text(s, 7.9, 1.5, 4.8, 4.8, [
        "Vents on vs off, same board, 2-26 GHz: ten modes move by 0.1 to 6.7 MHz (largest 0.063 %), Q by at most 0.43 %.",
        "Share of S21 points above -3 dB per band: 69 / 57 / 25 / 4 % both ways.",
        "Median |dS21| 0.05 dB.",
        "Groove 0.5 x 0.3 mm: cutoff 300 GHz.",
    ], size=15, bullets=True, space=10)
    notes(s, "Source: VENTING.md (audit table and the HFSS check with run_20261011_035254 vents off and run_20261011_135243 vents on). The 12 points that differ by more than 0.5 dB sit on the flanks of narrow notches.")

    # B2 Solver settings
    n += 1
    s = new_slide(prs, "Backup: solver settings", n)
    ex_fine, ex_quick = run_info(sub["TMM"]["flat"]), run_info(sub["RO3003"]["flat"])
    rows = [["Setting", "Quick", "Fine"],
            ["Points, 2-20 GHz", f"{ex_quick['points']} (0.25 GHz)", f"{ex_fine['points']} (0.05 GHz)"],
            ["Max adaptive passes", str(ex_quick["passes"]), str(ex_fine["passes"])],
            ["Max delta S", str(ex_quick["dS"]), str(ex_fine["dS"])],
            ["Min passes", str(ex_quick["min_passes"]), str(ex_fine["min_passes"])],
            ["Typical solve", "about 20 min", "hours"]]
    table(s, 0.6, 1.5, 7.0, rows, [3.0, 2.0, 2.0], size=15, row_h=0.5)
    text(s, 8.0, 1.5, 4.7, 4.8, [
        "Solution: HFSS DrivenModal, ports 50 ohm, reference plane at the SMP connector.",
        "Walls: perfect E (positions about 1 % off against 1e8 S/m).",
        "Wirebonds on, chip niobium on silicon.",
        "Quick settings: about 0.5 dB error on band-mean S11.",
    ], size=15, bullets=True, space=10)
    notes(s, "Values read from run_config.json of the runs on slide 5. Quick-setting error from pedestal-depth-20261021.md (converged 150512 against quick). Solve times from the same file (about 18 minutes quick; hours converged).")

    # B3 Run table
    n += 1
    s = new_slide(prs, "Backup: runs used in this deck", n, size=28)
    rows = [["Run", "Label", "Pts", "Passes"]]
    for sb in subs:
        for k in ("flat", "square", "circle"):
            i = sb[k + "_info"]
            rows.append([sb[k], i["label"].split(" - ", 1)[0] + " " + i["label"].split(" - ", 1)[-1].replace("recess matrix - ", "").replace("chip check - ", ""), i["points"], i["passes"]])
    table(s, 0.6, 1.35, 12.1, rows, [2.7, 7.6, 0.8, 1.0], size=13, row_h=0.5)
    notes(s, "Chip runs (C2-C6) are listed on slide 10. Run folders are in runs/ (read-only); copies of the CSVs are in reports/data/.")

    prs.save(OUT)
    print(f"wrote {OUT}")
    print("ripple periods (GHz): RO3003", round(ro_period, 3), "TMM", round(tmm_period, 3), "L mm", {k: round(v, 1) for k, v in ripple_L.items()})
    print("TDR second peaks:", {k: (round(t, 3), round(g, 2)) for k, (t, g) in (("RO3003", (t_ro3, g_ro3)), ("RO4003", (t_ro4, g_ro4)), ("TMM", (t_tmm, g_tmm)))}, "dist", {k: round(v, 1) for k, v in dist.items()})
    print("recess max band-mean change (S11, S21):", {k: tuple(round(x, 2) for x in v) for k, v in recess.items()})
    print("TMM notch:", tmm_notch)
    print("chip:", {p_["tag"]: (None if r is None else (round(sum(r["d11"]), 2), r["n_joint"], r["n_common"])) for p_, r in chip_res})
    print("launch:", {e["id"]: (loaded[e["id"]]["status"], loaded[e["id"]].get("gate", {}).get("passed")) for e in LAUNCH["runs"]})


if __name__ == "__main__":
    build()

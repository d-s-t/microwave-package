"""
Characteristic impedance of a conductor-backed coplanar waveguide with a
metal cover over it, and the gap that makes it 50 ohm.

The layout generator needs a trace width *and* a gap, but only one of
them can be a free parameter if the line is to stay matched. The trace
width is the fabrication-limited dimension, so `default.txt` sets that
and the gap is solved for here -- once per substrate, because the PCB
(Rogers) and the chip (silicon) have different permittivities and so
need different gaps for the same width.

The line that is built is not an open-top GCPW. The lid rests on the
board's top copper, and all that keeps it off the trace is a relief
channel (`route_width` wide, `route_clearence` deep), so the trace has a
metal ceiling `route_clearence` above it. On a low-permittivity board
that ceiling is most of the capacitance. The solve therefore takes the
cover into account (`cover_height`, `channel_width`), and the layout
check refuses a lid that cannot carry a 50 ohm line (`ReliefChannelError`).

The impedance model
-------------------
For covered lines (`cover_height` given) and finite-thickness conductors
(`conductor_thickness >= 1 um`, i.e. every PCB board line), `z0_gcpw` and
`solve_gap_for_z0` solve the real 2-D cross-section -- solid copper with its
sidewalls, the substrate, the bottom ground, and the lid ceiling plus channel
side walls -- using the corner-graded bilinear finite-element solver in
`cpw_fem.py`. It matches ultra-fine (0.25 um) reference grids and ANSYS Q2D
Extractor to ~0.05 % (~0.03 ohm at 50 ohm), removing the ~0.4-0.5 ohm bias
of the earlier closed-form sidewall approximation.

For open-top thin-sheet lines (`cover_height=None`, `conductor_thickness < 1 um`),
and as a fast initial guess / slope seed for the 2-D FEM root-finder, the module
keeps the closed-form conformal-mapping model (`z0_gcpw_analytic`), in the
partial-capacitance form of Simons (*Coplanar Waveguide Circuits, Components
and Systems*):

    k_sub = tanh(pi a / 2h) / tanh(pi b / 2h)       (hc -> inf:  k_air = a / b)
    k_air = tanh(pi a / 2hc) / tanh(pi b / 2hc)

    r_sub = K(k_sub) / K(k_sub')        (K the complete elliptic integral)
    r_air = K(k_air) / K(k_air')  +  s(t, gap)

    eps_eff = (r_air + eps_r * r_sub) / (r_air + r_sub)
    Z0      = 60 pi / ( sqrt(eps_eff) * (r_air + r_sub) )

    s(t, gap) = t / gap  +  SIDEWALL_FRINGE * (1 - exp(-t / 10 um))

Validity
--------
* The cover is at `cover_height` above the *top face of the metal* (the lid
  rests on the copper, so this is the relief depth).
* When `channel_width` is given, the 2-D FEM solver includes the real grounded
  channel side walls at `|y| = channel_width / 2`, and `solve_gap_for_z0` still
  refuses a channel narrower than `trace + 2 gap + 2 wall_clearance(cover_height)`
  so the channel walls stay well clear of the slots (`ReliefChannelError`).
* Slots up to `MAX_GAP_PER_HEIGHT` (2) substrate thicknesses are looked for. A
  wider trace can level off just over 50 ohm and then have a root at an absurd
  gap; that is refused as unreachable.
* Quasi-static: lossless conductors, no frequency dispersion, and the stitching
  vias in the ground plane ignored.

Everything here is in millimetres, like `default.txt` itself.
"""
from __future__ import annotations

import functools
import math
from typing import Dict, Optional, Tuple

from scipy.optimize import brentq
from scipy.special import ellipk

from . import cpw_fem

# Relative permittivity of each substrate, keyed by the HFSS material
# name used in the run's material settings -- so the number the gap is
# solved with and the number HFSS meshes with cannot drift apart.
# Anything not listed here has to be passed explicitly.
PERMITTIVITY: Dict[str, float] = {
    "Rogers TMM 10i (tm)": 9.8,
    # The other boards the new-run form offers (model_builder.MATERIAL_OPTIONS):
    # without these a run that chose one failed before anything was built.
    # Values are the data-sheet ones HFSS's library carries for each.
    "Rogers RT/duroid 5880 (tm)": 2.2,
    "Rogers RO3003 (tm)": 3.0,
    # The library's RO4003 carries the design value, 3.55 (loss tangent
    # 0.0027), not the 3.38 process value on the RO4003C data sheet: the gap
    # is solved for what HFSS meshes with.
    "Rogers RO4003 (tm)": 3.55,
    "Rogers RT/duroid 6010/6010LM (tm)": 10.2,
    "FR4_epoxy": 4.4,
    "silicon": 11.9,
    "sapphire": 10.0,
    "vacuum": 1.0,
}

TARGET_Z0_OHM = 50.0

# Free-space impedance / 2pi, the leading constant of the CPW result.
_ETA0_OVER_2PI = 59.9585

# Fringe field at the top edges of thick metal, in units of r_air: fitted to
# a 2-D field solve for the closed-form approximation `z0_gcpw_analytic`.
SIDEWALL_FRINGE = 0.09
_FRINGE_METAL_SCALE_MM = 0.010

# Thresholds deciding when `z0_gcpw` uses the 2-D FEM solver vs closed form:
# - Any finite metal >= 1 um (all PCB copper) or any realistic cover (>= 0.1 um)
#   or explicit channel walls uses the exact 2-D FEM solver.
# - Ideal zero-thickness / thin-film open-top lines (< 1 um, no cover) and
#   degenerate sub-0.1 um short-circuit covers use the closed-form expression.
_MIN_FEM_THICKNESS_MM = 1e-3
_MIN_FEM_COVER_MM = 1e-4

# How far outside the slot edges the lid's channel walls have to stand for the
# cover to behave as a plane (see `wall_clearance`).
MIN_WALL_CLEARANCE_MM = 0.1

# The widest slot the solve will look for, as a multiple of the substrate
# thickness. Past about one thickness the coplanar grounds stop mattering to
# the substrate half and the line is a microstrip with distant grounds.
MAX_GAP_PER_HEIGHT = 2.0


class ReliefChannelError(ValueError):
    """The lid's relief channel cannot carry a 50 ohm line of this trace.

    `kind` says why, so the layout check can name the parameter to change:

    * ``"shallow"``: even with the slots opened right up the line stays
      under the target, because the ceiling is too close. `min_height` is the
      shallowest cover that would reach it, when there is one.
    * ``"narrow"``: the 50 ohm gap exists, but the CPW it makes
      (trace + 2 gap) does not fit the channel with the walls clear of it.
      `gap` is that gap, `needed_width` the channel width it takes.
    """

    def __init__(self, message: str, kind: str, gap: Optional[float] = None,
                 needed_width: Optional[float] = None, min_height: Optional[float] = None):
        super().__init__(message)
        self.kind = kind
        self.gap = gap
        self.needed_width = needed_width
        self.min_height = min_height


def complete_elliptic_k(k: float) -> float:
    """Complete elliptic integral of the first kind, K(k), for the modulus k
    (scipy takes the parameter m = k**2)."""
    if not 0.0 <= k < 1.0:
        raise ValueError(f"modulus k must be in [0, 1), got {k}")
    return float(ellipk(k * k))


def _k_ratio(k: float) -> float:
    """K(k)/K(k'), the shape that every partial capacitance takes here."""
    return complete_elliptic_k(k) / complete_elliptic_k(math.sqrt(1.0 - k * k))


def sidewall_ratio(gap: float, conductor_thickness: float) -> float:
    """What a conductor of finite thickness adds to the air-side partial
    capacitance in `z0_gcpw_analytic`, in the units of `_k_ratio`: the
    parallel-plate field between the sidewalls across each slot, plus a fitted
    fringe at the top edges.

    Zero for a zero-thickness conductor, and it does not depend on the
    substrate -- the field is in the air above the board.
    """
    if conductor_thickness <= 0:
        return 0.0
    return conductor_thickness / gap + SIDEWALL_FRINGE * (
        1.0 - math.exp(-conductor_thickness / _FRINGE_METAL_SCALE_MM)
    )


def wall_clearance(cover_height: float) -> float:
    """How far outside the slot edge a channel wall has to stand, per side,
    for the cover to behave as a plane: half the relief depth, and never
    under 0.1 mm. Walls that far out move the impedance by under 1.5 %;
    the field reaches further from a higher cover, hence the depth.
    """
    return max(MIN_WALL_CLEARANCE_MM, 0.5 * cover_height)


def _validate_gcpw_args(
    trace_width: float,
    gap: float,
    substrate_height: float,
    eps_r: float,
    conductor_thickness: float,
    cover_height: Optional[float],
    channel_width: Optional[float] = None,
) -> None:
    if min(trace_width, gap, substrate_height) <= 0:
        raise ValueError("trace_width, gap and substrate_height must all be positive")
    if eps_r <= 0:
        raise ValueError(f"eps_r must be positive, got {eps_r}")
    if conductor_thickness < 0:
        raise ValueError("conductor_thickness cannot be negative")
    if cover_height is not None and cover_height <= 0:
        raise ValueError(f"cover_height must be positive, got {cover_height}")
    if channel_width is not None:
        if cover_height is None:
            raise ValueError("channel_width needs a cover_height: a channel is a cut of some depth")
        if channel_width <= 0:
            raise ValueError(f"channel_width must be positive, got {channel_width}")


def _use_fem(
    conductor_thickness: float,
    cover_height: Optional[float],
    channel_width: Optional[float] = None,
) -> bool:
    """Whether to use the exact 2-D FEM solver instead of closed-form mapping."""
    if cover_height is not None and cover_height < _MIN_FEM_COVER_MM:
        return False
    return (
        cover_height is not None
        or channel_width is not None
        or conductor_thickness >= _MIN_FEM_THICKNESS_MM
    )


def _gcpw_analytic_z0_and_eps(
    trace_width: float,
    gap: float,
    substrate_height: float,
    eps_r: float,
    conductor_thickness: float = 0.0,
    cover_height: Optional[float] = None,
) -> Tuple[float, float]:
    """Closed-form conformal-mapping `(Z0_ohm, eps_eff)` approximation."""
    a = trace_width / 2.0
    b = a + gap

    k_sub = math.tanh(math.pi * a / (2.0 * substrate_height)) / math.tanh(
        math.pi * b / (2.0 * substrate_height)
    )
    if cover_height is None:
        k_air = a / b
    else:
        k_air = min(
            math.tanh(math.pi * a / (2.0 * cover_height)) / math.tanh(
                math.pi * b / (2.0 * cover_height)
            ),
            1.0 - 1e-15,
        )

    r_sub = _k_ratio(k_sub)
    r_air = _k_ratio(k_air) + sidewall_ratio(gap, conductor_thickness)
    eps_eff = (r_air + eps_r * r_sub) / (r_air + r_sub)
    z0 = _ETA0_OVER_2PI * math.pi / (math.sqrt(eps_eff) * (r_air + r_sub))
    return z0, eps_eff


def z0_gcpw_analytic(
    trace_width: float,
    gap: float,
    substrate_height: float,
    eps_r: float,
    conductor_thickness: float = 0.0,
    cover_height: Optional[float] = None,
) -> float:
    """Closed-form conformal-mapping approximation of GCPW impedance in ohms.

    Kept as a fast initial guess for the 2-D FEM root-finder and for comparing
    the analytic approximation against the 2-D field solve.
    """
    _validate_gcpw_args(trace_width, gap, substrate_height, eps_r, conductor_thickness, cover_height)
    return _gcpw_analytic_z0_and_eps(
        trace_width, gap, substrate_height, eps_r, conductor_thickness, cover_height
    )[0]


def z0_gcpw(
    trace_width: float,
    gap: float,
    substrate_height: float,
    eps_r: float,
    conductor_thickness: float = 0.0,
    cover_height: Optional[float] = None,
    channel_width: Optional[float] = None,
) -> float:
    """Characteristic impedance in ohms of a conductor-backed CPW, with a
    metal cover over it if `cover_height` is given (and grounded channel side
    walls if `channel_width` is also given).

    Uses the exact 2-D quasi-static FEM solver (`cpw_fem`) for covered lines
    and finite-thickness conductors (`conductor_thickness >= 1 um`), and the
    closed-form conformal-mapping formula for open-top thin-sheet lines.
    All linear dimensions are in millimetres.
    """
    _validate_gcpw_args(
        trace_width, gap, substrate_height, eps_r, conductor_thickness, cover_height, channel_width
    )
    if _use_fem(conductor_thickness, cover_height, channel_width):
        return cpw_fem.characteristic_impedance(
            trace_width,
            gap,
            substrate_height,
            eps_r,
            conductor_thickness,
            cover_height=cover_height,
            channel_width=channel_width,
        )[0]
    return _gcpw_analytic_z0_and_eps(
        trace_width, gap, substrate_height, eps_r, conductor_thickness, cover_height
    )[0]


def eps_eff_gcpw(
    trace_width: float,
    gap: float,
    substrate_height: float,
    eps_r: float,
    conductor_thickness: float = 0.0,
    cover_height: Optional[float] = None,
    channel_width: Optional[float] = None,
) -> float:
    """Quasi-static effective permittivity of a conductor-backed CPW."""
    _validate_gcpw_args(
        trace_width, gap, substrate_height, eps_r, conductor_thickness, cover_height, channel_width
    )
    if _use_fem(conductor_thickness, cover_height, channel_width):
        return cpw_fem.characteristic_impedance(
            trace_width,
            gap,
            substrate_height,
            eps_r,
            conductor_thickness,
            cover_height=cover_height,
            channel_width=channel_width,
        )[1]
    return _gcpw_analytic_z0_and_eps(
        trace_width, gap, substrate_height, eps_r, conductor_thickness, cover_height
    )[1]


def _bisect_gap_analytic(
    trace_width: float,
    substrate_height: float,
    eps_r: float,
    z0: float,
    conductor_thickness: float,
    low: float,
    high: float,
    tolerance: float,
    cover_height: Optional[float],
) -> Optional[float]:
    """Closed-form root in `[low, high]`, or None if unbracketed."""
    def z_of(gap: float) -> float:
        return z0_gcpw_analytic(
            trace_width, gap, substrate_height, eps_r, conductor_thickness, cover_height
        )

    if not z_of(low) <= z0 <= z_of(high):
        return None
    return float(brentq(lambda gap: z_of(gap) - z0, low, high, xtol=tolerance))


def _solve_gap_fem(
    trace_width: float,
    substrate_height: float,
    eps_r: float,
    z0: float,
    conductor_thickness: float,
    low: float,
    high: float,
    tolerance: float,
    cover_height: Optional[float],
    channel_width: Optional[float],
) -> Optional[float]:
    """Solve `z0_gcpw(gap) == z0` in `[low, high]` using safeguarded secant +
    bisection seeded from the closed-form analytic guess and slope.

    Typically converges in 3-4 2-D FEM evaluations (~100 ms cold, instant when
    cached) while remaining guaranteed to stay inside `[low, high]` and return
    `None` cleanly when the target is unreachable.
    """
    xtol = max(tolerance, 1e-8)
    z_tol = 1e-5  # 0.00001 ohm (~0.1 nm in gap)

    def f(gap: float) -> float:
        return z0_gcpw(
            trace_width,
            gap,
            substrate_height,
            eps_r,
            conductor_thickness,
            cover_height=cover_height,
            channel_width=channel_width,
        ) - z0

    b_lo: Optional[float] = None
    f_lo: Optional[float] = None
    b_hi: Optional[float] = None
    f_hi: Optional[float] = None

    def record(g: float, val: float) -> None:
        nonlocal b_lo, f_lo, b_hi, f_hi
        if val <= 0.0:
            if b_lo is None or g > b_lo:
                b_lo, f_lo = g, val
        if val >= 0.0:
            if b_hi is None or g < b_hi:
                b_hi, f_hi = g, val

    # Seed from the analytic conformal-mapping root if it lies in [low, high].
    g_an = _bisect_gap_analytic(
        trace_width, substrate_height, eps_r, z0, conductor_thickness,
        low, high, 1e-9, cover_height,
    )

    if g_an is None:
        # Analytic says unreachable; verify with the exact FEM endpoints before
        # giving up (near boundaries the two models can disagree by a few %).
        fl = f(low)
        if fl > 0.0:
            return None
        if abs(fl) <= z_tol:
            return low
        fh = f(high)
        if fh < 0.0:
            return None
        if abs(fh) <= z_tol:
            return high
        return float(brentq(f, low, high, xtol=xtol))

    g0 = g_an
    f0 = f(g0)
    if abs(f0) <= z_tol:
        return g0
    record(g0, f0)

    # First step using the analytic slope dZ/dg (zero FEM cost).
    dg = max(1e-4, 0.02 * g0)
    g_minus = max(low, g0 - dg)
    g_plus = min(high, g0 + dg)
    if g_plus > g_minus:
        dz_dg = (
            z0_gcpw_analytic(trace_width, g_plus, substrate_height, eps_r, conductor_thickness, cover_height)
            - z0_gcpw_analytic(trace_width, g_minus, substrate_height, eps_r, conductor_thickness, cover_height)
        ) / (g_plus - g_minus)
    else:
        dz_dg = 50.0
    dz_dg = max(dz_dg, 1.0)
    g1 = max(low, min(high, g0 - f0 / dz_dg))
    if abs(g1 - g0) < 1e-7:
        g1 = high if f0 < 0.0 else low
    f1 = f(g1)
    if abs(f1) <= z_tol:
        return g1
    record(g1, f1)

    # Ensure we have a valid bracket if the first step stayed on the same side.
    if b_lo is None:
        fl = f(low)
        if fl > 0.0:
            return None
        if abs(fl) <= z_tol:
            return low
        record(low, fl)
    if b_hi is None:
        fh = f(high)
        if fh < 0.0:
            return None
        if abs(fh) <= z_tol:
            return high
        record(high, fh)

    # Safeguarded secant inside [b_lo, b_hi] with bisection fallback.
    prev_g, prev_f = g0, f0
    cur_g, cur_f = g1, f1
    for _ in range(30):
        if b_hi - b_lo <= xtol:
            return 0.5 * (b_lo + b_hi)
        denom = cur_f - prev_f
        if abs(denom) > 1e-14:
            cand = cur_g - cur_f * (cur_g - prev_g) / denom
        else:
            cand = 0.5 * (b_lo + b_hi)
        # Keep the candidate strictly inside the bracket with a small margin;
        # fall back to bisection if secant tries to jump out or stagnates.
        margin = 0.05 * (b_hi - b_lo)
        if not (b_lo + margin <= cand <= b_hi - margin):
            cand = 0.5 * (b_lo + b_hi)
        fc = f(cand)
        if abs(fc) <= z_tol:
            return cand
        record(cand, fc)
        prev_g, prev_f = cur_g, cur_f
        cur_g, cur_f = cand, fc
    return 0.5 * (b_lo + b_hi)


def _min_cover_height_analytic(
    trace_width: float,
    substrate_height: float,
    eps_r: float,
    z0: float,
    conductor_thickness: float,
    max_gap: float,
) -> Optional[float]:
    def reaches(height: float) -> bool:
        return z0_gcpw_analytic(
            trace_width, max_gap, substrate_height, eps_r, conductor_thickness, height
        ) >= z0

    top = 100.0
    if not reaches(top):
        return None
    low, high = 1e-3, top
    if reaches(low):
        return low
    while high - low > 1e-6:
        mid = 0.5 * (low + high)
        if reaches(mid):
            high = mid
        else:
            low = mid
    return high


@functools.lru_cache(maxsize=512)
def _min_cover_height_cached(
    trace_width: float,
    substrate_height: float,
    eps_r: float,
    z0: float,
    conductor_thickness: float,
    max_gap: float,
) -> Optional[float]:
    top = 100.0

    def z_at(height: float) -> float:
        return z0_gcpw(
            trace_width, max_gap, substrate_height, eps_r, conductor_thickness, cover_height=height
        )

    if z_at(top) < z0:
        return None
    low = 1e-3
    if z_at(low) >= z0:
        return low

    # Tighten the initial bracket around the fast closed-form estimate so
    # 2-D FEM only needs ~4-6 evaluations instead of 27 bisection steps.
    seed = _min_cover_height_analytic(
        trace_width, substrate_height, eps_r, z0, conductor_thickness, max_gap
    )
    lo, hi = low, top
    if seed is not None:
        cand_lo = max(low, seed * 0.75)
        cand_hi = min(top, seed * 1.35)
        if z_at(cand_lo) < z0:
            lo = cand_lo
        else:
            hi = cand_lo
        if hi == top and z_at(cand_hi) >= z0:
            hi = cand_hi
        elif hi == top:
            lo = cand_hi

    return float(brentq(lambda h: z_at(h) - z0, lo, hi, xtol=1e-4))


def min_cover_height(
    trace_width: float,
    substrate_height: float,
    eps_r: float,
    z0: float = TARGET_Z0_OHM,
    conductor_thickness: float = 0.0,
    max_gap: Optional[float] = None,
) -> Optional[float]:
    """The lowest cover, in millimetres, over which a trace of this width
    reaches `z0` with a gap of at most `max_gap` (by default the widest slot
    the solve looks for, `MAX_GAP_PER_HEIGHT` substrate thicknesses). None if
    it does not, even with the cover far away.

    A higher cover loads the line less, so the impedance a given gap gives
    only rises with it, and a root-find locates the crossing.
    """
    if max_gap is None:
        max_gap = MAX_GAP_PER_HEIGHT * substrate_height
    return _min_cover_height_cached(
        float(trace_width),
        float(substrate_height),
        float(eps_r),
        float(z0),
        float(conductor_thickness),
        float(max_gap),
    )


@functools.lru_cache(maxsize=1024)
def _solve_gap_cached(
    trace_width: float,
    substrate_height: float,
    eps_r: float,
    z0: float,
    conductor_thickness: float,
    low: float,
    high: float,
    tolerance: float,
    cover_height: Optional[float],
    channel_width: Optional[float],
) -> float:
    use_fem = _use_fem(conductor_thickness, cover_height, channel_width)

    def _raise_unreachable(ch_width: Optional[float]) -> None:
        z_low = z0_gcpw(trace_width, low, substrate_height, eps_r, conductor_thickness, cover_height, ch_width)
        z_high = z0_gcpw(trace_width, high, substrate_height, eps_r, conductor_thickness, cover_height, ch_width)
        message = (
            f"{z0} ohm is unreachable for trace_width={trace_width} mm on "
            f"h={substrate_height} mm, eps_r={eps_r}"
            + (f" under a cover {cover_height} mm above the metal" if cover_height is not None else "")
            + f": the gap range {low}..{high} mm spans only {z_low:.2f}..{z_high:.2f} ohm. "
            "Choose a different trace width."
        )
        if cover_height is not None and z_high < z0:
            reach = min_cover_height(trace_width, substrate_height, eps_r, z0, conductor_thickness)
            message += (
                f" The cover is the limit: it needs to be at least {reach * 1000:.0f} um above the "
                "trace for a slot of a usable width to reach it."
                if reach is not None else ""
            )
            raise ReliefChannelError(message, kind="shallow", min_height=reach)
        raise ValueError(message)

    if not use_fem:
        gap = _bisect_gap_analytic(
            trace_width, substrate_height, eps_r, z0, conductor_thickness,
            low, high, tolerance, cover_height,
        )
        if gap is None:
            _raise_unreachable(None)
        if channel_width is not None:
            needed = trace_width + 2.0 * gap + 2.0 * wall_clearance(cover_height)
            if channel_width < needed:
                raise ReliefChannelError(
                    f"the {gap * 1000:.0f} um gap that makes a {trace_width} mm trace {z0:g} ohm under a "
                    f"cover {cover_height} mm above it makes a CPW {trace_width + 2.0 * gap:.3f} mm wide, "
                    f"which needs a channel at least {needed:.3f} mm wide (its walls "
                    f"{wall_clearance(cover_height):.2f} mm outside the slots); this one is "
                    f"{channel_width} mm.",
                    kind="narrow", gap=gap, needed_width=needed,
                )
        return gap

    # 2-D FEM path
    if channel_width is None:
        gap = _solve_gap_fem(
            trace_width, substrate_height, eps_r, z0, conductor_thickness,
            low, high, tolerance, cover_height, None,
        )
        if gap is None:
            _raise_unreachable(None)
        return gap

    # Covered line with explicit channel_width: solve with the actual grounded
    # channel side walls whenever a valid gap fits inside the wall-clearance
    # limit; otherwise distinguish "shallow" (cover ceiling too low even without
    # side walls) from "narrow" (channel too narrow for the CPW + clearances).
    clearance = wall_clearance(cover_height)
    g_wall_limit = (channel_width - trace_width) / 2.0 - clearance
    if g_wall_limit >= low:
        upper = min(high, g_wall_limit)
        gap = _solve_gap_fem(
            trace_width, substrate_height, eps_r, z0, conductor_thickness,
            low, upper, tolerance, cover_height, channel_width,
        )
        if gap is not None:
            return gap

    # Did not reach z0 inside [low, min(high, g_wall_limit)] with channel walls.
    # Solve the planar-cover problem (no side walls) to distinguish shallow vs narrow.
    gap_planar = _solve_gap_fem(
        trace_width, substrate_height, eps_r, z0, conductor_thickness,
        low, high, tolerance, cover_height, None,
    )
    if gap_planar is None:
        _raise_unreachable(None)

    gap_report = gap_planar
    needed = trace_width + 2.0 * gap_report + 2.0 * clearance
    if needed <= channel_width and channel_width > trace_width + 2.0 * low:
        # Rare boundary case: planar gap barely fits, but the side walls at
        # `wall_clearance` add enough capacitance to push the wall-loaded gap
        # slightly past `g_wall_limit`. Report the wall-loaded gap so
        # `needed_width` is strictly greater than `channel_width`.
        wall_hi = min(high, (channel_width - trace_width) / 2.0 - 1e-4)
        if wall_hi > low:
            gap_walls = _solve_gap_fem(
                trace_width, substrate_height, eps_r, z0, conductor_thickness,
                low, wall_hi, tolerance, cover_height, channel_width,
            )
            if gap_walls is not None:
                gap_report = gap_walls
                needed = trace_width + 2.0 * gap_report + 2.0 * clearance

    raise ReliefChannelError(
        f"the {gap_report * 1000:.0f} um gap that makes a {trace_width} mm trace {z0:g} ohm under a "
        f"cover {cover_height} mm above it makes a CPW {trace_width + 2.0 * gap_report:.3f} mm wide, "
        f"which needs a channel at least {needed:.3f} mm wide (its walls "
        f"{clearance:.2f} mm outside the slots); this one is "
        f"{channel_width} mm.",
        kind="narrow", gap=gap_report, needed_width=needed,
    )


def solve_gap_for_z0(
    trace_width: float,
    substrate_height: float,
    eps_r: float,
    z0: float = TARGET_Z0_OHM,
    conductor_thickness: float = 0.0,
    gap_bounds: Optional[tuple] = None,
    tolerance: float = 1e-9,
    *,
    cover_height: Optional[float] = None,
    channel_width: Optional[float] = None,
) -> float:
    """The gap, in millimetres, that gives `z0` for this trace width.

    With `cover_height` (the lid's relief depth, `route_clearence`) the line
    is solved with the cover over it using the 2-D FEM solver. With
    `channel_width` too (`route_width`) the 2-D FEM solver includes the real
    grounded channel side walls and refuses a channel narrower than
    `trace + 2 gap + 2 wall_clearance(cover_height)`. Either failure raises
    `ReliefChannelError`; an open-top line that cannot reach `z0` raises a
    plain `ValueError`.

    The gap is looked for between 0.1 um and `MAX_GAP_PER_HEIGHT` substrate
    thicknesses (`gap_bounds` overrides). A target that is only reached by a
    wider slot than that is refused as unreachable, rather than solved to a
    gap at which the line is no longer a CPW.
    """
    if channel_width is not None and cover_height is None:
        raise ValueError("channel_width needs a cover_height: a channel is a cut of some depth")
    if min(trace_width, substrate_height) <= 0:
        raise ValueError("trace_width and substrate_height must be positive")
    if eps_r <= 0:
        raise ValueError(f"eps_r must be positive, got {eps_r}")
    if conductor_thickness < 0:
        raise ValueError("conductor_thickness cannot be negative")
    if cover_height is not None and cover_height <= 0:
        raise ValueError(f"cover_height must be positive, got {cover_height}")
    if channel_width is not None and channel_width <= 0:
        raise ValueError(f"channel_width must be positive, got {channel_width}")

    low, high = gap_bounds if gap_bounds is not None else (1e-4, MAX_GAP_PER_HEIGHT * substrate_height)
    return _solve_gap_cached(
        float(trace_width),
        float(substrate_height),
        float(eps_r),
        float(z0),
        float(conductor_thickness),
        float(low),
        float(high),
        float(tolerance),
        None if cover_height is None else float(cover_height),
        None if channel_width is None else float(channel_width),
    )


def clear_cache() -> None:
    """Clear memoised CPW gap and 2-D FEM caches."""
    _solve_gap_cached.cache_clear()
    _min_cover_height_cached.cache_clear()
    cpw_fem.clear_cache()


# The die's line: a CPW on a silicon layer with air above (under the lid's relief
# channel) and air below (over the pedestal), by partial capacitances.
#
# This is the method of Li et al., "Experimentally verified, fast analytic and
# numerical design of superconducting resonators in flip-chip architectures"
# (arXiv:2305.05502): the cross-section is split by magnetic walls at the
# dielectric-air interfaces and the capacitances add,
#
#   C_air  = r(k_top) + r(k_low)
#   C_tot  = C_air + (eps_r - 1) * r(k_sub)
#   Z0     = eta0 / (2 sqrt(C_tot * C_air))
#
# with r(k) = K(k)/K(k'), k_top = tanh ratio at the lid's ceiling (cover_height),
# k_low = tanh ratio at the box floor (substrate + air_below), and k_sub the SINH
# ratio at the substrate's own thickness: the layer's extra capacitance is that of
# a finite slab with air on its other side, whatever lies beyond the air.
#
# Against HFSS's Line impedance check (which_line = chip) this formula reads 1.00-1.05
# times lower, with no dependence on trace width (0.05-0.3 mm), lid height (0.15-1 mm)
# or air depth (0.5-4 mm); it rises from 1.024 to 1.049 over die thickness 0.2-0.8 mm.
# CHIP_HFSS_IMPEDANCE_FACTOR is the mean over those solves (0.381 mm die: 1.02-1.03).
# For the 200 nm thin-film die, `z0_die` already agrees with 2-D FEM to ~0.5 %.
# The solves are in runs/chip_gap_study (2026-11-25, 2026-12-01).
CHIP_HFSS_IMPEDANCE_FACTOR = 1.025

# The widest die trace the formula has been checked against HFSS for, in die
# thicknesses (0.3 mm on the 0.381 mm die). A wider one is refused as unreachable.
MAX_CHIP_TRACE_PER_HEIGHT = 0.8


def z0_die(
    trace_width: float,
    gap: float,
    substrate_height: float,
    eps_r: float,
    conductor_thickness: float = 0.0,
    cover_height: Optional[float] = None,
    air_below: Optional[float] = None,
) -> float:
    """Impedance in ohms of the die's CPW by partial capacitances, before the
    HFSS factor. `cover_height` is the lid's ceiling above the metal and
    `air_below` the air between the silicon and the box floor, both in mm;
    None means open above, and air all the way below.
    """
    if min(trace_width, gap, substrate_height) <= 0:
        raise ValueError("trace_width, gap and substrate_height must all be positive")
    if cover_height is not None and cover_height <= 0:
        raise ValueError(f"cover_height must be positive, got {cover_height}")
    if air_below is not None and air_below < 0:
        raise ValueError(f"air_below cannot be negative, got {air_below}")
    a = trace_width / 2.0
    b = a + gap

    def tanh_ratio(height: float) -> float:
        return min(math.tanh(math.pi * a / (2.0 * height)) / math.tanh(math.pi * b / (2.0 * height)),
                   1.0 - 1e-15)

    k_top = a / b if cover_height is None else tanh_ratio(cover_height)
    k_low = a / b if air_below is None else tanh_ratio(substrate_height + air_below)
    k_sub = math.sinh(math.pi * a / (2.0 * substrate_height)) / math.sinh(math.pi * b / (2.0 * substrate_height))

    c_air = _k_ratio(k_top) + sidewall_ratio(gap, conductor_thickness) + _k_ratio(k_low)
    c_tot = c_air + (eps_r - 1.0) * _k_ratio(k_sub)
    return _ETA0_OVER_2PI * math.pi / (math.sqrt(c_tot / c_air) * c_air)


def solve_chip_gap_for_z0(
    trace_width: float,
    substrate_height: float,
    eps_r: float,
    z0: float = TARGET_Z0_OHM,
    conductor_thickness: float = 0.0,
    *,
    cover_height: Optional[float] = None,
    air_below: Optional[float] = None,
) -> float:
    """The gap in mm that makes the die's CPW read `z0` in HFSS's Line impedance
    check: `z0_die` for `z0 / CHIP_HFSS_IMPEDANCE_FACTOR`, found with brentq.

    Pass the lid's relief depth over the die as `cover_height` and the
    pedestal's depth as `air_below` (a model without them is open above and has
    air all the way below). A target that no gap up to `MAX_GAP_PER_HEIGHT`
    substrate thicknesses reaches raises ValueError.
    """
    if trace_width > MAX_CHIP_TRACE_PER_HEIGHT * substrate_height:
        raise ValueError(
            f"{z0} ohm is unreachable for the die's trace_width={trace_width} mm on h={substrate_height} mm: "
            f"the die's formula is checked against HFSS only up to a trace of "
            f"{MAX_CHIP_TRACE_PER_HEIGHT * substrate_height:.3f} mm ({MAX_CHIP_TRACE_PER_HEIGHT:g} die thicknesses). "
            "Choose a different trace width.")
    target = z0 / CHIP_HFSS_IMPEDANCE_FACTOR
    low, high = 1e-4, MAX_GAP_PER_HEIGHT * substrate_height

    def z_of(gap):
        return z0_die(trace_width, gap, substrate_height, eps_r, conductor_thickness, cover_height, air_below)

    if not z_of(low) <= target <= z_of(high):
        raise ValueError(
            f"{z0} ohm is unreachable for the die's trace_width={trace_width} mm on h={substrate_height} mm, "
            f"eps_r={eps_r}: the gap range {low}..{high} mm spans only "
            f"{z_of(low) * CHIP_HFSS_IMPEDANCE_FACTOR:.2f}..{z_of(high) * CHIP_HFSS_IMPEDANCE_FACTOR:.2f} ohm. "
            "Choose a different trace width.")
    return float(brentq(lambda gap: z_of(gap) - target, low, high, xtol=1e-9))


def permittivity_of(material_name: str) -> float:
    """eps_r for a material named in the run's material settings."""
    try:
        return PERMITTIVITY[material_name]
    except KeyError:
        raise KeyError(
            f"No permittivity known for material {material_name!r}. Add it to "
            f"cpw.PERMITTIVITY -- known: {sorted(PERMITTIVITY)}."
        ) from None

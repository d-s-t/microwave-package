# Launch-only study: plan (Phase 1, 2026-10-26)

Session: launch-study (worktree `claude/launch-study-59e5fb`). Design only: no AEDT, SolidWorks, Altium or runs so far. Nothing built.

## 0. What the code does today (facts read from the repo)

- **Connector footprint** (`design/smp.py`, measured from the vendor PcbLib): signal pad 0.48 mm across x 1.4 mm along; 4 ground pads 0.5x0.5 at (+-2.0, +-2.0); ground land half-size 2.6 mm; **anti-pad void radius 2.3 mm** in the top ground; escape slot half-width 1.0 mm; pad centre 2.9 mm from the connector origin; launch reaches `LENGTH = 6.2` mm back onto the board (`INNER_V - OUTER_V`).
- **Board side** (`base_parts/altium/GenerateFromParams.pas`, contour code near lines 465-560): the top ground is cut round the void, runs out the slot, is pulled back to `launch_clearance` (0.2) off the pad (`pad_ground_edge` in `design/constraints.py`) for `PullReach`, then steps to the CPW gap edge. The trace (0.2 mm on TMM; `cpw_trace_width`) meets the 0.48 mm pad with a **plain step, no taper**. The gap is solved per substrate and lid in `design/cpw.py` (`solve_gap_for_z0`, with `lid_cover`).
- **Connector in HFSS** (`hfss/model_builder.place_connectors`): 3 solids from `base_parts/smp_connector_split.step` (outer, centre, LCP bead, eps about 3.6), stood upright on the launch. The `connector` plane is a PEC-backed wave port across the 2.0 mm air bore above the bead (`hfss/driven/ports.py`, `_connector_wave_ports`), so the whole transition is inside S11.
- **Existing cheap check to build on**: `hfss/line/` (solution type `LineImpedance`): `section.py` (pure data: substrate, trace, gaps, ground, via posts, lid with relief channel), `build.py` (draws it, wave ports on both end faces, interpolating sweep), registered in `hfss/line/__init__.py` with `build_model`, `needs_solid=False`, `hfss_solution_type="DrivenModal"`. No connector, and its section is only +-1.5 mm wide (too narrow for the launch: void 2.3 mm, land 2.6 mm).
- **Sweepable parameters** are any plain numeric in `base_parts/default.txt`, labelled/grouped in `design/parameter_meta.py` (`LABELS`, `GROUPS`; `launch_clearance` is already there). Substrate is NOT a parameter: it is the run's `materials.mat_pcb` setting.
- **Pad size** is the vendor footprint (library), so on a real board a different pad is not a parameter today.

## 1. Hypothesis the study tests

Each launch has: coax -> 0.48 x 1.4 mm pad over a ground plane with a 2.3 mm void (a patch-like capacitive section, more so at high eps) -> step to a 0.2 mm trace. |G| about 0.3 per launch on TMM (time domain, `s11_analysis.py`, peak near 0.7 mm) says much of it is pad/void/step. The earlier `launch_clearance` sweep only moved the pull-back, the least likely lever. Candidates in expected order: trace width closer to the pad (the step), taper, pad width/length, void/ground structure (fixed by the vendor), lid over the launch, substrate.

## 2. The cheap model (one launch only)

Geometry (x from the board end): connector (3 solids) on the launch; board `launch_length_mm` about 12 mm (launch 6.2 mm + 6 mm of 50 ohm CPW); half-width +-3.5 mm (covers land 2.6 mm); substrate; bottom copper; top copper (pad, optional taper, trace, grounds with void/slot/pull-back); via fence as the board has it (from `section.from_parameters` rules); lid with the SMP window (5.6 mm, `smp_window_extra`) and relief channel; box floor. Vacuum box as `line.section.Section.region`, extended up round the connector (as `build_vacuum`).

Ports: **port 1** = the connector bore wave port (existing `_connector_wave_ports`, connector 1 only, same reference plane as the full runs); **port 2** = 50 ohm CPW wave port on the cut end face (as `line/build._ports`, sized to the wider cross-section). With port 2 matched, S11 is the launch alone, no standing wave. 2-20 GHz, interpolating sweep, adapt at 20 GHz, max delta S 0.02.

Risk: the earlier line check found a +-3 mm section collapses Zo above 14 GHz (box modes beside the fence). The via fence is in the model for that reason; the gate is the baseline validation below. Fallbacks: `line_modes` 2-3, narrower cut, or compare only up to 14 GHz.

### Geometry source: Python, not Altium
Draw the launch copper in Python (`hfss/launch/geometry.py`, pure data like `line/section.py`), mirroring the `GenerateFromParams.pas` contour from `smp.as_parameters()`. Reasons: taper and pad width/length are free parameters without touching the Delphi script; no Altium use. The copy is checked offline against the real board: build the baseline polygons and compare with the first 12 mm of `copper.txt` of a finished run (e.g. runs/run_20261025_143807/models/default/copper.txt, read-only). A winning geometry is ported to `GenerateFromParams.pas` in a separate PR.

### Validation against the full runs (read-only, no solver)
Baseline combos on RO3003 / RO4003 / TMM 10i vs the three bare runs (143807, 145007, 141347):
1. S11 level: S11_full = G1 + G2 e^{-j2 beta L} (+ multiples), ripple envelope |G1| +- |G2|. Launch-only |S11| should sit at the mean of the ripple max and min (about |G|).
2. Time domain: launch-only TDR (same Kaiser window, `s11_analysis` TDR) should show one peak at the same distance (about 2 mm from the port plane) with the same |G| as the near peak of the full run.
3. Phase of S11 at the port plane.
Proposed pass: peak |G| within 15 %, position within 0.5 mm, band-mean S11 within 1.5 dB. If it fails, fix the model before any geometry sweep.

## 3. Parameters to sweep, and how each is implemented

| Lever | Parameter | In the system today? | Needs |
|---|---|---|---|
| Trace width, gap re-solved for 50 ohm | `cpw_trace_width` | yes (`cpw.solve_gap_for_z0`, `constraints`) | nothing; 0.2 / 0.3 / 0.4 / 0.48 mm |
| launch_clearance | `launch_clearance` | yes | nothing (flat below 10 GHz); one extra point 0.1 |
| Lid relief over the launch | `route_clearence`, `route_width`, `smp_window_extra` | yes | nothing for these; a separate depth under the SMP window is new: `launch_relief_depth` (default = `route_clearence`), lid builder only |
| Substrate | `materials.mat_pcb` | setting, not a parameter | one run per substrate; no code |
| **Taper** pad -> trace | `launch_taper_length` (0 = today's step); start width = pad width, end = `cpw_trace_width` | **new** | `default.txt` entry + `LABELS`/`GROUPS`; polygon in `hfss/launch/geometry.py`; later `GenerateFromParams.pas`; ground edge keeps the `pad_ground_edge` rule |
| **Pad size** | `launch_pad_width`, `launch_pad_length` (0 = vendor 0.48 x 1.4) | **new** | same files; on a real board a custom footprint (vendor footprint is fixed) |
| Void / slot | 2.3 / 1.0 mm | fixed by vendor | not swept unless asked |

### Combinations (<= 12), staged
Stage A, TMM 10i (worst case): 1 baseline; 2-4 trace 0.3 / 0.4 / 0.48; 5-6 taper 0.5 / 1.0 mm (0.2 trace); 7 pad width 0.30; 8 pad length 0.9; 9 relief depth 0.5 over the launch; 10 launch_clearance 0.1.
Stage B (substrate): baseline + best of A on RO3003 and RO4003 = 4 more; drop 10 and one of 2/3 to stay at 12.

Run time (guess, not measured): full quick preset about 20 min (50x25 mm, two connectors, not converged); this is about a quarter of the volume with one connector -> **5-10 min per combination on the worker**, 12 combinations about 1-2 h. Local student solve is an open question (below).

## 4. How it is run

New solution type `LaunchStudy`, new package `hfss/launch/`, registered like `LineImpedance` (`hfss_solution_type="DrivenModal"`, `build_model`, `needs_solid=False`, `task_id_prefix="launch"`). Not a mode of the line check (no connector, other ports; keeps connector code out of `hfss/line`). Reused: `line.section.Part`, `model_builder.assign_materials_and_boundaries` / `carve_vacuum` / `place_connectors`, `ports._connector_wave_ports`, `line.build._ports`, `s11_analysis` TDR.

New/changed files: `hfss/launch/{__init__,geometry,build,results}.py`; one import line in `hfss/__init__.py`; `base_parts/default.txt` (4 numerics) + `design/parameter_meta.py`; `tests/test_launch_geometry.py` (baseline vs `copper.txt` fixture), `tests/test_launch_study.py`; short `LAUNCH_STUDY.md` and a README line.

**Output** per combination: `results.csv` (freq, s11_db, s11_deg, re, im) and a summary row: band-mean S11 (2-10, 10-17, 17-20 GHz), max S11 and its frequency, time-domain peak (distance, |G|, second peak), `smith.csv` (re/im S11) with a Smith-chart HTML over the combinations, and a one-page comparison with the full-run validation.

Run creation by the manager (shared apps) via the web API / queue script. To check in Phase 2: `workflow/stages.py` for `needs_solid=False` (the line check "goes straight from the Altium step to AEDT"): the Altium stage must be skippable for this type too, since the copper is drawn in HFSS.

## 5. Phase 2 steps (after OK)
1. `geometry.py` + offline test against `copper.txt` (no apps). 2. Check `stages.py` for skipping Altium. 3. `build.py`, `results.py`, registration, parameters, tests; PR to reviewer `local_04a1a593-...`. 4. Manager: one baseline TMM combo (local if allowed, else worker) to prove the model against the criteria. 5. Stage A, Stage B. 6. Report.

## 6. Open questions for the manager
1. README says the student licence covers creating a setup, not solving; is a local solve possible, and what element limit? Else everything goes to the worker (assumed).
2. Python-drawn launch (not Altium) acceptable for the study, port to the Delphi generator only for a winner?
3. Pad size/shape treated as a custom-footprint change in the report?
4. 12 combinations as in section 3, TMM first: OK?
5. May I read finished runs' `copper.txt` / `results.csv` read-only under D:\microwave-package\runs?

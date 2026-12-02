# Task D: pedestal shape comparison, plan (2026-10-18)

Phase 1 only. Not committed. Nothing run, no apps touched, no queue checked.

## What was read

- `README.md`: pipeline, bare board, Line impedance (`which_line`, `section_length_mm`, `--setting NAME=VALUE`).
- `PRE_MANUFACTURING.md` S2/S3/S4 rows: chip-line check recipe; S3 says HFSS wants a chip gap of 121 um (ratio 0.72 to analytic 168.69 um). S2 chip Zo 54.6 ohm failed at the analytic gap. The chip-line check uses 1-20 GHz, 2 mm section.
- PR #77 (`gh pr view 77`) could not be read: GitHub GraphQL was unreachable from this sandbox. Its content was taken from `microwave_package/design/pedestal.py` instead. That file rounds the 8 corners of the octagon recess with `pedestal_corner_radius` (default 1.0), checks radius <= leg limit (1.366 mm at chip_leg 0.8) and radius <= half the smaller side.
- Reference run `runs/run_20261009_191045/run_config.json`: DrivenModal, modes 20, max_delta_f 5, max_passes 4, f 2-26 GHz, sweep_points 97, max_delta_s 0.05, coarse sweep on, fine windows auto, port 50 ohm, reference_plane connector, run_both true, student_version true, use_altium true, TMM 10i, aluminium box, perfect-E box and conductors, Nb chip conductors, Al wirebonds, screws on, no_chip 1 (bare board) in the reference. **The reference is a bare board; the variants must include the chip (no_chip = 0), as the task says.**

## Manager decisions (2026-10-18)

- Variant (a) = main as it stands (octagon with R=1 corner fillets).
- PR #77 unreadable is a sandbox network limit; the code is the source.
- Keep the chip (`no_chip=0`).
- **Stack constraint:** the pedestal-shape branch (PR #82, `claude/pedestal-shapes-6d30a5`) sits on #79, which rounds the box cavity corners (R=1). HFSS runs on it only after the PCB is rounded too (session C, `claude/pcb-corners-c-395e8f`). Order: C finishes its AEDT model-build check, the manager merges C into the stack, then sends "GO D" with the exact branch.
- **Confound:** (a) on main also differs by the cavity/PCB rounding. State this in the summary. If cheap, also run (b) with the same settings so the (a)-(b) gap sits next to the (b)-(c) gap.
- Until GO D: no apps, runs, or queue.

## Open point for the manager (decide before GO D)

"Legacy octagon pocket of main": main already has the corners rounded by default. A sharp octagon needs `pedestal_corner_radius` > 0 under the current checks, so it cannot be reproduced exactly. **Proposal:** variant (a) = main as it stands (octagon, default corner radius 1.0 mm). If P's branch changes this, use the setting P provides.

## Common settings (all three variants)

- `mat_pcb` = "Rogers TMM 10i (tm)"
- `cpw_trace_width` = 0.20
- lid = new default (1.2 x 0.3 mm)
- `chip_trace_width` = 0.2
- `pedestal_depth` = default (do not set)
- `no_chip` = 0 (chip present)
- `screws_on` = 1, `vents_on` = 1 (defaults)
- Analysis as in the reference run except as noted below

## Variants

| id | pocket | parameters (names from P's branch, to confirm at GO D) |
|---|---|---|
| (a) | octagon, main as it is | `pedestal_size` unset, `pedestal_shape` = octagon (default) |
| (b) | 6.25 mm square, 1 mm corner radius | `pedestal_shape` = square, `pedestal_size` = 6.25, `pedestal_corner_radius` = 1.0 |
| (c) | 6.25 mm diameter circle | `pedestal_shape` = circle, `pedestal_size` = 6.25 |

## Runs per variant

### 1. Driven Modal, 2-20 GHz, 0.25 GHz spacing (73 points)

The reference uses sweep_points 97 over 2-26 GHz, which is 0.25 GHz spacing. For 2-20 GHz at 0.25 GHz, 73 points.

```bash
python -m microwave_package.pipeline --solution-type DrivenModal --f-start-ghz 2 --f-stop-ghz 20 --setting sweep_points=73 --setting modes=20 --setting max_delta_f=5 --setting max_passes=4 --setting reference_plane=connector --setting run_both=1 --setting no_chip=0 --setting screws_on=1 --setting cpw_trace_width=0.2 --setting chip_trace_width=0.2 --setting pedestal_shape=<octagon|square|circle> --setting pedestal_size=<6.25 for b and c> --setting pedestal_corner_radius=<1.0 for b>
```

Flag names beyond `--solution-type`, `--f-start-ghz`, `--f-stop-ghz`, `--sweep` are assumed to work through `--setting`. Check the pipeline's `--help` before the first run.

### 2. Line impedance, chip, 1-20 GHz, 2 mm section

```bash
python -m microwave_package.pipeline --solution-type LineImpedance --setting which_line=chip --setting section_length_mm=2 --setting line_f_start_ghz=1 --setting line_f_stop_ghz=20 --setting cpw_trace_width=0.2 --setting chip_trace_width=0.2 --setting pedestal_shape=<...> --setting pedestal_size=<...>
```

The pocket shape is not expected to touch the chip-line section (it is solved open-top in the lid pocket), so this is a control. Expect the same Zo across variants; a difference would be a finding.

### 3. Eigenmode, 20 modes, dF 5 %, 4 passes (optional, only if time allows)

Same settings as the driven run, with the eigenmode solution type. Run last.

## Analysis

- S11 mean and S21 "clean" share (S21 above -3 dB; definition in `RESULTS_CONCLUSIONS.md`) per band [2,10], [10,17], [17,20] GHz. Reuse `microwave_package/hfss/driven/s11_analysis.py` and the compare modules.
- Chip-line Zo (mean and range over 1-20 GHz) against 50 +- 2.5.
- Lowest modes from the eigenmode run, if run.
- Noise reference: run-to-run about +-0.5 dB on S11/S21 and 1-2 % of clean share. A difference must exceed that to count.

## Stop rules

- Altium: use the one open instance; if it refuses scripts for 120 s, stop and report (window title/class only).
- AEDT: one instance; reuse the idle `ansysedtsv` if present.
- SolidWorks: needed for the box models; if another session has documents open, tell the manager and wait.
- Queue: check `A:\pending` and `A:\in_progress` before each launch.
- Budget: `mcp__ccd_session_mgmt__get_usage` before each run and about every 20 min; if "Weekly · all models" is 25 % or more, finish the run in progress, commit, push, report.

## Phase 2 deliverables (after "GO D")

- `git fetch origin`; merge the pedestal-shape branch and `origin/main`.
- `pedestal-shapes-20261018.md` at the repo root: summary on top, table with run ids and dates.
- Commit, push, open a PR, do not merge.

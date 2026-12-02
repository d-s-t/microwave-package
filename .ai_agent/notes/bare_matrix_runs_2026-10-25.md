# Bare matrix runs 2026-10-25 (vents off, 12-run plan)

Re-created after the vents fix: every run posted with vents_on 0 (saved 0.0). The earlier batch (132232 ... 140011, incl. failed 134128) was deleted.

- FINE = DrivenModal driven only, 2-20 GHz, 361 points, max_passes 12, min_passes 3, min_converged 2, max_delta_s 0.02, max_delta_f 3.0.
- QUICK = 73 points, max_passes 4, min_passes 1, min_converged 1, max_delta_s 0.05. Known deviation: max_delta_f is saved as 3.0 on every run (QUICK preset says 5.0); the web app does not read max_delta_f from the form, so this needs a code change or acceptance.

Common: wirebonds on, perfect_e_box on, perfect_e_conductors on, screws on, vents off, mat_box aluminum, copper PCB, niobium chip, aluminium bond wires.

| # | Run id | Label | Substrate | Trace (mm) | Chip | Recess | Settings | Created |
|---|---|---|---|---|---|---|---|---|
| 1 | run_20261025_141347 | claim check 2026-10-25 V1 bare TMM (vents off) | Rogers TMM 10i (tm) | 0.2 | no (bare) | none | FINE | 14:13:47 |
| 2 | run_20261025_141807 | claim check 2026-10-25 V2 chip TMM (vents off) | Rogers TMM 10i (tm) | 0.2 | yes (silicon) | square (depth 0.5) | FINE | 14:18:06 |
| 3 | run_20261025_142208 | bare matrix 2026-10-25 N1 bare TMM square recess (vents off) | Rogers TMM 10i (tm) | 0.2 | no (bare) | square (depth 0.5) | FINE | 14:22:07 |
| 4 | run_20261025_142608 | claim check 2026-10-25 N2 chip TMM no recess (vents off) | Rogers TMM 10i (tm) | 0.2 | yes (silicon) | none | FINE | 14:26:08 |
| 5 | run_20261025_143008 | claim check 2026-10-25 V3 chip TMM silicon->vacuum (vents off) | Rogers TMM 10i (tm) | 0.2 | yes (vacuum) | square (depth 0.5) | FINE | 14:30:08 |
| 6 | run_20261025_143407 | bare matrix 2026-10-25 TMM circle recess (vents off) | Rogers TMM 10i (tm) | 0.2 | no (bare) | circle (shape 1, depth 0.5) | FINE | 14:34:07 |
| 7 | run_20261025_143807 | bare matrix 2026-10-25: RO3003, no recess (vents off) | Rogers RO3003 (tm) | 0.4 | no (bare) | none | QUICK | 14:38:07 |
| 8 | run_20261025_144208 | bare matrix 2026-10-25: RO3003, square recess (vents off) | Rogers RO3003 (tm) | 0.4 | no (bare) | square (depth 0.5) | QUICK | 14:42:07 |
| 9 | run_20261025_144609 | bare matrix 2026-10-25: RO3003, circle recess (vents off) | Rogers RO3003 (tm) | 0.4 | no (bare) | circle (shape 1, depth 0.5) | QUICK | 14:46:09 |
| 10 | run_20261025_145007 | bare matrix 2026-10-25: RO4003, no recess (vents off) | Rogers RO4003 (tm) | 0.35 | no (bare) | none | QUICK | 14:50:07 |
| 11 | run_20261025_145407 | bare matrix 2026-10-25: RO4003, square recess (vents off) | Rogers RO4003 (tm) | 0.35 | no (bare) | square (depth 0.5) | QUICK | 14:54:07 |
| 12 | run_20261025_145807 | bare matrix 2026-10-25: RO4003, circle recess (vents off) | Rogers RO4003 (tm) | 0.35 | no (bare) | circle (shape 1, depth 0.5) | QUICK | 14:58:07 |

Saved-config checks:
- Run 2 vs run 1 expected: chip on and depth 0.5 (checked at creation).
- Run 4 vs run 2: only pedestal_depth (0.5 -> 0), plus label and timestamp (checked after creation).
- Run 5 vs run 2: only analysis_settings.materials.mat_chip (silicon -> vacuum), plus label and timestamp (checked).
- Runs 8 vs 7 and 11 vs 10: only pedestal_depth 0 -> 0.5 and label (checked).
- RO runs: cpw_trace_width 0.4 (RO3003) and 0.35 (RO4003), in mm, saved as such.

Model status so far: run 3 (N1, bare square recess) built with no intersection error, the first bare+recess build after the vents fix. Runs 1-12 later stages were not all checked in this file.

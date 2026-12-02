# Claim-check runs 2026-10-25

Claim: the chip does not create the S11 mismatch; the -7 dB mean S11 below 10 GHz is already on the bare TMM 10i board (launch/pad-to-trace step).

Web app: http://127.0.0.1:5000, main b194d33 (after PR #95), restarted 13:22.
Created with `.ai_agent/tools/queue_runs.py` (every form field explicit). V3 was posted through the same tool with `MATERIALS["mat_chip"]` overridden to `vacuum` (see below).

## Runs

| Run | Label | Created | mat_chip | no_chip | pedestal_depth | pedestal_shape |
|---|---|---|---|---|---|---|
| run_20261025_132232 | claim check 2026-10-25 V1 bare TMM | 13:22:32 | silicon | 1 | 0 | 0 |
| run_20261025_132318 | claim check 2026-10-25 V2 chip TMM | 13:23:18 | silicon | (absent) | 0.5 | 0 |
| run_20261025_132445 | claim check 2026-10-25 V3 chip TMM silicon->vacuum | 13:24:45 | vacuum | (absent) | 0.5 | 0 |

Earlier V1 and V2 (run_20261025_130744 and the 13:14 V2 run) were deleted by the manager before this set; they are not part of the claim check.

## Common settings (all three)

- Substrate `Rogers TMM 10i (tm)`, cpw_trace_width 0.2, chip_trace_width 0.2, pedestal_diameter 6.25, screws and vents on.
- DrivenModal only (no eigenmode), reference_plane connector, which_line board.
- f_start 2.0 GHz, f_stop 20.0 GHz, sweep_points 361 (0.05 GHz step), coarse_sweep on, fine_windows off, adapt_at f_stop.
- Solver: max_passes 12, min_passes 3, min_converged 2, max_delta_s 0.02, max_delta_f 3.0 (set explicitly, overriding the converged preset's max_passes 99).
- Wirebonds on, perfect_e_box on, perfect_e_conductors on, student_version, use_altium on.
- mat_box aluminum, mat_conductor_pcb copper, mat_conductor_chip niobium, mat_wirebond aluminum.

## Field diffs (from the saved run_config.json)

- V2 vs V1: `no_chip` 1 → absent; `pedestal_depth` 0 → 0.5. Nothing else.
- V3 vs V2: `mat_chip` silicon → vacuum. Nothing else.

## Notes

- The web form's chip-material list (`model_builder.MATERIAL_OPTIONS["mat_chip"]`) is silicon, sapphire, gallium_arsenide, SiC; it does not list vacuum. The form's "Custom..." path takes any typed name and the server uses it as-is, so `vacuum` was posted directly. The chip is therefore assigned the library's vacuum material, the same as the die opening with no silicon.
- V1 and V2 were checked for Altium and SolidWorks stage completion before the next run was created. V3 was created after V2's Altium and SolidWorks stages passed.
- Analysis runs on the remote worker (2–4 h each); this note does not wait for it.

## Status

- V1: Altium and SolidWorks done; model build done; in postprocessing (analysis follows on the remote worker).
- V2: Altium and SolidWorks done; model build done; in postprocessing (analysis follows on the remote worker).
- V3: Altium and SolidWorks done; model build done; in postprocessing (analysis follows on the remote worker).

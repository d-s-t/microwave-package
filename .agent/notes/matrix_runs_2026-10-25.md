# Matrix runs 2026-10-25

Web app: http://127.0.0.1:5000 (started from main b128f56, session 2). Spec: `scratchpad/matrix_20261025.json`, posted with `.ai_agent/tools/queue_runs.py`.
Settings (all runs): DrivenModal, 2-20 GHz, 73 points, quick preset, include_wirebonds on, perfect_e_box on, perfect_e_conductors on, screws and vents on, chip on (bare runs: no_chip 1). No eigenmode.
Pedestal options: none = depth 0, square = shape 0 depth 0.5, circle = shape 1 depth 0.5, pedestal_diameter 6.25 on all.
Gap: solved by the app for 50 ohm (not typed, not recorded in the run files). The web app accepted all trace widths; no refusals and no substitutions were needed.

| Run id | Label | Substrate | CPW trace (mm) | Pedestal | Status at 12:40 |
|---|---|---|---|---|---|
| run_20261025_123549 | matrix 2026-10-25: TMM 10i, no pedestal | Rogers TMM 10i (tm) | 0.2 | none | **complete, no model** (Altium copper export timed out) |
| run_20261025_123605 | matrix 2026-10-25: TMM 10i, square pedestal 0.5 | Rogers TMM 10i (tm) | 0.2 | square 0.5 | **failed**: SolidWorks lid_inside SaveAs produced no STEP |
| run_20261025_123620 | matrix 2026-10-25: TMM 10i, circle pedestal 0.5 | Rogers TMM 10i (tm) | 0.2 | circle 0.5 | queued, Altium/SolidWorks done |
| run_20261025_123636 | matrix 2026-10-25: RO3003, no pedestal | Rogers RO3003 (tm) | 0.4 | none | queued, Altium/SolidWorks done |
| run_20261025_123651 | matrix 2026-10-25: RO3003, square pedestal 0.5 | Rogers RO3003 (tm) | 0.4 | square 0.5 | queued |
| run_20261025_123706 | matrix 2026-10-25: RO3003, circle pedestal 0.5 | Rogers RO3003 (tm) | 0.4 | circle 0.5 | queued |
| run_20261025_123721 | matrix 2026-10-25: RO4003, no pedestal | Rogers RO4003 (tm) | 0.35 | none | queued, Altium/SolidWorks done |
| run_20261025_123736 | matrix 2026-10-25: RO4003, square pedestal 0.5 | Rogers RO4003 (tm) | 0.35 | square 0.5 | queued |
| run_20261025_123751 | matrix 2026-10-25: RO4003, circle pedestal 0.5 | Rogers RO4003 (tm) | 0.35 | circle 0.5 | queued |
| run_20261025_123806 | matrix 2026-10-25: TMM 10i, bare board reference | Rogers TMM 10i (tm) | 0.2 | bare (no_chip) | queued |
| run_20261025_123821 | matrix 2026-10-25: RO3003, bare board reference | Rogers RO3003 (tm) | 0.4 | bare (no_chip) | queued |
| run_20261025_123836 | matrix 2026-10-25: RO4003, bare board reference | Rogers RO4003 (tm) | 0.35 | bare (no_chip) | queued |

## Problems
1. `run_20261025_123549` finished without a model: Altium never started ExportCopper within 120 s because it was busy with other runs, so the request was withdrawn. The run is marked complete with no model. Needs a re-run (not done).
2. `run_20261025_123605` failed in SolidWorks: "lid_inside: SaveAs returned but no (non-empty) STEP file was found on disk". Likely contention with the other builds started 15 s apart. Not retried. Needs a re-run after the queue drains. I did not touch any SolidWorks documents.
3. All 12 were created 15 s apart and share one Altium and one SolidWorks, so the Altium 120 s timeout is the bottleneck. Expect more withdrawn requests if the rest of the queue waits.
4. Reference run `run_20261020_103237` (named in the brief as the pedestal-B settings source) does not exist in `runs/` or on `C:\microwave-package`. The notes describe it as a rounded-square pocket run. So the form-field diff against it could not be made. Settings were taken from `queue_runs.py` BASE_SETTINGS, and run_config.json of `run_20261025_123549` confirms 2-20 GHz, 73 points, quick, wirebonds and perfect-E box on, and no sweep fields.

## Decision needed
Re-create the two failed runs (TMM no pedestal, TMM square) once Altium and SolidWorks are idle.

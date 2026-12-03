# Task B: lid and substrate comparison, plan (2026-10-18)

Phase 1 only: no apps, no runs, no queue. Notes for the manager; not committed.

## Reference and what changes

- Reference: `runs/run_20261009_191045` (B1, TMM 10i, bare), 2-26 GHz, 97 points (0.25 GHz step),
  driven + paired eigenmode (`run_both: true`), fine windows auto, max delta S 0.05, 4 passes,
  max delta f 5 %, adapt at f_stop, connector reference plane, perfect E box and conductors,
  aluminium box, copper PCB, screws on, no chip.
- Reference lid (from `common_dimensions.txt` of that run): `route_width` 0.5 mm,
  `route_clearence` 0.04 mm (40 um).
- New lid (equation defaults, nothing overridden): `route_width` 1.2 mm, `route_clearence` 0.3 mm (300 um).
  The runs take the lid from the default equation file; it is not pinned on the command line.

## Layout check (constraints.check_layout, default equation file, lid 1.2 x 0.3 mm)

Script: scratchpad `layout_check.py`, run 2026-10-18.

| Board | Material | Trace (mm) | Lid-aware gap (um) | Bare | Chip (chip_trace 0.2) |
|---|---|---|---|---|---|
| TMM 10i | Rogers TMM 10i (tm) | 0.20 | 247 | OK | OK |
| RO3003 | Rogers RO3003 (tm) | 0.45 | 134 | OK | OK |
| RO4003 | Rogers RO4003 (tm) | 0.40 | 135 | OK | OK |

All six pass. Pad-to-ground (informational, not checked by check_layout): TMM 107 um,
RO3003 0.45 at 119 um, RO4003 0.40 at 95 um (from the 2026-10-11 notes).

Chip boards use `no_chip` 0 with the default pedestal (0.5 mm). Bare boards pin `no_chip=1`
and `pedestal_depth=0` (a pedestal on a bare board is refused by check_bare_pedestal).

## Pipeline commands (driven only, 2-20 GHz, 73 points = 0.25 GHz step)

Common flags (same as reference except the upper frequency and the pairing):
`--solution-type DrivenModal --no-pair --f-start-ghz 2 --f-stop-ghz 20 --sweep-points 73
--max-delta-s 0.05 --max-delta-f 5 --min-freq-safety-factor 0.1 --max-passes 4 --min-passes 1
--min-converged 1 --port-impedance-ohm 50 --reference-plane connector --fine-windows off
--adapt-at f_stop --mat-box aluminum --mat-vacuum vacuum --mat-conductor-chip niobium --mat-wirebond aluminum`

Bare boards (one run per material, three runs):

```bash
python -m microwave_package.pipeline --solution-type DrivenModal --no-pair --f-start-ghz 2 --f-stop-ghz 20 --sweep-points 73 --max-delta-s 0.05 --max-delta-f 5 --min-freq-safety-factor 0.1 --max-passes 4 --min-passes 1 --min-converged 1 --port-impedance-ohm 50 --reference-plane connector --fine-windows off --adapt-at f_stop --mat-pcb "Rogers TMM 10i (tm)" --sweep no_chip=1 --sweep pedestal_depth=0 --sweep cpw_trace_width=0.2
```

```bash
python -m microwave_package.pipeline --solution-type DrivenModal --no-pair --f-start-ghz 2 --f-stop-ghz 20 --sweep-points 73 --max-delta-s 0.05 --max-delta-f 5 --min-freq-safety-factor 0.1 --max-passes 4 --min-passes 1 --min-converged 1 --port-impedance-ohm 50 --reference-plane connector --fine-windows off --adapt-at f_stop --mat-pcb "Rogers RO3003 (tm)" --sweep no_chip=1 --sweep pedestal_depth=0 --sweep cpw_trace_width=0.45
```

```bash
python -m microwave_package.pipeline --solution-type DrivenModal --no-pair --f-start-ghz 2 --f-stop-ghz 20 --sweep-points 73 --max-delta-s 0.05 --max-delta-f 5 --min-freq-safety-factor 0.1 --max-passes 4 --min-passes 1 --min-converged 1 --port-impedance-ohm 50 --reference-plane connector --fine-windows off --adapt-at f_stop --mat-pcb "Rogers RO4003 (tm)" --sweep no_chip=1 --sweep pedestal_depth=0 --sweep cpw_trace_width=0.40
```

Chip boards (after `git merge origin/main`, and after the chip gap check; three runs):

```bash
python -m microwave_package.pipeline --solution-type DrivenModal --no-pair --f-start-ghz 2 --f-stop-ghz 20 --sweep-points 73 --max-delta-s 0.05 --max-delta-f 5 --min-freq-safety-factor 0.1 --max-passes 4 --min-passes 1 --min-converged 1 --port-impedance-ohm 50 --reference-plane connector --fine-windows off --adapt-at f_stop --mat-pcb "Rogers TMM 10i (tm)" --sweep no_chip=0 --sweep cpw_trace_width=0.2 --sweep chip_trace_width=0.2
```

```bash
python -m microwave_package.pipeline --solution-type DrivenModal --no-pair --f-start-ghz 2 --f-stop-ghz 20 --sweep-points 73 --max-delta-s 0.05 --max-delta-f 5 --min-freq-safety-factor 0.1 --max-passes 4 --min-passes 1 --min-converged 1 --port-impedance-ohm 50 --reference-plane connector --fine-windows off --adapt-at f_stop --mat-pcb "Rogers RO3003 (tm)" --sweep no_chip=0 --sweep cpw_trace_width=0.45 --sweep chip_trace_width=0.2
```

```bash
python -m microwave_package.pipeline --solution-type DrivenModal --no-pair --f-start-ghz 2 --f-stop-ghz 20 --sweep-points 73 --max-delta-s 0.05 --max-delta-f 5 --min-freq-safety-factor 0.1 --max-passes 4 --min-passes 1 --min-converged 1 --port-impedance-ohm 50 --reference-plane connector --fine-windows off --adapt-at f_stop --mat-pcb "Rogers RO4003 (tm)" --sweep no_chip=0 --sweep cpw_trace_width=0.40 --sweep chip_trace_width=0.2
```

Materials sweep: not possible in one run. The trace and the gap differ per material, and `--sweep`
takes numeric parameters only, so the material is one value per run. Three runs per set.

## Deviations to know about

- `--fine-windows auto` needs the paired eigenmode run, which the driven-only instruction excludes.
  So the new runs are coarse-only (0.25 GHz). The reference's driven sweep had fine windows around
  its 20 eigenmodes. The comparison against the reference restricted to 2-20 GHz is therefore not
  identical in sampling; the table will say so.
- Old-lid reference is B1 (run_20261009_191045), made with the 271 um gap of the pre-#64 solve for
  the TMM board and the 0.5 x 40 um lid. Its gap is not the new lid-aware 247 um.

## Order for Phase 2 (after "GO B")

1. Bare: TMM 10i, RO3003, RO4003 (three runs).
2. Merge origin/main, verify chip copper uses the new gap (about 121 um for chip_trace_width 0.2),
   then chip: TMM 10i, RO3003, RO4003.
3. Analyse with microwave_package/hfss/driven/s11_analysis.py (BANDS [2,10], [10,17], [17,20]) and the
   compare modules; clean = share of points with S21 above -3 dB; reference restricted to 2-20 GHz.

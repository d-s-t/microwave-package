# Cryo substrate test (RO3003 / RO4003C), progress notes

Session: elegant-mccarthy-865b92 (branch claude/cryo-substrate-ro3003). Updated 2026-10-10 23:30.
STATUS: STOPPED. No app use, no runs, until the managing session says "granted" (after PR #64 merges
and origin/main is merged here).

## Done
- PR #63 (materials + permittivity test): `Rogers RO3003 (tm)` eps 3.0 and `Rogers RO4003 (tm)` eps 3.55
  (the library's design value; the RO4003C data sheet's 3.38 is the process value). Both exist in
  `C:\Program Files\ANSYS Inc\v252\AnsysEM\syslib\Materials.amat`, so nothing defined in MISSING_FROM_LIBRARY.
  The test also checks every offered name against that file (skipped if AEDT is not installed).
- 50 ohm gap for a 0.4 mm trace on 0.381 mm board (no lid): 5880 111 um, RO3003 133 um, RO4003 153 um.

## Runs started before the "tools token" message reached me (those messages were queued during my turn)
All: 2-26 GHz, 97 pts, 4 passes, dS 0.05, route_width 1.0, relief 200 um, trace 0.4, screws on, perfect E,
connector plane, driven only. Band convention that reproduces the published 5880 numbers (B17 75 %, B19 54 %):
[2,10], [10,17], [17,20), [20,26). Script: scratchpad `clean.py`.

| Run | Board | Run id | Clean 2-10/10-17/17-20/20-26 | Valid? |
|---|---|---|---|---|
| C1 | RO3003 bare | run_20261010_215132 | 100/100/92/17 (S11 mean -12.9/-9.5/-8.3/-2.6) | yes (bare) |
| C3 | RO4003 bare | run_20261010_223533 | 100/100/50/21 (S11 mean -11.9/-8.4/-6.8/-2.8) | yes (bare) |
| C2 | RO3003 chip | run_20261010_220543 | 100/100/92/17 | NO: chip-gap bug |
| C4 | RO4003 chip | run_20261010_224806 | none; worker task driven_20261010_225107 still solving | NO: chip-gap bug, ignore |
| C5 | RO3003 bare, trace 0.30/0.35/0.50 | run_20261010_232441 | stopped while building models, nothing queued | resumable |

Valid runs took ~12-15 min each end to end (not the 30 min of the study): model 3 min, bare solve ~10 min,
chip solve ~26 min.

## Finding for the manager
The 5880 chip runs of the box study (B19 run_20261010_093710, B20 run_20261010_102243) have the SAME
chip-board copper as the invalid C2: `board=chip` regions `-3,-29.5 .. 3,-3` and `-3,29.5 .. 3,3` in copper.txt.
So the chip-board numbers for 5880 in RESULTS_CONCLUSIONS.md (100/100/100/54 and the finer 99 %) were made with the
chip-gap bug too. Bare-board numbers (B17: 100/100/100/75) are not affected. The chip comparison against 5880
has to be redone with the fix.

## Plan once unblocked
1. merge origin/main (PR #64: chip fix + chip_trace_width; lid-aware gaps), re-derive the gaps (they will change).
2. bare + chip for 5880 (re-baseline), RO3003, RO4003 with the candidate lid; trace chosen from the new gaps.
3. 20-mode eigenmode on one (cheap settings: modes 20, dF 5 %, 4 passes), then a finer check on the best
   (driven only, 241 pts, dS 0.02, 8 passes: ~2-4 h; B20's eigenmode half alone took 6 h).
4. Write it into RESULTS_CONCLUSIONS.md with run ids and the CTE note; PR to the managing session.

## Update 2026-10-11 (after PR #64 merged): plan, waiting for "granted"
Branch fast-forwarded to origin/main e7b39b7 (no commits of mine ahead). Everything below is code/planning only.

Lid-aware 50 ohm gaps (cpw.solve_gap_for_z0 with constraints.lid_cover), board 0.381 mm, Cu 35 um:

| lid (route_width x relief) | 5880 | RO3003 | RO4003 |
|---|---|---|---|
| 1.0 mm x 200 um | 0.45 mm -> 129 um OK; 0.40 -> 94 um refused | 0.35 -> 108 um OK; 0.40 -> 155 um OK; 0.45 refused | 0.30 -> 101 um OK; 0.35 -> 143 um OK; 0.40 refused |
| 1.2 x 300 um (new default) | 0.50 -> 106 um OK; 0.55 -> 137 um | 0.40 -> 104 um; 0.45 -> 134; 0.50 -> 185 | 0.35 -> 104 um; 0.40 -> 135; 0.45 -> 189 |

Chosen under the same candidate lid 1.0 x 200 um (check_layout OK for all, bare and chip, chip_trace_width 0.2):
primary trace = the one that gives the same CPW footprint as 5880's (0.708 mm: trace + 2 gaps), so the ground strip
between the slot and the channel wall is the same: 5880 0.45 mm (129 um), RO3003 0.40 mm (155 um, CPW 0.709),
RO4003 0.35 mm (143 um, CPW 0.636; 0.40 is refused). Tolerance point on the two others: RO3003 0.35 (108 um), RO4003 0.30 (101 um).

Runs (one at a time, ~12 min per bare combo, ~26 min per chip; scripts run_one.sh / launch_run.py in the scratchpad,
CHIP_TRACE=0.2 pins the die trace):
1. 5880 bare 0.45          2. RO3003 bare 0.35,0.40     3. RO4003 bare 0.30,0.35
4. 5880 chip 0.45          5. RO3003 chip 0.40          6. RO4003 chip 0.35
7. 20-mode eigenmode (cheap: modes 20, dF 5 %, 4 passes) on the best chip board
8. finer check on the best (driven only, 241 pts, dS 0.02, 8 passes; the study's B20 eigenmode half alone was 6 h)
~3.5 h for 1-6 plus the eigenmode, then 2-4 h for 8.

Old numbers: C1/C3 (RO3003/RO4003 bare at 0.4 / old open-top gaps 133 / 153 um, which are NOT the gaps now solved
under the lid) stay as a record only; the comparison to write up uses the re-run set above.

Unrelated: on main e7b39b7 tests/test_copper_geometry.py::TestBuildingInBlocks::
test_the_real_board_takes_a_few_hundred_calls_not_thousands fails (1704 posts != 1702 vias); not from this branch.

## Update 2026-10-11 later: plan change (drop 5880; TMM old lid -> TMM new lid -> RO3003/RO4003 on the new lid)
Still code/planning only; waiting for "granted". origin/main has moved on (d74bd9d); I will sync before the first run.

Lid 1.2 mm x 300 um (new default), lid-aware gaps, pad-to-ground = gap + trace/2 - 0.24 (SMP signal pad is 0.48 wide):

| Board | trace | gap | CPW | pad-to-ground | layout check |
|---|---|---|---|---|---|
| TMM 10i | 0.20 | 247 um | 0.695 | 107 um | OK |
| RO3003 | 0.40 | 104 | 0.607 | 64 um | OK (but pad clearance low) |
| RO3003 | **0.45** | 134 | 0.718 | 119 um | OK |
| RO3003 | 0.50 | 185 | 0.871 | 195 um | OK |
| RO4003 | 0.35 | 104 | 0.557 | 39 um | OK (but pad clearance low) |
| RO4003 | **0.40** | 135 | 0.671 | 95 um | OK |
| RO4003 | 0.45 | 189 | 0.828 | 174 um | OK |
Old TMM 10i board (0.2 mm, 271 um gap, pre-#64 open-top solve): 131 um. The layout check does not look at pad-to-ground.
Earlier C1/C3 (0.4 mm, 133/153 um gaps): 93 / 113 um.

Old-lid reference (0.5 x 40 um, TMM 10i, 0.2 mm): refused now ("stays under 50 ohm whatever the gap"; needs >= 183 um relief).
No gap override exists (gap is solved in altium_generation.build_params and fed to GenerateFromParams as pcb_cpw_gap).
=> reuse B1 run_20261009_191045 (bare, 80/50/1/0) and B1c run_20261009_204719 (chip, 66/32/8/0): same board/lid/settings
   (97 pts 2-26 GHz, 4 passes, dS 0.05), made with the 271 um gap of the pre-#64 solve.

Runs: 1 TMM bare 0.2; 2 RO3003 bare 0.45 + 0.50; 3 RO4003 bare 0.40 + 0.45; 4 chips: TMM 0.2, RO3003 0.45, RO4003 0.40
(chip_trace_width 0.2); 5 20-mode eigenmode (cheap) on the best chip board; 6 finer check on the best. ~2.3 h for 1-4.

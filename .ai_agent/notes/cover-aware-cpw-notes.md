# Cover-aware CPW gap (session suspicious-banach-5ebdcd) — working notes

Branch `claude/suspicious-banach-5ebdcd`, worktree `.claude/worktrees/suspicious-banach-5ebdcd`.
First commit a60192e has the code + tests; HFSS check (B21) and docs follow.

## Things the parent did not know when it wrote the task

1. **The old thickness correction was wrong, not just missing the lid.** A 2-D finite-element
   solve of the real cross-section (`base_parts/cpw_fd_check.py`, copper as a solid, lid with
   channel walls) says the previous "50 ohm" open-top gaps are:
   - RT/duroid 5880, 0.4 mm trace, gap 111 um: **62 ohm** (open top), 52 ohm under the 1.0 mm / 200 um lid
   - TMM 10i, 0.2 mm trace, gap 271 um: **55 ohm** open top
   The Gupta-style delta = 1.25 t/pi (1 + ln(4 pi w/t)) widens the trace by 83 um at 0.4 mm and
   overcorrects ~2x. Adding a ceiling to it would have pushed the 5880 candidate gap the wrong
   way (162 um, 55 ohm in the field solve). So the thickness model was replaced (parallel-plate
   sidewall term t/gap + fitted fringe, air side only). Fits the field solve to 0.9 % rms.
2. **The default lid (0.5 mm x 40 um) cannot carry a 50 ohm line on the default board at all**
   (TMM 10i 0.2 mm: 28 ohm at any gap; a 0.4 mm trace on 5880: 25 ohm). So the new "too shallow"
   check refuses the shipped default; default.txt now has route_width 1.2, route_clearence 0.3
   (TMM 0.2 mm trace -> gap 247 um, CPW 0.69 mm, walls 0.25 mm clear). The task's step (5)
   "old vs new gap on 5880 with the default lid" is therefore impossible as worded: there is no
   new gap for that lid. I compare on the candidate lid instead (B21 below).
3. New gaps on 5880 are smaller than the old ones: candidate (0.4 mm, 1.0 mm, 200 um) 94 um
   (old 111). That is under `MIN_CPW_GAP` (100 um), which came from the 86 um board that did
   not transmit (cause never found). B21 tests 94 and 71 um gaps in HFSS.

## Model (cpw.py)
Z0 = 60 pi / (sqrt(eps_eff) (r_air + r_sub)),  r_sub = K/K' of tanh-mapped modulus through h,
r_air = K/K' of the modulus mapped through the cover height + t/gap + 0.09 (1 - exp(-t/10um)),
eps_eff = (r_air + eps r_sub)/(r_air + r_sub). Cover height = relief depth above the copper top.
Wall clearance rule: channel >= trace + 2 gap + 2 max(0.1 mm, depth/2).

Field-solve accuracy over 484 geometries: 0.6 % rms in Z for covers >= 0.18 mm (1.7 % max),
2.8 % rms at 0.1 mm, 6 % rms at 40 um. Channel walls over the slots: -4 to -30 % in Z.

## Status (2026-10-10 23:15)
- PR: https://github.com/d-s-t/microwave-package/pull/64 (branch claude/suspicious-banach-5ebdcd, 988 tests OK).
- Field-solve before/after table is in the PR body and in RESULTS_CONCLUSIONS.md ("Box study, the cover-aware gap").
- B21 (HFSS, 5880 bare 0.4 mm, 1.0 mm channel, relief 200 and 300 um, new gaps 94 / 71 um, B17's settings) is queued:
  scratchpad `wait_then_run.sh` waits until no other pipeline/worker activity (another session, elegant-mccarthy-865b92,
  is chaining runs until ~00:00) and then runs `run_b21.sh` with MIN_CPW_GAP relaxed to 0.06 for the experiment only.
  Compare with B17 = run_20261010_082104 (old 111 um gap: S11 mean 2-10 GHz -14.4 dB at 200 um, -12.5 dB at 300 um).
- Until B21 is back, MIN_CPW_GAP stays 100 um, so the candidate (94 um) is refused by the layout check.

## Update (2026-10-10, after the managing session's token protocol)
- Auto-start watcher for B21 killed; no desktop app, server or worker queue used by this session.
- Chip-gap bug (29 mm die gap with a 0.4 mm trace) fixed in PR #64, commit 34a665d: gap search capped at 2 substrate
  thicknesses, chip_trace_width (default 0.2 mm) for the die, layout check for the die's line and ground-bond room,
  tests for the 5880 / 0.4 mm / chip case. B19/B20 (with chip) marked in RESULTS_CONCLUSIONS as for the broken die.
- GenerateFromParams.pas change (ChipTrace, 3 lines) is untested in Altium. Best verification run once a token is granted:
  5880 + chip, board trace 0.4, chip_trace_width 0.2, lid 1.0 mm x 200 um, B20 settings, 1 combination (~30 min), using
  `scratchpad/run_b21.sh` as the template (set --sweep no_chip=0 --sweep pedestal_depth=0.5, one relief value, drop
  MIN_CPW_GAP_MM or keep 0.06 since the 94 um board gap is under the 100 um minimum).

## Update 2 (2026-10-10 late)
- Independent check of the thick-copper model: base_parts/cpw_bem_check.py (boundary element, no grid, numpy only).
  Open top, 35 um: 5880 0.4/111um: BEM 62.6, FE 62.4, new 61.8, OLD 50.0. See RESULTS_CONCLUSIONS "Which one is wrong".
- PR #64 description has a "Review questions" section answering the manager's 3 points (commit 1782994).
- q2d_check.py (this folder; UNTESTED, only compiled) builds 7 cross-sections in AEDT 2D Extractor and prints
  C/L matrices beside the FE/BEM/formula Z0. Needs the tools token and no other AEDT running (Student licence = one AEDT).
  Cases 0-6; run `.venv\Scripts\python.exe q2d_check.py` (or case indices). Z0 = sqrt(L/C) from the exported matrices.
- Still waiting for "granted". Planned token use, in this order: Q2D (~10 min) then the chip run (5880 + chip, board
  trace 0.4, chip_trace_width 0.2, lid 1.0 mm x 200 um, ~30 min; MIN_CPW_GAP relaxed to 0.06 in the launcher only).

## Update 3 (2026-10-11 ~03:00) -- token released
- B22 (candidate 0.4 mm + chip, 94 um): model would not build (AEDT cannot unite pcb_copper_top); bisected to the ground-plane
  regions around the launch (swapping them for the 111 um ones builds). B23 (0.45 mm board trace, 129 um, die 0.2 mm): built,
  solved: S21>-3 dB for 100/100/85/12 % of 2-10/10-17/17-20/20-26 GHz (B19 broken die: 100/100/92/52).
- AEDT 2D Extractor (base_parts/cpw_q2d_check.py) agrees with the FE solve to 0.5 %: open top 5880 111 um = 62.4 ohm, TMM 271 um = 54.6;
  new gaps give 50.15-50.38 ohm.
- Pascal ChipTrace change verified in Altium (die track 0.2, grounds 0.269-3 mm, die pads +-0.05).
- Apps closed, no pipeline/server of mine, worker idle, only sldworks_fs.exe left. PR #64 at 66ffff4.

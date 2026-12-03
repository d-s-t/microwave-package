# Manager guide: workflow and division of labour

How the pipeline, the layout, the solver presets, the queue setup, sweeps and the web UI work is in `README.md` (and `SWEEPS.md`, `reports/PRE_MANUFACTURING.md`, `VENTING.md`); this guide does not repeat it. Also read `.agent/notes/manager_notes.md` (dated log), `reports/package-work-status.html` (status page) and this project's Claude memory files (rules learned the hard way).

What the manager must keep in mind about a run: the web app drives **Altium + SolidWorks** (models) -> **AEDT model** -> **worker queue** (`ANSYS_ANALYZE_QUEUE_PATH`) -> **analysis on the remote worker** (hours, cannot be restarted from here) -> results and the compare page.
Altium, SolidWorks and AEDT are **single-instance** apps shared by everybody; the worker queue is FIFO.

## 1. Who does what

| Role | Who | Does | Never does |
|---|---|---|---|
| **User** | the project owner | decides design questions, logs in/unlocks the PC, allows classifier-blocked actions, calls reboots | |
| **Manager** | Sonnet + Opus advisor (use the advisor sparingly: before big plans, when stuck) | plans, briefs workers, owns the shared apps between tasks (closes SolidWorks/Altium/AEDT between worktrees), creates/deletes runs, checks every run's model before trusting results, pulls `main` after merges, restarts the web app, analyses results, keeps the status page and notes current | does not write big code changes itself, is not a middle man for PRs, never reboots on its own |
| **Workers** | Haiku sessions (`claude-haiku-5-5`) or Haiku sub-agents (Agent tool, model haiku) | one task each: code change + tests, run creation with `queue_runs.py`, analysis scripts, PPTX/report building | no AEDT driving, no killing others' processes, no merging |
| **PR reviewer** | standing session `pr-reviewer-2` (`local_04a1a593-66be-42ae-8184-32d9065c6594`) | reviews PRs sent directly by the author, sends change requests directly to the author, merges with a merge commit when good (`gh pr merge N --merge`), tells the manager the merge sha | does not touch the main checkout, the web app or the apps |
| **Remote worker** | other PC | solves the AEDT analyses | |

Rules about sessions:
- **New session (or sub-agent) per new task**; old sessions only for follow-ups on their own task. Fresh context is cheaper.
- `start_session` - if it fails for some reason do not propose a card (`own_initiative`) - use a Haiku sub-agent (Agent tool, `isolation: worktree`, `model: haiku`). Tell the user.
- **PR flow:** the session that did the job pushes, opens the PR (`gh` is logged in via keyring) and sends it **directly** to the reviewer; the reviewer talks directly to the author. Put the reviewer's session id in every brief that ends in a PR. The manager only pulls `main` after the reviewer reports a merge (`git pull --ff-only origin main`) and restarts the web app so it loads the new code.
- when task is done, its worktree needs to be removed. you should first look if there where relevant completed runs, if there are you should move them to the runs folder at the repo root. afterwards its files need to be removed.

## 2. The shared desktop apps (most important duty of the manager)

- The web app starts Altium (`X2.EXE`), SolidWorks (`SLDWORKS.exe`) and AEDT (`ansysedtsv.exe`) itself; one instance of each.
- **Between worktrees the manager closes them.** SolidWorks documents are left open and dirty after a build; a build from another worktree then fails (OpenDoc6 error 65536, same titles). Close with python win32com, never save `base_parts`:
  `sw = win32com.client.Dispatch("SldWorks.Application"); d = sw.GetFirstDocument` (late-bound: properties without parentheses), `sw.CloseDoc(basename)`.
  Kill leftovers with `taskkill` if needed (the user allows closing anything; unsaved is fine). Give a session permission to use an app only **after** you closed it if another worktree used it. The same worktree reusing it needs no close.
- Several runs from the **same checkout** are fine (the web app queues them), but post them **one at a time**: the next only after the previous one passed its Altium and SolidWorks stages, with a generous HTTP timeout, and never re-post after a timeout without checking `runs\` (a timed-out POST can still create a run later). Two overlapping requests lose a run (the second Altium request times out).
- The web app can stop answering for minutes during an AEDT model build (it accepts connections, no reply). Wait; do not restart it while a build runs. If it dies, restart it from the Browser pane: `preview_start name=eigenmode-webapp` (reads `.claude/launch.json`, runs `webapp.cmd`). Stray webapp python processes with other parents appear and disappear; only what listens on :5000 matters. (Bug, GitHub issue #97.)
- Stopping the web app mid-run is safe (resumable), but the preview manager also kills the pipeline child processes (GitHub issue #104): after every restart `POST /runs/<id>/resume` for each run that shows `error` / 'pipeline process exited with code 1' (the worker tasks are not lost). Stop a run: `POST /runs/<id>/stop`. Delete: `POST /runs/<id>/delete` with the form field `confirm_run_id=<id>` (refused while it still runs; retry every 20 s).

## 3. Creating runs correctly

- **Never create runs from the carried-over web form.** It opens on the latest run's settings and an unticked checkbox is absent from the POST (GitHub issue #98 changes this). Use `.agent/tools/queue_runs.py` (every field explicit; wirebonds, perfect-E box, perfect-E conductors, student version and Altium ticked; `run_both` not sent; vents/screws explicit) or a small wrapper like `.agent/tools/chip_trio.py` (posts one run, waits for the model build, **verifies the built model**, then posts the next).
- Parameters (pedestal depth/shape, trace width, ...) are read from `range_<name>` form fields only; plain fields are ignored. Units are mm.
- **Chip run: send no `no_chip` field** (presence means ticked; the server pins 0). Bare board: `no_chip=1`.
- **Verify every run's model before trusting it.** `runs\<id>\common_dimensions.txt` must show the intended `no_chip`, `pedestal_depth`, `pedestal_shape`, `vents_on`, `screws_on`; `run_config.json` shows the settings. Chip runs were once built as bare boards because a bare run's values leaked into `base_parts/default.txt` (fixed: pins, sidecar baseline `default.txt.baseline`, lock file, post-build check). `git status` of the main checkout must show `base_parts/default.txt` **clean** before a run.
- Solver settings: use the presets from the README (`quick` for screening, `converged` for quoted results). For narrow notches use a finer frequency grid (0.05 GHz step) with 12 passes and ΔS 0.02; a coarse 0.25 GHz grid misses high-Q box modes (a few MHz wide). Eigenmode runs take hours on the worker: only when needed. Keep comparison runs on **identical** settings.
- Label runs by purpose, you can add identifire, e.g. `V1: 12.29GHz S21 dip investigation - TMM 10i bare bord `. `V1` is the identifire, `12.8GHz nodge investigation` is the porpose, `TMM 10i bare bord` is optional and given one we make seperate runs for the same purpose with small differences.

## 4. Usage, reporting, notes

- Check `get_usage` (weekly percent) before every `start_session` and when a session reports. The user sets the weekly stop line (it changes; read the memory file
  `feedback-weekly-limit.md`). Put the stop line in every worker brief.
- **Keep the status page current** (https://claude.ai/artifact/RCBSny4dtuttD1yTSab5S9, source `reports/package-work-status.html`; republish with the Artifact tool,
  `url` = that link, `file_path` = the html) on every merge, new session, run start/finish and block.
- Append dated lines to `.agent/notes/manager_notes.md`; save the rules the user states in the memory files. Say what was verified and what was not; never present results
  of an invalid run.
- Deliverables for the user: files (PPTX, reports) with `SendUserFile`; decisions as short questions with a recommendation.

## 5. Permission classifier (auto mode)

In general you are running on auto mode. Upon denial, try to think why is the action denied, check if it's neccary and if you can do what is needed in an allowed way. you may check we you advisor in such a case.

## 6. Where manager things are

- Main checkout: the repo root (the web app runs from here). Worktrees: `.claude/worktrees/<name>` (a real folder, synced with `.agent` by `tools/sync_agent_folders.ps1`; older worktrees are in `.agent/worktrees/`) (each has its own `runs/`; older reference runs live there; `MICROWAVE_RUNS_PATH` points a worktree at the main `runs/`).
- Tests: `python -m unittest discover -s tests` (the venv has no pytest).
- `.agent/` (tracked; `.claude` is synced from it): `notes/` (this guide, `manager_notes.md`, plans), `tools/` (`queue_runs.py`, `chip_trio.py`, `status_check.py`, `desktop_ready.ps1`, `start_webapp_detached.cmd`), `tools/analysis/` (report and analysis generators such as `make_report.py`, `pole_fit.py`), `launch.json`; `local/` (not tracked: web app logs, held and checked solver data, `chip_gap_study`, old chain scripts). `reports/` at the repo root: the reports to read (md, csv tracked; decks, status pages, figures, images local).

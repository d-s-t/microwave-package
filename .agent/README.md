# .agent

Everything AI agents need beside the code. The `.claude` folder in the repository root is a real folder (the Claude app
needs one for its worktrees and settings; never committed). `tools/sync_agent_folders.ps1` keeps `launch.json`,
`README.md`, `notes/` and `tools/` the same in both, newest file wins, nothing deleted. Run it after editing either side: `powershell -ExecutionPolicy Bypass -File .agent	oolssync_agent_folders.ps1`.

| Path | What it is | In git |
|---|---|---|
| `launch.json` | The web app's preview server. | yes |
| `notes/` | `MANAGER_GUIDE.md` (read first), `manager_notes.md` (dated log), plans and run notes. | yes |
| `tools/` | Reusable scripts: `start_webapp_detached.cmd`, `status_check.py`, `queue_runs.py`, `requeue_run.py`, `wait_*.py`, `chip_gap_*.py`, `tdr_overlay*.py`. | yes |
| `tools/analysis/` | Generators and analysis scripts behind the reports (`make_report.py`, `pole_fit.py`, the decks). | yes |
| `worktrees/` | One git worktree per branch (`git worktree add .claude/worktrees/NAME -b claude/NAME main`). Remove each when its PR is merged. | no |
| `local/` | Web app logs (`logs/`), held and checked solver data, old one-off scripts. | no |

The reports for the reader are in `reports/` at the repository root, not here.

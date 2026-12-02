# Keeps .agent (tracked) and .claude (the app's own folder, git-ignored) in step.
# Both ways, newest file wins, nothing is deleted: launch.json, README.md, notes/, tools/.
# Not synced: worktrees/, local/, settings, checkpoints (they belong to one side).
# Run by hand:  powershell -File .agent\tools\sync_agent_folders.ps1
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$a = Join-Path $root '.agent'; $c = Join-Path $root '.claude'
if (-not (Test-Path $c)) { New-Item -ItemType Directory $c | Out-Null }
$xd = @('worktrees', 'local', '__pycache__')
foreach ($pair in @(@($a, $c), @($c, $a))) {
  $src, $dst = $pair
  foreach ($f in 'launch.json', 'README.md') {
    $s = Join-Path $src $f; $d = Join-Path $dst $f
    if ((Test-Path $s) -and (-not (Test-Path $d) -or (Get-Item $s).LastWriteTime -gt (Get-Item $d).LastWriteTime)) {
      Copy-Item $s $d -Force; "copied $f  $src -> $dst"
    }
  }
  foreach ($dir in 'notes', 'tools') {
    if (Test-Path (Join-Path $src $dir)) {
      robocopy (Join-Path $src $dir) (Join-Path $dst $dir) /E /XO /XD $xd /XF *.out /NJH /NJS /NP /NDL /NS /NC | Out-Null
      if ($LASTEXITCODE -ge 8) { Write-Error "robocopy failed ($LASTEXITCODE) $src\$dir"; exit 1 }
    }
  }
}
exit 0

# Exit 0 when david has an ACTIVE, UNLOCKED desktop session (explorer.exe running, no LogonUI.exe in that session).
# Prints one line saying what it saw. Used by a background watcher; costs nothing while it waits.
$q = (qwinsta 2>$null) -join "`n"
$active = $null
foreach ($line in ($q -split "`n")) {
    if ($line -match '\s(\d+)\s+Active') {
        $id = [int]$Matches[1]
        if ($id -gt 0 -and $line -match 'david') { $active = $id }
    }
}
if ($null -eq $active) {
    # console session may carry the user name in a different column; look for any Active non-service session
    foreach ($line in ($q -split "`n")) {
        if ($line -match 'console\s+(\S+)?\s*(\d+)\s+Active') { $active = [int]$Matches[2] }
    }
}
if ($null -eq $active) { "no active session"; exit 1 }
$procs = Get-CimInstance Win32_Process | Where-Object { $_.SessionId -eq $active }
$explorer = $procs | Where-Object { $_.Name -eq 'explorer.exe' }
$locked = $procs | Where-Object { $_.Name -eq 'LogonUI.exe' }
if ($explorer -and -not $locked) { "session $active active and unlocked"; exit 0 }
"session $active active but explorer=$([bool]$explorer) locked=$([bool]$locked)"; exit 1

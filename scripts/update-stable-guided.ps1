<#
.SYNOPSIS
    Perform a preflighted, backup-first Stable update and verified Start.
.DESCRIPTION
    Run from canonical Main. DryRun performs local reads only. An explicit
    TargetVersion authorizes one update; the script does not pull Main or prompt
    between stages. Only Stable's proven start-local process tree may be stopped.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$TargetVersion,
    [string]$StableCheckout,
    [switch]$DryRun
)
Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"

function Invoke-HermesGuidedGit {
    param([string]$Main, [string[]]$Arguments)
    # Windows PowerShell 5.1 turns redirected native stderr (for example the
    # "From https://..." progress of git pull) into a terminating error under
    # Stop. Only the exit code decides success; stderr is discarded unread.
    $previous = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $output = & git --no-optional-locks -C $Main @Arguments 2>$null | Out-String
        $code = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previous }
    if ($code -ne 0) { throw "Main Git operation failed; no automatic recovery is attempted." }
    return $output.Trim()
}

function Assert-HermesGuidedMain {
    param([string]$Main)
    if ((Split-Path $Main -Leaf) -ine "main" -or
        [IO.Path]::GetFullPath((Get-Location).Path).TrimEnd('\', '/') -ine $Main) {
        throw "Run this script from the trusted canonical Main checkout."
    }
    $top = Invoke-HermesGuidedGit $Main @("rev-parse", "--show-toplevel")
    if ([IO.Path]::GetFullPath($top).TrimEnd('\', '/') -ine $Main -or
        (Invoke-HermesGuidedGit $Main @("branch", "--show-current")) -cne "main") {
        throw "Canonical Main root and main branch are required."
    }
    $origin = Invoke-HermesGuidedGit $Main @("remote", "get-url", "--all", "origin")
    if ($origin -cnotmatch '^(https://github\.com/LTstripes/hermes-finance(?:\.git)?|git@github\.com:LTstripes/hermes-finance(?:\.git)?)$') {
        throw "Main must use the canonical Hermes origin."
    }
    if (Invoke-HermesGuidedGit $Main @("status", "--porcelain=v1", "--untracked-files=all")) {
        throw "Main is dirty; commit or remove development changes separately."
    }
    # Refuse local-only commits, even if pull --ff-only would leave them intact.
    $head = Invoke-HermesGuidedGit $Main @("rev-parse", "--verify", "HEAD")
    $base = Invoke-HermesGuidedGit $Main @("merge-base", "HEAD", "refs/remotes/origin/main")
    if ($head -cne $base) { throw "Main has local or divergent commits; guided update is blocked." }
}

function Get-HermesGuidedDatabase {
    param([string]$Stable)
    $file = Join-Path $Stable ".env"
    $selectors = New-Object 'System.Collections.Generic.List[string]'
    try {
        # Never load dotenv into the process environment or evaluate its values.
        foreach ($line in [IO.File]::ReadLines($file)) {
            if ($line -match '^\s*(?:export\s+)?HERMES_FINANCE_DATABASE_PATH\s*=\s*(.*)$') {
                $selectors.Add($Matches[1])
            }
        }
    }
    catch { throw "Cannot read Stable database selector." }
    if ($selectors.Count -ne 1) { throw "Stable requires exactly one database selector." }
    $value = $selectors[0].Trim()
    if ($value -match "^'([^']*)'\s*(?:#.*)?$") { $value = $Matches[1] }
    elseif ($value -match '^"([^"\r\n]*)"\s*(?:#.*)?$') {
        $value = $Matches[1]
        if ($value.Contains('\')) { throw 'Use forward slashes in a double-quoted database selector to avoid dotenv escape ambiguity.' }
    }
    else { $value = ($value -replace '\s+#.*$', '').Trim() }
    # A deliberately narrow literal format avoids dotenv interpolation/escaping
    # ambiguity. Refuse without echoing malformed input or other dotenv content.
    if ($value -notmatch '^[A-Za-z]:[\\/]' -or $value -match '[\x00-\x1f\x7f$`"''%]' -or $value.Substring(3).Contains(':')) {
        throw "Stable database selector must be a literal absolute local file path."
    }
    try {
        $path = [IO.Path]::GetFullPath($value)
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "missing" }
        return $path
    }
    catch { throw "Stable database selector must resolve to an existing file." }
}

function Get-HermesGuidedListeners {
    return [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
}

function Get-HermesGuidedStableProcess {
    param([string]$Stable)
    $stableStart = [IO.Path]::GetFullPath((Join-Path $Stable 'scripts\start-local.ps1'))
    try {
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction Stop)
    } catch { throw "Cannot inspect runtime port 8000; update is blocked (runtime_owner_unknown)." }
    if (-not $listeners.Count) { return $null }
    $ids = @($listeners | ForEach-Object { [int]$_.OwningProcess } | Sort-Object -Unique)
    if ($ids.Count -ne 1) { throw "Port 8000 has multiple owners; update is blocked (runtime_owner_unknown)." }
    try { $processes = @(Get-CimInstance Win32_Process -ErrorAction Stop) }
    catch { throw "Cannot verify port 8000 process ownership; update is blocked (runtime_owner_unknown)." }
    $byId = @{}
    foreach ($process in $processes) { $byId[[int]$process.ProcessId] = $process }
    $listener = $byId[$ids[0]]
    if ($null -eq $listener) { throw "Port 8000 owner disappeared during preflight (runtime_owner_unknown)." }
    $cursor = $listener
    $seen = @{}
    while ($null -ne $cursor -and -not $seen.ContainsKey([int]$cursor.ProcessId)) {
        $seen[[int]$cursor.ProcessId] = $true
        if ([string]$cursor.Name -match '^(?i:uv)(\.exe)?$' -and
            [string]$cursor.CommandLine -match '(?i)(^|\s)run(\s|$)' -and
            [string]$cursor.CommandLine -match '(?i)hermes-finance-api') {
            $parent = $byId[[int]$cursor.ParentProcessId]
            while ($null -ne $parent -and -not $seen.ContainsKey([int]$parent.ProcessId)) {
                $seen[[int]$parent.ProcessId] = $true
                if ([string]$parent.Name -match '^(?i:powershell|pwsh)(\.exe)?$' -and
                    [string]$parent.CommandLine -match '(?i)(?:-file\s+|&\s*["'']?)' -and
                    [string]$parent.CommandLine.IndexOf($stableStart, [StringComparison]::OrdinalIgnoreCase) -ge 0) {
                    return $parent
                }
                $parent = $byId[[int]$parent.ParentProcessId]
            }
            break
        }
        $cursor = $byId[[int]$cursor.ParentProcessId]
    }
    throw "Port 8000 is owned by an unknown process; update is blocked (runtime_owner_unknown)."
}

function Stop-HermesGuidedStable {
    param($Plan)
    $owner = Get-HermesGuidedStableProcess $Plan.Stable
    if ($null -eq $owner) { Write-Host "Stable is already stopped."; return }
    $currentTag = Invoke-HermesGuidedGit $Plan.Stable @('describe','--tags','--exact-match','HEAD')
    $currentHealth = $null
    try { $currentHealth = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 3 } catch { }
    if ($currentTag -notmatch '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$' -or
        $null -eq $currentHealth -or [string]$currentHealth.version -cne $currentTag.Substring(1)) {
        throw "Stable process identity/version could not be verified; update is blocked (runtime_owner_unknown)."
    }
    try {
        Close-HermesGuidedStableWindow -ProcessId ([int]$owner.ProcessId) -TimeoutSeconds 30
        $deadline = [DateTime]::UtcNow.AddSeconds(30)
        do {
            Start-Sleep -Milliseconds 250
            $stillOwned = Get-HermesGuidedStableProcess $Plan.Stable
            if ($null -eq $stillOwned) { break }
        } while ([DateTime]::UtcNow -lt $deadline)
        if ($null -ne $stillOwned) { throw 'stop timed out' }
    } catch { throw "The verified Stable runtime did not stop cleanly; update is blocked (runtime_stop_failed)." }
    Write-Host "Verified Stable runtime stopped."
}

function Close-HermesGuidedStableWindow {
    param([int]$ProcessId, [int]$TimeoutSeconds)
    $process = Get-Process -Id $ProcessId -ErrorAction Stop
    if (-not $process.CloseMainWindow()) {
        throw "Stable launcher did not accept a graceful close request."
    }
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        throw "Stable launcher did not exit within the bounded stop window."
    }
}

function Get-HermesGuidedPlan {
    param([string]$Main, [string]$Stable, [string]$Version)
    if ($Version -cnotmatch '^v?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$') { throw "TargetVersion must be X.Y.Z or vX.Y.Z." }
    $versionNumber = $Version -replace '^v', ''
    if ([string]::IsNullOrWhiteSpace($Stable)) { $Stable = Join-Path (Split-Path $Main -Parent) "stable" }
    $Stable = [IO.Path]::GetFullPath($Stable)
    if ($Stable.TrimEnd('\', '/') -ieq $Main) { throw "Stable and Main must be separate checkouts." }
    $database = Get-HermesGuidedDatabase $Stable
    $currentTag = Invoke-HermesGuidedGit $Stable @('describe','--tags','--exact-match','HEAD')
    if ($currentTag -notmatch '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$') {
        throw "Stable is not pinned to an exact immutable release tag."
    }
    $alreadyCurrent = $currentTag.Substring(1) -ceq $versionNumber
    $backup = Join-Path (Split-Path $Main -Parent) "Backups\stable-$versionNumber-update"
    if ((Test-Path -LiteralPath $backup) -and -not $alreadyCurrent) { throw "Proposed backup directory already exists; refusing reuse." }
    return [pscustomobject]@{ Main=$Main; Stable=$Stable; Version=$versionNumber; Database=$database; Backup=$backup; AlreadyCurrent=$alreadyCurrent }
}

function Format-HermesGuidedCommand {
    param($Plan)
    $values = @((Join-Path $Plan.Main 'scripts\update-stable.ps1'), $Plan.Stable, $Plan.Version, $Plan.Database, $Plan.Backup, $Plan.Main) |
        ForEach-Object { "'" + $_.Replace("'", "''") + "'" }
    return "& $($values[0]) -StableCheckout $($values[1]) -TargetVersion $($values[2]) -DatabasePath $($values[3]) -BackupDirectory $($values[4]) -ControlCheckout $($values[5])"
}

function Invoke-HermesGuidedUpdate {
    param($Plan)
    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Plan.Main 'scripts\update-stable.ps1') `
        -StableCheckout $Plan.Stable -TargetVersion $Plan.Version -DatabasePath $Plan.Database `
        -BackupDirectory $Plan.Backup -ControlCheckout $Plan.Main
    if ($LASTEXITCODE -ne 0) { throw "OPS02 failed; Start was not offered. Inspect the existing operation receipt before retrying." }
}

function Start-HermesGuidedPowerShell {
    param([string]$ScriptPath, [string]$WorkingDirectory, [string]$WindowStyle)
    if ($ScriptPath.Contains('"')) { throw "Invalid Stable script path." }
    return Start-Process -FilePath powershell.exe -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $ScriptPath + '"')) `
        -WorkingDirectory $WorkingDirectory -WindowStyle $WindowStyle -PassThru
}

function Assert-HermesGuidedStartEnvironment {
    param($Plan)
    if ($null -eq (Get-Command Invoke-RestMethod -ErrorAction SilentlyContinue)) {
        throw "Stable Start preflight failed: Invoke-RestMethod is unavailable for health readback in the guided updater."
    }
    $probe = Join-Path $Plan.Main 'scripts\check-stable-start-environment.ps1'
    $process = Start-HermesGuidedPowerShell $probe $Plan.Stable Hidden
    try {
        $process.WaitForExit()
        switch ($process.ExitCode) {
            0  { return }
            12 { throw "Stable Start preflight failed: Get-FileHash (SHA256) is unavailable in the child Windows PowerShell validator. Check its module path before stopping Stable." }
            13 { throw "Stable Start preflight failed: the child Windows PowerShell could not resolve git, uv, ConvertFrom-Json or npm.cmd for preparation and validation. Check its environment before stopping Stable." }
            default { throw "Stable Start preflight failed: check Windows PowerShell, uv and Invoke-WebRequest for Start readiness before stopping Stable." }
        }
    }
    finally { $process.Dispose() }
}

function Start-HermesGuidedStable {
    param($Plan)
    $owner = Get-HermesGuidedStableProcess $Plan.Stable
    if ($null -ne $owner) { throw "Port 8000 remains occupied after update; Start is blocked (runtime_busy)." }
    $start = Join-Path $Plan.Stable 'scripts\start-local.ps1'
    $process = Start-HermesGuidedPowerShell $start $Plan.Stable Normal
    $deadline = [DateTime]::UtcNow.AddSeconds(90)
    while ([DateTime]::UtcNow -lt $deadline) {
        if ($process.HasExited) { throw "Stable Start exited before health readback." }
        $health = $null
        try { $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 2 }
        catch { }
        if ($null -ne $health) {
            if ([string]$health.version -cne $Plan.Version) { throw "Stable health version differs from the requested release." }
            Write-Host "Stable /api/health version: $($Plan.Version)"
            return
        }
        Start-Sleep -Milliseconds 500
    }
    throw "Stable health readback timed out; inspect runtime state before retrying."
}

function Assert-HermesGuidedAlreadyCurrent {
    param($Plan)
    $owner = Get-HermesGuidedStableProcess $Plan.Stable
    if ($null -eq $owner) {
        throw "Stable is already at the requested tag but stopped; inspect the prior operation receipt before any Start (already_current_stopped)."
    }
    $health = $null
    try { $health = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 3 } catch { }
    if ($null -eq $health -or [string]$health.version -cne $Plan.Version) {
        throw "Stable is already at the requested tag but health/version does not verify; inspect the prior operation receipt (already_current_unverified)."
    }
    Write-Host "Stable already runs the requested immutable version; no backup, update or Start repeated."
}

function Invoke-HermesGuidedOperation {
    param([string]$Main, [string]$Stable, [string]$Version, [switch]$DryRun)
    Assert-HermesGuidedMain $Main
    $plan = Get-HermesGuidedPlan $Main $Stable $Version
    Assert-HermesGuidedStartEnvironment $plan
    if ($plan.AlreadyCurrent) {
        Assert-HermesGuidedAlreadyCurrent $plan
        return
    }
    # No implicit Main synchronization: candidate SHA and CI remain the explicit
    # release inputs verified by OPS02.
    Write-Host (Format-HermesGuidedCommand $plan)
    if ($DryRun) { return }
    Assert-HermesGuidedMain $Main
    $freshPlan = Get-HermesGuidedPlan $Main $Stable $Version
    if ($freshPlan.Database -cne $plan.Database) { throw "Database selector changed after confirmation; update blocked." }
    $null = Get-HermesGuidedStableProcess $plan.Stable
    Stop-HermesGuidedStable $plan
    Invoke-HermesGuidedUpdate $plan
    Start-HermesGuidedStable $plan
}

try {
    $main = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\', '/')
    Invoke-HermesGuidedOperation -Main $main -Stable $StableCheckout -Version $TargetVersion -DryRun:$DryRun
}
catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}


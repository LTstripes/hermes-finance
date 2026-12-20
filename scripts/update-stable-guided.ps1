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
    [string]$RecoveryReceiptPath,
    [string]$RecoveryTargetProfilePath,
    [string]$RecoveryArtifactSha256,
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
    try { $activeListeners = @(Get-HermesGuidedListeners | Where-Object { $_.Port -eq 8000 }) }
    catch { throw "Cannot inspect runtime port 8000; update is blocked (runtime_inspection_unavailable)." }
    if (-not $activeListeners.Count) { return $null }
    try {
        $listeners = @(Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction Stop)
    } catch { throw "Cannot verify the owner of occupied runtime port 8000; update is blocked (runtime_owner_unknown)." }
    if (-not $listeners.Count) {
        try { $activeListeners = @(Get-HermesGuidedListeners | Where-Object { $_.Port -eq 8000 }) }
        catch { throw "Cannot inspect runtime port 8000; update is blocked (runtime_inspection_unavailable)." }
        if (-not $activeListeners.Count) { return $null }
        throw "Port 8000 is occupied but its owner could not be verified; update is blocked (runtime_owner_unknown)."
    }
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
        if ([string]$cursor.Name -match '^uv(\.exe)?$' -and
            [string]$cursor.CommandLine -match '^(?:"[^"]+"|\S+)\s+run\s+--locked\s+--offline\s+--no-sync\s+hermes-finance-api\s*$') {
            $parent = $byId[[int]$cursor.ParentProcessId]
            # Only the dedicated -File invocation. A path inside another script's
            # arguments, a shared interactive shell or a recycled PID is not proof.
            $path = [regex]::Escape($stableStart)
            $file = if ($stableStart -match '\s') { '"' + $path + '"' } else { '(?:"' + $path + '"|' + $path + ')' }
            $command = '^(?:"[^"]+"|\S+)\s+(?:(?:-NoProfile|-ExecutionPolicy\s+Bypass)\s+)*(?:-WindowStyle\s+Hidden\s+)?-File\s+' + $file + '\s*$'
            if ($null -ne $parent -and [string]$parent.Name -match '^(powershell|pwsh)(\.exe)?$' -and
                [string]$parent.CommandLine -match $command -and
                $parent.CreationDate -is [datetime] -and $cursor.CreationDate -is [datetime] -and
                $listener.CreationDate -is [datetime] -and $parent.CreationDate -le $cursor.CreationDate -and
                $cursor.CreationDate -le $listener.CreationDate) {
                return [pscustomobject]@{
                    ProcessId = [int]$parent.ProcessId
                    CreationDate = $parent.CreationDate
                    ListenerId = [int]$listener.ProcessId
                    ListenerCreated = $listener.CreationDate
                }
            }
            break
        }
        $ancestor = $byId[[int]$cursor.ParentProcessId]
        if ($null -eq $ancestor -or $ancestor.CreationDate -isnot [datetime] -or
            $cursor.CreationDate -isnot [datetime] -or $ancestor.CreationDate -gt $cursor.CreationDate) { break }
        $cursor = $ancestor
    }
    throw "Port 8000 is owned by an unknown process; update is blocked (runtime_owner_unknown)."
}

function Invoke-HermesGuidedStopRequest {
    param($Owner, [switch]$InspectOnly)
    $event = $null
    $process = $null
    try {
        try {
            $process = Get-Process -Id $Owner.ProcessId -ErrorAction Stop
            # Pin the process handle. CIM timestamps have microsecond precision.
            $null = $process.Handle
            $ticks = $process.StartTime.ToFileTimeUtc()
            if ([math]::Abs($ticks - $Owner.CreationDate.ToFileTimeUtc()) -ge 10 -or $process.HasExited) {
                throw 'launcher changed'
            }
            $name = "Local\HermesFinance.Stop.$($Owner.ProcessId).$ticks.$($Owner.ListenerId)"
            try { $event = [Threading.EventWaitHandle]::OpenExisting($name) }
            catch [Threading.WaitHandleCannotBeOpenedException] { } # legacy Start
        }
        catch { throw 'Stable stop capability cannot be verified; update is blocked (runtime_stop_unknown).' }
        if ($null -eq $event -and $process.MainWindowHandle -eq [IntPtr]::Zero) {
            throw 'This Stable has no stop event or closable window. Stop Finance in its dedicated console only (Ctrl+C), verify exit, then rerun. Never signal a shared console (runtime_stop_no_window).'
        }
        if ($InspectOnly) { return }
        if ($null -ne $event) {
            if (-not $event.Set()) { throw 'stop event refused' }
        }
        elseif (-not $process.CloseMainWindow()) { throw 'window close refused' }
        if (-not $process.WaitForExit(30000) -or ($null -ne $event -and $process.ExitCode -ne 0)) {
            throw 'launcher did not exit cleanly'
        }
    }
    finally {
        if ($null -ne $event) { $event.Dispose() }
        if ($null -ne $process) { $process.Dispose() }
    }
}

function Stop-HermesGuidedStable {
    param($Plan, $ExpectedOwner)
    $owner = Get-HermesGuidedStableProcess $Plan.Stable
    if ($null -eq $owner -and $null -eq $ExpectedOwner) { Write-Host "Stable is already stopped."; return }
    if ($null -eq $owner -or $null -eq $ExpectedOwner -or $owner.ProcessId -ne $ExpectedOwner.ProcessId -or
        $owner.CreationDate -ne $ExpectedOwner.CreationDate -or $owner.ListenerId -ne $ExpectedOwner.ListenerId -or
        $owner.ListenerCreated -ne $ExpectedOwner.ListenerCreated) {
        throw 'Stable ownership changed during preflight; update is blocked (runtime_owner_unknown).'
    }
    $currentTag = Invoke-HermesGuidedGit $Plan.Stable @('describe','--tags','--exact-match','HEAD')
    $currentHealth = $null
    try { $currentHealth = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/health' -TimeoutSec 3 } catch { }
    if ($currentTag -notmatch '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$' -or
        $null -eq $currentHealth -or [string]$currentHealth.version -cne $currentTag.Substring(1)) {
        throw "Stable process identity/version could not be verified; update is blocked (runtime_owner_unknown)."
    }
    try {
        Invoke-HermesGuidedStopRequest $owner
        if ($null -ne (Get-HermesGuidedStableProcess $Plan.Stable)) { throw 'port still occupied' }
    } catch { throw "The verified Stable runtime did not stop cleanly; inspect it before continuing (runtime_stop_failed)." }
    Write-Host "Verified Stable runtime stopped."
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
    param($Plan, [string]$ReceiptPath, [string]$TargetProfilePath, [string]$ArtifactSha256)
    $values = @((Join-Path $Plan.Main 'scripts\update-stable-guided.ps1'), $Plan.Stable, $Plan.Version, $ReceiptPath, $TargetProfilePath, $ArtifactSha256) |
        ForEach-Object { "'" + $_.Replace("'", "''") + "'" }
    return "& $($values[0]) -StableCheckout $($values[1]) -TargetVersion $($values[2]) -RecoveryReceiptPath $($values[3]) -RecoveryTargetProfilePath $($values[4]) -RecoveryArtifactSha256 $($values[5])"
}

function Read-HermesGuidedReceipt {
    param([string]$Path)
    $json = Get-Content -LiteralPath $Path -Raw -ErrorAction Stop
    # ConvertFrom-Json can unwrap a one-element array. Only a root object can be a receipt.
    if ($json -notmatch '^\s*\{') { return $null }
    $record = ConvertFrom-Json -InputObject $json -ErrorAction Stop
    # These three fields identify a potential duplicate even before checking the full proof.
    foreach ($name in @('status', 'selected_recovery_sha', 'artifact_sha256')) {
        $property = $record.PSObject.Properties[$name]
        if ($null -eq $property -or $property.Value -isnot [string]) { return $null }
    }
    return $record
}

function Assert-HermesGuidedRecoveryReceipt {
    param(
        [Parameter(Mandatory = $true)]$Preflight,
        [Parameter(Mandatory = $true)][string]$ReceiptPath,
        [Parameter(Mandatory = $true)][string]$TargetProfilePath,
        [Parameter(Mandatory = $true)][string]$ArtifactSha256
    )

    if ($ArtifactSha256 -notmatch '^[0-9a-fA-F]{64}$') {
        throw 'O4 recovery receipt gate failed: expected artifact SHA256 is invalid.'
    }
    if ([string]::IsNullOrWhiteSpace($ReceiptPath) -or -not [IO.Path]::IsPathRooted($ReceiptPath)) {
        throw 'O4 recovery receipt gate failed: an explicit Owner-local receipt is required.'
    }
    $receiptFullPath = [IO.Path]::GetFullPath($ReceiptPath)
    if ($receiptFullPath.StartsWith('\\')) {
        throw 'O4 recovery receipt gate failed: receipt must be on a local filesystem.'
    }
    $current = $receiptFullPath
    while (-not [string]::IsNullOrWhiteSpace($current)) {
        if (Test-Path -LiteralPath $current) {
            $component = Get-Item -LiteralPath $current -Force -ErrorAction Stop
            if (($component.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'O4 recovery receipt gate failed: linked receipt path is refused.'
            }
        }
        $parent = [IO.Directory]::GetParent($current)
        if ($null -eq $parent) { break }
        $current = $parent.FullName
    }
    if (-not (Test-Path -LiteralPath $receiptFullPath -PathType Leaf)) {
        throw 'O4 recovery receipt gate failed: receipt is missing.'
    }
    $receiptFile = Get-Item -LiteralPath $receiptFullPath -Force -ErrorAction Stop
    if ($receiptFile.Length -le 0 -or $receiptFile.Length -gt 262144) {
        throw 'O4 recovery receipt gate failed: receipt size is invalid.'
    }
    $beforeHash = (Get-FileHash -LiteralPath $receiptFullPath -Algorithm SHA256 -ErrorAction Stop).Hash
    try { $receipt = Read-HermesGuidedReceipt $receiptFullPath }
    catch { throw 'O4 recovery receipt gate failed: receipt JSON is invalid.' }
    if ($null -eq $receipt) {
        throw 'O4 recovery receipt gate failed: receipt identity is incomplete.'
    }
    $afterFile = Get-Item -LiteralPath $receiptFullPath -Force -ErrorAction Stop
    $afterHash = (Get-FileHash -LiteralPath $receiptFullPath -Algorithm SHA256 -ErrorAction Stop).Hash
    if ($beforeHash -cne $afterHash -or $receiptFile.LastWriteTimeUtc -ne $afterFile.LastWriteTimeUtc) {
        throw 'O4 recovery receipt gate failed: receipt changed during validation.'
    }

    if ([string]::IsNullOrWhiteSpace($TargetProfilePath) -or -not [IO.Path]::IsPathRooted($TargetProfilePath)) {
        throw 'O4 recovery receipt gate failed: an explicit unique target profile is required.'
    }
    $targetProfile = [IO.Path]::GetFullPath($TargetProfilePath)
    $profile = Get-Item -LiteralPath $targetProfile -Force -ErrorAction SilentlyContinue
    if ($null -eq $profile -or -not $profile.PSIsContainer -or
        ($profile.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'O4 recovery receipt gate failed: the isolated target profile is missing or linked.'
    }
    if ($afterFile.LastWriteTimeUtc -lt $profile.CreationTimeUtc) {
        throw 'O4 recovery receipt gate failed: receipt predates the isolated target.'
    }

    $requiredTrue = @('source_verified', 'source_unchanged', 'restored', 'prepared', 'validated')
    foreach ($field in $requiredTrue + @(
        'readiness', 'schema_relationship', 'protection_state', 'protection_mode',
        'source_alembic_revisions', 'resulting_alembic_revisions'
    )) {
        if ($null -eq $receipt.PSObject.Properties[$field]) {
            throw 'O4 recovery receipt gate failed: receipt proof is incomplete.'
        }
    }
    foreach ($field in $requiredTrue) {
        if ($receipt.$field -isnot [bool] -or -not $receipt.$field) {
            throw 'O4 recovery receipt gate failed: source/restore/prepare/validate proof is incomplete.'
        }
    }
    if (
        [string]$receipt.status -cne 'rehearsed' -or
        [string]$receipt.readiness -cne 'verified' -or
        [string]$receipt.selected_recovery_sha -cne [string]$Preflight.TargetCommit -or
        [string]$receipt.artifact_sha256 -cne $ArtifactSha256.ToLowerInvariant() -or
        [string]$receipt.schema_relationship -cnotin @('same_revision', 'forward_upgrade')
    ) {
        throw 'O4 recovery receipt gate failed: candidate/source/schema proof is mismatched or incomplete.'
    }
    $protectionPair = "$( [string]$receipt.protection_state )/$( [string]$receipt.protection_mode )"
    if ($protectionPair -cnotin @(
        'protected/external_encrypted_destination_v1',
        'owner_accepted_plaintext/synced_filesystem_destination_v1'
    )) {
        throw 'O4 recovery receipt gate failed: protection pair is unsupported.'
    }
    $sourceRevisions = @($receipt.source_alembic_revisions | ForEach-Object { [string]$_ })
    $resultRevisions = @($receipt.resulting_alembic_revisions | ForEach-Object { [string]$_ })
    # Accept the project's numbered slug IDs and legacy hexadecimal IDs without a slug-length cap.
    $revisionPattern = '\A(?:[0-9a-fA-F]{4,40}|[0-9]{4}_[a-z0-9]+(?:_[a-z0-9]+)*)\z'
    if (
        $sourceRevisions.Count -eq 0 -or $resultRevisions.Count -eq 0 -or
        @($sourceRevisions | Where-Object { $_ -cnotmatch $revisionPattern }).Count -gt 0 -or
        @($resultRevisions | Where-Object { $_ -cnotmatch $revisionPattern }).Count -gt 0
    ) {
        throw 'O4 recovery receipt gate failed: schema identity is incomplete.'
    }
    if ($receipt.schema_relationship -ceq 'same_revision') {
        $sourceKey = [string]::Join(',', @($sourceRevisions | Sort-Object -Unique))
        $resultKey = [string]::Join(',', @($resultRevisions | Sort-Object -Unique))
        if ($sourceKey -cne $resultKey) {
            throw 'O4 recovery receipt gate failed: same-revision schema proof does not match.'
        }
    }
    if ([string]$Preflight.SchemaProof -ceq 'exact') {
        $targetSchemaHeads = @($Preflight.TargetSchemaHeads | ForEach-Object { [string]$_ } | Sort-Object -Unique)
        $resultSchemaHeads = @($resultRevisions | Sort-Object -Unique)
        if (
            $targetSchemaHeads.Count -ne 1 -or
            [string]::Join(',', $targetSchemaHeads) -cne [string]::Join(',', $resultSchemaHeads)
        ) {
            throw 'O4 recovery receipt gate failed: restore schema does not match exact OPS02 target heads.'
        }
    }

    $targetData = Join-Path $targetProfile 'data'
    $targetDatabase = Join-Path $targetData 'finance.db'
    $targetSidecarPath = Join-Path $targetData '.hermes-data-identity.json'
    foreach ($path in @($targetData, $targetDatabase, $targetSidecarPath)) {
        if (-not (Test-Path -LiteralPath $path)) {
            throw 'O4 recovery receipt gate failed: isolated target evidence is incomplete.'
        }
        $item = Get-Item -LiteralPath $path -Force -ErrorAction Stop
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'O4 recovery receipt gate failed: isolated target evidence is linked.'
        }
    }
    $targetSidecar = Get-Item -LiteralPath $targetSidecarPath -Force -ErrorAction Stop
    $sidecarHashBefore = (Get-FileHash -LiteralPath $targetSidecarPath -Algorithm SHA256 -ErrorAction Stop).Hash
    if ($targetSidecar.LastWriteTimeUtc -lt $profile.CreationTimeUtc -or
        $afterFile.LastWriteTimeUtc -lt $targetSidecar.LastWriteTimeUtc) {
        throw 'O4 recovery receipt gate failed: target identity or receipt is stale.'
    }
    try { $sidecar = Get-Content -LiteralPath $targetSidecarPath -Raw -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop }
    catch { throw 'O4 recovery receipt gate failed: isolated target identity is invalid.' }
    if (
        [string]$sidecar.kind -cne 'recovery_rehearsal' -or
        [string]$sidecar.profile_id -cne 'isolated-recovery' -or
        [string]$sidecar.source -cne 'managed_recovery_point' -or
        [string]$sidecar.artifact_sha256 -cne $ArtifactSha256.ToLowerInvariant() -or
        [string]$sidecar.selected_recovery_sha -cne [string]$Preflight.TargetCommit -or
        [string]$sidecar.schema_relationship -cne [string]$receipt.schema_relationship -or
        [string]::Join(',', @($sidecar.source_alembic_revisions | ForEach-Object { [string]$_ } | Sort-Object -Unique)) -cne
        [string]::Join(',', @($sourceRevisions | Sort-Object -Unique))
    ) {
        throw 'O4 recovery receipt gate failed: target profile does not match the exact O4 receipt.'
    }

    $receiptDirectory = Split-Path -Parent $receiptFullPath
    $matchingReceipts = 0
    foreach ($candidate in @(Get-ChildItem -LiteralPath $receiptDirectory -Filter '*.json' -File -ErrorAction Stop)) {
        if ($candidate.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
        if ($candidate.Length -le 0 -or $candidate.Length -gt 262144) { continue }
        try { $candidateReceipt = Read-HermesGuidedReceipt $candidate.FullName }
        catch { continue }
        if (
            $null -ne $candidateReceipt -and
            [string]$candidateReceipt.status -ceq 'rehearsed' -and
            [string]$candidateReceipt.selected_recovery_sha -ceq [string]$Preflight.TargetCommit -and
            [string]$candidateReceipt.artifact_sha256 -ceq $ArtifactSha256.ToLowerInvariant()
        ) { $matchingReceipts++ }
    }
    if ($matchingReceipts -ne 1) {
        throw 'O4 recovery receipt gate failed: matching candidate/source receipt is ambiguous.'
    }
    $sidecarHashAfter = (Get-FileHash -LiteralPath $targetSidecarPath -Algorithm SHA256 -ErrorAction Stop).Hash
    if ($sidecarHashBefore -cne $sidecarHashAfter) {
        throw 'O4 recovery receipt gate failed: target identity changed during validation.'
    }
}

function Invoke-HermesGuidedUpdate {
    param($Plan, [switch]$PreflightOnly)
    $powerShell = (Get-Command powershell.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $arguments = @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $Plan.Main 'scripts\update-stable.ps1'),
        '-StableCheckout', $Plan.Stable, '-TargetVersion', $Plan.Version,
        '-DatabasePath', $Plan.Database, '-BackupDirectory', $Plan.Backup, '-ControlCheckout', $Plan.Main
    )
    if ($PreflightOnly) { $arguments += '-PreflightOnly' }
    $previousModulePath = $env:PSModulePath
    try {
        # Do not let a PowerShell 7 parent's module path shadow inbox Windows
        # PowerShell modules in the OPS02 child.
        $env:PSModulePath = Join-Path (Split-Path $powerShell -Parent) 'Modules'
        if ($PreflightOnly) {
            $savedPreference = $ErrorActionPreference
            try {
                $ErrorActionPreference = 'Continue'
                $output = & $powerShell @arguments 2>&1 | Out-String
                $exitCode = $LASTEXITCODE
            }
            finally { $ErrorActionPreference = $savedPreference }
        }
        else {
            & $powerShell @arguments
            $exitCode = $LASTEXITCODE
        }
    }
    finally { $env:PSModulePath = $previousModulePath }
    if ($exitCode -ne 0) {
        if ($PreflightOnly) {
            # Only translate the known preflight status prefix. Child output can
            # contain private paths or command details and must never be echoed.
            $pattern = "(?m)^ERROR: Stable update failed at stage '(target-version-proof|checkout-path-proof|dependency-proof|data-path-proof|origin-proof|current-checkout-proof|target-release-proof)'; status=stable-checkout-unchanged; auto-start=not-attempted; db-migration=not-attempted\."
            if ($output -cmatch $pattern) {
                $failedStage = $Matches[1]
                $hint = switch ($failedStage) {
                    'target-version-proof' { 'Check the selected release version.' }
                    'checkout-path-proof' { 'Check the explicit checkout paths and links.' }
                    'dependency-proof' { 'Check Git, GitHub CLI, Python and Windows PowerShell.' }
                    'data-path-proof' { 'Check the configured database and backup paths.' }
                    'origin-proof' { 'Check the canonical Git origin.' }
                    'current-checkout-proof' { 'Check GitHub connectivity, the current Stable checkout and release.' }
                    'target-release-proof' { 'Check GitHub connectivity, the published target release and schema proof.' }
                }
                throw "OPS02 preflight failed at $failedStage; no stop or update attempted. $hint"
            }
            throw 'OPS02 preflight failed; no stop or update attempted.'
        }
        throw "OPS02 failed; Start was not offered. Inspect the existing operation receipt before retrying."
    }
    if ($PreflightOnly) {
        try { $result = $output.Trim() | ConvertFrom-Json -ErrorAction Stop }
        catch { throw 'OPS02 preflight returned no exact target identity; no stop or update attempted.' }
        if ([string]$result.Status -cne 'preflight-ready' -or
            [string]$result.TargetCommit -notmatch '^[0-9a-f]{40}$' -or
            [string]$result.TargetVersion -cne [string]$Plan.Version -or
            [string]$result.CurrentCommit -notmatch '^[0-9a-f]{40}$' -or
            $result.SchemaTransitionRequired -isnot [bool] -or
            [string]$result.SchemaProof -cnotin @('exact', 'unresolved') -or
            $result.MigrationMetadataUnchanged -isnot [bool] -or
            $result.CurrentSchemaHeads -isnot [array] -or
            $result.TargetSchemaHeads -isnot [array] -or
            ([string]$result.SchemaProof -ceq 'unresolved' -and (
                -not [bool]$result.SchemaTransitionRequired -or
                [string]$result.SchemaTransitionReason -cne 'unresolved' -or
                [bool]$result.MigrationMetadataUnchanged
            ))) {
            throw 'OPS02 preflight returned an invalid target identity; no stop or update attempted.'
        }
        if ([string]$result.SchemaProof -ceq 'exact') {
            $currentHeads = @($result.CurrentSchemaHeads | ForEach-Object { [string]$_ } | Sort-Object -Unique)
            $targetHeads = @($result.TargetSchemaHeads | ForEach-Object { [string]$_ } | Sort-Object -Unique)
            if ($currentHeads.Count -ne 1 -or $targetHeads.Count -ne 1) {
                throw 'OPS02 preflight returned an inconsistent schema transition; no stop or update attempted.'
            }
            $headsDiffer = [string]::Join(',', $currentHeads) -cne [string]::Join(',', $targetHeads)
            $reason = [string]$result.SchemaTransitionReason
            if ([bool]$result.SchemaTransitionRequired) {
                $reasonValid =
                    ($reason -ceq 'revision_heads_differ' -and $headsDiffer) -or
                    ($reason -ceq 'migration_metadata_changed' -and -not $headsDiffer -and -not [bool]$result.MigrationMetadataUnchanged)
                if (-not $reasonValid) {
                    throw 'OPS02 preflight returned an inconsistent schema transition; no stop or update attempted.'
                }
            }
            elseif (
                $headsDiffer -or
                -not [bool]$result.MigrationMetadataUnchanged -or
                $null -ne $result.SchemaTransitionReason
            ) {
                throw 'OPS02 preflight returned an inconsistent schema transition; no stop or update attempted.'
            }
        }
        return $result
    }
}

function Start-HermesGuidedPowerShell {
    param([string]$ScriptPath, [string]$WorkingDirectory, [string]$WindowStyle)
    if ($ScriptPath.Contains('"')) { throw "Invalid Stable script path." }
    $powerShell = (Get-Command powershell.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
    $previousModulePath = $env:PSModulePath
    try {
        $env:PSModulePath = Join-Path (Split-Path $powerShell -Parent) 'Modules'
        return Start-Process -FilePath $powerShell -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"' + $ScriptPath + '"')) `
            -WorkingDirectory $WorkingDirectory -WindowStyle $WindowStyle -PassThru
    }
    finally { $env:PSModulePath = $previousModulePath }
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
    param(
        [string]$Main,
        [string]$Stable,
        [string]$Version,
        [string]$RecoveryReceiptPath,
        [string]$RecoveryTargetProfilePath,
        [string]$RecoveryArtifactSha256,
        [switch]$DryRun
    )
    Assert-HermesGuidedMain $Main
    $plan = Get-HermesGuidedPlan $Main $Stable $Version
    Assert-HermesGuidedStartEnvironment $plan
    if ($plan.AlreadyCurrent) {
        Assert-HermesGuidedAlreadyCurrent $plan
        return
    }
    # No implicit Main synchronization: candidate SHA and CI remain the explicit
    # release inputs verified by OPS02.
    Write-Host (Format-HermesGuidedCommand $plan $RecoveryReceiptPath $RecoveryTargetProfilePath $RecoveryArtifactSha256)
    if ($DryRun) { return }
    Assert-HermesGuidedMain $Main
    $freshPlan = Get-HermesGuidedPlan $Main $Stable $Version
    if ($freshPlan.Database -cne $plan.Database) { throw "Database selector changed after confirmation; update blocked." }
    $owner = Get-HermesGuidedStableProcess $plan.Stable
    if ($null -ne $owner) { Invoke-HermesGuidedStopRequest $owner -InspectOnly }
    $preflight = Invoke-HermesGuidedUpdate $plan -PreflightOnly
    if ([bool]$preflight.SchemaTransitionRequired) {
        Assert-HermesGuidedRecoveryReceipt `
            -Preflight $preflight `
            -ReceiptPath $RecoveryReceiptPath `
            -TargetProfilePath $RecoveryTargetProfilePath `
            -ArtifactSha256 $RecoveryArtifactSha256
    }
    Stop-HermesGuidedStable $plan $owner
    Invoke-HermesGuidedUpdate $plan
    Start-HermesGuidedStable $plan
}

try {
    $main = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..')).TrimEnd('\', '/')
    Invoke-HermesGuidedOperation `
        -Main $main `
        -Stable $StableCheckout `
        -Version $TargetVersion `
        -RecoveryReceiptPath $RecoveryReceiptPath `
        -RecoveryTargetProfilePath $RecoveryTargetProfilePath `
        -RecoveryArtifactSha256 $RecoveryArtifactSha256 `
        -DryRun:$DryRun
}
catch {
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}


# Synthetic guided OPS02 boundaries: no real checkout, dotenv, DB or listener.
[CmdletBinding()]
param()
Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$source = Join-Path $PSScriptRoot '../update-stable-guided.ps1'
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($definition in $ast.FindAll({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$script:checks = 0
function Check([bool]$Value, [string]$Label) {
    if (-not $Value) { throw "Guided assertion failed: $Label" }
    $script:checks++
}
function Reject([scriptblock]$Action, [string]$Pattern) {
    $caught = $false
    try { & $Action }
    catch {
        $caught = $true
        Check ($_.Exception.Message -like $Pattern) "expected refusal: $Pattern"
        Check (-not $_.Exception.Message.Contains('synthetic-secret')) 'fixed safe diagnostic'
    }
    Check $caught "refused: $Pattern"
}
$root = Join-Path ([IO.Path]::GetTempPath()) ('hermes guided ' + [guid]::NewGuid().ToString('N'))
$main = Join-Path $root 'main'
$stable = Join-Path $root 'stable'
foreach ($path in @($main, $stable)) { New-Item -ItemType Directory -Path $path | Out-Null }
$script:expectedTargetCommit = 'a' * 40
$script:expectedArtifactSha = 'b' * 64
$script:receiptPath = Join-Path $root 'o4-receipt-synthetic.json'
$script:targetProfilePath = Join-Path $root 'recovery-target-synthetic'
$targetData = Join-Path $script:targetProfilePath 'data'
New-Item -ItemType Directory -Path $targetData -Force | Out-Null
[IO.File]::WriteAllBytes((Join-Path $targetData 'finance.db'), [byte[]](1, 2, 3))
$sourceRevisions = @('0072abcd')
$targetSchemaHeads = @('0073abcd')
$sidecar = @{
    artifact_sha256 = $script:expectedArtifactSha
    kind = 'recovery_rehearsal'
    profile_id = 'isolated-recovery'
    schema_relationship = 'forward_upgrade'
    selected_recovery_sha = $script:expectedTargetCommit
    source = 'managed_recovery_point'
    source_alembic_revisions = $sourceRevisions
}
$sidecarPath = Join-Path $targetData '.hermes-data-identity.json'
[IO.File]::WriteAllText($sidecarPath, ($sidecar | ConvertTo-Json -Compress -Depth 4))
$receipt = @{
    status = 'rehearsed'; source_verified = $true; source_unchanged = $true
    restored = $true; prepared = $true; validated = $true; readiness = 'verified'
    artifact_sha256 = $script:expectedArtifactSha
    selected_recovery_sha = $script:expectedTargetCommit
    schema_relationship = 'forward_upgrade'
    source_alembic_revisions = $sourceRevisions
    resulting_alembic_revisions = $targetSchemaHeads
    protection_state = 'protected'
    protection_mode = 'external_encrypted_destination_v1'
}
[IO.File]::WriteAllText($script:receiptPath, ($receipt | ConvertTo-Json -Compress -Depth 4))
$script:realGuidedOperation = ${function:Invoke-HermesGuidedOperation}
function Invoke-HermesGuidedOperation {
    param([string]$Main, [string]$Stable, [string]$Version, [switch]$DryRun)
    & $script:realGuidedOperation `
        -Main $Main -Stable $Stable -Version $Version `
        -RecoveryReceiptPath $script:receiptPath `
        -RecoveryTargetProfilePath $script:targetProfilePath `
        -RecoveryArtifactSha256 $script:expectedArtifactSha `
        -DryRun:$DryRun
}
$probeDirectory = Join-Path $main 'scripts'
New-Item -ItemType Directory -Path $probeDirectory | Out-Null
Copy-Item -LiteralPath (Join-Path $PSScriptRoot '../check-stable-start-environment.ps1') -Destination $probeDirectory
$db = Join-Path $root 'Synthetic Data.db'
[IO.File]::WriteAllText($db, 'synthetic database placeholder')
$envFile = Join-Path $stable '.env'
function Write-Selector([string]$Text) { [IO.File]::WriteAllText($envFile, $Text, (New-Object Text.UTF8Encoding($true))) }
$valid = "UNRELATED=synthetic-secret`nOTHER_KEY=synthetic-secret-other-key`nHERMES_FINANCE_DATABASE_PATH='$db' # path only`nOTHER=synthetic-secret-other"
Write-Selector $valid
$realMain = ${function:Assert-HermesGuidedMain}
$realStableProcess = ${function:Get-HermesGuidedStableProcess}
$script:realStableStop = ${function:Stop-HermesGuidedStable}
$script:syntheticListenerOwner = 501
$script:syntheticListeners = @()
$script:syntheticTcpProbeCalls = 0
$script:syntheticCimCalls = 0
$script:failListenerInspection = $false
$script:failTcpProbe = $false
$script:failCim = $false
$script:multipleSyntheticOwners = $false
$script:syntheticStart = [datetime]::Now
$script:syntheticProcessTree = @(
    [pscustomobject]@{ ProcessId=501; ParentProcessId=500; CreationDate=$script:syntheticStart.AddMinutes(1); Name='uv.exe'; CommandLine='uv run --locked --offline --no-sync hermes-finance-api' },
    [pscustomobject]@{ ProcessId=500; ParentProcessId=1; CreationDate=$script:syntheticStart; Name='powershell.exe'; CommandLine=('powershell.exe -NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $stable 'scripts/start-local.ps1') + '"') }
)
& {
    function Get-HermesGuidedListeners {
        if ($script:failListenerInspection) { throw 'synthetic listener inspection failure' }
        return $script:syntheticListeners
    }
    function Get-NetTCPConnection {
        param($State,$LocalPort,$ErrorAction)
        $script:syntheticTcpProbeCalls++
        if ($script:failTcpProbe) { throw 'synthetic connection inspection failure' }
        if ($script:multipleSyntheticOwners) {
            return @(
                [pscustomobject]@{ OwningProcess=501 },
                [pscustomobject]@{ OwningProcess=999 }
            )
        }
        @([pscustomobject]@{ OwningProcess=$script:syntheticListenerOwner })
    }
    function Get-CimInstance {
        param($ClassName,$ErrorAction)
        $script:syntheticCimCalls++
        if ($script:failCim) { throw 'synthetic CIM failure' }
        $script:syntheticProcessTree
    }
    $script:failCim = $true; $script:failTcpProbe = $true
    $free = & $realStableProcess $stable
    Check ($null -eq $free -and $script:syntheticTcpProbeCalls -eq 0 -and $script:syntheticCimCalls -eq 0) 'a verified free port bypasses TCP owner lookup and CIM'
    $script:failCim = $false; $script:failTcpProbe = $false
    $script:syntheticListeners = @([pscustomobject]@{ Port=9000 }, [pscustomobject]@{ Port=8000 })
    $owned = & $realStableProcess $stable
    Check ([int]$owned.ProcessId -eq 500 -and $script:syntheticTcpProbeCalls -eq 1 -and $script:syntheticCimCalls -eq 1) 'occupied port still proves the exact Stable Start parent chain'
    $script:failCim = $true
    Reject { & $realStableProcess $stable } '*runtime_owner_unknown*'
    Check ($script:syntheticTcpProbeCalls -eq 2 -and $script:syntheticCimCalls -eq 2) 'CIM failure for an occupied port fails closed'
    $script:failCim = $false
    $script:failTcpProbe = $true
    Reject { & $realStableProcess $stable } '*runtime_owner_unknown*'
    Check ($script:syntheticCimCalls -eq 2) 'unavailable PID inspection does not proceed to process ownership'
    $script:failTcpProbe = $false
    $script:failListenerInspection = $true
    Reject { & $realStableProcess $stable } '*runtime_inspection_unavailable*'
    Check ($script:syntheticTcpProbeCalls -eq 3 -and $script:syntheticCimCalls -eq 2) 'unavailable listener inspection fails before PID/CIM lookup'
    $script:failListenerInspection = $false
    $script:multipleSyntheticOwners = $true
    Reject { & $realStableProcess $stable } '*multiple owners*'
    Check ($script:syntheticCimCalls -eq 2) 'ambiguous occupied-port owners fail before CIM ownership checks'
    $script:multipleSyntheticOwners = $false
    $script:syntheticListenerOwner = 999
    Reject { & $realStableProcess $stable } '*runtime_owner_unknown*'
    $script:syntheticListenerOwner = 501
    $launcher = $script:syntheticProcessTree[1]
    $command = $launcher.CommandLine
    $hidden = $command.Replace('-File ', '-WindowStyle Hidden -File ')
    $launcher.CommandLine = $hidden
    $hiddenOwner = & $realStableProcess $stable
    Check ($hiddenOwner.ProcessId -eq 500 -and $hiddenOwner.ListenerId -eq 501) 'hidden dedicated launcher proves the same Stable owner'
    foreach ($badCommand in @(
        $hidden.Replace('-File ', '-WindowStyle Hidden -File '),
        $hidden.Replace('Hidden', 'Minimized'),
        $hidden.Replace('-WindowStyle', '-Other'),
        $command.Replace('-ExecutionPolicy ', '-WindowStyle Hidden -ExecutionPolicy '),
        $hidden.Replace($stable, $main)
    )) {
        $launcher.CommandLine = $badCommand
        Reject { & $realStableProcess $stable } '*runtime_owner_unknown*'
    }
    foreach ($start in @($command, $hidden)) {
        foreach ($badCommand in @($start.Replace('start-local.ps1', 'start-local.ps1.other'), $start.Replace('-File ', '-Command echo '), "$start -ExitAfterReady")) {
            $launcher.CommandLine = $badCommand
            Reject { & $realStableProcess $stable } '*runtime_owner_unknown*'
        }
        $launcher.CommandLine = $start
        $script:syntheticProcessTree[0].CommandLine = 'uv run other run --locked --offline --no-sync hermes-finance-api'
        Reject { & $realStableProcess $stable } '*runtime_owner_unknown*'
        $script:syntheticProcessTree[0].CommandLine = 'uv run --locked --offline --no-sync hermes-finance-api'
        $launcher.CreationDate = $script:syntheticStart.AddMinutes(2)
        Reject { & $realStableProcess $stable } '*runtime_owner_unknown*'
        $launcher.CreationDate = $script:syntheticStart
    }
    $launcher.CommandLine = $command

    function Get-Process { param($Id,$ErrorAction) return $script:syntheticStopProcess }
    $script:syntheticStopProcess = [pscustomobject]@{
        Handle=1; StartTime=$owned.CreationDate; HasExited=$false; MainWindowHandle=[IntPtr]::Zero; ExitCode=0
    }
    $script:syntheticStopProcess | Add-Member ScriptMethod Dispose {}
    $script:syntheticStopProcess | Add-Member ScriptMethod CloseMainWindow { return $true }
    $script:syntheticStopProcess | Add-Member ScriptMethod WaitForExit { param($Milliseconds) return ($Milliseconds -eq 30000) }
    Reject { Invoke-HermesGuidedStopRequest $owned -InspectOnly } '*runtime_stop_no_window*'
    $script:syntheticStopProcess.MainWindowHandle = [IntPtr]1
    Invoke-HermesGuidedStopRequest $owned
    $script:syntheticStopProcess | Add-Member -Force ScriptMethod CloseMainWindow { return $false }
    Reject { Invoke-HermesGuidedStopRequest $owned } '*window close refused*'
    $script:syntheticStopProcess.StartTime = $script:syntheticStart.AddSeconds(1)
    Reject { Invoke-HermesGuidedStopRequest $owned } '*runtime_stop_unknown*'
    $script:syntheticStopProcess.StartTime = $owned.CreationDate
    $script:syntheticStopProcess.MainWindowHandle = [IntPtr]::Zero
    $name = "Local\HermesFinance.Stop.500.$($owned.CreationDate.ToFileTimeUtc()).501"
    $signal = [Threading.EventWaitHandle]::new($false, 'ManualReset', $name)
    try {
        Invoke-HermesGuidedStopRequest $owned -InspectOnly
        Check (-not $signal.WaitOne(0)) 'inspection alone never signals'
        $owned.ListenerId = 502
        Reject { Invoke-HermesGuidedStopRequest $owned -InspectOnly } '*runtime_stop_no_window*'
        $owned.ListenerId = 501
        $owned.ListenerCreated = $script:syntheticStart
        Reject { & $script:realStableStop ([pscustomobject]@{ Stable=$stable }) $owned } '*runtime_owner_unknown*'
        Check (-not $signal.WaitOne(0)) 'changed listener identity blocks before a signal'
        $owned.ListenerCreated = $script:syntheticProcessTree[0].CreationDate
        function Invoke-HermesGuidedGit { return 'v1.1.0' }
        function Invoke-RestMethod { return [pscustomobject]@{ version='1.1.1' } }
        Reject { & $script:realStableStop ([pscustomobject]@{ Stable=$stable }) $owned } '*runtime_owner_unknown*'
        Check (-not $signal.WaitOne(0)) 'health mismatch blocks before a signal'
        function Invoke-RestMethod { return [pscustomobject]@{ version='1.1.0' } }
        Reject { & $script:realStableStop ([pscustomobject]@{ Stable=$stable }) $owned } '*runtime_stop_failed*'
        Check ($signal.WaitOne(0)) 'only the exact windowless event was signalled'
        $script:syntheticStopProcess.ExitCode = 1
        Reject { Invoke-HermesGuidedStopRequest $owned } '*did not exit cleanly*'
        $script:syntheticStopProcess.ExitCode = 0
        $script:syntheticStopProcess | Add-Member -Force ScriptMethod WaitForExit { return $false }
        Reject { Invoke-HermesGuidedStopRequest $owned } '*did not exit cleanly*'
    }
    finally { $signal.Dispose() }
}

# Real git: successful commands that write stderr (as git pull does) must not
# throw under Stop in Windows PowerShell 5.1; a failing command still refuses.
$probe = Join-Path $root 'git-probe'
New-Item -ItemType Directory -Path $probe | Out-Null
$null = Invoke-HermesGuidedGit $probe @('init', '-q')
$null = Invoke-HermesGuidedGit $probe @('checkout', '-b', 'stderr-probe')
Check ((Invoke-HermesGuidedGit $probe @('symbolic-ref', '--short', 'HEAD')) -ceq 'stderr-probe') 'stderr on success is not an error'
Reject { Invoke-HermesGuidedGit $probe @('rev-parse', '--verify', 'refs/heads/missing-probe') } 'Main Git operation failed*'

$script:dirty = $false; $script:branch = 'main'; $script:origin = 'https://github.com/LTstripes/hermes-finance.git'; $script:stableTag = 'v1.1.0'
$script:ahead = $false; $script:gitCalls = @(); $script:answers = @(); $script:prompts = 0
function Invoke-HermesGuidedGit {
    param($Main, $Arguments)
    $script:gitCalls += ($Arguments -join ' ')
    switch ($Arguments[0]) {
        'rev-parse' { if ($Arguments[1] -eq '--show-toplevel') { return $Main }; return ('a' * 40) }
        'branch' { return $script:branch }
        'describe' { return $script:stableTag }
        'remote' { return $script:origin }
        'status' { if ($script:dirty) { return ' M tracked.txt' }; return '' }
        'merge-base' { if ($script:ahead) { return ('b' * 40) }; return ('a' * 40) }
        'pull' { return '' }
        default { throw 'Unexpected git call' }
    }
}
function Read-Host {
    param($Prompt)
    $script:prompts++
    if ($script:answers.Count -eq 0) { throw 'Unexpected prompt' }
    $answer = $script:answers[0]
    $script:answers = @($script:answers | Select-Object -Skip 1)
    return $answer
}
$realGuidedUpdate = ${function:Invoke-HermesGuidedUpdate}
$preflightRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("hermes-guided-preflight-" + [guid]::NewGuid().ToString('N'))
try {
    $preflightMain = Join-Path $preflightRoot 'main'
    $preflightScripts = Join-Path $preflightMain 'scripts'
    $preflightStable = Join-Path $preflightRoot 'stable'
    $preflightBackup = Join-Path $preflightRoot 'backup'
    $preflightDb = Join-Path $preflightRoot 'data\finance.db'
    New-Item -ItemType Directory -Force -Path $preflightScripts, $preflightStable, $preflightBackup, (Split-Path -Parent $preflightDb) | Out-Null
    $repoScriptsRoot = Split-Path -Parent $PSScriptRoot
    foreach ($scriptName in @('update-stable.ps1', 'release-lib.ps1', 'release-request-lib.ps1')) {
        Copy-Item -LiteralPath (Join-Path $repoScriptsRoot $scriptName) -Destination (Join-Path $preflightScripts $scriptName) -Force
    }
    Set-Content -LiteralPath (Join-Path $preflightScripts 'update-stable-lib.ps1') -Encoding UTF8 -Value @'
Set-StrictMode -Version 2.0

function Invoke-HermesStableUpdate {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)][string]$StableCheckout,
        [Parameter(Mandatory = $true)][string]$TargetVersion,
        [string]$DatabasePath,
        [string]$BackupDirectory,
        [Parameter(Mandatory = $true)][string]$ControlCheckout,
        [Parameter(Mandatory = $true)][scriptblock]$CommandRunner,
        [Parameter(Mandatory = $true)][scriptblock]$CommandResolver,
        [scriptblock]$PortProbe,
        [scriptblock]$ReleaseIdentityValidator,
        [switch]$PreflightOnly
    )

    $currentCommit = '1111111111111111111111111111111111111111'
    $targetCommit = '2222222222222222222222222222222222222222'
    $normalizedVersion = $TargetVersion.TrimStart('v')
    $targetTag = "v$normalizedVersion"

    if ($PreflightOnly) {
        if ($TargetVersion -eq '1.2.4') {
            throw "Stable update failed at stage 'dependency-proof'; status=stable-checkout-unchanged; auto-start=not-attempted; db-migration=not-attempted. synthetic-secret C:\private\file"
        }
        if ($TargetVersion -eq '1.2.5') {
            throw "Stable update failed at stage 'unknown-stage'; status=stable-checkout-unchanged; auto-start=not-attempted; db-migration=not-attempted. synthetic-secret"
        }
        if ($TargetVersion -eq '1.2.6') {
            throw "Stable update failed at stage 'dependency-proof'; status=backup-verified-checkout-not-switched; auto-start=not-attempted; db-migration=not-attempted. synthetic-secret"
        }
        return [pscustomobject]@{
            Status                     = 'preflight-ready'
            CurrentTag                 = 'v1.2.2'
            CurrentCommit              = $currentCommit
            TargetTag                  = $targetTag
            TargetVersion              = $normalizedVersion
            TargetCommit               = $targetCommit
            SchemaTransitionRequired   = $true
            SchemaProof                = 'exact'
            SchemaTransitionReason     = 'revision_heads_differ'
            MigrationMetadataUnchanged = $true
            CurrentSchemaHeads         = @('0072abcd')
            TargetSchemaHeads          = @('0073abcd')
            BackupId                   = $null
            Prepared                   = $false
            Validated                  = $false
        }
    }

    return [pscustomobject]@{
        Status        = 'prepared'
        CurrentTag    = 'v1.2.2'
        CurrentCommit = $currentCommit
        TargetTag     = $targetTag
        TargetVersion = $normalizedVersion
        TargetCommit  = $targetCommit
        BackupId      = 'backup-test-001'
        Prepared      = $true
        Validated     = $true
    }
}
'@

    $preflightPlan = [pscustomobject]@{
        Main     = $preflightMain
        Stable   = $preflightStable
        Version  = '1.2.3'
        Database = $preflightDb
        Backup   = $preflightBackup
    }

    $parsedPreflight = & $realGuidedUpdate -Plan $preflightPlan -PreflightOnly
    if ($parsedPreflight.Status -ne 'preflight-ready') { throw 'child-process preflight status mismatch' }
    if ($parsedPreflight.TargetVersion -ne '1.2.3') { throw 'child-process preflight TargetVersion mismatch' }
    if ($parsedPreflight.TargetCommit -ne '2222222222222222222222222222222222222222') { throw 'child-process preflight TargetCommit mismatch' }
    if ($parsedPreflight.CurrentCommit -ne '1111111111111111111111111111111111111111') { throw 'child-process preflight CurrentCommit mismatch' }
    if ($parsedPreflight.SchemaTransitionRequired -ne $true) { throw 'child-process preflight SchemaTransitionRequired mismatch' }
    if ($parsedPreflight.SchemaProof -ne 'exact') { throw 'child-process preflight SchemaProof mismatch' }
    if ($parsedPreflight.MigrationMetadataUnchanged -ne $true) { throw 'child-process preflight MigrationMetadataUnchanged mismatch' }
    if (-not (@($parsedPreflight.CurrentSchemaHeads).Count -eq 1 -and $parsedPreflight.CurrentSchemaHeads[0] -eq '0072abcd')) { throw 'child-process preflight CurrentSchemaHeads mismatch' }
    if (-not (@($parsedPreflight.TargetSchemaHeads).Count -eq 1 -and $parsedPreflight.TargetSchemaHeads[0] -eq '0073abcd')) { throw 'child-process preflight TargetSchemaHeads mismatch' }

    $preflightPlan.Version = '1.2.4'
    Reject { & $realGuidedUpdate -Plan $preflightPlan -PreflightOnly } '*dependency-proof*Check Git, GitHub CLI, Python and Windows PowerShell*'
    foreach ($version in @('1.2.5', '1.2.6')) {
        $preflightPlan.Version = $version
        Reject { & $realGuidedUpdate -Plan $preflightPlan -PreflightOnly } 'OPS02 preflight failed; no stop or update attempted.'
    }
    $preflightPlan.Version = '1.2.3'

    $powerShellExe = (Get-Command powershell.exe -ErrorAction Stop).Source
    $preflightScriptPath = Join-Path $preflightScripts 'update-stable.ps1'

    $preflightRawAllStreams = (& $powerShellExe -NoProfile -ExecutionPolicy Bypass -File $preflightScriptPath `
        -StableCheckout $preflightStable `
        -TargetVersion '1.2.3' `
        -DatabasePath $preflightDb `
        -BackupDirectory $preflightBackup `
        -ControlCheckout $preflightMain `
        -PreflightOnly *>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'child-process PreflightOnly exit code was non-zero' }
    if ($preflightRawAllStreams.Contains('No application start or database migration was performed.')) { throw 'PreflightOnly emitted Write-Host trailing message' }
    $preflightJsonDirect = $preflightRawAllStreams | ConvertFrom-Json
    if ($preflightJsonDirect.Status -ne 'preflight-ready') { throw 'Direct PreflightOnly JSON parse mismatch' }

    $normalRawAllStreams = (& $powerShellExe -NoProfile -ExecutionPolicy Bypass -File $preflightScriptPath `
        -StableCheckout $preflightStable `
        -TargetVersion '1.2.3' `
        -DatabasePath $preflightDb `
        -BackupDirectory $preflightBackup `
        -ControlCheckout $preflightMain *>&1 | Out-String)
    if ($LASTEXITCODE -ne 0) { throw 'child-process non-PreflightOnly exit code was non-zero' }
    if (-not $normalRawAllStreams.Contains('No application start or database migration was performed.')) { throw 'non-PreflightOnly run omitted trailing confirmation text' }
}
finally {
    if (Test-Path -LiteralPath $preflightRoot) {
        Remove-Item -LiteralPath $preflightRoot -Recurse -Force
    }
}
$script:updates = 0; $script:preflights = 0; $script:starts = 0; $script:stops = 0
$script:failUpdate = $false; $script:failPreflight = $false; $script:runtimeRunning = $false; $script:sequence = @()
$script:schemaTransitionRequired = $true
$script:schemaTransitionReason = 'revision_heads_differ'
$script:migrationMetadataUnchanged = $true
function Invoke-HermesGuidedUpdate {
    param($Plan, [switch]$PreflightOnly)
    Check ($Plan.Database -ceq $db -and $Plan.Backup -eq (Join-Path $root 'Backups/stable-1.2.3-update')) 'explicit updater arguments'
    if ($PreflightOnly) {
        $script:preflights++; $script:sequence += 'preflight'
        if ($script:failPreflight) { throw 'OPS02 preflight failed; no stop or update attempted.' }
        return [pscustomobject]@{
            Status = 'preflight-ready'
            TargetCommit = $script:expectedTargetCommit
            TargetVersion = $Plan.Version
            CurrentCommit = 'e' * 40
            SchemaTransitionRequired = [bool]$script:schemaTransitionRequired
            SchemaProof = 'exact'
            SchemaTransitionReason = $script:schemaTransitionReason
            MigrationMetadataUnchanged = [bool]$script:migrationMetadataUnchanged
            CurrentSchemaHeads = if ($script:schemaTransitionRequired -and $script:schemaTransitionReason -ceq 'revision_heads_differ') { @('0072abcd') } else { $script:targetSchemaHeads }
            TargetSchemaHeads = $script:targetSchemaHeads
        }
    }
    $script:updates++
    $script:sequence += 'update'
    if ($script:failUpdate) { throw 'synthetic update failure' }
}
function Start-HermesGuidedStable { param($Plan) $script:starts++; $script:sequence += 'start' }
function Get-HermesGuidedStableProcess { param($Stable) if ($script:runtimeRunning) { return [pscustomobject]@{ ProcessId=500; CreationDate=$script:syntheticStart; ListenerId=501; ListenerCreated=$script:syntheticStart } }; return $null }
function Invoke-RestMethod { param($Uri,$TimeoutSec) return [pscustomobject]@{ version=$script:stableTag.Substring(1) } }
function Stop-HermesGuidedStable { param($Plan) $script:stops++; $script:sequence += 'stop' }
Push-Location $main
try {
    & $realMain $main
    $script:dirty = $true
    Reject { & $realMain $main } '*Main is dirty*'
    $script:dirty = $false; $script:branch = 'task'
    Reject { & $realMain $main } '*main branch*'
    $script:branch = 'main'; $script:origin = 'https://example.invalid/untrusted'
    Reject { & $realMain $main } '*canonical Hermes origin*'
    $script:origin = 'https://github.com/LTstripes/hermes-finance.git'; $script:ahead = $true
    Reject { & $realMain $main } '*local or divergent*'
    $script:ahead = $false
    Check ((Get-HermesGuidedDatabase $stable) -ceq $db) 'only DB selector resolved, BOM supported'
    foreach ($text in @('OTHER_KEY=synthetic-secret', 'HERMES_FINANCE_DATABASE_PATH=relative.db', 'HERMES_FINANCE_DATABASE_PATH=\rooted.db', 'HERMES_FINANCE_DATABASE_PATH=C:relative.db', 'HERMES_FINANCE_DATABASE_PATH=${OTHER_KEY}', "HERMES_FINANCE_DATABASE_PATH='$db'`nHERMES_FINANCE_DATABASE_PATH='$db'", 'HERMES_FINANCE_DATABASE_PATH="synthetic-secret')) {
        Write-Selector $text
        Reject { Get-HermesGuidedDatabase $stable } '*selector*'
    }
    Write-Selector ('HERMES_FINANCE_DATABASE_PATH=' + (Join-Path $root 'missing.db'))
    Reject { Get-HermesGuidedDatabase $stable } '*existing file*'
    Write-Selector $valid
    $plan = Get-HermesGuidedPlan $main '' 'v1.2.3'
    Check ($plan.Stable -eq $stable -and $plan.Version -ceq '1.2.3') 'default Stable and version normalization'
    Reject { Get-HermesGuidedPlan $main $stable '../bad' } '*TargetVersion*'
    New-Item -ItemType Directory -Path $plan.Backup -Force | Out-Null
    Reject { Get-HermesGuidedPlan $main $stable '1.2.3' } '*already exists*'
    # Delete only the exact empty synthetic directory created above.
    [IO.Directory]::Delete($plan.Backup)
    $before = @(Get-ChildItem $root -Recurse -Force | ForEach-Object { $_.FullName }) -join "`n"
    $envHash = (Get-FileHash $envFile).Hash; $dbHash = (Get-FileHash $db).Hash
    # DryRun exercises the real nested child Windows PowerShell even while the
    # old synthetic runtime occupies its port. No actual listener is needed.
    $script:gitCalls = @()
    $output = Invoke-HermesGuidedOperation $main '' '1.2.3' -DryRun 6>&1 | Out-String -Width 10000
    Check ($output.Contains('-RecoveryReceiptPath') -and $output.Contains($script:receiptPath) -and $output.Contains('-RecoveryTargetProfilePath')) 'DryRun shows exact O4-gated guided command'
    Check (-not $output.Contains('synthetic-secret') -and -not $output.Contains('UNRELATED') -and -not $output.Contains('OTHER_KEY=')) 'no other dotenv keys or values printed'
    Check ($script:prompts -eq 0 -and $script:updates -eq 0 -and $script:starts -eq 0) 'DryRun has no prompts/update/start'
    Check (@($script:gitCalls | Where-Object { $_ -match 'pull|fetch' }).Count -eq 0) 'DryRun no network/ref mutation'
    Check ($before -ceq (@(Get-ChildItem $root -Recurse -Force | ForEach-Object { $_.FullName }) -join "`n")) 'DryRun creates no files'
    Check ((Get-FileHash $envFile).Hash -ceq $envHash -and (Get-FileHash $db).Hash -ceq $dbHash) 'DryRun leaves inputs unchanged'
    # The parent may be PowerShell 7 with an incompatible module path. Guided
    # child Windows PowerShell must use only its own inbox modules.
    $modules = Join-Path $root 'synthetic modules'
    $utility = Join-Path $modules 'Microsoft.PowerShell.Utility'
    New-Item -ItemType Directory -Path $utility -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $utility 'Microsoft.PowerShell.Utility.psm1'), 'function Get-FileHash { throw "synthetic unavailable" }; Export-ModuleMember -Function Get-FileHash')
    $priorModulePath = $env:PSModulePath
    try {
        $env:PSModulePath = $modules + ';' + $priorModulePath
        Check ((Get-FileHash $db).Hash -ceq $dbHash) 'parent retains its loaded hash function'
        Invoke-HermesGuidedOperation $main $stable '1.2.3' -DryRun
        Check ($script:preflights -eq 0 -and $script:updates -eq 0 -and $script:starts -eq 0) 'incompatible parent modules do not block safe child preflight'
        Check ($script:prompts -eq 0 -and $script:updates -eq 0 -and $script:starts -eq 0) 'sanitized child preflight uses no prompts, update or Start'
        Check ((Get-FileHash $db).Hash -ceq $dbHash -and -not (Test-Path -LiteralPath $plan.Backup)) 'failed preflight leaves synthetic DB and backup destination unchanged'
    }
    finally { $env:PSModulePath = $priorModulePath }
    # Restrict only command lookup in the synthetic Start process. The real
    # validator still runs in a clean child and the guide keeps its own commands.
    $probeScript = Join-Path $probeDirectory 'check-stable-start-environment.ps1'
    $realProbe = Join-Path $probeDirectory 'start-probe-under-test.ps1'
    Copy-Item -LiteralPath $probeScript -Destination $realProbe
    $startHarness = @'
function Get-Command {
    [CmdletBinding()]
    param([string[]]$Name, [string]$CommandType)
    if ($Name -contains '__MISSING__') {
        if ($ErrorActionPreference -eq 'SilentlyContinue') { return }
        throw 'Synthetic command unavailable in Start'
    }
    Microsoft.PowerShell.Core\Get-Command @PSBoundParameters
}
& (Join-Path $PSScriptRoot 'start-probe-under-test.ps1')
exit $LASTEXITCODE
'@
    [IO.File]::WriteAllText($probeScript, $startHarness.Replace('__MISSING__', 'Get-NetTCPConnection'))
    Invoke-HermesGuidedOperation $main $stable '1.2.3' -DryRun
    [IO.File]::WriteAllText($probeScript, $startHarness.Replace('__MISSING__', 'Invoke-WebRequest'))
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*Invoke-WebRequest*Start readiness*'
    Check ($script:prompts -eq 0 -and $script:updates -eq 0 -and $script:starts -eq 0) 'missing Start readiness command fails before downtime or confirmation'
    & {
        function Get-Command { param($Name, $ErrorAction) if ($Name -ne 'Invoke-RestMethod') { throw 'Unexpected parent lookup' } }
        Reject { Assert-HermesGuidedStartEnvironment $plan } '*Invoke-RestMethod*guided updater*'
    }
    function Assert-HermesGuidedStartEnvironment { param($Plan) }
    $script:failPreflight = $true
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*OPS02 preflight failed; no stop or update attempted*'
    Check ($script:stops -eq 0 -and $script:updates -eq 0 -and $script:starts -eq 0) 'failed OPS02 target preflight does not assume a running Stable'
    $script:failPreflight = $false
    $script:stableTag = 'v1.1.0'; $script:runtimeRunning = $true
    $script:schemaTransitionRequired = $false
    $script:preflights = 0; $script:updates = 0; $script:starts = 0; $script:stops = 0; $script:sequence = @()
    function Get-Process { param($Id, $ErrorAction) return $script:syntheticStopProcess }
    function Stop-HermesGuidedStable { param($Plan) & $script:realStableStop $Plan }
    $noWindowBackup = Join-Path $root 'Backups/stable-1.2.3-update'
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*runtime_stop_no_window*'
    Check ($script:sequence.Count -eq 0 -and $script:preflights -eq 0) 'legacy windowless Stable is detected before network preflight'
    Check ($script:stops -eq 0 -and $script:updates -eq 0 -and $script:starts -eq 0 -and -not (Test-Path -LiteralPath $noWindowBackup)) 'windowless Stable blocks before backup, update, or Start'
    function Stop-HermesGuidedStable { param($Plan) $script:stops++; $script:sequence += 'stop' }
    $script:stableTag = 'v1.1.0'; $script:runtimeRunning = $false
    $script:schemaTransitionRequired = $false
    $script:schemaTransitionReason = $null
    $script:migrationMetadataUnchanged = $true
    $originalReceiptPath = $script:receiptPath
    $script:receiptPath = ''
    $stopsBeforeNoMigration = $script:stops
    $updatesBeforeNoMigration = $script:updates
    $startsBeforeNoMigration = $script:starts
    Invoke-HermesGuidedOperation $main $stable '1.2.3'
    Check ($script:stops -eq ($stopsBeforeNoMigration + 1) -and $script:updates -eq ($updatesBeforeNoMigration + 1) -and $script:starts -eq ($startsBeforeNoMigration + 1)) 'exact same-schema preflight proceeds without an O4 receipt'
    $script:stops = 0; $script:updates = 0; $script:starts = 0; $script:preflights = 0
    $script:sequence = @()
    $script:schemaTransitionRequired = $true
    $script:schemaTransitionReason = 'migration_metadata_changed'
    $script:migrationMetadataUnchanged = $false
    $script:receiptPath = Join-Path $root 'missing-metadata-transition-receipt.json'
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*O4 recovery receipt gate failed: receipt is missing*'
    Check ($script:stops -eq 0 -and $script:updates -eq 0 -and $script:starts -eq 0) 'equal heads with changed migration metadata require O4 before Stop'
    $script:schemaTransitionReason = 'revision_heads_differ'
    $script:migrationMetadataUnchanged = $true
    $script:receiptPath = $originalReceiptPath
    $sourceRevisions = @('0079_broker_money_source_retirements')
    $targetSchemaHeads = @('0081_broker_money_occurrence_reupload_index')
    $script:targetSchemaHeads = $targetSchemaHeads
    $receipt.source_alembic_revisions = $sourceRevisions
    $receipt.resulting_alembic_revisions = $targetSchemaHeads
    $sidecar.source_alembic_revisions = $sourceRevisions
    [IO.File]::WriteAllText($sidecarPath, ($sidecar | ConvertTo-Json -Compress -Depth 4))
    [IO.File]::WriteAllText($script:receiptPath, ($receipt | ConvertTo-Json -Compress -Depth 4))
    $legacySourceRevisions = @('A1B2C3D4')
    $legacyTargetHeads = @('E1F2A3B4')
    $script:targetSchemaHeads = $legacyTargetHeads
    $receipt.source_alembic_revisions = $legacySourceRevisions
    $receipt.resulting_alembic_revisions = $legacyTargetHeads
    $sidecar.source_alembic_revisions = $legacySourceRevisions
    [IO.File]::WriteAllText($sidecarPath, ($sidecar | ConvertTo-Json -Compress -Depth 4))
    [IO.File]::WriteAllText($script:receiptPath, ($receipt | ConvertTo-Json -Compress -Depth 4))
    Assert-HermesGuidedRecoveryReceipt `
        -Preflight ([pscustomobject]@{ TargetCommit=$script:expectedTargetCommit; SchemaProof='exact'; TargetSchemaHeads=$legacyTargetHeads }) `
        -ReceiptPath $script:receiptPath `
        -TargetProfilePath $script:targetProfilePath `
        -ArtifactSha256 $script:expectedArtifactSha
    Check $true 'legacy uppercase hexadecimal revision IDs remain accepted'
    $script:targetSchemaHeads = $targetSchemaHeads
    $receipt.source_alembic_revisions = $sourceRevisions
    $receipt.resulting_alembic_revisions = $targetSchemaHeads
    $sidecar.source_alembic_revisions = $sourceRevisions
    [IO.File]::WriteAllText($sidecarPath, ($sidecar | ConvertTo-Json -Compress -Depth 4))
    [IO.File]::WriteAllText($script:receiptPath, ($receipt | ConvertTo-Json -Compress -Depth 4))
    $longNamedRevision = '0082_' + ('a' * 60)
    $receipt.source_alembic_revisions = @($longNamedRevision)
    $sidecar.source_alembic_revisions = @($longNamedRevision)
    [IO.File]::WriteAllText($sidecarPath, ($sidecar | ConvertTo-Json -Compress -Depth 4))
    [IO.File]::WriteAllText($script:receiptPath, ($receipt | ConvertTo-Json -Compress -Depth 4))
    Assert-HermesGuidedRecoveryReceipt `
        -Preflight ([pscustomobject]@{ TargetCommit=$script:expectedTargetCommit; SchemaProof='exact'; TargetSchemaHeads=$targetSchemaHeads }) `
        -ReceiptPath $script:receiptPath `
        -TargetProfilePath $script:targetProfilePath `
        -ArtifactSha256 $script:expectedArtifactSha
    Check $true 'valid longer project-style revision IDs have no arbitrary length cap'
    $receipt.source_alembic_revisions = $sourceRevisions
    $sidecar.source_alembic_revisions = $sourceRevisions
    [IO.File]::WriteAllText($sidecarPath, ($sidecar | ConvertTo-Json -Compress -Depth 4))
    [IO.File]::WriteAllText($script:receiptPath, ($receipt | ConvertTo-Json -Compress -Depth 4))
    $receiptText = [IO.File]::ReadAllText($script:receiptPath)
    $stopsBeforeRevisionFailure = $script:stops
    foreach ($invalidRevision in @(
        '0081/invalid-revision',
        ('0081_broker' + [Environment]::NewLine),
        '0083_broker_'
    )) {
        $receipt.source_alembic_revisions = @($invalidRevision)
        [IO.File]::WriteAllText($script:receiptPath, ($receipt | ConvertTo-Json -Compress -Depth 4))
        Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*schema identity is incomplete*'
        Check ($script:stops -eq $stopsBeforeRevisionFailure -and $script:updates -eq 0) 'malformed revision still blocks before Stop/update'
    }
    $receipt.source_alembic_revisions = $sourceRevisions
    # The Owner-local directory may also contain settings, inventory and other releases.
    [IO.File]::WriteAllText((Join-Path $root 'settings.json'), '{"version":1}')
    [IO.File]::WriteAllText((Join-Path $root 'inventory.json'), '{"profiles":[]}')
    [IO.File]::WriteAllText((Join-Path $root 'partial.json'), '{"status":"rehearsed"}')
    [IO.File]::WriteAllText((Join-Path $root 'no-source.json'), (ConvertTo-Json @{
        status = 'rehearsed'; selected_recovery_sha = $script:expectedTargetCommit
    }))
    [IO.File]::WriteAllText((Join-Path $root 'other-release.json'), $receiptText.Replace($script:expectedTargetCommit, ('c' * 40)))
    [IO.File]::WriteAllText((Join-Path $root 'other-source.json'), $receiptText.Replace($script:expectedArtifactSha, ('d' * 64)))
    [IO.File]::WriteAllText((Join-Path $root 'null.json'), 'null')
    [IO.File]::WriteAllText((Join-Path $root 'array.json'), "[$receiptText]")
    [IO.File]::WriteAllText((Join-Path $root 'array-status.json'), $receiptText.Replace('"rehearsed"', '["rehearsed"]'))
    [IO.File]::WriteAllText((Join-Path $root 'invalid.json'), '{')
    [IO.File]::WriteAllText($script:receiptPath, $receiptText)
    Assert-HermesGuidedRecoveryReceipt `
        -Preflight ([pscustomobject]@{ TargetCommit=$script:expectedTargetCommit; SchemaProof='exact'; TargetSchemaHeads=$targetSchemaHeads }) `
        -ReceiptPath $script:receiptPath `
        -TargetProfilePath $script:targetProfilePath `
        -ArtifactSha256 $script:expectedArtifactSha
    Check $true 'only the selected O4 receipt matches in a shared directory'
    $stopsBeforeReceiptFailure = $script:stops
    $selectedPath = $script:receiptPath
    foreach ($invalidFile in @('invalid.json', 'partial.json', 'other-release.json', 'other-source.json', 'array.json', 'array-status.json')) {
        $script:receiptPath = Join-Path $root $invalidFile
        Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*O4 recovery receipt gate failed*'
        Check ($script:stops -eq $stopsBeforeReceiptFailure -and $script:updates -eq 0 -and $script:starts -eq 0) "invalid selection $invalidFile blocks before Stop/update/Start"
    }
    $script:receiptPath = $selectedPath
    $incompleteReceipt = $receipt.Clone()
    $incompleteReceipt.Remove('validated')
    [IO.File]::WriteAllText($script:receiptPath, ($incompleteReceipt | ConvertTo-Json -Compress -Depth 4))
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*receipt proof is incomplete*'
    Check ($script:stops -eq $stopsBeforeReceiptFailure -and $script:updates -eq 0 -and $script:starts -eq 0) 'incomplete proof blocks before Stop/update/Start'
    $sidecarText = [IO.File]::ReadAllText($sidecarPath)
    [IO.File]::WriteAllText($sidecarPath, $sidecarText.Replace($script:expectedArtifactSha, ('d' * 64)))
    [IO.File]::WriteAllText($script:receiptPath, $receiptText)
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*target profile does not match*'
    Check ($script:stops -eq $stopsBeforeReceiptFailure -and $script:updates -eq 0 -and $script:starts -eq 0) 'mismatched profile blocks before Stop/update/Start'
    [IO.File]::WriteAllText($sidecarPath, $sidecarText)
    [IO.File]::WriteAllText($script:receiptPath, $receiptText)
    $originalProfileCreation = [IO.Directory]::GetCreationTimeUtc($script:targetProfilePath)
    [IO.Directory]::SetCreationTimeUtc($script:targetProfilePath, [DateTime]::UtcNow.AddMinutes(5))
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*receipt predates the isolated target*'
    Check ($script:stops -eq $stopsBeforeReceiptFailure) 'stale O4 receipt/profile ordering leaves Stable untouched'
    [IO.Directory]::SetCreationTimeUtc($script:targetProfilePath, $originalProfileCreation)
    $missingReceipt = $script:receiptPath
    $script:receiptPath = Join-Path $root 'missing-o4-receipt.json'
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*receipt is missing*'
    Check ($script:stops -eq $stopsBeforeReceiptFailure) 'missing O4 receipt leaves Stable untouched'
    $script:receiptPath = $missingReceipt
    $duplicateReceipt = Join-Path $root 'o4-receipt-duplicate.json'
    [IO.File]::WriteAllText($duplicateReceipt, $receiptText)
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*receipt is ambiguous*'
    Check ($script:stops -eq $stopsBeforeReceiptFailure -and $script:updates -eq 0 -and $script:starts -eq 0) 'ambiguous O4 receipt leaves Stable untouched'
    Remove-Item -LiteralPath $duplicateReceipt -Force
    $script:sequence = @()
    $script:preflights = 0
    Invoke-HermesGuidedOperation $main $stable '1.2.3'
    Check ($script:preflights -eq 1 -and $script:updates -eq 1 -and $script:starts -eq 1 -and $script:stops -eq 1) 'single authorized run preflights, verifies exact O4, stops, updates and starts'
    Check (($script:sequence -join ',') -ceq 'preflight,stop,update,start') 'OPS02 target preflight is ordered before Stable stop'
    Check (@($script:gitCalls | Where-Object { $_ -match 'pull|fetch' }).Count -eq 0) 'operation never synchronizes Main implicitly'
    New-Item -ItemType Directory -Path $plan.Backup | Out-Null
    $script:stableTag = 'v1.2.3'; $script:runtimeRunning = $true
    Invoke-HermesGuidedOperation $main $stable '1.2.3'
    Check ($script:updates -eq 1 -and $script:starts -eq 1 -and $script:stops -eq 1) 'healthy target retry is a no-op and preserves the existing verified backup'
    $script:stableTag = 'v1.1.0'; $script:runtimeRunning = $false
    [IO.Directory]::Delete($plan.Backup)
    $script:failUpdate = $true
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*synthetic update failure*'
    Check ($script:starts -eq 1) 'failed update never starts'
    $script:failUpdate = $false
    function Get-HermesGuidedStableProcess { param($Stable) throw 'Port 8000 is owned by an unknown process; update is blocked (runtime_owner_unknown).' }
    Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*runtime_owner_unknown*'
    Check ($script:updates -eq 2 -and $script:starts -eq 1) 'unknown owner blocks before update and Start'
}
finally { Pop-Location }
Write-Output "Guided Stable update synthetic regression: PASS ($script:checks checks)"




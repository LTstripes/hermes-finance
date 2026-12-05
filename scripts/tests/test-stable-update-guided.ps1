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
$realPort = ${function:Assert-HermesGuidedPortFree}
$realStableProcess = ${function:Get-HermesGuidedStableProcess}
$realStableClose = ${function:Close-HermesGuidedStableWindow}
$script:syntheticListenerOwner = 501
$script:syntheticProcessTree = @(
    [pscustomobject]@{ ProcessId=501; ParentProcessId=500; Name='uv.exe'; CommandLine='uv run --locked hermes-finance-api' },
    [pscustomobject]@{ ProcessId=500; ParentProcessId=1; Name='powershell.exe'; CommandLine=('powershell.exe -File "' + (Join-Path $stable 'scripts/start-local.ps1') + '"') }
)
& {
    function Get-NetTCPConnection { param($State,$LocalPort,$ErrorAction) @([pscustomobject]@{ OwningProcess=$script:syntheticListenerOwner }) }
    function Get-CimInstance { param($ClassName,$ErrorAction) $script:syntheticProcessTree }
    $owned = & $realStableProcess $stable
    Check ([int]$owned.ProcessId -eq 500) 'exact Stable Start parent chain proves ownership'
    $script:syntheticListenerOwner = 999
    Reject { & $realStableProcess $stable } '*runtime_owner_unknown*'
    function Get-Process { param($Id,$ErrorAction) return $script:syntheticStopProcess }
    $script:syntheticStopProcess = [pscustomobject]@{}
    $script:syntheticStopProcess | Add-Member ScriptMethod CloseMainWindow { return $true }
    $script:syntheticStopProcess | Add-Member ScriptMethod WaitForExit { param($Milliseconds) return ($Milliseconds -eq 30000) }
    & $realStableClose -ProcessId 500 -TimeoutSeconds 30
    $script:syntheticStopProcess = [pscustomobject]@{}
    $script:syntheticStopProcess | Add-Member ScriptMethod CloseMainWindow { return $false }
    $script:syntheticStopProcess | Add-Member ScriptMethod WaitForExit { param($Milliseconds) return $true }
    Reject { & $realStableClose -ProcessId 500 -TimeoutSeconds 30 } '*did not accept a graceful close request*'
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
$script:updates = 0; $script:starts = 0; $script:stops = 0; $script:failUpdate = $false; $script:runtimeRunning = $false
function Invoke-HermesGuidedUpdate {
    param($Plan)
    Check ($Plan.Database -ceq $db -and $Plan.Backup -eq (Join-Path $root 'Backups/stable-1.2.3-update')) 'explicit updater arguments'
    $script:updates++
    if ($script:failUpdate) { throw 'synthetic update failure' }
}
function Start-HermesGuidedStable { param($Plan) $script:starts++ }
function Get-HermesGuidedStableProcess { param($Stable) if ($script:runtimeRunning) { return [pscustomobject]@{ ProcessId=500 } }; return $null }
function Invoke-RestMethod { param($Uri,$TimeoutSec) return [pscustomobject]@{ version='1.2.3' } }
function Stop-HermesGuidedStable { param($Plan) $script:stops++ }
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
    function Assert-HermesGuidedPortFree { throw 'Port 8000 is occupied' }
    $script:gitCalls = @()
    $output = Invoke-HermesGuidedOperation $main '' '1.2.3' -DryRun 6>&1 | Out-String -Width 10000
    Check ($output.Contains('-DatabasePath') -and $output.Contains($db) -and $output.Contains('-BackupDirectory')) 'DryRun shows explicit command'
    Check (-not $output.Contains('synthetic-secret') -and -not $output.Contains('UNRELATED') -and -not $output.Contains('OTHER_KEY=')) 'no other dotenv keys or values printed'
    Check ($script:prompts -eq 0 -and $script:updates -eq 0 -and $script:starts -eq 0) 'DryRun has no prompts/update/start'
    Check (@($script:gitCalls | Where-Object { $_ -match 'pull|fetch' }).Count -eq 0) 'DryRun no network/ref mutation'
    Check ($before -ceq (@(Get-ChildItem $root -Recurse -Force | ForEach-Object { $_.FullName }) -join "`n")) 'DryRun creates no files'
    Check ((Get-FileHash $envFile).Hash -ceq $envHash -and (Get-FileHash $db).Hash -ceq $dbHash) 'DryRun leaves inputs unchanged'
    # Shadow the utility module only in the child processes. The parent's
    # already loaded Get-FileHash remains usable, as during the incident.
    $modules = Join-Path $root 'synthetic modules'
    $utility = Join-Path $modules 'Microsoft.PowerShell.Utility'
    New-Item -ItemType Directory -Path $utility -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $utility 'Microsoft.PowerShell.Utility.psm1'), 'function Get-FileHash { throw "synthetic unavailable" }; Export-ModuleMember -Function Get-FileHash')
    $priorModulePath = $env:PSModulePath
    try {
        $env:PSModulePath = $modules + ';' + $priorModulePath
        Check ((Get-FileHash $db).Hash -ceq $dbHash) 'parent retains its loaded hash function'
        Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' -DryRun } '*Get-FileHash*child Windows PowerShell*'
        Reject { Invoke-HermesGuidedOperation $main $stable '1.2.3' } '*Get-FileHash*child Windows PowerShell*'
        Check ($script:prompts -eq 0 -and $script:updates -eq 0 -and $script:starts -eq 0) 'broken child stops before prompts, update or Start'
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
    Invoke-HermesGuidedOperation $main $stable '1.2.3'
    Check ($script:updates -eq 1 -and $script:starts -eq 1 -and $script:stops -eq 1) 'single authorized run stops, updates and starts'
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




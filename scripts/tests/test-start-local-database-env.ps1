[CmdletBinding()]
param()
Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"
$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "../.."))
$start = Join-Path $repo "scripts/start-local.ps1"
$python = Join-Path $repo "backend/.venv/Scripts/python.exe"
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) { throw "Tests require the existing prepared backend interpreter; no dependencies are installed." }
$tokens = $null; $parseErrors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($start, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw "Start parser failed" }
foreach ($definition in $ast.FindAll({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] }, $true)) {
    . ([scriptblock]::Create($definition.Extent.Text))
}
$script:checks = 0
function Check([bool]$Value, [string]$Label) {
    if (-not $Value) { throw "Database environment assertion failed: $Label" }
    $script:checks++
}
function Reject-Override([string]$Label, [string]$Interpreter = $python) {
    $failed = $false
    try { Clear-HermesUnpinnedDatabaseOverride -Checkout $checkout -Python $Interpreter }
    catch {
        $failed = $true
        Check ($_.Exception.Message.StartsWith("Inherited HERMES_FINANCE_DATABASE_PATH conflicts")) "$Label uses fixed diagnostic"
        Check (-not $_.Exception.Message.Contains($inherited)) "$Label does not expose the inherited path"
        Check (-not $_.Exception.Message.Contains("synthetic-private-value")) "$Label does not expose dotenv values"
    }
    Check $failed $Label
    Check ($env:HERMES_FINANCE_DATABASE_PATH -ceq $inherited) "$Label preserves caller on rejection"
}
$root = Join-Path ([IO.Path]::GetTempPath()) ("hermes-database-env-" + [guid]::NewGuid().ToString("N"))
$checkout = Join-Path $root "Checkout With Spaces"
foreach ($directory in @("$checkout/scripts", "$checkout/backend", "$checkout/frontend")) { New-Item -ItemType Directory -Path $directory -Force | Out-Null }
$envFile = Join-Path $checkout ".env"
$database = Join-Path $root "Synthetic Data/finance.db"
$inherited = $database
$encoding = New-Object Text.UTF8Encoding($true)
$names = @("HERMES_FINANCE_DATABASE_PATH", "HERMES_SYNTHETIC_DATABASE_ROOT", "HERMES_DATABASE_TEST_MODE", "HERMES_DATABASE_TEST_LOG", "HERMES_DATABASE_TEST_PYTHON", "HERMES_DATABASE_TEST_EXPECTED", "HERMES_DATABASE_TEST_RESTORE_EXPECTED", "HERMES_FINANCE_RECOVERY_READINESS_TOKEN", "HERMES_FINANCE_RECOVERY_DATABASE_IDENTITY", "HERMES_FINANCE_RECOVERY_CHECKOUT_SHA", "UV_PROJECT_ENVIRONMENT")
$saved = @{}
$names += 'HERMES_FINANCE_STABLE_LAUNCHER'
foreach ($name in $names) { $saved[$name] = [Environment]::GetEnvironmentVariable($name, "Process") }
try {
    Remove-Item Env:HERMES_FINANCE_DATABASE_PATH -ErrorAction SilentlyContinue
    Clear-HermesUnpinnedDatabaseOverride -Checkout $checkout -Python "missing-interpreter"
    Check ($null -eq $env:HERMES_FINANCE_DATABASE_PATH) "no inherited override needs no interpreter or dotenv"
    $forward = $database.Replace('\', '/')
    $env:HERMES_SYNTHETIC_DATABASE_ROOT = Split-Path $database -Parent
    $examples = @(
        "HERMES_FINANCE_DATABASE_PATH=$database",
        "HERMES_FINANCE_DATABASE_PATH='$database' # comment",
        ('export hermes_finance_database_path="' + $forward + '" # comment'),
        ("HERMES_FINANCE_DATABASE_PATH=other.db" + [Environment]::NewLine + "HERMES_FINANCE_DATABASE_PATH='$database'"),
        ('HERMES_FINANCE_DATABASE_PATH=$' + '{HERMES_SYNTHETIC_DATABASE_ROOT}/finance.db')
    )
    foreach ($content in $examples) {
        [IO.File]::WriteAllText($envFile, $content, $encoding)
        $env:HERMES_FINANCE_DATABASE_PATH = $inherited
        Clear-HermesUnpinnedDatabaseOverride -Checkout $checkout -Python $python
        Check ($null -eq $env:HERMES_FINANCE_DATABASE_PATH) "equal dotenv override cleared (BOM/quotes/export/duplicates/interpolation)"
        $child = & $python -I -c "import os; print('clear' if 'HERMES_FINANCE_DATABASE_PATH' not in os.environ else 'leaked')"
        Check ($LASTEXITCODE -eq 0 -and $child -ceq "clear") "child receives no override"
    }
    [IO.File]::WriteAllText($envFile, "HERMES_FINANCE_DATABASE_PATH='../Synthetic Data/finance.db'", $encoding)
    Push-Location "$checkout/backend"
    try {
        $inherited = [IO.Path]::GetFullPath((Join-Path (Get-Location).Path "../Synthetic Data/finance.db"))
        $env:HERMES_FINANCE_DATABASE_PATH = $inherited
        Clear-HermesUnpinnedDatabaseOverride -Checkout $checkout -Python $python
        Check ($null -eq $env:HERMES_FINANCE_DATABASE_PATH) "relative and absolute paths compare from backend cwd"
    }
    finally { Pop-Location }
    $inherited = $database
    $env:HERMES_FINANCE_DATABASE_PATH = $inherited
    foreach ($content in @("HERMES_FINANCE_DATABASE_PATH=other.db", "UNRELATED=synthetic-private-value", "HERMES_FINANCE_DATABASE_PATH", 'HERMES_FINANCE_DATABASE_PATH="unterminated')) {
        [IO.File]::WriteAllText($envFile, $content, $encoding)
        Reject-Override "different/missing/invalid dotenv setting refuses"
    }
    Remove-Item -LiteralPath $envFile
    Reject-Override "missing dotenv refuses instead of falling back to the default database"
    [IO.File]::WriteAllText($envFile, "HERMES_FINANCE_DATABASE_PATH='$database'", $encoding)
    Reject-Override "unavailable parser refuses" -Interpreter "$checkout/missing-python.exe"

    # Exercise the stock main block in a private synthetic copy. Only the native
    # boundaries are replaced; the real guard parses the fake dotenv above.
    $injection = @'
$realDatabaseGuard = (Get-Item function:Clear-HermesUnpinnedDatabaseOverride).ScriptBlock
function Clear-HermesUnpinnedDatabaseOverride {
    param($Checkout)
    Add-Content -LiteralPath $env:HERMES_DATABASE_TEST_LOG -Value "guard"
    & $realDatabaseGuard -Checkout $Checkout -Python $env:HERMES_DATABASE_TEST_PYTHON
}
function Get-RequiredCommand { param($Name, $InstallHint) return "synthetic-command.exe" }
function Invoke-PreparedRuntimeValidation { param($PowerShell, $Checkout) }
function Assert-PortAvailable { param($Port, $RecoveryReadiness, $RequireInspection) }
function Get-HermesPreviewStartBinding { param($Checkout) return [pscustomobject]@{ Database=$env:HERMES_DATABASE_TEST_EXPECTED; Token=("a"*64); DatabaseIdentity=("b"*64); CheckoutSha=("c"*40) } }
function Assert-HermesPreviewPinnedRuntimeBoundary { param($Checkout) if ($env:HERMES_DATABASE_TEST_MODE -eq "pinned") { return $env:HERMES_DATABASE_TEST_EXPECTED }; return $null }
function Start-Process {
    param($FilePath, $ArgumentList, $WorkingDirectory, $WindowStyle, [switch]$NoNewWindow, [switch]$PassThru)
    if ($env:HERMES_DATABASE_TEST_MODE -eq "cooperative") {
        return Microsoft.PowerShell.Management\Start-Process -FilePath $env:HERMES_DATABASE_TEST_PYTHON -ArgumentList @('-I', 'synthetic.py') -WorkingDirectory $WorkingDirectory -NoNewWindow -PassThru
    }
    if ($env:HERMES_FINANCE_STABLE_LAUNCHER) { throw "Unexpected stop capability on smoke or pinned runtime" }
    if ($env:HERMES_DATABASE_TEST_MODE -in @("preview", "pinned", "recovery")) {
        if ($env:HERMES_FINANCE_DATABASE_PATH -cne $env:HERMES_DATABASE_TEST_EXPECTED) { throw "Wrong pinned child environment" }
        if ($env:HERMES_DATABASE_TEST_MODE -eq "recovery" -and
            ($env:HERMES_FINANCE_RECOVERY_READINESS_TOKEN -cne ("a" * 64) -or
             $env:HERMES_FINANCE_RECOVERY_DATABASE_IDENTITY -cne ("b" * 64) -or
             $env:HERMES_FINANCE_RECOVERY_CHECKOUT_SHA -cne ("c" * 40))) {
            throw "Recovery identity was not preserved for the readiness child"
        }
    }
    elseif ($null -ne $env:HERMES_FINANCE_DATABASE_PATH) { throw "Child override was not cleared" }
    Add-Content -LiteralPath $env:HERMES_DATABASE_TEST_LOG -Value "spawn"
    if ($env:HERMES_DATABASE_TEST_MODE -eq "launch-failure") { throw "Synthetic launch failure" }
    return [Diagnostics.Process]::GetCurrentProcess()
}
function Get-HermesPreviewProcessIdentity { param($Backend) return [pscustomobject]@{ ProcessId=$Backend.Id } }
function Wait-ForPreviewStack { param($Backend, $Identity, $Binding, $Port) }
function Wait-ForProductionStack {
    param($Backend, $RequireRecoverySurfaces, $ExpectedRecoveryToken, $ExpectedDatabaseIdentity, $ExpectedCheckoutSha)
    if ($env:HERMES_DATABASE_TEST_MODE -eq "recovery" -and
        (-not $RequireRecoverySurfaces -or $ExpectedRecoveryToken -cne ("a" * 64) -or
         $ExpectedDatabaseIdentity -cne ("b" * 64) -or $ExpectedCheckoutSha -cne ("c" * 40))) {
        throw "Recovery readiness did not retain the verified identity"
    }
}
function Stop-ProcessTree { param($Process, $Name) }
'@
    foreach ($name in @("prepare-preview-lib.ps1", "recovery-runtime-safety.ps1", "recovery-readiness.ps1")) { Copy-Item -LiteralPath (Join-Path $repo "scripts/$name") -Destination "$checkout/scripts/$name" }
    Set-Content -LiteralPath "$checkout/backend/pyproject.toml" -Value "synthetic"
    Set-Content -LiteralPath "$checkout/frontend/package.json" -Value '{}'
    $source = (Get-Content -LiteralPath $start -Raw).Replace(([string][char]13), '')
    $at = $source.IndexOf(('try {' + [char]10 + '    $selectedPort = Get-HermesStartPort'), [StringComparison]::Ordinal)
    Check ($at -gt 0) "stock main located"
    $source = $source.Insert($at, $injection + [char]10)
    $source = $source.Replace('exit $exitCode', @'
if ($env:HERMES_FINANCE_DATABASE_PATH -cne $env:HERMES_DATABASE_TEST_RESTORE_EXPECTED) { throw "Caller environment was not restored" }
if ($env:HERMES_FINANCE_STABLE_LAUNCHER -cne "inherited") { throw "Stop capability environment was not restored" }
Add-Content -LiteralPath $env:HERMES_DATABASE_TEST_LOG -Value "restored"
exit $exitCode
'@)
    [IO.File]::WriteAllText("$checkout/scripts/start-local.ps1", $source, $encoding)
    $powerShell = Join-Path $env:SystemRoot "System32/WindowsPowerShell/v1.0/powershell.exe"
    $env:HERMES_DATABASE_TEST_PYTHON = $python
    $env:HERMES_FINANCE_STABLE_LAUNCHER = "inherited"
    $env:HERMES_DATABASE_TEST_EXPECTED = $database
    foreach ($name in @("HERMES_FINANCE_RECOVERY_READINESS_TOKEN", "HERMES_FINANCE_RECOVERY_DATABASE_IDENTITY", "HERMES_FINANCE_RECOVERY_CHECKOUT_SHA")) { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
    foreach ($mode in @("equal", "relative", "different", "missing", "launch-failure", "pinned", "preview", "recovery", "recovery-invalid", "recovery-invalid-db")) {
        $env:HERMES_DATABASE_TEST_MODE = $mode
        $env:HERMES_DATABASE_TEST_LOG = Join-Path $root "$mode.log"
        $env:HERMES_FINANCE_DATABASE_PATH = $database
        if ($mode -eq "recovery-invalid-db") { $env:HERMES_FINANCE_DATABASE_PATH = "relative.db" }
        $env:HERMES_DATABASE_TEST_RESTORE_EXPECTED = $env:HERMES_FINANCE_DATABASE_PATH
        if ($mode -in @("recovery", "recovery-invalid", "recovery-invalid-db")) {
            Remove-Item -LiteralPath $envFile -ErrorAction SilentlyContinue
            $env:HERMES_FINANCE_RECOVERY_READINESS_TOKEN = ([char]97).ToString() * 64
            $env:HERMES_FINANCE_RECOVERY_DATABASE_IDENTITY = "b" * 64
            $env:HERMES_FINANCE_RECOVERY_CHECKOUT_SHA = if ($mode -eq "recovery-invalid") { "bad" } else { "c" * 40 }
            $env:UV_PROJECT_ENVIRONMENT = Join-Path $checkout "backend/.venv"
        }
        else {
            foreach ($name in @("HERMES_FINANCE_RECOVERY_READINESS_TOKEN", "HERMES_FINANCE_RECOVERY_DATABASE_IDENTITY", "HERMES_FINANCE_RECOVERY_CHECKOUT_SHA")) { Remove-Item "Env:$name" -ErrorAction SilentlyContinue }
            Remove-Item Env:UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue
        }
        $content = if ($mode -eq "relative") { "HERMES_FINANCE_DATABASE_PATH='../../Synthetic Data/finance.db'" } elseif ($mode -eq "different") { "HERMES_FINANCE_DATABASE_PATH=other.db" } elseif ($mode -eq "missing") { "UNRELATED=synthetic-private-value" } else { "HERMES_FINANCE_DATABASE_PATH='$database'" }
        if ($mode -notin @("recovery", "recovery-invalid", "recovery-invalid-db")) { [IO.File]::WriteAllText($envFile, $content, $encoding) }
        $arguments = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "$checkout/scripts/start-local.ps1", "-ExitAfterReady")
        if ($mode -eq "preview") { $arguments += @("-PreviewPort", "18869") }
        if ($mode -in @("recovery", "recovery-invalid", "recovery-invalid-db")) { $arguments += "-RecoveryReadiness" }
        $output = & $powerShell @arguments 2>&1 | Out-String
        $expectedCode = if ($mode -in @("different", "missing", "launch-failure", "recovery-invalid", "recovery-invalid-db")) { 1 } else { 0 }
        Check ($LASTEXITCODE -eq $expectedCode) "stock main expected exit: $mode"
        $log = @(Get-Content -LiteralPath $env:HERMES_DATABASE_TEST_LOG)
        Check ($log -contains "restored") "stock main caller restored: $mode"
        Check (($log -contains "spawn") -eq ($mode -notin @("different", "missing", "recovery-invalid", "recovery-invalid-db"))) "refusal before process creation: $mode"
        Check (($log -contains "guard") -eq ($mode -notin @("preview", "pinned", "recovery", "recovery-invalid", "recovery-invalid-db"))) "pinned/recovery starts preserve existing admission: $mode"
        Check (-not $output.Contains($database) -and -not $output.Contains("synthetic-private-value")) "stock output contains no paths or dotenv values: $mode"
    }
    # Real Windows event, launcher wait loop and Uvicorn shutdown. The synthetic
    # app uses an ephemeral loopback port, no Finance app, database or uv.
    $guided = [Management.Automation.Language.Parser]::ParseFile((Join-Path $repo 'scripts/update-stable-guided.ps1'), [ref]$tokens, [ref]$parseErrors)
    $request = $guided.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-HermesGuidedStopRequest' }, $true)
    . ([scriptblock]::Create($request.Extent.Text))
    $env:HERMES_DATABASE_TEST_MODE = 'cooperative'
    $env:HERMES_DATABASE_TEST_LOG = Join-Path $root 'cooperative.log'
    $env:HERMES_FINANCE_DATABASE_PATH = $database
    $env:HERMES_DATABASE_TEST_RESTORE_EXPECTED = $database
    [IO.File]::WriteAllText($envFile, "HERMES_FINANCE_DATABASE_PATH='$database'", $encoding)
    [IO.File]::WriteAllText("$checkout/backend/synthetic.py", @'
import os
from pathlib import Path
import uvicorn
from hermes_finance.cli import _run_stable_server

class BoundedServer(uvicorn.Server):
    async def on_tick(self, counter):
        if counter == 0:
            Path("ready").write_text(str(os.getpid()))
        if counter >= 150:
            raise RuntimeError("synthetic stop timed out")
        return await super().on_tick(counter)

    async def shutdown(self, sockets=None):
        await super().shutdown(sockets)
        Path("stopped").touch()

uvicorn.Server = BoundedServer
config = uvicorn.Config(None, host="127.0.0.1", port=0, lifespan="off", log_level="error")
_run_stable_server(os.environ["HERMES_FINANCE_STABLE_LAUNCHER"], config)
'@)
    $child = Start-Process -FilePath $powerShell -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File',('"' + $checkout + '/scripts/start-local.ps1"')) -NoNewWindow -PassThru
    $deadline = [datetime]::UtcNow.AddSeconds(20)
    $ready = "$checkout/backend/ready"
    while (-not $child.HasExited -and [datetime]::UtcNow -lt $deadline -and -not (Test-Path -LiteralPath $ready)) { Start-Sleep -Milliseconds 100 }
    Check (-not $child.HasExited -and (Test-Path -LiteralPath $ready)) 'synthetic Uvicorn ready'
    $owner = [pscustomobject]@{ ProcessId=$child.Id; CreationDate=$child.StartTime; ListenerId=[int][IO.File]::ReadAllText($ready) }
    Invoke-HermesGuidedStopRequest $owner -InspectOnly
    Check (-not $child.HasExited) 'inspection never stops the launcher'
    Invoke-HermesGuidedStopRequest $owner
    Check ($child.HasExited -and (Test-Path -LiteralPath "$checkout/backend/stopped")) 'server shutdown and successful launcher exit'
}
finally {
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], "Process") }
}
# Only synthetic temporary files are retained.
Write-Output "Start database environment synthetic regression: PASS ($script:checks checks)"

[CmdletBinding()]
param()

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../..'))
$tokens = $null
$parseErrors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile(
    (Join-Path $repo 'scripts/start-local.ps1'), [ref]$tokens, [ref]$parseErrors
)
if ($parseErrors.Count) { throw 'Start parser failed.' }
$definition = $ast.FindAll(
    { param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Invoke-PreparedRuntimeValidation' },
    $true
) | Select-Object -First 1
if ($null -eq $definition) { throw 'Prepared runtime validator was not found.' }
. ([scriptblock]::Create($definition.Extent.Text))

$root = Join-Path ([IO.Path]::GetTempPath()) ('hermes-start-module-path-' + [guid]::NewGuid().ToString('N'))
$checkout = Join-Path $root 'synthetic-checkout'
$scripts = Join-Path $checkout 'scripts'
$modules = Join-Path $root 'synthetic-modules'
$utility = Join-Path $modules 'Microsoft.PowerShell.Utility'
New-Item -ItemType Directory -Path $scripts, $utility -Force | Out-Null
$validator = @'
try {
    $null = Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256 -ErrorAction Stop
    exit 0
}
catch {
    exit 12
}
'@
[IO.File]::WriteAllText((Join-Path $scripts 'prepare-runtime.ps1'), $validator)
[IO.File]::WriteAllText(
    (Join-Path $utility 'Microsoft.PowerShell.Utility.psm1'),
    'function Get-FileHash { throw "synthetic incompatible module path" }; Export-ModuleMember -Function Get-FileHash'
)
$powerShell = (Get-Command powershell.exe -CommandType Application -ErrorAction Stop).Source
$priorModulePath = $env:PSModulePath
try {
    # Simulate a PowerShell 7 caller whose module path shadows Windows PowerShell inbox modules.
    $env:PSModulePath = $modules
    Invoke-PreparedRuntimeValidation -PowerShell $powerShell -Checkout $checkout
    if ($env:PSModulePath -cne $modules) {
        throw 'The caller PSModulePath was not restored after validation.'
    }
}
finally {
    $env:PSModulePath = $priorModulePath
    if (Test-Path -LiteralPath $root) {
        Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
    }
}
Write-Output 'Start Windows PowerShell module path synthetic regression: PASS'

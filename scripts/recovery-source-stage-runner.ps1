[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('Create', 'Remove')][string]$Action,
    [string]$SourcePath,
    [string]$ExpectedSha,
    [string]$StageRoot,
    [string]$Directory
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'recovery-bootstrap-safety.ps1')
. (Join-Path $PSScriptRoot 'recovery-source-stage.ps1')

if ($Action -eq 'Create') {
    $stage = New-HermesRecoverySourceStage -SourcePath $SourcePath -ExpectedSha $ExpectedSha -StageRoot $StageRoot
    $stage | ConvertTo-Json -Compress -Depth 3
    exit 0
}

Remove-HermesRecoverySourceStage -Directory $Directory
'{}'

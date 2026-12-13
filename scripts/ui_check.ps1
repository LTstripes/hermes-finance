[CmdletBinding()]
param(
    [ValidateSet("unit", "visual", "broker", "month")]
    [string]$Group = "month"
)

$ErrorActionPreference = "Stop"
$frontendDir = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\\frontend"))
$npm = (Get-Command "npm.cmd" -ErrorAction Stop).Source
if (-not (Test-Path -LiteralPath (Join-Path $frontendDir "node_modules") -PathType Container)) {
    throw "Frontend dependencies are missing; run npm ci in frontend first."
}
$failed = $false

function Invoke-Check {
    param([string]$Label, [string[]]$Arguments)
    Write-Host ""
    Write-Host "==> $Label" -ForegroundColor Cyan
    Push-Location $frontendDir
    try {
        & $npm @Arguments | Out-Host
        $code = $LASTEXITCODE
    }
    catch {
        Write-Host $_.Exception.Message -ForegroundColor Red
        $code = 1
    }
    finally {
        Pop-Location
    }
    if ($code -ne 0) {
        Write-Host "FAIL $Label (exit $code)" -ForegroundColor Red
        return $false
    }
    Write-Host "PASS $Label" -ForegroundColor Green
    return $true
}

function Add-Result {
    param([string]$Label, [string[]]$Arguments)
    if (-not (Invoke-Check -Label $Label -Arguments $Arguments)) {
        $script:failed = $true
    }
}

if ($Group -in @("unit", "month")) {
    Add-Result "Month unit tests" @("test", "--", "BrokerSources", "UiV2ClosePage", "UiV2MonthPositionsSection")
}
if ($Group -in @("visual", "month")) {
    Add-Result "1920 closed-month deep link" @(
        "run", "audit:visual", "--",
        "ui-v2-month-editor.visual.spec.ts", "--project=1920x1080",
        "--grep", "deep link assets uses exact CLOSED month"
    )
    Add-Result "1440 month editor @viewport-owned" @(
        "run", "audit:visual", "--",
        "ui-v2-month-editor.visual.spec.ts", "--project=1440x900", "--grep", "backend month remarks|ui-v2 grouped month positions|closed month internal panels|month positions keep three manual rows"
    )
}
if ($Group -in @("broker", "month")) {
    $built = Invoke-Check -Label "Frontend production build" -Arguments @("run", "build")
    if (-not $built) {
        $failed = $true
        Write-Host "Skipping browser E2E because the build failed." -ForegroundColor Yellow
    }
    else {
        if ($Group -eq "month") {
            Add-Result "Monthly Close edit and reopen" @(
                "run", "test:e2e", "--", "--project=monthly-close", "--retries=0",
                "--grep", "synthetic real-backend native Close: edit, reread, report, reopen and restore"
            )
        }
        Add-Result "Broker source import and reviewed DRAFT" @(
            "run", "test:e2e", "--", "--project=broker-month", "--retries=0",
            "--grep", "one selection processes two XML accounts and reconciles the investment PDF without more clicks|source-first original"
        )
    }
}

if ($failed) {
    Write-Host "One or more selected month UI checks failed." -ForegroundColor Red
    exit 1
}
Write-Host "Selected month UI checks passed." -ForegroundColor Green

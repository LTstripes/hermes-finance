# Static contract tests for the docs-only pull-request gate.
# No network calls, runtime startup, credentials or private data.

[CmdletBinding()]
param()

Set-StrictMode -Version 2.0
$ErrorActionPreference = "Stop"

$repoRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..\.."))
$workflowPath = Join-Path $repoRoot ".github\workflows\ci.yml"
$releasePath = Join-Path $repoRoot ".github\workflows\release.yml"
$evidencePath = Join-Path $repoRoot ".github\workflows\ui-v2-evidence.yml"
foreach ($path in @($workflowPath, $releasePath, $evidencePath)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw "Workflow not found: $path"
    }
}

$workflow = [IO.File]::ReadAllText($workflowPath)
$release = [IO.File]::ReadAllText($releasePath)
$evidence = [IO.File]::ReadAllText($evidencePath)
$script:Passed = 0
$script:Failed = 0

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) {
        throw $Message
    }
}

function Invoke-Case {
    param([Parameter(Mandatory = $true)][string]$Name, [Parameter(Mandatory = $true)][scriptblock]$Script)
    try {
        & $Script
        $script:Passed += 1
        Write-Host "PASS: $Name" -ForegroundColor Green
    }
    catch {
        $script:Failed += 1
        Write-Host "FAIL: $Name" -ForegroundColor Red
        Write-Host $_.Exception.Message -ForegroundColor Red
    }
}

function Get-Job {
    param([string]$JobId)
    $pattern = '(?ms)^  ' + [regex]::Escape($JobId) + ':\s*.*?(?=^  [A-Za-z0-9-]+:\s*$|\z)'
    $match = [regex]::Match($workflow, $pattern)
    if (-not $match.Success) {
        throw "Could not isolate job $JobId."
    }
    return $match.Value
}

function Test-JobDependency {
    param([string]$Job, [string]$Dependency)
    $match = [regex]::Match($Job, '(?m)^    needs: ([^\r\n]+)\r?$')
    if (-not $match.Success) { return $false }
    $items = @($match.Groups[1].Value.Trim().Trim('[', ']').Split(',') | ForEach-Object { $_.Trim() })
    return $items -contains $Dependency
}

Invoke-Case "dependency checks accept scalar and list forms and require exact membership" {
    Assert-True -Condition (Test-JobDependency "    needs: docs-only-classify" "docs-only-classify") -Message "Scalar classifier dependency must be recognized."
    Assert-True -Condition (Test-JobDependency "    needs: [docs-only-classify, privacy]" "docs-only-classify") -Message "Classifier plus privacy dependencies must be recognized."
    Assert-True -Condition (Test-JobDependency "    needs: [privacy, docs-only-classify]" "docs-only-classify") -Message "Dependency order must not matter."
    Assert-True -Condition (-not (Test-JobDependency "    needs: privacy" "docs-only-classify")) -Message "Privacy alone cannot replace classification."
    Assert-True -Condition (-not (Test-JobDependency "    needs: docs-only-classify-other" "docs-only-classify")) -Message "Substring matches cannot satisfy classification."
}

Invoke-Case "workflow trigger is not path-filtered" {
    $onBlock = [regex]::Match($workflow, '(?ms)^on:\s*.*?(?=^permissions:\s*$)').Value
    Assert-True -Condition (-not [string]::IsNullOrWhiteSpace($onBlock)) -Message "Could not isolate the workflow trigger."
    Assert-True -Condition ($onBlock -match '(?m)^  push:\s*$') -Message "CI must retain a push trigger."
    Assert-True -Condition ($onBlock -match '(?m)^    branches: \[main\]\s*$') -Message "Canonical main pushes stay in CI."
    Assert-True -Condition ($onBlock -match '(?m)^  pull_request:\s*$') -Message "CI must retain a pull_request trigger."
    Assert-True -Condition ($onBlock -notmatch 'paths-ignore') -Message "Workflow-level paths-ignore leaves a required check pending."
    Assert-True -Condition ($onBlock -notmatch '(?m)^\s*paths:') -Message "Workflow-level paths filters leave a required check pending."
}

Invoke-Case "classify each event from its current commit pair" {
    $classify = Get-Job "docs-only-classify"
    Assert-True -Condition ($classify -notmatch '(?m)^    if:') -Message "PR and main push both need classification."
    Assert-True -Condition ($classify.Contains('BASE_SHA: ${{ github.event.pull_request.base.sha || github.event.before }}')) -Message "Read the PR base or previous push tip."
    Assert-True -Condition ($classify.Contains('HEAD_SHA: ${{ github.event.pull_request.head.sha || github.sha }}')) -Message "Read the PR head or new push tip."
    Assert-True -Condition ($classify.Contains('if [[ "$GITHUB_EVENT_NAME" == "push" ]]; then')) -Message "Main push and PR must use separate classification rules."
    Assert-True -Condition ($classify.Contains('python3 scripts/ci_paths.py --base "$BASE_SHA" --head "$HEAD_SHA"')) -Message "PR classification must inspect its exact diff."
    Assert-True -Condition ($classify.Contains('FORCED: ${{ github.event.forced }}')) -Message "The force-push flag must come from GitHub."
    Assert-True -Condition ($classify.Contains('if [[ "$GITHUB_REF" == "refs/heads/main" && "$FORCED" == "false" ]]; then')) -Message "Only an ordinary canonical main update can qualify for the status shortcut."
    Assert-True -Condition ($classify.Contains('python3 scripts/ci_paths.py --main-push --base "$BASE_SHA" --head "$HEAD_SHA"')) -Message "Main push classification must use the restricted status classifier."
    Assert-True -Condition ($classify.Contains('echo "mode=full" >> "$GITHUB_OUTPUT"')) -Message "Other push events must retain full coverage."
    Assert-True -Condition ($classify -notmatch 'actions/cache@') -Message "A cached mode would be stale after synchronize."
}

Invoke-Case "docs-only guard remains on product suites" {
    $condition = "github.event_name != 'pull_request' || needs.docs-only-classify.result != 'success' || needs.docs-only-classify.outputs.mode != 'docs-only'"
    foreach ($jobId in @(
        "backend-quality",
        "backend-tests",
        "frontend",
        "g04-browser"
    )) {
        $job = Get-Job $jobId
        Assert-True -Condition (Test-JobDependency $job "docs-only-classify") -Message "$jobId must observe the classifier."
        Assert-True -Condition ($job -match 'always\(\)') -Message "$jobId must still evaluate its guard when the classifier fails or is skipped."
        Assert-True -Condition ($job -match '!cancelled\(\)') -Message "$jobId must not start after cancellation."
        Assert-True -Condition ($job -match [regex]::Escape($condition)) -Message "$jobId must fail closed to the full suite."
    }
    $browser = Get-Job "g04-browser"
    Assert-True -Condition (Test-JobDependency $browser "privacy") -Message "Journey evidence must depend on privacy."
    Assert-True -Condition ($browser.Contains("if: always() && needs.privacy.result == 'success'")) -Message "Journey evidence uploads must require privacy success even after a failed journey."
    $visual = Get-Job "visual-audit"
    Assert-True -Condition ($visual -match "github\.event_name == 'push' \|\| needs\.visual-audit-paths\.outputs\.run == 'true'") -Message "The visual audit gate stays intact."
}

Invoke-Case "Windows safety jobs observe classifier ownership and conservative fallback" {
    foreach ($entry in @(
        @{ Job = "backend-timezone-windows"; Area = "windows" },
        @{ Job = "release-safety"; Area = "release" },
        @{ Job = "release-runtime-safety"; Area = "release" },
        @{ Job = "windows-production-smoke"; Area = "windows" }
    )) {
        $job = Get-Job $entry.Job
        $condition = [regex]::Match($job, '(?ms)^    if:.*?(?=^    runs-on:)').Value
        Assert-True -Condition ($job.Contains("needs: docs-only-classify")) -Message "$($entry.Job) must observe classification."
        Assert-True -Condition ($condition.Contains("needs.docs-only-classify.result != 'success' ||")) -Message "$($entry.Job) must run if classification fails."
        Assert-True -Condition ($condition.Contains("needs.docs-only-classify.outputs.$($entry.Area) != 'false'")) -Message "$($entry.Job) must run for selected or ambiguous safety inputs."
        if ($entry.Job -eq "backend-timezone-windows") {
            Assert-True -Condition ($condition.Contains("needs.docs-only-classify.outputs.backend != 'false'")) -Message "backend-timezone-windows must omit frontend-only PRs when backend=false."
        }
        foreach ($label in @("ci:full", "ci:windows")) {
            Assert-True -Condition ($condition.Contains("contains(github.event.pull_request.labels.*.name, '$label') ||")) -Message "$($entry.Job) must honor $label."
        }
        Assert-True -Condition ($condition.Contains("github.event_name == 'push' ||")) -Message "Main pushes retain $($entry.Job)."
        Assert-True -Condition ($condition.Contains("!cancelled()")) -Message "$($entry.Job) must honor cancellation."
    }
}

Invoke-Case "ci full overrides docs-only mode and omits the docs verdict" {
    foreach ($jobId in @("backend-quality", "backend-tests", "frontend", "g04-browser")) {
        $job = Get-Job $jobId
        $override = "(contains(github.event.pull_request.labels.*.name, 'ci:full') ||"
        Assert-True -Condition ($job.Contains($override)) -Message "$jobId must put ci:full outside the docs-only guard."
        Assert-True -Condition ($job.IndexOf($override) -lt $job.IndexOf("outputs.mode != 'docs-only'")) -Message "$jobId must allow ci:full to bypass docs-only mode."
    }
    $visual = Get-Job "visual-audit"
    Assert-True -Condition ($visual.Contains("contains(github.event.pull_request.labels.*.name, 'ci:full')")) -Message "ci:full must bypass visual filtering."
    $fast = Get-Job "docs-fast-path"
    foreach ($label in @("ci:full", "ci:windows")) {
        Assert-True -Condition ($fast.Contains("!contains(github.event.pull_request.labels.*.name, '$label')")) -Message "$label must omit the docs-only verdict."
    }
}

Invoke-Case "docs-only success cannot be a skipped or failed retained check" {
    $fast = Get-Job "docs-fast-path"
    Assert-True -Condition ($fast -match 'name: Documentation fast path') -Message "The terminal check must name the docs-only result."
    Assert-True -Condition ($fast -match 'github\.event\.pull_request\.base\.sha') -Message "The verdict must use the current base SHA."
    Assert-True -Condition ($fast -match 'github\.event\.pull_request\.head\.sha') -Message "The verdict must use the current head SHA."
    foreach ($jobId in @(
        "privacy",
        "visual-audit-paths",
        "backend-quality",
        "frontend",
        "g04-browser",
        "visual-audit",
        "release-safety",
        "release-runtime-safety",
        "windows-production-smoke"
    )) {
        $needle = '--job "' + $jobId + '=${{ needs.' + $jobId + '.result }}"'
        Assert-True -Condition ($fast.Contains($needle)) -Message "Fast path must read $jobId."
    }
    Assert-True -Condition ($workflow -match '(?ms)^  release-safety:.*?test-docs-only-workflow\.ps1') -Message "Release safety must verify this contract on the full path."
    Assert-True -Condition ($release -notmatch 'docs-only') -Message "The release workflow stays full."
    Assert-True -Condition ($evidence -match '(?m)^    paths:\s*$') -Message "UI evidence keeps its existing path filter."
    Assert-True -Condition ($evidence -match '"frontend/\*\*"') -Message "UI evidence still triggers from frontend changes."
    Assert-True -Condition ($evidence -notmatch '"docs/') -Message "UI evidence must not be fabricated for documentation."
}

Invoke-Case "release-notes-only keeps identity, privacy and exact verdict gates" {
    $classify = Get-Job "docs-only-classify"
    Assert-True -Condition ($classify.Contains('release_notes_path: ${{ steps.classify.outputs.release_notes_path }}')) -Message "The exact versioned notes path must come from the classifier."
    $verify = Get-Job "release-notes-verification"
    Assert-True -Condition ($verify.Contains("needs.docs-only-classify.outputs.mode == 'release-notes-only'")) -Message "Release-note identity must run only for the exact classified mode."
    Assert-True -Condition ($verify.Contains('--verify-only')) -Message "The exact note identity must be checked."
    Assert-True -Condition ($verify -notmatch 'github.event.pull_request.labels') -Message "ci:windows and ci:full may not skip note identity verification."
    $fast = Get-Job "docs-fast-path"
    Assert-True -Condition ($fast.Contains("needs.docs-only-classify.outputs.mode == 'release-notes-only'")) -Message "The release-notes-only mode must use the narrow retained-check path."
    Assert-True -Condition ($fast.Contains('scripts/release_notes_ci.py')) -Message "Release notes must retain identity and path verification."
    Assert-True -Condition ($fast.Contains('--job "privacy=${{ needs.privacy.result }}"')) -Message "Release notes must retain the privacy guard."
    Assert-True -Condition ($fast.Contains('--job "release-safety=${{ needs.release-safety.result }}"')) -Message "The verdict must require omitted safety jobs to have skipped."
    $ciOk = Get-Job "ci-ok"
    Assert-True -Condition ($ciOk.Contains('Require the matching prose fast-path verdict')) -Message "A skipped fast-path verdict cannot become green."
    Assert-True -Condition ($ciOk.Contains('Require release-notes identity verification')) -Message "ci-ok must require the verifier even under a label override."
}

Write-Host "Docs-only workflow contract tests: $($script:Passed) passed, $($script:Failed) failed."
if ($script:Failed -ne 0) {
    exit 1
}

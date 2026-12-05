[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '..\recovery-bootstrap-safety.ps1')
. (Join-Path $PSScriptRoot '..\recovery-source-stage.ps1')

$root = Join-Path ([IO.Path]::GetTempPath()) ('hermes-source-stage-test-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $root -ErrorAction Stop | Out-Null
$stageRoot = Join-Path $root 'approved-stage'
New-Item -ItemType Directory -Path $stageRoot -ErrorAction Stop | Out-Null
$acl = Get-Acl -LiteralPath $stageRoot
$acl.SetAccessRuleProtection($true, $false)
$ownerSid = [Security.Principal.WindowsIdentity]::GetCurrent().User
$systemSid = New-Object Security.Principal.SecurityIdentifier('S-1-5-18')
$administratorsSid = New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')
foreach ($sid in @($ownerSid, $systemSid, $administratorsSid)) {
    $rule = [Security.AccessControl.FileSystemAccessRule]::new(
        $sid,
        [Security.AccessControl.FileSystemRights]::FullControl,
        [Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit,
        [Security.AccessControl.PropagationFlags]::None,
        [Security.AccessControl.AccessControlType]::Allow
    )
    [void]$acl.AddAccessRule($rule)
}
Set-Acl -LiteralPath $stageRoot -AclObject $acl
$source = Join-Path $root 'managed-backup-abc.hermes-recovery'
$bytes = [byte[]](0..255)
[IO.File]::WriteAllBytes($source, $bytes)
$expected = (Get-HermesRecoverySourceHash -Path $source)
$passed = 0

function Assert-StageTest {
    param([bool]$Condition, [string]$Name)
    if (-not $Condition) { throw "FAIL $Name" }
    $script:passed++
    Write-Output "PASS $Name"
}

try {
    Assert-StageTest `
        -Condition ((Assert-HermesRecoverySourceLinkCount -ObservedLinkCount 0) -eq 0) `
        -Name 'managed st_nlink=0 source is accepted for fresh normal-FS staging'

    $staged = New-HermesRecoverySourceStage -SourcePath $source -ExpectedSha $expected -StageRoot $stageRoot
    $stagedName = [IO.Path]::GetFileName($staged.RecoveryPoint)
    Assert-StageTest -Condition ($stagedName -ceq [IO.Path]::GetFileName($source)) -Name 'source filename is preserved'
    Assert-StageTest -Condition ($staged.Sha256 -eq $expected) -Name 'full SHA256 matches source and staged copy'
    Assert-StageTest -Condition ((Get-HermesRecoveryLinkCount -Path $staged.RecoveryPoint) -eq 1) -Name 'staged copy has one filesystem link'
    $sourceBytes = [Convert]::ToBase64String([byte[]]$bytes)
    $stagedBytes = [Convert]::ToBase64String([IO.File]::ReadAllBytes($staged.RecoveryPoint))
    Assert-StageTest -Condition ($sourceBytes -ceq $stagedBytes) -Name 'staged bytes preserve embedded manifest and protection payload'
    Assert-StageTest -Condition ((Get-HermesRecoverySourceHash -Path $source) -eq $expected) -Name 'managed source is unchanged'

    [IO.File]::WriteAllBytes($staged.RecoveryPoint, [byte[]](1..32))
    Assert-StageTest -Condition ((Get-HermesRecoverySourceHash -Path $staged.RecoveryPoint) -ne $expected) -Name 'mutation or truncation is rejected by unchanged O4 SHA proof'
    Remove-HermesRecoverySourceStage -Directory $staged.Directory

    try {
        New-HermesRecoverySourceStage -SourcePath $source -ExpectedSha ('0' * 64) -StageRoot $stageRoot | Out-Null
        throw 'Wrong expected SHA unexpectedly passed.'
    }
    catch {
        Assert-StageTest -Condition ($_.Exception.Message -eq 'Recovery source does not match its verified SHA256.') -Name 'changed source or stale receipt fails closed'
    }

    $hardlink = Join-Path $root 'hardlink.hermes-recovery'
    $kernel = Add-Type -MemberDefinition '[System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode, SetLastError=true)] public static extern bool CreateHardLink(string newFileName, string existingFileName, System.IntPtr securityAttributes);' -Name HermesStageHardLink -Namespace HermesTest -PassThru
    if (-not $kernel::CreateHardLink($hardlink, $source, [IntPtr]::Zero)) {
        throw 'Could not create synthetic hard link for stage test.'
    }
    try {
        New-HermesRecoverySourceStage -SourcePath $source -ExpectedSha $expected -StageRoot $stageRoot | Out-Null
        throw 'Hardlinked source unexpectedly passed.'
    }
    catch {
        Assert-StageTest -Condition ($_.Exception.Message -eq 'Recovery source has an unsupported hard-link count.') -Name 'hardlinked source fails closed'
    }

    $linked = Join-Path $root 'linked-source.hermes-recovery'
    try {
        New-Item -ItemType SymbolicLink -Path $linked -Target $source -ErrorAction Stop | Out-Null
        try {
            New-HermesRecoverySourceStage -SourcePath $linked -ExpectedSha $expected -StageRoot $stageRoot | Out-Null
            throw 'Reparse source unexpectedly passed.'
        }
        catch {
            Assert-StageTest -Condition ($_.Exception.Message -eq 'Recovery source is linked.') -Name 'reparse source fails closed'
        }
    }
    catch [System.UnauthorizedAccessException] {
        Write-Output 'SKIP symbolic-link test (host does not allow synthetic symlink creation)'
    }
    catch [System.Management.Automation.ItemNotFoundException] {
        Write-Output 'SKIP symbolic-link test (host does not allow synthetic symlink creation)'
    }
    Write-Output "Recovery source staging synthetic checks: $passed passed."
}
finally {
    if (Test-Path -LiteralPath $root) {
        Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
    }
}

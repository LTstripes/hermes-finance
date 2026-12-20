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
$acl.SetOwner($ownerSid)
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
    Assert-HermesRecoveryStageAcl -Path $stageRoot -OwnerSid $ownerSid -RequireProtected
    Assert-StageTest -Condition $true -Name 'approved owner-stage ACL fixture passes exact role check'

    $broad = Join-Path $root 'broad-stage'
    New-Item -ItemType Directory -Path $broad -ErrorAction Stop | Out-Null
    $broadAcl = Get-Acl -LiteralPath $broad
    $broadAcl.SetAccessRuleProtection($true, $false)
    $everyone = New-Object Security.Principal.SecurityIdentifier('S-1-1-0')
    $broadRule = [Security.AccessControl.FileSystemAccessRule]::new(
        $everyone, [Security.AccessControl.FileSystemRights]::FullControl,
        [Security.AccessControl.AccessControlType]::Allow
    )
    [void]$broadAcl.AddAccessRule($broadRule)
    Set-Acl -LiteralPath $broad -AclObject $broadAcl
    try {
        Assert-HermesRecoveryStageAcl -Path $broad -OwnerSid $ownerSid -RequireProtected
        throw 'Broad ACL unexpectedly passed.'
    }
    catch {
        Assert-StageTest -Condition ($_.Exception.Message -eq 'Recovery source staging ACL contains an unexpected grant.') -Name 'broad stage grant fails closed'
    }

    $broadRoot = Join-Path $root 'broad-stage-root'
    New-Item -ItemType Directory -Path $broadRoot -ErrorAction Stop | Out-Null
    $broadRootAcl = Get-Acl -LiteralPath $broadRoot
    $everyoneRootRule = [Security.AccessControl.FileSystemAccessRule]::new(
        $everyone, [Security.AccessControl.FileSystemRights]::FullControl,
        [Security.AccessControl.AccessControlType]::Allow
    )
    [void]$broadRootAcl.AddAccessRule($everyoneRootRule)
    Set-Acl -LiteralPath $broadRoot -AclObject $broadRootAcl
    try {
        Assert-HermesRecoveryStageRoot -Path $broadRoot | Out-Null
        throw 'Broad staging root unexpectedly passed.'
    }
    catch {
        Assert-StageTest -Condition ($_.Exception.Message -eq 'Recovery source staging root has a broad write grant.') -Name 'broad root write grant fails closed'
    }

    $readonlyRoot = Join-Path $root 'readonly-owner-root'
    New-Item -ItemType Directory -Path $readonlyRoot -ErrorAction Stop | Out-Null
    $readonlyAcl = Get-Acl -LiteralPath $readonlyRoot
    $readonlyAcl.SetAccessRuleProtection($true, $false)
    $readonlyAcl.SetOwner($ownerSid)
    foreach ($sid in @($ownerSid, $systemSid, $administratorsSid)) {
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            $sid, [Security.AccessControl.FileSystemRights]::FullControl,
            [Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit,
            [Security.AccessControl.PropagationFlags]::None,
            [Security.AccessControl.AccessControlType]::Allow
        )
        [void]$readonlyAcl.AddAccessRule($rule)
    }
    $everyoneReadRule = [Security.AccessControl.FileSystemAccessRule]::new(
        $everyone,
        [Security.AccessControl.FileSystemRights]::ReadAndExecute,
        [Security.AccessControl.AccessControlType]::Allow
    )
    [void]$readonlyAcl.AddAccessRule($everyoneReadRule)
    Set-Acl -LiteralPath $readonlyRoot -AclObject $readonlyAcl
    $readOnlyMask = [int](
        [Security.AccessControl.FileSystemRights]::ReadData -bor
        [Security.AccessControl.FileSystemRights]::ListDirectory -bor
        [Security.AccessControl.FileSystemRights]::ReadExtendedAttributes -bor
        [Security.AccessControl.FileSystemRights]::ReadAttributes -bor
        [Security.AccessControl.FileSystemRights]::ReadPermissions -bor
        [Security.AccessControl.FileSystemRights]::Synchronize -bor
        [Security.AccessControl.FileSystemRights]::Traverse -bor
        [Security.AccessControl.FileSystemRights]::ExecuteFile
    )
    $aclOwnerSid = ([Security.Principal.NTAccount](Get-Acl -LiteralPath $readonlyRoot).Owner).Translate([Security.Principal.SecurityIdentifier]).Value
    Write-Output ("Synthetic root owner matches current user: {0}" -f ($aclOwnerSid -eq $ownerSid.Value))
    foreach ($rule in (Get-Acl -LiteralPath $readonlyRoot).Access) {
        $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
        $role = if (@($ownerSid.Value, 'S-1-5-18', 'S-1-5-32-544') -contains $sid) { 'trusted' } else { 'non-role' }
        $rights = [int]$rule.FileSystemRights
        $unexpected = $rights -band (-bnot $readOnlyMask)
        Write-Output ("Synthetic root ACE: role={0}; type={1}; rights=0x{2:X8}; unexpected=0x{3:X8}" -f $role, $rule.AccessControlType, $rights, $unexpected)
    }
    Assert-HermesRecoveryStageRoot -Path $readonlyRoot | Out-Null
    Assert-StageTest -Condition $true -Name 'read-only non-role root grant is accepted'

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
    }
    catch [System.UnauthorizedAccessException], [System.Management.Automation.ItemNotFoundException] {
        # Without symlink privileges, exercise the same reparse guard on a parent.
        $folder = New-Item -ItemType Directory -Path (Join-Path $root 'original')
        Copy-Item -LiteralPath $source -Destination $folder.FullName
        $alias = New-Item -ItemType Junction -Path (Join-Path $root 'alias') -Target $folder.FullName
        $linked = Join-Path $alias.FullName ([IO.Path]::GetFileName($source))
    }
    try {
        New-HermesRecoverySourceStage -SourcePath $linked -ExpectedSha $expected -StageRoot $stageRoot | Out-Null
        throw 'Reparse source unexpectedly passed.'
    }
    catch {
        Assert-StageTest `
            -Condition ($_.Exception.Message -in @('Recovery source is linked.', 'Recovery source path contains a linked component.')) `
            -Name 'reparse source fails closed'
    }
    Write-Output "Recovery source staging synthetic checks: $passed passed."
}
finally {
    if (Test-Path -LiteralPath $root) {
        Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
    }
}

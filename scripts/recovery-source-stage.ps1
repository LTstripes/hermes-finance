Set-StrictMode -Version 2.0

function Get-HermesRecoverySourceHash {
    param([Parameter(Mandatory = $true)][string]$Path)

    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash.ToLowerInvariant()
}

function Assert-HermesRecoverySourceLinkCount {
    param([Parameter(Mandatory = $true)][int]$ObservedLinkCount)

    if ($ObservedLinkCount -gt 1 -or $ObservedLinkCount -lt 0) {
        throw 'Recovery source has an unsupported hard-link count.'
    }
    # Some managed/synced filesystems report zero for an otherwise readable
    # regular file. Staging creates a normal NTFS copy that O4 can verify.
    return $ObservedLinkCount
}

function Assert-HermesRecoveryStageRoot {
    param([Parameter(Mandatory = $true)][string]$Path)

    $fullPath = [IO.Path]::GetFullPath($Path)
    $current = $fullPath
    while (-not [string]::IsNullOrWhiteSpace($current)) {
        if (-not (Test-Path -LiteralPath $current)) {
            throw 'Recovery source staging root must already exist.'
        }
        $item = Get-Item -LiteralPath $current -Force -ErrorAction Stop
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'Recovery source staging root contains a linked component.'
        }
        $parent = [IO.Directory]::GetParent($current)
        if ($null -eq $parent) { break }
        $current = $parent.FullName
    }
    $root = Get-Item -LiteralPath $fullPath -Force -ErrorAction Stop
    if (-not $root.PSIsContainer) {
        throw 'Recovery source staging root is not a directory.'
    }
    $driveRoot = [IO.Path]::GetPathRoot($fullPath)
    $drive = [IO.DriveInfo]::new($driveRoot)
    if ($drive.DriveFormat -ne 'NTFS') {
        throw 'Recovery source staging root must be on NTFS.'
    }
    $rootAcl = Get-Acl -LiteralPath $fullPath -ErrorAction Stop
    try {
        $rootOwnerSid = ([Security.Principal.NTAccount]$rootAcl.Owner).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    catch { throw 'Recovery source staging owner role is unavailable.' }
    $trustedRootSids = @($rootOwnerSid, 'S-1-5-18', 'S-1-5-32-544')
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
    foreach ($rule in $rootAcl.Access) {
        if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow) {
            throw 'Recovery source staging root has an unexpected deny rule.'
        }
        $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
        $rights = [int]$rule.FileSystemRights
        if ($trustedRootSids -notcontains $sid -and ($rights -band (-bnot $readOnlyMask)) -ne 0) {
            throw 'Recovery source staging root has a broad write grant.'
        }
    }
    return $fullPath.TrimEnd('\', '/')
}

function Assert-HermesRecoveryStageAcl {
    param([Parameter(Mandatory = $true)][string]$Path, [Parameter(Mandatory = $true)][string]$OwnerSid, [switch]$RequireProtected)

    $acl = Get-Acl -LiteralPath $Path -ErrorAction Stop
    $expected = @($OwnerSid, 'S-1-5-18', 'S-1-5-32-544') | Sort-Object -Unique
    $actual = @()
    foreach ($rule in $acl.Access) {
        if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow) {
            throw 'Recovery source staging ACL contains an unexpected deny rule.'
        }
        $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value
        if ($expected -notcontains $sid -or $rule.FileSystemRights -ne [Security.AccessControl.FileSystemRights]::FullControl) {
            throw 'Recovery source staging ACL contains an unexpected grant.'
        }
        $actual += $sid
    }
    if (($RequireProtected -and -not $acl.AreAccessRulesProtected) -or @($actual | Sort-Object -Unique) -join ',' -ne ($expected -join ',')) {
        throw 'Recovery source staging ACL is not owner-private.'
    }
}

function New-HermesRecoverySourceStage {
    param(
        [Parameter(Mandatory = $true)][string]$SourcePath,
        [Parameter(Mandatory = $true)][string]$ExpectedSha,
        [Parameter(Mandatory = $true)][string]$StageRoot
    )

    if ($ExpectedSha -notmatch '^[0-9a-fA-F]{64}$') {
        throw 'Recovery source SHA256 is invalid.'
    }
    $source = [IO.Path]::GetFullPath($SourcePath)
    $sourceComponent = $source
    while (-not [string]::IsNullOrWhiteSpace($sourceComponent)) {
        if (Test-Path -LiteralPath $sourceComponent) {
            $componentItem = Get-Item -LiteralPath $sourceComponent -Force -ErrorAction Stop
            if (($componentItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'Recovery source path contains a linked component.'
            }
        }
        $sourceParent = [IO.Directory]::GetParent($sourceComponent)
        if ($null -eq $sourceParent) { break }
        $sourceComponent = $sourceParent.FullName
    }
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) {
        throw 'Recovery source is not a regular file.'
    }
    $sourceItem = Get-Item -LiteralPath $source -Force -ErrorAction Stop
    if (($sourceItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        throw 'Recovery source is linked.'
    }
    $links = [int](Get-HermesRecoveryLinkCount -Path $source)
    Assert-HermesRecoverySourceLinkCount -ObservedLinkCount $links | Out-Null

    $root = Assert-HermesRecoveryStageRoot -Path $StageRoot
    $rootAcl = Get-Acl -LiteralPath $root -ErrorAction Stop
    try {
        $ownerSid = ([Security.Principal.NTAccount]$rootAcl.Owner).Translate([Security.Principal.SecurityIdentifier]).Value
    }
    catch { throw 'Recovery source staging owner role is unavailable.' }
    $sourceBefore = Get-HermesRecoverySourceHash -Path $source
    if ($sourceBefore -ne $ExpectedSha.ToLowerInvariant()) {
        throw 'Recovery source does not match its verified SHA256.'
    }
    $stageDirectory = Join-Path $root ('managed-source-' + [Guid]::NewGuid().ToString('N'))
    $stageFile = Join-Path $stageDirectory ([IO.Path]::GetFileName($source))
    $directorySecurity = New-Object Security.AccessControl.DirectorySecurity
    $directorySecurity.SetOwner((New-Object Security.Principal.SecurityIdentifier($ownerSid)))
    $directorySecurity.SetAccessRuleProtection($true, $false)
    $inherit = [Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit
    foreach ($sidText in @($ownerSid, 'S-1-5-18', 'S-1-5-32-544')) {
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            (New-Object Security.Principal.SecurityIdentifier($sidText)),
            [Security.AccessControl.FileSystemRights]::FullControl, $inherit,
            [Security.AccessControl.PropagationFlags]::None,
            [Security.AccessControl.AccessControlType]::Allow
        )
        [void]$directorySecurity.AddAccessRule($rule)
    }
    if ($PSVersionTable.PSVersion.Major -ge 6) {
        # .NET exposes the ACL overload through FileSystemAclExtensions with reversed arguments.
        [IO.FileSystemAclExtensions]::CreateDirectory($directorySecurity, $stageDirectory) | Out-Null
    }
    else {
        [IO.Directory]::CreateDirectory($stageDirectory, $directorySecurity) | Out-Null
    }
    Assert-HermesRecoveryStageAcl -Path $stageDirectory -OwnerSid $ownerSid -RequireProtected
    try {
        $sourceStream = [IO.FileStream]::new(
            $source,
            [IO.FileMode]::Open,
            [IO.FileAccess]::Read,
            [IO.FileShare]::Read
        )
        try {
            $destinationStream = [IO.FileStream]::new(
                $stageFile,
                [IO.FileMode]::CreateNew,
                [IO.FileAccess]::Write,
                [IO.FileShare]::None
            )
            try {
                $sourceStream.CopyTo($destinationStream)
                $destinationStream.Flush($true)
            }
            finally {
                $destinationStream.Dispose()
            }
        }
        finally {
            $sourceStream.Dispose()
        }

        $sourceAfter = Get-HermesRecoverySourceHash -Path $source
        $stagedHash = Get-HermesRecoverySourceHash -Path $stageFile
        if (
            $sourceAfter -ne $sourceBefore -or
            $sourceAfter -ne $ExpectedSha.ToLowerInvariant() -or
            $stagedHash -ne $ExpectedSha.ToLowerInvariant()
        ) {
            throw 'Recovery source changed during staging or staged bytes failed SHA256 verification.'
        }
        if ((Get-HermesRecoveryLinkCount -Path $stageFile) -ne 1) {
            throw 'Recovery source staging produced a linked file.'
        }
        $stagedItem = Get-Item -LiteralPath $stageFile -Force -ErrorAction Stop
        if (($stagedItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'Recovery source staging produced a linked file.'
        }
        Assert-HermesRecoveryStageAcl -Path $stageFile -OwnerSid $ownerSid
        return [pscustomobject]@{
            Directory = $stageDirectory
            RecoveryPoint = $stageFile
            Sha256 = $stagedHash
        }
    }
    catch {
        if (Test-Path -LiteralPath $stageDirectory) {
            Remove-Item -LiteralPath $stageDirectory -Recurse -Force -ErrorAction SilentlyContinue
        }
        throw
    }
}

function Remove-HermesRecoverySourceStage {
    param([Parameter(Mandatory = $true)][string]$Directory)

    if ([string]::IsNullOrWhiteSpace($Directory)) { return }
    $fullPath = [IO.Path]::GetFullPath($Directory)
    if ((Split-Path -Leaf $fullPath) -notmatch '^managed-source-[0-9a-f]{32}$') {
        throw 'Refusing to remove a non-stage recovery directory.'
    }
    if (Test-Path -LiteralPath $fullPath) {
        $item = Get-Item -LiteralPath $fullPath -Force -ErrorAction Stop
        if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'Recovery stage cleanup boundary is unsafe.'
        }
        Remove-Item -LiteralPath $fullPath -Recurse -Force -ErrorAction Stop
    }
}

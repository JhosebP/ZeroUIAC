# Read only. Never follow junctions, links or alternate streams.
param([Parameter(Mandatory)][string]$Root)
$ErrorActionPreference = 'Stop'
if ($Root -notmatch '^[a-zA-Z]:[\\/]' -or $Root.Substring(2).Contains(':')) {
    throw 'Absolute local path required'
}
$directory = [IO.DirectoryInfo]::new($Root)
$parents = [Collections.Stack]::new()
for ($node = $directory; $node; $node = $node.Parent) { $parents.Push($node) }
foreach ($node in $parents) {
    if ($node.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unsafe or unavailable root' }
}
function Read-StorageAccess([IO.FileSystemInfo]$Item) {
    try {
        if ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) {
            [pscustomobject]@{Path=$Item.FullName; Status='SkippedLink'}
            return
        }
        $acl = Get-Acl -LiteralPath $Item.FullName
        [pscustomobject]@{
            Path=$Item.FullName
            Status='ObservedOnly'
            Owner=$acl.Owner
            Group=$acl.Group
            InheritanceProtected=$acl.AreAccessRulesProtected
            Rules=@($acl.Access | Select-Object IdentityReference,AccessControlType,FileSystemRights,IsInherited,InheritanceFlags,PropagationFlags)
        }
        if ($Item -is [IO.DirectoryInfo]) {
            foreach ($child in $Item.EnumerateFileSystemInfos()) { Read-StorageAccess $child }
        }
    } catch {
        [pscustomobject]@{Path=$Item.FullName; Status='Unknown'}
    }
}
Read-StorageAccess $directory

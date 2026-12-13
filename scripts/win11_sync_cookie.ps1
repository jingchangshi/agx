<#
.SYNOPSIS
    Sync Windows 11 Edge "Copy as cURL" from clipboard to a headless Linux host running agx.

.DESCRIPTION
    1. Open an InPrivate Edge window on Windows 11 and sign in to https://gemini.google.com/agent
    2. DevTools (F12) -> Network -> refresh -> right-click a gemini.google.com request -> Copy -> Copy as cURL (bash or cmd)
    3. Run: .\scripts\win11_sync_cookie.ps1 -HostAlias <your-ssh-host>
       Cookies and Edge User-Agent are piped over SSH stdin (never placed in remote process argv).

.EXAMPLE
    .\scripts\win11_sync_cookie.ps1 -HostAlias linux-dev
    .\scripts\win11_sync_cookie.ps1 -HostAlias linux-dev -Proxy "http://127.0.0.1:17890"
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true, Position = 0)]
    [string]$HostAlias,

    [Parameter(Mandatory = $false)]
    [string]$RemoteBin = "~/.local/bin/agx",

    [Parameter(Mandatory = $false)]
    [string]$Proxy = ""
)

$ErrorActionPreference = "Stop"

$raw = Get-Clipboard -Raw
if ([string]::IsNullOrWhiteSpace($raw)) {
    Write-Error "Clipboard is empty. Copy a gemini.google.com request via DevTools -> Copy as cURL first."
    exit 1
}

if ($raw -notmatch "__Secure-1PSID" -and $raw -notmatch "(?i)^\s*curl\b") {
    Write-Error "Clipboard does not look like a Gemini Copy as cURL or Google Cookie string."
    exit 1
}

$remoteCmd = "$RemoteBin login --from-stdin"
if (-not [string]::IsNullOrWhiteSpace($Proxy)) {
    $escapedProxy = $Proxy.Replace("'", "'""'""'")
    $remoteCmd = "$RemoteBin login --from-stdin --proxy '$escapedProxy'"
}

Write-Host "[agx] Streaming clipboard cURL over SSH stdin to $HostAlias ..." -ForegroundColor Cyan

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = "ssh"
$psi.Arguments = "$HostAlias `"$remoteCmd`""
$psi.RedirectStandardInput = $true
$psi.UseShellExecute = $false

$proc = [System.Diagnostics.Process]::Start($psi)
try {
    $bytes = $utf8NoBom.GetBytes($raw)
    $proc.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
    $proc.StandardInput.Close()
    $proc.WaitForExit()
    exit $proc.ExitCode
}
finally {
    $proc.Dispose()
}

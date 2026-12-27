# Inspect Page - Chrome MV3 Extension Installer (PowerShell SSOT)
# Safe for piped execution: irm https://raw.githubusercontent.com/karim-california/inspect-page-deploy/main/install.ps1 | iex
param(
    [string]$Version = "latest",
    [string]$InstallDir = "",
    [switch]$InCurrentDir,
    [string]$ManifestUrl = "",
    [switch]$OpenExtensions,
    [string]$Profile = "Default",
    [string]$Email = "",
    [string]$ProfileDir = "",
    [switch]$Force,
    [switch]$NonInteractive,
    [switch]$SkipChromeLoad,
    [switch]$LoadChrome,
    [switch]$DryRun,
    [switch]$Quiet
)

if (-not $Email -and $env:INSPECT_PAGE_EMAIL) { $Email = $env:INSPECT_PAGE_EMAIL }
if (-not $ProfileDir -and $env:INSPECT_PAGE_PROFILE_DIR) { $ProfileDir = $env:INSPECT_PAGE_PROFILE_DIR }
if (-not $Force -and $env:INSPECT_PAGE_FORCE -eq "1") { $Force = $true }

$ErrorActionPreference = "Stop"
$scriptRootSafe = if ($PSScriptRoot) { $PSScriptRoot } else { "" }
$GitHubMirrorRawBase = "https://raw.githubusercontent.com/karim-california/inspect-page-deploy/main"
$GitHubMirrorReleases = "https://github.com/karim-california/inspect-page-deploy/releases/download"
$RFilesRawBase = "https://gitlab.com/rup-gitlab/r-files/-/raw/main/inspect-page"
$GitHubRepo = "karim-california/inspect-page-deploy"
$MinZipBytes = 10240
$MaxZipBytes = 52428800

function Write-Info([string]$Msg) {
    if (-not $Quiet) { Write-Host "[Inspect Page] $Msg" -ForegroundColor Cyan }
}

function Write-Warn([string]$Msg) {
    if (-not $Quiet) { Write-Host "[Inspect Page] $Msg" -ForegroundColor Yellow }
}

function Write-ErrExit([string]$Msg, [int]$Code = 1) {
    Write-Host "[Inspect Page] ERROR: $Msg" -ForegroundColor Red
    exit $Code
}

function Test-IsHtmlOrChallenge([byte[]]$Bytes) {
    if (-not $Bytes -or $Bytes.Length -eq 0) { return $true }
    $len = [Math]::Min(512, $Bytes.Length)
    $head = [System.Text.Encoding]::UTF8.GetString($Bytes, 0, $len).ToLowerInvariant()
    foreach ($marker in @("<!doctype", "<html", "sign_in", "just a moment", "cf-turnstile")) {
        if ($head.Contains($marker)) { return $true }
    }
    return $false
}

function Test-ZipMagic([byte[]]$Bytes) {
    return ($Bytes -and $Bytes.Length -ge 4 -and $Bytes[0] -eq 0x50 -and $Bytes[1] -eq 0x4B -and $Bytes[2] -eq 0x03 -and $Bytes[3] -eq 0x04)
}

function Get-HttpBytes([string]$Url) {
    $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 45
    if ($resp.RawContentStream) {
        $ms = New-Object System.IO.MemoryStream
        $resp.RawContentStream.Position = 0
        $resp.RawContentStream.CopyTo($ms)
        return $ms.ToArray()
    }
    if ($resp.Content -is [byte[]]) { return [byte[]]$resp.Content }
    return [System.Text.Encoding]::UTF8.GetBytes([string]$resp.Content)
}

function Resolve-RefName([string]$RawVer) {
    $trimmed = $RawVer.Trim()
    if (-not $trimmed -or $trimmed -ieq "latest") { return "main" }
    $clean = $trimmed.TrimStart("v", "V")
    return "v$clean"
}

function Get-ManifestBytes([string]$Ref) {
    if ($ManifestUrl) {
        $bytes = Get-HttpBytes $ManifestUrl
        if (Test-IsHtmlOrChallenge $bytes) { throw "ManifestUrl returned HTML/challenge" }
        return $bytes
    }
    $candidates = @(
        "$GitHubMirrorRawBase/binary-info.json",
        "https://github.com/karim-california/inspect-page-deploy/releases/latest/download/binary-info.json",
        "$RFilesRawBase/binary-info.json"
    )
    foreach ($url in $candidates) {
        try {
            $bytes = Get-HttpBytes $url
            if (-not (Test-IsHtmlOrChallenge $bytes)) { return $bytes }
            Write-Warn "Rejected HTML/challenge from $url; trying fallback..."
        } catch {
            Write-Warn "Manifest fetch failed from $url; trying fallback..."
        }
    }
    return $null
}

function Resolve-GitHubFallback([string]$Ref) {
    $api = "https://api.github.com/repos/$GitHubRepo/releases"
    $hdrs = @{ "User-Agent" = "inspect-page-installer" }
    $releases = Invoke-RestMethod -Uri $api -UseBasicParsing -Headers $hdrs
    $target = if ($Ref -eq "main") {
        $releases | Where-Object { $_.tag_name -like "ext-v*" } | Select-Object -First 1
    } else {
        $releases | Where-Object { $_.tag_name -eq "ext-$Ref" -or $_.tag_name -eq $Ref } | Select-Object -First 1
    }
    if (-not $target) { return $null }
    $zipAsset = $target.assets | Where-Object { $_.name -like "inspect-page-v*.zip" } | Select-Object -First 1
    if (-not $zipAsset) { return $null }
    return [pscustomobject]@{
        version  = ($target.tag_name -replace "^ext-v", "" -replace "^v", "")
        assetUrl = [string]$zipAsset.browser_download_url
        sha256   = ""
    }
}

function Resolve-ReleasePlan([string]$Ref) {
    $raw = Get-ManifestBytes $Ref
    if ($raw) {
        $obj = ([System.Text.Encoding]::UTF8.GetString($raw)) | ConvertFrom-Json
        $ver = [string]$obj.version
        if (-not $ver) { throw "Manifest missing version field" }
        $assetName = if ($obj.assetName) { [string]$obj.assetName } else { "inspect-page-v$ver.zip" }
        $relPath = "releases/v$ver/$assetName"
        $urls = @()
        if ($obj.assetUrl) { $urls += [string]$obj.assetUrl }
        if (-not $ManifestUrl) {
            $urls += "$GitHubMirrorRawBase/$relPath"
            $urls += "$GitHubMirrorReleases/v$ver/$assetName"
            $urls += "$GitHubMirrorRawBase/inspect-page-latest.zip"
            $urls += "$RFilesRawBase/$relPath"
            $urls += "$RFilesRawBase/inspect-page-latest.zip"
        }
        return [pscustomobject]@{
            version = $ver
            assetName = $assetName
            urls = $urls
            sha256 = ([string]$obj.sha256).ToLowerInvariant()
            companionChecksums = $obj.companionChecksums
            ref = $Ref
        }
    }
    $gh = Resolve-GitHubFallback $Ref
    if ($gh) {
        return [pscustomobject]@{ version = $gh.version; assetName = "inspect-page-v$($gh.version).zip"; urls = @($gh.assetUrl); sha256 = $gh.sha256 }
    }
    Write-ErrExit "Could not resolve Inspect Page release from GitLab or GitHub." 2
}

function Download-Archive([string[]]$Urls, [string]$OutFile) {
    foreach ($url in $Urls) {
        try {
            $bytes = Get-HttpBytes $url
            if (Test-IsHtmlOrChallenge $bytes) { Write-Warn "Rejected HTML/challenge from $url"; continue }
            if (-not (Test-ZipMagic $bytes)) { Write-Warn "Rejected non-ZIP response from $url"; continue }
            [System.IO.File]::WriteAllBytes($OutFile, $bytes)
            return $url
        } catch {
            Write-Warn "Download failed from $url; trying next tier..."
        }
    }
    Write-ErrExit "All archive download tiers failed." 3
}

function Test-ArchiveIntegrity([string]$ZipFile, [string]$ExpectedSha) {
    $bytes = [System.IO.File]::ReadAllBytes($ZipFile)
    if ($bytes.Length -lt $MinZipBytes -or $bytes.Length -gt $MaxZipBytes) {
        Remove-Item -Force $ZipFile -ErrorAction SilentlyContinue
        Write-ErrExit "Archive size out of range ($($bytes.Length) bytes)." 4
    }
    if (-not (Test-ZipMagic $bytes)) {
        Remove-Item -Force $ZipFile -ErrorAction SilentlyContinue
        Write-ErrExit "Archive failed ZIP magic check." 4
    }
    if ($ExpectedSha) {
        $actual = (Get-FileHash -Algorithm SHA256 -Path $ZipFile).Hash.ToLowerInvariant()
        if ($actual -ne $ExpectedSha) {
            Remove-Item -Force $ZipFile -ErrorAction SilentlyContinue
            Write-ErrExit "SHA-256 mismatch (expected $ExpectedSha, got $actual)." 6
        }
        Write-Info "SHA-256 verified ($actual)"
    }
}

function Assert-NoZipSlip([string]$ZipFile, [string]$DestDir) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $fullDest = [System.IO.Path]::GetFullPath($DestDir).TrimEnd('\', '/') + [System.IO.Path]::DirectorySeparatorChar
    $arc = [System.IO.Compression.ZipFile]::OpenRead($ZipFile)
    try {
        foreach ($entry in $arc.Entries) {
            $name = $entry.FullName
            if ($name.StartsWith("/") -or $name.StartsWith("\") -or $name -match "^[A-Za-z]:") {
                Write-ErrExit "ZipSlip absolute entry rejected: $name" 5
            }
            if (($name -split "[\\/]") -contains "..") {
                Write-ErrExit "ZipSlip traversal entry rejected: $name" 5
            }
            $target = [System.IO.Path]::GetFullPath((Join-Path $DestDir $name))
            if (-not $target.StartsWith($fullDest, [System.StringComparison]::OrdinalIgnoreCase)) {
                Write-ErrExit "ZipSlip escaping entry rejected: $name" 5
            }
        }
    } finally {
        $arc.Dispose()
    }
}

function Assert-Mv3Sanity([string]$ExtractedDir) {
    $manifestPath = Join-Path $ExtractedDir "manifest.json"
    $offscreenPath = Join-Path $ExtractedDir "offscreen.html"
    if (-not (Test-Path $manifestPath) -or -not (Test-Path $offscreenPath)) {
        Write-ErrExit "Extracted archive missing manifest.json or offscreen.html." 7
    }
    $m = Get-Content $manifestPath -Raw | ConvertFrom-Json
    if ([int]$m.manifest_version -ne 3 -or [string]$m.name -ne "Inspect Page") {
        Write-ErrExit "Extracted manifest.json failed MV3 sanity check." 7
    }
}

function Schedule-DeleteOnReboot([string]$PathToDelete) {
    try {
        if (-not ("IpWin32.NativeMove" -as [type])) {
            Add-Type -Namespace "IpWin32" -Name "NativeMove" -MemberDefinition @"
[System.Runtime.InteropServices.DllImport("kernel32.dll", SetLastError=true, CharSet=System.Runtime.InteropServices.CharSet.Unicode)]
public static extern bool MoveFileEx(string lpExistingFileName, string lpNewFileName, int dwFlags);
"@
        }
        [void][IpWin32.NativeMove]::MoveFileEx($PathToDelete, $null, 4)
    } catch { }
}

function Swap-DirectorySafe([string]$StageDir, [string]$TargetDir) {
    $parent = Split-Path -Parent $TargetDir
    if (-not (Test-Path $parent)) { New-Item -ItemType Directory -Force -Path $parent | Out-Null }
    if (Test-Path $TargetDir) {
        $trash = "$parent\.current.delete-pending-$([guid]::NewGuid().ToString('N').Substring(0,8))"
        try {
            Remove-Item -Path $TargetDir -Recurse -Force -ErrorAction Stop
        } catch {
            Move-Item -Path $TargetDir -Destination $trash -Force
            Schedule-DeleteOnReboot $trash
        }
    }
    Copy-Item -Path $StageDir -Destination $TargetDir -Recurse -Force
}

function Resolve-TargetPaths([string]$Ver) {
    if ($InCurrentDir) {
        $flat = Join-Path (Get-Location).Path "inspect-page"
        return [pscustomobject]@{ baseDir = (Get-Location).Path; versionDir = $flat; currentDir = $flat; isFlat = $true }
    }
    $base = if ($InstallDir) { $InstallDir } else { Join-Path $env:LOCALAPPDATA "InspectPage" }
    return [pscustomobject]@{ baseDir = $base; versionDir = (Join-Path $base "v$Ver"); currentDir = (Join-Path $base "current"); isFlat = $false }
}

function Test-ExtensionInProfile([string]$ExtPath, [string]$ProfName) {
    $prefs = Join-Path $env:LOCALAPPDATA "Google\Chrome\User Data\$ProfName\Preferences"
    if (-not (Test-Path $prefs)) { return $false }
    try {
        $norm = $ExtPath.Replace("\", "\\")
        $raw = Get-Content $prefs -Raw -ErrorAction Stop
        return $raw.Contains($norm) -or $raw.Contains($ExtPath)
    } catch {
        return $false
    }
}

function Show-NextSteps([string]$CurrentPath, [string]$Ver) {
    try { Set-Clipboard -Value $CurrentPath -ErrorAction SilentlyContinue } catch { }
    if (Test-ExtensionInProfile $CurrentPath $Profile) {
        Write-Info "Already loaded in Chrome ($Profile) - click Reload on Inspect Page in chrome://extensions."
        return
    }
    Write-Info "Inspect Page v$Ver installed to: $CurrentPath (copied to clipboard)"
    if (-not $Quiet) {
        Write-Host "  1. Open chrome://extensions"
        Write-Host "  2. Enable Developer mode (top-right)"
        Write-Host "  3. Click Load unpacked and select: $CurrentPath"
    }
    if ($OpenExtensions) { Start-Process "chrome://extensions" -ErrorAction SilentlyContinue }
}

$refName = Resolve-RefName $Version
$plan = Resolve-ReleasePlan $refName
$paths = Resolve-TargetPaths $plan.version

if ($DryRun) {
    Write-Host ([ordered]@{ status = "ok"; isDryRun = $true; version = $plan.version; target = $paths.currentDir; urls = $plan.urls; sha256 = $plan.sha256; scriptRoot = $scriptRootSafe } | ConvertTo-Json -Depth 4)
    exit 0
}

function Resolve-PythonBin {
    foreach ($cand in @("python", "python3", "py")) {
        if (Get-Command $cand -ErrorAction SilentlyContinue) { return $cand }
    }
    return ""
}

function Install-CompanionBundle([string]$BaseDir, [string]$Ref, $Checksums) {
    $binDir = Join-Path $BaseDir "bin"
    New-Item -ItemType Directory -Force -Path $binDir | Out-Null
    $basePrefix = if ($ManifestUrl) {
        $ManifestUrl -replace "/binary-info\.json.*$", ""
    } else {
        "$GitHubMirrorRawBase"
    }
    foreach ($name in @("chrome-installer.py", "chrome-pin-win.py", "manage-inspect-page.ps1", "AI-INSTALL-GUIDE.md")) {
        $expected = ""
        if ($Checksums -and $Checksums.PSObject.Properties.Name -contains $name) {
            $expected = ([string]$Checksums.$name).ToLowerInvariant()
        }
        $dst = Join-Path $binDir $name
        if ($expected -and (Test-Path $dst)) {
            $curSha = (Get-FileHash -Algorithm SHA256 -Path $dst).Hash.ToLowerInvariant()
            if ($curSha -eq $expected) { continue }
        }
        $urls = @("$basePrefix/$name")
        if (-not $ManifestUrl) {
            $urls = @("$GitHubMirrorRawBase/$name", "$RFilesRawBase/$name")
        }
        $bytes = $null
        foreach ($u in $urls) {
            try {
                $cand = Get-HttpBytes $u
                if (-not (Test-IsHtmlOrChallenge $cand)) { $bytes = $cand; break }
            } catch { }
        }
        if (-not $bytes) { continue }
        [System.IO.File]::WriteAllBytes($dst, $bytes)
        if ($expected) {
            $actual = (Get-FileHash -Algorithm SHA256 -Path $dst).Hash.ToLowerInvariant()
            if ($actual -ne $expected) {
                Remove-Item -Force $dst -ErrorAction SilentlyContinue
                Write-ErrExit "Companion SHA-256 mismatch for $name (expected $expected, got $actual)." 6
            }
        }
    }
}

$tmpDir = Join-Path ([System.IO.Path]::GetTempPath()) ("inspect-page-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force -Path $tmpDir | Out-Null
try {
    Install-CompanionBundle $paths.baseDir $refName $plan.companionChecksums
    $pyBin = Resolve-PythonBin
    $pyHelper = Join-Path $paths.baseDir "bin\chrome-installer.py"
    $shouldAutoLoadChrome = ($LoadChrome -or (-not $SkipChromeLoad -and -not $Quiet -and $env:INSPECT_PAGE_SKIP_CHROME_LOAD -ne "1"))
    if ($pyBin -and (Test-Path $pyHelper) -and -not $Force -and $plan.sha256) {
        $chkArgs = @($pyHelper, "--install-dir", $paths.baseDir, "--should-update", "--remote-sha256", $plan.sha256, "--current-dir", $paths.currentDir)
        if ($Email) { $chkArgs += @("--email", $Email) }
        if ($ProfileDir) { $chkArgs += @("--profile-dir", $ProfileDir) }
        if (-not $shouldAutoLoadChrome) { $chkArgs += "--skip-chrome-check" }
        $chkJson = & $pyBin @chkArgs
        if ($LASTEXITCODE -eq 10) {
            Write-Info "Inspect Page v$($plan.version) already up to date and loaded in Chrome."
            exit 0
        }
        if ($chkJson) {
            try {
                $chkObj = $chkJson | ConvertFrom-Json
                if ($chkObj.isSameSha -and -not $chkObj.isLoadedInChrome -and $shouldAutoLoadChrome -and (Test-Path (Join-Path $paths.currentDir "manifest.json"))) {
                    Write-Info "Inspect Page v$($plan.version) downloaded already — checking Chrome profile $($chkObj.profileKey) (refresh if present, install if missing)..."
                    $loadArgs = @($pyHelper, "--install-dir", $paths.baseDir, "--load-chrome", "--current-dir", $paths.currentDir)
                    if ($Email) { $loadArgs += @("--email", $Email) }
                    if ($ProfileDir) { $loadArgs += @("--profile-dir", $ProfileDir) }
                    & $pyBin @loadArgs
                    exit 0
                }
            } catch { }
        }
    }
    $zipFile = Join-Path $tmpDir $plan.assetName
    $stageDir = Join-Path $tmpDir "extracted"
    Write-Info "Downloading Inspect Page v$($plan.version)..."
    [void](Download-Archive $plan.urls $zipFile)
    Test-ArchiveIntegrity $zipFile $plan.sha256
    Assert-NoZipSlip $zipFile $stageDir
    New-Item -ItemType Directory -Force -Path $stageDir | Out-Null
    Expand-Archive -Path $zipFile -DestinationPath $stageDir -Force
    Assert-Mv3Sanity $stageDir
    if (-not $paths.isFlat) { Swap-DirectorySafe $stageDir $paths.versionDir }
    Swap-DirectorySafe $stageDir $paths.currentDir
    if ($pyBin -and (Test-Path $pyHelper)) {
        $recArgs = @($pyHelper, "--install-dir", $paths.baseDir, "--record-install", "--version", $plan.version, "--sha256", $plan.sha256, "--current-dir", $paths.currentDir)
        if ($Email) { $recArgs += @("--email", $Email) }
        if ($ProfileDir) { $recArgs += @("--profile-dir", $ProfileDir) }
        if ($NonInteractive) { $recArgs += "--non-interactive" }
        if ($Quiet) { $recArgs += "--quiet" }
        & $pyBin @recArgs
        if ($shouldAutoLoadChrome) {
            $loadArgs = @($pyHelper, "--install-dir", $paths.baseDir, "--load-chrome", "--current-dir", $paths.currentDir)
            if ($Email) { $loadArgs += @("--email", $Email) }
            if ($ProfileDir) { $loadArgs += @("--profile-dir", $ProfileDir) }
            & $pyBin @loadArgs
        }
    } else {
        Show-NextSteps $paths.currentDir $plan.version
    }
} finally {
    Remove-Item -Path $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
}

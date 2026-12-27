param(
    [switch]$Update,
    [switch]$Force,
    [string]$SetEmail = "",
    [switch]$ListProfiles,
    [string]$UseProfile = "",
    [switch]$ResetProfile,
    [switch]$Status,
    [switch]$Json,
    [switch]$Verify,
    [switch]$OpenGuide,
    [string]$InstallDir = ""
)

$ErrorActionPreference = "Stop"
$Root = if ($InstallDir) { $InstallDir } else { Join-Path $env:LOCALAPPDATA "InspectPage" }
$BinDir = Join-Path $Root "bin"
$PyTool = Join-Path $BinDir "chrome-installer.py"
$Guide = Join-Path $BinDir "AI-INSTALL-GUIDE.md"
$PrimaryInstallUrl = "https://raw.githubusercontent.com/karim-california/inspect-page-deploy/main/install.ps1"
$FallbackInstallUrl = "https://gitlab.com/rup-gitlab/r-files/-/raw/main/inspect-page/install.ps1"

function Resolve-Python {
    foreach ($cand in @("python", "python3", "py")) {
        if (Get-Command $cand -ErrorAction SilentlyContinue) { return $cand }
    }
    throw "Python 3 not found on PATH."
}

if ($OpenGuide) {
    if (Test-Path $Guide) { Get-Content $Guide } else { Write-Host "Guide not found at $Guide" }
    exit 0
}

if ($Update) {
    $env:INSPECT_PAGE_FORCE = if ($Force) { "1" } else { "" }
    $scriptText = ""
    foreach ($u in @($PrimaryInstallUrl, $FallbackInstallUrl)) {
        try {
            $scriptText = [string](irm $u -TimeoutSec 30)
            if ($scriptText) { $scriptText = $scriptText.TrimStart([char]0xFEFF); break }
        } catch { }
    }
    if (-not $scriptText) { throw "Could not fetch Inspect Page installer from GitHub or GitLab mirror." }
    & ([scriptblock]::Create($scriptText)) -InstallDir $Root
    exit $LASTEXITCODE
}

$py = Resolve-Python
$pyArgs = @($PyTool, "--install-dir", $Root)
if ($SetEmail) { $pyArgs += @("--set-email", $SetEmail) }
elseif ($ListProfiles) { $pyArgs += "--list-profiles" }
elseif ($UseProfile) { $pyArgs += @("--use-profile", $UseProfile) }
elseif ($ResetProfile) { $pyArgs += "--reset-profile" }
elseif ($Verify) { $pyArgs += "--verify" }
else { $pyArgs += "--status" }
if ($Json) { $pyArgs += "--json" }

& $py @pyArgs
exit $LASTEXITCODE

# Inspect Page — AI & CLI Install Guide

> Companion guide published with the public release bundle (`karim-california/inspect-page-deploy`, mirrored to `rup-gitlab/r-files/inspect-page`).
> Zero repository clone required.

## 1. Fresh One-Liner Install

### Windows (PowerShell)
```powershell
irm https://raw.githubusercontent.com/karim-california/inspect-page-deploy/main/install.ps1 | iex
```

Bind a default Chrome account email directly on first run:
```powershell
$env:INSPECT_PAGE_EMAIL = "user@example.com"
irm https://raw.githubusercontent.com/karim-california/inspect-page-deploy/main/install.ps1 | iex
```

### macOS / Linux (Bash)
```bash
curl -fsSL https://raw.githubusercontent.com/karim-california/inspect-page-deploy/main/install.sh | bash
```

With email binding:
```bash
INSPECT_PAGE_EMAIL="user@example.com" curl -fsSL https://raw.githubusercontent.com/karim-california/inspect-page-deploy/main/install.sh | bash
```

## 2. Local SQLite Persistence (`install-state.db`)

- **Windows:** `%LOCALAPPDATA%\InspectPage\install-state.db`
- **macOS / Linux:** `~/.local/share/inspect-page/install-state.db`
- Tables: `SavedEmails`, `ChromeProfiles`, `InstallState`, `InstallRuns` (WAL mode).
- Precedence: `--email` -> `--profile-dir` -> saved default in `install-state.db` -> active/Default profile.

## 3. Update, Profile Switching & AI Verification

```text
# Update in place (auto-reuses saved email & profile)
manage-inspect-page.ps1 -Update
manage-inspect-page.sh --update

# Set default email or switch Chrome profile
manage-inspect-page.ps1 -SetEmail "user@example.com"
manage-inspect-page.ps1 -ListProfiles
manage-inspect-page.ps1 -UseProfile "Profile 2"
manage-inspect-page.ps1 -ResetProfile

# Machine-readable JSON status & integrity check
python chrome-installer.py --status --json
python chrome-installer.py --verify --json
```

## 4. Troubleshooting

- Always check `gitmap gitlab status` / `gitmap login status` first (`RCA-07`) when publishing; never abort on expired `glab` tokens while SSH works.
- If a companion SHA-256 checksum fails, abort cleanly and re-run after verifying network proxy/TLS integrity.

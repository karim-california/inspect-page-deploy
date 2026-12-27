#!/usr/bin/env python3
"""Windows Chrome unpacked loader, Update reload, and first-time toolbar pinner (stdlib-only)."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any


def compute_unpacked_extension_id(ext_dir: Path) -> str:
    """Chrome deterministic unpacked extension ID (UTF-16LE SHA-256 on Windows, UTF-8 elsewhere)."""
    raw = str(ext_dir.resolve())
    enc = raw.encode("utf-16le") if sys.platform == "win32" else raw.encode("utf-8")
    digest = hashlib.sha256(enc).hexdigest()[:32]
    return "".join(chr(ord("a") + int(ch, 16)) for ch in digest)


def is_extension_pinned(prof_dir: Path, ext_id: str) -> bool:
    if not ext_id:
        return False
    prefs_p = prof_dir / "Preferences"
    if not prefs_p.is_file():
        return False
    try:
        doc = json.loads(prefs_p.read_text(encoding="utf-8", errors="ignore"))
        pinned = ((doc.get("extensions") or {}).get("pinned_extensions")) or []
        return isinstance(pinned, list) and ext_id in pinned
    except Exception:
        return False


def _run_ps(script: str, timeout_sec: float = 15.0) -> str:
    res = subprocess.run(
        ["powershell", "-NoProfile", "-STA", "-Command", script],
        text=True,
        capture_output=True,
        timeout=timeout_sec,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout).strip()[:300] or f"PowerShell exit {res.returncode}")
    return res.stdout.strip()


def is_chrome_running() -> bool:
    if sys.platform != "win32":
        return False
    try:
        out = _run_ps("if (Get-Process chrome -ErrorAction SilentlyContinue) { 'YES' } else { 'NO' }")
        return out.endswith("YES")
    except Exception:
        return False


def find_chrome_exe(browser_kind: str = "chrome") -> Path | None:
    if sys.platform != "win32":
        return None
    candidates = {
        "chrome": [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ],
        "edge": [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
        "brave": [
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
        ],
    }.get(browser_kind, [])
    for raw in candidates:
        p = Path(raw)
        if p.is_file():
            return p
    return None


def pin_in_preferences_offline(prof_dir: Path, ext_id: str) -> bool:
    """Safely add ext_id to Preferences.extensions.pinned_extensions ONLY when Chrome is closed."""
    if not ext_id or is_chrome_running():
        return False
    prefs_p = prof_dir / "Preferences"
    if not prefs_p.is_file():
        return False
    try:
        doc = json.loads(prefs_p.read_text(encoding="utf-8", errors="ignore"))
        if not isinstance(doc, dict):
            return False
        ext_cfg = doc.setdefault("extensions", {})
        if not isinstance(ext_cfg, dict):
            return False
        pinned = ext_cfg.get("pinned_extensions")
        if not isinstance(pinned, list):
            pinned = []
        if ext_id not in pinned:
            pinned.append(ext_id)
        ext_cfg["pinned_extensions"] = pinned
        tmp = prefs_p.with_suffix(".tmp-ip")
        tmp.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
        tmp.replace(prefs_p)
        return True
    except Exception:
        return False


def _find_window_hwnd(tokens: list[str]) -> int:
    escaped = ",".join("'" + t.replace("'", "''").lower() + "'" for t in tokens if t)
    if not escaped:
        return 0
    script = (
        "Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes;"
        f"$toks=@({escaped});"
        "$root=[System.Windows.Automation.AutomationElement]::RootElement;"
        "$wins=$root.FindAll([System.Windows.Automation.TreeScope]::Children,[System.Windows.Automation.Condition]::TrueCondition);"
        "foreach($w in $wins){"
        "if($w.Current.ClassName -ne 'Chrome_WidgetWin_1'){continue};"
        "$h=$w.Current.NativeWindowHandle;"
        "$n=$w.Current.Name.ToLower();"
        "foreach($t in $toks){if($n.Contains($t)){Write-Output $h; exit 0}}"
        "} Write-Output 0"
    )
    out = _run_ps(script)
    digits = out.splitlines()[-1].strip() if out else "0"
    return int(digits) if digits.isdigit() else 0


def _focus_hwnd(hwnd: int) -> None:
    _run_ps(
        "Add-Type -MemberDefinition '"
        "[DllImport(\"user32.dll\")] public static extern bool ShowWindow(IntPtr h, int c);"
        "[DllImport(\"user32.dll\")] public static extern bool SetForegroundWindow(IntPtr h);"
        "' -Name WFocus -Namespace IPInst;"
        f"$h=[IntPtr]{hwnd}; [IPInst.WFocus]::ShowWindow($h, 9) | Out-Null;"
        "[IPInst.WFocus]::SetForegroundWindow($h) | Out-Null; Start-Sleep -Milliseconds 250;"
    )


def _get_content_rect(hwnd: int) -> tuple[int, int, int, int]:
    script = (
        "Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes;"
        f"$el=[System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{hwnd});"
        "$cond=New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ClassNameProperty,'MultiContentsView');"
        "$mc=$el.FindFirst([System.Windows.Automation.TreeScope]::Descendants,$cond);"
        "if(-not $mc){$r=$el.Current.BoundingRectangle; Write-Output ([int]$r.Left.ToString()+','+([int]$r.Top+120)+','+[int]$r.Right+','+[int]$r.Bottom); exit 0};"
        "$r=$mc.Current.BoundingRectangle;"
        "Write-Output (([int]$r.Left).ToString()+','+[int]$r.Top+','+[int]$r.Right+','+[int]$r.Bottom);"
    )
    parts = [int(p) for p in _run_ps(script).splitlines()[-1].strip().split(",")]
    return parts[0], parts[1], parts[2], parts[3]


def _click_screen(x: int, y: int) -> None:
    _run_ps(
        "Add-Type -MemberDefinition '"
        "[DllImport(\"user32.dll\")] public static extern bool SetCursorPos(int x, int y);"
        "[DllImport(\"user32.dll\")] public static extern void mouse_event(uint f, uint dx, uint dy, uint d, UIntPtr e);"
        "' -Name WMouse -Namespace IPInst;"
        f"[IPInst.WMouse]::SetCursorPos({x},{y})|Out-Null; Start-Sleep -Milliseconds 60;"
        "[IPInst.WMouse]::mouse_event(2,0,0,0,[UIntPtr]::Zero); Start-Sleep -Milliseconds 40;"
        "[IPInst.WMouse]::mouse_event(4,0,0,0,[UIntPtr]::Zero);"
    )


def _escape_sendkeys(raw: str) -> str:
    """Escape WScript.Shell SendKeys metacharacters in filesystem paths."""
    special = set("+^%~()[]{}")
    return "".join(f"{{{ch}}}" if ch in special else ch for ch in raw)


def _submit_folder_picker(ext_dir: Path, timeout_sec: float = 12.0) -> bool:
    escaped = _escape_sendkeys(str(ext_dir.resolve())).replace("'", "''")
    script = (
        f"$ws=New-Object -ComObject WScript.Shell; $dl=[DateTime]::UtcNow.AddSeconds({timeout_sec});"
        "while([DateTime]::UtcNow -lt $dl){"
        "if($ws.AppActivate('Select the extension directory')){Start-Sleep -Milliseconds 250;"
        f"$ws.SendKeys('{escaped}{{ENTER}}'); Start-Sleep -Milliseconds 250;"
        "$ws.SendKeys('{ENTER}'); Write-Output 'OK'; exit 0}"
        "Start-Sleep -Milliseconds 250} Write-Output 'TIMEOUT';"
    )
    return _run_ps(script, timeout_sec=timeout_sec + 5.0).endswith("OK")


def _try_uia_invoke(hwnd: int, label_match: str, is_exact: bool = False) -> bool:
    escaped = label_match.replace("'", "''").lower()
    cond = f"$d.Current.Name.ToLower() -eq '{escaped}'" if is_exact else f"$d.Current.Name.ToLower().Contains('{escaped}')"
    script = (
        "Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes;"
        f"$el=[System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{hwnd});"
        "$all=$el.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition);"
        "foreach($d in $all){"
        f"if({cond}){{$tp=$null;$ip=$null;"
        "if($d.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern,[ref]$tp)){$tp.Toggle();Write-Output 'OK';exit 0};"
        "if($d.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$ip)){$ip.Invoke();Write-Output 'OK';exit 0};"
        "}} Write-Output 'MISS';"
    )
    return _run_ps(script).endswith("OK")


def _is_path_in_profile(prof_dir: Path, ext_dir: Path) -> bool:
    raw_path = str(ext_dir.resolve())
    norm = raw_path.replace("\\", "\\\\")
    for fname in ("Secure Preferences", "Preferences"):
        p = prof_dir / fname
        if not p.is_file():
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        if raw_path in txt or norm in txt:
            return True
    return False


def pin_via_uia(hwnd: int, prof_dir: Path, ext_id: str) -> bool:
    """Open Chrome Extensions puzzle menu and invoke Pin on Inspect Page row."""
    _focus_hwnd(hwnd)
    if not _try_uia_invoke(hwnd, "extensions", is_exact=True):
        return False
    time.sleep(0.55)
    script = (
        "Add-Type -AssemblyName UIAutomationClient; Add-Type -AssemblyName UIAutomationTypes;"
        "$root=[System.Windows.Automation.AutomationElement]::RootElement;"
        "$all=$root.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition);"
        "$foundRow=$false;"
        "foreach($d in $all){"
        "$n=($d.Current.Name|Out-String).Trim().ToLower();"
        "if((-not $n.Contains('unpin')) -and $n.Contains('pin') -and $n.Contains('inspect page')){"
        "$ip=$null; $tp=$null;"
        "if($d.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern,[ref]$tp)){$tp.Toggle();Write-Output 'PINNED';exit 0};"
        "if($d.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$ip)){$ip.Invoke();Write-Output 'PINNED';exit 0};"
        "}} Write-Output 'MISS';"
    )
    ok = _run_ps(script).endswith("PINNED")
    _run_ps("$ws=New-Object -ComObject WScript.Shell; $ws.SendKeys('{ESC}');")
    return ok or is_extension_pinned(prof_dir, ext_id)


def load_and_pin_in_windows_chrome(profile: dict[str, Any], ext_dir: Path, is_already_loaded: bool, is_should_pin: bool) -> dict[str, Any]:
    """Ensure Inspect Page is loaded into the target Chrome profile and pinned on first install."""
    if sys.platform != "win32":
        return {"isOk": False, "isLoaded": is_already_loaded, "isPinned": False, "message": "Automatic browser loading is Windows-only."}
    prof_dir = Path(profile["userDataDir"]) / profile["profileDir"]
    ext_id = compute_unpacked_extension_id(ext_dir)
    if not is_chrome_running() and is_should_pin:
        pin_in_preferences_offline(prof_dir, ext_id)
    exe = find_chrome_exe(str(profile.get("browserKind", "chrome")))
    if not exe:
        return {"isOk": False, "isLoaded": is_already_loaded, "isPinned": is_extension_pinned(prof_dir, ext_id), "extensionId": ext_id, "message": "Chrome executable not found."}
    subprocess.Popen([str(exe), f"--profile-directory={profile['profileDir']}", "--no-first-run", "--no-default-browser-check", "chrome://extensions/"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    hwnd = _find_window_hwnd([str(profile.get("displayName", "")), "extensions", "chrome"])
    if not hwnd:
        return {"isOk": False, "isLoaded": is_already_loaded, "isPinned": is_extension_pinned(prof_dir, ext_id), "extensionId": ext_id, "message": "Could not locate Chrome window."}
    _focus_hwnd(hwnd)
    rect = _get_content_rect(hwnd)
    left, top, right, _bottom = rect
    _run_ps("$ws=New-Object -ComObject WScript.Shell; $ws.SendKeys('{ESC}'); Start-Sleep -Milliseconds 200;")
    if is_already_loaded:
        if not _try_uia_invoke(hwnd, "update", is_exact=True):
            _click_screen(left + 458, top + 104)
        time.sleep(1.8)
    else:
        if not _try_uia_invoke(hwnd, "developer mode"):
            _click_screen(right - 34, top + 28)
            time.sleep(0.35)
        worker = threading.Thread(target=_submit_folder_picker, args=(ext_dir, 12.0), daemon=True)
        worker.start()
        time.sleep(0.25)
        if not _try_uia_invoke(hwnd, "load unpacked"):
            _click_screen(left + 116, top + 104)
        worker.join(timeout=16.0)
        time.sleep(1.0)
    is_loaded = _is_path_in_profile(prof_dir, ext_dir)
    is_pinned = is_extension_pinned(prof_dir, ext_id)
    if is_should_pin and is_loaded and not is_pinned:
        is_pinned = pin_via_uia(hwnd, prof_dir, ext_id)
    return {
        "isOk": is_loaded,
        "isLoaded": is_loaded,
        "isPinned": is_pinned,
        "extensionId": ext_id,
        "message": f"Loaded={is_loaded}, Pinned={is_pinned} in {profile['profileKey']}",
    }

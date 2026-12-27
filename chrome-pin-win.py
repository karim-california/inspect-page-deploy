#!/usr/bin/env python3
"""Windows Chrome unpacked loader, Update reload, and first-time toolbar pinner (stdlib-only)."""

from __future__ import annotations

import ctypes
import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

DIALOG_CLASS = "#32770"
DIALOG_TITLES = ("select the extension", "select folder", "choose folder")
PROC_NAMES = {"chrome": "chrome", "edge": "msedge", "brave": "brave"}
WIN32_FG_DEF = (
    "[DllImport(\"user32.dll\")] public static extern bool ShowWindow(IntPtr h,int c);"
    "[DllImport(\"user32.dll\")] public static extern bool SetForegroundWindow(IntPtr h);"
    "[DllImport(\"user32.dll\")] public static extern IntPtr GetForegroundWindow();"
    "[DllImport(\"user32.dll\")] public static extern uint GetWindowThreadProcessId(IntPtr h,out uint p);"
    "[DllImport(\"kernel32.dll\")] public static extern uint GetCurrentThreadId();"
    "[DllImport(\"user32.dll\")] public static extern bool AttachThreadInput(uint a,uint b,bool f);"
    "[DllImport(\"user32.dll\")] public static extern void keybd_event(byte vk,byte scan,uint f,UIntPtr e);"
)


def compute_unpacked_extension_id(ext_dir: Path) -> str:
    enc = str(ext_dir.resolve()).encode("utf-16le" if sys.platform == "win32" else "utf-8")
    return "".join(chr(ord("a") + int(ch, 16)) for ch in hashlib.sha256(enc).hexdigest()[:32])


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore")) if path.is_file() else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _norm_path(raw: str | Path) -> str:
    try:
        s = str(Path(str(raw).strip()).resolve())
    except OSError:
        s = str(raw).strip()
    norm = s.replace("\\", "/").rstrip("/")
    return norm.lower() if sys.platform == "win32" else norm


def is_extension_pinned(prof_dir: Path, ext_id: str) -> bool:
    pinned = ((_read_json(prof_dir / "Preferences").get("extensions") or {}).get("pinned_extensions")) or []
    return bool(ext_id and isinstance(pinned, list) and ext_id in pinned)


def _is_dev_mode_enabled(prof_dir: Path) -> bool:
    return any(
        bool(((_read_json(prof_dir / f).get("extensions") or {}).get("ui") or {}).get("developer_mode", False))
        for f in ("Secure Preferences", "Preferences")
    )


def _is_ext_id_in_profile(prof_dir: Path, ext_id: str) -> bool:
    if not ext_id:
        return False
    for f in ("Secure Preferences", "Preferences"):
        st = (_read_json(prof_dir / f).get("extensions") or {}).get("settings")
        if isinstance(st, dict) and ext_id in st:
            return True
    return False


def _is_path_in_profile(prof_dir: Path, ext_dir: Path) -> bool:
    want = _norm_path(ext_dir)
    for f in ("Secure Preferences", "Preferences"):
        st = (_read_json(prof_dir / f).get("extensions") or {}).get("settings")
        if isinstance(st, dict) and any(isinstance(m, dict) and m.get("path") and _norm_path(str(m["path"])) == want for m in st.values()):
            return True
    return False


def _run_ps(script: str, timeout_sec: float = 15.0) -> str:
    res = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script], text=True, capture_output=True, timeout=timeout_sec, check=False)
    if res.returncode != 0:
        raise RuntimeError((res.stderr or res.stdout).strip()[:240] or f"PS exit {res.returncode}")
    return res.stdout.strip()


def is_chrome_running() -> bool:
    try:
        return sys.platform == "win32" and _run_ps("if (Get-Process chrome -ErrorAction SilentlyContinue) {'YES'} else {'NO'}").endswith("YES")
    except Exception:
        return False


def find_chrome_exe(browser_kind: str = "chrome") -> Path | None:
    if sys.platform != "win32":
        return None
    mapping = {
        "chrome": [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"],
        "edge": [r"C:\Program Files\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"],
        "brave": [r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"],
    }
    return next((Path(p) for p in mapping.get(browser_kind, mapping["chrome"]) if Path(p).is_file()), None)


def pin_in_preferences_offline(prof_dir: Path, ext_id: str) -> bool:
    prefs_p = prof_dir / "Preferences"
    if not ext_id or is_chrome_running() or not prefs_p.is_file():
        return False
    try:
        doc = _read_json(prefs_p)
        ext_cfg = doc.setdefault("extensions", {})
        pinned = list(ext_cfg.get("pinned_extensions")) if isinstance(ext_cfg.get("pinned_extensions"), list) else []
        if ext_id not in pinned:
            pinned.append(ext_id)
        ext_cfg["pinned_extensions"] = pinned
        tmp = prefs_p.with_suffix(".tmp-ip")
        tmp.write_text(json.dumps(doc, separators=(",", ":")), encoding="utf-8")
        tmp.replace(prefs_p)
        return True
    except Exception:
        return False


def _ps_force_focus_snippet(hwnd: int) -> str:
    return (
        f"Add-Type -MemberDefinition '{WIN32_FG_DEF}' -Name WFF -Namespace IPInst;"
        f"$h=[IntPtr]{hwnd};$fg=[IPInst.WFF]::GetForegroundWindow();$p=0;"
        "$t1=[IPInst.WFF]::GetWindowThreadProcessId($fg,[ref]$p);$t2=[IPInst.WFF]::GetWindowThreadProcessId($h,[ref]$p);$me=[IPInst.WFF]::GetCurrentThreadId();"
        "[IPInst.WFF]::keybd_event(0x12,0,0,[UIntPtr]::Zero);[IPInst.WFF]::keybd_event(0x12,0,2,[UIntPtr]::Zero);"
        "[IPInst.WFF]::AttachThreadInput($me,$t1,$true)|Out-Null;[IPInst.WFF]::AttachThreadInput($me,$t2,$true)|Out-Null;"
        "[IPInst.WFF]::ShowWindow($h,9)|Out-Null;[IPInst.WFF]::SetForegroundWindow($h)|Out-Null;"
        "[IPInst.WFF]::AttachThreadInput($me,$t1,$false)|Out-Null;[IPInst.WFF]::AttachThreadInput($me,$t2,$false)|Out-Null;"
        "Start-Sleep -Milliseconds 220;"
    )


def _list_browser_hwnds(browser_kind: str = "chrome") -> set[int]:
    pname = PROC_NAMES.get(browser_kind, "chrome")
    out = _run_ps(
        f"$pids=@(Get-Process -Name '{pname}' -ErrorAction SilentlyContinue|Select-Object -ExpandProperty Id);"
        "if($pids.Count -eq 0){exit 0};Add-Type -AssemblyName UIAutomationClient;"
        "$wins=[System.Windows.Automation.AutomationElement]::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children,[System.Windows.Automation.Condition]::TrueCondition);"
        "foreach($w in $wins){if($w.Current.ClassName -eq 'Chrome_WidgetWin_1' -and ($pids -contains $w.Current.ProcessId) -and $w.Current.BoundingRectangle.Width -ge 300){Write-Output $w.Current.NativeWindowHandle}}"
    )
    return {int(ln.strip()) for ln in out.splitlines() if ln.strip().isdigit()}


def _find_browser_hwnd(tokens: list[str], browser_kind: str = "chrome") -> int:
    escaped = ",".join("'" + t.replace("'", "''").lower() + "'" for t in tokens if t)
    if not escaped:
        return 0
    pname = PROC_NAMES.get(browser_kind, "chrome")
    script = (
        f"$pids=@(Get-Process -Name '{pname}' -ErrorAction SilentlyContinue|Select-Object -ExpandProperty Id);"
        "if($pids.Count -eq 0){Write-Output 0;exit 0};Add-Type -AssemblyName UIAutomationClient;Add-Type -AssemblyName UIAutomationTypes;"
        f"$toks=@({escaped});$wins=[System.Windows.Automation.AutomationElement]::RootElement.FindAll([System.Windows.Automation.TreeScope]::Children,[System.Windows.Automation.Condition]::TrueCondition);"
        "foreach($w in $wins){if($w.Current.ClassName -ne 'Chrome_WidgetWin_1' -or -not ($pids -contains $w.Current.ProcessId) -or $w.Current.BoundingRectangle.Width -lt 300){continue};"
        "$pane=$w.FindFirst([System.Windows.Automation.TreeScope]::Descendants,(New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ClassNameProperty,'BrowserRootView')));"
        "$lbl=if($pane){$pane.Current.Name.ToLower()}else{$w.Current.Name.ToLower()};"
        "foreach($t in $toks){if($lbl.Contains($t)){Write-Output $w.Current.NativeWindowHandle;exit 0}}} Write-Output 0"
    )
    out = _run_ps(script).splitlines()[-1].strip()
    return int(out) if out.isdigit() else 0


def _get_content_rect(hwnd: int) -> tuple[int, int, int, int]:
    script = (
        "Add-Type -AssemblyName UIAutomationClient;Add-Type -AssemblyName UIAutomationTypes;"
        f"$el=[System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{hwnd});"
        "$mc=$el.FindFirst([System.Windows.Automation.TreeScope]::Descendants,(New-Object System.Windows.Automation.PropertyCondition([System.Windows.Automation.AutomationElement]::ClassNameProperty,'MultiContentsView')));"
        "if(-not $mc){$r=$el.Current.BoundingRectangle;Write-Output (([int]$r.Left).ToString()+','+([int]$r.Top+120)+','+[int]$r.Right+','+[int]$r.Bottom);exit 0};"
        "$r=$mc.Current.BoundingRectangle;Write-Output (([int]$r.Left).ToString()+','+[int]$r.Top+','+[int]$r.Right+','+[int]$r.Bottom);"
    )
    parts = [int(p) for p in _run_ps(script).splitlines()[-1].strip().split(",")]
    return parts[0], parts[1], parts[2], parts[3]


def _click_screen(hwnd: int, x: int, y: int) -> None:
    _run_ps(
        _ps_force_focus_snippet(hwnd)
        + "Add-Type -MemberDefinition '[DllImport(\"user32.dll\")] public static extern bool SetCursorPos(int x,int y);[DllImport(\"user32.dll\")] public static extern void mouse_event(uint f,uint dx,uint dy,uint d,UIntPtr e);' -Name WMouse -Namespace IPInst;"
        f"[IPInst.WMouse]::SetCursorPos({x},{y})|Out-Null;Start-Sleep -Milliseconds 80;[IPInst.WMouse]::mouse_event(2,0,0,0,[UIntPtr]::Zero);Start-Sleep -Milliseconds 40;[IPInst.WMouse]::mouse_event(4,0,0,0,[UIntPtr]::Zero);"
    )


def _try_uia_invoke(hwnd: int, label: str, is_exact: bool = False, only_if_off: bool = False, check_only: bool = False) -> str:
    esc = label.replace("'", "''").lower()
    cond = f"$n -eq '{esc}'" if is_exact else f"$n.Contains('{esc}')"
    off_guard = "if($tp.Current.ToggleState -eq [System.Windows.Automation.ToggleState]::On){Write-Output 'ALREADY_ON';exit 0};" if only_if_off else ""
    act = "Write-Output 'FOUND';exit 0;" if check_only else f"$tp=$null;$ip=$null;if($d.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern,[ref]$tp)){{{off_guard}$tp.Toggle();Write-Output 'OK';exit 0}};if($d.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$ip)){{$ip.Invoke();Write-Output 'OK';exit 0}};"
    script = (
        "Add-Type -AssemblyName UIAutomationClient;Add-Type -AssemblyName UIAutomationTypes;"
        f"$all=[System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{hwnd}).FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition);"
        f"foreach($d in $all){{$n=($d.Current.Name|Out-String).Trim().ToLower();if({cond}){{{act}}}}} Write-Output 'MISS';"
    )
    return _run_ps(script).splitlines()[-1].strip()


def _escape_sendkeys(raw: str) -> str:
    return "".join(f"{{{ch}}}" if ch in "+^%~()[]{}" else ch for ch in raw)


def _find_picker_hwnd() -> int:
    u, found = ctypes.windll.user32, []  # type: ignore[attr-defined]
    proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def _cb(h: int, _lp: int) -> bool:
        if not u.IsWindowVisible(h):
            return True
        cls, title = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(256)
        u.GetClassNameW(h, cls, 64)
        u.GetWindowTextW(h, title, 256)
        if cls.value == DIALOG_CLASS and any(t in title.value.lower() for t in DIALOG_TITLES):
            found.append(h)
            return False
        return True

    u.EnumWindows(proto(_cb), 0)
    return found[0] if found else 0


def _submit_folder_picker_uia(ext_dir: Path, timeout_sec: float = 12.0) -> tuple[bool, str]:
    deadline, dlg = time.monotonic() + timeout_sec, 0
    while time.monotonic() < deadline and not dlg:
        dlg = _find_picker_hwnd() or (time.sleep(0.15) and 0)
    if not dlg:
        return False, "folder-dialog-timeout"
    u = ctypes.windll.user32  # type: ignore[attr-defined]
    path_str = str(ext_dir.resolve())
    edit_h = u.GetDlgItem(dlg, 1152)
    ok_h = u.GetDlgItem(dlg, 1)
    if not edit_h or not ok_h:
        found_edits: list[int] = []
        found_oks: list[int] = []
        proto = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _enum_cb(ch: int, _lp: int) -> bool:
            cls = ctypes.create_unicode_buffer(64)
            txt = ctypes.create_unicode_buffer(128)
            u.GetClassNameW(ch, cls, 64)
            u.GetWindowTextW(ch, txt, 128)
            cid = u.GetDlgCtrlID(ch)
            if cls.value == "Edit" and cid == 1152:
                found_edits.append(ch)
            elif cls.value == "Button" and (cid == 1 or "select folder" in txt.value.lower()):
                found_oks.append(ch)
            return True

        u.EnumChildWindows(dlg, proto(_enum_cb), 0)
        edit_h = edit_h or (found_edits[-1] if found_edits else 0)
        ok_h = ok_h or (found_oks[0] if found_oks else 0)
    if not edit_h or not ok_h:
        return False, f"no-win32-ctrls(edit={edit_h},ok={ok_h})"
    u.SendMessageW(edit_h, 0x000C, 0, path_str)  # WM_SETTEXT
    time.sleep(0.25)
    u.PostMessageW(ok_h, 0x00F5, 0, 0)  # BM_CLICK
    end = time.monotonic() + 7.0
    while time.monotonic() < end:
        if not u.IsWindow(dlg):
            return True, f"win32-ok:{path_str}"
        time.sleep(0.15)
    return False, f"dialog-stayed-open(edit={edit_h},ok={ok_h})"


def _open_extensions_tab_same_ps(hwnd: int) -> None:
    for _ in range(3):
        title = _run_ps(
            _ps_force_focus_snippet(hwnd)
            + "Add-Type -AssemblyName System.Windows.Forms;Add-Type -AssemblyName UIAutomationClient;"
            "[System.Windows.Forms.Clipboard]::SetText('chrome://extensions/');"
            "$ws=New-Object -ComObject WScript.Shell;$ws.SendKeys('{ESC}');Start-Sleep -Milliseconds 120;"
            "$ws.SendKeys('^t');Start-Sleep -Milliseconds 220;$ws.SendKeys('^l');Start-Sleep -Milliseconds 140;"
            "$ws.SendKeys('^v');Start-Sleep -Milliseconds 120;$ws.SendKeys('{ENTER}');Start-Sleep -Milliseconds 1500;"
            f"Write-Output ([System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{hwnd}).Current.Name);"
        )
        if "extensions" in title.lower() and "web store" not in title.lower():
            return
        time.sleep(2.0)


def _is_dev_ready(hwnd: int, prof_dir: Path) -> bool:
    return _is_dev_mode_enabled(prof_dir) or _try_uia_invoke(hwnd, "load unpacked", is_exact=True, check_only=True) == "FOUND"


def _enable_dev_mode(hwnd: int, prof_dir: Path, rect: tuple[int, int, int, int]) -> bool:
    if _is_dev_ready(hwnd, prof_dir):
        return True
    if _try_uia_invoke(hwnd, "developer mode", only_if_off=True) in ("OK", "ALREADY_ON"):
        if any(_is_dev_ready(hwnd, prof_dir) or (time.sleep(0.25) is not None) for _ in range(10)):
            return True
    for x_off in (34, 46, 26):
        _click_screen(hwnd, rect[2] - x_off, rect[1] + 28)
        if any(_is_dev_ready(hwnd, prof_dir) or (time.sleep(0.25) is not None) for _ in range(6)):
            return True
    return _is_dev_ready(hwnd, prof_dir)


def _pin_via_puzzle_menu(hwnd: int, prof_dir: Path, ext_id: str) -> bool:
    _run_ps(_ps_force_focus_snippet(hwnd))
    if _try_uia_invoke(hwnd, "extensions", is_exact=True) not in ("OK", "ALREADY_ON"):
        return False
    time.sleep(0.55)
    script = (
        "Add-Type -AssemblyName UIAutomationClient;Add-Type -AssemblyName UIAutomationTypes;"
        "$all=[System.Windows.Automation.AutomationElement]::RootElement.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition);"
        "foreach($d in $all){$n=($d.Current.Name|Out-String).Trim().ToLower();"
        "if((-not $n.Contains('unpin')) -and $n.Contains('pin') -and $n.Contains('inspect page')){"
        "$ip=$null;$tp=$null;if($d.TryGetCurrentPattern([System.Windows.Automation.TogglePattern]::Pattern,[ref]$tp)){$tp.Toggle();Write-Output 'PINNED';exit 0};"
        "if($d.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$ip)){$ip.Invoke();Write-Output 'PINNED';exit 0};}} Write-Output 'MISS';"
    )
    ok = _run_ps(script).endswith("PINNED")
    _run_ps("$ws=New-Object -ComObject WScript.Shell;$ws.SendKeys('{ESC}');")
    return ok or is_extension_pinned(prof_dir, ext_id)


def load_and_pin_in_windows_chrome(profile: dict[str, Any], ext_dir: Path, is_already_loaded: bool, is_should_pin: bool, user_data_override: str = "", saved_ext_id: str = "") -> dict[str, Any]:
    if sys.platform != "win32":
        return {"isOk": False, "isLoaded": is_already_loaded, "isPinned": False, "message": "Windows-only auto-loader."}
    bkind, prof_dir, ext_id = str(profile.get("browserKind", "chrome")), Path(profile["userDataDir"]) / profile["profileDir"], compute_unpacked_extension_id(ext_dir)
    if not is_chrome_running() and is_should_pin:
        pin_in_preferences_offline(prof_dir, ext_id)
    exe = find_chrome_exe(bkind)
    if not exe:
        return {"isOk": False, "isLoaded": is_already_loaded, "isPinned": is_extension_pinned(prof_dir, ext_id), "extensionId": ext_id, "message": "Chrome executable not found."}
    before, tokens = _list_browser_hwnds(bkind), [str(profile.get("accountEmail", "")), str(profile.get("displayName", "")), str(profile.get("profileDir", ""))]
    hwnd = 0 if user_data_override else _find_browser_hwnd(tokens, bkind)
    is_spawned = False
    if not hwnd and not user_data_override and len(before) == 1:
        hwnd = next(iter(before))
    if not hwnd:
        is_spawned = True
        cmd = [str(exe)] + ([f"--user-data-dir={user_data_override}"] if user_data_override else []) + [f"--profile-directory={profile['profileDir']}", "--no-first-run", "--no-default-browser-check", "chrome://extensions/"]
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end_w = time.monotonic() + 14.0
        while time.monotonic() < end_w and not hwnd:
            time.sleep(0.5)
            new_wins = _list_browser_hwnds(bkind) - before
            hwnd = next(iter(new_wins), 0) if new_wins else (0 if user_data_override else _find_browser_hwnd(tokens, bkind))
    if not hwnd:
        return {"isOk": False, "isLoaded": is_already_loaded, "isPinned": is_extension_pinned(prof_dir, ext_id), "extensionId": ext_id, "message": f"Chrome window not found for {profile['profileKey']}"}
    if is_spawned:
        time.sleep(4.0)
    _open_extensions_tab_same_ps(hwnd)
    rect = _get_content_rect(hwnd)
    if not _enable_dev_mode(hwnd, prof_dir, rect):
        return {"isOk": False, "isLoaded": _is_path_in_profile(prof_dir, ext_dir), "isPinned": is_extension_pinned(prof_dir, ext_id), "extensionId": ext_id, "message": f"Could not enable Developer mode in {profile['profileKey']}"}
    if is_should_pin:
        _try_uia_invoke(hwnd, "pin new extensions to toolbar", only_if_off=True)
    is_present_live = (
        _is_path_in_profile(prof_dir, ext_dir)
        or _is_ext_id_in_profile(prof_dir, ext_id)
        or (bool(saved_ext_id) and _is_ext_id_in_profile(prof_dir, saved_ext_id))
        or _try_uia_invoke(hwnd, ext_id, check_only=True) == "FOUND"
        or (bool(saved_ext_id) and _try_uia_invoke(hwnd, saved_ext_id, check_only=True) == "FOUND")
    )
    action = "refreshed" if (is_already_loaded and is_present_live) or is_present_live else "installed"
    detail = "update-refresh"
    if action == "refreshed":
        # Extension already exists in Chrome — refresh in place via Update, never reinstall!
        if _try_uia_invoke(hwnd, "update", is_exact=True) not in ("OK", "ALREADY_ON"):
            _click_screen(hwnd, rect[0] + 458, rect[1] + 104)
        time.sleep(1.8)
    else:
        outcome: dict[str, str] = {"detail": "not-run"}
        worker = threading.Thread(target=lambda: outcome.update({"detail": str(_submit_folder_picker_uia(ext_dir, 12.0))}), daemon=True)
        worker.start()
        time.sleep(0.25)
        if _try_uia_invoke(hwnd, "load unpacked") not in ("OK", "ALREADY_ON"):
            _click_screen(hwnd, rect[0] + 116, rect[1] + 104)
        worker.join(timeout=18.0)
        detail = outcome["detail"]
    is_loaded = any(
        _is_path_in_profile(prof_dir, ext_dir)
        or _is_ext_id_in_profile(prof_dir, ext_id)
        or _try_uia_invoke(hwnd, ext_id, check_only=True) == "FOUND"
        or (time.sleep(0.5) is not None)
        for _ in range(12)
    )
    is_pinned = any(is_extension_pinned(prof_dir, ext_id) or (time.sleep(0.5) is not None) for _ in range(6))
    if is_should_pin and is_loaded and not is_pinned:
        is_pinned = _pin_via_puzzle_menu(hwnd, prof_dir, ext_id)
    return {"isOk": is_loaded, "isLoaded": is_loaded, "isPinned": is_pinned, "action": action, "extensionId": ext_id, "detail": detail, "message": f"Action={action}, Loaded={is_loaded}, Pinned={is_pinned} in {profile['profileKey']} ({detail})"}

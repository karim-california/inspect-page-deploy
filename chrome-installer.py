#!/usr/bin/env python3
"""Standalone stdlib-only Chrome profile & SQLite state installer for Inspect Page."""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
STATE_DB_NAME = "install-state.db"
UPDATE_SKIP_EXIT = 10


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_install_root(override: str = "") -> Path:
    if override.strip():
        return Path(override).expanduser().resolve()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return (Path(base) / "InspectPage").resolve()
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return (Path(xdg) / "inspect-page").resolve()


def mask_email(raw: str) -> str:
    clean = raw.strip()
    if "@" not in clean:
        return ""
    local, domain = clean.split("@", 1)
    head = local[:2] if len(local) >= 2 else local[:1]
    return f"{head}***@{domain}"


def open_state_db(install_root: Path) -> sqlite3.Connection:
    install_root.mkdir(parents=True, exist_ok=True)
    db_path = install_root / STATE_DB_NAME
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS SavedEmails (
            Email TEXT PRIMARY KEY,
            MaskedEmail TEXT NOT NULL,
            ProfileKey TEXT NOT NULL DEFAULT '',
            Label TEXT NOT NULL DEFAULT '',
            IsDefault INTEGER NOT NULL DEFAULT 0,
            AddedAtUtc TEXT NOT NULL,
            UpdatedAtUtc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS ChromeProfiles (
            ProfileKey TEXT PRIMARY KEY,
            BrowserKind TEXT NOT NULL,
            UserDataDir TEXT NOT NULL,
            ProfileDir TEXT NOT NULL,
            DisplayName TEXT NOT NULL,
            AccountEmail TEXT NOT NULL DEFAULT '',
            MaskedEmail TEXT NOT NULL DEFAULT '',
            IsDevMode INTEGER NOT NULL DEFAULT 0,
            ExtensionId TEXT NOT NULL DEFAULT '',
            UpdatedAtUtc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS InstallState (
            StateKey TEXT PRIMARY KEY,
            InstalledVersion TEXT NOT NULL DEFAULT '',
            InstalledSha256 TEXT NOT NULL DEFAULT '',
            CurrentDir TEXT NOT NULL DEFAULT '',
            DefaultEmail TEXT NOT NULL DEFAULT '',
            DefaultProfileKey TEXT NOT NULL DEFAULT '',
            IsToolbarPinned INTEGER NOT NULL DEFAULT 0,
            IsChromeInstalled INTEGER NOT NULL DEFAULT 0,
            InstalledExtensionId TEXT NOT NULL DEFAULT '',
            LoadedChromeVersion TEXT NOT NULL DEFAULT '',
            LastUpdatedAtUtc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS InstallRuns (
            RunId INTEGER PRIMARY KEY AUTOINCREMENT,
            Action TEXT NOT NULL,
            Version TEXT NOT NULL DEFAULT '',
            ProfileKey TEXT NOT NULL DEFAULT '',
            Status TEXT NOT NULL,
            Message TEXT NOT NULL DEFAULT '',
            CreatedAtUtc TEXT NOT NULL
        );
        """
    )
    for col_ddl in (
        "ALTER TABLE InstallState ADD COLUMN IsToolbarPinned INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE InstallState ADD COLUMN IsChromeInstalled INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE InstallState ADD COLUMN InstalledExtensionId TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE InstallState ADD COLUMN LoadedChromeVersion TEXT NOT NULL DEFAULT ''",
    ):
        try:
            conn.execute(col_ddl)
        except sqlite3.OperationalError:
            pass
    conn.commit()
    return conn


def candidate_user_data_dirs() -> list[tuple[str, Path]]:
    home = Path.home()
    sys_name = platform.system().lower()
    if sys_name == "windows":
        local = Path(os.environ.get("LOCALAPPDATA") or (home / "AppData" / "Local"))
        return [
            ("chrome", local / "Google" / "Chrome" / "User Data"),
            ("edge", local / "Microsoft" / "Edge" / "User Data"),
            ("brave", local / "BraveSoftware" / "Brave-Browser" / "User Data"),
        ]
    if sys_name == "darwin":
        sup = home / "Library" / "Application Support"
        return [
            ("chrome", sup / "Google" / "Chrome"),
            ("edge", sup / "Microsoft Edge"),
            ("brave", sup / "BraveSoftware" / "Brave-Browser"),
        ]
    cfg = home / ".config"
    return [
        ("chrome", cfg / "google-chrome"),
        ("chromium", cfg / "chromium"),
        ("brave", cfg / "BraveSoftware" / "Brave-Browser"),
    ]


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="ignore"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _compute_unpacked_id(ext_path: str) -> str:
    if not ext_path:
        return ""
    import hashlib
    raw = str(Path(ext_path).resolve())
    enc = raw.encode("utf-16le") if os.name == "nt" else raw.encode("utf-8")
    return "".join(chr(ord("a") + int(ch, 16)) for ch in hashlib.sha256(enc).hexdigest()[:32])


def _norm_fs_path(raw: str) -> str:
    try:
        s = str(Path(raw.strip()).resolve())
    except OSError:
        s = raw.strip()
    norm = s.replace("\\", "/").rstrip("/")
    return norm.lower() if os.name == "nt" else norm


def _detect_ext_and_dev_mode(prof_dir: Path, ext_path: str, saved_ext_id: str = "") -> tuple[bool, str]:
    is_dev = False
    ext_id = ""
    want_path = _norm_fs_path(ext_path) if ext_path else ""
    expected_id = _compute_unpacked_id(ext_path) if ext_path else ""
    for fname in ("Secure Preferences", "Preferences"):
        p = prof_dir / fname
        if not p.is_file():
            continue
        doc = _read_json(p)
        ext_cfg = doc.get("extensions") or {}
        if not isinstance(ext_cfg, dict):
            continue
        ui_cfg = ext_cfg.get("ui") or {}
        if isinstance(ui_cfg, dict) and ui_cfg.get("developer_mode"):
            is_dev = True
        settings = ext_cfg.get("settings") or {}
        if not isinstance(settings, dict):
            continue
        for eid, meta in settings.items():
            if not isinstance(meta, dict):
                continue
            mpath = str(meta.get("path", "") or "")
            if want_path and mpath and _norm_fs_path(mpath) == want_path:
                ext_id = str(eid)
                break
        if not ext_id and expected_id and expected_id in settings:
            ext_id = expected_id
        if not ext_id and saved_ext_id and saved_ext_id in settings:
            ext_id = saved_ext_id
    return is_dev, ext_id


def discover_profiles(user_data_override: str = "", ext_path: str = "", saved_ext_id: str = "") -> list[dict[str, Any]]:
    roots = [("chrome", Path(user_data_override))] if user_data_override else candidate_user_data_dirs()
    out: list[dict[str, Any]] = []
    for kind, root in roots:
        if not root.is_dir():
            continue
        local_state = _read_json(root / "Local State")
        prof_meta = (local_state.get("profile") or {}).get("info_cache") or {}
        for dir_name, info in sorted(prof_meta.items()):
            prof_dir = root / dir_name
            if not prof_dir.is_dir():
                continue
            prefs = _read_json(prof_dir / "Preferences")
            accts = prefs.get("account_info") or []
            emails: list[str] = []
            if isinstance(accts, list):
                for entry in accts:
                    if isinstance(entry, dict) and entry.get("email"):
                        em = str(entry["email"]).strip().lower()
                        if em and em not in emails:
                            emails.append(em)
            if isinstance(info, dict) and info.get("user_name"):
                em = str(info["user_name"]).strip().lower()
                if em and em not in emails:
                    emails.append(em)
            email = emails[0] if emails else ""
            display = str((info or {}).get("name") or dir_name)
            is_dev, ext_id = _detect_ext_and_dev_mode(prof_dir, ext_path, saved_ext_id)
            out.append(
                {
                    "profileKey": f"{kind}:{dir_name}",
                    "browserKind": kind,
                    "userDataDir": str(root),
                    "profileDir": dir_name,
                    "displayName": display,
                    "accountEmail": email,
                    "accountEmails": emails,
                    "maskedEmail": mask_email(email),
                    "isDevMode": is_dev,
                    "extensionId": ext_id,
                }
            )
    return out


def sync_profiles_db(conn: sqlite3.Connection, profiles: list[dict[str, Any]]) -> None:
    now = utc_now_iso()
    for p in profiles:
        conn.execute(
            """
            INSERT INTO ChromeProfiles (
                ProfileKey, BrowserKind, UserDataDir, ProfileDir, DisplayName,
                AccountEmail, MaskedEmail, IsDevMode, ExtensionId, UpdatedAtUtc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ProfileKey) DO UPDATE SET
                DisplayName=excluded.DisplayName,
                AccountEmail=excluded.AccountEmail,
                MaskedEmail=excluded.MaskedEmail,
                IsDevMode=excluded.IsDevMode,
                ExtensionId=excluded.ExtensionId,
                UpdatedAtUtc=excluded.UpdatedAtUtc
            """,
            (
                p["profileKey"],
                p["browserKind"],
                p["userDataDir"],
                p["profileDir"],
                p["displayName"],
                p["accountEmail"],
                p["maskedEmail"],
                1 if p["isDevMode"] else 0,
                p["extensionId"],
                now,
            ),
        )
    conn.commit()


def get_install_state(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM InstallState WHERE StateKey='default'").fetchone()
    if not row:
        return {
            "installedVersion": "",
            "installedSha256": "",
            "currentDir": "",
            "defaultEmail": "",
            "defaultProfileKey": "",
            "isToolbarPinned": False,
            "isChromeInstalled": False,
            "installedExtensionId": "",
            "loadedChromeVersion": "",
            "lastUpdatedAtUtc": "",
        }
    keys = row.keys()
    return {
        "installedVersion": row["InstalledVersion"],
        "installedSha256": row["InstalledSha256"],
        "currentDir": row["CurrentDir"],
        "defaultEmail": row["DefaultEmail"],
        "defaultProfileKey": row["DefaultProfileKey"],
        "isToolbarPinned": bool(row["IsToolbarPinned"]) if "IsToolbarPinned" in keys else False,
        "isChromeInstalled": bool(row["IsChromeInstalled"]) if "IsChromeInstalled" in keys else False,
        "installedExtensionId": str(row["InstalledExtensionId"] or "") if "InstalledExtensionId" in keys else "",
        "loadedChromeVersion": str(row["LoadedChromeVersion"] or "") if "LoadedChromeVersion" in keys else "",
        "lastUpdatedAtUtc": row["LastUpdatedAtUtc"],
    }


def upsert_install_state(conn: sqlite3.Connection, **fields: Any) -> None:
    cur = get_install_state(conn)
    merged = {**cur, **{k: v for k, v in fields.items() if v is not None}, "lastUpdatedAtUtc": utc_now_iso()}
    conn.execute(
        """
        INSERT INTO InstallState (
            StateKey, InstalledVersion, InstalledSha256, CurrentDir,
            DefaultEmail, DefaultProfileKey, IsToolbarPinned,
            IsChromeInstalled, InstalledExtensionId, LoadedChromeVersion, LastUpdatedAtUtc
        ) VALUES ('default', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(StateKey) DO UPDATE SET
            InstalledVersion=excluded.InstalledVersion,
            InstalledSha256=excluded.InstalledSha256,
            CurrentDir=excluded.CurrentDir,
            DefaultEmail=excluded.DefaultEmail,
            DefaultProfileKey=excluded.DefaultProfileKey,
            IsToolbarPinned=excluded.IsToolbarPinned,
            IsChromeInstalled=excluded.IsChromeInstalled,
            InstalledExtensionId=excluded.InstalledExtensionId,
            LoadedChromeVersion=excluded.LoadedChromeVersion,
            LastUpdatedAtUtc=excluded.LastUpdatedAtUtc
        """,
        (
            merged["installedVersion"],
            merged["installedSha256"],
            merged["currentDir"],
            merged["defaultEmail"],
            merged["defaultProfileKey"],
            1 if merged["isToolbarPinned"] else 0,
            1 if merged["isChromeInstalled"] else 0,
            merged["installedExtensionId"],
            merged["loadedChromeVersion"],
            merged["lastUpdatedAtUtc"],
        ),
    )
    conn.commit()


def save_default_email(conn: sqlite3.Connection, email: str, profile_key: str, label: str = "") -> None:
    clean = email.strip().lower()
    if not EMAIL_RE.match(clean):
        raise ValueError(f"Invalid email format: {email}")
    now = utc_now_iso()
    conn.execute("UPDATE SavedEmails SET IsDefault=0")
    conn.execute(
        """
        INSERT INTO SavedEmails (Email, MaskedEmail, ProfileKey, Label, IsDefault, AddedAtUtc, UpdatedAtUtc)
        VALUES (?, ?, ?, ?, 1, ?, ?)
        ON CONFLICT(Email) DO UPDATE SET
            MaskedEmail=excluded.MaskedEmail,
            ProfileKey=excluded.ProfileKey,
            Label=excluded.Label,
            IsDefault=1,
            UpdatedAtUtc=excluded.UpdatedAtUtc
        """,
        (clean, mask_email(clean), profile_key, label, now, now),
    )
    upsert_install_state(conn, defaultEmail=clean, defaultProfileKey=profile_key)


def record_run(conn: sqlite3.Connection, action: str, version: str, profile_key: str, status: str, message: str = "") -> None:
    conn.execute(
        "INSERT INTO InstallRuns (Action, Version, ProfileKey, Status, Message, CreatedAtUtc) VALUES (?, ?, ?, ?, ?, ?)",
        (action, version, profile_key, status, message, utc_now_iso()),
    )
    conn.commit()


def _profile_has_email(prof: dict[str, Any], email: str) -> bool:
    target = email.strip().lower()
    if prof.get("accountEmail") == target:
        return True
    extras = prof.get("accountEmails") or []
    return isinstance(extras, list) and target in extras


def resolve_target_profile(
    conn: sqlite3.Connection,
    profiles: list[dict[str, Any]],
    email: str = "",
    profile_dir: str = "",
) -> dict[str, Any] | None:
    if email.strip():
        for p in profiles:
            if _profile_has_email(p, email):
                return p
    if profile_dir.strip():
        want = profile_dir.strip().lower()
        for p in profiles:
            if p["profileDir"].lower() == want or p["profileKey"].lower() == want:
                return p
    state = get_install_state(conn)
    if state["defaultProfileKey"]:
        for p in profiles:
            if p["profileKey"] == state["defaultProfileKey"]:
                return p
    row = conn.execute("SELECT Email FROM SavedEmails WHERE IsDefault=1 LIMIT 1").fetchone()
    if row:
        for p in profiles:
            if _profile_has_email(p, str(row["Email"])):
                return p
    for p in profiles:
        if p["profileDir"] == "Default":
            return p
    return profiles[0] if profiles else None


def _load_win_helper() -> Any | None:
    helper = Path(__file__).resolve().parent / "chrome-pin-win.py"
    if not helper.is_file():
        return None
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("chrome_pin_win", helper)
        if not spec or not spec.loader:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:
        return None


def print_cheatsheet(install_root: Path) -> None:
    wrapper = install_root / "bin" / ("manage-inspect-page.ps1" if os.name == "nt" else "manage-inspect-page.sh")
    print("\nInspect Page Profile & Update Commands:")
    if os.name == "nt":
        print(f"  Update:        & '{wrapper}' -Update")
        print(f"  Set Email:     & '{wrapper}' -SetEmail 'user@example.com'")
        print(f"  List Profiles: & '{wrapper}' -ListProfiles")
        print(f"  Use Profile:   & '{wrapper}' -UseProfile 'Profile 2'")
        print(f"  Reset Profile: & '{wrapper}' -ResetProfile")
        print(f"  AI Status:     & '{wrapper}' -Status -Json")
    else:
        print(f"  Update:        bash '{wrapper}' --update")
        print(f"  Set Email:     bash '{wrapper}' --set-email 'user@example.com'")
        print(f"  List Profiles: bash '{wrapper}' --list-profiles")
        print(f"  Use Profile:   bash '{wrapper}' --use-profile 'Profile 2'")
        print(f"  Reset Profile: bash '{wrapper}' --reset-profile")
        print(f"  AI Status:     bash '{wrapper}' --status --json")


def build_status_payload(conn: sqlite3.Connection, install_root: Path, show_email: bool, is_loaded: bool = False) -> dict[str, Any]:
    state = get_install_state(conn)
    cur_email = state["defaultEmail"]
    return {
        "status": "ok",
        "installedVersion": state["installedVersion"],
        "installedSha256": state["installedSha256"],
        "currentDir": state["currentDir"],
        "defaultProfileKey": state["defaultProfileKey"],
        "defaultMaskedEmail": cur_email if show_email else mask_email(cur_email),
        "isLoadedInChrome": is_loaded,
        "isChromeInstalled": state["isChromeInstalled"] or is_loaded,
        "installedExtensionId": state["installedExtensionId"],
        "loadedChromeVersion": state["loadedChromeVersion"],
        "isToolbarPinned": state["isToolbarPinned"],
        "lastUpdatedAtUtc": state["lastUpdatedAtUtc"],
        "stateDbPath": str(install_root / STATE_DB_NAME),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Standalone Inspect Page Chrome profile installer.")
    ap.add_argument("--install-dir", default="")
    ap.add_argument("--user-data-dir", default="")
    ap.add_argument("--email", default="")
    ap.add_argument("--profile-dir", default="")
    ap.add_argument("--label", default="")
    ap.add_argument("--list-profiles", action="store_true")
    ap.add_argument("--set-email", default="")
    ap.add_argument("--use-profile", default="")
    ap.add_argument("--reset-profile", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--record-install", action="store_true")
    ap.add_argument("--should-update", action="store_true")
    ap.add_argument("--remote-sha256", default="")
    ap.add_argument("--version", default="")
    ap.add_argument("--sha256", default="")
    ap.add_argument("--current-dir", default="")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--load-chrome", action="store_true")
    ap.add_argument("--skip-chrome-check", action="store_true")
    ap.add_argument("--non-interactive", action="store_true")
    ap.add_argument("--show-email", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    root = resolve_install_root(args.install_dir)
    conn = open_state_db(root)
    try:
        state = get_install_state(conn)
        profiles = discover_profiles(args.user_data_dir, args.current_dir or state["currentDir"], state["installedExtensionId"])
        sync_profiles_db(conn, profiles)

        if args.should_update:
            remote = args.remote_sha256.strip().lower()
            is_same = bool(remote and state["installedSha256"] and remote == state["installedSha256"].lower())
            chosen = resolve_target_profile(conn, profiles, email=args.email, profile_dir=args.profile_dir)
            is_in_prefs = bool(chosen and chosen.get("extensionId"))
            is_db_same_prof = bool(chosen and state["isChromeInstalled"] and state["defaultProfileKey"] == chosen["profileKey"])
            is_loaded = is_in_prefs
            is_need_load = not args.skip_chrome_check and bool(chosen) and not is_loaded
            should = args.force or not is_same or is_need_load
            print(json.dumps({
                "shouldUpdate": should,
                "isSameSha": is_same,
                "isLoadedInChrome": is_loaded,
                "isChromeInstalled": is_in_prefs or is_db_same_prof,
                "installedExtensionId": (chosen.get("extensionId") if chosen and chosen.get("extensionId") else state["installedExtensionId"]),
                "isToolbarPinned": state["isToolbarPinned"],
                "recommendedAction": "skip" if (not should) else ("refresh" if (is_in_prefs or is_db_same_prof) else "install"),
                "profileKey": chosen["profileKey"] if chosen else "",
                "installedSha256": state["installedSha256"],
                "remoteSha256": remote,
            }))
            return 0 if should else UPDATE_SKIP_EXIT

        if args.list_profiles:
            sanitized = [
                {k: v for k, v in p.items() if k != "accountEmail" or args.show_email}
                for p in profiles
            ]
            if args.json:
                print(json.dumps({"profiles": sanitized}, indent=2))
            else:
                for idx, p in enumerate(sanitized, 1):
                    mark = "*" if p["profileKey"] == state["defaultProfileKey"] else " "
                    print(f" {mark} [{idx}] {p['profileKey']} | {p['displayName']} | {p['maskedEmail'] or '(no email)'}")
            return 0

        if args.set_email:
            exact = next((p for p in profiles if _profile_has_email(p, args.set_email)), None)
            pkey = exact["profileKey"] if exact else state["defaultProfileKey"]
            try:
                save_default_email(conn, args.set_email, pkey, args.label)
            except ValueError as err:
                print(json.dumps({"status": "error", "error": str(err)}), file=sys.stderr)
                return 2
            record_run(conn, "set-email", state["installedVersion"], pkey, "ok", mask_email(args.set_email))
            payload = build_status_payload(conn, root, args.show_email, is_loaded=bool(exact and exact.get("extensionId")))
            payload["isMatchedProfile"] = exact is not None
            if exact is None:
                payload["warning"] = "No local Chrome profile matched that email; run -ListProfiles and -UseProfile to pick explicitly."
            print(json.dumps(payload, indent=2))
            return 0

        if args.use_profile:
            matched = resolve_target_profile(conn, profiles, profile_dir=args.use_profile)
            if not matched or (matched["profileDir"].lower() != args.use_profile.lower() and matched["profileKey"].lower() != args.use_profile.lower()):
                print(json.dumps({"status": "error", "error": f"Profile not found: {args.use_profile}"}), file=sys.stderr)
                return 2
            upsert_install_state(conn, defaultProfileKey=matched["profileKey"], defaultEmail=matched["accountEmail"])
            record_run(conn, "use-profile", state["installedVersion"], matched["profileKey"], "ok")
            print(json.dumps(build_status_payload(conn, root, args.show_email), indent=2))
            return 0

        if args.reset_profile:
            conn.execute("UPDATE SavedEmails SET IsDefault=0")
            upsert_install_state(conn, defaultEmail="", defaultProfileKey="")
            record_run(conn, "reset-profile", state["installedVersion"], "", "ok")
            print(json.dumps(build_status_payload(conn, root, args.show_email), indent=2))
            return 0

        if args.record_install:
            chosen = resolve_target_profile(conn, profiles, email=args.email, profile_dir=args.profile_dir)
            pkey = chosen["profileKey"] if chosen else state["defaultProfileKey"]
            email_val = (args.email.strip().lower() or (chosen["accountEmail"] if chosen else "") or state["defaultEmail"])
            if email_val and EMAIL_RE.match(email_val):
                save_default_email(conn, email_val, pkey, args.label)
            live_ext_id = str(chosen.get("extensionId") or "") if chosen else ""
            keep_db_installed = bool(state["isChromeInstalled"] and state["defaultProfileKey"] == pkey)
            upsert_install_state(
                conn,
                installedVersion=args.version,
                installedSha256=args.sha256.lower(),
                currentDir=args.current_dir,
                defaultProfileKey=pkey,
                isChromeInstalled=bool(live_ext_id) or keep_db_installed,
                installedExtensionId=live_ext_id or (state["installedExtensionId"] if keep_db_installed else ""),
            )
            record_run(conn, "install", args.version, pkey, "ok")
            if args.json:
                print(json.dumps(build_status_payload(conn, root, args.show_email), indent=2))
            elif not args.quiet:
                print(f"[Inspect Page] Saved state in {root / STATE_DB_NAME} (profile={pkey or 'none'})")
                print_cheatsheet(root)
            return 0

        if args.verify:
            cur_dir = Path(args.current_dir or state["currentDir"])
            m_path = cur_dir / "manifest.json"
            o_path = cur_dir / "offscreen.html"
            m_ok = m_path.is_file() and _read_json(m_path).get("manifest_version") == 3 and _read_json(m_path).get("name") == "Inspect Page"
            qc = conn.execute("PRAGMA quick_check").fetchone()[0]
            ok = bool(m_ok and o_path.is_file() and qc == "ok")
            print(json.dumps({"status": "ok" if ok else "error", "isValid": ok, "manifestOk": m_ok, "offscreenOk": o_path.is_file(), "dbCheck": qc}, indent=2))
            return 0 if ok else 1

        if args.status:
            chosen = resolve_target_profile(conn, profiles, email=args.email, profile_dir=args.profile_dir)
            print(json.dumps(build_status_payload(conn, root, args.show_email, is_loaded=bool(chosen and chosen.get("extensionId"))), indent=2))
            return 0

        if args.load_chrome:
            chosen = resolve_target_profile(conn, profiles, email=args.email, profile_dir=args.profile_dir)
            cur_dir = Path(args.current_dir or state["currentDir"])
            if not chosen or not cur_dir.is_dir():
                print("[Inspect Page] Open chrome://extensions -> Developer mode -> Load unpacked ->", state["currentDir"])
                return 0
            win_mod = _load_win_helper()
            is_already = bool(chosen.get("extensionId")) or bool(state["isChromeInstalled"] and state["defaultProfileKey"] == chosen["profileKey"])
            is_should_pin = not state["isToolbarPinned"]
            if win_mod and os.name == "nt":
                res = win_mod.load_and_pin_in_windows_chrome(
                    chosen,
                    cur_dir,
                    is_already,
                    is_should_pin,
                    user_data_override=args.user_data_dir,
                    saved_ext_id=state["installedExtensionId"],
                )
                is_loaded_now = bool(res.get("isLoaded"))
                resolved_id = str(res.get("extensionId") or state["installedExtensionId"] or "")
                action_kind = "refresh-chrome" if res.get("action") == "refreshed" else "install-chrome"
                upsert_install_state(
                    conn,
                    isToolbarPinned=True if res.get("isPinned") else state["isToolbarPinned"],
                    isChromeInstalled=is_loaded_now,
                    installedExtensionId=resolved_id if is_loaded_now else "",
                    loadedChromeVersion=state["installedVersion"] if is_loaded_now else state["loadedChromeVersion"],
                )
                record_run(conn, action_kind, state["installedVersion"], chosen["profileKey"], "ok" if res.get("isOk") else "warn", str(res.get("message", "")))
                if not args.quiet:
                    print(f"[Inspect Page] Chrome profile sync ({chosen['profileKey']}): {res.get('message')}")
                    if not res.get("isLoaded"):
                        print(f"  1. Open chrome://extensions ({chosen['profileDir']})")
                        print("  2. Enable Developer mode (top-right)")
                        print(f"  3. Click Load unpacked -> {cur_dir}")
                    elif not res.get("isPinned") and is_should_pin:
                        print("  Tip: Click the Extensions puzzle icon -> Pin Inspect Page to the toolbar.")
                return 0
            print("[Inspect Page] Open chrome://extensions -> Developer mode -> Load unpacked ->", cur_dir)
            return 0

        print(json.dumps(build_status_payload(conn, root, args.show_email), indent=2))
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())

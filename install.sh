#!/usr/bin/env bash
# Inspect Page - Chrome MV3 Extension Installer (POSIX Bash SSOT)
if [ -z "${BASH_VERSION:-}" ]; then
  exec bash "$0" "$@"
fi
set -euo pipefail

GITHUB_MIRROR_RAW_BASE="https://raw.githubusercontent.com/karim-california/inspect-page-deploy/main"
GITHUB_MIRROR_RELEASES="https://github.com/karim-california/inspect-page-deploy/releases/download"
R_FILES_RAW_BASE="https://gitlab.com/rup-gitlab/r-files/-/raw/main/inspect-page"
GITHUB_REPO="karim-california/inspect-page-deploy"
MIN_ZIP_BYTES=10240
MAX_ZIP_BYTES=52428800

VERSION="latest"
INSTALL_DIR=""
IN_CURRENT_DIR=0
MANIFEST_URL=""
EMAIL="${INSPECT_PAGE_EMAIL:-}"
PROFILE_DIR="${INSPECT_PAGE_PROFILE_DIR:-}"
FORCE=0
NON_INTERACTIVE=0
SKIP_CHROME_LOAD=0
LOAD_CHROME=0
DRY_RUN=0
QUIET=0
TMP_DIR=""
CRASH_LOG="${TMPDIR:-/tmp}/inspect-page-install-$(date +%Y%m%d%H%M%S)-$$.log"

log() { [ "$QUIET" -eq 1 ] || printf '[Inspect Page] %s\n' "$*"; }
warn() { [ "$QUIET" -eq 1 ] || printf '[Inspect Page] WARN: %s\n' "$*" >&2; }
die() { printf '[Inspect Page] ERROR: %s\n' "$1" >&2; exit "${2:-1}"; }

on_err() {
  local rc=$?
  printf 'Inspect Page install failed (rc=%s) at line %s\n' "$rc" "${BASH_LINENO[0]}" >"$CRASH_LOG" || true
  printf '[Inspect Page] ERROR: crash log written to %s\n' "$CRASH_LOG" >&2
}
cleanup() { [ -n "$TMP_DIR" ] && rm -rf "$TMP_DIR"; }
trap on_err ERR
trap cleanup EXIT

find_python() {
  for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "import sys; sys.exit(0)" >/dev/null 2>&1; then
      echo "$cand"
      return 0
    fi
  done
  return 1
}

parse_args() {
  while [ $# -gt 0 ]; do
    case "$1" in
      --version|-v) VERSION="${2:-}"; shift 2 ;;
      --install-dir|-d) INSTALL_DIR="${2:-}"; shift 2 ;;
      --in-current-dir) IN_CURRENT_DIR=1; shift ;;
      --manifest-url) MANIFEST_URL="${2:-}"; shift 2 ;;
      --email) EMAIL="${2:-}"; shift 2 ;;
      --profile-dir) PROFILE_DIR="${2:-}"; shift 2 ;;
      --force) FORCE=1; shift ;;
      --non-interactive) NON_INTERACTIVE=1; shift ;;
      --skip-chrome-load) SKIP_CHROME_LOAD=1; shift ;;
      --load-chrome) LOAD_CHROME=1; shift ;;
      --dry-run) DRY_RUN=1; shift ;;
      --quiet) QUIET=1; shift ;;
      -h|--help)
        echo "Usage: install.sh [--version latest|vX.Y.Z] [--install-dir path] [--in-current-dir] [--manifest-url url] [--dry-run] [--quiet]"
        exit 0
        ;;
      *) die "Unknown flag: $1" 2 ;;
    esac
  done
}

resolve_ref() {
  if [ -z "$VERSION" ] || [ "$VERSION" = "latest" ]; then
    echo "main"
    return 0
  fi
  local clean="${VERSION#v}"
  clean="${clean#V}"
  echo "v${clean}"
}

is_html_or_challenge() {
  local file="$1"
  head -c 512 "$file" | tr '[:upper:]' '[:lower:]' | grep -Eq '<!doctype|<html|sign_in|just a moment|cf-turnstile'
}

is_zip_magic() {
  local file="$1"
  local py
  py="$(find_python)" || return 1
  "$py" -c 'import sys; b=open(sys.argv[1],"rb").read(4); sys.exit(0 if b==b"PK\x03\x04" else 1)' "$file"
}

fetch_to() {
  local url="$1" out="$2"
  curl -fsSL --connect-timeout 15 --max-time 60 "$url" -o "$out"
}

fetch_manifest() {
  local ref="$1" out="$2"
  if [ -n "$MANIFEST_URL" ]; then
    fetch_to "$MANIFEST_URL" "$out" && ! is_html_or_challenge "$out"
    return $?
  fi
  for url in "${GITHUB_MIRROR_RAW_BASE}/binary-info.json" "https://github.com/karim-california/inspect-page-deploy/releases/latest/download/binary-info.json" "${R_FILES_RAW_BASE}/binary-info.json"; do
    if fetch_to "$url" "$out" 2>/dev/null && ! is_html_or_challenge "$out"; then
      return 0
    fi
    warn "Rejected or failed manifest from $url; trying fallback..."
  done
  return 1
}

resolve_github_fallback() {
  local ref="$1" out="$2" py
  py="$(find_python)" || return 1
  fetch_to "https://api.github.com/repos/${GITHUB_REPO}/releases" "$TMP_DIR/gh.json" || return 1
  "$py" - "$TMP_DIR/gh.json" "$ref" "$out" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
ref = sys.argv[2]
chosen = None
for rel in data:
    tag = str(rel.get("tag_name", ""))
    if (ref == "main" and tag.startswith("ext-v")) or tag in (f"ext-{ref}", ref):
        chosen = rel
        break
if not chosen:
    sys.exit(1)
ver = chosen["tag_name"].removeprefix("ext-v").removeprefix("v")
asset = next((a for a in chosen.get("assets", []) if str(a.get("name", "")).startswith("inspect-page-v")), None)
if not asset:
    sys.exit(1)
json.dump({"version": ver, "assetName": asset["name"], "assetUrl": asset["browser_download_url"], "sha256": ""}, open(sys.argv[3], "w", encoding="utf-8"))
PY
}

compute_sha256() {
  local file="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$file" | awk '{print tolower($1)}'
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$file" | awk '{print tolower($1)}'
  elif command -v openssl >/dev/null 2>&1; then
    openssl dgst -sha256 "$file" | awk '{print tolower($NF)}'
  else
    die "No SHA-256 tool available (need sha256sum, shasum, or openssl)." 4
  fi
}

verify_and_extract() {
  local zip_file="$1" expected_sha="$2" stage="$3" py
  local size
  size="$(wc -c < "$zip_file" | tr -d ' ')"
  if [ "$size" -lt "$MIN_ZIP_BYTES" ] || [ "$size" -gt "$MAX_ZIP_BYTES" ]; then
    rm -f "$zip_file"
    die "Archive size out of range ($size bytes)." 4
  fi
  if ! is_zip_magic "$zip_file"; then
    rm -f "$zip_file"
    die "Archive failed PK\\x03\\x04 header check." 4
  fi
  if [ -n "$expected_sha" ]; then
    local actual
    actual="$(compute_sha256 "$zip_file")"
    if [ "$actual" != "$expected_sha" ]; then
      rm -f "$zip_file"
      die "SHA-256 mismatch (expected $expected_sha, got $actual)." 6
    fi
    log "SHA-256 verified ($actual)"
  fi
  py="$(find_python)" || die "Python is required for safe ZipSlip validation." 5
  mkdir -p "$stage"
  "$py" - "$zip_file" "$stage" <<'PY'
import json, os, pathlib, sys, zipfile
zf_path, stage = sys.argv[1], pathlib.Path(sys.argv[2]).resolve()
with zipfile.ZipFile(zf_path, "r") as zf:
    for info in zf.infolist():
        name = info.filename
        if name.startswith(("/", "\\")) or (len(name) > 1 and name[1] == ":") or ".." in name.replace("\\", "/").split("/"):
            sys.exit(5)
        target = (stage / name).resolve()
        if not str(target).startswith(str(stage) + os.sep) and target != stage:
            sys.exit(5)
    zf.extractall(stage)
m_path = stage / "manifest.json"
o_path = stage / "offscreen.html"
if not m_path.is_file() or not o_path.is_file():
    sys.exit(7)
m = json.loads(m_path.read_text(encoding="utf-8"))
if m.get("manifest_version") != 3 or m.get("name") != "Inspect Page":
    sys.exit(7)
PY
}

copy_clipboard() {
  local text="$1"
  if command -v pbcopy >/dev/null 2>&1; then printf '%s' "$text" | pbcopy || true
  elif command -v wl-copy >/dev/null 2>&1; then printf '%s' "$text" | wl-copy || true
  elif command -v xclip >/dev/null 2>&1; then printf '%s' "$text" | xclip -selection clipboard || true
  fi
}

main() {
  parse_args "$@"
  local ref py
  ref="$(resolve_ref)"
  py="$(find_python)" || die "Python 3 is required." 2
  TMP_DIR="$(mktemp -d)"
  local manifest_file="$TMP_DIR/binary-info.json"
  if ! fetch_manifest "$ref" "$manifest_file"; then
    resolve_github_fallback "$ref" "$manifest_file" || die "Could not resolve release from GitLab or GitHub." 2
  fi
  local meta ver asset asset_url expected_sha
  meta="$("$py" -c 'import json,sys; d=json.load(open(sys.argv[1])); print("\t".join([str(d.get("version","")), str(d.get("assetName","")), str(d.get("assetUrl","")), str(d.get("sha256","")).lower()]))' "$manifest_file")"
  IFS=$'\t' read -r ver asset asset_url expected_sha <<< "$meta"
  [ -n "$ver" ] || die "Manifest missing version field." 2
  [ -n "$asset" ] || asset="inspect-page-v${ver}.zip"

  local target_dir version_dir
  if [ "$IN_CURRENT_DIR" -eq 1 ]; then
    target_dir="$PWD/inspect-page"
    version_dir="$target_dir"
  else
    local base="${INSTALL_DIR:-$HOME/.local/share/inspect-page}"
    version_dir="${base}/v${ver}"
    target_dir="${base}/current"
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '{"status":"ok","isDryRun":true,"version":"%s","target":"%s","assetUrl":"%s"}\n' "$ver" "$target_dir" "$asset_url"
    exit 0
  fi

  local zip_file="$TMP_DIR/$asset"
  local rel_enc="releases%2Fv${ver}%2F${asset}"
  local ok=0
  local urls=("$asset_url")
  if [ -z "$MANIFEST_URL" ]; then
    urls+=("${GITHUB_MIRROR_RAW_BASE}/releases/v${ver}/${asset}" "${GITHUB_MIRROR_RELEASES}/v${ver}/${asset}" "${GITHUB_MIRROR_RAW_BASE}/inspect-page-latest.zip" "${R_FILES_RAW_BASE}/releases/v${ver}/${asset}" "${R_FILES_RAW_BASE}/inspect-page-latest.zip")
  fi
  for url in "${urls[@]}"; do
    [ -n "$url" ] || continue
    if fetch_to "$url" "$zip_file" 2>/dev/null && ! is_html_or_challenge "$zip_file" && is_zip_magic "$zip_file"; then
      ok=1
      break
    fi
    warn "Rejected or failed archive from $url; trying next tier..."
  done
  [ "$ok" -eq 1 ] || die "All archive download tiers failed." 3

  local base_dir="${INSTALL_DIR:-$HOME/.local/share/inspect-page}"
  local bin_dir="${base_dir}/bin"
  mkdir -p "$bin_dir"
  local base_prefix="$GITHUB_MIRROR_RAW_BASE"
  if [ -n "$MANIFEST_URL" ]; then
    base_prefix="${MANIFEST_URL%/binary-info.json*}"
  fi
  for cname in chrome-installer.py manage-inspect-page.sh AI-INSTALL-GUIDE.md; do
    local cdest="${bin_dir}/${cname}"
    local exp_c
    exp_c="$("$py" -c 'import json,sys; d=json.load(open(sys.argv[1])); print(str((d.get("companionChecksums") or {}).get(sys.argv[2],"")).lower())' "$manifest_file" "$cname")"
    if [ -n "$exp_c" ] && [ -f "$cdest" ]; then
      local cur_c
      cur_c="$(compute_sha256 "$cdest")"
      if [ "$cur_c" = "$exp_c" ]; then
        [ "$cname" = "manage-inspect-page.sh" ] && chmod +x "$cdest"
        continue
      fi
    fi
    local c_urls=("${base_prefix}/${cname}")
    if [ -z "$MANIFEST_URL" ]; then
      c_urls=("${GITHUB_MIRROR_RAW_BASE}/${cname}" "${R_FILES_RAW_BASE}/${cname}")
    fi
    for cu in "${c_urls[@]}"; do
      if fetch_to "$cu" "$cdest" 2>/dev/null && ! is_html_or_challenge "$cdest"; then
        break
      fi
    done
    if [ -f "$cdest" ]; then
      if [ -n "$exp_c" ]; then
        local act_c
        act_c="$(compute_sha256 "$cdest")"
        if [ "$act_c" != "$exp_c" ]; then
          rm -f "$cdest"
          die "Companion SHA-256 mismatch for $cname." 6
        fi
      fi
      [ "$cname" = "manage-inspect-page.sh" ] && chmod +x "$cdest"
    fi
  done

  if [ -f "${bin_dir}/chrome-installer.py" ] && [ "$FORCE" -eq 0 ] && [ -n "$expected_sha" ]; then
    local chk_cmd=("$py" "${bin_dir}/chrome-installer.py" "--install-dir" "$base_dir" "--should-update" "--remote-sha256" "$expected_sha" "--current-dir" "$target_dir")
    [ -n "$EMAIL" ] && chk_cmd+=("--email" "$EMAIL")
    [ -n "$PROFILE_DIR" ] && chk_cmd+=("--profile-dir" "$PROFILE_DIR")
    [ "$LOAD_CHROME" -eq 0 ] && chk_cmd+=("--skip-chrome-check")
    if "${chk_cmd[@]}" >/dev/null 2>&1; then
      :
    elif [ $? -eq 10 ]; then
      log "Inspect Page v${ver} already up to date (SHA-256 match)."
      exit 0
    fi
  fi

  local stage="$TMP_DIR/extracted"
  verify_and_extract "$zip_file" "$expected_sha" "$stage"
  mkdir -p "$(dirname "$target_dir")"
  rm -rf "$version_dir"
  mv "$stage" "$version_dir"
  if [ "$IN_CURRENT_DIR" -eq 0 ]; then
    ln -sfn "$version_dir" "$target_dir"
  fi
  if [ -f "${bin_dir}/chrome-installer.py" ]; then
    local rec_cmd=("$py" "${bin_dir}/chrome-installer.py" "--install-dir" "$base_dir" "--record-install" "--version" "$ver" "--sha256" "$expected_sha" "--current-dir" "$target_dir")
    [ -n "$EMAIL" ] && rec_cmd+=("--email" "$EMAIL")
    [ -n "$PROFILE_DIR" ] && rec_cmd+=("--profile-dir" "$PROFILE_DIR")
    [ "$NON_INTERACTIVE" -eq 1 ] && rec_cmd+=("--non-interactive")
    [ "$QUIET" -eq 1 ] && rec_cmd+=("--quiet")
    "${rec_cmd[@]}"
    if [ "$LOAD_CHROME" -eq 1 ] && [ "$SKIP_CHROME_LOAD" -eq 0 ]; then
      "$py" "${bin_dir}/chrome-installer.py" --install-dir "$base_dir" --load-chrome
    fi
  else
    copy_clipboard "$target_dir"
    log "Inspect Page v${ver} installed to: ${target_dir}"
  fi
}

main "$@"

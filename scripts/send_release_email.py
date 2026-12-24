#!/usr/bin/env python3
"""Bump the Flutter build number and email a Play Store release report.

Standard library only (smtplib + email). Reads credentials from ~/.play-release/gmail.env, then `.env` in the
project (current directory), then real environment variables:

    GMAIL_SENDER, GMAIL_APP_PASSWORD, REPORT_RECIPIENT

Typical use:
    python scripts/send_release_email.py --build --screenshots 2
    python scripts/send_release_email.py --dry-run      # preview, no changes
    python scripts/send_release_email.py --no-bump      # resend after a failure

When the report site is set up for the app (see report_site.py: REPORT_SITE_URL
and REPORT_UPLOAD_TOKEN), the full report is published there behind the app's
password and the email is a short notice with the link. --full-email sends the
old full email instead; if publishing fails, the full email is sent anyway.

Store assets are picked up from `store/android/` (PNG only):
    512x512 PNG    -> Play Store app icon
    1024x500 PNG   -> feature graphic
    store/android/phone/*.png -> phone screenshots (ADB captures land here)
    store/android/foldable/*.png -> foldable screenshots
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import mimetypes
import os
import re
import shutil
import smtplib
import ssl
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import NoReturn

# Windows consoles default to cp1252; keep non-ASCII output (→, ×) from crashing.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


# The Flutter project is the current directory (or PLAY_RELEASE_PROJECT).
ROOT = Path(os.environ.get("PLAY_RELEASE_PROJECT") or os.getcwd()).resolve()
# Gmail settings shared by every project; a project .env overrides it.
GLOBAL_ENV = Path.home() / ".play-release" / "gmail.env"
PUBSPEC = ROOT / "pubspec.yaml"
ANDROID_APP = ROOT / "android" / "app"
STORE_DIR = ROOT / "store" / "android"
SCREENSHOT_DIR = STORE_DIR / "phone"
FOLDABLE_DIR = STORE_DIR / "foldable"
AAB_PATH = ROOT / "build" / "app" / "outputs" / "bundle" / "release" / "app-release.aab"
PREVIEW_PATH = ROOT / "build" / "release_report_preview.html"
LISTING_PATH = STORE_DIR / "listing.json"

# Play Console character limits for listing text fields.
PLAY_LIMITS = {
    "app_name": ("App name", 30),
    "short_description": ("Short description", 80),
    "full_description": ("Full description", 4000),
    "release_notes": ("Release notes", 500),
}
LISTING_REQUIRED = ("app_name", "category", "contact_email", "short_description",
                    "full_description")

MB = 1024 * 1024
AAB_LIMIT = 20 * MB
# Gmail rejects messages over 25 MB *after* base64 encoding (~+33%),
# so the raw attachment budget has to stay well below that.
TOTAL_ATTACHMENT_BUDGET = 18 * MB

SMTP_HOST = "smtp.gmail.com"
SMTP_STARTTLS_PORT = 587
SMTP_SSL_PORT = 465
SMTP_TIMEOUT = 30
ADB_SCREENSHOT_PREFIX = "adb_"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #

def info(msg: str) -> None:
    print(f"[release] {msg}")


def fail(msg: str) -> NoReturn:
    print(f"[release] ERROR: {msg}", file=sys.stderr)
    sys.exit(1)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=ROOT, capture_output=True, **kwargs)


def human_size(num_bytes: int) -> str:
    return f"{num_bytes / MB:.1f} MB" if num_bytes >= MB else f"{num_bytes / 1024:.0f} KB"


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def load_env(path: Path) -> dict[str, str]:
    """Minimal .env parser: KEY=VALUE lines, # comments, optional quotes."""
    values: dict[str, str] = {}
    for source in (GLOBAL_ENV, path):
        if not source.exists():
            continue
        for raw in source.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("GMAIL_SENDER", "GMAIL_APP_PASSWORD", "REPORT_RECIPIENT"):
        if os.environ.get(key):
            values[key] = os.environ[key]
    return values


# --------------------------------------------------------------------------- #
# Project metadata
# --------------------------------------------------------------------------- #

def read_package_name() -> str:
    pattern = re.compile(r"""applicationId\s*=?\s*["']([^"']+)["']""")
    for name in ("build.gradle.kts", "build.gradle"):
        gradle = ANDROID_APP / name
        if gradle.exists():
            match = pattern.search(gradle.read_text(encoding="utf-8"))
            if match:
                return match.group(1)
    fail("Could not find applicationId in android/app/build.gradle(.kts).")


def read_app_name() -> str:
    manifest = ANDROID_APP / "src" / "main" / "AndroidManifest.xml"
    if manifest.exists():
        match = re.search(r'android:label="([^"]+)"', manifest.read_text(encoding="utf-8"))
        if match and not match.group(1).startswith("@"):
            return match.group(1)
    match = re.search(r"^name:\s*(\S+)", PUBSPEC.read_text(encoding="utf-8"), re.M)
    return match.group(1) if match else "Flutter app"


def uses_debug_signing() -> bool:
    """True when release builds would fall back to the debug key.

    build.gradle.kts signs with the upload key from android/key.properties (or
    ANDROID_KEYSTORE_PATH in CI) and only falls back to debug when neither exists.
    """
    if os.environ.get("ANDROID_KEYSTORE_PATH"):
        return False
    props = ROOT / "android" / "key.properties"
    if not props.exists():
        return True
    match = re.search(r"^storeFile=(.+)$", props.read_text(encoding="utf-8"), re.M)
    return not (match and (ANDROID_APP / match.group(1).strip()).exists())


# --------------------------------------------------------------------------- #
# Version bump
# --------------------------------------------------------------------------- #

VERSION_RE = re.compile(r"^(version:[ \t]*)(\d+\.\d+\.\d+)(?:\+(\d+))?([ \t]*)(\r?)$", re.M)


@dataclass
class VersionChange:
    previous: str
    new: str

    @property
    def previous_build(self) -> str:
        return self.previous.partition("+")[2] or "0"

    @property
    def new_build(self) -> str:
        return self.new.partition("+")[2]


def bump_build_number(*, write: bool, bump: bool) -> VersionChange:
    # newline="" preserves the file's original line endings on Windows.
    with PUBSPEC.open(encoding="utf-8", newline="") as fh:
        text = fh.read()

    match = VERSION_RE.search(text)
    if not match:
        fail("No `version: x.y.z+n` line found in pubspec.yaml.")

    prefix, name, build, trailing, cr = match.groups()
    current_build = int(build or 0)
    current = f"{name}+{current_build}"

    if not bump:
        # Report the existing bump (used when resending after a failure).
        return VersionChange(previous=f"{name}+{max(current_build - 1, 0)}", new=current)

    new = f"{name}+{current_build + 1}"
    if write:
        updated = text[: match.start()] + f"{prefix}{new}{trailing}{cr}" + text[match.end():]
        with PUBSPEC.open("w", encoding="utf-8", newline="") as fh:
            fh.write(updated)
        info(f"pubspec.yaml version bumped: {current} -> {new}")
    else:
        info(f"[dry-run] would bump version: {current} -> {new}")
    return VersionChange(previous=current, new=new)


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #

def build_app_bundle() -> None:
    flutter = shutil.which("flutter")
    if not flutter:
        fail("`flutter` not found on PATH; cannot build the app bundle.")
    info("Building release app bundle (this can take a few minutes)...")
    result = subprocess.run([flutter, "build", "appbundle", "--release"], cwd=ROOT)
    if result.returncode != 0:
        fail("`flutter build appbundle` failed. pubspec.yaml is already bumped; "
             "fix the build, then rerun with --no-bump.")


# --------------------------------------------------------------------------- #
# ADB screenshots
# --------------------------------------------------------------------------- #

def _sdk_dirs() -> list[Path]:
    dirs: list[Path] = []
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(var):
            dirs.append(Path(os.environ[var]))
    local_props = ROOT / "android" / "local.properties"
    if local_props.exists():
        match = re.search(r"^sdk\.dir=(.+)$", local_props.read_text(encoding="utf-8"), re.M)
        if match:
            dirs.append(Path(match.group(1).strip().replace("\\\\", "\\").replace("\\:", ":")))
    if os.environ.get("LOCALAPPDATA"):
        dirs.append(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk")
    dirs.append(Path.home() / "Library" / "Android" / "sdk")  # macOS default
    dirs.append(Path.home() / "Android" / "Sdk")  # Linux default
    return dirs


def find_adb() -> str | None:
    if found := shutil.which("adb"):
        return found
    exe = "adb.exe" if os.name == "nt" else "adb"
    for sdk in _sdk_dirs():
        candidate = sdk / "platform-tools" / exe
        if candidate.exists():
            return str(candidate)
    return None


def connected_device(adb: str) -> str | None:
    result = run([adb, "devices"], text=True)
    for line in result.stdout.splitlines()[1:]:
        serial, _, state = line.partition("\t")
        if state.strip() == "device":
            return serial.strip()
    return None


def capture_screenshots(package: str, count: int, interval: float) -> list[Path]:
    adb = find_adb()
    if not adb:
        info("adb not found; skipping screenshots.")
        return []
    serial = connected_device(adb)
    if not serial:
        info("No authorised ADB device connected; skipping screenshots.")
        return []

    info(f"Capturing {count} screenshot(s) from device {serial}...")
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    # Replace only the screenshots this script created earlier.
    for old in SCREENSHOT_DIR.glob(f"{ADB_SCREENSHOT_PREFIX}*.png"):
        old.unlink()

    run([adb, "-s", serial, "shell", "monkey", "-p", package,
         "-c", "android.intent.category.LAUNCHER", "1"])
    time.sleep(3)

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    captured: list[Path] = []
    for index in range(1, count + 1):
        if index > 1:
            info(f"  Next screenshot in {interval:.0f}s - change the screen on the phone now.")
            time.sleep(interval)
        result = run([adb, "-s", serial, "exec-out", "screencap", "-p"])
        if result.returncode != 0 or not result.stdout.startswith(PNG_SIGNATURE):
            info(f"  Screenshot {index} failed: {result.stderr.decode(errors='ignore').strip()}")
            continue
        path = SCREENSHOT_DIR / f"{ADB_SCREENSHOT_PREFIX}{stamp}_{index}.png"
        path.write_bytes(result.stdout)
        captured.append(path)
        info(f"  Saved {path.relative_to(ROOT)}")
    return captured


# --------------------------------------------------------------------------- #
# Attachments
# --------------------------------------------------------------------------- #

def png_size(path: Path) -> tuple[int, int] | None:
    with path.open("rb") as fh:
        header = fh.read(24)
    if len(header) < 24 or not header.startswith(PNG_SIGNATURE) or header[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", header[16:24])


@dataclass
class Attachments:
    icon: Path | None = None
    feature_graphic: Path | None = None
    screenshots: list[Path] = field(default_factory=list)
    foldable: list[Path] = field(default_factory=list)
    aab: Path | None = None
    attached: list[tuple[Path, str]] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)


def collect_attachments() -> Attachments:
    found = Attachments()

    if STORE_DIR.exists():
        for png in sorted(STORE_DIR.glob("*.png")):
            size = png_size(png)
            if size == (512, 512) and not found.icon:
                found.icon = png
            elif size == (1024, 500) and not found.feature_graphic:
                found.feature_graphic = png
    if SCREENSHOT_DIR.exists():
        found.screenshots = sorted(p for p in SCREENSHOT_DIR.glob("*.png") if png_size(p))
    if FOLDABLE_DIR.exists():
        found.foldable = sorted(p for p in FOLDABLE_DIR.glob("*.png") if png_size(p))

    candidates: list[tuple[Path, str]] = []
    if found.icon:
        candidates.append((found.icon, "App icon 512x512"))
    if found.feature_graphic:
        candidates.append((found.feature_graphic, "Feature graphic 1024x500"))
    candidates += [(p, "Phone screenshot") for p in found.screenshots]
    candidates += [(p, "Foldable screenshot") for p in found.foldable]

    if AAB_PATH.exists():
        aab_size = AAB_PATH.stat().st_size
        if aab_size < AAB_LIMIT:
            found.aab = AAB_PATH
            candidates.append((AAB_PATH, "Release app bundle"))
        else:
            found.skipped.append((AAB_PATH.name, f"{human_size(aab_size)} exceeds 20 MB limit"))

    used = 0
    for path, label in candidates:
        size = path.stat().st_size
        if used + size > TOTAL_ATTACHMENT_BUDGET:
            found.skipped.append((path.name, f"{human_size(size)} would exceed Gmail's size limit"))
            continue
        used += size
        found.attached.append((path, label))
    return found


# --------------------------------------------------------------------------- #
# Git changelog
# --------------------------------------------------------------------------- #

def git_changelog(limit: int = 20) -> tuple[str, list[str]]:
    if not shutil.which("git"):
        return "git not installed", []
    if run(["git", "rev-parse", "--is-inside-work-tree"]).returncode != 0:
        return "Project is not a git repository", []

    tag_result = run(["git", "describe", "--tags", "--abbrev=0"], text=True)
    tag = tag_result.stdout.strip() if tag_result.returncode == 0 else ""
    revision = [f"{tag}..HEAD"] if tag else ["-n", str(limit)]
    log = run(["git", "log", "--date=short", "--pretty=format:%h  %s  (%an, %ad)", *revision],
              text=True, encoding="utf-8")
    commits = [line for line in log.stdout.splitlines() if line.strip()]
    title = f"Commits since {tag}" if tag else f"Last {len(commits)} commit(s)"
    return title, commits


# --------------------------------------------------------------------------- #
# Store listing
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# Play service account
# --------------------------------------------------------------------------- #

def load_service_account(arg: str | None, listing: dict | None) -> tuple[str, dict | None]:
    """(client_email, key info or None). Sources, first match wins:
    --service-account (an email, or a path to the key JSON), the
    PLAY_SERVICE_ACCOUNT_JSON env var (raw JSON or base64; set in CI), then
    service_account_email in listing.json."""
    if arg and "@" in arg and not Path(arg).exists():
        return arg, None
    if arg:
        try:
            key = json.loads(Path(arg).read_text(encoding="utf-8"))
            return key.get("client_email", ""), key
        except (OSError, ValueError) as exc:
            fail(f"--service-account {arg}: not an email or a readable key JSON ({exc})")
    raw = os.environ.get("PLAY_SERVICE_ACCOUNT_JSON", "").strip()
    if raw:
        try:
            key = json.loads(raw if raw.startswith("{") else base64.b64decode(raw).decode("utf-8"))
            return key.get("client_email", ""), key
        except ValueError:
            info("PLAY_SERVICE_ACCOUNT_JSON isn't valid JSON or base64 JSON; ignoring it.")
    return (listing or {}).get("service_account_email", ""), None


def play_access(key: dict | None, package: str) -> bool | None:
    """True if the service account can open the app in Play, False if Play says
    no (not invited, no access, or app missing), None if it can't be checked
    (no key, or the Google API packages aren't installed)."""
    if not key:
        return None
    try:
        from google.oauth2 import service_account
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError
    except ImportError:
        return None
    try:
        creds = service_account.Credentials.from_service_account_info(
            key, scopes=["https://www.googleapis.com/auth/androidpublisher"])
        edits = build("androidpublisher", "v3", credentials=creds, cache_discovery=False).edits()
        edit_id = edits.insert(packageName=package, body={}).execute()["id"]
        edits.delete(packageName=package, editId=edit_id).execute()
        return True
    except HttpError as exc:
        return False if exc.resp.status in (401, 403, 404) else None
    except Exception:  # network, bad key: report as "couldn't check"
        return None


def load_listing() -> dict | None:
    if not LISTING_PATH.exists():
        return None
    try:
        listing = json.loads(LISTING_PATH.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        fail(f"{LISTING_PATH.relative_to(ROOT)} is not valid JSON: {exc}")
    if not isinstance(listing, dict):
        fail(f"{LISTING_PATH.relative_to(ROOT)} must contain a JSON object.")
    return listing


def listing_issues(listing: dict) -> dict[str, str]:
    """Field -> problem, for missing required fields and Play limit overruns."""
    issues: dict[str, str] = {}
    for key in LISTING_REQUIRED:
        if not str(listing.get(key, "")).strip():
            issues[key] = "missing"
    for key, (label, limit) in PLAY_LIMITS.items():
        length = len(listing.get(key) or "")
        if length > limit:
            issues[key] = f"{label} is {length}/{limit} characters; Play Console will reject it"
    return issues


def listing_consistency_warnings(listing: dict, package: str, app_name: str) -> list[str]:
    warnings = []
    if listing.get("package_name") and listing["package_name"] != package:
        warnings.append(f"listing.json package_name '{listing['package_name']}' does not match "
                        f"applicationId '{package}'.")
    if listing.get("app_name") and app_name.lower() not in listing["app_name"].lower():
        warnings.append(f"listing.json app_name '{listing['app_name']}' does not match the "
                        f"launcher label '{app_name}'.")
    return warnings


# --------------------------------------------------------------------------- #
# Email
# --------------------------------------------------------------------------- #

@dataclass
class Report:
    app_name: str
    package: str
    version: VersionChange
    changelog_title: str
    commits: list[str]
    files: Attachments
    warnings: list[str]
    aab_stale: bool
    listing: dict | None = None
    service_account: str = ""
    # True: already has access to this app; False: Play says it doesn't
    # (add it as a user); None: not checked.
    service_account_access: bool | None = None

    @property
    def service_account_note(self) -> str:
        if not self.service_account:
            return ("not set: use the client_email from the GCP key JSON, "
                    "and add it as a user in Play Console")
        return {True: "already has access to this app; nothing to do",
                False: "NOT added yet: add it in Play Console → Users and permissions → "
                       "Invite new users, with access to this app and release permissions",
                None: "add it in Play Console → Users and permissions if it isn't there yet "
                      "(access to this app + release permissions)"}[self.service_account_access]

    @property
    def issues(self) -> dict[str, str]:
        return listing_issues(self.listing) if self.listing else {}

    def checklist(self) -> list[tuple[bool | None, str]]:
        """(done?, text). None means a manual step that cannot be verified."""
        f = self.files
        listing_ok = None if not self.listing else not (
            set(self.issues) & {"app_name", "category", "contact_email",
                                "short_description", "full_description"})
        notes_ok = None if not self.listing else (
            bool(self.listing.get("release_notes")) and "release_notes" not in self.issues)
        return [
            (f.aab is not None and not self.aab_stale,
             f"Upload app-release.aab with versionCode {self.version.new_build}"),
            (not uses_debug_signing(), "Bundle signed with your upload key (not the debug key)"),
            (f.icon is not None, "512x512 PNG app icon"),
            (f.feature_graphic is not None, "1024x500 feature graphic"),
            (len(f.screenshots) >= 2, f"At least 2 phone screenshots ({len(f.screenshots)} found)"),
            (len(f.foldable) >= 3, f"Foldable screenshots: 1:1, 4:3 unfolded + 10:16 folded ({len(f.foldable)} found)"),
            (notes_ok, "Release notes (\"What's new\") ready, within 500 characters"),
            (listing_ok, "Store listing: title, short + full description, category, contact email"),
            (None if not self.listing else bool(self.listing.get("privacy_policy_url")),
             "Privacy policy URL" + (f": {self.listing['privacy_policy_url']}"
                                     if self.listing and self.listing.get("privacy_policy_url") else "")),
            (self.service_account_access,
             f"Play service account {self.service_account} added as a user in Play Console "
             "(Users and permissions: app access + release permissions)"
             if self.service_account else
             "Add the Play service account (client_email from the GCP key JSON) as a user in "
             "Play Console → Users and permissions"),
            (None, "App content: Data safety, content rating, target audience"),
            (None if not self.listing else bool(self.listing.get("release_track")),
             f"Release track selected: {self.listing['release_track']}"
             if self.listing and self.listing.get("release_track")
             else "Choose track (internal / closed / production)"),
            (None, "Review and roll out"),
        ]


def render_text(r: Report) -> str:
    marks = {True: "[x]", False: "[ ]", None: "[ ]"}
    lines = [
        f"Release report - {r.app_name}",
        "=" * 40,
        f"App name:      {r.app_name}",
        f"Package name:  {r.package}",
        f"Version:       {r.version.previous} -> {r.version.new}",
        f"Build number:  {r.version.previous_build} -> {r.version.new_build}",
        f"Service account: {r.service_account or '(not set)'}",
        f"               {r.service_account_note}",
        "",
    ]
    if r.warnings:
        lines += ["WARNINGS", *[f"  ! {w}" for w in r.warnings], ""]
    lines += listing_text(r)
    lines += ["", r.changelog_title, *([f"  - {c}" for c in r.commits] or ["  (none)"]), ""]
    lines += ["Attachments", *([f"  - {p.name} ({label}, {human_size(p.stat().st_size)})"
                                for p, label in r.files.attached] or ["  (none)"])]
    if r.files.skipped:
        lines += ["Not attached", *[f"  - {name}: {why}" for name, why in r.files.skipped]]
    lines += ["", "Play Console upload checklist",
              *[f"  {marks[done]} {text}" for done, text in r.checklist()]]
    return "\n".join(lines) + "\n"


def _count_label(key: str, text: str) -> str:
    _, limit = PLAY_LIMITS[key]
    over = " - OVER LIMIT" if len(text) > limit else ""
    return f"{len(text)}/{limit} chars{over}"


def listing_text(r: Report) -> list[str]:
    if not r.listing:
        return []
    l = r.listing
    lines = ["", "Store listing (store/android/listing.json)",
             f"  Title:          {l.get('app_name', '')}  ({_count_label('app_name', l.get('app_name', ''))})",
             f"  Category:       {l.get('category', '')}",
             f"  Tags:           {', '.join(l.get('tags') or [])}",
             f"  Contact email:  {l.get('contact_email', '')}",
             f"  Privacy policy: {l.get('privacy_policy_url') or '(not set)'}",
             f"  Release track:  {l.get('release_track') or '(not chosen)'}"]
    for key in ("short_description", "full_description", "release_notes"):
        text = l.get(key) or ""
        lines += ["", f"  {PLAY_LIMITS[key][0]} ({_count_label(key, text)}):",
                  *[f"    {line}" for line in text.splitlines() or ["(empty)"]]]
    return lines


# Email apps strip scripts, so a button in the email itself can't copy. Each
# clipboard icon links to a small copy page (docs/copy.html in the skill repo,
# served by GitHub Pages) with a working Copy button. The value goes in the #
# part of the link, which browsers never send to the server.
# COPY_PAGE_URL overrides where the page lives.
COPY_PAGE_URL = os.environ.get(
    "COPY_PAGE_URL", "https://huzaifak08.github.io/flutter-play-release/copy.html")


def copy_icon(label: str, text: str) -> str:
    """Clipboard icon linking to the copy page for this value."""
    from urllib.parse import urlencode, quote
    link = f"{COPY_PAGE_URL}#{urlencode({'l': label, 'v': text}, quote_via=quote)}"
    return (f'<a href="{html.escape(link)}" title="Copy {html.escape(label)}" '
            f'style="text-decoration:none;font-size:16px">&#128203;</a>')


def copyable(inner_html: str, block: bool = False) -> str:
    """Wrap an already-escaped value so one tap selects all of it."""
    if block:
        return (f'<div style="-webkit-user-select:all;user-select:all;white-space:pre-wrap;'
                f'background:#f9fafb;border:1px solid #e5e7eb;border-radius:8px;'
                f'padding:12px 14px;font-size:14px;line-height:1.5">{inner_html}</div>')
    return (f'<span style="-webkit-user-select:all;user-select:all;background:#f3f4f6;'
            f'border:1px solid #e5e7eb;border-radius:6px;padding:2px 8px">{inner_html}</span>')


def table_row(label: str, value: str, copy: str | None = None, bold: bool = False) -> str:
    """Label | value | copy icon for the text in `copy` (right-aligned; none if empty)."""
    return (f'<tr><td style="padding:6px 16px 6px 0;color:#6b7280;vertical-align:top;'
            f'white-space:nowrap">{html.escape(label)}</td>'
            f'<td style="padding:6px 0;vertical-align:top;{"font-weight:600;" if bold else ""}'
            f'word-break:break-word">{value}</td>'
            f'<td style="padding:6px 0 6px 12px;vertical-align:top;text-align:right;width:24px">'
            f'{copy_icon(label, copy) if copy else ""}</td></tr>')


def listing_html(r: Report, section: str) -> str:
    if not r.listing:
        return ""
    e, l = html.escape, r.listing

    def counter(key: str, text: str) -> str:
        _, limit = PLAY_LIMITS[key]
        color = "#dc2626" if len(text) > limit else "#6b7280"
        return f'<span style="color:{color};font-weight:400;font-size:12px">{len(text)} / {limit}</span>'

    tags = " ".join(f'<span style="display:inline-block;background:#ede9fe;color:#5b21b6;'
                    f'border-radius:999px;padding:2px 10px;margin:2px 4px 2px 0;font-size:12px">'
                    f'{e(t)}</span>' for t in l.get("tags") or [])
    policy_url = l.get("privacy_policy_url") or ""
    # The URL is plain selectable text (tapping a link would open it instead);
    # a small "open" link sits under it.
    privacy = (f'{copyable(e(policy_url))}<br><a href="{e(policy_url)}" '
               f'style="color:#5b21b6;font-size:12px">open</a>' if policy_url else "(not set)")
    email = l.get("contact_email", "")
    track_name = l.get("release_track") or ""
    track = (f'<span style="display:inline-block;background:#dcfce7;color:#166534;'
             f'border-radius:999px;padding:2px 10px;font-size:12px;font-weight:600">'
             f'{e(track_name)}</span>' if track_name else "(not chosen)")
    title = l.get("app_name", "")
    title_cell = copyable("<b>" + e(title) + "</b>") + " &nbsp;" + counter("app_name", title)
    blocks = ""
    for key in ("short_description", "full_description", "release_notes"):
        text = l.get(key) or ""
        blocks += (f'<table style="border-collapse:collapse;width:100%;margin:16px 0 6px"><tr>'
                   f'<td style="font-weight:600;font-size:14px;padding:0">'
                   f'{e(PLAY_LIMITS[key][0])} &nbsp;{counter(key, text)}</td>'
                   f'<td style="text-align:right;padding:0;width:24px">'
                   f'{copy_icon(PLAY_LIMITS[key][0], text) if text else ""}</td></tr></table>'
                   + (copyable(e(text), block=True) if text else
                      '<div style="color:#6b7280;font-size:14px">(empty)</div>'))
    return (f'<h3 {section}>Store listing</h3>'
            f'<table style="border-collapse:collapse;font-size:14px;width:100%">'
            f'{table_row("Title", title_cell, copy=title)}'
            f'{table_row("Category", e(l.get("category", "")))}'
            f'{table_row("Tags", tags or "(none)")}'
            f'{table_row("Contact email", copyable(e(email)) if email else "(not set)", copy=email)}'
            f'{table_row("Privacy policy", privacy, copy=policy_url)}'
            f'{table_row("Release track", track)}'
            f'</table>{blocks}')


def render_html(r: Report) -> str:
    e = html.escape
    icon = {True: ("&#10003;", "#16a34a"), False: ("&#10007;", "#dc2626"), None: ("&#9675;", "#9ca3af")}

    def row(label: str, value: str, copy: str | None = None) -> str:
        return table_row(label, value, copy=copy, bold=True)

    warnings = "".join(
        f'<div style="background:#fef3c7;color:#92400e;padding:10px 14px;border-radius:8px;'
        f'margin:0 0 8px">&#9888; {e(w)}</div>' for w in r.warnings)
    commits = "".join(f'<li style="margin:4px 0"><code>{e(c)}</code></li>' for c in r.commits) \
        or "<li>(none)</li>"
    attached = "".join(f"<li>{e(p.name)} <span style='color:#6b7280'>({e(label)}, "
                       f"{human_size(p.stat().st_size)})</span></li>"
                       for p, label in r.files.attached) or "<li>(none)</li>"
    skipped = ("<p style='margin:12px 0 4px;font-weight:600'>Not attached</p><ul>"
               + "".join(f"<li>{e(n)}: {e(w)}</li>" for n, w in r.files.skipped) + "</ul>"
               ) if r.files.skipped else ""
    checklist = "".join(
        f'<li style="list-style:none;margin:6px 0"><span style="color:{icon[d][1]};'
        f'font-weight:700;display:inline-block;width:20px">{icon[d][0]}</span>{e(t)}</li>'
        for d, t in r.checklist())

    sa_color = {True: "#16a34a", False: "#dc2626", None: "#6b7280"}[r.service_account_access]
    service_account = (
        (f"{copyable('<code>' + e(r.service_account) + '</code>')}<br>"
         if r.service_account else "(not set)<br>")
        + f"<span style='font-weight:{600 if r.service_account_access is False else 400};"
          f"color:{sa_color};font-size:12px'>{e(r.service_account_note)}</span>")

    section = 'style="font-size:15px;margin:28px 0 8px;color:#111827"'
    return f"""<!doctype html>
<html><body style="margin:0;background:#f3f4f6;font-family:Segoe UI,Roboto,Arial,sans-serif;color:#111827">
<div style="max-width:640px;margin:24px auto;background:#ffffff;border-radius:16px;overflow:hidden">
  <div style="background:linear-gradient(135deg,#7c5cff,#22d3ee);background-color:#7c5cff;padding:28px 32px;color:#ffffff">
    <div style="font-size:12px;letter-spacing:2px;opacity:.85">RELEASE REPORT</div>
    <div style="font-size:26px;font-weight:700;margin-top:4px">{e(r.app_name)} {e(r.version.new)}</div>
  </div>
  <div style="padding:24px 32px 32px">
    {warnings}
    <table style="border-collapse:collapse;font-size:14px;width:100%">
      {row("App name", copyable(e(r.app_name)), copy=r.app_name)}
      {row("Package name", copyable(f"<code>{e(r.package)}</code>"), copy=r.package)}
      {row("Version", f"{e(r.version.previous)} &rarr; {copyable(e(r.version.new))}", copy=r.version.new)}
      {row("Build number", f"{e(r.version.previous_build)} &rarr; {e(r.version.new_build)}")}
      {row("Play service account", service_account, copy=r.service_account)}
    </table>
    {listing_html(r, section)}
    <h3 {section}>{e(r.changelog_title)}</h3>
    <ul style="padding-left:18px;font-size:13px;margin:0">{commits}</ul>
    <h3 {section}>Attachments</h3>
    <ul style="padding-left:18px;font-size:14px;margin:0">{attached}</ul>
    {skipped}
    <h3 {section}>Play Console upload checklist</h3>
    <ul style="padding-left:0;font-size:14px;margin:0">{checklist}</ul>
  </div>
</div>
<p style="text-align:center;color:#9ca3af;font-size:12px">Generated {datetime.now():%Y-%m-%d %H:%M}</p>
</body></html>"""


def build_message(r: Report, sender: str, recipient: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = f"[Release] {r.app_name} {r.version.new} ({r.package})"
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(render_text(r))
    msg.add_alternative(render_html(r), subtype="html")
    for path, _ in r.files.attached:
        mime, _ = mimetypes.guess_type(path.name)
        maintype, subtype = (mime or "application/octet-stream").split("/", 1)
        msg.add_attachment(path.read_bytes(), maintype=maintype, subtype=subtype,
                           filename=path.name)
    return msg


# --------------------------------------------------------------------------- #
# Report site: publish the full report, email a short notice with the link
# --------------------------------------------------------------------------- #

def site_files(r: Report) -> list[tuple[Path, str, str, str]]:
    """(path, name on the site, kind, label) for everything the page shows."""
    f = r.files
    out: list[tuple[Path, str, str, str]] = []
    if f.icon:
        out.append((f.icon, "icon.png", "icon", "App icon 512x512"))
    if f.feature_graphic:
        out.append((f.feature_graphic, "feature-graphic.png", "feature", "Feature graphic 1024x500"))
    out += [(p, f"phone-{p.name}", "phone", "Phone screenshot") for p in f.screenshots]
    out += [(p, f"foldable-{p.name}", "foldable", "Foldable screenshot") for p in f.foldable]
    if AAB_PATH.exists() and not r.aab_stale:
        out.append((AAB_PATH, f"{r.app_name.replace(' ', '_')}_{r.version.new}.aab", "aab",
                    "Release app bundle"))
    import report_site
    return [(p, report_site.safe_name(n), k, l) for p, n, k, l in out]


def site_payload(r: Report, files: list[tuple[Path, str, str, str]]) -> dict:
    listing = r.listing or {}
    return {
        "app_name": r.app_name,
        "package": r.package,
        "version_name": r.version.new.split("+")[0],
        "build": r.version.new_build,
        "track": os.environ.get("RELEASE_TRACK") or listing.get("release_track", ""),
        "warnings": r.warnings,
        "service_account": {"email": r.service_account, "access": r.service_account_access,
                            "note": r.service_account_note},
        "listing": listing,
        "limits": {k: list(v) for k, v in PLAY_LIMITS.items()},
        "changelog_title": r.changelog_title,
        "commits": r.commits,
        "checklist": [{"done": d, "text": t} for d, t in r.checklist()],
        "github_release_url": os.environ.get("GITHUB_RELEASE_URL", ""),
        "files": [{"name": n, "kind": k, "label": l} for _, n, k, l in files],
    }


def render_short_text(r: Report, url: str) -> str:
    lines = [f"{r.app_name} {r.version.new} ({r.package})", ""]
    lines += [f"! {w}" for w in r.warnings] + ([""] if r.warnings else [])
    lines += [f"Open the release report: {url}",
              "It has the store listing with copy buttons, graphics, the app bundle and the "
              "Play Console checklist. Use the password you were given for this app.", "",
              f"Play service account: {r.service_account or '(not set)'}",
              f"  {r.service_account_note}"]
    return "\n".join(lines) + "\n"


def render_short_html(r: Report, url: str) -> str:
    e = html.escape
    warnings = "".join(
        f'<div style="background:#fef3c7;color:#92400e;padding:10px 14px;border-radius:8px;'
        f'margin:0 0 8px">&#9888; {e(w)}</div>' for w in r.warnings)
    sa_color = {True: "#16a34a", False: "#dc2626", None: "#6b7280"}[r.service_account_access]
    track = (r.listing or {}).get("release_track") or os.environ.get("RELEASE_TRACK", "")
    return f"""<!doctype html>
<html><body style="margin:0;background:#f3f4f6;font-family:Segoe UI,Roboto,Arial,sans-serif;color:#111827">
<div style="max-width:560px;margin:24px auto;background:#ffffff;border-radius:16px;overflow:hidden">
  <div style="background:linear-gradient(135deg,#7c5cff,#22d3ee);background-color:#7c5cff;padding:28px 32px;color:#ffffff">
    <div style="font-size:12px;letter-spacing:2px;opacity:.85">RELEASE REPORT</div>
    <div style="font-size:26px;font-weight:700;margin-top:4px">{e(r.app_name)} {e(r.version.new)}</div>
    <div style="font-size:13px;opacity:.9;margin-top:4px">{e(r.package)}{(' &middot; ' + e(track)) if track else ''}</div>
  </div>
  <div style="padding:24px 32px 32px;font-size:14px">
    {warnings}
    <p style="margin:0 0 18px">The full report is ready: store listing with copy buttons, graphics,
    the app bundle and the Play Console checklist.</p>
    <a href="{e(url)}" style="display:block;text-align:center;background:#7c5cff;color:#ffffff;
       text-decoration:none;font-weight:600;font-size:16px;padding:14px;border-radius:10px">Open release report</a>
    <p style="color:#6b7280;font-size:12px;margin:10px 0 22px;text-align:center">Use the password you were given for this app.</p>
    <div style="border-top:1px solid #e5e7eb;padding-top:14px">
      <div style="color:#6b7280;font-size:12px">Play service account</div>
      <div><code>{e(r.service_account or '(not set)')}</code></div>
      <div style="color:{sa_color};font-size:12px;margin-top:2px">{e(r.service_account_note)}</div>
    </div>
  </div>
</div>
<p style="text-align:center;color:#9ca3af;font-size:12px">Generated {datetime.now():%Y-%m-%d %H:%M}</p>
</body></html>"""


def build_short_message(r: Report, url: str, sender: str, recipient: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = f"[Release] {r.app_name} {r.version.new} ({r.package})"
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(render_short_text(r, url))
    msg.add_alternative(render_short_html(r, url), subtype="html")
    return msg


def publish_to_site(r: Report) -> str | None:
    """Publish the report; return the release page URL, or None if not set up or it failed."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import report_site
    cfg = report_site.load_config(r.package, ROOT)
    if not (cfg.get("REPORT_SITE_URL") and cfg.get("REPORT_UPLOAD_TOKEN")):
        return None
    files = site_files(r)
    total = sum(p.stat().st_size for p, *_ in files)
    info(f"Publishing the report to {cfg['REPORT_SITE_URL']} ({len(files)} file(s), {human_size(total)})...")
    try:
        res = report_site.publish(cfg, r.version.new, site_payload(r, files),
                                  [(p, n) for p, n, *_ in files])
    except report_site.SiteError as exc:
        info(f"Publishing failed: {exc}")
        r.warnings.append(f"The report site upload failed ({exc}); this email has the full report instead.")
        return None
    info(f"Published: {res.get('release_url') or res.get('url')}")
    return res.get("release_url") or res.get("url")


def _send_starttls(msg: EmailMessage, sender: str, password: str) -> None:
    with smtplib.SMTP(SMTP_HOST, SMTP_STARTTLS_PORT, timeout=SMTP_TIMEOUT) as smtp:
        smtp.ehlo()
        smtp.starttls(context=ssl.create_default_context())
        smtp.ehlo()
        smtp.login(sender, password)
        smtp.send_message(msg)


def _send_ssl(msg: EmailMessage, sender: str, password: str) -> None:
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_SSL_PORT,
                          context=ssl.create_default_context(),
                          timeout=SMTP_TIMEOUT) as smtp:
        smtp.login(sender, password)
        smtp.send_message(msg)


def send(msg: EmailMessage, sender: str, app_password: str) -> None:
    """Send via STARTTLS on 587, falling back to implicit SSL on 465."""
    # Google displays app passwords in groups ("abcd efgh ..."); drop all whitespace.
    password = "".join(app_password.split())
    try:
        try:
            _send_starttls(msg, sender, password)
            info(f"Delivered via {SMTP_HOST}:{SMTP_STARTTLS_PORT} (STARTTLS).")
        except smtplib.SMTPAuthenticationError:
            raise  # Same credentials would fail on 465 too.
        except (smtplib.SMTPException, OSError) as exc:
            info(f"Port {SMTP_STARTTLS_PORT} failed ({exc}); retrying on {SMTP_SSL_PORT} (SSL)...")
            _send_ssl(msg, sender, password)
            info(f"Delivered via {SMTP_HOST}:{SMTP_SSL_PORT} (SSL).")
    except smtplib.SMTPAuthenticationError:
        fail("Gmail rejected the login. Check GMAIL_SENDER / GMAIL_APP_PASSWORD in .env "
             "(must be an App Password, with 2-Step Verification enabled).")
    except (smtplib.SMTPException, OSError) as exc:
        fail(f"Sending failed on both ports: {exc}")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--build", action="store_true",
                   help="run `flutter build appbundle --release` after bumping")
    p.add_argument("--screenshots", type=int, default=0, metavar="N",
                   help="capture N screenshots from a connected ADB device")
    p.add_argument("--interval", type=float, default=4.0,
                   help="seconds between screenshots (default 4)")
    p.add_argument("--no-bump", action="store_true",
                   help="do not bump; report the current version (use to resend)")
    p.add_argument("--to", metavar="EMAIL[,EMAIL]",
                   help="override REPORT_RECIPIENT, e.g. to also send to the client")
    p.add_argument("--service-account", metavar="EMAIL|KEY.json",
                   help="Play service account: its email, or the key JSON (then the email is read "
                        "from it and its access to the app is checked). Default: the "
                        "PLAY_SERVICE_ACCOUNT_JSON env var (CI), then service_account_email in "
                        "store/android/listing.json")
    p.add_argument("--publish-only", action="store_true",
                   help="publish to the report site and send no email (no Gmail settings needed)")
    p.add_argument("--full-email", action="store_true",
                   help="send the full report with attachments, even when the report site is set up")
    p.add_argument("--dry-run", action="store_true",
                   help="change nothing, send nothing; write an HTML preview instead")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    env = load_env(ROOT / ".env")
    if args.to:
        env["REPORT_RECIPIENT"] = args.to
    missing = [k for k in ("GMAIL_SENDER", "GMAIL_APP_PASSWORD", "REPORT_RECIPIENT") if not env.get(k)]
    if missing and not args.dry_run and not args.publish_only:
        fail(f"Missing in .env: {', '.join(missing)}")

    package = read_package_name()
    app_name = read_app_name()
    version = bump_build_number(write=not args.dry_run, bump=not args.no_bump)

    warnings: list[str] = []
    aab_stale = False
    if args.build and not args.dry_run:
        build_app_bundle()
    elif AAB_PATH.exists() and not args.no_bump:
        aab_stale = True
        warnings.append(f"The attached bundle was built before this bump (build "
                        f"{version.previous_build}). Rebuild before uploading.")
    if uses_debug_signing():
        warnings.append("Release builds are signed with the DEBUG key. Play Console will reject "
                        "this bundle - configure an upload keystore in android/app/build.gradle.kts.")

    if args.screenshots > 0:
        capture_screenshots(package, args.screenshots, args.interval)

    listing = load_listing()
    if listing:
        warnings += listing_consistency_warnings(listing, package, app_name)
        warnings += [f"Store listing: {problem}" if problem != "missing"
                     else f"Store listing: '{key}' is missing"
                     for key, problem in listing_issues(listing).items()]

    sa_email, sa_key = load_service_account(args.service_account, listing)
    sa_access = play_access(sa_key, package)
    if sa_access is False:
        warnings.append(f"The Play service account {sa_email} has no access to {package} yet. "
                        "Add it as a user in Play Console → Users and permissions.")

    title, commits = git_changelog()
    report = Report(app_name, package, version, title, commits, collect_attachments(),
                    warnings, aab_stale, listing, sa_email, sa_access)

    if args.dry_run:
        PREVIEW_PATH.parent.mkdir(parents=True, exist_ok=True)
        PREVIEW_PATH.write_text(render_html(report), encoding="utf-8")
        print(render_text(report))
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import report_site
        cfg = report_site.load_config(package, ROOT)
        if cfg.get("REPORT_SITE_URL") and cfg.get("REPORT_UPLOAD_TOKEN") and not args.full_email:
            files = site_files(report)
            info(f"[dry-run] Would publish {len(files)} file(s) to {cfg['REPORT_SITE_URL']} "
                 "and email a short notice with the link.")
        info(f"[dry-run] Nothing sent. HTML preview: {PREVIEW_PATH}")
        return

    if args.publish_only:
        page = publish_to_site(report)
        if not page:
            fail("Not published: the report site isn't set up for this app, or the upload failed.")
        return
    page = None if args.full_email else publish_to_site(report)
    if page:
        message = build_short_message(report, page, env["GMAIL_SENDER"], env["REPORT_RECIPIENT"])
        info(f"Sending the short report email with the link to {env['REPORT_RECIPIENT']}...")
    else:
        message = build_message(report, env["GMAIL_SENDER"], env["REPORT_RECIPIENT"])
        info(f"Sending report to {env['REPORT_RECIPIENT']} with "
             f"{len(report.files.attached)} attachment(s)...")
    send(message, env["GMAIL_SENDER"], env["GMAIL_APP_PASSWORD"])
    info(f"Sent. Version {version.previous} -> {version.new}.")


if __name__ == "__main__":
    main()

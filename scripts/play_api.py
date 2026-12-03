#!/usr/bin/env python3
"""Google Play Developer API helper.

    python play_api.py check   <project_dir> [service-account.json]
    python play_api.py status  <project_dir> [service-account.json]
    python play_api.py upload  <project_dir> [service-account.json] [--dry-run]
    python play_api.py promote <project_dir> [service-account.json] --from alpha --to production [--dry-run]

The key is the JSON file, or (in CI) the PLAY_SERVICE_ACCOUNT_JSON environment
variable holding the JSON itself or its base64. install_ci.py copies this file
to tool/release/play_api.py so the release workflow can use it.

check   Confirms the service account can open an edit for the app. Prints a
        FIX: line naming the exact step when it can't (API disabled, app missing,
        no permission, first bundle not uploaded yet). Exit code 0 = ready.
status  Same as check, plus every track's releases and the listing title.
promote Copies the newest rolled-out release on --from to --to, with its
        release notes, as a full rollout. No rebuild.
upload  Uploads the en-US listing from store/android/listing.json (app_name,
        short_description, full_description, contact_email, optional website),
        plus icon-512.png, feature-graphic.png and phone/*.png. Everything goes
        in a single edit, so either all of it changes or none of it does. Foldable
        screenshots have no API image type; they're uploaded by hand.

The package name is read from android/app/build.gradle(.kts).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from pathlib import Path

# Windows consoles default to cp1252; keep non-ASCII output (→, ×) from crashing.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


try:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
    from googleapiclient.http import MediaFileUpload
except ImportError:
    sys.exit("Missing Python packages. Install with:\n"
             "  python -m pip install google-api-python-client google-auth")

LANG = "en-US"
LIMITS = {"app_name": 30, "short_description": 80, "full_description": 4000}


def package_of(root: Path) -> str:
    for n in ("build.gradle.kts", "build.gradle"):
        g = root / "android/app" / n
        if g.exists():
            m = re.search(r"""applicationId\s*=?\s*["']([^"']+)["']""", g.read_text(encoding="utf-8"))
            if m:
                return m.group(1)
    sys.exit("applicationId not found")


def load_key(key: str | None) -> dict:
    if key:
        return json.loads(Path(key).read_text(encoding="utf-8"))
    raw = os.environ.get("PLAY_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        sys.exit("No service account key: pass the JSON file, or set PLAY_SERVICE_ACCOUNT_JSON")
    if not raw.startswith("{"):
        raw = base64.b64decode(raw).decode("utf-8")
    return json.loads(raw)


def service(key: str | None):
    info = load_key(key)
    print(f"service account: {info.get('client_email')}  (project {info.get('project_id')})")
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/androidpublisher"])
    return build("androidpublisher", "v3", credentials=creds, cache_discovery=False), info


def explain(err: HttpError, pkg: str, info: dict) -> str:
    reason = err._get_reason() or ""
    status = err.resp.status
    email = info.get("client_email")
    if "has not been used in project" in reason or "is disabled" in reason:
        m = re.search(r"https://console\.developers\.google\.com/\S+", reason)
        link = m.group(0).rstrip(".") if m else "Google Cloud Console → APIs & Services"
        return (f"The Google Play Android Developer API is disabled in this Google Cloud project. "
                f"Enable it here, wait 2-5 minutes, then retry: {link}")
    if status == 404 or "Package not found" in reason:
        return (f"Google can't see {pkg} for {email}. Check, in this order: (1) the app exists in "
                f"Play Console with package {pkg}; (2) the first .aab was uploaded BY HAND "
                f"(Testing → Internal testing → Create release); (3) {email} is invited under "
                f"Users and permissions with access to this app and release permissions. "
                f"Invites can take a few minutes to apply.")
    if status in (401, 403):
        return (f"{email} doesn't have permission for {pkg}. In Play Console → Users and "
                f"permissions, invite it (or edit it) and grant this app: View app information, "
                f"Edit store listing, Release to testing tracks (and Release to production).")
    return f"HTTP {status}: {reason}"


TRACK_NAMES = {"internal": "internal testing", "alpha": "closed testing",
               "beta": "open testing", "production": "production"}


def check(root: Path, key: str | None, verbose: bool = False) -> int:
    pkg = package_of(root)
    svc, info = service(key)
    edits = svc.edits()
    title = None
    try:
        eid = edits.insert(packageName=pkg, body={}).execute()["id"]
        tracks = edits.tracks().list(packageName=pkg, editId=eid).execute().get("tracks", [])
        if verbose:
            try:
                title = edits.listings().get(packageName=pkg, editId=eid,
                                             language=LANG).execute().get("title")
            except HttpError:
                title = None
        edits.delete(packageName=pkg, editId=eid).execute()
    except HttpError as e:
        print("NOT READY")
        print("FIX:", explain(e, pkg, info))
        return 1
    print(f"READY: API access to {pkg} works")
    if verbose and title:
        print(f"  listing title ({LANG}): {title}")
    for t in tracks:
        releases = t.get("releases", [])
        if not releases and not verbose:
            continue
        name = TRACK_NAMES.get(t["track"], t["track"])
        if not releases:
            print(f"  {t['track']} ({name}): no releases")
        for r in releases:
            extra = f", {float(r['userFraction']):.0%} of users" if r.get("userFraction") else ""
            print(f"  {t['track']} ({name}): {r.get('name', '?')} [{r.get('status')}{extra}] "
                  f"versionCodes={r.get('versionCodes')}")
    return 0


def promote(root: Path, key: str | None, src: str, dst: str, dry_run: bool) -> int:
    pkg = package_of(root)
    svc, info = service(key)
    edits = svc.edits()
    try:
        eid = edits.insert(packageName=pkg, body={}).execute()["id"]
    except HttpError as e:
        print("FIX:", explain(e, pkg, info))
        return 1
    kw = dict(packageName=pkg, editId=eid)
    try:
        track = edits.tracks().get(**kw, track=src).execute()
        live = [r for r in track.get("releases", [])
                if r.get("versionCodes") and r.get("status") in ("completed", "inProgress")]
        if not live:
            print(f"Nothing to promote: {src} has no rolled-out release.")
            edits.delete(**kw).execute()
            return 1
        rel = max(live, key=lambda r: max(int(c) for c in r["versionCodes"]))
        new = {"name": rel.get("name"), "versionCodes": rel["versionCodes"], "status": "completed"}
        if rel.get("releaseNotes"):
            new["releaseNotes"] = rel["releaseNotes"]
        edits.tracks().update(**kw, track=dst, body={"track": dst, "releases": [new]}).execute()
        what = f"{new['name']} (versionCodes {new['versionCodes']}) from {src} to {dst}"
        if dry_run:
            edits.validate(**kw).execute()
            edits.delete(**kw).execute()
            print(f"dry run OK: would promote {what}")
        else:
            edits.commit(**kw).execute()
            print(f"promoted {what} (full rollout; Google may review it first)")
        return 0
    except HttpError as e:
        print("Play API error:", explain(e, pkg, info), file=sys.stderr)
        try:
            edits.delete(**kw).execute()
        except HttpError:
            pass
        return 1


def upload(root: Path, key: str | None, dry_run: bool) -> int:
    pkg = package_of(root)
    store = root / "store/android"
    listing = json.loads((store / "listing.json").read_text(encoding="utf-8"))
    for field, limit in LIMITS.items():
        if len(listing.get(field, "")) > limit:
            sys.exit(f"listing.json {field} is over {limit} characters")
    if not listing.get("contact_email"):
        sys.exit("listing.json contact_email is required")

    svc, info = service(key)
    edits = svc.edits()
    try:
        eid = edits.insert(packageName=pkg, body={}).execute()["id"]
    except HttpError as e:
        print("FIX:", explain(e, pkg, info))
        return 1
    kw = dict(packageName=pkg, editId=eid)
    try:
        details = {"defaultLanguage": LANG, "contactEmail": listing["contact_email"]}
        if listing.get("website"):
            details["contactWebsite"] = listing["website"]
        edits.details().patch(**kw, body=details).execute()
        print("details: contact email + default language")

        edits.listings().update(**kw, language=LANG, body={
            "language": LANG,
            "title": listing["app_name"],
            "shortDescription": listing["short_description"],
            "fullDescription": listing["full_description"],
        }).execute()
        print("listing text: updated")

        images = {
            "icon": [store / "icon-512.png"],
            "featureGraphic": [store / "feature-graphic.png"],
            "phoneScreenshots": sorted((store / "phone").glob("*.png")),
        }
        for kind, files in images.items():
            files = [f for f in files if f.exists()]
            if not files:
                continue
            edits.images().deleteall(**kw, language=LANG, imageType=kind).execute()
            for f in files:
                edits.images().upload(**kw, language=LANG, imageType=kind,
                                      media_body=MediaFileUpload(str(f), mimetype="image/png")).execute()
            print(f"{kind}: {len(files)} uploaded")

        if dry_run:
            edits.validate(**kw).execute()
            edits.delete(**kw).execute()
            print("dry run OK: edit validated and discarded")
        else:
            edits.commit(**kw).execute()
            print("committed: listing is live in Play Console")
        fold = sorted((store / "foldable").glob("*.png"))
        if fold:
            print(f"manual: upload {len(fold)} foldable screenshots from store/android/foldable/ "
                  f"(Main store listing → Foldable screenshots); the API has no slot for them")
        return 0
    except HttpError as e:
        print("Play API error:", explain(e, pkg, info), file=sys.stderr)
        try:
            edits.delete(**kw).execute()
        except HttpError:
            pass
        return 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["check", "status", "upload", "promote"])
    ap.add_argument("project")
    ap.add_argument("key", nargs="?", help="service account JSON (default: $PLAY_SERVICE_ACCOUNT_JSON)")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--from", dest="src", choices=["internal", "alpha", "beta"])
    ap.add_argument("--to", dest="dst", choices=["alpha", "beta", "production"])
    a = ap.parse_args()
    root = Path(a.project).resolve()
    if a.command == "promote":
        if not (a.src and a.dst) or a.src == a.dst:
            ap.error("promote needs --from and --to (different tracks)")
        sys.exit(promote(root, a.key, a.src, a.dst, a.dry_run))
    if a.command in ("check", "status"):
        sys.exit(check(root, a.key, verbose=a.command == "status"))
    sys.exit(upload(root, a.key, a.dry_run))


if __name__ == "__main__":
    main()

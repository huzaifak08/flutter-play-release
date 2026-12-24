#!/usr/bin/env python3
"""Set the GitHub Actions secrets the release workflow needs.

    GITHUB_TOKEN=<token> python set_github_secrets.py <project_dir> <service-account.json>
        [--report-to a@x.com,b@y.com] [--no-email]

Token: a fine-grained personal access token for the repo with
"Secrets: Read and write" (or a classic token with `repo`). If GITHUB_TOKEN
isn't set, it tries `gh auth token`.

Sets: ANDROID_KEYSTORE_BASE64, ANDROID_KEYSTORE_PASSWORD, ANDROID_KEY_ALIAS,
ANDROID_KEY_PASSWORD (from android/key.properties + the keystore it names) and
PLAY_SERVICE_ACCOUNT_JSON. If ~/.play-release/gmail.env exists it also sets
GMAIL_SENDER, GMAIL_APP_PASSWORD and REPORT_RECIPIENT (or --report-to), so CI
emails the release report. Values are encrypted locally with the repo's public
key (libsodium sealed box) before they're sent, and never printed.

Needs: python -m pip install pynacl requests
"""
from __future__ import annotations

import argparse
import base64
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Windows consoles default to cp1252; keep non-ASCII output (→, ×) from crashing.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


try:
    import requests
    from nacl import encoding, public
except ImportError:
    sys.exit("Missing packages. Install with:  python -m pip install pynacl requests")


def repo_slug(root: Path) -> str:
    url = subprocess.run(["git", "-C", str(root), "remote", "get-url", "origin"],
                         capture_output=True, text=True).stdout.strip()
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?$", url)
    if not m:
        sys.exit(f"origin isn't a GitHub repo: {url!r}")
    return m.group(1)


def token() -> str:
    t = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not t and shutil.which("gh"):
        t = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True).stdout.strip()
    if not t:
        sys.exit("No GitHub token. Set GITHUB_TOKEN (fine-grained token with "
                 "'Secrets: Read and write' on this repo).")
    return t


def read_props(root: Path) -> dict[str, str]:
    p = root / "android/key.properties"
    if not p.exists():
        sys.exit("android/key.properties not found; run setup_signing.py first")
    props = {}
    for line in p.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            props[k.strip()] = v.strip()
    return props


def gmail_values(report_to: str | None) -> dict[str, str]:
    env = Path.home() / ".play-release" / "gmail.env"
    if not env.exists():
        return {}
    vals = {}
    for raw in env.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    if report_to:
        vals["REPORT_RECIPIENT"] = report_to
    keys = ("GMAIL_SENDER", "GMAIL_APP_PASSWORD", "REPORT_RECIPIENT")
    if not all(vals.get(k) for k in keys):
        print(f"note: {env} is incomplete; skipping the email secrets")
        return {}
    return {k: vals[k] for k in keys}


def site_values(package: str) -> dict[str, str]:
    """REPORT_SITE_URL + REPORT_UPLOAD_TOKEN from the vault (report_site.py add-app)."""
    env = Path.home() / "play-release-vault" / package / "report-site.env"
    if not env.exists():
        return {}
    vals = {}
    for raw in env.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            vals[k.strip()] = v.strip().strip('"').strip("'")
    keys = ("REPORT_SITE_URL", "REPORT_UPLOAD_TOKEN")
    return {k: vals[k] for k in keys} if all(vals.get(k) for k in keys) else {}


def read_package(root: Path) -> str:
    import re
    for name in ("build.gradle.kts", "build.gradle"):
        f = root / "android/app" / name
        if f.exists():
            m = re.search(r'applicationId\s*=?\s*["\']([^"\']+)', f.read_text(encoding="utf-8"))
            if m:
                return m.group(1)
    return ""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project")
    ap.add_argument("key_json")
    ap.add_argument("--report-to", help="REPORT_RECIPIENT for CI emails (comma-separated)")
    ap.add_argument("--no-email", action="store_true", help="don't set the Gmail secrets")
    a = ap.parse_args()
    root, key_json = Path(a.project).resolve(), Path(a.key_json)
    props = read_props(root)
    keystore = root / "android/app" / props["storeFile"]
    if not keystore.exists():
        sys.exit(f"keystore {keystore} not found")

    values = {
        "ANDROID_KEYSTORE_BASE64": base64.b64encode(keystore.read_bytes()).decode(),
        "ANDROID_KEYSTORE_PASSWORD": props["storePassword"],
        "ANDROID_KEY_ALIAS": props["keyAlias"],
        "ANDROID_KEY_PASSWORD": props["keyPassword"],
        "PLAY_SERVICE_ACCOUNT_JSON": key_json.read_text(encoding="utf-8"),
    }
    if not a.no_email:
        values.update(gmail_values(a.report_to))
    site = site_values(read_package(root))
    if site:
        values.update(site)
    else:
        print("note: no report site entry in the vault (report_site.py add-app); "
              "CI will email the full report")

    slug = repo_slug(root)
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token()}",
                      "Accept": "application/vnd.github+json",
                      "X-GitHub-Api-Version": "2022-11-28",
                      "User-Agent": "flutter-play-release"})
    api = f"https://api.github.com/repos/{slug}/actions/secrets"
    r = s.get(f"{api}/public-key", timeout=30)
    if r.status_code != 200:
        sys.exit(f"Can't read the repo public key ({r.status_code}). The token needs "
                 f"'Secrets: Read and write' on {slug}.")
    pk = r.json()
    box = public.SealedBox(public.PublicKey(pk["key"].encode(), encoding.Base64Encoder()))

    for name, value in values.items():
        enc = base64.b64encode(box.encrypt(value.encode())).decode()
        r = s.put(f"{api}/{name}", json={"encrypted_value": enc, "key_id": pk["key_id"]}, timeout=30)
        print(f"{name}: {'set' if r.status_code in (201, 204) else f'FAILED ({r.status_code})'}")
        if r.status_code not in (201, 204):
            sys.exit(1)
    print(f"All {len(values)} secrets set on {slug}")


if __name__ == "__main__":
    main()

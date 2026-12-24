#!/usr/bin/env python3
"""Release report site client (huzaifakhan.com/apps style, see server/).

Standard library only. Used by send_release_email.py to publish each report,
and on its own to register apps:

    python report_site.py health                       check the site and its PHP limits
    python report_site.py add-app <project> [--slug S] create the app's page, password and upload token
    python report_site.py add-app <project> --rotate   new password and upload token
    python report_site.py show <project>               print the app's link (and --password)

Settings, later ones win:
    ~/.play-release/report-site.env                 REPORT_SITE_URL, REPORT_ADMIN_TOKEN (yours, laptop only)
    ~/play-release-vault/<package>/report-site.env  REPORT_SITE_URL, REPORT_UPLOAD_TOKEN, REPORT_PASSWORD
    <project>/.env                                  same keys (optional)
    environment variables                           REPORT_SITE_URL, REPORT_UPLOAD_TOKEN (CI secrets)

The admin token never leaves the laptop. Each app repo only gets its own
upload token, which can add reports for that one app and nothing else.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import uuid
import urllib.error
import urllib.request
from pathlib import Path

GLOBAL_SITE_ENV = Path.home() / ".play-release" / "report-site.env"
VAULT = Path.home() / "play-release-vault"
KEYS = ("REPORT_SITE_URL", "REPORT_UPLOAD_TOKEN", "REPORT_ADMIN_TOKEN", "REPORT_PASSWORD")
GENERIC_SEGMENTS = {"com", "org", "net", "io", "co", "app", "apps", "android", "mobile",
                    "flutter", "dev", "www", "release", "prod"}
TIMEOUT = 300


class SiteError(RuntimeError):
    pass


def _read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if path.exists():
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def vault_file(package: str) -> Path:
    return VAULT / package / "report-site.env"


def load_config(package: str, project: Path | None = None) -> dict[str, str]:
    cfg: dict[str, str] = {}
    sources = [GLOBAL_SITE_ENV, vault_file(package)] + ([project / ".env"] if project else [])
    for src in sources:
        cfg.update({k: v for k, v in _read_env(src).items() if k in KEYS and v})
    cfg.update({k: os.environ[k] for k in KEYS if os.environ.get(k)})
    if cfg.get("REPORT_SITE_URL"):
        cfg["REPORT_SITE_URL"] = cfg["REPORT_SITE_URL"].rstrip("/")
    return cfg


def default_slug(package: str) -> str:
    parts = [p for p in package.lower().split(".") if p]
    meaningful = [p for p in parts if p not in GENERIC_SEGMENTS] or parts
    slug = re.sub(r"[^a-z0-9]+", "-", meaningful[-1]).strip("-")
    return slug[:63] or "app"


def safe_name(name: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9._+-]+", "_", name).strip("._") or "file"
    return stem[:120]


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #

def _request(url: str, *, token: str, data: bytes | None = None,
             content_type: str | None = None, method: str = "GET") -> dict:
    headers = {"X-Report-Token": token, "Accept": "application/json",
               "User-Agent": "flutter-play-release"}
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            msg = json.loads(body).get("error") or body
        except ValueError:
            msg = body.strip()[:300] or exc.reason
        raise SiteError(f"{url}: HTTP {exc.code}: {msg}") from None
    except (urllib.error.URLError, OSError) as exc:
        raise SiteError(f"{url}: {exc}") from None
    try:
        return json.loads(body)
    except ValueError:
        raise SiteError(f"{url}: expected JSON, got: {body.strip()[:200]!r} "
                        "(is the site installed at this address?)") from None


def _multipart(fields: dict[str, str], files: list[tuple[Path, str]]) -> tuple[bytes, str]:
    boundary = "----fpr" + uuid.uuid4().hex
    out = bytearray()
    for name, value in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                ).encode() + value.encode("utf-8") + b"\r\n"
    for path, filename in files:
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[]\"; "
                f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n").encode()
        out += path.read_bytes() + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def publish(cfg: dict[str, str], version: str, report: dict,
            files: list[tuple[Path, str]]) -> dict:
    """Upload one release. files: (local path, name on the site). Returns {url, release_url}."""
    url, token = cfg.get("REPORT_SITE_URL"), cfg.get("REPORT_UPLOAD_TOKEN")
    if not url or not token:
        raise SiteError("REPORT_SITE_URL and REPORT_UPLOAD_TOKEN are needed to publish")
    body, ctype = _multipart({"version": version, "report": json.dumps(report, ensure_ascii=False)},
                             files)
    return _request(f"{url}/api/upload", token=token, data=body, content_type=ctype, method="POST")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _project_meta(project: Path) -> tuple[str, str]:
    os.environ["PLAY_RELEASE_PROJECT"] = str(project)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import send_release_email as sre  # reads ROOT from PLAY_RELEASE_PROJECT
    return sre.read_package_name(), sre.read_app_name()


def _write_vault(package: str, values: dict[str, str]) -> Path:
    path = vault_file(package)
    path.parent.mkdir(parents=True, exist_ok=True)
    current = _read_env(path)
    current.update(values)
    path.write_text("# Release report site for " + package + ". Keep private; never commit.\n"
                    + "".join(f"{k}={v}\n" for k, v in current.items()), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return path


def cmd_health(_a) -> None:
    cfg = load_config("-")
    if not cfg.get("REPORT_SITE_URL") or not cfg.get("REPORT_ADMIN_TOKEN"):
        sys.exit(f"Put REPORT_SITE_URL and REPORT_ADMIN_TOKEN in {GLOBAL_SITE_ENV} first.")
    info = _request(f"{cfg['REPORT_SITE_URL']}/api/health", token=cfg["REPORT_ADMIN_TOKEN"])
    for k, v in info.items():
        print(f"{k:22} {v}")


def cmd_add_app(a) -> None:
    project = Path(a.project).resolve()
    package, name = _project_meta(project)
    cfg = load_config(package, project)
    if not cfg.get("REPORT_SITE_URL") or not cfg.get("REPORT_ADMIN_TOKEN"):
        sys.exit(f"Put REPORT_SITE_URL and REPORT_ADMIN_TOKEN in {GLOBAL_SITE_ENV} first.")
    slug = a.slug or default_slug(package)
    payload = json.dumps({"slug": slug, "name": a.name or name, "package": package,
                          "rotate": a.rotate}).encode()
    res = _request(f"{cfg['REPORT_SITE_URL']}/api/apps", token=cfg["REPORT_ADMIN_TOKEN"],
                   data=payload, content_type="application/json", method="POST")
    if res.get("exists"):
        print(f"{res['url']} already exists for {package}; password and token unchanged "
              f"(use --rotate for new ones). Vault: {vault_file(package)}")
        return
    path = _write_vault(package, {"REPORT_SITE_URL": cfg["REPORT_SITE_URL"],
                                  "REPORT_UPLOAD_TOKEN": res["upload_token"],
                                  "REPORT_PASSWORD": res["password"],
                                  "REPORT_PAGE_URL": res["url"]})
    print(("Rotated" if res.get("rotated") else "Created") + f": {res['url']}")
    print(f"Password and upload token saved in {path}")
    print("Next: set the GitHub secrets again (set_github_secrets.py adds REPORT_SITE_URL and "
          "REPORT_UPLOAD_TOKEN), and send the password to whoever should open the page.")


def cmd_show(a) -> None:
    project = Path(a.project).resolve()
    package, _ = _project_meta(project)
    vals = _read_env(vault_file(package))
    if not vals:
        sys.exit(f"No report site entry for {package}. Run: report_site.py add-app {a.project}")
    print(vals.get("REPORT_PAGE_URL", vals.get("REPORT_SITE_URL", "")))
    if a.password:
        print(vals.get("REPORT_PASSWORD", "(no password saved)"))


def main() -> None:
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, "reconfigure"):
            s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("health").set_defaults(fn=cmd_health)
    p = sub.add_parser("add-app")
    p.add_argument("project")
    p.add_argument("--slug", help="address on the site, default from the package (com.x.tippora -> tippora)")
    p.add_argument("--name", help="app name shown on the password page")
    p.add_argument("--rotate", action="store_true", help="issue a new password and upload token")
    p.set_defaults(fn=cmd_add_app)
    p = sub.add_parser("show")
    p.add_argument("project")
    p.add_argument("--password", action="store_true", help="also print the page password")
    p.set_defaults(fn=cmd_show)
    a = ap.parse_args()
    try:
        a.fn(a)
    except SiteError as exc:
        sys.exit(f"error: {exc}")


if __name__ == "__main__":
    main()

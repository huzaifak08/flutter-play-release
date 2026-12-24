#!/usr/bin/env python3
"""Install the GitHub Actions Play Store workflow and everything a Claude cloud
session (started from the phone) needs to release the app without the laptop.

    python install_ci.py <project_dir> --app-name "My App" [--flutter-version 3.x.y]
        [--version-offset N]

Writes:
  .github/workflows/android-release.yml   commands (commit message or tag) -> test,
                                          signed AAB, Play upload, GitHub Release,
                                          email; also status, listing, promote.
                                          versionCode = run number + --version-offset
  tool/release/ci.py                      reads the command, writes the ci-status branch
  tool/release/play_api.py                Play API: status, listing upload, promote
  tool/release/send_release_email.py      release report email (optional Gmail secrets)
  tool/release/report_site.py             publishes the report to the password-protected site
  tool/cloud/setup.sh                     installs Flutter in a Claude cloud environment
  CLAUDE.md                               the "Google Play releases" section (added or
                                          replaced between markers; the rest is kept)
  docs/RELEASING.md                       one-time setup + how to ship

The Flutter version defaults to the one installed locally, so CI builds with
the same SDK the app was tested with.
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

# Windows consoles default to cp1252; keep non-ASCII output (→, ×) from crashing.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


SCRIPTS = Path(__file__).resolve().parent
TEMPLATES = SCRIPTS.parent / "templates"
START, END = "<!-- flutter-play-release:cloud:start -->", "<!-- flutter-play-release:cloud:end -->"


def merge_claude_md(path: Path, section: str) -> str:
    """Add or replace our section in CLAUDE.md, keeping everything else."""
    if not path.exists():
        path.write_text(f"# {path.parent.name}\n\n{section}", encoding="utf-8")
        return "created"
    text = path.read_text(encoding="utf-8")
    if START in text and END in text:
        head, rest = text.split(START, 1)
        tail = rest.split(END, 1)[1]
        path.write_text(head + section.rstrip("\n") + tail, encoding="utf-8")
        return "section replaced"
    path.write_text(text.rstrip("\n") + "\n\n" + section, encoding="utf-8")
    return "section added"


def local_flutter_version() -> str:
    flutter = shutil.which("flutter")
    if not flutter:
        sys.exit("flutter not on PATH; pass --flutter-version")
    out = subprocess.run([flutter, "--version"], capture_output=True, text=True, shell=False).stdout
    m = re.search(r"Flutter\s+(\d+\.\d+\.\d+)", out)
    if not m:
        sys.exit("Couldn't read `flutter --version`; pass --flutter-version")
    return m.group(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--app-name", required=True)
    ap.add_argument("--flutter-version")
    ap.add_argument("--version-offset", type=int, default=100,
                    help="versionCode = GitHub run number + this. Must be higher than any "
                         "versionCode already on Play (default 100)")
    a = ap.parse_args()

    root = Path(a.project).resolve()
    gradle = next((root / "android/app" / n for n in ("build.gradle.kts", "build.gradle")
                   if (root / "android/app" / n).exists()), None)
    if not gradle:
        sys.exit("android/app/build.gradle(.kts) not found")
    package = re.search(r"""applicationId\s*=?\s*["']([^"']+)["']""",
                        gradle.read_text(encoding="utf-8")).group(1)
    version = a.flutter_version or local_flutter_version()

    def render(name: str) -> str:
        text = (TEMPLATES / name).read_text(encoding="utf-8")
        # Only replace our own tokens; GitHub's ${{ ... }} expressions stay intact.
        return (text.replace("{{PACKAGE}}", package)
                    .replace("{{FLUTTER_VERSION}}", version)
                    .replace("{{APP_NAME}}", a.app_name)
                    .replace("{{VERSION_OFFSET}}", str(a.version_offset)))

    def write(rel: str, text: str) -> Path:
        out = root / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        # LF endings even on Windows: workflow and shell files need them.
        with out.open("w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        return out

    write(".github/workflows/android-release.yml", render("android-release.yml"))
    write("docs/RELEASING.md", render("RELEASING.md"))
    write("tool/cloud/setup.sh", render("cloud-setup.sh"))
    for name in ("ci.py", "play_api.py", "send_release_email.py", "report_site.py"):
        write(f"tool/release/{name}", (SCRIPTS / name).read_text(encoding="utf-8"))
    claude = merge_claude_md(root / "CLAUDE.md", render("CLAUDE-cloud.md"))

    print(f"workflow: .github/workflows/android-release.yml (package {package}, "
          f"Flutter {version}, versionCode = run number + {a.version_offset})")
    print("scripts: tool/release/ci.py, play_api.py, send_release_email.py, report_site.py; tool/cloud/setup.sh")
    print(f"CLAUDE.md: {claude}")
    print("docs: docs/RELEASING.md")
    others = sorted(p.name for p in (root / ".github/workflows").glob("*.y*ml")
                    if p.name != "android-release.yml")
    if others:
        print(f"WARNING: other workflows exist ({', '.join(others)}). Check they don't also "
              f"build or upload to Play on the same tags.")


if __name__ == "__main__":
    main()

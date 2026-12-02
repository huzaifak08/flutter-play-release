#!/usr/bin/env python3
"""Install the GitHub Actions Play Store release workflow and RELEASING.md.

    python install_ci.py <project_dir> --app-name "My App" [--flutter-version 3.x.y]

Writes:
  .github/workflows/android-release.yml   tag v*.*.* -> test, build signed AAB, upload
                                          (versionCode = GitHub run number + --version-offset)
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


TEMPLATES = Path(__file__).resolve().parent.parent / "templates"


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

    wf = root / ".github/workflows/android-release.yml"
    wf.parent.mkdir(parents=True, exist_ok=True)
    wf.write_text(render("android-release.yml"), encoding="utf-8")
    doc = root / "docs/RELEASING.md"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(render("RELEASING.md"), encoding="utf-8")
    print(f"workflow: {wf.relative_to(root)} (package {package}, Flutter {version}, "
          f"versionCode = run number + {a.version_offset})")
    print(f"docs: {doc.relative_to(root)}")


if __name__ == "__main__":
    main()

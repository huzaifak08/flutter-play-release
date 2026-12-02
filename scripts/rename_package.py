#!/usr/bin/env python3
"""Change a Flutter app's package name / bundle ID on every platform.

    python rename_package.py <project_dir> <new.package.id> [--dry-run]

What it changes:
  android/app/build.gradle(.kts)   namespace + applicationId
  android/app/src/main/AndroidManifest.xml   package="" attribute (old projects)
  android/app/src/*/kotlin|java/<old path>/MainActivity.*   moved + package line
  ios + macos project.pbxproj      PRODUCT_BUNDLE_IDENTIFIER (incl. RunnerTests)
  macos/Runner/Configs/AppInfo.xcconfig
  linux/CMakeLists.txt             APPLICATION_ID

It warns (doesn't fix) about files that also hold the old ID and must be
regenerated, e.g. google-services.json or GoogleService-Info.plist.
"""
from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

# Windows consoles default to cp1252; keep non-ASCII output (→, ×) from crashing.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


ID_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9_]*(\.[a-zA-Z][a-zA-Z0-9_]*)+$")
JAVA_KEYWORDS = {"abstract", "assert", "boolean", "break", "byte", "case", "catch", "char",
                 "class", "const", "continue", "default", "do", "double", "else", "enum",
                 "extends", "final", "finally", "float", "for", "goto", "if", "implements",
                 "import", "instanceof", "int", "interface", "long", "native", "new",
                 "package", "private", "protected", "public", "return", "short", "static",
                 "super", "switch", "synchronized", "this", "throw", "throws", "transient",
                 "try", "void", "volatile", "while", "fun", "object", "in", "is", "as"}


def gradle_file(root: Path) -> Path:
    for name in ("build.gradle.kts", "build.gradle"):
        p = root / "android" / "app" / name
        if p.exists():
            return p
    sys.exit("android/app/build.gradle(.kts) not found. Is this a Flutter project?")


def current_id(gradle: Path) -> str:
    m = re.search(r"""applicationId\s*=?\s*["']([^"']+)["']""", gradle.read_text(encoding="utf-8"))
    if not m:
        sys.exit(f"No applicationId found in {gradle}")
    return m.group(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("new_id")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    root = Path(a.project).resolve()
    new = a.new_id.strip()
    if not ID_RE.match(new):
        sys.exit(f"'{new}' is not a valid package name (e.g. com.company.app)")
    bad = [seg for seg in new.split(".") if seg in JAVA_KEYWORDS]
    if bad:
        sys.exit(f"'{new}' uses reserved word(s) {bad}; Android rejects these")

    gradle = gradle_file(root)
    old = current_id(gradle)
    if old == new:
        print(f"Package is already {new}; nothing to do.")
        return
    print(f"Renaming {old} -> {new}{'  (dry run)' if a.dry_run else ''}")

    changed: list[str] = []

    def sub_file(path: Path, pattern: str, repl: str, flags=0) -> None:
        if not path.exists():
            return
        text = path.read_text(encoding="utf-8")
        new_text = re.sub(pattern, repl, text, flags=flags)
        if new_text != text:
            changed.append(str(path.relative_to(root)))
            if not a.dry_run:
                path.write_text(new_text, encoding="utf-8")

    esc_old = re.escape(old)
    # Android Gradle: namespace and applicationId (both DSLs).
    sub_file(gradle, rf"""(namespace\s*=?\s*["']){esc_old}(["'])""", rf"\g<1>{new}\g<2>")
    sub_file(gradle, rf"""(applicationId\s*=?\s*["']){esc_old}(["'])""", rf"\g<1>{new}\g<2>")
    for manifest in (root / "android/app/src").glob("*/AndroidManifest.xml"):
        sub_file(manifest, rf'package="{esc_old}"', f'package="{new}"')

    # Android sources: move MainActivity (and anything else in the old package dir).
    old_rel, new_rel = Path(*old.split(".")), Path(*new.split("."))
    for src_set in (root / "android/app/src").iterdir() if (root / "android/app/src").exists() else []:
        for lang in ("kotlin", "java"):
            old_dir = src_set / lang / old_rel
            if not old_dir.is_dir():
                continue
            new_dir = src_set / lang / new_rel
            for f in list(old_dir.glob("*")):
                if f.is_file():
                    text = f.read_text(encoding="utf-8")
                    text = re.sub(rf"^package\s+{esc_old}\b", f"package {new}", text, flags=re.M)
                    changed.append(f"{f.relative_to(root)} -> {(new_dir / f.name).relative_to(root)}")
                    if not a.dry_run:
                        new_dir.mkdir(parents=True, exist_ok=True)
                        (new_dir / f.name).write_text(text, encoding="utf-8")
                        f.unlink()
            if not a.dry_run:
                # Remove now-empty old package directories.
                d = old_dir
                stop = src_set / lang
                while d != stop and d.exists() and not any(d.iterdir()):
                    d.rmdir()
                    d = d.parent

    # Apple platforms and Linux: replace the exact old ID (keeps .RunnerTests suffixes).
    # `flutter create` spells the Apple bundle ID differently from the Android one
    # (com.example.my_app vs com.example.myApp), so collect every app ID in use.
    def boundary(ident: str) -> str:
        return rf"(?<![A-Za-z0-9_.]){re.escape(ident)}(?![A-Za-z0-9_])"

    id_boundary = boundary(old)
    apple_files = [root / "ios/Runner.xcodeproj/project.pbxproj",
                   root / "macos/Runner.xcodeproj/project.pbxproj",
                   root / "macos/Runner/Configs/AppInfo.xcconfig"]
    old_ids = {old}
    for f in apple_files:
        if f.exists():
            for m in re.finditer(r"PRODUCT_BUNDLE_IDENTIFIER\s*=\s*\"?([A-Za-z0-9_.\-]+)\"?\s*;?",
                                 f.read_text(encoding="utf-8")):
                ident = m.group(1)
                if not ident.endswith(".RunnerTests") and "$(" not in ident:
                    old_ids.add(ident)
    for f in apple_files + [root / "linux/CMakeLists.txt"]:
        for ident in sorted(old_ids, key=len, reverse=True):
            sub_file(f, boundary(ident), new)

    print("\nChanged:")
    for c in dict.fromkeys(changed):
        print("  ", c)

    # Files that embed the ID but must be regenerated, not edited.
    warn = []
    for pattern in ("android/app/google-services.json", "android/app/src/*/google-services.json",
                    "ios/Runner/GoogleService-Info.plist", "macos/Runner/GoogleService-Info.plist",
                    "lib/firebase_options.dart"):
        for f in root.glob(pattern):
            if old in f.read_text(encoding="utf-8", errors="ignore"):
                warn.append(str(f.relative_to(root)))
    if warn:
        print("\nWARNING: these still use the old ID and must be regenerated "
              "(e.g. add the new package in Firebase and run `flutterfire configure`):")
        for w in warn:
            print("  ", w)

    leftovers = []
    for f in root.rglob("*"):
        if any(part in {"build", ".dart_tool", ".git", ".gradle", "Pods", ".kotlin"} for part in f.parts):
            continue
        if f.is_file() and f.suffix in {".kts", ".gradle", ".xml", ".kt", ".java", ".pbxproj",
                                        ".xcconfig", ".txt", ".plist", ".dart", ".json"}:
            try:
                content = f.read_text(encoding="utf-8")
                if any(re.search(boundary(i), content) for i in old_ids):
                    leftovers.append(str(f.relative_to(root)))
            except (UnicodeDecodeError, OSError):
                pass
    leftovers = [l for l in leftovers if l not in warn]
    if leftovers and not a.dry_run:
        print("\nOld ID still appears in (review by hand):")
        for l in leftovers:
            print("  ", l)


if __name__ == "__main__":
    main()

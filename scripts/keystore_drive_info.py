#!/usr/bin/env python3
"""Print what Claude needs to back up the upload keystore to Google Drive.

    python keystore_drive_info.py <project_dir> --app-name "My App"

Reads android/key.properties and prints JSON:
  {
    "folder": "Key Stores",
    "title": "<app_name>_<keyAlias>_<storeFile>_<keyPassword>",
    "contentMimeType": "application/octet-stream",
    "base64Content": "sha256:<hex>:<absolute/path/to/keystore>",
    "local_path": "...", "size_bytes": N
  }

`base64Content` is a file reference for the Drive connector's create_file tool.
The connector reads the file itself, so the keystore's bytes never go through
the conversation. The title format is the user's choice and includes the key
password, so treat this output as secret: don't echo it to the user or put it
anywhere except the Drive create_file call.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("project")
    ap.add_argument("--app-name", required=True)
    a = ap.parse_args()

    root = Path(a.project).resolve()
    props_file = root / "android/key.properties"
    if not props_file.exists():
        sys.exit("android/key.properties not found; run setup_signing.py first")
    props = {}
    for line in props_file.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            props[k.strip()] = v.strip()
    for key in ("keyAlias", "storeFile", "keyPassword"):
        if not props.get(key):
            sys.exit(f"key.properties has no {key}")

    keystore = (root / "android/app" / props["storeFile"]).resolve()
    if not keystore.exists():
        sys.exit(f"keystore not found: {keystore}")
    digest = hashlib.sha256(keystore.read_bytes()).hexdigest()
    store_file_name = Path(props["storeFile"]).name

    print(json.dumps({
        "folder": "Key Stores",
        "title": f"{a.app_name}_{props['keyAlias']}_{store_file_name}_{props['keyPassword']}",
        "contentMimeType": "application/octet-stream",
        "base64Content": f"sha256:{digest}:{keystore.as_posix()}",
        "local_path": str(keystore),
        "size_bytes": keystore.stat().st_size,
    }, indent=2))


if __name__ == "__main__":
    main()

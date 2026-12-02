#!/usr/bin/env python3
"""List Google service-account key files the user probably downloaded.

    python find_service_accounts.py [extra_dir ...]

Looks in ~/Downloads, ~/Desktop, ~/Documents and any extra folders, newest first.
Prints path, client_email and project_id. Never prints the private key.
"""
import json
import sys
from pathlib import Path

# Windows consoles default to cp1252; keep non-ASCII output (→, ×) from crashing.
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")


dirs = [Path.home() / d for d in ("Downloads", "Desktop", "Documents")] + [Path(p) for p in sys.argv[1:]]
found = []
for d in dirs:
    if not d.is_dir():
        continue
    for f in d.glob("*.json"):
        try:
            if f.stat().st_size > 20_000:
                continue
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue
        if isinstance(data, dict) and data.get("type") == "service_account":
            found.append((f.stat().st_mtime, f, data.get("client_email"), data.get("project_id")))

if not found:
    print("No service-account JSON files found.")
for _, f, email, project in sorted(found, reverse=True):
    print(f"{f}\n    {email}  (project {project})")

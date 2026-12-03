#!/usr/bin/env python3
"""CI helper for the Android release workflow. Standard library only.

install_ci.py copies this file to tool/release/ci.py in the app's repo.

    python3 tool/release/ci.py plan
        Work out what this run should do from its trigger and write it to
        $GITHUB_OUTPUT (op, version, code, track, status, from, to, label,
        trigger, delete_tag, error).

    python3 tool/release/ci.py report --state running|done [--details FILE]
        Write STATUS.md (latest run) and HISTORY.md (recent runs) to the
        `ci-status` branch, so anyone with git access, including a Claude cloud
        session, can read the result:
            git fetch -q origin ci-status && git show FETCH_HEAD:STATUS.md
        With --state done it exits 1 if the run failed.

Commands come from a tag name, a commit message, or a manual run:

    tag v1.2.3, v1.2.3-beta, v1.2.3-internal-draft   [play: release 1.2.3 beta draft]
    tag play-status-<anything>                        [play: status]
    tag play-listing-<anything>                       [play: listing]
    tag play-promote-alpha-production-<anything>      [play: promote alpha production]
    tag play-test-<anything>                          [play: test]

Tracks: internal, alpha (closed testing), beta (open testing), production.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

TRACKS = ("internal", "alpha", "beta", "production")
OPS = ("release", "status", "listing", "promote", "test")
STATUS_BRANCH = "ci-status"
HISTORY_KEEP = 40


# --------------------------------------------------------------------------- #
# plan
# --------------------------------------------------------------------------- #

def pubspec_version_name() -> str:
    text = Path("pubspec.yaml").read_text(encoding="utf-8")
    m = re.search(r"^version:\s*(\d+\.\d+\.\d+)", text, re.M)
    return m.group(1) if m else "1.0.0"


def from_words(words: list[str]) -> dict:
    """Turn ["release", "1.2.3", "beta", "draft"] into a plan dict."""
    words = [w.lower() for w in words if w]
    if not words or words[0] not in OPS:
        return {"op": "invalid",
                "error": f"Unknown command {' '.join(words)!r}. Use one of: {', '.join(OPS)}."}
    op, rest = words[0], words[1:]
    plan: dict = {"op": op}
    if op == "release":
        unknown = [w for w in rest if w not in TRACKS and w != "draft"
                   and not re.fullmatch(r"\d+\.\d+\.\d+", w)]
        if unknown:
            return {"op": "invalid", "error": f"Don't understand {' '.join(unknown)!r} in the release command."}
        plan["version"] = next((w for w in rest if re.fullmatch(r"\d+\.\d+\.\d+", w)), "")
        plan["track"] = next((w for w in rest if w in TRACKS), "internal")
        plan["status"] = "draft" if "draft" in rest else "completed"
    elif op == "promote":
        tracks = [w for w in rest if w in TRACKS]
        if len(tracks) != 2 or tracks[0] == tracks[1] or tracks[0] == "production":
            return {"op": "invalid",
                    "error": "promote needs two different tracks, from then to, "
                             "e.g. 'promote alpha production'."}
        plan["from"], plan["to"] = tracks
    return plan


def plan_from_event() -> tuple[dict, str, str]:
    """Returns (plan, human trigger description, tag to delete afterwards)."""
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    ref_type = os.environ.get("GITHUB_REF_TYPE", "")
    ref = os.environ.get("GITHUB_REF_NAME", "")
    payload = {}
    if os.environ.get("GITHUB_EVENT_PATH") and Path(os.environ["GITHUB_EVENT_PATH"]).exists():
        payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))

    if event == "workflow_dispatch":
        i = payload.get("inputs") or {}
        op = i.get("operation", "release")
        words = [op]
        if op == "release":
            words += [i.get("version", ""), i.get("track", "internal")]
            if i.get("status") == "draft":
                words.append("draft")
        elif op == "promote":
            words += [i.get("from_track", "alpha"), i.get("to_track", "production")]
        return from_words(words), f"manual run on {ref}", ""

    if event == "push" and ref_type == "tag":
        m = re.fullmatch(r"v(\d+\.\d+\.\d+)((?:-[A-Za-z]+)*)", ref)
        if m:
            return from_words(["release", m.group(1), *m.group(2).split("-")]), f"tag {ref}", ""
        m = re.fullmatch(r"play-promote-([a-z]+)-([a-z]+)(?:-.*)?", ref)
        if m:
            return from_words(["promote", m.group(1), m.group(2)]), f"tag {ref}", ref
        m = re.fullmatch(r"play-([a-z]+)(?:-.*)?", ref)
        if m:
            return from_words([m.group(1)]), f"tag {ref}", ref
        return ({"op": "invalid", "error": f"Tag {ref!r} isn't a known command."},
                f"tag {ref}", ref if ref.startswith("play-") else "")

    if event == "push":
        message = (payload.get("head_commit") or {}).get("message", "")
        sha = (payload.get("head_commit") or {}).get("id", os.environ.get("GITHUB_SHA", ""))[:7]
        m = re.search(r"\[play:\s*([^\]]*)\]", message)
        if not m:
            return {"op": ""}, f"push to {ref}", ""
        return from_words(m.group(1).split()), f"commit {sha} on {ref}: [play: {m.group(1).strip()}]", ""

    return {"op": ""}, event, ""


def describe(plan: dict) -> str:
    op = plan["op"]
    if op == "release":
        return (f"release {plan['version']} (versionCode {plan['code']}) to {plan['track']}"
                + (" as draft" if plan["status"] == "draft" else ""))
    if op == "promote":
        return f"promote newest {plan['from']} release to {plan['to']}"
    return {"status": "read Play status", "listing": "upload store listing and graphics",
            "test": "run analyze and tests", "invalid": "invalid command"}.get(op, op)


def cmd_plan() -> int:
    plan, trigger, delete_tag = plan_from_event()
    if plan["op"] == "release":
        plan["version"] = plan.get("version") or pubspec_version_name()
        offset = int(os.environ.get("VERSION_OFFSET", "0"))
        plan["code"] = int(os.environ.get("GITHUB_RUN_NUMBER", "0")) + offset
    plan["label"] = describe(plan) if plan["op"] else ""
    plan["trigger"] = trigger
    plan["delete_tag"] = delete_tag
    keys = ("op", "version", "code", "track", "status", "from", "to",
            "label", "trigger", "delete_tag", "error")
    lines = [f"{k}={str(plan.get(k, '')).replace(chr(10), ' ')}" for k in keys]
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


# --------------------------------------------------------------------------- #
# report
# --------------------------------------------------------------------------- #

def git(*args: str, cwd: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip()}")
    return r


def step_lines(op: str) -> tuple[list[str], bool]:
    """Human-readable result lines and whether the run failed."""
    e = os.environ.get
    results = {"Tests": e("R_TEST", ""), "Build and upload": e("R_RELEASE", ""),
               "Play operation": e("R_PLAY", "")}
    lines, failed = [], False
    wanted = {"release": ["Tests", "Build and upload"], "test": ["Tests"],
              "status": ["Play operation"], "listing": ["Play operation"],
              "promote": ["Play operation"]}.get(op, [])
    for name in wanted:
        result = results[name] or "not run"
        if name == "Build and upload" and result == "skipped" and results["Tests"] != "success":
            result = "skipped (tests didn't pass)"
        lines.append(f"- {name}: {result}")
        failed |= result not in ("success",)
    if op == "release" and e("R_RELEASE") == "success":
        play = e("PLAY_UPLOAD", "")
        if play in ("", "skipped"):
            play = "skipped (PLAY_SERVICE_ACCOUNT_JSON secret not set)"
        lines.append(f"- Google Play upload: {play} (track {e('TRACK', '?')})")
        if e("RELEASE_URL"):
            lines.append(f"- GitHub Release (download the .aab): {e('RELEASE_URL')}")
        email = e("EMAIL", "")
        lines.append(f"- Report email: {email if email else 'skipped (no Gmail secrets)'}")
        main = e("MAIN", "")
        if main == "updated":
            lines.append("- main: fast-forwarded to the released commit")
        elif main == "diverged":
            lines.append("- main: has moved on; merge this branch into main")
    return lines, failed


def write_status_branch(status_md: str, history_entry: str) -> None:
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    last_error = ""
    for attempt in range(4):
        wt = tempfile.mkdtemp(prefix="ci-status-")
        try:
            if git("fetch", "-q", "--depth=1", "origin", STATUS_BRANCH, check=False).returncode == 0:
                git("worktree", "add", "-q", "-f", "-B", "ci-status-local", wt, "FETCH_HEAD")
            else:
                git("worktree", "add", "-q", "--detach", wt, "HEAD")
                git("switch", "-q", "--orphan", "ci-status-local", cwd=wt)
            root = Path(wt)
            (root / "STATUS.md").write_text(status_md, encoding="utf-8")
            hist = root / "HISTORY.md"
            old = hist.read_text(encoding="utf-8") if hist.exists() else ""
            entries = [x for x in old.split("\n<!-- run -->\n") if x.strip() and not x.startswith("# ")]
            entries = [history_entry] + entries[: HISTORY_KEEP - 1]
            hist.write_text("# CI history (newest first)\n\n<!-- run -->\n"
                            + "\n<!-- run -->\n".join(entries), encoding="utf-8")
            git("add", "STATUS.md", "HISTORY.md", cwd=wt)
            git("commit", "-q", "-m", status_md.splitlines()[0][2:], cwd=wt)
            if git("push", "-q", "origin", f"HEAD:refs/heads/{STATUS_BRANCH}",
                   cwd=wt, check=False).returncode == 0:
                return
            last_error = "push rejected"
        except RuntimeError as exc:
            last_error = str(exc)
        finally:
            git("worktree", "remove", "--force", wt, check=False)
            shutil.rmtree(wt, ignore_errors=True)
        time.sleep(3 * (attempt + 1))
    print(f"::warning::Couldn't update the {STATUS_BRANCH} branch: {last_error}")


def cmd_report(state: str, details: str | None) -> int:
    e = os.environ.get
    op = e("OP", "")
    label = e("LABEL", "") or op
    sha = e("GITHUB_SHA", "")
    run_url = f"{e('GITHUB_SERVER_URL', '')}/{e('GITHUB_REPOSITORY', '')}/actions/runs/{e('GITHUB_RUN_ID', '')}"
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    if state == "running":
        outcome, lines = "running", ["- Started. Check again in a few minutes."]
    elif op == "invalid":
        outcome, lines = "failure", [f"- Error: {e('ERROR', 'invalid command')}"]
    else:
        lines, failed = step_lines(op)
        outcome = "failure" if failed else "success"

    detail_text = ""
    if details and Path(details).exists():
        detail_text = Path(details).read_text(encoding="utf-8", errors="replace").strip()

    body = [f"# {outcome.upper()}: {label}", "",
            f"state: {state}", f"outcome: {outcome}", f"operation: {label}",
            f"trigger: {e('TRIGGER', '')}", f"commit: {sha}", f"run: {run_url}",
            f"updated: {now}", "", "## Result", *lines]
    if detail_text:
        body += ["", "## Details", "```", detail_text[-6000:], "```"]
    status_md = "\n".join(body) + "\n"
    history_entry = f"## {now}: {outcome} - {label}\n\ncommit {sha[:7]}, {e('TRIGGER', '')}\n\n" \
                    + "\n".join(lines) + f"\n\n{run_url}\n"

    print(status_md)
    summary = e("GITHUB_STEP_SUMMARY")
    if summary and state == "done":
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(status_md)
    write_status_branch(status_md, history_entry)
    return 1 if state == "done" and outcome == "failure" else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("plan")
    r = sub.add_parser("report")
    r.add_argument("--state", choices=("running", "done"), required=True)
    r.add_argument("--details")
    a = ap.parse_args()
    return cmd_plan() if a.cmd == "plan" else cmd_report(a.state, a.details)


if __name__ == "__main__":
    sys.exit(main())

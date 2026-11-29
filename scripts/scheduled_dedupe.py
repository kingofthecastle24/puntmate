#!/usr/bin/env python3
"""scheduled_dedupe.py — stand down duplicate scheduled deliveries of the
same workflow.

Observed 2026-11-28: GitHub delivered the 6:50am NZDT companion cron TWICE,
one minute apart (runs #350 and #351). Both carried the correct hour-17
cron for the NZDT regime, so schedule_guard (which only picks the right
DST companion) passed both, and the full generate job ran twice — doubling
The Odds API spend for the day on a 500-credit/month free plan.

schedule_guard cannot see this: it validates WHICH cron fired, not HOW MANY
times it fired. This script is the missing check. It lists this workflow's
recent scheduled runs via the GitHub API and lets through only the run with
the LOWEST run id among scheduled runs created in the last 12 hours. Every
later duplicate prints "proceed=false" and the generate jobs no-op before
setup, before any paid API call.

stdout is exactly "proceed=true" or "proceed=false" plus log lines; the
workflow captures the proceed line into a job output.

Manual dispatch is unaffected (the generate jobs short-circuit on
workflow_dispatch before consulting this output). On any API error this
fails OPEN (proceed=true with a ::warning::): a broken dedupe check must
never silently block all generation, and a rare duplicate is the lesser
harm.
"""
import json
import os
import sys
import urllib.request
from datetime import datetime, timedelta, timezone

WINDOW = timedelta(hours=12)


def main():
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    workflow_file = os.environ.get("DEDUPE_WORKFLOW_FILE", "generate.yml")
    token = os.environ.get("GH_TOKEN", "")

    if event != "schedule":
        print(f"Event is {event!r}, not schedule — dedupe not applicable.")
        print("proceed=true")
        return
    if not run_id or not repo:
        print("::warning::Missing GITHUB_RUN_ID/GITHUB_REPOSITORY — cannot dedupe, proceeding.")
        print("proceed=true")
        return

    url = (f"https://api.github.com/repos/{repo}/actions/workflows/"
           f"{workflow_file}/runs?event=schedule&per_page=30")
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.load(resp)
    except Exception as e:
        print(f"::warning::Could not list workflow runs ({e}) — failing open, proceeding.")
        print("proceed=true")
        return

    now = datetime.now(timezone.utc)
    me = int(run_id)
    earlier = []
    for r in data.get("workflow_runs", []):
        try:
            rid = int(r["id"])
            created = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
        except (KeyError, ValueError):
            continue
        if rid != me and now - created <= WINDOW:
            earlier.append(rid)
    if any(rid < me for rid in earlier):
        print(f"::notice::Duplicate scheduled delivery — an earlier scheduled run of this "
              f"workflow exists within {WINDOW} (ids: {sorted(earlier)}). Standing down; "
              f"no paid API calls will be made by this run.")
        print("proceed=false")
    else:
        print(f"No earlier scheduled run within {WINDOW} (ids seen: {sorted(earlier)}).")
        print("proceed=true")


if __name__ == "__main__":
    main()

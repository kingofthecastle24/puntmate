#!/usr/bin/env python3
"""scheduled_dedupe.py — stand down duplicate scheduled deliveries of the
same workflow, without ever standing down the legitimate companion.

Observed 2026-11-28: GitHub delivered the 6:50am NZDT companion cron TWICE,
one minute apart (runs #350 and #351). Both carried the correct hour-17
cron for the NZDT regime, so schedule_guard (which only picks the right
DST companion) passed both, and the full generate job ran twice — doubling
The Odds API spend for the day on a 500-credit/month free plan.

Why this can't just be "lowest run id within N hours wins": every cron in
this workflow fires as a pair of companions one hour apart ('50 17' and
'50 18'). In NZDT the 17 companion is legitimate and the 18 companion is
the no-op; in NZST it is the REVERSE. A run-id-only rule would stand down
the legitimate 18 companion all NZST season (Apr–Sep) because the 17
no-op was created first — zero generation for half the year.

So an earlier run only counts as a threat if it actually RAN (or is
running/queued to run) a generate job — i.e. its own schedule_guard let it
through. A no-op'd companion's generate job shows conclusion "skipped"
and is ignored. Threat determination:

  threat(R) =
    True  if R's generate job exists with conclusion != "skipped"
          (null conclusion = queued/in_progress = also a threat);
    True  if R's jobs can't be listed, or are empty while R is very fresh
          (<15 min, near-simultaneous duplicate: can't prove harmless yet);
    False otherwise (R is a proven no-op companion or an old unrelated run).

Consequences, all intended:
  - Same-cron duplicate delivery (the 2026-11-28 case): the later run sees
    the earlier one's generate job queued/running and stands down before
    setup, before any paid API call.
  - NZST companion: the 17 companion's generate job is skipped, so the
    legitimate 18 companion proceeds. (Regression test: tests/test case 3.)
  - Re-run of a failed run: GitHub re-runs keep the SAME run id, which is
    excluded, so recovery is never locked out.
  - A delayed previous-day run landing within the window whose generate
    already ran: the fresher run stands down — one generation per day is
    preserved and no pick is generated twice.
  - Daily and weekend-multi job sets share ONE run on Fridays (GitHub
    fires the workflow once per matching minute even when several crons
    match), so no legitimate different-job run pair ever exists to block.

Manual dispatch bypasses this output entirely (the generate jobs
short-circuit on workflow_dispatch). On any API error listing runs this
fails OPEN (proceed=true with a ::warning::): a broken dedupe check must
never silence generation.

stdout: log lines plus exactly one final "proceed=true"/"proceed=false";
the workflow captures the last proceed line into a job output.
"""
import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone

WINDOW = timedelta(hours=12)
NEAR_SIMULTANEOUS = timedelta(minutes=15)
GENERATE_JOB_NAMES = {
    "Generate, render & freeze review package",
    "Weekend Multi — generate, render & freeze",
}


def is_threat(run, list_jobs, now):
    """True if an earlier scheduled run actually ran (or will run) a
    generate job. run: {"id": int, "created": datetime}. list_jobs(run_id)
    -> (jobs_list_or_None, ok_bool); each job {"name": str, "conclusion":
    str|None}."""
    if now - run["created"] > WINDOW:
        return False
    jobs, ok = list_jobs(run["id"])
    if not ok:
        return True  # can't prove harmless — conservative
    if not jobs:
        # No jobs yet: only a threat when near-simultaneous (a just-created
        # duplicate whose jobs haven't registered). Companions are a full
        # hour apart, so this never catches a legitimate companion.
        return now - run["created"] <= NEAR_SIMULTANEOUS
    return any(
        j.get("name") in GENERATE_JOB_NAMES and j.get("conclusion") != "skipped"
        for j in jobs
    )


def decide(me_id, candidates, list_jobs, now):
    """candidates: other scheduled runs as {"id","created"} dicts.
    Returns True if this run should proceed."""
    for c in candidates:
        if c["id"] == me_id:
            continue  # a re-run keeps the same run id — never block self
        if c["id"] < me_id and is_threat(c, list_jobs, now):
            return False
    return True


def _api_get(url, token):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def main():
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    workflow_file = os.environ.get("DEDUPE_WORKFLOW_FILE", "generate.yml")
    token = os.environ.get("GH_TOKEN", "")
    now = datetime.now(timezone.utc)

    if event != "schedule":
        print(f"Event is {event!r}, not schedule — dedupe not applicable.")
        print("proceed=true")
        return
    if not run_id or not repo:
        print("::warning::Missing GITHUB_RUN_ID/GITHUB_REPOSITORY — cannot dedupe, proceeding.")
        print("proceed=true")
        return

    base = f"https://api.github.com/repos/{repo}/actions"
    try:
        data = _api_get(f"{base}/workflows/{workflow_file}/runs?event=schedule&per_page=30", token)
    except Exception as e:
        print(f"::warning::Could not list workflow runs ({e}) — failing open, proceeding.")
        print("proceed=true")
        return

    me = int(run_id)
    candidates = []
    for r in data.get("workflow_runs", []):
        try:
            created = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00"))
            candidates.append({"id": int(r["id"]), "created": created})
        except (KeyError, ValueError):
            continue

    def list_jobs(rid):
        try:
            d = _api_get(f"{base}/runs/{rid}/jobs?per_page=50", token)
            return ([{"name": j.get("name"), "conclusion": j.get("conclusion")}
                     for j in d.get("jobs", [])], True)
        except Exception:
            return (None, False)

    threats = [c["id"] for c in candidates
               if c["id"] != me and c["id"] < me and is_threat(c, list_jobs, now)]
    if threats:
        print(f"::notice::Duplicate scheduled delivery — earlier scheduled run(s) "
              f"{sorted(threats)} within {WINDOW} already ran/queued a generate job. "
              f"Standing down; no paid API calls will be made by this run.")
        print("proceed=false")
    else:
        print(f"No earlier generate-running scheduled run within {WINDOW} "
              f"(scheduled runs seen: {sorted(c['id'] for c in candidates if c['id'] != me)}).")
        print("proceed=true")


if __name__ == "__main__":
    main()

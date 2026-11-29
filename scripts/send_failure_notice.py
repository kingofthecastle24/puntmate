#!/usr/bin/env python3
"""send_failure_notice.py — email Micah when a scheduled prepare run fails.

The silence gap this closes (observed 2026-11-28, runs #350/#351): on an
operational failure (Odds API quota exhausted, selection-provider credit
balance too low, or a crash), main.py records the failure status and exits
cleanly, build_review_package.py then hard-fails the job by design, and the
approval-preview / No-Bet email step — gated on success() — is SKIPPED.
send_preview.py additionally refuses to email operational failures itself
("Operational prepare failure cannot enter editorial review"). Net effect:
every failure mode produced TOTAL SILENCE — no pick, no no-bet, no alert.

This step runs with `if: failure()` on scheduled runs and sends one short
diagnostic email via the existing email_service (same Gmail secrets the
preview emails already use). It names the recorded failure status when a
fresh latest_run.json/latest_weekend_run.json from THIS run exists, and
says so plainly when the run crashed before writing one.

Never raises and never prints secrets: any internal error degrades to a
::warning:: so the notice step can never mask or compound the original
failure. NOTICE_DRY_RUN=1 prints the email instead of sending (for tests).
"""
import json
import os
from datetime import datetime, timezone

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
LATEST_RUN = os.path.join(REPO_ROOT, "data", "latest_run.json")
LATEST_WEEKEND_RUN = os.path.join(REPO_ROOT, "data", "latest_weekend_run.json")


def _fresh_status(lane, run_id):
    """Return (status, detail) from this run's status file, or a plain
    explanation when the file is missing/stale/unreadable."""
    path = LATEST_WEEKEND_RUN if lane.startswith("weekend") else LATEST_RUN
    if not os.path.exists(path):
        return None, f"No {os.path.basename(path)} — the pipeline crashed before recording a status."
    try:
        with open(path) as f:
            d = json.load(f)
    except Exception as e:
        return None, f"{os.path.basename(path)} unreadable ({e})."
    if run_id and str(d.get("run_id")) != str(run_id):
        return None, (f"{os.path.basename(path)} is from an earlier run "
                      f"(run_id {d.get('run_id')}, this run {run_id}) — the pipeline "
                      f"crashed before recording today's status.")
    status = d.get("status", "UNKNOWN")
    pick = d.get("pick") or {}
    detail = pick.get("reasoning") or d.get("reasoning") or ""
    errors = d.get("odds_api_errors")
    if errors:
        detail += ("\n\nOdds API errors: " if detail else "Odds API errors: ") + json.dumps(errors)[:800]
    return status, detail or "(no detail recorded)"


def main():
    try:
        lane = os.environ.get("NOTICE_LANE", "daily")
        dry_run = os.environ.get("NOTICE_DRY_RUN", "") == "1"
        repo = os.environ.get("GITHUB_REPOSITORY", "")
        run_id = os.environ.get("GITHUB_RUN_ID", "")
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        run_url = f"{server}/{repo}/actions/runs/{run_id}" if repo and run_id else "(run URL unavailable)"
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        status, detail = _fresh_status(lane, run_id)
        status_txt = status or "PIPELINE CRASH"
        subject = f"[PuntMate] {lane} generator FAILED {today} — {status_txt}"
        body = f"""<html><body>
<p><strong>The scheduled PuntMate {lane} generation run failed.</strong>
No pick, no-bet notice, or review package was produced by this run.</p>
<p><strong>Recorded status:</strong> {status_txt}</p>
<p><strong>Detail:</strong><br>{detail}</p>
<p><strong>Run:</strong> <a href="{run_url}">{run_url}</a></p>
<p style="color:#666">This is an automated failure notice sent because the
prepare chain failed (new 2026-11-29: previously these failures were silent).
Common causes: Odds API monthly quota exhausted (free plan resets on the 1st,
12AM UTC), or the selection provider credit balance too low (owner top-up
needed).</p>
</body></html>"""
        if dry_run:
            print(f"DRY RUN — would send:\nSubject: {subject}\n---\n{body}\n---")
            return
        import email_service
        email_service._send(subject, body)
    except Exception as e:
        print(f"::warning::send_failure_notice itself failed ({e}) — not masking the original failure.")


if __name__ == "__main__":
    main()

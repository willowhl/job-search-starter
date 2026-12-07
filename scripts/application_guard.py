"""Persistent, local pre-submit guard for the existing ApplyPilot workflow.

This module never opens a job site or submits an application. Browser operators
must run ``arm-submit`` immediately before clicking Submit, then record the
official outcome. An armed attempt is deliberately ``Submission Uncertain``
until evidence resolves it, so a crash cannot silently turn into a retry.
"""

import argparse
import csv
import fcntl
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from zoneinfo import ZoneInfo
from employer_authorization import legacy_sponsorship_exclusion, stem_opt_block


ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / "private"
STATE = PRIVATE / "application_guard_state.json"
LOCK = PRIVATE / "application_guard.lock"
POOL = PRIVATE / "dashboard/job_pool.csv"
LOG = PRIVATE / "dashboard/application_log.csv"
ALLOWED = {"Not Started", "In Progress", "Submission Uncertain", "Submitted", "Manual Handoff"}
TRACKING = {"source", "gh_src", "gh_jid", "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"}


def now():
    return datetime.now(ZoneInfo("America/New_York")).isoformat(timespec="seconds")


def norm(value):
    return re.sub(r"[^a-z0-9]+", "", (value or "").casefold())


def canonical_url(value):
    if not value:
        return ""
    u = urlsplit(value.strip())
    host = u.netloc.casefold().removeprefix("www.")
    if host == "boards.greenhouse.io":
        host = "job-boards.greenhouse.io"
    path = re.sub(r"/(application|confirmation)/?$", "", u.path.rstrip("/"), flags=re.I)
    query = [(k, v) for k, v in parse_qsl(u.query) if k.casefold() not in TRACKING and not k.casefold().startswith("utm_")]
    return urlunsplit(("https", host, path, "&".join(f"{k}={v}" for k, v in sorted(query)), ""))


def requisition(url, job_id=""):
    """Strong ATS identity; never merge different requisition IDs by title."""
    u = urlsplit(canonical_url(url))
    host, path = u.netloc, u.path
    checks = (
        (r"^/(?:[^/]+)/([0-9a-f-]{36})$", "ashby"),
        (r"^/([^/]+)/jobs/(\d+)$", "greenhouse"),
        (r"/jobs/(\d+)(?:/|$)", "icims"),
    )
    if host in {"jobs.ashbyhq.com", "you.ashbyhq.com"}:
        m = re.search(checks[0][0], path, re.I)
        if m:
            return f"ashby:{m.group(1).lower()}"
    if host == "job-boards.greenhouse.io":
        m = re.search(checks[1][0], path, re.I)
        if m:
            return f"greenhouse:{norm(m.group(1))}:{m.group(2)}"
    if "icims.com" in host:
        m = re.search(checks[2][0], path, re.I)
        if m:
            return f"icims:{norm(host.split('.')[0])}:{m.group(1)}"
    m = re.search(r"(?:_|/)(R\d{4,})(?:/|$)", path, re.I)
    if m:
        return f"workday:{m.group(1).lower()}"
    if job_id and not url:
        # Explicit IDs supplied by the tracker are useful when ATS URLs vary.
        m = re.search(r"(?:^|[-_])([0-9a-f]{8}-[0-9a-f-]{27,}|R\d{4,}|\d{7,})(?:$|[-_])", job_id, re.I)
        if m:
            return f"tracker:{m.group(1).lower()}"
    return ""


def key_for(company, title, url, job_id=""):
    req = requisition(url, job_id)
    if req:
        return req
    if canonical_url(url):
        return "url:" + canonical_url(url)
    return "pair:" + norm(company) + ":" + norm(title)


def read_csv(path):
    with path.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        return reader.fieldnames, list(reader)


def atomic_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def atomic_csv(path, fields, rows):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def load_state(path=None):
    path = path or STATE
    store = json.loads(path.read_text()) if path.exists() else {"version": 1, "updated_at": "", "applications": {}}
    # Re-key older URL/tracker aliases to the stable ATS ID. Preserve history.
    merged = {}
    rank = {"Not Started": 0, "In Progress": 1, "Manual Handoff": 2,
            "Submission Uncertain": 3, "Submitted": 4}
    for item in store["applications"].values():
        key = key_for(item.get("company", ""), item.get("title", ""),
                      item.get("official_url", ""), item.get("job_id", ""))
        item["key"] = key
        if key not in merged:
            merged[key] = item
            continue
        target = merged[key]
        if rank[item["state"]] > rank[target["state"]]:
            target["state"] = item["state"]
        target["history"].extend(item.get("history", []))
        for evidence in item.get("evidence", []):
            if evidence not in target["evidence"]:
                target["evidence"].append(evidence)
        for field in ("page_url", "progress", "next_action"):
            if item.get(field):
                target[field] = item[field]
    store["applications"] = merged
    return store


def entry(store, company, title, url, job_id=""):
    key = key_for(company, title, url, job_id)
    rows = store["applications"]
    if key not in rows:
        rows[key] = {"key": key, "company": company, "title": title, "job_id": job_id,
                     "official_url": canonical_url(url), "state": "Not Started", "history": [],
                     "evidence": [], "page_url": "", "progress": "", "next_action": ""}
    return rows[key]


def event(item, state, reason, **details):
    if state not in ALLOWED:
        raise ValueError(state)
    item["state"] = state
    item["history"].append({"at": now(), "state": state, "reason": reason, **details})


def sync_history(store, pool_rows, log_rows):
    """Import historical state without deleting or rewriting any source record."""
    for r in pool_rows:
        if r.get("status") == "Submitted" or "Manual Handoff" in (r.get("application_stage", "") + r.get("status", "")):
            item = entry(store, r["company"], r["job_title"], r["job_url"], r.get("job_id", ""))
            if r.get("status") == "Submitted" and item["state"] != "Submitted":
                event(item, "Submitted", "Imported existing Tracker submission", source="job_pool.csv")
            elif "Manual Handoff" in (r.get("application_stage", "") + r.get("status", "")) and item["state"] == "Not Started":
                event(item, "Manual Handoff", "Imported existing handoff", source="job_pool.csv")
            if r.get("submission_confirmation") and r["submission_confirmation"] not in item["evidence"]:
                item["evidence"].append(r["submission_confirmation"])
            if r.get("next_action") and item["state"] == "Manual Handoff":
                item["next_action"] = r["next_action"]
    for r in log_rows:
        item = entry(store, r["company"], r["job_title"], r["job_url"])
        if r.get("status") == "Submitted" and item["state"] != "Submitted":
            event(item, "Submitted", "Imported historical submitted attempt", source="application_log.csv")
        for field in ("submission_evidence", "confirmation_url", "confirmation_text"):
            if r.get(field) and r[field] not in item["evidence"]:
                item["evidence"].append(r[field])
    return store


def duplicate_report(log_rows):
    groups = {}
    for r in log_rows:
        if r.get("status") == "Submitted":
            key = key_for(r["company"], r["job_title"], r["job_url"])
            groups.setdefault(key, []).append(r)
    return [{"key": k, "company": rs[0]["company"], "title": rs[0]["job_title"],
             "attempt_dates": [r["attempt_date"] for r in rs], "count": len(rs),
             "evidence": [r["submission_evidence"] for r in rs]}
            for k, rs in groups.items() if len(rs) > 1]


def possible_title_matches(store, company, title, key):
    return [r["key"] for r in store["applications"].values()
            if r["key"] != key and norm(r["company"]) == norm(company)
            and norm(r["title"]) == norm(title)]


def ambiguous_submitted_match(store, company, title, key):
    """Only stop on title when at least one side lacks a strong requisition ID."""
    for other in store["applications"].values():
        if other["key"] == key or other["state"] != "Submitted":
            continue
        if norm(other["company"]) != norm(company) or norm(other["title"]) != norm(title):
            continue
        if key.startswith(("url:", "pair:")) or other["key"].startswith(("url:", "pair:")):
            return other["key"]
    return ""


def hard_exclusion(pool_rows, key):
    """Return a recorded hard exclusion for this exact requisition, if any."""
    for row in pool_rows:
        if key_for(row["company"], row["job_title"], row["job_url"], row.get("job_id", "")) != key:
            continue
        if block := stem_opt_block(row):
            return block
        for field in ("status", "eligibility_status", "sponsorship_status", "exclusion_reason", "skip_reason"):
            status = row.get(field, "") or ""
            if status.casefold().startswith("excluded") and not legacy_sponsorship_exclusion(status):
                return status
    return ""


def operate(args):
    with LOCK.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        pool_fields, pool_rows = read_csv(POOL)
        log_fields, log_rows = read_csv(LOG)
        store = sync_history(load_state(), pool_rows, log_rows)
        if args.command == "audit":
            submitted_records = [r for r in log_rows if r.get("status") == "Submitted"]
            result = {"duplicate_submitted_records": duplicate_report(log_rows),
                      "submitted_attempt_records": len(submitted_records),
                      "unique_submitted_requisitions": len({key_for(r["company"], r["job_title"], r["job_url"]) for r in submitted_records}),
                      "states": {s: sum(r["state"] == s for r in store["applications"].values()) for s in sorted(ALLOWED)},
                      "gmail_check": "External read required; this local guard does not access Gmail"}
        else:
            item = entry(store, args.company, args.title, args.url, args.job_id or "")
            state = item["state"]
            exclusion = hard_exclusion(pool_rows, item["key"])
            if args.command == "check":
                ambiguous = ambiguous_submitted_match(store, args.company, args.title, item["key"])
                result = {"key": item["key"], "state": state,
                          "allowed_to_start": state == "Not Started" and not ambiguous and not exclusion,
                          "allowed_to_submit": False,
                          "hard_exclusion": exclusion,
                          "possible_duplicate_needs_review": ambiguous,
                          "possible_same_title_other_ids": possible_title_matches(store, args.company, args.title, item["key"]),
                          "evidence": item["evidence"], "next_action": item["next_action"]}
            elif args.command == "begin":
                if exclusion:
                    raise SystemExit(f"HARD STOP: job_pool hard exclusion: {exclusion}")
                if state in {"Submitted", "Submission Uncertain"}:
                    raise SystemExit(f"HARD STOP: {state}; verify ATS/email before any retry")
                if state == "Manual Handoff":
                    raise SystemExit("HARD STOP: Manual Handoff; resolve user step and verify prior outcome")
                if ambiguous_submitted_match(store, args.company, args.title, item["key"]):
                    raise SystemExit("HARD STOP: same company/title has a submitted record without a comparable requisition ID; review manually")
                if state == "Not Started":
                    event(item, "In Progress", "Application page opened after history check")
                item["page_url"] = args.page_url or args.url
                item["progress"] = args.progress or item["progress"]
                result = {"key": item["key"], "state": item["state"], "page_url": item["page_url"]}
            elif args.command == "checkpoint":
                if state != "In Progress":
                    raise SystemExit(f"HARD STOP: checkpoint requires In Progress, found {state}")
                item["page_url"] = args.page_url or item["page_url"]
                item["progress"] = args.progress
                event(item, "In Progress", "Progress saved before external action")
                result = {"key": item["key"], "state": item["state"], "progress": item["progress"]}
            elif args.command == "arm-submit":
                # Refresh source files at the decision point. The write-ahead
                # state blocks repeat clicks after interruption or timeout.
                if state != "In Progress":
                    raise SystemExit(f"HARD STOP: submit requires In Progress, found {state}")
                if exclusion:
                    raise SystemExit(f"HARD STOP: job_pool hard exclusion: {exclusion}")
                if any(r.get("status") == "Submitted" and key_for(r["company"], r["job_title"], r["job_url"]) == item["key"] for r in log_rows):
                    raise SystemExit("HARD STOP: historical submitted attempt found")
                if ambiguous_submitted_match(store, args.company, args.title, item["key"]):
                    raise SystemExit("HARD STOP: ambiguous submitted company/title match; review requisition IDs")
                item["page_url"] = args.page_url or item["page_url"]
                item["progress"] = args.progress or item["progress"]
                event(item, "Submission Uncertain", "Write-ahead submit intent; do not click again after interruption")
                result = {"key": item["key"], "state": item["state"], "instruction": "One Submit click only; verify official result then record-confirmed"}
            elif args.command == "verified-no-submit":
                if state != "Submission Uncertain" or not args.verification or not args.evidence:
                    raise SystemExit("HARD STOP: require uncertain state, verification, and local evidence")
                evidence = (ROOT / args.evidence).resolve()
                if not evidence.is_relative_to(PRIVATE.resolve()) or not evidence.is_file():
                    raise SystemExit("Evidence file must exist under private/")
                if any(r.get("status") == "Submitted" and key_for(r["company"], r["job_title"], r["job_url"]) == item["key"] for r in log_rows):
                    raise SystemExit("HARD STOP: historical submitted attempt found")
                event(item, "In Progress", "ATS showed client-side validation errors; no submission occurred", verification=args.verification, evidence=args.evidence)
                item["evidence"].append(args.evidence)
                item["next_action"] = "Correct validation errors, recheck history, then arm-submit"
                result = {"key": item["key"], "state": item["state"], "verification": args.verification}
            elif args.command == "handoff":
                if state == "Submitted":
                    raise SystemExit("HARD STOP: already Submitted")
                event(item, "Manual Handoff", "User action required")
                item["page_url"] = args.page_url or args.url
                item["progress"] = args.progress or item["progress"]
                item["next_action"] = args.next_action
                result = {"key": item["key"], "state": item["state"], "next_action": item["next_action"]}
            elif args.command == "resume-handoff":
                if state != "Manual Handoff" or not args.verification:
                    raise SystemExit("HARD STOP: resume requires Manual Handoff plus --verification of user step and prior outcome")
                event(item, "In Progress", "User step complete; prior outcome checked", verification=args.verification)
                item["page_url"] = args.page_url or item["page_url"]
                item["next_action"] = "Recheck ATS/email and all fields before arm-submit"
                result = {"key": item["key"], "state": item["state"], "verification": args.verification}
            elif args.command == "user-reported-submit":
                if state != "Submitted":
                    event(item, "Submission Uncertain", "User reports submission; independent confirmation pending")
                item["next_action"] = "Verify official ATS page or confirmation email; do not submit again"
                result = {"key": item["key"], "state": item["state"], "next_action": item["next_action"]}
            elif args.command == "record-confirmed":
                if not args.confirmation_text or not args.evidence:
                    raise SystemExit("Confirmation text and local evidence path are required")
                evidence = (ROOT / args.evidence).resolve()
                if not evidence.is_relative_to(PRIVATE.resolve()) or not evidence.is_file():
                    raise SystemExit("Evidence file must exist under private/")
                if state != "Submitted":
                    event(item, "Submitted", "Official confirmation independently verified", evidence=args.evidence)
                if args.evidence not in item["evidence"]:
                    item["evidence"].append(args.evidence)
                item["next_action"] = "Await employer response; never resubmit same requisition"
                result = {"key": item["key"], "state": item["state"], "evidence": args.evidence}
            else:
                raise ValueError(args.command)
        store["updated_at"] = now()
        atomic_json(STATE, store)
        if args.command in {"begin", "checkpoint", "arm-submit", "verified-no-submit", "handoff", "resume-handoff", "user-reported-submit", "record-confirmed"}:
            changed = False
            for row in pool_rows:
                if key_for(row["company"], row["job_title"], row["job_url"], row.get("job_id", "")) != item["key"]:
                    continue
                row["application_stage"] = item["state"]
                if item["state"] in {"In Progress", "Submission Uncertain", "Submitted", "Manual Handoff"}:
                    row["status"] = item["state"]
                    row["applypilot_status"] = item["state"]
                if item["page_url"] and item["state"] != "Submitted":
                    row["next_action"] = item["next_action"] or "Resume from " + item["page_url"]
                if args.command == "record-confirmed":
                    if not row.get("submission_time"):
                        row["submission_time"] = args.submitted_at or "Exact submission time unknown; confirmed " + now()
                    row["submission_confirmation"] = args.confirmation_text + " Evidence: " + args.evidence
                    row["next_action"] = item["next_action"]
                changed = True
            if changed:
                atomic_csv(POOL, pool_fields, pool_rows)
            if args.command == "record-confirmed" and state != "Submitted" and not any(
                r.get("status") == "Submitted" and key_for(r["company"], r["job_title"], r["job_url"]) == item["key"]
                and args.evidence in r.get("submission_evidence", "") for r in log_rows
            ):
                record = {k: "" for k in log_fields}
                record.update({"attempt_date": args.submitted_at or "Exact submission time unknown; confirmed " + now(), "company": args.company, "job_title": args.title,
                               "job_url": args.url, "status": "Submitted", "submission_evidence": args.evidence,
                               "confirmation_text": args.confirmation_text,
                               "confirmation_url": args.page_url,
                               "notes": "Official confirmation independently verified; recorded by application_guard.py"})
                log_rows.append(record)
                atomic_csv(LOG, log_fields, log_rows)
        print(json.dumps(result, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["audit", "check", "begin", "checkpoint", "arm-submit", "verified-no-submit", "handoff", "resume-handoff", "user-reported-submit", "record-confirmed"])
    parser.add_argument("--company", default="")
    parser.add_argument("--title", default="")
    parser.add_argument("--url", default="")
    parser.add_argument("--job-id", default="")
    parser.add_argument("--page-url", default="")
    parser.add_argument("--progress", default="")
    parser.add_argument("--next-action", default="")
    parser.add_argument("--evidence", default="")
    parser.add_argument("--confirmation-text", default="")
    parser.add_argument("--verification", default="")
    parser.add_argument("--submitted-at", default="")
    args = parser.parse_args()
    if args.command != "audit" and (not args.company or not args.title or not args.url):
        parser.error("--company, --title and --url are required")
    operate(args)


if __name__ == "__main__":
    main()

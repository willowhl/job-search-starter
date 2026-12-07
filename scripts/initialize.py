"""Create an empty local workspace, optionally seeded with a fictional lead."""
import argparse
import csv
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / "private"
POOL_COLUMNS = (
    "job_id company job_title job_url country location status salary_original "
    "salary_min salary_max currency pay_period salary_fixed_confirmed "
    "required_qualifications resume_variant source source_checked_at posted_date "
    "stem_opt_screen stem_opt_block_quote stem_opt_block_source employer_eligibility_verified "
    "application_stage applypilot_status next_action submission_time submission_confirmation"
).split()
LOG_COLUMNS = (
    "attempt_date company job_title job_url platform status submission_evidence "
    "resume_used answers_used confirmation_url confirmation_text notes"
).split()


def create_json(name, data):
    try:
        with (PRIVATE / name).open("x", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
    except FileExistsError:
        pass


def create_csv(name, columns, items=()):
    try:
        with (PRIVATE / "dashboard" / name).open("x", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=columns)
            writer.writeheader()
            writer.writerows(items)
    except FileExistsError:
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="Seed a fictional lead on first initialization")
    args = parser.parse_args()
    os.umask(0o077)
    for folder in ("dashboard", "resumes", "evidence"):
        (PRIVATE / folder).mkdir(parents=True, mode=0o700, exist_ok=True)
    create_json("candidate_profile.json", {
        "meta": {"mode": "lead-finding-only", "facts_verified_by_resume": False},
        "candidate": {key: None for key in ("name", "email", "phone", "current_location", "linkedin_url")},
        "targets": {"role_families": [], "locations": [], "work_arrangements": []},
        "work_authorization": {"country": None, "status": "Needs user", "screen_stem_opt": False},
        "compensation": {},
        "confirmed_form_fields": {},
        "application_permissions": {"submit": False},
    })
    create_json("resume_registry.json", {"resumes": []})
    create_json("application_answer_bank.json", {"entries": []})
    create_json("pending_application_questions.json", {"questions": []})
    create_json("v3_policy.json", {"mode": "lead-finding-only"})
    jobs = []
    if args.demo:
        jobs = json.loads((ROOT / "examples/jobs.json").read_text(encoding="utf-8"))["jobs"]
    create_csv("job_pool.csv", POOL_COLUMNS, jobs)
    create_csv("application_log.csv", LOG_COLUMNS)
    print("Local workspace initialized. Existing files were preserved.")


if __name__ == "__main__":
    main()

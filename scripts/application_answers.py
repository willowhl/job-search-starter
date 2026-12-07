"""Local answer lookup and application gates for ApplyPilot. No browser or POSTs.

The agent must check semantics against the live question before requesting reuse.
All personal identity and authorization values stay in the canonical profile.
"""
import argparse
import json
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_text())


def reference(root, ref):
    filename, pointer = ref.split('#', 1)
    path = (root / filename).resolve()
    if not path.is_relative_to((root / 'private').resolve()):
        raise ValueError('Answer references must stay in private/')
    value = read(path)
    for key in pointer.strip('/').split('/'):
        value = value[key.replace('~1', '/').replace('~0', '~')]
    return value


def resolve(question_type, *, context=None, semantic_verified=False, as_of=None,
            root=ROOT):
    """Return an answer only after meaning, scope, conditions and date checks.

    Needs Verification is intentionally not an automatic Yes/No. Text relocation
    preferences cannot authorize a destination-specific relocation commitment.
    """
    bank = read(root / 'private/application_answer_bank.json')
    context = context or {}
    today = date.fromisoformat(as_of) if as_of else date.today()
    candidates = [e for e in bank['entries']
                  if e['question']['normalized_type'] == question_type]
    if not semantic_verified:
        return {'state': 'Needs Verification', 'reason': 'Live question semantics not checked'}
    for entry in candidates:
        if any(context.get(k) != v for k, v in entry['scope'].items()):
            continue
        if entry['expires_at'] and today > date.fromisoformat(entry['expires_at']):
            return {'state': 'Expired', 'entry_id': entry['id']}
        if entry['status'] != 'Confirmed' or entry['reuse_policy'] != 'Auto-reuse':
            return {'state': entry['status'], 'reason': entry['reuse_policy'],
                    'entry_id': entry['id']}
        answer = entry['answer']
        value = reference(root, answer['ref']) if 'ref' in answer else answer['value']
        if value is None:
            return {'state': 'Unconfirmed', 'entry_id': entry['id']}
        return {'state': 'Reusable', 'value': value, 'entry_id': entry['id'],
                'conditions': entry['conditions'], 'source': entry['source'],
                'verified_at': entry['verified_at']}
    return {'state': 'Unconfirmed', 'reason': 'No applicable scoped answer'}


def classify_issue(issue):
    """Use explicit evidence flags, never treat unknown as an explicit refusal."""
    if issue.get('explicit_incompatibility') or issue.get('binding_declaration'):
        return 'Hard Block'
    if issue.get('verification_challenge') or issue.get('automation_prohibited'):
        return 'Hard Block'
    if issue.get('known_location_conflict') or issue.get('identity_material_ambiguity'):
        return 'Hard Block'
    if issue.get('required_answer_unknown'):
        return 'Hard Block'
    if issue.get('owner') == 'employer':
        return 'Employer Verification Pending'
    return 'Soft Block'


def plan_fields(fields, *, context=None, root=ROOT):
    """Plan live fields after agent-reviewed semantic mapping, not keyword guessing."""
    automatic, held, optional = [], [], []
    for field in fields:
        result = resolve(field.get('normalized_type', ''), context=context,
                         semantic_verified=field.get('semantic_verified') is True,
                         root=root)
        item = {'field': field, 'resolution': result}
        if result['state'] == 'Reusable':
            automatic.append(dict(item, value=result['value']))
        elif field.get('required'):
            held.append(item)
        else:
            optional.append(item)
    return {'automatic_fields': automatic, 'held_required_fields': held,
            'optional_unanswered_fields': optional,
            'required_answers_verified': not held}


def submission_gate(checks, issues=(), max_submissions=3):
    required = ('user_authorized', 'live_job', 'core_fit_reviewed',
                'required_answers_verified', 'resume_hash_verified',
                'attachment_verified', 'form_readback_verified',
                'site_rules_reviewed', 'no_known_location_conflict',
                'no_independent_legal_action', 'no_challenge')
    missing = [k for k in required if checks.get(k) is not True]
    if checks.get('already_submitted') or checks.get('prior_submission_uncertain'):
        missing.append('duplicate_or_uncertain_submission')
    if checks.get('submitted_this_trial', 0) >= max_submissions:
        missing.append('trial_limit')
    classified = [dict(i, classification=classify_issue(i)) for i in issues]
    missing.extend(i.get('id', 'hard_issue') for i in classified
                   if i['classification'] == 'Hard Block')
    return {'auto_submit_allowed': not missing, 'hard_blocks': missing,
            'issues': classified,
            'note': 'Permission is not evidence of submission; require visible success afterward.'}


def pending_question(question, root=ROOT):
    """Persist a user-only required question once; caller batches open questions."""
    if question.get('owner') != 'applicant' or not question.get('required'):
        raise ValueError('Employer research and optional unknowns are not user blockers')
    path = root / 'private/pending_application_questions.json'
    data = read(path)
    key = (question['normalized_type'], json.dumps(question.get('scope', {}), sort_keys=True))
    for old in data['questions']:
        if (old['normalized_type'], json.dumps(old.get('scope', {}), sort_keys=True)) == key:
            old['affected_jobs'] = sorted(set(old.get('affected_jobs', []) +
                                              question.get('affected_jobs', [])))
            break
    else:
        data['questions'].append(dict(question, status='Unconfirmed'))
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def save_confirmed_answer(entry_id, answer, *, user_source, verified_at,
                          root=ROOT, reuse_policy='Auto-reuse'):
    """Record a real user reply, keep prior value and mark affected jobs resumable.

    This is a persistence function, not permission for an agent to invent a reply.
    Referenced personal facts must be updated in the canonical profile first.
    """
    if not user_source or not verified_at:
        raise ValueError('Explicit user reply provenance and date are required')
    path = root / 'private/application_answer_bank.json'
    bank = read(path)
    entry = next(e for e in bank['entries'] if e['id'] == entry_id)
    if entry['reuse_policy'] == 'Never auto-answer':
        raise ValueError('A stored answer cannot authorize an independent legal action')
    entry.setdefault('history', []).append({k: entry[k] for k in
        ('answer', 'source', 'verified_at', 'status', 'reuse_policy')})
    if 'ref' in entry['answer']:
        if reference(root, entry['answer']['ref']) != answer:
            raise ValueError('Update and verify the canonical profile before this reference')
    else:
        entry['answer'] = {'value': answer}
    entry.update(source=user_source, verified_at=verified_at, status='Confirmed',
                 reuse_policy=reuse_policy)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(bank, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)
    pending_path = root / 'private/pending_application_questions.json'
    pending = read(pending_path)
    jobs = set()
    for question in pending['questions']:
        if (question['normalized_type'] == entry['question']['normalized_type']
                and question.get('scope', {}) == entry['scope']):
            question.update(status='Confirmed', resolved_by=entry_id,
                            resolved_at=verified_at)
            jobs.update(question.get('affected_jobs', []))
    temporary = pending_path.with_suffix('.tmp')
    temporary.write_text(json.dumps(pending, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(pending_path)
    return {'resume_jobs': sorted(jobs), 'next':
            'Re-read live form, attachment and gates; do not blindly resubmit.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('question_type')
    parser.add_argument('--semantic-verified', action='store_true')
    parser.add_argument('--company')
    parser.add_argument('--job-id')
    args = parser.parse_args()
    print(json.dumps(resolve(args.question_type,
        semantic_verified=args.semantic_verified,
        context={'company': args.company, 'job_id': args.job_id}),
        ensure_ascii=False, indent=2))

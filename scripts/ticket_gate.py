"""Verify completion evidence for a ticket and its immediate dependencies."""
import argparse
import json
from pathlib import Path
import re
import subprocess

from check_skill_evidence import validate

ROOT = Path(__file__).resolve().parents[1]


def read_json(path):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError) as exc:
        raise SystemExit(f'BLOCKED: cannot read {path.name}: {exc}') from exc


def verify_review(ticket):
    marker = ROOT / 'evidence/completed' / f'{ticket}.json'
    if not marker.is_file():
        raise SystemExit(f'BLOCKED: {ticket} human reviewer completion record missing')
    approval = read_json(marker)
    if (
        not isinstance(approval, dict)
        or approval.get('status') != 'REVIEWED'
        or not isinstance(approval.get('reviewer'), str)
        or not approval['reviewer'].strip()
    ):
        raise SystemExit(f'BLOCKED: {ticket} has no reviewed completion record')
    revision = approval.get('revision')
    if not isinstance(revision, str) or not re.fullmatch(r'(?:[a-f0-9]{40}|[a-f0-9]{64})', revision):
        raise SystemExit(f'BLOCKED: {ticket} requires a full reviewed commit ID')

    path = ROOT / 'evidence/skills' / f'{ticket}.json'
    if not path.is_file():
        raise SystemExit(f'BLOCKED_SKILL_NOT_AVAILABLE: {ticket} skill evidence missing')
    evidence = read_json(path)
    if not isinstance(evidence, dict) or evidence.get('ticket') != ticket:
        raise SystemExit(f'BLOCKED: {ticket} skill evidence must identify the same ticket')
    if evidence.get('status') != 'READY_FOR_REVIEW':
        raise SystemExit(f'BLOCKED: {ticket} skill evidence is not READY_FOR_REVIEW')
    problems = validate(evidence)
    if problems:
        raise SystemExit(f'BLOCKED: {ticket} invalid skill evidence: {", ".join(problems)}')
    if evidence['revision'] != revision:
        raise SystemExit(f'BLOCKED: {ticket} reviewed revision does not match skill evidence')

    try:
        resolved = subprocess.run(
            ['git', 'rev-parse', '--verify', f'{revision}^{{commit}}'],
            cwd=ROOT, capture_output=True, text=True,
        )
        if resolved.returncode or resolved.stdout.strip() != revision:
            raise SystemExit(f'BLOCKED: {ticket} reviewed revision does not resolve to a local commit')
        ancestry = subprocess.run(
            ['git', 'merge-base', '--is-ancestor', revision, 'HEAD'],
            cwd=ROOT, capture_output=True, text=True,
        )
    except OSError as exc:
        raise SystemExit(f'BLOCKED: cannot verify {ticket} history with Git: {exc}') from exc
    if ancestry.returncode == 1:
        raise SystemExit(f'BLOCKED: {ticket} reviewed revision is outside current HEAD history')
    if ancestry.returncode:
        raise SystemExit(f'BLOCKED: {ticket} Git could not check the reviewed revision against HEAD')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('ticket')
    ticket = parser.parse_args().ticket
    tickets = {item['id']: item for item in read_json(ROOT / 'tickets/DEPENDENCIES.json')}
    if ticket not in tickets:
        raise SystemExit('BLOCKED: unknown ticket')
    for dependency in tickets[ticket]['depends_on']:
        verify_review(dependency)
    verify_review(ticket)
    print(f'STRUCTURAL_GATE_PASS: {ticket}. Authorised human review remains required.')


if __name__ == '__main__':
    main()

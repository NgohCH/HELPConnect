"""Completion markers must identify the reviewed code in the local history."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ticket_gate

REVIEWED = '1' * 40
HEAD = '2' * 40
UNRELATED = '3' * 40


class TestTicketGate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.repo = Path(temp.name)
        self.write('tickets/DEPENDENCIES.json', [
            {'id': 'T-001', 'depends_on': []},
            {'id': 'T-002', 'depends_on': ['T-001']},
        ])
        self.skill = {
            'host': 'Isolated test fixture',
            'setup_transcript': 'fixture',
            'skills': [
                {'name': name, 'status': 'INVOKED', 'transcript': 'fixture'}
                for name in ('implement', 'tdd', 'code-review')
            ],
            'red_test': {'command': 'fixture', 'exit_code': 1},
            'green_test': {'command': 'fixture', 'exit_code': 0},
            'standards_review': 'fixture',
            'spec_review': 'fixture',
            'rollback': 'fixture',
        }
        for ticket in ('T-001', 'T-002'):
            self.evidence(ticket, REVIEWED)
            self.marker(ticket, REVIEWED)

    def write(self, path, data):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data), encoding='utf-8')

    def evidence(self, ticket, revision):
        self.write(f'evidence/skills/{ticket}.json', dict(self.skill, ticket=ticket, revision=revision, status="READY_FOR_REVIEW"))

    def marker(self, ticket, revision):
        self.write(f'evidence/completed/{ticket}.json', {
            'status': 'REVIEWED', 'reviewer': 'Isolated test fixture', 'revision': revision,
        })

    def run_command(self, args, **kwargs):
        if args[:2] == ['git', 'rev-parse']:
            revision = args[-1].removesuffix('^{commit}')
            return subprocess.CompletedProcess(args, 0, stdout=revision + '\n')
        if args[:3] == ['git', 'merge-base', '--is-ancestor']:
            return subprocess.CompletedProcess(args, int(args[3] == UNRELATED))
        self.fail(f'Unexpected subprocess call: {args}')

    def gate(self, ticket):
        with patch.object(ticket_gate, 'ROOT', self.repo), \
                patch.object(ticket_gate.subprocess, 'run', side_effect=self.run_command), \
                patch.object(sys, 'argv', ['ticket_gate.py', ticket]), \
                redirect_stdout(io.StringIO()) as out:
            ticket_gate.main()
        return out.getvalue()

    def test_accepts_matching_review_on_an_ancestor(self):
        for ticket in ('T-001', 'T-002'):
            with self.subTest(ticket=ticket):
                self.assertIn('STRUCTURAL_GATE_PASS', self.gate(ticket))

    def test_rejects_different_marker_even_when_both_commits_exist(self):
        self.marker('T-001', HEAD)
        for ticket in ('T-001', 'T-002'):
            with self.subTest(ticket=ticket):
                with self.assertRaisesRegex(SystemExit, 'reviewed revision does not match skill evidence'):
                    self.gate(ticket)

    def test_rejects_evidence_and_marker_for_commit_outside_head_history(self):
        self.evidence('T-001', UNRELATED)
        self.marker('T-001', UNRELATED)
        with self.assertRaisesRegex(SystemExit, 'reviewed revision is outside current HEAD history'):
            self.gate('T-001')

    def test_rejects_evidence_without_explicit_readiness(self):
        for status in ('BLOCKED', 'UNKNOWN', None):
            evidence = dict(self.skill, ticket='T-001', revision=REVIEWED)
            if status is None:
                evidence.pop('status', None)
            else:
                evidence['status'] = status
            self.write('evidence/skills/T-001.json', evidence)
            for ticket in ('T-001', 'T-002'):
                with self.subTest(status=status, ticket=ticket):
                    with self.assertRaisesRegex(SystemExit, 'skill evidence is not READY_FOR_REVIEW'):
                        self.gate(ticket)

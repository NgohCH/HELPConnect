"""SC-09/SC-11 replay of a mixed scoped result on an older writer's ledger."""

from datetime import datetime, timedelta, timezone
import unittest

from app.case_api import load_workflow
from app.department_workflow import OlaPolicy
from app.workflow import SlaPolicy


START = datetime(2026, 1, 1, tzinfo=timezone.utc)
FACTS = dict.fromkeys(('finance', 'registry'), 'fixture-a')


def at(seconds):
    return (START + timedelta(seconds=seconds)).isoformat()


def row(version, second, action, *, correlation=None, key=None, outcome=None, **request):
    return {
        'version': version, 'occurred_at': at(second), 'request': {'action': action, **request},
        'outcome': outcome or {'contract': 2}, 'assignment_response': None,
        'provenance': {'authorised': True, 'correlation': correlation, 'connector_key': key},
    }


def observation(version, second, completion, fact, correlation, targets):
    return row(
        version, second, 'connector_result', expected_version=version - 1, cycle=0, targets=targets,
        correlation=correlation, key=f'access-check-{version - 1}',
        outcome={'contract': 3, 'timed_out': False, 'unavailable': False,
                 'completed_at': at(completion), 'fact': fact},
    )


def ledger():
    completion = {
        'status': 'completed', 'assigned_at': at(90), 'terminal_at': at(90), 'deadline': at(190),
        'elapsed_seconds': 0, 'threshold_seconds': 100, 'breached': False,
    }
    actions = [
        row(2, 2, 'start', department='finance'),
        row(3, 3, 'complete', department='finance', evidence='fixture-a'),
        row(4, 4, 'start', department='registry'),
        row(5, 5, 'complete', department='registry', evidence='fixture-a', correlation='first'),
        observation(6, 6, 90, None, 'first', {'it': FACTS, 'parking': FACTS}),
        row(7, 7, 'start', department='it'),
        row(8, 8, 'complete', department='it', evidence='fixture-a', correlation='second'),
        observation(9, 10, 9, 'fixture-a', 'second', {'library': {'it': 'fixture-a'}, 'parking': FACTS}),
        row(10, 11, 'start', department='library'),
    ]
    actions[6]['completed_task_response'] = {**completion, 'internal_note': 'synthetic'}
    rules = {
        'finance': {'ola_seconds': 100},
        'registry': {'ola_seconds': 100},
        'it': {'ola_seconds': 100, 'prerequisites': list(FACTS), 'connector': 'check'},
        'parking': {'ola_seconds': 100, 'prerequisites': list(FACTS), 'connector': 'evidence'},
        'library': {'ola_seconds': 100, 'prerequisites': ['it'], 'connector': 'check'},
    }
    return {
        'id': 'synthetic', 'owner': 'osc', 'accepted_at': at(0), 'actions': actions,
        'policy': {'sla_version': SlaPolicy.version, 'ola_version': OlaPolicy.version,
                   'sla': {}, 'ola': {}, 'tasks': rules},
    }, completion


def project(record):
    return load_workflow(record).project(START + timedelta(seconds=12), 10)


class HistoricalReplayTest(unittest.TestCase):
    def test_sc_11_partitions_mixed_current_and_historical_targets(self):
        record, completion = ledger()
        view = project(record)
        review, = view['osc_reviews']
        self.assertEqual(review['verification'], 'verified')
        self.assertEqual(review['recorded_terminal_tasks']['it'], completion)
        self.assertEqual(review['actions'], [
            {'action': 'start', 'version': 7, 'department': 'it'},
            {'action': 'complete', 'version': 8, 'department': 'it'},
            {'action': 'connector_result', 'version': 9, 'department': 'library'},
            {'action': 'start', 'version': 10, 'department': 'library'},
        ])
        self.assertEqual(load_workflow(record).replay_retry_holds(), {'it'})
        self.assertEqual(view['tasks']['parking']['status'], 'assigned')
        self.assertEqual(view['tasks']['parking']['assigned_at'], at(10))
        self.assertIsNone(view['tasks']['library']['assigned_at'])

    def test_sc_11_mismatched_dispatch_evidence_does_not_assign_current_targets(self):
        controls = (
            ('request', 'targets', {'library': {'it': 'fixture-b'}, 'parking': FACTS}),
            ('request', 'targets', {'library': {'it': 'fixture-a'}, 'parking': {}}),
            ('request', 'targets', {'parking': FACTS}),
            ('request', 'cycle', False),
            ('provenance', 'correlation', 'unrelated'),
            ('provenance', 'connector_key', 'access-check-4'),
            ('outcome', 'completed_at', at(7)),
        )
        for section, field, value in controls:
            with self.subTest(field=field, value=value):
                record, _ = ledger()
                record['actions'][7][section][field] = value
                view = project(record)
                self.assertEqual(view['osc_reviews'][0]['verification'], 'unverified')
                self.assertEqual(view['tasks']['parking']['status'], 'blocked')
                self.assertIsNone(view['tasks']['parking']['assigned_at'])
                self.assertIsNone(view['tasks']['library']['assigned_at'])

    def test_sc_09_discards_unsupported_historical_clocks_with_valid_arithmetic(self):
        for seconds in (89, 1000, 99_000_000):
            with self.subTest(seconds=seconds):
                record, _ = ledger()
                record['actions'][6]['completed_task_response'].update(
                    assigned_at=at(seconds), terminal_at=at(seconds), deadline=at(seconds + 100),
                )
                view = project(record)
                task = view['osc_reviews'][0]['recorded_terminal_tasks']['it']
                self.assertEqual(task['status'], 'completed')
                self.assertEqual(task['threshold_seconds'], 100)
                for key in ('assigned_at', 'terminal_at', 'deadline', 'elapsed_seconds'):
                    self.assertIsNone(task[key])
                self.assertNotIn('internal_note', task)

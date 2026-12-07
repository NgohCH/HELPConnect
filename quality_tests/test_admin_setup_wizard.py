"""F-08 acceptance checks at the administrator wizard command line."""

import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch


from quality_tests.wizard_fixture_engine import FixtureEngine


ROOT = Path(__file__).resolve().parents[1]
WIZARD = ROOT / 'scripts/admin_setup_wizard.sh'


class TestAdminSetupWizard(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.calls = self.directory / 'calls'
        self.repository = self.directory / 'repo'
        (self.repository / 'scripts').mkdir(parents=True)
        (self.repository / 'integration_tests').mkdir()
        (self.repository / 'db/migrations').mkdir(parents=True)
        (self.repository / 'db/migrations/001_case_ledger.sql').write_text('SELECT 1;\n', encoding='utf-8')
        (self.repository / 'integration_tests/test_t009_readiness.py').write_text('', encoding='utf-8')
        self.engine = FixtureEngine(self.directory, self.repository)
        self.addCleanup(self.engine.close)
        source = ROOT / 'scripts/wizard_docker.py'
        shutil.copyfile(source, self.repository / 'scripts/engine_under_test.py')
        shutil.copyfile(ROOT / 'quality_tests/wizard_fixture_cli.py', self.repository / 'scripts/fake_cli.py')
        shutil.copyfile(ROOT / 'quality_tests/wizard_fixture_client.py', self.repository / 'scripts/wizard_docker.py')
        self.wizard = self.repository / 'scripts' / WIZARD.name
        if WIZARD.exists():
            shutil.copyfile(WIZARD, self.wizard)
        (self.repository / '.env').write_text('SYNTHETIC-SECRET-CANARY\n', encoding='utf-8')
        shell_fixture = self.directory / 'shell-fixture.sh'
        shell_fixture.write_text("""
docker() { return 9; }
sleep() { :; }
uname() {
    printf '%s\\n' "${TEST_PLATFORM:-Linux}"
}
git() {
    case "$*" in
        'rev-parse --verify HEAD') printf '%040d\\n' 3;;
        '--no-optional-locks -c core.fsmonitor=false status --porcelain=v1 --untracked-files=all') ;;
        *) return 9;;
    esac
}
""", encoding='utf-8')
        self.env = dict(os.environ, BASH_ENV=str(shell_fixture), TEST_ENGINE_PORT=str(self.engine.server.server_port),
                        TEST_DOCKER_CALLS=str(self.calls), TEST_FIXTURE_ID=str(self.directory / 'fixture'),
                        TEST_DIAGNOSTIC='SYNTHETIC-SECRET-CANARY',
                        DOCKER_HOST='tcp://unapproved.invalid:2375', DOCKER_CONTEXT='unapproved')

    def tearDown(self):
        cid = f'{2:064d}'
        allowed = {
            ('GET', '/info'), ('GET', '/containers/json'), ('POST', '/containers/create'),
            ('POST', f'/containers/{cid}/start'), ('GET', f'/containers/{cid}/json'),
            ('DELETE', f'/containers/{cid}'),
        }
        self.assertFalse(set(self.engine.http_calls) - allowed,
                         f'Unexpected Docker HTTP operations: {set(self.engine.http_calls) - allowed}')

    def run_wizard(self, *options, answers='', **overrides):
        first_create = len(self.engine.creates)
        self.engine.options = overrides
        self.engine.connections = 0
        bash = 'bash'
        if os.name == 'nt':
            git_bash = Path(os.environ.get('ProgramFiles', r'C:\Program Files')) / 'Git/bin/bash.exe'
            if git_bash.is_file():
                bash = str(git_bash)
        self.engine.retry = lambda run: self.run_wizard('--cleanup', run, TEST_BLOCK_REMOVAL='1')
        result = subprocess.run([bash, str(self.wizard), *options], cwd=self.repository,
                                input=answers.encode('utf-8'), env=dict(self.env, **overrides),
                                capture_output=True, timeout=20)
        result = subprocess.CompletedProcess(result.args, result.returncode,
                                           result.stdout.decode('utf-8'), result.stderr.decode('utf-8'))

        for method, query, body in self.engine.creates[first_create:]:
            self.assertEqual(method, 'POST')
            self.assertEqual(query, {'name': ['helpconnect-t004-pg']})
            self.assertEqual(body['Labels'], {'helpconnect.wizard.run': self.run_id(result)})
            self.assertEqual(body['HostConfig'], {'NetworkMode': 'none', 'AutoRemove': True,
                                                 'Tmpfs': {'/var/lib/postgresql/data': 'rw,size=256m'}})
        return result

    def snapshot(self):
        return {p.relative_to(self.repository): p.read_bytes() for p in self.repository.rglob('*') if p.is_file()}

    def test_f08_preflight_and_dry_run_are_read_only(self):
        before = self.snapshot()
        checked = self.run_wizard('--preflight')
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn('PASS: read-only preflight', checked.stdout)
        planned = self.run_wizard('--dry-run')
        self.assertEqual(planned.returncode, 0, planned.stdout + planned.stderr)
        self.assertIn('Dry run', planned.stdout)
        self.assertIn('approved secret store', planned.stdout)
        self.assertIn('rollback', planned.stdout.lower())
        calls = self.calls.read_text(encoding='utf-8').splitlines()
        self.assertTrue(calls)
        self.assertTrue(all(call.startswith('unix:///var/run/docker.sock ') for call in calls), calls)
        expected = ['version --format {{.Server.Version}}', 'compose version --short',
                    'image inspect --format {{.Id}} postgres:16']
        self.assertEqual([call.split(' ', 1)[1] for call in calls], expected * 2)
        self.assertNotIn(self.env['TEST_DIAGNOSTIC'], checked.stdout + checked.stderr + planned.stdout + planned.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_f08_rejects_unrecognised_input_without_echo_or_docker(self):
        invalid = self.run_wizard(self.env['TEST_DIAGNOSTIC'])
        self.assertEqual(invalid.returncode, 2)
        self.assertNotIn(self.env['TEST_DIAGNOSTIC'], invalid.stdout + invalid.stderr)
        self.assertFalse(self.calls.exists())
        declined = self.run_wizard(answers=self.env['TEST_DIAGNOSTIC'] + '\n')
        self.assertNotEqual(declined.returncode, 0)
        self.assertNotIn(self.env['TEST_DIAGNOSTIC'], declined.stdout + declined.stderr)
        self.assertFalse(self.calls.exists())

    def test_f08_secure_handoff_decline_has_no_mutation_or_secret_echo(self):
        result = self.run_wizard(answers='y\ny\n' + self.env['TEST_DIAGNOSTIC'] + '\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('approved secret store', result.stdout)
        self.assertIn('secure handoff was not confirmed', result.stderr)
        self.assertNotIn(self.env['TEST_DIAGNOSTIC'], result.stdout + result.stderr)
        self.assertNotIn('POST /containers/create', self.calls.read_text(encoding='utf-8'))

    def test_f08_failure_rolls_back_the_owned_fixture_even_if_renamed(self):
        result = self.run_wizard('--verify')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unable to seed the synthetic ledger', result.stderr)
        self.assertIn('PASS: rollback', result.stdout)
        self.assertNotIn(self.env['TEST_DIAGNOSTIC'], result.stdout + result.stderr)
        self.assertFalse(Path(self.env['TEST_FIXTURE_ID']).exists())
        removal = [call for call in self.calls.read_text(encoding='utf-8').splitlines()
                   if 'DELETE /containers/' in call]
        self.assertEqual(removal, ['DELETE /containers/' + f'{2:064d}'])

    def test_f08_rollback_recovers_fixture_when_create_reply_is_lost(self):
        result = self.run_wizard('--verify', TEST_LOST_REPLY='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Unable to start the disposable PostgreSQL fixture', result.stderr)
        self.assertIn('PASS: rollback left no owned fixture', result.stdout)
        self.assertNotIn(self.env['TEST_DIAGNOSTIC'], result.stdout + result.stderr)
        self.assertFalse(Path(self.env['TEST_FIXTURE_ID']).exists())

    def test_f08_reviewed_revision_mismatch_stops_before_handoff(self):
        result = self.run_wizard(answers='y\r\nn\r\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('reviewed candidate', result.stdout)
        self.assertNotIn('Stage 4/7', result.stdout)
        self.assertNotIn('POST /containers/create', self.calls.read_text(encoding='utf-8'))

    def test_f08_verification_fails_closed_if_its_container_disappears(self):
        from app.case_api import ApiError, postgres_fixture

        container_id = f'{2:064x}'
        missing = subprocess.CompletedProcess([], 1, '', 'No such container')
        with patch.dict(os.environ, {'HELP_LEDGER_CONTAINER_ID': container_id}), \
                patch('app.case_api.subprocess.run', return_value=missing) as run:
            with self.assertRaises(ApiError) as error:
                postgres_fixture('helpconnect_t004', 'SELECT p FROM input', {})
        self.assertEqual(error.exception.status, 503)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][3], container_id)

    def run_id(self, result):
        match = re.search(r'Verification run: ([0-9a-f]{32})', result.stdout)
        self.assertIsNotNone(match, result.stdout + result.stderr)
        return match[1]

    def test_f08_delayed_create_remains_pending_then_cleanup_is_repeatable(self):
        pending = self.run_wizard('--verify', TEST_LOST_REPLY='1', TEST_DEFER_VISIBILITY='1')
        run_id = self.run_id(pending)
        self.assertNotEqual(pending.returncode, 0)
        self.assertIn('cleanup pending', pending.stderr.lower())
        self.assertIn(run_id, pending.stderr)
        self.assertNotIn('PASS: rollback', pending.stdout)

        invisible = self.run_wizard('--cleanup', run_id, TEST_DEFER_VISIBILITY='1')
        self.assertNotEqual(invisible.returncode, 0)
        self.assertIn('cleanup pending', invisible.stderr.lower())
        self.assertNotIn('PASS: rollback', invisible.stdout)
        self.assertNotIn('DELETE /containers/', self.calls.read_text(encoding='utf-8'))

        # Model unrelated resources alongside the run fixture, including a container
        # that now holds the original name.
        unrelated = self.directory / 'unrelated-volume'
        unrelated.write_text('unrelated', encoding='utf-8')
        cleanup = self.run_wizard('--cleanup', run_id, TEST_NAME_IN_USE='1')
        self.assertEqual(cleanup.returncode, 0, cleanup.stdout + cleanup.stderr)
        self.assertIn('PASS: rollback', cleanup.stdout)
        self.assertFalse(Path(self.env['TEST_FIXTURE_ID']).exists())
        repeated = self.run_wizard('--cleanup', run_id, TEST_NAME_IN_USE='1')
        self.assertEqual(repeated.returncode, 0, repeated.stdout + repeated.stderr)
        self.assertIn('PASS: rollback', repeated.stdout)
        unavailable = self.run_wizard('--cleanup', run_id, TEST_LIST_UNAVAILABLE='1')
        self.assertNotEqual(unavailable.returncode, 0)
        self.assertIn('cleanup pending', unavailable.stderr.lower())
        self.assertNotIn('PASS: rollback', unavailable.stdout)
        calls = self.calls.read_text(encoding='utf-8').splitlines()
        self.assertEqual([line for line in calls if 'DELETE /containers/' in line],
                         ['DELETE /containers/' + f'{2:064d}'])
        for call in calls:
            arguments = call.split()[1:]
            self.assertTrue({'volume', 'prune'}.isdisjoint(arguments),
                            f'Prohibited Docker CLI command: {call}')
        self.assertEqual(unrelated.read_text(encoding='utf-8'), 'unrelated')

    def test_f08_concurrent_retry_cannot_reuse_a_pre_settlement_empty_lookup(self):
        pending = self.run_wizard('--verify', TEST_LOST_REPLY='1', TEST_DEFER_VISIBILITY='1')
        run_id = self.run_id(pending)
        self.assertIn('cleanup pending', pending.stderr.lower())

        cleanup = self.run_wizard('--cleanup', run_id, TEST_SETTLE_DURING_LOOKUP='1')
        self.assertTrue(Path(self.env['TEST_FIXTURE_ID'] + '.overlap').exists())
        self.assertTrue(self.engine.overlap_settled, 'Second caller must settle the create while the fixture still exists')
        self.assertEqual(cleanup.returncode, 0, cleanup.stdout + cleanup.stderr)
        self.assertIn('PASS: rollback', cleanup.stdout)
        self.assertFalse(Path(self.env['TEST_FIXTURE_ID']).exists(),
                         'Cleanup reported success using an empty lookup from before settlement')

    def test_f08_definitive_pre_dispatch_failure_can_confirm_absence(self):
        rejected = self.run_wizard('--verify', TEST_NAME_IN_USE='1')
        run_id = self.run_id(rejected)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('fixture name is already in use', rejected.stderr)
        self.assertIn('PASS: rollback', rejected.stdout)
        cleanup = self.run_wizard('--cleanup', run_id, TEST_NAME_IN_USE='1')
        self.assertEqual(cleanup.returncode, 0, cleanup.stdout + cleanup.stderr)
        self.assertIn('PASS: rollback', cleanup.stdout)
        calls = self.calls.read_text(encoding='utf-8')
        self.assertNotIn('POST /containers/create', calls)
        self.assertNotIn('DELETE /containers/', calls)

    def test_f08_cleanup_preserves_fixture_on_engine_or_label_mismatch(self):
        pending = self.run_wizard('--verify', TEST_LOST_REPLY='1', TEST_DEFER_VISIBILITY='1')
        run_id = self.run_id(pending)
        for options in ({'TEST_DOCKER_ENGINE': 'other-engine'}, {'TEST_LABEL_MISMATCH': '1'}):
            with self.subTest(options=options):
                result = self.run_wizard('--cleanup', run_id, **options)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('cleanup pending', result.stderr.lower())
                self.assertNotIn('PASS: rollback', result.stdout)
                self.assertTrue(Path(self.env['TEST_FIXTURE_ID']).exists())
        self.assertNotIn('DELETE /containers/', self.calls.read_text(encoding='utf-8'))

    def test_f08_replacement_cannot_confirm_absence_or_receive_create(self):
        initial = self.run_wizard('--verify', TEST_BLOCK_REMOVAL='1')
        run_id = self.run_id(initial)
        for flags in ({'TEST_ALTERNATE': '1'}, {'TEST_CLOSE_AFTER_ID': '1'}):
            retry = self.run_wizard('--cleanup', run_id, **flags)
            self.assertNotEqual(retry.returncode, 0)
            self.assertIn('Cleanup pending for run ' + run_id, retry.stderr)
            self.assertNotIn('PASS: rollback', retry.stdout)
            self.assertTrue(self.engine.fixture.exists())
        self.calls.write_text('', encoding='utf-8')
        # Identity, name and create each open a connection. Cut the identity
        # connection before dispatch and check that no POST reaches a replacement.
        rejected = self.run_wizard('--verify', TEST_REPLACE_AT_CREATE='1')
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn('Unable to start the disposable PostgreSQL fixture', rejected.stderr)
        self.assertNotIn('POST /containers/create', self.calls.read_text(encoding='utf-8'))

        replaced_run = self.run_id(rejected)
        for _ in range(2):
            retry = self.run_wizard('--cleanup', replaced_run)
            self.assertEqual(retry.returncode, 0, retry.stderr)
            self.assertIn('PASS: rollback', retry.stdout)

    def test_f08_lost_start_after_auto_removal_preserves_create_evidence(self):
        original = self.engine.respond
        settled_before_start = []

        def lose_start(method, path, body, replaced):
            if method == 'POST' and path.path.endswith('/start'):
                run = self.engine.creates[-1][2]['Labels']['helpconnect.wizard.run']
                settled_before_start.append((self.repository / '.evidence-local/t010-cleanup' / run / 'settled').is_dir())
                self.engine.fixture.unlink()
                return 500, 'stall'
            return original(method, path, body, replaced)

        self.engine.respond = lose_start
        result = self.run_wizard('--verify')
        self.assertEqual(settled_before_start, [True])
        run = self.run_id(result)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.engine.fixture.exists())
        self.assertIn('PASS: rollback', result.stdout)
        retry = self.run_wizard('--cleanup', run)
        self.assertEqual(retry.returncode, 0, retry.stderr)

    def test_f08_cleanup_interrupt_and_budget_cover_interpreter_selection(self):
        run = self.run_id(self.run_wizard('--verify', TEST_NAME_IN_USE='1'))
        fixture = Path(self.env['BASH_ENV'])
        original = fixture.read_text(encoding='utf-8')
        for setup in ('kill -TERM "$$"; command sleep 1', 'command sleep 15'):
            with self.subTest(setup=setup):
                fixture.write_text(original + '\npython3() { ' + setup + '; return 1; }\n', encoding='utf-8')
                started = time.monotonic()
                result = self.run_wizard('--cleanup', run)
                self.assertLessEqual(time.monotonic() - started, 12)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Cleanup pending for run ' + run, result.stderr)
                self.assertIn('--cleanup ' + run, result.stderr)
                self.assertNotIn('PASS: rollback', result.stdout)
        fixture.write_text(original, encoding='utf-8')
        retry = self.run_wizard('--cleanup', run)
        self.assertEqual(retry.returncode, 0, retry.stderr)

    def test_f08_stalled_listing_preserves_retry_within_deadline(self):
        initial = self.run_wizard('--verify', TEST_BLOCK_REMOVAL='1')
        run_id = self.run_id(initial)
        started = time.monotonic()
        stalled = self.run_wizard('--cleanup', run_id, TEST_STALLED_LIST='1')
        self.assertLess(time.monotonic() - started, 6)
        self.assertNotEqual(stalled.returncode, 0)
        self.assertIn('Cleanup pending for run ' + run_id, stalled.stderr)
        self.assertIn('--cleanup ' + run_id, stalled.stderr)
        self.assertNotIn('PASS: rollback', stalled.stdout)
        retry = self.run_wizard('--cleanup', run_id)
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertFalse(self.engine.fixture.exists())

    def test_f08_occupied_fixture_name_fails_closed(self):
        result = self.run_wizard('--verify', TEST_NAME_IN_USE='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('fixture name is already in use', result.stdout + result.stderr)
        self.assertNotIn(self.env['TEST_DIAGNOSTIC'], result.stdout + result.stderr)
        self.assertNotIn('POST /containers/create', self.calls.read_text(encoding='utf-8'))

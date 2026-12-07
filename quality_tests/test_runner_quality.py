"""Negative test: ensure shell wrapper propagates a failed subprocess despite logging."""
import os
from pathlib import Path
import subprocess
import tempfile
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]

class TestFailClosedRunner(unittest.TestCase):
    def test_required_suites_reject_skips_and_empty_discovery(self):
        for suite_name in ('tests', 'quality_tests'):
            for scenario in ('skipped', 'empty'):
                with self.subTest(suite=suite_name, scenario=scenario), tempfile.TemporaryDirectory() as folder:
                    path = Path(folder)
                    for name in ('tests', 'quality_tests'):
                        (path / name).mkdir()
                    if suite_name == 'quality_tests':
                        (path / 'tests' / 'test_unit.py').write_text(
                            'import unittest\nclass Unit(unittest.TestCase):\n def test_pass(self): pass\n',
                            encoding='utf-8',
                        )
                    if scenario == 'skipped':
                        (path / suite_name / 'test_skip.py').write_text(
                            'import unittest\nclass Skip(unittest.TestCase):\n @unittest.skip("fixture")\n def test_skip(self): pass\n',
                            encoding='utf-8',
                        )
                    result = subprocess.run(
                        ['sh', str(ROOT / 'scripts' / 'test_local.sh')],
                        cwd=folder, capture_output=True, text=True,
                    )
                    expected = 'required tests were skipped' if scenario == 'skipped' else 'no required tests ran'
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn(expected, result.stdout + result.stderr)

    def test_required_suites_reject_expected_failures(self):
        for suite_name in ('tests', 'quality_tests'):
            with self.subTest(suite=suite_name), tempfile.TemporaryDirectory() as folder:
                suite = Path(folder) / suite_name
                suite.mkdir()
                (suite / 'test_fixture.py').write_text(
                    'import unittest\nclass Bad(unittest.TestCase):\n'
                    ' @unittest.expectedFailure\n def test_failure(self): self.fail("intentional")\n',
                    encoding='utf-8',
                )
                result = subprocess.run(
                    [sys.executable, str(ROOT / 'scripts/run_required_tests.py'), suite_name],
                    cwd=folder, capture_output=True, text=True,
                )
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertIn('required tests had expected failures', result.stderr)

    def test_unit_fail_propagates(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            (path/'tests').mkdir()
            (path/'tests'/'test_intentional_failure.py').write_text('import unittest\nclass Bad(unittest.TestCase):\n def test_failure(self): self.fail("intentional")\n')
            (path/'scripts').mkdir()
            # Run actual existing runner from temp repo with tests injected.
            env=os.environ.copy()
            result=subprocess.run(['sh',str(ROOT/'scripts/test_local.sh')],cwd=folder,env=env,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0, result.stdout + result.stderr)
            self.assertIn('FAIL: unit tests',result.stderr)
            self.assertIn('AssertionError: intentional', (path / '.evidence-local' / 'unit.log').read_text())

    def test_evidence_validator_rejects_absent_skills(self):
        sys.path.insert(0,str(ROOT/'scripts'))
        from check_skill_evidence import validate
        data={"ticket":"T-001","revision":"abc","host":"codex","setup_transcript":"setup.txt","skills":[],"red_test":{"command":"pytest","exit_code":1},"green_test":{"command":"pytest","exit_code":0},"standards_review":"r1","spec_review":"r2","rollback":"reset"}
        self.assertTrue(validate(data))

if __name__ == '__main__': unittest.main()

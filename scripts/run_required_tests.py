"""Run a required unittest suite and reject skipped, expected-failure or empty discovery."""

import argparse
from pathlib import Path
import sys
import unittest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', choices=('tests', 'quality_tests', 'integration_tests'))
    args = parser.parse_args()
    sys.path.insert(0, str(Path.cwd()))
    suite = unittest.defaultTestLoader.discover(args.directory)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if result.testsRun == 0:
        print(f'FAIL: {args.directory}: no required tests ran', file=sys.stderr)
        return 1
    if result.skipped:
        print(f'FAIL: {args.directory}: {len(result.skipped)} required tests were skipped', file=sys.stderr)
        return 1
    if result.expectedFailures:
        print(f'FAIL: {args.directory}: {len(result.expectedFailures)} required tests had expected failures', file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == '__main__':
    raise SystemExit(main())

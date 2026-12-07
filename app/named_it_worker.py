"""Run one case-owned dependent check on a disposable synthetic ledger."""

import argparse
import json
import os
import re

from app.case_api import ApiError, postgres_fixture


OUTCOMES = ('fixture-a', 'fixture-b')


def run_next_check(database, *, outcome='fixture-a'):
    if outcome not in OUTCOMES:
        raise ValueError('Unknown synthetic check outcome')
    return postgres_fixture(database, 'SELECT case_ledger.run_named_it_check(p) FROM input',
                            {'outcome': outcome}, role='helpconnect_named_check_worker')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--container', required=True, help='Full ID of the disposable pilot container')
    parser.add_argument('--outcome', choices=OUTCOMES, default='fixture-a')
    args = parser.parse_args()
    if os.getenv('APP_ENV') != 'development' or os.getenv('HELP_SYNTHETIC_ENGINEER_HANDOVER') not in ('0', '1'):
        parser.error('The synthetic handover worker requires explicit development opt-in')
    if not re.fullmatch('[a-f0-9]{64}', args.container):
        parser.error('Use the full disposable pilot container ID')
    os.environ.pop('DOCKER_CONTEXT', None)
    os.environ['DOCKER_HOST'] = ('npipe:////./pipe/docker_engine' if os.name == 'nt' else 'unix:///var/run/docker.sock')
    os.environ['HELP_LEDGER_CONTAINER_ID'] = args.container
    try:
        result = run_next_check('helpconnect_t004', outcome=args.outcome)
    except ApiError as error:
        raise SystemExit(f'Synthetic dependent check failed with status {error.status}') from None
    print(json.dumps(result))


if __name__ == '__main__':
    main()

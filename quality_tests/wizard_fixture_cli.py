"""CLI double for the wizard's read-only checks and synthetic ledger seed."""
import os
from pathlib import Path
import sys


def main(args):
    with Path(os.environ['TEST_DOCKER_CALLS']).open('a', encoding='utf-8') as log:
        print(os.environ['DOCKER_HOST'], *args, file=log)
    sys.stdout.reconfigure(newline='\n')
    if args == ['version', '--format', '{{.Server.Version}}']:
        print('29.9.2')
    elif args == ['compose', 'version', '--short']:
        print('5.6.1')
    elif args == ['image', 'inspect', '--format', '{{.Id}}', 'postgres:16']:
        print('sha256:' + f'{1:064d}')
    elif args[:3] == ['exec', f'{2:064d}', 'pg_isready']:
        return 0
    else:
        if args[:4] == ['exec', '-i', f'{2:064d}', 'psql']:
            Path(os.environ['TEST_FIXTURE_ID'] + '.renamed').touch()
        print(os.environ['TEST_DIAGNOSTIC'], file=sys.stderr)
        return 9
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

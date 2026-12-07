"""Launch the production adapter against this test's synthetic endpoint."""
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import time


if __name__ == '__main__':
    if sys.argv[1] == 'cli':
        sys.exit(subprocess.call([sys.executable, '-IB', 'scripts/fake_cli.py', *sys.argv[2:]]))

    adapter = runpy.run_path(str(Path(__file__).with_name('engine_under_test.py')))
    port = int(os.environ['TEST_ENGINE_PORT'])
    adapter['local_connection'].__globals__['open_stream'] = lambda: socket.create_connection(('127.0.0.1', port))
    adapter['main'](sys.argv[1:])

    # Delay delivery of the completed empty snapshot until the overlapping
    # cleanup returns. Scheduling the caller does not stall a Docker request.
    fixture = os.environ['TEST_FIXTURE_ID']
    if (os.environ.get('TEST_SETTLE_DURING_LOOKUP') and sys.argv[2] == 'list'
            and Path(fixture + '.overlap').exists()):
        end = time.monotonic() + 10
        while not Path(fixture + '.done').exists():
            if time.monotonic() > end:
                raise TimeoutError('overlapping cleanup did not finish')
            time.sleep(0.02)

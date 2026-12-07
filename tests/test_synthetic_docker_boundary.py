"""The synthetic database adapter must stay on the host's Docker engine (SC-04)."""

import os
import unittest
from unittest.mock import patch

from app.case_api import postgres_fixture


class SyntheticDockerBoundaryTest(unittest.TestCase):
    def test_fixture_exec_uses_local_engine_when_a_remote_context_is_set(self):
        environment = {'DOCKER_CONTEXT': 'remote-fixture', 'DOCKER_HOST': 'tcp://example.invalid:2376'}
        local_engine = ('npipe:////./pipe/docker_engine' if os.name == 'nt'
                        else 'unix:///var/run/docker.sock')
        with patch.dict(os.environ, environment), patch('app.case_api.subprocess.run') as run:
            run.return_value.configure_mock(returncode=0, stdout='true')
            result = postgres_fixture('helpconnect_t004', 'SELECT true', {})

        self.assertTrue(result)
        command = run.call_args.args[0]
        self.assertEqual(command[:4], ['docker', '--host', local_engine, 'exec'])
        docker_environment = run.call_args.kwargs['env']
        self.assertNotIn('DOCKER_CONTEXT', docker_environment)
        self.assertNotIn('DOCKER_HOST', docker_environment)

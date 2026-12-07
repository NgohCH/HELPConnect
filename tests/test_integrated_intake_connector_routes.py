"""SC-13/17 and OPS-01 share the local API listener, with isolated credentials."""
from http.client import HTTPConnection
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from app.case_api import make_server


class IntegratedIntakeConnectorRoutes(TestCase):
    def test_intake_connector_and_liveness_share_the_listener(self):
        with patch.dict('os.environ', {'HELP_SYNTHETIC_INTAKE': '1', 'HELP_SYNTHETIC_CONNECTORS': '1'}):
            server = make_server('unused', port=0)
        with server:
            runner = Thread(target=server.serve_forever)
            runner.start()
            try:
                routes = [
                    ('/health/live', None, 200),
                    ('/intake', None, 200),
                    ('/intake/questions', 'synthetic-a', 200),
                    ('/api/v1/integrations/ems/context/synthetic-person-a', 'synthetic-ems-read-a', 200),
                    ('/intake/questions', 'synthetic-ems-read-a', 401),
                ]
                for path, token, expected in routes:
                    with self.subTest(path=path, token=token):
                        client = HTTPConnection(*server.server_address, timeout=3)
                        try:
                            client.request('GET', path, headers={'Authorization': f'Bearer {token}'} if token else {})
                            self.assertEqual(client.getresponse().status, expected)
                        finally:
                            client.close()
            finally:
                server.shutdown()
                runner.join()

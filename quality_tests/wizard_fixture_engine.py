"""Synthetic Docker HTTP endpoint for F-08 command-line tests."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from urllib.parse import parse_qs, urlsplit


class FixtureEngine:
    def __init__(self, directory, repository):
        self.fixture = directory / 'fixture'
        self.calls = directory / 'calls'
        self.repository = repository
        self.http_calls = []
        self.creates = []
        self.options = {}
        self.overlap_settled = False
        self.connections = 0
        engine = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def setup(self):
                super().setup()
                engine.connections += 1
                self.replaced = ((engine.options.get('TEST_ALTERNATE') and engine.connections % 2 == 0)
                                 or (engine.options.get('TEST_REPLACE_AT_CREATE') and engine.connections == 3))

            def parse_request(self):
                if not super().parse_request():
                    return False
                engine.http_calls.append((self.command, urlsplit(self.path).path))
                return True

            def handle_request(self):
                options = engine.options
                path = urlsplit(self.path)
                size = int(self.headers.get('Content-Length', 0))
                body = json.loads(self.rfile.read(size)) if size else {}
                status, reply = engine.respond(self.command, path, body, self.replaced)
                if reply == 'stall':
                    self.close_connection = True
                    engine.finished.wait(20)
                    return
                encoded = json.dumps(reply).encode() if reply is not None else b''
                self.send_response(status)
                self.send_header('Content-Length', str(len(encoded)))
                if path.path == '/info' and options.get('TEST_CLOSE_AFTER_ID'):
                    self.send_header('Connection', 'close')
                    self.close_connection = True
                self.end_headers()
                self.wfile.write(encoded)

            do_GET = do_DELETE = do_POST = handle_request

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.finished = threading.Event()
        threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05},
                         daemon=True).start()

    def close(self):
        self.finished.set()
        self.server.shutdown()
        self.server.server_close()

    def respond(self, method, path, body, replaced):
        opts = self.options
        cid = f'{2:064d}'
        label = Path(str(self.fixture) + '.label')
        with self.calls.open('a', encoding='utf-8') as log:
            print(method, path.path, file=log)
        if path.path == '/info':
            return 200, {'ID': 'replacement' if replaced else opts.get('TEST_DOCKER_ENGINE', 'local-engine')}
        if path.path == '/containers/create':
            self.creates.append((method, parse_qs(path.query), body))
            label.write_text(body['Labels']['helpconnect.wizard.run'], encoding='ascii')
            self.fixture.write_text(cid, encoding='ascii')
            return (500, {}) if opts.get('TEST_LOST_REPLY') else (201, {'Id': cid})
        if path.path.endswith('/start'):
            return 204, None
        if path.path == '/containers/json':
            filters = json.loads(parse_qs(path.query)['filters'][0])
            if 'name' in filters:
                if opts.get('TEST_NAME_IN_USE'):
                    return 200, [{'Id': f'{9:064d}'}]
                renamed = Path(str(self.fixture) + '.renamed').exists()
                return 200, [{'Id': cid}] if self.fixture.exists() and not renamed else []
            if opts.get('TEST_STALLED_LIST'):
                return 500, 'stall'
            if opts.get('TEST_LIST_UNAVAILABLE'):
                return 500, {}
            if replaced or not self.fixture.exists() or opts.get('TEST_DEFER_VISIBILITY'):
                return 200, []
            run = label.read_text(encoding='ascii')
            if filters['label'] != ['helpconnect.wizard.run=' + run]:
                return 200, []
            overlap = Path(str(self.fixture) + '.overlap')
            if opts.get('TEST_SETTLE_DURING_LOOKUP') and not overlap.exists():
                overlap.touch()
                # Pause this empty snapshot until the overlapping observer records settlement.
                def overlap_retry():
                    previous = self.options
                    try:
                        nested = self.retry(run)
                        receipt = self.repository / '.evidence-local/t010-cleanup' / run
                        self.overlap_settled = (nested.returncode != 0
                                                and 'Cleanup pending' in nested.stderr
                                                and (receipt / 'settled').is_dir()
                                                and self.fixture.exists())
                    finally:
                        self.options = previous
                        Path(str(self.fixture) + '.done').touch()

                threading.Thread(target=overlap_retry, daemon=True).start()
                return 200, []
            return 200, [{'Id': cid, 'Labels': {'helpconnect.wizard.run': run}}]
        if path.path == '/containers/' + cid + '/json' and self.fixture.exists():
            run = '9' * 32 if opts.get('TEST_LABEL_MISMATCH') else label.read_text(encoding='ascii')
            return 200, {'Id': cid, 'Config': {'Labels': {'helpconnect.wizard.run': run}}}
        if method == 'DELETE' and path.path == '/containers/' + cid and not opts.get('TEST_BLOCK_REMOVAL'):
            self.fixture.unlink()
            return 204, None
        return 500, {}

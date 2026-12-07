"""F-08 fixture operations on one identity-checked local Docker connection per command."""
from contextlib import closing
import http.client
import io
import json
import os
import re
import socket
import subprocess
import sys
import threading
from urllib.parse import urlencode

LABEL = 'helpconnect.wizard.run'
NAME = 'helpconnect-t004-pg'
ID = re.compile('[0-9a-f]{64}')


class PipeSocket:
    """The Windows Docker named pipe is a bidirectional HTTP byte stream."""

    def __init__(self):
        self.pipe = open(r'\\.\pipe\docker_engine', 'r+b', buffering=0)

    def sendall(self, data):
        remaining = memoryview(data)
        while remaining:
            written = self.pipe.write(remaining)
            if not written:
                raise OSError('closed pipe')
            remaining = remaining[written:]

    def makefile(self, mode):
        return io.open(os.dup(self.pipe.fileno()), mode)

    def close(self):
        self.pipe.close()


def open_stream():
    if os.name == 'nt':
        return PipeSocket()
    stream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stream.connect('/var/run/docker.sock')
    return stream


def local_connection():
    conn = http.client.HTTPConnection('localhost')
    conn.auto_open = False  # Never reconnect to a replacement after checking /info.
    conn.sock = open_stream()
    return conn


def request(conn, method, path, body=None):
    payload = None if body is None else json.dumps(body).encode()
    conn.request(method, path, payload, {'Content-Type': 'application/json'})
    response = conn.getresponse()
    raw = response.read()
    if not 200 <= response.status < 300:
        raise ValueError('unsuccessful Docker response')
    return json.loads(raw) if raw else None


def operation(conn, action, engine, run, argument):
    info = request(conn, 'GET', '/info')
    identity = info['ID']
    if not re.fullmatch(r'[0-9A-Za-z:_-]{1,128}', identity):
        raise ValueError('invalid engine identity')
    if action == 'identity':
        return identity
    if action == 'create' and identity != engine:
        # The identity check precedes every possible create POST on this connection.
        return 'not-dispatched'
    if identity != engine or not re.fullmatch('[0-9a-f]{32}', run):
        raise ValueError('engine or run mismatch')
    if action in ('name', 'list'):
        filters = {'name': ['^/' + NAME + '$']} if action == 'name' else {'label': [LABEL + '=' + run]}
        query = urlencode({'all': 1, 'filters': json.dumps(filters)})
        rows = request(conn, 'GET', '/containers/json?' + query)
        if not isinstance(rows, list):
            raise ValueError('invalid container listing')
        ids = []
        for row in rows:
            cid = row['Id']
            if not ID.fullmatch(cid) or (action == 'list' and row['Labels'].get(LABEL) != run):
                raise ValueError('unexpected container in listing')
            ids.append(cid)
        return '\n'.join(ids)
    if action == 'create':
        if not re.fullmatch('sha256:[0-9a-f]{64}', argument):
            raise ValueError('invalid local image ID')
        body = {'Image': argument, 'Labels': {LABEL: run},
                'Env': ['POSTGRES_DB=helpconnect_t004', 'POSTGRES_USER=helpconnect_t004',
                        'POSTGRES_HOST_AUTH_METHOD=trust'],
                'HostConfig': {'NetworkMode': 'none', 'AutoRemove': True,
                               'Tmpfs': {'/var/lib/postgresql/data': 'rw,size=256m'}}}
        cid = request(conn, 'POST', '/containers/create?name=' + NAME, body)['Id']
        if not ID.fullmatch(cid):
            raise ValueError('invalid create reply')
        return cid
    if action not in ('inspect', 'remove', 'start') or not ID.fullmatch(argument):
        raise ValueError('unknown fixture operation')
    path = '/containers/' + argument
    row = request(conn, 'GET', path + '/json')
    if row['Id'] != argument or row['Config']['Labels'].get(LABEL) != run:
        raise ValueError('fixture ownership mismatch')
    if action == 'start':
        request(conn, 'POST', path + '/start')
    if action == 'remove':
        request(conn, 'DELETE', path + '?force=1')
    return run


def main(args):
    sys.stdout.reconfigure(newline='\n')
    if args[0] == 'cli':
        result = subprocess.run(['docker', *args[1:]], timeout=8)
        raise SystemExit(result.returncode)
    duration, action, engine, run, *rest = args
    # A process deadline also bounds blocking named-pipe reads and trickled replies.
    timer = threading.Timer(min(4, max(0, int(duration))), os._exit, args=(1,))
    timer.daemon = True
    timer.start()
    try:
        with closing(local_connection()) as conn:
            print(operation(conn, action, engine, run, rest[0] if rest else ''))
    finally:
        timer.cancel()


if __name__ == '__main__':
    main(sys.argv[1:])

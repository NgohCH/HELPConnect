"""Validate manager report windows in the campus time zone."""
from collections import deque
from math import ceil
from pathlib import Path
from threading import Lock
from uuid import UUID
from datetime import date, datetime, timedelta, timezone
import re
from urllib.parse import parse_qs


CAMPUS = timezone(timedelta(hours=8), 'Asia/Kuala_Lumpur')
REPORTS = {'/reports/manager': 'summary', '/reports/manager/cases': 'cases',
           '/reports/manager/export': 'export', '/reports/operations': 'operations'}
ASSET_DIRECTORY = Path(__file__).with_name('reporting_ui')
ASSETS = {
    '/reporting/manager': ('reports.html', 'text/html'),
    '/reporting/executive': ('reports.html', 'text/html'),
    '/reporting/reports.css': ('reports.css', 'text/css'),
    '/reporting/reports.js': ('reports.js', 'text/javascript'),
}
FILTER = re.compile(r'[a-z][a-z0-9-]{0,63}')


def parameters(query, projection):
    if projection == 'operations':
        if query:
            raise ValueError('Operational health is a current observation')
        return {}
    values = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=6)
    allowed = {'from', 'until', 'service', 'agent', 'department'}
    if projection == 'cases':
        allowed.add('offset')
    if ({'from', 'until'} - values.keys() or values.keys() - allowed
            or any(len(items) != 1 for items in values.values())):
        raise ValueError('Invalid report filters')
    result = {key: items[0] for key, items in values.items()}
    start, end = (date.fromisoformat(result[key]) for key in ('from', 'until'))
    if (start.isoformat() != result['from'] or end.isoformat() != result['until']
            or not 0 < (end - start).days <= 366 or start > datetime.now(CAMPUS).date()):
        raise ValueError('Invalid reporting period')
    if any(not FILTER.fullmatch(result[key]) for key in ('service','agent','department') if key in result):
        raise ValueError('Invalid scope')
    if 'offset' in result:
        offset = result['offset']
        if not offset.isascii() or not offset.isdigit() or len(offset) > 7:
            raise ValueError('Invalid page offset')
        result['offset'] = int(offset)
    return result


def improvement_parameters(query, body=None):
    items = parse_qs(query, keep_blank_values=True)
    if set(items) != {'service','term','year','week'} or any(len(v) != 1 for v in items.values()):
        raise ValueError('Invalid academic period')
    scope = {key: values[0] for key, values in items.items()}
    if (scope['service'] not in {'general','moodle-access'} or
            scope['term'] not in {'orientation','teaching','assessment'} or
            not re.fullmatch(r'20[0-9]{2}|2100',scope['year']) or
            not re.fullmatch(r'[1-9]|[1-4][0-9]|5[0-2]',scope['week'])):
        raise ValueError('Invalid academic period')
    if body is not None:
        if set(body) == {'command','measure','due'} and body['command'] == 'propose':
            if body['measure'] not in ('review_access_guidance','review_service_capacity'):
                raise ValueError('Invalid measure')
            if not isinstance(body['due'],str) or date.fromisoformat(body['due']).isoformat() != body['due']:
                raise ValueError('Invalid due date')
        elif set(body) == {'command','id'} and body['command'] == 'approve':
            if not isinstance(body['id'],str) or str(UUID(body['id'])) != body['id']:
                raise ValueError('Invalid action')
        else:
            raise ValueError('Invalid improvement command')
        scope['command'] = body
    return scope


class Observations:
    """Bounded process-local fixture samples; no identifiers or request bodies."""

    def __init__(self):
        self.lock = Lock()
        self.probe = None
        self.submissions = deque(maxlen=1000)

    def readiness(self, ready):
        with self.lock:
            self.probe = (datetime.now(timezone.utc), 'ready' if ready else 'not_ready')

    def submitted(self, status, milliseconds):
        with self.lock:
            self.submissions.append((datetime.now(timezone.utc), status == 201, milliseconds))

    def report(self):
        now = datetime.now(timezone.utc)
        with self.lock:
            probe = self.probe
            samples = [row for row in self.submissions if row[0] >= now - timedelta(days=1)]
        durations = sorted(row[2] for row in samples)

        def percentile(fraction):
            return round(durations[ceil(len(samples) * fraction) - 1], 2) if samples else None

        readiness = {'state': 'unknown', 'observed_at': None}
        if probe:
            readiness = {'state': probe[1] if now - probe[0] <= timedelta(minutes=5) else 'stale',
                         'observed_at': probe[0].isoformat(), 'last_state': probe[1]}
        return {'readiness': readiness, 'submissions': {
            'samples': len(samples), 'successful': sum(row[1] for row in samples),
            'last_observed_at': samples[-1][0].isoformat() if samples else None,
            'p95_ms': percentile(.95), 'p99_ms': percentile(.99)}}

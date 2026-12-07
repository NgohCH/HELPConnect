"""Versioned contracts for the development-only provider fixtures."""

from datetime import datetime
import hashlib
import hmac
import json
import re
from uuid import UUID


PREFIX = '/api/v1/integrations/'
SURVEY_EVENTS = PREFIX + 'survey-platform/events'
ANONYMOUS = 'feedback.anonymous.submitted'
SURVEY_KEY = b'synthetic-survey-signing-key'
EVENT_FIELDS = frozenset({
    'schema_version', 'event_id', 'source_system', 'event_type',
    'occurred_at', 'correlation_id', 'data_classification', 'payload',
})
OPAQUE_REF = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,99}')
UTC_TIMESTAMP = re.compile(
    r'(?!0000)[0-9]{4}-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12][0-9]|3[01])'
    r'T(?:[01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,6})?Z'
)


class ConnectorError(Exception):
    def __init__(self, status):
        self.status = status


def is_reference(value):
    return isinstance(value, str) and OPAQUE_REF.fullmatch(value) is not None


def is_uuid(value):
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('Duplicate JSON property')
    return value


def signed_event(headers, raw):
    signatures = headers.get_all('X-Synthetic-Signature', [])
    expected = hmac.new(SURVEY_KEY, raw, hashlib.sha256).hexdigest()
    if (len(signatures) != 1 or re.fullmatch(r'[0-9a-f]{64}', signatures[0]) is None
            or not hmac.compare_digest(signatures[0], expected)):
        raise ConnectorError(401)
    try:
        event = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)
        if not isinstance(event, dict) or not EVENT_FIELDS <= event.keys() <= EVENT_FIELDS | {'subject_ref'}:
            raise ValueError('Invalid event fields')
        occurred = event['occurred_at']
        if not isinstance(occurred, str) or not UTC_TIMESTAMP.fullmatch(occurred):
            raise ValueError('Invalid event time')
        datetime.fromisoformat(occurred)
        if (event['schema_version'] != '1.0' or event['source_system'] != 'survey-platform'
                or event['data_classification'] != 'internal' or not is_uuid(event['event_id'])
                or not is_uuid(event['correlation_id']) or not isinstance(event['payload'], dict)
                or not is_reference(event['payload'].get('feedback_ref'))):
            raise ValueError('Invalid event envelope')
    except (ValueError, RecursionError) as exc:
        raise ConnectorError(400) from exc
    return event


def receive_anonymous(event):
    payload = event['payload']
    if (event['event_type'] != ANONYMOUS or payload.keys() - {'feedback_ref', 'identity_hint'}
            or ('identity_hint' in payload and not is_reference(payload['identity_hint']))
            or ('subject_ref' in event and not is_reference(event['subject_ref']))):
        raise ConnectorError(400)
    return {'status': 'received'}


def referral_parameters(event):
    payload = event['payload']
    if (event['event_type'] != 'feedback.followup.requested'
            or not is_reference(event.get('subject_ref'))
            or payload.keys() != {'feedback_ref', 'followup_allowed'}
            or type(payload['followup_allowed']) is not bool):
        raise ConnectorError(400)
    if not payload['followup_allowed']:
        raise ConnectorError(403)
    canonical = json.dumps(event, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return {
        'event_id': event['event_id'],
        'correlation_id': event['correlation_id'],
        'feedback_ref': payload['feedback_ref'],
        'person_ref': event['subject_ref'],
        'event_digest': hashlib.sha256(canonical).hexdigest(),
    }


class SyntheticPersonRegistry:
    def lookup(self, person_ref):
        return {
            'schema_version': '1.0',
            'person_ref': person_ref,
            'lifecycle': {'synthetic-person-a': 'current', 'synthetic-person-b': 'former'}[person_ref],
        }


class SyntheticEms:
    def lookup(self, person_ref):
        return {
            'schema_version': '1.0',
            'person_ref': person_ref,
            'enrolment_status': {'synthetic-person-a': 'active', 'synthetic-person-b': 'inactive'}[person_ref],
        }


READ_PROVIDERS = {
    ('person-registry', 'people'): ('registry', SyntheticPersonRegistry()),
    ('ems', 'context'): ('ems', SyntheticEms()),
}


def read_context(method, path, headers):
    parts = path.removeprefix(PREFIX).split('/')
    if len(parts) != 3 or tuple(parts[:2]) not in READ_PROVIDERS:
        raise ConnectorError(404)
    if method != 'GET':
        raise ConnectorError(405)
    scope, adapter = READ_PROVIDERS[tuple(parts[:2])]
    authorisation = headers.get_all('Authorization', [])
    if len(authorisation) != 1 or authorisation[0][:7].lower() != 'bearer ':
        raise ConnectorError(401)
    credential = authorisation[0][7:]
    allowed_person = {
        f'synthetic-{scope}-read-a': 'synthetic-person-a',
        f'synthetic-{scope}-read-b': 'synthetic-person-b',
    }.get(credential)
    if allowed_person is None:
        raise ConnectorError(401)
    if parts[2] != allowed_person:
        raise ConnectorError(404)
    return adapter.lookup(allowed_person)

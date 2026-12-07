"""Receive one synthetic mailbox envelope from stdin in a disposable local ledger."""
import hashlib
import json
import os
import sys
from uuid import uuid4

from app.case_api import postgres_fixture, valid_text


def receive(database, message):
    required = {'message_id', 'sender', 'recipient', 'text', 'attachments'}
    if not isinstance(message, dict) or not required <= message.keys() <= required | {'in_reply_to'}:
        raise ValueError('Invalid synthetic envelope')
    for field in ('sender', 'recipient'):
        if not valid_text(message[field], 200) or not message[field].endswith('@fixture.invalid'):
            raise ValueError('Expected synthetic mailbox address')
    if not valid_text(message['message_id'], 160) or not valid_text(message['text'], 4000):
        raise ValueError('Invalid message')
    if 'in_reply_to' in message and not valid_text(message['in_reply_to'], 160):
        raise ValueError('Invalid reply reference')
    files = message['attachments']
    if not isinstance(files, list) or len(files) > 8 or not all(valid_text(name, 160) for name in files):
        raise ValueError('Invalid attachment metadata')
    digest = hashlib.sha256(json.dumps(message, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    return postgres_fixture(database, 'SELECT case_ledger.receive_fixture_mail(p) FROM input',
                            {**message, 'digest': digest, 'correlation': str(uuid4())}, role='helpconnect_mailbox_fixture')


if __name__ == '__main__':
    if os.getenv('APP_ENV') != 'development' or os.getenv('HELP_SYNTHETIC_MAILBOX') != '1':
        raise SystemExit('The synthetic mailbox requires explicit development opt-in')
    print(json.dumps(receive('helpconnect_t004', json.load(sys.stdin))))

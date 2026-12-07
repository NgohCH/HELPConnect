"""One-shot notification delivery and recovery for the disposable local fixture."""

import argparse
from datetime import datetime
import json
import os
from uuid import UUID

from app.case_api import ApiError, postgres_fixture


PROCESS = 'SELECT case_ledger.process_notification(p) FROM input'
DEAD_LETTERS = 'SELECT case_ledger.list_notification_dead_letters(p) FROM input'
RECOVER = 'SELECT case_ledger.recover_notification(p) FROM input'
OUTCOMES = ('success', 'unavailable', 'lost_ack')
RECOVERY_REASONS = ('provider_restored', 'confirm_receipt')


def deliver_next(database, *, event_id=None, outcome='success', at=None):
    if at is not None:
        try:
            observation = datetime.fromisoformat(at)
        except (TypeError, ValueError) as exc:
            raise ApiError(400) from exc
        if observation.utcoffset() is None:
            raise ApiError(400)
    if outcome not in OUTCOMES:
        raise ApiError(400)
    return postgres_fixture(
        database, PROCESS, {
            'event_id': str(UUID(str(event_id))) if event_id is not None else None,
            'outcome': outcome, 'at': at,
        }, role='helpconnect_notification_worker',
    )


def dead_letters(database, *, after=None):
    return postgres_fixture(
        database, DEAD_LETTERS, {'after': str(UUID(str(after))) if after is not None else None},
        role='helpconnect_notification_admin',
    )


def recover_notification(database, event_id, command_id, reason):
    if reason not in RECOVERY_REASONS:
        raise ApiError(400)
    return postgres_fixture(
        database, RECOVER, {
            'event_id': str(UUID(str(event_id))),
            'command_id': str(UUID(str(command_id))),
            'reason': reason,
        }, role='helpconnect_notification_admin',
    )


def service_alert(database, alert, action, **fields):
    return postgres_fixture(database, 'SELECT case_ledger.service_alert_command(p) FROM input',
                            {'id': str(UUID(str(alert))), 'action': action, **fields},
                            role='helpconnect_notification_admin')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    delivery = commands.add_parser('deliver')
    delivery.add_argument('--at', help='Synthetic clock observation for the next due service alert')
    delivery.add_argument('--event-id', type=UUID)
    delivery.add_argument('--outcome', choices=OUTCOMES, default='success')
    queue = commands.add_parser('dead-letters')
    queue.add_argument('--after', type=UUID)
    recovery = commands.add_parser('recover')
    recovery.add_argument('--event-id', type=UUID, required=True)
    recovery.add_argument('--command-id', type=UUID, required=True)
    recovery.add_argument('--reason', choices=RECOVERY_REASONS, required=True)
    alert = commands.add_parser('alert')
    alert.add_argument('action', choices=('schedule', 'observe', 'acknowledge', 'resolve'))
    alert.add_argument('id', type=UUID)
    alert.add_argument('--case-id', type=UUID)
    alert.add_argument('--warn-at')
    alert.add_argument('--escalate-at')
    alert.add_argument('--at')
    args = parser.parse_args()

    if os.getenv('APP_ENV') != 'development' or os.getenv('HELP_SYNTHETIC_NOTIFICATIONS') != '1':
        parser.error('Synthetic notifications require explicit development opt-in')
    if args.command != 'deliver' and os.getenv('HELP_SYNTHETIC_NOTIFICATION_RECOVERY') != '1':
        parser.error('Synthetic recovery requires explicit operator opt-in')

    database = 'helpconnect_t004'
    try:
        if args.command == 'alert':
            fields = {k: str(v) for k, v in vars(args).items()
                      if v is not None and k in ('case_id', 'warn_at', 'escalate_at', 'at')}
            required = {'case_id', 'warn_at', 'escalate_at'} if args.action == 'schedule' else {'at'}
            if set(fields) != required:
                parser.error('Supply the case and both deadlines for scheduling, or the observation time for an action')
            result = service_alert(database, args.id, args.action, **fields)
        elif args.command == 'deliver':
            result = deliver_next(database, event_id=args.event_id, outcome=args.outcome, at=args.at)
        elif args.command == 'dead-letters':
            result = dead_letters(database, after=args.after)
        else:
            result = recover_notification(database, args.event_id, args.command_id, args.reason)
        print(json.dumps(result))
    except ApiError as error:
        print(json.dumps(error.body))
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

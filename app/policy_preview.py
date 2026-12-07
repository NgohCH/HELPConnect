"""WF-01 proposed catalogue simulation on the local department transition engine."""
from datetime import datetime, timedelta, timezone

from app.department_workflow import AccessCheckOutcome, DepartmentWorkflow, OlaPolicy
from app.service_settings import validate_policy
from app.workflow import SlaPolicy, TaskStatus


def preview_policy(service, payload):
    if set(payload) != {'policy', 'scenario'}:
        raise ValueError('Expected a policy and a scenario')
    policy, scenario = payload['policy'], payload['scenario']
    validate_policy(service, policy)
    if not isinstance(scenario, dict):
        raise ValueError('Invalid preview scenario')
    refused = None
    if scenario != {'kind': 'ordinary'}:
        if (set(scenario) != {'kind', 'department'} or scenario['kind'] != 'refusal'
                or not isinstance(scenario['department'], str) or scenario['department'] not in policy['tasks']):
            raise ValueError('Invalid refusal scenario')
        refused = scenario['department']

    at = datetime(2000, 1, 1, tzinfo=timezone.utc)
    owner = 'synthetic-restricted-osc' if policy['route'] == 'grievance' else 'synthetic-osc-queue'
    workflow = DepartmentWorkflow('synthetic-preview', owner, at, SlaPolicy(), OlaPolicy(),
                                  task_rules=policy['tasks'], remedy_department=policy['remedy_department'])
    initial = {name: task.task.status.value for name, task in workflow.tasks.items()}
    rounds = []
    while ready := sorted(name for name, task in workflow.tasks.items() if task.task.status == TaskStatus.ASSIGNED):
        rounds.append(ready)
        at += timedelta(seconds=1)
        for name in ready:
            if name == refused:
                workflow.apply({'action': 'reject', 'department': name, 'reason': 'Synthetic refusal'}, at)
            else:
                workflow.apply({'action': 'start', 'department': name}, at)
        at += timedelta(seconds=1)
        for name in ready:
            if name == refused:
                continue
            command = {'action': 'complete', 'department': name}
            if name in workflow.required_facts:
                command['evidence'] = 'fixture-a'
            dispatch = workflow.apply(command, at)
            if dispatch:
                workflow.apply({'action': 'connector_result', 'cycle': 0, 'targets': dispatch}, at,
                               observed=AccessCheckOutcome(False, at, fact='fixture-a'))
    projection = workflow.project(at, 1)
    final = {}
    for name, task in projection['tasks'].items():
        rule = workflow.rules[name]
        final[name] = {'status': task['status'], 'prerequisites': list(rule.prerequisites),
                       'ola_seconds': rule.ola_seconds, 'block': task.get('block', {}).get('reason')}
    return {'owner': owner, 'initial': initial, 'rounds': rounds, 'final': final,
            'reviews': [review['reason'] for review in projection['osc_reviews']]}

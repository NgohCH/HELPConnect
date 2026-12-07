"""Catalogue and browser assets for the opt-in synthetic intake journey."""

from pathlib import Path


CATALOGUE = {
    'general': {'label': 'General support', 'questions': []},
    'access': {
        'label': 'Access to an online service',
        'questions': [{
            'id': 'affected_service',
            'label': 'Which service can you not access?',
            'options': {'moodle': 'Moodle', 'student-portal': 'Student portal', 'other': 'Another service'},
        }],
    },
    'grievance': {'label': 'Confidential grievance', 'questions': []},
}

QUEUE_SERVICES = {key: item['label'] for key, item in CATALOGUE.items()}
QUEUE_SERVICES['moodle-access'] = 'Moodle access'
QUEUE_SERVICES.update(CATALOGUE['access']['questions'][0]['options'])

OSC_QUEUES = {'agent': 'synthetic-osc-queue', 'restricted-agent': 'synthetic-restricted-osc'}


ASSETS = {
    '/service-admin': ('admin.html', 'text/html'),
    '/intake/admin.js': ('admin.js', 'text/javascript'),
    '/intake/desk.css': ('desk.css','text/css'),
    '/intake': ('intake.html', 'text/html'),
    '/intake/intake.css': ('intake.css', 'text/css'),
    '/intake/intake.js': ('intake.js', 'text/javascript'),
}
ASSET_DIRECTORY = Path(__file__).with_name('intake_ui')

STUDENT_ACTIONS = {
    'WAITING_USER': 'Ask OSC to contact you if you need to provide more information.',
    'RESOLVED': 'Check whether the proposed remedy worked.',
    'PENDING_CONFIRMATION': 'Check whether the proposed remedy worked.',
    'CLOSED_RESOLVED': 'Your case is closed. You can still ask for human assistance.',
    'CLOSED_UNRESOLVED': 'Ask for human assistance if you still need support.',
    'WITHDRAWN': 'Ask for human assistance if you still need support.',
}


def valid_answers(category, answers):
    if not isinstance(answers, dict):
        return False
    questions = CATALOGUE[category]['questions']
    return answers.keys() == {question['id'] for question in questions} and all(
        isinstance(answers[question['id']], str) and answers[question['id']] in question['options']
        for question in questions
    )


def project_case(record, role):
    priority = record['priority_review']
    if role == 'requester':
        action = {
            'request_information': 'Reply to the request for information in your conversation.',
            'propose_resolution': 'Confirm or dispute the proposed resolution in your conversation.',
            'student_reply': 'OSC will review your reply.',
            'confirm': 'OSC will review your confirmation.',
            'dispute': 'OSC will review your dispute and follow up.'
        }.get(record.pop('conversation_action', None))
        record['next_action'] = (
            'OSC will review your request for human assistance.' if priority else
            action or STUDENT_ACTIONS.get(record['status'], 'OSC will review your case and update you here.')
        )
        return record

    category_id = record.pop('category')
    category = CATALOGUE.get(category_id) if isinstance(category_id, str) else None
    issue = record.pop('issue')
    answers = record.pop('answers')
    summary = {'category': category['label'] if category else 'Service support',
               'issue': issue if len(issue) <= 240 else issue[:239] + '…'}
    for question in category['questions'] if category and isinstance(answers, dict) else []:
        answer = answers.get(question['id'])
        if isinstance(answer, str) and answer in question['options']:
            summary[question['id']] = question['options'][answer]
    record['summary'] = summary
    if len(issue) > 240:
        record['description'] = issue
    record['next_action'] = 'Review the request for human assistance.' if priority else 'Review the case.'
    return record

AGENT_ACTIONS = {
    'WAITING_USER': 'Check for the requested student information.',
    'WAITING_DEPARTMENT': 'Follow up with the responsible department.',
    'WAITING_VENDOR': 'Check for the service provider response.',
    'PENDING_CONFIRMATION': 'Check the student response to the proposed remedy.',
    'CLOSED_RESOLVED': 'Review the recorded outcome.',
    'CLOSED_UNRESOLVED': 'Review the recorded outcome.',
    'WITHDRAWN': 'Review the recorded withdrawal.',
}


def project_queue(page, role):
    owner = 'Restricted OSC queue' if role == 'restricted-agent' else 'OSC queue'
    for case in page['cases']:
        case['service'] = page['services'].get(case['service'], 'Service support')
        case['owner'] = owner
        case['next_action'] = ('Review the request for human assistance.' if case['priority_review']
                               else AGENT_ACTIONS.get(case['status'], 'Review the case.'))
    return {**page, 'workspace': True}

"""Validation for published synthetic service configurations."""
import re
from datetime import datetime
from app.department_workflow import OlaPolicy, task_catalogue


def valid_service(value):
    return isinstance(value, str) and re.fullmatch(r'[a-z][a-z0-9-]{0,39}', value) is not None


def plain_text(value, limit):
    return (isinstance(value, str) and bool(value.strip()) and len(value.encode('utf-8')) <= limit
            and not any(ord(c) < 32 or c in '<>' for c in value))


def validate_policy(service, policy):
    fields = {'label','route','response_seconds','resolution_seconds','remedy_department','tasks','knowledge'}
    if not isinstance(policy, dict) or set(policy) != fields or not plain_text(policy['label'], 100):
        raise ValueError('Invalid policy')
    if policy['route'] != ('grievance' if service == 'grievance' else 'general'):
        raise ValueError('Service is outside route scope')
    targets = [policy['response_seconds'], policy['resolution_seconds']]
    if any(type(t) is not int or not 0 < t <= 31536000 for t in targets) or targets[0] > targets[1]:
        raise ValueError('Invalid SLA targets')
    if not isinstance(policy['tasks'], dict) or not 1 <= len(policy['tasks']) <= 20:
        raise ValueError('Invalid departments')
    task_catalogue(policy['tasks'], OlaPolicy(), policy['remedy_department'])
    articles = policy['knowledge']
    if not isinstance(articles, list) or len(articles) > 20:
        raise ValueError('Invalid knowledge list')
    for article in articles:
        if (not isinstance(article, dict) or set(article) != {'title','text','audience'}
            or article['audience'] not in ('requester','agent','restricted-agent')
            or not plain_text(article['title'],160) or not plain_text(article['text'],1000)):
            raise ValueError('Invalid knowledge article')

def validate_notice(command):
    if set(command) != {'title','message','requester','category','starts_at','ends_at'}:
        raise ValueError('Invalid notice')
    if (not plain_text(command['title'],160) or not plain_text(command['message'],1000)
        or command['category'] not in ('general','access','grievance')
        or command['requester'] not in (None,'synthetic-person-a','synthetic-person-b')):
        raise ValueError('Invalid audience or content')
    if not all(isinstance(command[k], str) for k in ('starts_at','ends_at')):
        raise ValueError('Invalid notice interval')
    start,end = (datetime.fromisoformat(command[k]) for k in ('starts_at','ends_at'))
    if start.utcoffset() is None or end.utcoffset() is None or end<=start:
        raise ValueError('Invalid notice interval')

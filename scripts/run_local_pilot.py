"""Run the five-role pilot against a fresh, private PostgreSQL container."""
from contextlib import ExitStack, contextmanager
from pathlib import Path
import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.case_api import make_server
from app.workflow import SlaPolicy

DB = 'helpconnect_t004'
ROUTES = """
INSERT INTO case_ledger.intake_routes VALUES
('help-connect','synthetic-route','internal','synthetic-osc-queue','synthetic-route-v1',true),
('help-connect','synthetic-restricted-route','restricted','synthetic-restricted-osc','synthetic-restricted-v1',true);
"""


@contextmanager
def fixture():
    os.environ.pop('DOCKER_CONTEXT', None)
    os.environ['DOCKER_HOST'] = ('npipe:////./pipe/docker_engine' if os.name == 'nt'
                                 else 'unix:///var/run/docker.sock')
    label = 'helpconnect.pilot=' + uuid4().hex
    def docker(*args, **kwargs):
        return subprocess.run(['docker', *args], text=True, encoding='utf-8', check=True,
                              capture_output=True, timeout=60, **kwargs).stdout.strip()
    try:
        cid = docker('run', '--pull=never', '--network', 'none', '--rm', '--detach',
                     '--label', label, '-e', 'POSTGRES_USER='+DB, '-e', 'POSTGRES_DB='+DB,
                     '-e', 'POSTGRES_HOST_AUTH_METHOD=trust', 'postgres:16')
        if not re.fullmatch('[a-f0-9]{64}', cid):
            raise RuntimeError('Missing fixture identity')
        os.environ['HELP_LEDGER_CONTAINER_ID'] = cid
        sql = lambda query: docker('exec','-i',cid,'psql','-Xq','-v','ON_ERROR_STOP=1',
                                   '-U',DB,'-d',DB,input=query)
        for _ in range(60):
            try:
                docker('exec',cid,'pg_isready','-h','127.0.0.1','-U',DB)
                break
            except subprocess.CalledProcessError:
                time.sleep(.5)
        for path in sorted((ROOT/'db/migrations').glob('*.sql')):
            sql(path.read_text(encoding='utf-8-sig'))
        sql(ROUTES)
        yield sql
    finally:
        for owned in docker('ps','-aq','--no-trunc','--filter','label='+label).splitlines():
            if re.fullmatch('[a-f0-9]{64}', owned):
                docker('stop', owned)


def listen(stack, port, **options):
    server = make_server(DB, port, **options)
    stack.callback(server.server_close)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stack.callback(thread.join)
    stack.callback(server.shutdown)
    return 'http://127.0.0.1:' + str(server.server_port)


def request(base, path, token=None, body=None):
    headers = {}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if body is not None:
        headers.update({'Content-Type':'application/json','Idempotency-Key':uuid4().hex})
    with urlopen(Request(base+path, data=None if body is None else json.dumps(body).encode(),
                         headers=headers), timeout=25) as response:
        return (json.load(response) if response.headers.get_content_type()=='application/json'
                else response.read().decode())


@contextmanager
def pilot(port, department_port, *, engineer_demo=False):
    with fixture() as seed, ExitStack() as stack:
        os.environ.update(APP_ENV='development', HELP_SYNTHETIC_SERVICE_ADMIN='1',
                          HELP_SYNTHETIC_CASE_API='1', HELP_SYNTHETIC_AGENT_WORKSPACE='1',
                          HELP_SYNTHETIC_CASE_FAMILIES='1', HELP_SYNTHETIC_CONNECTORS='1',
                          HELP_SYNTHETIC_INTAKE='0', HELP_SYNTHETIC_DEPARTMENT_WORKSPACE='1',
                          HELP_SYNTHETIC_TASK_COVER=os.getenv('HELP_SYNTHETIC_TASK_COVER', '1'),
                          HELP_SYNTHETIC_NAMED_IT='1' if engineer_demo else '0',
                          HELP_SYNTHETIC_ENGINEER_HANDOVER=os.getenv('HELP_SYNTHETIC_ENGINEER_HANDOVER', '1'))
        department = listen(stack, department_port,
                            workflow_policy=SlaPolicy(), access_check=lambda: 'fixture-a')
        os.environ.update(HELP_SYNTHETIC_INTAKE='1', HELP_SYNTHETIC_DEPARTMENT_ENROLMENT='1',
                          HELP_PILOT_DEPARTMENT_URL=department)
        primary = listen(stack, port, executive_insights=True,
                         manager_reporting=True, local_governance=True)
        request(primary, '/admin/services/moodle-access','synthetic-service-admin', {
            'expected_version':0, 'policy':{'label':'Moodle access','route':'general',
            'response_seconds':3600,'resolution_seconds':14400,'remedy_department':'it',
            'tasks':{'it':{'ola_seconds':7200}},'knowledge':[]}})
        if engineer_demo:
            seed_engineer_assignments(primary, seed)
        yield primary, department


def seed_engineer_assignments(intake, seed):
    """Prepare given assignments in this disposable pilot only, before it opens."""
    seed("""INSERT INTO case_ledger.pilot_it_staff VALUES
        ('synthetic-engineer:farah','Farah Ismail',true),('synthetic-engineer:jason','Jason Lim',true)""")
    for scope, audience in [('case','requester'), ('task','requester'), ('task','staff')]:
        receipt = request(intake, '/intake/cases', 'synthetic-a', {
            'category':'access', 'answers':{'affected_service':'moodle'},
            'text':f'Synthetic assigned IT {scope} ({audience})',
        })
        reference = UUID(receipt['id'])
        seed(f"""
            BEGIN;
            UPDATE case_ledger.cases SET osc_owner_ref='synthetic-it-queue'
                WHERE id='{reference}' AND '{scope}'='case';
            INSERT INTO case_ledger.pilot_it_assignments(case_id,requester_ref,scope,person_ref,audience,workflow_version)
                VALUES ('{reference}','synthetic-person-a','{scope}','synthetic-engineer:farah','{audience}',0);
            INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,source_system,correlation_id,
                previous_status,new_status,policy_version,reason,occurred_at)
            SELECT id,'local-fixture-owner','fixture','help-connect',gen_random_uuid(),status,status,
                'local-named-it-v1','prepared IT {scope} assignment',clock_timestamp()
                FROM case_ledger.cases WHERE id='{reference}';
            COMMIT;
        """)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify', action='store_true')
    parser.add_argument('--engineer-demo', action='store_true', help='Prepare named IT assignment fixtures')
    parser.add_argument('--port', type=int, default=8081)
    parser.add_argument('--department-port', type=int, default=8082)
    args = parser.parse_args()
    with pilot(0 if args.verify else args.port, 0 if args.verify else args.department_port,
               engineer_demo=args.engineer_demo) as (primary, department):
        print(primary+'/pilot', flush=True)
        if args.engineer_demo and not args.verify:
            print('Dependent check fixture: ' + os.environ['HELP_LEDGER_CONTAINER_ID'], flush=True)
        if args.verify:
            landing = request(primary,'/pilot')
            for route in ['/intake','/reporting/manager','/service-admin',department+'/department']:
                if route not in landing:
                    raise RuntimeError('Missing role destination '+route)
            for path in ['/intake','/reporting/manager','/reporting/executive','/service-admin']:
                request(primary,path)
            request(department,'/department')
            receipt=request(primary,'/intake/cases','synthetic-a',{'category':'access',
                            'answers':{'affected_service':'moodle'},'text':'Synthetic sign-in enquiry'})
            board=request(department,'/department/tasks','synthetic-it')
            if receipt['id'] not in [task['case_id'] for task in board['tasks']]:
                raise RuntimeError('Student case missing from department board')
            print('Five role destinations and shared student-to-department case verified.')
        else:
            threading.Event().wait()


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        pass
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.stderr or str(exc))

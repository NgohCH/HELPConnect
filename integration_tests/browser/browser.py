"""Drive the named engineer handover through real Windows Chrome."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import UUID

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from scripts.run_local_pilot import DB, pilot, request


def confidential_assignments(intake, department):
    """Prepare existing named staff-only IT assignments for the browser journey."""
    items = []
    for scope in ('case', 'task'):
        subject = 'Synthetic confidential ' + scope + ' issue'
        accepted = request(intake, '/intake/cases', 'synthetic-a', {
            'category': 'access', 'text': subject, 'answers': {'affected_service': 'moodle'},
        })
        reference = UUID(accepted['id'])
        path = f'/intake/cases/{reference}/conversation'
        note = request(intake, path, 'synthetic-agent', {
            'kind': 'internal_note', 'text': 'Synthetic previous confidential note for ' + scope,
        })
        workflow = request(department, f'/cases/{reference}/workflow', 'synthetic-it',
                           {'action': 'start', 'expected_version': 1})
        owner = 'synthetic-it-queue' if scope == 'case' else 'synthetic-restricted-osc'
        sql = f"""
            BEGIN;
            UPDATE case_ledger.cases SET osc_owner_ref='{owner}', data_classification='restricted' WHERE id='{reference}';
            INSERT INTO case_ledger.pilot_it_assignments
                (case_id,requester_ref,scope,person_ref,audience,workflow_version)
            VALUES ('{reference}','synthetic-person-a','{scope}','synthetic-engineer:farah','staff',{int(workflow['version'])})
            RETURNING id;
            COMMIT;
        """
        assignment = subprocess.check_output(['docker', 'exec', '-i', os.environ['HELP_LEDGER_CONTAINER_ID'],
            'psql','-XqAt','-v','ON_ERROR_STOP=1','-U',DB,'-d',DB], input=sql, text=True, timeout=30).strip()
        items.append({'case_id': str(reference), 'id': str(UUID(assignment)), 'scope': scope,
                      'confidential': True, 'note': note['id'], 'subject': subject})
    return items



if __name__ == '__main__':
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True, cwd=ROOT).strip()
    print('Checked-out revision', revision, flush=True)
    with pilot(0, 0, engineer_demo=True) as (intake, department), TemporaryDirectory(ignore_cleanup_errors=True) as profile:
        environment = dict(os.environ, T006_PROFILE=profile,
                           T006_CHROME=r'C:\Program Files\Google\Chrome\Application\chrome.exe')
        items = confidential_assignments(intake, department)
        subprocess.run(['node', str(Path(__file__).with_name('browser.mjs')), intake, department, json.dumps(items)],
                       cwd=ROOT, env=environment, check=True, timeout=240)

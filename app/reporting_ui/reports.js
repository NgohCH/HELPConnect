'use strict';
const $ = id => document.getElementById(id);
const manager = location.pathname.endsWith('/manager');
const number = new Intl.NumberFormat('en-GB', {maximumFractionDigits: 2});
const campusTime = new Intl.DateTimeFormat('en-GB', {
  timeZone:'Asia/Kuala_Lumpur', dateStyle:'medium', timeStyle:'short'
});
let token = '', generation = 0, activeQuery = '', offset = 0, exportKey = '', detailSerial = 0;
const el = (tag, value, className) => {
  const item = document.createElement(tag);
  if (value !== undefined) item.textContent = value;
  if (className) item.className = className;
  return item;
};
const pretty = value => value == null ? 'No eligible samples' : number.format(value);
const when = value => value ? campusTime.format(new Date(value)) + ' MYT' : 'No observation';
const hours = value => value == null ? 'No eligible samples' : number.format(value / 3600) + ' h';
const statuses = {'CLOSED_RESOLVED':'Closed resolved','CLOSED_UNRESOLVED':'Closed unresolved'};
function table(headings, rows) {
  const wrap = el('div', undefined, 'table-wrap'), grid = el('table'), head = grid.createTHead().insertRow();
  headings.forEach(label => { const cell = el('th', label); cell.scope = 'col'; head.append(cell); });
  const body = grid.createTBody();
  rows.forEach(row => {
    const tr = body.insertRow();
    row.forEach((value, index) => { const cell = el(index === 0 ? 'th' : 'td', value);
      if (index === 0) cell.scope = 'row'; tr.append(cell); });
  });
  wrap.append(grid); return wrap;
}
function panel(title, content) {
  const section = el('section', undefined, 'panel'); section.append(el('h2', title), content); return section;
}
function stats(items) {
  const group = el('div', undefined, 'stats');
  items.forEach(([label, value]) => { const card = el('div', undefined, 'stat');
    card.append(el('span', label), el('strong', value)); group.append(card); });
  return group;
}
async function api(url, version, options = {}) {
  const response = await fetch(url, {cache:'no-store', ...options,
    headers:{Authorization:'Bearer ' + token, ...(options.headers || {})}});
  const data = await response.json();
  if (version !== generation) throw new DOMException('Request superseded', 'AbortError');
  if (!response.ok) throw new Error(response.status === 409 ? 'The request conflicts with the current record. Reload the report and check the evidence.'
    : response.status === 400 ? 'Check the date window and filter values.'
    : response.status === 403 || response.status === 401 ? 'This synthetic account cannot open the report.'
    : 'The report is unavailable. Try again.');
  return data;
}
function showError(error,version) {
  if (version === generation && error.name !== 'AbortError') $('alert').textContent = error.message;
}
function choices(id, values) {
  const select = $(id), selected = select.value;
  const first = select.options[0].text;
  const available = [...new Set([...Object.keys(values), ...(selected ? [selected] : [])])].sort();
  select.replaceChildren(new Option(first,''));
  available.forEach(value => select.add(new Option(value,value)));
  select.value = selected;
}
function managerView(report, operations) {
  const area = $('result'); area.replaceChildren();
  area.append(el('p', 'Campus reporting period ending ' + when(report.as_of), 'meta'));
  area.append(stats([['Incoming cases',report.incoming],['Backlog at cutoff',report.backlog],
    ['Closure events',report.closure_events],['Reopen events',report.reopen_events]]));
  const groups = el('div', undefined, 'columns');
  const durations = [['First response',report.first_response_seconds],['Resolution',report.resolution_seconds],['Backlog age',report.age_seconds]];
  groups.append(panel('Elapsed time',table(['Measure','Samples','Median','90th percentile'],
    durations.map(([name,m]) => [name,m.samples,hours(m.median),hours(m.p90)]))));
  const sla = report.first_response_sla, eligible = sla.met + sla.missed;
  groups.append(panel('First-response SLA',table(['Measure','Cases'],[
    ['Target met',sla.met],['Target missed',sla.missed],['Awaiting deadline',sla.pending],['No target',sla.unknown],
    ['Performance',eligible ? pretty(100*sla.met/eligible) + '% of ' + eligible : 'No assessed cases']
  ])));
  groups.append(panel('Waiting time',table(['Reason','Elapsed'],[
    ['Student',hours(report.wait_seconds.WAITING_USER)],['Department',hours(report.wait_seconds.WAITING_DEPARTMENT)],
    ['Third party',hours(report.wait_seconds.WAITING_VENDOR)]])));
  groups.append(panel('Repeat contact',table(['Measure','Count'],[
    ['Repeat cases',report.repeat_cases],['Student follow-up replies',report.student_followups]])));
  for (const [id,title,values] of [['service','Services',report.by_service],['agent','Agents',report.by_agent],
                                    ['department','Departments',report.by_department]]) {
    choices(id,values);
    const rows = Object.entries(values).map(([label,counts]) => [label,counts.incoming,counts.backlog]);
    groups.append(panel(title, rows.length ? table(['Group','Incoming','Backlog'],rows) : el('p','No contributing cases.')));
  }
  const op = operations, sub = op.submissions, del = op.delivery;
  const detail = el('div');
  detail.append(table(['Observation','Result'],[
    ['Readiness',op.readiness.state],['Last readiness check',when(op.readiness.observed_at)],
    ['Successful submissions',sub.samples ? sub.successful + ' of ' + sub.samples : 'No observations'],
    ['Last submission',when(sub.last_observed_at)],['Submission p95 / p99',sub.samples ? pretty(sub.p95_ms)+' / '+pretty(sub.p99_ms)+' ms' : 'No observations'],
    ['Delivery backlog',del.backlog ?? 'Unknown'],['Dead letters',del.dead_letter ?? 'Unknown'],
    ['Failed attempts',del.failed_attempts ?? 'Unknown'],['Recoveries',del.recoveries ?? 'Unknown'],
    ['Delivery observed',when(del.observed_at)],['Last recovery',when(del.last_recovery_at)]
  ]));
  groups.append(panel('Operational health',detail)); area.append(groups);
  $('actions').hidden = false;
}
function executiveView(report) {
  const area = $('result'); area.replaceChildren(el('p',report.provenance,'meta'));
  const obs = report.observation;
  if (obs.state === 'observed') {
    area.append(stats([['Cases accepted',obs.cases],['Eligible population',obs.population],['Cases per 100',pretty(obs.cases_per_100)]]));
    const outcome = obs.outcomes;
    area.append(panel('Case outcomes',outcome.state === 'observed' ? table(['Outcome','Cases'],
        [['Closed resolved',outcome.closed_resolved],['Other',outcome.other]]) : el('p','Insufficient data for disclosure.')));
  } else area.append(panel('Demand and outcomes',el('p','Insufficient data for disclosure.')));
  const feedback = report.feedback;
  area.append(panel('Feedback',el('p',feedback?.state === 'observed' ?
    pretty(feedback.response_count)+' responses. '+feedback.provenance+'.' : 'Insufficient response data.')));
  const forecast = report.forecast;
  if (forecast.state === 'estimated') {
    const content = el('div'); content.append(el('p','September '+forecast.academic_year+': '+pretty(forecast.cases_per_100)+' cases per 100.'),
      el('p','Observed range '+forecast.observed_range_per_100.map(pretty).join('–')+' per 100. '+forecast.uncertainty),
      table(['Academic year','Cases','Population','Cases per 100'],forecast.samples.map(r =>
        [r.academic_year,r.cases,r.population,pretty(r.cases_per_100)])));
    area.append(panel('Seasonal estimate',content));
  } else area.append(panel('Seasonal estimate',el('p','Insufficient comparable September observations.')));
}
function query() {
  const p = new URLSearchParams();
  if (manager) {
    p.set('from',$('from').value); p.set('until',$('until').value);
    for (const key of ['service','agent','department']) if ($(key).value) p.set(key,$(key).value);
  } else { p.set('service',$('academic-service').value); p.set('period',$('year').value); }
  return p.toString();
}
async function refresh() {
  const version = ++generation; exportKey = ''; $('alert').textContent = '';
  $('detail').hidden = true; $('actions').hidden = true; $('result').replaceChildren(); offset = 0;
  activeQuery = query(); $('announcement').textContent = 'Loading report.';
  try {
    if (manager) { const [report,operations] = await Promise.all([api('/reports/manager?'+activeQuery,version),api('/reports/operations',version)]);
      managerView(report,operations); }
    else executiveView(await api('/analytics/executive?'+activeQuery,version));
    $('announcement').textContent = 'Report loaded.';
  } catch (error) { showError(error,version); }
}
async function cases(position) {
  const version=generation, request=++detailSerial;
  try { const page=await api('/reports/manager/cases?'+activeQuery+'&offset='+position,version);
    if (request !== detailSerial) return;
    offset=position;
    $('case-list').replaceChildren(el('p',page.total+' contributing cases; cutoff '+when(page.as_of)),
      table(['Case reference','Service','Status','Current assignee'],page.cases.map(c =>
        [c.id,c.service,statuses[c.status] || c.status.toLowerCase().replaceAll('_',' '),c.assignee])));
    $('previous').disabled=position===0; $('next').disabled=position+50>=page.total;
    $('detail').hidden=false; $('detail-title').focus();
  } catch(error) { showError(error,version); }
}
$('role-signin').addEventListener('submit', e => { e.preventDefault(); token=$('account').value;
  $('role-signin').hidden=true; $('workspace').hidden=false; $('sign-out').hidden=false; $('title').focus(); refresh(); });
$('sign-out').addEventListener('click', () => { ++generation; token=''; $('result').replaceChildren(); $('case-list').replaceChildren();
  for (const id of ['service','agent','department']) { $(id).value=''; choices(id,{}); }
  activeQuery=''; exportKey=''; offset=0;
  $('alert').textContent=''; $('announcement').textContent='Signed out.'; $('account').value=''; $('workspace').hidden=true;
  $('role-signin').hidden=false; $('sign-out').hidden=true; $('account').focus(); });
$('filters').addEventListener('submit',e => {e.preventDefault(); refresh();});
$('details').addEventListener('click',()=>cases(0)); $('previous').addEventListener('click',()=>cases(Math.max(0,offset-50)));
$('next').addEventListener('click',()=>cases(offset+50));
$('export').addEventListener('click',async () => { const version=generation; exportKey ||= crypto.randomUUID();
  try { const result=await api('/reports/manager/export?'+activeQuery,version,{method:'POST',headers:{'Idempotency-Key':exportKey}});
    const url=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:'application/json'}));
    const link=el('a'); link.href=url; link.download='help-manager-report.json'; link.click(); setTimeout(()=>URL.revokeObjectURL(url),1000);
    $('announcement').textContent='Aggregate report downloaded.';
  } catch(error) { showError(error,version); }});
$('title').textContent=manager?'Manager overview':'Executive insights'; document.title=$('title').textContent+' | HELP Connect';
document.querySelector('nav a[href="'+location.pathname+'"]').setAttribute('aria-current','page');
$('account').add(new Option(manager?'Test OSC manager':'Test executive',manager?'synthetic-supervisor':'synthetic-executive'));
$('manager-fields').hidden=!manager; $('executive-fields').hidden=manager;
for(const id of ['from','until']) $(id).disabled=!manager;
const campusDate=new Date(Date.now()+8*3600*1000).toISOString().slice(0,10);
$('until').value=new Date(Date.parse(campusDate)+86400000).toISOString().slice(0,10);
$('from').value=new Date(Date.parse(campusDate)-6*86400000).toISOString().slice(0,10);
$('year').value=Number(campusDate.slice(0,4))-(Number(campusDate.slice(5,7))<10?1:0);

$('prevention').hidden = !manager;
const academicFilters = $('academic-filters');
academicFilters.elements.year.value = campusDate.slice(0,4);
let academicSerial = 0;
let academicQuery = '';
const commandKeys = new Map();
function clearAcademic() {
  ++academicSerial;
  academicQuery = '';
  $('academic-result').replaceChildren();
  $('proposal').hidden = true;
}
academicFilters.addEventListener('input', clearAcademic);
$('sign-out').addEventListener('click', () => {
  clearAcademic();
  commandKeys.clear();
  $('proposal').reset();
  $('prevention').open = false;
});
async function loadAcademic() {
  const version = generation, serial = ++academicSerial;
  const query = new URLSearchParams(new FormData(academicFilters)).toString();
  const output = $('academic-result');
  $('proposal').hidden = true;
  try {
    const data = await api('/reports/improvements?' + query, version);
    if (serial !== academicSerial) return;
    academicQuery = query;
    output.replaceChildren();
    if (data.state !== 'observed') {
      output.append(el('p','Insufficient data for two comparable completed weeks.'));
    } else {
      output.append(el('p', data.source), el('p',data.uncertainty),
        table(['Academic year','Current cases','Current population','Cases per 100'],
          data.weeks.map(w => [w.academic_year,w.cases,w.population,w.per_100])),
        table(['Date','Cases','Cases per 100','Above previous academic rate'],
          data.weeks[1].days.map(d => [d.date,d.cases,d.per_100,d.above_previous_rate?'Yes':'No'])));
      $('proposal').hidden = false;
    }
    for (const action of data.actions) {
      const line = el('p', action.measure.replaceAll('_',' ') + ' ? ' + action.state +
        ' ? ' + action.owner + ' ? due ' + action.due);
      if (data.state === 'observed' && action.state === 'proposed') {
        const button = el('button','Approve action');
        button.type = 'button';
        button.addEventListener('click', () => decide({command:'approve',id:action.id},button));
        line.append(' ',button);
      }
      output.append(line);
      const history = el('details');
      history.append(el('summary','Decision history and original evidence'));
      for (const step of action.history || []) {
        history.append(el('h3',step.state + ' ? ' + when(step.recorded_at)),
          el('p','Recorded by ' + step.actor));
        if (step.evidence.state === 'observed') {
          history.append(table(['Academic year at decision','Cases at decision','Population at decision','Cases per 100'],
            step.evidence.weeks.map(w => [w.academic_year,w.cases,w.population,w.per_100])),
            el('p',step.evidence.source));
        } else {
          history.append(el('p','Original evidence unavailable in current scope.'));
        }
      }
      output.append(history);
    }
  } catch(error) { if (serial === academicSerial) showError(error,version); }
}
async function decide(command,button) {
  const version = generation, query = academicQuery;
  if (!query) return;
  const body = JSON.stringify(command), signature = query + body;
  if (!commandKeys.has(signature)) commandKeys.set(signature,crypto.randomUUID());
  button.disabled = true;
  try {
    await api('/reports/improvements?' + query,version,{method:'POST',body,
      headers:{'Content-Type':'application/json','Idempotency-Key':commandKeys.get(signature)}});
    if (query === academicQuery) await loadAcademic();
  } catch(error) { showError(error,version); }
  finally { button.disabled = false; }
}
academicFilters.addEventListener('submit', event => { event.preventDefault(); loadAcademic(); });
$('proposal').addEventListener('submit',event => {
  event.preventDefault();
  decide({command:'propose',...Object.fromEntries(new FormData(event.target))},event.submitter);
});

const team = $('team-work'), teamFilters = $('team-filters'), reassignment = $('team-assignment');
let teamPage = 0, teamSerial = 0, teamItem = null, pendingHandoff = null;
team.hidden = !manager || !team.hasAttribute('data-enabled');
for (const status of ['NEW', 'TRIAGED', 'ASSIGNED', 'IN_PROGRESS', 'WAITING_USER', 'WAITING_DEPARTMENT',
  'WAITING_VENDOR', 'ESCALATED', 'RESOLVED', 'PENDING_CONFIRMATION', 'REOPENED']) {
  teamFilters.elements.status.add(new Option(status.replaceAll('_', ' ').toLowerCase(), status));
}

function clearTeamAssignment() {
  teamItem = null;
  pendingHandoff = null;
  reassignment.reset();
  reassignment.hidden = true;
}

async function openTeamCase(row, version, serial) {
  clearTeamAssignment();
  try {
    const assignment = await api('/reports/team-work/' + row.id, version);
    if (serial !== teamSerial) return;
    teamItem = assignment;
    const current = assignment.agents[assignment.assignee] || 'Unassigned';
    const actor = assignment.actor === 'synthetic-osc-supervisor' ? 'Test OSC manager' : assignment.agents[assignment.actor];
    const detail = assignment.context ? ' · ' + assignment.context + ' · ' + actor + ' · ' + when(assignment.assigned_at) : '';
    $('team-current').textContent = current + ' · ' + row.id + detail;
    const select = reassignment.elements.assignee;
    select.replaceChildren(new Option('Choose an assignee', ''));
    for (const [id, name] of Object.entries(assignment.agents)) {
      if (id !== assignment.assignee) select.add(new Option(name, id));
    }
    reassignment.hidden = false;
    $('team-current').focus();
  } catch (error) { if (serial === teamSerial) showError(error, version); }
}

async function loadTeam(position = 0) {
  const version = generation, serial = ++teamSerial;
  clearTeamAssignment();
  $('team-results').replaceChildren();
  $('team-previous').hidden = true;
  $('team-next').hidden = true;
  const filters = new URLSearchParams({offset: position});
  for (const [key, value] of new FormData(teamFilters)) if (value) filters.set(key, value);
  try {
    const data = await api('/reports/team-work?' + filters, version);
    if (serial !== teamSerial) return;
    const assignees = teamFilters.elements.assignee, selected = assignees.value;
    assignees.replaceChildren(new Option('All assignees', ''), new Option('Unassigned', 'unassigned'));
    for (const [id, name] of Object.entries(data.agents || {})) assignees.add(new Option(name, id));
    assignees.value = selected;
    const output = $('team-results');
    for (const row of data.cases) {
      const open = el('button', 'Open case');
      open.type = 'button';
      open.setAttribute('aria-label', 'Open case ' + row.subject);
      open.addEventListener('click', () => openTeamCase(row, version, ++teamSerial));
      const timing = row.due_at ? row.deadline_state + ' · ' + when(row.due_at) : 'No scheduled deadline';
      const deadlines = [timing, row.followup_due_at && 'Follow-up ' + when(row.followup_due_at),
        row.case_due_at && 'Case target ' + when(row.case_due_at)].filter(Boolean).join(' · ');
      output.append(panel(row.subject, table(['Assignee', 'Status', 'Priority', 'Deadline', 'Last update', 'Wait'],
        [[data.agents?.[row.assignee] || 'Unassigned',
          row.status.replaceAll('_', ' ').toLowerCase(), row.priority_review ? 'Priority review' : 'Standard',
          deadlines, when(row.last_update), row.wait_reason || 'No active wait']])));
      output.lastElementChild.append(open);
    }
    if (!data.cases.length) output.append(el('p', 'No open cases match these filters.'));
    teamPage = position;
    $('team-previous').hidden = position === 0;
    $('team-next').hidden = !data.has_more;
  } catch (error) { if (serial === teamSerial) showError(error, version); }
}

team.addEventListener('toggle', () => { if (token && team.open) loadTeam(); });
teamFilters.addEventListener('submit', event => { event.preventDefault(); loadTeam(); });
$('team-previous').addEventListener('click', () => loadTeam(teamPage - 50));
$('team-next').addEventListener('click', () => loadTeam(teamPage + 50));
reassignment.addEventListener('submit', async event => {
  event.preventDefault();
  const version = generation, serial = teamSerial, item = teamItem;
  if (!item) return;
  const body = JSON.stringify({...Object.fromEntries(new FormData(reassignment)), expected_sequence: item.sequence});
  if (pendingHandoff?.body !== body) pendingHandoff = {body, key: crypto.randomUUID()};
  event.submitter.disabled = true;
  try {
    await api('/reports/team-work/' + item.id, version, {method: 'POST', body,
      headers: {'Content-Type': 'application/json', 'Idempotency-Key': pendingHandoff.key}});
    if (serial !== teamSerial) return;
    $('team-notice').textContent = 'Case reassigned.';
    await loadTeam(teamPage);
  } catch (error) { if (serial === teamSerial) showError(error, version); }
  finally { event.submitter.disabled = false; }
});
$('sign-out').addEventListener('click', () => {
  ++teamSerial;
  team.open = false;
  $('team-notice').textContent = '';
  $('team-results').replaceChildren();
  clearTeamAssignment();
});

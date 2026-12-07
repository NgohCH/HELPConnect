'use strict';

const element = id => document.getElementById(id);
const tokenFor = () => (element('duty').value === 'relief' ? 'synthetic-relief:' : 'synthetic-') + element('department').value;
const names = { start: 'Start task', complete: 'Complete task', reject: 'Refuse assignment', delegate: 'Delegate to relief staff',
  return: 'Return to department', take_over_task: 'Take over this task', wait: 'Record a wait',
  resume_task: 'Resume task', escalate_task: 'Escalate to OSC' };
let token = '';
let busy = false;
const myt = new Intl.DateTimeFormat('en-GB', {timeZone: 'Asia/Kuala_Lumpur', dateStyle: 'medium', timeStyle: 'short'});

function make(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

async function request(path, command, key) {
  const headers = { Authorization: 'Bearer ' + token };
  const options = { headers, cache: 'no-store' };
  if (command) {
    headers['Content-Type'] = 'application/json';
    headers['Idempotency-Key'] = key;
    Object.assign(options, { method: 'POST', body: JSON.stringify(command) });
  }
  const result = await fetch(path, options);
  if (!result.ok) throw new Error(result.status === 409 ? 'The task changed. Refresh the workspace before trying again.'
    : 'Workspace unavailable. Open the workspace again to check the current tasks.');
  return result.json();
}

function field(form, title, input) {
  const label = make('label', title);
  label.append(input);
  form.append(label);
  return label;
}

function taskForm(task) {
  const form = document.createElement('form');
  const action = document.createElement('select');
  for (const name of task.actions) action.add(new Option(names[name], name));
  field(form, 'Action', action);
  const reason = document.createElement('input');
  const next = document.createElement('input');
  next.maxLength = reason.maxLength = 400;
  const reasonLabel = field(form, 'Reason', reason);
  const nextLabel = field(form, 'Next action', next);
  const evidence = document.createElement('select');
  for (const value of ['fixture-a','fixture-b']) evidence.add(new Option(value, value));
  const evidenceLabel = field(form, 'Synthetic evidence', evidence);
  function showFields() {
    reasonLabel.hidden = !['return','delegate','take_over_task','reject','wait','escalate_task'].includes(action.value);
    nextLabel.hidden = !['wait','escalate_task'].includes(action.value);
    evidenceLabel.hidden = action.value !== 'complete' || !task.completion_evidence;
    reason.required = !reasonLabel.hidden;
    next.required = !nextLabel.hidden;
  }
  action.addEventListener('change', showFields);
  showFields();
  form.append(make('button', 'Record action'));
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (busy) return;
    const command = { action: action.value, expected_version: task.version };
    if (!reasonLabel.hidden) command.reason = reason.value;
    if (!nextLabel.hidden) command.next_action = next.value;
    if (!evidenceLabel.hidden) command.evidence = evidence.value;
    run(async () => {
      await request('/cases/' + task.case_id + '/workflow', command, 'department-' + task.version + '-' + action.value);
      await load();
      element('notice').textContent = 'Action recorded.';
    });
  });
  return form;
}

async function load() {
  element('board').hidden = true;
  element('tasks').replaceChildren();
  const board = await request('/department/tasks?work=' + element('work-view').value);
  element('board-title').textContent = board.department + ' workspace';
  const totals = element('totals');
  totals.replaceChildren();
  for (const [label, value] of Object.entries(board.totals)) {
    const cell = document.createElement('div');
    cell.append(make('dt', label[0].toUpperCase() + label.slice(1)), make('dd', value));
    totals.append(cell);
  }
  const selectedDuty = element('task-duty').value, state = element('task-state').value;
  const deadline = element('task-deadline').value;
  const dueSoon = Date.now() + 24 * 60 * 60_000;
  const selected = board.tasks.filter(task =>
    (!selectedDuty || selectedDuty === (task.assignee_name ? 'named' : task.on_relief ? 'relief' : 'primary'))
    && (!state || task.status === state)
    && (!deadline || (deadline === 'overdue' ? task.ola.breached
      : task.ola.deadline && !task.ola.breached && Date.parse(task.ola.deadline) <= dueSoon)));
  for (const task of selected) {
    const card = document.createElement('article');
    card.append(make('h3', 'Case ' + task.case_id),
      make('p', task.status.replaceAll('_', ' ') + ' · ' + (task.assignee_name ?? (task.on_relief ? 'Relief staff' : 'Department duty'))),
      make('p', 'Case elapsed ' + Math.floor(task.case_elapsed_seconds) + ' s · Task elapsed ' +
        (task.ola.elapsed_seconds === null ? 'awaiting assignment' : Math.floor(task.ola.elapsed_seconds) + ' s') +
        ' · Task allowance ' + task.ola.threshold_seconds + ' s'));
    if (task.service_targets) {
      for (const [name, label] of [['response', 'First response'], ['resolution', 'Resolution']]) {
        const target = task.service_targets[name];
        const deadline = new Date(target.due_at).toLocaleString('en-GB', {timeZone: 'UTC'});
        card.append(make('p', label + ' · ' + target.status + ' · Due ' + deadline + ' UTC'));
      }
    }
    if (task.waiting) card.append(make('p', 'Waiting · ' + task.waiting.reason + ' · ' + task.waiting.next_action));
    if (task.escalation) card.append(make('p', 'Escalated · ' + task.escalation.reason + ' · ' + task.escalation.next_action));
    if (task.ola.deadline) {
      card.append(make('p', (task.ola.breached ? 'Overdue · ' : 'Due · ') + myt.format(new Date(task.ola.deadline)) + ' MYT'));
    }
    card.append(make('p', 'Last updated ' + myt.format(new Date(task.last_update)) + ' MYT'));
    if (task.handoff) card.append(make('p', 'Assignment recorded by ' + task.handoff.actor + ' · ' + task.handoff.reason));
    if (task.actions.length) card.append(taskForm(task));
    element('tasks').append(card);
  }
  if (!selected.length) element('tasks').append(make('p', board.tasks.length ? 'No tasks match these filters.' : 'No tasks for this duty.'));
  element('board').hidden = false;
}

async function run(work) {
  if (busy) return;
  busy = true;
  element('account').inert = true;
  element('board').inert = true;
  element('notice').textContent = '';
  try { await work(); }
  catch (error) { element('board').hidden = true; element('notice').textContent = error.message; }
  finally { busy = false; element('account').inert = false; element('board').inert = false; }
}

element('account').addEventListener('input', () => { token = ''; element('board').hidden = true; });
element('account').addEventListener('submit', event => { event.preventDefault(); token = tokenFor(); run(load); });
element('refresh').addEventListener('click', () => run(load));
for (const id of ['work-view', 'task-duty', 'task-state', 'task-deadline']) {
  element(id).addEventListener('change', () => run(load));
}

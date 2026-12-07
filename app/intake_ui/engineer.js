'use strict';

const selector = document.getElementById('engineer');
const assignments = document.getElementById('assignments');
const statusLine = document.getElementById('status');
let session = 0;

async function request(path, actor, command, key) {
  const headers = {Authorization: 'Bearer ' + actor};
  const options = {headers, cache: 'no-store'};
  if (command) {
    headers['Content-Type'] = 'application/json';
    headers['Idempotency-Key'] = key;
    options.method = 'POST';
    options.body = JSON.stringify(command);
  }
  const result = await fetch(path, options);
  if (!result.ok) throw new Error('Request unavailable', {cause: result.status});
  return result.json();
}

function assignmentForm(item, actor, activeSession) {
  const form = document.createElement('form');
  const heading = document.createElement('h2');
  heading.textContent = (item.scope === 'task' ? 'IT task' : 'Whole case') + ' · ' + item.case_id;
  const label = document.createElement('label');
  label.textContent = 'Reply to student';
  const input = document.createElement('textarea');
  input.required = true;
  input.maxLength = 4000;
  label.append(input);
  const send = document.createElement('button');
  send.textContent = 'Send reply';
  const receiptStatus = document.createElement('p');
  receiptStatus.setAttribute('role', 'status');
  form.append(heading, label, send, receiptStatus);
  const handle = 'helpconnect.it.reply.' + actor + '.' + item.id;
  const path = '/department/assignments/' + item.id;
  async function recover() {
    send.disabled = true;
    let available = false;
    try {
      const key = sessionStorage.getItem(handle);
      if (key) {
        const receipt = await request(path + '/receipt', actor, {}, key);
        if (activeSession !== session) return;
        if (receipt.id) {
          sessionStorage.removeItem(handle);
          receiptStatus.textContent = 'Previous reply confirmed on this reference.';
        } else {
          receiptStatus.textContent = 'No receipt yet. Re-enter your reply to retry the pending update.';
        }
      }
      available = true;
    } catch {
      if (activeSession === session) receiptStatus.textContent = 'Could not check the previous receipt. Open My work again.';
    } finally {
      if (activeSession === session) send.disabled = !available;
    }
  }
  recover();
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (send.disabled || activeSession !== session) return;
    send.disabled = true;
    input.readOnly = true;
    try {
      const key = sessionStorage.getItem(handle) || crypto.randomUUID();
      sessionStorage.setItem(handle, key);
      await request(path + '/reply', actor, {text: input.value}, key);
      if (activeSession !== session) return;
      sessionStorage.removeItem(handle);
      input.value = '';
      receiptStatus.textContent = '';
      statusLine.textContent = 'Reply sent to the student on ' + item.case_id;
      input.focus();
    } catch {
      if (activeSession === session) statusLine.textContent = 'Reply unconfirmed. Retry or reopen My work to check your assignment.';
    } finally {
      input.readOnly = false;
      send.disabled = false;
    }
  });
  return form;
}

function historyCard(item, actor, activeSession) {
  const article = document.createElement('article');
  const title = document.createElement('h2');
  const scope = item.scope === 'task' ? 'IT task' : 'Whole case';
  title.textContent = scope + ' \u00b7 ' + item.case_id + (item.access === 'watcher' ? ' \u00b7 Watching' : '');
  const open = document.createElement('button');
  open.textContent = 'Read case history';
  const output = document.createElement('section');
  output.setAttribute('aria-label', 'Case history');
  const notice = document.createElement('p');
  notice.setAttribute('role', 'status');
  const path = '/department/assignments/' + item.id;
  article.dataset.reference = item.case_id;
  article.append(title, open, notice, output);
  let latest;
  let taskForm;
  if (item.scope === 'task' && item.access === 'assignee') {
    taskForm = workForm(path, actor, activeSession, () => latest, refresh, notice);
    article.append(taskForm);
  }

  async function refresh() {
    try {
      const history = await request(path + '/conversation', actor);
      if (activeSession !== session) return;
      const caseStatus = document.createElement('p');
      caseStatus.textContent = 'Case status: ' + history.status.toLowerCase().replaceAll('_', ' ');
      latest = history;
      if (taskForm) {
        taskForm.hidden = false;
        taskForm.querySelector('select').dispatchEvent(new Event('change'));
      }
      const issue = document.createElement('p');
      issue.textContent = 'Reported issue: ' + history.issue;
      const details = document.createElement('dl');
      for (const [key, value] of Object.entries(history.answers ?? {})) {
        const label = document.createElement('dt');
        label.textContent = key.replaceAll('_', ' ');
        const answer = document.createElement('dd');
        answer.textContent = String(value);
        details.append(label, answer);
      }
      for (const [name, target] of Object.entries(history.service_targets ?? {})) {
        if (!target?.due_at) continue;
        const label = document.createElement('dt');
        label.textContent = name + ' due';
        const date = document.createElement('dd');
        date.textContent = new Date(target.due_at).toLocaleString();
        details.append(label, date);
      }
      const messages = document.createElement('ol');
      messages.setAttribute('aria-label', 'Conversation');
      for (const message of history.messages) {
        const row = document.createElement('li');
        row.textContent = message.author + ' \u00b7 ' + message.kind.replaceAll('_', ' ') + ' \u00b7 ' + message.text;
        messages.append(row);
      }
      const activity = document.createElement('ol');
      activity.setAttribute('aria-label', 'Department task history');
      for (const task of history.task_history) {
        const row = document.createElement('li');
        const due = task.deadline && 'Due ' + new Date(task.deadline).toLocaleString();
        row.textContent = [new Date(task.at).toLocaleString(), task.department.toUpperCase(), task.author,
          task.action.replaceAll('_', ' '), task.result, task.reason, task.next_action, due]
          .filter(Boolean).join(' \u00b7 ');
        activity.append(row);
      }
      const events = document.createElement('ol');
      events.setAttribute('aria-label', 'Case activity');
      for (const event of history.case_activity) {
        const row = document.createElement('li');
        row.textContent = [new Date(event.at).toLocaleString(), event.author, event.to, event.reason]
          .filter(Boolean).join(' \u00b7 ');
        events.append(row);
      }
      output.replaceChildren(caseStatus, issue, details, messages, activity, events);
      notice.textContent = 'Case history loaded.';
    } catch {
      if (activeSession !== session) return;
      output.replaceChildren();
      latest = undefined;
      if (taskForm) taskForm.hidden = true;
      notice.textContent = 'Case history is unavailable. Open My work again to refresh access.';
    }
  }

  open.addEventListener('click', refresh);
  if (item.can_reply) article.append(assignmentForm(item, actor, activeSession));
  if (item.access === 'watcher') {
    const form = document.createElement('form');
    const label = document.createElement('label');
    label.textContent = 'Internal assistance';
    const input = document.createElement('textarea');
    input.required = true;
    input.maxLength = 4000;
    label.append(input);
    const send = document.createElement('button');
    send.textContent = 'Save internal assistance';
    form.append(label, send);
    const handle = 'helpconnect.it.assistance.' + actor + '.' + item.id;
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (send.disabled || activeSession !== session) return;
      send.disabled = true;
      input.readOnly = true;
      try {
        const key = sessionStorage.getItem(handle) || crypto.randomUUID();
        sessionStorage.setItem(handle, key);
        await request(path + '/assistance', actor, {text: input.value}, key);
        sessionStorage.removeItem(handle);
        if (activeSession !== session) return;
        input.value = '';
        await refresh();
        if (activeSession !== session) return;
        notice.textContent = 'Internal assistance saved.';
        input.focus();
      } catch {
        if (activeSession === session) notice.textContent = 'Assistance unconfirmed. Retry the same note to check.';
      } finally {
        send.disabled = false;
        input.readOnly = false;
      }
    });
    article.append(form);
  }
  return article;
}

function workForm(path, actor, activeSession, history, refresh, notice) {
  const form = document.createElement('form');
  form.hidden = true;
  form.setAttribute('aria-label', 'Update IT task');
  const action = document.createElement('select');
  for (const [value, label] of Object.entries({
    start: 'Start task', wait: 'Record a wait', resume_task: 'Resume task',
    complete: 'Complete task', reject: 'Reject task', escalate_task: 'Escalate task',
  })) action.append(new Option(label, value));
  function field(label, input) {
    const wrapper = document.createElement('label');
    wrapper.append(label, input);
    return wrapper;
  }
  const reason = document.createElement('input');
  const next = document.createElement('input');
  reason.maxLength = next.maxLength = 400;
  const reasonField = field('Reason', reason);
  const nextField = field('Next action', next);
  const evidence = document.createElement('select');
  evidence.append(new Option('Choose evidence', ''), new Option('fixture-a', 'fixture-a'),
    new Option('fixture-b', 'fixture-b'));
  const evidenceField = field('Completion evidence', evidence);
  const save = document.createElement('button');
  save.textContent = 'Save task action';
  function sync() {
    reason.required = ['wait', 'reject', 'escalate_task'].includes(action.value);
    next.required = ['wait', 'escalate_task'].includes(action.value);
    reasonField.hidden = !reason.required;
    nextField.hidden = !next.required;
    evidence.required = action.value === 'complete' && Boolean(history()?.completion_evidence);
    evidenceField.hidden = !evidence.required;
  }
  action.addEventListener('change', sync);
  sync();
  form.append(field('Task action', action), reasonField, nextField, evidenceField, save);
  let pending;
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (save.disabled || activeSession !== session || !history()) return;
    const command = {action: action.value, expected_version: history().version};
    if (reason.required) command.reason = reason.value;
    if (next.required) command.next_action = next.value;
    if (evidence.required) command.evidence = evidence.value;
    const signature = JSON.stringify(command);
    if (pending?.signature !== signature) pending = {signature, key: crypto.randomUUID()};
    save.disabled = true;
    try {
      await request(path + '/workflow', actor, command, pending.key);
      if (activeSession !== session) return;
      pending = undefined;
      await refresh();
      if (activeSession === session) notice.textContent = 'Task action saved.';
    } catch (error) {
      if (activeSession === session) notice.textContent = error.cause === 409
        ? 'The task changed or this action is unavailable. Read case history to refresh.'
        : 'Task action unconfirmed. Retry the same action to check.';
    } finally {
      save.disabled = false;
    }
  });
  return form;
}

function handoverForm(item, staff, actor, activeSession) {
  const form = document.createElement('form');
  form.dataset.reference = item.case_id;
  const title = document.createElement('h2');
  const current = staff.find(person => person.id === item.person)?.name ?? 'Unavailable engineer';
  title.textContent = (item.scope === 'task' ? 'IT task' : 'Whole case') + ' \u00b7 ' + item.case_id;
  const owner = document.createElement('p');
  owner.textContent = 'Current engineer: ' + current;
  const label = document.createElement('label');
  label.textContent = 'Incoming engineer';
  const select = document.createElement('select');
  select.required = true;
  select.append(new Option('Select an engineer', ''));
  for (const person of staff) {
    if (person.id !== item.person) select.append(new Option(person.name, person.id));
  }
  label.append(select);
  const reasonLabel = document.createElement('label');
  reasonLabel.textContent = 'Internal handover reason';
  const reason = document.createElement('textarea');
  reason.required = true;
  reason.maxLength = 400;
  reasonLabel.append(reason);
  const submit = document.createElement('button');
  submit.textContent = 'Hand over';
  form.append(title, owner, label, reasonLabel, submit);
  let pending;
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (submit.disabled || activeSession !== session) return;
    submit.disabled = true;
    select.disabled = true;
    if (pending?.assignee !== select.value || pending.reason !== reason.value) {
      pending = {assignee: select.value, reason: reason.value, key: crypto.randomUUID()};
    }
    try {
      await request('/department/assignments/' + item.id + '/handover',
        actor, {assignee: pending.assignee, reason: pending.reason}, pending.key);
      if (activeSession !== session) return;
      await loadWork(actor, activeSession);
      if (activeSession !== session) return;
      statusLine.textContent = 'Handover recorded on ' + item.case_id;
      document.querySelector('#login button').focus();
    } catch (error) {
      if (activeSession === session) statusLine.textContent = error.cause === 409
        ? 'The assignment has changed. Open My work again.' : 'Handover unconfirmed. Retry to check.';
    } finally {
      submit.disabled = false;
      select.disabled = false;
    }
  });
  return form;
}

async function loadWork(actor, activeSession) {
  const result = await request('/department/my-work', actor);
  if (activeSession !== session) return;
  if (result.staff) {
    assignments.replaceChildren(...result.assignments.map(item => handoverForm(item, result.staff, actor, activeSession)));
    statusLine.textContent = result.assignments.length + ' IT assignments available for handover.';
    return;
  }
  assignments.replaceChildren(...result.assignments.map(item => item.history
    ? historyCard(item, actor, activeSession) : assignmentForm(item, actor, activeSession)));
  statusLine.textContent = result.author + ' \u00b7 ' + result.assignments.length
    + (result.assignments.some(item => item.history) ? ' items in IT work.' : ' assignments available for reply.');
}

function reset() {
  assignments.replaceChildren();
  statusLine.textContent = '';
  return ++session;
}

selector.addEventListener('change', reset);
document.getElementById('login').addEventListener('submit', async event => {
  event.preventDefault();
  const activeSession = reset();
  const actor = selector.value;
  try {
    await loadWork(actor, activeSession);
  } catch {
    if (activeSession === session) statusLine.textContent = 'Could not open your assignments.';
  }
});

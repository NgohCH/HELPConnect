'use strict';

const element = id => document.getElementById(id);
const views = ['sign-in', 'student-home', 'agent-home', 'case'];
const category = element('category');
const studentForm = element('intake-form');
const description = element('description');
const caseLookup = element('case-lookup');
const moreCases = element('more-cases');
const newSubmission = element('new-submission');
const recoverSubmission = element('recover-submission');
const pendingSubmission = element('pending-submission');
const retireSubmission = element('retire-submission');
const attemptSlots = {
  'synthetic-a': 'help-connect:pending:1',
  'synthetic-b': 'help-connect:pending:2'
};
const isAgent = () => ['synthetic-agent', 'synthetic-agent-2', 'synthetic-restricted-agent'].includes(token);
const statusLabels = {
  NEW: 'New', TRIAGED: 'Triaged', ASSIGNED: 'Assigned', IN_PROGRESS: 'In progress',
  WAITING_USER: 'Waiting for student information', WAITING_DEPARTMENT: 'Waiting for a department',
  REOPENED: 'Reopened', WAITING_VENDOR: 'Waiting for a service provider', ESCALATED: 'Escalated', RESOLVED: 'Remedy delivered',
  PENDING_CONFIRMATION: 'Pending confirmation', CLOSED_RESOLVED: 'Closed, resolved',
  CLOSED_UNRESOLVED: 'Closed, unresolved', WITHDRAWN: 'Withdrawn'
};
let token = '';
let catalogue = {};
let activeCase = null;
let pendingKey = '';
let queueCursor = '';
let queueFilters = new URLSearchParams();
let workspaceEnabled = false;
let assignmentVersion = '0';
let pendingAssignment;
let busy = false;

function show(view) {
  for (const id of views) element(id).hidden = id !== view;
  caseLookup.hidden = view !== 'student-home' && view !== 'agent-home';
  element(view).querySelector('h1').focus();
}

function node(tag, text) {
  const child = document.createElement(tag);
  child.textContent = text;
  return child;
}

async function api(path, { body, key } = {}) {
  const headers = { Authorization: 'Bearer ' + token };
  const options = { headers, cache: 'no-store' };
  if (key !== undefined) headers['Idempotency-Key'] = key;
  if (body !== undefined) {
    headers['Content-Type'] = 'application/json';
    options.method = 'POST';
    options.body = body;
  }
  const response = await fetch(path, options);
  if (!response.ok) {
    const error = new Error('Request failed');
    error.status = response.status;
    throw error;
  }
  return response.json();
}

async function run(control, task, message) {
  if (busy) return;
  busy = true;
  control.setAttribute('aria-disabled', 'true');
  element('alert').textContent = '';
  try {
    await task();
  } catch (error) {
    element('alert').textContent = typeof message === 'function' ? message(error) : message;
  } finally {
    control.removeAttribute('aria-disabled');
    busy = false;
  }
}

function fillOptions(select, options, prompt) {
  select.replaceChildren(new Option(prompt, ''));
  for (const [id, label] of Object.entries(options)) select.add(new Option(label, id));
}

function updateQuestions(announce = true) {
  element('guidance-list').replaceChildren();
  element('guidance').hidden = !catalogue[category.value]?.knowledge_enabled;
  const container = element('questions');
  const before = container.childElementCount;
  const questions = catalogue[category.value]?.questions ?? [];
  container.replaceChildren();
  for (const question of questions) {
    const label = node('label', question.label);
    const field = document.createElement('select');
    field.id = question.id;
    field.required = true;
    label.htmlFor = field.id;
    fillOptions(field, question.options, 'Choose a service');
    container.append(label, field);
  }
  element('announcement').textContent = announce && (questions.length || before)
    ? questions.length ? 'One follow-up question added.' : 'Follow-up question removed.'
    : '';
}

function renderCases(list, cases, append = false) {
  if (!append) list.replaceChildren();
  for (const item of cases) {
    const li = document.createElement('li');
    const prefix = item.priority_review ? 'Priority review · ' : '';
    const button = node('button', prefix + (statusLabels[item.status] ?? item.status) + ' · ' + item.id);
    button.className = 'secondary';
    if (item.subject !== undefined) {
      button.classList.add('queue-case');
      button.replaceChildren(
        node('strong', item.subject || 'Case details'),
        node('span', item.service + ' \u00b7 ' + item.owner + ' \u00b7 ' + (item.assigned_to ?? 'Unassigned')),
        node('span', (item.priority_review ? 'Priority review' : 'Standard priority') + ' \u00b7 ' +
          (statusLabels[item.status] ?? item.status)),
        node('span', item.next_action),
        node('span', item.due_at ? 'Follow-up due ' + malaysiaTime(item.due_at) : 'No scheduled follow-up'),
        node('small', item.id)
      );
    }
    button.addEventListener('click', () => run(button, () => openCase(item.id), 'Could not open this case. Try again.'));
    li.append(button);
    list.append(li);
  }
}

function renderNotices(notices) {
  const list = element('notice-list');
  list.replaceChildren();
  for (const notice of notices) {
    const li = document.createElement('li');
    const topic = catalogue[notice.action_category] ? notice.action_category : 'general';
    const link = node('a', 'Get help with ' + catalogue[topic].label.toLowerCase());
    link.href = '#category';
    link.addEventListener('click', event => {
      event.preventDefault();
      if (busy) return;
      category.value = topic;
      updateQuestions();
      category.focus();
    });
    li.append(node('strong', notice.title), node('p', notice.message), link);
    list.append(li);
  }
  element('notices').hidden = !notices.length;
}

async function loadAgentQueue(after = '') {
  const query = after ? new URLSearchParams({ after }) : queueFilters;
  if (after && queueFilters.has('q')) query.set('q', queueFilters.get('q'));
  const { cases, next, workspace, services } = await api('/intake/queue' + (query.size ? '?' + query : ''));
  const filters = element('queue-filters');
  workspaceEnabled = Boolean(workspace);
  filters.hidden = !workspace;
  element('agent-activity').hidden = !workspace;
  if (!after) element('activity-counts').replaceChildren();
  if (workspace && !element('activity-through').value) {
    const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Kuala_Lumpur',
      year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
    element('activity-through').value = today;
    element('activity-from').value = today.slice(0, 7) + '-01';
  }
  if (workspace) {
    fillOptions(element('queue-status'), statusLabels, 'All statuses');
    element('queue-status').value = queueFilters.get('status') ?? '';
    element('queue-work').value = queueFilters.get('work') ?? '';
    element('queue-search').value = queueFilters.get('q') ?? '';
    fillOptions(element('queue-service'), services, 'All services');
    element('queue-service').value = queueFilters.get('service') ?? '';
    element('queue-priority').value = queueFilters.get('priority') ?? '';
  }
  renderCases(element('agent-list'), cases, Boolean(after));
  queueCursor = next;
  moreCases.hidden = !queueCursor;
  element('empty-queue').hidden = Boolean(after || cases.length);
  if (!after) {
    show('agent-home');
  } else {
    const firstNewCase = element('agent-list').children[element('agent-list').children.length - cases.length];
    (firstNewCase?.firstElementChild ?? element('agent-home').querySelector('h1')).focus();
  }
}

async function returnToQueue() {
  element('activity-counts').replaceChildren();
  element('agent-activity').hidden = true;
  clearAssignment();
  element('agent-list').replaceChildren();
  queueCursor = '';
  moreCases.hidden = true;
  element('empty-queue').hidden = true;
  show('agent-home');
  element('announcement').textContent = 'Checking queue access.';
  try {
    await loadAgentQueue();
  } finally {
    element('announcement').textContent = '';
  }
  element('announcement').textContent = 'Queue updated.';
}

async function home() {
  if (isAgent()) return loadAgentQueue();
  const [questions, notices, cases] = await Promise.all([
    api('/intake/questions'), api('/intake/notices'), api('/cases')
  ]);
  catalogue = questions;
  const formerCategory = category.value;
  fillOptions(category, Object.fromEntries(Object.entries(questions).map(([id, entry]) => [id, entry.label])),
    'Choose a topic');
  category.value = formerCategory || '';
  renderNotices(notices);
  renderCases(element('student-list'), cases);
  element('student-cases').hidden = !cases.length;
  pendingSubmission.hidden = !pendingKey;
  show('student-home');
}

element('find-guidance').addEventListener('click', event => run(event.currentTarget, async () => {
  const service = category.value;
  const articles = await api('/intake/knowledge?service=' + encodeURIComponent(service));
  if (category.value !== service) return;
  const list = element('guidance-list');
  list.replaceChildren();
  for (const article of articles) {
    const li = node('li', ''); li.append(node('strong', article.title), node('p', article.text)); list.append(li);
  }
  if (!articles.length) list.append(node('li', 'No approved guidance for this topic.'));
}, 'Could not load guidance. Try again.'));

function renderDetails(list, entries) {
  list.replaceChildren();
  for (const [label, value] of entries) list.append(node('dt', label), node('dd', value));
}

const messageLabels = {
  acknowledgement: 'Automatic acknowledgement',
  reply: 'Reply', internal_note: 'Internal OSC note', request_information: 'Request information',
  propose_resolution: 'Propose a resolution', confirm: 'Confirm resolution', dispute: 'Dispute resolution'
};
let pendingMessage = null;
let openProposal = null;

function clearConversation() {
  element('conversation-panel').hidden = true;
  element('conversation-history').replaceChildren();
  element('message-form').reset();
  pendingMessage = null;
  openProposal = null;
}

async function loadConversation() {
  const messages = await api('/intake/cases/' + activeCase.id + '/conversation');
  const history = element('conversation-history');
  history.replaceChildren();
  for (const message of messages) {
    const item = node('li', '');
    const author = message.team ? message.author + ' · ' + message.team : message.author;
    item.append(node('strong', author + ' · ' + messageLabels[message.kind]),
                node('p', message.text));
    history.append(item);
  }
  const proposal = messages.filter(message => message.kind === 'propose_resolution').at(-1);
  openProposal = proposal && !messages.some(message => message.proposal === proposal.id) ? proposal.id : null;
  const kinds = isAgent() ? ['reply', 'request_information', 'propose_resolution', 'internal_note'] : ['reply'];
  if (!isAgent() && openProposal) kinds.push('confirm', 'dispute');
  element('message-kind').replaceChildren(...kinds.map(kind => new Option(messageLabels[kind], kind)));
  element('conversation-panel').hidden = false;
}

element('load-conversation').addEventListener('click', event =>
  run(event.currentTarget, loadConversation, 'Could not load the conversation. Try again.'));
element('message-form').addEventListener('submit', event => {
  event.preventDefault();
  run(event.submitter, async () => {
    const kind = element('message-kind').value;
    const command = {kind, text: element('message-text').value};
    if (kind === 'confirm' || kind === 'dispute') command.proposal = openProposal;
    const body = JSON.stringify(command);
    if (!pendingMessage || pendingMessage.body !== body) pendingMessage = {body, key: crypto.randomUUID()};
    await api('/intake/cases/' + activeCase.id + '/conversation', pendingMessage);
    element('message-text').value = '';
    pendingMessage = null;
    const savedCase = activeCase.id;
    const updated = await api('/intake/cases/' + savedCase);
    if (activeCase?.id !== savedCase) return;
    Object.assign(activeCase, updated);
    renderCaseDetails(activeCase);
    await loadConversation();
    element('message-text').focus();
    element('announcement').textContent = 'Case updated.';
  }, 'Could not confirm your update. Check the conversation or retry the same message.');
});

function malaysiaTime(value) {
  return new Intl.DateTimeFormat('en-GB', { timeZone: 'Asia/Kuala_Lumpur',
    dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value)) + ' MYT';
}

function clearAssignment() {
  element('assignment').hidden = true;
  element('assignment-form').reset();
  for (const id of ['assignment-current', 'assignment-context', 'assignment-to']) element(id).replaceChildren();
  pendingAssignment = undefined;
}

function renderAssignment(assignment) {
  assignmentVersion = assignment.sequence;
  element('assignment-current').textContent = assignment.assignee
    ? 'Assigned to ' + assignment.agents[assignment.assignee] : 'Unassigned';
  element('assignment-context').textContent = [assignment.context,
    assignment.due_at ? 'Follow-up due ' + malaysiaTime(assignment.due_at) : ''].filter(Boolean).join(' · ');
  fillOptions(element('assignment-to'), assignment.agents, 'Unassigned');
  element('assignment-to').value = assignment.assignee ?? '';
  element('assignment').hidden = false;
}

element('assignment-form').addEventListener('submit', event => {
  event.preventDefault();
  run(event.submitter, async () => {
    const path = '/intake/cases/' + activeCase.id + '/assignment';
    const body = { assignee: element('assignment-to').value || null, expected_sequence: assignmentVersion,
      context: element('assignment-note').value };
    const due = element('assignment-due').value;
    if (due) body.due_at = due + '+08:00';
    const signature = JSON.stringify([activeCase.id, body]);
    if (pendingAssignment?.signature !== signature) pendingAssignment = { signature, key: crypto.randomUUID() };
    await api(path, { body: JSON.stringify(body), key: pendingAssignment.key });
    const current = await api(path);
    clearAssignment();
    renderAssignment(current);
    element('announcement').textContent = 'Assignment saved.';
  }, error => error.status === 409 ? 'The assignment has changed. Reopen the case to check it.'
    : 'Could not confirm the assignment. Try again.');
});

element('activity-period').addEventListener('submit', event => {
  event.preventDefault();
  run(event.submitter, async () => {
    element('activity-counts').replaceChildren();
    const period = new URLSearchParams({ from: element('activity-from').value, through: element('activity-through').value });
    const counts = await api('/intake/activity?' + period);
    renderDetails(element('activity-counts'), [['Assignments received', counts.assignments],
      ['First responses', counts.first_responses], ['Resolutions recorded', counts.resolutions]]);
    element('announcement').textContent = 'Personal statistics updated.';
  }, 'Could not load statistics. Check the reporting dates and try again.');
});

function renderCaseDetails(record) {
  renderDetails(element('case-details'), [
    ['Case reference', record.id], ['Status', statusLabels[record.status] ?? record.status ?? 'Temporarily unavailable'],
    ['Next action', record.next_action]
  ]);
}

function renderCase(record, heading) {
  clearAssignment();
  clearConversation();
  activeCase = record;
  element('case-family').hidden = !record.can_link_children;
  element('child-reference').value = '';
  renderCases(element('child-list'), record.children ?? []);
  element('case-heading').textContent = heading;
  renderCaseDetails(record);
  element('summary').hidden = !record.summary;
  if (record.summary) {
    const { category: topic, issue, affected_service: service } = record.summary;
    const entries = [['Topic', topic], ['Reported issue', issue]];
    if (service) entries.push(['Affected service', service]);
    renderDetails(element('summary-details'), entries);
  } else {
    element('summary-details').replaceChildren();
  }
  element('full-issue').hidden = !record.description;
  element('full-issue').open = false;
  element('full-description').textContent = record.description ?? '';
  element('reopen-incident').hidden = !record.can_reopen_incident;
  element('assistance').hidden = isAgent() || record.priority_review;
  show('case');
}

async function openCase(id, heading = 'Case details') {
  const record = await api('/intake/cases/' + encodeURIComponent(id));
  if (record.can_link_children) {
    record.children = await api('/cases/' + encodeURIComponent(id) + '/children');
  }

  const assignment = isAgent() && workspaceEnabled
    ? await api('/intake/cases/' + encodeURIComponent(id) + '/assignment') : null;
  // Give Back a distinct history entry without putting a reference in it.
  if (isAgent()) history.pushState({ view: 'osc-case' }, '');
  renderCase(record, heading);
  if (assignment) renderAssignment(assignment);
}

element('reopen-incident').addEventListener('click', event => {
  const id = activeCase.id;
  run(event.currentTarget, async () => {
    await api('/intake/cases/' + encodeURIComponent(id) + '/reopen-incident',
      { body: '{}', key: 'incident-reopen-' + id });
    await openCase(id);
    element('announcement').textContent = 'Your case has reopened. OSC will continue helping you.';
  }, 'Could not confirm reopening. Open your case again or retry.');
});

element('link-child').addEventListener('submit', event => {
  event.preventDefault();
  run(event.submitter, async () => {
    const parent = activeCase.id;
    const child = element('child-reference').value.trim().toLowerCase();
    const path = '/cases/' + encodeURIComponent(parent) + '/children';
    await api(path, { body: JSON.stringify({ child_id: child }), key: 'link-' + child });
    renderCases(element('child-list'), await api(path));
    element('child-reference').value = '';
    element('announcement').textContent = 'Child case linked.';
  }, 'Could not link this case. Check the reference and try again.');
});

element('fixture-form').addEventListener('submit', event => {
  event.preventDefault();
  run(event.submitter, async () => {
    token = element('fixture').value;
    migrateStoredAttempts();
    pendingKey = '';
    if (!isAgent()) {
      try {
        pendingKey = readAttempt();
      } catch {
        // Sign-in remains available while storage is blocked. Submission checks again.
      }
    }
    await home();
    element('sign-out').hidden = false;
  }, 'Could not sign in to the synthetic service. Try again.');
});

category.addEventListener('change', () => updateQuestions());
function checkDescription() {
  const message = !description.value.replace(/[\p{White_Space}\u001c-\u001f]/gu, '') ? 'Describe what you need help with.' :
    new TextEncoder().encode(description.value).length > 4000 ? 'Shorten the description and try again.' : '';
  description.setCustomValidity(message);
}
description.addEventListener('input', checkDescription);

function saveAttempt(slot, key) {
  sessionStorage.setItem(slot, key);
  if (sessionStorage.getItem(slot) !== key) throw new Error('Receipt storage unavailable');
}

function storedAttempts(fixture) {
  const primary = attemptSlots[fixture];
  const overflow = Object.keys(sessionStorage).filter(slot => slot.startsWith(primary + ':remaining:')).sort();
  const legacySlot = 'help-connect:pending:' + fixture;
  return [primary, ...overflow, legacySlot]
    .map(slot => [slot, sessionStorage.getItem(slot)])
    .filter(([, key]) => key);
}

function migrateStoredAttempt(fixture) {
  const attempts = storedAttempts(fixture);
  if (!attempts.length) return;
  const primary = attemptSlots[fixture];
  const [firstSlot, firstKey] = attempts[0];
  if (firstSlot !== primary) {
    saveAttempt(primary, firstKey);
    sessionStorage.removeItem(firstSlot);
  }

  const legacySlot = 'help-connect:pending:' + fixture;
  const legacyKey = sessionStorage.getItem(legacySlot);
  if (!legacyKey) return;
  const alreadySaved = attempts.some(([slot, key]) => slot !== legacySlot && key === legacyKey);
  if (!alreadySaved) {
    // Separate entries let resolved handles be removed even when writes hit quota.
    saveAttempt(primary + ':remaining:' + legacyKey, legacyKey);
  }
  sessionStorage.removeItem(legacySlot);
}

function migrateStoredAttempts() {
  for (const fixture of Object.keys(attemptSlots)) {
    try {
      migrateStoredAttempt(fixture);
    } catch {
      // Keep a legacy handle in place if its new slot cannot be saved.
    }
  }
}

function readAttempt() {
  try {
    migrateStoredAttempt(token);
  } catch {
    // A failed move can leave readable handles in their original slots.
  }
  return storedAttempts(token)[0]?.[1] ?? '';
}

migrateStoredAttempts();

function clearPendingKey() {
  const resolvedKey = pendingKey;
  try {
    for (const [slot, key] of storedAttempts(token)) {
      if (key === resolvedKey) sessionStorage.removeItem(slot);
    }
    pendingKey = readAttempt();
  } catch {
    // Do not offer a fresh request if the remaining handles could not be checked.
  }
  pendingSubmission.hidden = !pendingKey;
  retireSubmission.hidden = true;
}

async function showReceipt(id) {
  try {
    await openCase(id, 'Request received');
  } catch {
    renderCase({ id, next_action: 'Open your case again to check for updates.' }, 'Request received');
  }
  clearPendingKey();
  studentForm.reset();
  updateQuestions(false);
}

async function recoverAttempt(retire = false) {
  const result = await api('/intake/receipt', { key: pendingKey, body: retire ? '{}' : undefined });
  if (result.id) {
    await showReceipt(result.id);
  } else if (result.state === 'retired') {
    clearPendingKey();
    if (pendingKey) {
      element('announcement').textContent = 'Check your next earlier request before submitting again.';
      recoverSubmission.focus();
    } else {
      element('announcement').textContent = 'You can submit a new request.';
      description.focus();
    }
  } else {
    retireSubmission.hidden = false;
    element('announcement').textContent = 'Still awaiting confirmation. Check again or continue with a new request.';
  }
}

studentForm.addEventListener('submit', event => {
  event.preventDefault();
  checkDescription();
  if (!description.reportValidity()) return;
  run(event.submitter, async () => {
    let key;
    try {
      pendingKey ||= readAttempt();
      if (!pendingKey) {
        key = crypto.randomUUID();
        saveAttempt(attemptSlots[token], key);
      }
    } catch {
      element('alert').textContent = 'Submission paused. Allow session storage and try again.';
      return;
    }
    if (pendingKey) {
      pendingSubmission.hidden = false;
      await recoverAttempt();
      if (pendingKey && !element('student-home').hidden) recoverSubmission.focus();
      return;
    }
    const answers = {};
    for (const question of catalogue[category.value].questions) answers[question.id] = element(question.id).value;
    const body = JSON.stringify({ text: description.value, category: category.value, answers });
    pendingKey = key;
    pendingSubmission.hidden = false;
    const { id } = await api('/intake/cases', { body, key });
    await showReceipt(id);
  }, 'Could not confirm your request. Check your earlier request before submitting again.');
});

recoverSubmission.addEventListener('click', () => {
  run(recoverSubmission, () => recoverAttempt(), 'Could not check your earlier request. Try again.');
});

newSubmission.addEventListener('click', () => {
  run(newSubmission, () => recoverAttempt(true), 'Could not resolve your earlier request. Try again.');
});

moreCases.addEventListener('click', () => {
  run(moreCases, () => loadAgentQueue(queueCursor), error => error.status === 404
    ? 'This queue view has expired. Refresh the queue to continue.'
    : 'Could not load more cases. Try again.');
});

element('queue-filters').addEventListener('submit', event => {
  event.preventDefault();
  run(event.submitter, async () => {
    const selected = new URLSearchParams();
    const search = element('queue-search').value.trim();
    if (search) selected.set('q', search);
    if (element('queue-work').value) selected.set('work', element('queue-work').value);
    if (element('queue-status').value) selected.set('status', element('queue-status').value);
    if (element('queue-service').value) selected.set('service', element('queue-service').value);
    if (element('queue-priority').value) selected.set('priority', element('queue-priority').value);
    queueFilters = selected;
    await returnToQueue();
  }, 'Could not apply the queue filters. Refresh the queue to try again.');
});

element('refresh-queue').addEventListener('click', event => {
  run(event.currentTarget, () => loadAgentQueue(), 'Could not refresh the queue. Try again.');
});

element('assistance').addEventListener('click', event => {
  run(event.currentTarget, async () => {
    const previous = activeCase;
    await api('/intake/cases/' + encodeURIComponent(previous.id) + '/assistance',
      { body: '{}', key: crypto.randomUUID() });
    try {
      await openCase(previous.id, 'Human assistance requested');
    } catch {
      renderCase({
        ...previous, status: null, priority_review: true,
        next_action: 'OSC will review your request for human assistance.'
      }, 'Human assistance requested');
    }
  }, 'Could not confirm your request for human assistance. Try again.');
});

element('case-back').addEventListener('click', event => {
  if (isAgent()) {
    if (!busy) history.back();
    return;
  }
  run(event.currentTarget, home, 'Could not load your cases. Try again.');
});

window.addEventListener('popstate', () => {
  if (isAgent() && !element('case').hidden) {
    run(element('refresh-queue'), returnToQueue, 'Could not check queue access. Refresh the queue to try again.');
  }
});

caseLookup.addEventListener('submit', event => {
  event.preventDefault();
  run(event.submitter, async () => {
    await openCase(element('case-reference').value);
    caseLookup.reset();
  }, 'Could not open this case. Check the reference and try again.');
});

element('sign-out').addEventListener('click', () => {
  if (busy) return;
  clearConversation();
  element('guidance-list').replaceChildren();

  clearAssignment();
  workspaceEnabled = false;
  element('activity-period').reset();
  element('activity-counts').replaceChildren();
  element('agent-activity').open = false;
  element('agent-activity').hidden = true;
  token = '';
  queueFilters = new URLSearchParams();
  element('queue-filters').reset();
  element('queue-filters').hidden = true;
  activeCase = null;
  pendingKey = '';
  queueCursor = '';
  pendingSubmission.hidden = true;
  retireSubmission.hidden = true;
  catalogue = {};
  studentForm.reset();
  description.setCustomValidity('');
  caseLookup.reset();
  category.replaceChildren();
  element('questions').replaceChildren();
  for (const id of ['alert', 'announcement', 'notice-list', 'case-details', 'summary-details',
    'full-description', 'student-list', 'agent-list']) element(id).replaceChildren();
  element('fixture-form').reset();
  element('sign-out').hidden = true;
  show('sign-in');
});

// A slow script load must not expose a form that can submit a native page navigation.
element('startup').hidden = true;
element('sign-in').hidden = false;

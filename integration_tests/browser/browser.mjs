import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { setTimeout as delay } from 'node:timers/promises';

const [intake, department, confidential] = process.argv.slice(2);
const profile = process.env.T006_PROFILE;
const chrome = spawn(process.env.T006_CHROME, [
  '--headless', '--disable-background-networking', '--no-first-run', '--remote-debugging-port=0',
  '--user-data-dir=' + profile, 'about:blank',
], {windowsHide: true, stdio: 'ignore'});

async function until(check, description) {
  for (let count = 0; count < 160; count++) {
    if (await check()) return;
    await delay(100);
  }
  throw new Error('Timed out: ' + description);
}

async function request(origin, path, token, body, key = crypto.randomUUID()) {
  const headers = {Authorization: 'Bearer ' + token};
  const options = {headers};
  if (body) {
    headers['Content-Type'] = 'application/json';
    headers['Idempotency-Key'] = key;
    options.method = 'POST';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(origin + path, options);
  return {status: response.status, value: await response.json()};
}

let socket;
try {
  let port;
  await until(async () => {
    try { port = (await readFile(join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0].trim(); }
    catch { return false; }
    return Boolean(port);
  }, 'Chrome DevTools');
  const pages = await (await fetch('http://127.0.0.1:' + port + '/json/list')).json();
  socket = new WebSocket(pages.find(page => page.type === 'page').webSocketDebuggerUrl);
  await once(socket, 'open', {signal: AbortSignal.timeout(8000)});
  let sequence = 0;
  const pending = new Map();
  socket.onmessage = ({data}) => {
    const message = JSON.parse(data);
    const call = pending.get(message.id);
    if (!call) return;
    pending.delete(message.id);
    if (message.error) call.reject(new Error(message.error.message));
    else call.resolve(message.result);
  };
  const send = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++sequence;
    pending.set(id, {resolve, reject});
    socket.send(JSON.stringify({id, method, params}));
  });
  async function evaluate(expression) {
    const result = await send('Runtime.evaluate', {expression, returnByValue: true});
    if (result.exceptionDetails) throw new Error(result.exceptionDetails.text + ' in ' + expression);
    return result.result.value;
  }
  const value = (selector, next) => evaluate('document.querySelector(' + JSON.stringify(selector)
    + ').value = ' + JSON.stringify(next));
  const press = selector => evaluate('document.querySelector(' + JSON.stringify(selector) + ').click()');
  const text = selector => evaluate('document.querySelector(' + JSON.stringify(selector) + ')?.textContent || ""');
  const visible = selector => evaluate('Boolean(document.querySelector(' + JSON.stringify(selector) + ')?.getClientRects().length)');
  async function afterNavigation(previous, selector) {
    await until(async () => {
      try {
        const loaded = await evaluate('document.readyState === "complete" && performance.timeOrigin !== ' + previous);
        return loaded && await visible(selector);
      } catch {
        return false;
      }
    }, selector);
  }
  async function navigate(url, selector) {
    const previous = await evaluate('performance.timeOrigin');
    await send('Page.navigate', {url});
    await afterNavigation(previous, selector);
  }

  const browser = await send('Browser.getVersion');
  await send('Emulation.setDeviceMetricsOverride', {
    width: 390, height: 844, mobile: true, deviceScaleFactor: 1,
  });
  await navigate(intake + '/intake', '#fixture');
  await value('#fixture', 'synthetic-a');
  await press('#fixture-form button');
  await until(() => visible('#intake-form > button'), 'student intake');
  await value('#description', 'Synthetic browser receipt recovery for Moodle');
  await value('#category', 'access');
  await evaluate('document.querySelector("#category").dispatchEvent(new Event("change"))');
  await value('#affected_service', 'moodle');
  await evaluate(`(() => {
    const originalFetch = window.fetch;
    window.fetch = async (resource, options) => {
      const response = await originalFetch(resource, options);
      const url = new URL(resource, location.origin);
      if (url.pathname === '/intake/cases' && options?.method === 'POST' && response.ok) {
        window.fetch = originalFetch;
        throw new TypeError('Synthetic lost acknowledgement');
      }
      return response;
    };
  })()`);
  await press('#intake-form > button');
  await until(async () => (await text('#alert')).includes('Could not confirm'), 'lost acknowledgement');
  await press('#recover-submission');
  await until(async () => (await text('#case-heading')) === 'Request received', 'recovered receipt');
  const reference = (await text('#case-details dd')).trim();
  assert.match(reference, /^[0-9a-f-]{36}$/);
  const board = await request(department, '/department/tasks', 'synthetic-it');
  assert.equal(board.status, 200);
  assert.equal(board.value.tasks.filter(task => task.case_id === reference).length, 1);
  assert.equal((await request(intake, '/intake/cases/' + reference, 'synthetic-b')).status, 404);
  console.log(browser.product, '390 x 844 requester submission, recovered receipt and scoped IT task passed.');

  const first = 'synthetic-engineer:farah', incoming = 'synthetic-engineer:jason';
  const firstWork = await request(department, '/department/my-work', first);
  assert.equal(firstWork.status, 200);
  assert.deepEqual(firstWork.value.assignments.map(item => item.scope).sort(), ['case', 'task']);
  for (const item of [...firstWork.value.assignments, ...JSON.parse(confidential)]) {
    const route = '/department/assignments/' + item.id;
    const timeline = '/intake/cases/' + item.case_id + '/conversation';
    const note = 'Synthetic engineer progress for ' + item.scope;
    const answer = 'Synthetic student reply for ' + item.scope;
    if (!item.confidential) {
      assert.equal((await request(department, route + '/reply', first, {text: note})).status, 201);
    }
    const response = await request(intake, timeline, 'synthetic-a', {kind: 'reply', text: answer});
    assert.equal(response.status, 201);
    const before = (await request(intake, timeline, 'synthetic-a')).value;

    const viewport = item.scope === 'case' ? {width: 1366, height: 900} : {width: 390, height: 844};
    await send('Emulation.setDeviceMetricsOverride', {...viewport, deviceScaleFactor: 1, mobile: item.scope === 'task'});
    console.log(browser.product, viewport.width + ' x ' + viewport.height, item.scope, item.confidential ? 'confidential' : 'ordinary');
    await navigate(department + '/department/engineer', '#login');
    const switchTo = async (identity, message) => {
      await value('#engineer', identity);
      await press('#login button');
      await until(async () => (await text('#status')).includes(message), message);
    };
    const card = '[data-reference="' + item.case_id + '"]';
    await switchTo('synthetic-it-coordinator', 'assignments available for handover');
    assert.ok((await text(card)).includes('Farah Ismail'));
    await value(card + ' select', incoming);
    await value(card + ' textarea', 'Synthetic cover for an absence');
    await press(card + ' button');
    await until(async () => (await text('#status')).includes('Handover recorded'), 'handover');
    assert.ok((await text(card)).includes('Jason Lim'));

    await switchTo(incoming, 'Jason Lim');
    await press(card + ' > button');
    await until(async () => (await text(card)).includes(answer), 'incoming engineer history');
    assert.ok((await text(card)).includes(item.confidential ? item.subject : note));
    const current = (await request(department, '/department/my-work', incoming)).value.assignments
      .find(assignment => assignment.case_id === item.case_id);
    const currentRoute = '/department/assignments/' + current.id;
    const projected = await request(department, currentRoute + '/conversation', incoming);
    assert.equal(projected.status, 200);
    const expectedOwner = item.scope === 'case' ? 'synthetic-it-queue'
      : (item.confidential ? 'synthetic-restricted-osc' : 'synthetic-osc-queue');
    assert.equal(projected.value.owner, expectedOwner);
    assert.ok(projected.value.messages.some(message => message.id === response.value.id));
    assert.equal(await visible(card + ' textarea'), !item.confidential);
    if (item.confidential) assert.ok(projected.value.messages.some(message => message.id === item.note));
    if (item.scope === 'task') {
      const work = card + ' form[aria-label="Update IT task"]';
      await value(work + ' select', 'wait');
      await evaluate('document.querySelector(' + JSON.stringify(work + ' select')
        + ').dispatchEvent(new Event("change"))');
      await value(work + ' label:nth-of-type(2) input', 'Synthetic task awaiting a check');
      await value(work + ' label:nth-of-type(3) input', 'Check the synthetic result');
      await press(work + ' button');
      await until(async () => (await text(card)).includes('Task action saved.'), 'named workflow action');
      assert.ok((await text(card)).includes('Synthetic task awaiting a check'));
    }

    await switchTo(first, 'Farah Ismail');
    await press(card + ' > button');
    await until(async () => (await text(card)).includes(answer), 'watcher history');
    assert.ok((await text(card)).includes('Watching'));
    assert.ok(!(await text(card)).includes('Reply to student'));
    const help = 'Synthetic private watcher help for ' + item.scope;
    await value(card + ' textarea', help);
    await press(card + ' form button');
    await until(async () => (await text(card)).includes('Internal assistance saved.'), 'watcher assistance');
    assert.ok((await text(card)).includes(help));
    assert.deepEqual((await request(intake, timeline, 'synthetic-a')).value, before);
    assert.equal((await request(department, route + '/reply', first, {text: 'Old assignment reply'})).status, 404);
    assert.equal((await request(department, currentRoute + '/conversation', 'synthetic-b')).status, 404);

    const previous = await evaluate('performance.timeOrigin');
    await send('Page.reload');
    await afterNavigation(previous, '#login button');
    await switchTo(incoming, 'Jason Lim');
    await press(card + ' > button');
    await until(async () => (await text(card)).includes(help), 'history after reload');
    if (!item.confidential) {
      await value(card + ' textarea', 'Synthetic continued response');
      await press(card + ' form:has(textarea) button');
      await until(async () => (await text('#status')).includes('Reply sent to the student'), 'incoming reply');
    }
    const after = await request(intake, timeline, 'synthetic-a');
    assert.equal(after.value.some(message => message.text === 'Synthetic continued response' && message.author === 'Jason Lim'), !item.confidential);
    assert.ok(after.value.every(message => message.text !== help));
    console.log('Coordinator handover, incoming history after reload, watcher assistance and requester privacy passed.');
  }
} finally {
  socket?.close();
  const exited = once(chrome, 'exit').catch(() => {});
  chrome.kill();
  await Promise.race([exited, delay(3000)]);
}

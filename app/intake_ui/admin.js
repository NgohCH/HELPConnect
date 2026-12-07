'use strict';
const el = id => document.getElementById(id);
let version = 0;
let key = null;
let lastBody = '';
const adminHeaders = {Authorization:'Bearer synthetic-service-admin'};

async function request(path, body, commandKey) {
  const options = {headers:{...adminHeaders},cache:'no-store'};
  if (body) {
    const encoded = JSON.stringify(body);
    if (!commandKey) {
      if (lastBody !== path + encoded || !key) key = crypto.randomUUID();
      lastBody = path + encoded;
    }
    options.method = 'POST'; options.body = encoded;
    options.headers['Content-Type'] = 'application/json'; options.headers['Idempotency-Key'] = commandKey || key;
  }
  const response = await fetch(path,options);
  if (!response.ok) throw Error(response.status === 409 ? 'Policy changed. Open the latest version before publishing.' : 'Could not complete this action. Check the fields and retry.');
  const result = await response.json();
  if (body && !commandKey) key = null;
  return result;
}
function action(button, handler) {
  button.addEventListener('click', async () => {
    button.disabled = true;
    try { await handler(); } catch (error) { el('admin-status').textContent = error.message; }
    finally { button.disabled = false; }
  });
}
function field(row,title,value,type='text') {
  const label = document.createElement('label'); label.textContent = title;
  const input = document.createElement('input'); input.type = type; input.value = value;
  label.append(input); row.append(label); return input;
}
function row(parent) {
  const r=document.createElement('div'); r.className='policy-row';
  const remove=document.createElement('button'); remove.type='button'; remove.className='secondary'; remove.textContent='Remove';
  remove.addEventListener('click',()=>{clearPreview();r.remove();}); r.append(remove); el(parent).append(r); return r;
}
function task(name='', spec={}) {
  const r=row('tasks'); field(r,'Department',name); field(r,'OLA (seconds)',spec.ola_seconds ?? 3600,'number');
  field(r,'Prerequisite departments, separated by commas',(spec.prerequisites ?? []).join(', '));
  r.dataset.connector=spec.connector ?? '';
}
function article(spec={}) {
  const r=row('articles'); field(r,'Title',spec.title ?? ''); field(r,'Article text',spec.text ?? '');
  const label=document.createElement('label'); label.textContent='Audience';
  const select=document.createElement('select');
  for(const [value,text] of [['requester','Students'],['agent','OSC staff'],['restricted-agent','Restricted OSC staff']]) select.add(new Option(text,value));
  select.value=spec.audience ?? 'requester'; label.append(select); r.append(label);
}
let previewGeneration = 0;
function clearPreview() {
  previewGeneration++;
  el('preview-result').replaceChildren();
}
function previewLine(label, text) {
  const line = document.createElement('p');
  const heading = document.createElement('strong');
  heading.textContent = label + ' ';
  line.append(heading, text);
  return line;
}
async function previewPolicy(id, policy, source) {
  clearPreview();
  const generation = previewGeneration;
  const scenario = {kind: el('preview-scenario').value};
  if (scenario.kind === 'refusal') scenario.department = el('refusal-department').value.trim();
  const response = await fetch('/admin/policy-preview/' + encodeURIComponent(id), {
    method: 'POST', cache: 'no-store', headers: {...adminHeaders, 'Content-Type': 'application/json'},
    body: JSON.stringify({policy, scenario})
  });
  if (!response.ok) throw Error('Preview unavailable. Check the policy and scenario.');
  const result = await response.json();
  if (generation !== previewGeneration) return;
  const list = document.createElement('ul');
  for (const [department, task] of Object.entries(result.final)) {
    const item = document.createElement('li');
    const block = task.block ? ' ? ' + task.block.replaceAll('_', ' ') : '';
    item.textContent = department + ' ? ' + result.initial[department] + ' ? ' + task.status +
      ' ? OLA ' + task.ola_seconds + ' seconds' + block +
      ' · Prerequisites: ' + (task.prerequisites.length ? task.prerequisites.join(', ') : 'none');
    list.append(item);
  }
  el('preview-result').replaceChildren(previewLine('Simulation', source), previewLine('Accountable owner', result.owner), list,
    previewLine('Work sequence', result.rounds.map(group => group.join(' + ')).join(' ? ') || 'No actionable tasks'),
    previewLine('OSC reviews', result.reviews.map(reason => reason.replaceAll('_',' ')).join(', ') || 'None'));
}
async function openService(id) {
  clearPreview();
  const history=await request('/admin/services/'+encodeURIComponent(id));
  const active=history[0]; if(!active) return;
  const p=active.policy;
  el('slug').value=id; el('slug').readOnly=true; version=active.version; el('label').value=p.label; el('route').value=p.route;
  el('response').value=p.response_seconds/60; el('resolution').value=p.resolution_seconds/60; el('remedy').value=p.remedy_department;
  el('tasks').replaceChildren(); for(const [name,spec] of Object.entries(p.tasks)) task(name,spec);
  el('articles').replaceChildren(); p.knowledge.forEach(article);
  el('versions').replaceChildren();
  for(const v of history) {
    const li=document.createElement('li'); li.textContent='Version '+v.version+' · '+new Date(v.published_at).toLocaleString('en-GB')+' ';
    if (!el('preview-tools').hidden && v.version !== version) {
      const preview = document.createElement('button');
      preview.type = 'button'; preview.className = 'secondary'; preview.textContent = 'Preview version ' + v.version;
      action(preview, () => previewPolicy(id, v.policy, 'Version ' + v.version));
      li.append(preview);
    }
    if(v.version!==version) { const b=document.createElement('button'); b.type='button'; b.textContent='Restore version '+v.version;
      action(b,async()=>{await request('/admin/services/'+id,{expected_version:version,restore_version:v.version}); await refresh(); await openService(id);}); li.append(b); }
    el('versions').append(li);
  }
}
async function refresh() {
  const rules=await request('/admin/notifications');
  el('rules').replaceChildren();
  for(const [kind,enabled] of Object.entries(rules)) {
    const b=document.createElement('button'); b.type='button'; b.className='secondary';
    b.textContent=kind.replaceAll('_',' '); b.setAttribute('aria-pressed',String(enabled));
    action(b,async()=>{ await request('/admin/notifications/'+kind,{enabled:!enabled}); await refresh();
      el('admin-status').textContent='Notification rule updated.'; }); el('rules').append(b);
  }
  const list=await request('/admin/services'); el('services').replaceChildren();
  for(const entry of list) {
    const li=document.createElement('li'),b=document.createElement('button');
    b.type='button'; b.className='secondary'; b.textContent=entry.policy.label+' · v'+entry.version;
    action(b,()=>openService(entry.service)); li.append(b); el('services').append(li);
  }
}
function reset() {
  clearPreview(); el('refusal-choice').hidden = true;
  version=0;el('policy').reset();el('slug').readOnly=false;el('tasks').replaceChildren();task();
  el('articles').replaceChildren();el('versions').replaceChildren();
}
action(el('connect'),async()=>{
  await refresh();
  const previewAvailable = await fetch('/admin/policy-preview', {headers:adminHeaders,cache:'no-store'})
    .then(response => response.ok).catch(() => false);
  el('preview-tools').hidden = !previewAvailable;
  reset();el('admin-work').hidden=false;el('connect').hidden=true;
});
action(el('new'),reset);action(el('add-task'),()=>{clearPreview();task();});action(el('add-article'),()=>{clearPreview();article();});
function draftPolicy() {
    const tasks=Object.create(null);
    for(const r of el('tasks').children) {
      const [name,time,prereqs]=r.querySelectorAll('input');
      if(Object.hasOwn(tasks,name.value)) throw Error('Department identifiers must be unique.');
      tasks[name.value]={ola_seconds:Number(time.value),prerequisites:prereqs.value.split(',').map(v=>v.trim()).filter(Boolean)};
      if(r.dataset.connector) tasks[name.value].connector=r.dataset.connector;
    }
    const knowledge=Array.from(el('articles').children,r=>{const [title,text]=r.querySelectorAll('input');return {title:title.value,text:text.value,audience:r.querySelector('select').value};});
    return {label:el('label').value, route:el('route').value,
      response_seconds:Number(el('response').value)*60, resolution_seconds:Number(el('resolution').value)*60,
      tasks,remedy_department:el('remedy').value,knowledge};
}
el('policy').addEventListener('input', clearPreview);
el('preview-scenario').addEventListener('change', () => {
  clearPreview();
  el('refusal-choice').hidden = el('preview-scenario').value !== 'refusal';
});
action(el('preview-draft'), async () => {
  if (el('policy').reportValidity()) await previewPolicy(el('slug').value, draftPolicy(), 'Current draft');
});
el('policy').addEventListener('submit',async event=>{
  event.preventDefault(); const b=event.submitter;b.disabled=true;
  try {
    const id=el('slug').value;
    await request('/admin/services/'+encodeURIComponent(id),{expected_version:version,policy:draftPolicy()});
    await refresh();await openService(id);el('admin-status').textContent='Published version '+version+'.';
  }catch(error){ el('admin-status').textContent=error.message; }finally{b.disabled=false;}
});
el('connect').disabled=false;

const receiptPath = '/admin/receipt-template';
let receiptVersion;
let pendingReceipt;

action(el('receipt-load'), async () => {
  el('receipt-save').disabled = true;
  try {
    const saved = await request(receiptPath);
    receiptVersion = saved.version;
    pendingReceipt = null;
    el('receipt-body').value = saved.body;
    el('receipt-editor').hidden = false;
    el('receipt-status').textContent = 'Current version ' + receiptVersion + '.';
    el('receipt-body').focus();
  } finally {
    el('receipt-save').disabled = false;
  }
});

el('receipt-editor').addEventListener('submit', async event => {
  event.preventDefault();
  const body = el('receipt-body').value;
  if (!pendingReceipt || pendingReceipt.body !== body) {
    pendingReceipt = {body, key: crypto.randomUUID()};
  }
  el('receipt-save').disabled = true;
  el('receipt-load').disabled = true;
  el('receipt-body').readOnly = true;
  try {
    const saved = await request(receiptPath, {body, expected_version: receiptVersion}, pendingReceipt.key);
    receiptVersion = saved.version;
    pendingReceipt = null;
    el('receipt-status').textContent = 'Saved receipt template version ' + receiptVersion + '.';
  } catch (error) {
    el('receipt-status').textContent = error.message;
  } finally {
    el('receipt-save').disabled = false;
    el('receipt-load').disabled = false;
    el('receipt-body').readOnly = false;
  }
});

el('notice').addEventListener('submit',async event=>{
  event.preventDefault(); const b=event.submitter;b.disabled=true;
  try {
    await request('/admin/notices',{title:el('notice-title').value,message:el('notice-message').value,
      requester:el('notice-target').value || null,category:el('notice-topic').value,
      starts_at:new Date(el('notice-start').value).toISOString(),ends_at:new Date(el('notice-end').value).toISOString()});
    el('notice').reset();el('admin-status').textContent='Notice published.';
  }catch(error){el('admin-status').textContent=error.message;}finally{b.disabled=false;}
});

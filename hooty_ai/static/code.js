// The Code page: start pipeline jobs, list them, and follow a job's log live.
const API = '/code/api';
const FALLBACK_MODEL = 'deepseek-coder:6.7b';

const form = document.getElementById('job-form');
const accountSelect = document.getElementById('account-select');
const projectSelect = document.getElementById('project-select');
const modelSelect = document.getElementById('model-select');
const seniorSelect = document.getElementById('senior-select');
const noClaude = document.getElementById('no-claude');
const consoleEl = document.getElementById('console');

let accounts = [];
let currentJobId = null;
let currentStream = null;  // AbortController of the open log stream

// ── Helpers ──

function escHtml(s) {
  const d = document.createElement('div');
  d.textContent = s == null ? '' : String(s);
  return d.innerHTML.replace(/"/g, '&quot;');
}

function toast(msg, type) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast ' + type + ' show';
  setTimeout(() => el.classList.remove('show'), 3000);
}

async function getJson(url, options) {
  const r = await fetch(url, options);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || r.statusText);
  return data;
}

function postJson(url, body) {
  return fetch(url, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body || {}),
  });
}

function timeAgo(iso) {
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (seconds < 60) return 'just now';
  if (seconds < 3600) return Math.floor(seconds / 60) + 'm ago';
  if (seconds < 86400) return Math.floor(seconds / 3600) + 'h ago';
  return Math.floor(seconds / 86400) + 'd ago';
}

// Reads server-sent events from a fetch response and calls onEvent with each JSON event.
async function readEvents(response, onEvent) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  while (true) {
    const {done, value} = await reader.read();
    if (done) return;
    buffer += decoder.decode(value, {stream: true});
    const parts = buffer.split('\n\n');
    buffer = parts.pop();
    for (const part of parts) {
      if (!part.startsWith('data: ')) continue;  // keep-alive comments start with ':'
      onEvent(JSON.parse(part.slice(6)));
    }
  }
}

// ── Log lines ──

const ANSI = /\x1b\[[0-9;]*m/g;

function lineClass(text) {
  if (document.getElementById('verbose').checked) return 'line-normal';
  if (text.includes('ERROR') || text.includes('✗')) return 'line-error';
  if (text.includes('✓') || text.includes('succeeded')) return 'line-accent';
  if (text.includes('WARNING') || text.includes('⚠') || text.includes('timed out')) return 'line-warn';
  if (text.startsWith('─') || text.includes('STEP ')) return 'line-info';
  if (/^\s{2,}/.test(text)) return 'line-dim';
  return 'line-normal';
}

function addLine(text, container = consoleEl) {
  const clean = text.replace(ANSI, '');
  const div = document.createElement('div');
  div.className = lineClass(clean);
  div.textContent = clean;
  const atBottom = container.scrollHeight - container.scrollTop - container.clientHeight < 40;
  container.appendChild(div);
  if (atBottom) container.scrollTop = container.scrollHeight;
}

// ── New job form ──

function setSegment(group, value) {
  document.querySelectorAll(`.segmented[data-group="${group}"] .seg`).forEach(b =>
    b.classList.toggle('active', b.dataset.value === value));
  if (group === 'mode') {
    document.querySelectorAll('.mode-panel').forEach(p => p.classList.toggle('active', p.id === 'mode-' + value));
    form.classList.toggle('plan-mode', value === 'plan');
  } else {
    document.querySelectorAll('.source-panel').forEach(p => p.classList.toggle('active', p.id === 'source-' + value));
  }
  form.dataset[group] = value;
}

document.querySelectorAll('.segmented .seg').forEach(button => {
  button.addEventListener('click', () => setSegment(button.closest('.segmented').dataset.group, button.dataset.value));
});
setSegment('mode', 'task');
setSegment('source', 'prompt');

function fillAccounts(selected) {
  const options = accounts.map(a =>
    `<option value="${escHtml(a.name)}">${escHtml(a.name)} (${escHtml(a.platform)})</option>`).join('');
  document.querySelectorAll('#account-select, .account-choice').forEach(select => {
    select.innerHTML = options;
    if (selected && accounts.some(a => a.name === selected)) select.value = selected;
  });
}

async function loadProjects() {
  const account = accountSelect.value;
  projectSelect.innerHTML = '<option value="">Choose a project</option>';
  if (!account) return;
  try {
    const projects = await getJson(`${API}/projects/${encodeURIComponent(account)}`);
    if (!projects.length) {
      projectSelect.innerHTML = '<option value="">No projects yet: create or clone one</option>';
    }
    for (const name of projects) {
      const option = document.createElement('option');
      option.value = option.textContent = name;
      projectSelect.appendChild(option);
    }
  } catch (e) {
    toast('Could not load projects: ' + e.message, 'err');
  }
}

function updateLocalOnly() {
  const note = document.getElementById('senior-note');
  const none = seniorSelect.querySelector('option[value=""]');
  note.textContent = noClaude.checked ? '(required for local-only mode)' : '(fallback if Claude is unavailable)';
  note.classList.toggle('warn', noClaude.checked);
  if (none) none.disabled = noClaude.checked;
  if (noClaude.checked && !seniorSelect.value && seniorSelect.options.length > 1) seniorSelect.selectedIndex = 1;
}

async function initForm() {
  const [config, models, accountList] = await Promise.all([
    getJson(`${API}/run-config`).catch(() => ({})),
    getJson('/api/models').catch(() => ({})),
    getJson(`${API}/accounts`).catch(() => []),
  ]);
  const names = Object.keys(models).sort();
  const modelNames = names.length ? names : [FALLBACK_MODEL];
  modelSelect.innerHTML = modelNames.map(n => `<option value="${escHtml(n)}">${escHtml(n)}</option>`).join('');
  if (modelNames.includes(config.model)) modelSelect.value = config.model;
  seniorSelect.innerHTML = '<option value="">None: Claude only</option>' +
    names.map(n => `<option value="${escHtml(n)}">${escHtml(n)}</option>`).join('');
  if (names.includes(config.senior_model)) seniorSelect.value = config.senior_model;
  if (config.agents) form.agents.value = config.agents;
  if (config.agent_timeout) form.agent_timeout.value = config.agent_timeout;
  form.no_pr.checked = !!config.no_pr;
  noClaude.checked = !!config.no_claude;
  updateLocalOnly();

  accounts = accountList;
  fillAccounts(config.account);
  await loadProjects();
}

accountSelect.addEventListener('change', loadProjects);
noClaude.addEventListener('change', updateLocalOnly);

form.addEventListener('submit', async e => {
  e.preventDefault();
  if (noClaude.checked && !seniorSelect.value) {
    toast('Local-only mode needs a senior model', 'err');
    return;
  }
  const button = document.getElementById('run-btn');
  const body = {
    mode: form.dataset.mode,
    source_type: form.dataset.source,
    prompt: form.prompt.value,
    task_file: form.task_file.value,
    issue_number: form.issue_number.value,
    plan_output: form.plan_output.value,
    plan_prompt: form.plan_prompt.value,
    account: accountSelect.value,
    project: projectSelect.value,
    model: modelSelect.value,
    senior_model: seniorSelect.value,
    agents: form.agents.value,
    agent_timeout: form.agent_timeout.value,
    dry_run: form.dry_run.checked,
    no_pr: form.no_pr.checked,
    no_claude: noClaude.checked,
  };
  button.disabled = true;
  button.textContent = 'Starting…';
  try {
    const job = await getJson(`${API}/jobs`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    });
    openJob(job.id);
  } catch (err) {
    toast(err.message, 'err');
  } finally {
    button.disabled = false;
    button.textContent = 'Start job';
  }
});

// ── Job list ──

async function loadJobs() {
  const list = document.getElementById('job-list');
  let jobs;
  try {
    jobs = await getJson(`${API}/jobs`);
  } catch {
    return;
  }
  if (!jobs.length) {
    list.innerHTML = '<div class="empty">No jobs yet. Start one with the form.</div>';
    return;
  }
  list.innerHTML = jobs.map(job => `
    <div class="job-card" data-job="${escHtml(job.id)}">
      <span class="status-dot ${escHtml(job.status)}"></span>
      <div class="job-info">
        <div class="job-project">${escHtml(job.account)}/${escHtml(job.project || '?')}</div>
        <div class="job-source">${escHtml(job.source_summary || '')}</div>
      </div>
      <div class="job-meta">
        <span class="job-badge ${escHtml(job.status)}">${escHtml(job.status)}</span>
        <span class="job-time">${timeAgo(job.started)}</span>
      </div>
    </div>`).join('');
}

document.getElementById('job-list').addEventListener('click', e => {
  const card = e.target.closest('[data-job]');
  if (card) openJob(card.dataset.job);
});

// ── Job detail ──

function showList() {
  closeStream();
  currentJobId = null;
  history.replaceState(null, '', location.pathname);
  document.getElementById('detail-view').classList.remove('visible');
  document.getElementById('list-view').hidden = false;
  loadJobs();
}

function closeStream() {
  if (currentStream) currentStream.abort();
  currentStream = null;
}

function showStatus(job) {
  const badge = document.getElementById('detail-status');
  badge.textContent = job.status;
  badge.className = 'job-badge ' + job.status;
  const running = job.status === 'running';
  document.getElementById('detail-stop').hidden = !running;
  document.getElementById('detail-retry').hidden = running;
  document.getElementById('detail-remove').hidden = running;
}

function printExit(code) {
  addLine('─'.repeat(60));
  addLine(`Process exited with code ${code}`);
}

async function openJob(jobId) {
  closeStream();
  currentJobId = jobId;
  history.replaceState(null, '', '#' + jobId);
  document.getElementById('list-view').hidden = true;
  document.getElementById('detail-view').classList.add('visible');
  consoleEl.innerHTML = '';

  let job;
  try {
    job = await getJson(`${API}/jobs/${encodeURIComponent(jobId)}`);
  } catch (e) {
    addLine('ERROR: ' + e.message);
    return;
  }
  document.getElementById('detail-title').textContent =
    `${job.account}/${job.project} · ${job.source_summary || ''}`;
  showStatus(job);

  if (job.status !== 'running') {
    const text = await fetch(`${API}/jobs/${encodeURIComponent(jobId)}/log`).then(r => r.text());
    text.split('\n').forEach(line => addLine(line));
    if (job.exit_code != null) printExit(job.exit_code);
    return;
  }

  // Live: the stream replays the whole log, then follows it until the job ends.
  const controller = new AbortController();
  currentStream = controller;
  try {
    const response = await fetch(`${API}/jobs/${encodeURIComponent(jobId)}/stream`, {signal: controller.signal});
    await readEvents(response, event => {
      if (event.line !== undefined) addLine(event.line);
      if (event.done) printExit(event.exit_code);
    });
  } catch (e) {
    if (e.name === 'AbortError') return;
    addLine('Lost the connection to the log. Reopen the job to continue following it.');
  }
  if (currentJobId === jobId) {
    currentStream = null;
    getJson(`${API}/jobs/${encodeURIComponent(jobId)}`).then(showStatus).catch(() => {});
  }
}

document.getElementById('back-btn').addEventListener('click', showList);

document.getElementById('detail-stop').addEventListener('click', async () => {
  const r = await postJson(`${API}/jobs/${encodeURIComponent(currentJobId)}/stop`);
  if (!r.ok) toast((await r.json()).error || 'Stop failed', 'err');
});

document.getElementById('detail-retry').addEventListener('click', async () => {
  try {
    const job = await getJson(`${API}/jobs/${encodeURIComponent(currentJobId)}/retry`, {method: 'POST'});
    openJob(job.id);
  } catch (e) {
    toast(e.message, 'err');
  }
});

document.getElementById('detail-remove').addEventListener('click', async () => {
  if (!confirm('Remove this job and its log?')) return;
  const r = await fetch(`${API}/jobs/${encodeURIComponent(currentJobId)}`, {method: 'DELETE'});
  if (r.ok) showList();
  else toast((await r.json()).error || 'Remove failed', 'err');
});

document.getElementById('detail-copy').addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(consoleEl.innerText);
    toast('Log copied', 'ok');
  } catch {
    toast('Copying needs HTTPS or localhost', 'err');
  }
});

// ── New / clone project dialogs ──

function openModal(id) { document.getElementById(id).classList.add('open'); }
function closeModal(id) { document.getElementById(id).classList.remove('open'); }

document.querySelectorAll('[data-close]').forEach(b => b.addEventListener('click', () => closeModal(b.dataset.close)));
document.querySelectorAll('.modal-overlay').forEach(overlay =>
  overlay.addEventListener('click', e => { if (e.target === overlay) overlay.classList.remove('open'); }));
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') document.querySelectorAll('.modal-overlay.open').forEach(o => o.classList.remove('open'));
});

// Runs a streaming create/clone request, showing its output. Resolves to true on success.
async function runSteps(url, body, outputEl, button) {
  outputEl.hidden = false;
  outputEl.innerHTML = '';
  button.disabled = true;
  let ok = false;
  try {
    const response = await postJson(url, body);
    if (!response.ok) {
      addLine('ERROR: ' + ((await response.json()).error || response.statusText), outputEl);
      return false;
    }
    await readEvents(response, event => {
      if (event.line !== undefined) addLine(event.line, outputEl);
      if (event.done) ok = event.ok;
    });
  } catch (e) {
    addLine('ERROR: ' + e.message, outputEl);
  } finally {
    // On success the button becomes "Close"; on failure it re-enables so the user can retry.
    if (ok) {
      button.textContent = 'Close';
      button.dataset.done = 'true';
    }
    button.disabled = false;
  }
  return ok;
}

function resetActionButton(button, label) {
  button.textContent = label;
  delete button.dataset.done;
  button.disabled = false;
}

async function afterProjectAdded(account) {
  if (accountSelect.value !== account) accountSelect.value = account;
  await loadProjects();
}

document.getElementById('open-create').addEventListener('click', () => {
  document.getElementById('create-name').value = '';
  document.getElementById('create-output').hidden = true;
  document.getElementById('create-account').value = accountSelect.value;
  resetActionButton(document.getElementById('create-btn'), 'Create');
  openModal('create-modal');
});

document.getElementById('create-btn').addEventListener('click', async e => {
  if (e.currentTarget.dataset.done) return closeModal('create-modal');
  const account = document.getElementById('create-account').value;
  const ok = await runSteps(`${API}/projects/create`,
    {name: document.getElementById('create-name').value.trim(), account},
    document.getElementById('create-output'), document.getElementById('create-btn'));
  if (ok) afterProjectAdded(account);
});

const cloneAccount = document.getElementById('clone-account');
const cloneRepoWrap = document.getElementById('clone-repo-wrap');

async function loadRepos() {
  cloneRepoWrap.innerHTML = '<div class="repo-note">Loading repos…</div>';
  try {
    const repos = await getJson(`${API}/repos/${encodeURIComponent(cloneAccount.value)}`);
    if (!repos.length) {
      cloneRepoWrap.innerHTML = '<div class="repo-note">No repos found. Check the account\'s login in Manage → Accounts.</div>';
      return;
    }
    cloneRepoWrap.innerHTML = '<select id="clone-repo">' +
      repos.map(r => `<option value="${escHtml(r)}">${escHtml(r)}</option>`).join('') + '</select>';
  } catch (e) {
    cloneRepoWrap.innerHTML = `<div class="repo-note err">${escHtml(e.message)}</div>`;
  }
}

document.getElementById('open-clone').addEventListener('click', () => {
  document.getElementById('clone-output').hidden = true;
  cloneAccount.value = accountSelect.value;
  resetActionButton(document.getElementById('clone-btn'), 'Clone');
  openModal('clone-modal');
  loadRepos();
});
cloneAccount.addEventListener('change', loadRepos);

document.getElementById('clone-btn').addEventListener('click', async e => {
  if (e.currentTarget.dataset.done) return closeModal('clone-modal');
  const repo = document.getElementById('clone-repo');
  if (!repo || !repo.value) return;
  const account = cloneAccount.value;
  const ok = await runSteps(`${API}/projects/clone`, {account, repo: repo.value},
    document.getElementById('clone-output'), document.getElementById('clone-btn'));
  if (ok) afterProjectAdded(account);
});

// ── Sub-tabs (Jobs | Reviews), linkable as /code#reviews ──

const TABS = ['jobs', 'reviews'];
let currentTab = 'jobs';

function showTab(name, updateHash = true) {
  currentTab = name;
  document.querySelectorAll('.code-tab-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.tab === name);
    b.setAttribute('aria-selected', b.dataset.tab === name);
  });
  document.querySelectorAll('.code-tab').forEach(t => { t.hidden = t.id !== 'tab-' + name; });
  if (updateHash) {
    const hash = name === 'jobs' ? (currentJobId ? '#' + currentJobId : '') : '#' + name;
    history.replaceState(null, '', location.pathname + hash);
  }
  document.dispatchEvent(new CustomEvent('code-tab', {detail: name}));
}

// The Chat tab is its own page (the Chat app in project mode); the others switch in place.
document.querySelectorAll('button.code-tab-btn').forEach(b => b.addEventListener('click', () => showTab(b.dataset.tab)));

// Any other hash is a job id (the Jobs tab's own links).
function followHash() {
  const hash = decodeURIComponent(location.hash.slice(1));
  if (hash === 'chat') {
    location.replace(document.querySelector('a.code-tab-btn[data-tab="chat"]').href);
  } else if (TABS.includes(hash)) {
    showTab(hash, false);
  } else {
    showTab('jobs', false);
    if (hash && hash !== currentJobId) openJob(hash);
  }
}

// ── Start ──

const codeReady = initForm();
followHash();
window.addEventListener('hashchange', followHash);
if (!currentJobId) loadJobs();
setInterval(() => { if (!currentJobId && currentTab === 'jobs') loadJobs(); }, 5000);

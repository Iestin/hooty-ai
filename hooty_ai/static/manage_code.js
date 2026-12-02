// Manage → Accounts and Prompts: settings for the Code app. Uses toast() and escHtml() from manage.js.
const CODE_API = '/code/api';

const TOKEN_HELP = {
  github: 'A personal access token with the <code>repo</code> scope.',
  gitlab: 'A personal access token with <code>read_api</code> and <code>write_repository</code>.',
  bitbucket: 'Your username and an App Password with <code>Repositories: Read/Write</code>.',
};

document.addEventListener('DOMContentLoaded', () => {
  loadAccounts();
  loadPrompts();
});

// ── Accounts ──

function statusDot(ok) {
  return `<span class="status-dot ${ok ? 'ok' : 'err'}"></span>`;
}

function renderAccount(a) {
  const name = escHtml(a.name);
  const platform = escHtml(a.platform);
  const claudeStep = a.claude_ok ? '' : `
    <label>Sign in to Claude Code: run this in a terminal on the server, sign in, then type /quit</label>
    <pre class="cmd">CLAUDE_CONFIG_DIR=${escHtml(a.claude_dir)} claude</pre>`;
  const username = a.platform === 'bitbucket'
    ? '<input type="text" class="sc-username" placeholder="Bitbucket username" style="max-width:200px">' : '';
  return `
    <div class="panel account" data-account="${name}">
      <div class="panel-title account-title">
        <span>${name} <span class="badge badge-cap">${platform}</span></span>
        <button class="btn btn-danger btn-sm" data-action="remove" data-account="${name}"
          ${a.project_count ? 'disabled title="Move or delete its projects first"' : ''}>Remove</button>
      </div>
      <div class="account-status">
        <span>${statusDot(a.claude_ok)}Claude ${a.claude_ok ? 'signed in' : 'not signed in'}</span>
        <span>${statusDot(a.sc_ok)}Source control ${a.sc_ok ? 'connected' : 'not connected'}</span>
        <span>${a.project_count} project${a.project_count === 1 ? '' : 's'} in <code>${escHtml(a.projects_dir)}</code></span>
      </div>
      ${claudeStep}
      <label>${a.sc_ok ? 'Replace' : 'Connect'} ${platform} login. ${TOKEN_HELP[a.platform] || ''}</label>
      <div class="pull-row">
        ${username}
        <input type="password" class="sc-token" placeholder="Token" autocomplete="off">
        <button class="btn" data-action="connect" data-account="${name}" data-platform="${platform}">${a.sc_ok ? 'Update' : 'Connect'}</button>
      </div>
    </div>`;
}

async function loadAccounts() {
  const list = document.getElementById('account-list');
  try {
    const r = await fetch(CODE_API + '/accounts/details');
    const accounts = await r.json();
    if (!r.ok) throw new Error(accounts.error);
    list.innerHTML = accounts.map(renderAccount).join('');
  } catch {
    list.innerHTML = '<div class="panel" style="color:var(--danger)">Could not load accounts</div>';
  }
}

async function createAccount() {
  const name = document.getElementById('account-name').value.trim();
  const platform = document.getElementById('account-platform').value;
  if (!name) { toast('Enter an account name', 'err'); return; }
  const r = await fetch(CODE_API + '/accounts/create', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({name, platform}),
  });
  const d = await r.json();
  if (!r.ok) { toast(d.error || 'Could not add the account', 'err'); return; }
  document.getElementById('account-name').value = '';
  toast('Account added', 'ok');
  loadAccounts();
}

async function connectAccount(button) {
  const card = button.closest('.account');
  const token = card.querySelector('.sc-token').value.trim();
  const usernameEl = card.querySelector('.sc-username');
  const username = usernameEl ? usernameEl.value.trim() : '';
  if (!token) { toast('Enter a token', 'err'); return; }
  button.disabled = true;
  button.textContent = 'Checking…';
  try {
    const r = await fetch(`${CODE_API}/accounts/${encodeURIComponent(button.dataset.account)}/auth/sc`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({token, username, platform: button.dataset.platform}),
    });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Could not connect');
    toast('Connected', 'ok');
    loadAccounts();
  } catch (e) {
    toast(e.message, 'err');
    button.disabled = false;
    button.textContent = 'Connect';
  }
}

async function removeAccount(button) {
  const account = button.dataset.account;
  if (!confirm(`Remove the ${account} account? Its Claude and source control logins are deleted.`)) return;
  button.disabled = true;
  try {
    const r = await fetch(`${CODE_API}/accounts/${encodeURIComponent(account)}`, {method: 'DELETE'});
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || 'Could not remove the account');
    toast('Account removed', 'ok');
    loadAccounts();
  } catch (e) {
    toast(e.message, 'err');
    button.disabled = false;
  }
}

document.addEventListener('click', e => {
  const connect = e.target.closest('[data-action="connect"]');
  if (connect) connectAccount(connect);
  const remove = e.target.closest('[data-action="remove"]');
  if (remove) removeAccount(remove);
});

// ── Prompts ──

async function loadPrompts() {
  try {
    const d = await (await fetch(CODE_API + '/context')).json();
    document.getElementById('prompt-agent').value = d.agent_quality_requirements;
    document.getElementById('prompt-review').value = d.review_instructions;
  } catch {
    toast('Could not load prompts', 'err');
  }
}

async function savePrompts() {
  const r = await fetch(CODE_API + '/context', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      agent_quality_requirements: document.getElementById('prompt-agent').value,
      review_instructions: document.getElementById('prompt-review').value,
    }),
  });
  toast(r.ok ? 'Prompts saved' : 'Save failed', r.ok ? 'ok' : 'err');
}

async function resetPrompt(section) {
  if (!confirm('Reset this prompt to the default?')) return;
  const r = await fetch(CODE_API + '/context/reset', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({section}),
  });
  if (!r.ok) { toast('Reset failed', 'err'); return; }
  const d = await r.json();
  const field = section === 'review_instructions' ? 'prompt-review' : 'prompt-agent';
  document.getElementById(field).value = d[section];
  toast('Reset to default', 'ok');
}

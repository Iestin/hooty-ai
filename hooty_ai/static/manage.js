const API = '';

// ── State ──

let allModels = {};
let currentRules = {};
let modelNames = [];

// ── Init ──

document.addEventListener('DOMContentLoaded', () => {
  loadHealth();
  loadModels();
  loadRules();
  loadMemories();
  loadDocuments();
  loadRunning();
  loadOllamaVersion();

  // Refresh running models every 10s
  setInterval(loadRunning, 10000);
});

// ── Tabs ──

function showTab(name) {
  const tab = document.querySelector(`.tab[data-tab="${name}"]`);
  if (!tab) return;
  document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
  document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
  tab.classList.add('active');
  document.getElementById('tab-' + name).classList.add('active');
}

document.querySelectorAll('.tab').forEach(tab => {
  tab.addEventListener('click', () => {
    showTab(tab.dataset.tab);
    history.replaceState(null, '', '#' + tab.dataset.tab);
  });
});

// Links like /manage#accounts open that tab.
if (location.hash) showTab(location.hash.slice(1));

// ── Health ──

async function loadHealth() {
  try {
    const r = await fetch(API + '/api/health');
    const d = await r.json();
    const el = document.getElementById('ollama-status');
    if (d.ollama === 'connected') {
      el.innerHTML = '<span class="status-dot ok"></span>Ollama connected (' + d.models_count + ' models)';
    } else {
      el.innerHTML = '<span class="status-dot err"></span>Ollama unreachable';
    }
  } catch {
    document.getElementById('ollama-status').innerHTML = '<span class="status-dot err"></span>hooty-ai error';
  }
}

// ── Running Models ──

async function loadRunning() {
  try {
    const r = await fetch(API + '/api/models/status');
    const d = await r.json();
    const panel = document.getElementById('running-panel');
    const container = document.getElementById('running-models');
    const models = d.models || [];
    if (models.length === 0) {
      panel.style.display = 'none';
      return;
    }
    panel.style.display = 'block';
    container.innerHTML = models.map(m => {
      const sizeGB = m.size ? (m.size / 1024 / 1024 / 1024).toFixed(1) + ' GB' : '';
      return `<span class="running-badge">${m.name} ${sizeGB ? '(' + sizeGB + ')' : ''}</span>`;
    }).join('');
  } catch {}
}

// ── Models ──

async function loadModels() {
  try {
    const r = await fetch(API + '/api/models');
    allModels = await r.json();
    modelNames = Object.keys(allModels).sort();
    renderModels();
    renderRoutingTable();
  } catch (e) {
    document.getElementById('models-grid').innerHTML =
      '<div class="panel" style="color:var(--danger)">Failed to load models</div>';
  }
}

function renderModels() {
  const grid = document.getElementById('models-grid');
  if (modelNames.length === 0) {
    grid.innerHTML = '<div class="panel" style="color:var(--text-dim)">No models found. Pull a model or start Ollama.</div>';
    return;
  }

  grid.innerHTML = modelNames.map(name => {
    const m = allModels[name];
    const caps = (m.capabilities || []).map(c => `<span class="badge badge-cap">${escHtml(c)}</span>`).join('');
    const uses = (m.use_cases || []).map(u => `<span class="badge badge-use">${escHtml(u)}</span>`).join('');
    const meta = [];
    if (m.context_length) meta.push(Math.round(m.context_length / 1024) + 'K ctx');
    if (m.memory_gb) meta.push(m.memory_gb + ' GB');
    return `
      <div class="model-card">
        <div class="model-name">${escHtml(name)}</div>
        <div class="model-display-name">${escHtml(m.display_name || '')}</div>
        <div class="model-meta">${meta.join(' / ')}</div>
        <div class="badges">${caps} ${uses}</div>
        ${m.notes ? '<div class="model-notes">' + escHtml(m.notes) + '</div>' : ''}
        <div class="model-actions">
          <button class="btn btn-sm" data-action="edit" data-name="${escHtml(name)}">Edit</button>
          <button class="btn btn-sm btn-danger" data-action="delete" data-name="${escHtml(name)}">Delete</button>
        </div>
      </div>
    `;
  }).join('');
}

function escHtml(s) {
  const d = document.createElement('div');
  d.textContent = s;
  return d.innerHTML.replace(/"/g, '&quot;');
}

// Model card buttons (data attributes instead of inline onclick, so names are never run as code)
document.addEventListener('click', e => {
  const btn = e.target.closest('[data-action]');
  if (!btn) return;
  if (btn.dataset.action === 'edit') editModel(btn.dataset.name);
  if (btn.dataset.action === 'delete') deleteModel(btn.dataset.name);
  if (btn.dataset.action === 'forget') deleteMemory(btn.dataset.key);
  if (btn.dataset.action === 'remove-doc') deleteDocument(btn.dataset.id, btn.dataset.name);
});

// ── Edit Model ──

function editModel(name) {
  const m = allModels[name];
  if (!m) return;
  document.getElementById('edit-modal-title').textContent = 'Edit: ' + name;
  document.getElementById('edit-model-name').value = name;
  document.getElementById('edit-display-name').value = m.display_name || '';
  document.getElementById('edit-capabilities').textContent =
    (m.capabilities || []).join(', ') + (m.context_length ? ` · ${m.context_length.toLocaleString()} token context` : '');
  document.getElementById('edit-use-cases').value = (m.use_cases || []).join(', ');
  document.getElementById('edit-temperature').value = (m.parameters || {}).temperature || '';
  document.getElementById('edit-notes').value = m.notes || '';
  document.getElementById('edit-modal').classList.add('active');
}

function closeModal() {
  document.getElementById('edit-modal').classList.remove('active');
}

async function saveModelEdit() {
  const name = document.getElementById('edit-model-name').value;
  const uses = document.getElementById('edit-use-cases').value
    .split(',').map(s => s.trim()).filter(Boolean);
  const temp = document.getElementById('edit-temperature').value.trim();
  const params = {...(allModels[name].parameters || {})};  // keep other saved options
  if (temp) params.temperature = parseFloat(temp); else delete params.temperature;

  const body = {
    display_name: document.getElementById('edit-display-name').value,
    use_cases: uses,
    parameters: params,
    notes: document.getElementById('edit-notes').value,
  };

  try {
    const r = await fetch(API + '/api/models/' + encodeURIComponent(name), {
      method: 'PATCH',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    });
    if (r.ok) {
      toast('Model updated', 'ok');
      closeModal();
      loadModels();
    } else {
      const d = await r.json();
      toast(d.error || 'Update failed', 'err');
    }
  } catch {
    toast('Network error', 'err');
  }
}

// ── Delete Model ──

async function deleteModel(name) {
  if (!confirm('Delete model "' + name + '" from Ollama? This cannot be undone.')) return;
  try {
    const r = await fetch(API + '/api/models/' + encodeURIComponent(name), { method: 'DELETE' });
    if (r.ok) {
      toast('Model deleted', 'ok');
      loadModels();
      loadHealth();
    } else {
      const d = await r.json();
      toast(d.error || 'Delete failed', 'err');
    }
  } catch {
    toast('Network error', 'err');
  }
}

// ── Pull Model ──

async function pullModel() {
  const name = document.getElementById('pull-name').value.trim();
  if (!name) return;

  const status = document.getElementById('pull-status');
  status.textContent = 'Pulling ' + name + '...\n';
  let failed = false;

  try {
    const r = await fetch(API + '/api/models/pull', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({name}),
    });

    const reader = r.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream: true});
      const lines = buffer.split('\n');
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        try {
          const d = JSON.parse(line);
          if (d.status) {
            let msg = d.status;
            if (d.completed && d.total) {
              const pct = Math.round(d.completed / d.total * 100);
              msg += ' ' + pct + '%';
            }
            status.textContent = msg + '\n';
            status.scrollTop = status.scrollHeight;
          }
          if (d.error) {
            failed = true;
            status.textContent += 'ERROR: ' + d.error + '\n';
            if (/newer version of Ollama/i.test(d.error)) {
              status.textContent += '\nClick "Update Ollama" above, then pull again.\n';
            }
          }
        } catch {}
      }
    }

    if (failed) {
      toast('Pull failed', 'err');
      return;
    }
    status.textContent += 'Done. Syncing...\n';
    await syncModels();
    toast('Model pulled', 'ok');
    document.getElementById('pull-name').value = '';
  } catch (e) {
    status.textContent += 'Error: ' + e.message + '\n';
    toast('Pull failed', 'err');
  }
}

// ── Ollama Update ──

async function loadOllamaVersion() {
  const label = document.getElementById('ollama-version');
  const btn = document.getElementById('ollama-update-btn');
  try {
    const r = await fetch(API + '/api/ollama/update');
    const d = await r.json();
    let text = d.version ? 'Ollama ' + d.version : 'Ollama version unknown';
    if (d.latest && d.latest !== d.version) text += ' (latest: ' + d.latest + ')';
    else if (d.latest) text += ' (up to date)';
    if (d.reason) text += '. ' + d.reason;
    label.textContent = text;
    btn.style.display = d.can_update ? '' : 'none';
  } catch {
    label.textContent = 'Could not check the Ollama version';
  }
}

async function updateOllama() {
  if (!confirm('Update Ollama now? Chats in progress will stop while it restarts.')) return;
  const btn = document.getElementById('ollama-update-btn');
  const status = document.getElementById('ollama-update-status');
  btn.disabled = true;
  status.textContent = '';
  let ok = false;
  try {
    const r = await fetch(API + '/api/ollama/update', { method: 'POST' });
    if (!r.ok) {
      const d = await r.json();
      throw new Error(d.error || 'Update failed');
    }
    const reader = r.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, {stream: true});
      const lines = buffer.split('\n');
      buffer = lines.pop();
      for (const line of lines) {
        if (!line.trim()) continue;
        const d = JSON.parse(line);
        if (d.status) status.textContent += d.status + '\n';
        if (d.error) status.textContent += 'ERROR: ' + d.error + '\n';
        if (d.done) ok = true;
        status.scrollTop = status.scrollHeight;
      }
    }
  } catch (e) {
    status.textContent += 'ERROR: ' + e.message + '\n';
  }
  btn.disabled = false;
  toast(ok ? 'Ollama updated' : 'Ollama update failed', ok ? 'ok' : 'err');
  loadOllamaVersion();
  loadHealth();
}

async function syncModels() {
  try {
    await fetch(API + '/api/models/sync', { method: 'POST' });
    await loadModels();
    await loadHealth();
    toast('Models synced', 'ok');
  } catch {
    toast('Sync failed', 'err');
  }
}

// ── Rules ──

async function loadRules() {
  try {
    const r = await fetch(API + '/api/rules');
    currentRules = await r.json();
    document.getElementById('rules-instructions').value = currentRules.system_instructions || '';
    document.getElementById('rules-user-name').value = (currentRules.user || {}).name || '';
    document.getElementById('rules-timezone').value = (currentRules.user || {}).timezone || '';
    renderRoutingTable();  // models may have loaded first, before the routing was known
  } catch {}
}

async function saveRules() {
  currentRules.system_instructions = document.getElementById('rules-instructions').value;
  if (!currentRules.user) currentRules.user = {};
  currentRules.user.name = document.getElementById('rules-user-name').value;
  currentRules.user.timezone = document.getElementById('rules-timezone').value;

  try {
    const r = await fetch(API + '/api/rules', {
      method: 'PUT',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(currentRules),
    });
    if (r.ok) toast('Rules saved', 'ok');
    else toast('Save failed', 'err');
  } catch {
    toast('Network error', 'err');
  }
}

// ── Routing Table ──

function renderRoutingTable() {
  const body = document.getElementById('routing-body');
  const routing = (currentRules || {}).routing || {};
  const taskTypes = ['default', 'coding', 'vision', 'reasoning'];
  const options = modelNames.map(n => `<option value="${n}">${n}</option>`).join('');

  body.innerHTML = taskTypes.map(t => {
    const current = routing[t] || '';
    return `
      <tr>
        <td>${t}</td>
        <td>
          <select id="route-${t}">
            <option value="">-- none --</option>
            ${options}
          </select>
        </td>
      </tr>
    `;
  }).join('');

  // Set current values
  taskTypes.forEach(t => {
    const sel = document.getElementById('route-' + t);
    if (sel && routing[t]) sel.value = routing[t];
  });
}

async function saveRouting() {
  if (!currentRules.routing) currentRules.routing = {};
  ['default', 'coding', 'vision', 'reasoning'].forEach(t => {
    const sel = document.getElementById('route-' + t);
    if (sel) currentRules.routing[t] = sel.value;
  });

  try {
    const r = await fetch(API + '/api/rules', {
      method: 'PUT',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(currentRules),
    });
    if (r.ok) toast('Routing saved', 'ok');
    else toast('Save failed', 'err');
  } catch {
    toast('Network error', 'err');
  }
}

// ── Toast ──

function toast(msg, type) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast ' + type + ' show';
  setTimeout(() => el.classList.remove('show'), 3000);
}

// Close modal on backdrop click
document.getElementById('edit-modal').addEventListener('click', e => {
  if (e.target === e.currentTarget) closeModal();
});

// Close modal on Escape
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closeModal();
});

// ── Memory ──

function renderList(elId, items, emptyText, render) {
  const el = document.getElementById(elId);
  el.innerHTML = items.length ? items.map(render).join('') : `<div class="empty">${emptyText}</div>`;
}

async function loadMemories() {
  try {
    const memories = await (await fetch(API + '/api/memory')).json();
    renderList('memory-list', memories, 'Nothing saved yet.', m => `
      <div class="item">
        <div class="item-main">
          <div class="item-title">${escHtml(m.value)}</div>
          <div class="item-meta">${escHtml(m.key)} · ${new Date(m.updated_at).toLocaleDateString()}</div>
        </div>
        <button class="btn btn-sm btn-danger" data-action="forget" data-key="${escHtml(m.key)}">Forget</button>
      </div>`);
  } catch {
    toast('Could not load memories', 'err');
  }
}

async function addMemory() {
  const key = document.getElementById('memory-key').value.trim();
  const value = document.getElementById('memory-value').value.trim();
  if (!key || !value) { toast('Enter a label and a fact', 'err'); return; }
  const r = await fetch(API + '/api/memory', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({key, value}),
  });
  const d = await r.json();
  if (!r.ok) { toast(d.error || 'Save failed', 'err'); return; }
  document.getElementById('memory-key').value = '';
  document.getElementById('memory-value').value = '';
  toast('Saved', 'ok');
  loadMemories();
}

async function deleteMemory(key) {
  if (!confirm('Forget "' + key + '"?')) return;
  const r = await fetch(API + '/api/memory/' + encodeURIComponent(key), { method: 'DELETE' });
  toast(r.ok ? 'Forgotten' : 'Delete failed', r.ok ? 'ok' : 'err');
  loadMemories();
}

// ── Knowledge base ──

async function loadDocuments() {
  try {
    const docs = await (await fetch(API + '/api/knowledge')).json();
    renderList('knowledge-list', docs, 'No documents yet.', d => `
      <div class="item">
        <div class="item-main">
          <div class="item-title">${escHtml(d.filename)}</div>
          <div class="item-meta">${(d.size / 1024).toFixed(1)} KB · ${d.chunk_count} parts · ${new Date(d.added_at).toLocaleDateString()}</div>
        </div>
        <button class="btn btn-sm btn-danger" data-action="remove-doc" data-id="${d.id}" data-name="${escHtml(d.filename)}">Remove</button>
      </div>`);
  } catch {
    toast('Could not load documents', 'err');
  }
}

async function uploadDocuments() {
  const input = document.getElementById('knowledge-file');
  if (!input.files.length) { toast('Choose a file first', 'err'); return; }
  for (const file of input.files) {
    const form = new FormData();
    form.append('file', file);
    const r = await fetch(API + '/api/knowledge', { method: 'POST', body: form });
    const d = await r.json().catch(() => ({}));
    toast(r.ok ? `Indexed ${file.name}` : (d.error || `Upload failed: ${file.name}`), r.ok ? 'ok' : 'err');
  }
  input.value = '';
  loadDocuments();
}

async function deleteDocument(id, name) {
  if (!confirm('Remove "' + name + '" from the knowledge base?')) return;
  const r = await fetch(API + '/api/knowledge/' + id, { method: 'DELETE' });
  toast(r.ok ? 'Removed' : 'Remove failed', r.ok ? 'ok' : 'err');
  loadDocuments();
}

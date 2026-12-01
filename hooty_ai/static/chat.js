// ── State ────────────────────────────────────────────────────────────────────
let currentChatId = null;
let currentModel  = '';
let abortController = null;
let toolsEnabled = true;
let chats = [];
let attachments = [];
let searchDebounce = null;

const CHAT_API = '/chat/api';

// Code → Chat shows this page in project mode: chats belong to a project, and the model
// also gets project tools. The ordinary Chat page never shows project chats.
const CODE_MODE = document.body.classList.contains('code-chat');
let allowCommands = false;

// Tool name -> display label
const TOOL_LABELS = {
  web_search: 'Searching the web',
  calculate: 'Calculating',
  get_current_datetime: 'Checking date/time',
  python_execute: 'Running Python code',
  search_knowledge: 'Searching your documents',
  read_webpage: 'Reading webpage',
  read_file: 'Reading file',
  list_files: 'Listing files',
  memory_store: 'Saving to memory',
  memory_search: 'Checking memory',
  memory_delete: 'Forgetting',
  list_directory: 'Listing project files',
  search_code: 'Searching the code',
  write_file: 'Writing file',
  edit_file: 'Editing file',
  git_status: 'Checking git status',
  git_diff: 'Reading the diff',
  git_commit: 'Committing',
  run_command: 'Running a command',
};

// ── DOM refs ─────────────────────────────────────────────────────────────────
const modelSelect      = document.getElementById('model-select');
const chatListEl       = document.getElementById('chat-list');
const messagesEl       = document.getElementById('messages');
const emptyState       = document.getElementById('empty-state');
const inputArea        = document.getElementById('input-area');
const msgInput         = document.getElementById('msg-input');
const sendBtn          = document.getElementById('send-btn');
const stopBtn          = document.getElementById('stop-btn');
const topbarTitle      = document.getElementById('topbar-title');
const sidebar          = document.getElementById('sidebar');
const overlay          = document.getElementById('sidebar-overlay');
const attachBtn        = document.getElementById('attach-btn');
const attachInput      = document.getElementById('attach-input');
const attachPreviews   = document.getElementById('attach-previews');
const toolsToggle      = document.getElementById('tools-toggle');
const toolsSwitch      = document.getElementById('tools-switch');
const chatSearchInput  = document.getElementById('chat-search');
const lightbox         = document.getElementById('lightbox');
const lightboxImg      = document.getElementById('lightbox-img');
const projectAccount   = document.getElementById('project-account');   // Code mode only
const projectName      = document.getElementById('project-name');      // Code mode only
const commandsToggle   = document.getElementById('commands-toggle');   // Code mode only
const commandsSwitch   = document.getElementById('commands-switch');   // Code mode only

// ── Markdown renderer ─────────────────────────────────────────────────────────
/**
 * Markdown -> safe HTML. marked does the parsing and DOMPurify strips anything a model
 * could use to run code in the page. Thinking blocks and code copy buttons are added
 * afterwards, as our own trusted markup.
 */
function renderMarkdown(text) {
  const thinkBlocks = [];
  text = text.replace(/<think>([\s\S]*?)(?:<\/think>|$)/g, (_, content) => {
    thinkBlocks.push(content.trim());
    return `\n\nHOOTYTHINK${thinkBlocks.length - 1}\n\n`;
  });

  const container = document.createElement('div');
  container.innerHTML = DOMPurify.sanitize(marked.parse(text, { gfm: true, breaks: true }));

  container.querySelectorAll('p').forEach(p => {
    const match = p.textContent.trim().match(/^HOOTYTHINK(\d+)$/);
    if (!match) return;
    const thought = thinkBlocks[Number(match[1])];
    if (!thought) { p.remove(); return; }  // models sometimes emit an empty think block
    const id = `think-${Date.now()}-${match[1]}`;
    p.outerHTML = `<div class="think-block">
      <button class="think-toggle" onclick="toggleThink('${id}')">Thinking...</button>
      <div class="think-content" id="${id}">${escText(thought)}</div>
    </div>`;
  });

  container.querySelectorAll('pre').forEach(pre => {
    const wrap = document.createElement('div');
    wrap.className = 'code-wrap';
    pre.replaceWith(wrap);
    wrap.appendChild(pre);
    wrap.insertAdjacentHTML('beforeend', '<button class="copy-code-btn" onclick="copyCode(this)">copy</button>');
  });

  container.querySelectorAll('a').forEach(a => { a.target = '_blank'; a.rel = 'noopener noreferrer'; });
  return `<div class="markdown">${container.innerHTML}</div>`;
}

function copyCode(btn) {
  const code = btn.previousElementSibling.querySelector('code').textContent;
  navigator.clipboard.writeText(code).then(() => {
    const orig = btn.textContent;
    btn.textContent = 'copied!';
    setTimeout(() => btn.textContent = orig, 1500);
  });
}

function toggleThink(id) {
  const el = document.getElementById(id);
  if (el) el.classList.toggle('open');
}

function toggleToolResult(id) {
  const el = document.getElementById(id);
  if (el) el.classList.toggle('open');
}

// ── Relative date ─────────────────────────────────────────────────────────────
function relDate(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  const now = new Date();
  const diff = (now - d) / 1000;
  if (diff < 60) return 'now';
  if (diff < 3600) return Math.floor(diff / 60) + 'm';
  if (diff < 86400) return Math.floor(diff / 3600) + 'h';
  if (diff < 86400 * 7) return Math.floor(diff / 86400) + 'd';
  return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

// ── Load models ───────────────────────────────────────────────────────────────
async function loadModels() {
  try {
    // The registry in Manage knows each model's capabilities, so label the useful ones.
    const profiles = await fetch('/api/models').then(r => r.json());
    const names = Object.keys(profiles).sort();
    if (!names.length) {
      modelSelect.innerHTML = '<option value="">No models found</option>';
      return;
    }
    const tags = caps => ['vision', 'tool_calling'].filter(c => caps.includes(c))
      .map(c => c === 'tool_calling' ? 'tools' : c);
    modelSelect.innerHTML = names.map(name => {
      const extra = tags(profiles[name].capabilities || []);
      const label = extra.length ? `${name} · ${extra.join(', ')}` : name;
      return `<option value="${escAttr(name)}">${escText(label)}</option>`;
    }).join('');
    const saved = localStorage.getItem('hooty-chat-model');
    if (saved && names.includes(saved)) modelSelect.value = saved;
    currentModel = modelSelect.value;
  } catch {
    modelSelect.innerHTML = '<option value="">Ollama not running</option>';
  }
}

modelSelect.addEventListener('change', () => {
  currentModel = modelSelect.value;
  try { localStorage.setItem('hooty-chat-model', currentModel); } catch {}
  if (currentChatId) {
    fetch(`${CHAT_API}/chats/${currentChatId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ model: currentModel }),
    });
  }
});

// ── Projects (Code mode) ──────────────────────────────────────────────────────
function selectedProject() {
  return CODE_MODE && projectAccount.value && projectName.value
    ? { account: projectAccount.value, project: projectName.value } : null;
}

/** Query string that limits chat lists and searches to the current mode (and project). */
function scopeQuery() {
  if (!CODE_MODE) return '';
  const p = selectedProject();
  return '?scope=code' + (p ? `&account=${encodeURIComponent(p.account)}&project=${encodeURIComponent(p.project)}` : '');
}

function fillOptions(select, names, empty) {
  select.innerHTML = names.length
    ? names.map(n => `<option value="${escAttr(escText(n))}">${escText(n)}</option>`).join('')
    : `<option value="">${escText(empty)}</option>`;
}

async function loadProjectNames() {
  let names = [];
  try {
    names = await fetch(`/code/api/projects/${encodeURIComponent(projectAccount.value)}`).then(r => r.json());
  } catch {}
  fillOptions(projectName, Array.isArray(names) ? names : [], 'No projects yet');
  const saved = localStorage.getItem('hooty-code-chat-project');
  if (saved && names.includes(saved)) projectName.value = saved;
}

async function loadProjects() {
  let accounts = [];
  try {
    accounts = (await fetch('/code/api/accounts').then(r => r.json())).map(a => a.name);
  } catch {}
  fillOptions(projectAccount, accounts, 'No accounts');
  const saved = localStorage.getItem('hooty-code-chat-account');
  if (saved && accounts.includes(saved)) projectAccount.value = saved;
  await loadProjectNames();
}

function closeChat() {
  currentChatId = null;
  messagesEl.querySelectorAll('.msg-row').forEach(el => el.remove());
  emptyState.style.display = '';
  inputArea.classList.add('hidden');
  topbarTitle.textContent = 'Chat';
}

if (CODE_MODE) {
  projectAccount.addEventListener('change', async () => {
    try { localStorage.setItem('hooty-code-chat-account', projectAccount.value); } catch {}
    await loadProjectNames();
    closeChat();
    loadChatList();
  });
  projectName.addEventListener('change', () => {
    try { localStorage.setItem('hooty-code-chat-project', projectName.value); } catch {}
    closeChat();
    loadChatList();
  });
}

// ── Chat list ─────────────────────────────────────────────────────────────────
async function loadChatList() {
  try {
    chats = await fetch(CHAT_API + '/chats' + scopeQuery()).then(r => r.json());
  } catch {
    chats = [];
  }
  renderChatList();
}

function renderChatList(filteredChats) {
  const list = filteredChats || chats;
  if (!list.length) {
    chatListEl.innerHTML = '<div class="chat-list-empty">No chats yet</div>';
    return;
  }
  chatListEl.innerHTML = list.map(c => `
    <div class="chat-item${c.id === currentChatId ? ' active' : ''}"
         data-id="${c.id}"
         title="${escAttr(c.title)}">
      <span class="chat-item-title">${escText(c.title)}</span>
      <span class="chat-item-date">${relDate(c.updated_at)}</span>
      <button class="chat-delete-btn" data-id="${c.id}" title="Delete">✕</button>
    </div>
  `).join('');

  chatListEl.querySelectorAll('.chat-item').forEach(el => {
    el.addEventListener('click', e => {
      if (e.target.classList.contains('chat-delete-btn')) return;
      openChat(el.dataset.id);
      closeSidebar();
    });
    el.addEventListener('dblclick', e => {
      if (e.target.classList.contains('chat-delete-btn')) return;
      openRenameModal(el.dataset.id);
    });
  });

  chatListEl.querySelectorAll('.chat-delete-btn').forEach(btn => {
    btn.addEventListener('click', e => {
      e.stopPropagation();
      deleteChat(btn.dataset.id);
    });
  });
}

function escText(s) { return s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function escAttr(s) { return s.replace(/"/g,'&quot;'); }

// ── Chat search ───────────────────────────────────────────────────────────────
chatSearchInput.addEventListener('input', () => {
  clearTimeout(searchDebounce);
  const q = chatSearchInput.value.trim();
  if (!q) {
    renderChatList();
    return;
  }
  searchDebounce = setTimeout(async () => {
    // Local filter first
    const local = chats.filter(c =>
      c.title.toLowerCase().includes(q.toLowerCase())
    );
    if (local.length) {
      renderChatList(local);
    } else {
      // Server-side search
      try {
        const scope = scopeQuery().replace('?', '&');
        const results = await fetch(`${CHAT_API}/chats/search?q=${encodeURIComponent(q)}${scope}`).then(r => r.json());
        if (results.length) {
          renderChatList(results.map(r => ({
            id: r.chat_id,
            title: r.title,
            updated_at: r.updated_at,
          })));
        } else {
          chatListEl.innerHTML = '<div class="chat-list-empty">No matches</div>';
        }
      } catch {
        renderChatList(local);
      }
    }
  }, 300);
});

// ── Open / load chat ──────────────────────────────────────────────────────────
async function openChat(id) {
  currentChatId = id;
  renderChatList();

  let chat;
  try {
    chat = await fetch(`${CHAT_API}/chats/${id}`).then(r => r.json());
  } catch {
    return;
  }

  topbarTitle.textContent = chat.title;
  if (chat.model) {
    modelSelect.value = chat.model;
    currentModel = chat.model;
  }

  toolsEnabled = chat.tools_enabled ?? chat.web_search ?? true;
  showToolsState();
  allowCommands = chat.allow_commands === true;
  showCommandsState();

  renderMessages(chat.messages);
  inputArea.classList.remove('hidden');
  emptyState.style.display = 'none';
  msgInput.focus();
  scrollToBottom();
}

function renderMessages(messages) {
  messagesEl.querySelectorAll('.msg-row').forEach(el => el.remove());
  messages.forEach(m => {
    const displayImages = (m.images || []).map(img =>
      img.dataUrl || `data:${img.mime};base64,${img.b64}`
    );
    appendMessageRow(m.role, m.display_content ?? m.content, {
      images:      displayImages,
      fileNames:   m.file_names || [],
      tools:       m.tools || [],
    });
  });
  scrollToBottom();
}

function appendMessageRow(role, content, opts = {}) {
  const { images = [], fileNames = [], streaming = false, tools = [] } = opts;

  const div = document.createElement('div');
  div.className = `msg-row ${role}`;

  let imagesHtml = '';
  if (images.length) {
    imagesHtml = '<div class="msg-images">' +
      images.map(src =>
        `<img class="msg-image" src="${src}" alt="attached image" onclick="openLightbox('${src}')">`
      ).join('') +
      '</div>';
  }

  let filesHtml = '';
  if (fileNames.length) {
    filesHtml = '<div class="msg-files">' +
      fileNames.map(name =>
        `<span class="msg-file-badge">📄 ${escText(name)}</span>`
      ).join('') +
      '</div>';
  }

  div.innerHTML = `
    <div class="msg-role">${role === 'user' ? 'You' : 'Assistant'}</div>
    ${imagesHtml}${filesHtml}
    <div class="tool-status" style="${tools.length ? '' : 'display:none'}">${tools.map(savedToolHtml).join('')}</div>
    <div class="msg-content">${role === 'assistant' && !streaming
      ? renderMarkdown(content)
      : escText(content)
    }${streaming ? '<span class="cursor"></span>' : ''}</div>
  `;
  messagesEl.appendChild(div);
  return {
    contentEl: div.querySelector('.msg-content'),
    toolStatusEl: div.querySelector('.tool-status'),
    rowEl: div,
  };
}

/** A finished tool step, as shown when reopening a saved chat. */
function savedToolHtml(tool, i) {
  const label = TOOL_LABELS[tool.name] || tool.name;
  const resultId = `saved-result-${Date.now()}-${i}`;
  return `<div class="tool-status-item done"><div class="tool-spinner"></div><span>${escText(label)}...</span></div>` +
    (tool.result ? `<div class="tool-result-wrap">
      <button class="tool-result-toggle" onclick="toggleToolResult('${resultId}')">Show result</button>
      <div class="tool-result-content" id="${resultId}">${escText(tool.result)}</div>
    </div>` : '');
}

function scrollToBottom() {
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

// ── New chat ──────────────────────────────────────────────────────────────────
async function newChat() {
  if (!currentModel) {
    alert('Please select a model first.');
    return;
  }
  const body = { model: currentModel };
  if (CODE_MODE) {
    body.project = selectedProject();
    if (!body.project) { alert('Choose a project first.'); return; }
  }
  const resp = await fetch(CHAT_API + '/chats', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const chat = await resp.json();
  if (!resp.ok) { alert(chat.error || 'Could not start a chat'); return; }

  chats.unshift(chat);
  renderChatList();
  openChat(chat.id);
}

document.getElementById('new-chat-btn').addEventListener('click', () => { newChat(); closeSidebar(); });
document.getElementById('topbar-new-btn').addEventListener('click', newChat);

// ── Delete chat ───────────────────────────────────────────────────────────────
async function deleteChat(id) {
  if (!confirm('Delete this chat?')) return;
  await fetch(`${CHAT_API}/chats/${id}`, { method: 'DELETE' });
  chats = chats.filter(c => c.id !== id);
  if (currentChatId === id) closeChat();
  renderChatList();
}

// ── Send message ──────────────────────────────────────────────────────────────
async function sendMessage() {
  const text = msgInput.value.trim();
  if (!text && !attachments.length) return;
  if (!currentChatId) return;
  if (!currentModel) { alert('Please select a model.'); return; }

  const snap = [...attachments];
  attachments = [];
  renderPreviews();

  msgInput.value = '';
  msgInput.style.height = '';
  sendBtn.disabled = true;
  emptyState.style.display = 'none';

  const userImages    = snap.filter(a => a.type === 'image').map(a => a.dataUrl);
  const userFileNames = snap.filter(a => a.type === 'file').map(a => a.file.name);
  appendMessageRow('user', text, { images: userImages, fileNames: userFileNames });

  const { contentEl: assistantContent, toolStatusEl } = appendMessageRow('assistant', '', { streaming: true });
  scrollToBottom();

  stopBtn.classList.add('visible');
  abortController = new AbortController();
  let rawTokens = '';

  const fd = new FormData();
  fd.append('content', text);
  fd.append('model', currentModel);
  fd.append('tools_enabled', toolsEnabled ? 'true' : 'false');
  if (CODE_MODE) fd.append('allow_commands', allowCommands ? 'true' : 'false');
  for (const att of snap) fd.append('files', att.file, att.file.name);

  try {
    const resp = await fetch(`${CHAT_API}/chats/${currentChatId}/message`, {
      method: 'POST',
      body: fd,
      signal: abortController.signal,
    });

    if (!resp.ok) {
      const d = await resp.json().catch(() => ({}));
      throw new Error(d.error || `Request failed (${resp.status})`);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    let titleUpdated = false;

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split('\n\n');
      buf = parts.pop();

      for (const part of parts) {
        if (!part.startsWith('data: ')) continue;
        const payload = part.slice(6);
        let data;
        try { data = JSON.parse(payload); } catch { continue; }

        // Tool call notification
        if (data.tool_call) {
          toolStatusEl.style.display = '';
          const label = TOOL_LABELS[data.tool_call.name] || data.tool_call.name;
          const itemId = 'tool-' + Date.now();
          toolStatusEl.insertAdjacentHTML('beforeend',
            `<div class="tool-status-item" id="${itemId}">
              <div class="tool-spinner"></div>
              <span>${escText(label)}...</span>
            </div>`
          );
          scrollToBottom();
        }

        // Tool result notification
        if (data.tool_result) {
          // Mark the last tool status as done
          const items = toolStatusEl.querySelectorAll('.tool-status-item:not(.done)');
          if (items.length) {
            const last = items[items.length - 1];
            last.classList.add('done');
            // Add collapsible result
            const resultId = 'result-' + Date.now();
            last.insertAdjacentHTML('afterend',
              `<div class="tool-result-wrap">
                <button class="tool-result-toggle" onclick="toggleToolResult('${resultId}')">Show result</button>
                <div class="tool-result-content" id="${resultId}">${escText(data.tool_result.result)}</div>
              </div>`
            );
          }
          scrollToBottom();
        }

        if (data.token) {
          rawTokens += data.token;
          assistantContent.innerHTML = escText(rawTokens) + '<span class="cursor"></span>';
          scrollToBottom();
        }

        if (data.done) {
          if (!titleUpdated) {
            // Re-render with full markdown
            assistantContent.innerHTML = renderMarkdown(rawTokens);
            titleUpdated = true;
          }
          if (data.title) {
            const chat = chats.find(c => c.id === currentChatId);
            if (chat) { chat.title = data.title; chat.updated_at = new Date().toISOString(); }
            topbarTitle.textContent = data.title;
            renderChatList();
          }
        }
      }
    }

    // Ensure final render
    if (rawTokens && assistantContent.querySelector('.cursor')) {
      assistantContent.innerHTML = renderMarkdown(rawTokens);
    }

  } catch (err) {
    if (err.name !== 'AbortError') {
      assistantContent.innerHTML = renderMarkdown(rawTokens || `[${err.message || 'Connection error'}]`) +
        '<button class="retry-btn" onclick="retryMessage(this)">↺ Retry</button>';
    } else {
      assistantContent.innerHTML = renderMarkdown(rawTokens + '\n\n*(stopped)*');
    }
  }

  stopBtn.classList.remove('visible');
  abortController = null;
  sendBtn.disabled = false;
  scrollToBottom();
  msgInput.focus();

  // Reload chat list to get updated title after auto-title completes
  setTimeout(loadChatList, 3000);
}

async function retryMessage(btn) {
  if (!currentChatId) return;
  const msgRow = btn.closest('.msg-row');
  const contentDiv = msgRow.querySelector('.msg-content');
  const toolStatusEl = msgRow.querySelector('.tool-status');
  contentDiv.innerHTML = '<span class="cursor"></span>';
  if (toolStatusEl) { toolStatusEl.innerHTML = ''; toolStatusEl.style.display = 'none'; }

  sendBtn.disabled = true;
  stopBtn.classList.add('visible');
  abortController = new AbortController();
  let rawTokens = '';

  try {
    const resp = await fetch(`${CHAT_API}/chats/${currentChatId}/retry`, {
      method: 'POST',
      signal: abortController.signal,
    });

    if (!resp.ok) {
      const d = await resp.json().catch(() => ({}));
      throw new Error(d.error || `Request failed (${resp.status})`);
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const parts = buf.split('\n\n');
      buf = parts.pop();

      for (const part of parts) {
        if (!part.startsWith('data: ')) continue;
        const payload = part.slice(6);
        let data;
        try { data = JSON.parse(payload); } catch { continue; }

        // Tool call notification
        if (data.tool_call && toolStatusEl) {
          toolStatusEl.style.display = '';
          const label = TOOL_LABELS[data.tool_call.name] || data.tool_call.name;
          toolStatusEl.insertAdjacentHTML('beforeend',
            `<div class="tool-status-item">
              <div class="tool-spinner"></div>
              <span>${escText(label)}...</span>
            </div>`
          );
          scrollToBottom();
        }

        if (data.tool_result && toolStatusEl) {
          const items = toolStatusEl.querySelectorAll('.tool-status-item:not(.done)');
          if (items.length) {
            const last = items[items.length - 1];
            last.classList.add('done');
            const resultId = 'result-' + Date.now();
            last.insertAdjacentHTML('afterend',
              `<div class="tool-result-wrap">
                <button class="tool-result-toggle" onclick="toggleToolResult('${resultId}')">Show result</button>
                <div class="tool-result-content" id="${resultId}">${escText(data.tool_result.result)}</div>
              </div>`
            );
          }
          scrollToBottom();
        }

        if (data.token) {
          rawTokens += data.token;
          contentDiv.innerHTML = escText(rawTokens) + '<span class="cursor"></span>';
          scrollToBottom();
        }
        if (data.done) {
          contentDiv.innerHTML = renderMarkdown(rawTokens);
          if (data.title) {
            const chat = chats.find(c => c.id === currentChatId);
            if (chat) { chat.title = data.title; chat.updated_at = new Date().toISOString(); }
            topbarTitle.textContent = data.title;
            renderChatList();
          }
        }
      }
    }

    if (rawTokens && contentDiv.querySelector('.cursor')) {
      contentDiv.innerHTML = renderMarkdown(rawTokens);
    }
  } catch (err) {
    if (err.name !== 'AbortError') {
      contentDiv.innerHTML = renderMarkdown(rawTokens || '[Connection error]') +
        '<button class="retry-btn" onclick="retryMessage(this)">↺ Retry</button>';
    } else {
      contentDiv.innerHTML = renderMarkdown(rawTokens + '\n\n*(stopped)*');
    }
  }

  stopBtn.classList.remove('visible');
  abortController = null;
  sendBtn.disabled = false;
  scrollToBottom();
  msgInput.focus();
}

sendBtn.addEventListener('click', sendMessage);
stopBtn.addEventListener('click', () => { abortController?.abort(); });

msgInput.addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault();
    sendMessage();
  }
});

// Auto-resize textarea
msgInput.addEventListener('input', () => {
  msgInput.style.height = 'auto';
  msgInput.style.height = Math.min(msgInput.scrollHeight, 200) + 'px';
});

// ── Rename modal ──────────────────────────────────────────────────────────────
let renamingId = null;

function openRenameModal(id) {
  renamingId = id;
  const chat = chats.find(c => c.id === id);
  document.getElementById('rename-input').value = chat ? chat.title : '';
  document.getElementById('rename-modal').classList.add('open');
  document.getElementById('rename-input').focus();
}

document.getElementById('rename-cancel').addEventListener('click', () => {
  document.getElementById('rename-modal').classList.remove('open');
});

document.getElementById('rename-save').addEventListener('click', async () => {
  const title = document.getElementById('rename-input').value.trim();
  if (!title || !renamingId) return;
  await fetch(`${CHAT_API}/chats/${renamingId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title }),
  });
  const chat = chats.find(c => c.id === renamingId);
  if (chat) chat.title = title;
  if (currentChatId === renamingId) topbarTitle.textContent = title;
  renderChatList();
  document.getElementById('rename-modal').classList.remove('open');
});

document.getElementById('rename-input').addEventListener('keydown', e => {
  if (e.key === 'Enter') document.getElementById('rename-save').click();
  if (e.key === 'Escape') document.getElementById('rename-cancel').click();
});

// ── Tools toggle ──────────────────────────────────────────────────────────────
/** Tools let the model search the web, calculate, read documents, and use memory. */
function showToolsState() {
  toolsToggle.checked = toolsEnabled;
  toolsSwitch.title = toolsEnabled
    ? 'Tools on: the model can search the web, calculate, read your documents, and use memory.'
    : 'Tools off: the model answers from its own knowledge only.';
}

toolsToggle.addEventListener('change', () => {
  toolsEnabled = toolsToggle.checked;
  showToolsState();
  if (currentChatId) {
    fetch(`${CHAT_API}/chats/${currentChatId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ tools_enabled: toolsEnabled }),
    });
  }
});

// ── Commands switch (Code mode) ───────────────────────────────────────────────
/** Off by default per chat: when on, the model may run programs in the project folder. */
function showCommandsState() {
  if (!commandsToggle) return;
  commandsToggle.checked = allowCommands;
  commandsSwitch.title = allowCommands
    ? 'Commands on: the model can run programs (no shell, 60s limit) in the project folder.'
    : 'Commands off: the model can read, search, edit, and commit, but not run programs.';
}

if (commandsToggle) {
  commandsToggle.addEventListener('change', async () => {
    allowCommands = commandsToggle.checked;
    showCommandsState();
    if (!currentChatId) return;
    const resp = await fetch(`${CHAT_API}/chats/${currentChatId}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ allow_commands: allowCommands }),
    }).catch(() => null);
    if (!resp || !resp.ok) { allowCommands = false; showCommandsState(); }
  });
}

// ── Attachments ───────────────────────────────────────────────────────────────
attachBtn.addEventListener('click', () => attachInput.click());

attachInput.addEventListener('change', () => {
  for (const file of attachInput.files) {
    if (file.type.startsWith('image/')) {
      const reader = new FileReader();
      reader.onload = e => {
        attachments.push({ type: 'image', file, dataUrl: e.target.result });
        renderPreviews();
      };
      reader.readAsDataURL(file);
    } else {
      attachments.push({ type: 'file', file, dataUrl: null });
      renderPreviews();
    }
  }
  attachInput.value = '';
});

function renderPreviews() {
  attachPreviews.innerHTML = '';
  attachments.forEach((att, i) => {
    const item = document.createElement('div');
    item.className = 'preview-item';

    if (att.type === 'image') {
      item.innerHTML = `
        <img class="preview-img" src="${att.dataUrl}" alt="${escAttr(att.file.name)}">
        <button class="preview-remove" title="Remove">✕</button>
      `;
    } else {
      item.innerHTML = `
        <div class="preview-file">
          <span class="preview-file-icon">📄</span>
          <span class="preview-file-name">${escText(att.file.name)}</span>
        </div>
        <button class="preview-remove" title="Remove">✕</button>
      `;
    }

    item.querySelector('.preview-remove').addEventListener('click', () => {
      attachments.splice(i, 1);
      renderPreviews();
    });

    attachPreviews.appendChild(item);
  });
}

// ── Lightbox ──────────────────────────────────────────────────────────────────
function openLightbox(src) {
  lightboxImg.src = src;
  lightbox.classList.add('open');
}
lightbox.addEventListener('click', () => lightbox.classList.remove('open'));
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') lightbox.classList.remove('open');
});

// ── Mobile sidebar toggle ─────────────────────────────────────────────────────
document.getElementById('menu-btn').addEventListener('click', () => {
  sidebar.classList.toggle('open');
  overlay.classList.toggle('open');
});

overlay.addEventListener('click', closeSidebar);

function closeSidebar() {
  sidebar.classList.remove('open');
  overlay.classList.remove('open');
}

// ── Viewport height fix ──────────────────────────────────────────────────────
// On phones the on-screen keyboard shrinks the visible area; size the whole page
// (nav + chat) to it so the message box stays above the keyboard.
if (window.visualViewport) {
  const update = () => { document.body.style.height = window.visualViewport.height + 'px'; };
  window.visualViewport.addEventListener('resize', update);
  update();
}

// ── Init ──────────────────────────────────────────────────────────────────────
(async () => {
  if (CODE_MODE) await loadProjects();
  await loadModels();
  await loadChatList();
})();

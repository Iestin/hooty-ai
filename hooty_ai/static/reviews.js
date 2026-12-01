// The Code page's Reviews tab: list pull requests, review them with Claude, fix, and merge.
// Uses helpers from code.js (API, accounts, codeReady, getJson, postJson, escHtml, toast, readEvents).
(() => {
  const $ = id => document.getElementById(id);
  const accountEl = $('rv-account');
  const projectEl = $('rv-project');
  const textEl = $('rv-text');
  const outputEl = $('rv-output');

  let started = false;
  let currentPR = null;     // the open pull request (with its diff)
  let fileComments = {};    // {"path/to/file": "comment"}
  let saveTimer = null;
  let busy = false;         // a Claude review or fix is streaming

  const prUrl = (suffix = '') => {
    const base = `${API}/prs/${encodeURIComponent(accountEl.value)}/${encodeURIComponent(projectEl.value)}`;
    return currentPR ? `${base}/${currentPR.number}${suffix}` : base;
  };

  function setStatus(el, text, kind) {
    el.textContent = text || '';
    el.className = 'status-msg' + (kind ? ' ' + kind : '');
  }

  // ── Account and project ──

  async function loadProjects() {
    projectEl.innerHTML = '<option value="">Choose a project</option>';
    if (!accountEl.value) return;
    try {
      const projects = await getJson(`${API}/projects/${encodeURIComponent(accountEl.value)}`);
      projectEl.innerHTML = projects.length
        ? projects.map(p => `<option value="${escHtml(p)}">${escHtml(p)}</option>`).join('')
        : '<option value="">No projects yet</option>';
    } catch (e) {
      toast('Could not load projects: ' + e.message, 'err');
    }
  }

  async function start() {
    if (started) return;
    started = true;
    await codeReady;
    if ($('account-select').value) accountEl.value = $('account-select').value;
    await loadProjects();
    if ($('project-select').value) projectEl.value = $('project-select').value;
  }

  accountEl.addEventListener('change', () => { loadProjects(); clearList(); });
  projectEl.addEventListener('change', clearList);

  // ── Pull request list ──

  function clearList() {
    $('rv-list').innerHTML = '';
    closePR();
  }

  function stats(pr) {
    if (pr.additions == null) return '';
    return `<span class="add">+${pr.additions}</span> <span class="del">-${pr.deletions}</span>` +
      (pr.changed_files != null ? ` · ${pr.changed_files} files` : '');
  }

  async function loadList() {
    const list = $('rv-list');
    if (!accountEl.value || !projectEl.value) { toast('Choose an account and project', 'err'); return; }
    const button = $('rv-load');
    button.disabled = true;
    button.textContent = 'Loading…';
    closePR();
    try {
      const prs = await getJson(prUrl());
      list.innerHTML = prs.length ? prs.map(pr => `
        <div class="pr-item" data-number="${escHtml(pr.number)}">
          <div class="pr-item-title"><span class="pr-number">#${escHtml(pr.number)}</span> ${escHtml(pr.title)}</div>
          <div class="pr-item-meta">${escHtml(pr.author)} · ${escHtml(pr.branch)} ${stats(pr)}</div>
        </div>`).join('') : '<div class="empty">No open pull requests.</div>';
    } catch (e) {
      list.innerHTML = `<div class="empty err">${escHtml(e.message)}</div>`;
    } finally {
      button.disabled = false;
      button.textContent = 'Load pull requests';
    }
  }

  $('rv-load').addEventListener('click', loadList);

  $('rv-list').addEventListener('click', e => {
    const item = e.target.closest('.pr-item');
    if (!item || busy) return;
    document.querySelectorAll('.pr-item').forEach(el => el.classList.toggle('selected', el === item));
    openPR(Number(item.dataset.number));
  });

  // ── One pull request ──

  function closePR() {
    currentPR = null;
    fileComments = {};
    $('rv-detail').hidden = true;
    $('rv-empty').hidden = false;
  }

  async function openPR(number) {
    currentPR = {number};
    $('rv-empty').hidden = true;
    $('rv-detail').hidden = false;
    $('rv-actions').hidden = true;
    $('rv-merged').hidden = true;
    $('rv-title').textContent = `Loading #${number}…`;
    $('rv-info').textContent = '';
    $('rv-body').textContent = '';
    $('rv-link').hidden = true;
    outputEl.hidden = true;
    textEl.value = '';
    fileComments = {};
    let pr, saved;
    try {
      [pr, saved] = await Promise.all([getJson(prUrl()), getJson(prUrl('/review-data')).catch(() => null)]);
    } catch (e) {
      $('rv-title').textContent = 'Could not load the pull request: ' + e.message;
      return;
    }
    if (!currentPR || currentPR.number !== number) return;  // another PR was opened meanwhile
    currentPR = pr;
    $('rv-title').textContent = `#${pr.number} ${pr.title}`;
    $('rv-link').hidden = !pr.url;
    if (pr.url) $('rv-link').href = pr.url;
    $('rv-info').innerHTML = `${escHtml(pr.author)} · ${escHtml(pr.branch)} → ${escHtml(pr.base)} ${stats(pr)}`;
    $('rv-body').textContent = pr.body || '(no description)';
    if (saved) {
      textEl.value = saved.review_text || '';
      $('rv-instructions').value = saved.instructions || '';
      fileComments = saved.file_comments || {};
    }
    renderFiles(pr.diff || '');
    $('rv-actions').hidden = false;
    setStatus($('rv-save-status'), saved ? `Draft from ${new Date(saved.updated_at).toLocaleString()}` : '');
  }

  // ── Drafts ──

  async function saveDraft() {
    clearTimeout(saveTimer);
    if (!currentPR || !('diff' in currentPR)) return;  // not loaded yet
    try {
      const r = await fetch(prUrl('/review-data'), {
        method: 'PUT',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({
          review_text: textEl.value,
          instructions: $('rv-instructions').value,
          file_comments: fileComments,
        }),
      });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || r.statusText);
      setStatus($('rv-save-status'), 'Saved', 'ok');
    } catch (e) {
      setStatus($('rv-save-status'), 'Not saved: ' + e.message, 'err');
    }
  }

  function saveSoon() {
    clearTimeout(saveTimer);
    setStatus($('rv-save-status'), 'Editing…');
    saveTimer = setTimeout(saveDraft, 1200);
  }

  textEl.addEventListener('input', saveSoon);
  $('rv-save').addEventListener('click', saveDraft);

  // ── Diff with per-file comments ──

  function parseDiff(diff) {
    const files = [];
    let current = null;
    for (const line of diff.split('\n')) {
      if (line.startsWith('diff --git')) {
        const name = line.replace(/^diff --git a\//, '').replace(/ b\/.*$/, '');
        current = {name, additions: 0, deletions: 0, lines: []};
        files.push(current);
      } else if (!current || /^(index |--- |\+\+\+ |new file|deleted file|old mode|new mode|similarity|rename )/.test(line)) {
        continue;
      } else if (line.startsWith('@@')) {
        current.lines.push({type: 'hunk', text: line});
      } else if (line.startsWith('+')) {
        current.additions++;
        current.lines.push({type: 'add', text: line});
      } else if (line.startsWith('-')) {
        current.deletions++;
        current.lines.push({type: 'del', text: line});
      } else {
        current.lines.push({type: 'ctx', text: line});
      }
    }
    return files;
  }

  function renderFiles(diff) {
    const files = parseDiff(diff);
    $('rv-files').innerHTML = files.length ? files.map(f => `
      <div class="diff-file" data-file="${escHtml(f.name)}">
        <div class="diff-file-header">
          <span class="diff-file-name">${escHtml(f.name)}</span>
          <span class="diff-file-stats"><span class="add">+${f.additions}</span> <span class="del">-${f.deletions}</span></span>
          <button type="button" class="btn btn-sm comment-btn">Comment</button>
        </div>
        <div class="diff-file-body">${f.lines.map(l => `<div class="diff-line ${l.type}">${escHtml(l.text)}</div>`).join('')}</div>
        <div class="file-comment-area"></div>
      </div>`).join('') : '<div class="empty">No diff available.</div>';
    document.querySelectorAll('#rv-files .diff-file').forEach(el => renderComment(el));
    updateCommentCount();
  }

  function renderComment(fileEl, editing = false) {
    const file = fileEl.dataset.file;
    const area = fileEl.querySelector('.file-comment-area');
    const text = fileComments[file];
    fileEl.classList.toggle('has-comment', !!text);
    if (editing) {
      area.innerHTML = `<textarea class="file-comment-text" rows="3" placeholder="Comment on ${escHtml(file)}…">${escHtml(text || '')}</textarea>
        <div class="action-row"><button type="button" class="btn btn-sm save-comment">Save</button>
        <button type="button" class="btn btn-sm cancel-comment">Cancel</button>
        ${text ? '<button type="button" class="btn btn-sm btn-danger remove-comment">Remove</button>' : ''}</div>`;
      area.querySelector('textarea').focus();
    } else {
      area.innerHTML = text ? `<div class="saved-comment" title="Click to edit">${escHtml(text)}</div>` : '';
    }
  }

  function updateCommentCount() {
    const n = Object.keys(fileComments).length;
    $('rv-comment-count').textContent = n ? `· ${n} comment${n > 1 ? 's' : ''}` : '';
  }

  $('rv-files').addEventListener('click', e => {
    const fileEl = e.target.closest('.diff-file');
    if (!fileEl) return;
    const file = fileEl.dataset.file;
    if (e.target.closest('.comment-btn') || e.target.closest('.saved-comment')) {
      renderComment(fileEl, true);
    } else if (e.target.closest('.save-comment')) {
      const text = fileEl.querySelector('.file-comment-text').value.trim();
      if (text) fileComments[file] = text; else delete fileComments[file];
      renderComment(fileEl);
      updateCommentCount();
      saveDraft();
    } else if (e.target.closest('.cancel-comment')) {
      renderComment(fileEl);
    } else if (e.target.closest('.remove-comment')) {
      delete fileComments[file];
      renderComment(fileEl);
      updateCommentCount();
      saveDraft();
    } else if (e.target.closest('.diff-file-header')) {
      fileEl.classList.toggle('collapsed');
    }
  });

  // ── Streaming Claude (review and fix) ──

  function setBusy(on) {
    busy = on;
    for (const id of ['rv-review', 'rv-fix', 'rv-submit', 'rv-merge', 'rv-load']) $(id).disabled = on;
  }

  // POSTs to a streaming route and calls onToken with each piece of text. Resolves to ok.
  async function stream(url, body, onToken) {
    const response = await postJson(url, body);
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.error || response.statusText);
    }
    let ok = false;
    await readEvents(response, event => {
      if (event.token) onToken(event.token);
      if (event.done) ok = !!event.ok;
    });
    return ok;
  }

  $('rv-review').addEventListener('click', async () => {
    if (!currentPR || busy) return;
    if (textEl.value.trim() && !confirm('Replace the current review with a new one from Claude?')) return;
    const number = currentPR.number;
    const button = $('rv-review');
    setBusy(true);
    button.textContent = 'Reviewing…';
    textEl.value = '';
    textEl.readOnly = true;
    try {
      const ok = await stream(prUrl('/review'), {instructions: $('rv-instructions').value}, token => {
        if (currentPR && currentPR.number === number) {
          textEl.value += token;
          textEl.scrollTop = textEl.scrollHeight;
        }
      });
      if (!ok) toast('Claude did not finish the review', 'err');
      if (currentPR && currentPR.number === number) await saveDraft();
    } catch (e) {
      toast('Review failed: ' + e.message, 'err');
    } finally {
      textEl.readOnly = false;
      setBusy(false);
      button.textContent = 'Review with Claude';
    }
  });

  $('rv-fix').addEventListener('click', async () => {
    if (!currentPR || busy) return;
    const comments = Object.entries(fileComments).map(([file, comment]) => ({file, comment}));
    if (!textEl.value.trim() && !comments.length) { toast('Write a review or file comments first', 'err'); return; }
    if (!confirm(`Let Claude change and push the branch of PR #${currentPR.number}?`)) return;
    const button = $('rv-fix');
    setBusy(true);
    button.textContent = 'Fixing…';
    outputEl.hidden = false;
    outputEl.textContent = '';
    try {
      const ok = await stream(prUrl('/fix'), {review_text: textEl.value, comments}, token => {
        outputEl.textContent += token;
        outputEl.scrollTop = outputEl.scrollHeight;
      });
      toast(ok ? 'Fixes pushed. Reload the PR to see them.' : 'The fix did not finish', ok ? 'ok' : 'err');
    } catch (e) {
      outputEl.textContent += '\n[' + e.message + ']';
      toast('Fix failed: ' + e.message, 'err');
    } finally {
      setBusy(false);
      button.textContent = 'Fix with Claude';
    }
  });

  // ── Post and merge ──

  $('rv-submit').addEventListener('click', async () => {
    if (!currentPR || !textEl.value.trim()) { toast('Write the review first', 'err'); return; }
    const event = $('rv-event').value;
    const button = $('rv-submit');
    button.disabled = true;
    try {
      const data = await getJson(prUrl('/submit'), {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({comment: textEl.value, event}),
      });
      toast(data.note || 'Review posted', 'ok');
    } catch (e) {
      toast('Could not post: ' + e.message, 'err');
    } finally {
      button.disabled = false;
    }
  });

  $('rv-merge').addEventListener('click', async () => {
    if (!currentPR) return;
    const method = $('rv-merge-method').value;
    const label = $('rv-merge-method').selectedOptions[0].textContent;
    if (!confirm(`Merge PR #${currentPR.number} (${label})?`)) return;
    const button = $('rv-merge');
    button.disabled = true;
    try {
      await getJson(prUrl('/merge'), {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({method, delete_branch: $('rv-delete-branch').checked}),
      });
      const banner = $('rv-merged');
      banner.textContent = `PR #${currentPR.number} merged.`;
      banner.hidden = false;
      $('rv-actions').hidden = true;
      const item = document.querySelector(`.pr-item[data-number="${currentPR.number}"]`);
      if (item) item.remove();
    } catch (e) {
      toast('Merge failed: ' + e.message, 'err');
    } finally {
      button.disabled = false;
    }
  });

  document.addEventListener('code-tab', e => { if (e.detail === 'reviews') start(); });
  if (!$('tab-reviews').hidden) start();
})();

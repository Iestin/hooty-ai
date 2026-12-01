// Fills the "Choosing a model" table from the models Hooty knows about.
(async () => {
  const box = document.getElementById('model-table');
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  try {
    const models = await fetch('/api/models').then(r => r.json());
    const names = Object.keys(models).sort();
    if (!names.length) { box.innerHTML = '<p class="muted">No models installed yet.</p>'; return; }
    const good = caps => [
      caps.includes('tool_calling') && 'using tools',
      caps.includes('vision') && 'images',
      caps.includes('thinking') && 'thinking things through',
    ].filter(Boolean).join(', ') || 'plain chat';
    const rows = names.map(name => {
      const m = models[name];
      const caps = m.capabilities || [];
      const pills = ['tool_calling', 'vision', 'thinking'].filter(c => caps.includes(c))
        .map(c => `<span class="pill">${c === 'tool_calling' ? 'tools' : c}</span>`).join(' ');
      const ctx = m.context_length ? `${Math.round(m.context_length / 1024)}K` : '?';
      return `<tr><td><code>${esc(name)}</code>${m.notes ? `<div class="muted">${esc(m.notes)}</div>` : ''}</td>` +
        `<td>${pills || '<span class="muted">chat</span>'}</td><td>${m.memory_gb || '?'} GB</td><td>${ctx}</td><td>${good(caps)}</td></tr>`;
    }).join('');
    box.innerHTML = `<table><tr><th>Model</th><th>Can do</th><th>Size</th><th>Context</th><th>Good for</th></tr>${rows}</table>
      <p class="muted"><strong>Context</strong> is how much text the model can keep in mind at once (in tokens; about ¾ of a word each).</p>`;
  } catch {
    box.innerHTML = '<p class="muted">Couldn\'t load your models. Is Ollama running?</p>';
  }
})();

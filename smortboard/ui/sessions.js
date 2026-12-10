// session mode: one chip per session, one terminal tile per open session. tile.js owns the
// layout and its keys, term.js the terminal; this file only wires them to /api/sessions

const LIVE = new Set(['idle', 'working', 'waiting']);
const LAYOUT_KEY = 'smortboard.sessions.layout';
const POLL_MS = 2000;

async function sessionApi(path, options = {}) {
  const init = {...options, headers: {'Content-Type': 'application/json', ...(options.headers || {})}};
  const resp = await fetch(path, init);
  const body = await resp.json().catch(() => null);
  if (!resp.ok) throw new Error((body && body.error) || `${resp.status}`);
  return body;
}

function startSessions() {
  const area = document.getElementById('session-area');
  const chips = document.getElementById('session-chips');
  const form = document.getElementById('session-form');
  const error = form.querySelector('.session-form-error');
  const panes = new Map(); // session id -> {el, pane}
  const openWhenLive = new Set();
  let rows = [];
  let restoring = false;
  let saved = null;
  try { saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || 'null'); } catch (err) { saved = null; }

  const tiles = makeTiles(area, {
    onFocus: (id) => { const open = panes.get(id); if (open) open.pane.focus(); renderChips(); },
    onAdd: () => openForm(),
    onClose: (id) => closeTile(id),
    onChange: (snapshot) => {
      if (restoring) return;
      localStorage.setItem(LAYOUT_KEY, JSON.stringify({ids: [...panes.keys()], snapshot}));
    },
  });

  function termUrl(id) {
    const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
    return `${scheme}://${location.host}/api/sessions/${encodeURIComponent(id)}/term`;
  }

  function openTile(row) {
    if (panes.has(row.id)) { tiles.focus(row.id); return; }
    // the tile's child carries the frame; the pane mounts one level below it (term.js)
    const el = document.createElement('div');
    const frame = document.createElement('div');
    frame.className = 'session-frame';
    const box = document.createElement('div');
    frame.appendChild(box);
    el.appendChild(frame);
    el.addEventListener('pointerdown', () => tiles.focus(row.id));
    tiles.add(row.id, el);
    const pane = makeTerminal(box, {url: termUrl(row.id)});
    panes.set(row.id, {el, pane});
    pane.focus();
    renderChips();
  }

  function closeTile(id) {
    const open = panes.get(id);
    if (!open) return;
    panes.delete(id);
    open.pane.destroy();
    tiles.remove(id);
    renderChips();
  }

  async function act(row) {
    if (LIVE.has(row.state)) { openTile(row); return; }
    if (row.state === 'stopped') {
      openWhenLive.add(row.id);
      await sessionApi(`/api/sessions/${encodeURIComponent(row.id)}/resume`, {method: 'POST'});
      refresh();
    }
  }

  // ending a session removes its vm, so it takes a second click within three seconds
  function endButton(row) {
    const end = document.createElement('button');
    end.type = 'button';
    end.className = 'toggle session-end';
    end.textContent = 'end';
    end.title = 'end this session and remove its vm';
    end.addEventListener('click', async (event) => {
      event.stopPropagation();
      if (end.dataset.armed !== 'yes') {
        end.dataset.armed = 'yes';
        end.textContent = 'end?';
        setTimeout(() => { end.dataset.armed = ''; end.textContent = 'end'; }, 3000);
        return;
      }
      closeTile(row.id);
      await sessionApi(`/api/sessions/${encodeURIComponent(row.id)}`, {method: 'DELETE'});
      refresh();
    });
    return end;
  }

  function renderChips() {
    const focused = tiles.tree.focused();
    chips.replaceChildren(...rows.map((row) => {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'toggle session-chip';
      chip.dataset.session = row.id;
      chip.dataset.state = row.state;
      chip.classList.toggle('on', row.id === focused && panes.has(row.id));
      const cost = row.cost_usd == null ? '' : ` $${Number(row.cost_usd).toFixed(2)}`;
      chip.append(`${row.name} ${row.state}`);
      if (cost) {
        const span = document.createElement('span');
        span.className = 'session-cost';
        span.textContent = cost;
        chip.append(span);
      }
      chip.title = row.note || `${row.lab} ${row.model}`;
      chip.addEventListener('click', () => act(row).catch((err) => { chip.title = err.message; }));
      const wrap = document.createElement('span');
      wrap.className = 'session-chip-wrap';
      wrap.append(chip, endButton(row));
      return wrap;
    }));
  }

  function restoreLayout() {
    if (!saved || !saved.ids || !saved.ids.length) return;
    const live = new Map(rows.filter((row) => LIVE.has(row.state)).map((row) => [row.id, row]));
    const {ids, snapshot} = saved;
    saved = null;
    // the layout is kept per set of sessions: it comes back only if every one is still live
    if (!ids.every((id) => live.has(id))) return;
    restoring = true;
    ids.forEach((id) => openTile(live.get(id)));
    tiles.restore(snapshot);
    restoring = false;
  }

  async function refresh() {
    try {
      rows = await sessionApi('/api/sessions');
    } catch (err) {
      return;
    }
    const known = new Set(rows.map((row) => row.id));
    for (const id of [...panes.keys()]) if (!known.has(id)) closeTile(id);
    for (const row of rows) {
      if (openWhenLive.has(row.id) && LIVE.has(row.state)) {
        openWhenLive.delete(row.id);
        openTile(row);
      }
    }
    if (saved) restoreLayout();
    renderChips();
  }

  // ---- the new-session form: repos from the boards, models and profiles per lab

  let catalog = {};
  let profileRows = [];

  function fill(select, options) {
    select.replaceChildren(...options.map(([value, label]) => {
      const option = document.createElement('option');
      option.value = value;
      option.textContent = label;
      return option;
    }));
  }

  function fillForLab() {
    const lab = form.elements.lab.value;
    const models = (catalog[lab] && catalog[lab].models) || [];
    fill(form.elements.model, models.map((m) => [m.id, m.label || m.id]));
    const usable = profileRows.filter((p) => p.lab === lab && p.present);
    fill(form.elements.profile, usable.map((p) => [p.name, p.active ? `${p.name} (active)` : p.name]));
    const active = usable.find((p) => p.active);
    if (active) form.elements.profile.value = active.name;
  }

  async function openForm() {
    error.textContent = '';
    form.hidden = false;
    const [boards, cat, profs] = await Promise.all([
      sessionApi('/api/boards'), sessionApi('/api/catalog'), sessionApi('/api/profiles'),
    ]);
    catalog = cat;
    profileRows = profs;
    const repoLists = await Promise.all(
      boards.map((board) => sessionApi(`/api/boards/${encodeURIComponent(board.id)}/repos`)),
    );
    const paths = [...new Set(repoLists.flat().map((repo) => repo.path))].sort();
    fill(form.elements.repo, paths.map((path) => [path, path]));
    fill(form.elements.lab, Object.keys(catalog).map((lab) => [lab, lab]));
    fillForLab();
    form.elements.repo.focus();
  }

  form.elements.lab.addEventListener('change', fillForLab);
  form.querySelector('[data-cancel]').addEventListener('click', () => { form.hidden = true; });
  form.addEventListener('keydown', (event) => { if (event.code === 'Escape') form.hidden = true; });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const body = Object.fromEntries(['repo', 'lab', 'model', 'profile'].map((k) => [k, form.elements[k].value]));
    try {
      const row = await sessionApi('/api/sessions', {method: 'POST', body: JSON.stringify(body)});
      openWhenLive.add(row.id);
      form.hidden = true;
      refresh();
    } catch (err) {
      error.textContent = err.message;
    }
  });
  document.getElementById('session-new').addEventListener('click', () => openForm());

  refresh();
  setInterval(refresh, POLL_MS);
  return {tiles, panes, refresh, openTile};
}

if (document.getElementById('session-area')) window.sessions = startSessions();

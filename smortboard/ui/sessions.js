// session mode: one chip per session, one terminal tile per open session. tile.js owns the
// layout and its keys, term.js the terminal, menu.js the new-session panel; this file only wires
// them to /api/sessions

const LIVE = new Set(['idle', 'working', 'waiting']);
const LAYOUT_KEY = 'smortboard.sessions.layout';
const LAST_KEY = 'smortboard.sessions.last';
const POLL_MS = 2000;

async function sessionApi(path, options = {}) {
  const init = {...options, headers: {'Content-Type': 'application/json', ...(options.headers || {})}};
  const resp = await fetch(path, init);
  const body = await resp.json().catch(() => null);
  if (!resp.ok) throw new Error((body && body.error) || `${resp.status}`);
  return body;
}

// ---- what the new-session panel offers: every board's repos, the catalog, usable profiles

async function loadChoices() {
  const [boards, catalog, profiles] = await Promise.all([
    sessionApi('/api/boards'), sessionApi('/api/catalog'), sessionApi('/api/profiles'),
  ]);
  const lists = await Promise.all(boards.map((board) =>
    sessionApi(`/api/boards/${encodeURIComponent(board.id)}/repos`)
      .then((repos) => repos.map((repo) => ({...repo, board: board.name})))));
  // one row per folder, even when two boards hold it
  const repos = [...new Map(lists.flat().map((repo) => [repo.path, repo])).values()];
  return {repos, catalog, profiles: profiles.filter((p) => p.present)};
}

function loadLast() {
  try { return JSON.parse(localStorage.getItem(LAST_KEY) || '{}') || {}; } catch (err) { return {}; }
}

// the model and profile are remembered per lab, so switching labs back finds them again
function saveLast(pick, last) {
  const next = {
    repo: pick.repo,
    lab: pick.lab,
    models: {...last.models, [pick.lab]: pick.model},
    profiles: {...last.profiles, [pick.lab]: pick.profile},
  };
  try { localStorage.setItem(LAST_KEY, JSON.stringify(next)); } catch (err) { /* convenience only */ }
}

// the remembered model if the catalog still has it, else the lab's first standard-tier model
function modelFor(catalog, lab, last) {
  const models = (catalog[lab] && catalog[lab].models) || [];
  const remembered = last.models && last.models[lab];
  if (models.some((m) => m.id === remembered)) return remembered;
  const model = models.find((m) => m.tier === 'standard') || models[0];
  return model ? model.id : null;
}

function profileFor(profiles, lab, last) {
  const usable = profiles.filter((p) => p.lab === lab);
  const remembered = last.profiles && last.profiles[lab];
  if (usable.some((p) => p.name === remembered)) return remembered;
  const profile = usable.find((p) => p.active) || usable[0];
  return profile ? profile.name : null;
}

// the last pick wherever it still exists; a lab counts only once it has a profile
function startingPick({repos, catalog, profiles}, last) {
  const labs = Object.keys(catalog).filter((lab) => profiles.some((p) => p.lab === lab));
  const repo = repos.some((r) => r.path === last.repo) ? last.repo : (repos[0] ? repos[0].path : null);
  const lab = labs.includes(last.lab) ? last.lab : (labs[0] || null);
  return {repo, lab, model: modelFor(catalog, lab, last), profile: profileFor(profiles, lab, last)};
}

function profileNote(profile) {
  const until = profile.limited_until ? new Date(profile.limited_until * 1000) : null;
  if (until && until > new Date()) {
    const when = until.toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
    return `limited till ${when.toLowerCase()}`;
  }
  return profile.active ? 'active' : '';
}

function startSessions() {
  const area = document.getElementById('session-area');
  const chips = document.getElementById('session-chips');
  const newButton = document.getElementById('session-new');
  const panes = new Map(); // session id -> {el, pane}
  const openWhenLive = new Set();
  let rows = [];
  let restoring = false;
  let saved = null;
  let picker = null; // the open new-session panel, which keeps the keyboard while it is up
  try { saved = JSON.parse(localStorage.getItem(LAYOUT_KEY) || 'null'); } catch (err) { saved = null; }

  const tiles = makeTiles(area, {
    onFocus: (id) => { focusPane(id); renderChips(); },
    onAdd: () => openNewSession(),
    onClose: (id) => closeTile(id),
    onChange: (snapshot) => {
      if (restoring) return;
      localStorage.setItem(LAYOUT_KEY, JSON.stringify({ids: [...panes.keys()], snapshot}));
    },
  });

  // a session going live under the open panel must not take its keys: enter there would reach
  // the agent instead of starting the next session. the panel hands focus back as it closes
  function focusPane(id) {
    const open = panes.get(id);
    if (open && !picker) open.pane.focus();
  }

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
    focusPane(row.id);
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

  // ---- the new-session panel: the board's model-picker shape, repo, lab, model and profile side
  // by side in one centred menu. it opens on the last pick, so enter alone starts the same again

  let loading = false;

  async function openNewSession() {
    if (loading) return;
    loading = true;
    let choices = {repos: [], catalog: {}, profiles: []};
    let failure = '';
    try {
      choices = await loadChoices();
    } catch (err) {
      failure = err.message;
    } finally {
      loading = false;
    }
    const last = loadLast();
    const pick = startingPick(choices, last);
    const note = document.createElement('div');
    note.className = 'session-picker-note';
    const folder = document.createElement('span');
    folder.className = 'session-picker-folder';
    const error = document.createElement('span');
    error.className = 'session-picker-error';
    error.setAttribute('aria-live', 'polite');
    error.textContent = failure;
    note.append(folder, error);
    let menu = null;
    let starting = false;
    const ready = () => Boolean(pick.repo && pick.lab && pick.model && pick.profile) && !starting;

    // a lab change re-picks its model and profile; a space on a lit row unpicks it
    const picked = (key, after = () => {}) => (item, on) => {
      if (starting) return;
      pick[key] = on ? item.id : null;
      after();
      redraw();
    };
    // the picked folder in full sits on top, where a long model list cannot scroll it away
    const sections = () => [{kind: 'node', node: note}, {
      kind: 'columns',
      columns: [{
        label: 'repo',
        multi: false,
        empty: 'no repos yet - add one to a board',
        items: choices.repos.map((repo) => ({
          id: repo.path, label: repo.name, on: repo.path === pick.repo,
        })),
        onPick: picked('repo'),
      }, {
        label: 'lab',
        multi: false,
        items: Object.keys(choices.catalog).map((lab) => {
          const usable = choices.profiles.some((p) => p.lab === lab);
          return {
            id: lab, label: lab, stats: usable ? '' : 'no profile',
            on: lab === pick.lab, unavailable: !usable, hint: `add a profile for ${lab} on the board first`,
          };
        }),
        onPick: picked('lab', () => {
          pick.model = modelFor(choices.catalog, pick.lab, last);
          pick.profile = profileFor(choices.profiles, pick.lab, last);
        }),
      }, {
        label: 'model',
        multi: false,
        empty: 'choose a lab',
        items: (choices.catalog[pick.lab]?.models || []).map((model) => ({
          id: model.id, label: model.label || model.id, stats: model.tier, on: model.id === pick.model,
        })),
        onPick: picked('model'),
      }, {
        label: 'profile',
        multi: false,
        empty: 'choose a lab',
        items: choices.profiles.filter((p) => p.lab === pick.lab).map((p) => ({
          id: p.name, label: p.name, stats: profileNote(p), on: p.name === pick.profile,
        })),
        onPick: picked('profile'),
      }],
    }, {
      kind: 'buttons',
      buttons: [{id: 'session-start', label: 'start', primary: true, enabled: ready(), onClick: start}],
    }];

    function redraw() {
      folder.textContent = pick.repo || '';
      if (menu) menu.refresh(sections());
    }

    async function start() {
      if (!ready()) return;
      starting = true;
      error.textContent = '';
      menu.setButtonEnabled('session-start', false);
      try {
        const body = {...pick};
        const row = await sessionApi('/api/sessions', {method: 'POST', body: JSON.stringify(body)});
        saveLast(body, last);
        openWhenLive.add(row.id);
        menu.close();
        refresh();
      } catch (err) {
        error.textContent = err.message;
        starting = false;
        menu.setButtonEnabled('session-start', ready());
      }
    }

    // enter on the panel itself starts; on a row, menu.js already presses start for us
    const onEnter = (event) => {
      if (!['Enter', 'NumpadEnter'].includes(event.code) || document.activeElement !== menu.el) return;
      event.preventDefault();
      start();
    };
    menu = new Menu({
      title: 'new session',
      persistent: true,
      sections: sections(),
      onDismiss: () => {
        document.removeEventListener('keydown', onEnter);
        picker = null;
        focusPane(tiles.tree.focused());
      },
    });
    folder.textContent = pick.repo || '';
    // anchored on the button, so a second click on it shuts the panel; the css centres it
    menu.openAt(newButton);
    if (!menu.el) return;
    picker = menu;
    menu.el.classList.add('menu-centered', 'session-picker');
    document.addEventListener('keydown', onEnter);
  }

  newButton.addEventListener('click', () => openNewSession());

  refresh();
  setInterval(refresh, POLL_MS);
  return {tiles, panes, refresh, openTile};
}

if (document.getElementById('session-area')) window.sessions = startSessions();

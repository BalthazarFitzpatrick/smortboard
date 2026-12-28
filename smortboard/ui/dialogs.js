// everything that opens in front of the page. a dialog is {kind, ...}; rows of choices share one form

const lab = name => board.labs.find(l => l.name === name) || {models: []};
const readyLabs = () => board.labs.filter(l => l.ready).map(l => l.name);
const model = (labName, id) => lab(labName).models.find(m => m.id === id) || {efforts: []};
const MODES = ['plan', 'edit', 'review'];
const SAID = {
  merge: {ask: 'a finished card waits for your yes before it is merged.', free: 'finished cards merge by themselves, never into main. the frame pulses.'},
  limit: {wait: 'the session pauses until the window resets.', 'ask me': 'the session asks before it uses another account.', switch: 'it moves to your next account of the same lab by itself.'},
  cap: {none: 'no cap.'}, many: {},
};
const SAID_CAP = 'the card stops there and asks. only labs that report a cost count, codex does not.';

// [name, label, choices, how a choice reads]
function rows() {
  const v = pop.values, efforts = () => ['effort', 'effort', model(v.lab, v.model).efforts, x => x];
  const models = ['model', 'model', lab(v.lab).models.map(m => m.id), id => model(v.lab, id).label];
  if (pop.kind === 'settings') return [
    ['merge', `${project().name}: merging`, ['ask', 'free'], x => x],
    ['limit', 'when a limit is hit', board.choices.limit, x => x],
    ['cap', 'spend cap per card', board.choices.cap, x => x],
    ['many', 'sessions at once', board.choices.many, x => x]];
  const mode = ['mode', 'mode', MODES, x => x];
  const some = pop.kind === 'adjust' ? [models, efforts(), mode]
    : [['lab', 'lab', readyLabs(), x => x], models, efforts(), mode, ['role', 'role', board.roles, x => x]];
  return some.filter(row => row[2].length);
}

function openPop(next) {
  pop = next;
  typing = false;
  veil._html = null;
  redrawPop();
  $('[autofocus]', veil)?.focus();
}
function closePop() {
  pop = null;
  veil._html = null;
  veil.replaceChildren();
  veil.hidden = true;
  place();
  drawFoot();
}

const frame = (title, body, acts, wide) => `<div class="pop ${wide ? 'wide' : ''}" role="dialog" aria-modal="true" aria-label="${esc(title.replace(/<.*/, ''))}"><h2>${title}</h2>${body}<div class="acts">${acts}</div></div>`;
const yes = text => `<button class="toggle prime" data-pop="yes">enter: ${text}</button>`;
const no = '<button class="toggle" data-pop="no">esc: close</button>';

function choices() {
  return rows().map(([name, label, options, reads], r) => {
    const value = pop.values[name], said = SAID[name]?.[value] || (name === 'cap' ? SAID_CAP : '');
    return `<div class="opt ${r === pop.row ? 'on' : ''}"><span>${esc(label)}</span><div>${options.map(x => `<button class="toggle ${x === value ? 'on' : ''}" data-row="${r}" data-value="${esc(x)}">${esc(reads(x))}</button>`).join('')}${pop.kind === 'settings' && said ? `<p>${said}</p>` : ''}</div></div>`;
  }).join('');
}

const DRAW = {
  settings: () => frame('settings', `<hr>${choices()}<hr><div class="dim">accounts</div><div class="accountlist">${board.accounts.map(a => `${sign(a.lab)}<span>${esc(a.name)}${a.active ? ' <span class="dim">in use</span>' : ''}</span><div>${a.windows.map(w => meter(w) + `<span class="dim">resets ${clock(w.resets_at)}</span>`).join('') || '<span class="dim">limits show after its first turn</span>'}</div>`).join('')}</div><p class="dim">add one with <span class="cream">smortboard accounts add</span></p>${(pop.checks || []).filter(c => !c.ok).map(c => `<div style="color:var(--vanilla)">${esc(c.fix)}</div>`).join('')}`, no + '<span class="dim">↑ ↓ row, ← → choice, applies at once</span>', true),
  hire: () => frame(`hire an agent into ${esc(session().name)}`, `<div class="dim">it joins the same container and reads the transcript first</div><hr>${choices()}`, yes('hire') + no),
  adjust: () => frame(`adjust ${esc(pop.agent.name)}`, `<div class="dim">starts with its next turn. for another lab, hire a new agent.</div><hr>${choices()}`, yes('apply') + no),
  talk: () => frame(`who talks to whom <span class="dim">in ${esc(session().name)}</span>`, `<hr>${talkMap(session())}`, no, true),
  confirm: () => frame(esc(pop.title), `<hr><div class="pre">${pop.body}</div>`, yes(pop.word) + no),
  card: () => cardPop(cardById(project(), pop.id)),
  write: () => frame(pop.id ? 'change the card' : `a new card for ${esc(project().name)}`, `<label>what should be done<input class="field" name="title" maxlength="200" autofocus value="${esc(pop.title)}"></label><label>what matters: why, limits, when it is done<textarea class="field" name="body">${esc(pop.body)}</textarea></label>`, '<button class="toggle prime" data-pop="yes">ctrl enter: save</button>' + no, true),
  project: () => frame('add a project', `<div class="dim">pick a git repo on this computer</div><div class="dim pre">${esc(pop.here || '')}</div><div class="folders">${(pop.folders || []).map(f => `<button class="plain" data-folder="${esc(f.path)}" data-repo="${f.repo ? 1 : ''}"><span>${esc(f.name)}</span><span class="dim">${f.repo ? 'git repo' : ''}</span></button>`).join('')}</div>`, no, true),
  look: () => frame(`add ${esc(pop.found.name)}`, `<div class="dim pre">${esc(pop.found.path)}</div><label>name<input class="field" name="name" autofocus value="${esc(pop.found.name)}"></label><label>work starts from and goes back to this branch<input class="field" name="base" value="${esc(pop.found.base)}"></label><label>the command that proves it works, run on a fresh checkout<input class="field" name="test_command" value="${esc(pop.found.test_command || '')}" placeholder="none: only the reviewer checks"></label>`, yes('add') + no),
};

function cardPop(card) {
  if (!card) return frame('this card is gone', '', no);
  const s = sessionOf(project(), card.id), idle = card.status === 'to do';
  const steps = s?.steps.length ? `<hr><div class="dim">${doneSteps(s)} of ${s.steps.length} steps</div><div class="steps">${s.steps.map(step => `<span class="dot ${step.state ? 'full' : ''}" style="--c:var(${['--todo', '--doing', '--accepted'][step.state]})"></span><span class="${step.state === 2 ? 'dim' : 'cream'}">${esc(step.text)}</span>`).join('')}</div>` : '';
  const facts = [s && `session ${esc(s.name)}: ${s.agents.map(a => `${esc(a.name)} ${esc(a.label)}`).join(', ')}`, card.branch && `branch ${esc(card.branch)}`, card.pr_url && linked(card.pr_url)].filter(Boolean);
  const acts = yes('its session') + (card.status === 'checking' ? '<button class="toggle" data-do="KeyA">a: accept</button>' : '') + (idle ? '<button class="toggle" data-do="KeyE">e: change</button><button class="toggle" data-do="Delete">del: remove</button>' : /accepted|rejected/.test(card.status) ? '' : '<button class="toggle" data-do="KeyX">x: reject</button>') + no;
  return frame(esc(card.title), `<div style="color:${laneColor(card.status)}">${card.status}</div><hr><div class="pre">${linked(card.body) || '<span class="dim">no more than the title</span>'}</div>${steps}${facts.length ? `<hr>${facts.map(f => `<div class="dim">${f}</div>`).join('')}` : ''}`, acts);
}

function redrawPop() {
  if (!pop) return;
  // a form someone writes in is drawn once, or a change elsewhere would eat the text
  const form = pop.kind === 'write' || pop.kind === 'look';
  if (form && veil._html) return;
  const list = $('.folders', veil)?.scrollTop;
  put(veil, DRAW[pop.kind]());
  veil.hidden = false;
  if (list && pop.kind === 'project') $('.folders', veil).scrollTop = list;
}

function openSettings() {
  openPop({kind: 'settings', row: 0, values: {merge: project().merge, ...board.settings}});
  call('GET', '/checks').then(checks => { if (pop?.kind === 'settings') { pop.checks = checks; redrawPop(); } }, () => {});
}
function openHire(values = {}) {
  const name = values.lab || readyLabs().at(-1);
  if (!name) return flash('there is no lab account yet: smortboard accounts add');
  const first = lab(name).models[0];
  openPop({kind: 'hire', row: 0, values: {lab: name, model: first.id, effort: first.effort, mode: 'edit', role: 'builder', ...values}});
}
const openAdjust = agent => openPop({kind: 'adjust', row: 0, agent, values: {lab: agent.lab, model: agent.model, effort: agent.effort, mode: agent.mode}});
const openCardPop = card => card && openPop({kind: 'card', id: card.id});
const openWrite = card => openPop({kind: 'write', id: card?.id, title: card?.title || '', body: card?.body || ''});
const ask = (title, body, word, run) => openPop({kind: 'confirm', title, body: esc(body), word, run});

async function openFolders(under) {
  try {
    const found = await call('GET', '/folders' + (under ? `?under=${encodeURIComponent(under)}` : ''));
    const up = found.parent ? [{name: '..', path: found.parent, repo: false}] : [];
    openPop({kind: 'project', here: found.here, folders: [...up, ...found.folders]});
    $('.folders button', veil)?.focus();
  } catch (error) { flash(error.message); }
}
async function openLook(path) {
  try {
    openPop({kind: 'look', found: await call('GET', `/look?path=${encodeURIComponent(path)}`)});
  } catch (error) { flash(error.message); }
}

function pick(r, value) {
  const [name] = rows()[r], v = pop.values;
  pop.row = r;
  v[name] = value;
  if (pop.kind === 'settings') {
    if (name === 'merge') act('PATCH', `/projects/${project().id}`, {merge: value});
    else act('POST', '/settings', {key: name, value});
  }
  if (name === 'lab') v.model = lab(value).models[0].id;
  if (name === 'lab' || name === 'model') {
    const m = model(v.lab, v.model);
    if (!m.efforts.includes(v.effort)) v.effort = m.effort;
  }
  redrawPop();
}

const field = name => $(`[name=${name}]`, veil).value.trim();
async function confirmPop() {
  const p = pop, v = p.values;
  if (p.kind === 'hire') {
    closePop();
    // an effort is a word of its own, so a model without levels sends an empty one
    command('hire', v.lab, v.model, v.effort || '', v.mode, v.role);
  } else if (p.kind === 'adjust') {
    closePop();
    if (v.model !== p.agent.model) await command('model', p.agent.name, v.model);
    if (v.effort && v.effort !== p.agent.effort) await command('effort', p.agent.name, v.effort);
    if (v.mode !== p.agent.mode) await command('mode', p.agent.name, v.mode);
  } else if (p.kind === 'confirm') {
    closePop();
    p.run();
  } else if (p.kind === 'card') {
    closePop();
    openCardSession(cardById(project(), p.id));
  } else if (p.kind === 'write') {
    const body = {title: field('title'), body: field('body')};
    if (!body.title) return $('[name=title]', veil).focus();
    const saved = await (p.id ? act('PATCH', `/cards/${p.id}`, body) : act('POST', `/projects/${project().id}/cards`, body));
    // a refusal keeps the dialog, and the text in it
    if (!saved) return;
    Object.assign(look(), {card: saved.id, focus: 'card:' + saved.id, board: true});
    closePop();
    drawAll();
  } else if (p.kind === 'look') {
    const added = await act('POST', '/projects', {path: p.found.path, name: field('name'), base: field('base'), test_command: field('test_command')});
    if (!added) return;
    cur = board.projects.findIndex(x => x.id === added.id);
    floors.setOverview(false);
    look().board = true;
    closePop();
    drawAll();
  } else closePop();
}

function popKey(evt) {
  const code = evt.code, inField = /^(INPUT|TEXTAREA)$/.test(document.activeElement?.tagName);
  const eat = () => evt.preventDefault();
  if (code === 'Escape') { eat(); return closePop(); }
  if (code === 'Enter' && (pop.kind !== 'write' || evt.ctrlKey || evt.metaKey)) {
    if (pop.kind === 'project') return;
    eat();
    return confirmPop();
  }
  if (inField || evt.ctrlKey || evt.metaKey || evt.altKey) return;
  if (pop.kind === 'talk' && code === 'KeyV') return closePop();
  if (pop.kind === 'card' && /^(KeyA|KeyE|KeyX|Delete|Backspace)$/.test(code)) { eat(); return cardKey(code, cardById(project(), pop.id)); }
  if (pop.kind === 'project') {
    const list = [...veil.querySelectorAll('.folders button')], i = list.indexOf(document.activeElement);
    const step = {ArrowUp: -1, ArrowDown: 1}[code];
    if (step) { eat(); list[Math.max(0, Math.min(list.length - 1, i + step))]?.focus(); }
    return;
  }
  if (!pop.values || !code.startsWith('Arrow')) return;
  eat();
  const all = rows(), d = code === 'ArrowUp' || code === 'ArrowLeft' ? -1 : 1;
  if (code === 'ArrowUp' || code === 'ArrowDown') { pop.row = (pop.row + d + all.length) % all.length; return redrawPop(); }
  const [name, , options] = all[pop.row], at = options.indexOf(pop.values[name]);
  pick(pop.row, options[(at + d + options.length) % options.length]);
}

// what a card can go through, from the board, its session or its details
function cardKey(code, card) {
  if (!card) return false;
  if (code === 'KeyA' && card.status === 'checking') {
    const where = card.pr_url ? `${card.pr_url}\nis merged into ${project().base}, at the commit that was tested and reviewed.` : `the work stays on branch ${card.branch}. merging it is up to you.`;
    ask(`accept: ${card.title}`, `${where}\nits container is removed.`, 'accept', () => act('POST', `/cards/${card.id}/accept`));
  } else if (code === 'KeyX' && !/accepted|rejected/.test(card.status)) {
    ask(`reject: ${card.title}`, 'its pull request is closed and its container removed. the branch stays.', 'reject', () => act('POST', `/cards/${card.id}/reject`));
  } else if (code === 'KeyE' && card.status === 'to do') openWrite(card);
  else if ((code === 'Delete' || code === 'Backspace') && card.status === 'to do') {
    ask(`remove: ${card.title}`, 'nothing was built for it yet, so nothing else is lost.', 'remove', () => act('DELETE', `/cards/${card.id}`));
  } else return false;
  return true;
}

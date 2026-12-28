// everything that opens in front of the page. a dialog is {kind, ...}; rows of choices share one form

const lab = name => board.labs.find(l => l.name === name) || {models: []};
const readyLabs = () => board.labs.filter(l => l.ready).map(l => l.name);
const model = (labName, id) => lab(labName).models.find(m => m.id === id) || {efforts: []};
const JOBS = {builds: 'builds', both: 'plans and reviews', plans: 'plans', reviews: 'reviews'};
const LEVELS = {
  planning: {low: 'the builder starts at once', medium: 'the builder plans, the others object', high: 'everyone proposes blind, then they argue'},
  reviewing: {low: 'one agent, real bugs only', medium: 'everyone who reviews', high: 'everyone, and they try to break it'},
};
const AS_IS = 'as it is';
const teamLine = t => `${t.agents.map(a => a.label).join(', ')}. planning ${t.planning}, review ${t.reviewing}`;
const SAID = {
  merge: {ask: 'a finished card waits for your yes before it is merged.', free: 'finished cards merge by themselves, never into main. the frame pulses.'},
  limit: {wait: 'the session pauses until the window resets.', 'ask me': 'the session asks before it uses another account.', switch: 'it moves to your next account of the same lab by itself.'},
  many: {}, ...LEVELS,
};

// [name, label, choices, how a choice reads]
function rows() {
  const v = pop.values, efforts = () => ['effort', 'effort', model(v.lab, v.model).efforts, x => x];
  const models = ['model', 'model', lab(v.lab).models.map(m => m.id), id => model(v.lab, id).label];
  if (pop.kind === 'settings') return [
    ['merge', `${project().name}: merging`, ['ask', 'free'], x => x],
    ['team', 'team for a new card', board.teams.map(t => t.name), x => x],
    ['limit', 'when a limit is hit', board.choices.limit, x => x],
    ['many', 'sessions at once', board.choices.many, x => x]];
  if (pop.kind === 'kit') return kitRows().map(x => [x.key, x.name, x.fixed ? ['off'] : ['on', 'off'], y => y]);
  if (pop.kind === 'team') return [
    ['team', 'team', [AS_IS, ...board.teams.map(t => t.name)], x => x],
    ...(session().phase === 'new' && session().card_id ? [['planning', 'planning', Object.keys(LEVELS.planning), x => x]] : []),
    ...(session().card_id ? [['reviewing', 'review', Object.keys(LEVELS.reviewing), x => x]] : [])];
  // someone always builds, so the builder's job only changes when another agent takes it over
  const jobs = pop.kind === 'hire' ? ['both', 'plans', 'reviews'] : pop.agent.job === 'builds' ? [] : Object.keys(JOBS);
  const job = ['job', 'job', jobs, x => JOBS[x]];
  const some = pop.kind === 'adjust' ? [models, efforts(), job] : [['lab', 'lab', readyLabs(), x => x], models, efforts(), job];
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

// a form someone writes in, and those among them where enter makes a new line
const FORM = /^(write|look|name|plantext|plancard)$/, LONG = /^(write|plantext|plancard)$/;
const frame = (title, body, acts, wide) => `<div class="pop ${wide ? 'wide' : ''}" role="dialog" aria-modal="true" aria-label="${esc(title.replace(/<.*/, ''))}"><h2>${title}</h2>${body}<div class="acts">${acts}</div></div>`;
const yes = text => `<button class="toggle prime" data-pop="yes">enter: ${text}</button>`;
const saveLong = '<button class="toggle prime" data-pop="yes">ctrl enter: save</button>';
const no = '<button class="toggle" data-pop="no">esc: close</button>';

function teamSaid(name) {
  const found = board.teams.find(t => t.name === name), agents = found?.agents || session().agents;
  return agents.map(a => `${sign(a.lab)} ${esc(a.label)}${a.effort ? ', ' + a.effort : ''}, ${JOBS[a.job]}`).join('<br>');
}

const kitRows = () => ['servers', 'hooks', 'skills'].flatMap(part => pop.found[part].map((x, i) => ({...x, part: i ? '' : part})));
const PARTS = {servers: 'mcp servers, for every agent', hooks: 'hooks', skills: 'skills'};
function kitLine(x) {
  const from = x.fixed ? 'off in the file' : x.source;
  return esc([x.about, from].filter(Boolean).join(' · '));
}

function choices() {
  const lines = pop.kind === 'kit' ? kitRows() : [];
  return rows().map(([name, label, options, reads], r) => {
    const value = pop.values[name], line = lines[r], said = line ? kitLine(line) : name === 'team' ? teamSaid(value) : SAID[name]?.[value];
    return `${line?.part ? `<div class="dim">${PARTS[line.part]}</div>` : ''}<div class="opt ${r === pop.row ? 'on' : ''}"><span>${esc(label)}</span><div>${options.map(x => `<button class="toggle ${x === value ? 'on' : ''}" data-row="${r}" data-value="${esc(x)}">${esc(reads(x))}</button>`).join('')}${/settings|team|kit/.test(pop.kind) && said ? `<p>${said}</p>` : ''}</div></div>`;
  }).join('');
}

const DRAW = {
  settings: () => frame('settings', `<hr>${choices()}<hr><div class="dim">accounts</div><div class="accountlist">${board.accounts.map(a => `${sign(a.lab)}<span>${esc(a.name)}${a.active ? ' <span class="dim">in use</span>' : ''}</span><div>${a.windows.map(w => meter(w) + `<span class="dim">resets ${clock(w.resets_at)}</span>`).join('') || '<span class="dim">limits show after its first turn</span>'}</div>`).join('')}</div><p class="dim">add one with <span class="cream">smortboard accounts add</span></p>${(pop.checks || []).filter(c => !c.ok).map(c => `<div style="color:var(--vanilla)">${esc(c.fix)}</div>`).join('')}`, '<button class="toggle" data-do="KeyK">k: servers, skills and hooks</button>' + no + '<span class="dim">↑ ↓ row, ← → choice, applies at once</span>', true),
  kit: () => frame('what every agent gets', `<div class="dim">for every project. to add or change something, edit <span class="cream pre">${esc(pop.found.file)}</span> or .smortboard/kit.toml in the repo</div>${pop.found.problems.map(x => `<div style="color:var(--vanilla)">${esc(x)}</div>`).join('')}<hr>${choices()}`, no + '<span class="dim">↑ ↓ row, ← → on or off, from the next turn</span>', true),
  hire: () => frame(`hire an agent into ${esc(session().name)}`, `<div class="dim">it joins the same container and reads the transcript first</div><hr>${choices()}`, yes('hire') + no),
  adjust: () => frame(`adjust ${esc(pop.agent.name)}`, `<div class="dim">starts with its next turn. for another lab, hire a new agent.</div><hr>${choices()}`, yes('apply') + no),
  team: () => frame(`the team of ${esc(session().name)}`, `<div class="dim">change one agent with e, then save them as a team of your own</div><hr>${choices()}`, yes('apply') + '<button class="toggle" data-do="KeyS">s: save as a team</button>' + (ownTeam() ? '<button class="toggle" data-do="Delete">del: forget it</button>' : '') + no, true),
  name: () => frame('save these agents as a team', `<label>its name, for every project<input class="field" name="name" maxlength="24" autofocus placeholder="small letters, digits and dashes"></label>`, yes('save') + no),
  talk: () => frame(`who talks to whom <span class="dim">in ${esc(session().name)}</span>`, `<hr>${talkMap(session())}`, no, true),
  confirm: () => frame(esc(pop.title), `<hr><div class="pre">${pop.body}</div>`, yes(pop.word) + no),
  card: () => cardPop(cardById(project(), pop.id)),
  write: () => frame(pop.id ? 'change the card' : `a new card for ${esc(project().name)}`, `<label>what should be done<input class="field" name="title" maxlength="200" autofocus value="${esc(pop.title)}"></label><label>what matters: why, limits, when it is done<textarea class="field" name="body">${esc(pop.body)}</textarea></label>`, saveLong + no, true),
  plantext: () => frame('the plan', `<label>the goal, what is decided and why, what is open. the cards have their own place<textarea class="field tall" name="text" autofocus>${esc(pop.text)}</textarea></label>`, saveLong + no, true),
  plancard: () => frame(`a card of the plan <span class="dim">${esc(pop.card.key)}</span>`, `<label>what will be there when it is done<input class="field" name="title" maxlength="200" autofocus value="${esc(pop.card.title)}"></label><label>why, what is in, what is not, and when it is done<textarea class="field" name="body">${esc(pop.card.body)}</textarea></label><label>starts after these are merged${pop.others.length ? `, out of ${esc(pop.others.join(', '))}` : ''}<input class="field" name="after" value="${esc(pop.card.after.join(', '))}"></label>`, saveLong + '<span class="dim">it is on the board once you approve the plan</span>' + no, true),
  approve: () => approvePop(project().plan),
  project: () => frame('add a project', `<div class="dim">pick a git repo on this computer</div><div class="dim pre">${esc(pop.here || '')}</div><div class="folders">${(pop.folders || []).map(f => `<button class="plain" data-folder="${esc(f.path)}" data-repo="${f.repo ? 1 : ''}"><span>${esc(f.name)}</span><span class="dim">${f.repo ? 'git repo' : ''}</span></button>`).join('')}</div>`, no, true),
  look: () => frame(`add ${esc(pop.found.name)}`, `<div class="dim pre">${esc(pop.found.path)}</div><label>name<input class="field" name="name" autofocus value="${esc(pop.found.name)}"></label><label>work starts from and goes back to this branch<input class="field" name="base" value="${esc(pop.found.base)}"></label><label>the command that proves it works, run on a fresh checkout<input class="field" name="test_command" value="${esc(pop.found.test_command || '')}" placeholder="none: only the reviewer checks"></label>`, yes('add') + no),
};

const WHAT = {new: '--cream', changed: '--vanilla', dropped: '--rejected'};
function approvePop(plan) {
  const list = plan.difference.map(x => `<span style="color:var(${WHAT[x.what]})">${x.what}</span><span>${esc(x.title)}</span>`).join('');
  return frame('approve the plan', `<div class="dim">cards that have started stay as they are</div><hr>${list ? `<div class="changes">${list}</div>` : 'the board already says the same.'}`, yes('put it on the board') + '<button class="toggle" data-do="KeyS">s: and start</button>' + no + '<span class="dim">a card that waits for another starts once that one is merged</span>');
}
async function approve(startNow) {
  const done = await act('POST', `/projects/${project().id}/approve`, {number: project().plan.number, start: startNow});
  if (!done) return;
  Object.assign(look(), {board: true, session: false});
  closePop();
  drawAll();
}
async function openPlan() {
  const s = await act('POST', `/projects/${project().id}/plan`);
  if (!s) return;
  look().board = false;
  showSession(s.id);
  drawAll();
}
// the board's card for a planned one, once it has started and the plan cannot change it any more
function begun(p, planKey) {
  const card = p.cards.find(x => x.plan_key === planKey), s = card && sessionOf(p, card.id);
  return card && (card.status !== 'to do' || /queued|working/.test(s?.state)) ? card : null;
}
// what is picked in the plan: its text or one of its cards
function editPlan() {
  const plan = project().plan, card = plan.cards.find(x => 'pc:' + x.key === look().focus);
  if (!card) return openPop({kind: 'plantext', base: plan.number, text: plan.text});
  const real = begun(project(), card.key);
  if (real) return openCardPop(real);
  openPop({kind: 'plancard', base: plan.number, card, others: plan.cards.map(x => x.key).filter(k => k !== card.key)});
}
function dropPlanned() {
  const plan = project().plan, card = plan.cards.find(x => 'pc:' + x.key === look().focus);
  if (card && !begun(project(), card.key)) ask(`drop from the plan: ${card.title}`, 'the board changes once you approve the plan.', 'drop it', () => changePlan(plan.number, {drop: card.key}));
}
async function changePlan(base, change) {
  const saved = await act('PATCH', `/projects/${project().id}/plan`, {base, ...change});
  if (saved?.lost.length) flash(`a partner changed the same part at once. yours stays, the talk shows what is not in it: ${saved.lost.join(' / ').slice(0, 200)}`);
  return saved;
}

function cardPop(card) {
  if (!card) return frame('this card is gone', '', no);
  const s = sessionOf(project(), card.id), idle = card.status === 'to do';
  const steps = s?.steps.length ? '<hr>' + stepsView(s) : '';
  const facts = [s && `session ${esc(s.name)}: ${s.agents.map(a => `${esc(a.name)} ${esc(a.label)}`).join(', ')}`, card.branch && `branch ${esc(card.branch)}`, card.pr_url && linked(card.pr_url)].filter(Boolean);
  const acts = yes('its session') + (card.status === 'checking' ? '<button class="toggle" data-do="KeyA">a: accept</button>' : '') + (idle ? '<button class="toggle" data-do="KeyE">e: change</button><button class="toggle" data-do="Delete">del: remove</button>' : /accepted|rejected/.test(card.status) ? '' : '<button class="toggle" data-do="KeyX">x: reject</button>') + no;
  return frame(esc(card.title), `<div style="color:${laneColor(card.status)}">${card.status}</div><hr><div class="pre">${linked(card.body) || '<span class="dim">no more than the title</span>'}</div>${steps}${facts.length ? `<hr>${facts.map(f => `<div class="dim">${f}</div>`).join('')}` : ''}`, acts);
}

function redrawPop() {
  if (!pop) return;
  // a form someone writes in is drawn once, or a change elsewhere would eat the text
  if (FORM.test(pop.kind) && veil._html) return;
  const list = $('.folders', veil)?.scrollTop, far = $('.pop', veil)?.scrollTop;
  put(veil, DRAW[pop.kind]());
  veil.hidden = false;
  if (list && pop.kind === 'project') $('.folders', veil).scrollTop = list;
  if (pop.kind === 'kit') {
    $('.pop', veil).scrollTop = far || 0;
    $('.opt.on', veil)?.scrollIntoView({block: 'nearest'});
  }
}

function openSettings() {
  openPop({kind: 'settings', row: 0, values: {merge: project().merge, ...board.settings}});
  call('GET', '/checks').then(checks => { if (pop?.kind === 'settings') { pop.checks = checks; redrawPop(); } }, () => {});
}
async function openKit() {
  try {
    const found = await call('GET', `/projects/${project().id}/kit`);
    const all = [...found.servers, ...found.hooks, ...found.skills];
    openPop({kind: 'kit', row: 0, found, values: Object.fromEntries(all.map(x => [x.key, x.on ? 'on' : 'off']))});
  } catch (error) { flash(error.message); }
}
function openHire(values = {}) {
  const name = values.lab || readyLabs().at(-1);
  if (!name) return flash('there is no lab account yet: smortboard accounts add');
  const first = lab(name).models[0];
  openPop({kind: 'hire', row: 0, values: {lab: name, model: first.id, effort: first.effort, job: 'both', ...values}});
}
const openAdjust = agent => openPop({kind: 'adjust', row: 0, agent, values: {lab: agent.lab, model: agent.model, effort: agent.effort, job: agent.job}});
const openTeam = s => openPop({kind: 'team', row: 0, values: {team: AS_IS, planning: s.planning, reviewing: s.reviewing}});
const ownTeam = () => pop.values.team !== AS_IS && board.teams.find(t => t.name === pop.values.team)?.own;
// s and del in the team dialog
async function teamKey(code) {
  if (code === 'KeyS') {
    // what is saved is the session's team, so the choices made here have to be in it first
    const {team, planning, reviewing} = pop.values, s = session();
    const same = team === AS_IS && planning === s.planning && reviewing === s.reviewing;
    if (same || await applyTeam(pop.values)) openPop({kind: 'name'});
    return;
  }
  const name = pop.values.team;
  if (ownTeam()) ask(`forget the team ${name}`, 'sessions that use it keep their agents.', 'forget it', () => act('DELETE', `/teams/${name}`));
}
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
  if (pop.kind === 'kit') act('POST', '/kit', {key: name, on: value === 'on'});
  if (pop.kind === 'team' && name === 'team') {
    const {planning, reviewing} = board.teams.find(t => t.name === value) || session();
    Object.assign(v, {planning, reviewing});
  }
  if (name === 'lab') v.model = lab(value).models[0].id;
  if (name === 'lab' || name === 'model') {
    const m = model(v.lab, v.model);
    if (!m.efforts.includes(v.effort)) v.effort = m.effort;
  }
  redrawPop();
}

async function applyTeam(v) {
  const s = session(), card = s.card_id, fresh = s.phase === 'new';
  if (v.team !== AS_IS && !await command('team', v.team)) return false;
  if (card && fresh && v.planning !== session().planning && !await command('plan', v.planning)) return false;
  if (card && v.reviewing !== session().reviewing && !await command('review', v.reviewing)) return false;
  return true;
}
const field = name => $(`[name=${name}]`, veil).value.trim();
async function confirmPop() {
  const p = pop, v = p.values;
  if (p.kind === 'hire') {
    closePop();
    // an effort is a word of its own, so a model without levels sends an empty one
    command('hire', v.lab, v.model, v.effort || '', v.job);
  } else if (p.kind === 'adjust') {
    closePop();
    if (v.model !== p.agent.model) await command('model', p.agent.name, v.model);
    if (v.effort && v.effort !== p.agent.effort) await command('effort', p.agent.name, v.effort);
    if (v.job !== p.agent.job) await command('job', p.agent.name, v.job);
  } else if (p.kind === 'team') {
    closePop();
    await applyTeam(v);
  } else if (p.kind === 'name') {
    if (await command('save', field('name'))) closePop();
  } else if (p.kind === 'confirm') {
    closePop();
    p.run();
  } else if (p.kind === 'card') {
    closePop();
    openCardSession(cardById(project(), p.id));
  } else if (p.kind === 'approve') approve(false);
  else if (p.kind === 'plantext') {
    if (await changePlan(p.base, {text: field('text')})) closePop();
  } else if (p.kind === 'plancard') {
    const after = field('after').split(/[\s,]+/).filter(Boolean);
    if (await changePlan(p.base, {card: {key: p.card.key, title: field('title'), body: field('body'), after}})) closePop();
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
  if (code === 'Enter' && (!LONG.test(pop.kind) || evt.ctrlKey || evt.metaKey)) {
    if (pop.kind === 'project') return;
    eat();
    return confirmPop();
  }
  if (inField || evt.ctrlKey || evt.metaKey || evt.altKey) return;
  if (pop.kind === 'talk' && code === 'KeyV') return closePop();
  if (pop.kind === 'approve' && code === 'KeyS') { eat(); return approve(true); }
  if (pop.kind === 'settings' && code === 'KeyK') { eat(); return openKit(); }
  if (pop.kind === 'team' && /^(KeyS|Delete|Backspace)$/.test(code)) { eat(); return teamKey(code); }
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
    const late = project().cards.filter(x => x.status === 'to do' && x.waits_for.includes(card.id)).map(x => x.title);
    ask(`reject: ${card.title}`, 'its pull request is closed and its container removed. the branch stays.' + (late.length ? `\nthese wait for it and will not start by themselves: ${late.join(', ')}. change the plan with l.` : ''), 'reject', () => act('POST', `/cards/${card.id}/reject`));
  } else if (code === 'KeyE' && card.status === 'to do') openWrite(card);
  else if ((code === 'Delete' || code === 'Backspace') && card.status === 'to do') {
    ask(`remove: ${card.title}`, 'nothing was built for it yet, so nothing else is lost.', 'remove', () => act('DELETE', `/cards/${card.id}`));
  } else return false;
  return true;
}

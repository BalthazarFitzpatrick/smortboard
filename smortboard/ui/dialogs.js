// everything that opens in front of the page. a dialog is {kind, ...}; rows of choices share one form

const lab = name => board.labs.find(l => l.name === name) || {models: []};
const readyLabs = () => board.labs.filter(l => l.ready).map(l => l.name);
const model = (labName, id) => lab(labName).models.find(m => m.id === id) || {efforts: []};
const JOBS = {builds: 'builds', 'builds-plans': 'builds and plans', both: 'plans and reviews', plans: 'plans', reviews: 'reviews'};
const buildsHere = a => a.job.startsWith('builds'), plansHere = a => /plans|both/.test(a.job);
// the job it has instead once it does, or does not, take part in plan mode
const FLIP = {builds: 'builds-plans', 'builds-plans': 'builds', both: 'reviews', plans: 'reviews', reviews: 'both'};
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
    ...board.accounts.map(a => [`account ${a.lab} ${a.name}`, `${a.lab} ${a.name}`, []]),
    ['add', 'add an account', []],
    ['merge', `${project().name}: merging`, ['ask', 'free'], x => x],
    ['base', `${project().name}: works from`, []],
    ['team', 'team for a new card', board.teams.map(t => t.name), x => x],
    ['limit', 'when a limit is hit', board.choices.limit, x => x],
    ['many', 'sessions at once', board.choices.many, x => x],
    ['kit', 'servers, skills and hooks', []]];
  if (pop.kind === 'kit') return kitRows().map(x => [x.key, x.name, x.fixed ? ['off'] : ['on', 'off'], y => y]);
  if (pop.kind === 'team') return [
    ['team', 'team', [AS_IS, ...board.teams.map(t => t.name)], x => x],
    ...(session().phase === 'new' && session().card_id ? [['planning', 'planning', Object.keys(LEVELS.planning), x => x]] : []),
    ...(session().card_id || v.team !== AS_IS ? [] : session().agents.map(a => [`plans ${a.name}`, `${a.name} in plan mode`, ['plans', 'does not'], x => x])),
    ...(session().card_id ? [['reviewing', 'review', Object.keys(LEVELS.reviewing), x => x]] : [])];
  if (pop.kind === 'model') return [['lab', 'lab', readyLabs(), x => x], models, efforts()].filter(row => row[2].length);
  return [['lab', 'lab', readyLabs(), x => x], models, efforts(), ['job', 'job', ['both', 'plans', 'reviews'], x => JOBS[x]]].filter(row => row[2].length);
}

function openPop(next) {
  pop = next;
  typing = false;
  veil._html = null;
  redrawPop();
  // the line behind must not keep the keys
  document.activeElement?.blur();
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
const FORM = /^(write|look|name|title|called|base|account)$/, LONG = /^write$/;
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
    if (pop.kind === 'settings' && !options.length) return `<button class="plain opt ${r === pop.row ? 'on' : ''}" data-press="${r}"><span>${esc(label)}</span><div>${settingSaid(name)}</div></button>`;
    return `${line?.part ? `<div class="dim">${PARTS[line.part]}</div>` : ''}<div class="opt ${r === pop.row ? 'on' : ''}"><span>${esc(label)}</span><div>${options.map(x => `<button class="toggle ${x === value ? 'on' : ''}" data-row="${r}" data-value="${esc(x)}">${esc(reads(x))}</button>`).join('')}${/settings|team|kit/.test(pop.kind) && said ? `<p>${said}</p>` : ''}</div></div>`;
  }).join('');
}

const DRAW = {
  settings: () => frame('settings', `<hr>${choices()}${(pop.checks || []).filter(c => !c.ok).map(c => `<div style="color:var(--vanilla)">${esc(c.fix)}</div>`).join('')}`, '' + no + '<span class="dim">↑ ↓ row, ← → choice, applies at once. enter on the others</span>', true),
  kit: () => frame('what every agent gets', `<div class="dim">for every project. to add or change something, edit <span class="cream pre">${esc(pop.found.file)}</span> or .smortboard/kit.toml in the repo</div>${pop.found.problems.map(x => `<div style="color:var(--vanilla)">${esc(x)}</div>`).join('')}<hr>${choices()}`, no + '<span class="dim">↑ ↓ row, ← → on or off, from the next turn</span>', true),
  hire: () => frame(`hire an agent into ${esc(session().name)}`, `<div class="dim">it joins the same container and reads the transcript first</div><hr>${choices()}`, yes('hire') + no),
  model: () => frame(`what ${esc(pop.name)} runs on`, `<div class="dim">from its next turn. on another lab it reads the record first, as a new agent does</div><hr>${choices()}`, yes('use it') + no),
  menu: () => `<div class="pop menu" role="menu" aria-label="${esc(pop.title)}"><h2>${esc(pop.title)}</h2>${pop.body ? `<p class="pre">${esc(pop.body)}</p>` : ''}${pop.items.map((x, i) => `<button class="plain ${i === pop.row ? 'on' : ''}" data-item="${i}" role="menuitem"><kbd>${x.key || ' '}</kbd><span>${esc(x.name)}</span><span class="dim">${esc(x.about)}</span></button>`).join('')}</div>`,
  account: () => frame(pop.renew ? `a new login for ${esc(pop.lab)} ${esc(pop.name)}` : `add a ${esc(pop.lab)} account`, `${pop.renew ? '' : '<label>a name for it<input class="field" name="name" maxlength="40" autofocus autocomplete="off" placeholder="work, private"></label>'}<label>${LOGIN[pop.lab]}<input class="field" name="token" type="password" autocomplete="off" ${pop.renew ? 'autofocus' : ''}></label><p class="dim">it is kept in a file on this computer that only you can read. agents get a placeholder.</p>`, yes(pop.renew ? 'renew it' : 'add it') + no),
  team: () => frame(`the team of ${esc(session().name)}`, `<div class="dim">change one agent with space, then save them as a team of your own</div><hr>${choices()}`, yes('apply') + '<button class="toggle" data-do="KeyS">s: save as a team</button>' + (ownTeam() ? '<button class="toggle" data-do="Delete">del: forget it</button>' : '') + no, true),
  name: () => frame('save these agents as a team', `<label>its name, for every project<input class="field" name="name" maxlength="24" autofocus placeholder="small letters, digits and dashes"></label>`, yes('save') + no),
  title: () => frame(`a new name for ${esc(pop.name)}`, `<label>what this session is called<input class="field" name="name" maxlength="40" autofocus autocomplete="off" value="${esc(pop.name)}"></label>`, yes('rename') + no),
  called: () => frame(`a new name for ${esc(pop.name)}`, `<label>its name in this session<input class="field" name="name" maxlength="24" autofocus autocomplete="off" value="${esc(pop.name)}" placeholder="small letters, digits and dashes"></label>`, yes('rename') + no),
  base: () => frame(`where work on ${esc(project().name)} starts`, `<label>every session starts from this branch, and what is finished goes back to it<input class="field" name="base" autofocus autocomplete="off" value="${esc(project().base)}"></label>`, yes('use it') + no),
  talk: () => frame(`who talks to whom <span class="dim">in ${esc(session().name)}</span>`, `<hr>${talkMap(session())}`, no, true),
  card: () => cardPop(cardById(project(), pop.id)),
  write: () => frame(pop.id ? 'change the card' : `a new card for ${esc(project().name)}`, `<label>what should be done<input class="field" name="title" maxlength="200" autofocus value="${esc(pop.title)}"></label><label>what matters: why, limits, when it is done<textarea class="field" name="body">${esc(pop.body)}</textarea></label>`, saveLong + no, true),
  help: () => helpPage(),
  version: () => versionPop(pop.found),
  project: () => frame('add a project', `<div class="dim">pick a git repo on this computer</div><div class="dim pre">${esc(pop.here || '')}</div><div class="folders">${(pop.folders || []).map(f => `<button class="plain" data-folder="${esc(f.path)}" data-repo="${f.repo ? 1 : ''}"><span>${esc(f.name)}</span><span class="dim">${f.repo ? 'git repo' : ''}</span></button>`).join('')}</div>`, no, true),
  look: () => frame(`add ${esc(pop.found.name)}`, `<div class="dim pre">${esc(pop.found.path)}</div><label>name<input class="field" name="name" autofocus value="${esc(pop.found.name)}"></label><label>work starts from and goes back to this branch<input class="field" name="base" value="${esc(pop.found.base)}"></label><label>the command that proves it works, run on a fresh checkout<input class="field" name="test_command" value="${esc(pop.found.test_command || '')}" placeholder="none: only the reviewer checks"></label>`, yes('add') + no),
};

const WHAT = {new: '--cream', changed: '--vanilla', dropped: '--rejected'};
const HOW = {draft: '', accepted: 'accepted', rejected: 'rejected'};
// one version of a plan, with what it did to the one before it
function versionPop(plan) {
  const mark = what => what ? `<span style="color:var(${WHAT[what]})">${what}</span>` : '', at = Object.fromEntries(plan.cards.map((x, i) => [x.key, i + 1]));
  const cards = plan.cards.map((x, i) => `<div class="part"><div><span class="cream">${i + 1}. ${esc(x.title)}</span> ${mark(x.what)}</div>${x.after.length ? `<div class="dim">after ${x.after.map(k => at[k]).join(', ')}</div>` : ''}<div class="pre">${linked(x.body)}</div></div>`).join('');
  const gone = plan.dropped.map(x => `<div class="part">${esc(x)} ${mark('dropped')}</div>`).join('');
  return frame(`plan ${plan.number} <span class="dim">by ${esc(plan.author)}, ${new Date(plan.at).toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'})}${HOW[plan.state] ? ', ' + HOW[plan.state] : ''}</span>`, `${plan.what ? `<div class="dim">against the one before: ${esc(plan.what)}</div>` : ''}<hr><div>${plan.text_changed ? mark('changed') : ''}</div><div class="pre">${plan.text ? linked(plan.text) : '<span class="dim">no text</span>'}</div><hr>${cards || '<span class="dim">no cards yet</span>'}${gone}`, no + '<span class="dim">↑ ↓ scroll</span>', true);
}
async function openVersion(number) {
  const s = session();
  try {
    openPop({kind: 'version', found: await call('GET', `/sessions/${s.id}/plans/${number}`)});
  } catch (error) { flash(error.message); }
}
// the newest version nobody accepted or rejected yet
const openPlan = s => s.mode === 'plan' && s.plans[0]?.state === 'draft' ? s.plans[0] : null;
async function planMode() {
  const s = !inBoard() && look().session && session();
  if (!s) return flash('plan mode is for a session. open one, or begin one with /new session');
  if (s.card_id) return flash('this session builds one card. plan in one of its own: /new session');
  if (s.agents.some(plansHere)) return command('plan');
  openMenu('who plans?', s.agents.map((a, i) => ({key: `${i + 1}`, name: a.name, about: JOBS[a.job], run: async () => { if (await command('job', a.name, FLIP[a.job])) command('plan'); }})), 'plan mode needs at least one planner');
}
async function acceptPlan() {
  const p = project().id, plan = openPlan(session());
  if (!plan || !await command('accept', `${plan.number}`) || project().id !== p) return;
  // the cards slide in beside the talk
  if (!narrow()) look().board = true;
  look().focus = 'chat';
  drawAll();
}
const underWay = (p, card) => card.status !== 'to do' || /queued|working/.test(sessionOf(p, card.id)?.state);
function cardPop(card) {
  if (!card) return frame('this card is gone', '', no);
  const s = sessionOf(project(), card.id);
  const steps = s?.steps.length ? '<hr>' + stepsView(s) : '';
  const facts = [s && `session ${esc(s.name)}: ${s.agents.map(a => `${esc(a.name)} ${esc(a.label)}`).join(', ')}`, card.branch && `branch ${esc(card.branch)}`, card.pr_url && linked(card.pr_url)].filter(Boolean);
  const acts = yes('its session') + '<button class="toggle" data-do="Actions">space: what i can do here</button>' + no;
  return frame(esc(card.title), `<div style="color:${laneColor(card.status)}">${card.status}</div><hr><div class="pre">${linked(card.body) || '<span class="dim">no more than the title</span>'}</div>${steps}${facts.length ? `<hr>${facts.map(f => `<div class="dim">${f}</div>`).join('')}` : ''}`, acts);
}

function redrawPop() {
  if (!pop) return;
  if (pop.row && pop.values) pop.row = Math.min(pop.row, rows().length - 1);
  // a form someone writes in is drawn once, or a change elsewhere would eat the text
  if (FORM.test(pop.kind) && veil._html) return;
  const list = $('.folders', veil)?.scrollTop, far = $('.pop', veil)?.scrollTop;
  put(veil, DRAW[pop.kind]());
  veil.hidden = false;
  if (list && pop.kind === 'project') $('.folders', veil).scrollTop = list;
  if (pop.kind === 'menu') placeMenu();
  if (pop.kind === 'kit') {
    $('.pop', veil).scrollTop = far || 0;
    $('.opt.on', veil)?.scrollIntoView({block: 'nearest'});
  }
}

function openSettings() {
  if (!project()) { closePop(); return drawAll(); }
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
  if (!name) return flash('there is no lab account yet. / and add an account');
  const first = lab(name).models[0];
  openPop({kind: 'hire', row: 0, values: {lab: name, model: first.id, effort: first.effort, job: 'both', ...values}});
}
const openTeam = s => openPop({kind: 'team', row: 0, values: {team: AS_IS, planning: s.planning, reviewing: s.reviewing, ...Object.fromEntries(s.agents.map(a => [`plans ${a.name}`, plansHere(a) ? 'plans' : 'does not']))}});
const ownTeam = () => pop.values.team !== AS_IS && board.teams.find(t => t.name === pop.values.team)?.own;
// s and del in the team dialog
async function teamKey(code) {
  if (code === 'KeyS') {
    // what is saved is the session's team, so the choices made here have to be in it first
    const {team, planning, reviewing} = pop.values, s = session();
    const same = team === AS_IS && planning === s.planning && reviewing === s.reviewing && !flipped(pop.values).length;
    if (same || await applyTeam(pop.values)) openPop({kind: 'name'});
    return;
  }
  const name = pop.values.team;
  if (ownTeam()) ask(`forget the team ${name}`, 'sessions that use it keep their agents.', 'forget it', () => act('DELETE', `/teams/${name}`));
}
const openCardPop = card => card && openPop({kind: 'card', id: card.id});
const openWrite = card => openPop({kind: 'write', id: card?.id, title: card?.title || '', body: card?.body || ''});
// the yes or no before anything that cannot be taken back
const ask = (title, body, word, run) => openMenu(title, [{key: 'y', name: word, about: '', run}, {key: 'n', name: 'no', about: '', run: () => {}}], body);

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

// agents whose tick for plan mode was changed; who comes in goes first, as someone always has to plan
const flipped = v => v.team !== AS_IS || session().card_id ? [] : session().agents.filter(a => v[`plans ${a.name}`] && (v[`plans ${a.name}`] === 'plans') !== plansHere(a)).sort((a, b) => plansHere(a) - plansHere(b));
async function applyTeam(v) {
  const s = session(), card = s.card_id, fresh = s.phase === 'new';
  if (v.team !== AS_IS && !await command('team', v.team)) return false;
  if (card && fresh && v.planning !== session().planning && !await command('planning', v.planning)) return false;
  if (card && v.reviewing !== session().reviewing && !await command('review', v.reviewing)) return false;
  for (const a of flipped(v)) if (!await command('job', a.name, FLIP[a.job])) return false;
  return true;
}
// saves a project with the branch it works from. one that is not there can be made on the way
async function fromBranch(verb, path, body, done) {
  const form = pop;
  try {
    const saved = await call(verb, path, body);
    await refresh();
    return done(saved);
  } catch (error) {
    const {missing, start, push, repair} = error.answer || {};
    if (repair) {
      return openMenu('a container cannot copy this repo', [
        {key: 'y', name: 'repair it', about: 'one git setting', run: () => fromBranch(verb, path, {...body, repair: true}, done)},
        {key: 'n', name: 'no', about: 'back', run: () => openPop({...form, found: form?.found && {...form.found, ...body}})},
      ], `${error.message} no file or branch is touched.`);
    }
    if (!missing || start === missing && !push) return flash(error.message);
    const from = start === missing ? 'the one on this computer' : `from ${start}`;
    openMenu(`there is no branch ${missing} yet`, [
      {key: 'y', name: push ? 'create and push' : 'create it', about: from, run: () => fromBranch(verb, path, {...body, create: true}, done)},
      {key: 'n', name: 'no', about: 'another name', run: () => openPop({...form, found: form?.found && {...form.found, ...body}})},
    ], push ? 'it is made on origin. your own checkout stays as it is.' : 'your own checkout stays as it is.');
  }
}
// the pick and the focus go along, and the talk is read again, as its lines carry the new name too
async function rename(s, from, to) {
  const mine = look();
  if (!await command('rename', from, to)) return false;
  if (mine.agent[s.id] === from) mine.agent[s.id] = to;
  if (mine.focus === `tab:${from}`) mine.focus = `tab:${to}`;
  delete talks[s.id];
  await refresh();
  return true;
}
const field = name => $(`[name=${name}]`, veil).value.trim();
async function confirmPop() {
  const p = pop, v = p.values;
  if (p.kind === 'hire') {
    closePop();
    // an effort is a word of its own, so a model without levels sends an empty one
    command('hire', v.lab, v.model, v.effort || '', v.job);
  } else if (p.kind === 'model') {
    if (await command('model', p.name, v.model, v.lab, v.effort || '') && pop === p) closePop();
  } else if (p.kind === 'team') {
    closePop();
    await applyTeam(v);
  } else if (p.kind === 'name') {
    if (await command('save', field('name'))) closePop();
  } else if (p.kind === 'title') {
    if (await command('name', field('name'))) closePop();
  } else if (p.kind === 'base') {
    await fromBranch('PATCH', `/projects/${project().id}`, {base: field('base')}, openSettings);
  } else if (p.kind === 'called') {
    await rename(session(), p.name, field('name').toLowerCase()) && closePop();
  } else if (p.kind === 'card') {
    closePop();
    openCardSession(cardById(project(), p.id));
  } else if (p.kind === 'account') {
    const body = {lab: p.lab, name: p.renew ? p.name : field('name'), token: field('token')};
    if (await act('POST', p.renew ? '/accounts/renew' : '/accounts', body) && pop === p) openSettings();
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
    await fromBranch('POST', '/projects', {path: p.found.path, name: field('name'), base: field('base'), test_command: field('test_command')}, added => {
      cur = board.projects.findIndex(x => x.id === added.id);
      floors.setOverview(false);
      look().board = true;
      closePop();
      drawAll();
    });
  } else closePop();
}

function popKey(evt) {
  const code = evt.code, inField = /^(INPUT|TEXTAREA)$/.test(document.activeElement?.tagName);
  const eat = () => evt.preventDefault();
  if (code === 'Escape') { eat(); return pop.back ? openPop(pop.back) : closePop(); }
  if (pop.kind === 'menu') return menuKey(evt);
  if (pop.kind === 'help') {
    const by = {ArrowLeft: -1, ArrowRight: 1}[code];
    if (by) { eat(); turnPage(by); }
    return;
  }
  if (pop.kind === 'settings' && /^(Enter|Space)$/.test(code)) { eat(); return pressRow(pop.row, code === 'Enter'); }
  if (pop.kind === 'card' && code === 'Space') { eat(); return cardMenu(); }
  if (code === 'Enter' && (!LONG.test(pop.kind) || evt.ctrlKey || evt.metaKey)) {
    if (pop.kind === 'project') return;
    eat();
    // still held from what opened this
    if (evt.repeat) return;
    return confirmPop();
  }
  if (inField || evt.ctrlKey || evt.metaKey || evt.altKey) return;
  if (pop.kind === 'version' && /^(Arrow(Up|Down)|Page(Up|Down))$/.test(code)) { eat(); $('.pop', veil).scrollTop += (/Up$/.test(code) ? -1 : 1) * (code[0] === 'P' ? 0.8 * $('.pop', veil).clientHeight : 64); return; }
  if (pop.kind === 'team' && /^(KeyS|Delete|Backspace)$/.test(code)) { eat(); return teamKey(code); }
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
  const [name, , options] = all[pop.row];
  if (!options.length) return;
  const at = options.indexOf(pop.values[name]);
  pick(pop.row, options[(at + d + options.length) % options.length]);
}

// what happens to a card, each after a yes
function acceptCard(card) {
  const where = card.pr_url ? `${card.pr_url}\nis merged into ${project().base}, at the commit that was tested and reviewed.` : `the work stays on branch ${card.branch}. merging it is up to you.`;
  ask(`accept: ${card.title}`, `${where}\nits container is removed.`, 'accept', () => act('POST', `/cards/${card.id}/accept`));
}
function rejectCard(card) {
  const late = project().cards.filter(x => x.status === 'to do' && x.waits_for.includes(card.id)).map(x => x.title);
  ask(`reject: ${card.title}`, 'its pull request is closed and its container removed. the branch stays.' + (late.length ? `\nthese wait for it and will not start by themselves: ${late.join(', ')}. the plan can change that.` : ''), 'reject', () => act('POST', `/cards/${card.id}/reject`));
}
const removeCard = card => ask(`delete: ${card.title}`, 'nothing was built for it yet, so nothing else is lost.', 'delete', () => act('DELETE', `/cards/${card.id}`));
async function startCard(card) {
  const p = project().id, s = sessionOf(project(), card.id) || await act('POST', `/cards/${card.id}/open`);
  if (!s || !await act('POST', `/sessions/${s.id}/say`, {text: 'go', to: 'everyone'}) || project().id !== p) return;
  showSession(s.id);
  drawAll();
}

// ---- the menu of what is picked: letters, arrows, or the mouse
function openMenu(title, items, body = '') {
  const back = /^(menu|card|team|settings)$/.test(pop?.kind) ? pop : null;
  openPop({kind: 'menu', title, items, body, row: 0, back, line: fromLine || back?.line, free: back?.free});
}
function cardMenu() {
  const card = cardById(project(), pop.id);
  if (card) openMenu(card.title, cardActions(card).filter(x => x && x.key !== 'i'));
}
function takeItem(i) {
  const from = pop, item = pop.items[i];
  if (!item) return;
  item.run();
  if (pop === from) closePop();
}
function menuKey(evt) {
  const code = evt.code, n = pop.items.length, step = {ArrowUp: n - 1, ArrowDown: 1}[code];
  if (evt.ctrlKey || evt.metaKey || evt.altKey) return;
  evt.preventDefault();
  if (evt.repeat && !step) return;
  if (step) { pop.row = (pop.row + step) % n; return redrawPop(); }
  if (code === 'Enter') return takeItem(pop.row);
  if (code === 'Space' || code === 'ArrowLeft') return pop.back ? openPop(pop.back) : closePop();
  // by what is printed on the key, since the menu shows it
  takeItem(pop.items.findIndex(x => x.key && x.key === evt.key.toLowerCase()));
}
// beside what it is about, or over the line it was asked for in
function placeMenu() {
  if (pop.free || !project()) return;
  const el = $('.menu', veil), line = pop.line && !floors.isOverview() && $('.say', input().closest('.prompt'));
  const from = line || (!isShut() && !floors.isOverview() && control(look().focus));
  if (!from) return;
  const r = from.getBoundingClientRect(), tall = r.height > 300;
  const left = r.left + (tall ? 40 : 8), top = line ? r.top - el.offsetHeight - 6 : tall ? r.top + (r.height - el.offsetHeight) / 2 : r.bottom + 6;
  el.style.position = 'absolute';
  el.style.left = `${Math.max(12, Math.min(innerWidth - el.offsetWidth - 12, left))}px`;
  el.style.top = `${Math.max(12, Math.min(innerHeight - el.offsetHeight - 54, top))}px`;
}

// ---- accounts, rows of the settings
const LOGIN = {
  claude: 'run <span class="cream">claude setup-token</span> in a terminal, then paste the token it prints',
  codex: 'run <span class="cream">codex login</span> in a terminal, then paste everything in the file ~/.codex/auth.json',
  zai: 'make a key at <span class="cream">z.ai/manage-apikey/apikey-list</span>, then paste it',
};
function settingSaid(name) {
  if (name === 'add') return '<span class="dim">claude, codex or z.ai, as many as you like</span>';
  if (name === 'base') return `<span class="cream">${esc(project().base)}</span>`;
  if (name === 'kit') return '<span class="dim">what every agent gets</span>';
  const a = board.accounts.find(x => `account ${x.lab} ${x.name}` === name);
  return (a.windows.map(w => meter(w) + `<span class="dim">resets ${clock(w.resets_at)}</span>`).join('') || `<span class="dim">${a.lab === 'zai' ? 'opencode does not report its limits' : 'limits show after its first turn'}</span>`) + (a.active ? '<span class="cream">in use</span>' : '');
}
function pressRow(r, next) {
  const [name, , options] = rows()[r];
  pop.row = r;
  if (name === 'add') return addAccount();
  if (name === 'kit') return openKit();
  if (name === 'base') return openPop({kind: 'base', back: pop});
  if (options.length) return next && pick(r, options[(options.indexOf(pop.values[name]) + 1) % options.length]);
  accountMenu(board.accounts.find(a => `account ${a.lab} ${a.name}` === name));
}
function addAccount() {
  openPop({kind: 'menu', title: 'an account with', row: 0, free: true, back: pop?.kind === 'settings' ? pop : null, items: board.labs.map((l, i) => ({key: `${i + 1}`, name: l.name, about: '', run: () => openPop({kind: 'account', lab: l.name, back: pop.back})}))});
}
function accountMenu(a) {
  const which = {lab: a.lab, name: a.name}, back = pop;
  openPop({kind: 'menu', title: `${a.lab} ${a.name}`, row: 0, free: true, back, items: [
    {key: 'u', name: 'use', about: a.active ? 'new agents have it already' : 'for new agents', run: async () => { await act('POST', '/accounts/use', which); if (!pop) openSettings(); }},
    {key: 'r', name: 'renew', about: 'a new login, same name', run: () => openPop({kind: 'account', ...which, renew: true, back})},
    {key: 'x', name: 'remove', about: 'its login is deleted here', run: () => ask(`remove ${a.lab} ${a.name}`, 'its login is deleted from this computer. sessions on it need another account.', 'remove', async () => { await act('DELETE', `/accounts/${a.lab}/${a.name}`); if (!pop) openSettings(); })},
  ]});
}

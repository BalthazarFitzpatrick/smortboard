// where the focus goes and what a key does. arrows only walk through panels that are open, in the
// order they stand on screen: cards, sessions, chat, roster. all keys go by position, not by letter

const inBoard = (l = look()) => l.focus.startsWith('card:');
const isShut = (l = look()) => !l.board && !l.session;
const zoneOf = k => k.startsWith('card:') ? 'board' : /^(sess:|new)/.test(k) ? 'rail' : /^(chat|cardof|talk|plan:.*)$/.test(k) ? 'mid' : 'crew';
const control = (k, el = floor()) => el && $(`[data-k="${CSS.escape(k)}"]`, el);
const narrow = () => innerWidth <= 900;

function homeOf(zone) {
  const l = look(), s = session();
  if (zone === 'board') return `card:${l.card || 'new'}`;
  if (!s) return 'new';
  return zone === 'rail' ? `sess:${s.id}` : zone === 'mid' ? 'chat' : `tab:${l.agent[s.id] || ''}`;
}

// the focus can only sit in a panel that is open, on something that is there
function settleFocus() {
  const l = look();
  if (l.board && l.session && narrow()) l[inBoard(l) ? 'session' : 'board'] = false;
  if (l.board && !l.session) l.focus = homeOf('board');
  else if (l.session && !l.board && inBoard(l)) l.focus = homeOf('mid');
  if (!isShut(l) && !control(l.focus)) l.focus = homeOf(zoneOf(l.focus));
}

function land(k) {
  const l = look();
  if (k.startsWith('scroll:')) { $('.log', floor()).scrollTop += Number(k.slice(7)) * 64; return; }
  l.focus = k;
  const id = k.slice(k.indexOf(':') + 1);
  if (k.startsWith('card:')) {
    l.card = id;
    const s = l.session && sessionOf(project(), id);
    if (s) openSession(s.id);
  } else if (k.startsWith('sess:')) openSession(id);
  else if (k.startsWith('tab:') && session()) l.agent[session().id] = id;
  // on the way to the plans the last agent was picked, which nobody meant
  else if (k.startsWith('ver:')) l.agent[session().id] = '';
}

function openSession(id) {
  if (look().open === id) return;
  look().open = id;
  loadTalk().then(drawAll, lost);
}

// the card an arrow leads to from the picked one
function nextCard(code) {
  const p = project(), fresh = {id: 'new', status: 'to do'}, card = cardById(p, look().card) || fresh;
  // the place for a new card is the last one in the first column
  const lane = (p, name) => [...p.cards.filter(x => x.status === name), ...(name === 'to do' ? [fresh] : [])];
  const lanes = LANES.filter(name => lane(p, name).length);
  let column = lanes.indexOf(card.status), row = lane(p, card.status).findIndex(x => x.id === card.id);
  if (code === 'ArrowUp') row--; else if (code === 'ArrowDown') row++;
  else column += code === 'ArrowLeft' ? -1 : 1;
  if (column < 0 || column >= lanes.length) return card;
  const list = lane(p, lanes[column]);
  return list[Math.max(0, Math.min(list.length - 1, row))];
}

// where an arrow leads from here, as the name of a control, or null
function nextFocus(code) {
  const l = look(), zone = zoneOf(l.focus), down = {ArrowUp: -1, ArrowDown: 1}[code] || 0, right = {ArrowLeft: -1, ArrowRight: 1}[code] || 0;
  if (isShut(l)) return null;
  if (zone === 'board') {
    const card = nextCard(code);
    if (card && card.id !== l.card) return `card:${card.id}`;
    return right > 0 && l.session ? homeOf('rail') : null;
  }
  const lines = [];
  for (const el of $(`[data-zone=${zone}]`, floor()).querySelectorAll('[data-k]')) {
    if (!el.getClientRects().length) continue;
    const line = lines.at(-1);
    if (line && line.row === el.dataset.r) line.keys.push(el.dataset.k);
    else lines.push({row: el.dataset.r, keys: [el.dataset.k]});
  }
  if (zone === 'mid') lines.push({row: 'chat', keys: ['chat']});
  // up and down read the transcript first, from what stands right under it, and leave it at its top
  const under = control('plan:accept') ? /^plan:/ : /^chat$/;
  if (down && under.test(l.focus)) {
    const log = $('.log', floor());
    if (down < 0 ? log.scrollTop > 1 : log.scrollTop + log.clientHeight < log.scrollHeight - 1) return `scroll:${down}`;
  }
  const at = lines.findIndex(line => line.keys.includes(l.focus));
  if (at < 0) return null;
  if (down) return lines[at + down]?.keys[0] || null;
  const beside = lines[at].keys[lines[at].keys.indexOf(l.focus) + right];
  if (beside) return beside;
  if (right > 0) return zone === 'rail' && session() ? homeOf('mid') : zone === 'mid' ? homeOf('crew') : null;
  if (zone !== 'rail') return homeOf(zone === 'mid' ? 'rail' : 'mid');
  return l.board ? homeOf('board') : null;
}

function goTo(index) {
  const from = look();
  if (!board.projects[index]) return;
  cur = index;
  const l = look();
  Object.assign(l, {board: from.board, session: from.session});
  typing = false;
  l.focus = homeOf(zoneOf(from.focus));
  loadTalk().then(drawAll, lost);
  drawAll();
}

function showSession(id) {
  const l = look();
  l.session = true;
  if (narrow()) l.board = false;
  typing = false;
  openSession(id);
  l.focus = homeOf('mid');
}

function showCard(card) {
  const l = look();
  Object.assign(l, {board: true, card: card.id, focus: `card:${card.id}`});
  if (narrow()) l.session = false;
}

// every card has a session; one that never ran is empty and waits for a word
async function openCardSession(card) {
  if (!card) return;
  const p = project().id, s = sessionOf(project(), card.id) || await act('POST', `/cards/${card.id}/open`);
  if (!s || project().id !== p) return;
  // what was typed while it opened was meant for it
  const early = typing && !talking() ? input().value : '';
  showSession(s.id);
  drawAll();
  if (early) startLine(early);
}

async function newSession() {
  const p = project().id, s = await act('POST', `/projects/${p}/sessions`);
  if (!s || project().id !== p) return;
  showSession(s.id);
  drawAll();
}

function removeProject() {
  const p = project();
  ask(`take ${p.name} off the board`, 'its cards and transcripts are deleted and its containers removed. the repo and its branches are not touched.', 'take it off', () => act('DELETE', `/projects/${p.id}`));
}

function slide(side) {
  const l = look();
  typing = false;
  if (side === 'board') {
    l.board = !l.board;
    if (l.board && narrow()) l.session = false;
    l.focus = homeOf(l.board ? 'board' : 'mid');
  } else if (l.session) { l.session = false; l.focus = homeOf('board'); }
  else if (l.board && cardById(project(), l.card)) openCardSession(cardById(project(), l.card));
  else { l.session = true; if (narrow()) l.board = false; l.focus = homeOf('mid'); }
}

// what a button on the page does; the keys end up here too
const DO = {
  Run: () => toggleBoard(),
  Comma: () => slide('board'), Period: () => slide('session'), Home: () => { typing = false; look().board = look().session = false; },
  NewSession: () => newSession(), CardDetails: () => openCardPop(cardById(project(), session().card_id)),
  WhoTalks: () => openPop({kind: 'talk'}), AcceptPlan: () => acceptPlan(), RejectPlan: () => command('reject'),
  Revise: () => { startLine(); flash('say what should be different'); }, Version: () => openVersion(look().focus.slice(4)),
};

// one step back. it never slides a panel away
function back() {
  const l = look();
  if (!l.session || inBoard()) return;
  if (l.focus !== 'chat' && session()) l.focus = 'chat';
  else if (l.board) l.focus = homeOf('board');
}

function typingKey(evt) {
  const list = lineList(), code = evt.code, el = input(), eat = () => { evt.preventDefault(); drawLine(); drawFoot(); };
  // an empty line has nothing to write into, so there the panels and the projects still answer
  if (!el.value && (slides(evt) || (evt.shiftKey && /^Arrow(Up|Down)$/.test(code)))) { typing = false; return moveKey(evt); }
  if (code === 'Escape') {
    if (isCommand(el.value) || !talking()) setLine('');
    typing = false;
    evt.preventDefault();
    return drawAll();
  }
  if (list && /^Arrow(Up|Down)$/.test(code)) {
    picked = (picked + (code === 'ArrowUp' ? list.length - 1 : 1)) % (list.length || 1);
    return eat();
  }
  if (code === 'Enter' && evt.repeat && !evt.shiftKey) return evt.preventDefault();
  if (list && (code === 'Enter' || code === 'Tab')) { evt.preventDefault(); takeLine(picked); return drawAll(); }
  if (code === 'Tab' || (code === 'Enter' && !talking())) return evt.preventDefault();
  if (code === 'Enter' && !evt.shiftKey) { send(); return eat(); }
  setTimeout(() => grow(el));
}

function overviewKey(evt) {
  const code = evt.code, leave = () => { floors.setOverview(false); loadTalk().then(drawAll, lost); drawAll(); };
  if (code === 'ArrowUp' || code === 'ArrowDown') { cur = Math.max(0, Math.min(board.projects.length - 1, cur + (code === 'ArrowUp' ? -1 : 1))); floors.show(cur); drawFoot(); }
  else if (code === 'Enter' || code === 'Escape') leave();
  else if (code === 'Space') openMenu(project().name, [
    {key: 'o', name: 'go in', about: 'enter', run: leave},
    {key: 'a', name: 'add a project', about: 'a git repo on this computer', run: () => openFolders()},
    {key: 'x', name: 'take it off the board', about: 'the repo is not touched', run: removeProject},
  ]);
  else return;
  evt.preventDefault();
}

// with shift these two type something else
const slides = evt => !evt.shiftKey && /^(Comma|Period)$/.test(evt.code);
// arrows, the two panels, the projects
function moveKey(evt) {
  const code = evt.code, l = look();
  evt.preventDefault();
  if (evt.shiftKey && /^Arrow(Up|Down)$/.test(code)) { if (!evt.repeat) goTo(cur + (code === 'ArrowUp' ? -1 : 1)); return; }
  if (slides(evt)) { if (!evt.repeat) slide(code === 'Comma' ? 'board' : 'session'); return drawAll(); }
  const k = nextFocus(code);
  // holding the key scrolls to the end of the transcript and stops there
  if (k && !(evt.repeat && /^(chat$|plan:)/.test(l.focus) && !k.startsWith('scroll:'))) land(k);
  drawAll();
}

function enter() {
  const l = look();
  if (isShut()) return;
  if (inBoard()) return l.focus === 'card:new' ? openWrite() : openCardSession(cardById(project(), l.card));
  if (PRESS.test(l.focus)) return control(l.focus).click();
  startLine();
  drawAll();
}

addEventListener('keydown', evt => {
  if (/^(Shift|Control|Alt|Meta|Dead)/.test(evt.key) || evt.isComposing) return;
  if (pop) return popKey(evt);
  if (!project()) { if (evt.code === 'Enter' && document.activeElement === document.body) { evt.preventDefault(); openFolders(); } return; }
  // on some keyboards these two need a modifier; what counts is the character
  const opens = evt.key === '/' || evt.key === '@';
  if ((evt.ctrlKey || evt.metaKey || evt.altKey) && !opens) return;
  if (floors.isOverview()) return overviewKey(evt);
  if (typing) return typingKey(evt);
  const code = evt.code;
  if (opens) { evt.preventDefault(); startLine(evt.key); return drawAll(); }
  if (code.startsWith('Arrow') || slides(evt)) return moveKey(evt);
  if (code === 'Enter') { evt.preventDefault(); return evt.repeat || enter(); }
  if (code === 'Escape') { evt.preventDefault(); back(); return drawAll(); }
  if (code === 'Space') { evt.preventDefault(); return evt.repeat || openMenu(...actionsOf(look().focus)); }
  if (!inBoard() && look().session && (code === 'PageUp' || code === 'PageDown')) {
    const log = $('.log', floor());
    log.scrollTop += (code === 'PageUp' ? -0.8 : 0.8) * log.clientHeight;
    return evt.preventDefault();
  }
  // any other character begins the line, and lands in it by itself
  if (evt.key.length === 1) { startLine(); drawFoot(); }
});

// a panel that is still sliding takes its menu along
addEventListener('transitionend', () => { if (pop?.kind === 'menu') placeMenu(); });

addEventListener('contextmenu', evt => {
  const el = !pop && project() && evt.target.closest('[data-k]');
  if (!el || evt.target.closest('a, textarea') || String(getSelection())) return;
  evt.preventDefault();
  typing = false;
  land(el.dataset.k);
  drawAll();
  openMenu(...actionsOf(look().focus));
});

addEventListener('input', evt => {
  if (evt.target === (project() && input())) { picked = 0; grow(evt.target); drawLine(); drawFoot(); }
});

addEventListener('click', evt => {
  const hit = query => evt.target.closest(query);
  let el;
  if (hit('a')) return;
  if (pop) {
    if ((el = hit('[data-value]'))) return pick(Number(el.dataset.row), el.dataset.value);
    if ((el = hit('[data-pop]'))) return el.dataset.pop === 'yes' ? confirmPop() : closePop();
    if ((el = hit('[data-folder]'))) return el.dataset.repo ? openLook(el.dataset.folder) : openFolders(el.dataset.folder);
    if ((el = hit('[data-turn]'))) return turnPage(Number(el.dataset.turn));
    if ((el = hit('[data-item]'))) return takeItem(Number(el.dataset.item));
    if ((el = hit('[data-press]'))) return pressRow(Number(el.dataset.press), true);
    if ((el = hit('[data-do]')) && pop.kind === 'team') return teamKey(el.dataset.do);
    if (hit('[data-do]')) return cardMenu();
    // a click beside a form must not lose what is written in it
    if (evt.target === veil && !FORM.test(pop.kind)) closePop();
    return;
  }
  if ((el = hit('[data-do]')) && el.dataset.do === 'AddProject') return openFolders();
  if (el && el.dataset.do === 'AddAccount') return addAccount();
  if (el && el.dataset.do === 'Help') return openHelp();
  if (!project()) return;
  if ((el = hit('[data-take]'))) { takeLine(Number(el.dataset.take)); return drawAll(); }
  if ((el = hit('.prompt'))) {
    const l = look();
    if (el !== input().closest('.prompt')) { typing = false; l.focus = homeOf(el.closest('.board, .side-left') ? 'board' : 'mid'); }
    if (!typing) startLine();
    return drawAll();
  }
  if (hit('.log') && String(getSelection())) return;
  if ((el = hit('[data-card]'))) { typing = false; land(`card:${el.dataset.card}`); return enter(); }
  if ((el = hit('[data-spread]'))) {
    const name = el.dataset.spread;
    if (look().spread === name) look().spread = null;
    else spread(name, lane(project(), name)[0]);
    return drawAll();
  }
  if ((el = hit('[data-lane]'))) {
    const first = lane(project(), el.dataset.lane)[0], l = look();
    l.board = true;
    if (narrow()) l.session = false;
    if (first) l.card = first.id;
    l.focus = homeOf('board');
    typing = false;
    return drawAll();
  }
  if ((el = hit('.side-summary [data-open]'))) { showSession(el.dataset.open); return drawAll(); }
  if ((el = hit('[data-k]'))) { typing = false; land(el.dataset.k); }
  if ((el = hit('[data-do]'))) DO[el.dataset.do]();
  drawAll();
});

listen();

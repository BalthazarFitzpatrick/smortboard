// where the focus goes and what a key does. arrows only walk through panels that are open, in the
// order they stand on screen: cards, sessions, chat, roster. all keys go by position, not by letter

const inBoard = (l = look()) => l.focus.startsWith('card:');
const isShut = (l = look()) => !l.board && !l.session;
const zoneOf = k => k.startsWith('card:') ? 'board' : /^(sess:|new)/.test(k) ? 'rail' : /^(chat|cardof|talk)$/.test(k) ? 'mid' : 'crew';
const control = (k, el = floor()) => el && $(`[data-k="${CSS.escape(k)}"]`, el);
const narrow = () => innerWidth <= 900;

function homeOf(zone) {
  const l = look(), s = session();
  if (zone === 'board') return `card:${l.card || ''}`;
  if (!s) return 'new';
  return zone === 'rail' ? `sess:${s.id}` : zone === 'mid' ? 'chat' : `tab:${l.agent[s.id] || ''}`;
}

// the focus can only sit in a panel that is open, on something that is there
function settleFocus() {
  const l = look();
  if (!l.session) typing = false;
  if (l.board && l.session && narrow()) l[inBoard(l) ? 'session' : 'board'] = false;
  if (l.board && !l.session) l.focus = homeOf('board');
  else if (l.session && !l.board && inBoard(l)) l.focus = homeOf('crew');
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
}

function openSession(id) {
  if (look().open === id) return;
  look().open = id;
  loadTalk().then(drawAll, lost);
}

// the card an arrow leads to from the picked one
function nextCard(code) {
  const p = project(), card = cardById(p, look().card);
  if (!card) return null;
  const lanes = LANES.filter(name => lane(p, name).length);
  let column = lanes.indexOf(card.status), row = lane(p, card.status).indexOf(card);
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
  // up and down read the transcript first, and leave it at its top
  if (down && l.focus === 'chat') {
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
  return l.board && l.card ? homeOf('board') : null;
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
  l.focus = homeOf('crew');
}

// every card has a session; one that never ran is empty and waits for a word
async function openCardSession(card, beside = false) {
  if (!card) return;
  const s = sessionOf(project(), card.id) || await act('POST', `/cards/${card.id}/open`);
  if (!s) return;
  if (!beside) look().board = false;
  showSession(s.id);
  drawAll();
}

async function newSession() {
  const s = await act('POST', `/projects/${project().id}/sessions`);
  if (!s) return;
  showSession(s.id);
  drawAll();
}

function removeProject() {
  const p = project();
  ask(`take ${p.name} off the board`, 'its cards and transcripts are deleted and its containers removed. the repo and its branches are not touched.', 'take it off', () => act('DELETE', `/projects/${p.id}`));
}

// the same keys everywhere, whenever nobody is typing. false: the key means nothing here
function run(code) {
  const p = project(), l = look(), s = session(), inSession = l.session && !inBoard(l) && s;
  const card = inSession ? cardById(p, s.card_id) : l.board ? cardById(p, l.card) : null;
  if (code === 'Comma') {
    l.board = !l.board;
    if (l.board && narrow()) l.session = false;
    l.focus = homeOf(l.board ? 'board' : 'crew');
  } else if (code === 'Period') {
    if (l.session) { l.session = false; l.focus = homeOf('board'); }
    else if (l.board && l.card) openCardSession(cardById(p, l.card), true);
    else { l.session = true; l.focus = homeOf('crew'); }
  } else if (code === 'Home') l.board = l.session = false;
  else if (code === 'KeyP') floors.setOverview(!floors.isOverview());
  else if (code === 'KeyO') openSettings();
  else if (code === 'KeyL') openPlan();
  else if (inSession && s.kind === 'plan' && /^(KeyA|Approve|EditPlan|Delete|Backspace)$/.test(code)) {
    if (code === 'EditPlan') editPlan();
    else if (/^(Delete|Backspace)$/.test(code)) dropPlanned();
    else if (p.plan.number) openPop({kind: 'approve'});
  } else if (inSession && s.kind === 'plan' && code === 'KeyT') return false;
  else if (/^Digit[1-9]$/.test(code)) { const found = shown(p)[code[5] - 1]; if (found) showSession(found.id); }
  else if (code === 'KeyN') inBoard(l) && l.board ? openWrite() : newSession();
  else if (code === 'NewSession') newSession();
  else if (code === 'CardDetails') openCardPop(card);
  else if (/^(KeyA|KeyX|Delete|Backspace)$/.test(code) || (code === 'KeyE' && !inSession)) return cardKey(code, card);
  else if (!inSession) return false;
  else if (code === 'KeyH') openHire();
  else if (code === 'KeyV') openPop({kind: 'talk'});
  else if (code === 'KeyS') startLine('/skill ');
  else if (code === 'KeyF') onlyAgent(s) ? ask(`fire ${onlyAgent(s).name}`, 'it leaves the session. what it said stays.', 'fire', () => command('fire', onlyAgent(session()).name)) : startLine('/fire ');
  else if (code === 'KeyE') onlyAgent(s) ? openAdjust(onlyAgent(s)) : startLine('/effort ');
  else if (code === 'KeyT') openTeam(s);
  else if (code === 'Up' || code === 'Down') turnEffort(s, code === 'Up' ? 1 : -1);
  else return false;
  return true;
}

async function turnEffort(s, step) {
  for (const a of onlyAgent(s) ? [onlyAgent(s)] : s.agents) {
    const levels = model(a.lab, a.model).efforts, next = levels[levels.indexOf(a.effort) + step];
    if (next) await command('effort', a.name, next);
  }
}

function typingKey(evt) {
  const m = menu(), code = evt.code, el = input();
  if (evt.isComposing) return;
  const done = () => { evt.preventDefault(); drawMenu(); };
  if (m && code === 'Escape') { setLine(''); return done(); }
  if (m && (code === 'ArrowUp' || code === 'ArrowDown')) {
    const n = m.items.length || 1;
    picked = (picked + (code === 'ArrowUp' ? n - 1 : 1)) % n;
    return done();
  }
  if (m && (code === 'Enter' || code === 'Tab')) { take(picked); return done(); }
  if (code === 'Escape') { typing = false; look().focus = 'chat'; evt.preventDefault(); return drawAll(); }
  if (code === 'Tab') return evt.preventDefault();
  if (code === 'Enter' && !evt.shiftKey) { evt.preventDefault(); send(); drawMenu(); return; }
  setTimeout(() => grow(el));
}

function overviewKey(evt) {
  const code = evt.code;
  if (code === 'ArrowUp' || code === 'ArrowDown') { cur = Math.max(0, Math.min(board.projects.length - 1, cur + (code === 'ArrowUp' ? -1 : 1))); floors.show(cur); drawFoot(); }
  else if (/^(Enter|KeyP|Escape)$/.test(code)) { floors.setOverview(false); loadTalk().then(drawAll, lost); drawAll(); }
  else if (code === 'KeyN') openFolders();
  else if (code === 'Delete' || code === 'Backspace') removeProject();
  else return;
  evt.preventDefault();
}

addEventListener('keydown', evt => {
  if (/^(Shift|Control|Alt|Meta)/.test(evt.key)) return;
  if (pop) return popKey(evt);
  if (!project()) { if (evt.code === 'KeyN' && !evt.ctrlKey && !evt.metaKey) { evt.preventDefault(); openFolders(); } return; }
  if (evt.ctrlKey || evt.metaKey || evt.altKey) return;
  if (floors.isOverview()) return overviewKey(evt);
  if (typing) return typingKey(evt);
  // + and - sit elsewhere on every layout, so these two and the two openers go by what they type
  const code = {'+': 'Up', '=': 'Up', '-': 'Down'}[evt.key] || evt.code, l = look();
  const eat = () => { evt.preventDefault(); drawAll(); };
  if (evt.shiftKey && (code === 'ArrowUp' || code === 'ArrowDown')) {
    evt.preventDefault();
    if (!evt.repeat) goTo(cur + (code === 'ArrowUp' ? -1 : 1));
    return;
  }
  if (l.board && inBoard() && (code === 'Enter' || code === 'Space')) {
    const card = cardById(project(), l.card);
    evt.preventDefault();
    return code === 'Enter' ? openCardSession(card) : openCardPop(card);
  }
  if (l.session && !inBoard()) {
    if (code === 'Enter' || code === 'Space') {
      evt.preventDefault();
      if (PRESS.test(l.focus)) return control(l.focus).click();
      if (session() && code === 'Enter') { startLine(input().value); drawAll(); }
      return;
    }
    if (session() && (evt.key === '/' || evt.key === '@')) { startLine(evt.key); return eat(); }
    if (code === 'PageUp' || code === 'PageDown') {
      const log = $('.log', floor());
      log.scrollTop += (code === 'PageUp' ? -0.8 : 0.8) * log.clientHeight;
      return evt.preventDefault();
    }
  }
  if (code === 'Escape') {
    if (isShut()) floors.setOverview(true);
    else l[inBoard() ? 'board' : 'session'] = false;
    if (l.board) l.focus = homeOf('board');
    return eat();
  }
  if (code.startsWith('Arrow')) {
    const k = nextFocus(code);
    // holding the key scrolls to the end of the transcript and stops there
    if (k && !(evt.repeat && l.focus === 'chat' && !k.startsWith('scroll:'))) land(k);
    return eat();
  }
  if (run(code)) eat();
});

addEventListener('input', evt => {
  if (evt.target === (project() && input())) { picked = 0; grow(evt.target); drawMenu(); }
});

addEventListener('click', evt => {
  const hit = query => evt.target.closest(query);
  let el;
  if (hit('a')) return;
  if (pop) {
    if ((el = hit('[data-value]'))) return pick(Number(el.dataset.row), el.dataset.value);
    if ((el = hit('[data-pop]'))) return el.dataset.pop === 'yes' ? confirmPop() : closePop();
    if ((el = hit('[data-folder]'))) return el.dataset.repo ? openLook(el.dataset.folder) : openFolders(el.dataset.folder);
    if (hit('[data-do]') && pop.kind === 'settings') return openKit();
    if (hit('[data-do]') && pop.kind === 'approve') return approve(true);
    if ((el = hit('[data-do]')) && pop.kind === 'team') return teamKey(el.dataset.do);
    if ((el = hit('[data-do]'))) return cardKey(el.dataset.do, cardById(project(), pop.id));
    // a click beside a form must not lose what is written in it
    if (evt.target === veil && !FORM.test(pop.kind)) closePop();
    return;
  }
  if ((el = hit('[data-do]')) && el.dataset.do === 'AddProject') return openFolders();
  if (!project()) return;
  if ((el = hit('[data-take]'))) { take(Number(el.dataset.take)); return drawAll(); }
  if (hit('.say')) { if (session() && !typing) startLine(input().value); return drawAll(); }
  if (hit('.log') && String(getSelection())) return;
  if ((el = hit('[data-card]'))) { land(`card:${el.dataset.card}`); return openCardSession(cardById(project(), el.dataset.card)); }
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
  if ((el = hit('[data-do]'))) run(el.dataset.do);
  drawAll();
});

listen();

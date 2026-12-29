// the line at the bottom, one in each panel. text is a message, / does or finds something, @ is one
// agent. where no session is picked there is nobody to write to, so there text finds something

const talking = () => look().session && !inBoard() && Boolean(session());
const input = () => $(isShut() ? '.rest textarea' : inBoard() ? '.side-left textarea' : '.chat textarea', floor());
// session id -> what was typed there and not sent
const drafts = {};
// project id -> its skills, and what was asked for but is not here yet
const skillsOf = {}, asked = new Set();
// subject: what was picked when the line was opened. held: the list on screen, for the text it is of
let picked = 0, fromLine = false, subject = '', held = {};

function loadSkills() {
  const id = project().id;
  if (asked.has(id)) return;
  asked.add(id);
  call('GET', `/projects/${id}/skills`).then(found => { skillsOf[id] = found; held = {}; drawLine(); }, () => asked.delete(id));
}

// whole words first, then words that begin like it, and a name that is just that before all
function rate([name, about], words) {
  const all = `${name} ${about}`.toLowerCase().split(/[ ,]+/), own = name.toLowerCase();
  const hits = words.reduce((sum, w) => sum + (all.includes(w) ? 2 : all.some(x => x.startsWith(w)) ? 1 : 0), 0);
  return hits + (own === words.join(' ') ? 5 : 0) + (own.startsWith(words[0]) ? 1 : 0);
}

// what the list over the line offers for the text in it as [name, about, run], or null for a message
// it stays as it is while the board changes under it: enter must take the row one is looking at
function lineList() {
  const text = input().value, of = [text, project().id, talking() && session().id, subject].join('\n');
  if (held.of !== of) held = {of, rows: findRows(text)};
  return held.rows;
}
// a line that is only a command or a search, nothing anybody would miss
const isCommand = text => /^(@\S*\s*)?(\/.*)?$/.test(text);

function findRows(text) {
  const talk = talking(), s = talk && session();
  const who = text.match(/(?:^|\s)@([\w-]*)$/);
  if (who && !text.startsWith('/')) {
    const alone = text === `@${who[1]}`;
    const found = (talk ? [s] : project().sessions.filter(x => !quiet(x))).flatMap(x => x.agents.filter(a => a.name.startsWith(who[1])).map(a =>
      [a.name, `${a.lab} ${a.label}, ${talk ? JOBS[a.job] : 'in ' + x.name}`, () => talk ? setLine(text.slice(0, text.length - who[1].length) + a.name + ' ') : writeTo(x, a)]));
    // an @ inside a message may be anything, and a name written in full needs no list
    return talk && !alone && (!found.length || found.some(row => row[0] === who[1])) ? null : found;
  }
  const slash = text.includes('\n') ? null : text.match(/^(?:@([\w-]+) +)?\/(.*)$/);
  if (!slash && (talk || !text.trim())) return null;
  const words = (slash ? slash[2] : text).toLowerCase().split(/\s+/).filter(Boolean);
  const named = talk && slash[1] && s.agents.find(a => a.name === slash[1]);
  if (talk && slash[1] && !named) return [];
  const planned = talk && !named && /^(pc:|plan$|approve$)/.test(subject) ? [subject] : [];
  const first = named ? `tab:${named.name}` : talk ? `tab:${look().agent[s.id] || ''}` : look().focus;
  const more = talk && !named && words.length ? ['tab:', ...s.agents.map(a => `tab:${a.name}`)] : [];
  const found = [...new Set([...planned, first, ...more])].flatMap(k => {
    const [title, list] = actionsOf(k);
    // the new things are among the places already
    if (title === 'new') return [];
    // each choice by itself once something is typed: "effort low" needs no second list
    return list.flatMap(x => [[x.name, x.title || title, x.run], ...(words.length && x.list || []).map(([name, about, run]) => [`${x.name} ${name}`, `${x.title || title}${about ? ', ' + about : ''}`, run])]);
  });
  if (!named) found.push(...places());
  const fits = found.filter(row => words.every(w => `${row[0]} ${row[1]}`.toLowerCase().includes(w)));
  return words.length ? fits.sort((a, b) => rate(b, words) - rate(a, words)).slice(0, 40) : fits.slice(0, 16);
}

function drawLine() {
  const el = floor();
  if (!el) return;
  const list = typing && !pop ? lineList() : null, line = input().closest('.prompt');
  for (const other of el.querySelectorAll('.prompt')) {
    if (other !== line || !list) $('.commands', other).hidden = true;
    // a search nobody is typing in any more is over
    if (!other.closest('.chat') && !(typing && other === line)) $('textarea', other).value = '';
  }
  const s = session(), to = s && $('.chat textarea', el).value.match(/^@(\S+) /)?.[1];
  $('.chat .to', el).textContent = `${s?.agents.some(a => a.name === to) ? to : agentOf(s)?.name || (s ? 'everyone' : '')} ❯`;
  if (!list) return;
  picked = Math.max(0, Math.min(picked, list.length - 1));
  const box = $('.commands', line);
  box.hidden = false;
  box.innerHTML = list.map(([name, about], i) => `<button class="plain ${i === picked ? 'on' : ''}" data-take="${i}"><span>${esc(name)}</span><span class="dim">${esc(about)}</span></button>`).join('') || '<div class="cap dim">nothing is called that</div>';
  $('.on', box)?.scrollIntoView({block: 'nearest'});
}

function setLine(text) {
  const el = input();
  el.value = text;
  picked = 0;
  grow(el);
}
// the line belongs to the session on screen; what was typed in another one waits there
function swapDraft(el, id) {
  if (el._of === id) return;
  if (el._of) drafts[el._of] = el.value;
  el._of = id;
  el.value = drafts[id] || '';
  grow(el);
}
function grow(el) {
  el.style.height = 'auto';
  el.style.height = `${el.scrollHeight}px`;
}

function takeLine(i) {
  const row = lineList()?.[i];
  if (!row) return;
  if (/(^|\s)@[\w-]*$/.test(input().value)) return row[2]();
  setLine('');
  typing = false;
  // a list of choices that follows opens where the eyes are
  fromLine = true;
  row[2]();
  fromLine = false;
}

function writeTo(s, agent) {
  setLine('');
  showSession(s.id);
  drawAll();
  startLine(`@${agent.name} `);
}

function endSession() {
  const s = session();
  ask(`end ${s.name}`, 'its container is removed. the transcript and its branch stay.', 'end it', () => command('end'));
}
function deleteSession() {
  const s = session(), stays = s.kind === 'plan' ? 'the plan and its cards stay.' : 'what was committed stays on its branch.';
  ask(`delete ${s.name}`, `its container and everything said in it are deleted. ${stays}`, 'delete', () => act('DELETE', `/sessions/${s.id}`));
}

async function send() {
  const s = session(), text = input().value.trim();
  if (!talking() || !text) return;
  const direct = text.match(/^@(\S+)\s+([\s\S]+)/), named = direct && s.agents.some(a => a.name === direct[1]);
  if (direct && !named) return flash(`there is no ${direct[1]} in this session`);
  setLine('');
  const said = await act('POST', `/sessions/${s.id}/say`, {text: named ? direct[2] : text, to: named ? direct[1] : agentOf(s)?.name || 'everyone'});
  // refused: the words go back into the line, unless something new is there already
  if (said) return;
  if (session()?.id !== s.id) drafts[s.id] ||= text;
  else if (!$('.chat textarea', floor()).value) { const el = $('.chat textarea', floor()); el.value = text; grow(el); }
}

// someone starts to type. what waits unsent in the line stays
function startLine(text = '') {
  typing = true;
  subject = look().focus;
  held = {};
  if (talking()) look().focus = 'chat';
  const el = input();
  if (text && el.value.trim()) flash('this line is not sent yet. enter sends it, or clear it first');
  else if (text) setLine(text);
  picked = 0;
  el.focus({preventScroll: true});
  el.setSelectionRange(el.value.length, el.value.length);
}

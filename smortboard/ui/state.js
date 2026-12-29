// what the server knows, what this page looks at, and the calls between the two

const LANES = ['to do', 'doing', 'attention', 'checking', 'accepted', 'rejected'];
const LANE_COLOR = {'to do': '--todo', attention: '--attention-state'};
const laneColor = lane => `var(${LANE_COLOR[lane] || '--' + lane})`;
const STATE_COLOR = {working: '--doing', queued: '--checking', waiting: '--attention-state', done: '--accepted', idle: '--todo'};
const STATE_WORD = {working: 'working', queued: 'queued', waiting: 'needs you', done: 'done', idle: 'idle'};

let board = {projects: [], accounts: [], labs: [], settings: {}, choices: {}, teams: []};
// session id -> its messages, in order
const talks = {};
// what is open and focused in each project, by project id
const looks = {};
// the project on screen, whether someone types, and the open dialog
let cur = 0, typing = false, pop = null, online = true;

// the chat shows only what is said to the user; kept in this browser, for every session
let quietChat = localStorage.getItem('focus') === 'on';
function setFocus(on) {
  quietChat = on;
  localStorage.setItem('focus', on ? 'on' : 'off');
  drawAll();
}

const project = () => board.projects[cur];
const look = (p = project()) => looks[p.id] ||= {
  board: false, session: false, focus: 'card:', card: null, open: null, agent: {},
};
const lane = (p, name) => p.cards.filter(card => card.status === name);
const cardsInOrder = p => LANES.flatMap(name => lane(p, name));
const cardById = (p, id) => p.cards.find(card => card.id === id);
const sessionOf = (p, cardId) => p.sessions.find(session => session.card_id === cardId);
// a card nobody started and a session that ended stay out of the lists, unless one is open
const quiet = s => s.ended || (s.card_id && s.phase === 'new' && s.state === 'idle');
const shown = (p = project()) => p.sessions.filter(s => !quiet(s) || s.id === look(p).open);
const session = (p = project()) => p.sessions.find(s => s.id === look(p).open) || null;
const agentOf = s => (s && s.agents.find(a => a.name === look().agent[s.id])) || null;
const waiting = p => p.sessions.filter(s => s.state === 'waiting').length;

// keeps every look on things that still exist
function settleLooks() {
  cur = Math.max(0, Math.min(cur, board.projects.length - 1));
  for (const p of board.projects) {
    const l = look(p), order = cardsInOrder(p);
    if (l.card !== 'new' && !cardById(p, l.card)) l.card = order[0]?.id || null;
    if (!session(p)) l.open = p.sessions.find(s => !quiet(s))?.id || null;
  }
}

async function call(verb, path, body) {
  const options = {method: verb};
  if (verb !== 'GET') {
    options.headers = {'Content-Type': 'application/json'};
    options.body = JSON.stringify(body || {});
  }
  const reply = await fetch('/api' + path, options);
  const answer = await reply.json();
  if (!reply.ok) throw Object.assign(new Error(answer.error || `the server said ${reply.status}`), {answer});
  return answer;
}

let flashText = '', flashTimer = 0;
function flash(text) {
  flashText = text;
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => { flashText = ''; drawFoot(); }, 8000);
  drawFoot();
}

// a call the user asked for: a refusal is shown, and the page is brought up to date either way
async function act(verb, path, body) {
  try {
    const answer = await call(verb, path, body);
    await refresh();
    return answer;
  } catch (error) {
    flash(error.message);
    return null;
  }
}
const command = (name, ...words) => act('POST', `/sessions/${session().id}/command`, {name, words});
// stop or carry on every session at work on the whole board
const pauseBoard = () => act('POST', '/board/pause');
const resumeBoard = () => act('POST', '/board/resume');
const anyRunning = () => board.projects.some(p => p.sessions.some(s => s.state === 'working' || s.state === 'queued'));

let running = null, again = false;
// one read at a time; whatever changes meanwhile leads to exactly one more
function refresh() {
  if (running) { again = true; return running; }
  running = (async () => {
    do {
      again = false;
      board = await call('GET', '/state');
      settleLooks();
      await loadTalk();
    } while (again);
  })().finally(() => { running = null; });
  return running.then(drawAll);
}

async function loadTalk() {
  const s = project() && session();
  if (!s) return;
  const have = talks[s.id] ||= [];
  const after = have.length ? have[have.length - 1].id : 0;
  const more = await call('GET', `/sessions/${s.id}/messages?after=${after}`);
  // two loads can overlap; a message is added once
  const last = have.length ? have[have.length - 1].id : 0;
  have.push(...more.filter(message => message.id > last));
}

function listen() {
  const stream = new EventSource('/api/stream');
  stream.onopen = () => { online = true; refresh().catch(lost); };
  stream.onmessage = () => refresh().catch(lost);
  stream.onerror = lost;
}
function lost() {
  online = false;
  drawFoot();
}

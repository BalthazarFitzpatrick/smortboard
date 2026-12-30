// the page out of the state. everything here only draws; keys.js and dialogs.js change things

const $ = (query, root = document) => root.querySelector(query);
const floorsBox = $('#floors'), foot = $('#foot'), veil = $('#veil'), start = $('#start');
const esc = text => String(text ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const linked = text => esc(text).replace(/https:\/\/[^\s<>&]+[^\s<>&.,;:!?)]/g, url => `<a href="${url}" target="_blank" rel="noreferrer">${url}</a>`);
// what an agent wrote: they answer in markdown
const rich = text => `<div class="rich">${richText(text)}</div>`;
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const kilo = n => n < 1000 ? `${n}` : n < 1e6 ? `${Math.round(n / 1000)}k` : `${(n / 1e6).toFixed(1)}m`;
const tag = name => `<span class="name-tag">${esc(name)}</span>`;
const key = (k, text) => `<span><kbd>${k}</kbd> ${text}</span>`;
// these two take the mouse as well: nothing on an open panel closes it
const slideKey = (k, text, run) => `<button class="plain" data-do="${run}"><kbd>${k}</kbd> ${text}</button>`;

// one plain sign per lab, drawn here. not their logos
const SIGNS = {
  claude: '<path d="M9 1v16M1 9h16M3.3 3.3l11.4 11.4M14.7 3.3L3.3 14.7"/>',
  codex: '<path d="M9 1.5l6.5 3.75v7.5L9 16.5l-6.5-3.75v-7.5z"/>',
  zai: '<path d="M3 3h12L3 15h12"/>',
};
const sign = lab => `<svg class="sign" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.8" role="img" aria-label="${esc(lab)}">${SIGNS[lab] || '<path d="M3 3h12v12H3z"/>'}</svg>`;

function clock(seconds) {
  if (!seconds) return 'unknown';
  const at = new Date(seconds * 1000), time = at.toTimeString().slice(0, 5);
  const day = at.toDateString() === new Date().toDateString() ? '' : at.toLocaleDateString('en', {weekday: 'short'}).toLowerCase() + ' ';
  return day + time;
}
// a window whose reset has passed is empty again, whatever was last measured
const usedPart = w => w.resets_at && w.resets_at * 1000 < Date.now() ? 0 : Math.round((w.used || 0) * 100);
function meter(w) {
  const part = usedPart(w), tone = part >= 90 ? 'attention' : part >= 70 ? 'warn' : '';
  return `<span class="meter ${tone}" style="--meter-part:${Math.min(100, part)}%" title="${part}% used, resets ${clock(w.resets_at)}">${esc(w.name)} ${part}%</span>`;
}

// write only what changed, so a redraw loses neither the focus nor a scroll position
function put(el, html) {
  if (el._html === html) return false;
  el._html = html;
  el.innerHTML = html;
  return true;
}

const floors = makeFloors(floorsBox, {onPick: index => { cur = index; floors.setOverview(false); goTo(index); }});
const floor = (p = project()) => p && floorsBox.children[board.projects.indexOf(p)];

const LINE = `<div class="prompt"><div class="commands" hidden></div><label class="say focus-glow focus-glow-soft focus-glow-within"><span class="cream to">❯</span><textarea rows="1" autocomplete="off" spellcheck="false" aria-label="find"></textarea></label></div>`;
const FLOOR = `<div class="stage">
  <div class="top"><button class="title" data-do="Home"></button><span class="crumb"></span><span class="sp"></span><span class="need"></span><span class="accounts"></span><button class="toggle run" data-do="Run"></button></div>
  <div class="well">
    <div class="rest"><div class="note"><span class="cream name"></span> <span class="dim sum"></span><dl>
      <dt><kbd>,</kbd> <kbd>.</kbd></dt><dd>slide the board or the session in and out</dd>
      <dt><kbd>shift ↑ ↓</kbd></dt><dd>the project above or below</dd>
      <dt><kbd>← ↑ ↓ →</kbd></dt><dd>move through what is open</dd>
      <dt><kbd>enter</kbd> <kbd>esc</kbd></dt><dd>go in, one step back</dd>
      <dt><kbd>space</kbd></dt><dd>what you can do with what is picked</dd>
      <dt><kbd>/</kbd></dt><dd>do or find anything. <span class="cream">/help</span> has recipes, step by step</dd>
      <dt><kbd>@</kbd></dt><dd>write to one agent. to all of them: just write</dd></dl>${LINE}</div></div>
    <div class="side-panel side-left"><div class="side-body"><div class="boarding"><div class="board" data-zone="board"></div>${LINE}</div></div>
      <div class="side-strip"><div class="side-summary"></div></div></div>
    <div class="side-panel side-right"><div class="side-strip"><div class="side-summary"></div></div>
      <div class="side-body"><div class="session">
        <div class="rail" data-zone="rail"></div>
        <div class="chat focus-glow focus-glow-soft" data-zone="mid" data-k="chat" tabindex="-1">
          <div class="head"></div><div class="log" aria-live="off"></div><div class="decide" hidden></div>${LINE.replace('"find"', '"message"')}
        </div>
        <div class="crew" data-zone="crew"></div></div></div></div>
  </div></div><div class="floor-label"></div>`;

function drawAll() {
  const ids = board.projects.map(p => p.id).join();
  if (floorsBox._ids !== ids) {
    // floors keep their element, so an unsent message survives a new project beside it
    const had = Object.fromEntries([...floorsBox.children].map(el => [el.dataset.id, el]));
    floorsBox.replaceChildren(...board.projects.map(p => {
      if (had[p.id]) return had[p.id];
      const el = document.createElement('section');
      el.dataset.id = p.id;
      el.innerHTML = FLOOR;
      return el;
    }));
    floorsBox._ids = ids;
  }
  const none = !board.projects.length;
  floorsBox.hidden = none;
  start.hidden = !none;
  if (none) drawStart();
  board.projects.forEach((p, i) => { drawTop(p, floor(p)); drawBoard(p, floor(p)); drawSession(p, floor(p), i === cur); if (i !== cur) stackCards(p, floor(p), false); });
  if (!none && look().session) loadSkills();
  floors.show(cur);
  place();
  drawFoot();
  if (pop) redrawPop();
  drawLine();
}

function drawStart() {
  if (put(start, `<div class="note"><span class="cream">smortboard</span> <span class="dim">no project yet</span>
    <p>a project is one git repo on this computer. it gets a board, and a crew of agents for each card.</p>
    <div class="acts"><button class="toggle prime" data-do="AddProject">enter: add a project</button>${board.accounts.length ? '' : ' <button class="toggle" data-do="AddAccount">add an account</button>'} <button class="toggle" data-do="Help">help</button></div><div class="missing"></div></div>`)) loadMissing();
}
async function loadMissing() {
  const rows = (await call('GET', '/checks')).filter(row => !row.ok);
  const box = $('.missing', start);
  if (box && rows.length) box.innerHTML = `<hr><div class="dim">before a session can run:</div><ul>${rows.map(row => `<li>${esc(row.fix)}</li>`).join('')}</ul>`;
}

function progress(p) {
  const all = p.cards.filter(card => card.status !== 'rejected');
  return all.length ? `${lane(p, 'accepted').length} of ${plural(all.length, 'card')} done` : 'no cards';
}
function drawTop(p, el) {
  const need = waiting(p), open = p.sessions.filter(s => !quiet(s)).length;
  $('.title', el).textContent = p.name;
  $('.note .name', el).textContent = p.name;
  const run = $('.run', el);
  run.textContent = isStopped() ? 'resume board' : 'stop board';
  run.title = isStopped() ? 'every session it stopped goes on' : 'every session of every project, and nothing starts by itself';
  run.classList.toggle('held', isStopped());
  $('.stage', el).classList.toggle('edge-pulse', p.merge === 'free');
  const needs = need ? `${need} need${need > 1 ? '' : 's'} you` : '';
  put($('.need', el), (p.merge === 'free' ? '<span class="free">free merge</span>' : '') + (needs ? `<span>${needs}</span>` : ''));
  put($('.accounts', el), board.accounts.filter(a => a.windows.length || a.limited_until).map(a => `<span class="account" title="${esc(a.lab)} ${esc(a.name)}">${sign(a.lab)}${a.windows.map(meter).join('')}${a.limited_until ? `<span class="dim">back ${clock(a.limited_until)}</span>` : ''}</span>`).join(''));
  $('.sum', el).textContent = `· ${progress(p)} · ${plural(open, 'session')}${needs ? ' · ' + needs : ''}`;
  put($('.floor-label', el), `<span class="cream">${esc(p.name)}</span><span class="dim">${progress(p)}, ${plural(open, 'session')}</span><span style="color:var(--vanilla)">${needs || '&nbsp;'}</span>`);
}

const REASONS = {
  TESTS_FAILED: 'tests fail', REVIEW_REJECTED: 'review objects', DISAGREEMENT: 'they disagree', MERGE_CONFLICT: 'conflict',
  LIMIT: 'at a limit', LIMIT_WAIT: 'waits for a limit', STOPPED: 'stopped', RESTARTED: 'restarted',
  YOURS_TO_MERGE: 'yours to merge', BAD_LOGIN: 'login refused', NOTHING_BUILT: 'nothing built',
};
const doneSteps = s => s.steps.filter(step => step.state === 2).length;
function cardFoot(p, card) {
  const s = sessionOf(p, card.id);
  if (card.reason) return [REASONS[card.reason] || esc(card.reason.toLowerCase().replaceAll('_', ' ')), ''];
  const before = card.waits_for.map(id => cardById(p, id)).filter(x => x && x.status !== 'accepted');
  if (card.status === 'to do' && s?.state === 'queued') return ['queued', ''];
  if (card.status === 'to do' && before.length) return [`waits for ${esc(before[0].title)}${before.length > 1 ? ` and ${before.length - 1} more` : ''}`, ''];
  if (card.status === 'to do' && card.starts) {
    // with a pull request accepted means merged, so only the others can still be missing
    const loose = card.waits_for.map(id => cardById(p, id)).filter(x => x && !x.pr_url);
    return [loose.length ? `starts once ${esc(loose.map(x => x.title).join(' and '))} is merged into ${esc(p.base)}` : 'starts soon', ''];
  }
  if (!s || card.status === 'to do') return ['not started', ''];
  if (card.status === 'accepted' || card.status === 'rejected') return [card.pr_url ? 'pr ' + card.pr_url.split('/').pop() : 'closed', ''];
  return [s.state === 'queued' ? 'queued' : plural(s.agents.length, 'agent'), s.steps.length ? `${doneSteps(s)} of ${s.steps.length}` : 'new'];
}

function drawBoard(p, el) {
  put($('.side-left .side-summary', el), '<button class="plain strip-head" data-do="Comma" aria-label="slide the board in"><kbd>,</kbd><span class="long">board</span></button>' + LANES.map(name => {
    const n = lane(p, name).length;
    return `<button class="plain lane ${n ? '' : 'none'}" data-lane="${name}" style="--c:${laneColor(name)}"><span class="count">${n}</span><span>${name}</span></button>`;
  }).join(''));
  const box = $('.board', el);
  if (!box._stacks) {
    // the columns stay, so a card can move from where it was drawn last
    box.innerHTML = LANES.map(name => `<div class="col"><h2><span>${name}</span><button class="toggle" data-spread="${name}" hidden></button><span class="count"></span></h2><div class="cards"></div>${name === 'to do' ? '<button class="toggle fresh focus-glow" data-card="new" data-k="card:new">new card</button>' : ''}</div>`).join('');
    box._stacks = LANES.map((name, i) => makeStack($('.cards', box.children[i]), {
      face: cardFace, sign: card => card.look, label: card => card.title, edge: () => name === 'to do' ? 'var(--grey-border)' : laneColor(name),
      onPile: (side, cards) => spread(name, cards.at(side === 'above' ? -1 : 0)),
      onRest: () => { if (pop?.kind === 'menu') placeMenu(); },
    }));
    // a narrower column has smaller cards and a lower one holds fewer
    let timer = 0;
    new ResizeObserver(() => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        const now = board.projects.find(x => x.id === el.dataset.id);
        if (!now) return;
        stackCards(now, el, false);
        if (now === project()) focusNow();
      }, 80);
    }).observe(box);
  }
  LANES.forEach((name, i) => { $('.count', box.children[i]).textContent = lane(p, name).length; });
}

function cardFace(card) {
  const el = document.createElement('button');
  el.className = 'card focus-glow';
  Object.assign(el.dataset, {card: card.id, k: `card:${card.id}`});
  if (card.lane !== 'to do') el.style.setProperty('--c', laneColor(card.lane));
  el.innerHTML = card.look;
  return el;
}

// each lane as a stack: whole cards, then overlapping ones, then a pile above and below
function stackCards(p, el, animate = true) {
  const box = $('.board', el), l = look(p), picked = l.board && inBoard(l) ? l.focus.slice(5) : null;
  // spread out only for as long as the focus is in it
  if (l.spread && !lane(p, l.spread).some(card => card.id === picked)) l.spread = null;
  LANES.forEach((name, i) => {
    const col = box.children[i], head = $('h2', col), fresh = $('.fresh', col), stack = box._stacks[i];
    const items = lane(p, name).map(card => {
      const [left, right] = cardFoot(p, card);
      return {id: card.id, title: card.title, lane: name, look: `<div class="card-head" title="${esc(card.title)}"><div class="card-title">${esc(card.title)}</div></div><div class="h-divider"></div><div class="card-body"><div>${esc(card.body)}</div></div><div class="h-divider"></div><div class="card-foot"><span title="${left}">${left}</span><span>${right}</span></div>`};
    });
    const at = items.findIndex(card => card.id === picked), css = getComputedStyle(box);
    const height = box.clientHeight - parseFloat(css.paddingTop) - parseFloat(css.paddingBottom) - head.offsetHeight
      - parseFloat(getComputedStyle(head).marginBottom) - (fresh ? fresh.offsetHeight + parseFloat(getComputedStyle(fresh).marginTop) : 0);
    stack.draw({items, focus: at < 0 ? null : at, height, open: l.spread === name, animate});
    // piles open with a click on them, so only an overlapping lane needs the button
    const button = $('[data-spread]', head);
    button.hidden = stack.regime() !== 2 && l.spread !== name;
    button.textContent = l.spread === name ? 'collapse' : 'expand';
  });
}

function spread(name, card) {
  typing = false;
  land(`card:${card.id}`);
  look().spread = name;
}

function box(s, i) {
  const busy = s.agents.filter(a => a.state === 'working').length, n = s.agents.length;
  return `<button class="plain box" data-open="${s.id}" title="${esc(s.last || '')}" style="--c:var(${STATE_COLOR[s.state]})"><span class="row"><span>${i + 1}</span><span>${STATE_WORD[s.state]}</span></span><span class="name">${esc(s.name)}</span><span class="dim">${busy ? `${busy} of ${n} busy` : plural(n, 'agent')}</span></button>`;
}

function drawSession(p, el, here) {
  const need = waiting(p), work = p.sessions.filter(s => s.state === 'working').length, list = shown(p), s = session(p);
  put($('.side-right .side-summary', el), `<button class="plain strip-head" data-do="Period" aria-label="slide the session in"><kbd>.</kbd><span ${need ? 'style="color:var(--vanilla)"' : ''}>${need ? `${need} need${need > 1 ? '' : 's'} you` : work ? work + ' working' : 'all quiet'}</span></button>${list.filter(x => !quiet(x)).map(x => box(x, list.indexOf(x))).join('')}`);
  put($('.rail', el), '<div class="dim">sessions</div>' + list.map((x, i) => `<button class="plain entry focus-glow focus-glow-soft ${x === s ? 'on' : ''}" data-open="${x.id}" data-k="sess:${x.id}" data-r="${x.id}"><span class="pip ${x.state === 'waiting' ? 'full' : ''}" style="--c:var(${STATE_COLOR[x.state]})">${i + 1}</span><span>${esc(x.name)}</span></button>`).join('') + '<button class="toggle" data-do="NewSession" data-k="new" data-r="new">new session</button>');
  if (!s) {
    put($('.head', el), '<span class="dim">no session yet. begin a new one, or open a card.</span>');
    put($('.crew', el), '');
    $('.decide', el).hidden = true;
    $('.chat', el).classList.remove('edge-pulse');
    if ($('.log', el)._of) { $('.log', el)._of = ''; $('.log', el).replaceChildren(); }
    return;
  }
  swapDraft($('.chat textarea', el), s.id);
  drawHead(p, el, s);
  drawCrew(p, el, s);
  if (here) drawLog(p, el, s);
}

function drawHead(p, el, s) {
  const card = cardById(p, s.card_id), n = s.steps.length, done = doneSteps(s), about = [];
  if (n) about.push(`<span title="steps finished, out of the steps the crew planned">${Math.round(done / n * 100)}% done <span class="dim">${done} of ${n} steps</span></span>`);
  about.push(`<span>${s.messages} <span class="dim">messages</span></span>`);
  if (card) about.push(`<span class="dim">planning ${s.planning}, review ${s.reviewing}</span>`);
  put($('.head', el), `<button class="plain about focus-glow focus-glow-soft" ${card ? 'data-do="CardDetails" data-k="cardof" data-r="head"' : 'tabindex="-1"'}><span class="line"><span class="cream">${esc(s.name)}</span><span style="color:var(${STATE_COLOR[s.state]})">${s.ended ? 'ended' : STATE_WORD[s.state]}</span>${about.join('')}</span><div class="dim its">${card ? esc(card.title) : s.mode === 'plan' ? 'plan mode. nothing is built until you accept a plan' : 'no card, just talking'}</div></button><button class="toggle" data-do="WhoTalks" data-k="talk" data-r="head">who talks</button>`);
}

function drawCrew(p, el, s) {
  const picked = look(p).agent[s.id] || '';
  $('.chat', el).classList.toggle('edge-pulse', s.mode === 'plan');
  const open = s.proposed && openPlan(s);
  $('.decide', el).hidden = !open;
  put($('.decide', el), open ? `<span>plan ${open.number} is ready</span>` + [['AcceptPlan', 'accept', 'prime'], ['Revise', 'revise', ''], ['RejectPlan', 'reject', '']].map(([run, name, look]) => `<button class="toggle ${look} focus-glow focus-glow-soft" data-do="${run}" data-k="plan:${name}" data-r="decide">${name}</button>`).join('') : '');
  put($('.crew', el), [null, ...s.agents].map(a => {
    const name = a ? a.name : '', full = Math.round(a?.context_pct || 0);
    const total = a ? a.tokens : s.agents.reduce((sum, x) => sum + x.tokens, 0);
    return `<button class="plain member focus-glow focus-glow-soft ${a ? '' : 'all'} ${a && s.mode === 'plan' && !plansHere(a) ? 'resting' : ''} ${name === picked ? 'on' : ''} ${full > 80 ? 'high' : ''}" data-agent="${esc(name)}" data-k="tab:${esc(name)}" data-r="a${esc(name)}" ${a ? `title="${esc(a.lab)} ${esc(a.label)}, ${a.effort || 'no'} effort, ${JOBS[a.job]}, ${a.state}${a.cost_usd ? `, $${a.cost_usd.toFixed(2)}` : ''}"` : ''}>${a ? sign(a.lab) + tag(name) + (a.state === 'idle' ? '' : `<span class="dot full" style="--c:var(${STATE_COLOR[a.state] || '--rejected'})"></span>`) : '<span>everyone</span>'}<span class="used" title="tokens used in this session">${kilo(total)}</span>${a ? `<span class="context" title="how full its context is">${full}%</span><span class="fill"><i style="width:${Math.min(100, full)}%"></i></span>` : ''}</button>`;
  }).join('') + stepsView(s) + history(s));
}
const STEP_COLOR = ['--todo', '--doing', '--accepted'];
const stepsView = s => s.steps.length ? `<div class="tasks"><div class="dim">${doneSteps(s)} of ${plural(s.steps.length, 'step')}</div><div class="steps">${s.steps.map(step => `<span class="dot ${step.state ? 'full' : ''}" style="--c:var(${STEP_COLOR[step.state]})"></span><span class="${step.state === 2 ? 'dim' : 'cream'}">${esc(step.text)}</span>`).join('')}</div></div>` : '';

// every version of the plan, the newest on top. enter opens one
const history = s => s.plans.length ? `<div class="versions"><div class="dim">plans</div>${s.plans.map(v => `<button class="plain version ${v.state} focus-glow focus-glow-soft" data-do="Version" data-k="ver:${v.number}" data-r="ver:${v.number}"><span class="line"><span class="cream">${v.number}</span><span>${esc(v.author)}</span><span class="how">${HOW[v.state]}</span></span><span class="dim">${esc(v.what || 'from before')}</span></button>`).join('')}</div>` : '';

const KINDS = {approach: 'its approach', design: 'the plan', plan: 'the finished plan', review: 'its review', note: 'a note'};
function lineOf(m) {
  if (m.kind === 'you') return `<p class="you">❯ ${m.target === 'everyone' ? '' : `<span class="dim">to ${esc(m.target)}:</span> `}${linked(m.text)}</p>`;
  if (m.kind === 'handover') return `<p class="tool">· ${esc(m.author)} notes for later: ${esc(m.text)}</p>`;
  if (m.kind === 'tool') return `<p class="tool">· ${esc(m.author)} ${esc(m.text)}</p>`;
  if (m.kind === 'sys' || m.kind === 'test') return `<p class="sys">${linked(m.text)}</p>`;
  if (m.kind === 'ask') return `<div class="ask">${esc(m.author)} asks you: ${rich(m.text)}</div>`;
  const n = m.data.objection;
  const what = KINDS[m.kind] || {objection: `objection ${n}`, answer: `on objection ${n}`, verdict: `on objection ${n}`}[m.kind];
  const to = m.target === 'everyone' || n ? '' : ` <span class="dim">→ ${esc(m.target)}</span>`;
  return `<div class="${KINDS[m.kind] && m.kind !== 'note' ? 'block' : ''}">${tag(m.author)}${to}${what ? ` <span class="dim">${what}</span>` : ''}  ${rich(m.text)}</div>`;
}
// a question to the user shows everywhere, or a session needs you and nothing says why
const concerns = (m, name) => m.kind === 'ask' || m.author === name || m.target === name || (m.kind === 'you' && m.target === 'everyone');

const toUser = m => m.kind === 'you' || m.target === 'you';
function logHead(name) {
  const lines = [];
  if (name) lines.push(`only what ${esc(name)} said, did and heard, and every question to you. what you type here goes to ${esc(name)} alone.`);
  if (quietChat) lines.push('focus: only what is said to you. /focus shows every step again.');
  return lines.map(line => `<p class="dim">${line}</p>`).join('');
}

function drawLog(p, el, s) {
  const log = $('.log', el), name = look(p).agent[s.id] || '', of = `${s.id} ${name} ${quietChat}`, all = talks[s.id] || [];
  const atEnd = log.scrollTop + log.clientHeight > log.scrollHeight - 40;
  if (log._of !== of) {
    log._of = of;
    log._last = 0;
    log.innerHTML = logHead(name);
  }
  const more = all.filter(m => m.id > log._last && (!name || concerns(m, name)) && (!quietChat || toUser(m)));
  const first = !log._last;
  if (all.length) log._last = all[all.length - 1].id;
  if (more.length) log.insertAdjacentHTML('beforeend', more.map(lineOf).join(''));
  if (first || (more.length && atEnd)) log.scrollTop = log.scrollHeight;
}

// who talked to whom, counted from the transcript
function talkMap(s) {
  const names = ['you', ...s.agents.map(a => a.name)], edges = {}, pair = (a, b) => [a, b].sort((x, y) => names.indexOf(x) - names.indexOf(y)).join('|');
  let last = '';
  const count = (a, b) => {
    if (a === b || !names.includes(a) || !names.includes(b)) return;
    last = pair(a, b);
    edges[last] = (edges[last] || 0) + 1;
  };
  for (const m of talks[s.id] || []) {
    if (['tool', 'sys', 'test', 'handover'].includes(m.kind)) continue;
    (m.target === 'everyone' ? names : [m.target]).forEach(name => count(m.author, name));
  }
  const at = name => {
    const turn = names.indexOf(name) / names.length * 2 * Math.PI - Math.PI / 2;
    return [133 + 84 * Math.cos(turn), 100 + 78 * Math.sin(turn)];
  };
  const lines = Object.entries(edges).map(([ends, n]) => {
    const [a, b] = ends.split('|').map(at), x = a[0] * 0.64 + b[0] * 0.36, y = a[1] * 0.64 + b[1] * 0.36;
    return `<line x1="${a[0]}" y1="${a[1]}" x2="${b[0]}" y2="${b[1]}" stroke="var(${ends === last ? '--cream' : '--grey-border'})" stroke-width="${Math.min(8, 1 + n / 2)}"/><rect x="${x - 9}" y="${y - 9}" width="18" height="18" fill="var(--bg)"/><text x="${x}" y="${y + 3}" text-anchor="middle">${n}</text>`;
  });
  const nodes = names.map((name, i) => {
    const [x, y] = at(name), w = name.length * 5.6 + 14;
    return `<g><rect x="${x - w / 2}" y="${y - 13}" width="${w}" height="26" fill="var(${i ? '--accent-on' : '--panel-row'})" stroke="var(--cream)" stroke-width="2"/><text x="${x}" y="${y + 3}" text-anchor="middle" style="fill:var(${i ? '--accent-on-text' : '--cream'})">${esc(name)}</text></g>`;
  });
  return `<svg class="net" viewBox="-6 0 278 204" role="img" aria-label="who talks to whom">${lines.join('')}${nodes.join('')}</svg><div class="dim">number = messages between them, bright = the latest</div>`;
}

// panels, the lit control and the crumb: all that changes without new data
function place() {
  const p = project();
  if (!p) return;
  settleFocus();
  const el = floor(), l = look(), onBoard = inBoard();
  $('.well', el).classList.toggle('side-pair', l.board && l.session);
  [['.side-left', l.board, onBoard], ['.side-right', l.session, !onBoard]].forEach(([side, open, on]) => {
    $(side, el).classList.toggle('side-open', open);
    $(side, el).classList.toggle('side-current', open && on);
  });
  stackCards(p, el);
  const s = session(), name = s && (look().agent[s.id] || 'everyone');
  put($('.crumb', el), isShut() ? `<span class="dim">${esc(p.path)}</span>` : onBoard ? '<span class="dim">›</span> board' : `<span class="dim">›</span> ${esc(s?.name || 'sessions')} ${s ? `<span class="dim">›</span> ${esc(name)}` : ''}`);
  for (const line of el.querySelectorAll('.prompt textarea')) line.placeholder = 'type to find something, / for anything else';
  if (s) $('.chat textarea', el).placeholder = s.phase === 'new' && s.card_id ? 'say go, or what to watch out for' : 'just write. / does something, @ is someone';
  focusNow();
}

function focusNow() {
  if (pop || floors.isOverview() || !project()) return;
  if (isShut() && !typing) { document.activeElement?.blur(); return; }
  const target = typing ? input() : control(look().focus);
  if (!target || target === document.activeElement) return;
  target.focus({preventScroll: true});
  if (!typing) target.scrollIntoView({block: 'nearest', inline: 'nearest'});
}

function drawFoot() {
  const p = project();
  // left alone when nothing changed: a redraw between press and release would swallow the click
  put(foot, (online ? '' : '<span class="flash">no connection to smortboard. is it still running?</span>') + (flashText ? `<span class="flash">${esc(flashText)}</span>` : '') + (p ? footKeys(p) : ''));
}
// controls that enter presses; on anything else in a session it starts a message
const PRESS = /^(cardof|talk|new|plan:.*|ver:.*)$/;
function footKeys(p) {
  if (floors.isOverview()) return key('↑ ↓', 'pick a project') + key('enter', 'go in') + key('space', 'what i can do here') + key('esc', 'back');
  if (typing && lineList()) return key('↑ ↓', 'choose') + key('enter', 'take it') + key('esc', 'back');
  if (typing) return (talking() ? key('enter', 'send') + key('shift enter', 'new line') : '') + key('esc', 'stop writing');
  const on = look().focus, shut = isShut(), panels = slideKey(',', 'board', 'Comma') + slideKey('.', 'session', 'Period') + key('shift ↑ ↓', 'project');
  if (shut) return panels + key('/', 'do or find anything');
  const verb = on === 'card:new' ? 'write one' : inBoard() ? 'its session' : /^ver:/.test(on) ? 'read it' : PRESS.test(on) || !session() ? 'press' : 'write';
  return key('← ↑ ↓ →', 'move') + key('enter', verb) + key('space', 'what i can do here') + key('/', 'do or find anything') + (talking() ? key('@', 'someone') : '') + key('esc', 'back') + panels;
}

// the page out of the state. everything here only draws; keys.js and dialogs.js change things

const $ = (query, root = document) => root.querySelector(query);
const floorsBox = $('#floors'), foot = $('#foot'), veil = $('#veil'), start = $('#start');
const esc = text => String(text ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);
const linked = text => esc(text).replace(/https:\/\/[^\s<>&]+[^\s<>&.,;:!?)]/g, url => `<a href="${url}" target="_blank" rel="noreferrer">${url}</a>`);
const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const kilo = n => n < 1000 ? `${n}` : n < 1e6 ? `${Math.round(n / 1000)}k` : `${(n / 1e6).toFixed(1)}m`;
const tag = name => `<span class="name-tag">${esc(name)}</span>`;
const key = (k, text) => `<span><kbd>${k}</kbd> ${text}</span>`;

// one plain sign per lab, drawn here. not their logos
const SIGNS = {
  claude: '<path d="M9 1v16M1 9h16M3.3 3.3l11.4 11.4M14.7 3.3L3.3 14.7"/>',
  codex: '<path d="M9 1.5l6.5 3.75v7.5L9 16.5l-6.5-3.75v-7.5z"/>',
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

const FLOOR = `<div class="stage">
  <div class="top"><button class="title" data-do="Home"></button><span class="crumb"></span><span class="sp"></span><span class="need"></span><span class="accounts"></span></div>
  <div class="well">
    <div class="rest"><div class="note"><span class="cream name"></span> <span class="dim sum"></span><dl>
      <dt><kbd>,</kbd></dt><dd>the board, in from the left</dd>
      <dt><kbd>.</kbd></dt><dd>the session, in from the right. both can be open</dd>
      <dt><kbd>← ↑ ↓ →</kbd></dt><dd>move through what is open</dd>
      <dt><kbd>shift ↑ ↓</kbd></dt><dd>the project above or below, <kbd>p</kbd> shows all</dd>
      <dt><kbd>enter</kbd></dt><dd>go in: a card's session, type a message</dd>
      <dt><kbd>esc</kbd></dt><dd>come back out, one step at a time</dd>
      <dt><kbd>n</kbd></dt><dd>something new: a card on the board, else a session</dd>
      <dt><kbd>l</kbd></dt><dd>the plan: talk it through, then turn it into cards</dd>
      <dt><kbd>o</kbd></dt><dd>settings and accounts</dd></dl></div></div>
    <div class="side-panel side-left"><div class="side-body"><div class="board" data-zone="board"></div></div>
      <div class="side-strip"><button class="side-handle" data-do="Comma" aria-label="slide the board back"><kbd>,</kbd><span>←</span></button><div class="side-summary"></div></div></div>
    <div class="side-panel side-right"><div class="side-strip"><button class="side-handle" data-do="Period" aria-label="slide the session back"><kbd>.</kbd><span>→</span></button><div class="side-summary"></div></div>
      <div class="side-body"><div class="session">
        <div class="rail" data-zone="rail"></div>
        <div class="chat focus-glow focus-glow-soft" data-zone="mid" data-k="chat" data-t="chat" tabindex="-1">
          <div class="head"></div><div class="log" aria-live="off"></div><div class="commands" hidden></div>
          <label class="say focus-glow focus-glow-soft focus-glow-within"><span class="cream to"></span><textarea rows="1" autocomplete="off" spellcheck="false" aria-label="message"></textarea></label>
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
  board.projects.forEach((p, i) => { drawTop(p, floor(p)); drawBoard(p, floor(p)); drawSession(p, floor(p), i === cur); });
  floors.show(cur);
  place();
  drawFoot();
  if (pop) redrawPop();
  drawMenu();
}

function drawStart() {
  if (put(start, `<div class="note"><span class="cream">smortboard</span> <span class="dim">no project yet</span>
    <p>a project is one git repo on this computer. it gets a board, and a crew of agents for each card.</p>
    <button class="toggle prime" data-do="AddProject">n: add a project</button><div class="missing"></div></div>`)) loadMissing();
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
  put($('.board', el), LANES.map(name => `<div class="col"><h2><span>${name}</span><span>${lane(p, name).length}</span></h2>${lane(p, name).map(card => {
    const [left, right] = cardFoot(p, card);
    return `<button class="slip focus-glow" data-card="${card.id}" data-k="card:${card.id}" ${name === 'to do' ? '' : `style="--c:${laneColor(name)}"`}><div class="t">${esc(card.title)}</div><div class="f"><span>${left}</span><span>${right}</span></div></button>`;
  }).join('')}</div>`).join(''));
}

function box(s, i) {
  const busy = s.agents.filter(a => a.state === 'working').length, n = s.agents.length;
  return `<button class="plain box" data-open="${s.id}" title="${esc(s.last || '')}" style="--c:var(${STATE_COLOR[s.state]})"><span class="row"><span>${i + 1}</span><span>${STATE_WORD[s.state]}</span></span><span class="name">${esc(s.name)}</span><span class="dim">${busy ? `${busy} of ${n} busy` : plural(n, 'agent')}</span></button>`;
}

function drawSession(p, el, here) {
  const need = waiting(p), work = p.sessions.filter(s => s.state === 'working').length, list = shown(p), s = session(p);
  put($('.side-right .side-summary', el), `<button class="plain strip-head" data-do="Period" aria-label="slide the session in"><kbd>.</kbd><span ${need ? 'style="color:var(--vanilla)"' : ''}>${need ? `${need} need${need > 1 ? '' : 's'} you` : work ? work + ' working' : 'all quiet'}</span></button>${list.filter(x => !quiet(x)).map(x => box(x, list.indexOf(x))).join('')}`);
  put($('.rail', el), '<div class="dim">sessions</div>' + list.map((x, i) => `<button class="plain entry focus-glow focus-glow-soft ${x === s ? 'on' : ''}" data-open="${x.id}" data-k="sess:${x.id}" data-r="${x.id}" data-t="${esc(x.name)}"><span class="pip ${x.state === 'waiting' ? 'full' : ''}" style="--c:var(${STATE_COLOR[x.state]})">${i + 1}</span><span>${esc(x.name)}</span></button>`).join('') + '<button class="toggle" data-do="NewSession" data-k="new" data-r="new" data-t="new session">new session</button>');
  if (!s) {
    put($('.head', el), '<span class="dim">no session yet. <kbd>n</kbd> starts one, or open a card.</span>');
    put($('.crew', el), '');
    if ($('.log', el)._of) { $('.log', el)._of = ''; $('.log', el).replaceChildren(); }
    return;
  }
  swapDraft($('textarea', el), s.id);
  drawHead(p, el, s);
  drawCrew(p, el, s);
  if (here) drawLog(p, el, s);
}

function drawHead(p, el, s) {
  const card = cardById(p, s.card_id), n = s.steps.length, done = doneSteps(s), about = [];
  if (n) about.push(`<span title="steps finished, out of the steps the crew planned">${Math.round(done / n * 100)}% done <span class="dim">${done} of ${n} steps</span></span>`);
  about.push(`<span>${s.messages} <span class="dim">messages</span></span>`);
  if (card) about.push(`<span class="dim">planning ${s.planning}, review ${s.reviewing}</span>`);
  put($('.head', el), `<button class="plain about focus-glow focus-glow-soft" ${card ? 'data-do="CardDetails" data-k="cardof" data-r="head" data-t="its card"' : 'tabindex="-1"'}><span class="line"><span class="cream">${esc(s.name)}</span><span style="color:var(${STATE_COLOR[s.state]})">${s.ended ? 'ended' : STATE_WORD[s.state]}</span>${about.join('')}</span><div class="dim its">${card ? esc(card.title) : s.kind === 'plan' ? planState(p.plan) : 'no card, just talking'}</div></button><button class="toggle" data-do="KeyV" data-k="talk" data-r="head" data-t="who talks">who talks</button>`);
}

function drawCrew(p, el, s) {
  const picked = look(p).agent[s.id] || '';
  $('.session', el).classList.toggle('planning', s.kind === 'plan');
  put($('.crew', el), [null, ...s.agents].map(a => {
    const name = a ? a.name : '', full = Math.round(a?.context_pct || 0);
    const total = a ? a.tokens : s.agents.reduce((sum, x) => sum + x.tokens, 0);
    return `<button class="plain member focus-glow focus-glow-soft ${a ? '' : 'all'} ${name === picked ? 'on' : ''} ${full > 80 ? 'high' : ''}" data-agent="${esc(name)}" data-k="tab:${esc(name)}" data-r="a${esc(name)}" data-t="${esc(name || 'everyone')}" ${a ? `title="${esc(a.lab)} ${esc(a.label)}, ${a.effort || 'no'} effort, ${JOBS[a.job]}, ${a.state}${a.cost_usd ? `, $${a.cost_usd.toFixed(2)}` : ''}"` : ''}>${a ? sign(a.lab) + tag(name) + (a.state === 'idle' ? '' : `<span class="dot full" style="--c:var(${STATE_COLOR[a.state] || '--rejected'})"></span>`) : '<span>everyone</span>'}<span class="used" title="tokens used in this session">${kilo(total)}</span>${a ? `<span class="context" title="how full its context is">${full}%</span><span class="fill"><i style="width:${Math.min(100, full)}%"></i></span>` : ''}</button>`;
  }).join('') + (s.kind === 'plan' ? planView(p) : stepsView(s)));
}
const STEP_COLOR = ['--todo', '--doing', '--accepted'];
const stepsView = s => s.steps.length ? `<div class="tasks"><div class="dim">${doneSteps(s)} of ${plural(s.steps.length, 'step')}</div><div class="steps">${s.steps.map(step => `<span class="dot ${step.state ? 'full' : ''}" style="--c:var(${STEP_COLOR[step.state]})"></span><span class="${step.state === 2 ? 'dim' : 'cream'}">${esc(step.text)}</span>`).join('')}</div></div>` : '';

const planState = plan => !plan.number ? 'the plan of this project. nothing is written yet' : `the plan, version ${plan.number}. ${plan.difference.length ? 'not on the board yet' : 'the board says the same'}`;
// the plan beside the talk: its text, then its cards with what an approval would do to each
function planView(p) {
  const plan = p.plan, what = Object.fromEntries(plan.difference.map(x => [x.key, x.what]));
  const cards = plan.cards.map(row => {
    const card = p.cards.find(x => x.plan_key === row.key), status = what[row.key] || card?.status || 'new';
    const color = {new: '--cream', changed: '--vanilla'}[status], after = row.after.map(k => plan.cards.find(x => x.key === k)?.title);
    return `<button class="slip focus-glow focus-glow-soft" data-do="EditPlan" data-k="pc:${esc(row.key)}" data-r="pc:${esc(row.key)}" data-t="${esc(row.title)}" style="--c:${color ? `var(${color})` : laneColor(status)}"><div class="t">${esc(row.title)}</div><div class="dim brief">${esc(row.body)}</div><div class="f"><span>${status}</span><span>${after.length ? `after ${esc(after.join(', '))}` : ''}</span></div></button>`;
  }).join('');
  const gone = plan.difference.filter(x => x.what === 'dropped').map(x => `<div class="dim">${esc(x.title)}: dropped</div>`).join('');
  return `<div class="plan"><button class="plain planned focus-glow focus-glow-soft" data-do="EditPlan" data-k="plan" data-r="plan" data-t="the plan">${plan.text ? linked(plan.text) : '<span class="dim">no text yet. say what you want to have, or write here yourself.</span>'}</button>${cards}${gone}${plan.number ? '<button class="toggle prime" data-do="Approve" data-k="approve" data-r="approve" data-t="approve">a: approve</button>' : ''}</div>`;
}

const KINDS = {approach: 'its approach', design: 'the plan', review: 'its review', note: 'a note'};
function lineOf(m) {
  if (m.kind === 'you') return `<p class="you">❯ ${m.target === 'everyone' ? '' : `<span class="dim">to ${esc(m.target)}:</span> `}${linked(m.text)}</p>`;
  if (m.kind === 'handover') return `<p class="tool">· ${esc(m.author)} notes for later: ${esc(m.text)}</p>`;
  if (m.kind === 'tool') return `<p class="tool">· ${esc(m.author)} ${esc(m.text)}</p>`;
  if (m.kind === 'sys' || m.kind === 'test') return `<p class="sys">${linked(m.text)}</p>`;
  if (m.kind === 'ask') return `<p class="ask">${esc(m.author)} asks you: ${linked(m.text)}</p>`;
  const n = m.data.objection;
  const what = KINDS[m.kind] || {objection: `objection ${n}`, answer: `on objection ${n}`, verdict: `on objection ${n}`}[m.kind];
  const to = m.target === 'everyone' || n ? '' : ` <span class="dim">→ ${esc(m.target)}</span>`;
  return `<p class="${KINDS[m.kind] && m.kind !== 'note' ? 'block' : ''}">${tag(m.author)}${to}${what ? ` <span class="dim">${what}</span>` : ''}  ${linked(m.text)}</p>`;
}
const concerns = (m, name) => m.author === name || m.target === name || (m.kind === 'you' && m.target === 'everyone');

function drawLog(p, el, s) {
  const log = $('.log', el), name = look(p).agent[s.id] || '', of = `${s.id} ${name}`, all = talks[s.id] || [];
  const atEnd = log.scrollTop + log.clientHeight > log.scrollHeight - 40;
  if (log._of !== of) {
    log._of = of;
    log._last = 0;
    log.innerHTML = name ? `<p class="dim">only what ${esc(name)} said, did and heard. what you type here goes to ${esc(name)} alone.</p>` : '';
  }
  const more = all.filter(m => m.id > log._last && (!name || concerns(m, name)));
  const first = !log._last;
  if (all.length) log._last = all[all.length - 1].id;
  if (more.length) log.insertAdjacentHTML('beforeend', more.map(lineOf).join(''));
  if (first || (more.length && atEnd)) log.scrollTop = log.scrollHeight;
  $('.to', el).textContent = `${name || 'everyone'} ❯`;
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
  const s = session(), name = s && (look().agent[s.id] || 'everyone');
  put($('.crumb', el), isShut() ? `<span class="dim">${esc(p.path)}</span>` : onBoard ? '<span class="dim">›</span> board' : `<span class="dim">›</span> ${esc(s?.name || 'sessions')} ${s ? `<span class="dim">›</span> ${esc(name)}` : ''}`);
  $('textarea', el).placeholder = !typing ? 'press enter to type here' : s?.phase === 'new' && s.card_id ? 'say go, or what to watch out for' : 'say something, or / for commands';
  focusNow();
}

function focusNow() {
  if (pop || floors.isOverview() || !project()) return;
  if (isShut()) { document.activeElement?.blur(); return; }
  const target = typing ? $('textarea', floor()) : control(look().focus);
  if (!target || target === document.activeElement) return;
  target.focus({preventScroll: true});
  if (!typing) target.scrollIntoView({block: 'nearest', inline: 'nearest'});
}

function drawFoot() {
  const p = project();
  foot.innerHTML = (online ? '' : '<span class="flash">no connection to smortboard. is it still running?</span>') + (flashText ? `<span class="flash">${esc(flashText)}</span>` : '') + (p ? footKeys(p) : '');
}
// controls that enter presses; on anything else it starts a message
const PRESS = /^(cardof|talk|new|approve|plan|pc:.*)$/;
function footKeys(p) {
  if (floors.isOverview()) return key('↑ ↓', 'pick a project') + key('enter', 'go in') + key('n', 'add a project') + key('del', 'take it off the board');
  if (isShut()) return key(',', 'board') + key('.', 'session') + key('shift ↑ ↓', 'other project') + key('p', 'all projects') + key('1-9', 'a session') + key('n', 'new session') + key('l', 'plan') + key('o', 'settings');
  if (typing) return key('enter', 'send') + key('shift enter', 'new line') + key('/', 'commands') + key('@', 'one agent') + key('esc', 'stop typing, move around');
  const zone = zoneOf(look().focus), s = session();
  if (zone === 'board') {
    const card = cardById(p, look().card);
    return arrowKeys() + (card ? key('enter', 'its session') + key('space', 'details') : '') + (card?.status === 'checking' ? key('a', 'accept') : '') + key('n', 'new card') + key('.', look().session ? 'close session' : 'session next to it') + key('l', 'plan') + key('p', 'all projects') + key('esc', 'close');
  }
  if (s?.kind === 'plan') {
    const on = look().focus, does = /^(plan|pc:)/.test(on) ? 'change it' : PRESS.test(on) ? 'press' : 'type';
    return arrowKeys() + key('enter', does) + (on.startsWith('pc:') && !begun(p, on.slice(3)) ? key('del', 'drop it') : '') + (p.plan.number ? key('a', 'approve') : '') + key('esc', 'close') + key('h', 'second partner') + key('e', 'adjust') + key('s', 'skill');
  }
  const press = PRESS.test(look().focus);
  const accept = s && cardById(p, s.card_id)?.status === 'checking' ? key('a', 'accept') : '';
  return arrowKeys() + (s ? key('enter', press ? 'press' : 'type') : '') + key('esc', 'close') + (s ? accept + key('h', 'hire') + key('f', 'fire') + key('e', 'adjust') + key('+ -', 'effort') + key('s', 'skill') + key('t', 'team') + key('v', 'who talks') : '');
}
function arrowKeys() {
  const signs = [['←', 'ArrowLeft'], ['↑', 'ArrowUp'], ['↓', 'ArrowDown'], ['→', 'ArrowRight']];
  const found = signs.map(([k, code]) => [k, nextFocus(code)]).filter(row => row[1]);
  const onBoard = inBoard(), cards = found.filter(([, to]) => onBoard && to.startsWith('card:')).map(row => row[0]).join(' ');
  return (cards ? key(cards, 'cards') : '') + found.filter(([, to]) => !(onBoard && to.startsWith('card:'))).map(([k, to]) =>
    key(k, to.startsWith('scroll:') ? 'scroll' : to.startsWith('card:') ? 'the cards' : esc(control(to)?.dataset.t || ''))).join('');
}

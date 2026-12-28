// the line you type in: a message, or one of our own commands. nothing else is passed to a lab's tool

const COMMANDS = {
  hire: ['bring an agent in', ['lab', 'model', 'effort']],
  fire: ['send an agent home, what it said stays', ['agent']],
  model: ['switch the model of an agent', ['agent', 'model']],
  effort: ['turn the effort up or down', ['agent', 'effort']],
  job: ['who builds, and who plans, reviews or does both', ['agent', 'job']],
  skill: ['run a skill', ['agent', 'skill']],
  message: ['say something to one agent only', ['agent']],
  stop: ['stop an agent, or all of them', ['who']],
  team: ['bring in a team instead of these agents', ['team']],
  save: ['save these agents as a team, for every project', ['name']],
  plan: ['how much they plan before they build', ['planning']],
  review: ['how hard they review', ['reviewing']],
  end: ['end the session, its container goes', []],
};
// nobody builds in the plan, so there is no team and nothing to dial
const commandsOf = s => Object.keys(COMMANDS).filter(name => s.kind !== 'plan' || !/^(job|team|save|plan|review)$/.test(name));
const slug = text => text.replaceAll(' ', '-');
const input = () => $('textarea', floor());
// session id -> what was typed there and not sent
const drafts = {};
let picked = 0, skillsOf = {};

// the agent a command means when none is named
const onlyAgent = s => s.agents.length === 1 ? s.agents[0] : agentOf(s);

function options(kind, words, s, agent) {
  const now = (x, y) => x === y ? 'now' : '';
  if (kind === 'lab') return readyLabs().map(x => [x, plural(lab(x).models.length, 'model')]);
  if (kind === 'model') return lab(words[0] === 'hire' ? words[1] : agent?.lab).models.map(m => [slug(m.label), now(m.id, words[0] !== 'hire' && agent?.model)]);
  if (kind === 'effort') {
    const m = words[0] === 'hire' ? lab(words[1]).models.find(x => slug(x.label) === words[2]) : agent && model(agent.lab, agent.model);
    return (m?.efforts || []).map(x => [x, now(x, words[0] === 'hire' ? m.effort : agent?.effort)]);
  }
  if (kind === 'job') return Object.keys(JOBS).map(x => [x, now(x, agent?.job) || (x === 'both' ? JOBS.both : '')]);
  if (kind === 'skill') return (skillsOf[project().id] || []).map(x => [x.name, x.about]);
  if (kind === 'team') return board.teams.map(t => [t.name, teamLine(t)]);
  if (kind === 'name') return [[slug(words[1] || 'my-team').toLowerCase(), 'type a name']];
  if (LEVELS[kind]) return Object.entries(LEVELS[kind]).map(([x, about]) => [x, now(x, s[kind]) || about]);
  const agents = s.agents.map(a => [a.name, `${a.lab} ${a.label}, ${JOBS[a.job]}`]);
  return kind === 'who' ? [['everyone', ''], ...agents] : agents;
}

// what the menu over the line shows for the text in it, or null for a plain message
function menu() {
  const s = session(), text = input().value;
  if (!s) return null;
  if (/^@\S*$/.test(text)) return {cap: 'talk to one agent', items: options('agent', [], s).filter(([name]) => name.startsWith(text.slice(1))), at: true};
  if (text[0] !== '/' || text.includes('\n')) return null;
  const words = text.slice(1).split(' '), last = words.at(-1), names = commandsOf(s);
  if (words.length === 1) return {cap: 'commands', items: names.filter(name => name.startsWith(last)).map(name => [name, COMMANDS[name][0]]), none: `there is no such command. these are all: ${names.join(', ')}`, before: []};
  if (words[0] === 'message' && words.length > 2) return words.slice(2).join('').trim() ? null : {cap: `to ${words[1]} only`, items: [], none: 'type your message, enter sends it'};
  const known = names.includes(words[0]) && COMMANDS[words[0]];
  if (!known) return {cap: 'commands', items: [], none: `there is no such command. these are all: ${names.join(', ')}`};
  const only = words[0] === 'message' ? null : onlyAgent(s);
  const args = known[1].filter(arg => arg !== 'agent' || !only), i = words.length - 2, kind = args[i];
  if (!kind) return {cap: words[0], items: [], none: 'that is one word too many'};
  const agent = only || s.agents.find(a => a.name === words[1]);
  const about = only && known[1].includes('agent') ? ` ${only.name}` : '';
  return {
    cap: `${words[0]}${about}: pick one`, items: options(kind, words, s, agent).filter(([name]) => name.includes(last)),
    none: 'nothing matches', before: words.slice(0, -1), last: words[0] !== 'message' && i === args.length - 1, only,
  };
}

function drawMenu() {
  const el = floor();
  if (!el || !session()) return;
  const m = typing && !pop ? menu() : null, box = $('.commands', el);
  const to = input().value.match(/^(?:\/message |@)(\S+) /)?.[1];
  $('.to', el).textContent = `${session().agents.some(a => a.name === to) ? to : agentOf(session())?.name || 'everyone'} ❯`;
  box.hidden = !m;
  if (!m) return;
  picked = Math.max(0, Math.min(picked, m.items.length - 1));
  box.innerHTML = `<div class="cap dim">${esc(m.cap)}</div>` + (m.items.map(([name, about], i) => `<button class="plain ${i === picked ? 'on' : ''}" data-take="${i}"><span>${esc(name)}</span><span class="dim">${esc(about)}</span></button>`).join('') || `<div class="cap">${esc(m.none || 'nobody by that name')}</div>`);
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

function take(i) {
  const m = menu(), item = m?.items[i];
  if (!item) return;
  const name = item[0];
  if (m.at) return setLine(`@${name} `);
  if (!m.before.length && !COMMANDS[name][1].length) { setLine(''); return endSession(); }
  if (!m.before.length && name === 'hire') { setLine(''); return openHire(); }
  if (!m.last) return setLine(`/${[...m.before, name].join(' ')} `);
  setLine('');
  const [verb, ...words] = m.before;
  if (m.only && COMMANDS[verb][1].includes('agent')) words.unshift(m.only.name);
  if (verb === 'stop') return command('stop', ...(name === 'everyone' ? [] : [name]));
  command(verb, ...words, name);
}

function endSession() {
  const s = session();
  ask(`end ${s.name}`, 'its container is removed. the transcript and its branch stay.', 'end it', () => command('end'));
}

async function send() {
  const s = session(), text = input().value.trim();
  if (!s || !text) return;
  const direct = text.match(/^(?:\/message |@)(\S+)\s+([\s\S]+)/), named = direct && s.agents.some(a => a.name === direct[1]);
  if (direct && !named) return flash(`there is no ${direct[1]} in this session`);
  setLine('');
  const said = await act('POST', `/sessions/${s.id}/say`, {text: named ? direct[2] : text, to: named ? direct[1] : agentOf(s)?.name || 'everyone'});
  // refused: the words go back into the line, unless something new is there already
  if (said) return;
  if (session()?.id !== s.id) drafts[s.id] ||= text;
  else if (!input().value) setLine(text);
}

function startLine(text) {
  typing = true;
  look().focus = 'chat';
  const draft = input().value;
  if (!draft.trim()) setLine(text);
  else if (draft !== text) flash('this line is not sent yet. enter sends it, or clear it first');
  if (!skillsOf[project().id]) {
    const id = project().id;
    skillsOf[id] = [];
    call('GET', `/projects/${id}/skills`).then(found => { skillsOf[id] = found; drawMenu(); }, () => { delete skillsOf[id]; });
  }
}

// what can be done with whatever is picked, and where one can go. the space menu and the / list both
// read this, so there is one set of actions. an action is {key, name, about, run}; one with choices
// also has `list`, rows of [name, about, run], so / can offer each choice by itself

const choose = (title, list) => ({list, run: () => openMenu(title, list.map(([name, about, run], i) => ({key: i < 9 ? `${i + 1}` : '', name, about, run})))});
const now = (x, y) => x === y ? 'now' : '';
const onCard = (card, run) => still(() => cardById(project(), card.id), run);
const closed = card => /accepted|rejected/.test(card.status);

// a menu can stand open while the board changes, so what it does looks its thing up again
function still(find, run) {
  return () => { const found = find(); found ? run(found) : flash('that is gone meanwhile'); };
}

const accepting = card => card.status === 'checking' && {key: 'a', name: 'accept', about: card.pr_url ? 'merge it' : 'its branch stays yours to merge', run: onCard(card, acceptCard)};
const rejecting = card => !closed(card) && (card.status !== 'to do' || underWay(project(), card)) && {key: 'x', name: 'reject', about: 'the branch stays', run: onCard(card, rejectCard)};
function cardActions(card) {
  const fresh = card.status === 'to do' && !underWay(project(), card);
  return [
    {key: 'o', name: 'open its session', about: 'enter', run: onCard(card, openCardSession)},
    accepting(card),
    fresh && {key: 'g', name: 'go', about: 'its team starts now', run: onCard(card, startCard)},
    fresh && {key: 'e', name: 'edit', about: '', run: onCard(card, openWrite)},
    fresh && {key: 'd', name: 'delete', about: 'nothing was built yet', run: onCard(card, removeCard)},
    {key: 'i', name: 'details', about: 'text, steps, branch', run: () => openCardPop(card)},
    rejecting(card),
  ];
}
function agentActions(s, a) {
  const say = (verb, word) => () => command(verb, a.name, word), m = model(a.lab, a.model);
  const jobs = buildsHere(a) ? [] : Object.entries(JOBS).filter(([x]) => x !== 'builds-plans');
  const models = readyLabs().flatMap(name => lab(name).models.map(x => [`${name} ${x.label}`, name === a.lab ? now(x.id, a.model) : '', () => command('model', a.name, x.id, name)]));
  // whoever plans goes on planning, or plan mode could be left without anybody
  const heirs = buildsHere(a) ? s.agents.filter(x => x !== a).map(x => [x.name, JOBS[x.job], () => command('job', x.name, plansHere(x) ? 'builds-plans' : 'builds')]) : [];
  return [
    {key: 'm', name: 'model', title: 'lab and model', about: `${a.lab} ${a.label}`, list: models, run: () => openPop({kind: 'model', name: a.name, row: 0, values: {lab: a.lab, model: a.model, effort: a.effort}})},
    m.efforts.length && {key: 'e', name: 'effort', about: a.effort, ...choose(`effort of ${a.name}`, m.efforts.map(x => [x, now(x, a.effort), say('effort', x)]))},
    // someone always builds, so the builder's job only changes when another agent takes it over
    heirs.length && {key: 'j', name: 'job', about: JOBS[a.job], ...choose('who builds instead?', heirs)},
    jobs.length && {key: 'j', name: 'job', about: JOBS[a.job], ...choose(`job of ${a.name}`, jobs.map(([x, reads]) => [reads, now(x, a.job), say('job', x)]))},
    !s.card_id && {key: 'l', name: plansHere(a) ? 'no planner' : 'planner', about: plansHere(a) ? 'out of plan mode' : 'takes part in plan mode', run: say('job', FLIP[a.job])},
    skillsOf[project().id]?.length && {key: 's', name: 'skill', about: 'run one now', ...choose(`a skill for ${a.name}`, skillsOf[project().id].map(x => [x.name, x.about, say('skill', x.name)]))},
    {key: 'n', name: 'rename', about: '', run: () => openPop({kind: 'called', name: a.name})},
    {key: 'p', name: 'stop', about: 'until you write to it', run: () => command('stop', a.name)},
    {key: 'f', name: 'fire', about: 'what it said stays', run: () => ask(`fire ${a.name}`, 'it leaves the session. what it said stays.', 'fire', () => command('fire', a.name))},
  ];
}
function sessionActions(s) {
  const card = cardById(project(), s.card_id);
  const level = (verb, kind) => choose(verb === 'planning' ? 'how much they plan' : 'how hard they review', Object.entries(LEVELS[kind]).map(([x, about]) => [x, now(x, s[kind]) || about, () => command(verb, x)]));
  const hires = readyLabs().flatMap(name => lab(name).models.map(m => [`${name} ${m.label}`, '', () => command('hire', name, m.id, m.effort || '', 'both')]));
  return [
    s.hold === 'REPAIR' && {key: 'g', name: 'repair', title: 'the repo, and go on', about: 'the repo, and go on', run: () => command('repair')},
    ...planActions(s),
    card && accepting(card),
    {key: 'h', name: 'hire', about: 'another agent', list: hires, run: () => openHire()},
    {key: 't', name: 'team', about: 'who works here', list: board.teams.map(t => [t.name, teamLine(t), () => command('team', t.name)]), run: () => openTeam(s)},
    card && s.phase === 'new' && {key: 'p', name: 'planning', about: s.planning, ...level('planning', 'planning')},
    card && {key: 'r', name: 'review', about: s.reviewing, ...level('review', 'reviewing')},
    {key: 'n', name: 'rename', about: 'this session', run: () => openPop({kind: 'title', name: s.name})},
    !card && {key: 'b', name: 'turn based', title: 'who answers a message to everyone', about: s.at_once ? 'off, all answer at once' : 'on, one after another', run: () => command('turns', s.at_once ? 'on' : 'off')},
    {key: 'f', name: 'focus', title: 'only what is said to you', about: quietChat ? 'off, show every step again' : 'only what is said to you', run: () => setFocus(!quietChat)},
    {key: 'v', name: 'who talks', about: 'to whom, and how often', run: () => openPop({kind: 'talk'})},
    card && {key: 'i', name: 'its card', about: 'text, steps, branch', run: () => openCardPop(card)},
    {key: 'u', name: 'push', title: `branch ${s.branch} to origin`, about: s.push ? 'now, and auto on' : 'to origin now', list: [['push now', `${s.branch} to origin`, () => command('push')], [s.push ? 'auto push off' : 'auto push on', s.push ? 'stop after each turn' : 'after every turn', () => command('push', s.push ? 'off' : 'on')]], run: () => command('push')},
    s.stopped
      ? {key: 's', name: 'resume', title: 'everyone', about: 'carry on where it stopped', run: () => command('resume')}
      : {key: 's', name: 'stop', title: 'everyone', about: 'everyone, until you write', run: () => command('stop')},
    card && rejecting(card),
    !s.ended && {key: 'q', name: 'end', about: 'its container goes, the talk stays', run: endSession},
    !card && {key: 'd', name: 'delete', about: 'the talk goes too', run: deleteSession},
  ];
}
// plan mode on, or what can be done with its plan. a card's session has a plan of its own
function planActions(s) {
  if (s.card_id) return [];
  if (s.mode !== 'plan') return [{key: 'p', name: 'plan', title: 'plan mode, nothing is built', about: 'plan mode, nothing is built', run: planMode}];
  const plan = openPlan(s);
  return [
    plan && {key: 'a', name: 'accept', title: `plan ${plan.number}`, about: 'its cards start', run: () => acceptPlan()},
    {key: 'x', name: plan ? 'reject' : 'leave plan mode', title: plan ? `plan ${plan.number}` : 'plan', about: 'nothing is built', run: () => command('reject')},
  ];
}
const freshActions = () => [
  {key: 'c', name: 'new card', about: project().name, run: () => openWrite()},
  {key: 's', name: 'new session', about: 'just talking', run: newSession},
];

// [title, actions] of the control called k
function actionsOf(k) {
  const p = project(), s = look().session && !inBoard() ? session() : null, id = k.slice(k.indexOf(':') + 1);
  const card = k.startsWith('card:') && !isShut() && cardById(p, id), agent = s && k.startsWith('tab:') && s.agents.find(a => a.name === id);
  const [title, list] = card ? [card.title, cardActions(card)] : agent ? [agent.name, agentActions(s, agent)]
    : s && !k.startsWith('new') ? [s.name, sessionActions(s)] : ['new', freshActions()];
  return [title, list.filter(Boolean)];
}

// everything one can go to, in this project first
function places() {
  const p = project();
  const there = (other, go) => () => {
    const at = board.projects.findIndex(x => x.id === other.id);
    if (at < 0) return flash('that is gone meanwhile');
    if (at !== cur) goTo(at);
    go();
    drawAll();
  };
  const s = !inBoard() && look().session && session();
  const order = [p, ...board.projects.filter(x => x !== p)];
  return [
    ['settings', 'accounts, limits, merging', openSettings],
    anyRunning()
      ? ['pause the board', 'stop every session at work', () => pauseBoard()]
      : ['resume the board', 'carry on every stopped session', () => resumeBoard()],
    ['help', 'recipes, step by step', openHelp],
    ['add an account', 'settings', addAccount],
    ['servers, skills and hooks', 'settings', openKit],
    ...freshActions().map(x => [x.name, x.about, x.run]),
    // in a session that can plan it is among its own actions already
    ...(s && !s.card_id ? [] : [['plan', 'plan mode, in a session', planMode]]),
    ['all projects', '', () => { floors.setOverview(true); drawAll(); }],
    ['add a project', '', () => openFolders()],
    [`take ${p.name} off the board`, 'project', removeProject],
    ...order.slice(1).map(x => [x.name, 'project', there(x, () => {})]),
    ...order.flatMap(x => cardsInOrder(x).map(card => [card.title, `card, ${card.status}${x === p ? '' : ' in ' + x.name}`, there(x, () => showCard(card))])),
    ...order.flatMap(x => x.sessions.map(s => [s.name, `session${x === p ? '' : ' in ' + x.name}`, there(x, () => showSession(s.id))])),
  ];
}

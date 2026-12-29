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
  const jobs = s.kind === 'plan' || a.job === 'builds' ? [] : Object.entries(JOBS);
  return [
    {key: 'm', name: 'model', about: a.label, ...choose(`model of ${a.name}`, lab(a.lab).models.map(x => [x.label, now(x.id, a.model), say('model', x.id)]))},
    m.efforts.length && {key: 'e', name: 'effort', about: a.effort, ...choose(`effort of ${a.name}`, m.efforts.map(x => [x, now(x, a.effort), say('effort', x)]))},
    // someone always builds, so the builder's job only changes when another agent takes it over
    jobs.length && {key: 'j', name: 'job', about: JOBS[a.job], ...choose(`job of ${a.name}`, jobs.map(([x, reads]) => [reads, now(x, a.job), say('job', x)]))},
    skillsOf[project().id]?.length && {key: 's', name: 'skill', about: 'run one now', ...choose(`a skill for ${a.name}`, skillsOf[project().id].map(x => [x.name, x.about, say('skill', x.name)]))},
    {key: 'p', name: 'stop', about: 'until you write to it', run: () => command('stop', a.name)},
    {key: 'f', name: 'fire', about: 'what it said stays', run: () => ask(`fire ${a.name}`, 'it leaves the session. what it said stays.', 'fire', () => command('fire', a.name))},
  ];
}
function sessionActions(s) {
  const plan = s.kind === 'plan', card = cardById(project(), s.card_id);
  const level = (verb, kind) => choose(verb === 'plan' ? 'how much they plan' : 'how hard they review', Object.entries(LEVELS[kind]).map(([x, about]) => [x, now(x, s[kind]) || about, () => command(verb, x)]));
  const hires = readyLabs().flatMap(name => lab(name).models.map(m => [`${name} ${m.label}`, '', () => command('hire', name, m.id, m.effort || '', plan ? 'plans' : 'both')]));
  return [
    ...(plan ? planActions() : []),
    card && accepting(card),
    {key: 'h', name: plan ? 'second partner' : 'hire', about: 'another agent', list: hires, run: () => openHire()},
    !plan && {key: 't', name: 'team', about: 'who works here', list: board.teams.map(t => [t.name, teamLine(t), () => command('team', t.name)]), run: () => openTeam(s)},
    card && s.phase === 'new' && {key: 'p', name: 'planning', about: s.planning, ...level('plan', 'planning')},
    card && {key: 'r', name: 'review', about: s.reviewing, ...level('review', 'reviewing')},
    {key: 'v', name: 'who talks', about: 'to whom, and how often', run: () => openPop({kind: 'talk'})},
    card && {key: 'i', name: 'its card', about: 'text, steps, branch', run: () => openCardPop(card)},
    {key: 's', name: 'stop', title: 'everyone', about: 'everyone, until you write', run: () => command('stop')},
    card && rejecting(card),
    !s.ended && {key: 'q', name: 'end', about: 'its container goes, the talk stays', run: endSession},
    !card && {key: 'd', name: 'delete', about: plan ? 'the talk, not the plan' : 'the talk goes too', run: deleteSession},
  ];
}
function planActions() {
  return [
    {key: 'e', name: 'edit the text', about: 'the plan', run: () => editPlan()},
    project().plan.number && {key: 'a', name: 'approve', about: 'puts its cards on the board', run: () => openPop({kind: 'approve'})},
  ];
}
function plannedActions(card) {
  const free = !begun(project(), card.key), on = run => still(() => project().plan.cards.find(x => x.key === card.key), run);
  return [
    {key: 'e', name: free ? 'edit' : 'details', about: 'enter', run: on(editPlan)},
    free && {key: 'd', name: 'drop', about: 'from the plan', run: on(dropPlanned)},
    planActions()[1],
  ];
}
const freshActions = () => [
  {key: 'c', name: 'new card', about: project().name, run: () => openWrite()},
  {key: 's', name: 'new session', about: 'just talking', run: newSession},
  {key: 'p', name: 'plan', about: project().name, run: openPlan},
];

// [title, actions] of the control called k
function actionsOf(k) {
  const p = project(), s = look().session && !inBoard() ? session() : null, id = k.slice(k.indexOf(':') + 1);
  const card = k.startsWith('card:') && !isShut() && cardById(p, id), agent = s && k.startsWith('tab:') && s.agents.find(a => a.name === id);
  const planned = k.startsWith('pc:') && p.plan.cards.find(x => x.key === id);
  const [title, list] = card ? [card.title, cardActions(card)] : agent ? [agent.name, agentActions(s, agent)]
    : planned ? [planned.title, plannedActions(planned)] : /^(plan|approve)$/.test(k) ? ['the plan', planActions()]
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
  const order = [p, ...board.projects.filter(x => x !== p)];
  return [
    ['settings', 'accounts, limits, merging', openSettings],
    ['help', 'recipes, step by step', openHelp],
    ['add an account', 'settings', addAccount],
    ['servers, skills and hooks', 'settings', openKit],
    ...freshActions().map(x => [x.name, x.about, x.run]),
    ['all projects', '', () => { floors.setOverview(true); drawAll(); }],
    ['add a project', '', () => openFolders()],
    [`take ${p.name} off the board`, 'project', removeProject],
    ...order.slice(1).map(x => [x.name, 'project', there(x, () => {})]),
    ...order.flatMap(x => cardsInOrder(x).map(card => [card.title, `card, ${card.status}${x === p ? '' : ' in ' + x.name}`, there(x, () => showCard(card))])),
    ...order.flatMap(x => x.sessions.filter(s => s.kind !== 'plan').map(s => [s.name, `session${x === p ? '' : ' in ' + x.name}`, there(x, () => showSession(s.id))])),
  ];
}

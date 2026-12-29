// the recipes behind /help: one page each, every step something you can do right now.
// tests/test_page.py walks through the one for a team, so change both together

const kbd = text => `<kbd>${text}</kbd>`, cream = text => `<span class="cream">${text}</span>`;
const RECIPES = [
  ['add an account', 'an agent needs an account of its lab. one per lab is enough to start.', [
    `type ${cream('/add an account')} and pick the lab`,
    `get the login. claude: run ${cream('claude setup-token')}. codex: run ${cream('codex login')}. z.ai: make a key on its page`,
    `paste what the page asks for: the token, everything in ${cream('~/.codex/auth.json')}, or the key`,
    `${cream('/settings')} lists your accounts. ${kbd('space')} on one uses it for new agents, renews or removes it`]],
  ['from an idea to cards', 'talk it through first. nobody builds anything yet.', [
    `open a session, or ${cream('/new session')}. ${kbd('space')} ${kbd('l')} on an agent makes it a planner; one is enough, all can be`,
    `type ${cream('/plan')}. the frame breathes while nothing gets built`,
    'write what you want to have, and answer what they ask',
    `the finished plan stands in the chat. ${kbd('↑')} goes to ${cream('accept')}, ${cream('revise')} and ${cream('reject')}`,
    'accepted, its cards go on the board and start by themselves, built by the team of this session',
    `every version stays under the agents on the right. ${kbd('enter')} opens one`]],
  ['one card, start to end', 'write it, say go, walk away.', [
    `${kbd(',')} opens the board. ${kbd('enter')} on ${cream('new card')} writes one`,
    `${kbd('enter')} on the card opens its session. write ${cream('go')}, or what to watch out for`,
    'it asks you when the agents cannot agree. your answer goes in the same line',
    `in ${cream('checking')} it is tested and reviewed: ${kbd('space')} ${kbd('a')} accepts it`]],
  ['a team of three', 'one builds, one plans and reviews, one only reviews. set it up once, use it everywhere.', [
    `open the session of a card that has not started. ${kbd('space')} ${kbd('t')}, ${kbd('→')} to ${cream('trio')}, ${kbd('enter')}`,
    `on an agent, ${kbd('space')} changes its model, effort or job. give one the job ${cream('reviews')}`,
    `another lab? send one home with ${cream('/fire')}, then ${cream('/hire')} and the model you want`,
    `${kbd('space')} ${kbd('t')} again in the chat: set planning and review, then ${kbd('s')} saves it under a name`,
    `${cream('/settings')}: pick it as the team for a new card`]],
  ['skills and tools for everyone', 'every agent of every lab gets the same ones.', [
    `a skill for one project: put its folder into ${cream('.claude/skills')} in the repo and commit it`,
    `a skill for all projects: put it into ${cream('~/.config/smortboard/skills')}, on windows ${cream('%APPDATA%\\smortboard\\skills')}. yours in ${cream('~/.claude/skills')} count too`,
    `mcp servers and hooks are a few lines in ${cream('kit.toml')}. the settings show where it is`,
    `${cream('/servers')} lists all of it, with a switch for each`,
    `agents use skills by themselves. ${kbd('space')} ${kbd('s')} on an agent runs one now`]],
  ['let it run while you are away', 'three settings decide how far it gets without you.', [
    `${cream('/settings')}, when a limit is hit: ${cream('wait')} goes on by itself after the reset`,
    `merging: ${cream('free')} merges finished cards, never into main. ${cream('ask')} waits for your yes`,
    'sessions at once: more is faster, and uses up your limits sooner',
    'a card that needs another one starts by itself once that one is merged']],
];
// where you left off, so looking something up twice is one step
let recipe = 0;

function helpPage() {
  const [title, about, steps] = RECIPES[recipe];
  const turn = (by, text) => `<button class="toggle" data-turn="${by}">${text}</button>`;
  return frame(`${title} <span class="dim">${recipe + 1} of ${RECIPES.length}</span>`, `<div class="dim">${about}</div><hr><ol class="recipe">${steps.map(step => `<li>${step}</li>`).join('')}</ol>`, turn(-1, '←') + turn(1, '→') + no, true);
}
const openHelp = () => openPop({kind: 'help'});
function turnPage(by) {
  recipe = (recipe + by + RECIPES.length) % RECIPES.length;
  redrawPop();
}

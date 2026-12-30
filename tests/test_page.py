"""the page in a real headless browser, on a real server with scripted agents"""

import json
import os
import time

import pytest

from smortboard import kit, profiles
from tests.fakes import git
from tests.test_api import KEY, Client

playwright = pytest.importorskip("playwright.sync_api")
pytestmark = pytest.mark.posix_only
SHOTS = os.environ.get("PAGE_SHOTS")


@pytest.fixture(scope="module")
def browser():
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        yield browser
        browser.close()


class Page:
    def __init__(self, browser, api, size) -> None:
        self.api, self.errors = api, []
        self.tab = browser.new_page(viewport={"width": size[0], "height": size[1]})
        self.tab.set_default_timeout(8000)
        self.tab.on("pageerror", lambda error: self.errors.append(str(error)))
        self.tab.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.tab.goto(f"{api.base}/ui/index.html?key={KEY}")

    def press(self, *keys):
        for key in keys:
            self.tab.keyboard.press(key)

    def see(self, query, text=None):
        found = self.tab.locator(query)
        if text:
            found = found.filter(has_text=text)
        playwright.expect(found.first).to_be_visible()
        return found.first

    def focus(self, name):
        self.until(f"document.activeElement?.dataset?.k === {name!r}")

    def until(self, expression):
        # polled from here: the page's own policy forbids the eval of wait_for_function
        end = time.monotonic() + 8
        while not self.tab.evaluate(expression):
            assert time.monotonic() < end, expression
            self.tab.wait_for_timeout(50)

    def shot(self, name):
        if SHOTS:
            self.tab.wait_for_timeout(500)
            self.tab.screenshot(path=f"{SHOTS}/{name}.png")


@pytest.fixture
def api(tmp_path):
    client = Client(tmp_path)
    yield client
    client.crew.join()
    client.close()


@pytest.fixture
def page(browser, api, request):
    made = Page(browser, api, getattr(request, "param", (1280, 665)))
    yield made
    # whatever fails while drawing ends up as this note, not as an error of the page
    offline = made.tab.locator("#foot .flash", has_text="no connection").count()
    made.tab.close()
    assert not offline
    assert made.errors == []


def seed(api, page):
    """two projects; the first with a card in every lane and one session that needs the user"""
    store, crew = api.store, api.crew
    shop = store.add_project("shop", str(api.repo), "development", "uv run pytest -q")
    store.add_project("docs", str(api.repo.parent), "main")
    cards = {}
    for lane in ("to do", "to do", "doing", "attention", "checking", "accepted", "rejected"):
        row = store.add_card(shop["id"], f"a card in {lane}", "why it matters")
        store.set_card(row["id"], status=lane)
        cards[lane] = row["id"]
    session = crew.open_card(cards["attention"])
    store.set_card(cards["attention"], reason="DISAGREEMENT")
    steps = [{"text": "agree on the design", "state": 2}, {"text": "build it", "state": 0}]
    store.set_session(session["id"], state="waiting", phase="plan", steps=steps)
    for kind, author, text, to in (
        ("you", "you", "go, and keep it small", "everyone"),
        ("approach", "builder", "a helper beside the report", "everyone"),
        ("objection", "partner", "the code already has round_money\nmoney.py:1", "everyone"),
        ("answer", "builder", "push back: that one rounds half to even", "partner"),
        ("tool", "partner", "ran pytest -q", "everyone"),
        ("ask", "smortboard", "they do not agree. what should win?", "you"),
    ):
        data = {"objection": 1} if kind in ("objection", "answer") else {}
        store.add_message(session["id"], kind, author, text, to, data)
    for agent in store.agents(session["id"]):
        store.spend(agent["id"], 48000, 0.4)
        store.set_agent(agent["id"], context_pct=86.0 if agent["name"] == "builder" else 31.0)
    store.set_windows("anthropic", "default", [{"name": "7d", "used": 0.91, "resets_at": 4e9}])
    page.see(".account .meter", "7d 91%")
    return shop, cards, session


def test_first_project_first_card_first_message(page, api):
    page.see("#start", "no project yet")
    page.shot("start")
    page.press("Enter")
    page.see(".pop", "pick a git repo")
    page.tab.evaluate("path => openFolders(path)", str(api.repo.parent))
    page.see("[data-folder]", "shop").click()
    page.see(".pop", "add shop")
    page.shot("look")
    page.press("Enter")
    page.see(".side-left.side-open")
    page.focus("card:new")
    page.press("Enter")
    page.tab.locator("[name=title]").fill("a report per day")
    page.press("Tab")
    page.tab.keyboard.type("totals\nper day")
    page.shot("write")
    page.press("Control+Enter")
    page.see("[data-card]", "a report per day")
    [project] = api.store.projects()
    [card] = api.store.cards(project["id"])
    assert card["body"] == "totals\nper day"
    page.press("Enter")
    page.see(".side-right.side-open .head", "a report per day")
    page.shot("fresh")
    page.tab.keyboard.type("/new ses")
    page.press("Enter")
    page.see(".head", "session-1")
    page.focus("chat")
    page.tab.keyboard.type("hi there")
    page.press("Enter")
    page.see(".log", "hello")
    assert page.see(".log .you").inner_text() == "❯ hi there"


@pytest.mark.parametrize("page", [(1280, 665), (2560, 1300)], indirect=True)
def test_arrows_walk_the_open_panels_in_screen_order(page, api):
    shop, cards, session = seed(api, page)
    size = page.tab.viewport_size["width"]
    page.see(".note", "shop")
    page.shot(f"closed-{size}")
    page.press(",")
    page.press("ArrowRight", "ArrowRight")
    page.focus(f"card:{cards['attention']}")
    page.shot(f"board-{size}")
    page.press(".")
    page.focus("chat")
    page.shot(f"both-{size}")
    page.press("ArrowLeft")
    page.focus(f"sess:{session['id']}")
    page.press("ArrowLeft")
    page.focus(f"card:{cards['attention']}")
    page.press(*["ArrowRight"] * 6)
    page.focus("tab:")
    page.press("ArrowRight")
    page.focus("tab:")
    # out again, one step at a time, and no panel goes with it
    page.press("Escape")
    page.focus("chat")
    page.press("Escape", "Escape", "Escape")
    page.focus(f"card:{cards['rejected']}")
    assert page.tab.evaluate("look().board && look().session")
    page.press("ArrowRight", "ArrowRight", "ArrowRight", "ArrowDown")
    page.focus("tab:builder")
    page.see(".log", "only what builder said")
    page.press(",")
    page.shot(f"session-{size}")
    # list, chat and roster float on the panel with the same space everywhere
    page.until("!document.querySelector('.side-right').getAnimations().length")
    gaps = """(() => {
      const box = q => document.querySelector('.floor-current ' + q).getBoundingClientRect();
      const [on, rail, chat, crew] = ['.session', '.rail', '.chat', '.crew'].map(box);
      return [rail.left - on.left, chat.left - rail.right, crew.left - chat.right, on.right - crew.right,
        ...[rail, chat, crew].flatMap(x => [x.top - on.top, on.bottom - x.bottom])].map(Math.round);
    })()"""
    assert set(page.tab.evaluate(gaps)) == {12}


def test_a_panel_open_alone_stands_whole_and_two_run_off_the_sides(page, api):
    seed(api, page)
    edges = """(() => {
      const box = q => document.querySelector('.floor-current ' + q).getBoundingClientRect();
      const [left, right] = [box('.side-left'), box('.side-right')];
      return [left.left, right.left - left.right, innerWidth - right.right].map(Math.round);
    })()"""
    page.press(",")
    page.see(".side-left.side-open")
    page.until(f"{edges}.slice(0, 2).join() === '12,12'")
    page.press(".")
    page.see(".side-pair")
    page.until(f"{edges}.join() === '-2,12,-2'")
    page.press(",")
    page.until("!look().board && look().session")
    page.until(f"{edges}.slice(1).join() === '12,12'")


def test_question_command_menu_and_dialogs(page, api):
    seed(api, page)
    page.press(".")
    page.see(".log .ask", "what should win?")
    page.see(".member.high", "builder")
    page.shot("chat")
    page.press("/")
    page.see(".commands", "hire")
    page.shot("menu")
    page.tab.keyboard.type("effort partner low")
    page.see(".commands .on", "effort low")
    page.press("Enter")
    page.see(".log .sys", "partner is on low effort")
    page.focus("chat")
    page.press("Space")
    page.see(".menu", "who talks")
    page.shot("space")
    page.press("h")
    page.see(".pop", "hire an agent")
    page.shot("hire")
    page.press("Enter")
    page.see(".member", "partner-2")
    page.press("ArrowRight", "ArrowDown", "Space", "e")
    page.see(".menu", "effort of builder")
    page.press("Space")
    page.see(".menu", "until you write to it")
    page.press("Escape")
    page.press("Escape", "Space", "v")
    page.see(".net")
    page.shot("talk")
    page.press("Escape")
    page.tab.keyboard.type("/settings")
    page.press("Enter")
    page.see(".pop", "sessions at once")
    page.shot("settings")
    page.press("ArrowDown", "ArrowDown", "ArrowRight")
    page.see(".stage.edge-pulse")
    page.press("Escape")
    assert api.store.projects()[0]["merge"] == "free"
    page.press("/")
    page.tab.keyboard.type("all pro")
    page.press("Enter")
    page.see(".floors-overview .floor-label", "docs")
    page.shot("overview")
    page.press("ArrowDown", "Space")
    page.see(".menu", "take it off the board")
    page.press("Escape", "Enter")
    page.see(".floor-current .title", "docs")
    page.press("Shift+ArrowUp")
    page.see(".floor-current .title", "shop")


def test_one_line_writes_finds_and_addresses(page, api):
    seed(api, page)
    page.press(".")
    line = page.tab.locator(".floor-current .chat textarea")
    page.press("@")
    page.see(".commands .on", "builder")
    page.press("ArrowDown", "Enter")
    page.see(".chat .to", "partner")
    page.tab.keyboard.type("look, at this. a/b")
    assert line.input_value() == "@partner look, at this. a/b"
    page.press("Enter")
    page.see(".log .you", "to partner: look, at this. a/b")
    page.tab.keyboard.type("@partner /")
    page.see(".commands .on", "model")
    page.shot("at")
    assert not page.tab.locator(".chat .commands", has_text="settings").count()
    # leaving a command throws it away, the panels answer an empty line
    page.press("Escape")
    assert line.input_value() == ""
    page.press("Enter", ",")
    page.see(".side-left.side-open")
    board = page.tab.locator(".floor-current .boarding textarea")
    page.tab.keyboard.type("checking")
    page.see(".boarding .commands .on", "a card in checking")
    page.shot("find")
    page.press("Enter")
    page.until("cardById(project(), look().card).status === 'checking'")
    assert board.input_value() == ""
    page.press("@")
    page.see(".boarding .commands .on", "in ")
    page.press("Enter")
    page.until("look().focus === 'chat' && typing")
    assert line.input_value() == "@builder "
    page.press("Escape", "Escape")


def test_a_project_can_work_from_another_branch(page, api):
    seed(api, page)
    page.tab.keyboard.type("/settings")
    page.press("Enter")
    page.tab.locator("[data-press]", has_text="shop: works from").click()
    page.see(".pop", "goes back to it")
    page.press("ControlOrMeta+a")
    page.tab.keyboard.type("next")
    page.press("Enter")
    page.see(".menu", "there is no branch next yet")
    page.shot("no-branch")
    page.errors.clear()
    page.press("y")
    page.see(".pop [data-press]", "next")
    assert git(api.repo, "rev-parse", "next") == git(api.repo, "rev-parse", "development")
    page.shot("works-from")


def test_a_repo_can_be_repaired_while_it_is_added(page, api):
    git(api.repo, "config", "core.bare", "true")
    page.tab.evaluate("path => openLook(path)", str(api.repo))
    page.see(".pop", "add shop")
    page.press("Enter")
    page.see(".menu", "a container cannot copy this repo")
    page.shot("repair")
    page.errors.clear()
    page.press("y")
    page.until("board.projects.length === 1")
    assert git(api.repo, "config", "core.bare") == "false"


def test_a_question_shows_whoever_is_picked(page, api):
    _, _, session = seed(api, page)
    api.store.add_message(session["id"], "ask", "smortboard", "the container broke", "you")
    page.press(".", "ArrowRight", "ArrowDown")
    page.focus("tab:builder")
    page.see(".log", "only what builder said")
    page.see(".log .ask", "the container broke")


def test_turn_based_is_a_switch_on_a_session_without_a_card(page, api):
    shop, _, _ = seed(api, page)
    made = api.crew.new_session(shop["id"])
    page.until(f"board.projects[0].sessions.some(s => s.id === '{made['id']}')")
    page.tab.evaluate(f"look().open = '{made['id']}'; drawAll()")
    page.press(".", "Space")
    page.see(".menu", "on, one after another")
    page.shot("turns")
    page.press("b")
    page.until("session().at_once && !pop")
    page.press("Space")
    page.see(".menu", "off, all answer at once")
    page.press("b")
    page.until("!session().at_once")


def test_focus_shows_only_what_is_said_to_the_user(page, api):
    _, _, session = seed(api, page)
    api.store.add_message(session["id"], "say", "builder", "it is done", "you")
    page.press(".")
    page.see(".log", "ran pytest -q")
    page.tab.keyboard.type("/focus")
    page.see(".commands .on", "focus")
    page.press("Enter")
    lines = "[...document.querySelectorAll('.floor-current .log > *')].map(x => x.className)"
    # my message, the question to me and what the builder says to me, under the line that explains it
    page.until(f"{lines}.join() === 'dim,you,ask,'")
    page.see(".log", "it is done")
    page.shot("focus")
    api.store.add_message(session["id"], "tool", "builder", "ran ls", "everyone")
    api.store.add_message(session["id"], "say", "partner", "one more thing", "you")
    page.see(".log", "one more thing")
    assert "ran ls" not in page.tab.locator(".floor-current .log").inner_text()
    # it is still on after a reload, and off again brings back every step
    page.tab.reload()
    page.until("board.projects.length && quietChat")
    page.press(".", "Space", "f")
    page.see(".log", "ran ls")


def test_the_builder_hands_its_job_to_another_agent(page, api):
    seed(api, page)
    page.press(".", "ArrowRight", "ArrowDown")
    page.focus("tab:builder")
    page.press("Space", "j")
    page.see(".menu", "who builds instead?")
    page.shot("heir")
    page.press("1")
    page.until("session().agents.map(a => a.job).join() === 'both,builds-plans'")


def test_accounts_live_in_the_settings(page, api):
    seed(api, page)
    page.press("/")
    page.see(".rest .commands", "add an account")
    page.shot("closed-list")
    page.tab.keyboard.type("add an acc")
    page.press("Enter")
    page.see(".menu", "claude")
    page.press("1")
    page.see(".pop", "claude setup-token")
    page.tab.keyboard.type("home")
    page.press("Tab")
    page.tab.keyboard.type("secret-token-value")
    page.shot("account")
    page.press("Enter")
    page.see(".opt", "claude home")
    assert profiles.read_profile_token("anthropic", "home") == "secret-token-value"
    assert "secret-token" not in page.tab.content()
    page.press("ArrowDown", "Space")
    page.see(".menu", "claude home")
    page.shot("account-menu")
    page.press("u")
    page.until("board.accounts.find(a => a.name === 'home').active")
    page.see(".pop", "sessions at once")
    page.press("ArrowDown", "Enter", "r")
    page.see(".pop", "a new login for claude home")
    page.tab.keyboard.type("newer-token")
    page.press("Enter")
    page.see(".pop", "sessions at once")
    assert profiles.read_profile_token("anthropic", "home") == "newer-token"
    page.press("ArrowDown", "Enter", "x")
    page.see(".pop", "its login is deleted")
    page.press("Enter")
    page.until("board.accounts.length === 1")


def test_a_team_is_picked_changed_and_saved(page, api):
    seed(api, page)
    page.press(".", "Space", "t")
    page.see(".pop", "the team of")
    page.press("ArrowRight", "ArrowRight", "ArrowRight")
    page.see(".opt.on .toggle.on", "trio")
    page.shot("team")
    page.press("Enter")
    page.until("session().agents.length === 3")
    assert api.store.session(api.store.sessions()[0]["id"])["reviewing"] == "high"
    page.press("Space", "t", "s")
    page.tab.keyboard.type("mine")
    page.shot("team-name")
    page.press("Enter")
    page.until("!pop && board.teams.some(t => t.name === 'mine' && t.own)")
    # a dial changed in the dialog is part of what s saves
    page.press("Space", "t", "ArrowDown", "ArrowLeft", "s")
    page.see(".pop", "enter: save")
    page.tab.keyboard.type("mild")
    page.press("Enter")
    page.until("!pop && board.teams.some(t => t.name === 'mild' && t.reviewing === 'medium')")
    api.store.drop_team("mild")
    page.until("!board.teams.some(t => t.name === 'mild')")
    page.press("Space", "t", "ArrowLeft")
    page.see(".opt.on .toggle.on", "mine")
    page.press("Delete")
    page.see(".pop", "forget the team mine")
    page.press("Enter")
    page.until("!board.teams.some(t => t.own)")
    page.press("/")
    page.tab.keyboard.type("review low")
    page.see(".commands .on", "real bugs only")
    page.press("Enter")
    page.see(".log .sys", "reviewing is low")


def test_the_kit_lists_everything_and_switches_it(page, api, tmp_path):
    seed(api, page)
    kit.user_file().write_text(
        '[mcp.files]\ncommand = "npx some-server"\n[mcp.gone]\noff = true\n[tools]\n'
        '[[hook]]\nwhen = "before tool"\nmatch = "Bash: git push*"\ndeny = "not you"\n'
    )
    for number in range(20):
        folder = api.repo / f".claude/skills/skill-{number}"
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("---\ndescription: what it is for\n---\n")
    page.tab.keyboard.type("/settings")
    page.press("Enter")
    page.see(".pop", "servers, skills and hooks")
    page.press("ArrowUp", "Enter")
    page.see(".pop", "there is no [tools]")
    page.see(".opt.on", "codegraph serve")
    page.shot("kit")
    page.press("ArrowDown", "ArrowRight")
    page.see(".opt.on .toggle.on", "off")
    off = json.loads(api.store.settings()["kit_off"])
    assert off == ["mcp:files"]
    page.press("ArrowUp", "ArrowUp")
    page.see(".opt.on", "skill-9")
    assert page.tab.locator(".opt.on").is_visible()
    page.shot("kit-end")


def test_a_plan_is_made_in_a_session_shown_accepted_and_kept(page, api):
    shop, _, _ = seed(api, page)
    made = api.crew.new_session(shop["id"])
    api.crew.command(made["id"], "job", ["builder", "builds"])
    api.crew.command(made["id"], "hire", ["claude", "haiku-5.5", "", "reviews"])
    rows = [
        {"key": "report", "title": "a report per day", "body": "totals per day\ndone when: a test",
         "after": [], "drop": False},
        {"key": "mail", "title": "send it every morning", "body": "by mail", "after": ["report"],
         "drop": False},
    ]  # fmt: skip
    better = {**rows[1], "title": "mail it every morning"}

    def talk(agent, task, workdir):
        first = "there is none yet" in task
        text = "goal: the shop knows what it sold\n" + "\n".join(f"point {n}" for n in range(40))
        return {"messages": [], "text": text if first else "", "ready": True,
                "cards": rows if first else [better]}  # fmt: skip

    api.script.answer = talk
    page.until(f"project().sessions.some(s => s.id === '{made['id']}')")
    page.tab.evaluate(f"showSession('{made['id']}'); drawAll()")
    width = page.tab.evaluate("document.querySelector('.crew').offsetWidth")
    page.press("/")
    page.tab.keyboard.type("plan")
    page.see(".commands .on", "plan mode")
    page.press("Enter")
    # nobody is a planner yet, so it asks for one first
    page.see(".menu", "who plans?")
    page.press("1")
    page.see(".chat.edge-pulse .head", "plan mode")
    page.see(".member.resting", "reviewer")
    page.focus("chat")
    page.tab.keyboard.type("i want a daily report")
    page.press("Enter")
    page.see(".decide", "plan 1 is ready")
    page.see(".log", "send it every morning (after 1)")
    assert page.tab.evaluate("document.querySelector('.crew').offsetWidth") == width
    assert page.tab.locator(".floor-current .chat textarea").count() == 1
    page.shot("plan")
    page.press("Escape", "ArrowUp")
    page.focus("plan:accept")
    top = "document.querySelector('.floor-current .log').scrollTop"
    before = page.tab.evaluate(top)
    page.press("ArrowUp")
    page.until(f"{top} < {before}")
    page.press("ArrowRight", "Enter")
    page.tab.keyboard.type("say mail in the title")
    page.press("Enter")
    page.see(".decide", "plan 2 is ready")
    page.press("Escape", "ArrowRight", "ArrowDown", "ArrowDown", "ArrowDown")
    page.focus("ver:2")
    page.press("Enter")
    page.see(".pop", "mail it every morning changed")
    page.shot("plan-version")
    page.press("Escape", "ArrowDown", "Enter")
    page.see(".pop", "plan 1")
    scrolled = "document.querySelector('.pop').scrollTop"
    page.press("ArrowDown")
    page.until(f"{scrolled} > 0")
    page.press("Escape", "ArrowLeft")
    page.focus("chat")
    api.crew.start_ready = lambda project_id: None
    page.press("ArrowUp", "Enter")
    page.see("[data-card]", "mail it every morning")
    page.see(".version.accepted", "accepted")
    page.shot("planned-board")
    assert page.tab.locator(".chat.edge-pulse").count() == 0
    page.press("Space", "p")
    page.see(".chat.edge-pulse")
    page.press("Space", "x")
    page.see(".log", "plan mode is off")


def test_who_plans_is_ticked_where_the_team_is_put_together(page, api):
    shop, _, _ = seed(api, page)
    made = api.crew.new_session(shop["id"])
    api.crew.command(made["id"], "hire", ["claude", "haiku-5.5"])
    page.until(f"project().sessions.find(s => s.id === '{made['id']}')?.agents.length === 2")
    page.tab.evaluate(f"showSession('{made['id']}'); drawAll()")
    page.press("Space", "t")
    page.see(".pop", "builder in plan mode")
    page.press("ArrowDown", "ArrowRight", "ArrowDown", "ArrowRight")
    page.shot("team-plans")
    page.press("Enter")
    page.until("session().agents.map(a => a.job).join() === 'builds,reviews'")


def test_an_agent_gets_another_name(page, api):
    seed(api, page)
    page.press(".")
    page.press("ArrowRight", "ArrowDown", "ArrowDown")
    page.focus("tab:partner")
    page.press("Space", "n")
    page.see(".pop", "a new name for partner")
    page.press("ControlOrMeta+a")
    page.tab.keyboard.type("you")
    page.press("Enter")
    page.see("#foot", "take another name")
    page.errors.clear()
    page.press("ControlOrMeta+a")
    page.tab.keyboard.type("Scout")
    page.shot("rename")
    page.press("Enter")
    page.focus("tab:scout")
    page.see(".log", "only what scout said")
    page.shot("renamed")
    page.press("ArrowUp", "ArrowUp")
    page.see(".log .name-tag", "scout")
    assert page.tab.locator(".floor-current .log .name-tag", has_text="partner").count() == 0


def test_a_session_gets_another_name(page, api):
    shop, _, session = seed(api, page)
    page.press(".")
    page.focus("chat")
    page.press("Space", "n")
    page.press("ControlOrMeta+a")
    page.tab.keyboard.type("the rust port")
    page.press("Enter")
    page.see(".rail", "the rust port")
    assert api.store.session(session["id"])["branch"] == session["branch"]


def test_a_change_elsewhere_keeps_the_line_and_the_dialog(page, api):
    shop, cards, session = seed(api, page)
    page.press(".", "Enter")
    page.tab.keyboard.type("half a sent")
    api.store.add_message(session["id"], "say", "builder", "news from the builder")
    page.see(".log", "news from the builder")
    page.tab.keyboard.type("ence")
    assert page.tab.locator(".floor-current .chat textarea").input_value() == "half a sentence"
    page.press("Escape", ",", "Space", "e")
    page.tab.locator("[name=title]").fill("half a title")
    api.store.set_card(cards["to do"], title="changed meanwhile")
    page.see("[data-card]", "changed meanwhile")
    assert page.tab.locator("[name=title]").input_value() == "half a title"
    page.press("Escape")


def test_text_from_agents_is_never_markup(page, api):
    _, _, session = seed(api, page)
    page.press(".")
    bad = "<img src=x onerror=alert(1)> see https://example.com/a\"onx='1'"
    api.store.add_message(session["id"], "say", "builder", bad)
    page.see(".log", "<img src=x")
    assert page.tab.locator(".log img").count() == 0
    link = page.tab.locator(".log a")
    assert link.get_attribute("href") == "https://example.com/a"


def test_accept_and_reject_ask_first(page, api):
    seed(api, page)
    page.press(",")
    for _ in range(3):
        page.press("ArrowRight")
    page.press("Space", "x", "n")
    page.until("!pop")
    page.press("Space", "x")
    page.see(".pop", "reject: a card in checking")
    page.shot("reject")
    page.press("Enter")
    page.until("lane(project(), 'rejected').length === 2")
    page.press("Space", "i")
    page.see(".pop", "a card in")
    page.shot("card")


def test_unsent_text_stays_with_its_session(page, api):
    seed(api, page)
    page.press(".", "Enter")
    page.tab.keyboard.type("not sent yet")
    page.press("Escape")
    line = page.tab.locator(".floor-current .chat textarea")
    page.press("/")
    assert line.input_value() == "not sent yet"
    page.press("Escape", "ArrowLeft", "ArrowDown")
    page.focus("new")
    page.press("Enter")
    page.see(".head", "session-1")
    assert line.input_value() == ""
    page.press("ArrowLeft", "ArrowUp")
    page.see(".head", "a card in attention")
    assert line.input_value() == "not sent yet"


@pytest.mark.parametrize("page", [(390, 700), (720, 700)], indirect=True)
def test_a_narrow_window_shows_one_panel_and_never_scrolls_sideways(page, api):
    seed(api, page)
    fits = "document.documentElement.scrollWidth <= innerWidth"
    page.press(",", "Space")
    page.see(".menu")
    assert page.tab.evaluate(fits)
    page.press("Escape", ".")
    page.see(".side-right.side-open")
    assert page.tab.evaluate("!look().board")
    page.press("/")
    page.see(".chat .commands")
    page.shot(f"narrow-{page.tab.viewport_size['width']}")
    assert page.tab.evaluate(fits)
    page.press("Escape", ".")


def test_a_message_with_an_at_in_it_is_sent_or_kept(page, api):
    seed(api, page)
    page.press(".")
    page.tab.keyboard.type("why not @prop")
    page.press("Escape", "Enter")
    assert page.tab.locator(".floor-current .chat textarea").input_value() == "why not @prop"
    page.press("Enter")
    page.see(".log .you", "why not @prop")
    page.tab.keyboard.type("/stop")
    page.see(".commands .on", "everyone")
    page.press("Escape")
    page.tab.keyboard.type("@nobody /stop")
    page.see(".commands", "nothing is called that")
    page.press("Escape")


def test_what_is_picked_stays_picked_while_the_board_changes(page, api):
    shop, cards, _ = seed(api, page)
    page.press(",")
    page.tab.keyboard.type("a card in")
    page.press("ArrowDown", "ArrowDown", "ArrowDown")
    before = page.tab.locator(".boarding .commands .on").inner_text()
    api.store.add_card(shop["id"], "a card in front")
    page.see("[data-card]", "a card in front")
    assert page.tab.locator(".boarding .commands .on").inner_text() == before
    page.press("Escape", "Space")
    page.see(".menu")
    api.store.set_card(page.tab.evaluate("look().card"), body="written meanwhile")
    page.until("cardById(project(), look().card).body === 'written meanwhile'")
    page.press("Control+e")
    assert page.tab.evaluate("pop.kind") == "menu"
    page.press("e")
    assert page.tab.locator("[name=body]").input_value() == "written meanwhile"
    page.press("Escape")


def test_a_panel_closed_by_mouse_leaves_the_keys_alive(page, api):
    seed(api, page)
    page.press(",", ".")
    # the session of a card is made first, and would slide in after the click
    page.focus("chat")
    page.press("Enter")
    page.tab.keyboard.type("draft")
    page.press("Escape")
    page.see("#foot [data-do=Period]").hover()
    page.tab.mouse.down()
    page.tab.evaluate("drawAll()")
    page.tab.mouse.up()
    page.until("!typing && look().focus.startsWith('card:')")
    before = page.tab.evaluate("look().card")
    page.press("ArrowRight")
    assert page.tab.evaluate("look().card") != before


def test_the_line_opens_a_dialog_but_does_not_answer_it(page, api):
    _, _, session = seed(api, page)
    page.press(".")
    page.tab.keyboard.type("/hire")
    page.tab.keyboard.down("Enter")
    page.tab.keyboard.down("Enter")
    page.tab.keyboard.up("Enter")
    page.see(".pop", "hire an agent")
    assert len(api.store.agents(session["id"])) == 2


@pytest.mark.fresh_install
def test_the_first_account_can_come_before_the_first_project(page, api):
    page.see("#start", "add an account")
    page.tab.locator("[data-do=AddAccount]").click()
    page.press("1")
    page.tab.keyboard.type("home")
    page.press("Tab")
    page.tab.keyboard.type("secret-token-value")
    page.press("Enter")
    page.until("board.accounts.length === 1 && !pop")


def test_help_is_a_few_pages_to_turn(page, api):
    page.tab.locator("[data-do=Help]").click()
    page.see(".pop", "add an account")
    page.press("Escape")
    seed(api, page)
    page.tab.keyboard.type("/help")
    page.press("Enter")
    page.see(".pop", "1 of 6")
    page.press("ArrowLeft")
    page.see(".pop", "6 of 6")
    page.shot("help-away")
    for number in range(1, 6):
        page.press("ArrowRight")
        page.see(".pop", f"{number} of 6")
        page.shot(f"help-{number}")
    page.tab.locator("[data-turn='-1']").click()
    page.see(".pop", "a team of three")
    page.press("Escape", "/")
    page.press("Escape")


def test_the_recipe_for_a_team_works_as_written(page, api):
    _, cards, _ = seed(api, page)
    profiles.add_profile("work", "{}", "openai", "api_key")
    api.store.on_change(None)
    page.until("readyLabs().length === 2")
    page.press(",", "Enter")
    page.see(".side-right.side-open")
    page.focus("chat")
    page.press("Space", "t", "ArrowRight", "ArrowRight", "ArrowRight")
    page.see(".opt.on .toggle.on", "trio")
    page.press("Enter")
    page.until("session().agents.length === 3")
    page.press("ArrowRight", "ArrowDown", "ArrowDown", "ArrowDown", "Space", "m")
    page.see(".pop", "what partner-2 runs on")
    page.press("ArrowLeft")
    page.see(".opt.on .toggle.on", "claude")
    page.shot("lab")
    page.press("ArrowDown")
    page.tab.locator(".opt.on .toggle", has_text="sonnet 5.6").click()
    page.press("Enter")
    page.until("!pop && session().agents[2].model === 'claude-sonnet-5-6'")
    page.press("Space", "j")
    page.see(".menu", "job of")
    page.press("4")
    page.until("session().agents[2].job === 'reviews'")
    page.press("Escape", "Space", "t", "ArrowDown", "ArrowLeft", "ArrowDown", "ArrowLeft", "s")
    page.see(".pop", "enter: save")
    page.tab.keyboard.type("three")
    page.press("Enter")
    page.until("board.teams.some(t => t.name === 'three')")
    team = api.store.teams()["three"]
    assert (team["planning"], team["reviewing"]) == ("medium", "medium")
    made = [(a["lab"], a["model"], a["job"]) for a in team["agents"]]
    assert made == [
        ("openai", "gpt-6.2-sol", "builds"),
        ("anthropic", "claude-opus-5-6", "both"),
        ("anthropic", "claude-sonnet-5-6", "reviews"),
    ]


def test_a_session_can_be_deleted(page, api):
    shop, _, _ = seed(api, page)
    made = api.crew.new_session(shop["id"])
    page.until(f"project().sessions.some(s => s.id === '{made['id']}')")
    page.tab.evaluate(f"showSession('{made['id']}'); drawAll()")
    page.focus("chat")
    page.press("Space", "d")
    page.see(".menu", f"delete {made['name']}")
    page.press("y")
    page.until(f"!project().sessions.some(s => s.id === '{made['id']}')")
    assert [s["card_id"] is None for s in api.store.sessions(shop["id"])] == [False]


@pytest.mark.parametrize("page", [(1280, 665), (1600, 1000), (2560, 1300)], indirect=True)
def test_a_full_lane_folds_into_piles_around_the_picked_card(page, api):
    shop, cards, _ = seed(api, page)
    for number in range(17):
        api.store.add_card(
            shop["id"], f"step {number} of a long plan with a long name", "a body\n" * 9
        )
    size = page.tab.viewport_size["width"]
    first = "document.querySelector('.floor-current .col')"
    held = f"[...{first}.querySelectorAll('.card-pile:not(.row-ghost)')].reduce((n, x) => n + x._items.length, 0)"
    whole = f"{first}.querySelectorAll('[data-card]:not(.fresh)').length"
    page.until("project().cards.length === 24")
    page.press(",")
    page.until(f"{held} > 0 && {held} + {whole} === 19")
    page.shot(f"stack-rest-{size}")
    order = [c["id"] for c in api.store.cards(shop["id"]) if c["status"] == "to do"]
    page.tab.evaluate("id => { land(`card:${id}`); drawAll(); }", order[0])
    for card in order[1:]:
        page.press("ArrowDown")
        page.focus(f"card:{card}")
        assert page.tab.evaluate(f"{held} + {whole}") == 19
        if card == order[9]:
            page.tab.wait_for_timeout(120)
            if SHOTS:
                page.tab.screenshot(path=f"{SHOTS}/stack-moving-{size}.png")
            page.shot(f"stack-middle-{size}")
    page.shot(f"stack-end-{size}")
    page.press("ArrowDown")
    page.focus("card:new")
    # nothing of the picked card is cut or covered once it stands still
    page.press("ArrowUp")
    page.until("!document.querySelector('.floor-current .row-ghost')")
    page.press("ArrowUp", "ArrowUp", "ArrowUp")
    page.tab.wait_for_timeout(600)
    assert page.tab.evaluate(
        """() => { const r = document.activeElement.getBoundingClientRect(), x = r.left + r.width / 2;
        return [r.top + 6, r.bottom - 6].every(y => document.elementFromPoint(x, y)?.closest('[data-card]') === document.activeElement); }"""
    )
    # a pile opens the lane, leaving the lane closes it again
    page.tab.locator(".floor-current .col").first.locator(".card-pile").first.click()
    page.until(f"{whole} === 19")
    page.shot(f"stack-open-{size}")
    page.press("ArrowRight")
    page.until(f"{held} > 0")
    page.press("ArrowLeft", ".")
    page.shot(f"stack-pair-{size}")


def test_the_button_stops_and_resumes_the_board(page, api):
    seed(api, page)
    page.see(".floor-current .run", "stop board").click()
    page.see(".floor-current .run.held", "resume board").click()
    page.until("!isStopped()")
    assert api.store.settings()["stopped"] == "no"


MARKDOWN = """here is what i **measured**, see `report.py`:

| step | before | after |
|:-----|-------:|:-----:|
| load `a|b` | 1.2 s | 0.4 s |
| draw the whole list again after every change | 30 ms | 8 ms |

## what is next
1. split the loader
   - keep `load_all`
   - [x] move the cache
2. measure again

```python
def load(path):
    return path.read_text()
```
> a note from the docs: https://example.com/a"""


def test_what_agents_write_in_markdown_is_drawn(page, api):
    _, _, session = seed(api, page)
    page.press(".")
    api.store.add_message(session["id"], "say", "builder", MARKDOWN)
    wide = "| " + " | ".join(f"column_number_{n}" for n in range(20)) + " |\n" + "|---" * 20 + "|"
    api.store.add_message(session["id"], "say", "partner", wide)
    api.store.add_message(
        session["id"], "ask", "partner", "which?\n\n| a | b |\n|---|---|\n| 1 | 2 |"
    )
    # what the user typed stays as typed
    api.store.add_message(session["id"], "you", "you", "**not** bold", "everyone")
    page.see(".log .you", "**not** bold")
    page.see(".log .rich th", "before")
    page.see(".log .rich code", "a|b")
    page.see(".log .rich pre", "return path.read_text()")
    page.see(".log .ask td", "2")
    # the text goes on beside the name, and a wide table scrolls alone
    assert page.tab.evaluate("""() => {
        const line = [...document.querySelectorAll('.log > *')].find(x => x.innerText.includes('measured'));
        const top = el => el.getBoundingClientRect().top;
        return Math.abs(top(line.querySelector('.name-tag')) - top(line.querySelector('strong'))) < 8;
    }""")
    assert page.tab.evaluate("""() => {
        const log = document.querySelector('.floor-current .log');
        return log.scrollWidth <= log.clientWidth && [...log.querySelectorAll('.rich-wide')].some(x => x.scrollWidth > x.clientWidth);
    }""")
    page.shot("markdown")
    page.tab.locator(".log .rich table").first.scroll_into_view_if_needed()
    page.shot("markdown-table")

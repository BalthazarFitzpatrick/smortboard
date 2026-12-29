"""the page in a real headless browser, on a real server with scripted agents"""

import json
import os
import time

import pytest

from smortboard import kit, profiles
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
    page.until("board.teams.some(t => t.name === 'mine' && t.own)")
    # a dial changed in the dialog is part of what s saves
    page.press("Space", "t", "ArrowDown", "ArrowLeft", "s")
    page.see(".pop", "enter: save")
    page.tab.keyboard.type("mild")
    page.press("Enter")
    page.until("board.teams.some(t => t.name === 'mild' && t.reviewing === 'medium')")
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


def test_a_plan_is_talked_through_edited_approved_and_becomes_cards(page, api):
    shop, _, _ = seed(api, page)
    rows = [
        {"key": "report", "title": "a report per day", "body": "totals per day\ndone when: a test",
         "after": [], "drop": False},
        {"key": "mail", "title": "send it every morning", "body": "by mail", "after": ["report"],
         "drop": False},
    ]  # fmt: skip

    def talk(agent, task, workdir):
        said = {"to": "user", "text": "i would start with the report. who reads it?"}
        first = "there is none yet" in task
        return {"messages": [{**said, "needs_an_answer": True}],
                "text": "goal: the shop knows what it sold" if first else "",
                "cards": rows if first else []}  # fmt: skip

    api.script.answer = talk
    page.press(".", "ArrowLeft")
    page.press("ArrowUp")
    page.focus("newplan")
    page.press("Enter")
    page.see(".head", "nothing is written yet")
    width = "document.querySelector('.crew').offsetWidth"
    page.see(".plan", "the plan shows up here")
    page.shot("plan-empty")
    assert page.tab.evaluate(width) < 250
    page.focus("chat")
    page.tab.keyboard.type("i want a daily report")
    page.press("Enter")
    page.see(".plan .slip", "send it every morning")
    # the plan gets a page's width, the agents above it stay as narrow as in any session
    assert page.tab.evaluate(width) > 290
    assert page.tab.evaluate("document.querySelector('.crew .member').offsetWidth") < 250
    page.see(".log .ask", "who reads it")
    page.press("Escape", "ArrowRight", "ArrowDown", "ArrowDown")
    page.focus("plan")
    page.shot("plan")
    page.press("Enter")
    page.see(".pop", "the plan")
    page.tab.locator("[name=text]").fill("goal: everyone knows what the shop sold")
    page.press("Control+Enter")
    page.see(".planned", "everyone knows")
    page.press("ArrowDown")
    page.until("look().focus.startsWith('pc:')")
    page.press("/")
    page.see(".commands .on", "edit")
    page.tab.keyboard.type("drop")
    page.see(".commands .on", "drop")
    page.press("Escape", "ArrowRight", "ArrowDown", "ArrowDown", "ArrowDown", "Enter")
    page.tab.locator("[name=title]").fill("mail it every morning")
    page.shot("plan-card")
    page.press("Control+Enter")
    page.see(".plan .slip", "mail it every morning")
    page.press("ArrowDown")
    page.focus("approve")
    page.press("Space", "a")
    page.see(".pop", "approve the plan")
    page.shot("approve")
    page.press("Enter")
    page.see("[data-card]", "waits for a report per day")
    page.shot("planned-board")
    titles = [card["title"] for card in api.store.cards(shop["id"]) if card["plan_key"]]
    assert titles == ["a report per day", "mail it every morning"]
    page.tab.keyboard.type("/plan")
    page.press("Enter")
    page.see(".head", "the board says the same")
    page.focus("chat")
    page.press("ArrowRight", "ArrowDown", "ArrowDown", "ArrowDown")
    page.until("look().focus.startsWith('pc:')")
    page.press("Space", "d")
    page.see(".pop", "drop from the plan")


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
    page.press(",", ".", "Enter")
    page.tab.keyboard.type("draft")
    page.tab.locator(".floor-current .side-right .side-handle").click()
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
    page.tab.keyboard.type("/fire partner-2")
    page.press("Enter")
    page.see(".menu", "fire partner-2")
    page.press("y")
    page.until("session().agents.length === 2")
    page.tab.keyboard.type("/hire claude sonnet 5.6")
    page.see(".commands .on", "hire claude sonnet 5.6")
    page.press("Enter")
    page.until("session().agents.length === 3")
    page.press("ArrowRight", "ArrowDown", "ArrowDown", "ArrowDown", "Space", "j")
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


def test_a_session_and_a_plan_talk_can_be_deleted(page, api):
    shop, _, _ = seed(api, page)
    made = api.crew.new_session(shop["id"])
    api.crew.open_plan(shop["id"])
    page.until(f"project().sessions.some(s => s.id === '{made['id']}')")
    for name in (made["name"], "plan"):
        page.tab.evaluate(
            "name => { look().session = true; look().board = false;"
            " look().open = project().sessions.find(s => s.name === name).id; drawAll(); }",
            name,
        )
        page.focus("chat")
        page.press("Space", "d")
        page.see(".menu", f"delete {name}")
        page.press("y")
        page.until(f"!project().sessions.some(s => s.name === '{name}')")
    assert [s["card_id"] is None for s in api.store.sessions(shop["id"])] == [False]

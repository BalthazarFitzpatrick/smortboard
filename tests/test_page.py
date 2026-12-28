"""the page in a real headless browser, on a real server with scripted agents"""

import json
import os
import time

import pytest

from smortboard import kit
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
    made.tab.close()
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
    page.press("n")
    page.see(".pop", "pick a git repo")
    page.tab.evaluate("path => openFolders(path)", str(api.repo.parent))
    page.see("[data-folder]", "shop").click()
    page.see(".pop", "add shop")
    page.shot("look")
    page.press("Enter")
    page.see(".side-left.side-open")
    page.press("n")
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
    page.press("Escape", "n")
    page.see(".head", "session-2")
    page.focus("tab:")
    page.press("Enter")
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
    page.focus("tab:")
    page.shot(f"both-{size}")
    page.press("ArrowLeft")
    page.focus("chat")
    page.press("ArrowLeft")
    page.focus(f"sess:{session['id']}")
    page.press("ArrowLeft")
    page.focus(f"card:{cards['attention']}")
    page.press("ArrowRight", "ArrowRight", "ArrowRight", "ArrowRight")
    page.press("Escape")
    page.press(",", ",")
    page.press(",")
    page.press(".")
    page.press("ArrowDown")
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
    page.see(".commands", "bring an agent in")
    page.tab.keyboard.type("eff")
    page.press("Enter")
    page.see(".commands", "partner")
    page.shot("menu")
    page.tab.keyboard.type("par")
    page.press("Enter")
    page.tab.keyboard.type("low")
    page.press("Enter")
    page.see(".log .sys", "partner is on low effort")
    page.press("Escape", "h")
    page.see(".pop", "hire an agent")
    page.shot("hire")
    page.press("Enter")
    page.see(".member", "partner-2")
    page.press("v")
    page.see(".net")
    page.shot("talk")
    page.press("Escape", "o")
    page.see(".pop", "sessions at once")
    page.shot("settings")
    page.press("ArrowRight")
    page.see(".stage.edge-pulse")
    page.press("Escape")
    assert api.store.projects()[0]["merge"] == "free"
    page.press("Escape", "p")
    page.see(".floors-overview .floor-label", "docs")
    page.shot("overview")
    page.press("ArrowDown", "Enter")
    page.see(".floor-current .title", "docs")


def test_a_team_is_picked_changed_and_saved(page, api):
    seed(api, page)
    page.press(".", "t")
    page.see(".pop", "the team of")
    page.press("ArrowRight", "ArrowRight", "ArrowRight")
    page.see(".opt.on .toggle.on", "trio")
    page.shot("team")
    page.press("Enter")
    page.until("session().agents.length === 3")
    assert api.store.session(api.store.sessions()[0]["id"])["reviewing"] == "high"
    page.press("t", "s")
    page.tab.keyboard.type("mine")
    page.shot("team-name")
    page.press("Enter")
    page.until("board.teams.some(t => t.name === 'mine' && t.own)")
    # a dial changed in the dialog is part of what s saves
    page.press("t", "ArrowDown", "ArrowLeft", "s")
    page.see(".pop", "enter: save")
    page.tab.keyboard.type("mild")
    page.press("Enter")
    page.until("board.teams.some(t => t.name === 'mild' && t.reviewing === 'medium')")
    api.store.drop_team("mild")
    page.until("!board.teams.some(t => t.name === 'mild')")
    page.press("t", "ArrowLeft")
    page.see(".opt.on .toggle.on", "mine")
    page.press("Delete")
    page.see(".pop", "forget the team mine")
    page.press("Enter")
    page.until("!board.teams.some(t => t.own)")
    page.press("/")
    page.tab.keyboard.type("review ")
    page.see(".commands", "real bugs only")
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
    page.press("o")
    page.see(".pop", "servers, skills and hooks")
    page.press("k")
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
    page.press("l")
    page.see(".head", "nothing is written yet")
    page.press("Enter")
    page.tab.keyboard.type("i want a daily report")
    page.press("Enter")
    page.see(".plan .slip", "send it every morning")
    page.see(".log .ask", "who reads it")
    page.press("Escape", "ArrowRight", "ArrowDown", "ArrowDown")
    page.focus("plan")
    page.shot("plan")
    page.press("Enter")
    page.see(".pop", "the plan")
    page.tab.locator("[name=text]").fill("goal: everyone knows what the shop sold")
    page.press("Control+Enter")
    page.see(".planned", "everyone knows")
    page.press("ArrowDown", "ArrowDown", "Enter")
    page.tab.locator("[name=title]").fill("mail it every morning")
    page.shot("plan-card")
    page.press("Control+Enter")
    page.see(".plan .slip", "mail it every morning")
    page.press("a")
    page.see(".pop", "approve the plan")
    page.shot("approve")
    page.press("Enter")
    page.see("[data-card]", "waits for a report per day")
    page.shot("planned-board")
    titles = [card["title"] for card in api.store.cards(shop["id"]) if card["plan_key"]]
    assert titles == ["a report per day", "mail it every morning"]
    page.press("l")
    page.see(".head", "the board says the same")
    page.until("!look().board")
    page.press("ArrowRight", "ArrowDown", "ArrowDown", "ArrowDown")
    page.until("look().focus.startsWith('pc:')")
    page.press("Delete")
    page.see(".pop", "drop from the plan")


def test_a_change_elsewhere_keeps_the_line_and_the_dialog(page, api):
    shop, cards, session = seed(api, page)
    page.press(".", "Enter")
    page.tab.keyboard.type("half a sent")
    api.store.add_message(session["id"], "say", "builder", "news from the builder")
    page.see(".log", "news from the builder")
    page.tab.keyboard.type("ence")
    assert page.tab.locator(".floor-current textarea").input_value() == "half a sentence"
    page.press("Escape", "Escape", ",", "n")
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
    page.press("x")
    page.see(".pop", "reject: a card in checking")
    page.shot("reject")
    page.press("Enter")
    page.until("lane(project(), 'rejected').length === 2")
    page.press("Space")
    page.see(".pop", "a card in")
    page.shot("card")


def test_unsent_text_stays_with_its_session(page, api):
    seed(api, page)
    page.press(".", "Enter")
    page.tab.keyboard.type("not sent yet")
    page.press("Escape", "/")
    line = page.tab.locator(".floor-current textarea")
    assert line.input_value() == "not sent yet"
    page.press("Escape", "n")
    page.see(".head", "session-2")
    assert line.input_value() == ""
    page.press("1")
    page.see(".head", "a card in attention")
    assert line.input_value() == "not sent yet"

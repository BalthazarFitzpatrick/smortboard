"""session mode in a real headless chromium: three sessions halve, the prefix chord zooms and
evens, typing reaches only the focused tile, and the new-session panel starts what it shows. the
vms are FakeVmDriver's local echo relays"""

import time

import pytest

from smortboard.server.access import cookie_name
from smortboard.store.api import Store

from .test_server_sessions import KEY, board, call  # noqa: F401  # board is a fixture

sync_api = pytest.importorskip("playwright.sync_api")


def three_live_sessions(port, repo, count=3):
    ids = []
    for _ in range(count):
        status, row = call(port, "/api/sessions", "POST", {
            "repo": str(repo), "lab": "anthropic", "model": "claude-haiku-5-5", "profile": "me",
        })  # fmt: skip
        assert status == 202
        ids.append(row["id"])
    end = time.monotonic() + 15
    while time.monotonic() < end:
        _, rows = call(port, "/api/sessions")
        if all(r["state"] == "idle" for r in rows if r["id"] in ids):
            return ids
        time.sleep(0.05)
    raise AssertionError(rows)


def near(a, b, tol=3):
    return abs(a - b) <= tol


@pytest.fixture
def page(board):  # noqa: F811
    port, _, _ = board
    with sync_api.sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch()
        except sync_api.Error as exc:
            pytest.skip(f"headless chromium is not installed: {exc}")
        context = browser.new_context(viewport={"width": 1200, "height": 800})
        context.add_cookies(
            [{"name": cookie_name(port), "value": KEY, "url": f"http://127.0.0.1:{port}"}]
        )
        page = context.new_page()
        page.emulate_media(reduced_motion="reduce")
        page.errors = []
        page.on("pageerror", lambda exc: page.errors.append(str(exc)))
        yield page
        browser.close()


def test_three_sessions_halve_zoom_even_and_keys_reach_only_the_focused_tile(board, page):  # noqa: F811
    port, _, repo = board
    ids = three_live_sessions(port, repo)
    expect = sync_api.expect
    page.goto(f"http://127.0.0.1:{port}/ui/sessions.html")

    def tile(session_id):
        return page.locator(f'[data-tile="{session_id}"]')

    def screen(session_id):
        return tile(session_id).locator(".xterm-rows")

    for session_id in ids:
        page.locator(f'.session-chip[data-session="{session_id}"]').click()
        expect(screen(session_id)).to_contain_text(f"session {session_id}")

    area = page.locator("#session-area").bounding_box()
    w, h = area["width"], area["height"]
    first, second, third = (tile(i).bounding_box() for i in ids)
    # the second halves the first side by side, the third halves the focused second, stacked
    assert near(first["x"], area["x"]) and near(first["width"], w / 2) and near(first["height"], h)
    assert near(second["x"], area["x"] + w / 2) and near(second["height"], h / 2)
    assert near(third["x"], second["x"]) and near(third["y"], area["y"] + h / 2)

    # prefix then z: the focused third fills the area, the others hide; again brings them back
    page.keyboard.press("Control+Semicolon")
    page.keyboard.press("KeyZ")
    zoomed = tile(ids[2]).bounding_box()
    assert near(zoomed["width"], w) and near(zoomed["height"], h)
    expect(tile(ids[0])).to_be_hidden()
    page.keyboard.press("Control+Semicolon")
    page.keyboard.press("KeyZ")
    expect(tile(ids[0])).to_be_visible()

    # prefix then -: the focused tile shrinks; prefix then =: every split is even again
    page.keyboard.press("Control+Semicolon")
    page.keyboard.press("Minus")
    assert not near(tile(ids[2]).bounding_box()["height"], h / 2)
    page.keyboard.press("Control+Semicolon")
    page.keyboard.press("Equal")
    assert near(tile(ids[2]).bounding_box()["height"], h / 2)
    assert near(tile(ids[0]).bounding_box()["width"], w / 2)

    # typing reaches only the focused tile
    tile(ids[1]).click()
    page.keyboard.type("only-here")
    page.keyboard.press("Enter")
    expect(screen(ids[1])).to_contain_text("only-here")
    for other in (ids[0], ids[2]):
        expect(screen(other)).not_to_contain_text("only-here")
    assert page.errors == []


def test_new_session_panel_starts_the_pick_and_opens_on_it_again(board, page):  # noqa: F811
    port, manager, repo = board
    with Store(repo / "board.db") as store:
        demo = store.create_board(name="demo")
        store.create_repo(demo["id"], "fixture", str(repo), "main")
    expect = sync_api.expect
    page.goto(f"http://127.0.0.1:{port}/ui/sessions.html")

    def column(n):
        return page.locator(f'.session-picker .col[data-column="{n}"]')

    # the first open lands on the board's repo, the first lab with a profile and its first
    # standard-tier model; the folder shows in full above the columns
    page.locator("#session-new").click()
    expect(column(0).locator(".menu-item.on")).to_have_text("fixture")
    expect(column(1).locator(".menu-item.on")).to_have_text("anthropic")
    expect(column(2).locator(".menu-item.on")).to_contain_text("standard")
    expect(column(3).locator(".menu-item.on")).to_have_count(1)
    expect(page.locator(".session-picker-folder")).to_have_text(str(repo))

    column(2).locator('[data-id="claude-haiku-5-5"]').click()
    page.locator('.session-picker [data-id="session-start"]').click()
    expect(page.locator(".session-picker")).to_have_count(0)
    _, rows = call(port, "/api/sessions")
    assert [(r["repo"], r["model"]) for r in rows] == [(str(repo), "claude-haiku-5-5")]
    first = rows[0]["id"]
    # the new session opens in a tile once it is live
    expect(page.locator(f'[data-tile="{first}"] .xterm-rows')).to_contain_text(f"session {first}")

    # the next open comes back on the same pick. a session going live under it leaves the keys
    # with the panel, so enter alone still starts the next one rather than reaching an agent
    other = three_live_sessions(port, repo, count=1)[0]
    page.keyboard.press("Control+Semicolon")
    page.keyboard.press("KeyN")
    expect(column(2).locator(".menu-item.on")).to_have_attribute("data-id", "claude-haiku-5-5")
    page.evaluate("(id) => window.sessions.openTile({id})", other)
    expect(page.locator(f'[data-tile="{other}"]')).to_be_visible()
    assert page.evaluate("document.activeElement.classList.contains('session-picker')")
    page.keyboard.press("Enter")
    expect(page.locator(".session-picker")).to_have_count(0)
    _, rows = call(port, "/api/sessions")
    assert [r["model"] for r in rows] == ["claude-haiku-5-5"] * 3
    assert page.errors == []

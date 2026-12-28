"""all sessions: who is in them, what the user tells them, and one thread per session at work"""

import contextlib
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from smortboard import profiles, skills
from smortboard.crew.card import CardRun
from smortboard.crew.room import Hold, Room
from smortboard.crew.talk import talk
from smortboard.crew.turns import TurnRunner
from smortboard.engine import credentials, git_bridge
from smortboard.engine.git_bridge import BridgeRefused
from smortboard.engine.vm import SbxDriver, VmDriver, VmError
from smortboard.labs import catalog
from smortboard.labs.registry import LABS, NAMES
from smortboard.store.api import NotFound, Store

MODES = ("plan", "edit", "review")
# after an accept that broke off these mean "try again"; anything else asks for a change
_GO = ("go", "say go", "go on", "yes", "ok", "retry", "try again", "continue")
_WORDS = re.compile(r"[^a-z0-9]+")


class Refused(ValueError):
    """something the user asked for that cannot be done, in words for them"""


def slug(text: str, words: int = 3) -> str:
    parts = _WORDS.sub(" ", text.lower()).split()
    return "-".join(parts[:words])[:32].strip("-") or "session"


class Crew:
    def __init__(
        self,
        store: Store,
        driver: Callable[[], VmDriver] = SbxDriver,
        deliver: Callable[[str, str], credentials.Delivery] = credentials.deliver,
        runner: Callable[[Store, VmDriver], Any] = TurnRunner,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.store, self.deliver, self.sleep = store, deliver, sleep
        self._make_driver, self._make_runner = driver, runner
        self._driver: VmDriver | None = None
        self._runner: Any = None
        self._lock = threading.RLock()
        self._places = threading.Condition()
        self._working = 0
        self._rooms: dict[str, Room] = {}
        # one entry per session with a thread; True asks it to look again before it ends
        self._threads: dict[str, bool] = {}
        self._jobs: dict[str, list[Callable[[], None]]] = {}
        self._timers: dict[str, threading.Timer] = {}
        self._recover()

    def _recover(self) -> None:
        """nothing survives a restart mid-turn, so every session that was at work asks to go on"""
        for session in self.store.sessions():
            for agent in self.store.agents(session["id"]):
                if agent["busy"]:
                    self.store.set_agent(agent["id"], busy=0)
            if session["ended"]:
                continue
            timed = session["data"].get("hold") == "LIMIT_WAIT"
            if session["state"] in ("working", "queued") or timed:
                self._hold(session["id"], Hold("RESTARTED", "smortboard was restarted. say go."))

    # ---- parts made on first use, so the board opens without sbx

    @property
    def driver(self) -> VmDriver:
        with self._lock:
            if self._driver is None:
                self._driver = self._make_driver()
            return self._driver

    def room(self, session_id: str) -> Room:
        with self._lock:
            if self._runner is None:
                self._runner = self._make_runner(self.store, self.driver)
            if session_id not in self._rooms:
                self._rooms[session_id] = Room(
                    self.store, self.driver, self._runner, session_id, self.deliver, self.sleep
                )
            return self._rooms[session_id]

    # ---- sessions

    def open_card(self, card_id: str) -> dict[str, Any]:
        """a card's session; an empty one with its crew when the card never had one"""
        with self._lock:
            found = self.store.session_of(card_id)
            if found:
                return found
            card = self.store.card(card_id)
            name = slug(card["title"])
            made = self.store.add_session(
                card["project_id"], name, f"card/{name}-{card_id}", card_id
            )
            build, review = self._labs_for_card()
            self._add(made["id"], build, "builder", "edit")
            self._add(made["id"], review, "reviewer", "review")
            self.store.add_message(
                made["id"], "sys", "smortboard",
                "nothing runs yet. say go, or what to watch out for, and the card starts.",
            )  # fmt: skip
            return self.store.session(made["id"])

    def new_session(self, project_id: str) -> dict[str, Any]:
        with self._lock:
            self.store.project(project_id)
            number = len(self.store.sessions(project_id)) + 1
            made = self.store.add_session(project_id, f"session-{number}", "")
            branch = f"talk/session-{number}-{made['id']}"
            self.store.set_session(made["id"], branch=branch)
            self._add(made["id"], self._labs()[0], "lead", "edit")
            self.store.add_message(
                made["id"], "sys", "smortboard", "nothing runs yet. say what this is about."
            )
            return self.store.session(made["id"])

    def _labs(self) -> list[str]:
        """labs with an account, claude first; with none at all the crew is still shown"""
        ready = set(profiles.configured_labs())
        return [lab for lab in LABS.values() if lab in ready] or ["anthropic"]

    def _labs_for_card(self) -> tuple[str, str]:
        """codex builds and claude reviews; one lab does both when it is the only one"""
        ready = self._labs()
        return ready[-1], ready[0]

    def _add(self, session_id: str, lab: str, role: str, mode: str, **pick: Any) -> dict[str, Any]:
        model = pick.get("model") or catalog.pick_model(lab, role)
        profile = profiles.pick_available(lab) or "default"
        return self.store.add_agent(
            session_id, role, lab=lab, profile=profile, model=model["id"],
            effort=pick.get("effort") or model["default_effort"], mode=mode,
        )  # fmt: skip

    def end(self, session_id: str) -> None:
        self._cancel_timer(session_id)
        with self._lock:
            if session_id in self._threads:
                raise Refused("it is working. stop it first.")
            # taken, so that nothing starts in a container that is on its way out
            self._threads[session_id] = False
        try:
            session = self.store.session(session_id)
            if session["workdir"]:
                self.room(session_id).close()
            data = {**self.store.session(session_id)["data"], "hold": None, "wake_at": None}
            self.store.set_session(session_id, ended=1, state="done", data=data)
            if not session["ended"]:
                self._tell(session_id, "ended. its container is gone, this stays.")
        except (VmError, OSError, BridgeRefused) as exc:
            vm = self.store.session(session_id)["vm"]
            raise Refused(f"{_plain(exc)}. to drop it as it is: `sbx rm {vm}`") from exc
        finally:
            with self._lock:
                again = self._threads.pop(session_id, False)
            if again:
                self._wake(session_id)

    # ---- what the user says

    def say(
        self, session_id: str, text: str, to: str = "everyone", data: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        text = text.strip()
        if not text:
            raise Refused("there is nothing in that message")
        names = {a["name"]: a for a in self.store.agents(session_id)}
        if to != "everyone" and to not in names:
            raise Refused(f"there is no {to} in this session")
        for agent in names.values():
            if agent["stopped"] and to in ("everyone", agent["name"]):
                self.store.set_agent(agent["id"], stopped=0)
        said = self.store.add_message(session_id, "you", "you", text, to, data)
        self._wake(session_id)
        return said

    def command(self, session_id: str, name: str, words: list[str]) -> None:
        """the fixed list. nothing else is passed on, and never to a lab's own command line"""
        known = {
            "hire": self._hire, "fire": self._fire, "model": self._model, "effort": self._effort,
            "mode": self._mode, "skill": self._skill, "stop": self._stop, "team": self._team,
            "design": self._design, "end": lambda sid: self.end(sid),
        }  # fmt: skip
        if name not in known:
            raise Refused(f"there is no command {name}. these are all: {', '.join(known)}")
        self.store.session(session_id)
        try:
            known[name](session_id, *words)
        except TypeError as exc:
            if "argument" not in str(exc):
                raise
            raise Refused(f"/{name} needs different words. type /{name} to see them") from exc

    def _tell(self, session_id: str, text: str) -> None:
        self.store.add_message(session_id, "sys", "smortboard", text)

    def _agent(self, session_id: str, name: str) -> dict[str, Any]:
        for agent in self.store.agents(session_id):
            if agent["name"] == name:
                return agent
        raise Refused(f"there is no {name} in this session")

    def _hire(
        self, session_id: str, lab: str, model: str, effort: str = "", mode: str = "edit",
        role: str = "builder",
    ) -> None:  # fmt: skip
        if lab not in LABS:
            raise Refused(f"there is no lab {lab}. there is {', '.join(LABS)}")
        if LABS[lab] not in profiles.configured_labs():
            raise Refused(f"there is no {lab} account yet: `smortboard accounts add {lab} <name>`")
        found = catalog.find_model(LABS[lab], model)
        if found is None:
            raise Refused(f"{lab} has no model {model}")
        if mode not in MODES or role not in catalog.ROLES:
            raise Refused(f"mode is {', '.join(MODES)} and role is {', '.join(catalog.ROLES)}")
        self._fits(LABS[lab], found, effort)
        made = self._add(session_id, LABS[lab], role, mode, model=found, effort=effort)
        self._tell(session_id, f"{made['name']} joined: {lab} {found['label']}, {mode}")

    @staticmethod
    def _fits(lab: str, model: dict[str, Any], effort: str) -> None:
        if effort and effort not in catalog.supported_efforts(lab, model["id"]):
            levels = ", ".join(catalog.supported_efforts(lab, model["id"])) or "no effort levels"
            raise Refused(f"{model['label']} has {levels}")

    def _fire(self, session_id: str, name: str) -> None:
        agent = self._agent(session_id, name)
        if len(self.store.agents(session_id)) < 2:
            raise Refused("the last agent stays. end the session instead.")
        self.store.set_agent(agent["id"], gone=1)
        if self._runner is not None:
            self._runner.stop(self.store.session(session_id)["vm"], agent["id"])
        self._tell(session_id, f"{name} left. what it said stays.")

    def _model(self, session_id: str, name: str, model: str) -> None:
        agent = self._agent(session_id, name)
        found = catalog.find_model(agent["lab"], model)
        if found is None:
            raise Refused(f"{NAMES[agent['lab']]} has no model {model}. hire for another lab.")
        efforts = catalog.supported_efforts(agent["lab"], found["id"])
        effort = agent["effort"] if agent["effort"] in efforts else found["default_effort"]
        self.store.set_agent(agent["id"], model=found["id"], effort=effort)
        self._tell(session_id, f"{name} is on {found['label']} from its next turn")

    def _effort(self, session_id: str, name: str, effort: str) -> None:
        agent = self._agent(session_id, name)
        model = catalog.find_model(agent["lab"], agent["model"]) or {"label": agent["model"]}
        self._fits(agent["lab"], {"id": agent["model"], **model}, effort)
        self.store.set_agent(agent["id"], effort=effort)
        self._tell(session_id, f"{name} is on {effort} effort from its next turn")

    def _mode(self, session_id: str, name: str, mode: str) -> None:
        if mode not in MODES:
            raise Refused(f"mode is one of {', '.join(MODES)}")
        self.store.set_agent(self._agent(session_id, name)["id"], mode=mode)
        self._tell(session_id, f"{name} is in {mode} mode from its next turn")

    def _skill(self, session_id: str, name: str, skill: str) -> None:
        self._agent(session_id, name)
        project = self.store.project(self.store.session(session_id)["project_id"])
        body = skills.read(project["path"], skill)
        if body is None:
            raise Refused(f"there is no skill {skill}")
        prompt = f"follow this skill now:\n\n{body}"
        self.say(session_id, f"run the skill {skill}", name, {"prompt": prompt})

    def _stop(self, session_id: str, name: str = "") -> None:
        session = self.store.session(session_id)
        agents = [self._agent(session_id, name)] if name else self.store.agents(session_id)
        self._cancel_timer(session_id)
        for agent in agents:
            self.store.set_agent(agent["id"], stopped=1)
            if self._runner is not None:
                self._runner.stop(session["vm"], agent["id"])
        if name:
            self._tell(session_id, f"{name} stopped. say something to it and it carries on.")

    def _team(self, session_id: str, how: str) -> None:
        if how not in ("together", "split"):
            raise Refused("team is together or split")
        self.store.set_session(session_id, split=int(how == "split"))
        self._tell(
            session_id, "from now on: " + ("one part each" if how == "split" else "together")
        )

    def _design(self, session_id: str, how: str) -> None:
        session = self.store.session(session_id)
        if how not in ("argue", "straight"):
            raise Refused("design is argue or straight")
        if not session["card_id"] or session["phase"] != "new":
            raise Refused("that is only a choice before a card starts")
        self.store.set_session(session_id, argue=int(how == "argue"))
        text = "they argue the design first" if how == "argue" else "the builder starts right away"
        self._tell(session_id, text)

    # ---- cards

    def accept(self, card_id: str) -> None:
        card, session = self.store.card(card_id), self.store.session_of(card_id)
        ready = card["status"] in ("checking", "attention") and card["sha"]
        if not session or not ready or session["phase"] != "checking":
            raise Refused("only a card in checking can be accepted")
        if self._busy(session["id"]):
            raise Refused("this card is being worked on")
        for agent in self.store.agents(session["id"]):
            self.store.set_agent(agent["id"], stopped=0)
        self._wake(session["id"], lambda: CardRun(self.room(session["id"])).land())

    def reject(self, card_id: str) -> None:
        card, session = self.store.card(card_id), self.store.session_of(card_id)
        if card["status"] == "accepted":
            raise Refused("this card is already accepted")
        if session and self._busy(session["id"]):
            raise Refused("this card is being worked on. stop it first.")
        if session:
            self.end(session["id"])
        if card["pr_url"]:
            path = self.store.project(card["project_id"])["path"]
            try:
                if git_bridge.view_pull(path, card["pr_url"]).state == "open":
                    git_bridge.close_pull(path, card["pr_url"])
            except BridgeRefused as exc:
                raise Refused(str(exc)) from exc
        self.store.set_card(card_id, status="rejected", reason=None)

    # ---- the threads

    def _busy(self, session_id: str) -> bool:
        with self._lock:
            return session_id in self._threads

    def _wake(self, session_id: str, job: Callable[[], None] | None = None) -> None:
        self._cancel_timer(session_id)
        with self._lock:
            if job:
                self._jobs.setdefault(session_id, []).append(job)
            if session_id in self._threads:
                self._threads[session_id] = True
                return
            self._threads[session_id] = False
        name = f"session-{session_id}"
        threading.Thread(target=self._work, args=(session_id,), name=name, daemon=True).start()

    def _work(self, session_id: str) -> None:
        while True:
            try:
                with self._place(session_id):
                    self._run(session_id)
            except Hold as hold:
                self._hold(session_id, hold)
                if hold.reason in ("SPEND_CAP", "LIMIT"):
                    # what was said before the question is no answer to it
                    with self._lock:
                        self._threads[session_id] = False
                elif hold.reason == "STOPPED" and self._stopped(session_id):
                    # nor does a message from before the stop start it again
                    with self._lock:
                        self._threads[session_id] = False
            except NotFound:
                pass  # its project was removed meanwhile
            except Exception as exc:  # a thread that dies silently would leave it "working" forever
                self._hold(session_id, Hold("CRASH", f"{_plain(exc)}. say go to try again."))
            with self._lock:
                if self._threads.get(session_id):
                    self._threads[session_id] = False
                    continue
                self._threads.pop(session_id, None)
                return

    def _stopped(self, session_id: str) -> bool:
        return any(agent["stopped"] for agent in self.store.agents(session_id))

    def _place(self, session_id: str) -> "_Place":
        return _Place(self, session_id)

    def _run(self, session_id: str) -> None:
        session = self.store.session(session_id)
        room = self.room(session_id)
        with self._lock:
            jobs = self._jobs.pop(session_id, [])
        landing = session["phase"] == "checking" and session["data"].get("landing")
        self._answered(room, session)
        self.store.set_session(session_id, state="working", ended=0)
        for job in jobs:
            job()
        if jobs:
            return
        if session["card_id"] and session["phase"] != "closed":
            said = [m["text"].lower().strip(" .!") for m in room.orders(take=False)]
            if landing and said and all(text in _GO for text in said):
                room.orders()
                CardRun(room).land()
            else:
                self._run_card(room, session)
        else:
            self.store.set_session(session_id, state=talk(room))

    def _run_card(self, room: Room, session: dict[str, Any]) -> None:
        run = CardRun(room)
        self.store.set_card(session["card_id"], status="doing", reason=None)
        if session["phase"] == "checking":
            orders = room.orders()
            if not orders:
                # woken by nothing new, such as a retry after a refused merge
                self.store.set_card(session["card_id"], status="checking")
                self.store.set_session(session["id"], state="done")
                return
            run.change(orders)
        run.run()

    def _answered(self, room: Room, session: dict[str, Any]) -> None:
        """the user's word after a hold; for all but a disagreement it only says to go on"""
        reason = session["data"].get("hold")
        if not reason:
            return
        room.save(hold=None)
        if reason in ("DISAGREEMENT", "MERGE_CONFLICT", "TESTS_FAILED", "REVIEW_REJECTED"):
            return
        if session["phase"] in ("checking", "closed") or not session["card_id"]:
            if reason in ("SPEND_CAP", "LIMIT"):
                self._go_on(room, reason, room.orders(take=False))
            return
        self._go_on(room, reason, room.orders())

    def _go_on(self, room: Room, reason: str, orders: list[dict[str, Any]]) -> None:
        said = " ".join(m["text"].lower() for m in orders)
        if reason == "SPEND_CAP":
            if said.split()[:1] in (["no"], ["stop"], ["wait"]):
                raise Hold(reason, "it stays paused. say go when it may spend more.")
            room.lift_cap()
        elif reason == "LIMIT":
            if "switch" in said:
                self._switch_limited(room)
            elif "wait" in said:
                resets = room.data.get("wake_at") or 0
                if resets > time.time():
                    raise Hold("LIMIT_WAIT", "waiting for the limit to reset", resets)

    def _switch_limited(self, room: Room) -> None:
        for agent in room.agents():
            other = profiles.next_available(lab=agent["lab"])
            current = self.store.agent(agent["id"])["profile"]
            if other and other != current and profiles.is_limited(current, lab=agent["lab"]):
                room.switch(self.store.agent(agent["id"]), other)

    def _hold(self, session_id: str, hold: Hold) -> None:
        try:
            session = self.store.session(session_id)
        except NotFound:
            return
        data = {**session["data"], "hold": hold.reason, "wake_at": hold.wake_at}
        self.store.set_session(session_id, state="waiting", data=data)
        quiet = hold.reason == "LIMIT_WAIT"
        if hold.text:
            kind, to = ("sys", "everyone") if quiet else ("ask", "you")
            self.store.add_message(session_id, kind, "smortboard", hold.text, to)
        if session["card_id"]:
            status = self.store.card(session["card_id"])["status"]
            # a refused landing leaves the card in checking, where it can be accepted again
            if session["phase"] != "checking" and status != "accepted":
                self.store.set_card(session["card_id"], status="attention", reason=hold.reason)
            elif session["phase"] == "checking":
                self.store.set_card(session["card_id"], status="checking", reason=hold.reason)
        if quiet and hold.wake_at:
            self._wake_later(session_id, hold.wake_at)

    def _wake_later(self, session_id: str, at: float) -> None:
        timer = threading.Timer(max(1.0, at - time.time() + 5), self._timed, args=(session_id,))
        timer.daemon = True
        with self._lock:
            self._timers[session_id] = timer
        timer.start()

    def _timed(self, session_id: str) -> None:
        with contextlib.suppress(NotFound):
            session = self.store.session(session_id)
            if not session["ended"] and session["data"].get("hold") == "LIMIT_WAIT":
                self._wake(session_id)

    def _cancel_timer(self, session_id: str) -> None:
        with self._lock:
            timer = self._timers.pop(session_id, None)
        if timer:
            timer.cancel()

    def close(self) -> None:
        """the board goes down: no agent works on where nobody listens"""
        for session_id in list(self._timers):
            self._cancel_timer(session_id)
        if self._runner is not None:
            self._runner.stop_all()

    def join(self, timeout: float = 30.0) -> None:
        """waits until no session is at work; the tests use it"""
        end = time.monotonic() + timeout
        while self._threads and time.monotonic() < end:
            time.sleep(0.01)
        if self._threads:
            raise TimeoutError("a session is still at work")


class _Place:
    """one of the `sessions at once`; the rest show as queued until one is free"""

    def __init__(self, crew: Crew, session_id: str) -> None:
        self.crew, self.session_id = crew, session_id

    def __enter__(self) -> None:
        crew = self.crew
        with crew._places:
            if crew._working >= int(crew.store.settings()["many"]):
                crew.store.set_session(self.session_id, state="queued")
            # the setting can be raised while someone waits, so look again now and then
            while crew._working >= int(crew.store.settings()["many"]):
                crew._places.wait(timeout=2)
            crew._working += 1

    def __exit__(self, *_: object) -> None:
        with self.crew._places:
            self.crew._working -= 1
            self.crew._places.notify_all()


def _plain(exc: Exception) -> str:
    if isinstance(exc, FileNotFoundError) and "sbx" in str(exc):
        return "sbx is not installed, so there are no containers. see `smortboard check`"
    if isinstance(exc, VmError):
        return f"the container did not work: {str(exc)[-300:]}"
    return f"{type(exc).__name__}: {str(exc)[-300:]}"

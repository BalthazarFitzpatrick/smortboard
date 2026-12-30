"""all sessions: who is in them, what the user tells them, and one thread per session at work"""

import contextlib
import re
import shutil
import threading
import time
from collections.abc import Callable
from typing import Any

from smortboard import profiles, repos, skills
from smortboard.crew import plan as plans
from smortboard.crew import teams
from smortboard.crew.card import CardRun, only_go
from smortboard.crew.room import Hold, Room
from smortboard.crew.talk import talk
from smortboard.crew.turns import TurnRunner
from smortboard.engine import credentials, git_bridge
from smortboard.engine.git_bridge import BridgeRefused
from smortboard.engine.vm import SbxDriver, VmDriver, VmError
from smortboard.labs import catalog
from smortboard.labs.registry import LABS, NAMES
from smortboard.store.api import NotFound, Store

# restarts in a row without a word from anybody, before it asks instead of trying once more
RESTARTS = 2
AGAIN = "say go to try again."
LIMITED = "LIMIT_WAIT"
# how often to look whether a branch the user merges by hand has arrived in the base
MERGE_LOOK_SECONDS = 60
# whom a message can come from or go to besides the agents
_NOT_A_NAME = {"you", "user", "everyone", "smortboard"}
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
        self._leaving = threading.Event()
        # sessions whose container is being made ahead of their first message
        self._opening: set[str] = set()
        for session in self.store.sessions():
            for agent in self.store.agents(session["id"]):
                if agent["busy"]:
                    # no turn outlives the program that listens to it
                    self.store.set_agent(agent["id"], busy=0)

    def carry_on(self) -> None:
        """after a start: whoever was at work goes on where it was. who was stopped or waits for the
        user stays as it is"""
        stopped = self._board_stopped()
        for session in self.store.sessions():
            if session["ended"]:
                continue
            if stopped:
                if session["state"] in ("working", "queued"):
                    # it went down before the stop had reached this one
                    self._stop(session["id"])
                    self.room(session["id"]).save(board_stopped=True)
                    self._hold(session["id"], Hold("STOPPED", "stopped with the whole board."))
                continue
            data = session["data"]
            if session["state"] in ("working", "queued"):
                self._go_on_after_restart(session)
            elif data.get("hold") == "LIMIT_WAIT" and data.get("wake_at"):
                self._wake_later(session["id"], data["wake_at"])
        for project in self.store.projects():
            self.start_ready(project["id"])

    def _board_stopped(self) -> bool:
        return self.store.settings()["stopped"] == "yes"

    def stop_board(self) -> int:
        """stops every session at work, and nothing starts by itself until the board resumes. returns
        how many were stopped"""
        # first, so nothing starts behind the ones that stop
        self.store.set_setting("stopped", "yes")
        found = [s for s in self.store.sessions() if not s["ended"] and self._at_work(s)]
        for session in found:
            self._stop(session["id"])
            self.room(session["id"]).save(board_stopped=True)
        return len(found)

    @staticmethod
    def _at_work(session: dict[str, Any]) -> bool:
        # one that waits for a limit goes on by itself, so it counts
        return session["state"] in ("working", "queued") or session["data"].get("hold") == LIMITED

    def resume_board(self) -> int:
        """carries on what `stop_board` stopped. a session the user stopped alone stays stopped"""
        self.store.set_setting("stopped", "no")
        found = [
            session["id"]
            for session in self.store.sessions()
            if not session["ended"] and session["data"].get("board_stopped")
        ]
        resumed = [session_id for session_id in found if self._stopped(session_id)]
        for session_id in found:
            self.room(session_id).save(board_stopped=False)
        for session_id in resumed:
            self._resume(session_id)
        for project in self.store.projects():
            self.start_ready(project["id"])
        return len(resumed)

    def _go_on_after_restart(self, session: dict[str, Any]) -> None:
        said, _ = self.store.talk(session["id"])
        before = session["data"].get("restart") or {}
        tries = before.get("tries", 0) + 1 if before.get("said") == said else 1
        data = {**session["data"], "restart": {"said": said, "tries": tries}}
        self.store.set_session(session["id"], data=data)
        if tries > RESTARTS:
            text = "smortboard was restarted again and nothing got further in between. say go."
            self._hold(session["id"], Hold("RESTARTED", text))
            return
        self._tell(session["id"], "smortboard was restarted, this goes on")
        self._wake(session["id"])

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
                    self.store, self.driver, self._runner, session_id, self.deliver, self.sleep,
                    self._leaving,
                )  # fmt: skip
            return self._rooms[session_id]

    def work_from(self, project_id: str, base: str, create: bool = False) -> dict[str, Any]:
        """another branch for a project to start from and go back to"""
        repos.ready_base(self.store.project(project_id)["path"], base, create)
        with self._lock:
            ids = {session["id"] for session in self.store.sessions(project_id)}
            if ids & self._threads.keys():
                raise Refused("a session of this project is working. stop it first.")
            for session_id in ids & self._rooms.keys():
                self._rooms[session_id].forget_space()
            return self.store.set_project(project_id, base=base)

    # ---- sessions

    def open_card(self, card_id: str) -> dict[str, Any]:
        """a card's session; an empty one with the usual team when the card never had one"""
        with self._lock:
            found = self.store.session_of(card_id)
            if found:
                return found
            card = self.store.card(card_id)
            name = slug(card["title"])
            made = self.store.add_session(
                card["project_id"], name, f"card/{name}-{card_id}", card_id
            )
            self._bring(made["id"], self._team_for(card))
            self.store.add_message(
                made["id"], "sys", "smortboard",
                "nothing runs yet. say go, or what to watch out for, and the card starts.",
            )  # fmt: skip
            return self.store.session(made["id"])

    def _team_for(self, card: dict[str, Any]) -> dict[str, Any]:
        """the team that was put together where the card was planned, else the usual one"""
        if card["planned_in"]:
            session = self.store.session(card["planned_in"])
            agents = self.store.agents(session["id"])
            # one agent alone is what every session begins with, so nobody chose that
            if len(agents) > 1 and any(agent["builds"] for agent in agents):
                return teams.of_session(self.store, session)
        return teams.default(self.store)

    def new_session(self, project_id: str) -> dict[str, Any]:
        with self._lock:
            self.store.project(project_id)
            names = [session["name"] for session in self.store.sessions(project_id)]
            used = [int(name[8:]) for name in names if re.fullmatch(r"session-\d+", name)]
            number = max(used, default=0) + 1
            made = self.store.add_session(project_id, f"session-{number}", "")
            branch = f"talk/session-{number}-{made['id']}"
            self.store.set_session(made["id"], branch=branch)
            self._bring(made["id"], teams.listed(self.store)["solo"])
            self.store.add_message(
                made["id"], "sys", "smortboard", "nothing runs yet. say what this is about."
            )
        self._get_ready(made["id"])
        return self.store.session(made["id"])

    def _get_ready(self, session_id: str) -> None:
        with self._lock:
            self._opening.add(session_id)
        name = f"ready-{session_id}"
        threading.Thread(target=self._open, args=(session_id,), name=name, daemon=True).start()

    def _open(self, session_id: str) -> None:
        """what is wrong is said before anybody has written a word"""
        try:
            room = self.room(session_id)
            if room.get_ready():
                room.note("the container is ready")
        except NotFound:
            pass  # deleted meanwhile
        except Exception as exc:
            hold = exc if isinstance(exc, Hold) else Hold("CRASH", f"{_plain(exc)}. {AGAIN}")
            with contextlib.suppress(NotFound):
                # a message that came meanwhile tries again by itself, and says so if it fails too
                over = self._leaving.is_set() or self.store.session(session_id)["ended"]
                if not over and not self._busy(session_id):
                    self._hold(session_id, hold)
        finally:
            with self._lock:
                self._opening.discard(session_id)

    # ---- plan mode: a session where nothing gets built, until its plan is accepted or rejected

    def _resting(self, session_id: str) -> None:
        """inside the lock: nobody is in the middle of a turn"""
        if session_id in self._threads:
            raise Refused("they are still at it. wait a moment, or stop them first.")

    def _switch(self, session_id: str, mode: str) -> None:
        for agent in self.store.agents(session_id):
            if agent["builds"]:
                # its thread belongs to the other copy of the code; it reads the record instead
                self.store.set_agent(agent["id"], thread=None, totals={})
        kept = self.store.session(session_id)["data"]
        data = {**kept, "hold": None, "waiting": [], "asking": [], "ready": False}
        data["shown"] = None
        self.store.set_session(session_id, mode=mode, state="idle", data=data)

    def _plan(self, session_id: str) -> None:
        with self._lock:
            session = self.store.session(session_id)
            if session["card_id"]:
                raise Refused("this session builds one card. plan in a session of its own")
            if session["mode"] == "plan":
                return
            if not any(agent["plans"] for agent in self.store.agents(session_id)):
                raise Refused("nobody here plans yet. make at least one agent a planner")
            self._resting(session_id)
            self._switch(session_id, "plan")
        self._tell(session_id, "plan mode. nothing is built until you accept a plan.")

    def _accept(self, session_id: str, number: str) -> None:
        """its cards go on the board and start, each once what it waits for is merged. only cards
        that have not started change"""
        with self._lock:
            session = self.store.session(session_id)
            if session["mode"] != "plan":
                raise Refused("there is no plan to accept here")
            self._resting(session_id)
            with plans.writing:
                rows = self._put_on_board(session_id, int(number))
            self._switch(session_id, "work")
        did = ", ".join(f"{row['title']} ({row['what']})" for row in rows) or "no card changed"
        self._tell(session_id, f"plan {number} accepted: {did}. the cards start by themselves")
        self.start_ready(session["project_id"])

    def _reject(self, session_id: str) -> None:
        with self._lock:
            if self.store.session(session_id)["mode"] != "plan":
                raise Refused("there is no plan to reject here")
            self._resting(session_id)
            with plans.writing:
                gone = self.store.reject_plan(session_id)
                self._switch(session_id, "work")
                plans.back_to_board(self.store, session_id)
        what = "the plan was rejected. it stays in the history" if gone else "plan mode is off"
        self._tell(session_id, f"{what}. nothing was built.")

    def _needs_planner(self, session_id: str, without: str) -> None:
        if self.store.session(session_id)["mode"] == "plan" and not any(
            agent["plans"] for agent in self.store.agents(session_id) if agent["name"] != without
        ):
            raise Refused("someone has to plan while plan mode is on")

    def _put_on_board(self, session_id: str, number: int) -> list[dict[str, Any]]:
        project_id = self.store.session(session_id)["project_id"]
        plan = plans.current(self.store, session_id)
        if not plan["cards"]:
            raise Refused("the plan has no card yet, so there is nothing to build")
        if plan["number"] != number:
            raise Refused("the plan was changed meanwhile. look at it again")
        board = plans.on_board(self.store, session_id)
        rows = plans.difference(self.store, session_id)
        if any(self._starting(card) for card in board.values()):
            raise Refused("a card of this plan is just starting. try again in a moment")
        planned = {row["key"]: row for row in plan["cards"]}
        for row in rows:
            if row["what"] == "dropped":
                self.store.remove_card(board.pop(row["key"])["id"])
                continue
            card = planned[row["key"]]
            if row["what"] == "new":
                made = self.store.add_card(
                    project_id, card["title"], card["body"], card["key"], session_id
                )
                board[card["key"]] = made
            else:
                self.store.set_card(
                    board[card["key"]]["id"], title=card["title"], body=card["body"]
                )
        for key, card in planned.items():
            if not plans.started(self.store, board[key]):
                waits = [board[other]["id"] for other in card["after"]]
                self.store.set_card(board[key]["id"], waits_for=waits, starts=1)
        self.store.accept_plan(session_id, number)
        return rows

    def _starting(self, card: dict[str, Any]) -> bool:
        """its thread runs, but the store does not say so yet"""
        session = self.store.session_of(card["id"])
        fresh = not plans.started(self.store, card)
        return fresh and bool(session) and self._busy(session["id"])

    def start_ready(self, project_id: str) -> None:
        """starts what an accepted plan put on the board and waits for nothing any more"""
        if self._board_stopped():
            return
        project = self.store.project(project_id)
        cards = {card["id"]: card for card in self.store.cards(project_id)}
        look_again = False
        for card in cards.values():
            if not card["starts"] or card["status"] != "to do":
                continue
            before = [cards[one] for one in card["waits_for"] if one in cards]
            if any(other["status"] != "accepted" for other in before):
                continue
            if all(self._merged(project, other) for other in before):
                self._start(card["id"], before)
            else:
                look_again = True
        if look_again and not self._leaving.is_set():
            self._timer(f"plan-{project_id}", MERGE_LOOK_SECONDS, self._look_at_merges, project_id)

    def _look_at_merges(self, project_id: str) -> None:
        with contextlib.suppress(NotFound):
            self.start_ready(project_id)

    @staticmethod
    def _merged(project: dict[str, Any], card: dict[str, Any]) -> bool:
        """accepted with a pull request means merged; a plain branch is the user's to merge"""
        if card["pr_url"]:
            return True
        try:
            return git_bridge.holds(project["path"], project["base"], card["sha"] or "")
        except BridgeRefused:
            return False

    def _start(self, card_id: str, before: list[dict[str, Any]]) -> None:
        with self._lock:
            card = self.store.card(card_id)
            session = self.open_card(card_id)
            if set(card["waits_for"]) - {other["id"] for other in before}:
                # a new plan was accepted during the look; that looked again itself
                return
            if not card["starts"] or plans.started(self.store, card) or self._busy(session["id"]):
                return
            # in this order, so a restart in between finds it queued and goes on
            self.store.set_session(session["id"], state="queued")
            self.store.set_card(card_id, starts=0)
            merged = ", ".join(f"`{other['title']}`" for other in before)
            why = f", now that {merged} is merged" if before else ""
            self._tell(session["id"], f"this starts by itself, as accepted in the plan{why}")
            self._wake(session["id"])

    def _bring(self, session_id: str, team: dict[str, Any]) -> None:
        """this team instead of whoever is there; those who said something stay in the transcript"""
        spoke = {message["author"] for message in self.store.messages(session_id)}
        for agent in self.store.agents(session_id):
            if agent["name"] in spoke or agent["tokens"]:
                self.store.set_agent(agent["id"], gone=1)
            else:
                self.store.drop_agent(agent["id"])
        for row in teams.usable(team):
            self._add(session_id, row)
        levels = {"planning": team["planning"], "reviewing": team["reviewing"]}
        self.store.set_session(session_id, **levels)

    def _add(self, session_id: str, row: dict[str, Any]) -> dict[str, Any]:
        profile = profiles.pick_available(row["lab"]) or "default"
        return self.store.add_agent(
            session_id, teams.called(row["job"]), lab=row["lab"], profile=profile,
            model=row["model"], effort=row["effort"], **teams.JOBS[row["job"]],
        )  # fmt: skip

    def end(self, session_id: str) -> None:
        self._cancel_timer(session_id)
        with self._lock:
            if session_id in self._threads:
                raise Refused("it is working. stop it first.")
            # taken, so that nothing starts in a container that is on its way out
            self._threads[session_id] = False
        try:
            with self._lock:
                opening = session_id in self._opening
            session = self.store.session(session_id)
            if session["workdir"] or opening:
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

    def delete(self, session_id: str) -> None:
        """ends it and forgets the talk. what was committed stays on its branch"""
        if self.store.session(session_id)["card_id"]:
            raise Refused("it belongs to a card. reject the card, or end the session.")
        self.end(session_id)
        self.store.remove_session(session_id)
        with self._lock:
            self._rooms.pop(session_id, None)
        shutil.rmtree(self.store.path.parent / "logs" / session_id, ignore_errors=True)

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
            "job": self._job, "rename": self._rename, "name": self._name, "skill": self._skill, "stop": self._stop, "resume": self._resume, "team": self._team,
            "save": self._save, "planning": self._planning, "review": self._review,
            "plan": self._plan, "accept": self._accept, "reject": self._reject,
            "repair": self._repair, "turns": self._turns, "push": self._push,
            "end": lambda sid: self.end(sid),
        }  # fmt: skip
        if name not in known:
            raise Refused(f"there is no command {name}. these are all: {', '.join(known)}")
        try:
            known[name](session_id, *words)
        except TypeError as exc:
            if "argument" not in str(exc):
                raise
            raise Refused(f"/{name} needs different words. type /{name} to see them") from exc

    def _repair(self, session_id: str) -> None:
        """the one git setting that keeps a container from copying the repo, then on with it"""
        project = self.store.project(self.store.session(session_id)["project_id"])
        git_bridge.repair_folder(project["path"])
        self._tell(session_id, "core.bare is off, the repo can be copied again")
        room = self.room(session_id)
        # somebody still owes an answer, or it was only the start that went wrong
        if room.orders(take=False) or room.data.get("waiting") or room.session["card_id"]:
            return self._wake(session_id)
        room.save(hold=None)
        self.store.set_session(session_id, state="idle")
        self._get_ready(session_id)

    def _turns(self, session_id: str, based: str) -> None:
        """turn based or not: what happens with a message to everyone in a session without a card"""
        if based not in ("on", "off"):
            raise Refused("turn based is on or off")
        if self.store.session(session_id)["card_id"]:
            raise Refused("a card has its own order: build, test, review")
        self.room(session_id).save(at_once=based == "off")
        how = "one after another" if based == "on" else "all at once, then they react in turn"
        self._tell(session_id, f"turn based is {based}. a message to everyone is answered {how}.")

    def _push(self, session_id: str, mode: str = "") -> None:
        """push the session branch to origin. `push` now, `push on|off` after every turn home"""
        project = self.store.project(self.store.session(session_id)["project_id"])
        if not git_bridge.has_remote(project["path"]):
            raise Refused("this repo has no origin to push to")
        if mode in ("on", "off"):
            self.room(session_id).save(push=mode == "on")
            word = "on, after every turn" if mode == "on" else "off"
            return self._tell(session_id, f"auto push is {word}.")
        if mode:
            raise Refused("push, or push on, or push off")
        branch = self.store.session(session_id)["branch"]
        try:
            git_bridge.push(project["path"], branch)
        except BridgeRefused as exc:
            raise Refused(str(exc)) from exc
        self._tell(session_id, f"pushed {branch} to origin.")

    def _tell(self, session_id: str, text: str) -> None:
        self.store.add_message(session_id, "sys", "smortboard", text)

    def _agent(self, session_id: str, name: str) -> dict[str, Any]:
        for agent in self.store.agents(session_id):
            if agent["name"] == name:
                return agent
        raise Refused(f"there is no {name} in this session")

    def _hire(
        self, session_id: str, lab: str, model: str, effort: str = "", job: str = "both"
    ) -> None:
        found = self._offered(lab, model)
        if job not in teams.JOBS or teams.JOBS[job]["builds"]:
            raise Refused("a new agent plans, reviews or does both. /job hands the building over")
        here = len(self.store.agents(session_id))
        if here >= teams.MOST:
            raise Refused(f"{teams.MOST} agents are enough here. send one home first.")
        self._fits(LABS[lab], found, effort)
        row = {"lab": LABS[lab], "model": found["id"], "job": job}
        made = self._add(session_id, {**row, "effort": effort or found["default_effort"]})
        if here == 1 and not self.store.session(session_id)["card_id"]:
            # the dials for one agent leave a second one nothing to do on the cards planned here
            self.store.set_session(session_id, planning="medium", reviewing="medium")
        self._tell(session_id, f"{made['name']} joined: {lab} {found['label']}")

    @staticmethod
    def _fits(lab: str, model: dict[str, Any], effort: str) -> None:
        if effort and effort not in catalog.supported_efforts(lab, model["id"]):
            levels = ", ".join(catalog.supported_efforts(lab, model["id"])) or "no effort levels"
            raise Refused(f"{model['label']} has {levels}")

    def _fire(self, session_id: str, name: str) -> None:
        agent = self._agent(session_id, name)
        if len(self.store.agents(session_id)) < 2:
            raise Refused("the last agent stays. end the session instead.")
        if agent["builds"]:
            raise Refused(f"{name} builds. hand that over first: /job <agent> builds")
        self._needs_planner(session_id, name)
        self.store.set_agent(agent["id"], gone=1)
        if self._runner is not None:
            self._runner.stop(self.store.session(session_id)["vm"], agent["id"])
        self._tell(session_id, f"{name} left. what it said stays.")

    def _model(
        self, session_id: str, name: str, model: str, lab: str = "", effort: str = ""
    ) -> None:
        agent = self._agent(session_id, name)
        lab = lab or NAMES[agent["lab"]]
        found = self._offered(lab, model)
        self._fits(LABS[lab], found, effort)
        efforts = catalog.supported_efforts(LABS[lab], found["id"])
        kept = agent["effort"] if agent["effort"] in efforts else found["default_effort"]
        values = {"model": found["id"], "effort": effort or kept}
        with self._lock:
            if LABS[lab] != agent["lab"]:
                # a turn that ends now would leave the old lab's thread with the new one
                self._resting(session_id)
                values |= {"lab": LABS[lab], "thread": None, "totals": {}, "context_pct": 0}
                values["profile"] = profiles.pick_available(LABS[lab]) or "default"
            self.store.set_agent(agent["id"], **values)
        self._tell(session_id, f"{name} is on {lab} {found['label']} from its next turn")

    @staticmethod
    def _offered(lab: str, model: str) -> dict[str, Any]:
        """a model of a lab there is an account for"""
        if lab not in LABS:
            raise Refused(f"there is no lab {lab}. there is {', '.join(LABS)}")
        if LABS[lab] not in profiles.configured_labs():
            raise Refused(f"there is no {lab} account yet. add one in the settings.")
        found = catalog.find_model(LABS[lab], model)
        if found is None:
            raise Refused(f"{lab} has no model {model}")
        return found

    def _effort(self, session_id: str, name: str, effort: str) -> None:
        agent = self._agent(session_id, name)
        model = catalog.find_model(agent["lab"], agent["model"]) or {"label": agent["model"]}
        self._fits(agent["lab"], {"id": agent["model"], **model}, effort)
        self.store.set_agent(agent["id"], effort=effort)
        self._tell(session_id, f"{name} is on {effort} effort from its next turn")

    def _job(self, session_id: str, name: str, job: str) -> None:
        agent = self._agent(session_id, name)
        if job not in teams.JOBS:
            raise Refused(f"a job is one of {', '.join(teams.JOBS)}")
        if teams.job_of(agent) == job:
            return
        ticks = teams.JOBS[job]
        if agent["builds"] and not ticks["builds"]:
            raise Refused("someone has to build. give that job to another agent instead")
        if not ticks["plans"]:
            self._needs_planner(session_id, name)
        if ticks["builds"] and not agent["builds"]:
            # one builder at any time: the old one goes on beside the new one
            for other in self.store.agents(session_id):
                if other["builds"]:
                    self.store.set_agent(other["id"], **teams.JOBS["both"])
                    self._tell(session_id, f"{other['name']} plans and reviews from its next turn")
        self.store.set_agent(agent["id"], **ticks)
        does = " and ".join(word for word, on in ticks.items() if on)
        self._tell(session_id, f"{name} {does} from its next turn")

    def _rename(self, session_id: str, name: str, new: str) -> None:
        with self._lock:
            agent = self._agent(session_id, name)
            new = new.strip().lower()
            if new == name:
                return
            if not teams.NAME.fullmatch(new):
                raise Refused("a name is up to 24 small letters, digits and dashes")
            if new in _NOT_A_NAME:
                raise Refused(f"{new} already means something here. take another name")
            before = self.store.session(session_id)["data"].get("renamed", {})
            if new in self.store.names_taken(session_id) and before.get(new) != name:
                raise Refused(f"{new} is or was somebody else in this session")
            self._resting(session_id)
            self.store.rename_agent(agent["id"], new)
        self._tell(session_id, f"{name} is now called {new}")

    def _name(self, session_id: str, name: str) -> None:
        """what the session is called. its branch and container keep theirs"""
        name = " ".join(name.split())
        if not 0 < len(name) <= 40:
            raise Refused("a session's name has 1 to 40 letters")
        if name != self.store.session(session_id)["name"]:
            self.store.set_session(session_id, name=name)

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

    def _resume(self, session_id: str) -> None:
        """clear a stop and carry on, the same as writing to it but without a message"""
        agents = self.store.agents(session_id)
        if not any(agent["stopped"] for agent in agents):
            raise Refused("nothing here is stopped")
        for agent in agents:
            self.store.set_agent(agent["id"], stopped=0)
        self._tell(session_id, "carrying on.")
        # as a job, which a thread that is still stopping does not drop
        self._wake(session_id, lambda: self._run(session_id))

    def _team(self, session_id: str, name: str) -> None:
        found = teams.listed(self.store).get(name)
        if found is None:
            raise Refused(
                f"there is no team {name}. there is {', '.join(teams.listed(self.store))}"
            )
        with self._lock:
            if session_id in self._threads:
                raise Refused("it is working. stop it first.")
            planning = self.store.session(session_id)["mode"] == "plan"
            if planning and not any(teams.JOBS[row["job"]]["plans"] for row in found["agents"]):
                raise Refused(f"nobody in {name} plans, and plan mode is on")
            self._bring(session_id, found)
        self._tell(session_id, f"the team is now {name}")

    def _save(self, session_id: str, name: str) -> None:
        teams.save(self.store, name, teams.of_session(self.store, self.store.session(session_id)))
        self._tell(session_id, f"saved this team as {name}")

    def _planning(self, session_id: str, level: str) -> None:
        session = self.store.session(session_id)
        if not session["card_id"] or session["phase"] != "new":
            raise Refused("how much they plan is a choice before a card starts")
        self._dial(session_id, "planning", level)

    def _review(self, session_id: str, level: str) -> None:
        if not self.store.session(session_id)["card_id"]:
            raise Refused("only the work on a card is reviewed")
        self._dial(session_id, "reviewing", level)

    def _dial(self, session_id: str, which: str, level: str) -> None:
        if level not in teams.LEVELS:
            raise Refused(f"{which} is one of {', '.join(teams.LEVELS)}")
        self.store.set_session(session_id, **{which: level})
        self._tell(session_id, f"{which} is {level}")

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
        room = self.room(session["id"])
        # saved first, so the yes also counts when it waits in the queue and the board restarts
        room.save(landing=True)
        self._wake(session["id"], lambda: CardRun(room).land())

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
            if self._leaving.is_set():
                return self._left(session_id)
            try:
                with self._place(session_id):
                    self._run(session_id)
                self._others_may_start(session_id)
            except Hold as hold:
                if self._leaving.is_set():
                    # its state stays "working", which is how the next start knows to go on
                    return self._left(session_id)
                self._hold(session_id, hold)
                with contextlib.suppress(NotFound):
                    self._wait_for_an_answer(session_id, hold.reason)
            except NotFound:
                pass  # its project was removed meanwhile
            except Exception as exc:  # a thread that dies silently would leave it "working" forever
                if self._leaving.is_set():
                    return self._left(session_id)
                self._hold(session_id, Hold("CRASH", f"{_plain(exc)}. {AGAIN}"))
            with self._lock:
                if self._threads.get(session_id):
                    self._threads[session_id] = False
                    continue
                self._threads.pop(session_id, None)
                return

    def _others_may_start(self, session_id: str) -> None:
        session = self.store.session(session_id)
        if session["card_id"] and self.store.card(session["card_id"])["status"] == "accepted":
            self.start_ready(session["project_id"])

    def _left(self, session_id: str) -> None:
        with self._lock:
            self._threads.pop(session_id, None)

    def _wait_for_an_answer(self, session_id: str, reason: str) -> None:
        """what was said before a question, or before a stop, does not start the session again"""
        stopped = reason == "STOPPED" and self._stopped(session_id)
        if reason != "LIMIT" and not stopped and not self.store.session(session_id)["card_id"]:
            return
        with self._lock:
            messages = self.store.messages(session_id)
            held = max((m["id"] for m in messages if m["author"] == "smortboard"), default=0)
            said = any(m["kind"] == "you" and m["id"] > held for m in messages)
            self._threads[session_id] = said or bool(self._jobs.get(session_id))

    def _stopped(self, session_id: str) -> bool:
        return any(agent["stopped"] for agent in self.store.agents(session_id))

    def _place(self, session_id: str) -> "_Place":
        return _Place(self, session_id)

    def _run(self, session_id: str) -> None:
        session = self.store.session(session_id)
        room = self.room(session_id)
        room.check_leaving()
        room.forget_lost_vm()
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
            said = room.orders(take=False)
            # nothing said means a restart in the middle of it: the yes still counts
            if landing and only_go(said):
                room.orders()
                CardRun(room).land()
            else:
                self._run_card(room, session)
        elif session["card_id"] and not room.data.get("waiting") and not room.orders(take=False):
            # it was accepted, and the board went down before the container was gone
            CardRun(room).leave()
        else:
            self.store.set_session(session_id, state=talk(room))

    def _run_card(self, room: Room, session: dict[str, Any]) -> None:
        run = CardRun(room)
        self.store.set_card(session["card_id"], status="doing", reason=None)
        if session["phase"] == "checking":
            orders = room.orders()
            if only_go(orders):
                # nothing new to do, such as a retry after a refused merge
                self.store.set_card(session["card_id"], status="checking")
                self.store.set_session(session["id"], state="done")
                return
            run.change(orders)
        run.run()

    def _answered(self, room: Room, session: dict[str, Any]) -> None:
        """the user's word after a hold. it stays there for the phase to take, unless it only says
        which account to go on with"""
        reason = session["data"].get("hold")
        if not reason:
            return
        room.save(hold=None)
        if reason != "LIMIT":
            return
        orders = room.orders(take=False)
        said = " ".join(m["text"].lower() for m in orders)
        working = session["card_id"] and session["phase"] not in ("checking", "closed")
        if working and all(only_go([m]) or _names_a_choice(m["text"]) for m in orders):
            room.orders()
        if "switch" in said:
            self._switch_limited(room)
        elif "wait" in said:
            resets = room.data.get("wake_at") or 0
            if resets > time.time():
                raise Hold("LIMIT_WAIT", "waiting for the limit to reset", resets)

    def leave_account(self, lab: str, profile: str) -> None:
        """refuses when somebody would be cut off. its login is read on every call, so not in the
        middle of a turn either; everyone else gets another account with their next one"""
        rows = [
            (session, agent)
            for session in self.store.sessions()
            if not session["ended"]
            for agent in self.store.agents(session["id"])
            if (agent["lab"], agent["profile"]) == (lab, profile)
        ]
        known = profiles.list_profiles(lab=lab)
        last = not any(row["present"] for row in known if row["name"] != profile)
        names = sorted({s["name"] for s, agent in rows if last or self._busy(s["id"])})
        if names:
            why = "it is the last account of its lab" if last else "a session is working on it"
            raise Refused(f"{why}: {', '.join(names)}")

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
            asked = self.store.add_message(session_id, kind, "smortboard", hold.text, to)
            if data.get("asked") or hold.reason == "DISAGREEMENT":
                # only what comes after this is an answer to it
                self.store.set_session(session_id, data={**data, "asked_id": asked["id"]})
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
        self._timer(session_id, max(1.0, at - time.time() + 5), self._timed, session_id)

    def _timer(self, key: str, seconds: float, run: Callable[[str], None], about: str) -> None:
        timer = threading.Timer(seconds, run, args=(about,))
        timer.daemon = True
        self._cancel_timer(key)
        with self._lock:
            self._timers[key] = timer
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
        self._leaving.set()
        for session_id in list(self._timers):
            self._cancel_timer(session_id)
        if self._runner is not None:
            self._runner.stop_all()

    def join(self, timeout: float = 30.0) -> None:
        """waits until no session is at work; the tests use it"""
        end = time.monotonic() + timeout
        while (self._threads or self._opening) and time.monotonic() < end:
            time.sleep(0.01)
        if self._threads or self._opening:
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


def _names_a_choice(text: str) -> bool:
    return len(text.split()) < 4 and any(word in text.lower() for word in ("switch", "wait"))


def _plain(exc: Exception) -> str:
    if isinstance(exc, FileNotFoundError) and "sbx" in str(exc):
        return "sbx is not installed, so there are no containers. see `smortboard check`"
    if isinstance(exc, VmError):
        return f"the container did not work: {str(exc)[-300:]}"
    if isinstance(exc, BridgeRefused):
        return str(exc)[-400:]
    return f"{type(exc).__name__}: {str(exc)[-300:]}"

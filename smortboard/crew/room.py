"""one session at work: its vm, its accounts, and what happens when a turn cannot go on

a room never waits on a person. when it needs one it writes the question, saves where it is, and
returns; the next message wakes it up at the same place. that also makes a restart harmless
"""

import subprocess
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from smortboard import kit as kits
from smortboard import profiles
from smortboard.crew.turns import STOPPED, WRONG_FORM, Check, TurnFailed, TurnRunner
from smortboard.engine import credentials, git_bridge, template
from smortboard.engine.git_bridge import BridgeRefused
from smortboard.engine.kit_vm import KitVm
from smortboard.engine.vm import VmDriver, VmError, VmSpec
from smortboard.engine.workspace import BASE_REF, Workspace, WorkspaceError
from smortboard.labs import models
from smortboard.labs.base import AUTH, CRASH, LIMIT, UNREACHABLE
from smortboard.labs.registry import NAMES
from smortboard.store.api import Store

RETRY_PAUSES = (5, 30)
# a command of the kit at the start or the end of a turn
HOOK_SECONDS = 300
_STAGES = {"plan": "plan", "build": "build", "fix": "build"}
# when a lab does not say when its limit resets
UNKNOWN_RESET_SECONDS = 1800


class Hold(Exception):
    """the session cannot go on without a person (or a clock); text is the question to show"""

    def __init__(self, reason: str, text: str, wake_at: float | None = None) -> None:
        super().__init__(text)
        self.reason, self.text, self.wake_at = reason, text, wake_at


class Left(Exception):
    """the agent was sent home; whatever it was needed for starts again with those who are here"""


def clock(at: float | None) -> str:
    if not at:
        return "an unknown time"
    moment = datetime.fromtimestamp(at)
    soon = at - time.time() < 20 * 3600
    return moment.strftime("%H:%M" if soon else "%a %H:%M").lower()


class Room:
    def __init__(
        self,
        store: Store,
        driver: VmDriver,
        runner: TurnRunner,
        session_id: str,
        deliver: Callable[[str, str], credentials.Delivery] = credentials.deliver,
        sleep: Callable[[float], None] = time.sleep,
        leaving: threading.Event | None = None,
    ) -> None:
        self.leaving = leaving or threading.Event()
        self.store, self.driver, self.runner = store, driver, runner
        self.id = session_id
        self.deliver, self.sleep = deliver, sleep
        self._data_lock = threading.Lock()
        self._vm_lock = threading.Lock()
        self._space: Workspace | None = None
        self._kit: KitVm | None = None

    # ---- state

    @property
    def session(self) -> dict[str, Any]:
        return self.store.session(self.id)

    @property
    def project(self) -> dict[str, Any]:
        return self.store.project(self.session["project_id"])

    @property
    def data(self) -> dict[str, Any]:
        return self.session["data"]

    def save(self, **values: Any) -> None:
        with self._data_lock:
            self.store.set_session(self.id, data={**self.data, **values})

    def agents(self) -> list[dict[str, Any]]:
        return self.store.agents(self.id)

    def note(self, text: str, **data: Any) -> None:
        self.store.add_message(self.id, "sys", "smortboard", text, data=data)

    def say(self, agent: dict[str, Any], kind: str, text: str, target="everyone", **data) -> None:
        self.store.add_message(self.id, kind, agent["name"], text, target, data)

    def orders(self, take: bool = True) -> list[dict[str, Any]]:
        """what the user said since the room last listened"""
        heard = self.data.get("heard", 0)
        found = [m for m in self.store.messages(self.id, heard) if m["kind"] == "you"]
        if found and take:
            self.save(heard=found[-1]["id"])
        return found

    # ---- the vm

    def space(self) -> Workspace:
        """the workspace, with its vm made on first use or again after it was removed"""
        with self._vm_lock:
            if self._space is None:
                self._space = self._open_vm()
            return self._space

    def forget_space(self) -> None:
        """the next turn opens the container again, with the base the project has by then"""
        with self._vm_lock:
            self._space = None

    def forget_lost_vm(self) -> None:
        """somebody may have removed the vm; the next turn then makes a new one"""
        with self._vm_lock:
            if self._space and self._space.vm not in {vm.name for vm in self.driver.list()}:
                self._space = None

    def check_leaving(self) -> None:
        # the program goes down: whoever starts now would work where nobody listens
        if self.leaving.is_set():
            raise Hold("CLOSING", "")

    def close(self) -> None:
        """the container goes, the transcript stays; the next message would make a new one"""
        with self._vm_lock:
            session, project = self.session, self.project
            # no workdir means it never had a container, so sbx is not even needed
            if session["workdir"] and session["vm"] in {vm.name for vm in self.driver.list()}:
                # exec starts a stopped vm; its git cannot be read while it is down
                self.driver.exec(session["vm"], ["true"])
                base = git_bridge.local_base(project["path"], project["base"])
                kept = git_bridge.keep_branch(
                    project["path"], session["vm"], session["branch"], base
                )
                if kept and kept != session["branch"]:
                    self.note(f"the branch was rewritten, its last state is on {kept}")
                self.driver.remove(session["vm"])
            base = git_bridge.local_base(project["path"], project["base"])
            put = git_bridge.settle_saved(project["path"], session["branch"], base)
            if put:
                self.note(f"its last commits are on branch {put}")
            self._space = self._kit = None
            self.store.set_session(self.id, ended=1, state="done", workdir=None)

    def get_ready(self) -> bool:
        """the container ahead of the first message. the branch waits for that message, so that it
        starts from what the base is by then"""
        with self._vm_lock:
            if self._space or self.session["ended"]:
                return False
            self._enter_vm().fetch_base()
            return True

    def _open_vm(self) -> Workspace:
        space = self._enter_vm()
        space.prepare(*git_bridge.identity(self.project["path"]))
        return space

    def _enter_vm(self) -> Workspace:
        session, project = self.session, self.project
        base = git_bridge.base_ref(project["path"], project["base"])
        vm = session["vm"]
        known = {info.name for info in self.driver.list()}
        if vm not in known:
            self._check_folder(project["path"])
            self.note("starting the container")
            found = self._deliveries()
            image = template.TEMPLATE
            spec = VmSpec(name=vm, workspace=Path(project["path"]), template=image)
            self.driver.create(spec, [delivery.secret for delivery in found])
            for delivery in found:
                self._set_up(delivery)
            self.save(accounts=[self._account(delivery) for delivery in found])
            for agent in self.store.agents(self.id):
                # the threads lived in the old vm
                self.store.set_agent(agent["id"], thread=None, totals={})
            self.save(kit={})
            self._kit = None
        where = self.driver.exec(vm, ["sh", "-c", 'echo "$WORKSPACE_DIR"'], check=True)
        workdir = where.stdout.strip() or str(Path(project["path"]).resolve())
        self.store.set_session(self.id, workdir=workdir)
        accounts = self.data.get("accounts", [])
        models.refresh_soon(self.driver, vm, accounts, lambda: self.store.on_change(None))
        return Workspace(self.driver, vm, workdir, session["branch"], base)

    @staticmethod
    def _check_folder(path: str) -> None:
        try:
            git_bridge.check_folder(path)
        except git_bridge.NotUsable as exc:
            if exc.repair:
                raise Hold("REPAIR", f"{exc} /repair turns it off and goes on.") from exc
            raise Hold("REPO", str(exc)) from exc

    def _deliveries(self) -> list[credentials.Delivery]:
        """every account goes in, as placeholders, so a hire or a switch needs no new vm"""
        found = []
        for row in profiles.list_all_profiles():
            try:
                found.append(self.deliver(row["lab"], row["name"]))
            except (credentials.CredentialUnsupported, profiles.ProfileError, OSError, ValueError):
                lab = NAMES.get(row["lab"], row["lab"])
                self.note(f"the {lab} account {row['name']} cannot be used in a container")
        if not found:
            raise Hold(
                "NO_ACCOUNT", "there is no lab account yet. add one in the settings, then say go."
            )
        return found

    def _set_up(self, delivery: credentials.Delivery) -> None:
        if delivery.setup:
            argv = list(delivery.setup)
            self.driver.exec(self.session["vm"], argv, input=delivery.setup_input, check=True)

    @staticmethod
    def _account(delivery: credentials.Delivery) -> dict[str, Any]:
        # placeholders only, never a credential
        return {"lab": delivery.lab, "profile": delivery.profile, "env": delivery.env}

    def _env(self, lab: str, profile: str) -> dict[str, str]:
        with self._vm_lock:
            for row in self.data.get("accounts", []):
                if (row["lab"], row["profile"]) == (lab, profile):
                    return row["env"]
            # an account added after this vm was made
            delivery = self.deliver(lab, profile)
            self.driver.set_secret(self.session["vm"], delivery.secret)
            self._set_up(delivery)
            self.save(accounts=[*self.data.get("accounts", []), self._account(delivery)])
            return delivery.env

    # ---- turns

    def turn(
        self,
        agent: dict[str, Any],
        task: str,
        schema: dict[str, Any],
        check: Check | None = None,
        on_step: Callable[[int], None] = lambda number: None,
        blind: bool = False,
    ) -> dict[str, Any]:
        """one turn, retried where a retry can help; otherwise a Hold that says what is needed"""
        space = self.space()
        pauses = list(RETRY_PAUSES)
        while True:
            agent = self._with_account(self._still_here(agent))
            env = self._env(agent["lab"], agent["profile"])
            # only the builder gets the main copy, and not even it when it reviews its own work
            # and in plan mode nobody does, so nothing can get built there
            planning = self.session["mode"] == "plan"
            main = agent["builds"] and not blind and not planning
            ref = BASE_REF if planning else None
            workdir = space.workdir if main else space.copy(agent["id"], ref)
            stage = "review" if blind else _STAGES.get(self.session["phase"], "")
            stage = "plan" if planning else stage
            extras = self._extras(agent, stage, workdir, env)
            # that can take minutes, and a stop finds no turn to end meanwhile
            agent = self._still_here(agent)
            try:
                try:
                    return self.runner.run(
                        self.session, agent, task, schema, workdir, env, check, on_step, blind,
                        **extras,
                    )  # fmt: skip
                finally:
                    if main:
                        self._save_work(space)
            except TurnFailed as failed:
                if self.store.agent(agent["id"])["gone"]:
                    raise Left(agent["name"]) from failed
                if failed.reason == UNREACHABLE and pauses:
                    self.sleep(pauses.pop(0))
                elif failed.reason == LIMIT:
                    self._at_limit(agent, failed)
                else:
                    raise self._explain(agent, failed) from failed

    def _with_account(self, agent: dict[str, Any]) -> dict[str, Any]:
        """an account can be removed while a session rests or has ended; another one takes over"""
        lab, name = agent["lab"], agent["profile"]
        other = profiles.pick_available(lab)
        if other in (None, name) or name in {
            row["name"] for row in profiles.list_profiles(lab=lab)
        }:
            return agent
        self.switch(agent, other)
        return self.store.agent(agent["id"])

    def _still_here(self, agent: dict[str, Any]) -> dict[str, Any]:
        self.check_leaving()
        agent = self.store.agent(agent["id"])
        if agent["gone"]:
            raise Left(agent["name"])
        if agent["stopped"]:
            # stopped while no turn of it ran: during a test, a queue, another agent's turn
            raise self._explain(agent, TurnFailed(agent, STOPPED, ""))
        return agent

    def _extras(
        self, agent: dict[str, Any], stage: str, workdir: str, env: dict[str, str]
    ) -> dict[str, Any]:
        """the kit for this turn, read again each time, so a change needs no new session"""
        path, vm = self.project["path"], self.session["vm"]
        kit = kits.load(path, self.store).on()
        with self._vm_lock:
            if self._kit is None:
                state, save = self.data.get("kit", {}), lambda values: self.save(kit=values)
                self._kit = KitVm(self.driver, vm, self.session["workdir"], state, save, self.note)
        ready = self._kit.ready(kit, path, agent["id"], stage, workdir, env.get("CODEX_HOME", ""))

        have = {server["name"] for server in ready.servers}

        def run(command: str) -> str | None:
            # the line break ends a comment at the end of the command
            argv = ["sh", "-c", f"({command}\n) 2>&1"]
            try:
                done = self.driver.exec(vm, argv, workdir=workdir, timeout=HOOK_SECONDS)
            except subprocess.TimeoutExpired:
                return f"`{command}` took longer than {HOOK_SECONDS} seconds"
            return f"`{command}` failed:\n{done.stdout[-3000:]}" if done.returncode else None

        def check_end(tools: set[str]) -> list[str]:
            lines = []
            for hook in kit.hooks_at("turn end", stage):
                if hook.action == "run":
                    lines.append(run(hook.text))
                elif kits.can_use(hook.text, have) and not kits.used(hook.text, tools):
                    lines.append(f"use the tool {hook.text}, which this project asks for")
            return [line for line in lines if line]

        first = [
            run(hook.text) if hook.action == "run" else hook.text
            for hook in kit.hooks_at("turn start", stage)
        ]
        return {"kit": ready, "start": "\n".join(filter(None, first)), "check_end": check_end}

    def _save_work(self, space: Workspace) -> None:
        """what the builder committed, copied into the user's repo. trouble here never stops a turn"""
        try:
            sha = space.head()
            if sha != self.data.get("saved") and space.commits():
                session = self.session
                git_bridge.save_work(self.project["path"], session["vm"], session["branch"])
                self.save(saved=sha)
        except (BridgeRefused, WorkspaceError, VmError, OSError) as exc:
            self.note(f"the last commits are only in the container for now: {exc}")

    def together(
        self, agents: list[dict[str, Any]], work: Callable[[dict[str, Any]], Any]
    ) -> list[Any]:
        """the same step for several agents at once. all finish before a failure is raised, so
        what one of them did is never thrown away"""
        if len(agents) < 2:
            return [work(agent) for agent in agents]
        with ThreadPoolExecutor(len(agents)) as pool:
            waiting = [pool.submit(work, agent) for agent in agents]
        return [done.result() for done in waiting]

    def _at_limit(self, agent: dict[str, Any], failed: TurnFailed) -> None:
        """switches the account and returns, or raises the hold the setting asks for"""
        lab, used = agent["lab"], agent["profile"]
        resets = failed.resets_at or time.time() + UNKNOWN_RESET_SECONDS
        profiles.mark_limited(used, resets, lab)
        name = NAMES[lab]
        policy = self.store.settings()["limit"]
        other = profiles.next_available(lab=lab)
        if policy == "switch" and other and other != used:
            self.switch(agent, other)
            return
        when = clock(failed.resets_at)
        if policy == "wait" or (policy == "switch" and not other):
            raise Hold("LIMIT_WAIT", f"{name} account {used} is at its limit until {when}", resets)
        choice = f" say `switch` to go on with {other}, or" if other and other != used else " say"
        text = f"{name} account {used} is at its limit until {when}.{choice} `wait` for the reset."
        raise Hold("LIMIT", text, resets)

    def switch(self, agent: dict[str, Any], profile: str) -> None:
        for other in self.agents():
            if (other["lab"], other["profile"]) == (agent["lab"], agent["profile"]):
                self.store.set_agent(other["id"], profile=profile)
        self.note(f"{NAMES[agent['lab']]} goes on with the account {profile}")

    def _explain(self, agent: dict[str, Any], failed: TurnFailed) -> Hold:
        name, lab = agent["name"], NAMES[agent["lab"]]
        tail = " ".join(failed.text.split())[-300:]
        texts = {
            STOPPED: f"{name} stopped. say something and it carries on.",
            AUTH: f"the login of the {lab} account {agent['profile']} was refused. renew it in the "
            "settings, then say go.",
            WRONG_FORM: f"{name} did not answer in the form it was given ({tail}). say go to try again.",
            UNREACHABLE: f"{lab} cannot be reached right now. say go to try again.",
            CRASH: f"{name} broke off: {tail or 'no output'}. say go to try again.",
        }
        return Hold(failed.reason, texts[failed.reason])

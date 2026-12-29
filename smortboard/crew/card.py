"""a card from its first message to its pull request

one agent builds. the others plan with it, review it, or both; two dials say how thoroughly. each
phase does its part and names the next one, or raises a Hold. a phase may run again from its start
after a hold, so everything it must not repeat is saved the moment it is done.

  plan -> build -> verify -> ship -> checking -> (land) -> closed
             fix <---'
"""

from typing import Any

from smortboard.crew import briefs, forms
from smortboard.crew.room import Hold, Left, Room
from smortboard.engine import git_bridge
from smortboard.engine.git_bridge import OFF_LIMITS, BridgeRefused, Rewritten
from smortboard.engine.vm import VmError
from smortboard.engine.workspace import WorkspaceError

# how often the others may object to a plan, and the work go back to the builder, before you are asked
PLAN_ROUNDS = 2
FIXES = 5
BREAKING_TESTS = 3
OPEN, BUSY, DONE = 0, 1, 2
# the steps around the ones the team plans itself
AGREE, TEST, CHECK, PULL = "agree on the plan", "run the tests", "review", "pull request"
# these only say "go on"; anything else is a decision or a change
_GO = ("go", "say go", "go on", "yes", "ok", "retry", "try again", "continue", "carry on")

Agent = dict[str, Any]


def only_go(orders: list[dict[str, Any]]) -> bool:
    return all(m["text"].lower().strip(" .!") in _GO for m in orders)


def words_of(orders: list[dict[str, Any]]) -> list[str]:
    return [m["text"] for m in orders if not only_go([m])]


def full_text(orders: list[dict[str, Any]]) -> str:
    """with the whole text of a skill where one was asked for"""
    return "\n".join(m["data"].get("prompt") or m["text"] for m in orders)


class CardRun:
    def __init__(self, room: Room) -> None:
        self.room, self.store = room, room.store

    @property
    def card(self) -> dict[str, Any]:
        return self.store.card(self.room.session["card_id"])

    def text(self) -> str:
        """the card, and what the user said about it since"""
        return briefs.card_text(
            self.card, self.room.data.get("words"), self.room.project["test_command"]
        )

    def builder(self) -> Agent:
        found = next((a for a in self.room.agents() if a["builds"]), None)
        if found is None:
            raise Hold("NO_BUILDER", "nobody here builds. give someone the job, then say go.")
        return found

    def beside(self, tick: str) -> list[Agent]:
        return [a for a in self.room.agents() if a[tick] and not a["builds"]]

    def run(self) -> None:
        phases = {
            "new": self.begin, "plan": self.plan, "build": self.build, "fix": self.fix,
            "verify": self.verify, "ship": self.ship,
        }  # fmt: skip
        while (phase := self.room.session["phase"]) in phases:
            self._stop_here()
            try:
                following = phases[phase]()
            except Left:
                continue
            self.store.set_session(self.room.id, phase=following)

    def _stop_here(self) -> None:
        """a stop also counts while no agent has a turn, such as during the tests"""
        self.room.check_leaving()
        if all(agent["stopped"] for agent in self.room.agents()):
            raise Hold("STOPPED", "stopped. say something and it carries on.")

    # ---- what the user says

    def _add_words(self, orders: list[dict[str, Any]]) -> None:
        """the user's words stand beside the card from now on, so everybody gets to read them"""
        if words := words_of(orders):
            self.room.save(words=[*self.room.data.get("words", []), *words])

    def _answers(self) -> list[dict[str, Any]]:
        """what the user said since the question; what came before it is no answer to it"""
        orders, asked = self.room.orders(), self.room.data.get("asked_id") or 0
        self._add_words(orders)
        return [m for m in orders if m["id"] > asked]

    def _wants_change(self) -> bool:
        """said while the work was tested or reviewed, so it is not in there yet"""
        orders = self.room.orders()
        if only_go(orders):
            return False
        self.change(orders)
        return True

    # ---- steps, for the percent in the title

    def steps(self, planned: list[str], agree: bool = True) -> None:
        def row(text: str, own: bool = False) -> dict[str, Any]:
            return {"text": text, "state": OPEN, "planned": own}

        before = [row(AGREE)] if agree else []
        rows = [*before, *(row(t, True) for t in planned), row(TEST), row(CHECK), row(PULL)]
        self.store.set_session(self.room.id, steps=rows)

    def mark(self, state: int, *names: str, number: int | None = None) -> None:
        steps = self.room.session["steps"]
        for step in steps:
            if step["text"] in names and not step["planned"]:
                step["state"] = state
        if number is not None:
            for step in [s for s in steps if s["planned"]][number - 1 : number]:
                step["state"] = state
        self.store.set_session(self.room.id, steps=steps)

    def mark_planned(self, state: int) -> None:
        steps = self.room.session["steps"]
        rows = [{**s, "state": state} if s["planned"] else s for s in steps]
        self.store.set_session(self.room.id, steps=rows)

    # ---- objections, in the plan and in the review

    def _each(self, key: str, agents: list[Agent], work) -> dict[str, Any]:
        """one stage for several agents at once; who already did it is not asked again"""
        done = dict(self.room.data[key]["done"])
        missing = [a for a in agents if a["name"] not in done]

        def one(agent: Agent) -> None:
            done[agent["name"]] = work(agent)

        try:
            self.room.together(missing, one)
        finally:
            self.room.save(**{key: {**self.room.data[key], "done": done}})
        return done

    def open_objections(self, author: str | None = None) -> list[dict[str, Any]]:
        rows = [o for o in self.store.objections(self.room.id) if not o["closed_by"]]
        return [o for o in rows if author in (None, o["author"])]

    def _listed(self, rows: list[dict[str, Any]], answers: bool = False) -> str:
        given = self.room.data.get("answers", {}) if answers else {}
        lines = []
        for row in rows:
            lines.append(f"{row['number']}. {row['claim']} ({row['evidence']})")
            if answers:
                said = given.get(str(row["number"]), "nothing")
                lines.append(f"   the builder answered: {said}")
        return "\n".join(lines)

    def _object(self, agent: Agent, claim: str, evidence: str, round_: int, test=None) -> None:
        for row in self.store.objections(self.room.id):
            same = row["test"] == test if test else row["evidence"] == evidence
            if same and (row["claim"], row["round"]) == (claim, round_):
                # the stage broke off after this was written down, and runs again
                return
        made = self.store.add_objection(self.room.id, agent["name"], claim, evidence, round_, test)
        self.room.say(agent, "objection", f"{claim}\n{evidence}", objection=made["number"])

    def _adopt(self, key: str, crew: list[Agent], numbers: list[int] | None = None) -> None:
        """objections whose author left or changed jobs go to somebody who is here. who already
        gave its verdicts in this stage gives them again, with these among them"""
        here = {a["name"] for a in crew}
        for row in self.open_objections():
            if row["author"] in here:
                continue
            if not crew:
                self.store.close_objection(row["id"], "smortboard", "dropped", "its author left")
                continue
            self.store.hand_objection(row["id"], crew[0]["name"])
            state = self.room.data[key]
            if numbers is None or row["number"] in numbers:
                done = {k: v for k, v in state["done"].items() if k != crew[0]["name"]}
                self.room.save(**{key: {**state, "done": done}})

    def _keep_answers(self, builder: Agent, rows: list[dict[str, Any]], given: list) -> None:
        numbers = {o["number"]: o["author"] for o in rows}
        answers = dict(self.room.data.get("answers", {}))
        for row in given:
            if row["objection"] in numbers:
                said = f"{row['answer']}: {row['text']}"
                answers[str(row["objection"])] = said
                to = numbers[row["objection"]]
                self.room.say(builder, "answer", said, to, objection=row["objection"])
        self.room.save(answers=answers)

    def _close_by_verdict(self, agent: Agent, rows: list, verdicts: list) -> int:
        """an agent closes only what it raised itself"""
        own, closed = {o["number"]: o for o in rows}, 0
        for row in verdicts:
            objection = own.get(row["objection"])
            if objection is None:
                continue
            if row["closed"]:
                closed += 1
                self.store.close_objection(objection["id"], agent["name"], "settled", row["reason"])
            word = "closed" if row["closed"] else "still open"
            number = objection["number"]
            self.room.say(agent, "verdict", f"{word}: {row['reason']}", objection=number)
        return closed

    def _decided(self, orders: list[dict[str, Any]]) -> None:
        """the user's word closes what is open for good"""
        for row in self.open_objections():
            self.store.close_objection(row["id"], "you", "decided", words_of(orders)[-1])

    # ---- the plan

    def begin(self) -> str:
        self.builder()
        # what comes with the start says what to watch out for, and counts to the end
        orders = self.room.orders()
        level = self.room.session["planning"]
        self.steps(["build it"], agree=level != "low")
        self.store.clear_objections(self.room.id)
        stage = "propose" if level == "high" and self.beside("plans") else "write"
        self.room.save(
            talk={"stage": stage, "round": 1, "done": {}},
            plan=None,
            words=words_of(orders),
            fixes=0,
            answers={},
        )
        return "build" if level == "low" else "plan"

    def plan(self) -> str:
        self.mark(BUSY, AGREE)
        stages = {
            "propose": self._propose, "write": self._write, "object": self._objections,
            "revise": self._revise, "judge": self._judge, "ask": self._ask, "final": self._write,
        }  # fmt: skip
        while True:
            stage = self.room.data["talk"]["stage"]
            if self._user_decided(stage):
                stage = self._go_to("final")
            if stage in ("revise", "judge"):
                self._adopt("talk", self.beside("plans"))
            following = stages[stage](self.builder(), self.beside("plans"))
            if following == "agreed":
                break
            self._go_to(following)
        plan = self.room.data["plan"]
        self.steps(plan["steps"])
        self.mark(DONE, AGREE)
        return "build"

    def _go_to(self, stage: str, **values: Any) -> str:
        self.room.save(talk={**self.room.data["talk"], **values, "stage": stage, "done": {}})
        return stage

    def _user_decided(self, stage: str) -> bool:
        """a word from the user to everyone ends the argument. once they were asked, a word to one
        agent is an answer too"""
        asked = stage == "ask" and self.room.data["talk"].get("asked")
        orders = [m for m in self._answers() if asked or m["target"] == "everyone"]
        if not orders:
            return False
        if only_go(orders):
            for row in self.open_objections() if asked else []:
                self.store.close_objection(row["id"], "you", "decided", "the builder's plan")
            return False
        self._decided(orders)
        self.room.note("you decided. the plan follows your word.")
        return True

    def _propose(self, builder: Agent, others: list[Agent]) -> str:
        task, everyone = f"{self.text()}\n\n{briefs.APPROACH}", [builder, *others]
        found = self._each(
            "talk",
            everyone,
            lambda a: self.room.turn(a, task, forms.APPROACH, forms.check_approach),
        )
        # only now does any of them get to see the others'
        for agent in everyone:
            self.room.say(agent, "approach", forms.approach_text(found[agent["name"]]))
        return "write"

    def _write(self, builder: Agent, others: list[Agent]) -> str:
        final = self.room.data["talk"]["stage"] == "final"
        level = self.room.session["planning"]
        more = (
            briefs.USER_DECIDED if final else briefs.FROM_ALL if level == "high" and others else ""
        )
        task = f"{self.text()}\n\n{briefs.PLAN.format(more=more)}"
        self._keep_plan(builder, self.room.turn(builder, task, forms.PLAN, forms.check_plan))
        return "agreed" if final or not others else "object"

    def _keep_plan(self, builder: Agent, plan: dict[str, Any]) -> None:
        self.room.save(plan=plan)
        self.room.say(builder, "design", forms.plan_text(plan))

    def _raise(self, agent: Agent, rows: list[dict[str, Any]], round_: int) -> None:
        space = self.room.space()
        for row in rows:
            evidence, text = row["evidence"], forms.evidence_text(row["evidence"])
            proven = evidence["kind"] != "none" and bool(text)
            if evidence["kind"] == "file":
                proven = space.exists(evidence["where"].rsplit(":", 1)[0])
            if proven:
                self._object(agent, row["claim"], text, round_)
            else:
                self.room.say(agent, "note", row["claim"])

    def _objections(self, builder: Agent, others: list[Agent]) -> str:
        task = f"{self.text()}\n\n" + briefs.OBJECT.format(
            plan=forms.plan_text(self.room.data["plan"]),
            questions=briefs.QUESTIONS,
            objecting=briefs.OBJECTING,
        )
        found = self._each(
            "talk",
            others,
            lambda a: self.room.turn(a, task, forms.OBJECT, forms.check_objections),
        )
        for agent in others:
            reply = found[agent["name"]]
            if not reply["objections"]:
                self.room.say(agent, "say", f"no objections. checked: {reply['checked']}")
            self._raise(agent, reply["objections"], 1)
        return "revise" if self.open_objections() else "agreed"

    def _revise(self, builder: Agent, others: list[Agent]) -> str:
        rows = self.open_objections()
        if not rows:
            return "agreed"
        task = briefs.REVISE.format(listed=self._listed(rows))
        check = forms.check_revised([o["number"] for o in rows])
        reply = self.room.turn(builder, task, forms.REVISE, check)
        self._keep_answers(builder, rows, reply["answers"])
        self._keep_plan(builder, reply["plan"])
        return "judge"

    def _judge(self, builder: Agent, others: list[Agent]) -> str:
        round_ = self.room.data["talk"]["round"]
        last = round_ >= PLAN_ROUNDS
        mine = {a["name"]: rows for a in others if (rows := self.open_objections(a["name"]))}
        more = (
            "raise nothing new, the objections list stays empty."
            if last
            else "if an answer opened a new problem, you may raise it.\n" + briefs.OBJECTING
        )

        def judge(agent: Agent) -> dict[str, Any]:
            rows = mine[agent["name"]]
            task = f"{self.text()}\n\n" + briefs.JUDGE.format(
                plan=forms.plan_text(self.room.data["plan"]),
                listed=self._listed(rows, answers=True),
                more=more,
            )
            check = forms.check_verdicts([o["number"] for o in rows], not last)
            return self.room.turn(agent, task, forms.JUDGE, check)

        asked = [a for a in others if a["name"] in mine]
        given = self._each("talk", asked, judge)
        for agent in [a for a in others if a["name"] in given]:
            reply = given[agent["name"]]
            self._close_by_verdict(agent, mine.get(agent["name"], []), reply["verdicts"])
            self._raise(agent, reply["objections"], round_ + 1)
        if not self.open_objections():
            return "agreed"
        if not last:
            return self._go_to("revise", round=round_ + 1)
        return self._deadlock()

    def _deadlock(self) -> str:
        """nobody gives in: go on if it is easy to undo and say so, else ask"""
        left, touched = self.open_objections(), self.room.data["plan"]["touches"]
        if touched:
            return "ask"
        for row in left:
            self.store.close_objection(row["id"], "smortboard", "overruled", "easy to undo")
        self.room.save(overruled=self._listed(left))
        self.room.note(
            "they do not agree. it is easy to undo, so the builder's plan wins. "
            "the pull request will say so."
        )
        return "agreed"

    def _ask(self, *_: Any) -> str:
        if not self.open_objections():
            return "agreed"
        risks = ", ".join(sorted(set(self.room.data["plan"]["touches"])))
        points = self._listed(self.open_objections())
        text = f"they do not agree, and this touches {risks}. what should win?\n{points}"
        self.room.save(talk={**self.room.data["talk"], "asked": True})
        raise Hold("DISAGREEMENT", text)

    # ---- the work

    def build(self) -> str:
        plan = self.room.data.get("plan")
        task = briefs.BUILD.format(plan=forms.plan_text(plan)) if plan else briefs.STRAIGHT
        self._work(f"{self.text()}\n\n{task}")
        self.mark_planned(DONE)
        return "verify"

    def _work(self, task: str, form=forms.BUILT, check=None) -> dict[str, Any]:
        """a building turn that has to end in a new commit"""
        # said while they worked: the reviewers have to know it too
        self._add_words(self.room.orders())
        builder, space = self.builder(), self.room.space()
        # kept until the work is done: a turn that broke off after its commit has still built
        before = self.room.data.get("work_from") or space.head()
        self.room.save(work_from=before)

        def step(number: int) -> None:
            self.mark(DONE, number=number)

        for text in (task, briefs.UNCOMMITTED):
            reply = self.room.turn(builder, text, form, check, on_step=step)
            self.room.say(builder, "say", reply["summary"])
            if reply["left_the_plan"]:
                left = [*self.room.data.get("left_the_plan", []), reply["left_the_plan"]]
                self.room.save(left_the_plan=left)
                self.room.say(builder, "note", "left the plan: " + reply["left_the_plan"])
            argued = self.room.session["phase"] == "fix" and not space.dirty()
            # when it argued instead of changing code, the checks after this decide who is right
            if space.head() != before or argued:
                self.room.save(work_from=None)
                return reply
        raise Hold("NOTHING_BUILT", f"{builder['name']} committed nothing. tell it how to go on.")

    def _send_back(self, reason: str, problem: str, question: str) -> str:
        """another round for the builder, or a question: after FIXES rounds, or when the same thing
        is wrong with the same commit, because then the last round changed nothing"""
        fixes, at = self.room.data.get("fixes", 0), [reason, self.room.space().head()]
        stuck = self.room.data.get("sent_back_at") == at
        self.room.save(problem=problem, problem_is=reason, sent_back_at=at)
        self.store.set_session(self.room.id, phase="fix")
        if fixes >= FIXES or stuck:
            tries = "the last round changed nothing" if stuck else f"{FIXES} rounds did not help"
            self.room.save(asked=f"{question}\n{tries}. how to go on?")
            raise Hold(reason, self.room.data["asked"])
        self.room.save(fixes=fixes + 1)
        return "fix"

    def fix(self) -> str:
        if self.room.data.get("asked"):
            self._answer_to_the_question()
        rows = self.open_objections()
        head, other = self.text(), self.room.data.get("problem_is") != "REVIEW_REJECTED"
        if other or not rows:
            # red tests or a conflict come first, but do not make the open objections go away
            head += "\n\n" + briefs.FIX.format(problem=self.room.data["problem"])
        if not rows:
            self._work(head)
            return "verify"
        listed = self._listed(rows)
        for row in rows:
            if row["test"]:
                test = row["test"]
                listed += f"\n\nthe test for {row['number']}, {test['path']}, run with "
                listed += f"`{test['command']}`:\n{test['content']}"
        task = f"{head}\n\n{briefs.FIX_OBJECTIONS.format(listed=listed)}"
        check = forms.check_answers([o["number"] for o in rows])
        reply = self._work(task, forms.FIXED, check)
        self._keep_answers(self.builder(), rows, reply["answers"])
        return "verify"

    def _answer_to_the_question(self) -> None:
        """the user's answer buys new rounds; more than a plain go also settles what was open"""
        orders = self._answers()
        if not orders:
            raise Hold(self.room.data["problem_is"], self.room.data["asked"])
        if not only_go(orders):
            if self.room.data["problem_is"] == "REVIEW_REJECTED":
                self._decided(orders)
            problem = f"{self.room.data['problem']}\n\nthe user decided:\n{full_text(orders)}"
            self.room.save(problem=problem)
        self.room.save(asked=None, fixes=0, sent_back_at=None)

    # ---- tests and review

    def verify(self) -> str:
        space = self.room.space()
        if not space.commits():
            return "build"
        if self._wants_change():
            return "fix"
        conflicts = space.sync()
        if conflicts:
            files = "\n".join(conflicts)
            self.room.note("the base branch moved and conflicts with this work")
            problem = briefs.CONFLICT.format(files=files)
            return self._send_back(
                "MERGE_CONFLICT", problem, f"the base branch conflicts in {', '.join(conflicts)}"
            )
        return self._check_head() or "ship"

    def _check_head(self) -> str | None:
        """tests and review of one commit; None when it passed both and is still the newest"""
        while True:
            try:
                return self._check_once()
            except Left:
                continue

    def _check_once(self) -> str | None:
        space = self.room.space()
        sha = space.head()
        sent = self._test(sha) or self._review(sha)
        if sent:
            return sent
        if space.head() != sha:
            self.room.note("the branch changed during the checks, so they start over")
            return "verify"
        self.room.save(passed_sha=sha)
        return None

    def _test(self, sha: str) -> str | None:
        command = self.room.project["test_command"]
        tested = self.room.data.get("tested") or {}
        if (
            command
            and tested.get("passed")
            and (tested["sha"], tested["command"]) == (sha, command)
        ):
            # the builder argued instead of changing anything
            return None
        self.mark(BUSY, TEST)
        if not command:
            self.room.save(tested=None)
            self.room.note("this project has no test command, so nothing was run")
            self.mark(DONE, TEST)
            return None
        self.room.note(f"running `{command}` on a fresh checkout")
        run = self.room.space().test(command, sha)
        self.room.save(tested={"command": command, "passed": run.passed, "sha": sha})
        if run.passed:
            self.room.note("the tests passed")
            self.mark(DONE, TEST)
            return None
        self.room.note(f"the tests failed: {run.output.strip()[-300:]}")
        self.mark(OPEN, TEST)
        problem = f"`{command}` fails on a fresh checkout of the branch:\n{run.output}"
        return self._send_back("TESTS_FAILED", problem, "the tests fail")

    def _reviewers(self) -> list[Agent]:
        """with nobody else to do it the builder reviews its own work, without its memory of it"""
        found = self.beside("reviews") or [self.builder()]
        return found[:1] if self.room.session["reviewing"] == "low" else found

    def _review(self, sha: str) -> str | None:
        """each reviewer gets the card, the plan and the diff, never the conversation"""
        self.mark(BUSY, CHECK)
        state = self.room.data.get("review") or {}
        if state.get("sha") != sha or state.get("over"):
            round_ = state.get("round", 0) + 1
            self._run_open_tests(sha)
            before = state.get("sha")
            state = {"sha": sha, "round": round_, "done": {}, "over": False, "before": before}
            state["mine"] = [o["number"] for o in self.open_objections()]
            self.room.save(review=state)
        # each round of new tests finds a stranger case than the last, so only the first one has them
        again = state["before"]
        crew, hard = self._reviewers(), self.room.session["reviewing"] == "high" and not again
        self._adopt("review", crew, state["mine"])
        mine = {
            a["name"]: [o for o in self.open_objections(a["name"]) if o["number"] in state["mine"]]
            for a in crew
        }
        diff, form = self.room.space().diff(), forms.REVIEW_HARD if hard else forms.REVIEW

        def review(agent: Agent) -> dict[str, Any]:
            rows = mine[agent["name"]]
            check = forms.check_verdicts([o["number"] for o in rows])
            return self.room.turn(
                agent, self._review_task(rows, diff, again), form, check, blind=True
            )

        found = self._each("review", crew, review)
        for agent in crew:
            reply = found[agent["name"]]
            self._close_by_verdict(agent, mine[agent["name"]], reply["verdicts"])
            self._take_findings(agent, reply, state["round"])
            for test in reply.get("tests", [])[:BREAKING_TESTS]:
                self._break(agent, test, sha, state["round"])
        self.room.save(review={**self.room.data["review"], "over": True})
        left = self.open_objections()
        if not left:
            self.mark(DONE, CHECK)
            return None
        self.mark(OPEN, CHECK)
        listed = self._listed(left)
        # new objections to the same commit are new work, so only the old ones can be stuck
        fresh = {o["number"] for o in left} - set(state["mine"])
        closed = set(state["mine"]) - {o["number"] for o in left}
        if fresh or closed:
            self.room.save(sent_back_at=None)
        return self._send_back("REVIEW_REJECTED", listed, f"the review objects:\n{listed}")

    def _review_task(self, rows: list[dict[str, Any]], diff: str, again: str | None) -> str:
        level, plan = self.room.session["reviewing"], self.room.data.get("plan")
        look = briefs.LOOK_LOW if level == "low" else briefs.LOOK
        if again:
            look = briefs.LOOK_AGAIN.format(sha=again)
        elif level == "high":
            look += briefs.LOOK_HARD
        listed = self._listed(rows, answers=True)
        # the plan's talk stays out: why it was chosen would only make the reviewer nod along
        done = f"done when:\n{forms.bullets(plan['done_when'])}" if plan else "nobody planned it."
        return briefs.REVIEW.format(
            card=self.text(),
            plan=done,
            look=look,
            mine=briefs.MINE.format(listed=listed) if rows else briefs.NOT_MINE,
            diff=diff,
        )

    def _take_findings(self, agent: Agent, reply: dict[str, Any], round_: int) -> None:
        space, notes = self.room.space(), []
        for row in reply["findings"]:
            where = f"{row['file']}:{row['line']}" if row["line"] > 0 else row["file"]
            if row["blocking"] and space.exists(row["file"]):
                self._object(agent, row["problem"], where, round_)
            else:
                notes.append(forms.finding_text(row))
        self.room.say(agent, "review", "\n".join([reply["summary"], *notes]))
        kept = {**self.room.data.get("reviews", {})}
        kept[agent["name"]] = {"summary": reply["summary"], "notes": notes}
        self.room.save(reviews=kept)

    def _break(self, agent: Agent, test: dict[str, Any], sha: str, round_: int) -> None:
        """a test counts when it runs and fails. what stands then is a fact, not an opinion"""
        run = self._run_test(test, sha)
        if run is None or run.passed:
            word = "could not run" if run is None else "passed, so it holds up"
            self.room.note(f"{agent['name']} tried to break it: {test['claim']}. the test {word}")
            return
        tail = " ".join(run.output.split())[-300:]
        evidence = f"`{test['command']}` fails: {tail}"
        kept = {key: test[key] for key in ("path", "content", "command")}
        self._object(agent, test["claim"], evidence, round_, kept)

    def _run_test(self, test: dict[str, Any], sha: str):
        try:
            run = self.room.space().test(test["command"], sha, (test["path"], test["content"]))
        except WorkspaceError:
            return None
        # 126 and 127 are the shell saying it found nothing to run, which proves nothing
        return None if run.code in (126, 127) else run

    def _run_open_tests(self, sha: str) -> None:
        """a test has the last word: once it passes, nobody has to judge that objection"""
        for row in self.open_objections():
            run = self._run_test(row["test"], sha) if row["test"] else None
            if run and run.passed:
                self.store.close_objection(row["id"], "test", "settled", row["test"]["command"])
                self.room.note(f"the test for objection {row['number']} passes now")

    # ---- the pull request

    def body(self) -> str:
        data, lines = self.room.data, []
        if data.get("overruled"):
            lines += ["**the agents did not agree on the plan.** easy to undo, so the builder's "
                      "was built. open objections:", data["overruled"], ""]  # fmt: skip
        for left in data.get("left_the_plan") or []:
            lines.append(f"left the plan: {left}")
        tested = data.get("tested")
        lines.append(
            f"tests: passed, `{tested['command']}`" if tested else "tests: none set, not run"
        )
        for name, review in (data.get("reviews") or {}).items():
            lines.append(f"review by {name}: {review['summary']}")
            lines += [f"- {note}" for note in review["notes"]]
        if self.card["body"]:
            lines += ["", "the card:", "", self.card["body"]]
        if data.get("words"):
            lines += ["", "said later:", "", forms.bullets(data["words"])]
        if data.get("plan"):
            lines += ["", "the plan:", "", forms.plan_text(data["plan"])]
        agents = self.store.agents(self.room.id, everyone=True)
        crew = ", ".join(f"{a['name']} {a['model']}" for a in agents)
        return "\n".join([*lines, "", f"built by {crew}, run by smortboard"])

    def ship(self) -> str:
        project, session, card = self.room.project, self.room.session, self.card
        if self._wants_change():
            return "fix"
        if self.room.space().head() != self.room.data["passed_sha"]:
            return "verify"
        self.mark(BUSY, PULL)
        repo, branch, sha = project["path"], session["branch"], self.room.data["passed_sha"]
        try:
            git_bridge.pull_branch(repo, session["vm"], branch, sha)
            url = None
            if git_bridge.on_github(repo):
                git_bridge.push(repo, branch)
                base = project["base"]
                url = git_bridge.open_pull(repo, branch, base, card["title"], self.body())
        except Rewritten as exc:
            source = self.room.driver.source(session["vm"])
            text = briefs.REWRITTEN.format(branch=branch, source=source)
            return self._send_back("NOT_SHIPPED", text, str(exc))
        except BridgeRefused as exc:
            raise Hold("NOT_SHIPPED", f"{exc}. fix that, then say go.") from exc
        self.store.set_card(card["id"], sha=sha, pr_url=url, branch=branch)
        where = f"the pull request is open: {url}" if url else f"the work is on branch {branch}"
        self.mark(DONE, PULL)
        self.room.note(where)
        self.store.set_card(card["id"], status="checking", reason=None)
        self.store.set_session(self.room.id, state="done")
        if project["merge"] == "free" and url and project["base"] not in OFF_LIMITS:
            self.store.set_session(self.room.id, phase="checking")
            self.land()
            return self.room.session["phase"]
        return "checking"

    def change(self, orders: list[dict[str, Any]]) -> None:
        """the user wants something else in a card that is already in checking"""
        self._add_words(orders)
        # a new first look, but the rounds count on: an objection is told apart by its round
        looks = {"round": (self.room.data.get("review") or {}).get("round", 0), "over": True}
        self.room.save(
            problem="the user asks for this change:\n" + full_text(orders), problem_is="CHANGE",
            landing=False, asked=None, fixes=0, sent_back_at=None, review=looks,
        )  # fmt: skip
        self.store.set_session(self.room.id, phase="fix")

    def land(self) -> None:
        """merges what passed. if the base moved since, it is merged in and checked again first"""
        project, card = self.room.project, self.card
        # the user's yes outlives a crash: after one, "go" carries on here
        self.room.save(landing=True)
        repo, url = project["path"], card["pr_url"]
        try:
            if url:
                pull = git_bridge.view_pull(repo, url)
                if pull.state != "merged":
                    if pull.base in OFF_LIMITS:
                        raise Hold(
                            "YOURS_TO_MERGE",
                            f"{pull.base} is yours. merge {url} on github, then accept this card.",
                        )
                    if not self._current():
                        return
                    self._stop_here()
                    if self._wants_change():
                        self.store.set_card(card["id"], status="doing")
                        self.store.set_session(self.room.id, state="working")
                        self.run()
                        return
                    git_bridge.merge_pull(repo, url, self.card["sha"])
        except BridgeRefused as exc:
            raise Hold("NOT_MERGED", f"{exc}. say go to try again.") from exc
        self.room.save(landing=False)
        self.store.set_card(card["id"], status="accepted", reason=None)
        self.store.set_session(self.room.id, phase="closed")
        if url:
            self.room.note(f"merged into {project['base']}")
        else:
            self.room.note(f"accepted. branch {card['branch']} is yours to merge")
        self.leave()

    def leave(self) -> None:
        """the card is done, so its container goes"""
        try:
            self.room.close()
        except (VmError, OSError, BridgeRefused) as exc:
            self.room.note(f"its container could not be removed: {exc}")
            self.store.set_session(self.room.id, state="done")

    def _current(self) -> bool:
        """true when the branch holds the newest base and passed on top of it. otherwise the card
        goes back into work, and in ask mode what comes out needs a new yes"""
        space, session = self.room.space(), self.room.session
        # sync() would hide a commit that nobody reviewed behind a merge of the base
        unknown = space.head() != self.card["sha"]
        conflicts = [] if unknown else space.sync()
        if not unknown and not conflicts and space.head() == self.card["sha"]:
            return True
        why = "the branch has commits nobody reviewed" if unknown else "the base branch moved"
        self.room.note(f"{why}, so this is checked again before it lands")
        # the yes was for what the user saw. it counts again only if this ends without a change
        self.room.save(fixes=0, sent_back_at=None, landing=False)
        self.store.set_card(self.card["id"], status="doing")
        self.store.set_session(self.room.id, phase="verify", state="working")
        if unknown or conflicts or self._check_head():
            self.run()
            return False
        sha, repo = self.room.data["passed_sha"], self.room.project["path"]
        git_bridge.pull_branch(repo, session["vm"], session["branch"], sha)
        git_bridge.push(repo, session["branch"])
        self.room.save(landing=True)
        self.store.set_card(self.card["id"], sha=sha, status="checking")
        self.store.set_session(self.room.id, phase="checking")
        return True

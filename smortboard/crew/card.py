"""a card from its first message to its pull request

each phase does its part and names the next one, or raises a Hold. a phase may run again from its
start after a hold, so everything it must not repeat is saved the moment it is done.

  argue -> note -> build -> verify -> ship -> checking -> (land) -> closed
              fix <-------'
"""

from typing import Any

from smortboard.crew import briefs, forms
from smortboard.crew.room import Hold, Room
from smortboard.engine import git_bridge
from smortboard.engine.git_bridge import OFF_LIMITS, BridgeRefused, Rewritten
from smortboard.engine.vm import VmError
from smortboard.engine.workspace import BASE_REF, WorkspaceError

ROUNDS = 2
FIXES = 2
OPEN, BUSY, DONE = 0, 1, 2
# the steps around the ones the crew plans itself
AGREE, TEST, CHECK, PULL = "agree on the design", "run the tests", "final review", "pull request"


class CardRun:
    def __init__(self, room: Room) -> None:
        self.room, self.store = room, room.store

    @property
    def card(self) -> dict[str, Any]:
        return self.store.card(self.room.session["card_id"])

    def crew(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """who builds and who reviews: by role first, then by what they may do"""
        agents = self.room.agents()
        builders = [a for a in agents if a["mode"] == "edit"]
        builder = next((a for a in builders if a["role"] == "builder"), None) or next(
            iter(builders), None
        )
        if builder is None:
            raise Hold("NO_BUILDER", "nobody here may edit. hire a builder, then say go.")
        others = [a for a in agents if a["id"] != builder["id"]]
        reviewer = next((a for a in others if a["role"] == "reviewer"), None) or next(
            iter(others), None
        )
        if reviewer is None:
            raise Hold("NO_REVIEWER", "there is no second agent. hire a reviewer, then say go.")
        return builder, reviewer

    def run(self) -> None:
        phases = {
            "new": self.begin, "argue": self.argue, "note": self.note, "build": self.build,
            "fix": self.fix, "verify": self.verify, "ship": self.ship,
        }  # fmt: skip
        while (phase := self.room.session["phase"]) in phases:
            following = phases[phase]()
            self.store.set_session(self.room.id, phase=following)

    # ---- steps, for the percent in the title

    def steps(self, names: list[str]) -> None:
        self.store.set_session(self.room.id, steps=[{"text": t, "state": OPEN} for t in names])

    def mark(self, state: int, *names: str, number: int | None = None) -> None:
        steps = self.room.session["steps"]
        planned = [s for s in steps if s["text"] not in (AGREE, TEST, CHECK, PULL)]
        for step in steps:
            if step["text"] in names or (
                number is not None and planned[number - 1 : number] == [step]
            ):
                step["state"] = state
        self.store.set_session(self.room.id, steps=steps)

    def mark_planned(self, state: int) -> None:
        steps = self.room.session["steps"]
        self.mark(state, *[s["text"] for s in steps if s["text"] not in (AGREE, TEST, CHECK, PULL)])

    # ---- the design

    def begin(self) -> str:
        self.crew()
        self.room.orders()
        argue = self.room.session["argue"]
        self.steps([*([AGREE] if argue else []), "build it", TEST, CHECK, PULL])
        self.store.clear_objections(self.room.id)
        self.room.save(argue={"stage": "approach", "round": 1, "done": {}}, fixes=0, note=None)
        return "argue" if argue else "build"

    def _progress(self, **values: Any) -> dict[str, Any]:
        state = {**self.room.data["argue"], **values}
        self.room.save(argue=state)
        return state

    def _each(self, agents: list[dict[str, Any]], work) -> dict[str, Any]:
        """one stage for several agents at once; who already did it is not asked again"""
        done = dict(self.room.data["argue"]["done"])
        missing = [a for a in agents if a["name"] not in done]

        def one(agent: dict[str, Any]) -> None:
            done[agent["name"]] = work(agent)

        try:
            self.room.together(missing, one)
        finally:
            self._progress(done=done)
        return done

    def open_objections(self, author: str | None = None) -> list[dict[str, Any]]:
        rows = [o for o in self.store.objections(self.room.id) if not o["closed_by"]]
        return [o for o in rows if author in (None, o["author"])]

    @staticmethod
    def _listed(rows: list[dict[str, Any]]) -> str:
        return "\n".join(f"{o['number']}. {o['claim']} ({o['evidence']})" for o in rows)

    def argue(self) -> str:
        self.mark(BUSY, AGREE)
        crew = self.crew()
        stages = {
            "approach": self._approach, "attack": self._attack, "answer": self._answer,
            "verdict": self._verdict, "settle": self._settle, "ask": self._asked,
        }  # fmt: skip
        while True:
            state = self.room.data["argue"]
            if state["stage"] != "approach" and self._user_decided(state["stage"] == "ask"):
                return "note"
            following = stages[state["stage"]](*crew)
            if following in ("note", "build"):
                return following
            self._progress(stage=following, done={})

    def _user_decided(self, asked: bool) -> bool:
        """a word from the user to everyone ends the argument, and closes what is open for good.
        once they were asked, a word to one agent is an answer too"""
        orders = [m for m in self.room.orders() if asked or m["target"] == "everyone"]
        if not orders:
            return False
        for row in self.open_objections():
            self.store.close_objection(row["id"], "you", "decided", orders[-1]["text"])
        self.room.note("you decided. the design note follows your word.")
        return True

    def _approach(self, builder, reviewer) -> str:
        task = f"{briefs.card_text(self.card)}\n\n{briefs.APPROACH}"
        both = self._each(
            [builder, reviewer],
            lambda a: self.room.turn(a, task, forms.APPROACH, forms.check_approach),
        )
        # only now does either of them get to see the other's
        for agent in (builder, reviewer):
            self.room.say(agent, "approach", forms.approach_text(both[agent["name"]]))
        first, second = both[builder["name"]], both[reviewer["name"]]
        self._progress(approaches={"builder": first, "reviewer": second})
        if first["trivial"] and second["trivial"] and set(first["files"]) == set(second["files"]):
            self.room.note("both call this card trivial and name the same change. no argument.")
            self._keep_note({
                "approach": first["summary"], "rejected": first["rejected"],
                "steps": ["build it"], "tests": [first["proof"]], "open_risk": "",
            })  # fmt: skip
            return "build"
        return "attack"

    def _raise(self, agent: dict[str, Any], rows: list[dict[str, Any]], round_: int) -> None:
        space = self.room.space()
        for row in rows:
            evidence, text = row["evidence"], forms.evidence_text(row["evidence"])
            proven = evidence["kind"] != "none" and bool(text)
            if evidence["kind"] == "file":
                proven = space.exists(evidence["where"].rsplit(":", 1)[0])
            if proven:
                made = self.store.add_objection(
                    self.room.id, agent["name"], row["claim"], text, round_
                )
                said = f"{row['claim']}\n{text}"
                self.room.say(agent, "objection", said, objection=made["number"])
            else:
                self.room.say(agent, "note", row["claim"])

    def _attack(self, builder, reviewer) -> str:
        def attack(agent: dict[str, Any]) -> dict[str, Any]:
            other = reviewer if agent["id"] == builder["id"] else builder
            task = briefs.ATTACK.format(
                other=other["name"], questions=briefs.QUESTIONS, objecting=briefs.OBJECTING
            )
            return self.room.turn(agent, task, forms.ATTACK, forms.check_attack)

        found = self._each([builder, reviewer], attack)
        for agent in (builder, reviewer):
            reply = found[agent["name"]]
            if not reply["objections"]:
                self.room.say(agent, "say", f"no objections. checked: {reply['checked']}")
            self._raise(agent, reply["objections"], 1)
        return "answer" if self.open_objections() else "note"

    def _answer(self, builder, reviewer) -> str:
        against = {
            builder["name"]: self.open_objections(reviewer["name"]),
            reviewer["name"]: self.open_objections(builder["name"]),
        }

        def answer(agent: dict[str, Any]) -> dict[str, Any]:
            rows = against[agent["name"]]
            task = briefs.ANSWER.format(listed=self._listed(rows))
            check = forms.check_answers([o["number"] for o in rows])
            return self.room.turn(agent, task, forms.ANSWER, check)

        asked = [a for a in (builder, reviewer) if against[a["name"]]]
        given = self._each(asked, answer)
        for agent in asked:
            numbers = {o["number"]: o["author"] for o in against[agent["name"]]}
            for row in given[agent["name"]]["answers"]:
                if row["objection"] in numbers:
                    said = f"{row['answer']}: {row['text']}"
                    target = numbers[row["objection"]]
                    self.room.say(agent, "answer", said, target, objection=row["objection"])
        return "verdict"

    def _verdict(self, builder, reviewer) -> str:
        round_ = self.room.data["argue"]["round"]
        last = round_ >= ROUNDS
        mine = {a["name"]: self.open_objections(a["name"]) for a in (builder, reviewer)}
        more = (
            "raise nothing new, the objections list stays empty."
            if last
            else "if an answer opened a new problem, you may raise it.\n" + briefs.OBJECTING
        )

        def judge(agent: dict[str, Any]) -> dict[str, Any]:
            rows = mine[agent["name"]]
            task = briefs.VERDICT.format(listed=self._listed(rows), more=more)
            check = forms.check_verdicts([o["number"] for o in rows], not last)
            return self.room.turn(agent, task, forms.VERDICT, check)

        asked = [a for a in (builder, reviewer) if mine[a["name"]]]
        given = self._each(asked, judge)
        for agent in asked:
            # an agent closes only what it raised itself
            own = {o["number"]: o for o in mine[agent["name"]]}
            for row in given[agent["name"]]["verdicts"]:
                objection = own.get(row["objection"])
                if objection is None:
                    continue
                if row["closed"]:
                    self.store.close_objection(
                        objection["id"], agent["name"], "settled", row["reason"]
                    )
                word = "closed" if row["closed"] else "still open"
                number = objection["number"]
                self.room.say(agent, "verdict", f"{word}: {row['reason']}", objection=number)
            self._raise(agent, given[agent["name"]]["objections"], round_ + 1)
        if not self.open_objections():
            return "note"
        if last:
            return "settle"
        self._progress(round=round_ + 1)
        return "answer"

    def _settle(self, builder, reviewer) -> str:
        """a test decides what it can. for the rest: go on if it is easy to undo, else ask"""

        def write(agent: dict[str, Any]) -> dict[str, Any]:
            task = briefs.SETTLE.format(listed=self._listed(self.open_objections(agent["name"])))
            return self.room.turn(agent, task, forms.SETTLE)

        raisers = [a for a in (builder, reviewer) if self.open_objections(a["name"])]
        written = self._each(raisers, write)
        for agent in raisers:
            own = {o["number"]: o for o in self.open_objections(agent["name"])}
            for row in written[agent["name"]]["tests"]:
                if row["possible"] and row["objection"] in own:
                    self._decide_by_test(own[row["objection"]], row)
        left = self.open_objections()
        if not left:
            return "note"
        views = self.room.data["argue"]["approaches"].values()
        touched = sorted({risk for view in views for risk in view["touches"]})
        if touched:
            self._progress(stage="ask", done={})
            risks, points = ", ".join(touched), self._listed(left)
            text = f"they do not agree, and this touches {risks}. what should win?\n{points}"
            raise Hold("DISAGREEMENT", text)
        for row in left:
            self.store.close_objection(row["id"], "smortboard", "overruled", "easy to undo")
        self.room.save(overruled=self._listed(left))
        self.room.note(
            "they do not agree and no test can decide. it is easy to undo, so the builder's "
            "approach wins. the pull request will say so."
        )
        return "note"

    def _asked(self, *_: Any) -> str:
        # argue() already looked for the user's word; without one there is nothing to go on
        raise Hold("DISAGREEMENT", f"what should win?\n{self._listed(self.open_objections())}")

    def _decide_by_test(self, objection: dict[str, Any], row: dict[str, Any]) -> None:
        number = objection["number"]
        try:
            extra = (row["path"], row["content"])
            run = self.room.space().test(row["command"], BASE_REF, extra)
        except WorkspaceError as exc:
            self.room.note(f"the test for objection {number} could not run: {exc}")
            return
        # 126 and 127 are the shell saying it found nothing to run, which proves nothing
        if run.code in (126, 127):
            self.room.note(f"the test for objection {number} could not run: {run.output[-200:]}")
            return
        outcome = "wrong" if run.passed else "upheld"
        word = (
            "passed, so the objection is wrong" if run.passed else "failed, so the objection holds"
        )
        self.store.close_objection(objection["id"], "test", outcome, row["command"])
        self.store.add_message(
            self.room.id, "test", "smortboard", f"the test for objection {number} {word}",
            data={"prompt": f"the test for objection {number} {word}.\n{run.output[-2000:]}"},
        )  # fmt: skip

    # ---- the design note

    def _keep_note(self, note: dict[str, Any]) -> None:
        self.room.save(note=note)
        self.steps([AGREE, *note["steps"], TEST, CHECK, PULL])
        self.mark(DONE, AGREE)

    def note(self) -> str:
        builder, reviewer = self.crew()
        self.room.orders()
        card = briefs.card_text(self.card)
        missing = ""
        for attempt in (1, 2):
            task = f"{card}\n\n{briefs.NOTE.format(missing=missing)}"
            note = self.room.turn(builder, task, forms.NOTE, forms.check_note)
            self.room.say(builder, "design", forms.note_text(note))
            sign = briefs.SIGN.format(note=forms.note_text(note))
            reply = self.room.turn(reviewer, sign, forms.SIGN)
            if reply["signed"]:
                self.room.say(reviewer, "say", "signed the design note.")
                break
            self.room.say(reviewer, "say", f"not signed: {reply['missing']}")
            missing = f"the reviewer did not sign the last one: {reply['missing']}"
            if attempt == 2:
                risk = f"the reviewer did not sign this note: {reply['missing']}"
                note["open_risk"] = " ".join(part for part in (note["open_risk"], risk) if part)
        self._keep_note(note)
        return "build"

    # ---- the work

    def build(self) -> str:
        builder, _ = self.crew()
        note = self.room.data.get("note")
        if note:
            text = briefs.BUILD.format(note=forms.note_text(note))
        else:
            text = briefs.STRAIGHT
        self._work(builder, f"{briefs.card_text(self.card)}\n\n{text}")
        self.mark_planned(DONE)
        return "verify"

    def _work(self, builder: dict[str, Any], task: str) -> None:
        """a building turn that has to end in a new commit"""
        self.room.orders()
        space = self.room.space()
        # kept until the work is done: a turn that broke off after its commit has still built
        before = self.room.data.get("work_from") or space.head()
        self.room.save(work_from=before)

        def step(number: int) -> None:
            self.mark(DONE, number=number)

        for text in (task, briefs.UNCOMMITTED):
            reply = self.room.turn(builder, text, forms.BUILT, on_step=step)
            self.room.say(builder, "say", reply["summary"])
            if reply["left_the_note"]:
                left = [*self.room.data.get("left_the_note", []), reply["left_the_note"]]
                self.room.save(left_the_note=left)
                self.room.say(builder, "note", "left the design note: " + reply["left_the_note"])
            argued = self.room.session["phase"] == "fix" and not space.dirty()
            # when it argued instead of changing code, the checks after this decide who is right
            if space.head() != before or argued:
                self.room.save(work_from=None)
                return
        raise Hold("NOTHING_BUILT", f"{builder['name']} committed nothing. tell it how to go on.")

    def _send_back(self, reason: str, problem: str, question: str) -> str:
        """another round for the builder, or a question once the rounds are used up"""
        fixes = self.room.data.get("fixes", 0)
        self.room.save(problem=problem)
        self.store.set_session(self.room.id, phase="fix")
        if fixes >= FIXES:
            # the user's answer buys one more round
            raise Hold(reason, question)
        self.room.save(fixes=fixes + 1)
        return "fix"

    def fix(self) -> str:
        builder, _ = self.crew()
        self._work(builder, briefs.FIX.format(problem=self.room.data["problem"]))
        return "verify"

    def verify(self) -> str:
        space = self.room.space()
        if not space.commits():
            return "build"
        conflicts = space.sync()
        if conflicts:
            files = "\n".join(conflicts)
            self.room.note("the base branch moved and conflicts with this work")
            return self._send_back(
                "MERGE_CONFLICT", briefs.CONFLICT.format(files=files),
                f"the base branch still conflicts after {FIXES} tries:\n{files}\nhow to go on?",
            )  # fmt: skip
        return self._check_head() or "ship"

    def _check_head(self) -> str | None:
        """tests and review of one commit; None when it passed both and is still the newest"""
        space = self.room.space()
        sha = space.head()
        sent = self._test() or self._review()
        if sent:
            return sent
        if space.head() != sha:
            self.room.note("the branch changed during the checks, so they start over")
            return "verify"
        self.room.save(passed_sha=sha)
        return None

    def _test(self) -> str | None:
        command = self.room.project["test_command"]
        self.mark(BUSY, TEST)
        if not command:
            self.room.save(tested=None)
            self.room.note("this project has no test command, so nothing was run")
            self.mark(DONE, TEST)
            return None
        self.room.note(f"running `{command}` on a fresh checkout")
        run = self.room.space().test(command)
        self.room.save(tested={"command": command, "passed": run.passed})
        if run.passed:
            self.room.note("the tests passed")
            self.mark(DONE, TEST)
            return None
        self.room.note(f"the tests failed: {run.output.strip()[-300:]}")
        self.mark(OPEN, TEST)
        return self._send_back(
            "TESTS_FAILED",
            f"`{command}` fails on a fresh checkout of the branch:\n{run.output}",
            f"the tests still fail after {FIXES} fixes. how to go on?",
        )

    def _review(self) -> str | None:
        """a new session that gets the diff and the note, never the conversation"""
        _, reviewer = self.crew()
        space = self.room.space()
        self.mark(BUSY, CHECK)
        note = self.room.data.get("note")
        design = (
            f"the design note:\n{forms.note_text(note)}" if note else "there is no design note."
        )
        task = briefs.REVIEW.format(
            card=briefs.card_text(self.card), note=design, diff=space.diff()
        )
        reply = self.room.turn(reviewer, task, forms.REVIEW, blind=True)
        findings = reply["findings"]
        blocking = [f for f in findings if f["blocking"]]
        lines = [("must fix: " if f["blocking"] else "") + forms.finding_text(f) for f in findings]
        self.room.say(reviewer, "review", "\n".join([reply["summary"], *lines]))
        self.room.save(review={"summary": reply["summary"], "findings": lines})
        if not blocking:
            self.mark(DONE, CHECK)
            return None
        self.mark(OPEN, CHECK)
        problem = "the final review found:\n" + "\n".join(map(forms.finding_text, blocking))
        return self._send_back(
            "REVIEW_REJECTED",
            problem,
            f"the review still objects after {FIXES} fixes. how to go on?",
        )

    # ---- the pull request

    def body(self) -> str:
        data, lines = self.room.data, []
        if data.get("overruled"):
            lines += ["**the agents did not agree on this.** easy to undo, so the builder's "
                      "approach was built. open objections:", data["overruled"], ""]  # fmt: skip
        for left in data.get("left_the_note") or []:
            lines.append(f"left the design note: {left}")
        tested = data.get("tested")
        lines.append(
            f"tests: passed, `{tested['command']}`" if tested else "tests: none set, not run"
        )
        review = data.get("review") or {}
        lines.append(f"review: {review.get('summary', 'not run')}")
        lines += [f"- {finding}" for finding in review.get("findings", [])]
        if self.card["body"]:
            lines += ["", "the card:", "", self.card["body"]]
        if data.get("note"):
            lines += ["", "design note:", "", forms.note_text(data["note"])]
        agents = self.store.agents(self.room.id, everyone=True)
        crew = ", ".join(f"{a['name']} {a['model']}" for a in agents)
        return "\n".join([*lines, "", f"built by {crew}, run by smortboard"])

    def ship(self) -> str:
        project, session, card = self.room.project, self.room.session, self.card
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
            return self._send_back(
                "NOT_SHIPPED", briefs.REWRITTEN.format(branch=branch),
                f"{exc}, and it is still not back after {FIXES} tries. how to go on?",
            )  # fmt: skip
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
        said = "\n".join(m["data"].get("prompt") or m["text"] for m in orders)
        self.room.save(problem=f"the user asks for this change:\n{said}", fixes=0, landing=False)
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
        self.room.save(fixes=0)
        self.store.set_card(self.card["id"], status="doing")
        self.store.set_session(self.room.id, phase="verify", state="working")
        if unknown or conflicts or self._check_head():
            self.room.save(landing=False)
            self.run()
            return False
        sha, repo = self.room.data["passed_sha"], self.room.project["path"]
        git_bridge.pull_branch(repo, session["vm"], session["branch"], sha)
        git_bridge.push(repo, session["branch"])
        self.store.set_card(self.card["id"], sha=sha, status="checking")
        self.store.set_session(self.room.id, phase="checking")
        return True

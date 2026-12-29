"""runs inside the container, with nothing but python's own library

as a hook: claude code, codex and kit_plugin.js in opencode call it before and after a tool, with
the call as json on stdin
as `probe`: tries to start each mcp server given on stdin and prints what went wrong per server
"""

import contextlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from fnmatch import fnmatchcase
from pathlib import Path

KIT = Path.home() / ".smortboard" / "kit"
EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch")
RUN_SECONDS = 60
PROBE_SECONDS = 60
# more than this at once is a checkout or a merge, not an edit
MOST_FILES = 20
HELLO = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {},
               "clientInfo": {"name": "smortboard", "version": "1"}},
}  # fmt: skip


def edited(tool, given):
    if tool == "apply_patch":
        patch = str(given.get("command") or given.get("input") or "")
        found = re.findall(
            r"^\*\*\* (?:Add|Update) File: (.+)(?:\n\*\*\* Move to: (.+))?$", patch, re.MULTILINE
        )
        return [moved or name for name, moved in found]
    path = given.get("file_path") or given.get("notebook_path")
    return [path] if path else []


def top(cwd):
    argv = ["git", "rev-parse", "--show-toplevel"]
    done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=RUN_SECONDS)
    return done.stdout.strip() or cwd


def written(agent, cwd):
    """files a shell command wrote. codex often edits with `cat > file`, which no edit tool sees"""
    # since the last look, or since this turn began
    marks = [KIT / f"{agent}.seen", KIT / f"{agent}.json"]
    since = max(mark.stat().st_mtime_ns for mark in marks if mark.exists())
    now = time.time_ns()
    argv = ["git", "ls-files", "-z", "-co", "--exclude-standard"]
    listed = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=RUN_SECONDS).stdout
    found = []
    for name in listed.decode(errors="replace").split("\0"):
        path = Path(cwd, name)
        if name and path.is_file() and path.stat().st_mtime_ns > since:
            found.append(name)
    # the moment before the look, so nothing written during it is missed
    marks[0].touch()
    os.utime(marks[0], ns=(now, now))
    return found if len(found) <= MOST_FILES else []


# words in front of a command that do not change which command it is
FRONT = {"if", "then", "else", "elif", "do", "while", "until", "!", "command", "exec", "sudo", "env",
         "nohup", "time", "xargs", "$"}  # fmt: skip
SHELLS = ("sh", "bash", "zsh", "dash")


def commands(text, depth=0):
    """each command inside a shell line, without what is only wrapped around it. this keeps an agent
    from a habit; it is no wall against one that wants to get past it"""
    lexer = shlex.shlex(text.replace("\\\n", " "), posix=True, punctuation_chars="();<>|&\n{}`")
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    try:
        words = list(lexer)
    except ValueError:
        # an open quote, as in the text of a heredoc
        return [" ".join(part.split()) for part in re.split(r"&&|\|\||[;|&\n(){}`]", text)]
    found, part = [], []
    for word in [*words, ";"]:
        if word and not word.strip("();<>|&\n{}`"):
            found.append(part)
            part = []
        else:
            part.append(word)
    said = []
    for words in found:
        while words:
            if words[0] == "timeout":
                rest = [i for i, word in enumerate(words) if i and word[:1].isdigit()]
                words = words[rest[0] + 1 :] if rest else words[1:]
            elif words[0] in FRONT or re.match(r"\w+=", words[0]):
                words = words[1:]
            else:
                break
        if not words:
            continue
        name, rest = os.path.basename(words[0]), words[1:]
        if name in SHELLS and depth < 3:
            for i, word in enumerate(rest[:-1]):
                if re.fullmatch(r"-\w*c", word):
                    said += commands(rest[i + 1], depth + 1)
                    break
        while name == "git" and rest and rest[0].startswith("-"):
            rest = rest[2 if rest[0] in ("-C", "-c") else 1 :]
        said.append(" ".join([name, *rest]))
    return said


def fits(match, tool, given):
    """`tool` or `tool: what it is called with`, both with * as a wildcard"""
    name, _, what = match.partition(":")
    if not fnmatchcase(tool, name.strip()):
        return False
    what = what.strip()
    if not what:
        return True
    if tool == "Bash":
        whole = str(given.get("command") or "")
        said = [" ".join(whole.split()), *commands(whole)]
    else:
        said = edited(tool, given) or [json.dumps(given)]
    return any(fnmatchcase(text, what) for text in said)


def after_edit(rule, files, cwd):
    """files are absolute; a match and a command see them from the top of the repo"""
    lines = []
    for file in files:
        path = os.path.relpath(os.path.realpath(file), os.path.realpath(cwd))
        match = rule["match"] or "*"
        if not (fnmatchcase(path, match) or fnmatchcase(os.path.basename(path), match)):
            continue
        command = rule["run"].replace("{file}", shlex.quote(path))
        try:
            done = subprocess.run(
                ["sh", "-c", command], cwd=cwd, capture_output=True, text=True, timeout=RUN_SECONDS
            )
        except subprocess.TimeoutExpired:
            lines.append(f"`{command}` took longer than {RUN_SECONDS} seconds")
            continue
        if done.returncode:
            lines.append(f"`{command}` failed:\n{(done.stdout + done.stderr)[-3000:]}")
    return lines


def count(agent):
    """one byte per call: appending is safe when several tools end at the same time"""
    with (KIT / f"{agent}.count").open("ab") as handle:
        handle.write(b".")
        handle.flush()
        return handle.tell()


def answer(call, rules, calls, agent=""):
    event, tool = call.get("hook_event_name"), call.get("tool_name") or ""
    given = call.get("tool_input")
    given = given if isinstance(given, dict) else {"command": str(given or "")}
    if event == "PreToolUse":
        for rule in rules:
            if rule["when"] == "before tool" and fits(rule["match"], tool, given):
                return {"permissionDecision": "deny", "permissionDecisionReason": rule["deny"]}
        return None
    lines = [r["say"] for r in rules if r["when"] == "every" and calls % r["every"] == 0]
    said = {"additionalContext": "\n".join(lines)} if lines else {}
    failed = []
    checks = [rule for rule in rules if rule["when"] == "after edit"]
    if checks:
        here = call.get("cwd") or os.getcwd()
        root = top(here)
        files = (
            [os.path.join(root, name) for name in written(agent, root)] if tool == "Bash" else []
        )
        if tool in EDITS:
            files = [os.path.join(here, name) for name in edited(tool, given)]
        for rule in checks:
            failed += after_edit(rule, [file for file in files if os.path.isfile(file)], root)
    if failed:
        # a small model reads past extra context, but not past a refusal of its last step
        said["refused"] = "fix this before you go on:\n" + "\n".join(failed)
    return said or None


def hook():
    call = json.load(sys.stdin)
    agent = os.environ.get("SMORTBOARD_AGENT", "")
    rules = json.loads((KIT / f"{agent}.json").read_text())
    after = call.get("hook_event_name") == "PostToolUse"
    said = answer(call, rules, count(agent) if after else 0, agent)
    if said:
        refused = said.pop("refused", None)
        out = {"hookSpecificOutput": {"hookEventName": call["hook_event_name"], **said}}
        print(json.dumps({**out, "decision": "block", "reason": refused} if refused else out))


def try_command(server):
    env = {**os.environ, **server["env"]}
    pipe = subprocess.PIPE
    try:
        proc = subprocess.Popen(
            server["command"], stdin=pipe, stdout=pipe, stderr=pipe, env=env, start_new_session=True
        )
    except OSError as exc:
        return f"{server['command'][0]}: {exc.strerror}"

    def end():
        # with all it started: npx and sh only wrap the server, which would keep the pipe open
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)

    # a server that hangs is ended, which also ends the read below
    timer = threading.Timer(PROBE_SECONDS, end)
    timer.start()
    try:
        proc.stdin.write(json.dumps(HELLO).encode() + b"\n")
        proc.stdin.flush()
        for line in proc.stdout:
            if b'"result"' in line:
                return None
        tail = proc.stderr.read().decode(errors="replace").strip()[-200:]
        return tail or f"no answer in {PROBE_SECONDS} seconds"
    except OSError as exc:
        return str(exc)
    finally:
        timer.cancel()
        end()
        proc.wait()


def try_url(server):
    headers = {"Content-Type": "application/json", "User-Agent": "smortboard",
               "Accept": "application/json, text/event-stream", **server["headers"]}  # fmt: skip
    request = urllib.request.Request(server["url"], json.dumps(HELLO).encode(), headers)
    try:
        with urllib.request.urlopen(request, timeout=PROBE_SECONDS):
            return None
    except (OSError, ValueError) as exc:
        return str(exc)


def probe():
    servers, wrong = json.load(sys.stdin), {}

    def one(server):
        problem = (try_command if server.get("command") else try_url)(server)
        if problem:
            wrong[server["name"]] = problem

    threads = [threading.Thread(target=one, args=(server,)) for server in servers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    print(json.dumps(wrong))


if __name__ == "__main__":
    probe() if sys.argv[1:] == ["probe"] else hook()

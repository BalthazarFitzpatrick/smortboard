"""runs inside the container, with nothing but python's own library

as a hook: claude code and codex call it before and after a tool, with the call as json on stdin
as `probe`: tries to start each mcp server given on stdin and prints what went wrong per server
"""

import json
import os
import re
import shlex
import subprocess
import sys
import threading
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
        return re.findall(r"^\*\*\* (?:Add|Update) File: (.+)$", patch, re.MULTILINE)
    path = given.get("file_path") or given.get("notebook_path")
    return [path] if path else []


def written(agent, cwd):
    """files a shell command wrote. codex often edits with `cat > file`, which no edit tool sees"""
    # since the last look, or since this turn began
    marks = [KIT / f"{agent}.seen", KIT / f"{agent}.json"]
    since = max(mark.stat().st_mtime_ns for mark in marks if mark.exists())
    argv = ["git", "ls-files", "-z", "-co", "--exclude-standard"]
    listed = subprocess.run(argv, cwd=cwd, capture_output=True, timeout=RUN_SECONDS).stdout
    found = []
    for name in listed.decode(errors="replace").split("\0"):
        path = Path(cwd, name)
        if name and path.is_file() and path.stat().st_mtime_ns > since:
            found.append(name)
    return found if len(found) <= MOST_FILES else []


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
        # `cd x && git push` is a git push too
        parts = [whole, *re.split(r"&&|\|\||[;|\n]", whole)]
        said = [" ".join(part.split()) for part in parts]
    else:
        said = edited(tool, given) or [json.dumps(given)]
    return any(fnmatchcase(text, what) for text in said)


def after_edit(rule, files, cwd):
    lines = []
    for file in files:
        path = os.path.relpath(os.path.join(cwd, file), cwd)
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
    checks = [rule for rule in rules if rule["when"] == "after edit"]
    if checks:
        cwd = call.get("cwd") or os.getcwd()
        files = written(agent, cwd) if tool == "Bash" else []
        files = edited(tool, given) if tool in EDITS else files
        for rule in checks:
            lines += after_edit(rule, files, cwd)
        # last, so what the checks themselves rewrote is not checked again
        (KIT / f"{agent}.seen").touch()
    return {"additionalContext": "\n".join(lines)} if lines else None


def hook():
    call = json.load(sys.stdin)
    agent = os.environ.get("SMORTBOARD_AGENT", "")
    rules = json.loads((KIT / f"{agent}.json").read_text())
    after = call.get("hook_event_name") == "PostToolUse"
    said = answer(call, rules, count(agent) if after else 0, agent)
    if said:
        out = {"hookEventName": call["hook_event_name"], **said}
        print(json.dumps({"hookSpecificOutput": out}))


def try_command(server):
    env = {**os.environ, **server["env"]}
    pipe = subprocess.PIPE
    try:
        proc = subprocess.Popen(server["command"], stdin=pipe, stdout=pipe, stderr=pipe, env=env)
    except OSError as exc:
        return f"{server['command'][0]}: {exc.strerror}"
    # a server that hangs is ended, which also ends the read below
    timer = threading.Timer(PROBE_SECONDS, proc.kill)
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
        proc.kill()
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

#!/usr/bin/env -S uv run --quiet --no-project --script
# /// script
# requires-python = ">=3.11"
# ///
"""Shared PreToolUse PR policy for Claude Code and Codex.

New PRs open as drafts. Agents may mark a PR ready only when GitHub confirms
its base repository belongs to franky47 or 47ng.
Usage: pr-policy.py claude|codex < hook-event.json
"""

import contextlib
import json
import os
import pathlib
import re
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass

ALLOWED_OWNERS = frozenset({"franky47", "47ng"})
T3_TOOL = re.compile(r"mcp__t3[-_]code__pull_request_(create|update)")
CONNECTOR_TOOL = re.compile(r"mcp__codex_apps__github[._](create_pull_request|mark_pull_request_ready_for_review)")
VALID_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/(?!\.\.?$)[A-Za-z0-9._-]+")
PR_URL = re.compile(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)(?:[/?#].*)?")
PR_NUMBER = re.compile(r"#?(\d+)")
GRAPHQL_PR_WRITE = re.compile(r"\b(markPullRequestReadyForReview|createPullRequest)\s*\(")
REST_PULLS = re.compile(r"/?repos/[^/]+/[^/]+/pulls/?")
TRUE_VALUES = frozenset({"1", "t", "T", "true", "TRUE", "True"})
PR_LIST_LIMIT = 100

STOP = "Leave it in draft, stop and report that it awaits human review. Do not retry with another tool."
UNVERIFIED = (
    "PR policy: this does not name the PR and its base repository, so it cannot be verified."
    " If you opened this PR and know its base owner is franky47 or 47ng, retry once as {}."
    " Otherwise leave it in draft, stop and report that it awaits human review."
)
GH_IMPLICIT = UNVERIFIED.format("`gh pr ready <number> --repo <owner>/<repo>`")
T3_IMPLICIT = UNVERIFIED.format("pull_request_update with repository, number and ready: true (send other edits separately)")
DRAFT = "PR policy: new PRs must open as drafts."
NESTED_CREATE = DRAFT + " Run `gh pr create --draft ...` as a top-level command, not inside bash -c, eval or $(...)."
EXPLICIT_NON_DRAFT = DRAFT + " Remove --draft=false and pass --draft."
EXPANDED_CREATE = DRAFT + " Pass gh pr create flags as literal words, without $ expansions, so --draft can be checked."
REST_CREATE = DRAFT + " Add -F draft=true, or use `gh pr create --draft`."
REST_INPUT_CREATE = DRAFT + " A body read with --input cannot be checked: use `gh pr create --draft`."
GRAPHQL_WRITE = "PR policy: do not create PRs or mark them ready through GraphQL. Use `gh pr create --draft` or `gh pr ready <number> --repo <owner>/<repo>`."
STACK_OPEN = DRAFT + " `gh stack submit --open` marks PRs ready: run `gh stack submit --auto` instead."
OTHER_ENVIRONMENT = "PR policy: cannot check PRs in another environment. Do this from a thread in that environment, or stop and report."


@dataclass
class Deny:
    reason: str


@dataclass
class Rewrite:
    tool_input: dict


ALLOW = "allow"


class LookupFailed(Exception):
    pass


# --- shell parsing -----------------------------------------------------------


@dataclass
class Word:
    value: str
    end: int


@dataclass
class Command:
    words: list
    nested: bool


WORD_END = frozenset(" \t\n;&|()<>")
REDIRECT = re.compile(r"&>>?|\d*(?:<<-|<<<|<<|>>|>&|<&|>\||<|>)")
PREFIX_WORDS = frozenset({"!", "{", "if", "then", "elif", "else", "while", "until", "do", "time", "nohup", "command", "builtin", "exec", "env"})
ANSI_C_ESCAPES = {"n": "\n", "t": "\t", "\\": "\\", "'": "'", '"': '"'}
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


class ShellParser:
    """Splits shell text into simple commands, nested ones included.

    Quotes, substitutions and here-documents are honoured,
    so text inside a PR body is never read as a command.
    Word offsets index the parsed text, which allows in-place rewrites of top-level commands.
    """

    def __init__(self, text, nested, out):
        self.text, self.nested, self.out = text, nested, out
        self.i = 0
        self.words = []
        self.heredocs = []

    @classmethod
    def commands(cls, text):
        out = []
        cls(text, False, out).parse()
        return out

    def parse(self, closing=False):
        text = self.text
        depth = 0
        while self.i < len(text):
            c = text[self.i]
            if c in " \t" or text.startswith("\\\n", self.i):
                self.i += 1 if c in " \t" else 2
            elif c == "\n":
                self.finish()
                self.i += 1
                self.skip_heredocs()
            elif c == "#":
                newline = text.find("\n", self.i)
                self.i = len(text) if newline < 0 else newline
            elif c in "()":
                self.finish()
                if c == ")" and closing and depth == 0:
                    return self.i
                depth += 1 if c == "(" else -1
                self.i += 1
            elif c in "<>" or text.startswith("&>", self.i) or re.match(r"\d+[<>]", text[self.i : self.i + 4]):
                self.redirect()
            elif c in ";&|":
                self.finish()
                self.i += 1
            else:
                self.words.append(self.word())
        self.finish()
        return self.i

    def finish(self):
        if not self.words:
            return
        command = Command(self.words, self.nested)
        self.words = []
        self.out.append(command)
        script = inner_script(command)
        if script is not None:
            ShellParser(script, True, self.out).parse()

    def redirect(self):
        match = REDIRECT.match(self.text, self.i)
        self.i = match.end()
        while self.text[self.i : self.i + 1] in (" ", "\t"):
            self.i += 1
        if self.i < len(self.text) and self.text[self.i] not in WORD_END:
            target = self.word()
            if match.group(0).lstrip("0123456789") in ("<<", "<<-"):
                self.heredocs.append((target.value, match.group(0).endswith("-")))

    def skip_heredocs(self):
        for delimiter, strip_tabs in self.heredocs:
            while self.i < len(self.text):
                newline = self.text.find("\n", self.i)
                end = len(self.text) if newline < 0 else newline
                line = self.text[self.i : end]
                self.i = end + 1
                if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                    break
        self.heredocs = []

    def word(self):
        text = self.text
        value = []
        while self.i < len(text) and text[self.i] not in WORD_END:
            c = text[self.i]
            if c == "\\":
                value.append(text[self.i + 1 : self.i + 2].strip("\n"))
                self.i += 2
            elif c == "'":
                end = text.find("'", self.i + 1)
                end = len(text) if end < 0 else end
                value.append(text[self.i + 1 : end])
                self.i = end + 1
            elif c == '"':
                self.i += 1
                while self.i < len(text) and text[self.i] != '"':
                    if text[self.i] == "\\" and text[self.i + 1 : self.i + 2] in ('"', "\\", "$", "`"):
                        value.append(text[self.i + 1])
                        self.i += 2
                    else:
                        self.expansion(value)
                self.i += 1
            elif text.startswith("$'", self.i):
                self.i += 2
                while self.i < len(text) and text[self.i] != "'":
                    if text[self.i] == "\\":
                        escaped = text[self.i + 1 : self.i + 2]
                        value.append(ANSI_C_ESCAPES.get(escaped, "\\" + escaped))
                        self.i += 2
                    else:
                        value.append(text[self.i])
                        self.i += 1
                self.i += 1
            else:
                self.expansion(value)
        return Word("".join(value), self.i)

    def expansion(self, value):
        text = self.text
        start = self.i
        if text.startswith("$(", self.i):
            inner = ShellParser(text, True, self.out)
            inner.i = self.i + 2
            self.i = inner.parse(closing=True) + 1
        elif text[self.i] == "`":
            end = text.find("`", self.i + 1)
            end = len(text) if end < 0 else end
            ShellParser(text[self.i + 1 : end], True, self.out).parse()
            self.i = end + 1
        else:
            self.i += 1
        value.append(text[start : self.i])


def basename(word):
    return word.value.rsplit("/", 1)[-1]


def strip_prefix(words):
    index = 0
    while index < len(words) and (ASSIGNMENT.match(words[index].value) or words[index].value in PREFIX_WORDS):
        index += 1
    return words[index:]


def inner_script(command):
    argv = strip_prefix(command.words)
    if argv and argv[0].value == "eval":
        return " ".join(word.value for word in argv[1:])
    if not argv or basename(argv[0]) not in ("bash", "sh", "zsh", "dash"):
        return None
    for index, word in enumerate(argv[1:-1], start=1):
        if re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", word.value):
            return argv[index + 1].value
    return None


# --- gh command lines --------------------------------------------------------


@dataclass(frozen=True)
class FlagSpec:
    value_short: str
    value_long: frozenset
    aliases: dict


PR_GROUP = FlagSpec("R", frozenset({"repo"}), {"R": "repo"})
CREATE = FlagSpec(
    "tbBHRFalmprT",
    frozenset({"title", "body", "base", "head", "repo", "body-file", "assignee", "attach", "label", "milestone", "project", "reviewer", "template", "recover"}),
    {"d": "draft", "h": "help", "R": "repo", "w": "web"},
)
SPECS = {
    ("pr", "create"): CREATE,
    ("pr", "new"): CREATE,
    ("pr", "revert"): FlagSpec("tbFR", frozenset({"title", "body", "body-file", "repo"}), {"d": "draft", "h": "help", "R": "repo"}),
    ("pr", "ready"): FlagSpec("R", frozenset({"repo"}), {"R": "repo", "h": "help"}),
    ("stack", "submit"): FlagSpec("", frozenset({"remote"}), {"h": "help"}),
    ("api",): FlagSpec(
        "XfFHqtp",
        frozenset({"method", "field", "raw-field", "header", "input", "jq", "template", "hostname", "cache", "preview"}),
        {"X": "method", "f": "raw-field", "F": "field", "h": "help"},
    ),
}


def parse_flags(words, spec):
    """Reads gh's flags the way pflag does. Returns [(name, value or None)] and the positional words."""
    flags, positionals = [], []
    index = 0
    only_positionals = False

    def next_value():
        nonlocal index
        index += 1
        return words[index].value if index < len(words) else ""

    while index < len(words):
        value = words[index].value
        if only_positionals or not value.startswith("-") or value == "-":
            positionals.append(words[index])
        elif value == "--":
            only_positionals = True
        elif value.startswith("--"):
            name, equals, assigned = value[2:].partition("=")
            flags.append((name, assigned if equals else next_value() if name in spec.value_long else None))
        else:
            cluster = value[1:]
            for position, char in enumerate(cluster):
                name = spec.aliases.get(char, char)
                rest = cluster[position + 1 :]
                if char in spec.value_short:
                    flags.append((name, rest.removeprefix("=") or next_value()))
                    break
                if rest.startswith("="):
                    flags.append((name, rest[1:]))
                    break
                flags.append((name, None))
        index += 1
    return flags, positionals


def flag_value(flags, name):
    values = [value for flag, value in flags if flag == name]
    return values[-1] if values else None


def bool_flag(flags, name):
    state = None
    for flag, value in flags:
        if flag == name:
            state = value is None or value in TRUE_VALUES
    return state


def has_expansion(words):
    return any("$" in word.value or "`" in word.value for word in words)


def check_gh(command):
    """Returns the PR command it found, if any, and a Deny, ALLOW or an offset where ` --draft` must go."""
    argv = strip_prefix(command.words)
    if not argv or basename(argv[0]) != "gh":
        return None, None
    args = argv[1:]
    _, rough = parse_flags(args, PR_GROUP)
    path = tuple(word.value for word in rough[:2])
    spec = SPECS.get(path) or SPECS.get(path[:1])
    if spec is None:
        return None, None
    flags, positionals = parse_flags(args, spec)
    if bool_flag(flags, "help"):
        return None, None
    if path[:1] == ("api",):
        found = check_gh_api(command, flags, positionals[1:])
        return ("gh api" if found else None), found
    kind = "gh " + " ".join(path)
    if path == ("pr", "ready"):
        return kind, check_gh_ready(flags, positionals[2:], args)
    if path == ("stack", "submit"):
        return kind, Deny(STACK_OPEN) if bool_flag(flags, "open") else ALLOW
    return kind, check_gh_create(command, flags, positionals[1:])


def check_gh_create(command, flags, positionals):
    if bool_flag(flags, "dry-run") or bool_flag(flags, "web"):
        return ALLOW
    if has_expansion(positionals[1:]):
        return Deny(EXPANDED_CREATE)
    draft = bool_flag(flags, "draft")
    if draft is True:
        return ALLOW
    if draft is False:
        return Deny(EXPLICIT_NON_DRAFT)
    if command.nested:
        return Deny(NESTED_CREATE)
    return positionals[0].end


def check_gh_ready(flags, selectors, args):
    if bool_flag(flags, "undo"):
        return ALLOW
    if has_expansion(args):
        return Deny(GH_IMPLICIT)
    repo_flag = flag_value(flags, "repo")
    repo = re.sub(r"^(?:https://)?github\.com/", "", repo_flag).removesuffix(".git") if repo_flag else None
    selector = selectors[0].value if selectors else ""
    if url := PR_URL.fullmatch(selector):
        if repo and repo.lower() != url.group(1).lower():
            return Deny(GH_IMPLICIT)
        return check_promotion(url.group(1), int(url.group(2))) or ALLOW
    if (number := PR_NUMBER.fullmatch(selector)) and repo:
        return check_promotion(repo, int(number.group(1))) or ALLOW
    return Deny(GH_IMPLICIT)


def check_gh_api(command, flags, positionals):
    endpoint = (positionals[0].value if positionals else "").removeprefix("https://api.github.com")
    if endpoint.lstrip("/") == "graphql":
        if GRAPHQL_PR_WRITE.search(" ".join(word.value for word in command.words)):
            return Deny(GRAPHQL_WRITE)
        return None
    sends_body = any(flag in ("field", "raw-field", "input") for flag, _ in flags)
    method = (flag_value(flags, "method") or ("POST" if sends_body else "GET")).upper()
    if method != "POST" or not REST_PULLS.fullmatch(endpoint.split("?")[0]):
        return None
    if flag_value(flags, "input") is not None:
        return Deny(REST_INPUT_CREATE)
    return ALLOW if ("field", "draft=true") in flags else Deny(REST_CREATE)


# --- GitHub and git lookups --------------------------------------------------


def run(args, cwd=None):
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"}
    try:
        proc = subprocess.run(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LookupFailed(str(error)) from error
    if proc.returncode:
        lines = proc.stderr.strip().splitlines()
        raise LookupFailed(lines[-1] if lines else f"{args[0]} exited with {proc.returncode}")
    return proc.stdout.strip()


def git_config(cwd, key):
    try:
        return run(["git", "-C", cwd, "config", "--get", key])
    except LookupFailed:
        return ""


def remote_repos(cwd):
    try:
        urls = run(["git", "-C", cwd, "config", "--get-regexp", r"^remote\..*\.url$"])
    except LookupFailed:
        return []
    return list(dict.fromkeys(re.sub(r"\.git$", "", repo) for repo in re.findall(r"github\.com[:/]([^/\s]+/[^/\s]+)", urls)))


def remote_owners(cwd):
    return {repo.split("/")[0].lower() for repo in remote_repos(cwd)}


def existing_prs(cwd, head):
    """Open PRs T3 could match for this branch, by local or published name, from any remote's owner."""
    branch = head.split(":")[-1] if isinstance(head, str) and head else run(["git", "-C", cwd, "branch", "--show-current"])
    if not branch:
        raise LookupFailed("no current branch")
    remote = git_config(cwd, f"branch.{branch}.remote")
    merge = git_config(cwd, f"branch.{branch}.merge")
    names = {branch}
    if remote not in ("", ".") and merge.startswith("refs/heads/"):
        names.add(merge.removeprefix("refs/heads/"))
    owners = remote_owners(cwd)
    prs = []
    for name in sorted(names):
        lookup = ["gh", "pr", "list", "--head", name, "--state", "open", "--json", "number,url,isDraft,headRepositoryOwner"]
        page = json.loads(run([*lookup, "--limit", str(PR_LIST_LIMIT)], cwd=cwd))
        if len(page) >= PR_LIST_LIMIT:
            raise LookupFailed(f"more than {PR_LIST_LIMIT} open PRs use the head {name}")
        prs += page
    return branch, [pr for pr in prs if not owners or head_owner(pr) in owners]


def head_owner(pr):
    return (pr.get("headRepositoryOwner") or {}).get("login", "").lower()


def check_promotion(repo, number):
    if not isinstance(repo, str) or not VALID_REPO.fullmatch(repo):
        return Deny(f"PR policy: {repo!r} is not an owner/repo on github.com. " + STOP)
    if repo.split("/")[0].lower() not in ALLOWED_OWNERS:
        return Deny(f"PR policy: {repo} is not owned by franky47 or 47ng. Only the human marks an external PR ready. " + STOP)
    try:
        base = json.loads(run(["gh", "api", "--hostname", "github.com", f"repos/{repo}/pulls/{number}"]))["base"]["repo"]["full_name"]
    except (LookupFailed, ValueError, KeyError, TypeError) as error:
        return Deny(f"PR policy: could not verify that {repo}#{number} has an owned base on github.com ({error}). " + STOP)
    if base.lower() != repo.lower():
        return Deny(f"PR policy: GitHub reports the base of {repo}#{number} as {base}. " + STOP)
    return None


# --- tool decisions ----------------------------------------------------------


def decide(event):
    """Returns the kind of PR call, or None when the call is not one, and the outcome."""
    tool = event["tool_name"]
    args = event["tool_input"]
    if not isinstance(args, dict):
        raise TypeError(f"{tool} input is not an object")
    if tool == "Bash":
        return decide_bash(args)
    if match := T3_TOOL.fullmatch(tool):
        kind = f"t3 pull_request_{match.group(1)}"
        if match.group(1) == "create":
            return kind, decide_t3_create(args, event.get("cwd") or os.getcwd())
        return (kind, decide_t3_update(args)) if args.get("ready") is True else (None, None)
    if match := CONNECTOR_TOOL.fullmatch(tool):
        kind = f"connector {match.group(1)}"
        if match.group(1) == "create_pull_request":
            return kind, None if args.get("draft") is True else Rewrite({**args, "draft": True})
        number = args.get("pr_number")
        return kind, check_promotion(args.get("repository_full_name"), number) if type(number) is int else Deny(GH_IMPLICIT)
    return None, None


def decide_bash(args):
    command = args["command"]
    if not isinstance(command, str):
        raise TypeError("Bash command is not a string")
    if "gh" not in command:
        return None, None
    kinds, offsets = [], set()
    for parsed in ShellParser.commands(command):
        kind, found = check_gh(parsed)
        if kind and kind not in kinds:
            kinds.append(kind)
        if isinstance(found, Deny):
            return ", ".join(kinds), found
        if isinstance(found, int):
            offsets.add(found)
    for offset in sorted(offsets, reverse=True):
        command = command[:offset] + " --draft" + command[offset:]
    return ", ".join(kinds) or None, Rewrite({**args, "command": command}) if offsets else None


def decide_t3_create(args, cwd):
    if "environmentId" in args:
        return Deny(OTHER_ENVIRONMENT)
    try:
        branch, prs = existing_prs(cwd, args.get("head"))
    except (LookupFailed, ValueError, TypeError) as error:
        return Deny(
            f"PR policy: could not check whether this branch already has an open PR ({error}),"
            " so pull_request_create might turn a ready PR back into a draft."
            " Fix the cause (for example `gh auth status`), or stop and report."
        )
    for pr in prs:
        if pr.get("isDraft") is False:
            number = pr.get("number")
            return Deny(
                f"PR policy: branch {branch} already has an open, ready PR #{number} ({pr.get('url')})."
                " Calling pull_request_create again would turn it back into a draft."
                f" Work on #{number} with pull_request_read or pull_request_update instead."
            )
    return None if args.get("draft") is True else Rewrite({**args, "draft": True})


def decide_t3_update(args):
    if "environmentId" in args:
        return Deny(OTHER_ENVIRONMENT)
    repo, number = args.get("repository"), args.get("number")
    if not isinstance(repo, str) or type(number) is not int or number < 1:
        return Deny(T3_IMPLICIT)
    return check_promotion(repo, number)


# --- event log ---------------------------------------------------------------

EVENTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT,
    effort TEXT,
    permission_mode TEXT,
    session_id TEXT,
    agent_type TEXT,
    t3_thread TEXT,
    tool TEXT NOT NULL,
    kind TEXT NOT NULL,
    cwd TEXT,
    remotes TEXT,
    input TEXT NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT,
    output TEXT
)
"""


def events_path():
    return pathlib.Path(os.environ.get("PR_POLICY_LOG") or pathlib.Path.home() / ".local/state/pr-policy/events.db")


def claude_transcript(event):
    """A subagent keeps its own transcript beside the session's."""
    path, agent = event.get("transcript_path"), event.get("agent_id")
    if isinstance(path, str) and isinstance(agent, str):
        own = pathlib.Path(path).with_suffix("") / "subagents" / f"agent-{agent.removeprefix('agent-')}.jsonl"
        if own.exists():
            return own
    return path


def claude_model(transcript_path):
    """The model of the latest reply in a Claude Code transcript."""
    try:
        with open(transcript_path, "rb") as transcript:
            transcript.seek(0, os.SEEK_END)
            start = max(0, transcript.tell() - 4_000_000)
            transcript.seek(start)
            lines = transcript.read().decode("utf-8", "replace").splitlines()
    except (OSError, TypeError):
        return None
    for line in reversed(lines[1 if start else 0 :]):
        try:
            model = json.loads(line)["message"]["model"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(model, str) and model != "<synthetic>":
            return model
    return None


def log_event(event, provider, kind, outcome):
    effort = event.get("effort")
    row = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "provider": provider,
        "model": event.get("model") or claude_model(claude_transcript(event)),
        "effort": effort.get("level") if isinstance(effort, dict) else None,
        "permission_mode": event.get("permission_mode"),
        "session_id": event.get("session_id"),
        "agent_type": event.get("agent_type"),
        "t3_thread": os.environ.get("T3CODE_THREAD_ID"),
        "tool": event["tool_name"],
        "kind": kind,
        "cwd": event.get("cwd"),
        "remotes": json.dumps(remote_repos(event["cwd"])) if event.get("cwd") else None,
        "input": json.dumps(event["tool_input"]),
        "decision": "deny" if isinstance(outcome, Deny) else "rewrite" if outcome else "pass",
        "reason": outcome.reason if isinstance(outcome, Deny) else None,
        "output": json.dumps(outcome.tool_input) if isinstance(outcome, Rewrite) else None,
    }
    path = events_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.closing(sqlite3.connect(path, timeout=1)) as db, db:
        db.execute(EVENTS_SCHEMA)
        db.execute(f"INSERT INTO events ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


# --- hook protocol -----------------------------------------------------------


def block(message):
    print(f"pr-policy: {message}. The PR action was blocked: stop and report.", file=sys.stderr)
    sys.exit(2)


def output(outcome, provider):
    if isinstance(outcome, Deny):
        decision = {"permissionDecision": "deny", "permissionDecisionReason": outcome.reason}
    elif provider == "codex":
        decision = {"permissionDecision": "allow", "permissionDecisionReason": "PR policy: draft", "updatedInput": outcome.tool_input}
    else:
        decision = {"updatedInput": outcome.tool_input}
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", **decision}}


def main(argv):
    provider = argv[1] if len(argv) == 2 else ""
    if provider not in ("claude", "codex"):
        block(f"unknown provider {provider!r}")
    try:
        event = json.load(sys.stdin)
        if not isinstance(event, dict):
            raise ValueError("not an object")
    except ValueError as error:
        block(f"cannot read the hook input ({error})")
    try:
        kind, outcome = decide(event)
    except Exception as error:
        if event.get("tool_name") != "Bash" or "gh" in str(event.get("tool_input")):
            block(f"internal error ({error!r})")
        return
    if outcome is not None:
        print(json.dumps(output(outcome, provider)), flush=True)
    if kind:
        try:
            log_event(event, provider, kind, outcome)
        except Exception as error:
            print(f"pr-policy: could not log the event ({error!r})", file=sys.stderr)


if __name__ == "__main__":
    main(sys.argv)

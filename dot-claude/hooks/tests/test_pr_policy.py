"""Behaviour tests for pr-policy.py: hook JSON in, hook JSON out.

Run: uv run --no-project --python 3.13 -m unittest discover -s dot-claude/hooks/tests -p 'test_pr_policy.py'

A fake `gh` on PATH answers PR lookups from a JSON state file and logs its argv.
It never reaches GitHub, so no test can write a real PR.
"""

import json
import os
import pathlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
import unittest

HOOK = pathlib.Path(__file__).resolve().parent.parent / "pr-policy.py"
REPO = HOOK.parents[2]

FAKE_GH = """\
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as log:
    log.write(json.dumps(args) + "\\n")
state = json.load(open(os.environ["FAKE_GH_STATE"]))
if state.get("fail"):
    sys.exit("gh: simulated failure")
if args[:2] == ["pr", "list"]:
    head = args[args.index("--head") + 1]
    print(json.dumps([pr for pr in state.get("prs", []) if pr.get("headRefName", head) == head]))
elif args[:1] == ["api"]:
    base = state.get("pulls", {}).get(args[-1].lower())
    if base is None:
        sys.exit("gh: HTTP 404: Not Found")
    print(json.dumps({"base": {"repo": {"full_name": base}}}))
"""

T3_CREATE = {"claude": "mcp__t3-code__pull_request_create", "codex": "mcp__t3_code__pull_request_create"}
T3_UPDATE = {"claude": "mcp__t3-code__pull_request_update", "codex": "mcp__t3_code__pull_request_update"}
PROVIDERS = ("claude", "codex")
OWNED_PULLS = {"repos/franky47/app/pulls/12": "franky47/app", "repos/47ng/lib/pulls/3": "47ng/lib"}


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


def make_repo(root, name, branch, remotes, **config):
    path = str(root / name)
    git("init", "--quiet", "--initial-branch", branch, path)
    for remote, url in remotes.items():
        git("-C", path, "remote", "add", remote, url)
    for key, value in config.items():
        git("-C", path, "config", key.replace("__", "."), value)
    return path


def pr(number, owner="franky47", draft=False, head=None):
    found = {"number": number, "url": f"https://github.com/x/y/pull/{number}", "isDraft": draft, "headRepositoryOwner": {"login": owner}}
    return found if head is None else {**found, "headRefName": head}


class PrPolicyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = pathlib.Path(tempfile.mkdtemp(prefix="pr-policy-test-"))
        (cls.root / "bin").mkdir()
        fake = cls.root / "bin/gh"
        fake.write_text(f"#!{sys.executable}\n{FAKE_GH}")
        fake.chmod(0o755)
        cls.path = f"{cls.root / 'bin'}{os.pathsep}{os.environ['PATH']}"
        cls.owned = make_repo(cls.root, "owned", "feat/x", {"origin": "git@github.com:franky47/app.git"})
        cls.fork = make_repo(
            cls.root,
            "fork",
            "topic",
            {"origin": "https://github.com/franky47/videorc.git", "upstream": "https://github.com/TheOrcDev/videorc.git"},
            branch__topic__remote="upstream",
            branch__topic__merge="refs/heads/main",
        )
        cls.published = make_repo(
            cls.root,
            "published",
            "topic",
            {"origin": "git@github.com:franky47/app.git"},
            branch__topic__remote="origin",
            branch__topic__merge="refs/heads/published-topic",
        )
        cls.extra_remote = make_repo(
            cls.root, "extra-remote", "topic", {"origin": "https://github.com/acme/app.git", "fork": "https://github.com/franky47/app.git"}
        )
        cls.plain = str(cls.root / "plain")
        os.mkdir(cls.plain)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root)

    def setUp(self):
        self.log = self.root / f"{self.id()}.log"
        self.state = self.root / f"{self.id()}.json"
        self.events_db = self.root / f"{self.id()}.db"
        self.set_gh(pulls=OWNED_PULLS)

    def set_gh(self, prs=(), pulls=None, fail=False):
        self.state.write_text(json.dumps({"prs": list(prs), "pulls": pulls or {}, "fail": fail}))

    def gh_calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def run_hook(self, tool, tool_input, cwd=None, provider="claude", raw=None, event_extra=None, env_extra=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "T3CODE_"))}
        env.update(PATH=self.path, FAKE_GH_LOG=str(self.log), FAKE_GH_STATE=str(self.state), PR_POLICY_LOG=str(self.events_db))
        env.update(env_extra or {})
        event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": cwd or self.owned}
        event.update(event_extra or {})
        proc = subprocess.run(
            [sys.executable, str(HOOK), provider], input=raw or json.dumps(event), capture_output=True, text=True, env=env, timeout=60
        )
        self.proc = proc
        return proc

    def bash(self, command, provider="claude", cwd=None):
        return self.run_hook("Bash", {"command": command}, cwd, provider)

    def decision(self, proc):
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)["hookSpecificOutput"] if proc.stdout else None

    def assertPasses(self, proc):
        self.assertIsNone(self.decision(proc))

    def assertDenies(self, proc, *phrases):
        hook = self.decision(proc)
        self.assertEqual((hook or {}).get("permissionDecision"), "deny", proc.stdout)
        for phrase in phrases:
            self.assertIn(phrase, hook["permissionDecisionReason"])

    def assertRewrites(self, proc, expected, provider="claude"):
        hook = self.decision(proc)
        self.assertEqual((hook or {}).get("updatedInput"), expected, proc.stdout)
        self.assertEqual(hook.get("permissionDecision"), "allow" if provider == "codex" else None)


class T3CreateTest(PrPolicyTest):
    args = {"title": "feat: x", "body": "Why."}

    def create(self, cwd=None, provider="claude", **extra):
        return self.run_hook(T3_CREATE[provider], {**self.args, **extra}, cwd, provider)

    def test_draft_is_forced(self):
        for provider in PROVIDERS:
            for extra in ({}, {"draft": False}):
                with self.subTest(provider=provider, extra=extra):
                    self.assertRewrites(self.create(provider=provider, **extra), {**self.args, "draft": True}, provider)
        self.assertPasses(self.create(draft=True))

    def test_lookup_uses_the_branch_or_head(self):
        self.create()
        self.create(head="other")
        self.assertEqual([c[c.index("--head") + 1] for c in self.gh_calls()], ["feat/x", "other"])

    def test_repeat_create_on_a_ready_pr_is_denied(self):
        self.set_gh(prs=[pr(7)])
        for draft in (None, True):
            with self.subTest(draft=draft):
                self.assertDenies(self.create(**({} if draft is None else {"draft": draft})), "#7", "pull_request_update")
        self.set_gh(prs=[pr(7, draft=True)])
        self.assertRewrites(self.create(), {**self.args, "draft": True})

    def test_fork_lookup_filters_by_owner(self):
        self.set_gh(prs=[pr(9, owner="someone")])
        self.assertRewrites(self.create(cwd=self.fork), {**self.args, "draft": True})
        self.set_gh(prs=[pr(9, owner="Franky47", head="topic")])
        self.assertDenies(self.create(cwd=self.fork), "#9")

    def test_every_remote_owner_counts(self):
        self.set_gh(prs=[pr(6, owner="franky47")])
        self.assertDenies(self.create(cwd=self.extra_remote), "#6")

    def test_local_and_published_names_are_checked(self):
        for head in ("topic", "published-topic"):
            with self.subTest(head=head):
                self.set_gh(prs=[pr(8, head=head)])
                self.assertDenies(self.create(cwd=self.published), "#8")

    def test_unknown_state_is_denied(self):
        self.set_gh(fail=True)
        self.assertDenies(self.create(), "could not check")
        self.set_gh()
        self.assertDenies(self.create(cwd=self.plain), "could not check")
        self.set_gh(prs=[pr(n, owner=f"other{n}") for n in range(100)])
        self.assertDenies(self.create(), "could not check")

    def test_other_environment_is_denied(self):
        self.assertDenies(self.create(draft=True, environmentId="vps"), "environment")


class T3UpdateTest(PrPolicyTest):
    def update(self, provider="claude", cwd=None, **args):
        return self.run_hook(T3_UPDATE[provider], args, cwd, provider)

    def test_owned_base_can_be_marked_ready(self):
        for provider in PROVIDERS:
            with self.subTest(provider=provider):
                self.assertPasses(self.update(provider, repository="franky47/app", number=12, ready=True))
        self.assertPasses(self.update(repository="47NG/Lib", number=3, ready=True))
        self.assertIn(["api", "--hostname", "github.com", "repos/47NG/Lib/pulls/3"], self.gh_calls())

    def test_external_or_spoofed_base_is_denied_without_lookup(self):
        for repository in ("TheOrcDev/videorc", "franky47x/videorc", "xfranky47/app", "franky47/../x", "github.com/franky47/app"):
            with self.subTest(repository=repository):
                self.assertDenies(self.update(repository=repository, number=4, ready=True))
        self.assertDenies(self.update(repository="TheOrcDev/videorc", number=4, ready=True), "stop and report")
        self.assertEqual(self.gh_calls(), [])

    def test_unverified_base_is_denied(self):
        self.assertDenies(self.update(cwd=self.fork, repository="franky47/videorc", number=4, ready=True), "could not verify")
        self.set_gh(pulls={"repos/franky47/old/pulls/5": "TheOrcDev/new"})
        self.assertDenies(self.update(repository="franky47/old", number=5, ready=True), "TheOrcDev/new")
        self.set_gh(fail=True)
        self.assertDenies(self.update(repository="franky47/app", number=12, ready=True), "could not verify")

    def test_implicit_or_remote_identity_is_denied(self):
        self.assertDenies(self.update(ready=True), "stop and report")
        self.assertDenies(self.update(number=12, ready=True), "repository")
        self.assertDenies(self.update(repository="franky47/app", ready=True), "number")
        self.assertDenies(self.update(repository="franky47/app", number=12, ready=True, environmentId="vps"), "environment")

    def test_other_updates_pass(self):
        for args in (
            {"ready": False, "repository": "TheOrcDev/videorc", "number": 1},
            {"title": "x", "body": "y"},
            {"state": "closed", "environmentId": "vps"},
            {"requestReviewers": ["a"], "repository": "TheOrcDev/videorc", "number": 1},
        ):
            with self.subTest(args=args):
                self.assertPasses(self.update(**args))
        self.assertEqual(self.gh_calls(), [])


class GhCreateTest(PrPolicyTest):
    def assertRewritesCommand(self, command, expected):
        for provider in PROVIDERS:
            with self.subTest(provider=provider, command=command):
                self.assertRewrites(self.bash(command, provider), {"command": expected}, provider)

    def test_draft_is_added(self):
        for command in (
            'gh pr create --title "feat: x" --body-file /tmp/b.md',
            'cd "$D" && git push -u origin HEAD && gh pr create --fill 2>&1 | tail -5',
            "GH_REPO=franky47/app gh pr create --fill",
            "/opt/homebrew/bin/gh pr create --fill",
            'gh pr create --title "--draft" --body x',
            "gh pr create -t --draft -b x",
            "gh pr create --body 'use gh pr create --draft' --title x",
            "gh pr new --fill",
            r"git commit -m $'fix: don\'t crash' && gh pr create --fill",
            'git commit -m "fix \\"x\\" it\'s done" && gh pr create --fill',
            "# don't forget\ngh pr create --fill",
            "if gh pr create --fill; then echo ok; fi",
            "time gh pr create --fill",
        ):
            self.assertRewritesCommand(command, re.sub(r"(create|new)", r"\1 --draft", command, count=1))
        self.assertRewritesCommand("gh pr revert 12 --repo franky47/app", "gh pr revert --draft 12 --repo franky47/app")

    def test_bodies_are_not_commands(self):
        heredoc = "cat > /tmp/b.md <<'EOF'\ngh pr create --title fake\ndon't parse me (\nEOF\ngh pr create --title x --body-file /tmp/b.md"
        self.assertRewritesCommand(heredoc, heredoc.replace("create --title x", "create --draft --title x"))
        substituted = "gh pr create --title y --body \"$(cat <<'EOF'\nDon't stop; gh pr create ) && echo \"q\"\nEOF\n)\""
        self.assertRewritesCommand(substituted, substituted.replace("create --title y", "create --draft --title y"))

    def test_only_non_draft_creates_are_rewritten(self):
        self.assertRewritesCommand(
            "gh pr create --draft --fill && gh pr create --repo 47ng/lib --fill",
            "gh pr create --draft --fill && gh pr create --draft --repo 47ng/lib --fill",
        )

    def test_drafts_help_dry_runs_and_web_pass(self):
        for command in (
            "gh pr create --draft --fill",
            "gh pr create -dB main --fill",
            "gh pr create --draft=false --draft --fill",
            "bash -c 'gh pr create --draft --fill'",
            "gh pr create --help",
            "gh help pr create",
            "gh pr create --dry-run --fill",
            "gh pr create --web",
            'gh pr create --draft --title Fix --attach "$shot"',
        ):
            with self.subTest(command=command):
                self.assertPasses(self.bash(command))

    def test_unsafe_creates_are_denied(self):
        for command, phrase in (
            ("gh pr create --draft=false --fill", "--draft"),
            ("gh pr create --dry-run=false --draft=0 --fill", "--draft"),
            ('set -- --draft=false; gh pr create --fill "$@"', "literal"),
            ("bash -c 'gh pr create --fill'", "top-level"),
            ("bash -lc 'gh pr create --fill'", "top-level"),
            ("zsh -c 'gh pr create --fill'", "top-level"),
            ("bash -lc $'true; gh pr create --fill'", "top-level"),
            ("gh pr create -$'d=false' --fill", "--draft"),
            ('echo "$(gh pr create --fill)"', "top-level"),
            ("url=`gh pr create --fill`", "top-level"),
            ('eval "gh pr create --fill"', "top-level"),
            ("gh stack submit --auto --open", "gh stack submit --auto"),
            ("gh stack submit --open=true", "gh stack submit --auto"),
        ):
            with self.subTest(command=command):
                self.assertDenies(self.bash(command), phrase)

    def test_unrelated_commands_pass(self):
        for command in (
            "ls -la",
            "git push -u origin HEAD",
            'printf "%s" "gh pr create"',
            "echo gh pr create",
            "git add -- gh pr create",
            'git commit -m "gh pr create --fill"',
            "gh pr view 12 --json isDraft",
            "gh stack submit --auto",
            "gh stack submit --open=false --remote origin",
            "rg createPullRequest src/",
        ):
            with self.subTest(command=command):
                self.assertPasses(self.bash(command))


class GhReadyTest(PrPolicyTest):
    def test_explicit_owned_base_passes(self):
        for command in (
            "gh pr ready 12 --repo franky47/app",
            "gh pr ready -Rfranky47/app '#12'",
            "gh pr ready --repo=47NG/lib 3",
            "gh pr -R github.com/franky47/app ready 12",
            "gh pr ready https://github.com/franky47/app/pull/12",
            "cd /tmp && gh pr ready 12 --repo franky47/app && gh pr checks 12",
        ):
            for provider in PROVIDERS:
                with self.subTest(command=command, provider=provider):
                    self.assertPasses(self.bash(command, provider))

    def test_implicit_identity_is_denied(self):
        for command in (
            "gh pr ready",
            'cd "$D" && gh pr ready 12',
            "GH_REPO=franky47/app gh pr ready 12",
            "gh pr ready topic --repo franky47/app",
            "bash -c 'gh pr ready 12'",
            'gh pr ready 12 --repo franky47/app "$@"',
            "gh pr ready https://github.com/franky47/app/pull/12 --repo 47ng/lib",
            "gh pr ready https://ghe.example.com/franky47/app/pull/12",
        ):
            with self.subTest(command=command):
                self.assertDenies(self.bash(command), "gh pr ready <number> --repo <owner>/<repo>", "stop and report")

    def test_external_spoofed_or_unverified_bases_are_denied(self):
        for command in (
            "gh pr ready 12 --repo TheOrcDev/videorc",
            "gh pr ready https://github.com/TheOrcDev/videorc/pull/12",
            "gh pr ready 12 --repo franky47x/videorc",
            "gh pr ready 12 --repo ghe.example.com/franky47/app",
            "gh pr ready 12 --repo franky47/app && gh pr ready 4 --repo TheOrcDev/videorc",
            "gh pr ready 4 --repo TheOrcDev/videorc --undo=false",
            "gh pr ready 4 --repo franky47/videorc",
        ):
            with self.subTest(command=command):
                self.assertDenies(self.bash(command), "stop and report")

    def test_undo_and_help_pass(self):
        for command in ("gh pr ready --undo 12", "gh pr ready 4 --undo --repo TheOrcDev/videorc", "gh pr ready --help"):
            with self.subTest(command=command):
                self.assertPasses(self.bash(command))
        self.assertEqual(self.gh_calls(), [])


class GhApiTest(PrPolicyTest):
    def test_pr_writes_are_checked(self):
        for command, phrase in (
            ("gh api graphql -f query='mutation { markPullRequestReadyForReview(input: {pullRequestId: \"x\"}) { clientMutationId } }'", "GraphQL"),
            ("gh api graphql -F query='mutation { createPullRequest(input: {}) { clientMutationId } }'", "GraphQL"),
            ("gh api repos/franky47/app/pulls -f title=x -f head=y -f base=main", "draft=true"),
            ("gh api https://api.github.com/repos/franky47/app/pulls -f title=x", "draft=true"),
            ("gh api https://api.github.com/graphql -f query='mutation { markPullRequestReadyForReview(input: {}) { clientMutationId } }'", "GraphQL"),
            ("gh api -X POST repos/franky47/app/pulls --input pr.json -F draft=true", "gh pr create --draft"),
        ):
            with self.subTest(command=command):
                self.assertDenies(self.bash(command), phrase)

    def test_reads_and_other_writes_pass(self):
        for command in (
            "gh api repos/franky47/app/pulls",
            "gh api repos/franky47/app/pulls --method GET -f state=open",
            "gh api repos/franky47/app/pulls -f title=x -f head=y -f base=main -F draft=true",
            "gh api repos/franky47/app/pulls/12/comments -f body=hi",
            "gh api -X POST repos/franky47/app/pulls --help",
            "gh api graphql -f query='mutation { addComment(input: {}) { clientMutationId } }' -f body='see createPullRequest'",
        ):
            with self.subTest(command=command):
                self.assertPasses(self.bash(command))


class CodexConnectorTest(PrPolicyTest):
    create = "mcp__codex_apps__github_create_pull_request"
    ready = "mcp__codex_apps__github_mark_pull_request_ready_for_review"

    def test_create_is_forced_to_draft(self):
        args = {"repository_full_name": "TheOrcDev/videorc", "title": "x", "head": "franky47:topic", "base": "main"}
        self.assertRewrites(self.run_hook(self.create, args, provider="codex"), {**args, "draft": True}, "codex")
        self.assertPasses(self.run_hook(self.create, {**args, "draft": True}, provider="codex"))

    def test_mark_ready_follows_the_owner_rule(self):
        self.assertPasses(self.run_hook(self.ready, {"repository_full_name": "franky47/app", "pr_number": 12}, provider="codex"))
        self.assertDenies(self.run_hook(self.ready, {"repository_full_name": "TheOrcDev/videorc", "pr_number": 4}, provider="codex"))
        self.assertDenies(self.run_hook(self.ready, {"repository_full_name": "franky47/app"}, provider="codex"), "stop and report")

    def test_shipped_matchers_cover_the_tools(self):
        claude = json.loads((REPO / "dot-claude/settings.json").read_text())["hooks"]["PreToolUse"]
        codex = json.loads((REPO / "dot-codex/hooks.json").read_text())["hooks"]["PreToolUse"]
        for provider, entries in (("claude", claude), ("codex", codex)):
            [(matcher, hook)] = [(e["matcher"], h) for e in entries for h in e["hooks"] if "pr-policy.py" in h["command"]]
            self.assertTrue(hook["command"].endswith(f" {provider}"))
            self.assertEqual(hook["onFailure"], "block")
            for tool in ("Bash", self.create, self.ready, *T3_CREATE.values(), *T3_UPDATE.values()):
                self.assertRegex(tool, matcher)
            self.assertNotRegex("mcp__t3-code__pull_request_merge", matcher)


class FailureTest(PrPolicyTest):
    def test_bad_input_blocks(self):
        for proc in (
            self.run_hook("Bash", {}, raw="{not json"),
            self.run_hook(T3_UPDATE["claude"], ["not", "an", "object"]),
            self.run_hook("Bash", {"command": "ls"}, provider="other"),
        ):
            with self.subTest(stderr=proc.stderr):
                self.assertEqual((proc.returncode, proc.stdout), (2, ""))
                self.assertIn("pr-policy", proc.stderr)

    def test_unmatched_tools_pass(self):
        self.assertPasses(self.run_hook("mcp__t3-code__pull_request_merge", {"expectedHeadSha": "x"}))


class EventLogTest(PrPolicyTest):
    def events(self):
        if not self.events_db.exists():
            return []
        with sqlite3.connect(self.events_db) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute("SELECT * FROM events ORDER BY id")]

    def test_claude_shell_create_is_logged_with_its_context(self):
        transcript = self.root / "transcript.jsonl"
        transcript.write_text(
            json.dumps({"type": "assistant", "message": {"model": "claude-opus-5-5"}}) + "\n"
            + json.dumps({"type": "assistant", "message": {"model": "<synthetic>"}}) + "\n"
            + json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "input": {"model": "sonnet"}}]}}) + "\n"
            + json.dumps({"type": "user", "message": {"content": "x" * 300_000}}) + "\n"
        )
        (self.root / "transcript/subagents").mkdir(parents=True, exist_ok=True)
        (self.root / "transcript/subagents/agent-a1.jsonl").write_text(json.dumps({"type": "assistant", "message": {"model": "claude-sonnet-5-5"}}))
        command = "git push && gh pr create --fill"
        self.run_hook(
            "Bash",
            {"command": command},
            event_extra={"session_id": "s1", "transcript_path": str(transcript), "permission_mode": "bypassPermissions", "effort": {"level": "high"}, "agent_id": "a1", "agent_type": "Explore"},
            env_extra={"T3CODE_THREAD_ID": "thread-1"},
        )
        [event] = self.events()
        self.assertEqual(
            {key: event[key] for key in ("provider", "model", "effort", "permission_mode", "session_id", "agent_type", "t3_thread", "tool", "kind", "cwd", "decision")},
            {
                "provider": "claude",
                "model": "claude-sonnet-5-5",
                "effort": "high",
                "permission_mode": "bypassPermissions",
                "session_id": "s1",
                "agent_type": "Explore",
                "t3_thread": "thread-1",
                "tool": "Bash",
                "kind": "gh pr create",
                "cwd": self.owned,
                "decision": "rewrite",
            },
        )
        self.assertEqual(json.loads(event["remotes"]), ["franky47/app"])
        self.assertEqual(json.loads(event["input"]), {"command": command})
        self.assertEqual(json.loads(event["output"]), {"command": "git push && gh pr create --draft --fill"})
        self.assertRegex(event["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.run_hook("Bash", {"command": command}, event_extra={"transcript_path": str(transcript)})
        self.assertEqual(self.events()[-1]["model"], "claude-opus-5-5")

    def test_codex_denial_is_logged_with_its_reason(self):
        self.run_hook(
            "Bash", {"command": "gh pr ready 4 --repo TheOrcDev/videorc"}, cwd=self.fork, provider="codex", event_extra={"model": "gpt-6.2-sol", "turn_id": "t1"}
        )
        [event] = self.events()
        self.assertEqual((event["provider"], event["model"], event["kind"], event["decision"]), ("codex", "gpt-6.2-sol", "gh pr ready", "deny"))
        self.assertIn("TheOrcDev/videorc", event["reason"])
        self.assertEqual(json.loads(event["remotes"]), ["franky47/videorc", "TheOrcDev/videorc"])

    def test_allowed_pr_calls_are_logged(self):
        self.bash("gh pr create --draft --fill && gh pr ready 12 --repo franky47/app")
        self.run_hook(T3_CREATE["claude"], {"title": "x", "body": "y", "draft": True})
        self.bash("gh stack submit --auto")
        self.assertEqual(
            [(e["kind"], e["decision"], e["output"]) for e in self.events()],
            [("gh pr create, gh pr ready", "pass", None), ("t3 pull_request_create", "pass", None), ("gh stack submit", "pass", None)],
        )

    def test_other_calls_are_not_logged(self):
        for command in ("ls", "gh pr view 12", "gh api repos/franky47/app/pulls/12", "gh pr ready --help", "echo gh pr create"):
            self.bash(command)
        self.run_hook(T3_UPDATE["claude"], {"repository": "franky47/app", "number": 12, "title": "x"})
        self.assertEqual(self.events(), [])

    def test_log_failure_keeps_the_decision(self):
        self.events_db = self.root / "not-a-dir"
        self.events_db.write_text("")
        self.events_db = self.events_db / "events.db"
        self.assertRewritesCommand("gh pr create --fill", "gh pr create --draft --fill")

    def assertRewritesCommand(self, command, expected):
        self.assertRewrites(self.bash(command), {"command": expected})


if __name__ == "__main__":
    unittest.main()

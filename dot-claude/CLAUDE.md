## How to address me

Use ASD-STE100 Simplified Technical English.

1. Never use a metaphor, simile or other figure of speech which you are used to seeing in print.
2. Never use a long word where a short one will do.
3. If it is possible to cut a word out, always cut it out.
4. Never use the passive where you can use the active.
5. Never use a foreign phrase, a scientific word or a jargon word if you can think of an everyday English equivalent.
6. Break any of these rules sooner than say anything outright barbarous.
   Review every `/prose` output against these rules before delivering.

## General coding guidelines

- Philosophy: KISS + SOLID + TDD + YAGNI
- Comments are brittle and leak abstractions. Write self-documenting code instead.
- If multi-line comments are needed, split lines semantically,
  don't try and maximise the line width.
- After implementation, run the loop reviewer from `model-routing` on changes. Fix the real issues, then re-run. Loop until clean. Skip this if your brief says someone else reviews your work. When you brief an agent whose work you will review, say so in the brief.

## Subagents

- Before you spawn an implementer or reviewer (subagent or delegate), load the `model-routing` skill to pick its model, effort and plan.

## Visuals

- When running in T3 Code (the `mcp__t3-code__html_preview` tool is listed; load it with ToolSearch if deferred), show HTML visuals with it.

## Git

- Never add a Co-Authored-By line for Claude when creating Git commits. Do not add Claude as a co-author.
- Don't commit mid-work. Commit only when asked to — group related changes into logical commits.
- Always use conventional commit titles with the outcome (`fix: memory leak`, `chore: improve build system`).
- Explain **why** something was done in a short commit message body (1-2 sentences, max 100 char per line), never _what_ was done (it's in the diff).
- Never commit generated artifacts (plans, reports, analyses, summaries) — only commit source code changes. Exclude non-code files unless explicitly asked.
- When opening PRs:
  1. Use a short body (unwrapped lines), using the prose skill, explaining **why** the changes are made. Closing keywords at the end.
  2. Never add "by Claude Code" attribution
  3. Always open in draft state, even on my own repos.
     Write the body to a scratch file and pass `--body-file`.
  4. Once opened, monitor CI
  5. When CI is green, run a flight of review sub-agents from the pr toolkit on the PR changes
  6. Mark a PR ready only when its base (destination) repo belongs to franky47 or 47ng.
     Name it explicitly: `gh pr ready <number> --repo <owner>/<repo>`,
     or T3 `pull_request_update` with `repository`, `number` and `ready: true`.
     For any other base, keep reviewing and fixing until CI is green, then stop and report.
     I mark external PRs ready myself.
- Never merge PRs yourself (nor propose to do so): that's my job.
- Never amend commits, unless asked.

## Python

- Always use `uv` for everything Python-related (e.g. `uv run`, `uv pip install`). Never use raw `python3` or `pip` directly.

## TypeScript

- Use the `typescript-advanced-types` skill for any TypeScript task.
- Never make your own type definitions for external libraries, install `@types` packages instead. If they don't exist, look for alternatives. Always prefer type-safe libraries.

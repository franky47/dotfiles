---
name: model-routing
description: Pick the model for each subagent or delegate, and balance usage across the Claude, Codex and Copilot plans. Use before you spawn an implementer or reviewer.
---

# Model routing

| Name | ID | Plan |
| --- | --- | --- |
| Opus | `claude-opus-5-5` | Claude |
| Fable | `claude-fable-5-2` | Claude, plus its own Fable limit |
| Sol | `gpt-6.2-sol` | Codex |
| Astra | `gpt-6.3-astra` | Codex |
| Copilot Sonnet | `github-copilot/claude-sonnet-5.5` | Copilot, last resort |
| Copilot Terra | `github-copilot/gpt-6.1-terra` | Copilot, last resort |

!`~/.claude/skills/openusage/scripts/usage.sh || true`

No usage lines above, or a new round: run `~/.claude/skills/openusage/scripts/usage.sh`.

| Seat | Model, effort high | Fallback |
| --- | --- | --- |
| Implementer | Opus | Astra |
| Implementer for performance, maths, design | Astra | Fable, then Opus |
| Loop reviewer, every change until clean | Sol | Opus |
| PR toolkit reviewers | Opus | none |
| Final round, once: whenever a Claude or Codex line shows 5 or more unused points, and on complex or risky work | Fable + Astra | Opus takes the implementer's seat |

In Claude Code, Opus and Fable: a **foreground** `Agent` with the lowercase name as `model` and `run_in_background: false`.
From Codex, Opus and Fable: `delegate_task` on provider `claudeAgent` with the ID.
Codex models: `delegate_task` on provider `codex` with the ID, or a native subagent from Codex; from Claude Code without `delegate_task`, take the Claude fallback.
In T3, **background** work also goes through `delegate_task`.
Sol at xhigh overthinks and adds noise.

## Usage

- **Reviewers follow headroom**: when Claude or Codex is over its pace line, swap to the other one if it is under its line.
- **Implementers stick**: past the pace line is fine; fall back only when the plan is spent or at the user's cap.
- **Use it up**: unused points are lost at the use-by time. Read each Claude or Codex line on its own: if it shows 5 or more unused points, spend them on that plan: more effort, more Fable (Claude) or Astra (Codex).
- **Fable spends both Claude lines**: each point of its own Fable limit also takes 0.5 points of the Claude weekly limit. When the Claude weekly limit is spent, Fable is spent too, so Fable never stands in for a spent Opus.
- Stale or missing usage: no swaps.
- The prompt wins: a model, effort or cap it names holds for the session.
- Report each swap and the usage line behind it.

## Copilot: last resort

Copilot has a monthly quota of AI credits (the `copilot/premiumCredits` usage line).
Pace lines and unused points never move work to Copilot.

Use it only when every model in a seat's row is spent.
The seat's first model then goes to its Copilot match: Copilot Sonnet for a Claude model, Copilot Terra for a Codex model.
If the final round's models are spent, skip it.
PR toolkit reviewers are Claude Code plugin agents, and OpenCode cannot run them: skip them and tell the user.
Copilot spent, or no `delegate_task` or `opencode` provider: stop and ask the user.

Copilot models: `delegate_task` on provider `opencode` with the ID, never `Agent`. Set effort with the `variant` option.

## Sol and Astra

They scope-creep: brief a Codex implementer to change only what the task needs.
Sol and Astra find fault with anything they are asked to review. Astra digs deeper and finds more real defects, but both add noise. You, the orchestrator, are the **filter**: cut the noise and act only on defects a real user would hit.

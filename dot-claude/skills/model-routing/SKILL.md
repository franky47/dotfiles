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
| Sonnet | `github-copilot/claude-sonnet-5.5` | Copilot, last resort |
| Terra | `github-copilot/gpt-6.1-terra` | Copilot, last resort |

!`~/.claude/skills/openusage/scripts/usage.sh || true`

| Seat | Model, effort high | Fallback |
| --- | --- | --- |
| Implementer | Opus | Astra |
| Implementer for performance, maths, design | Astra | Fable, then Opus |
| Loop reviewer, every change until clean | Sol | Opus |
| PR toolkit reviewers | Opus | none |
| Final round, once, on complex or risky work | Fable + Astra | Opus takes the implementer's seat |

Claude models: a **foreground** `Agent` with the lowercase name as `model` and `run_in_background: false`.
Codex models: `delegate_task` on provider `codex` with the ID; without it, take the Claude fallback.
In T3, **background** work also goes through `delegate_task`.
Sol at xhigh overthinks and adds noise.

## Usage

- **Reviewers follow headroom**: when a plan is over its pace line, swap to the plan under it. Re-read usage before each round.
- **Implementers stick**: past the pace line is fine; fall back only when the plan is spent or at the user's cap.
- **Spare quota** near a reset is an opportunity for deeper work and thinking: more Fable and Astra, more effort, a final round on more changes.
- Stale or missing usage: no swaps.
- The prompt wins: a model, effort or cap it names holds for the session.
- Report each swap and the usage line behind it.

## Copilot: last resort

Copilot bills tokens against a monthly quota, so it holds no seat of its own.

Use it only when a seat's model and its fallback are both spent:
Sonnet then replaces a Claude model (Opus or Fable), and Terra replaces a Codex model.
PR toolkit reviewers live in Claude Code, so Sonnet cannot take them: skip them and tell the user.
Copilot spent too: stop and ask the user.

Copilot models: `delegate_task` on provider `opencode` with the ID; set effort through the `variant` option.

## Sol and Astra

They scope-creep: brief a Codex implementer to change only what the task needs.
Sol finds fault with anything it is asked to review. You, the orchestrator, are the **filter**: cut its noise and act only on defects a real user would hit.

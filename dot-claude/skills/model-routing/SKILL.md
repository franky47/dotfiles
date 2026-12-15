---
name: model-routing
description: Pick the model for each subagent or delegate, and balance usage across the Claude and Codex plans. Use before you spawn an implementer or reviewer.
---

# Model routing

!`~/.claude/skills/openusage/scripts/usage.sh || true`

| Seat | Model, effort high | Fallback |
| --- | --- | --- |
| Implementer | Opus | Astra |
| Implementer for performance, maths, design | Astra | Fable, then Opus |
| Loop reviewer, every change until clean | Sol | Opus |
| PR toolkit reviewers | Opus | none |
| Final round, once, on complex or risky work | Fable + Astra | Opus takes the implementer's seat |

Claude: Opus `claude-opus-5-5`, Fable `claude-fable-5-2`, as a **foreground** `Agent` (`run_in_background: false`).
Codex: Sol `gpt-6.2-sol`, Astra `gpt-6.3-astra`, via `delegate_task` on provider `codex`; without it, take the Claude fallback.
**Background** work also goes through `delegate_task`.
Sol at xhigh overthinks and adds noise.

## Usage

- **Reviewers follow headroom**: when a plan is over its pace line, swap to the plan under it. Re-read usage before each round.
- **Implementers stick**: past the pace line is fine; fall back only when the plan is spent or at the user's cap.
- **Spare quota** near a reset is an opportunity for deeper work and thinking: more Fable and Astra, more effort, a final round on more changes.
- Stale or missing usage: no swaps.
- The prompt wins: a model, effort or cap it names holds for the session.
- Report each swap and the usage line behind it.

## Sol and Astra

They scope-creep: brief a Codex implementer to change only what the task needs.
Sol finds fault with anything it is asked to review. You, Opus, are the **filter**: cut its noise and act only on defects a real user would hit.

# Explicit Ralph missions

Run from an isolated checkout after reviewing the project rules in AGENTS.md
(the protected mission constitution), native CLI login, actual permissions,
local configuration, approved paths and synthetic Python gates. No production
access, hooks, nested launches, releases or automatic approval. Keep the
existing native launcher for work inside a session.

Use the same verified installation prerequisites as the native launcher.
From the repository root inspect the central runner options with
`bash scripts/check-framework-pilot.sh --ralph --help`. Follow the two-cycle example in
the pinned framework's `docs/RALPH.md`. Replace its Python invocation with
`bash scripts/check-framework-pilot.sh --ralph`. This launcher supplies the root,
the six local procedures under `docs/ralph/skills` and protected AGENTS.md.
Omit the example’s `--protect .specify/memory/constitution.md` when that file
is absent. Protect any additional constitution separately.

Pass `--ralph-cli "$(command -v codex)"` after reviewing the executable.
Codex is the default. To switch before starting, explicitly pair
`--ralph-provider copilot` or `--ralph-provider claude` with that CLI's
reviewed absolute path. There is no automatic fallback. For a managed proxy
review the route and CA paths before adding `--ralph-host-network-settings`.

Supply a protected `--ralph-mission`, separate outer `--tasks`, one
`--cycle T001=specs/001-example` per milestone and reviewed `--gate` JSON
with existing editable targets and protected acceptance checks. Prepare
spec.md, plan.md, tasks.md and review.md in each distinct feature directory.
Use unique `--state` and `--handover` paths under .specify/ralph/.
Set bounded runtime and iterations. Supply `--authorize` and
`--permissions-reviewed` only after actual approval and review.

Each pass starts a fresh CLI conversation with the compact handover and the
existing working tree. Inspect changes after any interruption before resuming.
Require completed gates, project tests and independent review before merge.
To roll back, stop the coordinator and revert the tooling PR. Review any
partial mission edits separately.

Run `python3 -IB scripts/test-ralph.py` with the same installation prerequisites
to check all three adapters and rejection of missing authorization using local
CLI substitutes. No model access is exercised. Include each target via
`--context` and each Python gate via `--protect`.

## Assigned issues

Follow the [ADF assignment procedure](../../.agents/skills/adf/SKILL.md#assigned-github-issues).
No watcher runs when an issue is created. For an explicitly assigned feature
prepare the spec, plan, tasks and coverage review once. Use a single exact
line `Issue: owner/repo#42` in spec.md with the verified repository and issue.
The example identity below is a placeholder. Use the private source setup
above and supply the actual approved gates, targets and CLI path.

```bash
bash scripts/check-framework-pilot.sh --ralph --ralph-cli "$(command -v codex)" \
  --issue 'owner/repo#42' --tasks specs/042-feature/tasks.md \
  --context src/example.py --protect tests/check.py \
  --gate '{"name":"example","argv":["@python","tests/check.py"],"protected_paths":["tests/check.py"],"task_ids":["T001"],"target_paths":["src/example.py"],"acceptance_paths":["specs/042-feature/spec.md"]}' \
  --state .specify/ralph/042/state.json --handover .specify/ralph/042/handover.json
```

This example intentionally stops before dispatch until the authorized
operator adds both `--authorize` and `--permissions-reviewed` after review.
Cover every task with gates. Omit `--cycle` and `--ralph-mission`.
Each fresh session implements one ready task. The runner protects sibling
spec.md and plan.md and owns tasks.md. Use a reviewed `--max-iterations`
between 1 and 32 (default 3) within the actual budget. Stop for unresolved
decisions and replan changed requirements. Keep review and merge separate.

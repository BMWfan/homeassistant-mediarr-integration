# Mediarr Sensor

For implementation tasks use the [shared ADF skill](.agents/skills/adf/SKILL.md)
and the pinned native session launcher. Apply the same checks to every coding
agent. Record any unavailable native steps and retain all project gates.

## Agentic development

Follow the [framework instructions](.github/copilot-instructions.md) and
[project guide](docs/AGENTIC-DEVELOPMENT.md). Work on an isolated branch,
open a draft PR and record acceptance criteria, verification and independent
review there. Merge, publication and deployment each require explicit owner
approval. Keep CI and release workflows unchanged unless explicitly in scope.

## Testing and compatibility

Run Python tests with the Home Assistant dependencies pinned by
`.github/workflows/metadata-tests.yml`; do not change CI or release workflows
outside the approved scope. The current test command is:

```sh
docker run --rm --entrypoint python \
  -v "$PWD:/work:ro" -w /work \
  ghcr.io/home-assistant/home-assistant@sha256:6785d1eca68747a524c156faae1b139ed415c07357386ae6fe17291986e59e82 \
  scripts/test-ha.py
```

Tests and examples must use synthetic fixtures and mock transports, never real
services or credentials. Do not commit credentials, tokens, HA runtime data
(including `.storage`), or runtime artifacts; keep secrets in Home Assistant's
secret handling and out of logs and PR evidence.

Preserve backward compatibility with mediarr-card: keep existing documented
sensor fields, services, and response contracts working. For intentional
contract changes, document them, test old-card behavior, and coordinate the
paired card change before claiming compatibility.

## Release policy

Publish HACS developer prereleases from working branches first (prerelease=true,
make_latest=false). Never merge to main or publish stable updates before the user
has tested the developer version and explicitly approved. Preserve existing tags.
Do not expose credentials, TMDB account tokens or HA runtime storage in artifacts.

Do not publish any prerelease until the user has explicitly approved it.
Prerelease approval does not approve merging to `main` or publishing a stable
release; each requires explicit user approval after testing.

## Process-only change exception (owner-approved, 2026-11-18)

Changes exclusively to development methodology, agent instructions, internal documentation, or development-only tooling may merge **without a developer prerelease** if they do not modify runtime or shipped artifacts, dependencies, configuration, CI/release workflows, or deployment behavior. Classify based on the complete diff, not the PR label. Applicable repository instructions, independent AI review, passing relevant CI and explicit owner merge approval remain mandatory. Functional or release-affecting changes retain the prerelease-first policy. This exception never authorizes an automatic release, bypass of branch protection, or deployment. If a push-to-default-branch workflow could publish a release, verify and prevent that side effect before merging; otherwise keep the PR open.

## Ralph missions

For an explicit issue implementation request, the top-level coordinator
must launch the [verified runner](docs/ralph/README.md#assigned-issues)
when the ADF procedure selects Ralph and all checks permit it. Other missions
require a separately authorized operator launch outside the coding session.
Codex is the default. Workers never launch agents. Preserve all project
review, publication and release boundaries.

## Explicit issue assignments

For “Bearbeite Issue #42” or equivalent implementation requests, select the
route using [the shared ADF skill](.agents/skills/adf/SKILL.md#assigned-github-issues).
Issue creation alone is passive. See [the issue procedure](docs/ralph/README.md#assigned-issues).

## Dependabot updates (owner-approved, 2026-12-30)

The owner authorized unattended merges of Dependabot pull requests. This is the
only exception to the merge approval rules in this file, and such a merge needs
no developer prerelease. All of these conditions must hold:

- `dependabot[bot]` opened the pull request, and its branch holds only
  Dependabot's commits and merges of the default branch.
- It is a patch or minor update. Judge an image digest by the version behind it.
- Every check on the current head finished without a failure, and at least one
  successful check exercises the changed files. A skipped check proves nothing.
- The old version is not pinned on purpose, for example by a recorded
  measurement, a test or a documented runtime version.
- The merge cannot publish a release or start a deployment.

Merge exactly the checked head commit. Anything else, and every major update,
goes to the owner with a recommendation. Releases and deployments always keep
their separate approval.

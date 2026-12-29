# AGENTS.md

<!-- dev-notes:begin v1.7.0 -->
## Dev notes (plan, read, finalize, execute, review)
This repo follows dev-notes v1.7.0: https://github.com/raysalem/dev-notes/blob/v1.7.0/STANDARD.md. Nothing of the standard is copied here; read it there or in a local clone of that repo. The seven steps:
1. Plan (draft). Read this file, the open pull requests, and the Decisions and Gotchas in docs/DETAILS.md. Before you open any code, push a work branch and open a DRAFT pull request from .github/pull_request_template.md: its description is the draft plan (one PR per task).
2. Read the code the draft names, through the language server (text search where none runs). Code is the truth: where a doc disagrees with it, note it in the plan and fix the doc in step 5.
3. Finalize the plan in the PR description: real files and symbols, subtasks, and the agent that owns each. A design change waits for the owner's OK. No code edits before the plan is final.
4. Execute, on the PR's branch or in a worktree.
5. Update the docs in the same change: decisions and gotchas in docs/DETAILS.md; bugs and their debug record in GitHub Issues (template .github/ISSUE_TEMPLATE/bug.md); the plan's status in the PR description.
6. Review. A reviewer that did not write the change reviews each subtask before it is marked done, and the whole change before the PR is marked ready. Verdicts go in the PR description.
7. Iterate. Update the plan first, then the code; repeat 4 to 6 until the review passes. Then run the check from a dev-notes clone: `python path/to/dev-notes/tools/check.py --repo . --base origin/main`.

No GitHub remote: plans go in docs/plans/ and bugs in docs/ISSUES.md instead.

Handing work to a person: bump the version id (name-X.Y.Z-sha), read it off the running build and quote it first; run every test a machine can run, GUI included; the person gets at most three judgment calls. Review reports and PR texts open with a flow diagram.

Lessons paid for in real sessions, https://github.com/raysalem/dev-notes/blob/v1.7.0/guides/LESSONS.md: read part 1 before planning a feature, part 2 before any hand-off.

A draft PR on a work branch is allowed from step 1. Marking it ready, merging, and pushing to shared branches wait until the owner has tested and says so.
<!-- dev-notes:end -->

## Brief
astro-rig drives a GoTo telescope mount and a camera from one program: site and time, plate-solve alignment, a fast sky check that maps clear versus blocked sky, object GoTo, and imaging sequences with a live stack.
It is for one observer at the scope, using a laptop or phone browser; the first pass targets a Celestron NexStar SE (WiFi module) with a Sony A7R IV, then any mount and camera that meet the minimum in docs/DETAILS.md.
A Python server owns the devices through adapters (mount, camera, solver, stacker); a browser UI talks to it over HTTP.

| Part | Folder | Job |
|---|---|---|
| Package | `astro_rig/` | server, adapters, pointing model, sky check |
| Spikes | `spikes/` | throwaway hardware probes (Phase 0); never imported by the package |
| Tests | `tests/` | pytest; hardware tests marked `hw` and skipped without devices |
| Docs | `docs/` | DETAILS (architecture, decisions, gotchas), CAMERAS (support, minimum requirements), EXPOSURE (mount accuracy, exposure, quality), ISSUES, plans/ |

## Commands
Run from the repo root. Python 3.12, uv.

| Do | Command |
|---|---|
| Install | `uv sync` |
| Version | `uv run astro-rig --version` |
| Test | `uv run pytest -q` (hardware tests: `uv run pytest -q -m hw`) |
| Lint / type check | none configured yet |
| dev-notes check | `python ../dev-notes/tools/check.py --repo .` (clone https://github.com/raysalem/dev-notes beside this repo) |

## Repo-specific rules
- Keep the repo public-safe: no personal paths, hostnames, private IPs (the mount module's fixed 1.2.3.4 is a product default, allowed), home coordinates or names in code, docs, tests or commits. Site coordinates come from the user at run time, never from the repo.
- If `dev-notes-private/` exists, read its README.md and NOTES.md before anything else: they hold the owner's working rules, the machine setup and the hand-off route. It is git-ignored; never commit it.
- Version id is `astro-rig-X.Y.Z-sha` (`+` after the sha = uncommitted changes), the same in `--version`, the UI header and every hand-off. Bump the number for every hand-off (X breaking, Y feature, Z fix). The number lives in `pyproject.toml` only.
- Never send a motion command without a stop path: every mount move has a timeout and a Ctrl+C / UI stop that sends a stop to both axes. Never slew below the configured altitude floor.
- Device adapters are the only code that talks to hardware. Everything else is tested against the simulator adapters.
- Debugging follows 7 steps, visibly: triage; narrow with a delta (last good vs first bad, with run evidence); document in a GitHub issue on the project's private GitHub repo (docs/ISSUES.md only lists them); hypotheses; test each; review other scenarios; verify.
- Reviews and PR texts start with a flow diagram of the change.
- No push, merge or PR until the owner has tested and says so.

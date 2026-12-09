---
name: push
description: Push the main branch and see it through green — verify a clean tree, upgrade deps and the pinned Docker images and run ruff, mypy and pytest locally, push, wait for the GitHub Actions "Unit-tests" workflow and fix any failures, then review SonarCloud issues on the new code and fix them. Does not deploy; that is /deploy. Use when the user says "push", "/push", or asks to push and make sure CI/Sonar are clean.
allowed-tools: Bash(uv *) Bash(gh run *) Bash(gh api *) Bash(git *) Bash(python3 .claude/skills/push/*) Bash(docker build *)
disable-model-invocation: true
---

# push

Push `main` and drive it to a fully green state: CI passing and no new SonarCloud issues. Work through the steps
in order; stop and report if a step can't be completed. This skill does not deploy: the HuggingFace Space is
updated only by `/deploy`.

## 1. Verify a clean working tree

```bash
git status --porcelain
git rev-parse --abbrev-ref HEAD
```

- If `git status` prints **anything**, stop. Do not push. Report the uncommitted files and ask whether to commit
  them (and how). Apart from the dependency upgrade in step 2, never commit on the user's behalf unless they
  explicitly ask.
- If the branch is not `main`, stop and ask the user before pushing.

## 2. Upgrade dependencies and run checks locally

Run the same checks as CI (`.github/workflows/unit-tests.yml`) so failures are caught before pushing:

```bash
uv lock --upgrade && uv sync
python3 .claude/skills/push/docker_pins.py
uv run ruff check src tests .claude/skills
uv run mypy
uv run pytest
```

`docker_pins.py` updates the images pinned in the `Dockerfile`: the newest Python slim image of the same minor
version (tag and digest) and the latest uv. It exits 0 when they are up to date, 1 when it changed the `Dockerfile`
(it prints the old and new pins), 2 when a lookup failed: then report it and go on with the old pins.

- If the `Dockerfile` changed, also build the image, which the other checks don't cover:
  `docker build -q -t anki-addons-catalog .`. If the build fails, stop: restore the `Dockerfile`
  (`git checkout Dockerfile`), report the failure and ask how to go on.
- If `uv lock --upgrade` or `docker_pins.py` changed `uv.lock` or the `Dockerfile` and the checks pass, commit them
  without asking, as their own commit `Upgrade dependencies` (only those two files). CI runs `uv sync --locked` and
  fails on a stale lock.
- `uv lock --upgrade` keeps `anki-addons-mcp`: `pyproject.toml` pins it to an exact version, since a new version of
  the MCP server can change its tools, its data and the dataset version, and the app has to be adapted to it.
  Upgrade it with `/update-mcp`.
- If ruff, mypy or pytest **fails**, stop. Do not push. Fix the failures in the working tree, re-run the checks
  until green, and ask before committing the fix.

## 3. Push the main branch

`--follow-tags` also pushes the annotated release tags that `/release` created on the pushed commits:

```bash
git push --follow-tags origin main
```

If the push is rejected (e.g. remote is ahead), a force-push is allowed only when the user has explicitly asked for
it (e.g. "force push", "/push force"). Then use `git push --follow-tags --force-with-lease origin main`, never bare `--force`.
If the push is rejected and the user hasn't asked to force, stop and report the rejection.

## 4. Wait for GitHub Actions and check success

The push triggers the **Unit-tests** workflow (TruffleHog → Ruff → Mypy → PyTest → SonarCloud Scan). Watch the
run for the pushed commit to completion, with a Bash timeout of 600000 ms (if the timeout hits first, run the
script again: it finds the same run):

```bash
python3 .claude/skills/push/wait_ci.py "$(git rev-parse HEAD)"
```

It prints the run id and URL, waits for the run to appear and to finish, and exits 0 when the run passed, non-zero
when it failed and 2 when no run appeared.

If it **fails**, read the failing job with `gh run view <run-id> --log-failed`. Diagnose the failure (failing
test, ruff or mypy error, TruffleHog secret finding, stale lock, ...), fix it in the working tree, commit it as a
new commit (not `--amend`, never `--no-verify`), push again and repeat this step until the run is green. Report
what failed and what you changed.

## 5. Review SonarCloud and fix

The scan publishes to SonarCloud (project `Aleks-Ya_anki-addons-catalog`, org `aleks-ya`). The workflow does not
wait for the quality gate, so a green run does not mean Sonar is clean. After CI is green, read the report, with a
Bash timeout of 660000 ms:

```bash
python3 .claude/skills/push/sonar.py "$(git rev-parse HEAD)"
```

The script waits until SonarCloud has analyzed the pushed commit on `main` (about a minute after the run), then
prints the quality gate (with any failed conditions) and one line per open issue and hotspot to review, newest first:
`<created> <severity or hotspot> <rule> <file>:<line> <message>`. It exits 0 when the gate passes and nothing is open,
1 otherwise, and 2 when the analysis doesn't appear.

Focus on issues and hotspots in the code just pushed (a recent created date, or files in the diff). For each:

- Read the rule, file, line and message, and fix the underlying code; don't just silence it.
- Suppress inline (`# NOSONAR` with a short reason) only for a genuine false positive, and say so. No local token
  can mark issues "Won't Fix" through the API, so the inline comment is what records the decision.
- If it's unclear whether to fix or ignore an issue, ask the user.
- Re-run the local checks before pushing a fix, then loop back through steps 4–5 until CI is green and the new
  code has no open issues.

If the script exits 2 or the API returns nothing usable, point the user to
https://sonarcloud.io/project/issues?id=Aleks-Ya_anki-addons-catalog&branch=main&resolved=false

## Done

Report the pushed commit SHA, the CI result (first try, or what was fixed), the Sonar status (quality gate, and
clean or what was fixed/suppressed), and the run URL. End with: "Deploy with `/deploy`."

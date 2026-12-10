---
name: deploy
description: Deploy any version of main to the production HuggingFace Space or the private staging Space and see it running — ask which environment to deploy to (unless the argument `production` or `staging` names it), suggest the development heads (local and pushed) and the latest release, ask which one to deploy, push it without running CI or local checks to the Space's remote, wait for the Space to rebuild on that commit, and smoke-test the live site. Use when the user says "deploy", "/deploy", "/deploy staging", or asks to update/redeploy the HuggingFace Space.
allowed-tools: Bash(git *) Bash(uv *)
disable-model-invocation: true
---

# deploy

Deploy a version of `main` to the host (today a HuggingFace Space, README-DEV.md → "Deploy")
and verify that the host runs the deployed commit. The user picks the version: usually the development head of `main`
(local or on GitHub) or the latest release (the commit `/release` made before switching to the next `.dev0` version),
but any commit can be deployed, pushed to GitHub or not. It deploys commits only: when step 1 finds uncommitted
changes, it asks whether to commit them first. Apart from that, it does not commit or fix code itself.
It runs no CI or local checks (lint, types, tests) before deploying: it just deploys the chosen commit.
Work through the steps in order; stop and report if a step can't be completed.

If the argument is `production` or `staging`, that is the target. Otherwise, before step 1, use AskUserQuestion to
ask which environment to deploy to, with the options `Production` (the public site) and `Staging` (the private test
site). Don't mark a default. Use `production` or `staging` as `ENV` in every step. The scripts take `ENV` and know the
rest from `.claude/skills/deploy/target.py`: the site, the host, the headers a request to the private staging site
needs, and the admin password in `.env`. Run them from the repository root.

| | Production | Staging |
|---|---|---|
| Site | `https://ya-alex-anki-addons-catalog.hf.space` | `https://ya-alex-anki-addons-catalog-staging.hf.space` |
| Custom domain | `https://www.anki-addons-catalog.com` | none |
| Visibility | public | private |

The scripts work on any host: what depends on it is in one module per host behind `host.py` (`hf.py` for
HuggingFace). What is special about HF is in [On HuggingFace](#on-huggingface) at the end.

## 1. Preconditions

```bash
uv run python .claude/skills/deploy/preconditions.py <ENV>
```

The script prints one `PASS` or `FAIL` line per check: the host's checks (on HF: `remote`, the Space's git remote
exists) and `committed` (nothing is uncommitted, else the files).

- Exit 0: continue with step 2.
- Exit 1: a check of the host failed. Stop and point the user to what the script prints (on HF: the
  `git remote add` command) and to README-DEV.md → "On HuggingFace".
- Exit 2: there are uncommitted changes, and only commits can be deployed. Stop and use AskUserQuestion, with the
  files in the question, e.g. "These changes are not committed and would not be deployed: M src/app.py. Commit them
  first?". Options, with no default:
  - `Commit and deploy`: stage the tracked changes (`git add -u`; add untracked `??` files only if the user names
    them) and commit them on the current branch, with a message written from the diff in the style of the
    repository's commits (a short imperative subject, a body that says what changed and why). Run the script again;
    it must exit 0. In step 2 the new commit is the `local` candidate on `main`; on another branch, offer `HEAD` as
    well. Run no checks and don't push to GitHub (`/push` does that).
  - `Deploy without them`: continue with step 2. The changes are not deployed.
  - `Stop`: stop.

## 2. Pick the version to deploy

```bash
uv run python .claude/skills/deploy/candidates.py <ENV>
```

The script fetches `origin` and the host first. It prints `<name>: <sha> <version> <pushed|tagged|unpushed>` for
`local` (the tip of the local `main`), `dev` (the tip of `origin/main`), `release` (the newest commit on `main` or
`origin/main` whose `__version__` is a plain `X.Y.Z`) and `deployed` (the commit the host was last given), then
`running: <stage> <sha>`, what the host actually runs. `pushed` means the commit is on `origin/main`. `tagged` means
it is on GitHub through a tag but not on `main` there: `/release` pushes the release tag, and its commits reach
`main` with the next `/push`.

Use AskUserQuestion with what the host runs in the question text, e.g. "Staging runs 0.3.1 (d6bb48b, RUNNING).
Which version to deploy?", and one option per candidate, with the exact version and short sha as the label and
whether it is pushed in the description:

- `0.4.0.dev0 (e5a1cbb)` (local): the latest local commit on `main`, not pushed to GitHub
- `0.4.0.dev0 (abc1234)` (dev): the latest commit on GitHub's `main`
- `0.3.1 (d6bb48b)` (release): the latest release (if `tagged`: on GitHub as tag `v0.3.1`, not on its `main` yet)

Don't mark a default. Drop a candidate that is `none`, and offer a commit once when several candidates are the same
commit (e.g. `local` and `dev` when `main` is pushed). If the user picks "Other", accept any commit. Then work out
how to deploy it:

```bash
uv run python .claude/skills/deploy/plan_push.py <rev> <ENV>
```

It prints the full sha of the commit (`TARGET` from here on; `Not a commit` means ask again), the `deployed:` commit
(`PREVIOUS` from here on, used in step 4), what the host runs, and a `push:` line:

- `none`: the host already has `TARGET` and runs it. Nothing needs deploying: skip to step 5 to smoke-test and
  report.
- `push`: a plain deploy. Continue with step 3.
- `rollback`: `TARGET` is a rollback or a different branch of history (e.g. the release when the host runs a later
  dev commit); the script lists the commits the host would lose. On staging, continue with step 3 without asking. On
  production, show the user those commits and ask them to confirm with AskUserQuestion; continue only after they
  confirm.
- `foreign`: the host has commits that exist nowhere else (e.g. edits made on huggingface.co). Stop and report the
  commits the script lists; never overwrite them.

## 3. Deploy

Run the `command:` line that `plan_push.py` printed, as it is. If it fails, see
[On HuggingFace](#on-huggingface) for an authentication error; for any other reason, stop and report.

## 4. Wait for the host to build and start

Wait until the host runs `TARGET`, with a Bash timeout of at least 960000 ms. The script polls the host every 20 s
for up to 15 min and prints each stage:

```bash
uv run python .claude/skills/deploy/wait_running.py <TARGET> <ENV>
```

It exits 0 when the host runs `TARGET`, 1 on an error stage and 2 on timeout.

- Exit 1: stop. Report the stage and where to read the logs ([On HuggingFace](#on-huggingface)). Reproduce a build
  failure locally with `docker build .` if useful.
- Exit 2: stop and report the last stage seen.

### Check that the image was really rebuilt

A host can serve the old image while it reports the new commit (on HF, its Docker layer cache does that). Check the
build:

```bash
uv run python .claude/skills/deploy/check_build.py <TARGET> <PREVIOUS> <ENV>
```

It exits 0 for a fresh build of `TARGET`. It exits 1 when the latest build is for another commit or reused files
that changed between `PREVIOUS` and `TARGET`, and prints why. It exits 2 when the check can't run (on HF: it can't
read the build log, which needs the stored HF token). Skip this check when step 2 found nothing to deploy.

On exit 1, ask the user with AskUserQuestion whether to rebuild without cache (same commit; the site is down for
about a minute). Only after they confirm:

```bash
uv run python .claude/skills/deploy/restart.py <ENV>
uv run python .claude/skills/deploy/wait_running.py --restarted <TARGET> <ENV>
uv run python .claude/skills/deploy/check_build.py <TARGET> <PREVIOUS> <ENV>
```

`--restarted` waits for the host to stop running first, since the old container already reports `TARGET`. If the
check still fails, or the user declines, stop and report. On exit 2, report it and rely on the version checks in
step 5.

## 5. Smoke-test the live site

```bash
uv run python .claude/skills/deploy/smoke.py <TARGET> <ENV> --ask "Maintained forks of Review Heatmap"
```

The script reads only the site, so it works on any host. It prints one `PASS` or `FAIL` line per check and exits 1
if any check fails:

- `/healthz` (and on production the custom domain) must report the version of `TARGET`, and the commit when the image
  knows it (not on HF). Development versions don't change on every commit, so where the image doesn't know its
  commit, the running sha and the build check (step 4) prove the new commit is live, not the version.
- The home page must contain "Highest rated", the search must return at least one card, and the add-on and top
  pages must return 200. These pages read from the in-process MCP server, which loads the dataset from the HF Hub on
  start, so the first page can take seconds.
- The About page must show the `anki-addons-mcp` version locked in `uv.lock` at `TARGET` (the one the tests ran
  against). Another version means the host serves an old image (see "Check that the image was really rebuilt" in
  step 4).
- The `MCP server` and `Turnstile` checks read `/admin/status` as the admin. A 404 there means the deployed version
  has no such page (before 0.12.0) or the site has no `ANKI_CATALOG_ADMIN_TOKEN`.
- `MCP server`: the server must be `in-process`; the detail gives the dataset date and the number of "Catalog
  unavailable" pages since the start. A URL means the setting `ANKI_CATALOG_MCP_URL` is set: warn the user, since
  the HF proxy answers requests from the catalog Space to the MCP Space with HTTP 429 in bursts (README-DEV, "MCP
  server").
- `Turnstile` must be on on production and off on staging (HF blocks the call to Cloudflare's siteverify, so it
  cannot work there; README-DEV, "Staging"). On production the search page must have a site key other than the test
  key `1x00000000000000000000AA`, the status must say "on", and the probe checks "HTTPS siteverify, default" and
  "secret" must be ok, with the real secret ("accepted by Cloudflare"). Other failed probe checks (e.g. IPv6) are
  only listed in the detail. On staging the search page must have no site key and the status must say "off": a key,
  "on" or a half-done setup ("off (no …)") means a Turnstile setting is still on staging. On a failure, see
  README-DEV, "Cloudflare Turnstile". "Probe running: not finished" means the probe has not finished: run the script
  again once.
- `--ask` asks the AI search one question as the admin, which skips Turnstile and the rate limit; the daily budget
  still applies. It costs a few cents of Claude credits, which the user allows for smoke testing. The answer must
  end with `answer`, `addons`, `done` and show at least one card; the detail gives the number of cards and how many
  of them have a summary. A Turnstile request means the local admin password is not the site's
  `ANKI_CATALOG_ADMIN_TOKEN`; an error shows its message (budget spent, catalog unavailable). Report it; don't retry.
  Ask one question per deploy: answers are cached per question for the life of the container, so asking again
  tests nothing. If the deployed commit changed AI search, pick a question that exercises the change instead.
- The visitor's IP: `/admin/client-ip`, asked as the admin with a fake `X-Forwarded-For` entry (also through the
  custom domain on production), must return your public address, not the fake one and not an internal one of the
  proxy. Otherwise every visitor can fake the address and skip the rate limit, or all visitors share one limit: set
  `ANKI_CATALOG_PROXY_HOPS` or `ANKI_CATALOG_CLIENT_IP_HEADER` from the headers in the detail (README-DEV, "Visitor
  IP"). On the custom domain a shared limit also passes ("one shared limit on …"): HF's proxy passes no visitor IP
  there, so production sets `ANKI_CATALOG_CLIENT_IP_HOSTS` to the `hf.space` hostname. A 404 means the deployed version has no such page (before 0.12.0) or the site has no
  `ANKI_CATALOG_ADMIN_TOKEN`.
- If the deployed commit changed a page, add `--page <path>=<text>` (repeatable) with a text the change shows; it
  must return 200 and contain the text.

If a check fails, report the output and point the user to the host's logs ([On HuggingFace](#on-huggingface)).

## On HuggingFace

Both targets are HF Docker Spaces (`hf.py`). The settings (variables and secrets) are set on the Space page.

| | Production | Staging |
|---|---|---|
| Space | `Ya-Alex/anki-addons-catalog` | `Ya-Alex/anki-addons-catalog-staging` |
| Git remote | `space` | `space-staging` |

- **Deploy:** a git push of `TARGET` to the Space remote's `main` triggers a Docker build. A rollback forces the push
  only over the commit the script checked (`--force-with-lease`). Git authenticates to huggingface.co with the HF
  token in its credential helper. On an authentication error (e.g. `could not read Username for
  'https://huggingface.co'`), stop and tell the user to store a token with write access to the Space (e.g.
  `hf auth login --add-to-git-credential`).
- **Stages:** the runtime API reports e.g. `BUILDING`, `RUNNING_BUILDING`, `APP_STARTING` (keep waiting),
  `RUNNING`, and `BUILD_ERROR`, `RUNTIME_ERROR` or `CONFIG_ERROR` (errors).
- **Logs:** the **Logs** tab of the Space page, `https://huggingface.co/spaces/<Space>`. Build and container logs
  need a token to read through the API.
- **Stale image:** HF's Docker layer cache can reuse the old image: every step of the build log is `CACHED`, even
  `COPY src`, yet the runtime reports the new sha as `RUNNING` while the old code serves. `check_build.py` reads the
  build log for a `COPY` step that was `CACHED` although its files changed. `restart.py` runs a factory rebuild.
- **Private staging:** requests to the staging site send the stored HF token in `X-HF-Authorization`, which the
  Space proxy reads, so `Authorization` stays for the admin login.

## Done

Report the target, the deployed version and commit SHA (and the previous ones the host ran), the running stage, the
build check (and any rebuild) and the smoke-test results, or the first step that failed and why. If step 1 made a
commit, give its sha and subject; if the user chose to deploy without their uncommitted changes, say again that they
are not deployed.

---
name: deploy
description: Deploy any version of main to the production Fly.io app or the staging app and see it running — ask which environment to deploy to (unless the argument `production` or `staging` names it), suggest the development heads (local and pushed) and the latest release, ask which one to deploy, build and deploy that commit with `fly deploy` without running CI or local checks, wait until the app runs it, and smoke-test the live site. Use when the user says "deploy", "/deploy", "/deploy staging", or asks to update/redeploy the site on Fly.io.
allowed-tools: Bash(git *) Bash(uv *)
disable-model-invocation: true
---

# deploy

Deploy a version of `main` to the host (today Fly.io, README-DEV.md → "Deploy")
and verify that the host runs the deployed commit. The user picks the version: usually the development head of `main`
(local or on GitHub) or the latest release (the commit `/release` made before switching to the next `.dev0` version),
but any commit can be deployed, pushed to GitHub or not. It deploys commits only: when step 1 finds uncommitted
changes, it asks whether to commit them first. Apart from that, it does not commit or fix code itself.
It runs no CI or local checks (lint, types, tests) before deploying: it just deploys the chosen commit.
Work through the steps in order; stop and report if a step can't be completed.

If the argument is `production` or `staging`, that is the target. Otherwise, before step 1, use AskUserQuestion to
ask which environment to deploy to, with the options `Production` (the public site) and `Staging` (the hidden test
site). Don't mark a default. Use `production` or `staging` as `ENV` in every step. The scripts take `ENV` and know the
rest from `.claude/skills/deploy/target.py`: the site, the host, what the smoke test expects there, and the admin
password in `.env`. Run them from the repository root.

| | Production | Staging |
|---|---|---|
| Site | `https://anki-addons-catalog.fly.dev` | `https://anki-addons-catalog-staging.fly.dev` |
| Custom domain | `https://www.anki-addons-catalog.com` | none |
| Visibility | public | public, hidden from search engines (noindex) |

The scripts work on any host: what depends on it is in one module per host behind `host.py` (`flyio.py` for
Fly.io). What is special about Fly.io is in [On Fly.io](#on-flyio) at the end.

## 1. Preconditions

```bash
uv run python .claude/skills/deploy/preconditions.py <ENV>
```

The script prints one `PASS` or `FAIL` line per check: the host's checks (on Fly.io: `fly`, `login`, `config` and
`app`) and `committed` (nothing is uncommitted, else the files).

- Exit 0: continue with step 2.
- Exit 1: a check of the host failed. Stop and point the user to what the script prints (on Fly.io: install the
  CLI, `fly auth login`, or create the app) and to README-DEV.md → "On Fly.io".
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
- `foreign`: like `rollback`, but the host runs a commit that is on no branch here. The script says whether it is
  still in this clone's history (rewritten by an amend or a rebase; the commits the host would lose follow) or
  unknown here (deployed from another clone, whose changes may exist only there). Handle it like `rollback`: on
  staging, continue with step 3 without asking; on production, show the user what the script prints and ask them to
  confirm with AskUserQuestion.

## 3. Deploy

Run the `command:` line that `plan_push.py` printed, as it is, with a Bash timeout of 600000 ms: on Fly.io it builds
the image on Fly's remote builder and returns when the machine runs it, which takes a few minutes. If it fails, see
[On Fly.io](#on-flyio) for an authentication error; for any other reason, stop and report.

## 4. Wait for the host to build and start

Wait until the host runs `TARGET`, with a Bash timeout of at least 960000 ms. The script polls the host every 20 s
for up to 15 min and prints each stage:

```bash
uv run python .claude/skills/deploy/wait_running.py <TARGET> <ENV>
```

It exits 0 when the host runs `TARGET`, 1 on an error stage and 2 on timeout.

- Exit 1: stop. Report the stage and where to read the logs ([On Fly.io](#on-flyio)). Reproduce a build
  failure locally with `docker build .` if useful.
- Exit 2: stop and report the last stage seen.

### Check that the image was really rebuilt

A host can serve the old image while it reports the new commit, e.g. when a layer cache reuses old files (on Fly.io
the build is an export of the commit, so this is a cheap confirmation). Check the build:

```bash
uv run python .claude/skills/deploy/check_build.py <TARGET> <PREVIOUS> <ENV>
```

It exits 0 for a fresh build of `TARGET`. It exits 1 when the latest build is for another commit or reused files
that changed between `PREVIOUS` and `TARGET`, and prints why. It exits 2 when the check can't run (on Fly.io: it can't
read the machines). Skip this check when step 2 found nothing to deploy.

On exit 1, ask the user with AskUserQuestion whether to rebuild without cache (same commit; the site is down for
about a minute). Only after they confirm:

```bash
uv run python .claude/skills/deploy/restart.py <ENV>
uv run python .claude/skills/deploy/wait_running.py <TARGET> <ENV>
uv run python .claude/skills/deploy/check_build.py <TARGET> <PREVIOUS> <ENV>
```

`restart.py` returns when the host runs the rebuilt image (use the same Bash timeout as in step 3). If the
check still fails, or the user declines, stop and report. On exit 2, report it and rely on the version checks in
step 5.

## 5. Smoke-test the live site

```bash
uv run python .claude/skills/deploy/smoke.py <TARGET> <ENV> --ask "Maintained forks of Review Heatmap"
```

The script reads only the site, so it works on any host. It prints one `PASS` or `FAIL` line per check and exits 1
if any check fails:

- `/healthz` (and on production the custom domain) must report the version and the commit of `TARGET`: the deploy
  passes the commit to the build as `GIT_SHA`. "no commit" means the image was built some other way.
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
  the site then depends on a remote server (README-DEV, "MCP server").
- `Turnstile` must be on with the real keys on both targets (`turnstile` in `target.py`): the search page must have
  a site key other than the test key `1x00000000000000000000AA`, the status must say "on", and the probe checks
  "HTTPS siteverify, default" and "secret" must be ok, with the real secret ("accepted by Cloudflare"). Other failed
  probe checks (e.g. IPv6) are only listed in the detail. A missing key, "off" or a half-done setup ("off (no …)")
  means a Turnstile secret is missing on the app. On a failure, see README-DEV, "Cloudflare Turnstile" (e.g. the
  site's hostname is not on the widget). "Probe running: not finished" means the probe has not finished: run the
  script again once.
- `robots`: `/robots.txt` must disallow everything on staging (`ANKI_CATALOG_NOINDEX`, so search engines stay out of
  the public staging site) and must not on production.
- `--ask` asks the AI search one question as the admin, which skips Turnstile and the rate limit; the daily budget
  still applies. It costs a few cents of Claude credits, which the user allows for smoke testing. The answer must
  end with `answer`, `addons`, `done` and show at least one card; the detail gives the number of cards and how many
  of them have a summary. A Turnstile request means the local admin password is not the site's
  `ANKI_CATALOG_ADMIN_TOKEN`; an error shows its message (budget spent, catalog unavailable). Report it; don't retry.
  Ask one question per deploy: answers are cached per question for the life of the container, so asking again
  tests nothing. If the deployed commit changed AI search, pick a question that exercises the change instead.
- The visitor's IP: `/admin/client-ip`, asked as the admin with a fake address in `X-Forwarded-For`,
  `Fly-Client-IP` and `CF-Connecting-IP` (also through the custom domain on production), must return your public
  address, not the fake one and not an internal one of the proxy. Otherwise every visitor can fake
  the address and skip the rate limit, or all visitors share one limit: set `ANKI_CATALOG_CLIENT_IP_HEADER` or
  `ANKI_CATALOG_PROXY_HOPS` from the headers in the detail (README-DEV, "Visitor IP"). On Fly.io the app reads
  `Fly-Client-IP`, which Fly's proxy sets on every hostname. A 404 means the deployed version has no such page
  (before 0.12.0) or the site has no `ANKI_CATALOG_ADMIN_TOKEN`.
- If the deployed commit changed a page, add `--page <path>=<text>` (repeatable) with a text the change shows; it
  must return 200 and contain the text.

If a check fails, report the output and point the user to the host's logs ([On Fly.io](#on-flyio)).

## On Fly.io

Both targets are Fly.io apps (`flyio.py`), configured by `fly/<ENV>.toml`. Secrets are set with `fly secrets set`
(README-DEV.md → "On Fly.io").

| | Production | Staging |
|---|---|---|
| App | `anki-addons-catalog` | `anki-addons-catalog-staging` |
| Config | `fly/production.toml` | `fly/staging.toml` |

- **Deploy:** `fly_deploy.py` exports `TARGET` with `git archive`, adds the config as `fly.toml` and runs
  `fly deploy --remote-only --build-arg GIT_SHA=<TARGET> --image-label <TARGET>` there. The image tag of a machine is
  therefore the commit it runs. A rollback is a plain deploy of the older commit. The `fly` CLI uses its stored
  login: on an authentication error (e.g. `You must be authenticated`), stop and tell the user to run
  `! fly auth login`.
- **Stages:** the machine state from `fly machines list --json`: `started` with passing checks (running),
  `created`, `starting`, `replacing` or `updating` (keep waiting), `failed` (error). Staging stops when idle:
  `stopped` or `suspended` count as running, since the next request starts the machine (the first page can take
  some seconds).
- **Logs:** `fly logs --app <App> --no-tail`, or the app's **Monitoring** page on fly.io.
- **Downtime:** one machine with a volume can't run two versions at once, so a deploy stops the old machine first;
  the site is down for about half a minute plus the dataset load.

## Done

Report the target, the deployed version and commit SHA (and the previous ones the host ran), the running stage, the
build check (and any rebuild) and the smoke-test results, or the first step that failed and why. If step 1 made a
commit, give its sha and subject; if the user chose to deploy without their uncommitted changes, say again that they
are not deployed.

# Developer Guide

## Set up
The project is managed by [uv](https://docs.astral.sh/uv/) and needs Python 3.13+.

```bash
uv sync
cp .env.example .env    # put your ANTHROPIC_API_KEY there
```

## Run from sources

```bash
uv run anki-addons-catalog                 # http://127.0.0.1:8000, runs the MCP server in-process
uv run anki-addons-catalog --help
```

Against a local MCP server (see the anki-addons-mcp [Developer Guide](https://github.com/Aleks-Ya/anki-addons-mcp/blob/main/README-DEV.md)):

```bash
cd ../anki-addons-mcp && uv run anki-addons-mcp --transport http --port 8000
cd ../anki-addons-catalog && uv run anki-addons-catalog --port 8080 --mcp-url http://localhost:8000/mcp
```

Without `ANTHROPIC_API_KEY` the plain pages work, and AI search shows an error. Turnstile is disabled while
`ANKI_CATALOG_TURNSTILE_SECRET` is unset; to test it locally, use Cloudflare's test keys from `.env.example` (the
production widget does not allow `localhost`). Every AI question costs real money; the daily and monthly
budgets (`ANKI_CATALOG_DAILY_BUDGET_USD`, `ANKI_CATALOG_MONTHLY_BUDGET_USD`) apply locally too.

## Run in Docker

```bash
docker build --build-arg GIT_SHA=$(git rev-parse HEAD) -t anki-addons-catalog .
docker run -p 7860:7860 -e ANTHROPIC_API_KEY anki-addons-catalog
curl http://localhost:7860/healthz              # the version and the commit
```

The image listens on `PORT` (7860 by default), so a host that sets `PORT` works without other settings, e.g.
`docker run -e PORT=8080 -p 8080:8080 …`. The `Dockerfile` pins the Python and uv images by version (and Python by
digest), so every build of a commit uses the same images. `/push` updates the pins (`.claude/skills/push/docker_pins.py`).

## Test and lint

```bash
uv run pytest
uv run ruff check src tests .claude/skills
uv run mypy
```

Tests need no network and no API key: they run the real MCP server code in-process, as production does, over a
small fixture dataset, replace Claude with a scripted fake, and test the Claude adapter against a mocked HTTP
transport.

## Architecture

Ports and adapters, the same layout as the MCP server:

```
interface/web    FastAPI routes, Jinja2 templates, static JS/CSS, SSE endpoint, Turnstile + signed cookie
application      AskService (Claude tool loop), CatalogService (plain pages), TTL cache, rate limit, daily and monthly budget
domain           AddonCard, LlmTurn, AnswerEvent; ports CatalogPort (MCP) and LlmPort (Claude)
adapters/mcp     CatalogPort over one long-lived MCP client session (reconnects on failure): to the anki-addons-mcp
                 server in-process (in-memory transport), or to a remote one at ANKI_CATALOG_MCP_URL
adapters/claude  LlmPort over the Anthropic Messages API (streaming, prompt caching, refusal fallback)
bootstrap        settings -> adapters -> services -> FastAPI app
```

**AI search** (`/search?q=…` page + `GET /api/ask?q=…` Server-Sent Events):
1. Checks the question length, the Turnstile pass cookie, the rate limit per IP and per Turnstile pass,
   and the daily and monthly budget. A request
   with the admin login (see [Usage statistics](#usage-statistics)) skips Turnstile and the rate limit, for smoke
   tests; the budgets still apply. When the API reports the workspace spend limit (an HTTP 400 "You have reached
   your specified workspace API usage limits"), the app pauses AI search until the time in the error, as if the
   budget were used up. The pause lives in memory, so after a restart one question meets the error again.
2. Serves a cached answer for the same question, filters and dataset snapshot, if any. Answers are kept until the
   monthly snapshot changes (31 days), one day with the "recently updated" filter (its cutoff is relative to
   today). The cache is in memory: a deploy or a restart empties it.
3. Runs the tool loop: Claude gets the system prompt and the allowed MCP tools (sorted, with cache breakpoints, so
   the static prefix is prompt-cached), calls tools in parallel, and the app runs them over MCP. At most
   `MAX_TOOL_ROUNDS` rounds; the last round asks Claude to answer with what it has.
4. Streams `status` (tool progress), `text` (raw deltas), `answer` (markdown rendered server-side with raw HTML
   disabled), `addons` (cards of the addons the answer links to), `done` or `error` events. If the visitor leaves,
   the loop is cancelled. The stopped model call is still billed, so its cost, as far as the API reported it
   (input and cache tokens arrive at its start, output tokens at its end), counts towards the budgets.

The keyword results (`search_addons`) are rendered server-side under the AI answer, so the page is useful even
when the AI is unavailable or over budget.

The AI question starts by itself only when the visitor has just typed it in the search box, or when its answer is
cached; otherwise the visitor clicks the button in the AI answer section (on the search and the alternatives page).
Questions that started on every page load were mostly cancelled by a filter change, which reloads the page, or by a
quick exit, but still cost money: in November 2026 they were more than half of the AI spend.
- A typed question: the search box puts it into `sessionStorage` on submit, and the search page starts the AI when
  its query matches (once). The URL is the same for a typed question and a link, so it cannot tell them apart.
- A cached answer: on load the page asks `/api/ask?cached=1`, which returns only a cached answer, or a `not_cached`
  event that shows the button. A cached answer costs nothing, so this request skips Turnstile and the rate limit.

## Deploy

The site is one Docker container built from the `Dockerfile`, so any host that runs a container can serve it. Today
it runs on Fly.io (see [On Fly.io](#on-flyio)).

### What the host must provide

- **Image:** `docker build --build-arg GIT_SHA=$(git rev-parse HEAD) .`, so that `/healthz` shows the commit. A host
  can also build the image itself from the repository, but then it may not pass the commit (HF didn't).
- **Port:** the app listens on `PORT` (7860 in the image), so a host that sets `PORT` needs no other setting.
- **One instance, always on:** the rate limiter, the answer cache, the spend-limit pause and, without
  `ANKI_CATALOG_SESSION_SECRET`, the key of the Turnstile passes live in memory. Two instances would double the
  limits. A host that stops the instance when nobody visits makes the next visitor wait for a start.
- **Memory:** about 300 MB with the dataset loaded, and about 490 MB while a new dataset loads next to the old one
  (see [MCP server](#mcp-server)); give it 1 GB. 512 MB would run out of memory at the daily dataset reload.
- **Start:** the in-process MCP server downloads the dataset (about 20 MB) from the HF Hub. `/healthz` answers at
  once; the first pages wait for the dataset.
- **Outgoing network:** the Anthropic API, the HF Hub (`huggingface.co` and its CDN) and, when Turnstile is on,
  Cloudflare's siteverify at `challenges.cloudflare.com`.
- **Visitor IP:** the header and the number of proxy hops of the host's proxy (see [Visitor IP](#visitor-ip)).
- **Volume (optional):** keeps the usage counters and the AI question log over restarts (see
  [Usage statistics](#usage-statistics)). The container runs as uid 1000, which must be able to write to it.
- **Health check:** `GET /healthz` returns `{"status": "ok", "version": …, "commit": …}`.
- **Shutdown:** on SIGTERM the app saves the usage counters and stops; the few seconds that hosts wait before
  SIGKILL are enough.

### Settings

Production uses these settings; [Configuration](README.md#configuration) lists all of them with their defaults.

| Setting | Kind | Value |
|---|---|---|
| `ANTHROPIC_API_KEY` | secret | a Claude API key |
| `HF_TOKEN` | secret | optional: a fine-grained read-only token, see [MCP server](#mcp-server) |
| `ANKI_CATALOG_ADMIN_TOKEN` | secret | the admin password, e.g. `openssl rand -hex 32` |
| `ANKI_CATALOG_SESSION_SECRET` | secret | the key of the Turnstile passes, e.g. `openssl rand -hex 32` |
| `ANKI_CATALOG_TURNSTILE_SECRET` | secret | see [Cloudflare Turnstile](#cloudflare-turnstile) |
| `ANKI_CATALOG_TURNSTILE_SITE_KEY` | plain | see [Cloudflare Turnstile](#cloudflare-turnstile) |
| `ANKI_CATALOG_PUBLIC_URL` | plain | the site's address, when it is not `https://www.anki-addons-catalog.com` |
| `ANKI_CATALOG_CLIENT_IP_HEADER`, `ANKI_CATALOG_PROXY_HOPS`, `ANKI_CATALOG_CLIENT_IP_HOSTS` | plain | when the host's proxy needs it, see [Visitor IP](#visitor-ip) |
| `ANKI_CATALOG_USAGE_DB` or `ANKI_CATALOG_DATA_DIR` | plain | with a volume, see [Usage statistics](#usage-statistics) |

Optionally adjust `ANKI_CATALOG_DAILY_BUDGET_USD`, `ANKI_CATALOG_MONTHLY_BUDGET_USD` (keep it under the workspace
spend limit in the Claude Console) and `ANKI_CATALOG_RATE_LIMIT_PER_HOUR`.

### Deploy and check

Deploy with the skill `/deploy` (`/deploy staging` first); CI does not deploy. It picks a commit, deploys it, waits
until the host runs it and smoke-tests the site. The smoke test reads only the site (`/healthz`, the pages,
`/admin/status` and `/admin/client-ip`), so it works on any host. What depends on the host is behind the interface in
`.claude/skills/deploy/host.py`, with one module per host (`flyio.py` for Fly.io). For a new host, write a module
with a class that implements `Host`, and change the targets in `.claude/skills/deploy/target.py`.

### Move to another host

1. Create the service from the image, with the [settings](#settings).
2. Set the visitor IP to match the host's proxy, e.g. `ANKI_CATALOG_CLIENT_IP_HEADER=cf-connecting-ip` behind the
   Cloudflare proxy (see [Visitor IP](#visitor-ip)).
3. Attach a volume and copy `usage.sqlite3` from the old host's volume to it (see
   [Usage statistics](#usage-statistics)).
4. Add the host's module and targets to `/deploy`, deploy to staging and check that the smoke test passes.
5. Add the new hostname to the Turnstile widget, and check on `/admin/status` that the probe reaches siteverify. Then
   turn Turnstile on (see [Cloudflare Turnstile](#cloudflare-turnstile)).
6. Point the `www` DNS record at the new host (see [Custom domain](#custom-domain-wwwanki-addons-catalogcom)).
7. When the new host serves the site, stop the old one.

Neither the MCP server nor the dataset needs a change: the app runs the MCP server in-process and reads the dataset
from the HF Hub on any host.

### Visitor IP

The rate limit of AI search counts questions per visitor IP, which the app reads from a header that the host's
proxy sets. Each proxy appends the address it saw to `X-Forwarded-For`, and a visitor can send the header with any
entries, so the app takes the entry `ANKI_CATALOG_PROXY_HOPS` (default 1) from the right, which the visitor cannot
fake. Behind the Cloudflare proxy (orange cloud), set `ANKI_CATALOG_CLIENT_IP_HEADER=cf-connecting-ip`; that is only
safe when the origin accepts traffic from Cloudflare alone. Without a proxy, set it empty: the app takes the TCP peer
address. The startup log has one `Client IP:` line with the setting.

On Fly.io, the apps set `ANKI_CATALOG_CLIENT_IP_HEADER=fly-client-ip`: Fly's proxy sets `Fly-Client-IP` to the
address it saw, on every hostname, and replaces a value the visitor sent. Its `X-Forwarded-For` ends with the app's
own address, so the default would take the wrong entry. This holds while `www` is **DNS only** in Cloudflare; behind
the Cloudflare proxy, Fly would see Cloudflare's addresses.

Some proxies pass the visitor's IP on some hostnames only (HF's custom domain passed none, and the visitor's own
`X-Forwarded-For` arrived unchanged). Then set
`ANKI_CATALOG_CLIENT_IP_HOSTS` to the hostnames where the proxy passes the IP: requests to other hostnames get one
shared rate-limit key, so a faked address doesn't help there. The price: all visitors on those hostnames share
`ANKI_CATALOG_RATE_LIMIT_PER_HOUR` questions an hour. Empty (the default) trusts every hostname.

To see what a host's proxy sends, open `/admin/client-ip` with the admin login (see
[Usage statistics](#usage-statistics)), e.g. with a fake entry:

```bash
curl -su "admin:$ANKI_CATALOG_ADMIN_TOKEN" -H "X-Forwarded-For: 203.0.113.7" \
  https://anki-addons-catalog.fly.dev/admin/client-ip
```

It returns the address the app uses (`client_ip`), the setting, the hostname, whether it shares one limit
(`shared`) and the proxy headers as they arrived. `client_ip` must be your own public address, not the fake one and
not an internal one of the proxy; on a hostname without the visitor's IP, `shared` must be true. The `/deploy` smoke
test checks this on the site and the custom domain.

### Usage statistics

`/admin/usage` shows keyword searches, AI questions by outcome (answered, cached, failed, blocked), AI spend and
page views per UTC day. It asks for a login: any user name, password `ANKI_CATALOG_ADMIN_TOKEN`; without that
secret the page is off. With the same login, `/admin/status` returns as JSON what the app runs with: version,
commit, start time, model, usage storage, the MCP server and dataset date, the number of "Catalog unavailable"
pages since the start, and the Turnstile state with the last probe's results. The `/deploy` smoke test reads it, so
it needs no access to a host's logs. The same login lets scripts ask the AI search without Turnstile, e.g. the
`/deploy` smoke test:

```bash
curl -sN -u "admin:$ANKI_CATALOG_ADMIN_TOKEN" "https://www.anki-addons-catalog.com/api/ask?q=kanji"
```

`/admin/questions` logs every AI question for `ANKI_CATALOG_QUESTION_DAYS` days, without the visitor's IP: the
question, outcome (answered, cached, failed, refused, budget, unavailable, cancelled), tokens, cost, duration, the
answer and a trace of each model round with its tool calls and arguments (tool results only by size). Each question
has a detail page. For your own analysis, download all of them as JSON Lines:

```bash
curl -su "admin:$ANKI_CATALOG_ADMIN_TOKEN" https://www.anki-addons-catalog.com/admin/questions.jsonl \
  | jq -r 'select(.outcome == "answered") | [.asked_at, .rounds, .cost_usd, .query] | @tsv'
```

Or download `usage.sqlite3` from the volume and query the `questions` table with `sqlite3`.

The counters persist on a volume:
- A disk volume: set `ANKI_CATALOG_USAGE_DB=<volume>/usage.sqlite3`. SQLite writes to the file in place, so a crash
  loses nothing. The startup log says "Usage statistics: <volume>/usage.sqlite3".
- A volume that cannot update a file in place, like HF's Storage Bucket: set `ANKI_CATALOG_DATA_DIR` to its mount
  path (default `/data`). The counters then live in an in-memory SQLite database: it is restored from
  `usage.sqlite3` in that directory on start and written back as a whole every `ANKI_CATALOG_USAGE_SAVE_SECONDS` and
  on shutdown. A crash loses at most that interval; a damaged file is logged and replaced. The startup log says
  "Usage statistics: saved to /data/usage.sqlite3". When the setting is given but the path is not a writable
  directory, the startup log has a warning.

The daily and monthly budgets resume from the restored counters. Without a volume the counters reset on restart. To
move the counters to another volume, copy `usage.sqlite3`: the saved file is a normal SQLite database, so
`ANKI_CATALOG_USAGE_DB` can point to it.

### Change the AI model

Set `ANKI_CATALOG_MODEL` to `haiku` (Claude Haiku 5.5) or `sonnet` (Claude Sonnet 5.5, the default) and restart the
app (on Fly.io: `fly secrets set` restarts it; a setting in `fly/<env>.toml` takes effect with the next `/deploy`).
The prices for the daily budget and the question log, and whether the server-side refusal fallback is sent, follow
the model (`MODELS` in `config.py`). The startup log
confirms the switch: "Claude model: claude-haiku-5-5 ($0.1/$0.5 per MTok, effort low, fallbacks off)".
`/admin/questions` shows which model answered each question, so the cost and answers of both models can be compared.

To support a new model, add it to `MODELS` with the prices from the
[pricing page](https://platform.claude.com/docs/en/about-claude/pricing), and point an alias at it if it replaces
one. Any other model ID also works when all four `ANKI_CATALOG_PRICE_*_PER_MTOK` settings are set.

### Cloudflare Turnstile

Cloudflare dashboard → **Turnstile** → **Add widget**: the site's hostnames (today `anki-addons-catalog.com`, which
allows `www` too, `anki-addons-catalog.fly.dev` and `anki-addons-catalog-staging.fly.dev`), mode **Managed**. Don't
add `localhost`: Cloudflare advises against it for production keys, and the test keys in `.env.example` work
locally. Put the site key into the setting `ANKI_CATALOG_TURNSTILE_SITE_KEY` and the secret key of the **same**
widget into the secret
`ANKI_CATALOG_TURNSTILE_SECRET`. The widget sends the action `ask`, and the app rejects tokens for another action.

The startup log has one `Turnstile:` line: `on (site key …)`, `off` (neither setting is set), or a warning
`off (no ANKI_CATALOG_TURNSTILE_SECRET)` (or `…_SITE_KEY`) when only one of the two is set. Another warning says
when `ANKI_CATALOG_SESSION_SECRET` is missing: then every restart makes the visitors' passes invalid.

When the widget cannot run, the page shows "The human check failed (error …)" with Cloudflare's
[error code](https://developers.cloudflare.com/turnstile/troubleshooting/client-side-errors/error-codes/), e.g.
110200: the page's hostname is not on the widget's list. "The human check could not load" means the browser did not
load the Turnstile script (a content blocker or a network error).

When a visitor sees "The check failed", the log has a `Turnstile siteverify` warning:
- `failed after … s: ConnectTimeout(…)` (or another exception): the app could not reach Cloudflare. The app tries
  twice.
- `rejected the token: error-codes ['invalid-input-secret']`: `ANKI_CATALOG_TURNSTILE_SECRET` is wrong.
  `invalid-input-response` or `timeout-or-duplicate`: the token was invalid, expired or used already.
- `answered HTTP …`: Cloudflare returned an error page.
- `accepted a token for another action`: the token came from a widget with another `action`.

When Turnstile is on, the app also tests its connection to Cloudflare at startup and after a network error (at most
every 10 minutes). It logs one `Turnstile probe:` line per check: DNS, TCP to each address of
`challenges.cloudflare.com`, siteverify over the default route, IPv4 and IPv6 (with Cloudflare's test secret), and
`https://www.cloudflare.com/`. The `secret` check sends the real secret with a dummy token: `accepted by Cloudflare`
means the secret is right, a `Cloudflare rejected ANKI_CATALOG_TURNSTILE_SECRET` warning means it is wrong. The
results of the last probe are also on `/admin/status`, where the `/deploy` smoke test reads them.

### MCP server

By default the catalog runs the [anki-addons-mcp](https://github.com/Aleks-Ya/anki-addons-mcp) server in-process (a
PyPI dependency, pinned to an exact version in `pyproject.toml`) and talks to it over MCP's in-memory transport. The
server downloads the latest dataset snapshot (about 20 MB) from the HF Hub on start, keeps it in memory with a
full-text index (the whole app takes about 300 MB, and about 490 MB while it loads a new dataset next to the old
one), reads older snapshots from disk when a page needs them, and
checks for a new dataset hourly. The startup log says "MCP server: in-process", then "Dataset loaded". Its settings
come from its own `ANKI_MCP_*` variables. Upgrade the pinned version with the skill `/update-mcp`: it reviews what
the new release changed, proposes how the app should use it and changes the app only after your approval.
`HF_TOKEN` (a fine-grained read token, https://huggingface.co/settings/tokens) makes the dataset downloads count
against your account's rate limit instead of the shared IP's.

The catalog does not call the [MCP Space](https://huggingface.co/spaces/Ya-Alex/anki-addons-mcp) by default: when
the catalog ran on an HF Space, the HF proxy answered its requests to the MCP Space with HTTP 429 (HF's HTML error
page, without `RateLimit` headers), for hours and then in bursts, and the site showed "Catalog temporarily
unavailable". It depended on the catalog Space's outgoing IP, which other Spaces share, not on the catalog's own
traffic or its token: the same calls from another Space or an HF Job got through, hundreds per second. Running the
MCP server in-process avoids that on any host.

`ANKI_CATALOG_MCP_URL` (`--mcp-url`) switches to a remote MCP server, such as a local one for development or the MCP
Space (`https://ya-alex-anki-addons-mcp.hf.space/mcp`). The startup log then says "MCP server: <url>, …". The
catalog sends `HF_TOKEN` with every request: to a `*.hf.space` URL in the `X-HF-Authorization` header, which the
Space proxy reads and strips (as the Gradio client does), to other hosts in `Authorization`. It also pings the
server's `/healthz` every `ANKI_CATALOG_MCP_KEEPALIVE_SECONDS` so that its Space does not go to sleep.

### On Fly.io

The site runs on the Fly.io app `anki-addons-catalog` (https://anki-addons-catalog.fly.dev), configured by
`fly/production.toml`: one `shared-cpu-1x` machine with 1 GB in `iad` (Ashburn, near the Anthropic API), 512 MB of
swap, and the 1 GB volume `data` at `/data` for the usage database. There is no `fly.toml` in the repository root, so a
plain `fly deploy` stops: deploy with `/deploy`. To create the app again:

1. Install the [`fly` CLI](https://fly.io/docs/flyctl/install/) and log in with `fly auth login`.
2. Create the app and its volume:
   ```bash
   fly apps create anki-addons-catalog
   fly volumes create data --app anki-addons-catalog --region iad --size 1
   ```
3. Set the secrets of the [settings](#settings); the plain settings are in `[env]` of the config. `--stage` keeps
   them for the next deploy instead of restarting the app:
   ```bash
   fly secrets set --stage --app anki-addons-catalog ANTHROPIC_API_KEY=… HF_TOKEN=… ANKI_CATALOG_ADMIN_TOKEN=… \
     ANKI_CATALOG_SESSION_SECRET=… ANKI_CATALOG_TURNSTILE_SITE_KEY=… ANKI_CATALOG_TURNSTILE_SECRET=…
   ```
4. Deploy with `/deploy production`.
5. Check the startup log (`fly logs --app anki-addons-catalog --no-tail`): it says "Usage statistics:
   /data/usage.sqlite3". Fly gives the mounted volume to the image's user (uid 1000), so the app can write there
   without any setup. To bring the counters from another host, put `usage.sqlite3` on the volume with
   `fly ssh sftp shell`, make uid 1000 its owner (`fly ssh console -C "chown 1000:1000 /data/usage.sqlite3"`) and
   restart the app with `fly apps restart`.

How Fly.io works for this app:
- `/deploy` builds an export of the commit on Fly's remote builder, with `GIT_SHA` and the commit as the image
  label, so `/healthz` and `fly machines list` both show which commit runs.
- One machine with a volume can't run two versions at once: a deploy stops the old machine first, so the site is
  down for about half a minute plus the dataset load.
- The volume is a normal disk: SQLite updates the usage database in place (`ANKI_CATALOG_USAGE_DB`), and Fly keeps
  daily snapshots of it for 5 days.
- Fly's proxy passes the visitor's IP in `Fly-Client-IP` on every hostname (see [Visitor IP](#visitor-ip)), and the
  app can reach Cloudflare's siteverify, so Turnstile works.
- `fly secrets set` restarts the app (without `--stage`); a setting in `[env]` takes effect with the next deploy.
- Logs: `fly logs --app anki-addons-catalog`, or the app's **Monitoring** page on fly.io, which also shows memory
  and CPU (a shared CPU may be throttled after long bursts; `fly scale vm shared-cpu-2x` doubles its share).
- Cost: about $7 a month (the machine about $6.70, the volume $0.15); the shared IPv4, IPv6 and the certificate are
  free.

#### Staging

The app `anki-addons-catalog-staging` (https://anki-addons-catalog-staging.fly.dev, `fly/staging.toml`) runs any
commit before it goes to production. Deploy to it with `/deploy staging`. It has the same machine and volume, so it
tests the same memory and storage. It differs from production:

- It stops when nobody uses it (`auto_stop_machines = "stop"`) and the next request starts it, so the first page can
  take some seconds. A stopped machine costs only its disk.
- It is public but hidden: `ANKI_CATALOG_NOINDEX=true` makes `robots.txt` disallow everything and adds
  `X-Robots-Tag: noindex` to every response. `ANKI_CATALOG_DAILY_BUDGET_USD=1` caps its AI spend, and Turnstile is on
  with the real keys, as on production.
- It has no custom domain.

To create it again, follow the steps of production with the app `anki-addons-catalog-staging` and
`/deploy staging`. Give it its own `ANKI_CATALOG_ADMIN_TOKEN` (e.g. `openssl rand -hex 32`; also in the local `.env`
as `ANKI_CATALOG_STAGING_ADMIN_TOKEN`) and its own `ANKI_CATALOG_SESSION_SECRET`.

#### Custom domain (www.anki-addons-catalog.com)

The site lives at `www.anki-addons-catalog.com`, and the apex redirects to it.

1. Add the certificate: `fly certs add www.anki-addons-catalog.com --app anki-addons-catalog`, then
   `fly certs setup www.anki-addons-catalog.com --app anki-addons-catalog` for the records. When the domain still
   points to another host, first add only the `_acme-challenge.www` CNAME it shows (today to
   `www.anki-addons-catalog.com.8m8682n.flydns.net`, DNS only) as a **new** record with **Add record**. Editing the
   `www` row instead renames it and takes the site offline. Wait until `fly certs check www.anki-addons-catalog.com
   --app anki-addons-catalog` says "Issued": then the switch has no downtime. Keep that record: Fly renews the
   certificate through it.
2. In the Cloudflare dashboard → **DNS**, set `CNAME www` to the app's own target from `fly certs setup` (today
   `8m8682n.anki-addons-catalog.fly.dev`) with the proxy status **DNS only** (grey cloud), so that Fly sees the
   visitor's address. Keep no other record at `www`.
3. Redirect the apex: add a proxied (orange cloud) `A @ → 192.0.2.1` placeholder record, then two **Redirect
   Rules** (Rules → Redirect Rules), one per protocol (Cloudflare requires the protocol in a wildcard pattern):
   - Wildcard pattern `https://anki-addons-catalog.com/*` → `https://www.anki-addons-catalog.com/${1}`
   - Wildcard pattern `http://anki-addons-catalog.com/*` → `https://www.anki-addons-catalog.com/${1}`

   Both with status 301 and **Preserve query string** checked. Without a matching rule Cloudflare forwards the
   request to the placeholder IP, and visitors get HTTP 522.
4. Check `https://www.anki-addons-catalog.com/healthz`, and that `https://anki-addons-catalog.com/` and
   `http://anki-addons-catalog.com/` redirect. The `/deploy production` smoke test checks the domain too.

## Release a new version

Release with the skill `/release`, push with `/push` and deploy with `/deploy`. The details are in those skills
(`.claude/skills`).

## Continuous integration
`.github/workflows/unit-tests.yml` runs on every push and pull request to `main`: TruffleHog secret scan,
`uv sync --locked`, ruff, mypy, pytest with coverage and a SonarCloud scan (`sonar-project.properties`; import the
repository into the `aleks-ya` SonarCloud organization and add the `SONAR_TOKEN` repository secret).

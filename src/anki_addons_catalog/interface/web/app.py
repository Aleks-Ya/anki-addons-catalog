import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote, urlencode
from xml.sax.saxutils import escape

from fastapi import Depends, FastAPI, Form, HTTPException, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from anki_addons_catalog import __version__
from anki_addons_catalog.application import usage as u
from anki_addons_catalog.application.ask import AskService, BudgetExhausted, budget_message
from anki_addons_catalog.application.catalog import AUTHOR_METRICS, OBSOLETE_TAG, TOP_METRICS, CatalogService
from anki_addons_catalog.application.limits import RateLimiter
from anki_addons_catalog.application.usage import UsageStats
from anki_addons_catalog.domain.errors import CatalogUnavailable, ToolFailed
from anki_addons_catalog.domain.models import (
    MAX_KEYWORD_CHARS,
    MIN_RATINGS,
    SORTS,
    AddonCard,
    AnswerEvent,
    AuthorSummary,
    SearchFilters,
    ai_use_reasons,
)
from anki_addons_catalog.domain.ports import CatalogPort
from anki_addons_catalog.interface.web.rendering import (
    best_values,
    compact_number,
    human_date,
    render_description,
    render_markdown,
    render_readme,
)
from anki_addons_catalog.interface.web.security import PASS_COOKIE, ClientIp, HumanCheck

log = logging.getLogger(__name__)

HERE = Path(__file__).parent
EXAMPLES = [
    "Maintained forks of Review Heatmap",
    "Best addons for learning Japanese kanji",
    "Show heatmap of my review history",
    "Is the AnkiConnect addon still maintained?",
    "Text-to-speech for language decks",
    "Which addons were updated recently and are popular?",
]


QUESTIONS_PAGE = 50
TAG_PAGE = 30
SEARCH_PAGE = 30
SIMILAR_PAGE = 12
AUTHOR_GROUPING = ("AnkiWeb shows no author names. The catalog finds the addons of one author from the lists of other "
                   "addons on their AnkiWeb pages and from the Contact Author links that name the same GitHub account.")
MAX_RELATED = 10  # linked copies or addons of the same repo on an addon page
SUGGESTIONS = 10
ANKIWEB_LINK = re.compile(r"/shared/info/(\d+)")
PROXY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded", "cf-connecting-ip", "true-client-ip",
                 "fly-client-ip", "x-forwarded-proto")  # shown on /admin/client-ip
ADMIN_COOKIE = "admin_session"
ADMIN_SESSION_SECONDS = 30 * 24 * 3600


class AdminLoginNeeded(Exception):
    """A browser without the admin login: it gets the login form, not the browser's Basic auth dialog."""

    def __init__(self, next_path: str) -> None:
        super().__init__(next_path)
        self.next_path = next_path


@dataclass
class WebContext:
    catalog_port: CatalogPort
    catalog: CatalogService
    ask: AskService
    human: HumanCheck
    limiter: RateLimiter
    public_url: str
    max_query_chars: int
    keepalive_seconds: int
    usage: UsageStats
    admin_token: str | None = None
    daily_budget_usd: float = 0.0
    monthly_budget_usd: float = 0.0
    client_ip: ClientIp = field(default_factory=ClientIp)
    commit: str | None = None
    mcp_server: str = "given"  # "in-process", the URL of a remote MCP server, or "given" (tests)
    model: str | None = None
    usage_storage: str = ""
    catalog_unavailable: int = 0  # the "Catalog unavailable" pages since the start, for /admin/status
    noindex: bool = False  # keep search engines out of the whole site (staging)


def _static_hashes() -> dict[str, str]:
    """Content hashes of the static files: a changed file gets a new URL, so browsers do not use a stale copy."""
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()[:12] for p in (HERE / "static").iterdir() if p.is_file()}


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def search_url(q: str = "", filters: SearchFilters | None = None, offset: int = 0) -> str:
    """A /search URL with the query, the filters and the page offset."""
    params = ([("q", q)] if q else []) + (filters or SearchFilters()).params(browse=not q)
    if offset > 0:
        params.append(("offset", str(offset)))
    return "/search" + ("?" + urlencode(params) if params else "")


def parse_addon_id(text: str) -> int | None:
    """The addon id in what a visitor typed: a plain number or an AnkiWeb link (…/shared/info/<id>)."""
    text = text.strip()
    if text.isdecimal():
        return int(text)
    link = ANKIWEB_LINK.search(text)
    return int(link.group(1)) if link else None


def alternatives_query(title: str, addon_id: int) -> str:
    """The AI question of the alternatives page; the same text for every visitor, so the answer cache serves it."""
    return f"Alternatives to {title} (addon {addon_id})"


def admin_next(path: str) -> str:
    """Where the login form goes after a correct password: an admin page of this site, never another site."""
    return path if path.startswith("/admin/") and not path.startswith("/admin/login") else "/admin/usage"


def _usage_row(c: dict[str, float]) -> dict[str, float]:
    """One row of the usage table from the raw counters."""
    return {
        "keyword": c.get(u.KEYWORD_SEARCH, 0), "asked": c.get(u.AI_ASKED, 0), "answered": c.get(u.AI_ANSWERED, 0),
        "cached": c.get(u.AI_CACHED, 0), "failed": c.get(u.AI_FAILED, 0) + c.get(u.AI_REFUSED, 0),
        "blocked": c.get(u.AI_RATE_LIMITED, 0) + c.get(u.AI_VERIFY, 0) + c.get(u.AI_BUDGET_EXHAUSTED, 0),
        "cost": c.get(u.AI_COST_USD, 0), "views": sum(v for k, v in c.items() if k.startswith(u.VIEW_PREFIX)),
    }


def create_web_app(ctx: WebContext, close: Any = None) -> FastAPI:
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["markdown"] = render_markdown
    templates.env.filters["readme"] = render_readme
    templates.env.filters["description"] = render_description
    templates.env.filters["compact"] = compact_number
    templates.env.filters["human_date"] = human_date
    templates.env.globals.update(version=__version__, turnstile_site_key=ctx.human.site_key,
                                 public_url=ctx.public_url, top_metrics=TOP_METRICS,
                                 static_hash=_static_hashes(), search_url=search_url, sorts=SORTS,
                                 min_ratings=MIN_RATINGS, max_query_chars=ctx.max_query_chars)

    async def keepalive() -> None:
        while ctx.keepalive_seconds > 0:
            await ctx.catalog_port.ping()
            await asyncio.sleep(ctx.keepalive_seconds)

    async def load_addon_index() -> None:
        """Loads the id index early, so the first visitor typing an addon id gets suggestions quickly."""
        try:
            await ctx.catalog.addon_index()
        except (CatalogUnavailable, ToolFailed) as e:
            log.warning("Could not load the addon id index: %s", e)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        tasks = [asyncio.create_task(keepalive()), asyncio.create_task(load_addon_index())]
        probe = ctx.human.start_probe()  # logs whether the app can reach Cloudflare siteverify
        if probe is not None:
            tasks.append(probe)
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            if close is not None:
                await close()

    app = FastAPI(title="Anki Addons Catalog", version=__version__, lifespan=lifespan, docs_url=None,
                  redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    if ctx.noindex:
        @app.middleware("http")
        async def noindex(request: Request, call_next: Any) -> Response:
            response: Response = await call_next(request)
            response.headers["X-Robots-Tag"] = "noindex, nofollow"
            return response

    async def dataset_date() -> str | None:
        try:
            return await ctx.catalog.dataset_date()
        except (CatalogUnavailable, ToolFailed):
            return None

    async def addon_count() -> int | None:
        try:
            return await ctx.catalog.addon_count()
        except (CatalogUnavailable, ToolFailed):
            return None

    async def anki_versions() -> list[str]:
        """Suggestions for the Anki version inputs; none when the catalog is down or lacks the list."""
        try:
            return await ctx.catalog.anki_versions()
        except (CatalogUnavailable, ToolFailed):
            return []

    async def languages() -> list[dict[str, Any]]:
        """The languages for the filter panel; none when the catalog is down or lacks the statistics."""
        try:
            return await ctx.catalog.languages()
        except (CatalogUnavailable, ToolFailed):
            return []

    async def related(ids: list[int]) -> list[dict[str, Any]]:
        """Ids and titles of the addons an addon page links to; an addon that fails to load is left out."""
        found = await asyncio.gather(*(ctx.catalog.addon(i) for i in ids[:MAX_RELATED]), return_exceptions=True)
        return [{"id": d["id"], "title": d["anki_web"]["title"]} for d in found if not isinstance(d, BaseException)]

    async def downloadable_packages(addon_id: int) -> list[dict[str, Any]]:
        """The packages of an addon that have a download URL (none when the MCP server reads a local dataset);
        empty when they fail to load: the addon page works without them."""
        try:
            packages = await ctx.catalog.packages(addon_id)
        except (CatalogUnavailable, ToolFailed):
            return []
        return [p for p in packages if p.get("download_url")]

    async def mcp_version() -> str | None:
        try:
            return await ctx.catalog_port.server_version()
        except CatalogUnavailable:
            return None

    async def page(request: Request, name: str, status_code: int = 200, **context: Any) -> HTMLResponse:
        """Renders a page; every page shows the dataset date in the header and the addon count in the default
        description (both skipped when the catalog is down)."""
        context.setdefault("dataset_date", await dataset_date() if status_code < 500 else None)
        if "addon_count" not in context:
            context["addon_count"] = await addon_count() if status_code < 500 else None
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    async def search_filters(request: Request) -> SearchFilters:
        """The visitor's filters; unknown tags are dropped, since the MCP tools reject them."""
        filters = SearchFilters.parse(request.query_params)
        if filters.tags:
            known = {t["name"] for t in await ctx.catalog.tags()}
            filters = filters.model_copy(update={"tags": [t for t in filters.tags if t in known]})
        return filters

    def view(name: str) -> None:
        ctx.usage.add(u.VIEW_PREFIX + name)

    basic_auth = HTTPBasic(auto_error=False, realm="Anki Addons Catalog admin")

    def is_admin(credentials: HTTPBasicCredentials | None) -> bool:
        return bool(ctx.admin_token and credentials
                    and secrets.compare_digest(credentials.password.encode(), ctx.admin_token.encode()))

    def sign_admin(payload: str) -> str:
        """Keyed with the admin token: a new token ends every admin session."""
        return hmac.new((ctx.admin_token or "").encode(), payload.encode(), hashlib.sha256).hexdigest()

    def issue_admin_cookie(now: float | None = None) -> str:
        payload = str(int((now or time.time()) + ADMIN_SESSION_SECONDS))
        return f"{payload}.{sign_admin(payload)}"

    def has_admin_cookie(request: Request) -> bool:
        expires, _, signature = request.cookies.get(ADMIN_COOKIE, "").partition(".")
        return bool(ctx.admin_token and expires.isdigit() and hmac.compare_digest(signature, sign_admin(expires))
                    and int(expires) > time.time())

    def require_admin(request: Request,
                      credentials: Annotated[HTTPBasicCredentials | None, Depends(basic_auth)]) -> None:
        """Basic auth for scripts, the login cookie for browsers. A browser without either gets the login form:
        Firefox for Android loses the typed password of its Basic auth dialog after a switch to another app."""
        if not ctx.admin_token:
            raise HTTPException(404)
        if is_admin(credentials) or has_admin_cookie(request):
            return
        if "text/html" in request.headers.get("accept", ""):
            raise AdminLoginNeeded(request.url.path + (f"?{request.url.query}" if request.url.query else ""))
        raise HTTPException(401, headers={"WWW-Authenticate": 'Basic realm="Anki Addons Catalog admin"'})

    @app.exception_handler(AdminLoginNeeded)
    async def admin_login_needed(_: Request, exc: AdminLoginNeeded) -> RedirectResponse:
        return RedirectResponse("/admin/login?" + urlencode({"next": exc.next_path}), status_code=303)

    @app.exception_handler(CatalogUnavailable)
    async def catalog_unavailable(request: Request, exc: CatalogUnavailable) -> HTMLResponse:
        log.warning("Catalog unavailable: %s", exc)
        ctx.catalog_unavailable += 1
        return await page(request, "error.html", 503, title="Catalog temporarily unavailable",
                    message="The addon catalog is temporarily unavailable. Please reload the page in a minute.")

    @app.exception_handler(ToolFailed)
    async def tool_failed(request: Request, exc: ToolFailed) -> HTMLResponse:
        not_found = "not found" in exc.message.lower()
        return await page(request, "error.html", 404 if not_found else 502,
                    title="Not found" if not_found else "Catalog error", message=exc.message)

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__, **({"commit": ctx.commit} if ctx.commit else {})})

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        view("home")
        top, recent, addon_count = await asyncio.gather(
            ctx.catalog.top("rating", 8), ctx.catalog.top("recently_updated", 8), ctx.catalog.addon_count())
        return await page(request, "index.html", examples=EXAMPLES, top=top["items"], recent=recent["items"],
                    addon_count=addon_count)

    @app.get("/search", response_class=HTMLResponse)
    async def search(request: Request, q: str = "", offset: int = 0) -> Response:
        """Keyword search plus the AI answer, or browsing the whole catalog without a query; both filtered. Only an
        addon's id or AnkiWeb link as the query opens the addon."""
        q = q.strip()[:ctx.max_query_chars]
        addon_id = parse_addon_id(q) if len(q.split()) == 1 else None  # a question may contain a link
        if addon_id is not None:
            try:
                if await ctx.catalog.has_addon(addon_id):
                    return RedirectResponse(f"/addon/{addon_id}", status_code=303)
            except (CatalogUnavailable, ToolFailed):
                pass  # search for it as for any other text
        offset = max(offset, 0)
        filters = await search_filters(request)
        view("search")
        if q:
            ctx.usage.add(u.KEYWORD_SEARCH)
            filters = filters.model_copy(update={"keywords": None})  # browsing only, like the sort order
        results, all_tags, versions, all_languages = await asyncio.gather(
            ctx.catalog.search(q, filters, limit=SEARCH_PAGE, offset=offset) if q
            else ctx.catalog.browse(filters, limit=SEARCH_PAGE, offset=offset),
            ctx.catalog.tags(), anki_versions(), languages())
        function_tags = sorted((t for t in all_tags if t["group"] == "function"),
                               key=lambda t: (t["name"] not in filters.tags, -t.get("addon_count", 0), t["name"]))
        # The catalog's spelling of the chosen languages, so their checkboxes are checked; an unknown one has no count.
        known = {lang["name"].lower(): lang["name"] for lang in all_languages}
        filters = filters.model_copy(update={"languages": [known.get(x.lower(), x) for x in filters.languages]})
        all_languages += [{"name": x} for x in filters.languages if x.lower() not in known]
        language_options = sorted(all_languages, key=lambda x: (x["name"] not in filters.languages,
                                                               -x.get("addon_count", 0), x["name"]))
        return await page(request, "search.html", q=q, results=results, offset=offset, page_size=SEARCH_PAGE,
                          filters=filters, function_tags=function_tags, anki_versions=versions,
                          languages=language_options)

    @app.post("/api/verify")
    async def verify(request: Request, token: str = Form("")) -> Response:
        if not await ctx.human.verify(token, ctx.client_ip(request)):
            return JSONResponse({"ok": False}, status_code=403)
        response = JSONResponse({"ok": True})
        response.set_cookie(PASS_COOKIE, ctx.human.issue_pass(), max_age=ctx.human.ttl_seconds, httponly=True,
                            secure=request.url.scheme == "https", samesite="strict")
        return response

    @app.get("/api/ask")
    async def ask(request: Request, credentials: Annotated[HTTPBasicCredentials | None, Depends(basic_auth)],
                  q: str = "", cached: bool = False) -> StreamingResponse:
        """The AI answer as Server-Sent Events. With `cached`, only a cached answer (it costs nothing, so it needs no
        human check and no rate limit), else a `not_cached` event that says whether the visitor has a Turnstile pass:
        without one, the page runs the human check, then asks."""
        query = q.strip()
        admin = is_admin(credentials)  # the deploy smoke test: no Turnstile and no rate limit; the budget still applies

        async def single(event: str, data: Any) -> AsyncIterator[str]:
            yield _sse(event, data)

        def stream(body: AsyncIterator[str]) -> StreamingResponse:
            return StreamingResponse(body, media_type="text/event-stream",
                                     headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

        def _event_data(event: AnswerEvent) -> Any:
            if event.type == "answer":
                return {"html": render_markdown(event.data, new_tab=True)}
            if event.type == "addons":
                html = templates.get_template("_cards.html").render(cards=event.data, new_tab=True)
                return {"html": html, "count": len(event.data)}
            return event.data

        async def replay(events: list[AnswerEvent]) -> AsyncIterator[str]:
            for event in events:
                yield _sse(event.type, _event_data(event))

        if not query:
            return stream(single("error", "Please type a question."))
        if len(query) > ctx.max_query_chars:
            return stream(single("error", f"Please keep the question under {ctx.max_query_chars} characters."))
        if cached:
            answer = await ctx.ask.cached(query, await search_filters(request))
            if answer is not None:
                return stream(replay(answer))
            return stream(single("not_cached", {"pass": ctx.human.has_pass(request)}))
        if not admin and not ctx.human.has_pass(request):
            ctx.usage.add(u.AI_VERIFY)
            return stream(single("verify", None))
        pass_id = ctx.human.pass_id(request)
        keys = [f"ip:{ctx.client_ip(request)}", *([f"pass:{pass_id}"] if pass_id else [])]
        if not admin and not all(ctx.limiter.allow(key) for key in keys):  # per pass: a pass works from any IP
            ctx.usage.add(u.AI_RATE_LIMITED)
            return stream(single("error", "You have asked many questions in a short time. Please wait a bit, "
                                          "or use the keyword results below."))

        async def events() -> AsyncIterator[str]:
            try:
                async for event in ctx.ask.ask(query, await search_filters(request)):
                    yield _sse(event.type, _event_data(event))
            except BudgetExhausted as e:
                yield _sse("error", budget_message(e.resumes_on))
            except CatalogUnavailable:
                yield _sse("error", "The addon catalog is temporarily unavailable. Please try again in a minute.")

        return stream(events())

    @app.get("/api/suggest")
    async def suggest(q: str = "") -> JSONResponse:
        """Suggestions for the question field and the "Addon ID or title" field: addons by a part of their id or by
        title words. 503 when the catalog fails, so that the page does not say that nothing matches."""
        try:
            return JSONResponse(await ctx.catalog.suggest_addons(q[:MAX_KEYWORD_CHARS], SUGGESTIONS))
        except (CatalogUnavailable, ToolFailed):
            return JSONResponse([], status_code=503)  # the field still works without suggestions

    @app.get("/find")
    async def find(addon: str = "") -> RedirectResponse:
        """The "Addon ID or title" field without a picked suggestion: an id, an AnkiWeb link or a unique title opens
        the addon; other words list the addons that contain them."""
        text = addon.strip()[:200]
        addon_id = parse_addon_id(text)
        if addon_id is None and text:
            try:
                addon_id = await ctx.catalog.addon_by_title(text)
            except (CatalogUnavailable, ToolFailed):
                addon_id = None  # the keyword results still work
        if addon_id is not None:
            return RedirectResponse(f"/addon/{addon_id}", status_code=303)
        keywords = " ".join(text.split())[:MAX_KEYWORD_CHARS].strip()
        return RedirectResponse(search_url("", SearchFilters(keywords=keywords or None)), status_code=303)

    async def author_cards(addon_id: int) -> list[AddonCard] | None:
        """The addons of the addon's AnkiWeb author; None when the call fails: the page works without them."""
        try:
            return [AddonCard.model_validate(c) for c in await ctx.catalog.author_addons(addon_id)]
        except (CatalogUnavailable, ToolFailed):
            return None

    @app.get("/addon/{addon_id}", response_class=HTMLResponse)
    async def addon(request: Request, addon_id: int, anki: str = "") -> HTMLResponse:
        view("addon")
        details = await ctx.catalog.addon(addon_id)
        relation = details.get("forked_from")
        copy_of = details.get("duplicate_of")
        anki = anki.strip()[:20]
        card = AddonCard.from_details(details)
        author_task = asyncio.create_task(author_cards(addon_id) if details.get("author") else asyncio.sleep(0, None))
        maintenance, similar, readme, description_html, description, family = await asyncio.gather(
            ctx.catalog.maintenance(addon_id), ctx.catalog.similar(addon_id), ctx.catalog.readme(addon_id),
            ctx.catalog.description_html(addon_id), ctx.catalog.description(addon_id),
            ctx.catalog.compare_forks(addon_id, anki or None) if relation or details.get("forks")
            else asyncio.sleep(0, None), return_exceptions=True)
        if isinstance(family, BaseException) or not family or len(family["members"]) < 2:
            family = None  # no other known versions, or the comparison failed: the page works without it
        parent = None
        if family and relation:
            member = next((m for m in family["members"] if m["id"] == relation["id"]), None)
            parent = (member, relation["evidence"]) if member else None
        compatibility, versions, original, copies, downloads = await asyncio.gather(
            ctx.catalog.compatibility(addon_id, anki) if anki else asyncio.sleep(0, None), anki_versions(),
            related([copy_of["id"]] if copy_of else []), related(details.get("duplicates") or []),
            downloadable_packages(addon_id))
        return await page(request, "addon.html", a=details, ai_reasons=ai_use_reasons(card.ai_development, card.ai_tags),
                    maintenance=None if isinstance(maintenance, BaseException) else maintenance,
                    similar=[] if isinstance(similar, BaseException) else similar,
                    readme=None if isinstance(readme, BaseException) else readme,
                    description_html=None if isinstance(description_html, BaseException) else description_html,
                    description=None if isinstance(description, BaseException) else description,
                    author=AuthorSummary.of(details, await author_task),
                    family=family, parent=parent, best=best_values(family["members"]) if family else {},
                    original=original[0] if original else None, copies=copies,
                    anki=anki, compatibility=compatibility, anki_versions=versions,
                    packages={p["min_point_version"]: p for p in downloads},
                    newest_package=max(downloads, key=lambda p: p["min_point_version"] or 0, default=None))

    @app.get("/addon/{addon_id}/alternatives", response_class=HTMLResponse)
    async def alternatives(request: Request, addon_id: int) -> HTMLResponse:
        """A short, shareable link to the AI answer about alternatives, with the similar addons below it."""
        view("alternatives")
        details, filters = await asyncio.gather(ctx.catalog.addon(addon_id), search_filters(request))
        try:
            similar = await ctx.catalog.similar(addon_id, limit=SIMILAR_PAGE)
        except (CatalogUnavailable, ToolFailed):
            similar = []  # the AI answer still works without the list
        return await page(request, "alternatives.html", a=details, filters=filters,
                          q=alternatives_query(details["anki_web"]["title"], addon_id), similar=similar)

    @app.get("/addon/{addon_id}/author", response_class=HTMLResponse)
    async def addon_author(request: Request, addon_id: int) -> HTMLResponse:
        """All addons of the AnkiWeb author of an addon. The URL names an addon: author ids can change between
        snapshots."""
        view("addon_author")
        details = await ctx.catalog.addon(addon_id)
        if not details.get("author"):
            return await page(request, "error.html", 404, title="Not found",
                              message=f"The catalog has no author data for addon {addon_id}.")
        cards = await ctx.catalog.author_addons(addon_id)
        box: dict[str, Any] = {"a": details, "author": AuthorSummary.of(details, [AddonCard.model_validate(c) for c in cards]),
                                "author_page": True}
        author = details["author"]
        named = author.get("github_account") or author.get("github_users") or author.get("forum_users")
        if named and author.get("name"):
            name = author["name"]
            return await page(request, "list.html", title_prefix="Addons by", title=name,
                              tab_title=f"{name}: addons on AnkiWeb",
                              subtitle=f"{AUTHOR_GROUPING} It names the author by this GitHub account, by the owners "
                                       "of the GitHub repositories of their addons, or by the Anki Forum accounts "
                                       "that created the support topics of their addons.", cards=cards, **box)
        title = details["anki_web"]["title"]
        return await page(request, "list.html", title_prefix="Addons by the author of", title=title,
                          title_url=f"/addon/{addon_id}", tab_title=f"{title}: addons by the same author",
                          subtitle=AUTHOR_GROUPING, cards=cards, **box)

    @app.get("/addon/{addon_id}/repository", response_class=HTMLResponse)
    async def addon_repository(request: Request, addon_id: int) -> HTMLResponse:
        """All addons whose code is in the GitHub repository of an addon, the addon itself included."""
        view("addon_repository")
        details = await ctx.catalog.addon(addon_id)
        github = details.get("github") or {}
        user, repo = github.get("user"), github.get("repo")
        if not user or not repo:
            return await page(request, "error.html", 404, title="Not found",
                              message=f"Addon {addon_id} has no GitHub repository.")
        cards = [c for c in (await ctx.catalog.by_author(user))["items"]
                 if (c.get("github_repo") or "").lower() == repo.lower()]
        name = f"{user}/{repo}"
        return await page(request, "list.html", title_prefix="Addons in the GitHub repository", title=name,
                          title_url=f"https://github.com/{quote(user)}/{quote(repo)}", title_new_tab=True,
                          tab_title=f"{name}: addons in the same repository",
                          subtitle="These addons have their code in the same GitHub repository.", cards=cards)

    @app.get("/addon/{addon_id}/history")
    async def addon_history(addon_id: int) -> JSONResponse:
        return JSONResponse(await ctx.catalog.history(addon_id))

    @app.get("/author/{github_user}", response_class=HTMLResponse)
    async def author(request: Request, github_user: str) -> HTMLResponse:
        view("author")
        result = await ctx.catalog.by_author(github_user)
        return await page(request, "list.html", title_prefix="Addons by the GitHub user", title=github_user,
                    title_url=f"https://github.com/{quote(github_user)}", title_new_tab=True,
                    tab_title=f"{github_user}: addons on GitHub",
                    subtitle=f"Addons whose GitHub repository belongs to {github_user}.", cards=result["items"])

    @app.get("/top/{metric}", response_class=HTMLResponse)
    async def top(request: Request, metric: str) -> HTMLResponse:
        if metric not in TOP_METRICS:
            return await page(request, "error.html", 404, title="Not found", message=f"Unknown list: {metric}")
        view("top")
        result = await ctx.catalog.top(metric, 50)
        return await page(request, "list.html", title=TOP_METRICS[metric], subtitle="Top 50 addons.",
                    cards=result["items"], metric=metric)

    @app.get("/authors", response_class=HTMLResponse)
    @app.get("/authors/{metric}", response_class=HTMLResponse)
    async def authors(request: Request, metric: str = "addons") -> HTMLResponse:
        if metric not in AUTHOR_METRICS:
            return await page(request, "error.html", 404, title="Not found", message=f"Unknown list: {metric}")
        view("authors")
        return await page(request, "authors.html", authors=await ctx.catalog.top_authors(metric, 50), metric=metric,
                          author_metrics=AUTHOR_METRICS)

    @app.get("/tags", response_class=HTMLResponse)
    async def tags(request: Request) -> HTMLResponse:
        view("tags")
        all_tags = await ctx.catalog.tags()
        return await page(request, "tags.html", function_tags=[t for t in all_tags if t["group"] == "function"],
                          status_tags=[t for t in all_tags if t["group"] != "function"])

    @app.get("/tag/{name}", response_class=HTMLResponse)
    async def tag(request: Request, name: str, offset: int = 0) -> HTMLResponse:
        tag = await ctx.catalog.tag(name.strip().lower())
        if tag is None:
            return await page(request, "error.html", 404, title="Not found", message=f"Unknown category: {name}")
        view("tag")
        offset = max(offset, 0)
        results = await ctx.catalog.by_tag(tag["name"], limit=TAG_PAGE, offset=offset)
        return await page(request, "tag.html", tag=tag, results=results, offset=offset, page_size=TAG_PAGE,
                          obsolete_hidden=tag["name"] != OBSOLETE_TAG)

    @app.get("/stats", response_class=HTMLResponse)
    async def stats(request: Request) -> HTMLResponse:
        view("stats")
        return await page(request, "stats.html", stats=await ctx.catalog.statistics())

    @app.get("/changes", response_class=HTMLResponse)
    async def changes(request: Request) -> HTMLResponse:
        view("changes")
        return await page(request, "changes.html", diff=await ctx.catalog.changes())

    @app.get("/about", response_class=HTMLResponse)
    async def about(request: Request) -> HTMLResponse:
        view("about")
        return await page(request, "about.html", question_days=ctx.usage.question_days, mcp_version=await mcp_version())

    @app.get("/admin/login", response_class=HTMLResponse)
    async def admin_login_form(request: Request, next_path: Annotated[str, Query(alias="next")] = "") -> HTMLResponse:
        if not ctx.admin_token:
            raise HTTPException(404)
        return await page(request, "admin_login.html", next=admin_next(next_path), error=False)

    @app.post("/admin/login", response_class=HTMLResponse)
    async def admin_login(request: Request, password: str = Form(""),
                          next_path: Annotated[str, Form(alias="next")] = "") -> Response:
        if not ctx.admin_token:
            raise HTTPException(404)
        if not secrets.compare_digest(password.encode(), ctx.admin_token.encode()):
            return await page(request, "admin_login.html", 401, next=admin_next(next_path), error=True)
        response = RedirectResponse(admin_next(next_path), status_code=303)
        response.set_cookie(ADMIN_COOKIE, issue_admin_cookie(), max_age=ADMIN_SESSION_SECONDS, path="/admin",
                            httponly=True, secure=request.url.scheme == "https", samesite="strict")
        return response

    @app.get("/admin/usage", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    async def admin_usage(request: Request) -> HTMLResponse:
        days = [(day, _usage_row(counters)) for day, counters in ctx.usage.daily(30)]
        totals = ctx.usage.totals()
        views = sorted(((k.removeprefix(u.VIEW_PREFIX), v) for k, v in totals.items() if k.startswith(u.VIEW_PREFIX)),
                       key=lambda kv: -kv[1])
        return await page(request, "admin_usage.html", days=days, total=_usage_row(totals), views=views,
                    answered=ctx.usage.answered_daily(30),
                    since=ctx.usage.first_day(), persistent=ctx.usage.persistent,
                    spent_today=ctx.usage.today(u.AI_COST_USD), daily_budget=ctx.daily_budget_usd,
                    spent_month=ctx.usage.this_month(u.AI_COST_USD), monthly_budget=ctx.monthly_budget_usd,
                    paused_until=ctx.ask.budget.resumes_on())

    @app.get("/admin/status", dependencies=[Depends(require_admin)])
    async def admin_status() -> dict[str, Any]:
        """What the app runs with, for scripts such as the /deploy smoke test, which then need no host's log API."""
        human = ctx.human
        return {
            "version": __version__, "commit": ctx.commit, "started_at": started_at, "model": ctx.model,
            "usage": ctx.usage_storage,
            "mcp": {"server": ctx.mcp_server, "dataset": await dataset_date(),
                    "catalog_unavailable": ctx.catalog_unavailable},
            "turnstile": {"state": human.state, "site_key": human.site_key, "session_secret": human.session_secret,
                          "probe": {"state": human.probe_state, "checks": human.probe_results}},
        }

    @app.get("/admin/client-ip", dependencies=[Depends(require_admin)])
    async def admin_client_ip(request: Request) -> dict[str, Any]:
        """What the host's proxy sends and which address the app takes from it, to set the client IP settings."""
        return {"client_ip": ctx.client_ip(request), "source": ctx.client_ip.describe(),
                "host": request.headers.get("host"),
                "request_client": request.client.host if request.client else None, "scheme": request.url.scheme,
                "headers": {name: request.headers[name] for name in PROXY_HEADERS if name in request.headers}}

    @app.get("/admin/questions", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    async def admin_questions(request: Request, offset: int = 0) -> HTMLResponse:
        offset = max(offset, 0)
        return await page(request, "admin_questions.html", questions=ctx.usage.questions(QUESTIONS_PAGE, offset),
                          total=ctx.usage.question_count(), offset=offset, page_size=QUESTIONS_PAGE,
                          days=ctx.usage.question_days)

    @app.get("/admin/questions.jsonl", dependencies=[Depends(require_admin)])
    async def admin_questions_export() -> StreamingResponse:
        lines = (json.dumps(q, ensure_ascii=False) + "\n" for q in ctx.usage.iter_questions())
        return StreamingResponse(lines, media_type="application/x-ndjson",
                                 headers={"Content-Disposition": "attachment; filename=questions.jsonl"})

    @app.get("/admin/questions/{question_id}", response_class=HTMLResponse, dependencies=[Depends(require_admin)])
    async def admin_question(request: Request, question_id: int) -> HTMLResponse:
        question = ctx.usage.question(question_id)
        if question is None:
            raise HTTPException(404)
        return await page(request, "admin_question.html", q=question, answer_html=render_markdown(question["answer"]))

    @app.get("/robots.txt", response_class=PlainTextResponse)
    async def robots() -> str:
        if ctx.noindex:
            return "User-agent: *\nDisallow: /\n"
        return f"User-agent: *\nDisallow: /api/\nDisallow: /admin/\nDisallow: /search\nDisallow: /find\nDisallow: /addon/*/alternatives\nSitemap: {ctx.public_url}/sitemap.xml\n"

    @app.get("/sitemap.xml")
    async def sitemap() -> Response:
        paths = ["/", "/stats", "/changes", "/about", "/tags", *(f"/top/{m}" for m in TOP_METRICS),
                 *(f"/authors/{m}" for m in AUTHOR_METRICS)]
        paths += [f"/tag/{quote(t['name'])}" for t in await ctx.catalog.tags()]
        paths += [f"/addon/{i}" for i in await ctx.catalog.all_addon_ids()]
        urls = "".join(f"<url><loc>{escape(ctx.public_url + p)}</loc></url>" for p in paths)
        xml = ('<?xml version="1.0" encoding="UTF-8"?>'
               f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>')
        return Response(xml, media_type="application/xml")

    return app

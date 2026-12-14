import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

import anthropic
from anki_addons_mcp.bootstrap import create_app as create_mcp_app
from anki_addons_mcp.config import Settings as McpSettings
from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer

from anki_addons_catalog.adapters.claude.llm import ClaudeLlm
from anki_addons_catalog.adapters.mcp.catalog import McpCatalog
from anki_addons_catalog.application.ask import AskService
from anki_addons_catalog.application.catalog import CatalogService
from anki_addons_catalog.application.limits import Budget, RateLimiter
from anki_addons_catalog.application.usage import AI_COST_USD, MEMORY, UsageStats
from anki_addons_catalog.config import Settings
from anki_addons_catalog.domain.ports import CatalogPort, LlmPort
from anki_addons_catalog.interface.web.app import WebContext, create_web_app
from anki_addons_catalog.interface.web.security import ClientIp, HumanCheck, turnstile_state

log = logging.getLogger(__name__)

def _secret(value: object) -> str | None:
    return value.get_secret_value() if value is not None else None  # type: ignore[attr-defined]


def mcp_auth_headers(url: str, hf_token: str | None) -> dict[str, str]:
    """The HF token header for the MCP endpoint. The HF Space proxy reads (and strips) `X-HF-Authorization`, as the
    Gradio client sends it; a plain `Authorization` header goes to the app, and the proxy counts the request as
    anonymous (rate-limited per shared IP). Other hosts (a local MCP server) get `Authorization`."""
    if not hf_token:
        return {}
    host = urlsplit(url).hostname or ""
    header = "X-HF-Authorization" if host.endswith(".hf.space") else "Authorization"
    return {header: f"Bearer {hf_token}"}


def create_mcp_server(settings: Settings) -> MCPServer:
    """The MCP server in-process, over the HF dataset (more settings in `ANKI_MCP_*` variables). The default: when
    the catalog ran on an HF Space, the HF proxy answered its requests to the MCP Space with HTTP 429 in bursts (it
    limited the outgoing IP shared with other Spaces, and `HF_TOKEN` did not lift that limit). In-process, no host's
    outgoing IP matters."""
    token = _secret(settings.hf_token)
    server: MCPServer
    server, _ = create_mcp_app(McpSettings(log_level=settings.log_level, **({"hf_token": token} if token else {})))
    return server


def create_llm(settings: Settings) -> LlmPort:
    client = anthropic.AsyncAnthropic(api_key=_secret(settings.anthropic_api_key))  # None: ANTHROPIC_API_KEY
    fallbacks = settings.fallbacks_enabled and settings.model_profile().fallbacks
    return ClaudeLlm(client, settings.model, settings.effort, settings.max_tokens, fallbacks)


def create_usage(settings: Settings) -> UsageStats:
    """The configured SQLite file, else in memory with a backup in the mounted data directory, else in memory only.
    A data directory set explicitly but not usable is logged: on a new host it usually means a wrong mount path."""
    days = settings.question_days
    if settings.usage_db:
        return UsageStats(settings.usage_db, question_days=days)
    storage = Path(settings.data_dir) if settings.data_dir.strip() else None
    if storage is not None and storage.is_dir() and os.access(storage, os.W_OK):
        return UsageStats(MEMORY, backup=str(storage / "usage.sqlite3"), question_days=days)
    if storage is not None and "data_dir" in settings.model_fields_set:
        log.warning("ANKI_CATALOG_DATA_DIR %s is not a writable directory: usage statistics are kept in memory only",
                    storage)
    return UsageStats(MEMORY, question_days=days)


def log_turnstile(site_key: str | None, secret: str | None, session_secret: str | None) -> None:
    """One `Turnstile:` line on whether the human check is on, with a warning for a half-done configuration."""
    state = turnstile_state(site_key, secret)
    if state == "on":
        log.info("Turnstile: on (site key %s)", site_key)
        if not session_secret:
            log.warning("No ANKI_CATALOG_SESSION_SECRET: every restart makes the Turnstile passes invalid")
    elif state == "off":
        log.info("Turnstile: off")
    else:
        log.warning("Turnstile: %s", state)


def usage_storage(usage: UsageStats) -> str:
    """Where the usage statistics are kept, for the startup log and /admin/status."""
    return f"saved to {usage.backup}" if usage.backup else usage.path if usage.persistent else \
        "in memory (reset on restart)"


def create_app(settings: Settings, catalog: CatalogPort | None = None, llm: LlmPort | None = None) -> FastAPI:
    mcp = None
    mcp_server = "given"  # a catalog passed in, by tests
    if catalog is None and settings.mcp_url:
        headers = mcp_auth_headers(settings.mcp_url, _secret(settings.hf_token))
        log.info("MCP server: %s, %s", settings.mcp_url,
                 f"authenticated with HF_TOKEN ({next(iter(headers))})" if headers else "anonymous")
        mcp = McpCatalog(settings.mcp_url, settings.mcp_timeout_seconds, headers=headers)
        mcp_server = settings.mcp_url
    elif catalog is None:
        log.info("MCP server: in-process")
        mcp_server = "in-process"
        mcp = McpCatalog(create_mcp_server(settings), settings.mcp_timeout_seconds)
    port: CatalogPort = catalog or mcp  # type: ignore[assignment]
    catalog_service = CatalogService(port, settings.mcp_cache_ttl_seconds)
    profile = settings.model_profile()
    pricing = profile.pricing
    log.info("Claude model: %s ($%g/$%g per MTok, effort %s, fallbacks %s)", settings.model, pricing.input_per_mtok,
             pricing.output_per_mtok, settings.effort, "on" if settings.fallbacks_enabled and profile.fallbacks else "off")
    usage = create_usage(settings)
    log.info("Usage statistics: %s", usage_storage(usage))
    budget = Budget(settings.daily_budget_usd, settings.monthly_budget_usd, pricing,
                    spent_today=usage.today(AI_COST_USD), spent_this_month=usage.this_month(AI_COST_USD))
    ask = AskService(port, llm or create_llm(settings), budget,
                     allowed_tools=settings.ai_tools, max_tool_rounds=settings.max_tool_rounds,
                     answer_cache_ttl_seconds=settings.answer_cache_ttl_seconds,
                     snapshot=catalog_service.latest_snapshot, usage=usage)
    turnstile_secret = _secret(settings.turnstile_secret)
    log_turnstile(settings.turnstile_site_key, turnstile_secret, _secret(settings.session_secret))
    human = HumanCheck(settings.turnstile_site_key, turnstile_secret,
                       _secret(settings.session_secret), settings.pass_ttl_seconds)
    client_ip = ClientIp(settings.client_ip_header, settings.proxy_hops, settings.client_ip_hosts.split(","))
    log.info("Client IP: %s", client_ip.describe())
    ctx = WebContext(catalog_port=port, catalog=catalog_service, ask=ask, human=human,
                     limiter=RateLimiter(settings.rate_limit_per_hour), public_url=settings.public_url.rstrip("/"),
                     max_query_chars=settings.max_query_chars, keepalive_seconds=settings.mcp_keepalive_seconds,
                     usage=usage, admin_token=_secret(settings.admin_token),
                     daily_budget_usd=settings.daily_budget_usd,
                     monthly_budget_usd=settings.monthly_budget_usd, usage_save_seconds=settings.usage_save_seconds,
                     client_ip=client_ip, commit=settings.commit, mcp_server=mcp_server, model=settings.model,
                     usage_storage=usage_storage(usage), noindex=settings.noindex)
    if settings.noindex:
        log.info("Search engines: kept out (noindex)")

    async def close() -> None:
        try:
            if mcp:
                await mcp.close()
        finally:
            usage.close()

    return create_web_app(ctx, close=close)

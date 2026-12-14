"""The two targets /deploy can deploy to: the site, what the smoke test expects there, and the host that runs it.

Every script takes the target name (`production` or `staging`), so a deploy to staging can't check production by
mistake. Run the scripts with `uv run python` from the repository root. What depends on the host is in its module
(`flyio.py` for Fly.io), behind the interface in `host.py`.
"""
from dataclasses import dataclass
from typing import Literal

from flyio import FlyApp
from host import Host


@dataclass(frozen=True)
class Target:
    name: str
    site: str
    domain: str | None  # the custom domain, checked as well as the site
    admin_token_var: str  # the admin password in the local .env
    # Turnstile: on with the real keys, on with Cloudflare's test keys (they pass every visitor), or off
    turnstile: Literal["real", "test", "off"]
    any_branch: bool  # the target may run a commit of any branch, not only of main
    indexed: bool  # search engines may index the site; else robots.txt disallows everything (ANKI_CATALOG_NOINDEX)
    host: Host


TARGETS = {
    "production": Target(name="production", site="https://anki-addons-catalog.fly.dev",
                         domain="https://www.anki-addons-catalog.com", admin_token_var="ANKI_CATALOG_ADMIN_TOKEN",
                         turnstile="real", any_branch=False, indexed=True,
                         host=FlyApp(app="anki-addons-catalog", env="production")),
    "staging": Target(name="staging", site="https://anki-addons-catalog-staging.fly.dev", domain=None,
                      admin_token_var="ANKI_CATALOG_STAGING_ADMIN_TOKEN", turnstile="real", any_branch=True,
                      indexed=False, host=FlyApp(app="anki-addons-catalog-staging", env="staging")),
}


def get_target(name: str) -> Target:
    if name not in TARGETS:
        raise SystemExit(f"Unknown target {name!r}: use {' or '.join(TARGETS)}")
    return TARGETS[name]

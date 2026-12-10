"""The two targets /deploy can deploy to: the site, what the smoke test expects there, and the host that runs it.

Every script takes the target name (`production` or `staging`), so a deploy to staging can't check production by
mistake. Run the scripts with `uv run python` from the repository root. What depends on the host is in its module
(`hf.py` for HuggingFace Spaces), behind the interface in `host.py`.
"""
from dataclasses import dataclass
from typing import Literal

from hf import HfSpace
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
    host: Host


TARGETS = {
    "production": Target(name="production", site="https://ya-alex-anki-addons-catalog.hf.space",
                         domain="https://www.anki-addons-catalog.com", admin_token_var="ANKI_CATALOG_ADMIN_TOKEN",
                         turnstile="real", any_branch=False,
                         host=HfSpace(remote="space", space="Ya-Alex/anki-addons-catalog", private=False)),
    "staging": Target(name="staging", site="https://ya-alex-anki-addons-catalog-staging.hf.space", domain=None,
                      admin_token_var="ANKI_CATALOG_STAGING_ADMIN_TOKEN", turnstile="off", any_branch=True,
                      host=HfSpace(remote="space-staging", space="Ya-Alex/anki-addons-catalog-staging",
                                   private=True)),
}


def get_target(name: str) -> Target:
    if name not in TARGETS:
        raise SystemExit(f"Unknown target {name!r}: use {' or '.join(TARGETS)}")
    return TARGETS[name]

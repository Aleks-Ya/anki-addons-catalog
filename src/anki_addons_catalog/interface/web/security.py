import asyncio
import hashlib
import hmac
import logging
import secrets
import socket
import time
import uuid
from collections.abc import Awaitable, Callable, Iterable
from functools import partial
from typing import Any

import httpx
from starlette.requests import Request

log = logging.getLogger(__name__)

PASS_COOKIE = "ai_pass"
SITEVERIFY_HOST = "challenges.cloudflare.com"
SITEVERIFY_URL = f"https://{SITEVERIFY_HOST}/turnstile/v0/siteverify"
SITEVERIFY_TIMEOUT_SECONDS = 10
SITEVERIFY_ATTEMPTS = 2
TOKEN_MAX_CHARS = 2048  # Cloudflare's limit for a widget token
ACTION = "ask"  # the widget's `action`, sent back by siteverify

PROBE_TEST_SECRET = "1x0000000000000000000000000000000AA"  # Cloudflare's documented always-pass test secret
PROBE_CONTROL_URL = "https://www.cloudflare.com/"
PROBE_TIMEOUT_SECONDS = 5
PROBE_INTERVAL_SECONDS = 600
IPV4, IPV6 = "0.0.0.0", "::"  # local addresses that pick the IP version of a connection, not a server to bind


def family_transport(local_address: str) -> httpx.AsyncBaseTransport:
    """A transport that connects only over the IP version of `local_address`."""
    return httpx.AsyncHTTPTransport(local_address=local_address)


async def resolve(host: str) -> list[str]:
    """The addresses of `host`, in the order the resolver returns them, without duplicates."""
    infos = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


async def connect(address: str) -> None:
    """Open a TCP connection to port 443 of `address` and close it."""
    _, writer = await asyncio.open_connection(address, 443)
    writer.close()


FORWARDED_FOR = "x-forwarded-for"


def turnstile_state(site_key: str | None, secret: str | None) -> str:
    """"on", "off", or "off (no <the missing setting>)" when only one of the two settings is set."""
    if site_key and secret:
        return "on"
    if site_key or secret:
        return f"off (no {'ANKI_CATALOG_TURNSTILE_SECRET' if site_key else 'ANKI_CATALOG_TURNSTILE_SITE_KEY'})"
    return "off"


class ClientIp:
    """The visitor's address, from the header the host's proxy sets (`ANKI_CATALOG_CLIENT_IP_HEADER`).

    Each proxy appends the address it saw to X-Forwarded-For, and the visitor can send the header with any entries,
    so only the last `hops` entries are trustworthy: the address is the `hops`-th entry from the right. Another
    header (e.g. CF-Connecting-IP) holds one address. Without the header, or with no header configured, it is the
    TCP peer address.

    Some proxies set the header on some hostnames only (HF's did on `*.hf.space` but not on a custom domain, where
    the visitor's own header arrived unchanged). With `hosts`, the header counts only on those hostnames; requests to
    any other hostname get one shared key, `shared:<host>`, so a faked address doesn't help there.
    """

    def __init__(self, header: str = FORWARDED_FOR, hops: int = 1, hosts: Iterable[str] = ()) -> None:
        if hops < 1:
            raise ValueError(f"hops must be at least 1, not {hops}")
        self.header = header.strip().lower()
        self.hops = hops
        self.hosts = frozenset(h for h in (_hostname(host) for host in hosts) if h)

    @staticmethod
    def host(request: Request) -> str:
        """The hostname the request was sent to, from the Host header."""
        return _hostname(request.headers.get("host", ""))

    def shared(self, request: Request) -> bool:
        """Whether the request came to a hostname whose proxy passes no visitor address."""
        return bool(self.hosts) and self.host(request) not in self.hosts

    def __call__(self, request: Request) -> str:
        if self.shared(request):
            return f"shared:{self.host(request)}"
        value = request.headers.get(self.header, "").strip() if self.header else ""
        if value and self.header == FORWARDED_FOR:
            entries = [entry.strip() for entry in value.split(",")]
            value = entries[-self.hops] if len(entries) >= self.hops else entries[0]  # fewer: all from proxies
        if value:
            return value
        return request.client.host if request.client else "unknown"

    def describe(self) -> str:
        if not self.header:
            source = "TCP peer address"
        elif self.header == FORWARDED_FOR:
            source = f"entry {self.hops} from the right of X-Forwarded-For"
        else:
            source = self.header
        if self.hosts:
            source += f" on {', '.join(sorted(self.hosts))}; other hosts share one limit"
        return source


def _hostname(value: str) -> str:
    """A Host header or a configured hostname without the port, in lower case (an IPv6 literal keeps its brackets)."""
    value = value.strip().lower()
    if value.startswith("["):  # [::1]:8000
        return value.split("]", 1)[0] + "]"
    return value.split(":", 1)[0]


class HumanCheck:
    """Cloudflare Turnstile verification plus a signed, short-lived cookie that marks a verified visitor.

    The cookie is `<expires>.<nonce>.<signature>`; `<expires>.<nonce>` identifies the pass, so the rate limit can count
    questions per pass as well as per IP. Without a Turnstile secret the check is disabled (local development).
    """

    def __init__(self, site_key: str | None, secret: str | None, session_secret: str | None,
                 pass_ttl_seconds: int, transport: httpx.AsyncBaseTransport | None = None,
                 family_transport: Callable[[str], httpx.AsyncBaseTransport] = family_transport) -> None:
        self._secret = secret or None  # an empty secret setting is no secret
        self.state = turnstile_state(site_key or None, self._secret)
        self.site_key = site_key if self._secret else None
        self.session_secret = bool(session_secret)
        self._transport = transport  # for tests
        self._family_transport = family_transport
        self._key = (session_secret or secrets.token_hex(32)).encode()
        self._ttl = pass_ttl_seconds
        self._probe_task: asyncio.Task[None] | None = None
        self._last_probe = float("-inf")
        self.probe_results: dict[str, dict[str, Any]] = {}  # the last probe's checks: ok, seconds, detail

    @property
    def probe_state(self) -> str:
        if self._probe_task is None:
            return "not run"
        return "done" if self._probe_task.done() else "running"

    @property
    def enabled(self) -> bool:
        return self._secret is not None

    def _sign(self, payload: str) -> str:
        return hmac.new(self._key, payload.encode(), hashlib.sha256).hexdigest()

    def issue_pass(self, now: float | None = None) -> str:
        payload = f"{int((now or time.time()) + self._ttl)}.{secrets.token_hex(8)}"
        return f"{payload}.{self._sign(payload)}"

    def pass_id(self, request: Request, now: float | None = None) -> str | None:
        """The id of the visitor's valid, unexpired pass; None without one or with the check disabled."""
        if not self.enabled:
            return None
        payload, _, signature = request.cookies.get(PASS_COOKIE, "").rpartition(".")
        expires, _, nonce = payload.partition(".")
        if not expires.isdigit() or not nonce or not hmac.compare_digest(signature, self._sign(payload)):
            return None
        return payload if int(expires) > (now or time.time()) else None

    def has_pass(self, request: Request, now: float | None = None) -> bool:
        return not self.enabled or self.pass_id(request, now) is not None

    async def verify(self, token: str, ip: str | None) -> bool:
        """Ask Cloudflare whether the widget's token is valid. A network error is retried once with the same
        idempotency key, so Cloudflare does not reject the retry as a reused token. Every failure is logged with
        what Cloudflare answered, or the exception type (httpx timeouts have an empty message)."""
        if not self.enabled:
            return True
        if not token or len(token) > TOKEN_MAX_CHARS:
            return False
        data = {"secret": self._secret, "response": token, "idempotency_key": str(uuid.uuid4())}
        if ip:  # none when the proxy passes no visitor address
            data["remoteip"] = ip
        async with httpx.AsyncClient(timeout=SITEVERIFY_TIMEOUT_SECONDS, transport=self._transport) as http:
            for attempt in range(1, SITEVERIFY_ATTEMPTS + 1):
                started = time.monotonic()
                try:
                    response = await http.post(SITEVERIFY_URL, data=data)
                    break
                except httpx.RequestError as e:
                    log.warning("Turnstile siteverify failed after %.1f s (attempt %d of %d): %r",
                                time.monotonic() - started, attempt, SITEVERIFY_ATTEMPTS, e)
            else:
                self.start_probe()
                return False
        try:
            result = response.json()
        except ValueError:
            result = None
        if response.status_code != 200 or not isinstance(result, dict):
            log.warning("Turnstile siteverify answered HTTP %d: %s", response.status_code, response.text[:200])
            return False
        if not result.get("success"):
            log.warning("Turnstile siteverify rejected the token: error-codes %s, hostname %s",
                        result.get("error-codes"), result.get("hostname"))
            return False
        testing_key = (result.get("metadata") or {}).get("result_with_testing_key")  # test keys send no action
        if not testing_key and result.get("action") != ACTION:
            log.warning("Turnstile siteverify accepted a token for another action: action %r, hostname %s",
                        result.get("action"), result.get("hostname"))
            return False
        return True

    def start_probe(self) -> asyncio.Task[None] | None:
        """Run `probe` in the background: at startup and after a network error, at most once per
        PROBE_INTERVAL_SECONDS. None when the check is disabled or a probe ran recently."""
        now = time.monotonic()
        if not self.enabled or now - self._last_probe < PROBE_INTERVAL_SECONDS:
            return None
        self._last_probe = now
        self._probe_task = asyncio.create_task(self.probe())  # kept on self, so it is not garbage-collected
        return self._probe_task

    async def probe(self) -> None:
        """Log whether the app can reach Cloudflare siteverify: DNS, TCP to each address, HTTPS over IPv4, IPv6 and
        the default route, another Cloudflare site, and whether Cloudflare accepts the secret. One `Turnstile probe:`
        line per check; it never raises. The HTTPS checks send Cloudflare's test secret; only the secret check sends
        the real one, with a dummy token. The results are kept in `probe_results` as well, for /admin/status."""
        self.probe_results = {}
        try:
            addresses = await asyncio.wait_for(resolve(SITEVERIFY_HOST), PROBE_TIMEOUT_SECONDS)
            log.info("Turnstile probe: DNS %s: %s", SITEVERIFY_HOST, ", ".join(addresses))
            self.probe_results["DNS"] = {"ok": True, "seconds": None, "detail": ", ".join(addresses)}
        except Exception as e:  # noqa: BLE001 - a diagnostic logs every error
            log.warning("Turnstile probe: DNS %s failed: %r", SITEVERIFY_HOST, e)
            self.probe_results["DNS"] = {"ok": False, "seconds": None, "detail": repr(e)}
            addresses = []
        checks: list[tuple[str, Callable[[], Awaitable[str]]]] = [
            *((f"TCP {address}:443", partial(self._probe_tcp, address)) for address in addresses),
            ("HTTPS siteverify, default", partial(self._probe_siteverify, None)),
            ("HTTPS siteverify, IPv4", partial(self._probe_siteverify, IPV4)),
            ("HTTPS siteverify, IPv6", partial(self._probe_siteverify, IPV6)),
            (f"HTTPS {PROBE_CONTROL_URL}", self._probe_control),
            ("secret", self._probe_secret),
        ]
        await asyncio.gather(*(self._timed(name, check) for name, check in checks))

    async def _timed(self, name: str, check: Callable[[], Awaitable[str]]) -> None:
        started = time.monotonic()
        try:
            detail = await asyncio.wait_for(check(), PROBE_TIMEOUT_SECONDS)
            seconds = time.monotonic() - started
            log.info("Turnstile probe: %s ok in %.2f s%s", name, seconds, detail)
            self.probe_results[name] = {"ok": True, "seconds": round(seconds, 2), "detail": detail.removeprefix(": ")}
        except Exception as e:  # noqa: BLE001 - a diagnostic logs every error
            seconds = time.monotonic() - started
            log.warning("Turnstile probe: %s failed after %.1f s: %r", name, seconds, e)
            self.probe_results[name] = {"ok": False, "seconds": round(seconds, 1), "detail": repr(e)}

    @staticmethod
    async def _probe_tcp(address: str) -> str:
        await connect(address)
        return ""

    async def _probe_siteverify(self, local_address: str | None) -> str:
        """siteverify over the IP version of `local_address`, or the default route (the transport of `verify`)."""
        transport = self._family_transport(local_address) if local_address else self._transport
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS, transport=transport) as http:
            response = await http.post(SITEVERIFY_URL, data={"secret": PROBE_TEST_SECRET, "response": "probe"})
        return f": HTTP {response.status_code}, success {response.json().get('success')}"

    async def _probe_secret(self) -> str:
        """siteverify with the real secret and a dummy token: a valid secret makes Cloudflare reject only the token."""
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS, transport=self._transport) as http:
            response = await http.post(SITEVERIFY_URL, data={"secret": self._secret, "response": "probe"})
        result = response.json()
        codes = result.get("error-codes") or []
        if result.get("success"):
            return ": a test secret, it accepts every token"
        if codes == ["invalid-input-response"]:
            return ": accepted by Cloudflare"
        if "invalid-input-secret" in codes:
            raise ValueError("Cloudflare rejected ANKI_CATALOG_TURNSTILE_SECRET: it is not the secret key of a widget")
        raise ValueError(f"unexpected answer: HTTP {response.status_code}, error-codes {codes}")

    async def _probe_control(self) -> str:
        async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_SECONDS, transport=self._transport) as http:
            response = await http.head(PROBE_CONTROL_URL)
        return f": HTTP {response.status_code}"

    @property
    def ttl_seconds(self) -> int:
        return self._ttl

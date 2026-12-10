from typing import Any

import httpx
import pytest

from anki_addons_catalog.interface.web import security
from anki_addons_catalog.interface.web.security import IPV6, PROBE_TEST_SECRET, HumanCheck

pytestmark = pytest.mark.anyio

V4, V6 = "192.0.2.1", "2001:db8::1"  # documentation addresses


def probe_lines(caplog: pytest.LogCaptureFixture) -> dict[str, tuple[str, str]]:
    """The `Turnstile probe:` lines by check name, as (level, text)."""
    lines = {}
    for record in caplog.records:
        message = record.getMessage()
        if message.startswith("Turnstile probe: "):
            text = message.removeprefix("Turnstile probe: ")
            name = text.split(" ok in ")[0].split(" failed")[0].split(": ")[0]
            lines[name] = (record.levelname, text)
    return lines


def prober(monkeypatch: pytest.MonkeyPatch, fail_v6: bool = True,
           fail_dns: bool = False) -> tuple[HumanCheck, list[dict[str, str]]]:
    """A HumanCheck whose network is fake: TCP and HTTPS over IPv6 fail when `fail_v6`, the rest works."""
    sent: list[dict[str, str]] = []

    async def resolve(host: str) -> list[str]:
        if fail_dns:
            raise OSError("Name or service not known")
        return [V6, V4]

    async def connect(address: str) -> None:
        if fail_v6 and ":" in address:
            raise TimeoutError

    def handler(local_address: str | None) -> httpx.MockTransport:
        def handle(request: httpx.Request) -> httpx.Response:
            if fail_v6 and local_address == IPV6:
                raise httpx.ConnectTimeout("")
            if request.method == "POST":
                sent.append(dict(httpx.QueryParams(request.content.decode())))
                return httpx.Response(200, json={"success": True})
            return httpx.Response(200)
        return httpx.MockTransport(handle)

    monkeypatch.setattr(security, "resolve", resolve)
    monkeypatch.setattr(security, "connect", connect)
    human = HumanCheck("site", "the-real-secret", "s", 3600, transport=handler(None), family_transport=handler)
    return human, sent


async def test_probe_logs_each_check(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    human, sent = prober(monkeypatch)
    await human.probe()
    lines = probe_lines(caplog)
    assert lines["DNS challenges.cloudflare.com"] == ("INFO", f"DNS challenges.cloudflare.com: {V6}, {V4}")
    assert lines[f"TCP {V4}:443"][0] == "INFO" and lines[f"TCP {V6}:443"][0] == "WARNING"
    assert "TimeoutError" in lines[f"TCP {V6}:443"][1]
    assert lines["HTTPS siteverify, default"][0] == "INFO"
    assert "HTTP 200, success True" in lines["HTTPS siteverify, IPv4"][1]
    assert lines["HTTPS siteverify, IPv6"][0] == "WARNING" and "ConnectTimeout" in lines["HTTPS siteverify, IPv6"][1]
    assert lines["HTTPS https://www.cloudflare.com/"][0] == "INFO"
    assert lines["secret"] == ("INFO", lines["secret"][1]) and "a test secret" in lines["secret"][1]
    assert {form["secret"] for form in sent} == {PROBE_TEST_SECRET, "the-real-secret"}  # the real one only to check it
    assert "the-real-secret" not in caplog.text
    results = human.probe_results
    assert results["DNS"] == {"ok": True, "seconds": None, "detail": f"{V6}, {V4}"}
    assert results["HTTPS siteverify, default"]["ok"] and results["HTTPS siteverify, IPv4"]["detail"] == (
        "HTTP 200, success True")
    assert not results["HTTPS siteverify, IPv6"]["ok"] and "ConnectTimeout" in results["HTTPS siteverify, IPv6"]["detail"]
    assert results["secret"]["ok"] and "a test secret" in results["secret"]["detail"]
    assert "the-real-secret" not in str(results)


async def test_probe_never_raises(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    human, _ = prober(monkeypatch, fail_dns=True)
    await human.probe()
    lines = probe_lines(caplog)
    assert lines["DNS challenges.cloudflare.com"][0] == "WARNING" and not any(n.startswith("TCP") for n in lines)
    assert "HTTPS siteverify, IPv4" in lines
    assert not human.probe_results["DNS"]["ok"] and "Name or service not known" in human.probe_results["DNS"]["detail"]


@pytest.mark.parametrize(("answer", "level", "text"), [
    ({"success": False, "error-codes": ["invalid-input-response"]}, "INFO", "accepted by Cloudflare"),
    ({"success": False, "error-codes": ["invalid-input-secret"]}, "WARNING", "Cloudflare rejected"),
    ({"success": False, "error-codes": ["internal-error"]}, "WARNING", "['internal-error']"),
])
async def test_probe_checks_the_secret(answer: dict[str, Any], level: str, text: str,
                                       caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO")
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=answer))
    human = HumanCheck("site", "the-real-secret", "s", 3600, transport=transport)
    await human._timed("secret", human._probe_secret)
    level_name, line = probe_lines(caplog)["secret"]
    assert level_name == level and text in line and "the-real-secret" not in caplog.text


def test_an_empty_secret_turns_the_check_off() -> None:
    human = HumanCheck("site", "", "s", 3600)
    assert not human.enabled and human.site_key is None


async def test_a_network_error_starts_one_probe_per_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    probes: list[Any] = []

    async def probe(self: HumanCheck) -> None:
        probes.append(self)
    monkeypatch.setattr(HumanCheck, "probe", probe)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("")
    human = HumanCheck("site", "secret", "s", 3600, transport=httpx.MockTransport(handler))

    assert not await human.verify("token", "1.2.3.4")
    assert human._probe_task is not None
    await human._probe_task
    assert not await human.verify("token", "1.2.3.4")  # within PROBE_INTERVAL_SECONDS
    assert len(probes) == 1


async def test_no_probe_when_turnstile_is_off() -> None:
    assert HumanCheck("site", None, "s", 3600).start_probe() is None


def ip_request(headers: dict[str, str], peer: str | None = "10.0.0.9") -> Any:
    from starlette.requests import Request
    return Request({"type": "http", "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
                    "client": (peer, 1234) if peer else None})


@pytest.mark.parametrize(("forwarded", "hops", "expected"), [
    ("1.1.1.1", 1, "1.1.1.1"),
    ("6.6.6.6, 1.1.1.1", 1, "1.1.1.1"),  # the visitor faked the first entry
    ("6.6.6.6,1.1.1.1 ,  10.0.0.2", 2, "1.1.1.1"),
    ("1.1.1.1, 10.0.0.2", 3, "1.1.1.1"),  # fewer entries than proxies: all came from proxies
    ("  ", 1, "10.0.0.9"),
])
def test_client_ip_from_forwarded_for(forwarded: str, hops: int, expected: str) -> None:
    assert security.ClientIp("X-Forwarded-For", hops)(ip_request({"X-Forwarded-For": forwarded})) == expected


def test_client_ip_from_another_header_or_the_peer() -> None:
    headers = {"X-Forwarded-For": "6.6.6.6", "CF-Connecting-IP": " 1.1.1.1 "}
    assert security.ClientIp("cf-connecting-ip")(ip_request(headers)) == "1.1.1.1"
    assert security.ClientIp("cf-connecting-ip")(ip_request({"X-Forwarded-For": "6.6.6.6"})) == "10.0.0.9"
    assert security.ClientIp("")(ip_request(headers)) == "10.0.0.9"
    assert security.ClientIp()(ip_request({})) == "10.0.0.9"
    assert security.ClientIp()(ip_request({}, peer=None)) == "unknown"


SPACE = "ya-alex-anki-addons-catalog.hf.space"


@pytest.mark.parametrize("host", [SPACE, f"{SPACE}:443", "YA-ALEX-Anki-Addons-Catalog.hf.space"])
def test_client_ip_on_an_allowed_host(host: str) -> None:
    client_ip = security.ClientIp(hosts=[f" {SPACE} ", ""])
    request = ip_request({"Host": host, "X-Forwarded-For": "6.6.6.6, 1.1.1.1"})
    assert client_ip(request) == "1.1.1.1" and not client_ip.shared(request)


@pytest.mark.parametrize(("host", "key"), [("www.anki-addons-catalog.com", "shared:www.anki-addons-catalog.com"),
                                           ("www.anki-addons-catalog.com:80", "shared:www.anki-addons-catalog.com"),
                                           ("[::1]:8000", "shared:[::1]"), ("", "shared:")])
def test_client_ip_shared_on_other_hosts(host: str, key: str) -> None:
    """A proxy that passes no address there: the visitor's own header must not choose the rate-limit key."""
    client_ip = security.ClientIp(hosts=[SPACE])
    for fake in ("6.6.6.6", "7.7.7.7"):
        request = ip_request({"Host": host, "X-Forwarded-For": fake})
        assert client_ip(request) == key and client_ip.shared(request)


def test_client_ip_without_hosts_trusts_every_host() -> None:
    request = ip_request({"Host": "www.anki-addons-catalog.com", "X-Forwarded-For": "1.1.1.1"})
    assert security.ClientIp(hosts=[" ", ""])(request) == "1.1.1.1"
    assert not security.ClientIp()(request).startswith("shared")


def test_client_ip_describe() -> None:
    assert security.ClientIp().describe() == "entry 1 from the right of X-Forwarded-For"
    assert security.ClientIp("x-forwarded-for", 2).describe() == "entry 2 from the right of X-Forwarded-For"
    assert security.ClientIp("CF-Connecting-IP").describe() == "cf-connecting-ip"
    assert security.ClientIp(" ").describe() == "TCP peer address"
    assert security.ClientIp(hosts=["b.hf.space", "A.hf.space:443"]).describe() == (
        "entry 1 from the right of X-Forwarded-For on a.hf.space, b.hf.space; other hosts share one limit")
    with pytest.raises(ValueError, match="at least 1"):
        security.ClientIp(hops=0)


@pytest.mark.parametrize(("site_key", "secret", "state"), [
    ("0x4", "sec", "on"),
    ("0x4", None, "off (no ANKI_CATALOG_TURNSTILE_SECRET)"),
    ("0x4", "", "off (no ANKI_CATALOG_TURNSTILE_SECRET)"),
    (None, "sec", "off (no ANKI_CATALOG_TURNSTILE_SITE_KEY)"),
    (None, None, "off"),
])
def test_turnstile_state(site_key: str | None, secret: str | None, state: str) -> None:
    human = HumanCheck(site_key, secret, None, 3600)
    assert human.state == state and not human.session_secret
    assert HumanCheck(site_key, secret, "s", 3600).session_secret


async def test_probe_state(monkeypatch: pytest.MonkeyPatch) -> None:
    human, _ = prober(monkeypatch)
    assert human.probe_state == "not run"
    task = human.start_probe()
    assert task is not None and human.probe_state == "running"
    await task
    assert human.probe_state == "done" and human.probe_results

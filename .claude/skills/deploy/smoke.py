"""Smoke-test the Space after /deploy: health and version, the main pages, the MCP server, Turnstile and optionally
AI search.

Usage: uv run python smoke.py <target-sha> <production|staging> [--page <path>[=<text>]]... [--ask <question>]
Run from the repository root. Reads the stored HF token (staging is private) and the admin password from `.env`
itself, so no secret appears in a command or in the output. Prints one "PASS|FAIL <check>: <detail>" line per check
and exits 0 when all pass, 1 otherwise.
--page also checks a page the deployed commit changed: it must return 200 and, with `=<text>`, contain the text.
A --page path may have a query: the text starts at the "=" after the last parameter's value, e.g.
--page "/search?q=kanji=Ask the AI".
Turnstile must be as the target sets it (`space.py`). On production it is on with the real keys: the search page has
the real site key, and the run log since the last start says "Turnstile: on" and has the probe lines of siteverify and
of the secret. With Cloudflare's test keys, which pass every token, /api/verify must also issue a pass for a dummy
token. On staging it is off: the search page has no site key, and the log says "Turnstile: off".
--ask asks the AI search one question as the admin, which skips Turnstile and the rate limit (the daily budget still
applies). It costs a few cents of Claude credits.
"""
import argparse
import base64
import ipaddress
import json
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from space import Target, get_target, git, hf_token, version_at

ADDON = 1374772155  # Image Occlusion Enhanced
TEST_SITE_KEY = "1x00000000000000000000AA"  # Cloudflare's always-pass test site key
FAKE_IP = "203.0.113.7"  # a documentation address, sent as X-Forwarded-For: the app must not take it
TURNSTILE_REQUIRED = ("HTTPS siteverify, default", "secret")  # the probe checks that decide whether Turnstile works
Check = tuple[bool, str]
_SITE_KEY = re.compile(r'data-site-key="([^"]*)"')
_PROBE = re.compile(r"(?P<name>.+?) (?P<result>ok in|failed after) ")
# A path with an optional query whose values hold no "=", then an optional "=<text>".
_PAGE = re.compile(r"(?P<path>[^?=]*(\?[^=&]*=[^=&]*(&[^=&]*=[^=&]*)*)?)(=(?P<text>.*))?", re.DOTALL)


def page_spec(spec: str) -> tuple[str, str]:
    """The path and the expected text ("" for none) of a --page argument."""
    match = _PAGE.fullmatch(spec)
    if not match:
        raise ValueError(f"bad --page {spec!r}: the query must be key=value pairs")
    return match["path"], match["text"] or ""


def fetch(url: str, headers: dict[str, str], timeout: int = 60, form: dict[str, str] | None = None) -> tuple[int, str]:
    """The status and body of a GET, or of a POST of `form`; status 0 when there is no HTTP response."""
    data = urllib.parse.urlencode(form).encode() if form is not None else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data, headers), timeout=timeout) as response:
            return response.status, response.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")
    except (urllib.error.URLError, TimeoutError) as e:
        return 0, str(e)


def health(status: int, body: str, version: str, sha: str | None = None) -> Check:
    """Checks /healthz: the version of the deployed commit, and the commit itself when the image knows it (a build
    with the GIT_SHA build arg; HF builds don't have it)."""
    try:
        data = json.loads(body)
    except ValueError:
        return False, f"HTTP {status}, not JSON: {body[:200]}"
    if data.get("status") != "ok" or data.get("version") != version:
        return False, f"HTTP {status}, {data}, expected version {version}"
    commit = data.get("commit")
    if commit is None:
        return True, f"version {version}"
    if sha is not None and commit != sha:
        return False, f"commit {commit}, expected {sha}"
    return True, f"version {version}, commit {commit[:7]}"


def contains(status: int, body: str, text: str, what: str) -> Check:
    count = body.count(text)
    return status == 200 and count > 0, f"HTTP {status}, {count} {what}"


def ok_status(status: int, _body: str) -> Check:
    return status == 200, f"HTTP {status}"


def locked_version(lock: str, package: str = "anki-addons-mcp") -> str | None:
    return next((p["version"] for p in tomllib.loads(lock)["package"] if p["name"] == package), None)


def about(status: int, body: str, version: str | None) -> Check:
    expected = f"MCP server</a> (v{version})"
    if status != 200 or expected not in body:
        return False, f"HTTP {status}, no '{expected}' (an old image?)"
    return True, f"shows v{version}"


def since_last_start(lines: list[str]) -> list[str]:
    starts = [i for i, line in enumerate(lines) if line.startswith("===== Application Startup")]
    return lines[starts[-1]:] if starts else lines


def mcp_log(lines: list[str]) -> Check:
    """Checks the run log since the last start: the MCP server must run in-process."""
    lines = since_last_start(lines)
    server = next((line.split("MCP server: ", 1)[1] for line in lines if "MCP server: " in line), None)
    notes = ["dataset loaded" if any("Dataset loaded" in line for line in lines) else "dataset not loaded yet"]
    unavailable = sum("Catalog unavailable" in line for line in lines)
    if unavailable:
        notes.append(f"{unavailable} 'Catalog unavailable' warnings")
    if server is None:
        return False, "no 'MCP server:' line in the log since the last start"
    if server != "in-process":
        return False, f"remote MCP server {server}: the Space variable ANKI_CATALOG_MCP_URL is set"
    return True, ", ".join(["in-process", *notes])


def site_key(status: int, body: str, turnstile: str) -> Check:
    """Checks the search page: its AI section has the Turnstile site key of the `turnstile` mode ("real", "test" or
    "off": no key)."""
    match = _SITE_KEY.search(body)
    if status != 200 or match is None:
        return False, f"HTTP {status}, no AI section"
    key = match[1]
    if turnstile == "off":
        return (True, "off") if not key else (False, f"{key}, expected none: Turnstile should be off")
    if not key:
        return False, "empty: Turnstile is off, see the Turnstile log check"
    if (key == TEST_SITE_KEY) != (turnstile == "test"):
        expected = "the test site key" if turnstile == "test" else "the real site key, not the test one"
        return False, f"{key}, expected {expected}"
    return True, key


def turnstile_log(lines: list[str], turnstile: str) -> Check:
    """Checks the run log since the last start against the `turnstile` mode. "off": the log says so, without a
    warning about a half-done setup. "real" or "test": Turnstile is on, siteverify is reachable and Cloudflare accepts
    the secret (a test secret only for "test"). Other failed probe checks are only reported."""
    lines = since_last_start(lines)
    state = next((line.split("Turnstile: ", 1)[1] for line in lines if "Turnstile: " in line), None)
    if state is None:
        return False, "no 'Turnstile:' line in the log since the last start"
    if turnstile == "off":
        return (True, "off") if state == "off" else (False, f"Turnstile {state}, expected off")
    if not state.startswith("on"):
        return False, f"Turnstile {state}"
    probes = {}
    for line in lines:
        match = _PROBE.match(line.partition("Turnstile probe: ")[2])
        if match:
            probes[match["name"]] = (match["result"] == "ok in", line.partition("Turnstile probe: ")[2])
    for name in TURNSTILE_REQUIRED:
        if name not in probes:
            return False, f"no 'Turnstile probe: {name}' line yet"
        if not probes[name][0]:
            return False, probes[name][1]
    secret = probes["secret"][1]
    test = turnstile == "test"
    if ("test secret" in secret) != test:
        return False, f"{secret}, expected {'a test secret' if test else 'the real secret'}"
    notes = ["on", "siteverify reachable", "test secret" if test else "secret accepted"]
    notes += [f"{name} failed" for name, (ok, _) in probes.items() if not ok]
    if any("No ANKI_CATALOG_SESSION_SECRET" in line for line in lines):
        notes.append("no ANKI_CATALOG_SESSION_SECRET")
    return True, ", ".join(notes)


def verify_pass(status: int, body: str) -> Check:
    """Checks the answer of /api/verify to a dummy token, which Cloudflare's test secret accepts."""
    try:
        ok = json.loads(body).get("ok") is True
    except (ValueError, AttributeError):
        ok = False
    return status == 200 and ok, f"HTTP {status}: {body[:200]}"


def parse_sse(text: str) -> list[tuple[str, Any]]:
    events = []
    for block in text.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "event" in fields:
            events.append((fields["event"], json.loads(fields.get("data", "null"))))
    return events


def answer(events: list[tuple[str, Any]], token_var: str) -> Check:
    names = [name for name, _ in events if name != "text"]
    if names == ["verify"]:
        return False, f"asked for Turnstile: the local {token_var} is not the Space's ANKI_CATALOG_ADMIN_TOKEN"
    errors = [data for name, data in events if name == "error"]
    if errors:
        return False, f"error: {errors[0]}"
    cards = next((data for name, data in events if name == "addons"), None)
    if names[-3:] != ["answer", "addons", "done"] or not cards or not cards["count"]:
        return False, f"events end with {names[-4:]}, {cards['count'] if cards else 0} cards"
    summaries = cards["html"].count('class="summary"')
    return True, f"{cards['count']} cards, {summaries} with a summary"


def client_ip(status: int, body: str) -> Check:
    """Checks /admin/client-ip, asked with a fake X-Forwarded-For: the app must take the address the proxy saw, not
    the visitor's fake one, and not a proxy's internal one (all visitors would share one rate limit)."""
    if status == 404:
        return False, "HTTP 404: no /admin/client-ip (a version before it?) or no ANKI_CATALOG_ADMIN_TOKEN on the Space"
    try:
        data = json.loads(body)
        address = ipaddress.ip_address(data["client_ip"])
    except (ValueError, KeyError, TypeError):
        return False, f"HTTP {status}: {body[:200]}"
    detail = f"{address} ({data.get('source')}), headers {data.get('headers')}"
    if str(address) == FAKE_IP:
        return False, f"the visitor's fake address: {detail}; set ANKI_CATALOG_PROXY_HOPS or _CLIENT_IP_HEADER"
    if not address.is_global:
        return False, f"not a public address: {detail}; set ANKI_CATALOG_PROXY_HOPS or _CLIENT_IP_HEADER"
    return True, detail


def env_value(text: str, name: str) -> str | None:
    for line in text.splitlines():
        key, _, value = line.partition("=")
        if key.strip() == name:
            return value.strip().strip("'\"")
    return None


def run_log(space: str) -> list[str]:
    result = subprocess.run(["uv", "run", "hf", "spaces", "logs", space],
                            capture_output=True, text=True, timeout=120, check=True)
    return result.stdout.splitlines()


def checks(sha: str, space: Target, pages: list[str], question: str | None) -> list[tuple[str, Check]]:
    headers = {}
    if space.private:
        headers["X-HF-Authorization"] = f"Bearer {hf_token()}"  # the Space proxy; Authorization stays for the admin

    def get(path: str, timeout: int = 60) -> tuple[int, str]:
        return fetch(space.site + path, headers, timeout)

    version = version_at(sha)
    results = [("healthz", health(*get("/healthz"), version, sha))]
    if space.domain:
        results.append(("domain healthz", health(*fetch(space.domain + "/healthz", {}), version, sha)))
    search = get("/search?q=image+occlusion")
    results += [
        ("home", contains(*get("/"), "Highest rated", "'Highest rated'")),
        ("search", contains(*search, 'class="card"', "cards")),
        ("Turnstile site key", site_key(*search, space.turnstile)),
        ("addon page", ok_status(*get(f"/addon/{ADDON}"))),
        ("top page", ok_status(*get("/top/rating"))),
    ]
    mcp = locked_version(git("show", f"{sha}:uv.lock"))
    results.append((f"about: anki-addons-mcp {mcp}", about(*get("/about"), mcp)))
    try:
        lines = run_log(space.space)
        results += [("MCP server log", mcp_log(lines)), ("Turnstile log", turnstile_log(lines, space.turnstile))]
    except (subprocess.SubprocessError, OSError) as e:
        results.append(("run log", (False, f"cannot read the run log: {e}")))
    login = admin_login(space)
    for name, base in (("client IP", space.site), ("domain client IP", space.domain)):
        if base and login:
            fake = {"X-Forwarded-For": FAKE_IP}
            results.append((name, client_ip(*fetch(base + "/admin/client-ip", headers | login | fake))))
        elif base:
            results.append((name, (False, f"no {space.admin_token_var} in .env")))
    if space.turnstile == "test":
        results.append(("Turnstile pass", verify_pass(*fetch(space.site + "/api/verify", headers,
                                                             form={"token": "XXXX.DUMMY.TOKEN.XXXX"}))))
    for spec in pages:
        path, text = page_spec(spec)
        results.append((f"page {path}", contains(*get(path), text, repr(text)) if text else ok_status(*get(path))))
    if question:
        results.append((f"ask {question!r}", ask(space, headers, question)))
    return results


def admin_login(space: Target) -> dict[str, str]:
    """The admin's Basic auth header, with the password from `.env`; empty when it is not there."""
    with open(".env") as f:
        password = env_value(f.read(), space.admin_token_var)
    if not password:
        return {}
    return {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}


def ask(space: Target, headers: dict[str, str], question: str) -> Check:
    login = admin_login(space)
    if not login:
        return False, f"no {space.admin_token_var} in .env"
    status, body = fetch(f"{space.site}/api/ask?q={urllib.parse.quote_plus(question)}", headers | login, timeout=180)
    if status != 200:
        return False, f"HTTP {status}: {body[:200]}"
    return answer(parse_sse(body), space.admin_token_var)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("sha")
    parser.add_argument("target", choices=["production", "staging"])
    parser.add_argument("--page", action="append", default=[])
    parser.add_argument("--ask")
    args = parser.parse_args()
    try:
        for spec in args.page:
            page_spec(spec)
    except ValueError as e:
        print(f"FAIL page: {e}")
        return 1
    results = checks(args.sha, get_target(args.target), args.page, args.ask)
    for name, (ok, detail) in results:
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True)
    return 0 if all(ok for _, (ok, _) in results) else 1


if __name__ == "__main__":
    sys.exit(main())

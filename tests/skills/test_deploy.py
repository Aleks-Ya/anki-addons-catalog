import json

import hf
import preconditions
import pytest
import smoke
import wait_running
from host import Host, Status
from target import TARGETS, get_target

TARGET = "a" * 40
PREVIOUS = "b" * 40


def build_log(sha: str, *steps: str) -> list[str]:
    return ["===== Build Queued at 2026-11-08 09:00:00 / Commit SHA: old1234 =====", "--> COPY src /app/src",
            "DONE 0.1s", f"===== Build Queued at 2026-11-08 10:00:00 / Commit SHA: {sha[:7]} =====", *steps]


def test_check_build_fresh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hf, "changed", lambda previous, target, paths: True)
    assert hf.check_build_log(build_log(TARGET, "--> COPY src /app/src", "DONE 0.2s"), TARGET, PREVIOUS) == []


def test_check_build_cached_copy_of_changed_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hf, "changed", lambda previous, target, paths: paths == ["src"])
    lines = build_log(TARGET, "--> COPY pyproject.toml uv.lock /app/", "CACHED", "--> COPY src /app/src", "CACHED",
                      "--> COPY --from=uv /uv /bin/uv", "CACHED")
    assert hf.check_build_log(lines, TARGET, PREVIOUS) == [
        "'COPY src /app/src' was CACHED although src changed since bbbbbbb"]


def test_check_build_other_commit() -> None:
    assert hf.check_build_log(build_log("c" * 40), TARGET, PREVIOUS) == ["the latest build is for ccccccc, not aaaaaaa"]
    assert hf.check_build_log([], TARGET, PREVIOUS) == ["no build found in the log"]


def test_preconditions_committed() -> None:
    assert preconditions.committed("") == (True, "clean tree")
    assert preconditions.committed("M src/app.py\n M tests/a.py\n?? notes.txt") == (
        False, "M src/app.py, M tests/a.py, ?? notes.txt")


@pytest.mark.parametrize(("remote_ok", "clean", "code"), [(True, True, 0), (False, True, 1), (False, False, 1),
                                                          (True, False, 2)])
def test_preconditions_exit_code(remote_ok: bool, clean: bool, code: int) -> None:
    assert preconditions.exit_code(remote_ok, clean) == code


def test_get_target() -> None:
    assert get_target("staging").any_branch and not get_target("production").any_branch
    assert all(isinstance(t.host, Host) and t.name == name for name, t in TARGETS.items())
    with pytest.raises(SystemExit):
        get_target("prod")


def test_hf_space_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hf, "token", lambda: "hf_x")
    assert hf.HfSpace("space-staging", "o/s", private=True).headers() == {"X-HF-Authorization": "Bearer hf_x"}
    assert hf.HfSpace("space", "o/p", private=False).headers() == {}


@pytest.mark.parametrize(("stage", "state"), [("RUNNING", "running"), ("BUILDING", "starting"),
                                              ("RUNNING_BUILDING", "starting"), ("APP_STARTING", "starting"),
                                              ("BUILD_ERROR", "error"), ("RUNTIME_ERROR", "error")])
def test_hf_state(stage: str, state: str) -> None:
    assert hf.state(stage) == state


@pytest.mark.parametrize(("remote", "stage", "running", "fast_forward", "known", "mode"), [
    (TARGET, "RUNNING", TARGET, True, False, "none"),
    (TARGET, "BUILDING", PREVIOUS, True, False, "push"),  # pushed before, but not running yet
    (None, "NO_APP_FILE", None, False, False, "push"),  # an empty Space
    (PREVIOUS, "RUNNING", PREVIOUS, True, False, "push"),
    (PREVIOUS, "RUNNING", PREVIOUS, False, True, "rollback"),
    (PREVIOUS, "RUNNING", PREVIOUS, False, False, "foreign"),
])
def test_plan_push_decide(remote: str | None, stage: str, running: str | None, fast_forward: bool, known: bool,
                          mode: str) -> None:
    assert hf.decide(TARGET, remote, stage, running, fast_forward, known) == mode


def test_plan_push_command() -> None:
    assert hf.command("push", TARGET, PREVIOUS, "space-staging") == f"git push space-staging {TARGET}:refs/heads/main"
    assert hf.command("rollback", TARGET, PREVIOUS, "space-staging") == (
        f"git push --force-with-lease=refs/heads/main:{PREVIOUS} space-staging {TARGET}:refs/heads/main")


class FakeHost:
    """A host that reports the given statuses in turn."""
    def __init__(self, *statuses: tuple[str, str | None]) -> None:
        self.statuses = [Status(stage, sha, hf.state(stage)) for stage, sha in statuses]

    def status(self) -> Status:
        return self.statuses.pop(0)


@pytest.mark.parametrize(("statuses", "restarted", "code"), [
    ([("RUNNING", PREVIOUS), ("BUILDING", PREVIOUS), ("RUNNING", TARGET)], False, 0),
    ([("RUNNING", TARGET), ("APP_STARTING", TARGET), ("RUNNING", TARGET)], True, 0),  # the old container first
    ([("BUILDING", PREVIOUS), ("BUILD_ERROR", TARGET)], False, 1),
    ([("RUNNING", PREVIOUS)] * 3, False, 2),
])
def test_wait_running(monkeypatch: pytest.MonkeyPatch, statuses: list[tuple[str, str | None]], restarted: bool,
                      code: int) -> None:
    host = FakeHost(*statuses)
    monkeypatch.setattr(wait_running, "ATTEMPTS", len(statuses))
    monkeypatch.setattr(wait_running.time, "sleep", lambda seconds: None)
    assert wait_running.main(TARGET, host, restarted) == code  # type: ignore[arg-type]
    assert host.statuses == []


def test_health() -> None:
    assert smoke.health(200, '{"status": "ok", "version": "0.7.0"}', "0.7.0") == (True, "version 0.7.0")
    assert not smoke.health(200, '{"status": "ok", "version": "0.6.0"}', "0.7.0")[0]
    assert not smoke.health(503, "<html>Starting</html>", "0.7.0")[0]
    with_commit = '{"status": "ok", "version": "0.7.0", "commit": "abc1234def"}'
    assert smoke.health(200, with_commit, "0.7.0", "abc1234def") == (True, "version 0.7.0, commit abc1234")
    assert smoke.health(200, with_commit, "0.7.0", "fff") == (False, "commit abc1234def, expected fff")
    assert smoke.health(200, with_commit, "0.7.0")[0]  # local_check: no expected commit
    assert smoke.health(200, '{"status": "ok", "version": "0.7.0"}', "0.7.0", "abc") == (True, "version 0.7.0")


def test_contains_and_status() -> None:
    assert smoke.contains(200, '<a class="card"></a><a class="card"></a>', 'class="card"', "cards") == (
        True, "HTTP 200, 2 cards")
    assert not smoke.contains(200, "", 'class="card"', "cards")[0]
    assert not smoke.contains(500, 'class="card"', 'class="card"', "cards")[0]
    assert smoke.ok_status(200, "") == (True, "HTTP 200") and not smoke.ok_status(404, "")[0]


def test_about() -> None:
    lock = '[[package]]\nname = "anki-addons-mcp"\nversion = "0.10.2"\n\n[[package]]\nname = "mcp"\nversion = "1.0"\n'
    version = smoke.locked_version(lock)
    assert version == "0.10.2"
    assert smoke.about(200, '<a href="x">Anki Addons MCP server</a> (v0.10.2)', version) == (True, "shows v0.10.2")
    assert not smoke.about(200, '<a href="x">Anki Addons MCP server</a> (v0.9.2) gives', version)[0]


def test_status_json() -> None:
    assert smoke.status_json(200, '{"mcp": {}}') == ({"mcp": {}}, "")
    assert smoke.status_json(404, "")[1].startswith("HTTP 404: no /admin/status")
    assert smoke.status_json(401, "")[0] is None and smoke.status_json(200, "<html>")[0] is None


def test_mcp_status() -> None:
    data = {"mcp": {"server": "in-process", "dataset": "2026-12-01", "catalog_unavailable": 0}}
    assert smoke.mcp_status(data) == (True, "in-process, dataset 2026-12-01")
    assert smoke.mcp_status({"mcp": {"server": "in-process", "dataset": None, "catalog_unavailable": 2}}) == (
        True, "in-process, dataset not loaded, 2 'Catalog unavailable' warnings")
    assert smoke.mcp_status({"mcp": {"server": "https://mcp.example/mcp"}})[1] == (
        "remote MCP server https://mcp.example/mcp: the setting ANKI_CATALOG_MCP_URL is set")
    assert not smoke.mcp_status({})[0]


def test_site_key() -> None:
    page = '<section id="ai" data-site-key="{}">'
    assert smoke.site_key(200, page.format("0x4AAA"), turnstile="real") == (True, "0x4AAA")
    assert smoke.site_key(200, page.format(smoke.TEST_SITE_KEY), turnstile="test")[0]
    assert not smoke.site_key(200, page.format(smoke.TEST_SITE_KEY), turnstile="real")[0]
    assert not smoke.site_key(200, page.format("0x4AAA"), turnstile="test")[0]
    assert smoke.site_key(200, page.format(""), turnstile="real")[1].startswith("empty")
    assert not smoke.site_key(500, "error", turnstile="real")[0]
    assert smoke.site_key(200, page.format(""), turnstile="off") == (True, "off")
    assert not smoke.site_key(200, page.format(smoke.TEST_SITE_KEY), turnstile="off")[0]
    assert not smoke.site_key(500, "error", turnstile="off")[0]


def check(ok: bool, detail: str) -> dict[str, object]:
    return {"ok": ok, "seconds": 0.1, "detail": detail}


PROBES = {"DNS": check(True, "104.16.0.1"), "HTTPS siteverify, IPv6": check(False, "ConnectTimeout('')"),
          "HTTPS siteverify, default": check(True, "HTTP 200, success True")}
REAL = check(True, "accepted by Cloudflare")
TEST = check(True, "a test secret, it accepts every token")


def status(state: str = "on", probe: str = "done", secret: dict[str, object] | None = REAL,
           session_secret: bool = True, **checks: dict[str, object]) -> dict[str, object]:
    probe_checks = {**PROBES, **({"secret": secret} if secret else {}), **checks}
    return {"turnstile": {"state": state, "site_key": "0x4AAA", "session_secret": session_secret,
                          "probe": {"state": probe, "checks": probe_checks}}}


def test_turnstile_status() -> None:
    assert smoke.turnstile_status(status(), turnstile="real") == (
        True, "on, siteverify reachable, secret accepted, HTTPS siteverify, IPv6 failed")
    assert smoke.turnstile_status(status(secret=TEST), turnstile="test")[0]
    assert not smoke.turnstile_status(status(secret=TEST), turnstile="real")[0]
    assert not smoke.turnstile_status(status(), turnstile="test")[0]
    assert smoke.turnstile_status(status("off (no ANKI_CATALOG_TURNSTILE_SECRET)"), turnstile="real") == (
        False, "Turnstile off (no ANKI_CATALOG_TURNSTILE_SECRET)")
    assert not smoke.turnstile_status({}, turnstile="real")[0]
    assert smoke.turnstile_status(status(probe="running"), turnstile="real")[1].startswith("probe running: not finished")
    assert smoke.turnstile_status(status(probe="not run"), turnstile="real")[1].startswith("probe not run")
    assert smoke.turnstile_status(status(secret=None), turnstile="real")[1] == "no probe check 'secret'"
    rejected = check(False, "ValueError('Cloudflare rejected ANKI_CATALOG_TURNSTILE_SECRET')")
    assert "Cloudflare rejected" in smoke.turnstile_status(status(secret=rejected), turnstile="real")[1]
    unreachable = {"HTTPS siteverify, default": check(False, "ConnectTimeout('')")}
    assert not smoke.turnstile_status(status(**unreachable), turnstile="real")[0]
    assert smoke.turnstile_status(status(session_secret=False), turnstile="real")[1].endswith(
        "no ANKI_CATALOG_SESSION_SECRET")


def test_turnstile_status_off() -> None:
    assert smoke.turnstile_status(status("off"), turnstile="off") == (True, "off")
    assert smoke.turnstile_status(status(), turnstile="off") == (False, "Turnstile on, expected off")
    assert not smoke.turnstile_status(status("off (no ANKI_CATALOG_TURNSTILE_SITE_KEY)"), turnstile="off")[0]
    assert not smoke.turnstile_status({}, turnstile="off")[0]


def test_get_target_turnstile() -> None:
    assert get_target("production").turnstile == "real" and get_target("staging").turnstile == "off"


def test_verify_pass() -> None:
    assert smoke.verify_pass(200, '{"ok": true}')[0]
    assert not smoke.verify_pass(403, '{"ok": false}')[0]
    assert not smoke.verify_pass(200, "<html>")[0]


def sse(*events: tuple[str, object]) -> str:
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)


def test_answer() -> None:
    cards = {"count": 2, "html": '<div class="summary"></div>'}
    events = smoke.parse_sse(sse(("status", "Searching"), ("text", "Hi"), ("answer", {"html": "<p>Hi</p>"}),
                                 ("addons", cards), ("done", None)))
    assert smoke.answer(events, "TOKEN") == (True, "2 cards, 1 with a summary")
    assert smoke.answer(smoke.parse_sse(sse(("verify", None))), "TOKEN")[1].startswith("asked for Turnstile")
    assert smoke.answer(smoke.parse_sse(sse(("error", "Budget spent"))), "TOKEN") == (False, "error: Budget spent")
    assert not smoke.answer(smoke.parse_sse(sse(("answer", {}), ("addons", {"count": 0, "html": ""}),
                                                ("done", None))), "TOKEN")[0]


def test_env_value() -> None:
    env = "# comment\nANKI_CATALOG_ADMIN_TOKEN=abc\nANKI_CATALOG_STAGING_ADMIN_TOKEN='d=f'\n"
    assert smoke.env_value(env, "ANKI_CATALOG_ADMIN_TOKEN") == "abc"
    assert smoke.env_value(env, "ANKI_CATALOG_STAGING_ADMIN_TOKEN") == "d=f"
    assert smoke.env_value(env, "MISSING") is None


def test_page_spec() -> None:
    assert smoke.page_spec("/addon/1=new text") == ("/addon/1", "new text")
    assert smoke.page_spec("/addon/1") == ("/addon/1", "")
    assert smoke.page_spec("/search?lang=Python&lang=C%2B%2B") == ("/search?lang=Python&lang=C%2B%2B", "")
    assert smoke.page_spec("/search?lang=Python=Language: Python") == ("/search?lang=Python", "Language: Python")
    assert smoke.page_spec("/search?q=a+b=Q&A = x") == ("/search?q=a+b", "Q&A = x")
    with pytest.raises(ValueError, match="key=value"):
        smoke.page_spec("/search?q")


def test_client_ip() -> None:
    def body(address: str) -> str:
        return json.dumps({"client_ip": address, "source": "x", "headers": {"x-forwarded-for": "a"}})
    assert smoke.client_ip(200, body("8.8.4.4"))[0]
    assert "fake" in smoke.client_ip(200, body(smoke.FAKE_IP))[1]
    assert "not a public" in smoke.client_ip(200, body("10.0.0.2"))[1]
    assert not smoke.client_ip(200, body("unknown"))[0]
    assert smoke.client_ip(404, "")[1].startswith("HTTP 404")
    assert not smoke.client_ip(401, "")[0]


def test_client_ip_shared() -> None:
    body = json.dumps({"client_ip": "shared:www.example.com", "host": "www.example.com", "shared": True})
    assert smoke.client_ip(200, body, shared_ok=True) == (
        True, "one shared limit on www.example.com: the proxy passes no visitor IP there")
    assert "ANKI_CATALOG_CLIENT_IP_HOSTS" in smoke.client_ip(200, body)[1] and not smoke.client_ip(200, body)[0]
    fake = json.dumps({"client_ip": smoke.FAKE_IP, "shared": False})
    assert not smoke.client_ip(200, fake, shared_ok=True)[0]  # the fake address never passes

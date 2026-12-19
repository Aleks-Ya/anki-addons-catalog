import json
from typing import Any

import fly_deploy
import flyio
import history
import preconditions
import pytest
import smoke
import wait_running
from host import Host, State, Status
from target import TARGETS, get_target

TARGET = "a" * 40
PREVIOUS = "b" * 40


def machine(state: str = "started", tag: str = TARGET, image: str | None = None,
            checks: list[str] | None = None) -> dict[str, Any]:
    """A machine as `fly machines list --json` prints it (the Machines API object), with what flyio.py reads."""
    return {"id": "1857156b526dd8", "state": state,
            "config": {"image": image or f"registry.fly.io/anki-addons-catalog:{tag}"},
            "image_ref": {"registry": "registry.fly.io", "repository": "anki-addons-catalog", "tag": tag},
            "checks": [{"name": f"check{i}", "status": c} for i, c in enumerate(checks or ["passing"])]}


@pytest.mark.parametrize(("state", "checks", "expected"), [
    ("started", ["passing"], "running"), ("started", ["critical"], "starting"), ("started", [], "running"),
    ("stopped", ["critical"], "running"), ("suspended", [], "running"),  # auto-start wakes a sleeping machine
    ("created", [], "starting"), ("replacing", [], "starting"), ("updating", [], "starting"),
    ("failed", [], "error"), ("destroyed", [], "error"),
])
def test_fly_machine_state(state: str, checks: list[str], expected: State) -> None:
    m = machine(state)
    m["checks"] = [{"status": c} for c in checks]
    assert flyio.machine_state(m) == expected


def test_fly_status() -> None:
    assert flyio.status_of([machine()]) == Status("started", TARGET, "running")
    assert flyio.status_of([machine("started", checks=["critical"])]) == Status("started", TARGET, "starting")
    assert flyio.status_of([machine("failed")]).state == "error"
    assert flyio.status_of([machine(tag="deployment-01JABC")]).sha is None  # not deployed by /deploy
    assert flyio.status_of([machine(tag=TARGET), machine(tag=PREVIOUS)]).sha is None  # mid-update
    assert flyio.status_of([]) == Status("no machines", None, "starting")


def test_fly_deployed() -> None:
    assert flyio.deployed_of([machine()]) == TARGET
    assert flyio.deployed_of([machine(image=f"registry.fly.io/app@sha256:{'c' * 64}")]) is None
    assert flyio.deployed_of([]) is None
    assert flyio.image_sha(f"registry.fly.io/anki-addons-catalog:{PREVIOUS}") == PREVIOUS


def test_fly_check_build(monkeypatch: pytest.MonkeyPatch) -> None:
    app = flyio.FlyApp("anki-addons-catalog-staging", "staging")
    monkeypatch.setattr(flyio.FlyApp, "machines", lambda self: [machine(tag=TARGET)])
    assert app.check_build(TARGET, PREVIOUS) == (0, ["The machines run the image built from aaaaaaa"])
    assert app.check_build(PREVIOUS, TARGET)[0] == 1


def test_fly_deploy_command() -> None:
    app = flyio.FlyApp("anki-addons-catalog-staging", "staging")
    assert app.config.as_posix() == "fly/staging.toml"
    assert flyio.deploy_command(TARGET, "staging") == f"uv run python .claude/skills/deploy/fly_deploy.py {TARGET} staging"
    assert fly_deploy.command(app, TARGET, no_cache=False) == [
        "fly", "deploy", "--app", "anki-addons-catalog-staging", "--config", "fly.toml", "--remote-only",
        "--build-arg", f"GIT_SHA={TARGET}", "--image-label", TARGET]
    assert fly_deploy.command(app, TARGET, no_cache=True)[-1] == "--no-cache"


def test_fly_configs_exist() -> None:
    for target in TARGETS.values():
        assert isinstance(target.host, flyio.FlyApp)
        config = target.host.config.read_text()
        assert f'app = "{target.host.app}"' in config
        assert ('ANKI_CATALOG_NOINDEX = "true"' in config) != target.indexed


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


@pytest.mark.parametrize(("deployed", "running", "running_sha", "fast_forward", "known", "mode"), [
    (TARGET, True, TARGET, True, False, "none"),
    (TARGET, False, PREVIOUS, True, False, "push"),  # deployed before, but not running yet
    (None, False, None, False, False, "push"),  # an app without machines
    (PREVIOUS, True, PREVIOUS, True, False, "push"),
    (PREVIOUS, True, PREVIOUS, False, True, "rollback"),
    (PREVIOUS, True, PREVIOUS, False, False, "foreign"),
])
def test_plan_push_decide(deployed: str | None, running: bool, running_sha: str | None, fast_forward: bool,
                          known: bool, mode: str) -> None:
    assert history.decide(TARGET, deployed, running, running_sha, fast_forward, known) == mode


def test_known_unknown_commit() -> None:
    assert not history.known("f" * 40, any_branch=True)
    assert not history.known("f" * 40, any_branch=False)


def test_lost_unknown_commit() -> None:
    notes = history.lost(TARGET, "f" * 40, "foreign")
    assert len(notes) == 1 and "unknown here" in notes[0]


@pytest.mark.parametrize(("mode", "log", "expected"), [
    ("rollback", "", ["the app would lose no change: the target has the changes of every commit it replaces"]),
    ("rollback", "c1 One\nc2 Two", ["the app would lose:", "c1 One", "c2 Two"]),
    ("foreign", "c1 One", [(f"the app runs {PREVIOUS[:7]}, a commit that is on no branch here, only in this clone's "
                            "history (e.g. rewritten by an amend or a rebase)"), "the app would lose:", "c1 One"]),
])
def test_lost(monkeypatch: pytest.MonkeyPatch, mode: str, log: str, expected: list[str]) -> None:
    monkeypatch.setattr(history, "ref_sha", lambda ref: ref)
    monkeypatch.setattr(history, "git", lambda *args: log)
    assert history.lost(TARGET, PREVIOUS, mode) == expected


def test_lost_caps_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history, "ref_sha", lambda ref: ref)
    monkeypatch.setattr(history, "git", lambda *args: "\n".join(f"c{i} Commit" for i in range(history.MAX_LOST + 5)))
    notes = history.lost(TARGET, PREVIOUS, "rollback")
    assert len(notes) == history.MAX_LOST + 2 and notes[-1] == "and 5 more"


def test_fly_plan_foreign_has_command(monkeypatch: pytest.MonkeyPatch) -> None:
    app = flyio.FlyApp("anki-addons-catalog-staging", "staging")
    monkeypatch.setattr(flyio.FlyApp, "machines", lambda self: [machine(tag=PREVIOUS)])
    monkeypatch.setattr(flyio, "is_ancestor", lambda ancestor, descendant: False)
    monkeypatch.setattr(flyio, "known", lambda sha, any_branch: False)
    monkeypatch.setattr(flyio, "lost", lambda target, deployed, mode: [f"{mode} {deployed}"])
    plan = app.plan(TARGET, any_branch=True)
    assert plan.mode == "foreign"
    assert plan.command == flyio.deploy_command(TARGET, "staging")
    assert plan.notes == [f"foreign {PREVIOUS}"]


class FakeHost:
    """A host that reports the given statuses in turn."""
    def __init__(self, *statuses: tuple[str, str | None]) -> None:
        self.statuses = [Status(stage, sha, flyio.machine_state({"state": stage})) for stage, sha in statuses]

    def status(self) -> Status:
        return self.statuses.pop(0)


@pytest.mark.parametrize(("statuses", "code"), [
    ([("started", PREVIOUS), ("replacing", PREVIOUS), ("started", TARGET)], 0),
    ([("stopped", TARGET)], 0),  # staging asleep: the next request starts it
    ([("updating", PREVIOUS), ("failed", TARGET)], 1),
    ([("started", PREVIOUS)] * 3, 2),
])
def test_wait_running(monkeypatch: pytest.MonkeyPatch, statuses: list[tuple[str, str | None]], code: int) -> None:
    host = FakeHost(*statuses)
    monkeypatch.setattr(wait_running, "ATTEMPTS", len(statuses))
    monkeypatch.setattr(wait_running.time, "sleep", lambda seconds: None)
    assert wait_running.main(TARGET, host) == code  # type: ignore[arg-type]
    assert host.statuses == []


def test_health() -> None:
    assert smoke.health(200, '{"status": "ok", "version": "0.7.0"}', "0.7.0") == (True, "version 0.7.0")
    assert not smoke.health(200, '{"status": "ok", "version": "0.6.0"}', "0.7.0")[0]
    assert not smoke.health(503, "<html>Starting</html>", "0.7.0")[0]
    with_commit = '{"status": "ok", "version": "0.7.0", "commit": "abc1234def"}'
    assert smoke.health(200, with_commit, "0.7.0", "abc1234def") == (True, "version 0.7.0, commit abc1234")
    assert smoke.health(200, with_commit, "0.7.0", "fff") == (False, "commit abc1234def, expected fff")
    assert smoke.health(200, with_commit, "0.7.0")[0]  # local_check: no expected commit
    assert smoke.health(200, '{"status": "ok", "version": "0.7.0"}', "0.7.0", "abc") == (
        False, "version 0.7.0, but no commit: the image was built without the GIT_SHA build arg")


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
    assert get_target("production").turnstile == "real" and get_target("staging").turnstile == "real"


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


def test_robots() -> None:
    open_ = "User-agent: *\nDisallow: /api/\nSitemap: https://example.org/sitemap.xml\n"
    closed = "User-agent: *\nDisallow: /\n"
    assert smoke.robots(200, open_, indexed=True) == (True, "indexing allowed")
    assert smoke.robots(200, closed, indexed=False) == (True, "disallows everything")
    assert not smoke.robots(200, closed, indexed=True)[0]
    assert "ANKI_CATALOG_NOINDEX=true" in smoke.robots(200, open_, indexed=False)[1]
    assert not smoke.robots(404, "", indexed=True)[0]

from pathlib import Path

import docker_pins
import pytest
import sonar


def test_analyzed_sha() -> None:
    branches = {"branches": [{"name": "master", "isMain": True},
                             {"name": "main", "isMain": False, "commit": {"sha": "abc"}}]}
    assert sonar.analyzed_sha(branches) == "abc"
    assert sonar.analyzed_sha({"branches": [{"name": "main"}]}) is None


def test_failed_conditions() -> None:
    status = {"projectStatus": {"status": "ERROR", "conditions": [
        {"status": "OK", "metricKey": "new_security_rating", "comparator": "GT", "errorThreshold": "1",
         "actualValue": "1"},
        {"status": "ERROR", "metricKey": "new_coverage", "comparator": "LT", "errorThreshold": "80",
         "actualValue": "75.0"}]}}
    assert sonar.failed_conditions(status) == ["new_coverage 75.0 (threshold LT 80)"]


def test_findings_newest_first() -> None:
    issues = {"issues": [
        {"rule": "python:S1192", "severity": "MINOR", "component": "Aleks-Ya_anki-addons-catalog:src/a.py",
         "line": 3, "message": "Define a constant", "creationDate": "2026-10-01T10:00:00+0000"},
        {"rule": "python:S3776", "severity": "CRITICAL", "component": "Aleks-Ya_anki-addons-catalog:src/b.py",
         "message": "Reduce complexity", "creationDate": "2026-11-08T10:00:00+0000"}]}
    hotspots = {"hotspots": [
        {"ruleKey": "python:S5332", "vulnerabilityProbability": "LOW",
         "component": "Aleks-Ya_anki-addons-catalog:src/c.py", "line": 7, "message": "Use https",
         "creationDate": "2026-11-01T10:00:00+0000"}]}
    assert sonar.findings(issues, hotspots) == [
        "2026-11-08 CRITICAL python:S3776 src/b.py Reduce complexity",
        "2026-11-01 hotspot/LOW python:S5332 src/c.py:7 Use https",
        "2026-10-01 MINOR python:S1192 src/a.py:3 Define a constant",
    ]


DOCKERFILE = """FROM python:3.13.9-slim@sha256:aaa

COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /usr/local/bin/uv
RUN uv sync
"""


def test_docker_pins_parse() -> None:
    assert docker_pins.pins(DOCKERFILE) == ("3.13.9-slim", "sha256:aaa", "0.13.1")
    unpinned = "FROM python:3.13-slim\nCOPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv\n"
    assert docker_pins.pins(unpinned) == ("3.13-slim", None, "latest")
    assert docker_pins.minor_of("3.13.9-slim") == "3.13" and docker_pins.minor_of("3.13-slim") == "3.13"
    with pytest.raises(ValueError):
        docker_pins.pins("FROM debian\n")


def test_docker_pins_newest_slim() -> None:
    tags = [{"name": "3.13.9-slim", "digest": "sha256:a"}, {"name": "3.13.18-slim", "digest": "sha256:b"},
            {"name": "3.13.19-slim-bookworm", "digest": "sha256:c"}, {"name": "3.14.1-slim", "digest": "sha256:d"},
            {"name": "3.13.20", "digest": "sha256:e"}, {"name": "3.13.21-slim"}]
    assert docker_pins.newest_slim(tags, "3.13") == ("3.13.18-slim", "sha256:b")
    assert docker_pins.newest_slim(tags, "3.12") is None


def test_docker_pins_replace_keeps_the_rest() -> None:
    updated = docker_pins.replace_pins(DOCKERFILE, "3.13.18-slim", "sha256:bbb", "0.13.13")
    assert updated == DOCKERFILE.replace("3.13.9-slim@sha256:aaa", "3.13.18-slim@sha256:bbb").replace(
        "uv:0.13.1 ", "uv:0.13.13 ")
    assert docker_pins.pins(updated) == ("3.13.18-slim", "sha256:bbb", "0.13.13")


def test_docker_pins_up_to_date(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                capsys: pytest.CaptureFixture[str]) -> None:
    file = tmp_path / "Dockerfile"
    file.write_text(DOCKERFILE)
    monkeypatch.setattr(docker_pins, "slim_tags", lambda minor: [{"name": "3.13.9-slim", "digest": "sha256:aaa"}])
    monkeypatch.setattr(docker_pins, "get_json", lambda url: {"tag_name": "0.13.1"})
    assert docker_pins.main(str(file)) == 0 and file.read_text() == DOCKERFILE
    monkeypatch.setattr(docker_pins, "get_json", lambda url: {"tag_name": "0.13.13"})
    assert docker_pins.main(str(file)) == 1 and "uv: 0.13.1 -> 0.13.13" in capsys.readouterr().out
    assert docker_pins.pins(file.read_text()) == ("3.13.9-slim", "sha256:aaa", "0.13.13")


def test_docker_pins_lookup_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.error
    file = tmp_path / "Dockerfile"
    file.write_text(DOCKERFILE)

    def offline(minor: str) -> list[dict[str, str]]:
        raise urllib.error.URLError("offline")
    monkeypatch.setattr(docker_pins, "slim_tags", offline)
    assert docker_pins.main(str(file)) == 2 and file.read_text() == DOCKERFILE

"""Update the pinned images in the Dockerfile: the newest Python <minor> slim image (by tag and digest) and the latest uv.

Usage: python3 docker_pins.py [<Dockerfile>]
Run from the repository root (the default file is ./Dockerfile). Keeps the Python minor version of the current
`FROM python:<minor>...` line and looks up the newest `<minor>.<patch>-slim` tag and its digest on Docker Hub, and
the latest uv release on GitHub (both APIs are readable anonymously). Rewrites the two lines and prints
"python: <old> -> <new>" and "uv: <old> -> <new>" for each change.
Exits 0 when both pins are up to date, 1 when it updated the file, 2 when a lookup failed (the file is unchanged).
"""
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PYTHON = re.compile(r"^FROM python:(?P<tag>[\w.-]+?)(?:@(?P<digest>sha256:[0-9a-f]+))?(?P<rest>\s.*)?$", re.MULTILINE)
UV = re.compile(r"^(?P<head>COPY --from=ghcr\.io/astral-sh/uv:)(?P<version>[\w.]+)(?P<rest>\s.*)$", re.MULTILINE)
SLIM = re.compile(r"^(?P<minor>\d+\.\d+)\.(?P<patch>\d+)-slim$")
TAGS_URL = "https://hub.docker.com/v2/repositories/library/python/tags"
UV_RELEASE_URL = "https://api.github.com/repos/astral-sh/uv/releases/latest"
TAG_PAGES = 3


def get_json(url: str) -> Any:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "docker-pins"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def pins(dockerfile: str) -> tuple[str, str | None, str]:
    """The Python tag, its digest (None when unpinned) and the uv version of the Dockerfile."""
    python, uv = PYTHON.search(dockerfile), UV.search(dockerfile)
    if python is None or uv is None:
        raise ValueError("no 'FROM python:' or 'COPY --from=ghcr.io/astral-sh/uv:' line")
    return python["tag"], python["digest"], uv["version"]


def minor_of(tag: str) -> str:
    match = re.match(r"\d+\.\d+", tag)
    if match is None:
        raise ValueError(f"no Python minor version in the tag {tag!r}")
    return match.group()


def newest_slim(tags: list[dict[str, Any]], minor: str) -> tuple[str, str] | None:
    """The newest `<minor>.<patch>-slim` tag and its digest among Docker Hub tag records."""
    best: tuple[int, str, str] | None = None
    for record in tags:
        match = SLIM.match(record.get("name", ""))
        if match and match["minor"] == minor and record.get("digest"):
            candidate = (int(match["patch"]), record["name"], record["digest"])
            if best is None or candidate[0] > best[0]:
                best = candidate
    return (best[1], best[2]) if best else None


def replace_pins(dockerfile: str, tag: str, digest: str, uv_version: str) -> str:
    dockerfile = PYTHON.sub(lambda m: f"FROM python:{tag}@{digest}{m['rest'] or ''}", dockerfile, count=1)
    return UV.sub(lambda m: f"{m['head']}{uv_version}{m['rest']}", dockerfile, count=1)


def slim_tags(minor: str) -> list[dict[str, Any]]:
    url: str | None = f"{TAGS_URL}?{urllib.parse.urlencode({'page_size': 100, 'name': minor + '.'})}"
    records: list[dict[str, Any]] = []
    for _ in range(TAG_PAGES):  # newest first; the slim tags of recent patches are on the first page
        if url is None:
            break
        page = get_json(url)
        records += page["results"]
        url = page.get("next")
    return records


def main(path: str = "Dockerfile") -> int:
    file = Path(path)
    text = file.read_text()
    tag, digest, uv_version = pins(text)
    try:
        newest = newest_slim(slim_tags(minor_of(tag)), minor_of(tag))
        uv_latest = str(get_json(UV_RELEASE_URL)["tag_name"])
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
        print(f"Lookup failed: {e!r}")
        return 2
    if newest is None:
        print(f"Lookup failed: no {minor_of(tag)}.N-slim tag on Docker Hub")
        return 2
    new_tag, new_digest = newest
    changes = []
    if (new_tag, new_digest) != (tag, digest):
        changes.append(f"python: {tag}{'@' + digest if digest else ''} -> {new_tag}@{new_digest}")
    if uv_latest != uv_version:
        changes.append(f"uv: {uv_version} -> {uv_latest}")
    if not changes:
        print(f"Up to date: python {tag}, uv {uv_version}")
        return 0
    file.write_text(replace_pins(text, new_tag, new_digest, uv_latest))
    print("\n".join(changes))
    return 1


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))

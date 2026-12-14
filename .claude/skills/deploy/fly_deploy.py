"""Deploy a commit to the Fly.io app of a target: build the commit as it is, not the working tree.

Usage: uv run python fly_deploy.py <sha> <production|staging> [--no-cache]
Run from the repository root. Exports <sha> with `git archive` into a temporary directory, adds the target's config
`fly/<env>.toml` from the working tree (like `target.py`) as its fly.toml, and runs `fly deploy` there on Fly's remote
builder with the build arg GIT_SHA=<sha> (for /healthz) and the image label <sha> (how `flyio.py` tells which commit a
machine runs). --no-cache builds without the layer cache. Exits with the exit code of `fly deploy`.
"""
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from flyio import FlyApp
from repo import ref_sha
from target import get_target


def export(sha: str, directory: Path) -> None:
    archive = subprocess.run(["git", "archive", "--format=tar", sha], check=True, capture_output=True).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(directory, filter="data")


def command(app: FlyApp, sha: str, no_cache: bool) -> list[str]:
    return ["fly", "deploy", "--app", app.app, "--config", "fly.toml", "--remote-only",
            "--build-arg", f"GIT_SHA={sha}", "--image-label", sha, *(["--no-cache"] if no_cache else [])]


def main(rev: str, name: str, no_cache: bool) -> int:
    host = get_target(name).host
    if not isinstance(host, FlyApp):
        raise SystemExit(f"{name} is not hosted on Fly.io")
    sha = ref_sha(rev)
    if sha is None:
        raise SystemExit(f"Not a commit: {rev}")
    with tempfile.TemporaryDirectory(prefix="fly-deploy-") as tmp:
        directory = Path(tmp)
        export(sha, directory)
        shutil.copy(host.config, directory / "fly.toml")
        print(f"Deploying {sha[:7]} to {host.describe()}", flush=True)
        return subprocess.run(command(host, sha, no_cache), cwd=directory, check=False).returncode


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--no-cache"]
    sys.exit(main(args[0], args[1], "--no-cache" in sys.argv))

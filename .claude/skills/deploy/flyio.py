"""A Fly.io app as the host of /deploy: the only module of the skill that knows Fly.

`fly_deploy.py` deploys a commit: it exports the commit with `git archive` and runs `fly deploy` on it with the
app's config from `fly/<env>.toml`, the build arg GIT_SHA and the image label <sha>. So the image tag of a machine is
the commit it runs, and `/healthz` shows it too. The `fly` CLI and its stored login (`fly auth login`) do the rest;
the scripts only read `fly machines list --json` (the Machines API objects).
"""
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from history import decide, known
from host import Check, Plan, State, Status
from repo import git, is_ancestor

SHA = re.compile(r"[0-9a-f]{40}")
RUNNING = {"started"}
# A stopped or suspended machine of an app with auto-start serves the next request: staging sleeps when idle.
SLEEPING = {"stopped", "suspended"}
FAILED = {"failed", "launch_failed", "destroyed", "destroying"}


def fly(*args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["fly", *args], capture_output=True, text=True, timeout=timeout, check=False)


def tag_sha(tag: str | None) -> str | None:
    """The commit an image tag names (fly_deploy.py labels each image with it); None for another tag."""
    return tag if tag and SHA.fullmatch(tag) else None


def image_sha(image: str | None) -> str | None:
    """The commit in an image reference `registry.fly.io/<app>:<sha>`."""
    return tag_sha((image or "").rpartition(":")[2])


def machine_state(machine: dict[str, Any]) -> State:
    state = machine.get("state", "")
    if state in FAILED:
        return "error"
    if state in SLEEPING:
        return "running"
    if state in RUNNING:
        checks = machine.get("checks") or []
        return "running" if all(check.get("status") == "passing" for check in checks) else "starting"
    return "starting"  # created, starting, stopping, replacing, updating, ...


def status_of(machines: list[dict[str, Any]]) -> Status:
    """What the app runs: the one machine's state and commit. Several machines must all run the same commit."""
    if not machines:
        return Status("no machines", None, "starting")
    states = [machine_state(m) for m in machines]
    shas = {tag_sha((m.get("image_ref") or {}).get("tag")) for m in machines}
    stage = ", ".join(sorted({str(m.get("state")) for m in machines}))
    state: State = "error" if "error" in states else "starting" if "starting" in states else "running"
    return Status(stage, shas.pop() if len(shas) == 1 else None, state)


def deployed_of(machines: list[dict[str, Any]]) -> str | None:
    """The commit the machines were last given (their config image), which may not run yet."""
    shas = {image_sha((m.get("config") or {}).get("image")) for m in machines}
    return shas.pop() if len(shas) == 1 else None


def deploy_command(sha: str, env: str, no_cache: bool = False) -> str:
    return f"uv run python .claude/skills/deploy/fly_deploy.py {sha} {env}" + (" --no-cache" if no_cache else "")


@dataclass(frozen=True)
class FlyApp:
    app: str
    env: str  # the target name: the config is fly/<env>.toml

    @property
    def config(self) -> Path:
        return Path("fly") / f"{self.env}.toml"

    def describe(self) -> str:
        return f"Fly.io app {self.app}"

    def machines(self) -> list[dict[str, Any]]:
        result = fly("machines", "list", "--app", self.app, "--json")
        if result.returncode != 0:
            raise RuntimeError(f"fly machines list --app {self.app} failed: {result.stderr.strip()}")
        return json.loads(result.stdout or "[]") or []

    def preconditions(self) -> list[tuple[str, Check]]:
        if shutil.which("fly") is None:
            return [("fly", (False, "the fly CLI is not on the PATH: https://fly.io/docs/flyctl/install/"))]
        checks: list[tuple[str, Check]] = [("fly", (True, shutil.which("fly") or ""))]
        login = fly("auth", "whoami").returncode == 0
        checks.append(("login", (True, "logged in") if login else (False, "run: fly auth login")))
        checks.append(("config", (True, str(self.config)) if self.config.is_file() else
                       (False, f"no {self.config}")))
        if login:
            app = fly("status", "--app", self.app).returncode == 0
            checks.append(("app", (True, self.app) if app else
                           (False, f"no app {self.app}: create it, see README-DEV.md → 'On Fly.io'")))
        return checks

    def fetch(self) -> None:
        """Nothing to fetch: every call reads the app's machines."""

    def deployed(self) -> str | None:
        return deployed_of(self.machines())

    def status(self) -> Status:
        return status_of(self.machines())

    def plan(self, sha: str, any_branch: bool) -> Plan:
        machines = self.machines()
        deployed = deployed_of(machines)
        status = status_of(machines)
        fast_forward = deployed is not None and is_ancestor(deployed, sha)
        is_known = deployed is not None and not fast_forward and known(deployed, any_branch)
        mode = decide(sha, deployed, status.state == "running", status.sha, fast_forward, is_known)
        notes = []
        if mode == "rollback":
            notes = ["the app would lose:", git("log", "--oneline", f"{sha}..{deployed}")]
        if mode == "foreign":
            notes = [f"the app runs {deployed}, a commit that is on no known branch here"]
        return Plan(mode, deploy_command(sha, self.env) if mode in ("push", "rollback") else None, deployed, notes)

    def headers(self) -> dict[str, str]:
        return {}  # both sites are public

    def check_build(self, sha: str, previous: str) -> tuple[int, list[str]]:
        """Fly builds an export of the commit, so no stale cache of another commit can slip in; check that the
        machines run the image tagged with it."""
        try:
            status = self.status()
        except (RuntimeError, subprocess.SubprocessError, OSError, ValueError) as e:
            return 2, [f"Cannot read the machines: {e}"]
        if status.sha != sha:
            return 1, [f"the machines run image {status.sha}, not {sha[:7]}"]
        return 0, [f"The machines run the image built from {sha[:7]}"]

    def restart(self) -> None:
        sha = self.deployed()
        if sha is None:
            raise SystemExit("The app runs no commit of /deploy, so there is nothing to rebuild")
        subprocess.run(deploy_command(sha, self.env, no_cache=True).split(), check=True)

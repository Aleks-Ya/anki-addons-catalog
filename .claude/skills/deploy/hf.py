"""A HuggingFace Docker Space as the host of /deploy: the only module of the skill that knows HF.

A git push to the Space's remote deploys a commit, and HF builds the image from the Dockerfile. The runtime API tells
the stage and the sha the Space runs. The stored HF token (`hf auth login`) reads it, the build log and a private
Space. Run the scripts with `uv run python`: `huggingface_hub` is only in the uv environment.
"""
import json
import re
import subprocess
import urllib.request
from dataclasses import dataclass
from itertools import pairwise

from host import Check, Mode, Plan, State, Status
from repo import git, is_ancestor, ref_sha

HEADER = re.compile(r"^===== Build Queued at .* / Commit SHA: (\w+) =====$")
COPY = re.compile(r"^--> COPY (?!--from)(.+) \S+$")  # `COPY <sources...> <dest>`, not `COPY --from=<image>`


def token() -> str | None:
    from huggingface_hub import get_token  # only in the uv environment
    return get_token()


def state(stage: str) -> State:
    return "running" if stage == "RUNNING" else "error" if stage.endswith("ERROR") else "starting"


def decide(target: str, remote: str | None, stage: str, running: str | None, fast_forward: bool, known: bool) -> Mode:
    if remote == target and stage == "RUNNING" and running == target:
        return "none"
    if remote is None or fast_forward:
        return "push"
    return "rollback" if known else "foreign"


def known(remote_sha: str, any_branch: bool) -> bool:
    """Whether the Space's commit is known here: on main or origin/main, or with `any_branch` on any local or origin
    branch."""
    if not any_branch:
        return any(is_ancestor(remote_sha, ref) for ref in ("main", "origin/main") if ref_sha(ref))
    branches = git("branch", "--all", "--contains", remote_sha, "--format=%(refname)").splitlines()
    return any(ref.startswith(("refs/heads/", "refs/remotes/origin/")) for ref in branches)


def command(mode: str, target: str, remote_sha: str | None, remote: str) -> str:
    """The push; a rollback forces it only over the commit that was checked (`--force-with-lease`)."""
    lease = f"--force-with-lease=refs/heads/main:{remote_sha} " if mode == "rollback" else ""
    return f"git push {lease}{remote} {target}:refs/heads/main"


def changed(previous: str, target: str, paths: list[str]) -> bool:
    return subprocess.run(["git", "diff", "--quiet", previous, target, "--", *paths], check=False).returncode != 0


def check_build_log(lines: list[str], target: str, previous: str) -> list[str]:
    """The problems found in the log of the latest build; empty when it is a fresh build of `target`. HF's Docker layer
    cache can reuse the old image: a COPY step is CACHED although the files it copies changed."""
    starts = [i for i, line in enumerate(lines) if HEADER.match(line.strip())]
    if not starts:
        return ["no build found in the log"]
    built = HEADER.match(lines[starts[-1]].strip()).group(1)  # type: ignore[union-attr]
    if not target.startswith(built):
        return [f"the latest build is for {built}, not {target[:7]}"]
    build = [line.strip() for line in lines[starts[-1] + 1:]]
    problems = []
    for step, status in pairwise(build):
        copy = COPY.match(step)
        if copy and status == "CACHED" and changed(previous, target, copy.group(1).split()):
            problems.append(f"'{step[4:]}' was CACHED although {copy.group(1)} changed since {previous[:7]}")
    return problems


@dataclass(frozen=True)
class HfSpace:
    remote: str  # the git remote of the Space
    space: str  # owner/name
    private: bool  # requests to the site need the HF token

    def describe(self) -> str:
        return f"HF Space {self.space}"

    def preconditions(self) -> list[tuple[str, Check]]:
        result = subprocess.run(["git", "remote", "get-url", self.remote], check=False, capture_output=True,
                                text=True)
        if result.returncode == 0:
            return [("remote", (True, result.stdout.strip()))]
        hint = f"add it with: git remote add {self.remote} https://huggingface.co/spaces/{self.space}"
        return [("remote", (False, hint))]

    def fetch(self) -> None:
        git("fetch", "-q", self.remote)

    def deployed(self) -> str | None:
        return ref_sha(f"{self.remote}/main")

    def status(self) -> Status:
        key = token()
        request = urllib.request.Request(f"https://huggingface.co/api/spaces/{self.space}/runtime",
                                         headers={"Authorization": f"Bearer {key}"} if key else {})
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.load(response)
        return Status(data["stage"], data.get("sha"), state(data["stage"]))

    def plan(self, sha: str, any_branch: bool) -> Plan:
        remote_sha = self.deployed()
        status = self.status()
        fast_forward = remote_sha is not None and is_ancestor(remote_sha, sha)
        mode = decide(sha, remote_sha, status.stage, status.sha, fast_forward,
                      remote_sha is not None and not fast_forward and known(remote_sha, any_branch))
        notes = []
        if mode == "rollback":
            notes = ["the Space would lose:", git("log", "--oneline", f"{sha}..{remote_sha}")]
        if mode == "foreign":
            notes = ["commits only on the Space:",
                     git("log", "--oneline", str(remote_sha), "--not", "--branches", "--remotes=origin")]
        cmd = command(mode, sha, remote_sha, self.remote) if mode in ("push", "rollback") else None
        return Plan(mode, cmd, remote_sha, notes)

    def headers(self) -> dict[str, str]:
        """The Space proxy reads the HF token from `X-HF-Authorization`, so `Authorization` stays for the admin."""
        return {"X-HF-Authorization": f"Bearer {token()}"} if self.private else {}

    def check_build(self, sha: str, previous: str) -> tuple[int, list[str]]:
        try:
            result = subprocess.run(["uv", "run", "hf", "spaces", "logs", "--build", self.space],
                                    capture_output=True, text=True, timeout=120, check=True)
        except (subprocess.SubprocessError, OSError) as e:
            return 2, [f"Cannot read the build log: {e}"]
        problems = check_build_log(result.stdout.splitlines(), sha, previous)
        return (1, problems) if problems else (0, [f"Fresh build of {sha[:7]}"])

    def restart(self) -> None:
        from huggingface_hub import HfApi  # only in the uv environment
        HfApi().restart_space(self.space, factory_reboot=True)

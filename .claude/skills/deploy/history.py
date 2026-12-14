"""How a commit relates to what the host has: the host-neutral part of `Host.plan`."""
import subprocess

from host import Mode
from repo import git, is_ancestor, ref_sha


def decide(target: str, deployed: str | None, running: bool, running_sha: str | None, fast_forward: bool,
           known: bool) -> Mode:
    """none: the host has `target` and runs it. push: nothing deployed yet, or `target` contains what is. rollback:
    `target` replaces commits that are known here. foreign: it would replace commits that exist nowhere else."""
    if deployed == target and running and running_sha == target:
        return "none"
    if deployed is None or fast_forward:
        return "push"
    return "rollback" if known else "foreign"


def known(sha: str, any_branch: bool) -> bool:
    """Whether a commit the host has is known here: on main or origin/main, or with `any_branch` on any local or origin
    branch."""
    if not any_branch:
        return any(is_ancestor(sha, ref) for ref in ("main", "origin/main") if ref_sha(ref))
    try:
        branches = git("branch", "--all", "--contains", sha, "--format=%(refname)").splitlines()
    except subprocess.CalledProcessError:  # a commit that does not exist here
        return False
    return any(ref.startswith(("refs/heads/", "refs/remotes/origin/")) for ref in branches)

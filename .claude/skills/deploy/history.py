"""How a commit relates to what the host has: the host-neutral part of `Host.plan`."""
import subprocess

from host import Mode
from repo import git, is_ancestor, ref_sha


def decide(target: str, deployed: str | None, running: bool, running_sha: str | None, fast_forward: bool,
           known: bool) -> Mode:
    """none: the host has `target` and runs it. push: nothing deployed yet, or `target` contains what is. rollback:
    `target` replaces commits that are on a branch here. foreign: it replaces a commit that is on no branch here (rewritten
    history, or a deploy from another clone)."""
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


MAX_LOST = 30


def lost(target: str, deployed: str, mode: str) -> list[str]:
    """The notes that tell what a rollback or foreign deploy of `target` replaces on the host, which has `deployed`:
    the commits of `deployed` whose changes `target` lacks (a commit rewritten by an amend or a rebase is not lost)."""
    if ref_sha(deployed) is None:
        return [(f"the app runs {deployed}, a commit that is unknown here: it was deployed from another clone, and its "
                 "changes may exist only there")]
    notes = []
    if mode == "foreign":
        notes.append(f"the app runs {deployed[:7]}, a commit that is on no branch here, only in this clone's history "
                     "(e.g. rewritten by an amend or a rebase)")
    commits = git("log", "--oneline", "--cherry-pick", "--right-only", f"{target}...{deployed}").splitlines()
    if not commits:
        return [*notes, "the app would lose no change: the target has the changes of every commit it replaces"]
    more = [f"and {len(commits) - MAX_LOST} more"] if len(commits) > MAX_LOST else []
    return [*notes, "the app would lose:", *commits[:MAX_LOST], *more]

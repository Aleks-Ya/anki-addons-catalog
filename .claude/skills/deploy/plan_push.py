"""Work out how /deploy deploys <rev> to the host: not at all, a plain push, a forced rollback, or not safely.

Usage: uv run python plan_push.py <rev> <production|staging>
Run from the repository root after candidates.py (it fetches). Prints the target, what the host was last given and
runs, and a `push:` line:
- none: the host already has <rev> and runs it; nothing to deploy.
- push: deploy <rev> as it is (on HF: it contains the Space remote's main).
- rollback: the deploy replaces commits the host has, but they are known here (on production: on main or
  origin/main; on staging: on any local or origin branch, since staging can run a feature branch). On HF the push is
  forced. The commits the host would lose follow.
- foreign: the host has commits that exist nowhere else (e.g. edits made on huggingface.co); never overwrite them.
For push and rollback, a `command:` line gives the exact command to run.
"""
import sys

from repo import ref_sha, version_at
from target import get_target


def main(rev: str, name: str) -> int:
    target = get_target(name)
    sha = ref_sha(rev)
    if not sha:
        print(f"Not a commit: {rev}")
        return 1
    plan = target.host.plan(sha, target.any_branch)
    status = target.host.status()
    print(f"target: {sha} {version_at(sha)}")
    print(f"deployed: {plan.deployed or 'none'}")
    print(f"running: {status.stage} {status.sha}")
    print(f"push: {plan.mode}")
    if plan.command:
        print(f"command: {plan.command}")
    for note in plan.notes:
        print(note)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))

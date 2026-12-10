"""Check what /deploy needs before it picks a version: the host's own checks (e.g. its git remote), and a tree with
nothing uncommitted.

Usage: uv run python preconditions.py <production|staging>
Run from the repository root. Prints one "PASS|FAIL <check>: <detail>" line per check. Exits 0 when all pass, 1 when
a check of the host fails (stop), and 2 when only uncommitted changes fail: only commits can be deployed, so ask
whether to commit them first.
"""
import sys

from host import Check
from repo import git
from target import get_target


def committed(status: str) -> Check:
    """From `git status --porcelain`: whether the tree is clean, else the uncommitted files."""
    return not status, ", ".join(line.strip() for line in status.splitlines()) or "clean tree"


def exit_code(host_ok: bool, clean: bool) -> int:
    return 1 if not host_ok else 0 if clean else 2


def main(name: str) -> int:
    host_checks = get_target(name).host.preconditions()
    clean = committed(git("status", "--porcelain"))
    for check, (ok, detail) in [*host_checks, ("committed", clean)]:
        print(f"{'PASS' if ok else 'FAIL'} {check}: {detail}")
    return exit_code(all(ok for _, (ok, _) in host_checks), clean[0])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))

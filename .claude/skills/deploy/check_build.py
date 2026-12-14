"""Check that the host really built <target>, not a stale image from a cache.

Usage: uv run python check_build.py <target-sha> <previous-sha> <production|staging>
<previous> is the commit the host ran before the deploy. On Fly.io, the script checks that the machines run the
image labelled with <target>: /deploy builds an export of the commit, so a cache can't mix in another one. Exits 0
when the build is fresh, 1 when it is stale or for another commit, 2 when the check can't run.
"""
import sys

from target import get_target


def main(sha: str, previous: str, name: str) -> int:
    code, lines = get_target(name).host.check_build(sha, previous)
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2], sys.argv[3]))

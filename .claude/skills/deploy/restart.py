"""Rebuild and restart the commit the host runs, without any cache (on Fly.io: a deploy with --no-cache). It returns
when the host runs the rebuilt image; the site is down for about a minute. Then check it with `wait_running.py`.

Usage: uv run python restart.py <production|staging>
"""
import sys

from target import get_target

if __name__ == "__main__":
    host = get_target(sys.argv[1]).host
    host.restart()
    print(f"Restarted {host.describe()} without cache")

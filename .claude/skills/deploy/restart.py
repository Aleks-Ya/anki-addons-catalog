"""Rebuild and restart the commit the host runs, without any cache (on HF: a factory rebuild). The site is down for
about a minute. Then wait with `wait_running.py --restarted`.

Usage: uv run python restart.py <production|staging>
"""
import sys

from target import get_target

if __name__ == "__main__":
    host = get_target(sys.argv[1]).host
    host.restart()
    print(f"Restarted {host.describe()} without cache")

"""Wait until the host runs the given commit, polling its status.

Usage: uv run python wait_running.py <sha> <production|staging>
Polls every 20 s for up to 15 min and prints each stage. Exits 0 when the host runs <sha>, 1 on an error stage, 2 on
timeout.
"""
import sys
import time

from host import Host
from target import get_target

INTERVAL_SECONDS = 20
ATTEMPTS = 45


def main(sha: str, host: Host) -> int:
    for attempt in range(ATTEMPTS):
        status = host.status()
        print(time.strftime("%H:%M:%S"), status.stage, status.sha, flush=True)
        if status.state == "running" and status.sha == sha:
            return 0
        if status.state == "error":
            return 1
        if attempt < ATTEMPTS - 1:
            time.sleep(INTERVAL_SECONDS)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], get_target(sys.argv[2]).host))

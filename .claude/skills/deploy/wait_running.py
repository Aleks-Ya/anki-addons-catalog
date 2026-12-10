"""Wait until the host runs the given commit, polling its status.

Usage: uv run python wait_running.py [--restarted] <sha> <production|staging>
Polls every 20 s for up to 15 min and prints each stage. Exits 0 when the host runs <sha>, 1 on an error stage, 2 on
timeout. With --restarted (after restart.py, which rebuilds the commit already running), the host must first stop
running, so the old container doesn't count.
"""
import sys
import time

from host import Host
from target import get_target

INTERVAL_SECONDS = 20
ATTEMPTS = 45


def main(sha: str, host: Host, restarted: bool = False) -> int:
    left_running = not restarted
    for attempt in range(ATTEMPTS):
        status = host.status()
        print(time.strftime("%H:%M:%S"), status.stage, status.sha, flush=True)
        left_running = left_running or status.state != "running"
        if status.state == "running" and status.sha == sha and left_running:
            return 0
        if status.state == "error":
            return 1
        if attempt < ATTEMPTS - 1:
            time.sleep(INTERVAL_SECONDS)
    return 2


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--restarted"]
    sys.exit(main(args[0], get_target(args[1]).host, "--restarted" in sys.argv))

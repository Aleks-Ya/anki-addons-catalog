"""What /deploy needs from the platform that hosts the site: the interface between the host-neutral scripts and one
module per host (`flyio.py` for Fly.io). A new host needs a module with a class that has these methods, and
its targets in `target.py`."""
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

Check = tuple[bool, str]  # passed, and the detail
State = Literal["running", "starting", "error"]
Mode = Literal["none", "push", "rollback", "foreign"]


@dataclass(frozen=True)
class Status:
    """What the host runs now."""
    stage: str  # the host's own word, printed as it is
    sha: str | None
    state: State


@dataclass(frozen=True)
class Plan:
    """How to deploy a commit. none: the host has it and runs it. push: deploy it as it is. rollback: the deploy
    replaces later or other commits (they are in `notes`); on production, ask the user first. foreign: the same, but
    the host has a commit that is on no branch here (`notes` say whether it is still in this clone's history)."""
    mode: Mode
    command: str | None  # the exact command that deploys the commit, for every mode but none
    deployed: str | None  # the commit the host was last given
    notes: list[str] = field(default_factory=list)


@runtime_checkable
class Host(Protocol):
    def describe(self) -> str:
        """The host in a few words, for the output."""
        ...

    def preconditions(self) -> list[tuple[str, Check]]:
        """The host's own checks before a deploy, e.g. that a git remote exists."""
        ...

    def fetch(self) -> None:
        """Bring the local view of what the host has up to date."""
        ...

    def deployed(self) -> str | None:
        """The commit the host was last given, which may not run yet."""
        ...

    def status(self) -> Status:
        ...

    def plan(self, sha: str, any_branch: bool) -> Plan:
        """How to deploy `sha`. `any_branch`: a commit on any local or origin branch counts as known, not only one on
        main (staging may run a feature branch)."""
        ...

    def headers(self) -> dict[str, str]:
        """The headers every request to the site needs, e.g. a token for a private site."""
        ...

    def check_build(self, sha: str, previous: str) -> tuple[int, list[str]]:
        """Whether the host really built `sha` (`previous`: what it ran before): 0 and what was found, 1 and the
        problems, 2 and why the check could not run."""
        ...

    def restart(self) -> None:
        """Rebuild and restart the current commit without any cache; return when the host runs the rebuilt image."""
        ...

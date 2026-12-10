"""The git helpers the /deploy scripts share: they work on the local repository and know no host."""
import re
import subprocess

VERSION_FILE = "src/anki_addons_catalog/__init__.py"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def ref_sha(ref: str) -> str | None:
    result = subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], check=False,
                            capture_output=True, text=True)
    return result.stdout.strip() or None


def is_ancestor(ancestor: str, descendant: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, descendant], check=False).returncode == 0


def version_at(sha: str) -> str:
    match = re.search(r'__version__ = "([^"]+)"', git("show", f"{sha}:{VERSION_FILE}"))
    return match.group(1) if match else "?"

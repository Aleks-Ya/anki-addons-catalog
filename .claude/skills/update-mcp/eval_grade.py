"""Scores AI answers against a test question set; local_check.py --eval asks the questions and calls it.

A case is a JSON object: "question", and optionally "filters" (the visitor's search filters as a URL query string,
e.g. "nopaid=1"), "subject" (ids of the addons the question is about: they may be linked and do not count as
recommendations), "expect_any" (at least one of these ids must be linked), "forbid" (none of these ids may be
linked), "mention" (each item must be in the answer, case ignored; "|" separates alternatives) and "max_addons"
(default 7: the most addons, not counting "subject", that the answer may link).
"""
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from anki_addons_catalog.application.ask import normalize_query, referenced_ids

MAX_ADDONS = 7
Check = tuple[bool, str]


@dataclass(frozen=True)
class Case:
    question: str
    filters: str = ""
    subject: list[int] = field(default_factory=list)
    expect_any: list[int] = field(default_factory=list)
    forbid: list[int] = field(default_factory=list)
    mention: list[str] = field(default_factory=list)
    max_addons: int = MAX_ADDONS

    @property
    def name(self) -> str:
        return f"{self.question!r}" + (f" [{self.filters}]" if self.filters else "")


def load_cases(path: Path) -> list[Case]:
    """The cases of a JSON file; raises ValueError for a file that is not a list of valid cases."""
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, list) or not data:
            raise ValueError("expected a non-empty JSON list")
        return [Case(**item) for item in data]
    except (OSError, TypeError, json.JSONDecodeError) as e:
        raise ValueError(f"{path}: {e}") from e


def find_record(records: list[dict[str, Any]], case: Case) -> dict[str, Any] | None:
    """The newest question log record of a case: the same normalized question and filters."""
    query = normalize_query(case.question)
    matches = [r for r in records if r.get("query") == query and (r.get("filters") or "") == case.filters]
    return matches[-1] if matches else None


def grade(case: Case, record: dict[str, Any] | None) -> Check:
    if record is None:
        return False, "not in the question log"
    if record.get("outcome") != "answered":
        return False, f"outcome {record.get('outcome')}" + (f": {record['error']}" if record.get("error") else "")
    answer = record.get("answer") or ""
    linked = referenced_ids(answer)
    recommended = [i for i in linked if i not in case.subject]
    problems = []
    if len(recommended) > case.max_addons:
        problems.append(f"{len(recommended)} addons, more than {case.max_addons}")
    if case.expect_any and not set(case.expect_any) & set(linked):
        problems.append(f"none of {case.expect_any} linked")
    if forbidden := [i for i in case.forbid if i in linked]:
        problems.append(f"forbidden {forbidden} linked")
    lower = answer.lower()
    problems += [f"no {item!r} in the answer" for item in case.mention
                 if not any(word.lower() in lower for word in item.split("|"))]
    cost = f"${record.get('cost_usd') or 0:.4f}"
    if problems:
        return False, f"{'; '.join(problems)} ({cost})"
    return True, f"{len(recommended)} addons ({cost})"


def report(cases: list[Case], records: list[dict[str, Any]]) -> tuple[list[tuple[str, Check]], list[str]]:
    """The check of each case and the summary lines: the score and the cost of the cases' answers."""
    found = [find_record(records, case) for case in cases]
    results = [(f"eval {case.name}", grade(case, record)) for case, record in zip(cases, found, strict=True)]
    passed = sum(ok for _, (ok, _) in results)
    costs = [r.get("cost_usd") or 0 for r in found if r is not None]
    average = sum(costs) / len(costs) if costs else 0.0
    return results, [f"eval score: {passed}/{len(cases)}",
                     f"eval cost: ${sum(costs):.4f} total, ${average:.4f} per question"]

import json
from pathlib import Path

import pytest
from eval_grade import Case, find_record, grade, load_cases, report

CASES = Path(__file__).parents[2] / ".claude" / "skills" / "update-mcp" / "eval_cases.json"


def record(answer: str, *, query: str = "q", outcome: str = "answered", filters: str | None = None,
           cost: float = 0.01) -> dict[str, object]:
    return {"query": query, "outcome": outcome, "answer": answer, "filters": filters, "cost_usd": cost}


def links(*ids: int) -> str:
    return " ".join(f"[A{i}](/addon/{i})" for i in ids)


def test_the_test_set_loads() -> None:
    cases = load_cases(CASES)
    assert len(cases) >= 10
    assert len({(c.question, c.filters) for c in cases}) == len(cases)


@pytest.mark.parametrize("content", ["[]", "{}", "not json", '[{"question": "q", "unknown": 1}]', '[{"x": 1}]'])
def test_load_cases_rejects_bad_files(tmp_path: Path, content: str) -> None:
    path = tmp_path / "cases.json"
    path.write_text(content)
    with pytest.raises(ValueError):
        load_cases(path)


def test_find_record_matches_the_normalized_question_and_filters() -> None:
    records = [record("old", query="edit  notes"), record("plain", query="edit notes"),
               record("filtered", query="edit notes", filters="nopaid=1")]
    assert find_record(records, Case("edit  notes "))["answer"] == "plain"  # type: ignore[index]
    assert find_record(records, Case("edit notes", filters="nopaid=1"))["answer"] == "filtered"  # type: ignore[index]
    assert find_record(records, Case("other")) is None


def test_grade_passes_a_good_answer() -> None:
    case = Case("q", subject=[1], expect_any=[2, 3], forbid=[9], mention=["built-in|built into"])
    assert grade(case, record(f"Built into Anki. {links(1, 2, 4, 5, 6, 7)}")) == (True, "5 addons ($0.0100)")


def test_grade_lists_every_problem() -> None:
    case = Case("q", expect_any=[2], forbid=[9], mention=["Anki"], max_addons=1)
    ok, detail = grade(case, record(f"{links(9, 8)} and [author](/addon/2/author)"))
    assert not ok
    assert detail == ("2 addons, more than 1; none of [2] linked; forbidden [9] linked; no 'Anki' in the answer "
                      "($0.0100)")


def test_grade_fails_an_unanswered_question() -> None:
    assert grade(Case("q"), None) == (False, "not in the question log")
    assert grade(Case("q"), {**record("", outcome="failed"), "error": "boom"}) == (False, "outcome failed: boom")


def test_grade_counts_ankiweb_links() -> None:
    assert not grade(Case("q", max_addons=0), record("[x](https://ankiweb.net/shared/info/5)"))[0]


def test_report_scores_and_costs() -> None:
    cases = [Case("a", expect_any=[1]), Case("b", expect_any=[1]), Case("c")]
    results, summary = report(cases, [record(links(1), query="a", cost=0.02), record(links(2), query="b", cost=0.04)])
    assert [ok for _, (ok, _) in results] == [True, False, False]
    assert results[0][0] == "eval 'a'"
    assert summary == ["eval score: 1/3", "eval cost: $0.0600 total, $0.0300 per question"]


def test_case_name_shows_the_filters() -> None:
    assert Case("tts", filters="nopaid=1").name == "'tts' [nopaid=1]"
    assert json.loads(CASES.read_text())  # the file stays valid JSON

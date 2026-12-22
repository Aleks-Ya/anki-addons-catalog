import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from anki_addons_catalog.application.usage import AI_COST_USD, KEYWORD_SEARCH, QuestionRecord, UsageStats
from anki_addons_catalog.bootstrap import create_usage
from anki_addons_catalog.config import Settings


def test_counts_per_day() -> None:
    day = [date(2026, 10, 1)]
    usage = UsageStats(today=lambda: day[0])
    assert not usage.persistent and usage.first_day() is None
    usage.add(KEYWORD_SEARCH)
    usage.add(KEYWORD_SEARCH)
    usage.add(AI_COST_USD, 0.25)
    day[0] = date(2026, 10, 2)
    usage.add(KEYWORD_SEARCH)

    assert usage.today(KEYWORD_SEARCH) == 1
    assert usage.today(AI_COST_USD) == 0
    assert usage.daily() == [("2026-10-02", {KEYWORD_SEARCH: 1}),
                             ("2026-10-01", {KEYWORD_SEARCH: 2, AI_COST_USD: 0.25})]
    assert usage.daily(days=1) == [("2026-10-02", {KEYWORD_SEARCH: 1})]
    assert usage.totals() == {KEYWORD_SEARCH: 3, AI_COST_USD: 0.25}
    assert usage.first_day() == "2026-10-01"


def test_file_database_survives_reopening(tmp_path: Path) -> None:
    path = str(tmp_path / "usage.sqlite3")
    usage = UsageStats(path)
    usage.add(KEYWORD_SEARCH)
    usage.close()
    reopened = UsageStats(path)
    assert reopened.persistent
    assert reopened.today(KEYWORD_SEARCH) == 1


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg, arg-type]


def test_create_usage_uses_the_file_else_memory(tmp_path: Path) -> None:
    file_db = str(tmp_path / "usage.sqlite3")
    assert create_usage(settings(usage_db=file_db)).path == file_db
    assert not create_usage(settings()).persistent


def test_database_without_the_model_column_gets_it(tmp_path: Path) -> None:
    path = tmp_path / "usage.sqlite3"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE questions (id INTEGER PRIMARY KEY, asked_at TEXT NOT NULL, query TEXT NOT NULL, "
                "snapshot TEXT, outcome TEXT NOT NULL, rounds INTEGER, input_tokens INTEGER, output_tokens INTEGER, "
                "cache_read_tokens INTEGER, cache_write_tokens INTEGER, cost_usd REAL, duration_ms INTEGER, "
                "answer TEXT, addon_ids TEXT, trace TEXT, error TEXT)")
    old.execute("INSERT INTO questions (asked_at, query, outcome) VALUES ('2099-01-01T00:00:00+00:00', 'old', 'x')")
    old.commit()
    old.close()
    usage = UsageStats(str(path))
    usage.record_question(QuestionRecord("new", model="claude-haiku-5-5", input_cost_usd=0.5))
    assert [(q["query"], q["model"]) for q in usage.questions()] == [("new", "claude-haiku-5-5"), ("old", None)]
    assert [q["input_cost_usd"] for q in usage.iter_questions()] == [None, 0.5]


def test_answered_daily_averages_the_answered_questions_and_their_cost_parts() -> None:
    usage = UsageStats(now=lambda: datetime(2026, 10, 2, 12, tzinfo=UTC))
    usage.record_question(QuestionRecord("old", outcome="answered", asked_at="2026-10-01T09:00:00+00:00",
                                         cost_usd=0.04, model="claude-sonnet-5-5"))
    usage._db.execute("UPDATE questions SET input_cost_usd = NULL, output_cost_usd = NULL, "
                      "cache_write_cost_usd = NULL, cache_read_cost_usd = NULL")  # logged before the parts
    for cost, model in ((0.01, "claude-haiku-5-5"), (0.03, "claude-sonnet-5-5")):
        usage.record_question(QuestionRecord("new", outcome="answered", cost_usd=cost, model=model,
                                             input_cost_usd=cost / 2, output_cost_usd=cost / 4,
                                             cache_write_cost_usd=cost / 8, cache_read_cost_usd=cost / 8))
    usage.record_question(QuestionRecord("cached", outcome="cached", model="claude-haiku-5-5"))
    usage.record_question(QuestionRecord("failed", outcome="failed", cost_usd=1.0, input_cost_usd=1.0))
    today, yesterday = usage.answered_daily()
    assert today["day"] == "2026-10-02" and today["answered"] == 2
    assert sorted(today["models"].split(",")) == ["claude-haiku-5-5", "claude-sonnet-5-5"]
    assert [round(today[k], 6) for k in ("cost", "input", "output", "cache_write", "cache_read")] == [
        0.02, 0.01, 0.005, 0.0025, 0.0025]
    assert yesterday == {"day": "2026-10-01", "answered": 1, "cost": 0.04, "input": None, "output": None,
                         "cache_write": None, "cache_read": None, "models": "claude-sonnet-5-5"}
    assert [r["day"] for r in usage.answered_daily(days=1)] == ["2026-10-02"]


def test_questions_round_trip() -> None:
    usage = UsageStats(now=lambda: datetime(2026, 10, 1, 12, 30, tzinfo=UTC))
    trace = [{"stop": "tool_use", "tools": [{"name": "search_addons", "arguments": {"query": "kanji"}}]},
             {"stop": "end_turn", "tools": []}]
    usage.record_question(QuestionRecord("kanji", "2026-09-01", "answered", rounds=2, cost_usd=0.03,
                                         answer="Use it.", addon_ids=[1, 2], trace=trace))
    usage.record_question(QuestionRecord("other", outcome="cached"))
    assert usage.question_count() == 2
    newest, oldest = usage.questions()
    assert (newest["query"], oldest["query"]) == ("other", "kanji")
    assert oldest["tool_calls"] == 1 and oldest["asked_at"] == "2026-10-01T12:30:00+00:00"
    assert "answer" not in oldest
    full = usage.question(oldest["id"])
    assert full is not None and full["trace"] == trace and full["addon_ids"] == [1, 2] and full["answer"] == "Use it."
    assert usage.question(999) is None
    assert [q["query"] for q in usage.iter_questions()] == ["kanji", "other"]


def test_old_questions_are_pruned_when_a_question_is_recorded() -> None:
    now = [datetime(2026, 10, 1, tzinfo=UTC)]
    usage = UsageStats(question_days=90, now=lambda: now[0])
    usage.record_question(QuestionRecord("old"))
    now[0] += timedelta(days=60)
    usage.record_question(QuestionRecord("middle"))
    now[0] += timedelta(days=31)
    usage.record_question(QuestionRecord("new"))
    assert [q["query"] for q in usage.iter_questions()] == ["middle", "new"]


def test_old_questions_are_pruned_on_close(tmp_path: Path) -> None:
    path = str(tmp_path / "usage.sqlite3")
    now = [datetime(2026, 10, 1, tzinfo=UTC)]
    usage = UsageStats(path, question_days=90, now=lambda: now[0])
    usage.record_question(QuestionRecord("old"))
    now[0] += timedelta(days=91)
    usage.close()
    assert list(UsageStats(path, now=lambda: now[0]).iter_questions()) == []


def test_this_month_sums_only_the_current_month() -> None:
    day = [date(2026, 10, 31)]
    usage = UsageStats(today=lambda: day[0])
    usage.add(AI_COST_USD, 1.0)
    day[0] = date(2026, 11, 1)
    usage.add(AI_COST_USD, 0.25)
    day[0] = date(2026, 11, 2)
    usage.add(AI_COST_USD, 0.5)
    assert usage.this_month(AI_COST_USD) == 0.75
    assert usage.this_month(KEYWORD_SEARCH) == 0

import sqlite3
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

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


def test_backup_survives_restart(tmp_path: Path) -> None:
    backup = tmp_path / "usage.sqlite3"
    usage = UsageStats(backup=str(backup))
    assert usage.persistent and not backup.exists()
    usage.add(KEYWORD_SEARCH)
    usage.save()
    usage.add(KEYWORD_SEARCH)
    usage.close()
    restored = UsageStats(backup=str(backup))
    assert restored.path == ":memory:" and restored.today(KEYWORD_SEARCH) == 2


def test_save_writes_only_changes(tmp_path: Path) -> None:
    backup = tmp_path / "usage.sqlite3"
    usage = UsageStats(backup=str(backup))
    usage.save()
    assert not backup.exists()
    usage.add(KEYWORD_SEARCH)
    usage.save()
    backup.write_bytes(b"replaced")
    usage.save()
    assert backup.read_bytes() == b"replaced"


def test_damaged_backup_starts_empty(tmp_path: Path) -> None:
    backup = tmp_path / "usage.sqlite3"
    backup.write_bytes(b"not a database" * 100)
    usage = UsageStats(backup=str(backup))
    assert usage.first_day() is None
    usage.add(KEYWORD_SEARCH)
    usage.close()
    assert UsageStats(backup=str(backup)).today(KEYWORD_SEARCH) == 1


def settings(**values: object) -> Settings:
    return Settings(_env_file=None, **values)  # type: ignore[call-arg, arg-type]


def test_create_usage_prefers_setting_then_mounted_volume(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    mounted = create_usage(settings(data_dir=str(tmp_path)))
    assert mounted.path == ":memory:" and mounted.backup == str(tmp_path / "usage.sqlite3")
    file_db = str(tmp_path / "x.db")
    explicit = create_usage(settings(usage_db=file_db, data_dir=str(tmp_path)))
    assert explicit.path == file_db and explicit.backup is None
    assert not create_usage(settings(data_dir="")).persistent
    assert not caplog.records
    assert not create_usage(settings(data_dir=str(tmp_path / "missing"))).persistent
    assert "is not a writable directory" in caplog.text


def test_missing_default_data_dir_is_silent(caplog: pytest.LogCaptureFixture, tmp_path: Path) -> None:
    defaults = settings()
    assert "data_dir" not in defaults.model_fields_set
    object.__setattr__(defaults, "data_dir", str(tmp_path / "missing"))  # as if the default were missing here
    assert not create_usage(defaults).persistent
    assert not caplog.records


def test_backup_opens_in_file_mode(tmp_path: Path) -> None:
    """The backup file of an object-store mount is a normal SQLite database: a host with a real disk can use it as
    ANKI_CATALOG_USAGE_DB."""
    path = str(tmp_path / "usage.sqlite3")
    backup = UsageStats(backup=path)
    backup.add(KEYWORD_SEARCH, 2)
    backup.record_question(QuestionRecord("kanji", outcome="answered", model="claude-haiku-5-5"))
    backup.close()
    file = UsageStats(path)
    assert file.today(KEYWORD_SEARCH) == 2 and [q["query"] for q in file.questions()] == ["kanji"]
    file.add(KEYWORD_SEARCH)
    file.close()
    assert UsageStats(path).today(KEYWORD_SEARCH) == 3


def test_backup_without_the_model_column_gets_it(tmp_path: Path) -> None:
    backup = tmp_path / "usage.sqlite3"
    old = sqlite3.connect(backup)
    old.execute("CREATE TABLE questions (id INTEGER PRIMARY KEY, asked_at TEXT NOT NULL, query TEXT NOT NULL, "
                "snapshot TEXT, outcome TEXT NOT NULL, rounds INTEGER, input_tokens INTEGER, output_tokens INTEGER, "
                "cache_read_tokens INTEGER, cache_write_tokens INTEGER, cost_usd REAL, duration_ms INTEGER, "
                "answer TEXT, addon_ids TEXT, trace TEXT, error TEXT)")
    old.execute("INSERT INTO questions (asked_at, query, outcome) VALUES ('2099-01-01T00:00:00+00:00', 'old', 'x')")
    old.commit()
    old.close()
    usage = UsageStats(backup=str(backup))
    usage.record_question(QuestionRecord("new", model="claude-haiku-5-5"))
    assert [(q["query"], q["model"]) for q in usage.questions()] == [("new", "claude-haiku-5-5"), ("old", None)]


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


def test_old_questions_are_pruned_on_save(tmp_path: Path) -> None:
    now = [datetime(2026, 10, 1, tzinfo=UTC)]
    usage = UsageStats(backup=str(tmp_path / "usage.sqlite3"), question_days=90, now=lambda: now[0])
    usage.record_question(QuestionRecord("old"))
    now[0] += timedelta(days=60)
    usage.record_question(QuestionRecord("new"))
    now[0] += timedelta(days=31)
    usage.close()
    restored = UsageStats(backup=str(tmp_path / "usage.sqlite3"), now=lambda: now[0])
    assert [q["query"] for q in restored.iter_questions()] == ["new"]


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

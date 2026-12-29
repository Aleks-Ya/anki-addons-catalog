import asyncio
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest

from anki_addons_catalog.adapters.mcp.catalog import McpCatalog
from anki_addons_catalog.application import usage as u
from anki_addons_catalog.application.ask import (
    FINAL_ROUND_NOTE,
    SYSTEM_PROMPT,
    AskService,
    BudgetExhausted,
    _tool_status,
    budget_message,
    extract_cards,
    normalize_query,
    referenced_ids,
    with_filters,
)
from anki_addons_catalog.application.limits import Budget, Pricing
from anki_addons_catalog.application.usage import UsageStats
from anki_addons_catalog.config import Settings
from anki_addons_catalog.domain.errors import LlmQuotaExhausted
from anki_addons_catalog.domain.models import AddonCard, AnswerEvent, LlmTurn, SearchFilters, ToolCall, Usage
from tests.conftest import FakeLlm
from tests.fixtures import FORK, FORK_OF_FORK, HEATMAP, KANJI, OCCLUSION

pytestmark = pytest.mark.anyio

PRICING = Pricing(2, 10, 0.2, 2.5)
TOOLS = ["search_addons", "get_addon", "check_compatibility"]


def answer(text: str) -> LlmTurn:
    return LlmTurn(assistant_content=[{"type": "text", "text": text}], text=text, tool_calls=[],
                   stop_reason="end_turn", usage=Usage(input_tokens=1000, output_tokens=200), model="claude-haiku-5-5")


def tools(*calls: ToolCall) -> LlmTurn:
    content = [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments} for c in calls]
    return LlmTurn(assistant_content=content, text="", tool_calls=list(calls), stop_reason="tool_use",
                   usage=Usage(input_tokens=1000, output_tokens=50))


def service(catalog: McpCatalog, llm: FakeLlm, budget_usd: float = 1.0, max_rounds: int = 3,
            usage: UsageStats | None = None, allowed_tools: list[str] = TOOLS) -> AskService:
    async def snapshot() -> str:
        return "2026-09-01"
    return AskService(catalog, llm, Budget(budget_usd, -1, PRICING, today=lambda: date(2026, 10, 1)),
                      allowed_tools=allowed_tools, max_tool_rounds=max_rounds, snapshot=snapshot, usage=usage)


async def collect(ask: AskService, query: str, filters: SearchFilters | None = None) -> list[AnswerEvent]:
    return [event async for event in ask.ask(query, filters)]


async def test_offers_every_configured_tool_including_list_tags(catalog: McpCatalog) -> None:
    configured = Settings.model_fields["ai_tools"].default
    ask = AskService(catalog, FakeLlm([]), Budget(1.0, -1, PRICING), allowed_tools=configured)
    names = [t.name for t in await ask.tools()]
    assert sorted(names) == sorted(configured)
    assert "list_tags" in names


async def test_answers_with_tool_calls_and_cards(catalog: McpCatalog) -> None:
    llm = FakeLlm([
        tools(ToolCall("t1", "search_addons", {"query": "kanji"}),
              ToolCall("t2", "check_compatibility", {"addon_ids": [KANJI], "anki_version": "25.02"})),
        answer(f"Use [Kanji Helper](/addon/{KANJI})."),
    ])
    events = await collect(service(catalog, llm), "  kanji   for 25.02 ")

    types = [e.type for e in events]
    assert types[-3:] == ["answer", "addons", "done"]
    assert "Searching for “kanji”" in [e.data for e in events if e.type == "status"]
    assert "".join(e.data for e in events if e.type == "text") == f"Use [Kanji Helper](/addon/{KANJI})."
    cards = next(e.data for e in events if e.type == "addons")
    assert [c["id"] for c in cards] == [KANJI]

    assert {t.name for t in llm.tools} == set(TOOLS)
    assert llm.requests[0][0]["content"] == "(Dataset snapshot: 2026-09-01.)\n\nSearch query: kanji for 25.02"
    results = llm.requests[1][-1]["content"]
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"]
    assert all(not r["is_error"] for r in results)


async def test_linked_addons_get_full_cards_even_when_only_compare_forks_named_them(catalog: McpCatalog) -> None:
    llm = FakeLlm([
        tools(ToolCall("t1", "compare_forks", {"addon_id": HEATMAP})),
        answer(f"Try [Heatmap Revived](/addon/{FORK}) or [Heatmap Plus](/addon/{FORK_OF_FORK})."),
    ])
    events = await collect(service(catalog, llm, allowed_tools=[*TOOLS, "compare_forks"]), "heatmap forks")
    cards = next(e.data for e in events if e.type == "addons")
    assert [c["id"] for c in cards] == [FORK, FORK_OF_FORK]
    assert [c["ai_summary"] for c in cards] == ["Maintained fork of the review heatmap.", "Review heatmap with more colors."]
    assert all(c["update_date"] for c in cards)


async def test_records_the_question_trace(catalog: McpCatalog) -> None:
    llm = FakeLlm([tools(ToolCall("t1", "search_addons", {"query": "kanji"})),
                   answer(f"Use [Kanji Helper](/addon/{KANJI}).")])
    usage = UsageStats()
    await collect(service(catalog, llm, usage=usage), " kanji ")
    (q,) = usage.iter_questions()
    assert (q["query"], q["snapshot"], q["outcome"], q["rounds"]) == ("kanji", "2026-09-01", "answered", 2)
    assert (q["input_tokens"], q["output_tokens"]) == (2000, 250)
    assert q["cost_usd"] == pytest.approx(usage.today(u.AI_COST_USD))
    assert q["answer"] == f"Use [Kanji Helper](/addon/{KANJI})." and q["addon_ids"] == [KANJI]
    first, last = q["trace"]
    assert first["stop"] == "tool_use" and last["stop"] == "end_turn" and last["tools"] == []
    (call,) = first["tools"]
    assert call["name"] == "search_addons" and call["arguments"] == {"query": "kanji"}
    assert not call["is_error"] and call["result_chars"] > 0
    assert q["error"] is None and q["duration_ms"] >= 0
    assert q["model"] == "claude-haiku-5-5"


async def test_records_failures_and_refusals(catalog: McpCatalog) -> None:
    class Broken(FakeLlm):
        async def turn(self, *args: Any, **kwargs: Any) -> LlmTurn:
            raise RuntimeError("boom")

    usage = UsageStats()
    await collect(service(catalog, Broken([]), usage=usage), "a")
    refusal = LlmTurn(assistant_content=[], text="", tool_calls=[], stop_reason="refusal")
    await collect(service(catalog, FakeLlm([refusal]), usage=usage), "b")
    failed, refused = usage.iter_questions()
    assert failed["outcome"] == "failed" and "boom" in failed["error"]
    assert refused["outcome"] == "refused" and refused["rounds"] == 1


async def test_answers_are_cached(catalog: McpCatalog) -> None:
    llm = FakeLlm([answer("Nothing fits.")])
    usage = UsageStats()
    ask = service(catalog, llm, usage=usage)
    first = await collect(ask, "Kanji")
    second = await collect(ask, "kanji")
    assert [e.type for e in second] == ["answer", "addons", "done"]
    assert second == first[-3:]
    assert len(llm.requests) == 1
    assert [usage.today(n) for n in (u.AI_ASKED, u.AI_ANSWERED, u.AI_CACHED)] == [2, 1, 1]
    assert usage.today(u.AI_COST_USD) == PRICING.cost(Usage(input_tokens=1000, output_tokens=200))
    assert [(q["outcome"], q["answer"], q["cost_usd"]) for q in usage.iter_questions()][1] == ("cached", "Nothing fits.", 0)


async def test_budget_exhausted(catalog: McpCatalog) -> None:
    usage = UsageStats()
    ask = service(catalog, FakeLlm([answer("a")]), budget_usd=0, usage=usage)
    with pytest.raises(BudgetExhausted) as e:
        await collect(ask, "kanji")
    assert e.value.resumes_on == date(2026, 10, 2)
    assert usage.today(u.AI_BUDGET_EXHAUSTED) == 1
    assert [q["outcome"] for q in usage.iter_questions()] == ["budget"]


class QuotaLlm(FakeLlm):
    """Refuses every request until `until`, as the API does at the workspace spend limit."""

    def __init__(self, until: datetime) -> None:
        super().__init__([])
        self.until = until

    async def turn(self, *args: Any, **kwargs: Any) -> LlmTurn:
        self.requests.append([])
        raise LlmQuotaExhausted("You have reached your specified workspace API usage limits.", self.until)


async def test_workspace_limit_pauses_ai_search(catalog: McpCatalog) -> None:
    usage = UsageStats()
    resumes_on = datetime.now(UTC).date() + timedelta(days=30)
    llm = QuotaLlm(datetime.combine(resumes_on, time(), UTC))
    ask = service(catalog, llm, usage=usage)
    events = await collect(ask, "kanji")
    assert events[-1] == AnswerEvent("error", budget_message(resumes_on))
    assert f"paused until {resumes_on.day} {resumes_on:%b %Y}" in events[-1].data
    assert [q["outcome"] for q in usage.iter_questions()] == ["budget"]
    assert usage.today(u.AI_BUDGET_EXHAUSTED) == 1 and usage.today(u.AI_FAILED) == 0
    with pytest.raises(BudgetExhausted) as e:
        await collect(ask, "heatmap")
    assert e.value.resumes_on == resumes_on and len(llm.requests) == 1  # no second request


class StoppedLlm(FakeLlm):
    """Streams some text, then waits until the visitor leaves; reports the usage seen so far, as ClaudeLlm does."""

    async def turn(self, system: str, tools: list[Any], messages: list[dict[str, Any]], on_text: Any,
                   on_cancel: Any = None) -> LlmTurn:
        await on_text("Let me")
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            on_cancel(Usage(input_tokens=100, cache_creation_input_tokens=10_000))
            raise
        raise AssertionError("not cancelled")


async def test_counts_the_cost_of_a_call_stopped_by_the_visitor(catalog: McpCatalog) -> None:
    usage = UsageStats()
    ask = service(catalog, StoppedLlm([]), usage=usage)
    stream = ask.ask("kanji")
    async for event in stream:
        if event.type == "text":
            break
    await stream.aclose()  # the visitor left
    cost = PRICING.cost(Usage(input_tokens=100, cache_creation_input_tokens=10_000))
    [q] = list(usage.iter_questions())
    assert q["outcome"] == "cancelled" and q["cost_usd"] == pytest.approx(cost)
    assert q["input_tokens"] == 100 and q["cache_write_tokens"] == 10_000
    assert q["input_cost_usd"] == pytest.approx(100 * 2 / 1e6) and q["output_cost_usd"] == 0
    assert q["cache_write_cost_usd"] + q["input_cost_usd"] == pytest.approx(cost) and q["cache_read_cost_usd"] == 0
    assert [step["stop"] for step in q["trace"]] == ["cancelled"]
    assert usage.today(u.AI_COST_USD) == pytest.approx(cost)
    assert ask.budget.spent_usd == pytest.approx(cost) and ask.budget.spent_month_usd == pytest.approx(cost)


async def test_records_the_parts_of_the_cost(catalog: McpCatalog) -> None:
    call = ToolCall("t", "search_addons", {"query": "kanji"})
    cached = LlmTurn(assistant_content=[{"type": "text", "text": "Done."}], text="Done.", tool_calls=[],
                     stop_reason="end_turn", usage=Usage(input_tokens=10, output_tokens=100,
                                                         cache_read_input_tokens=5000, cache_creation_input_tokens=300))
    usage = UsageStats()
    await collect(service(catalog, FakeLlm([tools(call), cached]), usage=usage), "kanji")
    [q] = list(usage.iter_questions())
    assert q["outcome"] == "answered"
    parts = [q["input_cost_usd"], q["output_cost_usd"], q["cache_write_cost_usd"], q["cache_read_cost_usd"]]
    assert parts == pytest.approx([1010 * 2 / 1e6, 150 * 10 / 1e6, 300 * 2.5 / 1e6, 5000 * 0.2 / 1e6])
    assert sum(parts) == pytest.approx(q["cost_usd"])


async def test_refusal(catalog: McpCatalog) -> None:
    refusal = LlmTurn(assistant_content=[], text="", tool_calls=[], stop_reason="refusal")
    usage = UsageStats()
    events = await collect(service(catalog, FakeLlm([refusal]), usage=usage), "bad")
    assert [e.type for e in events] == ["status", "error"]
    assert usage.today(u.AI_REFUSED) == 1


async def test_last_round_asks_for_the_answer(catalog: McpCatalog) -> None:
    call = ToolCall("t", "search_addons", {"query": "x"})
    llm = FakeLlm([tools(call), tools(call), answer("Final.")])
    events = await collect(service(catalog, llm, max_rounds=2), "q")
    assert events[-3].data == "Final."
    assert llm.requests[2][-1]["content"][-1] == {"type": "text", "text": FINAL_ROUND_NOTE}


async def test_stops_after_max_rounds_even_if_model_keeps_calling(catalog: McpCatalog) -> None:
    call = ToolCall("t", "search_addons", {"query": "x"})
    first = tools(call)
    first.text = "Partial answer."
    llm = FakeLlm([first, tools(call)])
    events = await collect(service(catalog, llm, max_rounds=1), "q")
    assert [e.data for e in events if e.type == "answer"] == ["Partial answer."]
    assert len(llm.requests) == 2


async def test_unknown_tool_and_tool_errors_are_reported_to_the_model(catalog: McpCatalog) -> None:
    llm = FakeLlm([tools(ToolCall("t1", "query_sql", {"sql_query": "SELECT 1"}),
                         ToolCall("t2", "get_addon", {"addon_id": 42})), answer("Sorry.")])
    await collect(service(catalog, llm), "q")
    results = llm.requests[1][-1]["content"]
    assert [r["is_error"] for r in results] == [True, True]


async def test_empty_answer_is_an_error(catalog: McpCatalog) -> None:
    events = await collect(service(catalog, FakeLlm([answer("")])), "q")
    assert events[-1].type == "error"


def test_extract_cards_from_tool_results() -> None:
    cards: dict[int, AddonCard] = {}
    page = {"items": [{"id": 1, "title": "A", "url": "u", "rating": 1}], "total": 1}
    similar = [{"card": {"id": 2, "title": "B", "url": "u"}, "score": 0.5, "reasons": []}]
    details: dict[str, Any] = {"id": 3, "anki_web": {"title": "C", "addon_page_url": "u"}, "github": None}
    extract_cards(page, cards)
    extract_cards(similar, cards)
    extract_cards(details, cards)
    assert sorted(cards) == [1, 2, 3]
    assert cards[3].title == "C"


def test_extract_cards_keeps_ai_tags() -> None:
    cards: dict[int, AddonCard] = {}
    page = {"items": [{"id": 1, "title": "A", "url": "u", "ai_tags": ["statistics"]}], "total": 1}
    details = {"id": 2, "anki_web": {"title": "B", "addon_page_url": "u"}, "ai": {"tags": ["cloze", "beta"]}}
    extract_cards([page, details], cards)
    assert cards[1].ai_tags == ["statistics"]
    assert cards[2].ai_tags == ["cloze", "beta"]


def test_extract_cards_keeps_ai_development() -> None:
    cards: dict[int, AddonCard] = {}
    page = {"items": [{"id": 1, "title": "A", "url": "u", "ai_development": {"tooling": ["cursor"]}},
                      {"id": 2, "title": "B", "url": "u"}], "total": 2}
    details = {"id": 3, "anki_web": {"title": "C", "addon_page_url": "u", "ai_declaration_markers": ["vibe-coded"]},
               "github": {"ai_tooling_markers": ["claude-code"]}}
    plain = {"id": 4, "anki_web": {"title": "D", "addon_page_url": "u", "ai_declaration_markers": []},
             "github": {"ai_tooling_markers": []}}
    extract_cards([page, details, plain], cards)
    assert cards[1].ai_development == {"tooling": ["cursor"]}
    assert cards[2].ai_development is None
    assert cards[3].ai_development == {"tooling": ["claude-code"], "declaration": ["vibe-coded"]}
    assert cards[4].ai_development is None


def test_extract_cards_takes_the_addon_license_not_github_license() -> None:
    cards: dict[int, AddonCard] = {}
    details = {"id": 1, "anki_web": {"title": "A", "addon_page_url": "u"}, "github": {"license": "NOASSERTION"},
               "license": {"spdx_id": "MIT", "source": "package_file"}}
    extract_cards(details, cards)
    assert cards[1].license == "MIT"


def test_extract_cards_keeps_fork_relations() -> None:
    cards: dict[int, AddonCard] = {}
    page = {"items": [{"id": 1, "title": "A", "url": "u", "forks": [2]}], "total": 1}
    details = {"id": 2, "anki_web": {"title": "B", "addon_page_url": "u"},
               "forked_from": {"id": 1, "evidence": "ai"}, "forks": []}
    extract_cards([page, details], cards)
    assert cards[1].forks == [2] and cards[1].forked_from is None
    assert cards[2].forked_from == 1 and cards[2].forks == []


def test_extract_cards_keeps_copy_relations() -> None:
    cards: dict[int, AddonCard] = {}
    page = {"items": [{"id": 1, "title": "A", "url": "u", "duplicates": [2]}], "total": 1}
    details = {"id": 2, "anki_web": {"title": "B", "addon_page_url": "u"},
               "duplicate_of": {"id": 1, "evidence": "same_package"}, "duplicates": []}
    extract_cards([page, details], cards)
    assert cards[1].duplicates == [2] and cards[1].duplicate_of is None
    assert cards[2].duplicate_of == 1 and cards[2].duplicates == []


def test_referenced_ids_in_order_without_duplicates() -> None:
    text = f"[B](/addon/{OCCLUSION}) and [A](https://ankiweb.net/shared/info/{KANJI}) and [B](/addon/{OCCLUSION})"
    assert referenced_ids(text) == [OCCLUSION, KANJI]


def test_referenced_ids_skip_author_pages() -> None:
    text = (f"[alice](/addon/{KANJI}/author) wrote [B](/addon/{OCCLUSION}), [C](/addon/{HEATMAP}#versions) "
            f"and [D](/addon/{FORK}?anki=25.02)")
    assert referenced_ids(text) == [OCCLUSION, HEATMAP, FORK]


async def test_author_links_add_no_cards(catalog: McpCatalog) -> None:
    llm = FakeLlm([answer(f"[alice](/addon/{KANJI}/author) has the most addons.")])
    events = await collect(service(catalog, llm), "most addons")
    assert next(e.data for e in events if e.type == "addons") == []


def test_prompt_asks_to_link_authors() -> None:
    assert "exactly like [shigeyukey](/addon/8280891/author), with the id of any addon of that author" in SYSTEM_PROMPT


def test_prompt_finds_authors_by_name() -> None:
    assert "call list_addons_by_author(author_name=...)" in SYSTEM_PROMPT


def test_normalize_query() -> None:
    assert normalize_query("  a \n b  ") == "a b"


async def test_visitor_filters_narrow_the_model_searches(catalog: McpCatalog) -> None:
    llm = FakeLlm([tools(ToolCall("t1", "search_addons", {"query": "a", "exclude_tags": ["paid"]}),
                         ToolCall("t2", "get_addon", {"addon_id": KANJI})),
                   answer("Done.")])
    usage = UsageStats()
    filters = SearchFilters(anki="25.02", min_rating=200)
    await collect(service(catalog, llm, usage=usage), "image", filters)
    assert llm.requests[0][0]["content"] == (
        "(Dataset snapshot: 2026-09-01.)\n\n(Visitor filters, applied to every search_addons, filter_addons and "
        "group_addons call: obsolete hidden, Anki 25.02, ≥ 200 votes.)\n\nSearch query: image")
    search, details = llm.requests[1][-1]["content"]
    assert '"total":0' in search["content"].replace(" ", "")  # Kanji Helper is rated 120
    assert not details["is_error"]
    (q,) = usage.iter_questions()
    assert q["filters"] == "anki=25.02&rating=200"


async def test_visitor_filters_narrow_group_addons(catalog: McpCatalog) -> None:
    llm = FakeLlm([tools(ToolCall("t1", "group_addons", {"by": "author"})), answer("Done.")])
    filters = SearchFilters(hide_forks=True)
    await collect(service(catalog, llm, allowed_tools=["group_addons"]), "most addons", filters)
    (result,) = llm.requests[1][-1]["content"]
    assert not result["is_error"]
    # forks (FORK, FORK_OF_FORK) and obsolete addons (HEATMAP) are hidden: KANJI, OCCLUSION and KANJI_COPY remain
    assert '"matching_addons":3' in result["content"].replace(" ", "")


def test_prompt_explains_catalog_questions_and_assumed_license() -> None:
    assert "call group_addons (by=author, license, ai_tag" in SYSTEM_PROMPT
    assert "top_authors ranks authors" in SYSTEM_PROMPT
    assert "metric=anki_contributions ranks by it" in SYSTEM_PROMPT
    assert "github.owner_anki_contributions is the number of commits" in SYSTEM_PROMPT
    assert "forum.shared_with lists other addons with the same Anki Forum topic" in SYSTEM_PROMPT
    assert "author_name is the author's own GitHub account (github_account" in SYSTEM_PROMPT
    assert "AnkiWeb accounts whose Contact Author links name the same GitHub account count as one author" in SYSTEM_PROMPT
    assert "license_source 'ankiweb_terms' means that no license was found" in SYSTEM_PROMPT


async def test_cached_returns_only_cached_answers(catalog: McpCatalog) -> None:
    llm = FakeLlm([answer("Nothing fits.")])
    usage = UsageStats()
    ask = service(catalog, llm, usage=usage)
    assert await ask.cached("kanji") is None
    assert usage.today(u.AI_ASKED) == 0 and list(usage.iter_questions()) == []  # a miss is not a question
    first = await collect(ask, "Kanji")
    cached = await ask.cached(" kanji ")
    assert cached == first[-3:] and len(llm.requests) == 1
    assert [usage.today(n) for n in (u.AI_ASKED, u.AI_CACHED)] == [2, 1]
    assert [q["outcome"] for q in usage.iter_questions()] == ["answered", "cached"]


@pytest.mark.parametrize(("recent", "requests_next_day"), [(False, 1), (True, 2)])
async def test_recently_updated_answers_last_a_day(catalog: McpCatalog, monkeypatch: pytest.MonkeyPatch,
                                                   recent: bool, requests_next_day: int) -> None:
    from anki_addons_catalog.application import ask as ask_module

    day = [date(2026, 11, 10)]
    monkeypatch.setattr(ask_module, "utc_today", lambda: day[0])
    llm = FakeLlm([answer("One."), answer("Two.")])
    ask = service(catalog, llm)
    filters = SearchFilters(recent=recent)
    await collect(ask, "kanji", filters)
    await collect(ask, "kanji", filters)
    assert len(llm.requests) == 1  # the same day: cached
    day[0] = date(2026, 11, 11)
    await collect(ask, "kanji", filters)
    assert len(llm.requests) == requests_next_day


async def test_answers_are_cached_per_filters(catalog: McpCatalog) -> None:
    llm = FakeLlm([answer("One."), answer("Two.")])
    ask = service(catalog, llm)
    await collect(ask, "kanji")
    await collect(ask, "kanji", SearchFilters(hide_paid=True))
    await collect(ask, "kanji", SearchFilters(hide_paid=True))
    assert len(llm.requests) == 2


def test_with_filters_joins_tags_and_overrides_the_rest() -> None:
    model = {"query": "x", "tags": ["cloze"], "exclude_tags": ["obsolete"], "min_rating": 5}
    visitor = {"tags": ["statistics"], "exclude_tags": ["obsolete", "paid"], "min_rating": 50}
    assert with_filters(model, visitor) == {"query": "x", "tags": ["cloze", "statistics"],
                                            "exclude_tags": ["obsolete", "paid"], "min_rating": 50}


def test_with_filters_joins_languages() -> None:
    visitor = {"language": ["Python"]}
    assert with_filters({"language": "JavaScript"}, visitor) == {"language": ["JavaScript", "Python"]}
    assert with_filters({"language": ["Python", "CSS"]}, visitor) == {"language": ["Python", "CSS"]}
    assert with_filters({"query": "x"}, visitor) == {"query": "x", "language": ["Python"]}


def test_with_filters_keeps_forks_the_model_asks_for() -> None:
    assert with_filters({"fork_of": 7}, {"is_fork": False, "min_rating": 50}) == {"fork_of": 7, "min_rating": 50}
    assert with_filters({"query": "x"}, {"is_fork": False}) == {"query": "x", "is_fork": False}


def test_tool_status_for_forks() -> None:
    assert _tool_status(ToolCall("t", "filter_addons", {"fork_of": 7})) == "Looking for forks of addon 7"
    assert _tool_status(ToolCall("t", "filter_addons", {"duplicate_of": 7})) == "Looking for copies of addon 7"
    assert _tool_status(ToolCall("t", "filter_addons", {"tags": ["cloze"]})) == "Filtering the catalog"
    assert _tool_status(ToolCall("t", "compare_forks", {"addon_id": 7})) == "Comparing versions of addon 7"


def test_tool_status_for_groups_and_authors() -> None:
    assert _tool_status(ToolCall("t", "group_addons", {"by": "ai_tag"})) == "Grouping addons by ai tag"
    assert _tool_status(ToolCall("t", "top_authors", {"metric": "likes"})) == "Ranking authors"

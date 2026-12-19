from typing import Any

import pytest

from anki_addons_catalog.adapters.mcp.catalog import McpCatalog
from anki_addons_catalog.application.catalog import CatalogService
from anki_addons_catalog.domain.errors import ToolFailed
from anki_addons_catalog.domain.models import SearchFilters, ToolResult
from tests.fixtures import FORK, FORK_OF_FORK, HEATMAP, KANJI, KANJI_COPY, OCCLUSION

pytestmark = pytest.mark.anyio


class CountingCatalog:
    def __init__(self, inner: McpCatalog) -> None:
        self.inner = inner
        self.calls: list[str] = []

    async def list_tools(self) -> Any:
        return await self.inner.list_tools()

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        self.calls.append(name)
        return await self.inner.call_tool(name, arguments)

    async def ping(self) -> bool:
        return True

    async def server_version(self) -> str | None:
        return await self.inner.server_version()


@pytest.fixture
def counting(catalog: McpCatalog) -> CountingCatalog:
    return CountingCatalog(catalog)


async def test_search_and_top(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    assert [c["id"] for c in (await service.search("kanji"))["items"]] == [KANJI]
    assert [c["id"] for c in (await service.top("rating", 2))["items"]] == [OCCLUSION, KANJI]


async def test_results_are_cached(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    await service.addon(KANJI)
    await service.addon(KANJI)
    assert counting.calls == ["get_addon"]


async def test_addon_page_data(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    assert (await service.addon(KANJI))["anki_web"]["title"] == "Kanji Helper"
    assert (await service.readme(KANJI) or "").startswith("# Kanji Helper")
    assert (await service.maintenance(KANJI))["label"]
    assert isinstance(await service.similar(KANJI), list)
    assert (await service.compatibility(KANJI, "25.02"))["verdict"] == "supported"
    assert len((await service.history(OCCLUSION))["points"]) == 2
    assert [p["min_point_version"] for p in await service.packages(KANJI)] == [66, 250200]


async def test_unknown_addon_raises(counting: CountingCatalog) -> None:
    with pytest.raises(ToolFailed, match="get_addon"):
        await CatalogService(counting).addon(42)


async def test_snapshots_stats_changes(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    assert await service.latest_snapshot() == "2026-09-01"
    assert (await service.statistics())["aggregation"]["addon_number"] == 6
    assert await service.addon_count() == 6
    assert [c["id"] for c in (await service.changes())["added"]] == [KANJI]
    assert sorted(await service.all_addon_ids()) == [KANJI, OCCLUSION, HEATMAP, FORK, FORK_OF_FORK, KANJI_COPY]
    assert [c["id"] for c in (await service.by_author("bob"))["items"]] == [OCCLUSION]


async def test_author_addons(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    assert [c["id"] for c in await service.author_addons(KANJI_COPY)] == [KANJI, HEATMAP, KANJI_COPY]
    await service.author_addons(KANJI_COPY)
    assert counting.calls == ["list_addons_by_author"]
    with pytest.raises(ToolFailed):
        await service.author_addons(FORK)  # no author data


async def test_search_and_browse_with_filters(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    assert [c["id"] for c in (await service.search("heatmap"))["items"]] == [FORK, FORK_OF_FORK]  # obsolete hidden by default
    assert {c["id"] for c in (await service.search("heatmap", SearchFilters(show_obsolete=True)))["items"]} == {
        HEATMAP, FORK, FORK_OF_FORK}
    assert (await service.search("heatmap", SearchFilters(hide_forks=True)))["total"] == 0
    browse = await service.browse(SearchFilters(show_obsolete=True, sort="update_date"))
    assert [c["id"] for c in browse["items"]] == [KANJI_COPY, KANJI, OCCLUSION, FORK, FORK_OF_FORK, HEATMAP]
    assert [c["id"] for c in (await service.browse(SearchFilters(min_rating=200)))["items"]] == [OCCLUSION]
    old_anki = await service.browse(SearchFilters(anki="2.1.50", show_obsolete=True))
    assert [c["id"] for c in old_anki["items"]] == [HEATMAP, FORK_OF_FORK]


async def test_browse_with_keywords_keeps_the_sort_order(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    by_date = await service.browse(SearchFilters(keywords="heatmap", show_obsolete=True, sort="update_date"))
    assert [c["id"] for c in by_date["items"]] == [FORK, FORK_OF_FORK, HEATMAP]
    assert counting.calls == ["search_addons"]
    by_rating = await service.browse(SearchFilters(keywords="heatmap", show_obsolete=True))
    assert [c["id"] for c in by_rating["items"]] == [HEATMAP, FORK, FORK_OF_FORK]  # by relevance: FORK first


async def test_compare_forks(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    family = await service.compare_forks(FORK_OF_FORK)
    assert [m["id"] for m in family["members"]] == [HEATMAP, FORK, FORK_OF_FORK]
    assert family["anki_version"] == "25.09.2"
    assert (await service.compare_forks(FORK_OF_FORK, "2.1.66"))["anki_version"] == "2.1.66"
    await service.compare_forks(FORK_OF_FORK)
    assert counting.calls == ["compare_forks", "compare_forks"]
    assert [m["id"] for m in (await service.compare_forks(KANJI))["members"]] == [KANJI]


async def test_anki_versions_newest_first(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    assert await service.anki_versions() == ["25.09.2", "25.09", "2.1.66"]
    await service.anki_versions()
    assert counting.calls == ["list_anki_versions"]


async def test_languages_most_used_first_without_none(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    assert await service.languages() == [{"name": "Python", "addon_count": 5}, {"name": "CSS", "addon_count": 4},
                                         {"name": "JavaScript", "addon_count": 1}]


async def test_addon_index_and_suggestions(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    index = await service.addon_index()
    assert sorted(a["id"] for a in index) == sorted(await service.all_addon_ids())
    assert next(a for a in index if a["id"] == KANJI)["title"] == "Kanji Helper"
    ids = [a["id"] for a in await service.suggest_addons(str(KANJI))]
    assert ids == [KANJI]
    assert len(await service.suggest_addons(str(KANJI)[:2], limit=3)) == 3
    assert await service.suggest_addons("999999") == []
    assert [a["id"] for a in await service.suggest_addons("06")] == [KANJI_COPY]  # digits from the end of the id
    assert [a["id"] for a in await service.suggest_addons(" HEATmap ")] == [HEATMAP, FORK, FORK_OF_FORK]
    assert [a["id"] for a in await service.suggest_addons("plus heatmap")] == [FORK_OF_FORK]
    assert [a["id"] for a in await service.suggest_addons("heatmap revived")] == [FORK]
    assert await service.suggest_addons("h") == []
    assert await service.suggest_addons("") == []
    assert await service.suggest_addons("no such addon") == []


async def test_suggestions_put_the_best_match_first(counting: CountingCatalog,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    service = CatalogService(counting)
    index = [{"id": 1, "title": "Heatmap Plus"}, {"id": 2, "title": "Heatmap"}, {"id": 3, "title": "Big Heatmap"}]

    async def stub() -> list[dict[str, Any]]:
        return index
    monkeypatch.setattr(service, "addon_index", stub)
    assert [a["id"] for a in await service.suggest_addons("heatmap")] == [2, 1, 3]
    index = [{"id": 1255, "title": "Better Rated"}, {"id": 5512, "title": "Worse Rated"}]
    assert [a["id"] for a in await service.suggest_addons("55")] == [5512, 1255]  # the id that starts with them first


async def test_addon_by_title(counting: CountingCatalog) -> None:
    service = CatalogService(counting)
    assert await service.addon_by_title(" review HEATMAP ") == HEATMAP
    assert await service.addon_by_title("heatmap") is None
    assert await service.addon_by_title("") is None

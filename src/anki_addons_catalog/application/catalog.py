import json
from typing import Any

from anki_addons_catalog.application.limits import TtlCache, utc_today
from anki_addons_catalog.domain.errors import ToolFailed
from anki_addons_catalog.domain.models import OBSOLETE_TAG, SearchFilters
from anki_addons_catalog.domain.ports import CatalogPort

TOP_METRICS = {
    "rating": "Highest rated", "likes": "Most liked", "stars": "Most GitHub stars",
    "forum_posts": "Most discussed on the Anki Forum", "recently_updated": "Recently updated",
}
AUTHOR_METRICS = {
    "addons": "Most addons", "likes": "Most liked", "rating": "Best approval", "shared_items": "Most shared items",
    "recently_updated": "Recently updated", "anki_contributions": "Most commits to Anki",
}
MIN_TITLE_CHARS = 2  # shorter text matches too many titles to help
NONE_GROUP = "(none)"  # get_statistics' group of addons without a value
STAT_GROUPS = ["license", "license_source", "primary_language", "package_language", "description_language", "anki_version", "update_year", "ai_tag"]
__all__ = ["AUTHOR_METRICS", "OBSOLETE_TAG", "TOP_METRICS", "CatalogService"]


class CatalogService:
    """Plain (non-AI) catalog queries over the MCP tools, with a TTL cache in front."""

    def __init__(self, catalog: CatalogPort, cache_ttl_seconds: float = 3600) -> None:
        self._catalog = catalog
        self._cache: TtlCache[str, Any] = TtlCache(cache_ttl_seconds, max_entries=2000)

    async def call(self, tool: str, **arguments: Any) -> Any:
        key = tool + json.dumps(arguments, sort_keys=True, default=str)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        result = await self._catalog.call_tool(tool, arguments)
        if result.is_error:
            raise ToolFailed(tool, result.text)
        self._cache.put(key, result.structured)
        return result.structured

    async def search(self, query: str, filters: SearchFilters | None = None, limit: int = 30,
                     offset: int = 0) -> dict[str, Any]:
        """Keyword search ranked by relevance; `filters.sort` does not apply."""
        args = (filters or SearchFilters()).tool_args(utc_today())
        page: dict[str, Any] = await self.call("search_addons", query=query, limit=limit, offset=offset, **args)
        return page

    async def browse(self, filters: SearchFilters, limit: int = 30, offset: int = 0) -> dict[str, Any]:
        """Every addon matching the filters, in the filters' sort order; keywords narrow it with a full-text search."""
        args = filters.tool_args(utc_today())
        if filters.keywords:
            args["query"] = filters.keywords
        page: dict[str, Any] = await self.call("search_addons" if filters.keywords else "filter_addons",
                                               sort_by=filters.sort, limit=limit, offset=offset, **args)
        return page

    async def top(self, metric: str = "rating", limit: int = 10) -> dict[str, Any]:
        page: dict[str, Any] = await self.call("top_addons", metric=metric, limit=limit)
        return page

    async def top_authors(self, metric: str = "addons", limit: int = 50) -> list[dict[str, Any]]:
        """AnkiWeb authors ranked by a metric of AUTHOR_METRICS; empty for a snapshot without author data."""
        authors: list[dict[str, Any]] = await self.call("top_authors", metric=metric, limit=limit)
        return authors

    async def addon(self, addon_id: int) -> dict[str, Any]:
        details: dict[str, Any] = await self.call("get_addon", addon_id=addon_id, include=["links"])
        return details

    async def packages(self, addon_id: int) -> list[dict[str, Any]]:
        """The .ankiaddon packages of an addon, one per branch, lowest minimum Anki version first."""
        packages: list[dict[str, Any]] = await self.call("get_addon_packages", addon_id=addon_id)
        return packages

    async def readme(self, addon_id: int) -> str | None:
        text: dict[str, Any] = await self.call("get_addon_readme", addon_id=addon_id, max_chars=60000)
        readme: str | None = text.get("text")
        return readme

    async def description(self, addon_id: int) -> str | None:
        text: dict[str, Any] = await self.call("get_addon_description", addon_id=addon_id, max_chars=20000)
        description: str | None = text.get("text")
        return description

    async def description_html(self, addon_id: int) -> str | None:
        """The author's HTML, not sanitized."""
        text: dict[str, Any] = await self.call("get_addon_description", addon_id=addon_id, max_chars=60000,
                                               format="html")
        html: str | None = text.get("text")
        return html

    async def maintenance(self, addon_id: int) -> dict[str, Any]:
        report: dict[str, Any] = await self.call("assess_maintenance", addon_id=addon_id)
        return report

    async def similar(self, addon_id: int, limit: int = 6) -> list[dict[str, Any]]:
        similar: list[dict[str, Any]] = await self.call("find_similar_addons", addon_id=addon_id, limit=limit)
        return similar

    async def history(self, addon_id: int) -> dict[str, Any]:
        history: dict[str, Any] = await self.call("get_addon_history", addon_id=addon_id)
        return history

    async def compatibility(self, addon_id: int, anki_version: str) -> dict[str, Any]:
        verdicts: list[dict[str, Any]] = await self.call("check_compatibility", addon_ids=[addon_id],
                                                         anki_version=anki_version)
        return verdicts[0]

    async def by_author(self, github_user: str) -> dict[str, Any]:
        page: dict[str, Any] = await self.call("list_addons_by_author", github_user=github_user)
        return page

    async def author_addons(self, addon_id: int) -> list[dict[str, Any]]:
        """All addons of the AnkiWeb author of an addon, best rated first; fails for an addon without author data."""
        page: dict[str, Any] = await self.call("list_addons_by_author", addon_id=addon_id)
        items: list[dict[str, Any]] = page["items"]
        return items

    async def statistics(self) -> dict[str, Any]:
        stats: dict[str, Any] = await self.call("get_statistics", group_by=STAT_GROUPS, top_values=15)
        return stats

    async def languages(self) -> list[dict[str, Any]]:
        """Every language found in addons, most used first; an addon counts once for each language it contains."""
        stats = await self.call("get_statistics", group_by=["language"], top_values=200)
        counts: dict[str, int] = stats["groups"][0]["counts"]
        return [{"name": name, "addon_count": count} for name, count in counts.items() if name != NONE_GROUP]

    async def addon_count(self) -> int:
        stats = await self.call("get_statistics")  # no group_by: only the cheap aggregation
        return int(stats["aggregation"]["addon_number"])

    async def tags(self) -> list[dict[str, Any]]:
        tags: list[dict[str, Any]] = await self.call("list_tags")
        return tags

    async def anki_versions(self) -> list[str]:
        """The stable Anki releases, newest first; empty for a snapshot without the list."""
        releases: list[dict[str, Any]] = await self.call("list_anki_versions")
        return [r["version"] for r in releases]

    async def tag(self, name: str) -> dict[str, Any] | None:
        return next((t for t in await self.tags() if t["name"] == name), None)

    async def by_tag(self, name: str, limit: int = 30, offset: int = 0) -> dict[str, Any]:
        """Addons with an AI tag, best rated first; obsolete addons are hidden unless the tag itself is obsolete."""
        args: dict[str, Any] = {"tags": [name], "sort_by": "rating", "limit": limit, "offset": offset}
        if name != OBSOLETE_TAG:
            args["exclude_tags"] = [OBSOLETE_TAG]
        page: dict[str, Any] = await self.call("filter_addons", **args)
        return page

    async def compare_forks(self, addon_id: int, anki_version: str | None = None) -> dict[str, Any]:
        """The whole fork family of an addon (the original, its forks and their forks), from any member."""
        args = {"anki_version": anki_version} if anki_version else {}
        family: dict[str, Any] = await self.call("compare_forks", addon_id=addon_id, **args)
        return family

    async def changes(self, limit: int = 30) -> dict[str, Any]:
        diff: dict[str, Any] = await self.call("diff_snapshots", limit=limit)
        return diff

    async def snapshots(self) -> list[dict[str, Any]]:
        snapshots: list[dict[str, Any]] = await self.call("list_snapshots")
        return snapshots

    async def latest_snapshot_info(self) -> dict[str, Any] | None:
        return next((s for s in await self.snapshots() if s.get("latest")), None)

    async def latest_snapshot(self) -> str | None:
        info = await self.latest_snapshot_info()
        return info["date"] if info else None

    async def dataset_date(self) -> str | None:
        """The day the latest dataset's data was collected (YYYY-MM-DD)."""
        return await self.latest_snapshot()

    async def addon_index(self) -> list[dict[str, Any]]:
        """Id and title of every addon of the latest snapshot, best rated first (each page is cached)."""
        index: list[dict[str, Any]] = []
        offset = 0
        while True:
            page = await self.call("filter_addons", sort_by="rating", limit=100, offset=offset)
            index.extend({"id": item["id"], "title": item["title"]} for item in page["items"])
            offset += len(page["items"])
            if not page["items"] or offset >= page["total"]:
                return index

    async def all_addon_ids(self) -> list[int]:
        """Every addon id of the latest snapshot, for the sitemap."""
        return [a["id"] for a in await self.addon_index()]

    async def suggest_addons(self, text: str, limit: int = 10) -> list[dict[str, Any]]:
        """Suggestions for what a visitor typed: digits match anywhere in an addon id, the ids that start with them
        first; words match titles that contain all of them, ignoring case, the exact title first. Otherwise best
        rated first; none for words shorter than MIN_TITLE_CHARS."""
        text = text.strip()
        if text.isdecimal():
            found = [a for a in await self.addon_index() if text in str(a["id"])]
            found.sort(key=lambda a: not str(a["id"]).startswith(text))  # stable: keeps the rating order otherwise
            return found[:limit]
        if len(text) < MIN_TITLE_CHARS:
            return []
        wanted = text.casefold()
        words = wanted.split()
        found = [a for a in await self.addon_index() if all(w in a["title"].casefold() for w in words)]
        found.sort(key=lambda a: a["title"].casefold() != wanted)  # stable: keeps the rating order otherwise
        return found[:limit]

    async def has_addon(self, addon_id: int) -> bool:
        """Whether the latest snapshot has an addon with this id."""
        return any(a["id"] == addon_id for a in await self.addon_index())

    async def addon_by_title(self, title: str) -> int | None:
        """The id of the only addon with this title, ignoring case; None for no addon or several (copies)."""
        wanted = title.strip().casefold()
        ids = [a["id"] for a in await self.addon_index() if a["title"].casefold() == wanted]
        return ids[0] if len(ids) == 1 else None

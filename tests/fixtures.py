from datetime import date
from typing import Any

from anki_addons_mcp.adapters.memory.repository import InMemoryAddonRepository
from anki_addons_mcp.application.services import build_services
from anki_addons_mcp.domain.compatibility import to_point
from anki_addons_mcp.domain.models import AddonDetails, AddonPackage, AnkiRelease, AuthorSummary, SnapshotInfo, Tag
from anki_addons_mcp.interface.mcp.server import build_server
from mcp.server.mcpserver import MCPServer

KANJI = 1001
OCCLUSION = 1002
HEATMAP = 1003
FORK = 1004
FORK_OF_FORK = 1005
KANJI_COPY = 1006
KANJI_AUTHOR = (KANJI, 3)  # KANJI, HEATMAP and KANJI_COPY: one AnkiWeb author
OLD = date(2026, 8, 1)
LATEST = date(2026, 9, 1)
LATEST_CREATED = "2026-09-03T04:05:00"
TAGS = [
    Tag(name="dictionary", group="function", description="Lookup, definitions, translation"),
    Tag(name="image-occlusion", group="function", description="Image occlusion"),
    Tag(name="statistics", group="function", description="Graphs, heatmaps, retention"),
    Tag(name="ai", group="function", description="LLM-powered features"),
    Tag(name="obsolete", group="status", description="Built into Anki now, or no longer working"),
    Tag(name="paid", group="status", description="Patreon-only, Pro tiers, subscriptions"),
]
# The dataset version each snapshot was built with: OLD before the assumed license, the authors table,
# forum.created_by, forum.shared_with, the Anki contributions and the GitHub accounts.
DATASET_VERSIONS = {OLD: "2.0", LATEST: "2.7"}
# The authors with a certain GitHub account, from the Contact Author links of their addons.
GITHUB_ACCOUNTS = {KANJI: "alice"}
ANKI_VERSIONS = [AnkiRelease(version="25.09.2", point_version=250902), AnkiRelease(version="25.09", point_version=250900),
                 AnkiRelease(version="2.1.66", point_version=66)]


def _addon(addon_id: int, title: str, *, likes: int, dislikes: int, update_date: str, anki_version: str,
           summary: str, description: str, tags: list[str], user: str | None = None, stars: int = 0,
           readme: str | None = None, description_html: str | None = None, pre_wrap: bool = False,
           forked_from: dict[str, Any] | None = None, forks: list[int] | None = None,
           fork_source: str | None = None, languages: list[str] | None = None, repo: str | None = None,
           duplicate_of: dict[str, Any] | None = None, duplicates: list[int] | None = None,
           shared_with: list[int] | None = None, github_license: str = "MIT",
           license: tuple[str, str] | None = None, clamav: list[str] | None = None,
           ai_tooling: list[str] | None = None, ai_declaration: list[str] | None = None,
           repo_created: str | None = "2019-05-01T08:00:00", author: tuple[int, int] | None = None,
           contact: str | None = None, assumed_license: bool = True, repo_sharing: str | None = None,
           forum: tuple[str, str] | None = None, topic_id: int | None = None,
           anki_contributions: int | None = 0) -> AddonDetails:
    """`author` is (author id, the author's addon count); `forum` is (topic_source, created_by) of the topic
    `topic_id` (the addon's id by default); `anki_contributions` are the repo owner's commits to Anki. Without a
    license, dataset 2.2+ assumes the AnkiWeb terms' AGPL-3.0 (`assumed_license`); older snapshots have none."""
    topic_id = topic_id or addon_id
    if license is None and assumed_license:
        license = ("AGPL-3.0", "ankiweb_terms")
    record: dict[str, Any] = {
        "id": addon_id,
        "anki_web": {
            "title": title, "addon_page_url": f"https://ankiweb.net/shared/info/{addon_id}",
            "rating": likes + dislikes,  # AnkiWeb's rating is the vote count, not a score
            "likes": likes, "dislikes": dislikes, "update_date": update_date, "anki_version": anki_version,
            "anki_point_version": to_point(anki_version), "anki_version_kind": "tested",
            "branches": [{"min_version": anki_version.rstrip("~"), "max_version": "+", "updated": update_date,
                          "min_point_version": to_point(anki_version), "max_version_kind": "open"}],
            "links": [{"url": f"https://example.com/{addon_id}", "section": "description", "count": 1,
                       "texts": ["site"]}], "description_language": "en", "description_pre_wrap": pre_wrap,
            "ai_declaration_markers": ai_declaration or [], "contact_author_url": contact,
        },
        "author": {"id": author[0], "addon_count": author[1]} if author else None,
        "github": {
            "user": user, "repo": repo or title.lower().replace(" ", "-"), "stars": stars, "license": github_license,
            "last_commit": update_date + "T10:00:00", "created_at": repo_created, "language_bytes": [{"name": "Python", "bytes": 1000}, {"name": "CSS", "bytes": 200}],
            "tests_count": 3, "fork_count": 1,
            "open_issues": 0, "topics": [title.split()[0].lower()], "fork_source": fork_source,
            "shared_with": shared_with or [], "repo_sharing": repo_sharing or ("same_author" if shared_with else None),
            "ai_tooling_markers": ai_tooling or [], "owner_anki_contributions": anki_contributions,
        } if user else None,
        "forum": {"anki_forum_url": f"https://forums.ankiweb.net/t/topic/{topic_id}", "topic_slug": "topic",
                  "topic_id": topic_id, "last_posted_at": "2026-08-15 10:00:00+00:00", "posts_count": 5,
                  "topic_source": forum[0], "created_by": forum[1]} if forum else None,
        "forked_from": forked_from,
        "forks": forks or [],
        "duplicate_of": duplicate_of,
        "duplicates": duplicates or [],
        "package": {"file_name": f"{addon_id}.ankiaddon", "primary_language": languages[0],
                    "language_bytes": [{"name": n, "bytes": 1000 // (i + 1)} for i, n in enumerate(languages)],
                    "clamav_signatures": clamav}
        if languages else None,
        "license": {"spdx_id": license[0], "source": license[1]} if license else None,
        "ai": {"summary": summary, "tags": tags},
        "description": description,
        "description_html": description_html,
        "readme": readme,
    }
    return AddonDetails.model_validate(record)


def _link_topics(addons: list[AddonDetails]) -> list[AddonDetails]:
    """Fills forum.shared_with with the other addons of the same topic, as the dataset does."""
    by_topic: dict[int, list[int]] = {}
    for a in addons:
        if a.forum:
            by_topic.setdefault(a.forum.topic_id, []).append(a.id)
    return [a.model_copy(update={"forum": a.forum.model_copy(update={
        "shared_with": sorted(i for i in by_topic[a.forum.topic_id] if i != a.id)})}) if a.forum else a
            for a in addons]


def latest_addons() -> list[AddonDetails]:
    # KANJI and KANJI_COPY share alice's support topic.
    return _link_topics([
        _addon(KANJI, "Kanji Helper", likes=118, dislikes=2, update_date="2026-08-20", anki_version="25.02~",
               summary="Shows kanji stroke order.", description="Kanji stroke order and readings.", tags=["dictionary"],
               user="alice", stars=50, languages=["Python", "JavaScript"], duplicates=[KANJI_COPY],
               license=("MIT", "package_file"), clamav=[], ai_tooling=["claude-code", "cursor"], author=KANJI_AUTHOR,
               forum=("contact_author", "alice"), anki_contributions=3,
               shared_with=[KANJI_COPY], readme="# Kanji Helper\n\n<script>alert(1)</script>\n\nSee [docs](https://x.org), [manual](docs/manual.md), [top](#usage).\n\n![shot](img/a.png)\n\n"
                      '<p align="center"><a href="https://y.org" target="_blank"><img src="img/b.png"></a></p>\n\n'
                      '<img src="x.png" onerror="alert(2)"><a href="javascript:alert(3)">js</a>\n\n'
                      '<iframe src="https://evil.org"></iframe><style>body{display:none}</style>'),
        _addon(OCCLUSION, "Image Occlusion Plus", likes=298, dislikes=2, update_date="2026-08-01",
               anki_version="2.1.66~", summary="Creates image occlusion cards.", description="Hide parts of an image.",
               tags=["image-occlusion"], user="bob", stars=500, github_license="NOASSERTION", ai_declaration=["vibe-coded"],
               license=("GPL-3.0", "readme"), author=(OCCLUSION, 1), contact="https://www.example.org/contact",
               anki_contributions=0,
               # The repo is shared with another author's addon: bob is not a name for this author, who is named
               # by the forum user of the topic set by hand.
               repo_sharing="cross_author", forum=("override", "BobDev"),
               description_html='<h2>Occlusion</h2><p><img src="https://example.com/o.png" width="900"></p>'
                                '<p><a href="https://example.com/docs">docs</a><script>alert(4)</script>'
                                '<a href="javascript:alert(5)" onclick="alert(6)">js</a></p>'),
        _addon(HEATMAP, "Review Heatmap", likes=78, dislikes=2, update_date="2024-01-10", anki_version="2.1.20~",
               summary="Heatmap of reviews.", description="Heatmap of review history.",
               tags=["statistics", "obsolete"], description_html="Line one\nLine two", pre_wrap=True, forks=[FORK],
               author=KANJI_AUTHOR),
        _addon(FORK, "Heatmap Revived", likes=8, dislikes=2, update_date="2026-07-15", anki_version="25.02~",
               summary="Maintained fork of the review heatmap.", description="Review heatmap for new Anki.",
               tags=["statistics"], user="carol", stars=5, fork_source="glutanimate/review-heatmap",
               anki_contributions=None,
               forked_from={"id": HEATMAP, "evidence": "github_fork"}, forks=[FORK_OF_FORK]),
        _addon(FORK_OF_FORK, "Heatmap Plus", likes=3, dislikes=0, update_date="2025-03-01", anki_version="2.1.50~",
               summary="Review heatmap with more colors.", description="Heatmap Revived with color themes.",
               tags=["statistics", "ai"], forked_from={"id": FORK, "evidence": "ai"}, languages=["Python"],
               clamav=["PUA.Win.Packer.Upx-1"], author=(FORK_OF_FORK, 1),
               forum=("ai", "reporter")),  # opened by a user reporting a problem: no name for the author
        _addon(KANJI_COPY, "Stroke Order Reupload", likes=1, dislikes=1, update_date="2026-08-21",
               anki_version="25.02~", summary="Shows stroke order.", description="Stroke order.", tags=["dictionary"],
               user="alice", repo="kanji-helper", stars=50, duplicate_of={"id": KANJI, "evidence": "same_package"},
               shared_with=[KANJI], repo_created=None, author=KANJI_AUTHOR, anki_contributions=3,
               forum=("contact_author", "alice"), topic_id=KANJI),
    ])


PACKAGE_URL = "https://example.com/packages/{}/{}"


def _package(addon_id: int, anki_version: str, size_bytes: int, url: bool = True) -> AddonPackage:
    file_name = f"{to_point(anki_version)}-{addon_id}.ankiaddon"
    return AddonPackage(file_name=file_name, min_point_version=to_point(anki_version), size_bytes=size_bytes,
                        download_url=PACKAGE_URL.format(addon_id, file_name) if url else None)


def latest_packages() -> dict[int, list[AddonPackage]]:
    """KANJI has an old package for a branch AnkiWeb no longer lists; OCCLUSION's comes from a local dataset, so it
    has no URL."""
    return {KANJI: [_package(KANJI, "2.1.66", 900_000), _package(KANJI, "25.02", 1_250_000)],
            OCCLUSION: [_package(OCCLUSION, "2.1.66", 500_000, url=False)]}


def old_addons() -> list[AddonDetails]:
    """Built before dataset 2.2: no license is assumed; before 2.4 and 2.5: forum topics have no created_by and
    shared_with; before 2.6: no Anki contributions."""
    addons = [a.model_copy(update={"license": None}) if a.license and a.license.source == "ankiweb_terms" else a
              for a in latest_addons()[1:]]
    addons = [a.model_copy(update={"github": a.github.model_copy(update={"owner_anki_contributions": None})})
              if a.github else a for a in addons]
    return [a.model_copy(update={"forum": a.forum.model_copy(update={"created_by": None, "shared_with": None})})
            if a.forum else a for a in addons]


def authors_of(addons: list[AddonDetails], github_accounts: dict[int, str]) -> list[AuthorSummary]:
    """The authors table as the dataset derives it from the author groups: most addons first."""
    groups: dict[int, list[AddonDetails]] = {}
    for a in addons:
        if a.author:
            groups.setdefault(a.author.id, []).append(a)
    rows = []
    for author_id, group in groups.items():
        updates = [a.anki_web.update_date for a in group if a.anki_web.update_date]
        contributions = [a.github.owner_anki_contributions for a in group
                         if a.github and a.github.owner_anki_contributions is not None]
        rows.append(AuthorSummary(
            id=author_id, addon_count=len(group), addon_ids=sorted(a.id for a in group),
            forked_addon_count=sum(1 for a in group if a.forked_from), shared_item_count=len(group) + 1,
            likes=sum(a.anki_web.likes for a in group), dislikes=sum(a.anki_web.dislikes for a in group),
            first_update=min(updates, default=None), last_update=max(updates, default=None),
            anki_contributions=max(contributions, default=None), github_account=github_accounts.get(author_id)))
    return sorted(rows, key=lambda r: (-r.addon_count, r.id))


def mcp_server(github_accounts: dict[int, str] = GITHUB_ACCOUNTS) -> MCPServer:
    snapshots = {OLD: old_addons(), LATEST: latest_addons()}
    infos = {d: SnapshotInfo(date=d, latest=d == LATEST, report_generation_date=LATEST_CREATED if d == LATEST else None,
                             dataset_version=DATASET_VERSIONS[d])
             for d in snapshots}
    tags = {d: TAGS for d in snapshots}
    anki_versions = {LATEST: ANKI_VERSIONS}  # OLD predates the list
    repository = InMemoryAddonRepository(snapshots, infos, tags=tags, anki_versions=anki_versions,
                                         packages={LATEST: latest_packages()},
                                         authors={LATEST: authors_of(latest_addons(), github_accounts)})
    return build_server(build_services(repository))

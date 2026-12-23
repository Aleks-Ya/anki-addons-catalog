from typing import Any

from anki_addons_catalog.domain.models import AddonCard, AuthorSummary


def details(addon_id: int = 1, author: dict[str, Any] | None = None, user: str | None = None,
            contact: str | None = None) -> dict[str, Any]:
    return {"id": addon_id, "anki_web": {"title": "T", "addon_page_url": "u", "contact_author_url": contact},
            "github": {"user": user} if user else None, "author": author}


def card(addon_id: int, likes: int, dislikes: int, update_date: str | None, user: str | None = None) -> AddonCard:
    return AddonCard(id=addon_id, title=f"A{addon_id}", url="u", rating=likes + dislikes, likes=likes,
                     dislikes=dislikes, update_date=update_date, github_user=user)


def test_without_author_data_keeps_own_github_user_and_contact() -> None:
    summary = AuthorSummary.of(details(user="alice", contact="https://example.org/x"), None)
    assert summary.addon_count is None and summary.best is None
    assert summary.github_users == ["alice"]
    assert summary.contact_domain == "example.org"


def test_failed_author_call_counts_as_no_author_data() -> None:
    assert AuthorSummary.of(details(author={"id": 1, "addon_count": 2}), None).addon_count is None


def test_single_addon_author_has_no_other_addons() -> None:
    summary = AuthorSummary.of(details(author={"id": 1, "addon_count": 1}), [card(1, 5, 1, "2026-01-01")])
    assert summary.addon_count == 1
    assert summary.best is not None and summary.best.id == 1  # the addon itself


def test_author_with_many_addons() -> None:
    cards = [card(5, 50, 0, "2025-01-01", "bob"), card(1, 10, 2, "2026-03-01"), card(2, 4, 1, None, "alice"),
             card(3, 2, 0, "2024-01-01", "bob"), card(4, 1, 0, "2023-01-01")]
    summary = AuthorSummary.of(details(author={"id": 1, "addon_count": 5}, user="carol"), cards)
    assert summary.best is not None and summary.best.id == 5  # the first in the MCP order
    assert (summary.votes, summary.likes, summary.dislikes) == (70, 67, 3)
    assert summary.last_update == "2026-03-01"
    assert summary.github_users == ["carol", "bob", "alice"]


def test_forum_users_come_from_the_author() -> None:
    author = {"id": 1, "addon_count": 1, "forum_users": ["BobDev"]}
    assert AuthorSummary.of(details(author=author), [card(1, 5, 1, "2026-01-01")]).forum_users == ["BobDev"]
    assert AuthorSummary.of(details(author={"id": 1, "addon_count": 1}), [card(1, 5, 1, "2026-01-01")]).forum_users == []
    assert AuthorSummary.of(details(author=author), None).forum_users == []  # no author data


def test_contact_link_must_be_http() -> None:
    assert AuthorSummary.of(details(contact="javascript:alert(1)"), None).contact_url is None
    summary = AuthorSummary.of(details(contact="https://www.youtube.com/watch?v=1"), None)
    assert summary.contact_domain == "youtube.com"


def test_best_can_be_the_addon_itself() -> None:
    cards = [card(1, 10, 0, "2026-01-01"), card(2, 1, 0, "2026-01-01")]
    summary = AuthorSummary.of(details(author={"id": 1, "addon_count": 2}), cards)
    assert summary.best is not None and summary.best.id == 1

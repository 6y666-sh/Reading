"""Helpers for the 마이 lists: the books I have written 감상평 on, built from my memos."""

from __future__ import annotations


def commented_books(memos: list[dict]) -> list[dict]:
    """One entry per book that has at least one of my memos, most recently commented first.

    Each memo may carry an embedded `book` (dict or None) and `group` (dict or None).
    Memos whose book is not readable any more (for example after leaving the group) are skipped.
    """
    by_book: dict[int, dict] = {}
    for memo in memos:
        book = memo.get("book")
        if not book:
            continue
        entry = by_book.setdefault(
            book["id"],
            {
                "book": book,
                "group_id": book.get("group_id"),
                "group_name": (memo.get("group") or {}).get("name", ""),
                "count": 0,
                "latest": memo["created_at"],
            },
        )
        entry["count"] += 1
        if memo["created_at"] > entry["latest"]:
            entry["latest"] = memo["created_at"]
    return sorted(by_book.values(), key=lambda e: e["latest"], reverse=True)

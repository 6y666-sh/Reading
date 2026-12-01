"""Arrange replies into a thread: each reply may answer another reply (parent_id)."""

from __future__ import annotations

MAX_DEPTH = 3  # deeper replies are shown at this indent level so the column never runs off the screen


def order_replies(replies: list[dict]) -> list[tuple[dict, int]]:
    """Depth-first order with a nesting level for each reply.

    Replies keep their time order among siblings. A reply whose parent is missing
    (deleted, or not visible) is shown at the top level instead of disappearing.
    """
    ids = {r["id"] for r in replies}
    children: dict[int | None, list[dict]] = {}
    for r in sorted(replies, key=lambda r: r["created_at"]):
        parent = r.get("parent_id")
        key = parent if parent in ids else None
        children.setdefault(key, []).append(r)

    ordered: list[tuple[dict, int]] = []

    def walk(parent: int | None, depth: int) -> None:
        for r in children.get(parent, []):
            ordered.append((r, min(depth, MAX_DEPTH)))
            walk(r["id"], depth + 1)

    walk(None, 0)
    return ordered

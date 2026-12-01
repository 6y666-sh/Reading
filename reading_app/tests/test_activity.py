import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from activity import commented_books  # noqa: E402


def memo(book_id, when, book=True, group="독서 모임"):
    return {
        "created_at": when,
        "book": {"id": book_id, "title": f"책{book_id}", "group_id": 1} if book else None,
        "group": {"name": group} if group else None,
    }


def test_one_entry_per_book_with_my_memo_count():
    entries = commented_books([memo(1, "2026-11-01T10:00:00"), memo(1, "2026-11-02T10:00:00"), memo(2, "2026-11-03T10:00:00")])
    counts = {e["book"]["id"]: e["count"] for e in entries}
    assert counts == {1: 2, 2: 1}


def test_most_recently_commented_book_comes_first():
    entries = commented_books([memo(1, "2026-11-05T10:00:00"), memo(2, "2026-11-03T10:00:00"), memo(1, "2026-11-01T10:00:00")])
    assert [e["book"]["id"] for e in entries] == [1, 2]
    assert entries[0]["latest"] == "2026-11-05T10:00:00"


def test_memos_without_a_readable_book_are_skipped():
    entries = commented_books([memo(1, "2026-11-01T10:00:00", book=False), memo(2, "2026-11-02T10:00:00")])
    assert [e["book"]["id"] for e in entries] == [2]


def test_group_name_and_id_come_along():
    (entry,) = commented_books([memo(7, "2026-11-01T10:00:00", group="주말 낭독회")])
    assert entry["group_name"] == "주말 낭독회" and entry["group_id"] == 1


def test_no_memos_gives_an_empty_list():
    assert commented_books([]) == []

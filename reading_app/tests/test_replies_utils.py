import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from replies_utils import MAX_DEPTH, order_replies  # noqa: E402


def reply(id_, created, parent=None):
    return {"id": id_, "created_at": created, "parent_id": parent}


def test_top_level_replies_keep_time_order():
    rows = [reply(2, "2026-01-02"), reply(1, "2026-01-01")]
    assert [(r["id"], d) for r, d in order_replies(rows)] == [(1, 0), (2, 0)]


def test_child_follows_its_parent_with_deeper_level():
    rows = [reply(1, "2026-01-01"), reply(2, "2026-01-02", parent=1), reply(3, "2026-01-03", parent=2)]
    assert [(r["id"], d) for r, d in order_replies(rows)] == [(1, 0), (2, 1), (3, 2)]


def test_siblings_of_a_reply_stay_in_time_order():
    rows = [
        reply(1, "2026-01-01"),
        reply(2, "2026-01-03", parent=1),
        reply(3, "2026-01-02", parent=1),
    ]
    assert [r["id"] for r, _ in order_replies(rows)] == [1, 3, 2]


def test_orphan_reply_is_shown_at_top_level():
    rows = [reply(5, "2026-01-01", parent=999)]
    assert order_replies(rows) == [(rows[0], 0)]


def test_depth_is_capped():
    rows = [reply(1, "2026-01-01")]
    for i in range(2, 9):
        rows.append(reply(i, f"2026-01-{i:02d}", parent=i - 1))
    depths = [d for _, d in order_replies(rows)]
    assert max(depths) == MAX_DEPTH

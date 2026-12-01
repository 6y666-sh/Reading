import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from storage import Storage, ValidationError  # noqa: E402


@pytest.fixture
def store():
    s = Storage()
    yield s
    s.close()


@pytest.fixture
def memo(store):
    book = store.add_book("데미안", "헤르만 헤세", 240)
    return store.add_memo(book.id, 42, "감상")


def test_reply_is_saved_and_listed_oldest_first(store, memo):
    first = store.add_reply(memo.id, "첫 답글")
    second = store.add_reply(memo.id, "둘째 답글")
    assert [r.id for r in store.list_replies(memo.id)] == [first.id, second.id]


def test_reply_body_is_required(store, memo):
    with pytest.raises(ValidationError):
        store.add_reply(memo.id, "   ")


def test_reply_to_missing_memo_is_rejected(store):
    with pytest.raises(KeyError):
        store.add_reply(999, "답글")


def test_replies_are_scoped_to_their_memo(store, memo):
    book = store.add_book("다른 책", "", 100)
    other = store.add_memo(book.id, 1, "다른 감상")
    store.add_reply(memo.id, "이 감상의 답글")
    assert store.list_replies(other.id) == []


def test_add_reply_has_no_parent_argument():
    # Only one level of replies: add_reply takes a memo and a body, nothing else.
    import inspect

    params = list(inspect.signature(Storage.add_reply).parameters)
    assert params == ["self", "memo_id", "body"]

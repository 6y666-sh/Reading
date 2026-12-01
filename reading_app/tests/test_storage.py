import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from storage import QUOTE_MAX_LENGTH, Storage, ValidationError  # noqa: E402


@pytest.fixture
def store():
    s = Storage()
    yield s
    s.close()


def test_add_and_list_books_newest_first(store):
    first = store.add_book("어린 왕자", "생텍쥐페리", 96)
    second = store.add_book("데미안", "헤르만 헤세", 240)
    ids = [b.id for b in store.list_books()]
    assert ids == [second.id, first.id]


def test_book_requires_title_and_pages(store):
    with pytest.raises(ValidationError):
        store.add_book("   ", "저자", 100)
    with pytest.raises(ValidationError):
        store.add_book("제목", "저자", 0)


def test_memo_page_is_required(store):
    book = store.add_book("데미안", "헤르만 헤세", 240)
    with pytest.raises(ValidationError):
        store.add_memo(book.id, None, "감상")


@pytest.mark.parametrize("page", [0, -1, 241])
def test_memo_page_must_be_inside_book(store, page):
    book = store.add_book("데미안", "헤르만 헤세", 240)
    with pytest.raises(ValidationError):
        store.add_memo(book.id, page, "감상")


def test_memo_page_bounds_are_inclusive(store):
    book = store.add_book("데미안", "헤르만 헤세", 240)
    assert store.add_memo(book.id, 1, "시작").page == 1
    assert store.add_memo(book.id, 240, "끝").page == 240


def test_memo_body_required(store):
    book = store.add_book("데미안", "헤르만 헤세", 240)
    with pytest.raises(ValidationError):
        store.add_memo(book.id, 10, "   ")


def test_quote_is_optional(store):
    book = store.add_book("데미안", "헤르만 헤세", 240)
    memo = store.add_memo(book.id, 10, "감상", quote=None)
    assert memo.quote is None
    blank = store.add_memo(book.id, 11, "감상", quote="   ")
    assert blank.quote is None


def test_quote_length_limit(store):
    book = store.add_book("데미안", "헤르만 헤세", 240)
    store.add_memo(book.id, 10, "감상", quote="가" * QUOTE_MAX_LENGTH)
    with pytest.raises(ValidationError):
        store.add_memo(book.id, 11, "감상", quote="가" * (QUOTE_MAX_LENGTH + 1))


def test_memos_listed_newest_first_and_scoped_to_book(store):
    a = store.add_book("데미안", "헤르만 헤세", 240)
    b = store.add_book("어린 왕자", "생텍쥐페리", 96)
    m1 = store.add_memo(a.id, 10, "첫 감상")
    m2 = store.add_memo(a.id, 20, "둘째 감상")
    store.add_memo(b.id, 5, "다른 책 감상")
    assert [m.id for m in store.list_memos(a.id)] == [m2.id, m1.id]


def test_memo_for_missing_book_is_rejected(store):
    # A memo cannot point at a book that does not exist.
    with pytest.raises(KeyError):
        store.add_memo(999, 1, "감상")

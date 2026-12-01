import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import book_search  # noqa: E402
from book_search import SearchUnavailable, parse_documents, parse_isbn, search_books  # noqa: E402
from storage import Storage  # noqa: E402

SAMPLE_PAYLOAD = {
    "meta": {"total_count": 2},
    "documents": [
        {
            "title": "데미안",
            "authors": ["헤르만 헤세"],
            "publisher": "민음사",
            "isbn": "8937460149 9788937460142",
            "thumbnail": "https://example.com/cover.jpg",
        },
        {
            "title": "",
            "authors": [],
            "publisher": "",
            "isbn": "",
            "thumbnail": "",
        },
    ],
}


@pytest.fixture
def backend(monkeypatch):
    """Point the app at a fake Supabase URL and capture the function call."""
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "pk_test")
    calls = []

    def install(response_body=None, error=None):
        def fake_urlopen(request, timeout):
            calls.append({"url": request.full_url, "headers": dict(request.headers), "body": json.loads(request.data)})
            if error is not None:
                raise error
            return io.BytesIO(json.dumps(response_body).encode("utf-8"))

        monkeypatch.setattr(book_search.urllib.request, "urlopen", fake_urlopen)
        return calls

    return install


def test_parse_isbn_prefers_13_digits():
    assert parse_isbn("8937460149 9788937460142") == "9788937460142"


def test_parse_isbn_handles_missing_or_single_value():
    assert parse_isbn("") == ""
    assert parse_isbn("8937460149") == "8937460149"


def test_parse_documents_skips_empty_titles_and_joins_authors():
    books = parse_documents(
        {
            "documents": [
                {"title": "함께 쓴 책", "authors": ["A", "B"], "publisher": "출판사", "isbn": "9788937460142"},
                {"title": "  ", "authors": ["C"]},
            ]
        }
    )
    assert len(books) == 1
    assert books[0].authors == "A, B"
    assert books[0].publisher == "출판사"


def test_parse_documents_maps_fields():
    (book,) = parse_documents(SAMPLE_PAYLOAD)
    assert book.title == "데미안"
    assert book.authors == "헤르만 헤세"
    assert book.publisher == "민음사"
    assert book.isbn == "9788937460142"
    assert book.thumbnail == "https://example.com/cover.jpg"


def test_empty_query_returns_nothing_without_calling_network(backend):
    calls = backend({})
    assert search_books("   ", "token") == []
    assert calls == []


def test_search_calls_function_with_user_token(backend):
    calls = backend(SAMPLE_PAYLOAD)
    books = search_books("데미안", "user-jwt")
    assert [b.title for b in books] == ["데미안"]
    assert calls[0]["url"] == "https://example.supabase.co/functions/v1/book-search"
    assert calls[0]["body"] == {"action": "search", "query": "데미안"}
    assert calls[0]["headers"]["Authorization"] == "Bearer user-jwt"
    assert calls[0]["headers"]["Apikey"] == "pk_test"


def test_search_without_login_raises_unavailable(backend):
    calls = backend(SAMPLE_PAYLOAD)
    with pytest.raises(SearchUnavailable):
        search_books("데미안", "")
    assert calls == []


def test_search_server_error_payload_raises_unavailable(backend):
    backend({"error": "not_configured"})
    with pytest.raises(SearchUnavailable):
        search_books("데미안", "user-jwt")


def test_network_error_is_reported_as_unavailable(backend):
    backend(error=book_search.urllib.error.URLError("offline"))
    with pytest.raises(SearchUnavailable):
        search_books("데미안", "user-jwt")


def test_parse_page_count_reads_pages_field():
    assert book_search.parse_page_count({"pages": 240}) == 240


def test_parse_page_count_rejects_missing_zero_and_bool():
    assert book_search.parse_page_count({"pages": None}) is None
    assert book_search.parse_page_count({"pages": 0}) is None
    assert book_search.parse_page_count({}) is None
    assert book_search.parse_page_count({"pages": True}) is None


def test_fetch_page_count_calls_function(backend):
    calls = backend({"pages": 312})
    assert book_search.fetch_page_count("9788937460142", "user-jwt") == 312
    assert calls[0]["body"] == {"action": "pages", "isbn": "9788937460142"}


def test_fetch_page_count_empty_isbn_skips_network(backend):
    calls = backend({"pages": 1})
    assert book_search.fetch_page_count("  ", "user-jwt") is None
    assert calls == []


def test_fetch_page_count_failure_returns_none(backend):
    backend(error=book_search.urllib.error.HTTPError("url", 502, "bad", None, None))
    assert book_search.fetch_page_count("9788937460142", "user-jwt") is None


def test_fetch_page_count_without_login_returns_none(backend):
    calls = backend({"pages": 10})
    assert book_search.fetch_page_count("9788937460142", "") is None
    assert calls == []


def test_storage_saves_publisher_and_isbn():
    store = Storage()
    try:
        book = store.add_book("데미안", "헤르만 헤세", 240, publisher="민음사", isbn="9788937460142")
        assert book.publisher == "민음사"
        assert book.isbn == "9788937460142"
    finally:
        store.close()


def test_storage_saves_thumbnail_url_without_downloading():
    store = Storage()
    try:
        book = store.add_book("데미안", "헤르만 헤세", 240, thumbnail_url="https://example.com/cover.jpg")
        assert book.thumbnail_url == "https://example.com/cover.jpg"
        assert store.add_book("직접 입력", "", 10).thumbnail_url == ""
    finally:
        store.close()


def test_storage_defaults_publisher_and_isbn_to_empty():
    store = Storage()
    try:
        book = store.add_book("직접 입력한 책", "", 100)
        assert book.publisher == ""
        assert book.isbn == ""
    finally:
        store.close()


def test_migration_adds_columns_to_old_database(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE books (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,"
        " author TEXT NOT NULL DEFAULT '', total_pages INTEGER NOT NULL, created_at TEXT NOT NULL);"
        "CREATE TABLE memos (id INTEGER PRIMARY KEY AUTOINCREMENT, book_id INTEGER NOT NULL,"
        " page INTEGER NOT NULL, quote TEXT, body TEXT NOT NULL, created_at TEXT NOT NULL);"
        "INSERT INTO books (title, author, total_pages, created_at) VALUES ('옛 책', '', 50, '2026-01-01');"
    )
    conn.commit()
    conn.close()

    store = Storage(path)
    try:
        (book,) = store.list_books()
        assert book.title == "옛 책"
        assert book.publisher == ""
        assert book.isbn == ""
    finally:
        store.close()

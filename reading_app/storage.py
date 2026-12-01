"""SQLite storage for books and memos (감상평).

Rules enforced here, not in the UI:
- A book needs a title and a positive total page count.
- A memo needs a page number within 1..total_pages (page is required).
- A quote (인용문) is optional and limited to 300 characters.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

QUOTE_MAX_LENGTH = 300


class ValidationError(ValueError):
    """Raised when user input breaks a rule."""


@dataclass(frozen=True)
class Book:
    id: int
    title: str
    author: str
    total_pages: int
    created_at: str
    publisher: str = ""
    isbn: str = ""
    thumbnail_url: str = ""


@dataclass(frozen=True)
class Memo:
    id: int
    book_id: int
    page: int
    quote: str | None
    body: str
    created_at: str


@dataclass(frozen=True)
class Reply:
    id: int
    memo_id: int
    body: str
    created_at: str


SCHEMA = """
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    total_pages INTEGER NOT NULL CHECK (total_pages > 0),
    created_at TEXT NOT NULL,
    publisher TEXT NOT NULL DEFAULT '',
    isbn TEXT NOT NULL DEFAULT '',
    thumbnail_url TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS memos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    page INTEGER NOT NULL CHECK (page > 0),
    quote TEXT,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memo_id INTEGER NOT NULL REFERENCES memos(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Add columns that older databases do not have yet."""
        existing = {row["name"] for row in self._conn.execute("PRAGMA table_info(books)")}
        for column in ("publisher", "isbn", "thumbnail_url"):
            if column not in existing:
                self._conn.execute(f"ALTER TABLE books ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # Books -----------------------------------------------------------

    def add_book(
        self,
        title: str,
        author: str,
        total_pages: int,
        publisher: str = "",
        isbn: str = "",
        thumbnail_url: str = "",
    ) -> Book:
        title = title.strip()
        author = author.strip()
        if not title:
            raise ValidationError("책 제목을 입력해 주세요.")
        if total_pages <= 0:
            raise ValidationError("전체 페이지 수는 1 이상이어야 합니다.")
        now = datetime.now().isoformat(timespec="seconds")
        cur = self._conn.execute(
            "INSERT INTO books (title, author, total_pages, created_at, publisher, isbn, thumbnail_url) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (title, author, total_pages, now, publisher.strip(), isbn.strip(), thumbnail_url.strip()),
        )
        self._conn.commit()
        return self.get_book(cur.lastrowid)

    def get_book(self, book_id: int) -> Book:
        row = self._conn.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
        if row is None:
            raise KeyError(f"book {book_id} not found")
        return Book(**dict(row))

    def list_books(self) -> list[Book]:
        rows = self._conn.execute("SELECT * FROM books ORDER BY created_at DESC, id DESC").fetchall()
        return [Book(**dict(r)) for r in rows]

    # Memos -----------------------------------------------------------

    def add_memo(self, book_id: int, page: int | None, body: str, quote: str | None = None) -> Memo:
        book = self.get_book(book_id)
        if page is None:
            raise ValidationError("페이지 번호를 입력해 주세요.")
        if not 1 <= page <= book.total_pages:
            raise ValidationError(f"페이지 번호는 1부터 {book.total_pages} 사이여야 합니다.")
        body = body.strip()
        if not body:
            raise ValidationError("감상 내용을 입력해 주세요.")
        quote = quote.strip() if quote else None
        if quote is not None and len(quote) > QUOTE_MAX_LENGTH:
            raise ValidationError(f"인용문은 {QUOTE_MAX_LENGTH}자 이내로 입력해 주세요.")
        now = datetime.now().isoformat(timespec="seconds")
        cur = self._conn.execute(
            "INSERT INTO memos (book_id, page, quote, body, created_at) VALUES (?, ?, ?, ?, ?)",
            (book_id, page, quote or None, body, now),
        )
        self._conn.commit()
        return self.get_memo(cur.lastrowid)

    def get_memo(self, memo_id: int) -> Memo:
        row = self._conn.execute("SELECT * FROM memos WHERE id = ?", (memo_id,)).fetchone()
        if row is None:
            raise KeyError(f"memo {memo_id} not found")
        return Memo(**dict(row))

    def list_memos(self, book_id: int) -> list[Memo]:
        """Newest first, matching the 감상평 list design."""
        rows = self._conn.execute(
            "SELECT * FROM memos WHERE book_id = ? ORDER BY created_at DESC, id DESC",
            (book_id,),
        ).fetchall()
        return [Memo(**dict(r)) for r in rows]

    # Replies (one level only: a reply belongs to a memo, not to another reply)

    def add_reply(self, memo_id: int, body: str) -> Reply:
        self.get_memo(memo_id)  # raises KeyError if the memo does not exist
        body = body.strip()
        if not body:
            raise ValidationError("답글 내용을 입력해 주세요.")
        now = datetime.now().isoformat(timespec="seconds")
        cur = self._conn.execute(
            "INSERT INTO replies (memo_id, body, created_at) VALUES (?, ?, ?)",
            (memo_id, body, now),
        )
        self._conn.commit()
        row = self._conn.execute("SELECT * FROM replies WHERE id = ?", (cur.lastrowid,)).fetchone()
        return Reply(**dict(row))

    def list_replies(self, memo_id: int) -> list[Reply]:
        """Oldest first, so the conversation reads top to bottom."""
        rows = self._conn.execute(
            "SELECT * FROM replies WHERE memo_id = ? ORDER BY created_at ASC, id ASC",
            (memo_id,),
        ).fetchall()
        return [Reply(**dict(r)) for r in rows]

"""Reading app backend: accounts, books, memos (감상평), replies (답글), invites, friends.

Run locally:
    uvicorn server.app:app --reload

Environment:
    READING_SERVER_DB   path to the SQLite file (default: server/data/server.db)
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

QUOTE_MAX_LENGTH = 300
INVITE_TTL = timedelta(days=7)
PBKDF2_ITERATIONS = 200_000
DEFAULT_DB = Path(__file__).resolve().parent / "data" / "server.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    nickname TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    publisher TEXT NOT NULL DEFAULT '',
    isbn TEXT NOT NULL DEFAULT '',
    thumbnail_url TEXT NOT NULL DEFAULT '',
    total_pages INTEGER NOT NULL CHECK (total_pages > 0),
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS memos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
    page INTEGER NOT NULL CHECK (page > 0),
    quote TEXT,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memo_id INTEGER NOT NULL REFERENCES memos(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    code TEXT PRIMARY KEY,
    inviter_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    used_by INTEGER REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS friendships (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    friend_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, friend_id)
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"{salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt_hex, digest_hex = stored.split("$", 1)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PBKDF2_ITERATIONS
    )
    return hmac.compare_digest(digest.hex(), digest_hex)


# Request bodies ----------------------------------------------------------


class SignupIn(BaseModel):
    username: str = Field(min_length=3, max_length=20, pattern=r"^[A-Za-z0-9_]+$")
    password: str = Field(min_length=8, max_length=128)
    nickname: str = Field(min_length=1, max_length=20)


class LoginIn(BaseModel):
    username: str
    password: str


class NicknameIn(BaseModel):
    nickname: str = Field(min_length=1, max_length=20)


class BookIn(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    author: str = Field(default="", max_length=200)
    publisher: str = Field(default="", max_length=200)
    isbn: str = Field(default="", max_length=20)
    thumbnail_url: str = Field(default="", max_length=500)
    total_pages: int = Field(gt=0, le=10_000)


class MemoIn(BaseModel):
    page: int = Field(gt=0)
    quote: str | None = Field(default=None, max_length=QUOTE_MAX_LENGTH)
    body: str = Field(min_length=1, max_length=5_000)


class ReplyIn(BaseModel):
    body: str = Field(min_length=1, max_length=2_000)


# App -----------------------------------------------------------------------


def create_app(db_path: str | Path | None = None) -> FastAPI:
    path = str(db_path or os.environ.get("READING_SERVER_DB", DEFAULT_DB))
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    lock = threading.Lock()

    app = FastAPI(title="내 서재 서버")

    def query_one(sql: str, params: tuple = ()) -> sqlite3.Row | None:
        with lock:
            return conn.execute(sql, params).fetchone()

    def query_all(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with lock:
            return conn.execute(sql, params).fetchall()

    def execute(sql: str, params: tuple = ()) -> int:
        with lock:
            cur = conn.execute(sql, params)
            conn.commit()
            return cur.lastrowid

    def user_out(row: sqlite3.Row) -> dict:
        return {"id": row["id"], "username": row["username"], "nickname": row["nickname"]}

    def current_user(authorization: str | None = Header(default=None)) -> sqlite3.Row:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
        token = authorization.removeprefix("Bearer ").strip()
        row = query_one(
            "SELECT users.* FROM sessions JOIN users ON users.id = sessions.user_id WHERE sessions.token = ?",
            (token,),
        )
        if row is None:
            raise HTTPException(status_code=401, detail="로그인이 만료되었거나 잘못되었습니다.")
        return row

    def friend_ids(user_id: int) -> list[int]:
        return [r["friend_id"] for r in query_all("SELECT friend_id FROM friendships WHERE user_id = ?", (user_id,))]

    def visible_author_ids(user_id: int) -> list[int]:
        return [user_id, *friend_ids(user_id)]

    def placeholders(values: list[int]) -> str:
        return ",".join("?" for _ in values)

    # Accounts ----------------------------------------------------------

    @app.post("/signup", status_code=201)
    def signup(body: SignupIn) -> dict:
        if query_one("SELECT id FROM users WHERE username = ?", (body.username,)):
            raise HTTPException(status_code=409, detail="이미 사용 중인 아이디입니다.")
        user_id = execute(
            "INSERT INTO users (username, password_hash, nickname, created_at) VALUES (?, ?, ?, ?)",
            (body.username, hash_password(body.password), body.nickname.strip(), now_iso()),
        )
        token = secrets.token_urlsafe(32)
        execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)", (token, user_id, now_iso()))
        return {"token": token, "user": user_out(query_one("SELECT * FROM users WHERE id = ?", (user_id,)))}

    @app.post("/login")
    def login(body: LoginIn) -> dict:
        row = query_one("SELECT * FROM users WHERE username = ?", (body.username,))
        if row is None or not verify_password(body.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="아이디 또는 비밀번호가 맞지 않습니다.")
        token = secrets.token_urlsafe(32)
        execute("INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)", (token, row["id"], now_iso()))
        return {"token": token, "user": user_out(row)}

    @app.get("/me")
    def me(user: sqlite3.Row = Depends(current_user)) -> dict:
        return user_out(user)

    @app.patch("/me")
    def update_me(body: NicknameIn, user: sqlite3.Row = Depends(current_user)) -> dict:
        execute("UPDATE users SET nickname = ? WHERE id = ?", (body.nickname.strip(), user["id"]))
        return user_out(query_one("SELECT * FROM users WHERE id = ?", (user["id"],)))

    @app.get("/me/summary")
    def my_summary(user: sqlite3.Row = Depends(current_user)) -> dict:
        def count(sql: str) -> int:
            return query_one(sql, (user["id"],))[0]

        return {
            "books": count("SELECT COUNT(*) FROM books WHERE owner_id = ?"),
            "memos": count("SELECT COUNT(*) FROM memos WHERE user_id = ?"),
            "replies": count("SELECT COUNT(*) FROM replies WHERE user_id = ?"),
            "friends": count("SELECT COUNT(*) FROM friendships WHERE user_id = ?"),
        }

    # Books -------------------------------------------------------------

    def book_out(row: sqlite3.Row) -> dict:
        return {k: row[k] for k in row.keys() if k != "owner_id"}

    @app.post("/books", status_code=201)
    def add_book(body: BookIn, user: sqlite3.Row = Depends(current_user)) -> dict:
        book_id = execute(
            "INSERT INTO books (owner_id, title, author, publisher, isbn, thumbnail_url, total_pages, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user["id"],
                body.title.strip(),
                body.author.strip(),
                body.publisher.strip(),
                body.isbn.strip(),
                body.thumbnail_url.strip(),
                body.total_pages,
                now_iso(),
            ),
        )
        return book_out(query_one("SELECT * FROM books WHERE id = ?", (book_id,)))

    @app.get("/books")
    def my_books(user: sqlite3.Row = Depends(current_user)) -> list[dict]:
        rows = query_all("SELECT * FROM books WHERE owner_id = ? ORDER BY created_at DESC, id DESC", (user["id"],))
        return [book_out(r) for r in rows]

    # Memos -------------------------------------------------------------

    @app.post("/books/{book_id}/memos", status_code=201)
    def add_memo(book_id: int, body: MemoIn, user: sqlite3.Row = Depends(current_user)) -> dict:
        book = query_one("SELECT * FROM books WHERE id = ? AND owner_id = ?", (book_id, user["id"]))
        if book is None:
            raise HTTPException(status_code=404, detail="책을 찾을 수 없습니다.")
        if body.page > book["total_pages"]:
            raise HTTPException(status_code=422, detail=f"페이지 번호는 1부터 {book['total_pages']} 사이여야 합니다.")
        quote = body.quote.strip() if body.quote else None
        memo_id = execute(
            "INSERT INTO memos (user_id, book_id, page, quote, body, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (user["id"], book_id, body.page, quote or None, body.body.strip(), now_iso()),
        )
        return memo_out(query_one("SELECT * FROM memos WHERE id = ?", (memo_id,)))

    def memo_out(row: sqlite3.Row) -> dict:
        return {k: row[k] for k in row.keys() if k != "user_id"} | {"author_id": row["user_id"]}

    @app.get("/books/{book_id}/memos")
    def book_memos(book_id: int, user: sqlite3.Row = Depends(current_user)) -> list[dict]:
        """Memos on one book written by me or my friends, newest first."""
        authors = visible_author_ids(user["id"])
        rows = query_all(
            f"SELECT * FROM memos WHERE book_id = ? AND user_id IN ({placeholders(authors)}) "
            "ORDER BY created_at DESC, id DESC",
            (book_id, *authors),
        )
        return [memo_out(r) for r in rows]

    @app.get("/feed")
    def feed(user: sqlite3.Row = Depends(current_user)) -> list[dict]:
        """Memos from me and my friends, newest first, with book title and author nickname."""
        authors = visible_author_ids(user["id"])
        rows = query_all(
            f"SELECT memos.*, books.title AS book_title, users.nickname AS author_nickname "
            f"FROM memos JOIN books ON books.id = memos.book_id JOIN users ON users.id = memos.user_id "
            f"WHERE memos.user_id IN ({placeholders(authors)}) "
            "ORDER BY memos.created_at DESC, memos.id DESC LIMIT 200",
            tuple(authors),
        )
        return [memo_out(r) | {"book_title": r["book_title"], "author_nickname": r["author_nickname"]} for r in rows]

    def can_see_memo(memo: sqlite3.Row, user_id: int) -> bool:
        return memo["user_id"] in visible_author_ids(user_id)

    # Replies (one level only) -------------------------------------------

    @app.post("/memos/{memo_id}/replies", status_code=201)
    def add_reply(memo_id: int, body: ReplyIn, user: sqlite3.Row = Depends(current_user)) -> dict:
        memo = query_one("SELECT * FROM memos WHERE id = ?", (memo_id,))
        if memo is None or not can_see_memo(memo, user["id"]):
            raise HTTPException(status_code=404, detail="감상평을 찾을 수 없습니다.")
        reply_id = execute(
            "INSERT INTO replies (memo_id, user_id, body, created_at) VALUES (?, ?, ?, ?)",
            (memo_id, user["id"], body.body.strip(), now_iso()),
        )
        return reply_out(query_one("SELECT * FROM replies WHERE id = ?", (reply_id,)))

    def reply_out(row: sqlite3.Row) -> dict:
        return {k: row[k] for k in row.keys() if k != "user_id"} | {"author_id": row["user_id"]}

    @app.get("/memos/{memo_id}/replies")
    def list_replies(memo_id: int, user: sqlite3.Row = Depends(current_user)) -> list[dict]:
        memo = query_one("SELECT * FROM memos WHERE id = ?", (memo_id,))
        if memo is None or not can_see_memo(memo, user["id"]):
            raise HTTPException(status_code=404, detail="감상평을 찾을 수 없습니다.")
        rows = query_all("SELECT * FROM replies WHERE memo_id = ? ORDER BY created_at ASC, id ASC", (memo_id,))
        return [reply_out(r) for r in rows]

    # Invites and friends ----------------------------------------------------

    @app.post("/invites", status_code=201)
    def create_invite(user: sqlite3.Row = Depends(current_user)) -> dict:
        code = secrets.token_urlsafe(9)
        expires = (datetime.now(timezone.utc) + INVITE_TTL).isoformat(timespec="seconds")
        execute(
            "INSERT INTO invites (code, inviter_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (code, user["id"], now_iso(), expires),
        )
        return {"code": code, "expires_at": expires}

    @app.post("/invites/{code}/accept")
    def accept_invite(code: str, user: sqlite3.Row = Depends(current_user)) -> dict:
        invite = query_one("SELECT * FROM invites WHERE code = ?", (code,))
        if invite is None:
            raise HTTPException(status_code=404, detail="초대 코드를 찾을 수 없습니다.")
        if invite["used_by"] is not None:
            raise HTTPException(status_code=409, detail="이미 사용된 초대 코드입니다.")
        if datetime.fromisoformat(invite["expires_at"]) < datetime.now(timezone.utc):
            raise HTTPException(status_code=410, detail="만료된 초대 코드입니다.")
        if invite["inviter_id"] == user["id"]:
            raise HTTPException(status_code=400, detail="내가 만든 초대 코드는 사용할 수 없습니다.")

        inviter_id = invite["inviter_id"]
        with lock:
            conn.execute(
                "INSERT OR IGNORE INTO friendships (user_id, friend_id, created_at) VALUES (?, ?, ?)",
                (user["id"], inviter_id, now_iso()),
            )
            conn.execute(
                "INSERT OR IGNORE INTO friendships (user_id, friend_id, created_at) VALUES (?, ?, ?)",
                (inviter_id, user["id"], now_iso()),
            )
            conn.execute("UPDATE invites SET used_by = ? WHERE code = ?", (user["id"], code))
            conn.commit()
        inviter = query_one("SELECT * FROM users WHERE id = ?", (inviter_id,))
        return {"friend": user_out(inviter)}

    @app.get("/friends")
    def list_friends(user: sqlite3.Row = Depends(current_user)) -> list[dict]:
        rows = query_all(
            "SELECT users.* FROM friendships JOIN users ON users.id = friendships.friend_id "
            "WHERE friendships.user_id = ? ORDER BY users.nickname",
            (user["id"],),
        )
        return [user_out(r) for r in rows]

    return app


app = create_app()

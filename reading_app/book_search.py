"""Book lookup by title or ISBN, and page count by ISBN.

Both lookups go through the Supabase Edge Function `book-search`, which holds the
Kakao and Google Books keys on the server. The app only sends the signed-in user's
access token, so no API key ships inside the app.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

FUNCTION_PATH = "/functions/v1/book-search"
ENV_FILE = Path(__file__).resolve().parent / ".env"


class SearchUnavailable(RuntimeError):
    """The lookup could not be completed (not signed in, offline, or server error)."""


@dataclass(frozen=True)
class BookInfo:
    title: str
    authors: str
    publisher: str
    isbn: str  # 13-digit when available, otherwise the 10-digit value
    thumbnail: str  # API-provided URL; not downloaded or stored by the app


def parse_isbn(raw: str) -> str:
    """Kakao returns "10자리 13자리" separated by a space. Prefer the 13-digit one."""
    parts = [p for p in raw.split() if p]
    for part in parts:
        if len(part) == 13:
            return part
    return parts[0] if parts else ""


def parse_documents(payload: dict) -> list[BookInfo]:
    results = []
    for doc in payload.get("documents", []):
        title = (doc.get("title") or "").strip()
        if not title:
            continue
        results.append(
            BookInfo(
                title=title,
                authors=", ".join(doc.get("authors") or []),
                publisher=(doc.get("publisher") or "").strip(),
                isbn=parse_isbn(doc.get("isbn") or ""),
                thumbnail=doc.get("thumbnail") or "",
            )
        )
    return results


def parse_page_count(payload: dict) -> int | None:
    """Return the page count from the function's {"pages": n} response."""
    count = payload.get("pages")
    if isinstance(count, int) and not isinstance(count, bool) and count > 0:
        return count
    return None


def load_env_value(name: str) -> str:
    """Environment variable, then the project's .env file, then the bundled public config."""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    if ENV_FILE.exists():
        value = (dotenv_values(ENV_FILE).get(name) or "").strip()
        if value:
            return value
    try:
        import public_config
    except ImportError:
        return ""
    return str(getattr(public_config, name, "") or "").strip()


def _call_function(body: dict, access_token: str, timeout: float = 10) -> dict:
    base = load_env_value("SUPABASE_URL").rstrip("/")
    publishable = load_env_value("SUPABASE_PUBLISHABLE_KEY")
    if not base or not publishable or not access_token:
        raise SearchUnavailable("로그인 상태를 확인할 수 없어요. 직접 입력해 주세요.")
    request = urllib.request.Request(
        f"{base}{FUNCTION_PATH}",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {access_token}",
            "apikey": publishable,
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ValueError) as ex:
        raise SearchUnavailable("책 검색 서버에 연결하지 못했습니다. 직접 입력해 주세요.") from ex


def search_books(query: str, access_token: str) -> list[BookInfo]:
    query = query.strip()
    if not query:
        return []
    payload = _call_function({"action": "search", "query": query}, access_token)
    if payload.get("error"):
        raise SearchUnavailable("책 검색 서버를 쓸 수 없습니다. 직접 입력해 주세요.")
    return parse_documents(payload)


def fetch_page_count(isbn: str, access_token: str, timeout: float = 5) -> int | None:
    """Total page count by ISBN. Never raises: any failure returns None (manual entry)."""
    isbn = isbn.strip()
    if not isbn:
        return None
    try:
        payload = _call_function({"action": "pages", "isbn": isbn}, access_token, timeout=timeout)
    except SearchUnavailable:
        return None
    return parse_page_count(payload)

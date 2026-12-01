"""Supabase gateway for the 밑줄로그 app. The Flet UI talks to the backend only through this class.

Config (in the project's .env file or environment):
    SUPABASE_URL=https://your-project.supabase.co
    SUPABASE_PUBLISHABLE_KEY=your-publishable-key  (older name SUPABASE_ANON_KEY also works)
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

import httpx
from dotenv import load_dotenv
from supabase import Client, create_client

ENV_FILE = Path(__file__).resolve().parent / ".env"
SESSION_FILE = Path(__file__).resolve().parent / "data" / "session.json"
load_dotenv(ENV_FILE)  # does not override variables already set in the shell


def _setting(*names: str) -> str:
    """First non-empty value among the given names (environment, .env, then bundled public config)."""
    from book_search import load_env_value

    for name in names:
        value = load_env_value(name)
        if value:
            return value
    return ""


class ApiError(Exception):
    """A readable error. status 401 means the login is no longer valid; 0 means no connection."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _translate(ex: Exception) -> ApiError:
    """Turn library errors into a short Korean message for the screen."""
    message = str(getattr(ex, "message", "") or ex)
    lowered = message.lower()
    if isinstance(ex, (ConnectionError, TimeoutError)) or "connect" in lowered or "timed out" in lowered:
        return ApiError(0, "서버에 연결하지 못했습니다. 인터넷 연결과 Supabase 설정을 확인해 주세요.")
    if "invalid login" in lowered or "invalid_credentials" in lowered:
        return ApiError(400, "이메일 또는 비밀번호가 맞지 않습니다.")
    if "already registered" in lowered or "already exists" in lowered or "user already" in lowered:
        return ApiError(400, "이미 가입된 이메일입니다.")
    if "jwt" in lowered or "not authenticated" in lowered or "refresh token" in lowered:
        return ApiError(401, "로그인이 만료되었습니다. 다시 로그인해 주세요.")
    return ApiError(400, message)


class ApiClient:
    def __init__(self, url: str | None = None, key: str | None = None) -> None:
        url = url or _setting("SUPABASE_URL")
        key = key or _setting("SUPABASE_PUBLISHABLE_KEY", "SUPABASE_ANON_KEY")
        if not url or not key:
            raise ApiError(0, ".env 파일에 SUPABASE_URL과 SUPABASE_PUBLISHABLE_KEY를 설정해 주세요.")
        self.sb: Client = create_client(url, key)
        self._url = url.rstrip("/")
        self._key = key
        self.user_id: str | None = None

    # Session persistence (tokens stay on this device, in data/) ---------

    def save_session(self) -> None:
        session = self.sb.auth.get_session()
        if session is None:
            return
        try:
            SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
            SESSION_FILE.write_text(
                json.dumps({"access_token": session.access_token, "refresh_token": session.refresh_token}),
                encoding="utf-8",
            )
        except OSError:
            # The app bundle can be read-only (e.g. on Android). Login still works; the user just signs in again next launch.
            pass

    def restore_session(self) -> bool:
        """Load saved tokens and check them. Returns True when the user is logged in."""
        try:
            data = json.loads(SESSION_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        try:
            self.sb.auth.set_session(data["access_token"], data["refresh_token"])
            self.user_id = self.sb.auth.get_user().user.id
            self.save_session()  # keep the refreshed tokens
            return True
        except Exception as ex:  # noqa: BLE001 - any failure means "log in again"
            if isinstance(ex, ConnectionError):
                raise _translate(ex) from ex
            ApiClient.clear_session()
            return False

    @staticmethod
    def clear_session() -> None:
        try:
            SESSION_FILE.unlink()
        except OSError:
            pass

    def _run(self, fn):
        try:
            return fn()
        except ApiError:
            raise
        except Exception as ex:  # noqa: BLE001 - map every library error to a readable message
            raise _translate(ex) from ex

    def _profile(self) -> dict:
        row = self._run(lambda: self.sb.table("profiles").select("*").eq("id", self.user_id).single().execute())
        return row.data

    # Accounts -----------------------------------------------------------

    def signup(self, email: str, password: str, nickname: str) -> dict:
        res = self._run(
            lambda: self.sb.auth.sign_up(
                {"email": email, "password": password, "options": {"data": {"nickname": nickname}}}
            )
        )
        if res.session is None:
            raise ApiError(400, "가입 확인 메일을 보냈습니다. 메일의 링크를 누른 뒤 로그인해 주세요.")
        self.user_id = res.user.id
        self.save_session()
        return self.me()

    def login(self, email: str, password: str) -> dict:
        res = self._run(lambda: self.sb.auth.sign_in_with_password({"email": email, "password": password}))
        self.user_id = res.user.id
        self.save_session()
        return self.me()

    def access_token(self) -> str:
        """The signed-in user's JWT for the book-search function; empty when not signed in."""
        try:
            session = self.sb.auth.get_session()
        except Exception:  # noqa: BLE001 - treated as "not signed in"
            return ""
        return session.access_token if session else ""

    def logout(self) -> None:
        try:
            self.sb.auth.sign_out()
        except Exception:  # noqa: BLE001 - logging out locally is enough
            pass
        self.user_id = None
        ApiClient.clear_session()

    def me(self) -> dict:
        profile = self._profile()
        return {
            "id": profile["id"],
            "email": self.sb.auth.get_user().user.email,
            "nickname": profile["nickname"],
            "avatar_url": profile.get("avatar_url") or "",
        }

    def update_nickname(self, nickname: str) -> dict:
        self._run(lambda: self.sb.table("profiles").update({"nickname": nickname}).eq("id", self.user_id).execute())
        return self.me()

    def summary(self) -> dict:
        """Counts for the 마이 page: books I wrote 감상평 on, my 감상평, my 답글, my 모임."""

        def count(table: str, column: str) -> int:
            query = self.sb.table(table).select(column, count="exact").eq("user_id", self.user_id)
            return self._run(lambda: query.execute()).count or 0

        memo_rows = self._run(
            lambda: self.sb.table("memos").select("book_id").eq("user_id", self.user_id).execute()
        ).data
        return {
            "books": len({row["book_id"] for row in memo_rows}),
            "memos": len(memo_rows),
            "replies": count("replies", "id"),
            "groups": count("group_members", "group_id"),
        }

    # Groups (모임) -----------------------------------------------------------

    def my_groups(self) -> list[dict]:
        res = self._run(
            lambda: self.sb.table("group_members")
            .select("group:groups(id,name,owner_id,cover_color,cover_emoji,cover_image_url)")
            .eq("user_id", self.user_id)
            .execute()
        )
        return [row["group"] for row in res.data if row.get("group")]

    def create_group(self, name: str) -> dict:
        return self._run(lambda: self.sb.rpc("create_group", {"p_name": name}).execute()).data

    def join_group(self, code: str) -> dict:
        return self._run(lambda: self.sb.rpc("join_group", {"p_code": code}).execute()).data

    def update_group_cover(
        self,
        group_id: int,
        cover_color: str,
        cover_emoji: str,
        image_url: str | None = None,
        name: str | None = None,
    ) -> dict:
        """Owner only (enforced by RLS). image_url None keeps the current photo; "" removes it."""
        fields: dict[str, Any] = {"cover_color": cover_color, "cover_emoji": cover_emoji}
        if image_url is not None:
            fields["cover_image_url"] = image_url
        if name is not None:
            fields["name"] = name
        res = self._run(lambda: self.sb.table("groups").update(fields).eq("id", group_id).execute())
        return res.data[0]

    def _upload_image(self, bucket: str, folder: str, file_path: str) -> str:
        """Upload a photo (JPG, PNG or WEBP, 2 MB max) to a public bucket and return its public URL."""
        mime_types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
        source = Path(file_path)
        mime = mime_types.get(source.suffix.lower())
        if mime is None:
            raise ApiError(400, "사진은 JPG, PNG, WEBP 파일만 쓸 수 있어요.")
        data = source.read_bytes()
        if len(data) > 2 * 1024 * 1024:
            raise ApiError(400, "사진은 2MB 이하로 골라 주세요.")
        object_path = f"{folder}/{uuid.uuid4().hex}{source.suffix.lower()}"
        session = self._run(lambda: self.sb.auth.get_session())
        if session is None:
            raise ApiError(401, "로그인이 만료되었습니다. 다시 로그인해 주세요.")
        # Send the logged-in token explicitly, so storage rules see the user, not the anonymous role.
        try:
            res = httpx.post(
                f"{self._url}/storage/v1/object/{bucket}/{object_path}",
                content=data,
                headers={
                    "apikey": self._key,
                    "Authorization": f"Bearer {session.access_token}",
                    "Content-Type": mime,
                },
                timeout=30,
            )
        except httpx.HTTPError as ex:
            raise ApiError(0, "사진을 올리지 못했습니다. 인터넷 연결을 확인해 주세요.") from ex
        if res.status_code >= 400:
            try:
                message = res.json().get("message") or res.json().get("error") or ""
            except ValueError:
                message = ""
            raise ApiError(res.status_code, f"사진을 올리지 못했습니다: {message or res.status_code}")
        return f"{self._url}/storage/v1/object/public/{bucket}/{object_path}"

    def upload_group_cover(self, group_id: int, file_path: str) -> str:
        return self._upload_image("group-covers", str(group_id), file_path)

    def upload_avatar(self, file_path: str) -> str:
        return self._upload_image("avatars", str(self.user_id), file_path)

    def set_avatar_url(self, url: str) -> dict:
        """Save (or with "" remove) the profile photo address."""
        self._run(lambda: self.sb.table("profiles").update({"avatar_url": url}).eq("id", self.user_id).execute())
        return self.me()

    def remove_group_member(self, group_id: int, user_id: str) -> bool:
        """Owner only (enforced by RLS). Returns True on success."""
        self._run(
            lambda: self.sb.table("group_members").delete().eq("group_id", group_id).eq("user_id", user_id).execute()
        )
        return True

    def leave_group(self, group_id: int) -> bool:
        self._run(
            lambda: self.sb.table("group_members")
            .delete()
            .eq("group_id", group_id)
            .eq("user_id", self.user_id)
            .execute()
        )
        return True

    def group_members(self, group_id: int) -> list[dict]:
        res = self._run(
            lambda: self.sb.table("group_members")
            .select("color,member:profiles!user_id(id,nickname)")
            .eq("group_id", group_id)
            .execute()
        )
        return [{**row["member"], "color": row.get("color")} for row in res.data if row.get("member")]

    def set_member_color(self, group_id: int, user_id: str, color: str) -> bool:
        """Own color for any member; the group owner can set anyone's (enforced by RLS)."""
        res = self._run(
            lambda: self.sb.table("group_members")
            .update({"color": color})
            .eq("group_id", group_id)
            .eq("user_id", user_id)
            .execute()
        )
        if not res.data:
            raise ApiError(403, "이 멤버의 색은 바꿀 수 없어요.")
        return True

    def create_group_invite(self, group_id: int) -> dict:
        res = self._run(lambda: self.sb.table("group_invites").insert({"group_id": group_id}).execute())
        return res.data[0]

    # Books and memos -------------------------------------------------------

    def my_books(self, group_id: int) -> list[dict]:
        """Books that belong to one group (모임)."""
        res = self._run(
            lambda: self.sb.table("books")
            .select("*")
            .eq("group_id", group_id)
            .order("created_at", desc=True)
            .execute()
        )
        return res.data

    def add_book(self, **fields: Any) -> dict:
        res = self._run(lambda: self.sb.table("books").insert(fields).execute())
        return res.data[0]

    def add_memo(self, book_id: int, group_id: int, page: int, body: str, quote: str | None) -> dict:
        row = {"book_id": book_id, "group_id": group_id, "page": page, "body": body, "quote": quote}
        res = self._run(lambda: self.sb.table("memos").insert(row).execute())
        return res.data[0]

    def book_memos(self, book_id: int) -> list[dict]:
        res = self._run(
            lambda: self.sb.table("memos").select("*").eq("book_id", book_id).order("created_at", desc=True).execute()
        )
        return res.data

    def calendar_memos(self, group_id: int, start_iso: str, end_iso: str) -> list[dict]:
        """The group's memos written from start_iso (inclusive) to end_iso (exclusive), oldest first."""
        res = self._run(
            lambda: self.sb.table("memos")
            .select("*, book:books(title), author:profiles!user_id(nickname)")
            .eq("group_id", group_id)
            .gte("created_at", start_iso)
            .lt("created_at", end_iso)
            .order("created_at")
            .execute()
        )
        rows = []
        for row in res.data:
            row["book_title"] = (row.get("book") or {}).get("title", "")
            row["author_nickname"] = (row.get("author") or {}).get("nickname", "")
            rows.append(row)
        return rows

    def my_memos(self) -> list[dict]:
        """All my 감상평 across groups, newest first, with the book and group they belong to."""
        res = self._run(
            lambda: self.sb.table("memos")
            .select("*, book:books(id,title,author,total_pages,thumbnail_url,group_id), group:groups(id,name)")
            .eq("user_id", self.user_id)
            .order("created_at", desc=True)
            .execute()
        )
        rows = []
        for row in res.data:
            row["book_title"] = (row.get("book") or {}).get("title", "")
            row["group_name"] = (row.get("group") or {}).get("name", "")
            rows.append(row)
        return rows

    def my_replies(self) -> list[dict]:
        """All my 답글 across groups, newest first, with the memo they answer."""
        res = self._run(
            lambda: self.sb.table("replies")
            .select("*, memo:memos(id,page,quote,body,user_id,group_id,created_at,book:books(title),group:groups(name))")
            .eq("user_id", self.user_id)
            .order("created_at", desc=True)
            .execute()
        )
        rows = []
        for row in res.data:
            memo = row.get("memo") or {}
            row["book_title"] = (memo.get("book") or {}).get("title", "")
            row["group_name"] = (memo.get("group") or {}).get("name", "")
            row["memo_page"] = memo.get("page")
            rows.append(row)
        return rows

    def get_memo(self, memo_id: int) -> dict:
        res = self._run(
            lambda: self.sb.table("memos")
            .select("*, book:books(title), author:profiles!user_id(nickname)")
            .eq("id", memo_id)
            .limit(1)
            .execute()
        )
        if not res.data:
            raise ApiError(404, "감상평을 찾을 수 없어요. 모임에서 나갔거나 삭제되었을 수 있어요.")
        row = res.data[0]
        row["book_title"] = (row.get("book") or {}).get("title", "")
        row["author_nickname"] = (row.get("author") or {}).get("nickname", "")
        return row

    # Feedback (문의하기) --------------------------------------------------------

    # Only what the sender may see: no severity, model, cost, or error details.
    FEEDBACK_COLUMNS = "id,body,meta,status,type,area,answerable,summary,suggested_reply,created_at,classified_at"

    def submit_feedback(self, body: str, meta: str, group_id: int | None = None) -> dict:
        row: dict[str, Any] = {"body": body, "meta": meta}
        if group_id is not None:
            row["group_id"] = group_id
        res = self._run(lambda: self.sb.table("feedback").insert(row).execute())
        return res.data[0]

    def my_feedback(self) -> list[dict]:
        res = self._run(
            lambda: self.sb.table("feedback")
            .select(self.FEEDBACK_COLUMNS)
            .eq("user_id", self.user_id)
            .order("created_at", desc=True)
            .limit(100)
            .execute()
        )
        return res.data

    # Replies -----------------------------------------------------------------

    def replies(self, memo_id: int) -> list[dict]:
        res = self._run(
            lambda: self.sb.table("replies")
            .select("*, author:profiles!user_id(nickname,avatar_url)")
            .eq("memo_id", memo_id)
            .order("created_at")
            .execute()
        )
        return res.data

    def add_reply(self, memo_id: int, body: str, parent_id: int | None = None) -> dict:
        row = {"memo_id": memo_id, "body": body, "parent_id": parent_id}
        res = self._run(lambda: self.sb.table("replies").insert(row).execute())
        return res.data[0]

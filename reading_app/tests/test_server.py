import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.app import create_app  # noqa: E402


@pytest.fixture
def client():
    with TestClient(create_app(":memory:")) as c:
        yield c


def signup(client, username, nickname=None):
    res = client.post(
        "/signup",
        json={"username": username, "password": "password123", "nickname": nickname or username},
    )
    assert res.status_code == 201, res.text
    token = res.json()["token"]
    return {"Authorization": f"Bearer {token}"}, res.json()["user"]


def add_book(client, headers, title="데미안", total_pages=240):
    res = client.post("/books", json={"title": title, "author": "헤르만 헤세", "total_pages": total_pages}, headers=headers)
    assert res.status_code == 201, res.text
    return res.json()


def connect_friends(client, a_headers, b_headers):
    code = client.post("/invites", headers=a_headers).json()["code"]
    res = client.post(f"/invites/{code}/accept", headers=b_headers)
    assert res.status_code == 200, res.text


# Accounts ------------------------------------------------------------


def test_signup_login_and_me(client):
    headers, user = signup(client, "reader_one", "독서가")
    assert user["nickname"] == "독서가"
    assert client.get("/me", headers=headers).json()["username"] == "reader_one"

    res = client.post("/login", json={"username": "reader_one", "password": "password123"})
    assert res.status_code == 200
    assert "token" in res.json()


def test_wrong_password_is_rejected(client):
    signup(client, "reader_one")
    res = client.post("/login", json={"username": "reader_one", "password": "wrong-password"})
    assert res.status_code == 401


def test_duplicate_username_is_rejected(client):
    signup(client, "reader_one")
    res = client.post("/signup", json={"username": "reader_one", "password": "password123", "nickname": "x"})
    assert res.status_code == 409


def test_short_password_and_bad_username_are_rejected(client):
    res = client.post("/signup", json={"username": "ok_name", "password": "short", "nickname": "x"})
    assert res.status_code == 422
    res = client.post("/signup", json={"username": "bad name!", "password": "password123", "nickname": "x"})
    assert res.status_code == 422


def test_endpoints_require_login(client):
    assert client.get("/me").status_code == 401
    assert client.get("/books").status_code == 401
    assert client.get("/feed", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_update_nickname(client):
    headers, _ = signup(client, "reader_one", "처음")
    res = client.patch("/me", json={"nickname": "새이름"}, headers=headers)
    assert res.json()["nickname"] == "새이름"


def test_summary_counts(client):
    headers, _ = signup(client, "reader_one")
    book = add_book(client, headers)
    client.post(f"/books/{book['id']}/memos", json={"page": 1, "body": "감상"}, headers=headers)
    summary = client.get("/me/summary", headers=headers).json()
    assert summary["books"] == 1
    assert summary["memos"] == 1
    assert summary["replies"] == 0


# Memos and visibility ----------------------------------------------------


def test_memo_page_must_be_inside_book(client):
    headers, _ = signup(client, "reader_one")
    book = add_book(client, headers, total_pages=240)
    res = client.post(f"/books/{book['id']}/memos", json={"page": 241, "body": "감상"}, headers=headers)
    assert res.status_code == 422


def test_memo_quote_is_limited(client):
    headers, _ = signup(client, "reader_one")
    book = add_book(client, headers)
    res = client.post(
        f"/books/{book['id']}/memos",
        json={"page": 1, "quote": "가" * 301, "body": "감상"},
        headers=headers,
    )
    assert res.status_code == 422


def test_strangers_cannot_see_memos(client):
    a, _ = signup(client, "reader_a")
    b, _ = signup(client, "reader_b")
    book = add_book(client, a)
    memo = client.post(f"/books/{book['id']}/memos", json={"page": 3, "body": "비밀 아님"}, headers=a).json()

    assert client.get("/feed", headers=b).json() == []
    assert client.get(f"/memos/{memo['id']}/replies", headers=b).status_code == 404
    assert client.post(f"/memos/{memo['id']}/replies", json={"body": "몰래"}, headers=b).status_code == 404


def test_friends_see_each_others_memos_in_feed(client):
    a, _ = signup(client, "reader_a")
    b, _ = signup(client, "reader_b")
    connect_friends(client, a, b)

    book = add_book(client, a)
    client.post(f"/books/{book['id']}/memos", json={"page": 5, "quote": "인용", "body": "A의 감상"}, headers=a)

    feed = client.get("/feed", headers=b).json()
    assert len(feed) == 1
    assert feed[0]["body"] == "A의 감상"
    assert feed[0]["author_nickname"] == "reader_a"
    assert feed[0]["book_title"] == "데미안"


def test_book_memos_include_only_me_and_friends(client):
    a, _ = signup(client, "reader_a")
    b, _ = signup(client, "reader_b")
    c, _ = signup(client, "reader_c")
    connect_friends(client, a, b)

    book_a = add_book(client, a)
    client.post(f"/books/{book_a['id']}/memos", json={"page": 1, "body": "A"}, headers=a)
    book_c = add_book(client, c)
    client.post(f"/books/{book_c['id']}/memos", json={"page": 1, "body": "C"}, headers=c)

    # B sees A's memo (A is a friend) but not C's memo (C is a stranger).
    feed_b = client.get("/feed", headers=b).json()
    assert [m["body"] for m in feed_b] == ["A"]

    # The same holds for a single book's memo list.
    assert client.get(f"/books/{book_a['id']}/memos", headers=b).json()[0]["body"] == "A"
    assert client.get(f"/books/{book_c['id']}/memos", headers=b).json() == []


def test_cannot_post_memo_to_someone_elses_book(client):
    a, _ = signup(client, "reader_a")
    b, _ = signup(client, "reader_b")
    book = add_book(client, a)
    res = client.post(f"/books/{book['id']}/memos", json={"page": 1, "body": "가로채기"}, headers=b)
    assert res.status_code == 404


# Replies -----------------------------------------------------------------


def test_friend_can_reply_and_replies_are_listed(client):
    a, _ = signup(client, "reader_a")
    b, _ = signup(client, "reader_b")
    connect_friends(client, a, b)
    book = add_book(client, a)
    memo = client.post(f"/books/{book['id']}/memos", json={"page": 1, "body": "감상"}, headers=a).json()

    res = client.post(f"/memos/{memo['id']}/replies", json={"body": "좋아요"}, headers=b)
    assert res.status_code == 201
    replies = client.get(f"/memos/{memo['id']}/replies", headers=a).json()
    assert [r["body"] for r in replies] == ["좋아요"]
    assert replies[0]["author_id"] == res.json()["author_id"]


def test_reply_body_is_required(client):
    a, _ = signup(client, "reader_a")
    book = add_book(client, a)
    memo = client.post(f"/books/{book['id']}/memos", json={"page": 1, "body": "감상"}, headers=a).json()
    res = client.post(f"/memos/{memo['id']}/replies", json={"body": ""}, headers=a)
    assert res.status_code == 422


def test_only_one_level_of_replies_exists(client):
    # There is no endpoint for replying to a reply.
    paths = {route.path for route in client.app.routes}
    assert "/memos/{memo_id}/replies" in paths
    assert not any("replies/{" in p for p in paths)


# Invites and friends -------------------------------------------------------


def test_invite_creates_friendship_both_ways(client):
    a, _ = signup(client, "reader_a")
    b, _ = signup(client, "reader_b")
    connect_friends(client, a, b)
    assert [f["username"] for f in client.get("/friends", headers=a).json()] == ["reader_b"]
    assert [f["username"] for f in client.get("/friends", headers=b).json()] == ["reader_a"]


def test_invite_can_be_used_only_once(client):
    a, _ = signup(client, "reader_a")
    b, _ = signup(client, "reader_b")
    c, _ = signup(client, "reader_c")
    code = client.post("/invites", headers=a).json()["code"]
    assert client.post(f"/invites/{code}/accept", headers=b).status_code == 200
    assert client.post(f"/invites/{code}/accept", headers=c).status_code == 409


def test_cannot_accept_own_invite(client):
    a, _ = signup(client, "reader_a")
    code = client.post("/invites", headers=a).json()["code"]
    assert client.post(f"/invites/{code}/accept", headers=a).status_code == 400


def test_unknown_invite_code(client):
    a, _ = signup(client, "reader_a")
    assert client.post("/invites/does-not-exist/accept", headers=a).status_code == 404


def test_expired_invite_is_rejected(tmp_path):
    import sqlite3
    from datetime import datetime, timedelta, timezone

    db = tmp_path / "test.db"
    with TestClient(create_app(db)) as client:
        a, _ = signup(client, "reader_a")
        b, _ = signup(client, "reader_b")
        code = client.post("/invites", headers=a).json()["code"]

        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="seconds")
        conn = sqlite3.connect(db)
        conn.execute("UPDATE invites SET expires_at = ? WHERE code = ?", (past, code))
        conn.commit()
        conn.close()

        assert client.post(f"/invites/{code}/accept", headers=b).status_code == 410

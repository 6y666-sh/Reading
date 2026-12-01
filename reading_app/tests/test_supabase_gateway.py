import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import api_client  # noqa: E402
from api_client import ApiClient, ApiError, _translate  # noqa: E402


class Fake(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@pytest.mark.parametrize(
    "message, status",
    [
        ("Invalid login credentials", 400),
        ("User already registered", 400),
        ("JWT expired", 401),
        ("초대 코드를 찾을 수 없습니다.", 400),
    ],
)
def test_library_errors_become_readable_status(message, status):
    assert _translate(Fake(message)).status == status


def test_invalid_login_has_korean_message():
    assert "맞지 않습니다" in _translate(Fake("Invalid login credentials")).message


def test_connection_problem_is_status_zero():
    assert _translate(ConnectionError("boom")).status == 0


def test_missing_config_gives_clear_message(monkeypatch):
    import book_search

    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_ANON_KEY", raising=False)
    # Simulate no .env and no bundled public config.
    monkeypatch.setattr(book_search, "load_env_value", lambda name: "")
    with pytest.raises(ApiError) as info:
        ApiClient()
    assert "SUPABASE_URL" in info.value.message


def test_client_builds_with_explicit_config():
    client = ApiClient(url="https://example.supabase.co", key="anon-test-key")
    assert client.user_id is None


def test_restore_without_saved_session_returns_false(monkeypatch, tmp_path):
    monkeypatch.setattr(api_client, "SESSION_FILE", tmp_path / "missing.json")
    client = ApiClient(url="https://example.supabase.co", key="anon-test-key")
    assert client.restore_session() is False


def test_clear_session_is_safe_when_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(api_client, "SESSION_FILE", tmp_path / "missing.json")
    ApiClient.clear_session()  # must not raise


def test_cover_upload_rejects_other_file_types(tmp_path):
    gif = tmp_path / "cover.gif"
    gif.write_bytes(b"GIF89a")
    client = ApiClient(url="https://example.supabase.co", key="anon-test-key")
    with pytest.raises(ApiError) as info:
        client.upload_group_cover(1, str(gif))
    assert "JPG, PNG, WEBP" in info.value.message


def test_cover_upload_rejects_files_over_2mb(tmp_path):
    big = tmp_path / "big.jpg"
    big.write_bytes(b"0" * (2 * 1024 * 1024 + 1))
    client = ApiClient(url="https://example.supabase.co", key="anon-test-key")
    with pytest.raises(ApiError) as info:
        client.upload_group_cover(1, str(big))
    assert "2MB" in info.value.message

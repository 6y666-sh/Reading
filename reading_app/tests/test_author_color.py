import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import main  # noqa: E402


@pytest.fixture(autouse=True)
def clean_colors():
    main.MEMBER_COLORS.clear()
    yield
    main.MEMBER_COLORS.clear()


def test_automatic_color_is_stable_and_from_the_palette():
    assert main.author_color("user-a") == main.author_color("user-a")
    assert main.author_color("user-a") in main.AUTHOR_COLORS


def test_missing_user_gets_the_first_color():
    assert main.author_color(None) == main.AUTHOR_COLORS[0]


def test_chosen_color_wins_over_automatic_color():
    main.MEMBER_COLORS["user-a"] = "#123456"
    assert main.author_color("user-a") == "#123456"


def test_other_members_keep_their_automatic_color():
    main.MEMBER_COLORS["user-a"] = "#123456"
    assert main.author_color("user-b") == main.hash_color("user-b")

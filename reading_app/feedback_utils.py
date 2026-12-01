"""Small helpers for the 문의하기 screens: what gets attached to a message and how its status reads."""

from __future__ import annotations

import platform

from classifier.taxonomy import AREA_KO, TYPE_KO

APP_VERSION = "0.1"
MAX_BODY = 2000
DEVICE_NAMES = {"Darwin": "macOS", "Windows": "Windows", "Linux": "Linux"}


def device_name() -> str:
    """Only the kind of computer (e.g. macOS): no version numbers, user name, or machine name."""
    return DEVICE_NAMES.get(platform.system(), "기타")


def build_meta(screen: str) -> str:
    """Context that travels with the message so the user does not have to type it."""
    return f"화면: {screen} | 기기: {device_name()} | 앱 버전: {APP_VERSION}"


def status_text(row: dict) -> tuple[str, str]:
    """(label, kind) for a message. kind is "wait", "info", or "done" and picks the chip color.

    Internal details (severity, errors) are never shown to the person who sent it."""
    status = row.get("status")
    if status == "received":
        return "접수됐어요", "wait"
    if status == "classified":
        if row.get("answerable") is False:
            return "내용을 조금 더 알려 주세요", "info"
        return f"{TYPE_KO.get(row.get('type'), '기타')}로 확인했어요", "done"
    return "확인 중이에요", "wait"  # failed or unknown: a person will look at it


def reply_heading(row: dict) -> str | None:
    """The title above the suggested reply, or None when there is nothing to show."""
    if row.get("status") != "classified" or not row.get("suggested_reply"):
        return None
    return "추가로 알려 주세요" if row.get("answerable") is False else "안내"


def area_text(row: dict) -> str | None:
    area = row.get("area")
    return AREA_KO.get(area) if area and row.get("status") == "classified" and row.get("answerable") is not False else None


def follow_up_text(row: dict) -> str:
    """Prefill for "add more details": the earlier message, then a marker for the new part."""
    return f"{row['body']}\n\n(추가로 알려 드려요)\n"


def clean_body(text: str | None) -> tuple[str | None, str | None]:
    """(body, None) when it can be sent, otherwise (None, a message for the person)."""
    body = (text or "").strip()
    if not body:
        return None, "보낼 내용을 적어 주세요."
    if len(body) > MAX_BODY:
        return None, f"내용은 {MAX_BODY}자까지 보낼 수 있어요. ({len(body)}자)"
    return body, None

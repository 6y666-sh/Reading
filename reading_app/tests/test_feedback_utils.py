import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import feedback_utils as fu  # noqa: E402


def test_meta_has_screen_device_and_version_but_no_personal_details(monkeypatch):
    monkeypatch.setattr(fu.platform, "system", lambda: "Darwin")
    meta = fu.build_meta("마이")
    assert meta == f"화면: 마이 | 기기: macOS | 앱 버전: {fu.APP_VERSION}"
    assert len(meta) <= 300


def test_unknown_systems_are_reported_generically(monkeypatch):
    monkeypatch.setattr(fu.platform, "system", lambda: "Plan9")
    assert fu.device_name() == "기타"


def test_status_text_for_each_stage():
    assert fu.status_text({"status": "received"}) == ("접수됐어요", "wait")
    assert fu.status_text({"status": "failed"}) == ("확인 중이에요", "wait")
    assert fu.status_text({"status": "classified", "type": "bug", "answerable": True}) == ("버그 제보로 확인했어요", "done")
    assert fu.status_text({"status": "classified", "type": "report", "answerable": True})[0] == "신고로 확인했어요"
    assert fu.status_text({"status": "classified", "type": "other", "answerable": False}) == ("내용을 조금 더 알려 주세요", "info")


def test_status_text_never_leaks_internal_fields():
    label, _ = fu.status_text({"status": "classified", "type": "bug", "answerable": True, "severity": 5, "classify_error": "boom"})
    assert "5" not in label and "boom" not in label


def test_reply_heading_depends_on_whether_it_is_an_answer_or_a_question():
    answer = {"status": "classified", "answerable": True, "suggested_reply": "2MB 이하로 올려 주세요."}
    question = {"status": "classified", "answerable": False, "suggested_reply": "어떤 화면인가요?"}
    assert fu.reply_heading(answer) == "안내"
    assert fu.reply_heading(question) == "추가로 알려 주세요"
    assert fu.reply_heading({"status": "classified", "answerable": True, "suggested_reply": None}) is None
    assert fu.reply_heading({"status": "received", "suggested_reply": "x"}) is None


def test_area_is_shown_only_for_classified_answerable_messages():
    assert fu.area_text({"status": "classified", "answerable": True, "area": "photo"}) == "사진 업로드"
    assert fu.area_text({"status": "classified", "answerable": False, "area": "other"}) is None
    assert fu.area_text({"status": "received", "area": "photo"}) is None


def test_follow_up_keeps_the_original_text():
    text = fu.follow_up_text({"body": "안 돼요"})
    assert text.startswith("안 돼요") and "추가로 알려 드려요" in text


def test_clean_body_checks_empty_and_too_long():
    assert fu.clean_body("  안녕  ") == ("안녕", None)
    assert fu.clean_body("   ")[0] is None and "적어" in fu.clean_body("   ")[1]
    body, error = fu.clean_body("가" * (fu.MAX_BODY + 1))
    assert body is None and str(fu.MAX_BODY) in error
    assert fu.clean_body("가" * fu.MAX_BODY)[0] is not None
    assert fu.clean_body(None)[0] is None

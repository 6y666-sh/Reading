import re
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from admin import app as admin  # noqa: E402
from classifier.llm import FakeLLM  # noqa: E402


class MemoryStore:
    def __init__(self, rows):
        self.rows = {r["id"]: {"status": "received", "meta": "", **r} for r in rows}

    def fetch_all(self, limit):
        return list(self.rows.values())[:limit]

    def fetch_pending(self, limit, retry_failed=False):
        wanted = {"received", "failed"} if retry_failed else {"received"}
        return [r for r in self.rows.values() if r["status"] in wanted][:limit]

    def save(self, item_id, update, retry_failed=False):
        wanted = {"received", "failed"} if retry_failed else {"received"}
        row = self.rows[item_id]
        if row["status"] not in wanted:
            return False
        row.update(update)
        return True


def row(id_, **extra):
    return {"id": id_, "body": f"문의 {id_}", "status": "received", "created_at": f"2026-11-24T1{id_}:00:00+00:00", **extra}


ROWS = [
    row(1),
    row(2, status="classified", type="bug", area="photo", severity=5, answerable=True, summary="사진 업로드 실패"),
    row(3, status="classified", type="question", area="other", severity=1, answerable=False, summary="정보 부족"),
    row(4, status="failed", classify_error="timeout"),
    row(5, status="classified", type="suggestion", area="library", severity=2, answerable=True),
]


def client(rows=ROWS, **kwargs):
    store = MemoryStore([dict(r) for r in rows])
    app = admin.create_app(store=store, llm_factory=lambda: FakeLLM(model="fake"), allowed_hosts={"testserver"}, **kwargs)
    return TestClient(app), store


def token_of(c):
    return re.search(r'const TOKEN = "([^"]+)"', c.get("/").text).group(1)


# pure helpers ----------------------------------------------------------------------------------------


def test_groups_cover_every_state():
    groups = [admin.row_group(r) for r in ROWS]
    assert groups == ["new", "urgent", "needs_info", "failed", "done"]


def test_severity_4_is_urgent_but_unanswerable_goes_to_needs_info():
    assert admin.row_group({"status": "classified", "severity": 4, "answerable": True}) == "urgent"
    assert admin.row_group({"status": "classified", "severity": 5, "answerable": False}) == "needs_info"


def test_summarize_counts():
    counts = admin.summarize(ROWS)
    assert counts == {"new": 1, "urgent": 1, "needs_info": 1, "failed": 1, "done": 1, "total": 5}


def test_order_puts_new_first_then_urgent_and_newest_within_group():
    ids = [r["id"] for r in admin.ordered(ROWS)]
    assert ids == [1, 2, 3, 4, 5]
    more = ROWS + [row(6, status="classified", severity=1, answerable=True)]
    assert [r["id"] for r in admin.ordered(more)][-2:] == [5, 6]  # done group: severity 2 before severity 1
    same = ROWS + [row(6, status="classified", severity=2, answerable=True)]
    assert [r["id"] for r in admin.ordered(same)][-2:] == [6, 5]  # equal severity: newest first


def test_type_counts_groups_by_kind_and_counts_urgent():
    counts = admin.type_counts(ROWS)
    assert counts["pending"] == {"total": 2, "urgent": 0}  # the new one and the failed one
    assert counts["bug"] == {"total": 1, "urgent": 1}
    assert counts["question"] == {"total": 1, "urgent": 0}  # needs more info, so not urgent
    assert counts["suggestion"]["total"] == 1
    assert counts["report"] == {"total": 0, "urgent": 0} and counts["other"]["total"] == 0
    assert sum(v["total"] for v in counts.values()) == len(ROWS)


def test_unknown_type_value_falls_back_to_pending():
    assert admin.type_key({"status": "classified", "type": "weird"}) == "pending"


def test_overview_includes_type_counts_and_item_type_key():
    c, _ = client()
    data = c.get("/api/overview").json()
    assert data["types"]["bug"]["urgent"] == 1
    assert {i["id"]: i["type"] for i in data["items"]} == {1: "pending", 2: "bug", 3: "question", 4: "pending", 5: "suggestion"}


def test_present_translates_labels_and_never_exposes_user_id():
    shown = admin.present({**ROWS[1], "user_id": "secret-uuid"})
    assert shown["type_ko"] == "버그 제보" and shown["area_ko"] == "사진 업로드"
    assert "user_id" not in shown


# http ------------------------------------------------------------------------------------------------


def test_overview_returns_counts_and_items():
    c, _ = client()
    data = c.get("/api/overview").json()
    assert data["counts"]["new"] == 1 and data["counts"]["urgent"] == 1
    assert [i["id"] for i in data["items"]] == [1, 2, 3, 4, 5]
    assert data["model"] == "claude-haiku-5-5" and data["variant"] == "v17"


def test_foreign_host_is_rejected():
    app = admin.create_app(store=MemoryStore(ROWS), allowed_hosts={"127.0.0.1:8765"})
    assert TestClient(app).get("/api/overview").status_code == 403  # Host: testserver


def test_page_embeds_a_token_and_is_not_cached():
    c, _ = client()
    res = c.get("/")
    assert "__ADMIN_TOKEN__" not in res.text
    assert res.headers["cache-control"] == "no-store"


def test_estimate_counts_waiting_messages_only():
    c, _ = client()
    data = c.get("/api/estimate").json()
    assert data["count"] == 1 and data["limit"] == admin.MAX_PER_CLICK
    assert c.get("/api/estimate?retry_failed=true").json()["count"] == 2


def test_classify_needs_the_token():
    c, store = client()
    res = c.post("/api/classify", json={"confirm": True})
    assert res.status_code == 403
    assert store.rows[1]["status"] == "received"


def test_classify_needs_cost_confirmation():
    c, store = client()
    res = c.post("/api/classify", json={}, headers={"X-Admin-Token": token_of(c)})
    assert res.status_code == 400
    assert store.rows[1]["status"] == "received"


def test_classify_with_token_and_confirmation_saves_results():
    c, store = client()
    res = c.post("/api/classify", json={"confirm": True}, headers={"X-Admin-Token": token_of(c)})
    assert res.status_code == 200
    assert res.json()["processed"] == 1
    assert store.rows[1]["status"] in ("classified", "failed")
    assert store.rows[4]["status"] == "failed"  # not retried unless asked


def test_a_second_run_at_the_same_time_is_refused():
    c, _ = client()
    lock = c.app.state.classify_lock  # held the way a running classification holds it
    assert lock.acquire(blocking=False)
    try:
        res = c.post("/api/classify", json={"confirm": True}, headers={"X-Admin-Token": token_of(c)})
        assert res.status_code == 409
    finally:
        lock.release()


def test_missing_api_key_is_reported_not_crashed():
    store = MemoryStore([dict(r) for r in ROWS])

    def broken():
        raise RuntimeError("ANTHROPIC_API_KEY가 없어요")

    app = admin.create_app(store=store, llm_factory=broken, allowed_hosts={"testserver"})
    c = TestClient(app)
    res = c.post("/api/classify", json={"confirm": True}, headers={"X-Admin-Token": token_of(c)})
    assert res.status_code == 503
    assert "API" in res.json()["detail"]
    assert store.rows[1]["status"] == "received"


def test_missing_service_key_is_reported(monkeypatch):
    monkeypatch.setattr(admin, "load_service_settings", lambda: (_ for _ in ()).throw(RuntimeError("키가 필요해요")))
    c = TestClient(admin.create_app(allowed_hosts={"testserver"}))
    res = c.get("/api/overview")
    assert res.status_code == 503 and "키" in res.json()["detail"]


# dashboard page -------------------------------------------------------------------------------------


def test_page_never_puts_user_text_into_html():
    html = admin.PAGE.read_text(encoding="utf-8")
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html and "document.write" not in html


def test_service_key_never_reaches_the_page():
    c, _ = client()
    text = c.get("/").text.lower()
    assert "service_role" not in text and "secret" not in text


def test_linked_issue_shows_title_status_workaround_and_fixed_version():
    issue = admin.linked_issue("KI-102")
    assert issue["status"] == "수정 예정" and issue["fixed_in"] == "0.2" and issue["workaround"]
    assert admin.linked_issue("KI-001")["fixed_in"] is None
    assert admin.linked_issue(None) is None
    assert admin.linked_issue("KI-999")["title"].startswith("(")


def test_present_reads_missing_info_extracted_facts_and_completeness_from_the_json():
    shown = admin.present({**ROWS[1], "duplicate_of": "KI-001", "classification": {
        "missing_info": ["앱 버전"], "completeness": 1,
        "extracted": {"device": "iPhone", "app_version": "0.1", "steps": ["사진 고르기", "올리기"], "error_message": None},
    }})
    assert shown["missing_info"] == ["앱 버전"] and shown["completeness"] == 1
    assert (shown["device"], shown["app_version"], shown["steps"]) == ("iPhone", "0.1", ["사진 고르기", "올리기"])
    assert shown["issue"]["id"] == "KI-001"


def test_present_works_for_rows_classified_before_the_new_fields():
    shown = admin.present(ROWS[1])  # no classification JSON at all
    assert shown["missing_info"] == [] and shown["completeness"] is None and shown["steps"] == []

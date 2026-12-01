import re
import sys
from datetime import datetime, timezone
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from classifier import taxonomy as t, worker  # noqa: E402
from classifier.llm import Call, FakeLLM  # noqa: E402
from classifier.pipeline import Outcome  # noqa: E402
from classifier.schemas import validate_result  # noqa: E402
from classifier.variants import VARIANTS  # noqa: E402

SQL = Path(__file__).resolve().parent.parent / "supabase" / "add_feedback.sql"
V = VARIANTS["v2_schema"]
NOW = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)


class MemoryStore:
    """The same interface as SupabaseStore, kept in a list."""

    def __init__(self, rows):
        self.rows = {r["id"]: {"status": "received", "meta": "", **r} for r in rows}
        self.saved = []

    def fetch_pending(self, limit, retry_failed=False):
        wanted = {"received", "failed"} if retry_failed else {"received"}
        rows = [r for r in self.rows.values() if r["status"] in wanted]
        return sorted(rows, key=lambda r: r["created_at"])[:limit]

    def save(self, item_id, update, retry_failed=False):
        wanted = {"received", "failed"} if retry_failed else {"received"}
        row = self.rows[item_id]
        if row["status"] not in wanted:
            return False
        row.update(update)
        self.saved.append(item_id)
        return True

    def fetch_classified(self, limit):
        return [r for r in self.rows.values() if r["status"] in ("classified", "failed")][:limit]


def item(id_, body, when="2026-11-24T10:00:00+00:00", **extra):
    return {"id": id_, "body": body, "created_at": when, **extra}


def valid_outcome(**over):
    data = {"answerable": True, "missing_info": [], "type": "bug", "area": "photo", "severity": 3, "summary": "사진 업로드 실패",
            "extracted": dict(t.EMPTY_EXTRACTED), "duplicate_of": "KI-001", "suggested_reply": "2MB 이하로 올려 주세요."}
    data.update(over)
    o = Outcome(variant="v", calls=[Call(model="m", cost_usd=0.002, latency_ms=840.7)])
    o.data, o.json_valid = data, True
    o.parsed, _ = validate_result(data)
    o.schema_valid = True
    return o


# build_update ---------------------------------------------------------------------------------------


def test_successful_outcome_becomes_a_classified_update():
    update = worker.build_update(valid_outcome(), "claude-haiku-5-5", "v7_chain", NOW)
    assert update["status"] == "classified" and update["type"] == "bug" and update["area"] == "photo"
    assert update["severity"] == 3 and update["answerable"] is True and update["duplicate_of"] == "KI-001"
    assert update["suggested_reply"] == "2MB 이하로 올려 주세요." and update["classify_error"] is None
    assert update["model"] == "claude-haiku-5-5" and update["variant"] == "v7_chain"
    assert update["cost_usd"] == 0.002 and update["latency_ms"] == 840 and update["classified_at"] == "2026-11-24T12:00:00+00:00"
    assert update["classification"]["extracted"]["steps"] == []  # the whole answer is kept as JSON


def test_failed_outcome_keeps_the_reason_and_no_classification_fields():
    bad = Outcome(variant="v", error="x" * 500, calls=[Call(model="m", cost_usd=0.001, latency_ms=10)])
    update = worker.build_update(bad, "m", "v", NOW)
    assert update["status"] == "failed" and len(update["classify_error"]) == 300
    assert "type" not in update and "classification" not in update


def test_update_columns_match_the_sql_table_exactly():
    sql = SQL.read_text(encoding="utf-8")
    block = sql.split("-- filled in by the worker:", 1)[1].split("created_at timestamptz not null", 1)[0]
    sql_columns = set(re.findall(r"^\s{2}([a-z_]+) ", block, re.M))
    assert sql_columns | {"status"} == worker.UPDATE_COLUMNS
    for outcome in (valid_outcome(), Outcome(variant="v", error="e")):
        assert set(worker.build_update(outcome, "m", "v", NOW)) <= worker.UPDATE_COLUMNS


def test_a_long_summary_is_cut_to_fit():
    update = worker.build_update(valid_outcome(summary="가" * 900), "m", "v", NOW)
    assert len(update["summary"]) == 500


# process ----------------------------------------------------------------------------------------------


def test_process_classifies_waiting_messages_oldest_first_and_saves_them():
    store = MemoryStore([item(2, "사진이 안 올라가요 업로드 실패", "2026-11-24T11:00:00+00:00"),
                         item(1, "탈퇴는 어떻게 하나요?", "2026-11-24T09:00:00+00:00"),
                         item(3, "이미 처리됨", status="classified")])
    results = worker.process(store, FakeLLM(), V, "fake", limit=10, workers=1)
    assert [r["id"] for r in results] == [1, 2]                      # oldest first, the finished one skipped
    assert store.rows[1]["status"] == "classified" and store.rows[1]["type"] == "question"
    assert store.rows[2]["type"] == "bug" and store.rows[2]["model"] == "fake"
    assert store.rows[3]["status"] == "classified" and 3 not in store.saved


def test_limit_caps_how_many_are_processed():
    store = MemoryStore([item(i, f"감상평이 안 돼요 {i}", f"2026-11-24T0{i}:00:00+00:00") for i in range(1, 6)])
    assert len(worker.process(store, FakeLLM(), V, "fake", limit=2, workers=1)) == 2
    assert len(store.saved) == 2


def test_dry_run_saves_nothing():
    store = MemoryStore([item(1, "사진이 안 올라가요 실패")])
    results = worker.process(store, FakeLLM(), V, "fake", write=False)
    assert results[0]["status"] == "classified" and results[0]["saved"] is False
    assert store.rows[1]["status"] == "received" and store.saved == []


class FailingLLM:
    def call(self, **kwargs):
        return Call(model="m", error="HTTP 500: down")


def test_a_failure_is_recorded_not_raised_and_can_be_retried_later():
    store = MemoryStore([item(1, "사진이 안 올라가요")])
    results = worker.process(store, FailingLLM(), V, "m", workers=1)
    assert results[0]["status"] == "failed" and "500" in results[0]["error"]
    assert store.rows[1]["status"] == "failed"
    assert worker.process(store, FakeLLM(), V, "m", workers=1) == []                   # not picked up again by default
    again = worker.process(store, FakeLLM(), V, "m", retry_failed=True, workers=1)
    assert again[0]["status"] == "classified" and store.rows[1]["status"] == "classified"


def test_an_already_classified_message_is_never_overwritten():
    store = MemoryStore([item(1, "사진이 안 올라가요 실패")])
    store.rows[1]["status"] = "classified"
    store.rows[1]["type"] = "question"
    assert store.save(1, {"status": "classified", "type": "bug"}) is False
    assert store.rows[1]["type"] == "question"


# report -----------------------------------------------------------------------------------------------


def test_queue_puts_the_most_serious_first_and_open_questions_last():
    rows = [
        {"id": 1, "status": "classified", "answerable": True, "type": "suggestion", "area": "memo", "severity": 1, "created_at": "2026-11-24T01"},
        {"id": 2, "status": "classified", "answerable": True, "type": "bug", "area": "memo", "severity": 5, "created_at": "2026-11-24T03"},
        {"id": 3, "status": "classified", "answerable": False, "type": "other", "area": "other", "severity": 1, "created_at": "2026-11-24T00"},
        {"id": 4, "status": "failed", "classify_error": "boom", "created_at": "2026-11-24T02"},
        {"id": 5, "status": "classified", "answerable": True, "type": "report", "area": "memo", "severity": 4, "created_at": "2026-11-24T04"},
        {"id": 6, "status": "classified", "answerable": True, "type": "bug", "area": "calendar", "severity": 4, "created_at": "2026-11-24T02"},
    ]
    queue = worker.build_queue([dict(r, body="b") for r in rows])
    assert [q["id"] for q in queue] == [2, 6, 5, 1, 3, 4]          # severity desc, ties oldest first
    assert [q["group"] for q in queue] == ["처리 대기"] * 4 + ["추가 정보 필요", "분류 실패"]
    assert queue[0]["type"] == "버그 제보" and queue[1]["area"] == "달력"


def test_export_writes_csv(tmp_path):
    queue = worker.build_queue([{"id": 1, "status": "classified", "answerable": True, "type": "bug", "area": "memo",
                                 "severity": 3, "summary": "요약", "created_at": "2026-11-24T01", "body": "본문"}])
    worker.export_queue(tmp_path / "q.csv", queue)
    text = (tmp_path / "q.csv").read_text(encoding="utf-8-sig")
    assert "버그 제보" in text and "요약" in text


# CLI --------------------------------------------------------------------------------------------------


def test_cli_asks_for_model_and_variant_instead_of_guessing(capsys):
    assert worker.main(["--limit", "1"], store=MemoryStore([])) == 1
    assert "--model" in capsys.readouterr().out


def test_cli_does_not_spend_money_without_yes(capsys):
    store = MemoryStore([item(1, "사진이 안 올라가요")])
    code = worker.main(["--model", "claude-haiku-5-5", "--variant", "v2"], store=store)
    assert code == 2 and "--yes" in capsys.readouterr().out and store.saved == []


def test_cli_dry_run_prints_results_without_saving(capsys):
    store = MemoryStore([item(1, "사진이 안 올라가요 실패했어요")])
    assert worker.main(["--model", "m", "--variant", "v2", "--dry-run"], store=store) == 0
    out = capsys.readouterr().out
    assert "버그 제보" in out and "저장하지 않음" in out and store.saved == []


def test_cli_report_lists_the_queue(capsys):
    store = MemoryStore([item(1, "x")])
    store.rows[1].update(status="classified", answerable=True, type="bug", area="photo", severity=4, summary="사진 문제")
    assert worker.main(["--report"], store=store) == 0
    assert "사진 문제" in capsys.readouterr().out


def test_cli_explains_missing_service_settings(monkeypatch, capsys):
    monkeypatch.setattr(worker, "_setting", lambda *names: "")
    assert worker.main(["--report"]) == 1
    message = capsys.readouterr().out
    assert "SUPABASE_SERVICE_ROLE_KEY" in message and "앱이나 채팅에는" in message


def test_the_app_never_reads_the_service_key():
    import api_client

    source = Path(api_client.__file__).read_text(encoding="utf-8")
    assert "SERVICE_ROLE" not in source and "SECRET_KEY" not in source

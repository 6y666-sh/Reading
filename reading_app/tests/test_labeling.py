import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from classifier import evaluate as ev, labeling, taxonomy as t  # noqa: E402

U = "(unanswerable)"


def page_json(html: str) -> dict:
    return json.loads(re.search(r"const DATA = (\{.*?\});\n", html, re.S).group(1))


def test_source_has_60_unique_items_balanced_and_not_in_other_sets():
    items = labeling.load_source()
    assert len(items) == 60 and len({i["id"] for i in items}) == 60
    assert sum(i["split"] == "dev" for i in items) == 30
    other = {r["text"] for name in ("main", "hard") for r in ev.load_dataset(ev.DATASETS[name])}
    assert not other & {i["text"] for i in items}


def test_drafts_use_valid_values():
    issues = {"KI-001", "KI-002", "KI-003", "KI-004", "KI-005", "KI-101", "KI-102", "KI-103"}
    for i in labeling.load_source():
        d = i["draft"]
        assert d["label"] in t.TYPES + [U], i["id"]
        if d["label"] != U:
            assert d["area"] in t.AREAS and d["severity"] in t.SEVERITIES, i["id"]
            assert (d["completeness"] != "") == (d["label"] == "bug"), i["id"]
            assert bool(d["report_reason"]) == (d["label"] == "report"), i["id"]
        assert d["duplicate_of"] in issues | {""}, i["id"]


def test_page_shows_messages_but_never_the_draft_or_tags(tmp_path):
    page = labeling.build(page=tmp_path / "p.html")
    html = page.read_text(encoding="utf-8")
    data = page_json(html)
    assert len(data["items"]) == 60
    assert all(set(item) == {"id", "meta", "text"} for item in data["items"])
    assert "draft" not in html and "fixed_regression" not in html and "self_correction" not in html
    assert data["features"] and "issues" not in data


def test_script_json_cannot_close_the_script_element():
    text = labeling.script_json({"text": "</script><script>alert(1)</script> <!-- x"})
    assert "</" not in text and "<!--" not in text
    assert json.loads(text)["text"] == "</script><script>alert(1)</script> <!-- x"


def test_page_never_renders_user_text_as_html():
    html = labeling.TEMPLATE.read_text(encoding="utf-8")
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html and "document.write" not in html


ITEMS = None


def items():
    global ITEMS
    ITEMS = ITEMS or labeling.load_source()
    return ITEMS


def test_page_asks_only_for_the_type():
    html = labeling.TEMPLATE.read_text(encoding="utf-8")
    assert 'id="choices"' in html
    for gone in ("data-key=\"area\"", "data-key=\"severity\"", "appVersion", "completeness"):
        assert gone not in html


def test_same_type_as_the_draft_keeps_every_draft_field():
    row = labeling.merge_with_draft("bug", items()[1]["draft"])  # x02: draft bug / calendar / 2 / KI-102 / 0.2
    assert row == {"gold_answerable": "1", "gold_type": "bug", "gold_area": "calendar", "gold_severity": "2",
                   "gold_report_reason": "", "gold_duplicate_of": "KI-102", "gold_completeness": "2", "gold_app_version": "0.2"}


def test_a_different_type_drops_the_fields_that_depend_on_the_type():
    x06 = next(i for i in items() if i["id"] == "x06")  # draft: question / memo / 1
    row = labeling.merge_with_draft("bug", x06["draft"])
    assert row["gold_type"] == "bug" and row["gold_area"] == "memo"
    assert row["gold_severity"] == "" and row["gold_completeness"] == ""  # not graded for this message


def test_unanswerable_keeps_only_the_app_version():
    x21 = next(i for i in items() if i["id"] == "x21")  # draft bug, app version 0.2 in the screen info
    row = labeling.merge_with_draft(U, x21["draft"])
    assert row["gold_answerable"] == "0" and row["gold_type"] == row["gold_area"] == row["gold_severity"] == ""
    assert row["gold_app_version"] == "0.2"


def test_answerable_choice_on_a_draft_that_said_unanswerable_has_no_area_or_severity():
    x05 = next(i for i in items() if i["id"] == "x05")  # draft: not enough information
    row = labeling.merge_with_draft("bug", x05["draft"])
    assert row["gold_area"] == "" and row["gold_severity"] == "" and row["gold_completeness"] == ""


def test_import_skips_unanswered_and_dont_know_and_rejects_unknown_values():
    export = [{"id": "x02", "label": "bug"}, {"id": "x05", "label": U}, {"id": "x01", "label": "skip"}, {"id": "x03", "label": ""}]
    rows, left_out = labeling.to_eval_rows(export, items())
    assert [r["id"] for r in rows] == ["x02", "x05"]
    assert left_out == ["x01: 모르겠음(뺌)", "x03: 고르지 않음"]
    assert rows[0]["split"] == "test" and "fixed_regression" in rows[0]["tags"]
    with pytest.raises(labeling.LabelError):
        labeling.to_eval_rows([{"id": "x02", "label": "weird"}], items())
    with pytest.raises(labeling.LabelError):
        labeling.to_eval_rows([{"id": "zzz", "label": "bug"}], items())


def test_agreement_lists_the_messages_where_the_type_differs():
    rows, _ = labeling.to_eval_rows([{"id": "x02", "label": "bug"}, {"id": "x06", "label": "bug"}], items())
    agree = labeling.agreement(rows, items())
    assert agree["label"] == 0.5 and len(agree["differ"]) == 1 and agree["differ"][0].startswith("x06")


def test_import_end_to_end_writes_a_dataset_the_evaluator_can_read(tmp_path):
    export = tmp_path / "labels_hard2.csv"
    export.write_text("\ufeffid,label\r\nx22,bug\r\nx31,(unanswerable)\r\nx06,bug\r\n", encoding="utf-8")
    out = tmp_path / "eval_hard2.csv"
    rows, left_out, agree = labeling.import_labels(export, output=out)
    assert len(rows) == 3 and not left_out and agree["label"] == pytest.approx(2 / 3)
    loaded = ev.load_dataset(out)
    assert [r["id"] for r in loaded] == ["x22", "x31", "x06"]
    assert ev.main(["--dry-run", "--variants", "v15", "--split", "all", "--out", str(tmp_path / "run")]) == 0


def test_fields_without_gold_are_not_graded():
    from classifier.llm import Call
    from classifier.pipeline import Outcome
    from classifier.schemas import validate_result

    data = {"answerable": True, "missing_info": [], "type": "bug", "area": "memo", "severity": 3, "summary": "s",
            "extracted": dict(t.EMPTY_EXTRACTED), "duplicate_of": None, "suggested_reply": None}
    o = Outcome(variant="v", calls=[Call(model="m", cost_usd=0.0, latency_ms=1.0)])
    o.data, o.json_valid = data, True
    o.parsed, _ = validate_result(data)
    o.schema_valid = True
    base = {"split": "dev", "meta": "", "text": "t", "gold_answerable": "1", "gold_type": "bug", "gold_report_reason": "",
            "gold_duplicate_of": "", "tags": ""}
    rows = [ev.Result({**base, "id": "a", "gold_area": "memo", "gold_severity": "3"}, o),
            ev.Result({**base, "id": "b", "gold_area": "", "gold_severity": ""}, o)]   # type only
    m = ev.score(rows)
    assert m["area_acc"] == 1.0 and m["severity_exact"] == 1.0 and m["label_acc"] == 1.0


def test_app_version_accuracy_only_on_sets_that_label_it():
    from classifier.llm import Call
    from classifier.pipeline import Outcome
    from classifier.schemas import validate_result

    def out(version):
        data = {"answerable": True, "missing_info": [], "type": "bug", "area": "memo", "severity": 3, "summary": "s",
                "extracted": {**t.EMPTY_EXTRACTED, "app_version": version}, "duplicate_of": None, "suggested_reply": None,
                "completeness": 2}
        o = Outcome(variant="v", calls=[Call(model="m", cost_usd=0.0, latency_ms=1.0)])
        o.data, o.json_valid = data, True
        o.parsed, _ = validate_result(data)
        o.schema_valid = True
        return o

    base = {"split": "dev", "meta": "", "text": "t", "gold_answerable": "1", "gold_type": "bug", "gold_area": "memo",
            "gold_severity": "3", "gold_report_reason": "", "gold_duplicate_of": "", "gold_completeness": "2", "tags": ""}
    labeled = [ev.Result({**base, "id": "a", "gold_app_version": "0.2"}, out("0.2")),
               ev.Result({**base, "id": "b", "gold_app_version": ""}, out("0.1")),     # invented a version
               ev.Result({**base, "id": "c", "gold_app_version": ""}, out(None))]
    assert ev.score(labeled)["app_version_acc"] == pytest.approx(2 / 3)
    unlabeled = [ev.Result({**base, "id": "a"}, out("0.2"))]
    assert ev.score(unlabeled)["app_version_acc"] is None


def test_evaluate_explains_when_hard2_is_not_labeled_yet(monkeypatch, tmp_path, capsys):
    monkeypatch.setitem(ev.DATASETS, "hard2", tmp_path / "missing.csv")
    assert ev.main(["--dry-run", "--dataset", "hard2", "--variants", "v15"]) == 1
    assert "라벨링" in capsys.readouterr().out


def test_real_pattern_items_record_where_their_pattern_came_from():
    import importlib.util

    spec = importlib.util.spec_from_file_location("hard2_source", labeling.SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    real = [i for i in labeling.load_source() if "real_pattern" in i["tags"]]
    assert len(real) == 20 and {i["id"] for i in real} == set(module.SOURCES)


def test_markup_in_a_message_is_shown_as_text_not_html(tmp_path):
    html = labeling.build(page=tmp_path / "p.html").read_text(encoding="utf-8")
    assert "<br>" not in html.split("const DATA = ", 1)[1].split(";\n", 1)[0]   # escaped inside the data
    assert any("<br>" in item["text"] for item in page_json(html)["items"])     # but the text itself is intact


# Review of disagreements ---------------------------------------------------------------------------


def review_rows():
    rows, _ = labeling.to_eval_rows([{"id": "x02", "label": "bug"}, {"id": "x15", "label": "bug"},
                                     {"id": "x05", "label": "bug"}, {"id": "x27", "label": "report"}], items())
    return rows


def test_disagreements_list_only_differing_rows_with_a_reason():
    todo = labeling.disagreements(review_rows(), items(), {"x15": "규칙이라 문의"})
    assert [t_["id"] for t_ in todo] == ["x15", "x05", "x27"]          # x02 agrees with the draft
    x15, x05 = todo[0], todo[1]
    assert (x15["mine"], x15["draft"], x15["reason"]) == ("bug", "question", "규칙이라 문의")
    assert x05["draft"] == U and x05["reason"] == labeling.GENERAL_RULES[U]  # no reason of its own


def test_every_current_disagreement_has_its_own_reason():
    module = labeling._source_module()
    assert set(module.DRAFT_REASONS) <= {i["id"] for i in items()}


def test_apply_review_keep_draft_and_both():
    rows, counts = labeling.apply_review(review_rows(), {"x15": "draft", "x05": "both", "x27": "keep"}, items())
    by = {r["id"]: r for r in rows}
    assert by["x15"]["gold_type"] == "question" and by["x15"]["gold_severity"] == "1"   # draft with all its fields
    assert by["x05"]["gold_type"] == "bug" and by["x05"]["alt_labels"] == U            # mine stays, draft allowed
    assert by["x27"]["gold_type"] == "report" and by["x27"]["note"] == "검토: 내 답 유지"
    assert counts == {"draft": 1, "both": 1, "keep": 1, "undecided": 1}
    assert ev._gold(by["x05"])["labels"] == {"bug", U}


def test_draft_to_unanswerable_clears_the_answer_fields():
    rows, _ = labeling.apply_review(review_rows(), {"x05": "draft"}, items())
    x05 = next(r for r in rows if r["id"] == "x05")
    assert x05["gold_answerable"] == "0" and x05["gold_type"] == "" and x05["gold_severity"] == ""


def test_unknown_decision_is_rejected():
    with pytest.raises(labeling.LabelError):
        labeling.apply_review(review_rows(), {"x15": "maybe"}, items())


def test_review_page_and_import_round_trip(tmp_path):
    rows_path = tmp_path / "eval_hard2.csv"
    labeling.write_rows(review_rows(), rows_path)
    page, n = labeling.build_review(page=tmp_path / "review.html", rows_path=rows_path)
    data = page_json(page.read_text(encoding="utf-8"))
    assert n == 3 and [i["id"] for i in data["items"]] == ["x15", "x05", "x27"]
    assert all(i["reason"] for i in data["items"])
    review = tmp_path / "review_hard2.csv"
    review.write_text("﻿id,decision\r\nx15,draft\r\nx05,both\r\nx27,\r\n", encoding="utf-8")
    counts, agree = labeling.import_review(review, rows_path=rows_path)
    assert counts["draft"] == 1 and counts["both"] == 1
    assert agree["label"] == 0.5     # x02 and x15 now match the draft
    with pytest.raises(labeling.LabelError):
        bad = tmp_path / "bad.csv"
        bad.write_text("id,decision\nzzz,keep\n", encoding="utf-8")
        labeling.import_review(bad, rows_path=rows_path)


def test_review_page_never_renders_text_as_html():
    html = labeling.REVIEW_TEMPLATE.read_text(encoding="utf-8")
    assert "innerHTML" not in html and "insertAdjacentHTML" not in html and "document.write" not in html

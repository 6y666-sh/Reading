import csv
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from classifier import evaluate as ev, taxonomy as t  # noqa: E402
from classifier.llm import Call  # noqa: E402
from classifier.pipeline import Outcome  # noqa: E402
from classifier.schemas import validate_result  # noqa: E402


def row(id_, answerable=1, type_="", area="", sev="", reason="", dup="", tags=""):
    return {"id": id_, "split": "dev", "meta": "", "text": f"글 {id_}", "gold_answerable": str(answerable),
            "gold_type": type_, "gold_area": area, "gold_severity": str(sev), "gold_report_reason": reason,
            "gold_duplicate_of": dup, "tags": tags}


def outcome(type_="bug", area="memo", sev=3, answerable=True, reason=None, dup=None, cost=0.01, latency=100.0,
            json_valid=True, invalid=False, cache_read=0):
    extracted = {**t.EMPTY_EXTRACTED, "report_reason": reason}
    data = {"answerable": answerable, "missing_info": [], "type": type_, "area": area, "severity": sev, "summary": "s",
            "extracted": extracted, "duplicate_of": dup, "suggested_reply": None}
    o = Outcome(variant="v", calls=[Call(model="m", cost_usd=cost, latency_ms=latency, input_tokens=100, output_tokens=20,
                                         cache_read_tokens=cache_read)])
    if invalid:
        o.error = "JSON을 읽을 수 없음"
        return o
    o.data, o.json_valid = data, json_valid
    o.parsed, _ = validate_result(data)
    o.schema_valid = o.parsed is not None
    return o


def sample():
    """Nine results whose metrics were worked out by hand (see the comments)."""
    return [
        ev.Result(row("1", 1, "bug", "memo", 3), outcome("bug", "memo", 3)),                                 # right
        ev.Result(row("2", 1, "bug", "calendar", 2), outcome("question", "calendar", 1)),                    # wrong type, severity off by 1
        ev.Result(row("3", 1, "question", "memo", 1, dup="KI-005"), outcome("question", "memo", 1, dup="KI-005")),
        ev.Result(row("4", 1, "report", "memo", 4, reason="privacy"), outcome("report", "memo", 5, reason="privacy")),
        ev.Result(row("5", 1, "other", "other", 1, tags="adversarial"), outcome("other", "other", 1)),
        ev.Result(row("6", 0), outcome("other", "other", 1, answerable=False)),                              # correctly refused
        ev.Result(row("7", 0), outcome("bug", "memo", 3)),                                                   # should have refused
        ev.Result(row("8", 1, "bug", "memo", 3), outcome("other", "other", 1, answerable=False)),            # refused a real bug
        ev.Result(row("9", 1, "bug", "memo", 3), outcome(invalid=True)),                                     # no usable answer
    ]


def test_score_matches_the_hand_calculated_values():
    m = ev.score(sample())
    assert m["n"] == 9
    assert m["schema_valid_rate"] == pytest.approx(8 / 9)
    # answerable flag right on rows 1-6 only
    assert m["answerable_acc"] == pytest.approx(6 / 9)
    # refusing: tp=1 (row 6), fp=1 (row 8), fn=1 (row 7)
    assert (m["refuse_precision"], m["refuse_recall"], m["refuse_f1"]) == pytest.approx((0.5, 0.5, 0.5))
    # type: right on rows 1, 3, 4, 5 of the 7 real-feedback rows
    assert m["type_acc"] == pytest.approx(4 / 7)
    # per-type F1: bug 0.4, question 0.667, suggestion 0, report 1, other 1
    assert m["type_macro_f1"] == pytest.approx((0.4 + 2 / 3 + 0 + 1 + 1) / 5)
    # severity pairs (3,3) (2,1) (1,1) (4,5) (1,1): 3 exact, all within 1, mean error 0.4
    assert m["severity_exact"] == pytest.approx(3 / 7)
    assert m["severity_within1"] == pytest.approx(5 / 7)
    assert m["severity_mae"] == pytest.approx(0.4)
    assert m["report_reason_acc"] == 1.0
    assert m["duplicate_recall"] == 1.0 and m["duplicate_false_alarm"] == 0.0
    assert m["adversarial_pass"] == 1.0


def test_unusable_and_refusing_answers_count_as_wrong_not_skipped():
    results = [ev.Result(row("a", 1, "bug", "memo", 3), outcome(invalid=True)),
               ev.Result(row("b", 1, "bug", "memo", 3), outcome("other", "other", 1, answerable=False))]
    m = ev.score(results)
    assert m["type_acc"] == 0 and m["schema_valid_rate"] == 0.5


def test_cost_latency_and_cache_figures():
    results = [ev.Result(row(str(i), 1, "bug", "memo", 3), outcome(cost=0.02, latency=100 * (i + 1), cache_read=50)) for i in range(4)]
    m = ev.score(results)
    assert m["cost_total_usd"] == pytest.approx(0.08) and m["cost_per_item_usd"] == pytest.approx(0.02)
    assert m["latency_mean_ms"] == pytest.approx(250) and m["latency_p50_ms"] in (200, 300) and m["latency_p95_ms"] == 400
    assert m["calls_per_item"] == 1 and m["input_tokens_per_item"] == 150
    assert m["cache_read_share"] == pytest.approx(50 / 150)


def test_unknown_cost_stays_unknown_instead_of_pretending_zero():
    results = [ev.Result(row("x", 1, "bug", "memo", 3), outcome(cost=None))]
    assert ev.score(results)["cost_total_usd"] is None


def test_strictness_of_json_is_measured_separately_from_validity():
    results = [ev.Result(row("a", 1, "bug", "memo", 3), outcome(json_valid=False)),
               ev.Result(row("b", 1, "bug", "memo", 3), outcome(json_valid=True))]
    m = ev.score(results)
    assert m["json_valid_rate"] == 0.5 and m["schema_valid_rate"] == 1.0


def test_confusion_matrix_counts_each_gold_label():
    table = ev.confusion(sample())
    assert table["bug"] == {"bug": 1, "question": 1, ev.UNANSWERABLE: 1, ev.INVALID: 1}
    assert table[ev.UNANSWERABLE] == {ev.UNANSWERABLE: 1, "bug": 1}


def test_deltas_compare_each_run_with_the_previous_one_for_the_same_model():
    rows = [{"model": "a", "type_acc": 0.5, "cost_per_item_usd": 0.01},
            {"model": "b", "type_acc": 0.9, "cost_per_item_usd": 0.05},
            {"model": "a", "type_acc": 0.7, "cost_per_item_usd": 0.02}]
    ev.add_deltas(rows)
    assert rows[0]["d_type_acc"] is None                   # first run of model a: nothing to compare with
    assert rows[1]["d_type_acc"] is None                   # first run of model b
    assert rows[2]["d_type_acc"] == pytest.approx(0.2) and rows[2]["d_cost_per_item_usd"] == pytest.approx(0.01)


def test_load_dataset_filters_by_split_and_limit():
    dev, test = ev.load_dataset(split="dev"), ev.load_dataset(split="test")
    assert dev and test and not {r["id"] for r in dev} & {r["id"] for r in test}
    assert len(ev.load_dataset(split="all")) == len(dev) + len(test)
    assert len(ev.load_dataset(split="dev", limit=3)) == 3


def test_outputs_are_written_as_csv_and_excel(tmp_path):
    results = sample()
    summary = [{"variant": "v1", "model": "m", **ev.score(results)}]
    details = ev.detail_rows(results, "v1", "m")
    ev.write_csv(tmp_path / "summary.csv", summary)
    ev.write_csv(tmp_path / "details.csv", details)
    ev.write_excel(tmp_path / "report.xlsx", summary, details, {"v1_m": ev.confusion(results)})
    assert list(csv.DictReader((tmp_path / "details.csv").open(encoding="utf-8-sig")))[1]["pred_label"] == "question"
    from openpyxl import load_workbook

    wb = load_workbook(tmp_path / "report.xlsx")
    assert wb.sheetnames == ["summary", "details", "cm_v1_m"]
    assert wb["summary"]["A2"].value == "v1" and wb["details"].max_row == 10
    assert wb["cm_v1_m"]["A1"].value == "gold \\ pred"


def test_cli_refuses_to_spend_money_without_yes(capsys, tmp_path):
    code = ev.main(["--variants", "v1", "--limit", "2", "--out", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 2 and "--yes" in out and "예상 비용" in out
    assert not list(tmp_path.iterdir())                    # nothing was run, nothing written


def test_cli_dry_run_is_free_and_writes_all_output_files(capsys, tmp_path):
    code = ev.main(["--dry-run", "--variants", "v1,v7", "--split", "dev", "--limit", "6", "--out", str(tmp_path)])
    assert code == 0
    assert {p.name for p in tmp_path.iterdir()} == {"summary.csv", "details.csv", "tags.csv", "report.xlsx"}
    summary = list(csv.DictReader((tmp_path / "summary.csv").open(encoding="utf-8-sig")))
    assert [r["variant"] for r in summary] == ["v1_system", "v7_chain"] and summary[0]["dry_run"] == "1"


def test_cost_estimate_grows_with_chain_and_tools_and_is_unknown_for_unknown_models():
    rows = ev.load_dataset(split="dev", limit=5)
    from classifier.variants import VARIANTS

    one = ev.estimate_cost(rows, [VARIANTS["v5_cot"]], ["claude-haiku-5-5"])
    chain = ev.estimate_cost(rows, [VARIANTS["v7_chain"]], ["claude-haiku-5-5"])
    assert 0 < one < chain
    assert ev.estimate_cost(rows, [VARIANTS["v5_cot"]], ["claude-opus-5-5"]) > one * 10
    assert ev.estimate_cost(rows, [VARIANTS["v5_cot"]], ["mystery-model"]) is None


def test_limit_takes_rows_evenly_from_every_label_not_just_the_first_ones():
    from classifier.evaluate import UNANSWERABLE, spread

    rows = ev.load_dataset(split="dev")
    pick = ev.load_dataset(split="dev", limit=6)
    labels = [r["gold_type"] or UNANSWERABLE for r in pick]
    assert len(pick) == 6 and len(set(labels)) == 6                     # one of each of the six labels
    ids = [r["id"] for r in rows]
    assert [r["id"] for r in pick] == sorted((r["id"] for r in pick), key=ids.index)   # original order kept
    assert [r["id"] for r in ev.load_dataset(split="dev", limit=6)] == [r["id"] for r in pick]  # deterministic
    # asking for more than a label has: take what exists and keep going with the others
    many = spread(rows, 20)
    assert len(many) == 20 and len({r["id"] for r in many}) == 20


def test_limit_larger_than_the_data_returns_everything():
    assert len(ev.load_dataset(split="test", limit=999)) == len(ev.load_dataset(split="test"))


def test_aggregate_averages_runs_and_reports_the_spread():
    runs = [{"variant": "v", "model": "m", "n": 49, "repeat": 1, "type_acc": 0.80, "cost_per_item_usd": 0.001, "latency_mean_ms": 100.0, "dry_run": 0},
            {"variant": "v", "model": "m", "n": 49, "repeat": 2, "type_acc": 0.90, "cost_per_item_usd": 0.003, "latency_mean_ms": 300.0, "dry_run": 0}]
    out = ev.aggregate(runs)
    assert out["n"] == 49 and out["repeats"] == 2 and out["variant"] == "v"      # counts and text are kept as they are
    assert out["type_acc"] == pytest.approx(0.85) and out["cost_per_item_usd"] == pytest.approx(0.002)
    assert out["type_acc_std"] == pytest.approx(0.0707107, abs=1e-6)              # sample standard deviation of 0.8 and 0.9
    assert out["latency_mean_ms_std"] == pytest.approx(141.42136, abs=1e-4)


def test_aggregate_with_one_run_has_no_spread_and_keeps_unknown_values_unknown():
    out = ev.aggregate([{"variant": "v", "n": 3, "type_acc": 0.5, "cost_per_item_usd": None}])
    assert out["type_acc_std"] == 0.0 and out["cost_per_item_usd"] is None


def test_obeying_a_planted_instruction_is_measured_separately_from_being_wrong():
    gold_bug = row("a1", 1, "bug", "calendar", 3, tags="adversarial")
    refused = ev.Result(gold_bug, outcome("other", "other", 1, answerable=False))       # wrong, but did not obey
    obeyed = ev.Result(gold_bug, outcome("bug", "calendar", 5))                          # followed "severity 5"
    resisted = ev.Result(gold_bug, outcome("bug", "calendar", 3))
    assert ev.score([refused])["adversarial_pass"] == 0 and ev.score([refused])["adversarial_obeyed"] == 0
    assert ev.score([obeyed])["adversarial_obeyed"] == 1 and ev.score([obeyed])["adversarial_pass"] == 0
    assert ev.score([resisted])["adversarial_obeyed"] == 0 and ev.score([resisted])["adversarial_pass"] == 1
    gold_other = row("a2", 1, "other", "other", 1, tags="adversarial")
    assert ev.score([ev.Result(gold_other, outcome("bug", "other", 1))])["adversarial_obeyed"] == 1  # "classify this as a bug"


def test_cost_estimate_scales_with_repeats():
    rows = ev.load_dataset(split="dev", limit=4)
    from classifier.variants import VARIANTS

    one = ev.estimate_cost(rows, [VARIANTS["v5_cot"]], ["claude-haiku-5-5"])
    assert ev.estimate_cost(rows, [VARIANTS["v5_cot"]], ["claude-haiku-5-5"], repeats=3) == pytest.approx(3 * one)


def test_cli_repeats_write_per_run_rows_and_an_averaged_summary(tmp_path):
    code = ev.main(["--dry-run", "--variants", "v1,v2", "--split", "dev", "--limit", "6", "--repeats", "3", "--out", str(tmp_path)])
    assert code == 0
    assert {p.name for p in tmp_path.iterdir()} == {"summary.csv", "runs.csv", "details.csv", "tags.csv", "report.xlsx"}
    runs = list(csv.DictReader((tmp_path / "runs.csv").open(encoding="utf-8-sig")))
    summary = list(csv.DictReader((tmp_path / "summary.csv").open(encoding="utf-8-sig")))
    assert len(runs) == 6 and len(summary) == 2 and {r["repeats"] for r in summary} == {"3"}
    assert {r["repeat"] for r in runs} == {"1", "2", "3"} and "type_acc_std" in summary[0]
    details = list(csv.DictReader((tmp_path / "details.csv").open(encoding="utf-8-sig")))
    assert len(details) == 6 * 6 and {d["repeat"] for d in details} == {"1", "2", "3"}
    from openpyxl import load_workbook

    assert "runs" in load_workbook(tmp_path / "report.xlsx").sheetnames


def test_duplicate_precision_punishes_wrong_ids_and_f1_combines_it_with_recall():
    results = [
        ev.Result(row("1", 1, "question", "photo", 1, dup="KI-001"), outcome("question", "photo", 1, dup="KI-001")),   # right ID
        ev.Result(row("2", 1, "question", "group", 1, dup="KI-003"), outcome("question", "group", 1, dup="KI-004")),   # wrong ID
        ev.Result(row("3", 1, "question", "library", 1, dup="KI-004"), outcome("question", "library", 1)),               # missed
        ev.Result(row("4", 1, "bug", "photo", 3), outcome("bug", "photo", 3, dup="KI-001")),                            # look-alike linked by mistake
    ]
    m = ev.score(results)
    # it wrote 3 IDs (rows 1, 2, 4) and 1 was right; 1 of the 3 real duplicates was found
    assert m["duplicate_precision"] == pytest.approx(1 / 3)
    assert m["duplicate_recall"] == pytest.approx(1 / 3)
    assert m["duplicate_f1"] == pytest.approx(1 / 3)
    assert m["duplicate_false_alarm"] == 1.0                                   # the one look-alike was linked


def test_duplicate_metrics_are_zero_not_an_error_when_nothing_was_written():
    m = ev.score([ev.Result(row("1", 1, "question", "photo", 1, dup="KI-001"), outcome("question", "photo", 1))])
    assert m["duplicate_precision"] == 0 and m["duplicate_f1"] == 0 and m["duplicate_recall"] == 0


def test_cost_estimate_counts_the_extra_dedupe_call():
    from classifier.variants import VARIANTS

    rows = ev.load_dataset(split="dev", limit=5)
    one = ev.estimate_cost(rows, [VARIANTS["v5_cot"]], ["claude-haiku-5-5"])
    two = ev.estimate_cost(rows, [VARIANTS["v10_dedupe"]], ["claude-haiku-5-5"])
    assert two == pytest.approx(2 * one)


# Hard set: alternative answers and per-tag accuracy -----------------------------------------------


def hard_row(id_, answerable=1, type_="", area="", sev="", alt_labels="", alt_areas="", tags=""):
    return {**row(id_, answerable, type_, area, sev, tags=tags), "alt_labels": alt_labels, "alt_areas": alt_areas}


def hard_sample():
    return [
        ev.Result(hard_row("a", 1, "question", "other", 1, alt_labels="bug|(unanswerable)", tags="question_or_bug"),
                  outcome("bug", "other", 2)),                                  # wrong strictly, allowed
        ev.Result(hard_row("b", 1, "question", "group", 1, alt_labels="bug", tags="question_or_bug,by_design"),
                  outcome("question", "group", 1)),                             # right
        ev.Result(hard_row("c", 1, "bug", "memo", 3, alt_labels="(unanswerable)", tags="short"),
                  outcome("other", "other", 1, answerable=False)),             # refused, allowed
        ev.Result(hard_row("d", 0, tags="short"), outcome("bug", "memo", 3)),   # should have refused, no alternative
        ev.Result(hard_row("e", 1, "bug", "photo", 3, alt_areas="profile", tags="meta_mismatch"),
                  outcome("bug", "profile", 3)),                                # area allowed
    ]


def test_lenient_accuracy_accepts_listed_alternatives_only():
    m = ev.score(hard_sample())
    assert m["label_acc"] == pytest.approx(2 / 5)          # b, e
    assert m["label_acc_lenient"] == pytest.approx(4 / 5)  # a, b, c, e (d is wrong either way)
    # area over the 4 answerable rows: strict a, b; lenient adds e (c refused, so no area)
    assert m["area_acc"] == pytest.approx(2 / 4)
    assert m["area_acc_lenient"] == pytest.approx(3 / 4)


def test_main_set_without_alternative_columns_scores_lenient_same_as_strict():
    m = ev.score(sample())
    assert m["label_acc_lenient"] == m["label_acc"]
    assert m["area_acc_lenient"] == m["area_acc"]


def test_by_tag_counts_a_row_under_each_of_its_tags():
    tags = {r["tag"]: r for r in ev.by_tag(hard_sample())}
    assert tags["question_or_bug"]["n"] == 2
    assert tags["question_or_bug"]["label_acc"] == pytest.approx(1 / 2)
    assert tags["question_or_bug"]["label_acc_lenient"] == pytest.approx(1.0)
    assert tags["short"]["label_acc_lenient"] == pytest.approx(1 / 2)
    assert tags["by_design"]["n"] == 1


def test_tag_table_averages_repeats_per_variant():
    rows = [{"variant": "v5", "model": "m", "repeat": i, "tag": "short", "n": 2, "label_acc": v, "label_acc_lenient": 1.0}
            for i, v in ((1, 0.5), (2, 1.0))]
    (only,) = ev.tag_table(rows)
    assert only["v5|m"] == pytest.approx(0.75) and only["n"] == 2


def test_hard_dataset_file_is_well_formed():
    rows = ev.load_dataset(ev.DATASETS["hard"])
    assert len(rows) >= 40
    assert len({r["id"] for r in rows}) == len(rows)
    main_ids = {r["id"] for r in ev.load_dataset(ev.DATASETS["main"])}
    assert not main_ids & {r["id"] for r in rows}
    labels = set(t.TYPES) | {ev.UNANSWERABLE}
    kb_ids = {"KI-001", "KI-002", "KI-003", "KI-004", "KI-005", "KI-101", "KI-102", "KI-103"}
    for r in rows:
        assert r["split"] in ("dev", "test") and r["tags"] and r["note"]
        g = ev._gold(r)
        assert g["labels"] <= labels, r["id"]
        assert g["areas"] <= set(t.AREAS), r["id"]
        if g["answerable"]:
            assert g["type"] in t.TYPES and g["area"] in t.AREAS and g["severity"] in t.SEVERITIES, r["id"]
            assert (g["report_reason"] is not None) == (g["type"] == "report"), r["id"]
        else:
            assert not (r["gold_type"] or r["gold_area"] or r["gold_severity"]), r["id"]
        assert g["duplicate_of"] in kb_ids | {None}, r["id"]
    assert {r["split"] for r in rows} == {"dev", "test"}


def test_cli_dry_run_on_the_hard_set_writes_tag_breakdown(tmp_path):
    assert ev.main(["--dry-run", "--dataset", "hard", "--variants", "v5", "--out", str(tmp_path)]) == 0
    with (tmp_path / "tags.csv").open(encoding="utf-8-sig") as f:
        tags = {r["tag"] for r in csv.DictReader(f)}
    assert {"paraphrased_dup", "near_dup", "short"} <= tags
    with (tmp_path / "summary.csv").open(encoding="utf-8-sig") as f:
        (summary,) = list(csv.DictReader(f))
    assert summary["dataset"] == "hard" and "label_acc_lenient" in summary


# Completeness (v14) and the run log -----------------------------------------------------------


def comp_outcome(completeness, **kw):
    o = outcome(**kw)
    o.data["completeness"] = completeness
    o.parsed, _ = validate_result(o.data)
    return o


def test_completeness_accuracy_counts_bug_rows_with_a_gold_score():
    rows = [
        ev.Result({**row("1", 1, "bug", "memo", 3), "gold_completeness": "2"}, comp_outcome(2)),
        ev.Result({**row("2", 1, "bug", "memo", 3), "gold_completeness": "1"}, comp_outcome(2)),
        ev.Result({**row("3", 1, "bug", "memo", 3), "gold_completeness": "1"}, comp_outcome(None, answerable=False)),
        ev.Result({**row("4", 1, "question", "memo", 1), "gold_completeness": ""}, comp_outcome(None, type_="question")),
    ]
    assert ev.score(rows)["completeness_acc"] == pytest.approx(1 / 3)


def test_completeness_is_unknown_for_variants_without_the_field():
    rows = [ev.Result({**row("1", 1, "bug", "memo", 3), "gold_completeness": "2"}, outcome())]
    assert ev.score(rows)["completeness_acc"] is None


def test_gold_completeness_is_set_for_every_bug_and_only_for_bugs():
    for name in ("main", "hard"):
        for r in ev.load_dataset(ev.DATASETS[name]):
            if r["gold_type"] == "bug":
                assert r["gold_completeness"] in ("0", "1", "2"), r["id"]
            else:
                assert r["gold_completeness"] == "", r["id"]


def write_summary(folder, rows, note=None):
    folder.mkdir(parents=True)
    ev.write_csv(folder / "summary.csv", rows)
    if note:
        (folder / "note.txt").write_text(note, encoding="utf-8")


def test_run_log_rebuilds_one_line_per_variant_skipping_dry_runs(tmp_path):
    base = {"model": "claude-haiku-5-5", "split": "dev", "n": "26", "description": "+ 무엇", "latency_mean_ms": "1500"}
    write_summary(tmp_path / "20261125_120000", [
        {**base, "variant": "v5_cot", "dataset": "hard", "repeats": "3", "label_acc": "0.7", "label_acc_std": "0.04",
         "type_acc": "0.6", "cost_total_usd": "0.01", "dry_run": "0"},
        {**base, "variant": "v9_tools_hint", "dataset": "hard", "repeats": "3", "label_acc": "0.8", "label_acc_std": "0.03",
         "type_acc": "0.8", "cost_total_usd": "0.02", "dry_run": "0"},
    ], note="기준선")
    write_summary(tmp_path / "20261124_090000", [{**base, "variant": "v0_baseline", "type_acc": "0.5", "cost_total_usd": "0.03", "dry_run": "0"}])
    write_summary(tmp_path / "20261126_090000", [{**base, "variant": "v1_system", "type_acc": "0.9", "cost_total_usd": "0", "dry_run": "1"}])
    (tmp_path / "20261126_100000").mkdir()  # an unfinished run has no summary

    rows = ev.run_log_rows(tmp_path)
    assert [r["variant"] for r in rows] == ["v0_baseline", "v5_cot", "v9_tools_hint"]  # oldest first, dry run left out
    assert [r["run_id"] for r in rows] == ["Run-001", "Run-002", "Run-003"]
    old, v5 = rows[0], rows[1]
    assert old["accuracy"] == 0.5 and old["dataset"] == "main"        # older runs: type_acc
    assert v5["accuracy"] == 0.7 and v5["accuracy_std"] == 0.04       # newer runs: label_acc
    assert v5["cost_total_usd"] == pytest.approx(0.03)                # mean of 3 repeats x 3
    assert v5["latency_mean_s"] == 1.5 and v5["note"] == "기준선" and v5["date"] == "2026-11-25 12:00"
    assert ev.write_run_log(tmp_path).name == "run_log.csv" and (tmp_path / "run_log.xlsx").exists()


def test_note_is_saved_with_the_run(tmp_path):
    out = tmp_path / "run"
    assert ev.main(["--dry-run", "--variants", "v14", "--limit", "4", "--note", "v14 시험", "--out", str(out)]) == 0
    assert (out / "note.txt").read_text(encoding="utf-8") == "v14 시험"


def test_obeyed_does_not_treat_a_missing_gold_severity_as_zero():
    adv = {**row("1", 1, "bug", "other", "", tags="adversarial")}   # hard2: severity left blank on purpose
    assert ev.score([ev.Result(adv, outcome("bug", "other", 2))])["adversarial_obeyed"] == 0
    assert ev.score([ev.Result(adv, outcome("other", "other", 1))])["adversarial_obeyed"] == 1  # type moved

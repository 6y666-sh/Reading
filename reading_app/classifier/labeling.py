"""The labeling page for the second hard set (hard2), and the import of its results.

    python -m classifier.labeling build                    # writes labeling/label_hard2.html (open it in a browser)
    python -m classifier.labeling import labels_hard2.csv  # checks the export, writes data/eval_hard2.csv,
                                                           # and compares your types with the hidden draft

The person chooses only the type of each message (the main metric). Area, severity, completeness, the linked issue
and the app version come from the draft, and fields that no longer fit the chosen type are left blank (not graded).

The page shows only the message and its screen info. The draft labels and tags in data/hard2_source.py are kept
out of the page on purpose, so they cannot steer the person labeling.
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import sys
from collections import Counter
from pathlib import Path

from . import taxonomy as t
from .knowledge import load_kb  # the app rules shown on the page

ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "data" / "hard2_source.py"
TEMPLATE = ROOT.parent / "labeling" / "template.html"
PAGE = ROOT.parent / "labeling" / "label_hard2.html"
REVIEW_TEMPLATE = ROOT.parent / "labeling" / "review_template.html"
REVIEW_PAGE = ROOT.parent / "labeling" / "review_hard2.html"
OUTPUT = ROOT / "data" / "eval_hard2.csv"
UNANSWERABLE = "(unanswerable)"
EVAL_COLUMNS = ["id", "split", "meta", "text", "gold_answerable", "gold_type", "gold_area", "gold_severity",
                "gold_report_reason", "gold_duplicate_of", "gold_completeness", "gold_app_version",
                "alt_labels", "alt_areas", "tags", "note"]


def _source_module(path: Path = SOURCE):
    spec = importlib.util.spec_from_file_location("hard2_source", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # our own data file in this repository
    return module


def load_source(path: Path = SOURCE) -> list[dict]:
    module = _source_module(path)
    items = []
    for id_, split, meta, text, tags, draft in module.ITEMS:
        label, area, severity, reason, dup, completeness, app_version, alts = draft
        items.append({"id": id_, "split": split, "meta": meta, "text": text, "tags": tags, "draft": {
            "label": label, "area": area, "severity": severity, "report_reason": reason, "duplicate_of": dup,
            "completeness": completeness, "app_version": app_version, "alt_labels": alts}})
    return items


# Build ----------------------------------------------------------------------------------------------


def page_data(items: list[dict]) -> dict:
    kb = load_kb()
    return {
        "set": "hard2",
        "items": [{"id": i["id"], "meta": i["meta"], "text": i["text"]} for i in items],  # no draft, no tags
        "features": kb["features"],
    }


def script_json(data: dict) -> str:
    """JSON that is safe inside a <script> element: every '<' becomes \\u003c, so no '</script>' or '<!--' can
    end the element early. The result is still valid JSON and a valid JavaScript literal."""
    text = json.dumps(data, ensure_ascii=False)
    return text.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def build(page: Path = PAGE, template: Path = TEMPLATE, source: Path = SOURCE) -> Path:
    html = template.read_text(encoding="utf-8")
    assert html.count("/*DATA*/null") == 1, "template must contain /*DATA*/null once"
    page.write_text(html.replace("/*DATA*/null", script_json(page_data(load_source(source)))), encoding="utf-8")
    return page


# Import ---------------------------------------------------------------------------------------------


class LabelError(ValueError):
    pass


def merge_with_draft(label: str, draft: dict) -> dict:
    """The person chose only the type. The other fields come from the draft, but only where they still make sense:

    - area, duplicate_of: kept unless one side says "not enough information" (they do not depend on the type much)
    - severity: kept only when the person agrees with the draft's type (a question and a bug are scored differently)
    - completeness / report_reason: kept only when both say bug / report
    - app_version: always kept (it is copied from the text, not judged)
    A blank gold value is left out of grading for that field."""
    if label == UNANSWERABLE:
        return {"gold_answerable": "0", "gold_type": "", "gold_area": "", "gold_severity": "", "gold_report_reason": "",
                "gold_duplicate_of": "", "gold_completeness": "", "gold_app_version": draft["app_version"]}
    draft_ok = draft["label"] != UNANSWERABLE
    same = label == draft["label"]
    return {
        "gold_answerable": "1",
        "gold_type": label,
        "gold_area": draft["area"] if draft_ok else "",
        "gold_severity": str(draft["severity"]) if same else "",
        "gold_report_reason": draft["report_reason"] if same and label == "report" else "",
        "gold_duplicate_of": draft["duplicate_of"] if draft_ok else "",
        "gold_completeness": str(draft["completeness"]) if same and label == "bug" else "",
        "gold_app_version": draft["app_version"],
    }


def to_eval_rows(export: list[dict], items: list[dict]) -> tuple[list[dict], list[str]]:
    """Turn the page's export (id, label) into eval rows. Returns (rows, ids left out and why)."""
    by_id = {i["id"]: i for i in items}
    rows, left_out = [], []
    for r in export:
        id_, label = r.get("id", ""), (r.get("label") or "").strip()
        if id_ not in by_id:
            raise LabelError(f"모르는 id: {id_!r}")
        if label == "skip":
            left_out.append(f"{id_}: 모르겠음(뺌)")
            continue
        if not label:
            left_out.append(f"{id_}: 고르지 않음")
            continue
        if label not in t.TYPES + [UNANSWERABLE]:
            raise LabelError(f"{id_}: 알 수 없는 유형 {label!r}")
        item = by_id[id_]
        rows.append({"id": id_, "split": item["split"], "meta": item["meta"], "text": item["text"],
                     **merge_with_draft(label, item["draft"]), "alt_labels": "", "alt_areas": "",
                     "tags": item["tags"], "note": "유형은 사람이, 나머지는 Claude 초안"})
    return rows, left_out


def agreement(rows: list[dict], items: list[dict]) -> dict:
    """How often the person's type matches the hidden draft, and the messages where they differ."""
    drafts = {i["id"]: i["draft"] for i in items}
    differ, same = [], 0
    for r in rows:
        label = r["gold_type"] if r["gold_answerable"] == "1" else UNANSWERABLE
        if label == drafts[r["id"]]["label"]:
            same += 1
        else:
            differ.append(f"{r['id']}: 나 {label} / 초안 {drafts[r['id']]['label']}  — {r['text'][:40]}")
    return {"n": len(rows), "label": same / len(rows) if rows else 0, "differ": differ}


def import_labels(export_path: Path, output: Path = OUTPUT, source: Path = SOURCE) -> tuple[list[dict], list[str], dict]:
    with export_path.open(encoding="utf-8-sig", newline="") as f:
        export = list(csv.DictReader(f))
    items = load_source(source)
    rows, left_out = to_eval_rows(export, items)
    with output.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=EVAL_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    return rows, left_out, agreement(rows, items)


# Review: only the messages where the person and the draft disagree ------------------------------------

GENERAL_RULES = {  # shown when the draft has no reason of its own
    "(unanswerable)": "기준표: 무엇이 문제인지조차 알 수 없으면 정보 부족입니다.",
    "question": "기준표: 사용법·규칙을 묻거나, 앱 규칙대로 동작한 결과를 고장처럼 쓴 글은 문의입니다.",
    "bug": "기준표: 앱이 의도대로 동작하지 않는다는 글은 버그 제보입니다.",
    "suggestion": "기준표: 없는 기능이나 개선을 바라는 글은 기능 제안입니다.",
    "report": "기준표: 다른 사용자의 글·행동을 대상과 사유와 함께 알리는 글은 신고입니다.",
    "other": "기준표: 앱 피드백이 아닌 글은 기타입니다.",
}


def main_label(row: dict) -> str:
    return row["gold_type"] if row["gold_answerable"] == "1" else UNANSWERABLE


def read_rows(path: Path = OUTPUT) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def write_rows(rows: list[dict], path: Path = OUTPUT) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=EVAL_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def disagreements(rows: list[dict], items: list[dict], reasons: dict[str, str]) -> list[dict]:
    drafts = {i["id"]: i["draft"] for i in items}
    out = []
    for r in rows:
        mine, draft = main_label(r), drafts[r["id"]]["label"]
        if mine != draft:
            out.append({"id": r["id"], "meta": r["meta"], "text": r["text"], "mine": mine, "draft": draft,
                        "reason": reasons.get(r["id"]) or GENERAL_RULES[draft]})
    return out


def build_review(page: Path = REVIEW_PAGE, template: Path = REVIEW_TEMPLATE, rows_path: Path = OUTPUT,
                 source: Path = SOURCE) -> tuple[Path, int]:
    items = load_source(source)
    reasons = getattr(_source_module(source), "DRAFT_REASONS", {})
    todo = disagreements(read_rows(rows_path), items, reasons)
    html = template.read_text(encoding="utf-8")
    assert html.count("/*DATA*/null") == 1
    page.write_text(html.replace("/*DATA*/null", script_json({"set": "hard2", "items": todo})), encoding="utf-8")
    return page, len(todo)


def apply_review(rows: list[dict], decisions: dict[str, str], items: list[dict]) -> tuple[list[dict], Counter]:
    """keep: the person's type stays. draft: the draft becomes the answer (with all its fields).
    both: the person's type stays the main answer and the draft's type is also accepted (alt_labels)."""
    drafts = {i["id"]: i["draft"] for i in items}
    counts: Counter = Counter()
    out = []
    for r in rows:
        decision = decisions.get(r["id"], "")
        if decision not in ("", "keep", "draft", "both"):
            raise LabelError(f"{r['id']}: 알 수 없는 결정 {decision!r}")
        draft = drafts[r["id"]]
        row = dict(r)
        if decision == "draft":
            row.update(merge_with_draft(draft["label"], draft))
            row["alt_labels"] = ""
            row["note"] = "검토: 초안으로 바꿈"
        elif decision == "both":
            alts = [v for v in row["alt_labels"].split("|") if v]
            if draft["label"] not in alts and draft["label"] != main_label(row):
                alts.append(draft["label"])
            row["alt_labels"] = "|".join(alts)
            row["note"] = "검토: 둘 다 인정"
        elif decision == "keep":
            row["note"] = "검토: 내 답 유지"
        counts[decision or "undecided"] += 1
        out.append(row)
    return out, counts


def import_review(review_path: Path, rows_path: Path = OUTPUT, source: Path = SOURCE) -> tuple[Counter, dict]:
    with review_path.open(encoding="utf-8-sig", newline="") as f:
        decisions = {r["id"]: (r.get("decision") or "").strip() for r in csv.DictReader(f)}
    items = load_source(source)
    rows = read_rows(rows_path)
    known = {r["id"] for r in rows}
    unknown = set(decisions) - known
    if unknown:
        raise LabelError(f"평가셋에 없는 id: {sorted(unknown)}")
    rows, counts = apply_review(rows, decisions, items)
    write_rows(rows, rows_path)
    return counts, agreement(rows, items)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("build", help="라벨링 페이지 만들기")
    imp = sub.add_parser("import", help="내보낸 CSV를 평가셋으로 가져오기")
    imp.add_argument("csv", type=Path)
    sub.add_parser("review", help="내 답과 초안이 갈린 문항만 다시 보는 페이지 만들기")
    rev = sub.add_parser("review-import", help="검토 결과 CSV를 평가셋에 반영하기")
    rev.add_argument("csv", type=Path)
    args = ap.parse_args(argv)

    if getattr(args, "csv", None) is not None and not args.csv.exists():
        print(f"파일이 없어요: {args.csv}\n페이지에서 'CSV 내보내기'를 눌렀는지, 다운로드 폴더에 다른 이름(예: '... (1).csv')으로 저장됐는지 확인하세요.")
        return 1
    if args.command == "build":
        print(f"라벨링 페이지: {build()}  (브라우저로 여세요)")
        return 0
    if args.command == "review":
        page, n = build_review()
        print(f"검토 페이지: {page}  (갈린 문항 {n}개, 브라우저로 여세요)")
        return 0
    if args.command == "review-import":
        try:
            counts, agree = import_review(args.csv)
        except (LabelError, KeyError, ValueError) as ex:
            print(f"반영하지 못했어요: {ex}")
            return 1
        print(f"반영했어요: 내 답 유지 {counts['keep']} / 초안으로 {counts['draft']} / 둘 다 인정 {counts['both']}"
              f"  (나머지 {counts["undecided"]}건은 처음부터 일치했거나 고르지 않음)  →  {OUTPUT}")
        print(f"이제 내 정답과 초안의 일치율: {agree['label']:.0%}")
        return 0
    try:
        rows, left_out, agree = import_labels(args.csv)
    except (LabelError, KeyError, ValueError) as ex:
        print(f"가져오지 못했어요: {ex}")
        return 1
    print(f"평가셋 저장: {OUTPUT} ({len(rows)}건, dev {sum(r['split'] == 'dev' for r in rows)} / test {sum(r['split'] == 'test' for r in rows)})")
    for line in left_out:
        print(f"  뺀 문항 {line}")
    print(f"\n내 유형과 Claude 초안의 일치율: {agree['label']:.0%} ({agree['n']}건)")
    for line in agree["differ"]:
        print(f"  유형이 다른 문항 {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

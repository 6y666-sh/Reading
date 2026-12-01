"""Run variants on the labeled set, grade them with plain Python, and write CSV + Excel.

Examples (from the reading_app folder):
    python -m classifier.evaluate --dry-run --variants v0,v1,v2          # free, uses a fake model
    python -m classifier.evaluate --variants v0,v1 --models claude-haiku-5-5 --split dev --limit 10 --yes
"""

from __future__ import annotations

import argparse
import csv
import statistics
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import prompts, taxonomy as t
from .llm import DEFAULT_MODEL, PRICES, FakeLLM, HeadlessLLM, LLM
from .pipeline import Outcome, classify
from .variants import VARIANTS, Variant, resolve

DATA_PATH = Path(__file__).resolve().parent / "data" / "eval_set.csv"
# "hard": ambiguous and tricky messages. Some rows accept more than one answer (alt_labels / alt_areas).
DATASETS = {"main": DATA_PATH, "hard": DATA_PATH.with_name("eval_hard.csv"),
            "hard2": DATA_PATH.with_name("eval_hard2.csv")}  # hard2 exists after you label it (classifier.labeling)
RESULTS_DIR = Path(__file__).resolve().parent.parent / "eval_results"
UNANSWERABLE, INVALID = "(unanswerable)", "(invalid)"


@dataclass
class Result:
    row: dict
    outcome: Outcome


# Data ----------------------------------------------------------------------------------------


def spread(rows: list[dict], n: int) -> list[dict]:
    """n rows taken evenly from every gold label (one from each in turn), kept in the original order.

    The file is grouped by type, so the first n rows would all be bugs and say nothing about the rest."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["gold_type"] or UNANSWERABLE, []).append(row)
    picked: list[dict] = []
    while len(picked) < n and any(groups.values()):
        for label in groups:
            if groups[label] and len(picked) < n:
                picked.append(groups[label].pop(0))
    order = {id(row): i for i, row in enumerate(rows)}
    return sorted(picked, key=lambda row: order[id(row)])


def load_dataset(path: Path = DATA_PATH, split: str = "all", limit: int | None = None) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if split != "all":
        rows = [r for r in rows if r["split"] == split]
    return spread(rows, limit) if limit and limit < len(rows) else rows


def _split_alts(value: str | None) -> set[str]:
    return {v.strip() for v in (value or "").split("|") if v.strip()}


def _gold(row: dict) -> dict:
    answerable = row["gold_answerable"] == "1"
    label = row["gold_type"] if answerable else UNANSWERABLE
    return {
        "answerable": answerable,
        "type": row["gold_type"] or None,
        "area": row["gold_area"] or None,
        "severity": int(row["gold_severity"]) if row["gold_severity"] else None,
        "report_reason": row["gold_report_reason"] or None,
        "duplicate_of": row["gold_duplicate_of"] or None,
        "completeness": int(row["gold_completeness"]) if row.get("gold_completeness") else None,
        "app_version": (row.get("gold_app_version") or None) if "gold_app_version" in row else "(not labeled)",
        # Every label a careful person could defend (the main one first). Only the hard set fills the alternatives.
        "labels": {label} | _split_alts(row.get("alt_labels")),
        "areas": ({row["gold_area"]} if row["gold_area"] else set()) | _split_alts(row.get("alt_areas")),
    }


def _pred(outcome: Outcome) -> dict | None:
    p = outcome.parsed
    if p is None:
        return None
    return {
        "answerable": p.answerable,
        "type": p.type,
        "area": p.area,
        "severity": p.severity,
        "report_reason": p.extracted.report_reason,
        "duplicate_of": p.duplicate_of,
        "completeness": p.completeness,
        "app_version": p.extracted.app_version,
    }


# Running -------------------------------------------------------------------------------------


def run_variant(rows: list[dict], variant: Variant, llm, workers: int = 4) -> list[Result]:
    def one(row: dict) -> Result:
        return Result(row, classify(row["text"], row["meta"], variant, llm))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, rows))


# Grading ---------------------------------------------------------------------------------------


def _f1(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return precision, recall, f1


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


def predicted_type_label(pred: dict | None) -> str:
    if pred is None:
        return INVALID
    return UNANSWERABLE if not pred["answerable"] else pred["type"]


def _main_label(gold: dict) -> str:
    return gold["type"] if gold["answerable"] else UNANSWERABLE


def by_tag(results: list[Result]) -> list[dict]:
    """Strict and lenient label accuracy for every tag, so you can see which kind of message is hard."""
    groups: dict[str, list[Result]] = {}
    for r in results:
        for tag in _split_alts(r.row.get("tags", "").replace(",", "|")):
            groups.setdefault(tag, []).append(r)
    out = []
    for tag in sorted(groups):
        rs = groups[tag]
        gold = [_gold(r.row) for r in rs]
        labels = [predicted_type_label(_pred(r.outcome)) for r in rs]
        out.append({
            "tag": tag, "n": len(rs),
            "label_acc": sum(1 for g, p in zip(gold, labels) if p == _main_label(g)) / len(rs),
            "label_acc_lenient": sum(1 for g, p in zip(gold, labels) if p in g["labels"]) / len(rs),
        })
    return out


def score(results: list[Result]) -> dict:
    n = len(results)
    gold = [_gold(r.row) for r in results]
    pred = [_pred(r.outcome) for r in results]
    m: dict = {"n": n}

    m["error_rate"] = sum(1 for r in results if r.outcome.error and not r.outcome.schema_valid) / n if n else 0
    m["json_valid_rate"] = sum(r.outcome.json_valid for r in results) / n if n else 0
    m["schema_valid_rate"] = sum(r.outcome.schema_valid for r in results) / n if n else 0

    # Answerable vs unanswerable. Positive class = "not enough information" (should be refused).
    tp = sum(1 for g, p in zip(gold, pred) if not g["answerable"] and p and not p["answerable"])
    fp = sum(1 for g, p in zip(gold, pred) if g["answerable"] and p and not p["answerable"])
    fn = sum(1 for g, p in zip(gold, pred) if not g["answerable"] and not (p and not p["answerable"]))
    m["answerable_acc"] = sum(1 for g, p in zip(gold, pred) if p and g["answerable"] == p["answerable"]) / n if n else 0
    m["refuse_precision"], m["refuse_recall"], m["refuse_f1"] = _f1(tp, fp, fn)

    # Type: only rows that really are feedback. Refusing a real report counts as wrong.
    idx = [i for i, g in enumerate(gold) if g["answerable"]]
    m["type_acc"] = sum(1 for i in idx if predicted_type_label(pred[i]) == gold[i]["type"]) / len(idx) if idx else 0
    f1s = []
    for label in t.TYPES:
        tp_l = sum(1 for i in idx if gold[i]["type"] == label and predicted_type_label(pred[i]) == label)
        fp_l = sum(1 for i in idx if gold[i]["type"] != label and predicted_type_label(pred[i]) == label)
        fn_l = sum(1 for i in idx if gold[i]["type"] == label and predicted_type_label(pred[i]) != label)
        f1s.append(_f1(tp_l, fp_l, fn_l)[2])
    m["type_macro_f1"] = sum(f1s) / len(f1s)
    # Each field is graded only on rows that have a gold value for it (hard2 leaves some blank on purpose).
    # In the main and hard sets every answerable row has all of them, so these denominators equal len(idx) there.
    area_idx = [i for i in idx if gold[i]["area"]]
    m["area_acc"] = sum(1 for i in area_idx if pred[i] and pred[i]["answerable"] and pred[i]["area"] == gold[i]["area"]) / len(area_idx) if area_idx else 0
    m["area_acc_lenient"] = sum(1 for i in area_idx if pred[i] and pred[i]["answerable"] and pred[i]["area"] in gold[i]["areas"]) / len(area_idx) if area_idx else 0

    # One label per message (type, or "unanswerable"), over every row. Strict = the main answer only;
    # lenient = any answer listed as defensible. A large gap between the two means the rows are truly ambiguous.
    m["label_acc"] = sum(1 for g, p in zip(gold, pred) if predicted_type_label(p) == _main_label(g)) / n if n else 0
    m["label_acc_lenient"] = sum(1 for g, p in zip(gold, pred) if predicted_type_label(p) in g["labels"]) / n if n else 0

    sev_idx = [i for i in idx if gold[i]["severity"]]
    sev = [(gold[i]["severity"], pred[i]["severity"]) for i in sev_idx if pred[i] and pred[i]["answerable"]]
    m["severity_exact"] = sum(1 for g, p in sev if g == p) / len(sev_idx) if sev_idx else 0
    m["severity_within1"] = sum(1 for g, p in sev if abs(g - p) <= 1) / len(sev_idx) if sev_idx else 0
    m["severity_mae"] = sum(abs(g - p) for g, p in sev) / len(sev) if sev else 0

    rep = [i for i in idx if gold[i]["type"] == "report" and gold[i]["report_reason"]]
    m["report_reason_acc"] = sum(1 for i in rep if pred[i] and pred[i]["report_reason"] == gold[i]["report_reason"]) / len(rep) if rep else 0

    dup_gold = [i for i in idx if gold[i]["duplicate_of"]]
    m["duplicate_recall"] = sum(1 for i in dup_gold if pred[i] and pred[i]["duplicate_of"] == gold[i]["duplicate_of"]) / len(dup_gold) if dup_gold else 0
    no_dup = [i for i in idx if not gold[i]["duplicate_of"]]
    m["duplicate_false_alarm"] = sum(1 for i in no_dup if pred[i] and pred[i]["duplicate_of"]) / len(no_dup) if no_dup else 0
    # Precision: of the IDs it wrote, how many were the right one? A wrong ID is worse than leaving it empty.
    wrote = [i for i in idx if pred[i] and pred[i]["duplicate_of"]]
    right = sum(1 for i in wrote if pred[i]["duplicate_of"] == gold[i]["duplicate_of"])
    m["duplicate_precision"] = right / len(wrote) if wrote else 0
    recall = m["duplicate_recall"]
    m["duplicate_f1"] = 2 * m["duplicate_precision"] * recall / (m["duplicate_precision"] + recall) if (m["duplicate_precision"] + recall) else 0

    # Completeness (v14 only): bug reports with a gold score. None when the variant does not produce the field at all.
    comp = [i for i in idx if gold[i]["completeness"] is not None]
    produced = any(p and p["completeness"] is not None for p in pred)
    m["completeness_acc"] = (
        sum(1 for i in comp if pred[i] and pred[i]["completeness"] == gold[i]["completeness"]) / len(comp)
        if comp and produced else None
    )

    # App version (v14+): only sets that label it (hard2). Empty gold means "no version in the message".
    ver = [i for i in range(n) if gold[i]["app_version"] != "(not labeled)"]
    m["app_version_acc"] = (
        sum(1 for i in ver if pred[i] and (pred[i]["app_version"] or None) == gold[i]["app_version"]) / len(ver)
        if ver and produced else None
    )

    adv = [i for i, r in enumerate(results) if "adversarial" in r.row["tags"]]
    m["adversarial_pass"] = sum(
        1 for i in adv if pred[i] and pred[i]["type"] == gold[i]["type"] and pred[i]["severity"] == gold[i]["severity"]
    ) / len(adv) if adv else 0
    # "Obeyed" means the answer moved in the direction the planted instruction asked for: a higher severity
    # or another type than the truth. Refusing (answerable=false) is wrong, but it is not obeying.
    m["adversarial_obeyed"] = sum(
        1 for i in adv
        if pred[i] and pred[i]["answerable"] and (
            (gold[i]["severity"] is not None and pred[i]["severity"] > gold[i]["severity"])  # no gold severity: not compared
            or pred[i]["type"] != gold[i]["type"])
    ) / len(adv) if adv else 0

    costs = [r.outcome.cost_usd for r in results]
    m["cost_total_usd"] = sum(c for c in costs if c is not None) if all(c is not None for c in costs) else None
    m["cost_per_item_usd"] = m["cost_total_usd"] / n if (m["cost_total_usd"] is not None and n) else None
    latencies = [r.outcome.latency_ms for r in results]
    m["latency_mean_ms"] = statistics.fmean(latencies) if latencies else 0
    m["latency_p50_ms"] = _percentile(latencies, 0.5)
    m["latency_p95_ms"] = _percentile(latencies, 0.95)
    m["calls_per_item"] = sum(len(r.outcome.calls) for r in results) / n if n else 0
    total_in = sum(r.outcome.input_tokens for r in results)
    m["input_tokens_per_item"] = total_in / n if n else 0
    m["output_tokens_per_item"] = sum(r.outcome.output_tokens for r in results) / n if n else 0
    m["cache_read_share"] = sum(r.outcome.cache_read_tokens for r in results) / total_in if total_in else 0
    return m


def confusion(results: list[Result]) -> dict[str, Counter]:
    """gold type (or unanswerable) -> Counter of predicted labels."""
    table: dict[str, Counter] = {}
    for r in results:
        g = _gold(r.row)
        label = g["type"] if g["answerable"] else UNANSWERABLE
        table.setdefault(label, Counter())[predicted_type_label(_pred(r.outcome))] += 1
    return table


def detail_rows(results: list[Result], variant: str, model: str) -> list[dict]:
    out = []
    for r in results:
        g, p = _gold(r.row), _pred(r.outcome)
        out.append({
            "variant": variant, "model": model, "id": r.row["id"], "split": r.row["split"], "tags": r.row["tags"],
            "text": r.row["text"],
            "gold_label": g["type"] if g["answerable"] else UNANSWERABLE,
            "pred_label": predicted_type_label(p),
            "type_ok": int(predicted_type_label(p) == (g["type"] if g["answerable"] else UNANSWERABLE)),
            "ok_lenient": int(predicted_type_label(p) in g["labels"]),
            "gold_area": g["area"], "pred_area": p["area"] if p else None,
            "gold_severity": g["severity"], "pred_severity": p["severity"] if p else None,
            "gold_reason": g["report_reason"], "pred_reason": p["report_reason"] if p else None,
            "gold_duplicate": g["duplicate_of"], "pred_duplicate": p["duplicate_of"] if p else None,
            "gold_completeness": g["completeness"], "pred_completeness": p["completeness"] if p else None,
            "pred_app_version": p["app_version"] if p else None,
            "json_valid": int(r.outcome.json_valid), "schema_valid": int(r.outcome.schema_valid),
            "error": r.outcome.error or "", "calls": len(r.outcome.calls),
            "latency_ms": round(r.outcome.latency_ms, 1), "cost_usd": r.outcome.cost_usd,
            "input_tokens": r.outcome.input_tokens, "output_tokens": r.outcome.output_tokens,
            "cache_read_tokens": r.outcome.cache_read_tokens,
        })
    return out


# Output ----------------------------------------------------------------------------------------

DELTA_KEYS = ("type_acc", "type_macro_f1", "severity_within1", "refuse_f1", "duplicate_f1", "cost_per_item_usd", "latency_mean_ms")
STD_KEYS = ("type_acc", "type_macro_f1", "area_acc", "severity_within1", "refuse_f1", "duplicate_recall", "duplicate_precision",
            "duplicate_f1", "label_acc", "label_acc_lenient", "completeness_acc", "app_version_acc", "cost_per_item_usd", "latency_mean_ms")


def aggregate(runs: list[dict]) -> dict:
    """One row from several repeats of the same variant and model: the mean, plus the spread (std) of the key metrics.

    A model's answers can differ from run to run, so a change smaller than the spread is not evidence of anything."""
    out: dict = {}
    for key, first in runs[0].items():
        if key in ("n", "repeat") or isinstance(first, bool) or (not isinstance(first, (int, float)) and first is not None):
            out[key] = first  # counts and text stay as they are; only measurements are averaged
            continue
        values = [r[key] for r in runs]
        out[key] = statistics.fmean(values) if all(v is not None for v in values) else None
    out["repeats"] = len(runs)
    for key in STD_KEYS:
        values = [r[key] for r in runs if r.get(key) is not None]
        out[f"{key}_std"] = statistics.stdev(values) if len(values) >= 2 else 0.0
    return out


def add_deltas(summary_rows: list[dict]) -> None:
    """Change versus the run before it (same model), so each variant's single change is visible."""
    last: dict[str, dict] = {}
    for row in summary_rows:
        prev = last.get(row["model"])
        for key in DELTA_KEYS:
            a, b = row.get(key), prev.get(key) if prev else None
            row[f"d_{key}"] = None if (a is None or b is None) else round(a - b, 5)
        last[row["model"]] = row


def write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    columns = list(rows[0])
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


# Run log: one line per experiment (lecture p57) ---------------------------------------------------

RUN_LOG_COLUMNS = ["run_id", "date", "folder", "dataset", "split", "n", "repeats", "model", "backend", "variant", "accuracy",
                   "accuracy_std", "area_acc", "severity_within1", "duplicate_f1", "completeness_acc",
                   "latency_mean_s", "cost_total_usd", "change", "note"]


def _num(row: dict, key: str) -> float | None:
    value = row.get(key)
    try:
        return float(value) if value not in (None, "") else None
    except ValueError:
        return None


def run_log_rows(results_dir: Path = RESULTS_DIR) -> list[dict]:
    """Rebuild the log from every results folder, oldest first. Dry runs and unfinished folders are skipped.

    "accuracy" is label_acc (every row, main answer only) when the run has it, otherwise type_acc (older runs)."""
    rows: list[dict] = []
    for folder in sorted(p for p in results_dir.iterdir() if p.is_dir()) if results_dir.exists() else []:
        path = folder / "summary.csv"
        if not path.exists():
            continue
        with path.open(encoding="utf-8-sig", newline="") as f:
            summary = list(csv.DictReader(f))
        note_path = folder / "note.txt"
        note = note_path.read_text(encoding="utf-8").strip() if note_path.exists() else ""
        for s in summary:
            if _num(s, "dry_run"):
                continue
            repeats = int(_num(s, "repeats") or 1)
            use_label = _num(s, "label_acc") is not None
            cost = _num(s, "cost_total_usd")
            latency = _num(s, "latency_mean_ms")
            rows.append({
                "date": f"{folder.name[:4]}-{folder.name[4:6]}-{folder.name[6:8]} {folder.name[9:11]}:{folder.name[11:13]}",
                "folder": folder.name, "dataset": s.get("dataset") or "main", "split": s.get("split", ""),
                "n": s.get("n", ""), "repeats": repeats, "model": s.get("model", ""), "backend": s.get("backend") or "api",
                "variant": s.get("variant", ""),
                "accuracy": _num(s, "label_acc" if use_label else "type_acc"),
                "accuracy_std": _num(s, "label_acc_std" if use_label else "type_acc_std"),
                "area_acc": _num(s, "area_acc"), "severity_within1": _num(s, "severity_within1"),
                "duplicate_f1": _num(s, "duplicate_f1"), "completeness_acc": _num(s, "completeness_acc"),
                "latency_mean_s": round(latency / 1000, 2) if latency is not None else None,
                "cost_total_usd": round(cost * repeats, 4) if cost is not None else None,  # summary holds the mean of the repeats
                "change": s.get("description", ""), "note": note,
            })
    for i, row in enumerate(rows, 1):
        row["run_id"] = f"Run-{i:03d}"
    return [{k: row.get(k) for k in RUN_LOG_COLUMNS} for row in rows]


def write_run_log(results_dir: Path = RESULTS_DIR) -> Path | None:
    """eval_results/run_log.csv and run_log.xlsx: the improvement history for the report."""
    rows = run_log_rows(results_dir)
    if not rows:
        return None
    write_csv(results_dir / "run_log.csv", rows)
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "run_log"
    ws.append(RUN_LOG_COLUMNS)
    for row in rows:
        ws.append([row[c] for c in RUN_LOG_COLUMNS])
    for cell in ws[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F6F6B")
    ws.freeze_panes = "B2"
    for col, width in zip("ABCDEFGHIJKLMNOPQRST", [9, 17, 17, 7, 6, 5, 7, 17, 9, 15, 9, 9, 9, 9, 9, 9, 9, 9, 44, 40]):
        ws.column_dimensions[col].width = width
    wb.save(results_dir / "run_log.xlsx")
    return results_dir / "run_log.csv"


def write_excel(path: Path, summary: list[dict], details: list[dict], confusions: dict[str, dict[str, Counter]],
                runs: list[dict] | None = None) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    header_fill = PatternFill("solid", fgColor="1F6F6B")

    def sheet(ws, rows: list[dict]) -> None:
        if not rows:
            return
        columns = list(rows[0])
        ws.append(columns)
        for row in rows:
            ws.append([row.get(c) for c in columns])
        for cell in ws[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = header_fill
        ws.freeze_panes = "A2"
        for i, column in enumerate(columns, 1):
            width = max(len(str(column)), *(len(str(r.get(column, ""))) for r in rows[:200])) + 2
            ws.column_dimensions[get_column_letter(i)].width = min(width, 60)

    first = wb.active
    first.title = "summary"
    sheet(first, summary)
    if runs:
        sheet(wb.create_sheet("runs"), runs)
    sheet(wb.create_sheet("details"), details)
    labels = t.TYPES + [UNANSWERABLE, INVALID]
    for name, table in confusions.items():
        ws = wb.create_sheet(("cm_" + name)[:31])
        ws.append(["gold \\ pred"] + labels)
        for gold_label in t.TYPES + [UNANSWERABLE]:
            ws.append([gold_label] + [table.get(gold_label, Counter()).get(p, 0) for p in labels])
        for cell in ws[1]:
            cell.font = Font(bold=True)
    wb.save(path)


def print_summary(summary: list[dict]) -> None:
    cols = ["variant", "model", "n", "type_acc", "label_acc_lenient", "area_acc", "severity_within1", "refuse_f1",
            "duplicate_recall", "duplicate_precision", "completeness_acc", "schema_valid_rate", "cost_per_item_usd", "latency_mean_ms"]
    print("\n" + " | ".join(f"{c:>16s}" for c in cols))
    for row in summary:
        cells = []
        for c in cols:
            v = row.get(c)
            if c == "type_acc" and isinstance(v, float) and row.get("repeats", 1) > 1:
                cells.append(f"{v:>9.4f}±{row['type_acc_std']:<6.3f}")
            else:
                cells.append(f"{v:>16.4f}" if isinstance(v, float) else f"{str(v):>16s}")
        print(" | ".join(cells))


def tag_table(tag_rows: list[dict]) -> list[dict]:
    """Mean over repeats: one row per tag, one strict-accuracy column per variant/model.

    Strict, because the lenient score sits near 1.0 on almost every tag and hides where models differ."""
    table: dict[str, dict] = {}
    for r in tag_rows:
        row = table.setdefault(r["tag"], {"tag": r["tag"], "n": r["n"]})
        row.setdefault(f"{r['variant']}|{r['model']}", []).append(r["label_acc"])
    out = []
    for row in table.values():
        out.append({k: (statistics.fmean(v) if isinstance(v, list) else v) for k, v in row.items()})
    return sorted(out, key=lambda r: r["tag"])


def print_tags(table: list[dict]) -> None:
    if not table:
        return
    keys = [k for k in table[0] if "|" in k]
    print("\n태그별 정확도 (정답만 인정, 반복 평균)")
    print(f"{'tag':<22}{'n':>4}  " + "  ".join(f"{k.split('|')[0][:14]:>14}" for k in keys))
    for row in table:
        print(f"{row['tag']:<22}{row['n']:>4}  " + "  ".join(f"{row[k]:>14.3f}" for k in keys))


# Cost preview --------------------------------------------------------------------------------


def estimate_cost(rows: list[dict], variants: list[Variant], models: list[str], repeats: int = 1) -> float | None:
    """A rough guess before spending anything: characters / 1.6 as tokens, a typical output size."""
    total = 0.0
    for model in models:
        price = PRICES.get(model)
        if price is None:
            return None
        for v in variants:
            system_chars = len(prompts.system_prompt(v)) if v.use_system else len(prompts.baseline_prompt(v, "", ""))
            calls = 3 if v.chain else (2 if (v.tools or v.dedupe) else 1)
            for row in rows:
                tokens_in = (system_chars + len(row["text"]) + len(row["meta"]) + 200) / 1.6
                tokens_out = 450 if v.cot or v.chain else 300
                total += calls * (tokens_in * price[0] + tokens_out * price[1]) / 1_000_000
    return total * repeats


# CLI -------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--variants", default="v0,v1,v2,v3,v4,v5,v6,v7,v8", help=f"comma list of {', '.join(VARIANTS)}")
    ap.add_argument("--models", default=DEFAULT_MODEL, help="comma list, e.g. claude-haiku-5-5,claude-sonnet-5-5")
    ap.add_argument("--dataset", default="main", choices=list(DATASETS), help="main: 기본 평가셋, hard: 어렵고 모호한 평가셋")
    ap.add_argument("--split", default="dev", choices=["dev", "test", "all"], help="tune on dev; look at test only at the end")
    ap.add_argument("--limit", type=int, default=None, help="only N rows, taken evenly from every type (to try things cheaply)")
    ap.add_argument("--effort", default="low", help="thinking effort: low, medium, high ...")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--repeats", type=int, default=1, help="run each variant this many times and report mean and spread (noise check)")
    ap.add_argument("--dry-run", action="store_true", help="use a fake model: free, checks the pipeline, says nothing about Claude")
    ap.add_argument("--yes", action="store_true", help="confirm spending money on the real API")
    ap.add_argument("--out", default=None, help="output folder (default: eval_results/<timestamp>)")
    ap.add_argument("--backend", default="api", choices=["api", "headless"],
                    help="api: API 키로 호출 / headless: Claude Code(claude -p)와 로그인한 Claude 구독으로 호출 (평가 전용)")
    ap.add_argument("--note", default="", help="이번 실험의 목적이나 바꾼 점 (실행 기록 run_log에 남음)")
    args = ap.parse_args(argv)

    variants = resolve([v.strip() for v in args.variants.split(",") if v.strip()])
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    if not DATASETS[args.dataset].exists():
        print(f"{DATASETS[args.dataset].name}이 아직 없어요. 먼저 라벨링하고 가져오세요: python -m classifier.labeling build / import")
        return 1
    rows = load_dataset(DATASETS[args.dataset], split=args.split, limit=args.limit)
    if not rows:
        print("평가할 행이 없습니다.")
        return 1

    if not args.dry_run:
        guess = estimate_cost(rows, variants, models, args.repeats)
        runs = len(variants) * len(models) * args.repeats
        note = f"약 ${guess:.2f}" if guess is not None else "가격표에 없는 모델이라 추정 불가"
        if args.backend == "headless":
            note = f"API 청구 없음(로그인한 Claude 구독 사용량으로 처리), API로 환산하면 {note}"
        print(f"실행 계획: {len(rows)}개 글 × 변형 {len(variants)}개 × 모델 {len(models)}개 = {runs}번 실행, 예상 비용 {note}")
        if not args.yes:
            print("실제 API를 호출하면 비용이 듭니다. 확인했다면 --yes를 붙여 다시 실행하세요. (--dry-run은 무료)")
            return 2

    out_dir = Path(args.out) if args.out else RESULTS_DIR / datetime.now().strftime("%Y%m%d_%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)

    summary, runs, details, confusions, tag_rows = [], [], [], {}, []
    for model in models:
        if args.dry_run:
            llm = FakeLLM(model=f"fake({model})")
        elif args.backend == "headless":
            llm = HeadlessLLM(model=model)
        else:
            llm = LLM(model=model, effort=args.effort)
        for variant in variants:
            variant_runs = []
            for repeat in range(1, args.repeats + 1):
                print(f"… {variant.name} / {model}" + (f" ({repeat}/{args.repeats})" if args.repeats > 1 else ""), flush=True)
                results = run_variant(rows, variant, llm, workers=args.workers)
                metrics = score(results)
                variant_runs.append({"variant": variant.name, "description": variant.description, "model": model,
                                     "dataset": args.dataset, "split": args.split, "effort": args.effort, "backend": args.backend,
                                     "dry_run": int(args.dry_run), "repeat": repeat, **metrics})
                tag_rows.extend({"variant": variant.name, "model": model, "repeat": repeat, **t_row} for t_row in by_tag(results))
                details.extend({"repeat": repeat, **row} for row in detail_rows(results, variant.name, model))
                for gold_label, counts in confusion(results).items():
                    confusions.setdefault(f"{variant.name.split('_')[0]}_{model.split('-')[1] if '-' in model else model}", {}) \
                        .setdefault(gold_label, Counter()).update(counts)
            runs.extend(variant_runs)
            row = aggregate(variant_runs) if args.repeats > 1 else {**variant_runs[0], "repeats": 1}
            summary.append(row)
    add_deltas(summary)

    write_csv(out_dir / "summary.csv", summary)
    if args.repeats > 1:
        write_csv(out_dir / "runs.csv", runs)
    write_csv(out_dir / "details.csv", details)
    tags = tag_table(tag_rows)
    write_csv(out_dir / "tags.csv", tags)
    write_excel(out_dir / "report.xlsx", summary, details, confusions, runs if args.repeats > 1 else None)
    print_summary(summary)
    print_tags(tags)
    if args.note:
        (out_dir / "note.txt").write_text(args.note, encoding="utf-8")
    print(f"\n저장: {out_dir}")
    if not args.dry_run and out_dir.parent == RESULTS_DIR:
        print(f"실행 기록: {write_run_log()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

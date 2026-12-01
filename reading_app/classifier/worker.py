"""Classify the messages users sent from the app, and save the results back.

Runs on YOUR computer (or a server), never inside the app: it needs the project's service key, which
can read and change every row. Keep that key in .env only.

    python -m classifier.worker --model claude-haiku-5-5 --variant v17 --limit 20 --yes
    python -m classifier.worker --report --export queue.csv        # what to look at first
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from . import taxonomy as t
from .evaluate import estimate_cost
from .llm import FakeLLM, LLM
from .pipeline import Outcome, classify
from .variants import Variant, resolve

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
KEY_NAMES = ("SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SECRET_KEY")


class Store(Protocol):
    def fetch_pending(self, limit: int, retry_failed: bool = False) -> list[dict]: ...
    def save(self, item_id: int, update: dict, retry_failed: bool = False) -> bool: ...
    def fetch_classified(self, limit: int) -> list[dict]: ...


# Settings -----------------------------------------------------------------------------------


def _setting(*names: str) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    if ENV_FILE.exists():
        from dotenv import dotenv_values

        values = dotenv_values(ENV_FILE)
        for name in names:
            value = (values.get(name) or "").strip()
            if value:
                return value
    return ""


def load_service_settings() -> tuple[str, str]:
    url, key = _setting("SUPABASE_URL"), _setting(*KEY_NAMES)
    if not url or not key:
        raise RuntimeError(
            "SUPABASE_URL과 SUPABASE_SERVICE_ROLE_KEY가 .env에 필요해요. "
            "서비스 키는 Supabase의 Project Settings > API에서 직접 복사해 .env에만 넣고, 앱이나 채팅에는 넣지 마세요."
        )
    return url, key


class SupabaseStore:
    def __init__(self, url: str, key: str):
        from supabase import create_client

        self.sb = create_client(url, key)

    @staticmethod
    def _statuses(retry_failed: bool) -> list[str]:
        return ["received", "failed"] if retry_failed else ["received"]

    def fetch_pending(self, limit: int, retry_failed: bool = False) -> list[dict]:
        res = (
            self.sb.table("feedback")
            .select("id,body,meta,created_at")
            .in_("status", self._statuses(retry_failed))
            .order("created_at")
            .limit(limit)
            .execute()
        )
        return res.data

    def save(self, item_id: int, update: dict, retry_failed: bool = False) -> bool:
        """Only rows still waiting are updated, so two workers can never classify the same message twice."""
        res = (
            self.sb.table("feedback")
            .update(update)
            .eq("id", item_id)
            .in_("status", self._statuses(retry_failed))
            .execute()
        )
        return bool(res.data)

    def fetch_all(self, limit: int) -> list[dict]:
        """Every message in any status, newest first (for the admin dashboard)."""
        res = (
            self.sb.table("feedback")
            .select("id,body,meta,status,type,area,severity,answerable,summary,suggested_reply,duplicate_of,"
                    "created_at,classified_at,classify_error,model,variant,cost_usd,classification")
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )
        return res.data

    def fetch_classified(self, limit: int) -> list[dict]:
        res = (
            self.sb.table("feedback")
            .select("id,body,meta,status,type,area,severity,answerable,summary,duplicate_of,created_at,classify_error")
            .in_("status", ["classified", "failed"])
            .order("created_at", desc=True)
            .limit(limit)
            .execute()
        )
        return res.data


# Turning an outcome into table columns ------------------------------------------------------------

# Exactly the classification columns of public.feedback (a test compares this with the SQL file).
UPDATE_COLUMNS = {
    "status", "type", "area", "severity", "answerable", "summary", "suggested_reply", "duplicate_of",
    "classification", "classify_error", "model", "variant", "cost_usd", "latency_ms", "classified_at",
}


def build_update(outcome: Outcome, model: str, variant: str, now: datetime | None = None) -> dict:
    now = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
    base = {
        "model": model,
        "variant": variant,
        "cost_usd": round(outcome.cost_usd, 6) if outcome.cost_usd is not None else None,
        "latency_ms": int(outcome.latency_ms),
        "classified_at": now,
    }
    parsed = outcome.parsed
    if parsed is None:
        return {**base, "status": "failed", "classify_error": (outcome.error or "알 수 없는 오류")[:300]}
    return {
        **base,
        "status": "classified",
        "type": parsed.type,
        "area": parsed.area,
        "severity": parsed.severity,
        "answerable": parsed.answerable,
        "summary": parsed.summary[:500],
        "suggested_reply": parsed.suggested_reply,
        "duplicate_of": parsed.duplicate_of,
        "classification": parsed.model_dump(mode="json"),
        "classify_error": None,
    }


# Processing -----------------------------------------------------------------------------------


def process(store: Store, llm, variant: Variant, model: str, limit: int = 20, write: bool = True,
            retry_failed: bool = False, workers: int = 3) -> list[dict]:
    """Classify up to `limit` waiting messages. Returns one summary dict per message."""
    items = store.fetch_pending(limit, retry_failed)

    def one(item: dict) -> dict:
        outcome = classify(item["body"], item.get("meta") or "", variant, llm)
        update = build_update(outcome, model, variant.name)
        saved = store.save(item["id"], update, retry_failed) if write else False
        return {"id": item["id"], "status": update["status"], "type": update.get("type"), "severity": update.get("severity"),
                "answerable": update.get("answerable"), "cost_usd": update["cost_usd"], "error": update.get("classify_error"),
                "saved": saved, "body": item["body"]}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(one, items))


# Report: what to read first --------------------------------------------------------------------------


def build_queue(rows: list[dict]) -> list[dict]:
    """Most serious first; messages that need more information and failures are listed after."""
    def key(row: dict):
        group = 0 if row["status"] == "classified" and row.get("answerable") else (1 if row["status"] == "classified" else 2)
        return (group, -(row.get("severity") or 0), row["created_at"])

    queue = []
    for row in sorted(rows, key=key):
        group = "처리 대기" if key(row)[0] == 0 else ("추가 정보 필요" if key(row)[0] == 1 else "분류 실패")
        queue.append({
            "id": row["id"], "group": group, "severity": row.get("severity"),
            "type": t.TYPE_KO.get(row.get("type"), ""), "area": t.AREA_KO.get(row.get("area"), ""),
            "summary": row.get("summary") or row.get("classify_error") or "", "duplicate_of": row.get("duplicate_of") or "",
            "created_at": row["created_at"], "body": row["body"],
        })
    return queue


def print_queue(queue: list[dict]) -> None:
    if not queue:
        print("분류된 문의가 없습니다.")
        return
    print(f"{'#':>5}  {'구분':<8}{'심각도':>4}  {'유형':<8}{'영역':<12}{'중복':<8} 요약")
    for row in queue:
        print(f"{row['id']:>5}  {row['group']:<8}{str(row['severity'] or '-'):>4}  {row['type']:<8}{row['area']:<12}"
              f"{row['duplicate_of']:<8} {row['summary'][:50]}")


def export_queue(path: Path, queue: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(queue[0]) if queue else ["id"])
        writer.writeheader()
        writer.writerows(queue)


# CLI ------------------------------------------------------------------------------------------


def main(argv: list[str] | None = None, store: Store | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", help="예: claude-haiku-5-5 (직접 고르세요. 비용이 달라요)")
    ap.add_argument("--variant", help="예: v17 (평가에서 가장 좋았던 것)")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--effort", default="low")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--retry-failed", action="store_true", help="분류에 실패했던 글도 다시 시도")
    ap.add_argument("--dry-run", action="store_true", help="저장하지 않고, 가짜 모델로 결과만 보기 (무료)")
    ap.add_argument("--yes", action="store_true", help="실제 API 호출 비용을 확인했음")
    ap.add_argument("--report", action="store_true", help="분류된 문의를 심각도 순으로 보기")
    ap.add_argument("--export", help="--report 결과를 CSV로 저장할 경로")
    args = ap.parse_args(argv)

    if store is None:
        try:
            store = SupabaseStore(*load_service_settings())
        except RuntimeError as ex:
            print(ex)
            return 1

    if args.report:
        queue = build_queue(store.fetch_classified(500))
        print_queue(queue)
        if args.export:
            export_queue(Path(args.export), queue)
            print(f"\n저장: {args.export}")
        return 0

    if not args.model or not args.variant:
        print("--model과 --variant를 직접 정해 주세요. (예: --model claude-haiku-5-5 --variant v17)")
        return 1
    variant = resolve([args.variant])[0]

    if not args.dry_run:
        pending = store.fetch_pending(args.limit, args.retry_failed)
        guess = estimate_cost([{"text": p["body"], "meta": p.get("meta") or ""} for p in pending], [variant], [args.model])
        note = f"약 ${guess:.3f}" if guess is not None else "가격표에 없는 모델이라 추정 불가"
        print(f"분류할 문의 {len(pending)}개, 변형 {variant.name}, 모델 {args.model}, 예상 비용 {note}")
        if not args.yes:
            print("실제 API를 호출하면 비용이 듭니다. 확인했다면 --yes를 붙여 다시 실행하세요. (--dry-run은 무료)")
            return 2

    llm = FakeLLM(model=f"fake({args.model})") if args.dry_run else LLM(model=args.model, effort=args.effort)
    results = process(store, llm, variant, args.model, args.limit, write=not args.dry_run,
                      retry_failed=args.retry_failed, workers=args.workers)
    for r in results:
        label = t.TYPE_KO.get(r["type"], "-")
        print(f"#{r['id']:<5} {r['status']:<10} {label:<8} 심각도 {r['severity'] or '-'}  {r['body'][:40]}" + (f"  ! {r['error']}" if r["error"] else ""))
    done = sum(1 for r in results if r["status"] == "classified")
    print(f"\n{len(results)}개 중 {done}개 분류, {len(results) - done}개 실패." + (" (저장하지 않음: dry-run)" if args.dry_run else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())

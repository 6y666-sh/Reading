"""Admin dashboard for the messages users send from the app (버그 제보, 문의, 기능 제안, 신고).

Runs on YOUR computer only:

    python -m admin.app            ->  http://127.0.0.1:8765

Why local: listing every user's messages needs the project's service key, which can read and change
every row. The key stays in .env and is read by this server only; it is never sent to the browser.

Safety rules built in:
  * binds to 127.0.0.1 and rejects any other Host header (DNS rebinding);
  * every POST needs a random token that only the page served by this server contains;
  * user text is shown with textContent, never as HTML (messages are untrusted input);
  * classifying costs money, so the page shows the estimate and asks first; one click handles at most
    MAX_PER_CLICK messages, and the model and variant are fixed below.
"""

from __future__ import annotations

import secrets
import threading
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from classifier import knowledge, taxonomy as t
from classifier.evaluate import estimate_cost
from classifier.llm import LLM
from classifier.variants import resolve
from classifier.worker import SupabaseStore, load_service_settings, process

MODEL = "claude-haiku-5-5"
VARIANT = "v17"  # v16 + "if it feels broken to the user, it is a bug" (operator rule); see classifier/README.md
MAX_PER_CLICK = 20
URGENT_SEVERITY = 4
HOST, PORT = "127.0.0.1", 8765
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
PAGE = Path(__file__).resolve().parent / "dashboard.html"


# Pure helpers (tested without a server) ----------------------------------------------------------


def row_group(row: dict) -> str:
    """new = waiting for classification, urgent, needs_info, done, failed."""
    status = row.get("status")
    if status == "received":
        return "new"
    if status == "failed":
        return "failed"
    if row.get("answerable") is False:
        return "needs_info"
    if (row.get("severity") or 0) >= URGENT_SEVERITY:
        return "urgent"
    return "done"


def summarize(rows: list[dict]) -> dict:
    counts = {"new": 0, "urgent": 0, "needs_info": 0, "failed": 0, "done": 0}
    for row in rows:
        counts[row_group(row)] += 1
    return {**counts, "total": len(rows)}


PENDING = "pending"  # not classified yet, so there is no type to group by


def type_key(row: dict) -> str:
    return row.get("type") if row.get("status") == "classified" and row.get("type") in t.TYPES else PENDING


def type_counts(rows: list[dict]) -> dict:
    """How many messages of each kind, and how many of those are urgent (severity 4-5 and answerable)."""
    counts = {key: {"total": 0, "urgent": 0} for key in [PENDING, *t.TYPES]}
    for row in rows:
        entry = counts[type_key(row)]
        entry["total"] += 1
        entry["urgent"] += row_group(row) == "urgent"
    return counts


def linked_issue(issue_id: str | None) -> dict | None:
    """The known issue a message was linked to, as the operator needs it: what it is, the fix, the fixed version."""
    if not issue_id:
        return None
    for issue in knowledge.load_kb()["known_issues"]:
        if issue["id"] == issue_id:
            return {key: issue.get(key) for key in ("id", "title", "status", "workaround", "fixed_in")}
    return {"id": issue_id, "title": "(지식 기반에 없는 ID)", "status": None, "workaround": None, "fixed_in": None}


def details_of(row: dict) -> dict:
    """Fields kept only in the full classification JSON: missing information, extracted facts, completeness."""
    data = row.get("classification") or {}
    extracted = data.get("extracted") or {}
    return {
        "missing_info": [str(x) for x in data.get("missing_info") or []],
        "completeness": data.get("completeness"),
        "device": extracted.get("device") or "",
        "app_version": extracted.get("app_version") or "",
        "steps": [str(x) for x in extracted.get("steps") or []],
        "error_message": extracted.get("error_message") or "",
    }


def present(row: dict) -> dict:
    group = row_group(row)
    return {
        **details_of(row),
        "issue": linked_issue(row.get("duplicate_of")),
        "id": row["id"],
        "group": group,
        "status": row.get("status"),
        "body": row.get("body") or "",
        "meta": row.get("meta") or "",
        "type": type_key(row),
        "type_ko": t.TYPE_KO.get(row.get("type"), ""),
        "area": row.get("area"),
        "area_ko": t.AREA_KO.get(row.get("area"), ""),
        "severity": row.get("severity"),
        "summary": row.get("summary") or "",
        "suggested_reply": row.get("suggested_reply") or "",
        "duplicate_of": row.get("duplicate_of") or "",
        "error": row.get("classify_error") or "",
        "created_at": row.get("created_at") or "",
        "cost_usd": float(row["cost_usd"]) if row.get("cost_usd") is not None else None,
    }


_ORDER = {"new": 0, "urgent": 1, "needs_info": 2, "failed": 3, "done": 4}


def ordered(rows: list[dict]) -> list[dict]:
    """New messages first, then the most serious; within a group the newest first."""
    out = [present(r) for r in rows]
    out.sort(key=lambda r: r["created_at"], reverse=True)
    out.sort(key=lambda r: (_ORDER[r["group"]], -(r["severity"] or 0)))
    return out


# App --------------------------------------------------------------------------------------------


class ClassifyRequest(BaseModel):
    retry_failed: bool = False
    confirm: bool = False


def create_app(store=None, llm_factory=None, allowed_hosts=ALLOWED_HOSTS) -> FastAPI:
    """`store`, `llm_factory` and `allowed_hosts` can be replaced in tests; by default they use Supabase and the real API."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    token = secrets.token_urlsafe(24)
    lock = app.state.classify_lock = threading.Lock()
    state = {"store": store}

    def get_store():
        if state["store"] is None:
            try:
                state["store"] = SupabaseStore(*load_service_settings())
            except RuntimeError as ex:
                raise HTTPException(503, str(ex)) from ex
        return state["store"]

    @app.middleware("http")
    async def only_local_hosts(request: Request, call_next):
        if request.headers.get("host", "") not in allowed_hosts:
            return HTMLResponse("허용되지 않은 주소입니다.", status_code=403)
        return await call_next(request)

    def need_token(x_admin_token: str = Header(default="")):
        if not secrets.compare_digest(x_admin_token, token):
            raise HTTPException(403, "잘못된 요청입니다. 페이지를 새로 고쳐 주세요.")

    @app.get("/", response_class=HTMLResponse)
    def index():
        return HTMLResponse(PAGE.read_text(encoding="utf-8").replace("__ADMIN_TOKEN__", token), headers={"Cache-Control": "no-store"})

    @app.get("/api/overview")
    def overview():
        rows = get_store().fetch_all(500)
        return {"counts": summarize(rows), "types": type_counts(rows), "items": ordered(rows), "model": MODEL, "variant": VARIANT}

    def pending(retry_failed: bool) -> list[dict]:
        return get_store().fetch_pending(MAX_PER_CLICK, retry_failed)

    @app.get("/api/estimate")
    def estimate(retry_failed: bool = False):
        items = pending(retry_failed)
        guess = estimate_cost([{"text": p["body"], "meta": p.get("meta") or ""} for p in items], resolve([VARIANT]), [MODEL])
        return {"count": len(items), "cost_usd": guess, "limit": MAX_PER_CLICK, "model": MODEL, "variant": VARIANT}

    @app.post("/api/classify", dependencies=[Depends(need_token)])
    def classify_now(body: ClassifyRequest):
        if not body.confirm:
            raise HTTPException(400, "비용을 확인한 뒤 다시 눌러 주세요.")
        if not lock.acquire(blocking=False):
            raise HTTPException(409, "이미 분류하는 중입니다.")
        try:
            variant = resolve([VARIANT])[0]
            try:
                llm = llm_factory() if llm_factory else LLM(model=MODEL, effort="low")
            except Exception as ex:  # a missing key or SDK must not crash the server
                raise HTTPException(503, f"API를 준비하지 못했어요: {ex}") from ex
            results = process(get_store(), llm, variant, MODEL, MAX_PER_CLICK, write=True, retry_failed=body.retry_failed)
        finally:
            lock.release()
        done = sum(1 for r in results if r["status"] == "classified")
        cost = sum(r["cost_usd"] or 0 for r in results)
        return {"processed": len(results), "classified": done, "failed": len(results) - done, "cost_usd": round(cost, 6)}

    return app


def main() -> None:
    import uvicorn

    print(f"관리자 대시보드: http://{HOST}:{PORT}  (이 컴퓨터에서만 열립니다. 끝내려면 Ctrl+C)")
    uvicorn.run(create_app(), host=HOST, port=PORT, log_level="warning")


if __name__ == "__main__":
    main()

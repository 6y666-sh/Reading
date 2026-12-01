"""Knowledge base lookups: used to inject context (v6) and as function-calling tools (v8)."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

KB_PATH = Path(__file__).resolve().parent / "data" / "knowledge_base.json"


@lru_cache(maxsize=1)
def load_kb() -> dict:
    return json.loads(KB_PATH.read_text(encoding="utf-8"))


# Everyday endings that appear in almost every sentence and say nothing about the topic.
STOP_PIECES = {
    "주세요", "해주세요", "있습니다", "합니다", "입니다", "됩니다", "습니다", "해요", "에요", "어요",
    "네요", "니다", "세요", "해서", "하는", "해도", "되는", "있는", "없는", "으로", "에서", "에게",
}
MIN_OVERLAP = 2  # one shared piece is usually a coincidence


def _tokens(text: str) -> set[str]:
    """Word pieces plus Korean character pairs, so "업로드가" still matches "업로드"."""
    words = re.findall(r"[0-9A-Za-z가-힣]+", text.lower())
    pieces: set[str] = set()
    for word in words:
        if len(word) >= 2:
            pieces.add(word)
        pieces.update(word[i : i + 2] for i in range(len(word) - 1))
    return pieces - STOP_PIECES


def search_known_issues(query: str, k: int = 3) -> list[dict]:
    """The k known issues that overlap most with the query. Deterministic, no model involved."""
    wanted = _tokens(query)
    scored = []
    for issue in load_kb()["known_issues"]:
        text = f"{issue['title']} {issue['summary']} {issue['workaround']}"
        overlap = len(wanted & _tokens(text))
        if overlap >= MIN_OVERLAP:
            scored.append((overlap, issue["id"], issue))
    scored.sort(key=lambda row: (-row[0], row[1]))
    return [issue for _, _, issue in scored[:k]]


def get_feature_info(feature: str) -> dict:
    """The rules of one feature area (photo, group, library, memo, ...)."""
    features = load_kb()["features"]
    if feature in features:
        return {"feature": feature, "rules": features[feature]}
    return {"feature": feature, "rules": None, "available_features": sorted(features)}


def render_context(query: str, k: int = 3) -> str:
    """Selected knowledge for the prompt (v6): only the entries that look relevant to this message."""
    issues = search_known_issues(query, k)
    if not issues:
        return "(관련된 알려진 이슈 없음)"
    lines = []
    for issue in issues:
        lines.append(
            f"- {issue['id']} [{issue['status']}] {issue['title']}\n"
            f"  요약: {issue['summary']}\n  해결 방법: {issue['workaround']}"
            + (f"\n  수정 버전: {issue['fixed_in']}" if issue.get("fixed_in") else "")
        )
    return "\n".join(lines)


# Function calling (v8) ---------------------------------------------------------------------

TOOLS = [
    {
        "name": "search_known_issues",
        "description": (
            "알려진 이슈와 자주 묻는 문제를 검색합니다. 메시지가 이미 알려진 문제와 같은지 "
            "(duplicate_of에 쓸 ID 확인), 또는 안내할 해결 방법이 있는지 볼 때 사용합니다."
        ),
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "검색할 핵심 단어나 문장"}},
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_feature_info",
        "description": "기능 영역(photo, group, library, memo, calendar, account, profile, search)의 정해진 규칙을 가져옵니다. 문의에 답하거나, 규칙대로 동작하는 것인지 확인할 때 사용합니다.",
        "strict": True,
        "input_schema": {
            "type": "object",
            "properties": {"feature": {"type": "string", "description": "기능 영역 이름"}},
            "required": ["feature"],
            "additionalProperties": False,
        },
    },
]


def run_tool(name: str, arguments: dict) -> str:
    """Execute one tool call and return JSON text for the tool_result block."""
    if name == "search_known_issues":
        result: object = search_known_issues(str(arguments.get("query", "")))
    elif name == "get_feature_info":
        result = get_feature_info(str(arguments.get("feature", "")))
    else:
        return json.dumps({"error": f"unknown tool: {name}"}, ensure_ascii=False)
    return json.dumps(result, ensure_ascii=False)

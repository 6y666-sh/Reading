"""Labels and JSON schemas shared by the prompts, the pipeline, and the evaluation.

All schemas are strict (additionalProperties false, every property required) so they work
with the API's structured outputs. Optional values are written as "string or null".
"""

from __future__ import annotations

TYPES = ["bug", "question", "suggestion", "report", "other"]
TYPE_KO = {"bug": "버그 제보", "question": "문의", "suggestion": "기능 제안", "report": "신고", "other": "기타"}

AREAS = ["account", "group", "library", "memo", "calendar", "profile", "photo", "search", "other"]
AREA_KO = {
    "account": "로그인·계정",
    "group": "모임",
    "library": "서재·책 등록",
    "memo": "감상평·답글",
    "calendar": "달력",
    "profile": "마이·프로필",
    "photo": "사진 업로드",
    "search": "책 검색",
    "other": "기타",
}

REPORT_REASONS = ["spam", "abuse", "spoiler", "copyright", "privacy", "other"]
REPORT_REASON_KO = {
    "spam": "스팸·광고",
    "abuse": "욕설·혐오",
    "spoiler": "스포일러",
    "copyright": "저작권",
    "privacy": "개인정보",
    "other": "기타",
}

SEVERITY_MIN, SEVERITY_MAX = 1, 5
SEVERITIES = list(range(SEVERITY_MIN, SEVERITY_MAX + 1))  # an enum: number ranges are not allowed in strict schemas


def _nullable(kind: str) -> dict:
    return {"type": [kind, "null"]}


def _string_list() -> dict:
    return {"type": "array", "items": {"type": "string"}}


# The fields pulled out of the message. Fields that do not apply to the type are null / empty.
EXTRACTED_PROPERTIES = {
    "steps": _string_list(),
    "expected": _nullable("string"),
    "actual": _nullable("string"),
    "error_message": _nullable("string"),
    "device": _nullable("string"),
    "question": _nullable("string"),
    "requested_feature": _nullable("string"),
    "report_reason": {"enum": REPORT_REASONS + [None]},
    "report_target": _nullable("string"),
}


def _object(properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _reasoning() -> dict:
    return {"reasoning": {"type": "string"}}


# Development-team fields (v14, lecture p65): the app version, and how complete a bug report is.
COMPLETENESS = [0, 1, 2]
DEV_EXTRACTED_PROPERTIES = {**EXTRACTED_PROPERTIES, "app_version": _nullable("string")}


def result_schema(with_reasoning: bool, dev_fields: bool = False, answerable_last: bool = False) -> dict:
    """The full classification result in one object (used by every non-chained variant)."""
    properties = {
        **(_reasoning() if with_reasoning else {}),  # first, so the model thinks before it answers
        "answerable": {"type": "boolean"},
        "missing_info": _string_list(),
        "type": {"enum": TYPES},
        "area": {"enum": AREAS},
        "severity": {"enum": SEVERITIES},
        "summary": {"type": "string"},
        "extracted": _object(DEV_EXTRACTED_PROPERTIES if dev_fields else EXTRACTED_PROPERTIES),
        "duplicate_of": _nullable("string"),
        "suggested_reply": _nullable("string"),
    }
    if dev_fields:
        # 0-2 for bug reports, null for everything else. "Number or null" needs anyOf in a strict schema.
        properties["completeness"] = {"anyOf": [{"enum": COMPLETENESS}, {"type": "null"}]}
    if answerable_last:
        properties["answerable"] = properties.pop("answerable")  # re-insert: dicts keep insertion order
    return _object(properties)


# Prompt chaining: three smaller steps instead of one big answer.


def triage_schema(with_reasoning: bool) -> dict:
    return _object(
        {
            **(_reasoning() if with_reasoning else {}),
            "answerable": {"type": "boolean"},
            "missing_info": _string_list(),
            "type": {"enum": TYPES},
            "area": {"enum": AREAS},
        }
    )


def extract_schema(with_reasoning: bool) -> dict:
    return _object(
        {
            **(_reasoning() if with_reasoning else {}),
            "summary": {"type": "string"},
            "extracted": _object(EXTRACTED_PROPERTIES),
            "duplicate_of": _nullable("string"),
            "suggested_reply": _nullable("string"),
        }
    )


def score_schema(with_reasoning: bool) -> dict:
    return _object(
        {
            **(_reasoning() if with_reasoning else {}),
            "severity": {"enum": SEVERITIES},
        }
    )


def dedupe_schema(with_reasoning: bool) -> dict:
    """The focused extra call: is a known issue the same problem, and what reply fits?"""
    return _object(
        {
            **(_reasoning() if with_reasoning else {}),
            "duplicate_of": _nullable("string"),
            "suggested_reply": _nullable("string"),
        }
    )


EMPTY_EXTRACTED = {
    "steps": [],
    "expected": None,
    "actual": None,
    "error_message": None,
    "device": None,
    "question": None,
    "requested_feature": None,
    "report_reason": None,
    "report_target": None,
}

"""Validation of what the model returned. The JSON schema asks for this shape; this checks it."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import taxonomy as t

TypeName = Literal[tuple(t.TYPES)]  # type: ignore[valid-type]
AreaName = Literal[tuple(t.AREAS)]  # type: ignore[valid-type]
ReasonName = Literal[tuple(t.REPORT_REASONS)]  # type: ignore[valid-type]


class Extracted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[str]
    expected: str | None
    actual: str | None
    error_message: str | None
    device: str | None
    question: str | None
    requested_feature: str | None
    report_reason: ReasonName | None
    report_target: str | None
    app_version: str | None = None  # v14 only


class Classification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reasoning: str | None = None
    answerable: bool
    missing_info: list[str]
    type: TypeName
    area: AreaName
    severity: int = Field(ge=t.SEVERITY_MIN, le=t.SEVERITY_MAX)
    summary: str
    extracted: Extracted
    duplicate_of: str | None
    suggested_reply: str | None
    completeness: int | None = Field(default=None, ge=0, le=2)  # v14 only: 0-2 for bug reports


def validate_result(data: object) -> tuple[Classification | None, str | None]:
    """(parsed, None) when valid, otherwise (None, a short reason)."""
    try:
        return Classification.model_validate(data), None
    except ValidationError as ex:
        first = ex.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        return None, f"{where}: {first['msg']}"

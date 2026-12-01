"""Run one message through a variant and return everything the evaluation needs."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from . import knowledge, prompts, taxonomy as t
from .llm import Call
from .schemas import Classification, validate_result
from .variants import Variant

MAX_TOOL_ROUNDS = 3  # a loop that never ends would cost money, so cap it


@dataclass
class Outcome:
    variant: str
    data: dict | None = None            # the answer as a dict (before validation)
    parsed: Classification | None = None
    json_valid: bool = False            # the text was strict JSON as is (no cleanup needed)
    schema_valid: bool = False          # it also has exactly the fields and values we asked for
    error: str | None = None
    calls: list[Call] = field(default_factory=list)

    @property
    def cost_usd(self) -> float | None:
        costs = [c.cost_usd for c in self.calls]
        return None if any(c is None for c in costs) else sum(costs)

    @property
    def latency_ms(self) -> float:
        return sum(c.latency_ms for c in self.calls)  # calls in a chain or tool loop run one after another

    @property
    def input_tokens(self) -> int:
        return sum(c.input_tokens + c.cache_write_tokens + c.cache_read_tokens for c in self.calls)

    @property
    def cache_read_tokens(self) -> int:
        return sum(c.cache_read_tokens for c in self.calls)

    @property
    def output_tokens(self) -> int:
        return sum(c.output_tokens for c in self.calls)


def parse_json(text: str) -> tuple[dict | None, bool]:
    """(data, strict). strict is True only when the text was valid JSON without any cleanup."""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data, True
    except (json.JSONDecodeError, TypeError):
        pass
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    found = re.search(r"\{.*\}", cleaned, re.S)
    if found:
        try:
            data = json.loads(found.group(0))
            if isinstance(data, dict):
                return data, False
        except json.JSONDecodeError:
            pass
    return None, False


def _finish(outcome: Outcome, text: str) -> Outcome:
    outcome.data, outcome.json_valid = parse_json(text)
    if outcome.data is None:
        outcome.error = outcome.error or "JSON을 읽을 수 없음"
        return outcome
    outcome.parsed, reason = validate_result(outcome.data)
    outcome.schema_valid = outcome.parsed is not None
    if reason:
        outcome.error = f"스키마 불일치 ({reason})"
    return outcome


def _tool_results(call: Call) -> list[dict]:
    return [
        {"type": "tool_result", "tool_use_id": use["id"], "content": knowledge.run_tool(use["name"], use["input"])}
        for use in call.tool_uses
    ]


def _dedupe(message: str, meta: str, v: Variant, llm, outcome: Outcome) -> None:
    """v10: when the knowledge search finds candidates, one focused call decides if any is the same problem.

    It only touches duplicate_of and suggested_reply. If the extra call fails the classification stays as it was."""
    candidates = knowledge.search_known_issues(message)
    if not candidates or outcome.parsed is None:
        return
    call = llm.call(
        system=prompts.dedupe_system(),
        messages=[{"role": "user", "content": prompts.dedupe_user(message, meta, candidates)}],
        schema=t.dedupe_schema(v.cot),
        cache=v.cache,
    )
    outcome.calls.append(call)
    if call.error:
        return
    data, _ = parse_json(call.text)
    if not data:
        return
    chosen = data.get("duplicate_of")
    if chosen not in {c["id"] for c in candidates}:  # an ID the search did not offer is never accepted
        return
    merged = dict(outcome.data or {})
    merged["duplicate_of"] = chosen
    if data.get("suggested_reply"):
        merged["suggested_reply"] = data["suggested_reply"]
    parsed, _ = validate_result(merged)
    if parsed is not None:
        outcome.data, outcome.parsed = merged, parsed


def _single(message: str, meta: str, v: Variant, llm) -> Outcome:
    outcome = Outcome(variant=v.name)
    if v.use_system:
        system = prompts.system_prompt(v)
        content = prompts.user_prompt(v, message, meta)
    else:
        system = None
        content = prompts.baseline_prompt(v, message, meta)
    schema = t.result_schema(v.cot, v.dev_fields, v.answerable_last) if v.structured else None
    tools = knowledge.TOOLS if v.tools else None
    messages: list[dict] = [{"role": "user", "content": content}]
    cache = v.cache and system is not None  # without a system prompt the prefix is not stable

    for _ in range(MAX_TOOL_ROUNDS + 1):
        call = llm.call(system=system, messages=messages, schema=schema, tools=tools, cache=cache)
        outcome.calls.append(call)
        if call.error:
            outcome.error = call.error
            return outcome
        if not call.tool_uses:
            outcome = _finish(outcome, call.text)
            if v.dedupe:
                _dedupe(message, meta, v, llm, outcome)
            return outcome
        messages.append({"role": "assistant", "content": call.assistant_content})
        messages.append({"role": "user", "content": _tool_results(call)})
    outcome.error = "도구 호출이 너무 많이 이어짐"
    return outcome


def _step(name: str, message: str, meta: str, v: Variant, llm, earlier: dict, schema: dict, outcome: Outcome) -> dict | None:
    call = llm.call(
        system=prompts.chain_system(name, v),
        messages=[{"role": "user", "content": prompts.chain_user(name, v, message, meta, earlier)}],
        schema=schema,
        cache=v.cache,
    )
    outcome.calls.append(call)
    if call.error:
        outcome.error = f"{name}: {call.error}"
        return None
    data, strict = parse_json(call.text)
    if data is None:
        outcome.error = f"{name}: JSON을 읽을 수 없음"
        return None
    outcome.json_valid = outcome.json_valid and strict if outcome.calls[:-1] else strict
    return data


def _chain(message: str, meta: str, v: Variant, llm) -> Outcome:
    """Triage -> extract -> score. Each step sees only what it needs plus the earlier steps' results."""
    outcome = Outcome(variant=v.name)
    merged: dict = {}

    triage = _step("triage", message, meta, v, llm, merged, t.triage_schema(v.cot), outcome)
    if triage is None:
        return outcome
    merged.update({k: triage[k] for k in triage if k != "reasoning"})

    extract = _step("extract", message, meta, v, llm, merged, t.extract_schema(v.cot), outcome)
    if extract is None:
        return outcome
    merged.update({k: extract[k] for k in extract if k != "reasoning"})

    if merged.get("answerable") and merged.get("type") != "other":
        score = _step("score", message, meta, v, llm, merged, t.score_schema(v.cot), outcome)
        if score is None:
            return outcome
        merged["severity"] = score.get("severity")
    else:
        merged["severity"] = t.SEVERITY_MIN  # nothing to rank: not actionable feedback

    outcome.data = merged
    outcome.parsed, reason = validate_result(merged)
    outcome.schema_valid = outcome.parsed is not None
    if reason:
        outcome.error = f"스키마 불일치 ({reason})"
    return outcome


def classify(message: str, meta: str, variant: Variant, llm) -> Outcome:
    """The one entry point: pick the chain or the single-call path by variant."""
    if variant.chain:
        return _chain(message, meta, variant, llm)
    return _single(message, meta, variant, llm)

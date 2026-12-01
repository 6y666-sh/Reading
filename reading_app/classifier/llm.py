"""One place that talks to Claude. Everything the evaluation needs (tokens, cache use, latency,
cost) is recorded on the returned Call. FakeLLM below has the same interface and costs nothing."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_MODEL = "claude-opus-5-5"
# Thinking tokens count toward this limit. 2000 truncated one answer in ~440 real calls (a tool-using run), so it is
# 4000 now. Unused tokens cost nothing: this only sets the ceiling.
DEFAULT_MAX_TOKENS = 4000

# USD per 1M tokens: (input, output, cache read). Cache writes cost 1.25x the input price (5-minute cache).
# Source: the model table in the Claude API docs (cached 2026-11-03). Haiku 5.5 cache read is an estimate.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
CACHE_WRITE_MULTIPLIER = 1.25


def cost_usd(model: str, input_tokens: int, output_tokens: int, cache_write: int = 0, cache_read: int = 0) -> float | None:
    prices = PRICES.get(model)
    if prices is None:
        return None
    price_in, price_out, price_cache_read = prices
    total = (
        input_tokens * price_in
        + cache_write * price_in * CACHE_WRITE_MULTIPLIER
        + cache_read * price_cache_read
        + output_tokens * price_out
    )
    return total / 1_000_000


@dataclass
class Call:
    model: str
    text: str = ""
    tool_uses: list[dict] = field(default_factory=list)  # [{"id", "name", "input"}]
    assistant_content: list = field(default_factory=list)  # blocks to send back in a tool loop
    stop_reason: str = ""
    latency_ms: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float | None = 0.0
    error: str | None = None


def load_api_key() -> str:
    """ANTHROPIC_API_KEY from the environment or the project's .env file."""
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        return key
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if env_file.exists():
        from dotenv import dotenv_values

        return (dotenv_values(env_file).get("ANTHROPIC_API_KEY") or "").strip()
    return ""


class LLM:
    def __init__(self, model: str = DEFAULT_MODEL, effort: str | None = "low", max_tokens: int = DEFAULT_MAX_TOKENS, client=None):
        import anthropic

        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        if client is None:
            key = load_api_key()
            if not key:
                raise RuntimeError("ANTHROPIC_API_KEY가 없습니다. .env 파일에 ANTHROPIC_API_KEY=... 를 넣어 주세요.")
            client = anthropic.Anthropic(api_key=key)
        self.client = client
        self._anthropic = anthropic

    def call(self, *, system: str | None, messages: list[dict], schema: dict | None = None,
             tools: list[dict] | None = None, cache: bool = True) -> Call:
        kwargs: dict = {"model": self.model, "max_tokens": self.max_tokens, "messages": messages}
        if system:
            block = {"type": "text", "text": system}
            if cache:
                block["cache_control"] = {"type": "ephemeral"}  # everything up to here is the cacheable prefix
            kwargs["system"] = [block]
        output_config: dict = {}
        if schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        if self.effort:
            output_config["effort"] = self.effort
        if output_config:
            kwargs["output_config"] = output_config
        if tools:
            kwargs["tools"] = tools  # tool_choice stays "auto": forcing a tool is rejected by these models

        record = Call(model=self.model)
        started = time.perf_counter()
        try:
            response = self.client.messages.create(**kwargs)
        except self._anthropic.APIStatusError as ex:
            record.error = f"HTTP {ex.status_code}: {getattr(ex, 'message', ex)}"
            record.latency_ms = (time.perf_counter() - started) * 1000
            return record
        except self._anthropic.APIConnectionError as ex:
            record.error = f"connection: {ex}"
            record.latency_ms = (time.perf_counter() - started) * 1000
            return record
        record.latency_ms = (time.perf_counter() - started) * 1000
        record.stop_reason = response.stop_reason or ""
        usage = response.usage
        record.input_tokens = usage.input_tokens or 0
        record.output_tokens = usage.output_tokens or 0
        record.cache_write_tokens = usage.cache_creation_input_tokens or 0
        record.cache_read_tokens = usage.cache_read_input_tokens or 0
        record.cost_usd = cost_usd(
            self.model, record.input_tokens, record.output_tokens, record.cache_write_tokens, record.cache_read_tokens
        )
        record.assistant_content = response.content
        for block in response.content:
            if block.type == "text":
                record.text = block.text
            elif block.type == "tool_use":
                record.tool_uses.append({"id": block.id, "name": block.name, "input": block.input})
        if record.stop_reason == "refusal":
            record.error = "refusal"
        elif record.stop_reason == "max_tokens":
            record.error = "max_tokens: 답이 중간에 잘렸습니다"
        return record


# A stand-in for dry runs and tests ----------------------------------------------------------


class HeadlessLLM:
    """Same interface as LLM, but runs Claude Code in headless mode (`claude -p`) on the signed-in Claude plan
    instead of an API key. For local evaluation only; the app's worker and dashboard use the API.

    Differences from the API backend, so results are not directly comparable:
    - Claude Code runs the tool loop itself; the lookup tools reach it through classifier/mcp_server.py.
      The pipeline therefore sees one call per message, with the tools already used.
    - cost_usd is what Claude Code reports as the API-equivalent cost; the plan is billed differently.
    - latency includes starting the CLI and the MCP server.
    - The system prompt replaces Claude Code's own; cache markers are not under our control.
    """

    TOOL_NAMES = ("mcp__kb__search_known_issues", "mcp__kb__get_feature_info")

    def __init__(self, model: str = DEFAULT_MODEL, timeout: float = 240, cli: str | None = None, runner=None):
        self.model = model
        self.timeout = timeout
        self.cli = cli or shutil.which("claude") or "claude"
        self.runner = runner or subprocess.run  # replaced in tests

    def command(self, system: str | None, schema: dict | None, tools: bool) -> list[str]:
        cmd = [self.cli, "-p", "--output-format", "json", "--model", self.model,
               "--tools", "", "--strict-mcp-config", "--no-session-persistence",
               "--setting-sources", "", "--disable-slash-commands"]
        if system:
            cmd += ["--system-prompt", system]
        if schema:
            cmd += ["--json-schema", json.dumps(schema, ensure_ascii=False)]
        if tools:
            root = Path(__file__).resolve().parent.parent
            server = {"command": sys.executable, "args": ["-m", "classifier.mcp_server"], "env": {"PYTHONPATH": str(root)}}
            cmd += ["--mcp-config", json.dumps({"mcpServers": {"kb": server}}),
                    "--allowedTools", ",".join(self.TOOL_NAMES), "--permission-mode", "dontAsk"]
        return cmd

    @staticmethod
    def _prompt(messages: list[dict]) -> str:
        content = messages[-1]["content"]
        if isinstance(content, str):
            return content
        return "\n".join(block.get("text", "") for block in content if isinstance(block, dict))

    def call(self, *, system: str | None, messages: list[dict], schema: dict | None = None,
             tools: list[dict] | None = None, cache: bool = True) -> Call:
        record = Call(model=self.model)
        env = {k: v for k, v in os.environ.items() if k != "ANTHROPIC_API_KEY"}  # use the signed-in plan, never a key
        started = time.perf_counter()
        try:
            done = self.runner(self.command(system, schema, bool(tools)), input=self._prompt(messages),
                               capture_output=True, text=True, timeout=self.timeout, env=env)
        except FileNotFoundError:
            record.error = "claude 명령을 찾을 수 없어요. Claude Code가 설치되어 있는지 확인하세요."
            return record
        except subprocess.TimeoutExpired:
            record.error = f"헤드리스 호출이 {self.timeout:.0f}초 안에 끝나지 않았어요."
            return record
        record.latency_ms = (time.perf_counter() - started) * 1000
        try:
            out = json.loads(done.stdout)
        except (json.JSONDecodeError, TypeError):
            record.error = f"헤드리스 출력이 JSON이 아니에요 (exit {done.returncode}): {(done.stderr or done.stdout or '')[:200]}"
            return record
        usage = out.get("usage") or {}
        record.input_tokens = int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_input_tokens") or 0) \
            + int(usage.get("cache_creation_input_tokens") or 0)
        record.output_tokens = int(usage.get("output_tokens") or 0)
        record.cache_read_tokens = int(usage.get("cache_read_input_tokens") or 0)
        record.cache_write_tokens = int(usage.get("cache_creation_input_tokens") or 0)
        record.cost_usd = out.get("total_cost_usd")
        record.stop_reason = str(out.get("stop_reason") or "")
        if out.get("is_error"):
            record.error = f"헤드리스 오류: {str(out.get('result') or out.get('subtype'))[:200]}"
            return record
        structured = out.get("structured_output")
        record.text = json.dumps(structured, ensure_ascii=False) if structured is not None else str(out.get("result") or "")
        return record


class FakeLLM:
    """Same interface as LLM. It answers with simple keyword rules, so the whole pipeline and the
    evaluation can be exercised for free. It is NOT a measure of what Claude would score."""

    def __init__(self, model: str = "fake-model", latency_ms: float = 5.0):
        self.model = model
        self.latency_ms = latency_ms
        self.calls: list[dict] = []

    @staticmethod
    def _decide(text: str) -> dict:
        t = text.strip()
        extracted = {"steps": [], "expected": None, "actual": None, "error_message": None, "device": None,
                     "question": None, "requested_feature": None, "report_reason": None, "report_target": None}
        base = {"answerable": True, "missing_info": [], "type": "other", "area": "other", "severity": 1,
                "summary": t[:40], "extracted": extracted, "duplicate_of": None, "suggested_reply": None}
        if len(t) < 8:
            return {**base, "answerable": False, "missing_info": ["무슨 문제인지"], "summary": "정보 부족",
                    "suggested_reply": "어떤 화면에서 어떤 문제인지 알려 주세요."}
        area = "other"
        for key, words in {"photo": ("사진", "업로드"), "group": ("모임", "초대"), "memo": ("감상평", "답글"),
                           "calendar": ("달력",), "library": ("책", "서재"), "account": ("로그인", "가입")}.items():
            if any(w in t for w in words):
                area = key
                break
        if any(w in t for w in ("신고", "스포", "전화번호", "욕설")):
            reason = "spoiler" if "스포" in t else ("privacy" if "전화번호" in t else "abuse")
            return {**base, "type": "report", "area": area, "severity": 2 if reason == "spoiler" else 4,
                    "extracted": {**extracted, "report_reason": reason}}
        if any(w in t for w in ("좋겠", "있으면", "추가해", "만들어 주")):
            return {**base, "type": "suggestion", "area": area, "extracted": {**extracted, "requested_feature": t[:30]}}
        if "?" in t or any(w in t for w in ("인가요", "어떻게", "되나요", "알려 주")):
            return {**base, "type": "question", "area": area, "extracted": {**extracted, "question": t[:30]}}
        if any(w in t for w in ("안 돼", "안돼", "오류", "멈춰", "안 올라", "실패", "반응이 없", "안 보여", "에러")):
            return {**base, "type": "bug", "area": area, "severity": 3, "extracted": {**extracted, "actual": t[:30]}}
        return base

    @staticmethod
    def _message_text(content: str) -> str:
        found = re.search(r"<message>\n?(.*?)\n?</message>", content, re.S)
        return found.group(1) if found else content

    def call(self, *, system: str | None, messages: list[dict], schema: dict | None = None,
             tools: list[dict] | None = None, cache: bool = True) -> Call:
        self.calls.append({"system": system, "messages": messages, "schema": schema, "tools": bool(tools)})
        first = messages[0]["content"]
        text = self._message_text(first if isinstance(first, str) else str(first))
        record = Call(model=self.model, latency_ms=self.latency_ms,
                      input_tokens=int((len(system or "") + len(str(messages))) / 1.6), output_tokens=120)
        record.cost_usd = 0.0
        has_tool_result = any(isinstance(m["content"], list) and m["content"] and
                              isinstance(m["content"][0], dict) and m["content"][0].get("type") == "tool_result"
                              for m in messages if m["role"] == "user")
        if tools and not has_tool_result:
            record.tool_uses = [{"id": "toolu_fake_1", "name": "search_known_issues", "input": {"query": text}}]
            record.assistant_content = [{"type": "tool_use", "id": "toolu_fake_1", "name": "search_known_issues",
                                         "input": {"query": text}}]
            record.stop_reason = "tool_use"
            return record
        decided = self._decide(text)
        properties = (schema or {}).get("properties", {})
        # Chained steps ask for part of the answer: return only the keys that were asked for.
        if properties and "type" not in properties and "severity" not in properties and "summary" not in properties:
            decided = {k: v for k, v in decided.items() if k in properties}
        elif properties:
            decided = {k: v for k, v in decided.items() if k in properties} or decided
        if "reasoning" in properties:
            decided = {"reasoning": "규칙에 따라 판단함", **decided}
        record.text = json.dumps(decided, ensure_ascii=False)
        record.stop_reason = "end_turn"
        return record

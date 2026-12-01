import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from classifier import knowledge, pipeline, taxonomy as t  # noqa: E402
from classifier.llm import LLM, Call, FakeLLM, cost_usd  # noqa: E402
from classifier.variants import VARIANTS  # noqa: E402

MSG = "사진이 안 올라가요 업로드 실패했어요"


def result(**over):
    base = {"answerable": True, "missing_info": [], "type": "bug", "area": "photo", "severity": 3, "summary": "s",
            "extracted": dict(t.EMPTY_EXTRACTED), "duplicate_of": None, "suggested_reply": None}
    base.update(over)
    return base


# cost ------------------------------------------------------------------------------------------


def test_cost_uses_cache_prices():
    plain = cost_usd("claude-opus-5-5", 1000, 100)
    assert plain == pytest.approx((1000 * 4 + 100 * 20) / 1e6)
    cached = cost_usd("claude-opus-5-5", 100, 100, cache_write=0, cache_read=900)
    assert cached < plain                                   # reading from cache is cheaper
    written = cost_usd("claude-opus-5-5", 0, 0, cache_write=1000)
    assert written == pytest.approx(1000 * 4 * 1.25 / 1e6)  # writing costs 25% extra
    assert cost_usd("no-such-model", 1, 1) is None


# the request LLM.call builds ----------------------------------------------------------------------


class StubClient:
    def __init__(self, response=None, error=None):
        self.sent = []
        self.response = response
        self.error = error
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.sent.append(kwargs)
        if self.error:
            raise self.error
        return self.response


def stub_response(text='{"a": 1}', stop="end_turn", content=None, usage=None):
    block = SimpleNamespace(type="text", text=text)
    usage = usage or SimpleNamespace(input_tokens=500, output_tokens=60, cache_creation_input_tokens=200, cache_read_input_tokens=1000)
    return SimpleNamespace(content=content or [block], stop_reason=stop, usage=usage)


class StatusError(Exception):
    def __init__(self, status_code, message="boom"):
        self.status_code, self.message = status_code, message


class ConnError(Exception):
    pass


def make_llm(client, **kw):
    llm = LLM(model="claude-haiku-5-5", client=client, **kw)
    llm._anthropic = SimpleNamespace(APIStatusError=StatusError, APIConnectionError=ConnError)
    return llm


def test_request_marks_the_system_prompt_for_caching_and_asks_for_a_schema():
    client = StubClient(stub_response())
    schema = t.result_schema(False)
    make_llm(client, effort="low").call(system="SYSTEM", messages=[{"role": "user", "content": "hi"}], schema=schema)
    sent = client.sent[0]
    assert sent["system"] == [{"type": "text", "text": "SYSTEM", "cache_control": {"type": "ephemeral"}}]
    assert sent["output_config"] == {"format": {"type": "json_schema", "schema": schema}, "effort": "low"}
    assert sent["model"] == "claude-haiku-5-5" and sent["max_tokens"] > 0


def test_request_never_sends_settings_these_models_reject():
    client = StubClient(stub_response())
    make_llm(client).call(system="S", messages=[{"role": "user", "content": "hi"}], tools=knowledge.TOOLS)
    sent = client.sent[0]
    for forbidden in ("temperature", "top_p", "top_k", "thinking", "tool_choice"):
        assert forbidden not in sent
    assert sent["tools"] == knowledge.TOOLS


def test_cache_can_be_switched_off_and_no_system_means_no_system_field():
    client = StubClient(stub_response())
    llm = make_llm(client)
    llm.call(system="S", messages=[{"role": "user", "content": "hi"}], cache=False)
    assert "cache_control" not in client.sent[0]["system"][0]
    llm.call(system=None, messages=[{"role": "user", "content": "hi"}])
    assert "system" not in client.sent[1]


def test_usage_and_cost_are_recorded():
    call = make_llm(StubClient(stub_response())).call(system="S", messages=[{"role": "user", "content": "hi"}])
    assert (call.input_tokens, call.output_tokens, call.cache_write_tokens, call.cache_read_tokens) == (500, 60, 200, 1000)
    assert call.cost_usd == pytest.approx(cost_usd("claude-haiku-5-5", 500, 60, 200, 1000))
    assert call.text == '{"a": 1}' and call.latency_ms >= 0 and call.error is None


def test_refusal_truncation_and_api_errors_become_call_errors_not_crashes():
    llm = make_llm(StubClient(stub_response(stop="refusal")))
    assert llm.call(system="S", messages=[{"role": "user", "content": "x"}]).error == "refusal"
    llm = make_llm(StubClient(stub_response(stop="max_tokens")))
    assert "max_tokens" in llm.call(system="S", messages=[{"role": "user", "content": "x"}]).error
    llm = make_llm(StubClient(error=StatusError(429, "slow down")))
    assert "429" in llm.call(system="S", messages=[{"role": "user", "content": "x"}]).error
    llm = make_llm(StubClient(error=ConnError("offline")))
    assert "connection" in llm.call(system="S", messages=[{"role": "user", "content": "x"}]).error


def test_tool_use_blocks_are_collected():
    use = SimpleNamespace(type="tool_use", id="tu_1", name="search_known_issues", input={"query": "q"})
    call = make_llm(StubClient(stub_response(stop="tool_use", content=[use]))).call(system="S", messages=[{"role": "user", "content": "x"}])
    assert call.tool_uses == [{"id": "tu_1", "name": "search_known_issues", "input": {"query": "q"}}]
    assert call.assistant_content == [use]


# pipeline with a scripted model ----------------------------------------------------------------------


class Scripted:
    """Returns the next prepared Call each time, and remembers what it was asked."""

    def __init__(self, *calls):
        self.queue = list(calls)
        self.requests = []

    def call(self, **kwargs):
        self.requests.append(kwargs)
        return self.queue.pop(0)


def ok(data, **kw):
    return Call(model="m", text=json.dumps(data, ensure_ascii=False), stop_reason="end_turn", cost_usd=0.01, latency_ms=10, **kw)


def test_single_call_returns_a_validated_result():
    llm = Scripted(ok(result()))
    out = pipeline.classify(MSG, "", VARIANTS["v2_schema"], llm)
    assert out.schema_valid and out.json_valid and out.parsed.type == "bug" and out.error is None
    assert len(out.calls) == 1 and out.cost_usd == pytest.approx(0.01)
    request = llm.requests[0]
    assert request["schema"] == t.result_schema(False) and request["cache"] is True


def test_baseline_sends_no_system_prompt_and_does_not_cache():
    llm = Scripted(ok(result()))
    pipeline.classify(MSG, "", VARIANTS["v0_baseline"], llm)
    assert llm.requests[0]["system"] is None and llm.requests[0]["schema"] is None and llm.requests[0]["cache"] is False


def test_baseline_text_with_code_fences_is_read_but_flagged_as_not_strict():
    fenced = Call(model="m", text="결과입니다:\n```json\n" + json.dumps(result(), ensure_ascii=False) + "\n```", stop_reason="end_turn")
    out = pipeline.classify(MSG, "", VARIANTS["v0_baseline"], Scripted(fenced))
    assert out.schema_valid is True and out.json_valid is False  # the cleanup is what structured outputs would remove


def test_invalid_json_and_wrong_shape_are_reported():
    out = pipeline.classify(MSG, "", VARIANTS["v1_system"], Scripted(Call(model="m", text="모르겠어요", stop_reason="end_turn")))
    assert out.parsed is None and not out.json_valid and out.error
    out = pipeline.classify(MSG, "", VARIANTS["v1_system"], Scripted(ok(result(severity=99))))
    assert out.json_valid and not out.schema_valid and "스키마" in out.error


def test_a_failed_call_stops_the_run_with_its_error():
    out = pipeline.classify(MSG, "", VARIANTS["v2_schema"], Scripted(Call(model="m", error="HTTP 500: down")))
    assert out.error == "HTTP 500: down" and out.parsed is None and len(out.calls) == 1


def tool_call(query="사진 업로드"):
    return Call(model="m", stop_reason="tool_use", assistant_content=["assistant-blocks"], cost_usd=0.01,
                tool_uses=[{"id": "tu_1", "name": "search_known_issues", "input": {"query": query}}])


def test_tool_loop_runs_the_tool_and_sends_the_result_back():
    llm = Scripted(tool_call(), ok(result(duplicate_of="KI-001")))
    out = pipeline.classify(MSG, "", VARIANTS["v8_tools"], llm)
    assert out.parsed.duplicate_of == "KI-001" and len(out.calls) == 2
    second = llm.requests[1]["messages"]
    assert second[1] == {"role": "assistant", "content": ["assistant-blocks"]}
    block = second[2]["content"][0]
    assert block["type"] == "tool_result" and block["tool_use_id"] == "tu_1" and "KI-001" in block["content"]
    assert llm.requests[0]["tools"] == knowledge.TOOLS


def test_tool_loop_is_capped_so_it_cannot_run_forever():
    llm = Scripted(*[tool_call() for _ in range(pipeline.MAX_TOOL_ROUNDS + 1)])
    out = pipeline.classify(MSG, "", VARIANTS["v8_tools"], llm)
    assert "도구 호출" in out.error and len(out.calls) == pipeline.MAX_TOOL_ROUNDS + 1


def test_chain_runs_three_steps_and_merges_them():
    triage = {"answerable": True, "missing_info": [], "type": "bug", "area": "photo"}
    extract = {"summary": "사진 업로드 실패", "extracted": dict(t.EMPTY_EXTRACTED), "duplicate_of": "KI-001", "suggested_reply": None}
    llm = Scripted(ok(triage), ok(extract), ok({"severity": 3}))
    out = pipeline.classify(MSG, "", VARIANTS["v7_chain"], llm)
    assert out.schema_valid and out.parsed.type == "bug" and out.parsed.severity == 3 and out.parsed.duplicate_of == "KI-001"
    assert [r["schema"]["properties"].keys() for r in llm.requests] == [
        t.triage_schema(True)["properties"].keys(), t.extract_schema(True)["properties"].keys(), t.score_schema(True)["properties"].keys()]
    assert "<앞 단계 결과>" in llm.requests[2]["messages"][0]["content"]


def test_chain_skips_scoring_for_non_actionable_messages():
    triage = {"answerable": True, "missing_info": [], "type": "other", "area": "other"}
    extract = {"summary": "잡담", "extracted": dict(t.EMPTY_EXTRACTED), "duplicate_of": None, "suggested_reply": None}
    llm = Scripted(ok(triage), ok(extract))
    out = pipeline.classify("오늘 날씨 좋네요", "", VARIANTS["v7_chain"], llm)
    assert len(out.calls) == 2 and out.parsed.severity == 1


def test_chain_stops_if_a_step_fails():
    llm = Scripted(Call(model="m", error="HTTP 500"))
    out = pipeline.classify(MSG, "", VARIANTS["v7_chain"], llm)
    assert "triage" in out.error and out.parsed is None and len(out.calls) == 1


def test_outcome_totals_add_up_across_calls():
    a = Call(model="m", input_tokens=10, cache_read_tokens=90, output_tokens=5, latency_ms=100, cost_usd=0.5)
    b = Call(model="m", input_tokens=20, cache_write_tokens=30, output_tokens=7, latency_ms=50, cost_usd=0.25)
    out = pipeline.Outcome(variant="x", calls=[a, b])
    assert out.input_tokens == 150 and out.output_tokens == 12 and out.latency_ms == 150 and out.cost_usd == 0.75
    assert out.cache_read_tokens == 90
    assert pipeline.Outcome(variant="x", calls=[Call(model="m", cost_usd=None)]).cost_usd is None


# the fake model keeps the dry run honest -----------------------------------------------------------------


def test_fake_llm_runs_every_variant_without_errors():
    llm = FakeLLM()
    for v in VARIANTS.values():
        out = pipeline.classify(MSG, "화면: 마이", v, llm)
        assert out.schema_valid, (v.name, out.error)


def test_default_token_ceiling_leaves_room_for_thinking_and_a_tool_loop():
    from classifier.llm import DEFAULT_MAX_TOKENS

    client = StubClient(stub_response())
    make_llm(client).call(system="S", messages=[{"role": "user", "content": "x"}])
    assert DEFAULT_MAX_TOKENS >= 4000 and client.sent[0]["max_tokens"] == DEFAULT_MAX_TOKENS


PHOTO_MSG = "사진 3MB짜리를 올렸더니 업로드가 안 돼요. 용량 제한이 있나요?"


def test_dedupe_adds_a_second_call_that_fills_duplicate_and_reply():
    llm = Scripted(ok(result(type="question")), ok({"reasoning": "r", "duplicate_of": "KI-001", "suggested_reply": "2MB 이하로 올려 주세요."}))
    out = pipeline.classify(PHOTO_MSG, "", VARIANTS["v10_dedupe"], llm)
    assert len(out.calls) == 2 and out.parsed.duplicate_of == "KI-001" and out.parsed.suggested_reply == "2MB 이하로 올려 주세요."
    assert out.parsed.type == "question"                                   # the classification itself is untouched
    second = llm.requests[1]
    assert second["schema"] == t.dedupe_schema(True) and "KI-001" in second["messages"][0]["content"]


def test_dedupe_is_skipped_when_the_search_finds_no_candidate():
    llm = Scripted(ok(result()))
    out = pipeline.classify("오늘 날씨 좋네요 고양이 사료", "", VARIANTS["v10_dedupe"], llm)
    assert len(out.calls) == 1 and out.parsed is not None                  # no candidates, so no extra cost


def test_dedupe_rejects_an_id_the_search_did_not_offer():
    llm = Scripted(ok(result(type="question")), ok({"reasoning": "r", "duplicate_of": "KI-999", "suggested_reply": "x"}))
    out = pipeline.classify(PHOTO_MSG, "", VARIANTS["v10_dedupe"], llm)
    assert out.parsed.duplicate_of is None and out.parsed.suggested_reply is None


def test_a_failed_dedupe_call_keeps_the_classification():
    llm = Scripted(ok(result(type="question")), Call(model="m", error="HTTP 500"))
    out = pipeline.classify(PHOTO_MSG, "", VARIANTS["v10_dedupe"], llm)
    assert out.schema_valid and out.parsed.type == "question" and out.parsed.duplicate_of is None
    assert len(out.calls) == 2                                             # the attempt is still counted for cost


def test_dedupe_can_answer_null_for_a_look_alike():
    llm = Scripted(ok(result(type="bug")), ok({"reasoning": "조건이 다름", "duplicate_of": None, "suggested_reply": None}))
    out = pipeline.classify("사진은 1MB인데 업로드가 안 돼요", "", VARIANTS["v10_dedupe"], llm)
    assert out.parsed.duplicate_of is None and out.parsed.type == "bug"


def test_fake_llm_runs_the_new_variants_too():
    llm = FakeLLM()
    for name in ("v9_tools_hint", "v10_dedupe"):
        out = pipeline.classify(PHOTO_MSG, "화면: 마이", VARIANTS[name], llm)
        assert out.schema_valid, (name, out.error)

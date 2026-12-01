import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from classifier import evaluate as ev, knowledge, mcp_server, taxonomy as t  # noqa: E402
from classifier.llm import HeadlessLLM  # noqa: E402
from classifier.pipeline import classify  # noqa: E402
from classifier.variants import VARIANTS  # noqa: E402

ANSWER = {"reasoning": "r", "answerable": True, "missing_info": [], "type": "bug", "area": "calendar", "severity": 2,
          "summary": "s", "extracted": {**t.EMPTY_EXTRACTED, "app_version": None}, "duplicate_of": "KI-102",
          "suggested_reply": None, "completeness": 2}


class FakeRunner:
    def __init__(self, stdout="", returncode=0, raises=None):
        self.stdout, self.returncode, self.raises = stdout, returncode, raises
        self.calls = []

    def __call__(self, cmd, **kw):
        self.calls.append({"cmd": cmd, **kw})
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(cmd, self.returncode, stdout=self.stdout, stderr="")


def result_json(**over):
    out = {"type": "result", "is_error": False, "result": "", "structured_output": ANSWER, "total_cost_usd": 0.0012,
           "stop_reason": "end_turn", "usage": {"input_tokens": 100, "cache_read_input_tokens": 900,
                                                 "cache_creation_input_tokens": 0, "output_tokens": 80}}
    out.update(over)
    return json.dumps(out)


def test_command_uses_no_builtin_tools_and_only_our_mcp_tools():
    llm = HeadlessLLM(model="claude-haiku-5-5", cli="claude")
    cmd = llm.command("SYS", {"type": "object"}, tools=True)
    assert cmd[:4] == ["claude", "-p", "--output-format", "json"]
    assert cmd[cmd.index("--tools") + 1] == ""                      # no Bash, files or web
    assert "--strict-mcp-config" in cmd and "--no-session-persistence" in cmd
    assert cmd[cmd.index("--system-prompt") + 1] == "SYS"
    config = json.loads(cmd[cmd.index("--mcp-config") + 1])
    assert config["mcpServers"]["kb"]["args"] == ["-m", "classifier.mcp_server"]
    assert cmd[cmd.index("--allowedTools") + 1] == "mcp__kb__search_known_issues,mcp__kb__get_feature_info"
    no_tools = llm.command("SYS", None, tools=False)
    assert "--mcp-config" not in no_tools and "--json-schema" not in no_tools


def test_call_reads_structured_output_usage_and_cost_and_never_passes_an_api_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "should-not-be-used")
    runner = FakeRunner(result_json())
    call = HeadlessLLM(model="m", runner=runner).call(system="S", messages=[{"role": "user", "content": "<message>x</message>"}],
                                                      schema={"type": "object"})
    assert call.error is None and json.loads(call.text)["duplicate_of"] == "KI-102"
    assert (call.input_tokens, call.cache_read_tokens, call.output_tokens) == (1000, 900, 80)
    assert call.cost_usd == 0.0012
    assert runner.calls[0]["input"] == "<message>x</message>"
    assert "ANTHROPIC_API_KEY" not in runner.calls[0]["env"]


def test_call_falls_back_to_the_text_result_without_structured_output():
    runner = FakeRunner(result_json(structured_output=None, result=json.dumps(ANSWER)))
    call = HeadlessLLM(runner=runner).call(system=None, messages=[{"role": "user", "content": "x"}])
    assert json.loads(call.text)["type"] == "bug"


@pytest.mark.parametrize("runner, expected", [
    (FakeRunner(result_json(is_error=True, result="Failed to authenticate: OAuth session expired")), "OAuth"),
    (FakeRunner("not json", returncode=1), "JSON"),
    (FakeRunner(raises=FileNotFoundError()), "claude 명령"),
    (FakeRunner(raises=subprocess.TimeoutExpired("claude", 1)), "초 안에"),
])
def test_failures_become_errors_not_crashes(runner, expected):
    call = HeadlessLLM(runner=runner).call(system=None, messages=[{"role": "user", "content": "x"}])
    assert call.error and expected in call.error


def test_pipeline_with_a_tool_variant_makes_one_headless_call():
    runner = FakeRunner(result_json())
    outcome = classify("달력 날짜가 하루 밀려요", "", VARIANTS["v15_compex"], HeadlessLLM(model="m", runner=runner))
    assert outcome.parsed is not None and outcome.parsed.completeness == 2
    assert len(outcome.calls) == 1 and "--mcp-config" in runner.calls[0]["cmd"]


def test_mcp_server_speaks_the_protocol():
    init = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["capabilities"] == {"tools": {}}
    assert mcp_server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    names = [tool["name"] for tool in mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
    assert names == [tool["name"] for tool in knowledge.TOOLS]
    call = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                              "params": {"name": "get_feature_info", "arguments": {"feature": "photo"}}})
    assert "2MB" in call["result"]["content"][0]["text"]
    assert mcp_server.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "rm"}})["error"]
    assert mcp_server.handle({"jsonrpc": "2.0", "id": 5, "method": "nope"})["error"]["code"] == -32601


def test_mcp_server_runs_over_stdio():
    requests = "\n".join(json.dumps(m) for m in [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "search_known_issues", "arguments": {"query": "달력 다음 날"}}},
    ]) + "\n"
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run([sys.executable, "-m", "classifier.mcp_server"], input=requests, capture_output=True, text=True,
                          cwd=root, timeout=30)
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2] and "KI-102" in replies[1]["result"]["content"][0]["text"]


def test_evaluate_headless_needs_yes_and_records_the_backend(capsys, monkeypatch, tmp_path):
    assert ev.main(["--backend", "headless", "--variants", "v15", "--limit", "2", "--out", str(tmp_path / "a")]) == 2
    assert "구독" in capsys.readouterr().out
    runner = FakeRunner(result_json())
    monkeypatch.setattr(ev, "HeadlessLLM", lambda model: HeadlessLLM(model=model, runner=runner))
    assert ev.main(["--backend", "headless", "--variants", "v15", "--limit", "2", "--yes", "--out", str(tmp_path / "b")]) == 0
    import csv
    (summary,) = list(csv.DictReader((tmp_path / "b" / "summary.csv").open(encoding="utf-8-sig")))
    assert summary["backend"] == "headless" and len(runner.calls) == 2

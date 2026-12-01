"""The lookup tools (knowledge.TOOLS) as a tiny MCP server, for the headless backend.

With the API, the pipeline runs the tool loop itself. Claude Code in headless mode runs its own loop and only
calls tools it reaches through MCP, so this exposes the same two tools over MCP's stdio transport:
one JSON-RPC message per line on stdin, one reply per line on stdout.

    python -m classifier.mcp_server        # started by Claude Code, not by hand
"""

from __future__ import annotations

import json
import sys

from . import knowledge

SERVER_NAME = "kb"  # Claude Code names the tools mcp__kb__search_known_issues and mcp__kb__get_feature_info
PROTOCOL_VERSION = "2025-06-18"


def tool_list() -> list[dict]:
    return [{"name": t["name"], "description": t["description"], "inputSchema": t["input_schema"]} for t in knowledge.TOOLS]


def handle(message: dict) -> dict | None:
    """One request in, one response out. Notifications (no id) get no response."""
    method, request_id = message.get("method"), message.get("id")
    params = message.get("params") or {}
    if method == "initialize":
        result: dict = {"protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                        "capabilities": {"tools": {}}, "serverInfo": {"name": SERVER_NAME, "version": "1.0"}}
    elif method == "tools/list":
        result = {"tools": tool_list()}
    elif method == "tools/call":
        name = params.get("name", "")
        if name not in {t["name"] for t in knowledge.TOOLS}:
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32602, "message": f"unknown tool: {name}"}}
        text = knowledge.run_tool(name, params.get("arguments") or {})
        result = {"content": [{"type": "text", "text": text}], "isError": False}
    elif method == "ping":
        result = {}
    elif request_id is None:
        return None  # notifications/initialized and friends
    else:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": f"method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            reply = handle(json.loads(line))
        except Exception as ex:  # a broken request must not kill the server mid-run
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(ex)}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

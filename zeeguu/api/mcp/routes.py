"""
Stateless MCP Streamable HTTP endpoint (`POST /mcp`) protected by OAuth 2.1.

Implements the minimal JSON-RPC 2.0 surface needed for remote tool connectors:
  - initialize
  - notifications/initialized (and any other JSON-RPC notification -> 202)
  - ping
  - tools/list
  - tools/call
"""

import json

import flask
from flask import Blueprint, jsonify, make_response, request

from zeeguu.api.mcp.tools import TOOLS_BY_NAME, ToolInputError, tool_descriptors
from zeeguu.api.oauth.token_auth import make_oauth_error_response, requires_oauth
from zeeguu.api.utils.route_wrappers import cross_domain
from zeeguu.core.model import User

mcp = Blueprint("mcp", __name__)

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
DEFAULT_PROTOCOL_VERSION = "2025-06-18"

SERVER_INSTRUCTIONS = (
    "Zeeguu holds the learner's vocabulary and spaced-repetition schedule. "
    "Use get_due_words to retrieve words due for practice or voice drills, "
    "add_word when the learner wants to save a new word or expression, and "
    "report_practice to record each practice outcome (per word or batched at "
    "the end of a short round) so Zeeguu's scheduler stays in sync. Set "
    "mode='production' when the learner produced the foreign word and "
    "mode='recognition' when they translated or recognized it."
)


def _jsonrpc_result(req_id, result):
    return jsonify({"jsonrpc": "2.0", "id": req_id, "result": result})


def _jsonrpc_error(req_id, code: int, message: str, http_status: int = 200):
    return make_response(
        jsonify(
            {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": code, "message": message},
            }
        ),
        http_status,
    )


def _negotiate_protocol_version(params) -> str:
    requested = (params or {}).get("protocolVersion")
    if requested in SUPPORTED_PROTOCOL_VERSIONS:
        return requested
    return DEFAULT_PROTOCOL_VERSION


@mcp.route("/mcp", methods=["GET", "DELETE"])
@cross_domain
@requires_oauth()
def mcp_unsupported_method():
    # Stateless Streamable HTTP server: no standalone SSE stream or server session.
    resp = make_response("", 405)
    resp.headers["Allow"] = "POST"
    return resp


@mcp.route("/mcp", methods=["POST"])
@cross_domain
@requires_oauth()
def mcp_endpoint():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
        return _jsonrpc_error(None, -32600, "Invalid JSON-RPC 2.0 request", http_status=400)

    method = payload.get("method")
    if not isinstance(method, str) or not method:
        return _jsonrpc_error(
            payload.get("id"), -32600, "Missing JSON-RPC method", http_status=400
        )

    # JSON-RPC notifications have no "id" and expect 202 Accepted with no body.
    if "id" not in payload:
        return make_response("", 202)

    req_id = payload["id"]
    params = payload.get("params") or {}
    if not isinstance(params, dict):
        return _jsonrpc_error(req_id, -32602, "params must be an object")

    if method == "initialize":
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": _negotiate_protocol_version(params),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "zeeguu", "version": "1.0.0"},
                "instructions": SERVER_INSTRUCTIONS,
            },
        )

    if method == "ping":
        return _jsonrpc_result(req_id, {})

    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": tool_descriptors()})

    if method == "tools/call":
        return _handle_tool_call(req_id, params)

    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")


def _handle_tool_call(req_id, params: dict):
    tool_name = params.get("name")
    tool = TOOLS_BY_NAME.get(tool_name)
    if tool is None:
        return _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name!r}")

    principal = flask.g.oauth_principal
    if not principal.has_scope(tool.required_scope):
        return make_oauth_error_response(
            403,
            "insufficient_scope",
            f"Tool '{tool.name}' requires scope '{tool.required_scope}'",
            required_scope=tool.required_scope,
        )

    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        return _jsonrpc_error(req_id, -32602, "Tool arguments must be an object")

    user = User.find_by_id(principal.user_id)
    if user is None:
        return make_oauth_error_response(401, "invalid_token", "User no longer exists")

    try:
        result = tool.handler(user, principal, arguments)
    except ToolInputError as exc:
        return _jsonrpc_result(
            req_id,
            {
                "content": [{"type": "text", "text": str(exc)}],
                "isError": True,
            },
        )

    return _jsonrpc_result(
        req_id,
        {
            "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
            "structuredContent": result,
            "isError": False,
        },
    )

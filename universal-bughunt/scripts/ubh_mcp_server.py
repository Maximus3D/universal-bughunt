#!/usr/bin/env python3
"""Stdlib stdio JSON-RPC 2.0 MCP server (`ubh-router`) for universal-bughunt."""

from __future__ import annotations

import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ubh_dispatcher import dispatch_headless, record_user_choice  # noqa: E402
from ubh_router import get_router_status, plan_route  # noqa: E402

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "ubh-router", "version": "2.6.0"}

TOOLS = [
    {
        "name": "ubh_plan_route",
        "description": "Deterministically classify a bounded engineering phase into the cheapest capable Gemini 4 tier/effort with live quota and strike checks (zero tokens).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_description": {"type": "string", "description": "Short summary of the engineering phase/task."},
                "task_id": {"type": "string", "description": "Stable identifier for strike tracking across retries."},
                "task_type": {
                    "type": "string",
                    "enum": ["verify_only", "lint_format", "code_edit", "bug_fix", "architecture", "review"],
                    "default": "code_edit",
                },
                "target_files": {"type": "array", "items": {"type": "string"}, "default": []},
                "estimated_loc": {"type": "integer", "default": 0},
                "has_failing_tests": {"type": "boolean", "default": False},
                "is_critical_review": {"type": "boolean", "default": False},
                "workspace_dir": {"type": "string"},
                "preset_override": {"type": "string", "enum": ["eco", "balanced", "precision", "custom"]},
            },
            "required": ["task_description"],
        },
    },
    {
        "name": "ubh_record_choice",
        "description": "Record the user's explicit escalation choice ('use_recommended' or 'use_current_model') for a Tier 3+ task.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "choice": {"type": "string", "enum": ["use_recommended", "use_current_model"]},
                "recommended_model": {"type": "string"},
                "recommended_effort": {"type": "string"},
            },
            "required": ["task_id", "choice", "recommended_model", "recommended_effort"],
        },
    },
    {
        "name": "ubh_dispatch_routed",
        "description": "Execute a bounded workspace engineering handoff via official `agy -p --output-format stream-json` with server-side approval and rate-limit circuit breaker.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string"},
                "model": {"type": "string"},
                "effort": {"type": "string"},
                "handoff_markdown": {"type": "string", "description": "Compact bounded task handoff (<=4500 chars)."},
                "workspace_dir": {"type": "string"},
                "user_approved": {"type": "boolean", "default": False},
            },
            "required": ["task_id", "model", "effort", "handoff_markdown", "workspace_dir"],
        },
    },
    {
        "name": "ubh_get_router_status",
        "description": "Return active Gemini 4 router preset, enabled pool, confirm_from_tier, cooldown status, strikes, and 5h/7d quota summary.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace_dir": {"type": "string"},
            },
        },
    },
]


def _handle_tool_call(name: str, args: dict) -> tuple[dict, bool]:
    if name == "ubh_plan_route":
        res = plan_route(
            task_description=str(args.get("task_description") or ""),
            task_id=str(args.get("task_id") or ""),
            task_type=str(args.get("task_type") or "code_edit"),
            target_files=args.get("target_files") if isinstance(args.get("target_files"), list) else [],
            estimated_loc=int(args.get("estimated_loc") or 0),
            has_failing_tests=bool(args.get("has_failing_tests", False)),
            is_critical_review=bool(args.get("is_critical_review", False)),
            workspace_dir=args.get("workspace_dir"),
            preset_override=args.get("preset_override"),
        )
        return res, False
    if name == "ubh_record_choice":
        res = record_user_choice(
            task_id=str(args.get("task_id") or ""),
            choice=str(args.get("choice") or ""),
            recommended_model=str(args.get("recommended_model") or ""),
            recommended_effort=str(args.get("recommended_effort") or ""),
        )
        return res, res.get("status") == "ERROR"
    if name == "ubh_dispatch_routed":
        res = dispatch_headless(
            task_id=str(args.get("task_id") or ""),
            model=str(args.get("model") or ""),
            effort=str(args.get("effort") or ""),
            handoff_markdown=str(args.get("handoff_markdown") or ""),
            workspace_dir=str(args.get("workspace_dir") or "."),
            user_approved=bool(args.get("user_approved", False)),
        )
        return res, res.get("status") not in ("SUCCESS",)
    if name == "ubh_get_router_status":
        res = get_router_status(workspace_dir=args.get("workspace_dir"))
        return res, False
    return {"status": "ERROR", "error_code": "UNKNOWN_TOOL", "message": f"Unknown tool: {name}"}, True


def handle_request(req: dict) -> dict | None:
    req_id = req.get("id")
    method = str(req.get("method") or "")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    # Notifications have no id -> no response
    if req_id is None and method.startswith("notifications/"):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        t_name = str(params.get("name") or "")
        t_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            payload, is_err = _handle_tool_call(t_name, t_args)
        except Exception as exc:
            payload, is_err = {"status": "ERROR", "error_code": "INTERNAL_ERROR", "message": str(exc)}, True
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": json.dumps(payload)}],
                "isError": is_err,
            },
        }
    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def _write_response(resp: dict) -> None:
    sys.stdout.write(json.dumps(resp) + "\n")
    sys.stdout.flush()


def main() -> None:
    while True:
        line = sys.stdin.readline()
        if not line:
            break
        s = line.strip()
        if not s:
            continue
        # Support Content-Length framed stdio as well as newline-delimited JSON
        if s.lower().startswith("content-length:"):
            try:
                length = int(s.split(":", 1)[1].strip())
            except ValueError:
                continue
            while True:
                hdr = sys.stdin.readline()
                if not hdr or hdr in ("\r\n", "\n"):
                    break
            body = sys.stdin.read(length)
            s = body.strip()
            if not s:
                continue
        try:
            req = json.loads(s)
        except Exception as exc:
            sys.stderr.write(f"ubh-router parse error: {exc}\n")
            continue
        if not isinstance(req, dict):
            continue
        resp = handle_request(req)
        if resp is not None:
            _write_response(resp)


if __name__ == "__main__":
    main()

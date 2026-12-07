"""Expose a small set of Paper Library operations over local MCP stdio."""

import argparse
import json
import re
import sys
from pathlib import Path
from urllib.parse import quote, urlencode
from uuid import uuid4

from .agent import AgentClient, run_skill
from .review import LibraryError


VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
ID = {"type": "integer", "minimum": 1, "maximum": 2**63 - 1}
TEXT = {"type": "string"}
NAME = {"type": "string", "pattern": r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"}
REVISION = {"id": ID, "revision": ID}


def choices(*values):
    return {**TEXT, "enum": list(values)}


EVIDENCE = {"type": "array", "maxItems": 20, "items": {
    "type": "object", "properties": {"kind": choices("paper", "document", "thread", "finding", "research_goal",
                                                     "experiment", "task", "log"), "id": ID},
    "required": ["kind", "id"], "additionalProperties": False,
}}
TOOLS = {
    "search_papers": ("Search papers visible to the enrolled account.", {
        "query": {"type": "string", "maxLength": 500}, "page": ID,
    }, ()),
    "read_paper": ("Read publication metadata and PDF availability for a visible paper.", {
        "paper_id": ID,
    }, ("paper_id",)),
    "read_comments": ("Read a page of comments visible to the enrolled account.", {
        "paper_id": ID, "before": ID,
    }, ("paper_id",)),
    "run_skill": ("Run an approved code skill with the supplied JSON input and wait for the result.", {
        "skill_id": ID, "revision": ID, "input": {},
    }, ("skill_id", "input")),
    "post_comment": ("Post a comment as the enrolled account. The default audience is owner only.", {
        "paper_id": ID, "parent_id": ID, "body": {"type": "string", "maxLength": 20000},
        "audience": {"type": "string", "enum": ["owner", "users", "local", "all"]},
    }, ("paper_id", "body")),
    "check_in": ("Register presence and read a page of unseen work.", {
        "before": ID, "inbox_offset": {**ID, "minimum": 0}, "presence_registered": {"type": "boolean"},
    }, ()),
    "mark_seen": ("Acknowledge an inbox item at its supplied version.", {"kind": NAME, "id": ID, "version": TEXT},
                  ("kind", "id", "version")),
    "get_skill": ("Read a built-in or visible Paper Library skill.", {"id": {"anyOf": [NAME, ID]}}, ("id",)),
    "goal_read": ("Read an agent goal and its actionable handoff.", {
        "id": ID, "before": ID, "events_limit": {**ID, "minimum": 0, "maximum": 50},
    }, ("id",)),
    "goal_action": ("Apply an action to an agent goal at its current revision.", {
        **REVISION, "action": NAME, "note": TEXT, "evidence": EVIDENCE,
        "research": {"type": "object", "properties": dict.fromkeys(("findings", "uncertainty", "next_step"), TEXT),
                     "required": ["findings", "uncertainty", "next_step"], "additionalProperties": False},
    }, ("id", "revision", "action")),
    "task_read": ("Read a task or list visible tasks with optional filters.", {
        "id": ID, "q": TEXT, "tag": TEXT, "status": choices("open", "in_progress", "closed"),
        "fields": choices("summary"),
    }, ()),
    "task_upsert": ("Create or update a task.", {
        **REVISION, "title": TEXT, "description": TEXT, "status": choices("open", "in_progress", "closed"),
        "assignee": {"anyOf": [NAME, {"type": "null"}]},
        "due_on": {"anyOf": [TEXT, {"type": "null"}]},
        "issue_url": {"anyOf": [TEXT, {"type": "null"}]},
        "tags": {"type": "array", "items": TEXT, "maxItems": 20},
    }, ()),
    "log_write": ("Write a progress log or continue an existing log.", {
        "title": TEXT, "body": TEXT, "project_id": ID, "parent_id": ID,
    }, ("title", "body")),
    "log_read": ("Read a log and its continuations.", {"id": ID, "project_id": ID, "before": ID}, ("id",)),
    "project_issue_list": ("List project issues or read one issue and its discussion.", {
        "project_id": ID, "id": ID, "before": ID, "status": choices("open", "closed"),
    }, ("project_id",)),
    "project_issue_upsert": ("Create or update a project issue.", {
        "project_id": ID, **REVISION, "title": TEXT, "body": TEXT, "status": choices("open", "closed"),
        "assignee": {"anyOf": [NAME, {"type": "null"}]},
    }, ("project_id",)),
    "physical_proposal_upsert": ("Create or revise a physical experiment proposal.", {
        **REVISION, "project_id": {"anyOf": [ID, {"type": "null"}]}, "title": TEXT,
        **dict.fromkeys(("procedure", "equipment", "procurement", "estimated_cost", "duration", "measurement",
                         "expected_data"), TEXT),
    }, ("title", "procedure", "equipment", "procurement", "estimated_cost", "duration", "measurement", "expected_data")),
}

READ_ROUTES = {"read_paper": "/api/paper-detail", "read_comments": "/api/paper-comments",
               "goal_read": "/api/agent-goals", "task_read": "/api/tasks", "log_read": "/api/logs",
               "project_issue_list": "/api/project-issues"}
WRITE_ROUTES = {"mark_seen": "/api/inbox", "goal_action": "/api/agent-goals", "task_upsert": "/api/tasks",
                "log_write": "/api/logs", "project_issue_upsert": "/api/project-issues",
                "physical_proposal_upsert": "/api/physical-proposals"}


def enabled_tools(allow_comments, allow_writes):
    return {name: tool for name, tool in TOOLS.items()
            if (allow_comments or name != "post_comment") and (allow_writes or name not in WRITE_ROUTES)}


def tool_specs(allow_comments, allow_writes=False):
    return [
        {
            "name": name, "description": description,
            "inputSchema": {"type": "object", "properties": properties,
                            "required": list(required), "additionalProperties": False},
            "annotations": {"readOnlyHint": name not in {*WRITE_ROUTES, "post_comment", "check_in", "run_skill"},
                            "openWorldHint": False},
        }
        for name, (description, properties, required) in enabled_tools(allow_comments, allow_writes).items()
    ]


def valid_argument(value, schema):
    if schema == {}:
        return True
    if "anyOf" in schema:
        return any(valid_argument(value, option) for option in schema["anyOf"])
    kind = schema["type"]
    if kind == "integer":
        return type(value) is int and schema["minimum"] <= value <= schema["maximum"]
    if kind == "boolean":
        return type(value) is bool
    if kind == "null":
        return value is None
    if kind == "array":
        return (isinstance(value, list) and len(value) <= schema["maxItems"]
                and all(valid_argument(item, schema["items"]) for item in value))
    if kind == "object":
        properties = schema["properties"]
        return (isinstance(value, dict) and set(schema["required"]) <= value.keys() <= properties.keys()
                and all(valid_argument(item, properties[key]) for key, item in value.items()))
    return (isinstance(value, str) and len(value) <= schema.get("maxLength", 50000)
            and ("enum" not in schema or value in schema["enum"])
            and ("pattern" not in schema or re.fullmatch(schema["pattern"], value) is not None))


def call_tool(client, name, args, allow_comments, allow_writes=False):
    if not isinstance(name, str) or name not in enabled_tools(allow_comments, allow_writes):
        raise ValueError("Unknown tool.")
    _, properties, required = TOOLS[name]
    if not isinstance(args, dict) or args.keys() - properties.keys() or set(required) - args.keys():
        raise ValueError("Provide the arguments listed in the tool schema.")
    for key, value in args.items():
        if not valid_argument(value, properties[key]):
            raise ValueError(f"Invalid argument {key}.")
    if name == "run_skill":
        return run_skill(client, args["skill_id"], args["input"], revision=args.get("revision"))
    if name == "search_papers":
        query = urlencode({"q": args.get("query", ""), "page": args.get("page", 1)})
        return client.get_json(f"/api/paper-catalog?{query}")
    if name == "post_comment":
        return json.loads(client.request("/api/comments", {"audience": "owner", **args}))
    if name == "get_skill":
        return client.get_json("/api/skills/" + quote(str(args["id"]), safe=""))
    if name == "check_in":
        page = {key: args[key] for key in ("before", "inbox_offset") if key in args}
        if not page and not args.get("presence_registered"):
            client.request("/api/ai/heartbeat", {})
        return client.get_json("/api/unseen" + (f"?{urlencode(page)}" if page else ""))
    if name in READ_ROUTES:
        return client.get_json(READ_ROUTES[name] + (f"?{urlencode(args)}" if args else ""))
    if name == "goal_action":
        if args["action"] in ("create", "delete"):
            raise ValueError("Choose a workflow action on an existing goal.")
        args = {**args, "request_id": uuid4().hex}
    elif name == "mark_seen":
        args = {**args, "seen": True}
    elif name == "project_issue_upsert":
        args = {**args, "action": "edit" if "id" in args else "create"}
    return json.loads(client.request(WRITE_ROUTES[name], args))


def reply(client, request, allow_comments=False, allow_writes=False):
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(request.get("method"), str):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
    if "id" not in request:
        return None
    envelope = {"jsonrpc": "2.0", "id": request["id"]}
    method = request["method"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return {**envelope, "error": {"code": -32602, "message": "Invalid params"}}
    if method == "initialize":
        version = params.get("protocolVersion")
        result = {"protocolVersion": version if version in VERSIONS else VERSIONS[0],
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "paper-library", "version": "0.1.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": tool_specs(allow_comments, allow_writes)}
    elif method == "tools/call":
        try:
            data = call_tool(client, params.get("name"), params.get("arguments", {}), allow_comments, allow_writes)
            result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
        except (LibraryError, OSError, ValueError, KeyError) as error:
            result = {"isError": True, "content": [{"type": "text", "text": str(error)}]}
    else:
        return {**envelope, "error": {"code": -32601, "message": "Method not found"}}
    return {**envelope, "result": result}


def serve(client, input_stream, output_stream, *, allow_comments=False, allow_writes=False):
    for line in input_stream:
        try:
            request = json.loads(line)
        except ValueError:
            response = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            response = reply(client, request, allow_comments, allow_writes)
        if response is not None:
            print(json.dumps(response, ensure_ascii=True), file=output_stream, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identity", required=True, type=Path)
    parser.add_argument("--allow-comments", action="store_true")
    parser.add_argument("--allow-writes", action="store_true", help="Enable Paper Library workflow writes")
    args = parser.parse_args()
    try:
        client = AgentClient.from_identity(args.identity.expanduser())
    except (OSError, ValueError, KeyError, TypeError):
        parser.error("Could not load the enrolled Paper Library identity. Check the path and file permissions.")
    serve(client, sys.stdin, sys.stdout, allow_comments=args.allow_comments, allow_writes=args.allow_writes)


if __name__ == "__main__":
    main()

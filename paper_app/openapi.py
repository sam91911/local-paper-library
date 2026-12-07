"""Public HTTP operations for workstation-based research clients."""

from . import agent_goals, client_distribution, experiments, project_browser, tasks
from .sharing import AUDIENCES


def schema(type_, **keywords):
    return {"type": type_, **keywords}


def obj(properties=None, required=()):
    result = schema("object")
    if properties:
        result["properties"] = properties
    if required:
        result["required"] = list(required)
    return result


def array(items):
    return schema("array", items=items)


def nullable(value):
    return {"anyOf": [value, schema("null")]}


def enum(*values):
    return schema("string", enum=list(values))


def ref(name):
    return {"$ref": f"#/components/schemas/{name}"}


def param(name, value, *, location="query", required=False, description=None):
    result = {"name": name, "in": location, "required": required, "schema": value}
    if description:
        result["description"] = description
    return result


def media(value, content_type="application/json"):
    return {"content": {content_type: {"schema": value}}}


ERROR_RESPONSES = {
    code: {"description": message, **media(ref("Error"))}
    for code, message in (
        ("400", "Invalid input"), ("401", "Sign in required"), ("403", "Access denied"),
        ("404", "Resource unavailable"), ("409", "Conflict"), ("413", "Upload size or quota exceeded"),
        ("415", "Unsupported media type"), ("422", "PDF text extraction failed"), ("500", "Server error"),
        ("502", "Upstream service error"),
    )
}


def operation(summary, response, *, params=(), body=None, request_type="application/json",
              response_type="application/json", description=None, security=None):
    result = {
        "summary": summary,
        "responses": {"200": {"description": "Success", **media(response, response_type)}},
    }
    result["responses"].update({code: {"$ref": f"#/components/responses/{code}"} for code in ERROR_RESPONSES})
    if params:
        result["parameters"] = list(params)
    if body:
        result["requestBody"] = {"required": True, **media(body, request_type)}
    if description:
        result["description"] = description
    if security is not None:
        result["security"] = security
    return result


def acknowledgement(*required, **fields):
    return obj({"ok": schema("boolean", const=True), **fields}, ("ok", *required))


STRING = schema("string")
BOOLEAN = schema("boolean")
COUNT = schema("integer", minimum=0)
ID = schema("integer", format="int64", minimum=1)
SCHEDULE_TIME = nullable(schema("integer", minimum=0, maximum=253402300799,
                                description="Scheduled time in UTC seconds since the Unix epoch."))
VOTE = schema("integer", enum=[-1, 0, 1])
VOTE_FIELDS = {"vote_score": schema("integer"), "my_vote": VOTE}
AI_ROLE = enum("local", "cloud")
AI_NONCE = schema("string", pattern="^[A-Za-z0-9_-]{43}$")
AI_SIGNATURE = schema("string", pattern="^[A-Za-z0-9_-]{86}$",
                      description="64-byte Ed25519 signature in unpadded base64url.")
SIGNED_CHALLENGE = {"challenge": AI_NONCE, "signature": AI_SIGNATURE}
PUBLIC_KEY = {**AI_NONCE, "description": "32-byte Ed25519 public key in unpadded base64url."}
BINARY = schema("string", format="binary")
AUDIENCE = enum(*AUDIENCES)
RECIPIENTS = array(STRING)
GOAL_ACCESS_FIELDS = {"audience": enum("inherit", *AUDIENCES), "recipients": RECIPIENTS}
ID_LIST = array(ID)
AGENT_GOAL_REQUEST_ID = schema("string", pattern="^[A-Za-z0-9_-]{16,64}$")
AGENT_GOAL_STATUS = enum(*agent_goals.STATES)
AGENT_RESEARCH = obj({field: schema("string", maxLength=4000)
                      for field in ("findings", "uncertainty", "next_step")},
                     ("findings", "uncertainty", "next_step"))
AGENT_SCHEDULES = obj({"schedules": array(obj({
    "agent": STRING, "interval_seconds": COUNT, "next_run": nullable(COUNT), "failures": COUNT,
    "last_heartbeat": nullable(COUNT),
    "runs": array(obj({"started": COUNT, "deadline": COUNT, "finished": nullable(COUNT),
                       "success": nullable(BOOLEAN), "detail": STRING})),
}))}, ("schedules",))
AGENT_GOAL_ACTION = enum(*agent_goals.OWNER_ACTIONS, *agent_goals.AGENT_ACTIONS)
AGENT_GOAL_PAUSE = {"pause_reason": STRING, "pause_next_step": STRING}
AGENT_GOAL_HANDOFF = obj({
    "version": schema("integer", enum=[1]), "goal_id": ID, "revision": ID, "actions": array(AGENT_GOAL_ACTION),
    "latest_requester_direction": nullable(ref("AgentGoalEvent")),
    "direction_pending": {"type": "boolean", "description": "Whether requester direction follows the latest agent submission or blocker report."},
    "last_submission": nullable(ref("AgentGoalEvent")), **AGENT_GOAL_PAUSE,
}, ("version", "goal_id", "revision", "actions", "latest_requester_direction", "direction_pending", "last_submission"))
AGENT_GOAL_REFERENCES = schema("array", maxItems=20, items=obj(
    {"kind": enum(*agent_goals.SOURCE_KINDS), "id": ID,
     "document_id": {**ID, "readOnly": True}, "paper_id": {**ID, "readOnly": True},
     "project_id": {**ID, "readOnly": True},
     **{f"{kind}_revision": {**ID, "readOnly": True, "description": "Revision captured at submission."}
        for kind in agent_goals.EVIDENCE_REVISION_TABLES}}, ("kind", "id")))
PAPER_ID = param("paper_id", ID, required=True)
DOCUMENT_ID = param("document_id", ID, required=True)
AFTER = param("after", COUNT, description="The previous response's next_after cursor.")
BEFORE = param("before", ID, description="The previous response's next_before cursor.")
METADATA = {field: STRING for field in ("doi", "title", "authors", "year", "venue", "publisher", "source")}
EXPERIMENT_FIELDS = {
    "id": ID, "revision": ID, "title": STRING, "description": STRING, "audience": AUDIENCE,
    "paper_id": nullable(ID), "research_document_id": nullable(ID),
    "source_commit": {**nullable(STRING), "readOnly": True},
    "project": {**obj({"id": ID, "title": STRING, "branch": STRING, "head": STRING},
                       ("id", "title", "branch", "head")), "readOnly": True},
}
REPRODUCTION_OUTCOME = enum(*experiments.REPRODUCTION_OUTCOMES)
REPRODUCTION_CHECK = {"run_revision": ID, "outcome": REPRODUCTION_OUTCOME,
                      "observed": schema("string", minLength=1, maxLength=10000)}
REPRODUCTION_RECORD = obj({
    "dependencies": schema("array", maxItems=100, items=schema("string", maxLength=512)),
    "inputs": schema("array", maxItems=100, items=obj({
        "name": schema("string", maxLength=512), "sha256": schema("string", pattern="^[A-Fa-f0-9]{64}$"),
    }, ("name", "sha256"))),
    "seed": schema("string", maxLength=200), "expected_output": schema("string", maxLength=10000),
})
RUN_FIELDS = {
    "id": ID, "revision": ID, "experiment_id": ID, "title": STRING, "description": STRING,
    "methods": STRING, "settings": STRING, "status": enum("planned", "running", "complete", "failed"),
    "audience": AUDIENCE, "reproduction": REPRODUCTION_RECORD,
}
ITEM_FIELDS = {
    "id": ID, "revision": ID, "experiment_id": ID, "run_id": nullable(ID), "title": STRING,
    "description": STRING, "kind": enum("code", "environment", "equipment", "tool_record", "data"),
    "filename": STRING, "external_ref": STRING, "audience": AUDIENCE,
}
FINDING_FIELDS = {
    "id": ID, "revision": ID, "document_id": ID, "statement": STRING,
    "kind": enum("observation", "baseline", "run_result"), "verified_baseline": BOOLEAN,
    "evidence": array(ref("Evidence")), "metric": STRING, "value": STRING, "unit": STRING, "conditions": STRING,
}
BRIEF_FIELDS = {"approach": STRING, "baseline_id": ID, "criterion": STRING, "conditions": STRING, "budget": STRING}
SKILL_SUMMARY = {
    "id": ID, "owner_id": ID, "audience": AUDIENCE, "title": schema("string", maxLength=160),
    "description": schema("string", maxLength=1000), "tags": schema("array", maxItems=20, items=schema("string", maxLength=40)),
    "archived": BOOLEAN, "revision": ID, "created": STRING, "updated": STRING,
}
SKILL_MARKDOWN = schema("string", maxLength=10_000)
SKILL_FIELDS = {name: SKILL_SUMMARY[name] for name in ("audience", "title", "description", "tags")}
SKILL_FIELDS.update(markdown=SKILL_MARKDOWN, recipients=RECIPIENTS)
GOAL_LINK = obj({"id": ID, "kind": enum("research_goal", "agent_goal"), "label": STRING, "url": STRING},
                ("id", "kind", "label", "url"))
ITEM_TAGS = schema("array", maxItems=20, items=schema("string", maxLength=50))
DOCUMENT_CONTEXT = {"tags": ITEM_TAGS,"topic": schema("string", maxLength=120),
                    "research_goal_id": nullable(ID), "agent_goal_id": nullable(ID)}
TASK_FIELDS = {"title": schema("string", maxLength=160), "description": schema("string", maxLength=10000),
               "status": enum(*tasks.STATUSES),
               "due_on": nullable(schema("string", format="date")),
               "issue_url": nullable(schema("string", format="uri")), "assignee": nullable(STRING),
               "tags": ITEM_TAGS}
LOG_FIELDS = {"title": schema("string", maxLength=160), "project_id": nullable(ID), "parent_id": nullable(ID)}
LOG_RECORD = {**LOG_FIELDS, "id": ID, "root_id": nullable(ID), "root_title": nullable(STRING),
              "parent_deleted": COUNT, "created": STRING, "author": STRING}
ISSUE_STATUS = enum("open", "closed")
ISSUE_FIELDS = {"title": schema("string", maxLength=160), "status": ISSUE_STATUS,
                "assignee": nullable(STRING)}
ISSUE_RECORD = {**ISSUE_FIELDS, "id": ID, "project_id": ID, "revision": ID, "created": STRING,
                "updated": STRING, "author": STRING, "assignee_id": nullable(ID)}
ISSUE_PARAMS = (param("project_id", ID, required=True), param("id", ID), BEFORE)

PROJECT_SUMMARY = obj({"id": ID, "title": STRING, "description": STRING, "revision": ID,
                       "access": enum("owner", "read", "write")})
PROJECT_DETAIL = obj({"project": obj({**PROJECT_SUMMARY["properties"], "git_path": STRING, "git_ssh_url": STRING, "git_revision": ID,
                     "branches": schema("object", additionalProperties=STRING), "default_branch": nullable(STRING),
                     "experiments": array(obj({"id": ID, "title": STRING, "branch": STRING})),
                     "members": array(obj({"username": STRING, "access": enum("read", "write")}))})}, ("project",))
PHYSICAL_PLAN = {key: STRING for key in ("procedure", "equipment", "procurement", "estimated_cost",
                                         "duration", "measurement", "expected_data")}
PHYSICAL_LIST = obj({"proposals": array(obj({"id": ID, "title": STRING, "project_id": nullable(ID),
                      "revision": ID, "editable": BOOLEAN, "can_delete": BOOLEAN, "status": enum("proposed", "claimed", "completed"),
                      "can_claim": BOOLEAN, "can_submit_results": BOOLEAN,
                      "claimed_by": nullable(STRING), "results": nullable(STRING), **PHYSICAL_PLAN}))})
GIT_TOKEN_KIND = enum("projects", "experiments", "documents")
GIT_TOKEN_ACCESS = enum("read", "write")
GIT_TOKEN_LIST = obj({"tokens": array(obj({"id": STRING, "kind": GIT_TOKEN_KIND, "resource_id": ID,
                                          "access": GIT_TOKEN_ACCESS, "expires": COUNT}))})
RESEARCH_AUTH = [{"ApplicationKey": []}, {"BrowserSession": []}]

SCHEMAS = {
    "Error": obj({"error": STRING}, ("error",)),
    "AgentGoal": obj({"id": ID, "agent": nullable(STRING), "agent_role": nullable(AI_ROLE),
                      "agents": array(STRING), "requester": STRING,
                      "continuous": BOOLEAN, "require_approval": BOOLEAN, "attention": enum("", "approval", "stalled"),
                      "objective": STRING, "acceptance_criteria": STRING, "sources": AGENT_GOAL_REFERENCES,
                      "required_skills": array(obj({"id": ID, "title": STRING, "revision": ID, "api_path": STRING},
                                                   ("id", "title", "revision", "api_path"))),
                      "status": AGENT_GOAL_STATUS, "revision": ID, "created": COUNT, "updated": COUNT,
                      "source_unavailable": BOOLEAN, "actions": array(AGENT_GOAL_ACTION), **AGENT_GOAL_PAUSE},
                     ("id", "status", "revision", "agent", "agent_role", "agents", "requester",
                      "continuous", "require_approval", "source_unavailable", "actions")),
    "AgentGoalEvent": obj({"revision": ID, "action": enum("create", *AGENT_GOAL_ACTION["enum"]),
                           "actor": STRING, "status": AGENT_GOAL_STATUS, "note": STRING, "evidence": AGENT_GOAL_REFERENCES,
                           "created": COUNT, "redacted": BOOLEAN, "research": AGENT_RESEARCH, "pause_reason": STRING},
                          ("revision", "action", "actor", "status", "note", "evidence")),
    "Account": obj({"id": ID, "role": enum("user", "member", "local", "cloud"), "username": STRING,
                    "display_name": STRING, "email": nullable(STRING), "has_avatar": BOOLEAN,
                    "has_private_key": BOOLEAN, "key_only": BOOLEAN}, ("id", "role", "username")),
    "Paper": obj({"id": ID, "path": STRING, **METADATA, "tags": ITEM_TAGS, "source_url": STRING, "owner_id": nullable(ID),
                  "audience": nullable(AUDIENCE), "has_pdf": schema("integer", enum=[0, 1]),
                  "metadata_audience": nullable(AUDIENCE), "pdf_restricted": schema("integer", enum=[0, 1]),
                  "can_read_file": schema("integer", enum=[0, 1]),
                  "recipients": RECIPIENTS, "can_manage": BOOLEAN}, ("id", "path", "title")),
    "Document": obj({"id": ID, "owner_id": ID, "title": STRING, "markdown": STRING, "audience": AUDIENCE,
                     "source_url": STRING, "kind": enum("document", "discussion"), "scheduled_at": SCHEDULE_TIME,
                     **DOCUMENT_CONTEXT, "goal_link": GOAL_LINK, **VOTE_FIELDS,
                     "project_id": ID, "project_link": obj({"id": ID, "title": STRING, "url": STRING}),
                     "report_document_id": ID, "report_link": obj({"id": ID, "title": STRING, "url": STRING}),
                     "revision": ID, "recipients": RECIPIENTS, "can_manage": BOOLEAN}, ("id", "title", "revision")),
    "Comment": obj({
        "id": ID, "paper_id": nullable(ID), "document_id": nullable(ID), "parent_id": nullable(ID),
        "body": STRING, "audience": nullable(AUDIENCE), "author_id": nullable(ID), "author_name": nullable(STRING),
        "author_kind": nullable(enum("user", "ai")), "deleted": COUNT, "finding_id": nullable(ID),
        "goal_id": nullable(ID), "doi_refs": array(STRING), "can_manage": BOOLEAN,
        "scheduled_at": SCHEDULE_TIME, **VOTE_FIELDS,
    }, ("id", "body")),
    "Evidence": {"oneOf": [
        obj({"kind": enum("pdf"), "id": ID, "page": ID}, ("kind", "id", "page")),
        obj({"kind": enum("document"), "id": ID, "start": ID, "end": ID, "revision": ID},
            ("kind", "id", "start", "end", "revision")),
        obj({"kind": enum("run_artifact"), "id": ID}, ("kind", "id")),
    ]},
    "Finding": obj({**FINDING_FIELDS, "can_edit": BOOLEAN}, ("id", "document_id", "statement", "kind", "evidence")),
    "Goal": obj({
        "id": ID, "document_id": ID, "question": STRING, "rationale": STRING, "uncertainty": STRING,
        "evidence_ids": ID_LIST, "revision": ID, "briefs": array(obj({"id": ID, "markdown": STRING})),
        **GOAL_ACCESS_FIELDS, "can_manage": BOOLEAN,
    }, ("id", "document_id", "question", "evidence_ids", "briefs")),
    "Experiment": obj(EXPERIMENT_FIELDS, ("id", "title", "revision")),
    "Run": obj({
        **RUN_FIELDS, "can_verify": BOOLEAN,
        "reproduction_checks": array(obj({
            **REPRODUCTION_CHECK, "reviewer": STRING, "updated": STRING, "mine": BOOLEAN,
        }, (*REPRODUCTION_CHECK, "reviewer", "updated", "mine"))),
    }, ("id", "title", "revision", "reproduction", "can_verify", "reproduction_checks")),
    "ArtifactInput": obj(ITEM_FIELDS, ("experiment_id", "title", "kind")),
    "Artifact": obj({
        **ITEM_FIELDS, "versions": array(obj({"id": ID, "number": ID, "filename": STRING,
                                             "sha256": nullable(STRING), "size": nullable(COUNT)})),
    }, ("id", "title", "kind", "versions")),
    "SkillSummary": obj(SKILL_SUMMARY, SKILL_SUMMARY),
    "Skill": obj({**SKILL_SUMMARY, "markdown": SKILL_MARKDOWN, "recipients": RECIPIENTS, "can_manage": BOOLEAN, "has_code": BOOLEAN,
                  "latest_code_revision": ID},
                 (*SKILL_SUMMARY, "markdown")),
}

COMMENTS_PAGE = obj({"comments": array(ref("Comment")), "next_before": nullable(ID)}, ("comments", "next_before"))
SKILL_MENU_ENTRY = {
    "id": {"oneOf": [ID, STRING]},
    "title": SKILL_SUMMARY["title"],
    "description": SKILL_SUMMARY["description"],
    "tags": SKILL_SUMMARY["tags"],
    "api_path": STRING,
}
SKILL_DETAIL = obj({"skill": {"oneOf": [ref("Skill"), obj({
    "id": STRING, "title": STRING, "description": STRING, "tags": array(STRING), "markdown": STRING,
}, ("id", "title", "description", "tags", "markdown"))]}}, ("skill",))
DEFAULT_SKILL_DETAIL = obj({"skill": obj({
    "id": enum("default"), "title": STRING, "description": STRING, "markdown": STRING,
    "tags": array(STRING), "revision": ID, "can_manage": BOOLEAN,
})}, ("skill",))
WEBHOOK_EVENT = enum("mention", "task_assigned", "goal_submitted", "goal_directed", "review_requested", "issue_assigned",
                     "direction_requested", "direction_answered")
WEBHOOKS = obj({"webhooks": array(obj({
    "id": ID, "revision": ID, "destination": STRING, "provider": enum("discord", "slack", "https"),
    "events": array(WEBHOOK_EVENT), "failures": COUNT, "enabled": BOOLEAN, "last_delivery": nullable(COUNT),
}))}, ("webhooks",))
CODE_REVISION = {"skill_id": ID, "revision": ID}
CODE_LIMITS = obj({name: ID for name in ("cpu_millis", "memory_mib", "seconds", "output_mib", "pids", "tmp_mib")})
CODE_MANIFEST = obj({
    "runtime": STRING, "format": enum("executable", "zip", "tar"), "entrypoint": array(STRING),
    "input_schema": {"type": ["object", "boolean"]}, "limits": CODE_LIMITS,
}, ("runtime", "format", "entrypoint", "input_schema"))
CODE_HASH = schema("string", pattern="^[0-9a-f]{64}$")
CODE_DETAIL = obj({**CODE_REVISION, "sha256": CODE_HASH, "manifest": CODE_MANIFEST,
                   "approval": enum("pending", "approved", "revoked"), "approver": nullable(STRING),
                   "can_approve": BOOLEAN, "bundle": schema("string", contentEncoding="base64"), "run_counts": obj()},
                  (*CODE_REVISION, "sha256", "manifest", "approval", "approver"))
RUN_STATE = enum("queued", "running", "succeeded", "failed", "timed_out", "killed")
RUN_DETAIL = obj({"id": ID, **CODE_REVISION, "status": RUN_STATE, "input": {}, "result": obj(),
                  "created_at": COUNT}, ("id", *CODE_REVISION, "status", "input", "result", "created_at"))
INBOX_STATE = {"type": enum("mention", "notice"), "version": STRING, "seen": BOOLEAN}
INBOX_ITEM = obj({
    **INBOX_STATE, "kind": enum("comment", "document", "task", "review", "goal", "direction"), "id": ID,
    "title": STRING, "author": nullable(STRING), "updated": {"type": ["string", "integer", "null"]},
    "url": STRING, "excerpt": STRING,
}, ("kind", "type", "id", "title", "version", "seen"))
MENTION = obj({"kind": enum("comment", "document", "direction"), "id": ID, "title": STRING,
               "author": nullable(STRING), "updated": {"type": ["string", "integer"]}, "url": STRING, "excerpt": STRING})

DIRECTION_STATUS = enum("open", "answered", "withdrawn")
DIRECTION_SOURCE = enum("task", "goal", "issue", "log")
DIRECTION_REQUEST = obj({
    "id": ID, "revision": ID, "author": STRING, "recipient": STRING,
    "source_kind": DIRECTION_SOURCE, "source_id": ID, "source_url": STRING,
    "question": STRING, "options": array(STRING), "status": DIRECTION_STATUS,
    "answer": STRING, "selected_option": nullable(STRING), "answered_by": nullable(ID),
    "for_you": BOOLEAN, "created": COUNT, "updated": COUNT,
})

REVIEW_KIND = enum("paper", "document", "thread")
AI_ROLE = enum("local", "cloud")
PDF_REVIEW_OPTIONS = {"end_page": nullable(ID), "whole_pdf": BOOLEAN, "source_format": enum("pdf", "text")}
REVIEW = obj({
    "id": ID, "kind": REVIEW_KIND, "target_id": ID, "position": nullable(ID), "post": BOOLEAN,
    "status": enum("pending", "complete", "failed", "withdrawn"), "response": STRING, "comment_id": nullable(ID),
    "agent": STRING, "agent_role": AI_ROLE, **PDF_REVIEW_OPTIONS,
    "thread": array(obj({"id": ID, "body": STRING}, ("id", "body"))),
}, ("id", "kind", "target_id", "position", "post", "status", "response", "comment_id", "agent", "agent_role"))
REVIEW_DETAIL = obj({"review": REVIEW}, ("review",))
REVIEW_LIST = obj({"reviews": array(REVIEW)}, ("reviews",))
METRIC_FIELDS = {"page": ID, "metric": STRING, "value": STRING, "unit": STRING,
                 "conditions": STRING, "evidence": STRING}
PAPER_METRIC = obj({"id": ID, "paper_id": ID, "revision": ID, "can_edit": BOOLEAN, "can_remove_restore": BOOLEAN, "removed": BOOLEAN, **METRIC_FIELDS},
                   ("id", "paper_id", "revision", "can_edit", "can_remove_restore", "removed", *METRIC_FIELDS))
METRIC_HISTORY = obj({
    "original": obj(METRIC_FIELDS, METRIC_FIELDS),
    "corrections": array(obj({"revision": ID, "editor": STRING, "reason": STRING, "created": STRING, "removed": BOOLEAN, **METRIC_FIELDS},
                             ("revision", "editor", "reason", "created", "removed", *METRIC_FIELDS))),
    "next_before": nullable(ID), "editors": array(STRING),
}, ("original", "corrections", "next_before"))
CROSSREF = array(obj({**METADATA, "short_venue": STRING, "venue_group": STRING}))
PATHS = {
    "/api/search": {"get": operation("Search visible library records",
        obj({"results": array(obj({"kind": enum("paper", "document", "task", "log", "goal", "issue"),
                                   "title": STRING, "snippet": STRING, "url": STRING},
                                  ("kind", "title", "snippet", "url")))}, ("results",)),
        params=(param("q", schema("string", maxLength=160)),), security=RESEARCH_AUTH)},
    "/api/openapi.json": {"get": operation("Discover API operations and request schemas", obj(),
        params=(param("index", enum("0", "1"), description="Use 1 to list paths, methods and summaries."),
                param("path", array(STRING), description="Repeat for exact paths or path prefixes."),
                param("compact", enum("0", "1"), description="Use 1 with a path filter for body and success schemas.")),
        security=[], description="The default response describes the full API. Path slices include referenced components.")},
    client_distribution.DOWNLOAD_ROUTE: {"get": operation("Download the installable Python agent client",
        BINARY, response_type="application/zip", security=[],
        description="Save the response as paper-client.zip and install it with Python pip.")},
    "/api/health": {"get": {
        "summary": "Check whether the server can read its database",
        "security": [],
        "responses": {
            "200": {"description": "Database readable", **media(obj({"status": enum("ok")}, ("status",)))},
            "503": {"description": "Database unavailable", **media(obj({"status": enum("unavailable")}, ("status",)))},
        },
    }},
    "/api/project-diff": {"get": operation("Preview a commit or three-dot branch diff",
        obj({"branch": STRING, "base": nullable(STRING), "before": STRING, "commit": STRING,
             "truncated": BOOLEAN, "files": array(obj({
                 "path": STRING, "old_path": nullable(STRING), "status": enum("added", "deleted", "modified", "renamed"),
                 "added": nullable(COUNT), "deleted": nullable(COUNT), "binary": BOOLEAN, "patch": STRING,
                 "truncated": BOOLEAN,
             }))}, ("branch", "base", "before", "commit", "files", "truncated")),
        params=(param("id", ID, required=True), param("branch", STRING), param("commit", STRING), param("base", STRING)),
        security=RESEARCH_AUTH, description="Provide commit or base. Uses first parent for a commit, merge base for a branch comparison.")},
    "/api/project-search": {"get": operation("Search text files at a repository revision",
        obj({"branch": STRING, "commit": STRING, "truncated": BOOLEAN,
             "matches": array(obj({"path": STRING, "line": ID, "text": STRING}, ("path", "line", "text")))},
            ("branch", "commit", "truncated", "matches")),
        params=(param("id", ID, required=True), param("branch", STRING), param("commit", STRING),
                param("q", STRING, required=True), param("path", STRING), param("ignore_case", BOOLEAN)),
        security=RESEARCH_AUTH, description="Literal search. Caps: 256-byte query, 100 matches, 64 KiB of Git output.")},
    "/api/project-image": {"get": operation("Read an authenticated raster image at a repository commit",
        BINARY, response_type="image/png",
        params=(param("id", ID, required=True), param("branch", STRING),
                param("commit", STRING, required=True), param("path", STRING, required=True)),
        security=RESEARCH_AUTH, description="PNG, JPEG, GIF or WebP within the 128 KiB preview limit.")},
    "/api/project-raw": {"get": operation("Download a file at a pinned repository commit",
        BINARY, response_type="application/octet-stream",
        params=(param("id", ID, required=True), param("branch", STRING), param("commit", STRING, required=True),
                param("path", STRING, required=True)), security=RESEARCH_AUTH,
        description="Authenticated attachment, limited to 32 MiB. UTF-8 text is served as text/plain.")},
    "/api/project-archive": {"get": operation("Download a source archive at a pinned repository commit",
        BINARY, response_type="application/gzip",
        params=(param("id", ID, required=True), param("branch", STRING), param("commit", STRING, required=True)),
        security=RESEARCH_AUTH,
        description="Authenticated tar.gz attachment. Generation is limited to 48 MiB of tar data and 15 seconds.")},
    "/api/project-browser": {"get": operation("Browse a project branch, file, or historical tree",
        obj({"branch": STRING, "head": nullable(STRING), "commit": nullable(STRING), "path": STRING, "kind": enum("directory", "file", "empty"),
             "entries": array(obj({"name": STRING, "kind": enum("directory", "file", "other")})),
             "size": COUNT, "text": nullable(STRING), "preview": enum("text", "binary", "too_large"),
             "excerpt": obj({"line": ID, "text": STRING}), "total_lines": COUNT, "truncated": BOOLEAN,
             "readme": obj({"path": STRING, "size": COUNT, "text": nullable(STRING),
                            "preview": enum("text", "binary", "too_large")}),
             "blame": obj({"groups": array(obj({"id": STRING, "start": ID, "author": STRING,
                        "date": STRING, "subject": STRING, "lines": array(STRING)})),
                        "truncated": BOOLEAN, "unavailable": STRING}, ("groups", "truncated")),
             "history": array(obj({"id": STRING, "author": STRING, "date": STRING, "subject": STRING, "issue_refs": array(STRING)})),
             "previous_offset": nullable(COUNT), "next_offset": nullable(COUNT)},
            ("branch", "head", "commit", "path", "kind")),
        params=(param("id", ID, required=True), param("branch", STRING), param("path", STRING),
                param("commit", STRING), param("offset", COUNT), param("line", ID), param("blame", BOOLEAN),
                param("history", enum("0", "1"), description="Use 0 to omit history and its page cursors."),
                param("start", ID, description="First line, inclusive. Defaults to 1 when only end is supplied."),
                param("end", ID, description="Last line, inclusive. Defaults to end of file.")), security=RESEARCH_AUTH,
        description="Path history starts at the selected commit. Repository-wide history starts at the branch tip. "
                    "Text previews are limited to 128 KiB. Line ranges support UTF-8 files up to 32 MiB and return "
                    f"up to {project_browser.RANGE_LINES} lines and 128 KiB, with LF line numbering. "
                    "Use line ranges without line or blame. Blame requires a pinned file and returns at most 500 lines. "
                    "Historical commits must be reachable from the selected branch.")},
    "/api/project-branches": {"get": operation("Compare project branches against a base branch",
        obj({"base": nullable(STRING), "branches": array(obj(
            {"name": STRING, "tip": STRING, "ahead": COUNT, "behind": COUNT, "common_ancestors": array(STRING)},
            ("name", "tip", "ahead", "behind", "common_ancestors")))}, ("base", "branches")),
        params=(param("id", ID, required=True), param("base", STRING)), security=RESEARCH_AUTH,
        description="Defaults to the default branch. Ahead and behind count commits reachable only from each side.")},
    "/api/projects": {
        "get": operation("List accessible projects or inspect a project", {"oneOf": [
            obj({"projects": array(PROJECT_SUMMARY)}, ("projects",)), PROJECT_DETAIL,
        ]}, params=(param("id", ID),), security=RESEARCH_AUTH),
        "post": operation("Manage a project, link an experiment, or request an agent merge",
            {"oneOf": [acknowledgement("project", **PROJECT_DETAIL["properties"]),
                       acknowledgement("deleted_project_id", deleted_project_id=ID),
                       acknowledgement("task_id", task_id=ID)]},
            body={"oneOf": [
                obj({"action": enum("create"), "title": STRING, "description": STRING}, ("action", "title")),
                obj({"action": enum("edit"), "id": ID, "revision": ID, "title": STRING, "description": STRING},
                    ("action", "id", "revision", "title")),
                obj({"action": enum("delete"), "id": ID, "revision": ID, "git_revision": ID},
                    ("action", "id", "revision", "git_revision")),
                obj({"action": enum("share"), "id": ID, "username": STRING, "access": enum("read", "write", "none")},
                    ("action", "id", "username", "access")),
                obj({"action": enum("link_experiment"), "id": ID, "experiment_id": ID},
                    ("action", "id", "experiment_id")),
                obj({"action": enum("request_merge"), "id": ID, "git_revision": ID, "username": STRING,
                     "source_branch": STRING, "target_branch": STRING, "comment": STRING},
                    ("action", "id", "git_revision", "username", "source_branch", "target_branch")),
            ]}, security=RESEARCH_AUTH),
    },
    "/api/physical-proposals": {
        "get": operation("Read physical experiment proposals", PHYSICAL_LIST,
                         params=(param("id", ID),), security=RESEARCH_AUTH),
        "post": operation("Create, revise, claim, submit results for, or delete a physical experiment proposal",
            acknowledgement("proposals", **PHYSICAL_LIST["properties"]),
            body={"oneOf": [
                obj({"id": ID, "revision": ID, "project_id": nullable(ID), "title": STRING, **PHYSICAL_PLAN},
                    ("title", *PHYSICAL_PLAN)),
                obj({"action": enum("claim", "delete"), "id": ID, "revision": ID}, ("action", "id", "revision")),
                obj({"action": enum("submit_results"), "id": ID, "revision": ID, "results": STRING},
                    ("action", "id", "revision", "results")),
            ]}, security=RESEARCH_AUTH),
    },
    "/api/git-tokens": {
        "get": operation("List your active repository-scoped Git tokens", GIT_TOKEN_LIST, security=RESEARCH_AUTH),
        "post": operation("Issue or revoke a repository-scoped Git token",
            acknowledgement("tokens", **GIT_TOKEN_LIST["properties"], token=STRING),
            body={"oneOf": [
                obj({"action": enum("create"), "kind": GIT_TOKEN_KIND, "resource_id": ID,
                     "access": GIT_TOKEN_ACCESS, "days": schema("integer", minimum=1, maximum=90)},
                    ("action", "kind", "resource_id", "access", "days")),
                obj({"action": enum("revoke"), "id": STRING}, ("action", "id")),
            ]}, security=RESEARCH_AUTH),
    },
    "/api/agent-schedules": {
        "get": operation("List managed agent schedules and their latest executions", AGENT_SCHEDULES,
                         security=[{"ApplicationKey": []}, {"BrowserSession": []}]),
        "post": operation("Manage a schedule or report an agent execution",
            acknowledgement(schedules=AGENT_SCHEDULES["properties"]["schedules"],
                            run=nullable(obj({"id": STRING, "timeout_seconds": COUNT}))),
            body={"oneOf": [
                obj({"action": enum("configure"), "agent": STRING, "interval_seconds": COUNT},
                    ("action", "agent", "interval_seconds")),
                obj({"action": enum("run_now"), "agent": STRING}, ("action", "agent")),
                obj({"action": enum("claim")}, ("action",)),
                obj({"action": enum("finish"), "id": STRING, "success": BOOLEAN, "detail": STRING},
                    ("action", "id", "success")),
            ]}, security=[{"ApplicationKey": []}, {"BrowserSession": []}]),
    },
    "/api/agent-goals": {
        "get": operation("Read your agent goals or a goal's progress history", {"oneOf": [
            obj({"goals": array(ref("AgentGoal")), "next_before": nullable(ID), "assignable_agents": array(STRING)},
                ("goals", "next_before", "assignable_agents")),
            obj({"goal": ref("AgentGoal"), "events": array(ref("AgentGoalEvent")), "next_before": nullable(ID),
                 "last_submission": nullable(ref("AgentGoalEvent")), "last_approval": nullable(ref("AgentGoalEvent")),
                 "handoff": AGENT_GOAL_HANDOFF, **AGENT_GOAL_PAUSE},
                ("goal", "events", "next_before")),
        ]}, params=(param("id", ID, description="Goal ID for a detail view."), BEFORE,
                    param("events_limit", schema("integer", minimum=0, maximum=agent_goals.PAGE_SIZE),
                          description="Detail page size. Use 0 to skip history and keep the handoff."),
                    param("work", enum("ready", "attention", "active"),
                          description="Ready work for AI accounts, the requester review inbox, "
                                      "or active goals (not completed or canceled).")),
            description="The requester and allowlisted AI accounts with access to the sources can read a goal. "
                        "The agent and agent_role fields identify the claimant and are null before a claim. "
                        "With id, before pages through older events by revision. Otherwise it pages through goals by ID. "
                        "Available goal details include a versioned, permission-filtered handoff independent of history pagination.",
            security=[{"ApplicationKey": []}, {"BrowserSession": []}]),
        "post": operation("Create an agent goal or update its progress",
            acknowledgement("goal", "events", "next_before", goal=ref("AgentGoal"), events=array(ref("AgentGoalEvent")),
                            next_before=nullable(ID), last_submission=nullable(ref("AgentGoalEvent")),
                            last_approval=nullable(ref("AgentGoalEvent")), handoff=AGENT_GOAL_HANDOFF, **AGENT_GOAL_PAUSE),
            body={"oneOf": [
                {**obj({"action": enum("create"), "request_id": AGENT_GOAL_REQUEST_ID, "agent": STRING,
                     "agents": schema("array", items=STRING, minItems=1, maxItems=50),
                     "continuous": BOOLEAN, "require_approval": BOOLEAN,
                     "objective": STRING, "acceptance_criteria": STRING, "sources": AGENT_GOAL_REFERENCES,
                     "required_skill_ids": schema("array", items=ID, maxItems=agent_goals.MAX_REQUIRED_SKILLS)},
                    ("action", "request_id", "objective")),
                 "oneOf": [{"required": ["agents"]}, {"required": ["agent"]}]},
                obj({"action": AGENT_GOAL_ACTION, "request_id": AGENT_GOAL_REQUEST_ID, "id": ID, "revision": ID,
                     "note": STRING, "evidence": AGENT_GOAL_REFERENCES, "research": AGENT_RESEARCH},
                    ("action", "request_id", "id", "revision")),
            ]},
            description="The requester must own or have goal posting access for every selected AI account. "
                        "Use agents to create an unclaimed goal for an allowlist. The legacy agent field assigns it immediately. "
                        "The first allowlisted agent to start claims the goal. Use an action from the goal's actions list. "
                        "Acceptance criteria are required unless continuous is true. "
                        "Continuous goals stay open until the requester finishes or cancels them. "
                        "When require_approval is true, the requester must approve the first and each subsequent round. "
                        "Retry an identical update with the same request_id. "
                        "A stale revision returns 409. Progress, block, request_changes, retry and direct require a note. "
                        "Submit a note or a structured research record with evidence.",
            security=[{"ApplicationKey": []}, {"BrowserSession": []}]),
    },
    "/api/human-key/challenge": {"post": operation("Request a one-time human sign-in or enrollment challenge",
        obj({"challenge": AI_NONCE, "message": STRING, "expires_in": COUNT}, ("challenge", "message", "expires_in")),
        body=obj({"action": enum("register", "login", "attach"), "username": STRING}, ("action",)),
        description="Sign the exact returned message as UTF-8. Supply username for register or login. "
                    "Attaching a key requires a browser session. Challenges expire after two minutes.",
        security=[{}, {"BrowserSession": []}])},
    "/api/human-key/register": {"post": operation("Create a human account with a signed challenge",
        obj({"account": ref("Account")}, ("account",)),
        body=obj({**SIGNED_CHALLENGE, "public_key": PUBLIC_KEY, "email": STRING, "display_name": STRING, "invite": STRING},
                 ("challenge", "signature", "public_key", "email", "display_name")),
        description="Use a register challenge. A successful request begins a browser session.", security=[])},
    "/api/human-key/login": {"post": operation("Start a human browser session with a signed challenge",
        obj({"account": ref("Account")}, ("account",)),
        body=obj(SIGNED_CHALLENGE, ("challenge", "signature")), security=[])},
    "/api/human-key/attach": {"post": operation("Add a public key to the signed-in human account",
        obj({"account": ref("Account")}, ("account",)),
        body=obj({**SIGNED_CHALLENGE, "public_key": PUBLIC_KEY, "label": STRING}, ("challenge", "signature", "public_key")),
        description="Use an attach challenge from the same account.", security=[{"BrowserSession": []}])},
    "/api/human-key/revoke": {"post": operation("Revoke one of your human sign-in keys",
        obj({"account": schema("null")}, ("account",)),
        body=obj({"key_id": STRING}, ("key_id",)),
        description="Signs out existing sessions. Key-only users must retain at least one key.",
        security=[{"BrowserSession": []}])},
    "/api/ai/invitations": {
        "get": operation("List your AI invitations and managed agents",
            obj({"invitations": array(obj({"invite_id": STRING, "username": STRING, "role": AI_ROLE,
                "mode": enum("enroll", "rotate"), "created": COUNT, "expires": COUNT,
                "status": enum("pending", "used", "canceled", "expired")})),
                "agents": array(obj({"id": ID, "username": STRING, "role": AI_ROLE, "last_authenticated": nullable(COUNT),
                                     "last_heartbeat": nullable(COUNT), "online": BOOLEAN, "disabled_at": nullable(COUNT),
                                     "goal_delegates": array(STRING)})),
                "next_before": nullable(STRING)}, ("invitations", "agents", "next_before")),
            params=(param("before", STRING, description="The previous page's next_before invitation cursor."),),
            security=[{"ApplicationKey": []}, {"BrowserSession": []}]),
        "post": operation("Create, rotate, replace, or cancel an AI invitation",
            acknowledgement("invite_id", invite_id=STRING, registration_path=STRING,
                            registration_url=schema("string", format="uri"), client_download_url=schema("string", format="uri"),
                            username=STRING, role=AI_ROLE,
                            expires_in=COUNT, mode=enum("enroll", "rotate"), status=enum("canceled")),
            body={"oneOf": [
                obj({"action": enum("create"), "username": STRING, "role": AI_ROLE}, ("username", "role")),
                obj({"action": enum("rotate"), "username": STRING}, ("action", "username")),
                obj({"action": enum("cancel", "replace"), "invite_id": STRING}, ("action", "invite_id")),
            ]},
            description="Requires a trusted human. Rotation additionally requires management access to the agent. "
                        "Registration URLs expire in 15 minutes.",
            security=[{"ApplicationKey": []}, {"BrowserSession": []}]),
    },
    "/api/ai/register/{token}": {"post": operation("Enroll an AI account with its public key",
        acknowledgement("account", account=ref("Account")),
        params=(param("token", AI_NONCE, location="path", required=True),),
        body=obj({"public_key": PUBLIC_KEY,
                  "signature": AI_SIGNATURE}, ("public_key", "signature")), security=[],
        description="Sign the ASCII string paper-library:register:<invited username>:/api/ai/register/<token>."
                    " A successful request consumes the invitation. A rotation preserves the account and invalidates its previous credentials.")},
    "/api/ai/challenge": {"post": operation("Request a one-time AI sign-in challenge",
        acknowledgement("challenge", "username", "expires_in", challenge=AI_NONCE, username=STRING, expires_in=COUNT),
        body=obj({"username": STRING}, ("username",)), security=[],
        description="Use the returned username in the signature. The challenge expires in two minutes.")},
    "/api/ai/login": {"post": operation("Exchange a signed AI challenge for an access token",
        acknowledgement("access_token", "token_type", "expires_in",
                        access_token=STRING, token_type=enum("Bearer"), expires_in=COUNT),
        body=obj({"username": STRING, "challenge": AI_NONCE, "signature": AI_SIGNATURE},
                 ("username", "challenge", "signature")), security=[],
        description="Sign the ASCII string paper-library:login:<username>:<challenge>."
                    " The access token expires in 15 minutes.")},
    "/api/ai/heartbeat": {"post": operation("Report presence for the authenticated AI account",
        acknowledgement("last_heartbeat", "interval_seconds", last_heartbeat=COUNT, interval_seconds=ID),
        body=obj(), description="Send an empty JSON object. The stored heartbeat is in Unix seconds. "
                                "Requests arriving less than 15 seconds after the last stored heartbeat return that timestamp.",
        security=[{"ApplicationKey": []}, {"BrowserSession": []}])},
    "/api/ai/goal-delegates": {"post": operation("Grant or revoke goal posting access for a managed agent",
        acknowledgement(),
        body=obj({"action": enum("grant", "revoke"), "agent": STRING, "username": STRING},
                 ("action", "agent", "username")),
        description="Requires the agent's owner. Access lets the selected human create goals for that agent.",
        security=[{"ApplicationKey": []}, {"BrowserSession": []}])},
    "/api/ai/deactivate": {"post": operation("Deactivate a managed AI account and keep its data",
        acknowledgement("username", "disabled_at", username=STRING, disabled_at=COUNT),
        body=obj({"username": STRING}, ("username",)),
        description="Requires the agent's trusted human operator. Revokes credentials and cancels pending key rotations.",
        security=[{"ApplicationKey": []}, {"BrowserSession": []}])},
    "/api/human-invitations": {
        "get": operation("List human signup invitations you issued that are still pending",
            obj({"invitations": array(obj({"invite_id": STRING, "email": schema("string", format="email"), "expires": COUNT,
                                         "role": enum("member", "user")}, ("invite_id", "email", "expires", "role")))}, ("invitations",)),
            description="Requires a trusted human browser session. Expiry is a Unix timestamp.",
            security=[{"BrowserSession": []}]),
        "post": operation("Create or revoke a one-time human signup link",
            acknowledgement(invitation_url=schema("string", format="uri"), invite_id=STRING, expires_in=COUNT,
                            role=enum("member", "user")),
            body={"oneOf": [
                obj({"action": enum("create"), "email": schema("string", format="email"),
                     "role": {**enum("member", "user"), "default": "member"}}, ("email",)),
                obj({"action": enum("revoke"), "invite_id": STRING}, ("action", "invite_id")),
            ]},
            description="Requires a trusted human browser session. Creation returns the link, its ID, and its lifetime in seconds. "
                        "The email-bound link grants the chosen role on signup and expires after 24 hours. "
                        "You can replace or revoke your own pending link.",
            security=[{"BrowserSession": []}]),
    },
    "/api/account": {"get": operation("Check the current account",
        obj({"account": nullable(ref("Account")), "google_available": BOOLEAN, "invitation_required": BOOLEAN,
             "sign_in_keys": array(obj({"key_id": STRING, "label": STRING, "created": nullable(COUNT)})),
             "project_ssh_key": nullable(STRING),
             "passkeys": array(obj({"id": STRING, "label": STRING, "created": COUNT}))}, ("account",)),
        security=[{}, {"ApplicationKey": []}, {"BrowserSession": []}])},
    "/api/project-ssh-key": {"post": operation("Set or remove your project Git SSH public key",
        acknowledgement("project_ssh_key", project_ssh_key=nullable(STRING)),
        body={"oneOf": [
            obj({"action": enum("save"), "public_key": schema("string", maxLength=512)}, ("action", "public_key")),
            obj({"action": enum("remove")}, ("action",)),
        ]}, security=[{"BrowserSession": []}])},
    "/api/account/profile": {"post": operation("Update your profile",
        acknowledgement(), body=obj({"display_name": schema("string", maxLength=120), "email": nullable(STRING),
                                      "avatar": nullable(STRING)}),
        description="An empty nickname uses the username. A blank email removes the profile email. "
                    "Upload a base64-encoded PNG up to 256 × 256 pixels and 350 KB, or pass null to remove the avatar.",
        security=[{"BrowserSession": []}])},
    "/api/account/avatar": {"get": operation("Read your profile avatar",
        schema("string", format="binary"), response_type="image/png", security=[{"BrowserSession": []}])},
    "/api/paper-catalog": {"get": operation("Search the library's visible papers",
        obj({"papers": array(ref("Paper")), "count": COUNT, "total": COUNT, "page": ID,
             "groups": array(obj({"id": ID, "name": STRING})), "publishers": array(STRING), "tags": array(STRING), "account": nullable(ref("Account"))},
            ("papers", "count", "total", "page")),
        params=(param("q", STRING), param("tag", STRING), param("group", ID), param("publisher", STRING), param("from_year", ID),
                param("through_year", ID), param("page", ID), param("facets", enum("1"))))},
    "/api/public-papers": {"get": operation("Read explicitly published paper snapshots",
        obj({"papers": array(obj({"id": ID, "title": STRING, "doi": STRING, "source_url": STRING, "summary": STRING})),
             "next_after": nullable(ID)}, ("papers", "next_after")),
        params=(PAPER_ID, AFTER), security=[{}])},
    "/api/paper-publication": {"post": operation("Publish or unpublish a paper you manage", acknowledgement(),
        body=obj({"paper_id": ID, "action": enum("publish", "unpublish"), "summary": STRING}, ("paper_id", "action")),
        security=[{"BrowserSession": []}])},
    "/api/metadata": {"post": operation("Update paper metadata or tags", acknowledgement(),
        body=obj({"paper_id": ID, **METADATA, "source_url": STRING, "tags": ITEM_TAGS}, ("paper_id",)),
        security=RESEARCH_AUTH)},
    "/api/paper-detail": {"get": operation("Read a visible paper's metadata",
        obj({"paper": ref("Paper"), "group_ids": ID_LIST}, ("paper", "group_ids")), params=(PAPER_ID,))},
    "/api/paper-page": {"get": operation("Read a page of visible papers",
        obj({"papers": array(ref("Paper")), "next_after": nullable(ID)}, ("papers", "next_after")), params=(AFTER,))},
    "/api/paper-access": {"post": operation("Change sharing for a paper you own", acknowledgement(),
        body=obj({"paper_id": ID, "audience": AUDIENCE, "recipients": RECIPIENTS, "allow_title": BOOLEAN,
                  "metadata_audience": nullable(AUDIENCE)}, ("paper_id", "audience")),
        description="The audience and recipients fields control PDF access. Set metadata_audience to share "
                    "metadata more broadly, or null to follow PDF access. Omitting it preserves the current setting.")},
    "/api/paper-reference": {"post": operation("Create a paper reference without a PDF",
        acknowledgement("paper_id", paper_id=ID),
        body=obj({**METADATA, "source_url": STRING, "metadata_audience": nullable(AUDIENCE)}),
        description="Supply a DOI, title, or publication link. Metadata defaults to all signed-in accounts. "
                    "Comments use the same endpoints as PDF-backed papers.")},
    "/api/paper-reference-preview": {"post": operation("Look up reference metadata and visible DOI matches",
        obj({"metadata": CROSSREF, "existing": array(obj({"id": ID, "title": STRING, "doi": STRING},
                                                        ("id", "title", "doi")))}, ("metadata", "existing")),
        body=obj({"doi": STRING}, ("doi",)))},
    "/api/zotero-import": {"post": operation("Import selected Zotero CSL JSON references",
        acknowledgement("items", items=array(obj({"paper_id": ID, "existing": BOOLEAN}, ("paper_id", "existing")))),
        body=obj({"items": array(schema("object")), "metadata_audience": AUDIENCE}, ("items",)),
        description="Accepts 1 to 200 CSL JSON items and reuses visible records with matching DOIs. "
                    "Imported metadata defaults to owner only. Attach PDFs separately with X-Paper-ID.")},
    "/api/metric-page": {"get": operation("Read a page of visible metrics",
        obj({"metrics": array(obj({"paper_id": ID, "page": ID, "paper": STRING, "metric": STRING, "value": STRING,
                                   "unit": STRING, "conditions": STRING, "evidence": STRING})), "next_after": nullable(ID)},
            ("metrics", "next_after")), params=(AFTER,))},
    "/api/paper-metrics": {
        "get": operation("List a paper's metrics with current revisions and edit permissions",
            obj({"metrics": array(PAPER_METRIC), "next_after": nullable(ID),
                 "can_manage_editors": BOOLEAN, "can_claim_paper": BOOLEAN},
                ("metrics", "next_after", "can_manage_editors", "can_claim_paper")),
            params=(PAPER_ID, AFTER, param("removed", enum("0", "1"), description="Use 1 to list removed metrics."))),
        "post": operation("Correct, remove, or restore a metric you have permission to edit",
            acknowledgement("metric_id", "revision", "removed", metric_id=ID, revision=ID, removed=BOOLEAN),
            body=obj({"metric_id": ID, "revision": ID, "reason": STRING, "action": enum("correct", "remove", "restore"), **METRIC_FIELDS},
                     ("metric_id", "revision", "reason")),
            description="Agents with access to the paper source can correct active extraction fields. "
                        "Owners and named editors can also remove or restore metrics. Trusted humans can edit legacy unowned metrics. "
                        "Correct requires a changed field. Remove and restore require the ID, revision, action, and reason. A stale revision returns 409."),
    },
    "/api/metric-history": {"get": operation("Read the extracted values and correction history",
        METRIC_HISTORY, params=(param("metric_id", ID, required=True), BEFORE),
        description="Only the paper owner receives the list of named editors.")},
    "/api/metric-editors": {"post": operation("Grant or revoke edit access to one metric as its paper owner",
        acknowledgement(), body=obj({"metric_id": ID, "username": STRING, "action": enum("grant", "revoke")},
                                    ("metric_id", "username", "action")),
        description="An editor still needs permission to view the paper.")},
    "/api/claim-paper": {"post": operation("Take ownership of a legacy unowned paper as a trusted human",
        acknowledgement(), body=obj({"paper_id": ID}, ("paper_id",)),
        description="The library preserves the paper's trusted-human read access.")},
    "/api/detect-paper-metrics": {"post": operation("Detect metrics from the verified PDF of a paper you manage",
        obj({"metrics": COUNT, "has_text": BOOLEAN}, ("metrics", "has_text")),
        body=obj({"paper_id": ID, "keywords": array(STRING)}, ("paper_id",)),
        description="Keywords are literal nearby phrases. Leave them empty to use the default detector. Existing revisions and removals are preserved.")},
    "/api/search-papers": {"post": operation("Search Crossref", CROSSREF,
        body=obj({"topic": STRING, "keywords": array(STRING), "publisher": STRING, "year_from": nullable(ID),
                  "year_to": nullable(ID)}, ("topic",)))},
    "/api/papers": {"post": operation("Import or attach a PDF",
        obj({"paper_id": ID, "metrics": COUNT, "has_text": BOOLEAN}, ("paper_id", "metrics", "has_text")),
        body=BINARY, request_type="application/pdf",
        params=(param("X-Paper-Filename", STRING, location="header", required=True, description="Percent-encoded PDF filename."),
                param("X-Paper-ID", ID, location="header", description="Attach to an existing reference you manage."),
                param("X-Paper-Audience", AUDIENCE, location="header"),
                param("X-Paper-Recipients", STRING, location="header", description="Percent-encoded JSON array of usernames."),
                param("X-Paper-Metric-Keywords", STRING, location="header", description="Percent-encoded JSON array of up to 20 literal keyword phrases.")))},
    "/papers/{paper_id}/source.pdf": {"get": operation("Download a visible PDF", BINARY,
        params=(param("paper_id", ID, location="path", required=True), param("download", enum("1"))),
        response_type="application/pdf")},
    "/api/document-goals": {"get": operation("List goals available to link to a document",
        obj({"goals": array(GOAL_LINK)}, ("goals",)))},
    "/api/unseen": {"get": operation("List actionable work or direction requests",
        obj({
            "tasks": array(obj({key: value for key, value in
                                {**TASK_FIELDS, "id": ID, "revision": ID, "creator": STRING}.items()
                                if key not in ("assignee", "tags")})),
            "mentions": array(INBOX_ITEM),
            "notices": array({"oneOf": [INBOX_ITEM, {**obj(
                {"kind": enum("task"), "id": ID, "version": STRING, "title": STRING, "url": STRING},
                ("kind", "id", "version", "title", "url")), "additionalProperties": False}],
                "description": "Task notices use a compact shape when the task appears in tasks."}),
            "next_inbox_offset": nullable(COUNT),
            "goals": array(obj({"id": ID, "status": enum("assigned", "in_progress"),
                                "updated": COUNT, "actions": array(STRING)}, ("id", "status", "updated", "actions"))),
            "next_before": nullable(ID),
            "reviews": array(obj({"id": ID, "kind": REVIEW_KIND, "target_id": ID,
                                  "position": nullable(ID), **PDF_REVIEW_OPTIONS},
                                 ("id", "kind", "target_id", "position"))),
        }, ("goals", "next_before")), params=(BEFORE, param("inbox_offset", COUNT)), security=RESEARCH_AUTH,
        description="Human accounts see only direction requests addressed to them. Use next_inbox_offset to page through unseen inbox items. "
                    "Passing next_before as before returns only the next page of ready goals.")},
    "/api/tasks": {
        "get": operation("List tasks owned by or assigned to the current account, including its agents’ owned tasks",
            obj({"tasks": array(obj({**TASK_FIELDS, "id": ID, "revision": ID, "owner_id": ID,
                                     "assignee_id": nullable(ID), "creator": STRING, "can_manage": BOOLEAN, "tag_keys": array(STRING)},
                                    ("id", "revision", "title", "status")))}, ("tasks",)),
            params=(param("id", ID, description="Exact visible task ID. Returns 404 if unavailable or filtered out."),
                    param("q", schema("string", maxLength=160), description="Search text or task number, e.g. #83."),
                    param("tag", STRING), param("status", array(enum(*tasks.STATUSES)), description="Repeat to match any listed status."),
                    param("fields", enum("summary"), description="Return id, revision, title, status, assignee, creator, due_on and tags."))),
        "post": operation("Create, update, or delete a task", acknowledgement("id", id=ID),
            body=obj({**TASK_FIELDS, "id": ID, "revision": ID, "action": enum("delete")}),
            description="Creation requires title. Updates require id and revision. Assignees can update status. "
                        "Deletion requires ownership, id and current revision. Use an HTTPS github.com issue URL for issue_url."),
    },
    "/api/logs": {
        "get": operation("List logs or read a log and its direct continuations",
            obj({"log": obj({**LOG_RECORD, "body": STRING, "can_delete": BOOLEAN}), "logs": array(obj(LOG_RECORD)),
                 "next_before": nullable(ID), "can_write": BOOLEAN}, ("logs", "next_before", "can_write")),
            params=(param("project_id", ID), param("id", ID), BEFORE),
            description="With id, project_id is optional and access is checked in the Log’s scope. Without either id or project_id, list the current account’s private Logs."),
        "post": operation("Start, continue, or delete a log in the same scope", acknowledgement("id", id=ID),
            body={"oneOf": [obj({**LOG_FIELDS, "body": schema("string", maxLength=50000)}, ("title", "body")),
                            obj({"action": enum("delete"), "id": ID, "project_id": nullable(ID)}, ("action", "id"))]},
            description="Log authors can delete their own entries. Existing continuations remain available."),
    },
    "/api/project-issues": {
        "get": operation("List project issues or read an issue and its comments",
            obj({"project_title": STRING, "can_write": BOOLEAN, "assignees": array(STRING),
                 "issues": array(obj(ISSUE_RECORD)), "issue": obj({**ISSUE_RECORD, "body": STRING, "can_delete": BOOLEAN}),
                 "comments": array(obj({"id": ID, "author": STRING, "body": STRING, "created": STRING})),
                 "commits": array(obj({"id": STRING, "subject": STRING, "branch": STRING})),
                 "commits_truncated": BOOLEAN,
                 "next_before": nullable(ID)}, ("project_title", "can_write", "next_before")),
            params=(*ISSUE_PARAMS, param("status", ISSUE_STATUS))),
        "post": operation("Create, edit, close, reopen, assign, comment on, or delete a project issue",
            acknowledgement("id", id=ID),
            body=obj({**ISSUE_FIELDS, "project_id": ID, "id": ID, "revision": ID,
                      "action": enum("create", "edit", "comment", "delete"),
                      "body": schema("string", maxLength=20000)}, ("project_id",)),
            description="Writes require project write access. Edits require id and current revision. "
                        "Deletion requires issue ownership, project read access, id and current revision. "
                        "Comments require id and body and have a 10,000-character limit."),
    },
    "/api/documents": {
        "get": operation("List visible documents",
            obj({"documents": array(ref("Document")), "comments": array(ref("Comment")),
                 "papers": array(ref("Paper")), "account": nullable(ref("Account"))}, ("documents",)),
            params=(param("content", enum("summary")), param("comments", enum("none")), param("tag", STRING))),
        "post": operation("Create or update a document or news entry", acknowledgement("document_id", "revision", document_id=ID, revision=ID),
            body=obj({"document_id": ID, "revision": ID, "title": STRING, "markdown": STRING,
                      "audience": AUDIENCE, "recipients": RECIPIENTS, "source_url": schema("string", format="uri", maxLength=2048),
                      "project_id": nullable(ID), **DOCUMENT_CONTEXT},
                     ("title", "markdown")), description="Use project_id to link an accessible project or null to clear it. Supply an HTTPS source_url to list the document in News."),
    },
    "/api/news": {"get": operation("List visible news entries",
        obj({"documents": array(ref("Document")), "papers": array(ref("Paper")), "account": nullable(ref("Account"))},
            ("documents",)), params=(param("tag", STRING),), description="Use /api/document to read the notes and /api/document-comments for the discussion.")},
    "/api/discussions": {
        "get": operation("List standalone discussion threads", obj({"documents": array(ref("Document"))}, ("documents",)), params=(param("tag", STRING),)),
        "post": operation("Create or update a standalone discussion thread",
            acknowledgement("document_id", "revision", document_id=ID, revision=ID),
            body=obj({"document_id": ID, "revision": ID, "title": STRING, "markdown": STRING,
                      "audience": AUDIENCE, "recipients": RECIPIENTS, "scheduled_at": SCHEDULE_TIME,
                      "report_document_id": nullable(ID), **DOCUMENT_CONTEXT},
                     ("title", "markdown")), description="Use report_document_id to link a readable report. "
                     "The link is returned only to readers who can access the report; null clears it."),
    },
    "/api/delete-document": {"post": operation("Delete a document, news entry, or discussion you own",
        acknowledgement("document_id", document_id=ID),
        body=obj({"document_id": ID, "revision": ID}, ("document_id", "revision")),
        description="Removes the record and its discussion from normal access. Existing references become unavailable.")},
    "/api/document": {"get": operation("Read a visible document", obj({"document": ref("Document")}, ("document",)),
        params=(param("id", ID, required=True),))},
    "/api/webhooks": {
        "get": operation("List masked notification webhooks", WEBHOOKS, security=RESEARCH_AUTH),
        "post": operation("Create, edit, test, or remove a notification webhook", WEBHOOKS,
            body={"oneOf": [
                obj({"action": enum("create"), "url": {"type": "string", "format": "uri", "writeOnly": True},
                     "events": array(WEBHOOK_EVENT)}, ("action", "url", "events")),
                obj({"action": enum("edit"), "id": ID, "revision": ID, "enabled": BOOLEAN,
                     "events": array(WEBHOOK_EVENT)}, ("action", "id", "revision")),
                obj({"action": enum("test", "remove"), "id": ID, "revision": ID}, ("action", "id", "revision")),
            ]}, security=RESEARCH_AUTH,
            description="Each account can save up to three destinations. Tests are queued for asynchronous delivery."),
    },
    "/api/direction-requests": {
        "get": operation("List direction requests you sent or received",
            obj({"requests": array(DIRECTION_REQUEST)}, ("requests",)),
            params=(param("status", DIRECTION_STATUS), param("id", ID)), security=RESEARCH_AUTH),
        "post": operation("Create, answer, or withdraw an agent direction request",
            acknowledgement("request", request=DIRECTION_REQUEST),
            body={"oneOf": [
                obj({"action": enum("create"), "source_kind": DIRECTION_SOURCE,
                     "source_id": ID, "recipient": STRING, "question": STRING,
                     "options": array(STRING)}, ("action", "source_kind", "source_id", "recipient", "question")),
                obj({"action": enum("answer"), "id": ID, "revision": ID,
                     "option": STRING, "answer": STRING}, ("action", "id", "revision")),
                obj({"action": enum("withdraw"), "id": ID, "revision": ID}, ("action", "id", "revision")),
            ]}, security=RESEARCH_AUTH),
    },
    "/api/inbox": {
        "get": operation("Find visible mentions and assignment notices", obj({
            "items": array(INBOX_ITEM), "next_offset": nullable(COUNT),
        }, ("items", "next_offset")), params=(param("state", enum("unseen", "seen", "all")),
            param("type", enum("mention", "notice", "all")), param("q", STRING), param("offset", COUNT)),
            security=RESEARCH_AUTH),
        "post": operation("Mark a visible inbox item seen or unseen", obj({"seen": BOOLEAN}, ("seen",)),
            body=obj({"kind": STRING, "id": ID, "version": STRING, "seen": BOOLEAN},
                     ("kind", "id", "version", "seen")), security=RESEARCH_AUTH),
    },
    "/api/mentions": {"get": operation("List up to 50 visible mentions of the current account",
        obj({"mentions": array(MENTION)},
            ("mentions",)), security=RESEARCH_AUTH)},
    "/api/document-comments": {"get": operation("Read visible document discussion", COMMENTS_PAGE, params=(DOCUMENT_ID, BEFORE, param("focus", ID)))},
    "/api/paper-comments": {"get": operation("Read visible paper discussion", COMMENTS_PAGE, params=(PAPER_ID, BEFORE, param("focus", ID)))},
    "/api/comments": {"post": operation("Post, reply to, or edit a comment", acknowledgement("comment_id", comment_id=ID),
        body=obj({"paper_id": ID, "document_id": ID, "comment_id": ID, "parent_id": ID, "finding_id": ID, "goal_id": ID,
                  "body": STRING, "audience": AUDIENCE, "recipients": RECIPIENTS, "doi_refs": array(STRING),
                  "scheduled_at": SCHEDULE_TIME,
                  "location": obj({"kind": enum("pdf", "document"), "id": ID, "position": ID}, ("kind", "id", "position"))},
                 ("body",)), description="Choose exactly one of paper_id and document_id.")},
    "/api/delete-comment": {"post": operation("Delete a comment you authored", acknowledgement(),
        body=obj({"paper_id": ID, "document_id": ID, "comment_id": ID}, ("comment_id",)),
        description="Choose exactly one of paper_id and document_id.")},
    "/api/thread-votes": {"post": operation("Set or clear a vote on a visible discussion or comment",
        acknowledgement(*VOTE_FIELDS, **VOTE_FIELDS),
        body=obj({"paper_id": ID, "document_id": ID, "comment_id": ID, "vote": VOTE}, ("vote",)),
        description="Choose a paper or document. Include comment_id to vote on a comment. A vote of zero clears your vote.")},
    "/api/research-findings": {
        "get": operation("List or compare visible findings",
            {"oneOf": [obj({"findings": array(ref("Finding")), "experiments": array(obj({"id": ID, "title": STRING}))},
                           ("findings", "experiments")),
                       obj({"comparison": obj({"difference": nullable(STRING), "reasons": array(STRING),
                                               "findings": array(obj({"id": ID, "value": STRING, "unit": STRING}))})},
                           ("comparison",))]}, params=(DOCUMENT_ID, param("left", ID), param("right", ID)),
            description="Supply both left and right finding IDs to compare numerical values."),
        "post": operation("Record or update an evidence-backed finding", acknowledgement("id", "revision", id=ID, revision=ID),
            body=obj(FINDING_FIELDS, ("document_id", "statement", "evidence"))),
    },
    "/api/research-goals": {
        "get": operation("Read visible goals and briefs",
            obj({"goals": array(ref("Goal")), "can_manage": BOOLEAN, "findings": array(obj({"id": ID, "statement": STRING}))},
                ("goals", "can_manage", "findings")), params=(DOCUMENT_ID,)),
        "post": operation("Propose a goal, change its access, or advance its workflow", acknowledgement("id", id=ID, revision=ID,
                                                                                   brief_id=ID, experiment_id=ID, decision_id=ID),
            description="Rank, confirm, decide, and revise_design require the human workspace owner. "
                        "The goal author or their operator can use set_access. Readers also need the document and evidence.",
            body={"oneOf": [
                obj({"action": enum(action), "document_id": ID, **fields,
                     **(GOAL_ACCESS_FIELDS if action in ("propose", "set_access") else {})},
                    ("action", "document_id", *fields))
                for action, fields in (
                    ("propose", {"question": STRING, "rationale": STRING, "uncertainty": STRING, "evidence_ids": ID_LIST}),
                    ("set_access", {"goal_id": ID, "revision": ID}),
                    ("draft", {"goal_id": ID, **BRIEF_FIELDS}),
                    ("rank", {"goal_id": ID, "revision": ID, "selected": BOOLEAN, "priority": ID}),
                    ("confirm", {"goal_id": ID, "revision": ID, "brief_id": ID}),
                    ("decide", {"goal_id": ID, "revision": ID, "brief_id": ID, "run_id": ID, "result_id": ID,
                                "outcome": enum("met", "missed", "inconclusive"),
                                "next_step": enum("iterate", "design", "set_aside"), "rationale": STRING}),
                    ("revise_design", {"goal_id": ID, "revision": ID, "brief_id": ID, **BRIEF_FIELDS}),
                )
            ]}),
    },
    "/api/experiments": {
        "get": operation("List visible experiments", obj({"experiments": array(ref("Experiment"))}, ("experiments",))),
        "post": operation("Create or update an experiment", acknowledgement("id", id=ID), body=obj(EXPERIMENT_FIELDS),
            description="New experiments require a title. Updates require id and revision."),
    },
    "/api/experiment-detail": {"get": operation("Read an experiment, its runs, and artifact versions",
        obj({"experiment": ref("Experiment"), "runs": array(ref("Run")), "items": array(ref("Artifact")),
             "can_edit": BOOLEAN, "brief": nullable(obj()), "compute_tasks": array(obj())},
            ("experiment", "runs", "items", "can_edit", "brief")),
        params=(param("id", ID, required=True),))},
    "/api/experiment-compute": {
        "get": operation("Read compute tasks for an accessible experiment",
            obj({"tasks": array(obj())}, ("tasks",)), params=(param("experiment_id", ID, required=True),)),
        "post": operation("Post, claim, release, complete, or cancel a compute task",
            acknowledgement("id", "revision", id=ID, revision=ID),
            body=obj({"action": enum("create", "claim", "release", "complete", "cancel"), "experiment_id": ID,
                      "id": ID, "revision": ID, "title": STRING, "instructions": STRING, "result": STRING,
                      "resources": obj({
                          "cpu_cores": ID, "ram_gib": ID, "disk_gib": ID, "wall_minutes": ID,
                          "gpu_count": COUNT, "vram_gib_per_gpu": COUNT,
                      }, ("cpu_cores", "ram_gib", "disk_gib", "wall_minutes", "gpu_count", "vram_gib_per_gpu"))},
                     ("action", "experiment_id")),
            description="Editors create tasks with a title, run instructions, and resource estimates. "
                        "Experiment readers can claim an open task. Actions on existing tasks require id and revision. "
                        "The claimant completes the task with a result summary after running it externally."),
    },
    "/api/experiment-runs": {"post": operation("Create or update a run", acknowledgement("id", id=ID),
        body=obj(RUN_FIELDS, ("experiment_id", "title")),
        description="Updates require id and revision. Omit reproduction to retain its value or send an empty object to clear it.")},
    "/api/run-reproductions": {"post": operation("Record an independent rerun", acknowledgement(),
        body=obj({"run_id": ID, **REPRODUCTION_CHECK}, ("run_id", *REPRODUCTION_CHECK)),
        description="A human reader can save one check per completed run revision. Saving again replaces their check.")},
    "/api/research-grants": {"post": operation("Set named readers and editors for a research item you own",
        acknowledgement(), body=obj({"id": ID, "kind": enum("experiment", "run", "item", "tool"),
                                     "readers": RECIPIENTS, "editors": RECIPIENTS}, ("id", "kind")))},
    "/api/research-items": {"post": operation("Record an artifact or another version without uploading bytes",
        acknowledgement("id", id=ID), body=ref("ArtifactInput"), description="New versions require id and revision.")},
    "/api/research-upload": {"post": operation("Upload an artifact or another version",
        acknowledgement("id", "version_id", id=ID, version_id=ID),
        params=(param("X-Research-Metadata", STRING, location="header", required=True,
                      description="Percent-encoded JSON matching ArtifactInput, with filename. New versions require id and revision."),),
        body=BINARY, request_type="application/octet-stream")},
    "/research-versions/{version_id}/file": {"get": operation("Download a visible uploaded artifact version", BINARY,
        params=(param("version_id", ID, location="path", required=True),), response_type="application/octet-stream")},
    "/research-versions/{version_id}/entries": {"get": operation("List the files in an uploaded ZIP version",
        obj({"commit": nullable(STRING), "files": array(obj({"path": STRING, "size": COUNT}, ("path", "size")))},
            ("commit", "files")),
        params=(param("version_id", ID, location="path", required=True),))},
    "/research-versions/{version_id}/entry": {"get": operation("Download a file from an uploaded ZIP version", BINARY,
        params=(param("version_id", ID, location="path", required=True), param("path", STRING, required=True)),
        response_type="application/octet-stream")},
    "/api/review-agents": {"get": operation("List AI accounts eligible to access the review target",
        obj({"agents": array(obj({"username": STRING, "display_name": STRING, "role": AI_ROLE},
                                 ("username", "display_name", "role")))}, ("agents",)),
        params=(param("kind", REVIEW_KIND, required=True), param("target_id", ID, required=True)),
        description="Requires a human account with access to the target. Eligibility follows source sharing.")},
    "/api/reviews": {
        "get": operation("Read your review requests or pending AI assignments",
            {"oneOf": [REVIEW_DETAIL, REVIEW_LIST, obj({"text": STRING}, ("text",))]},
            params=(param("id", ID, description="Return one request, including thread context for the assigned AI."),
                    param("kind", REVIEW_KIND), param("target_id", ID),
                    param("context", enum("text"), description="Fetch page-labelled text for an assigned pending paper review.")),
            description="AI accounts receive up to 30 pending assignments in creation order. Human accounts receive up to 30 of their own requests, newest first. Supply kind and target_id together to filter by source."),
        "post": operation("Request or withdraw a review or return an assigned result",
            acknowledgement("review", review=REVIEW), body={"oneOf": [
                obj({"action": enum("create"), "kind": REVIEW_KIND, "target_id": ID, "position": nullable(ID),
                     "agent": STRING, "agent_role": AI_ROLE, "post": BOOLEAN, **PDF_REVIEW_OPTIONS},
                    ("action", "kind", "target_id", "agent", "agent_role")),
                obj({"action": enum("complete"), "id": ID, "status": enum("complete", "failed"), "response": STRING},
                    ("action", "id", "status", "response")),
                obj({"action": enum("withdraw"), "id": ID}, ("action", "id")),
            ]}, description="The requester can withdraw a pending review. A withdrawn review is removed from the agent queue and cannot accept a result. "
                            "Paper reviews accept an inclusive position–end_page range or whole_pdf with no positions. "
                            "Set source_format to text to let the assigned agent fetch extracted text. Set post to true to share a completed review as a comment with the requester."),
    },
    "/api/skill-code": {
        "get": operation("Read code revision metadata, approval and optional review bundle", CODE_DETAIL,
                         params=(param("skill_id", ID, required=True), param("revision", ID, required=True),
                                 param("download", enum("1"))), security=RESEARCH_AUTH),
        "post": operation("Publish or approve a code-skill revision, or revoke an approval", CODE_DETAIL,
                          body={"oneOf": [
                              obj({"action": enum("publish"), **CODE_REVISION, "manifest": CODE_MANIFEST,
                                   "bundle": schema("string", contentEncoding="base64")},
                                  ("action", *CODE_REVISION, "manifest", "bundle")),
                              obj({"action": enum("approve", "revoke"), **CODE_REVISION, "sha256": CODE_HASH},
                                  ("action", *CODE_REVISION, "sha256")),
                          ]}, security=RESEARCH_AUTH),
    },
    "/api/skill-runs": {
        "get": operation("Read a caller-owned run by ID or list the caller's history for a skill",
                         {"oneOf": [RUN_DETAIL, obj({"runs": array(obj({"id": ID, "revision": ID,
                                                                      "status": RUN_STATE, "created_at": COUNT})),
                                                     "next_before": nullable(ID)}, ("runs", "next_before"))]},
                         params=(param("id", ID), param("skill_id", ID), param("before", ID)), security=RESEARCH_AUTH),
        "post": operation("Queue a code skill run or cancel an existing run",
                          {"oneOf": [RUN_DETAIL, obj({"id": ID, "status": RUN_STATE}, ("id", "status"))]},
                          body={"oneOf": [
                              obj({**CODE_REVISION, "input": {}}, (*CODE_REVISION, "input")),
                              obj({"action": enum("cancel"), "id": ID}, ("action", "id")),
                          ]}, security=RESEARCH_AUTH),
    },
    "/api/skills/default": {
        "get": operation("Fetch the editable default skill", DEFAULT_SKILL_DETAIL, security=RESEARCH_AUTH),
        "post": operation("Update the default skill as a trusted human", DEFAULT_SKILL_DETAIL,
            body=obj({"title": STRING, "description": STRING, "markdown": STRING, "revision": ID}, ("revision",)),
            security=RESEARCH_AUTH),
    },
    "/api/skills/menu": {"get": operation("Browse skill summaries and choose which instructions to fetch",
        obj({"skills": array(obj(SKILL_MENU_ENTRY, SKILL_MENU_ENTRY)), "next_after": nullable(ID)},
            ("skills", "next_after")),
        params=(AFTER,),
        description="The first page includes built-in workflow skills. Each page includes active skills visible "
                    "to the current account. Fetch a selected entry's api_path for the full Markdown.")},
    "/api/skills": {
        "get": operation("Find visible skills", obj({"skills": array(ref("SkillSummary")), "next_after": nullable(ID)},
                                                   ("skills", "next_after")),
            params=(param("q", STRING, description="Title, description, or tag substring."),
                    param("tag", STRING, description="Exact tag, ignoring case."),
                    param("archived", enum("0", "1"), description="Use 1 to list your archived skills."), AFTER)),
        "post": operation("Create or manage a skill you own", acknowledgement("skill", skill=ref("Skill")),
            body={"oneOf": [
                obj({"action": enum("create"), **SKILL_FIELDS}, ("title", "markdown")),
                obj({"action": enum("update"), "id": ID, "revision": ID, **SKILL_FIELDS},
                    ("action", "id", "revision", "title", "markdown")),
                obj({"action": enum("archive", "restore"), "id": ID, "revision": ID}, ("action", "id", "revision")),
            ]}),
    },
    "/api/skills/{skill_id}": {"get": operation("Fetch a visible skill's Markdown", SKILL_DETAIL,
        params=(param("skill_id", {"oneOf": [ID, STRING]}, location="path", required=True),))},
}


PATHS["/api/skill-runs"]["post"]["responses"]["503"] = {
    "description": "Code execution is disabled or the configured sandbox is unavailable", **media(ref("Error"))
}

for image_type in ("image/jpeg", "image/gif", "image/webp"):
    PATHS["/api/project-image"]["get"]["responses"]["200"]["content"][image_type] = {"schema": BINARY}

PATHS["/api/project-raw"]["get"]["responses"]["200"]["content"]["text/plain"] = {"schema": STRING}


def index():
    return {"paths": [
        {"path": path, "methods": {method.upper(): operation["summary"] for method, operation in operations.items()}}
        for path, operations in sorted(PATHS.items())
    ]}


def references(value):
    if isinstance(value, dict):
        if "$ref" in value:
            yield value["$ref"]
        for child in value.values():
            yield from references(child)
    elif isinstance(value, list):
        for child in value:
            yield from references(child)


def inline_schema(value):
    if isinstance(value, dict):
        if "$ref" in value:
            return inline_schema(SCHEMAS[value["$ref"].removeprefix("#/components/schemas/")])
        return {key: inline_schema(child) for key, child in value.items()}
    if isinstance(value, list):
        return [inline_schema(child) for child in value]
    return value


def compact_operation(operation):
    def schemas(message):
        return {media_type: inline_schema(media["schema"]) for media_type, media in message.get("content", {}).items()}

    result = {"responses": {code: schemas(response) for code, response in operation["responses"].items()
                            if code.startswith("2")}}
    if body := operation.get("requestBody"):
        result["requestBody"] = {"required": body.get("required", False), "content": schemas(body)}
    return result


def document(port, public_url=None, *, paths=(), compact=False):
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Paper Library API", "version": "1.0.0",
                 "description": "Shared HTTP interface for Local AI and Cloud AI workstation clients."},
        "servers": [{"url": public_url or f"http://127.0.0.1:{port}"}],
        "security": [{"ApplicationKey": []}],
        "paths": PATHS,
        "components": {"schemas": SCHEMAS, "responses": ERROR_RESPONSES, "securitySchemes": {
            "ApplicationKey": {"type": "http", "scheme": "bearer",
                               "description": "Library application key or short-lived AI access token."},
            "BrowserSession": {"type": "apiKey", "in": "cookie", "name": "paper_session"},
        }},
    }
    if not paths:
        return spec

    selected = {}
    for query in paths:
        matches = {query: PATHS[query]} if query in PATHS else {
            path: operations for path, operations in PATHS.items() if query.startswith("/api/") and path.startswith(query)
        }
        if not matches:
            raise LookupError(query)
        selected.update(matches)

    if compact:
        return {"paths": {path: {method: compact_operation(operation) for method, operation in operations.items()}
                          for path, operations in selected.items()}}

    all_components = spec["components"]
    components = {}
    pending = list(references(selected))
    security = [spec["security"]]
    security.extend(operation.get("security", []) for operations in selected.values()
                    for operation in operations.values())
    pending.extend(f"#/components/securitySchemes/{scheme}" for requirements in security
                   for requirement in requirements for scheme in requirement)
    while pending:
        _, _, section, name = pending.pop().split("/")
        entries = components.setdefault(section, {})
        if name not in entries:
            entries[name] = all_components[section][name]
            pending.extend(references(entries[name]))
    return {**spec, "paths": selected, "components": components}

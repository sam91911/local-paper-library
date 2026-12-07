"""Private questions from agents about work both participants can access."""

import json
import time
import uuid

from . import accounts, agent_goals, findings, projects, reviews, sharing, skills, webhooks

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS direction_requests (
        id INTEGER PRIMARY KEY, revision INTEGER NOT NULL DEFAULT 1,
        author_id INTEGER NOT NULL REFERENCES accounts(id),
        recipient_id INTEGER NOT NULL REFERENCES accounts(id),
        source_kind TEXT NOT NULL CHECK (source_kind IN ('task','goal','issue','log')),
        source_id INTEGER NOT NULL, question TEXT NOT NULL, options TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','answered','withdrawn')),
        answer TEXT NOT NULL DEFAULT '', selected_option TEXT,
        answered_by INTEGER REFERENCES accounts(id), previous_attention TEXT NOT NULL DEFAULT '',
        created INTEGER NOT NULL, updated INTEGER NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS direction_requests_author ON direction_requests(author_id,id)",
    "CREATE INDEX IF NOT EXISTS direction_requests_recipient ON direction_requests(recipient_id,id)",
    """CREATE UNIQUE INDEX IF NOT EXISTS direction_requests_open_goal
        ON direction_requests(source_id) WHERE source_kind='goal' AND status='open'""",
)
STATES = ("open", "answered", "withdrawn")


def source(db, viewer, kind, source_id):
    if kind == "goal":
        goal = agent_goals.scoped_rows(db, viewer, goal_id=source_id).fetchone()
        if not goal or agent_goals.summary(db, viewer, goal)["source_unavailable"]:
            raise sharing.AccessDenied
        return goal, goal["requester_id"], None, f"/agent-goals?id={source_id}"
    if kind == "task":
        task = db.execute("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (source_id,)).fetchone()
        if not task or (task["assignee_id"] != viewer["id"] and
                        not sharing.is_owner(db, viewer, task["owner_id"])):
            raise sharing.AccessDenied
        return task, task["owner_id"], None, f"/tasks?task={source_id}"
    table = {"issue": "project_issues", "log": "activity_logs"}[kind]
    record = db.execute(f"SELECT * FROM {table} WHERE id=? AND deleted_at IS NULL", (source_id,)).fetchone()
    if not record:
        raise sharing.AccessDenied
    project_id = record["project_id"]
    if project_id is not None:
        projects.scope(db, viewer, project_id)
    elif record["author_id"] != viewer["id"]:
        raise sharing.AccessDenied
    url = (f"/project-issues?project_id={project_id}&id={source_id}"
           if kind == "issue" else f"/logs?id={source_id}")
    return record, record["author_id"], project_id, url


def detail(db, viewer, row):
    _, _, _, url = source(db, viewer, row["source_kind"], row["source_id"])
    fields = ("id", "revision", "author", "recipient", "source_kind", "source_id", "question",
              "status", "answer", "selected_option", "answered_by", "created", "updated")
    return {**{key: row[key] for key in fields}, "options": json.loads(row["options"]),
            "source_url": url, "for_you": viewer["id"] == row["recipient_id"]}


SELECT = """SELECT d.*,a.username AS author,r.username AS recipient FROM direction_requests d
            JOIN accounts a ON a.id=d.author_id JOIN accounts r ON r.id=d.recipient_id"""


def read(db, viewer, status=None, *, request_id=None):
    if status is not None and status not in STATES:
        raise ValueError("Choose open, answered, or withdrawn.")
    result = []
    for row in db.execute(SELECT + """
        WHERE (d.author_id=? OR d.recipient_id=?) AND (?='' OR d.status=?)
        AND (?=0 OR d.id=?) ORDER BY d.id DESC
        """, (viewer["id"], viewer["id"], status or "", status or "", request_id or 0, request_id or 0)):
        try:
            result.append(detail(db, viewer, row))
        except sharing.AccessDenied:
            continue
    return result


def text(value, label, limit, *, required=False):
    return skills.text(value, label, limit, required=required).strip()


def create(db, viewer, data, now):
    kind, source_id = data.get("source_kind"), findings.positive_id(data.get("source_id"))
    if kind not in ("task", "goal", "issue", "log"):
        raise ValueError("Choose a task, goal, issue, or log.")
    if viewer["role"] not in reviews.AI_ROLES:
        raise sharing.AccessDenied
    question = text(data.get("question"), "a question", 4000, required=True)
    options = data.get("options", [])
    if not isinstance(options, list) or len(options) > 5:
        raise ValueError("Provide up to five options.")
    options = [text(option, "an option", 160, required=True) for option in options]
    if len(set(options)) != len(options):
        raise ValueError("Options must be distinct.")
    username = text(data.get("recipient"), "a recipient username", 33, required=True)
    recipient = db.execute(
        f"""SELECT a.id,a.username,{accounts.ROLE_SQL.format(alias='a')} AS role
            FROM accounts a WHERE LOWER(a.username)=LOWER(?) AND a.role='user' AND a.disabled_at IS NULL""",
        (username.removeprefix("@"),),
    ).fetchone()
    if recipient is None:
        raise sharing.AccessDenied
    record, owner_id, project_id, _ = source(db, viewer, kind, source_id)
    source(db, recipient, kind, source_id)
    if owner_id != recipient["id"]:
        projects.scope(db, recipient, project_id, writing=True)
    attention = ""
    if kind == "goal":
        if record["agent_id"] != viewer["id"] or record["status"] not in agent_goals.OWNER_ACTIONS["direct"][0]:
            raise sharing.AccessDenied
        if db.execute("""SELECT 1 FROM direction_requests
                         WHERE source_kind='goal' AND source_id=? AND status='open'""", (source_id,)).fetchone():
            raise sharing.EditConflict("This goal already has an open direction request.")
        attention = record["attention"]
        db.execute("UPDATE agent_goals SET attention='direction' WHERE id=?", (source_id,))
    request_id = db.execute("""INSERT INTO direction_requests
        (author_id,recipient_id,source_kind,source_id,question,options,previous_attention,created,updated)
        VALUES (?,?,?,?,?,?,?,?,?) RETURNING id""",
        (viewer["id"], recipient["id"], kind, source_id, question, json.dumps(options), attention, now, now)
    ).fetchone()[0]
    webhooks.enqueue(db, recipient["id"], "direction_requested", "direction", request_id)
    return request_id


def update(db, viewer, data):
    action = data.get("action")
    now = int(time.time())
    if action == "create":
        request_id = create(db, viewer, data, now)
    elif action in ("answer", "withdraw"):
        request_id = findings.positive_id(data.get("id"))
        revision = findings.positive_id(data.get("revision"))
        participant = "recipient_id" if action == "answer" else "author_id"
        row = db.execute(SELECT + f" WHERE d.id=? AND d.{participant}=?", (request_id, viewer["id"])).fetchone()
        if row is None:
            raise sharing.AccessDenied
        record, _, _, _ = source(db, viewer, row["source_kind"], row["source_id"])
        if row["revision"] != revision or row["status"] != "open":
            raise sharing.EditConflict("This request changed. Reload it before continuing.")
        answer, option, answered_by = "", None, None
        status = "withdrawn"
        if action == "answer":
            option = data.get("option")
            if option is not None and option not in json.loads(row["options"]):
                raise ValueError("Choose one of the offered options.")
            answer = text(data.get("answer", ""), "an answer", 4000, required=option is None)
            status, answered_by = "answered", viewer["id"]
            if row["source_kind"] == "goal":
                if record["agent_id"] != row["author_id"]:
                    raise sharing.EditConflict("The goal assignment changed.")
                note = "\n\n".join(part for part in (option, answer) if part)
                agent_goals.update(db, viewer, {"action": "direct", "id": record["id"],
                    "revision": record["revision"], "note": note, "request_id": uuid.uuid4().hex})
        if row["source_kind"] == "goal":
            db.execute("UPDATE agent_goals SET attention=? WHERE id=? AND attention='direction'",
                       (row["previous_attention"], row["source_id"]))
        db.execute("""UPDATE direction_requests SET status=?,answer=?,selected_option=?,answered_by=?,
                      revision=revision+1,updated=? WHERE id=?""",
                   (status, answer, option, answered_by, now, request_id))
        if action == "answer" and row["source_kind"] != "goal":
            # A goal answer already sends goal_directed to the agent.
            webhooks.enqueue(db, row["author_id"], "direction_answered", "direction", request_id)
    else:
        raise ValueError("Choose create, answer, or withdraw.")
    return {"request": read(db, viewer, request_id=request_id)[0]}


def inbox_items(db, viewer):
    for item in read(db, viewer):
        if item["for_you"] and item["status"] == "open":
            category, title, author = "mention", "Direction requested", item["author"]
            excerpt = item["question"]
        elif not item["for_you"] and item["status"] == "answered":
            category, title, author = "notice", "Direction answered", item["recipient"]
            excerpt = "\n\n".join(part for part in (item["selected_option"], item["answer"]) if part)
        else:
            continue
        yield {"kind": "direction", "type": category, "id": item["id"], "title": title, "author": author,
               "excerpt": excerpt, "search_body": item["question"] + "\n" + excerpt,
               "url": f"/?direction={item['id']}#direction-{item['id']}",
               "updated": item["updated"], "version": str(item["revision"])}

"""Tasks shared between their creators and assignees."""

import re
from datetime import date

from . import accounts, findings, sharing, tags, webhooks

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES accounts(id),
    assignee_id INTEGER REFERENCES accounts(id),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','in_progress','closed')),
    due_on TEXT,
    issue_url TEXT,
    revision INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS tasks_owner ON tasks(owner_id);
CREATE INDEX IF NOT EXISTS tasks_assignee ON tasks(assignee_id);
"""
STATUSES = ("open", "in_progress", "closed")
SUMMARY_FIELDS = ("id", "revision", "title", "status", "assignee", "creator", "due_on", "tags")


def read(db, account, *, actionable=False, query=None, tag=None, task_id=None, statuses=(), fields=None):
    if any(status not in STATUSES for status in statuses):
        raise ValueError("Choose a valid task status.")
    if fields not in (None, "summary"):
        raise ValueError("Use fields=summary for compact tasks.")
    owner = sharing.owner_sql("t.owner_id")
    scope = ("t.status<>'closed' AND (t.assignee_id=:viewer OR (t.assignee_id IS NULL AND t.owner_id=:viewer))"
             if actionable else f"{owner} OR t.assignee_id=:viewer")
    params = sharing.viewer_params(account)
    filters = [f"({scope})", "t.deleted_at IS NULL"]
    if task_id is not None:
        params["task_id"] = task_id
        filters.append("t.id=:task_id")
    if statuses:
        status_params = {f"status_{index}": status for index, status in enumerate(dict.fromkeys(statuses))}
        params.update(status_params)
        filters.append("t.status IN (" + ", ".join(f":{key}" for key in status_params) + ")")
    if query:
        query = query.strip()
        if len(query) > 160 or "\x00" in query:
            raise ValueError("Search using up to 160 characters.")
        words = query.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
        params["search"] = f"%{words}%"
        filters.append("""(LOWER(t.title) LIKE :search ESCAPE '!' OR LOWER(t.description) LIKE :search ESCAPE '!'
                       OR LOWER(a.username) LIKE :search ESCAPE '!' OR CAST(t.id AS TEXT)=:task_number)""")
        params["task_number"] = query.removeprefix("#")
    if tag is not None:
        params["tag"] = tags.key(tag)
        filters.append("EXISTS (SELECT 1 FROM task_tags tt WHERE tt.task_id=t.id AND tt.tag=:tag)")
    items = [dict(row, can_manage=bool(row["can_manage"])) for row in db.execute(f"""
        SELECT t.*, o.username AS creator, a.username AS assignee, {owner} AS can_manage
        FROM tasks t JOIN accounts o ON o.id=t.owner_id
        LEFT JOIN accounts a ON a.id=t.assignee_id
        WHERE {" AND ".join(filters)}
        ORDER BY CASE WHEN t.status='closed' THEN 1 ELSE 0 END,
                 CASE WHEN t.due_on IS NULL THEN 1 ELSE 0 END, t.due_on, t.id DESC
    """, params)]
    if task_id is not None and not items:
        raise sharing.AccessDenied
    if not actionable:
        tags.attach(db, "task", items, include_keys=True)
    if fields == "summary":
        items = [{field: item[field] for field in SUMMARY_FIELDS} for item in items]
    return {"tasks": items}


def update(db, account, data):
    task_id = data.get("id")
    viewer = account["id"]
    status = data.get("status", "open")
    if status not in STATUSES:
        raise ValueError("Choose a task status.")

    existing = None
    deleting = data.get("action") == "delete"
    if deleting:
        task_id = findings.positive_id(task_id)
    if task_id is not None:
        existing = db.execute("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (findings.positive_id(task_id),)).fetchone()
        if not existing:
            raise sharing.AccessDenied
        owner = sharing.is_owner(db, account, existing["owner_id"])
        if not owner and (deleting or viewer != existing["assignee_id"]):
            raise sharing.AccessDenied
        revision = data.get("revision")
        if type(revision) is not int or existing["revision"] != revision:
            raise sharing.EditConflict("This task changed. Reload it before saving.")
        if deleting:
            if not db.execute(
                """UPDATE tasks SET deleted_at=CAST(CURRENT_TIMESTAMP AS TEXT), revision=revision+1
                   WHERE id=? AND revision=? AND deleted_at IS NULL""", (task_id, revision),
            ).rowcount:
                raise sharing.EditConflict("This task changed. Reload it before deleting.")
            return {"id": task_id}
        status = data.get("status", existing["status"])
        if not owner:
            if not db.execute("UPDATE tasks SET status=?,revision=revision+1 WHERE id=? AND revision=? AND deleted_at IS NULL",
                              (status, task_id, revision)).rowcount:
                raise sharing.EditConflict("This task changed. Reload it before saving.")
            return {"id": task_id}

    def field(name, default):
        return data.get(name, default if task_id is None else existing[name])

    title = field("title", "")
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 160:
        raise ValueError("Enter a task title of up to 160 characters.")
    description = field("description", "")
    if not isinstance(description, str) or len(description) > 10000:
        raise ValueError("Enter up to 10,000 characters of description.")
    due_on = field("due_on", None)
    if due_on is not None:
        if not isinstance(due_on, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", due_on):
            raise ValueError("Choose a deadline date or clear it.")
        date.fromisoformat(due_on)
    issue_url = field("issue_url", None)
    if issue_url is not None and (not isinstance(issue_url, str) or len(issue_url) > 512 or not re.fullmatch(
        r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[1-9][0-9]*", issue_url
    )):
        raise ValueError("Enter the HTTPS URL of a GitHub issue or clear it.")
    assignee_id = None if task_id is None else existing["assignee_id"]
    if "assignee" in data:
        assignee_id = None
        if data["assignee"] is not None:
            username = accounts.identity(data["assignee"])
            row = db.execute("SELECT id FROM accounts WHERE LOWER(username)=LOWER(?) AND disabled_at IS NULL",
                             (username,)).fetchone()
            if row is None:
                raise ValueError("Choose an active account as assignee.")
            assignee_id = row["id"]
    values = (title.strip(), description, status, due_on, issue_url, assignee_id)
    if task_id is None:
        task_id = db.execute("""
            INSERT INTO tasks(title,description,status,due_on,issue_url,assignee_id,owner_id)
            VALUES (?,?,?,?,?,?,?) RETURNING id
        """, (*values, viewer)).fetchone()[0]
    else:
        if not db.execute("""
            UPDATE tasks SET title=?,description=?,status=?,due_on=?,issue_url=?,assignee_id=?,revision=revision+1
            WHERE id=? AND revision=? AND deleted_at IS NULL
        """, (*values, task_id, revision)).rowcount:
            raise sharing.EditConflict("This task changed. Reload it before saving.")
    if status != "closed" and assignee_id != viewer and (
        existing is None or assignee_id != existing["assignee_id"] or existing["status"] == "closed"
    ):
        webhooks.enqueue(db, assignee_id, "task_assigned", "task", task_id)
    if "tags" in data:
        tags.save(db, "task", task_id, data["tags"])
    return {"id": task_id}

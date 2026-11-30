"""Running logs and issue threads stored within their workspace or project."""

from . import accounts, findings, projects, sharing, skills

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS activity_logs (
        id INTEGER PRIMARY KEY, author_id INTEGER NOT NULL REFERENCES accounts(id),
        project_id INTEGER REFERENCES projects(id),
        parent_id INTEGER REFERENCES activity_logs(id), root_id INTEGER REFERENCES activity_logs(id),
        title TEXT NOT NULL, body TEXT NOT NULL,
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        CHECK ((parent_id IS NULL) = (root_id IS NULL))
    )""",
    "CREATE INDEX IF NOT EXISTS activity_logs_personal ON activity_logs(author_id,id) WHERE project_id IS NULL",
    "CREATE INDEX IF NOT EXISTS activity_logs_project ON activity_logs(project_id,id)",
    "CREATE INDEX IF NOT EXISTS activity_logs_children ON activity_logs(parent_id,id)",
    """CREATE TABLE IF NOT EXISTS project_issues (
        id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL REFERENCES projects(id),
        author_id INTEGER NOT NULL REFERENCES accounts(id),
        assignee_id INTEGER REFERENCES accounts(id),
        title TEXT NOT NULL, body TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS project_issues_list ON project_issues(project_id,status,id)",
    """CREATE TABLE IF NOT EXISTS project_issue_comments (
        id INTEGER PRIMARY KEY, issue_id INTEGER NOT NULL REFERENCES project_issues(id),
        author_id INTEGER NOT NULL REFERENCES accounts(id), body TEXT NOT NULL,
        created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""",
    "CREATE INDEX IF NOT EXISTS project_issue_comments_thread ON project_issue_comments(issue_id,id)",
)

PAGE_SIZE = 30
LOG_COLUMNS = """l.id,l.project_id,l.parent_id,l.root_id,l.title,l.created,
                 a.username AS author,r.title AS root_title"""
LOG_FROM = """activity_logs l JOIN accounts a ON a.id=l.author_id
              LEFT JOIN activity_logs r ON r.id=l.root_id"""
ISSUE_COLUMNS = """i.id,i.project_id,i.title,i.status,i.revision,i.created,i.updated,
                   a.username AS author,i.assignee_id,m.username AS assignee"""
ISSUE_FROM = """project_issues i JOIN accounts a ON a.id=i.author_id
                LEFT JOIN accounts m ON m.id=i.assignee_id"""


def _page(db, select, source, scope, values, *, before=None, key="id"):
    if before is not None:
        scope += f" AND {key}<?"
        values = (*values, before)
    rows = [dict(row) for row in db.execute(
        f"SELECT {select} FROM {source} WHERE {scope} ORDER BY {key} DESC LIMIT ?",
        (*values, PAGE_SIZE + 1))]
    return rows[:PAGE_SIZE], rows[PAGE_SIZE - 1]["id"] if len(rows) > PAGE_SIZE else None


def _log_scope(db, account, project_id, *, writing=False):
    if project_id is None:
        return "l.project_id IS NULL AND l.author_id=?", account["id"], True
    project = projects.scope(db, account, project_id, writing=writing)
    return "l.project_id=?", project_id, project["owner_id"] == account["id"] or project["access"] == "write"


def read_logs(db, account, *, project_id=None, item_id=None, before=None):
    scope, value, can_write = _log_scope(db, account, project_id)
    if item_id is not None:
        row = db.execute(f"SELECT {LOG_COLUMNS},l.body FROM {LOG_FROM} WHERE {scope} AND l.id=?",
                         (value, item_id)).fetchone()
        if row is None:
            raise sharing.AccessDenied
        children, next_before = _page(db, LOG_COLUMNS, LOG_FROM, scope + " AND l.parent_id=?",
                                      (value, item_id), before=before, key="l.id")
        return {"log": dict(row), "logs": children, "next_before": next_before, "can_write": can_write}
    logs, next_before = _page(db, LOG_COLUMNS, LOG_FROM, scope, (value,), before=before, key="l.id")
    return {"logs": logs, "next_before": next_before, "can_write": can_write}


def create_log(db, account, data):
    project_id = data.get("project_id")
    scope, value, _ = _log_scope(db, account, project_id, writing=True)
    parent_id = data.get("parent_id")
    root_id = None
    if parent_id is not None:
        parent = db.execute(f"SELECT l.id,l.root_id FROM activity_logs l WHERE {scope} AND l.id=?",
                            (value, findings.positive_id(parent_id))).fetchone()
        if parent is None:
            raise sharing.AccessDenied
        root_id = parent["root_id"] or parent["id"]
    title = skills.text(data.get("title"), "a title", 160, required=True).strip()
    body = _body(data, 50000)
    item_id = db.execute("""INSERT INTO activity_logs(author_id,project_id,parent_id,root_id,title,body)
                            VALUES (?,?,?,?,?,?) RETURNING id""",
                         (account["id"], project_id, parent_id, root_id, title, body)).fetchone()[0]
    return {"id": item_id}


def _body(data, limit):
    return skills.text(data.get("body"), "text", limit, required=True)


def _issue(db, project_id, issue_id):
    row = db.execute(f"SELECT {ISSUE_COLUMNS},i.body FROM {ISSUE_FROM} WHERE i.project_id=? AND i.id=?",
                     (project_id, issue_id)).fetchone()
    if row is None:
        raise sharing.AccessDenied
    return row


def read_issues(db, account, project_id, *, item_id=None, before=None, status=None):
    project = projects.scope(db, account, project_id)
    result = {"project_title": project["title"],
              "can_write": project["owner_id"] == account["id"] or project["access"] == "write"}
    if result["can_write"]:
        result["assignees"] = [row[0] for row in db.execute(
            """SELECT a.username FROM accounts a
               LEFT JOIN project_members m ON m.account_id=a.id AND m.project_id=?
               WHERE a.disabled_at IS NULL AND (a.id=? OR m.access='write') ORDER BY a.username""",
            (project_id, project["owner_id"]))]
    if item_id is not None:
        result["issue"] = dict(_issue(db, project_id, item_id))
        result["comments"], result["next_before"] = _page(
            db, "c.id,c.body,c.created,a.username AS author",
            "project_issue_comments c JOIN accounts a ON a.id=c.author_id",
            "c.issue_id=?", (item_id,), before=before, key="c.id")
    else:
        scope, values = "i.project_id=?", (project_id,)
        if status is not None:
            if status not in ("open", "closed"):
                raise ValueError("Choose open or closed issues.")
            scope += " AND i.status=?"
            values = (*values, status)
        result["issues"], result["next_before"] = _page(
            db, ISSUE_COLUMNS, ISSUE_FROM, scope, values, before=before, key="i.id")
    return result


def _assignee(db, project, username):
    if username is None:
        return None
    username = accounts.identity(username)
    row = db.execute("""SELECT a.id FROM accounts a
                        LEFT JOIN project_members m ON m.account_id=a.id AND m.project_id=?
                        WHERE LOWER(a.username)=LOWER(?) AND a.disabled_at IS NULL
                          AND (a.id=? OR m.access='write')""",
                     (project["id"], username, project["owner_id"])).fetchone()
    if row is None:
        raise ValueError("Choose an active account with write access to this project.")
    return row["id"]


def write_issue(db, account, data):
    project_id = findings.positive_id(data.get("project_id"))
    project = projects.scope(db, account, project_id, writing=True)
    action = data.get("action", "create")
    if action == "create":
        title = skills.text(data.get("title"), "a title", 160, required=True).strip()
        body = _body(data, 20000)
        assignee = _assignee(db, project, data.get("assignee"))
        item_id = db.execute("""INSERT INTO project_issues(project_id,author_id,title,body,assignee_id)
                                VALUES (?,?,?,?,?) RETURNING id""",
                             (project_id, account["id"], title, body, assignee)).fetchone()[0]
        return {"id": item_id}
    item_id = findings.positive_id(data.get("id"))
    issue = _issue(db, project_id, item_id)
    if action == "comment":
        body = _body(data, 10000)
        db.execute("INSERT INTO project_issue_comments(issue_id,author_id,body) VALUES (?,?,?)",
                   (item_id, account["id"], body))
        return {"id": item_id}
    if action != "edit":
        raise ValueError("Choose create, edit, or comment.")
    if type(data.get("revision")) is not int or data["revision"] != issue["revision"]:
        raise sharing.EditConflict("This issue changed. Reload it before saving.")
    status = data.get("status", issue["status"])
    if status not in ("open", "closed"):
        raise ValueError("Choose open or closed.")
    title = skills.text(data.get("title", issue["title"]), "a title", 160, required=True).strip()
    body = _body(data, 20000) if "body" in data else issue["body"]
    assignee = _assignee(db, project, data["assignee"]) if "assignee" in data else issue["assignee_id"]
    db.execute("""UPDATE project_issues SET title=?,body=?,status=?,assignee_id=?,updated=CURRENT_TIMESTAMP,
                  revision=revision+1 WHERE id=?""", (title, body, status, assignee, item_id))
    return {"id": item_id}

"""Resolve usernames in saved content and list mentions with current access checks."""

import hashlib
import re
from datetime import datetime, timezone

from . import direction_requests, sharing, webhooks

USERNAME_MENTION = re.compile(r"(?<![A-Za-z0-9_.+@-])@([A-Za-z0-9][A-Za-z0-9_.-]{1,31})(?![A-Za-z0-9_.-])")
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS comment_mentions (
        comment_id INTEGER NOT NULL REFERENCES comments(id) ON DELETE CASCADE,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        PRIMARY KEY(account_id,comment_id)
    )""",
    """CREATE TABLE IF NOT EXISTS document_mentions (
        document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        PRIMARY KEY(account_id,document_id)
    )""",
    """CREATE TABLE IF NOT EXISTS inbox_seen (
        account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
        item_kind TEXT NOT NULL, item_id INTEGER NOT NULL, item_version TEXT NOT NULL,
        PRIMARY KEY(account_id,item_kind,item_id)
    )""",
    "CREATE INDEX IF NOT EXISTS comment_mentions_content ON comment_mentions(comment_id)",
    "CREATE INDEX IF NOT EXISTS document_mentions_content ON document_mentions(document_id)",
)


def sync(db, kind, content_id, author_id, content):
    names = {match.lower() for match in USERNAME_MENTION.findall(content)}
    table, field = {"comment": ("comment_mentions", "comment_id"),
                    "document": ("document_mentions", "document_id")}[kind]
    previous = {row[0] for row in db.execute(f"SELECT account_id FROM {table} WHERE {field}=?", (content_id,))}
    db.execute(f"DELETE FROM {table} WHERE {field}=?", (content_id,))
    candidates = sorted(names | {name.rstrip(".") for name in names})
    accounts = {}
    for start in range(0, len(candidates), 200):
        batch = candidates[start:start + 200]
        placeholders = ",".join("?" for _ in batch)
        accounts.update((row[0], row[1]) for row in db.execute(
            f"SELECT LOWER(username),id FROM accounts WHERE disabled_at IS NULL AND LOWER(username) IN ({placeholders})",
            batch))
    recipients = {accounts.get(name, accounts.get(name.rstrip("."))) for name in names}
    recipients -= {None, author_id}
    db.executemany(f"INSERT INTO {table}({field},account_id) VALUES (?,?)",
                   ((content_id, recipient) for recipient in recipients))
    if recipients - previous:
        source_table = "comments" if kind == "comment" else "documents"
        scheduled = db.execute(f"SELECT scheduled_at FROM {source_table} WHERE id=?", (content_id,)).fetchone()[0]
        if kind == "comment":
            context = db.execute("""WITH RECURSIVE ancestors AS (
                SELECT id,parent_id,document_id,scheduled_at FROM comments WHERE id=?
                UNION ALL SELECT c.id,c.parent_id,c.document_id,c.scheduled_at
                          FROM comments c JOIN ancestors a ON c.id=a.parent_id
            ) SELECT MAX(a.scheduled_at) AS thread_due,MAX(d.scheduled_at) AS document_due
              FROM ancestors a LEFT JOIN documents d ON d.id=a.document_id""", (content_id,)).fetchone()
            scheduled = max(context["thread_due"] or 0, context["document_due"] or 0)
        for recipient in recipients - previous:
            webhooks.enqueue(db, recipient, "mention", kind, content_id, due=scheduled or None)


def mention_items(db, account, *, target=None):
    from . import library

    params = sharing.viewer_params(account, comment_id=None, document_id=None)
    if target:
        params[f"{target[0]}_id"] = target[1]
        params["target_kind"] = target[0]
    else:
        params["target_kind"] = None
    rows = db.execute(sharing.PAPER_SCOPE + """
        SELECT 'comment' AS item_kind,c.id AS id,c.paper_id,c.document_id,c.updated AS updated,c.body AS body,
               d.kind AS document_kind,d.source_url,COALESCE(d.title,NULLIF(p.title,''),'Paper') AS title,
               a.username AS author
        FROM comment_mentions m JOIN comments c ON c.id=m.comment_id
        LEFT JOIN visible_papers p ON p.id=c.paper_id
        LEFT JOIN visible_documents d ON d.id=c.document_id
        LEFT JOIN comment_authors ca ON ca.comment_id=c.id LEFT JOIN accounts a ON a.id=ca.account_id
        WHERE m.account_id=:viewer AND c.deleted=0
          AND (:target_kind IS NULL OR (:target_kind='comment' AND c.id=:comment_id)) AND
          (d.id IS NOT NULL OR (p.id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM archived_papers x WHERE x.paper_id=p.id)))
        UNION ALL
        SELECT 'document',d.id,NULL,d.id,d.updated,d.markdown,d.kind,d.source_url,d.title,a.username
        FROM document_mentions m JOIN visible_documents d ON d.id=m.document_id
        JOIN accounts a ON a.id=d.owner_id WHERE m.account_id=:viewer
          AND (:target_kind IS NULL OR (:target_kind='document' AND d.id=:document_id))
        ORDER BY updated DESC,id DESC,item_kind
        """, params)
    result = []
    for row in rows:
        comment = row["item_kind"] == "comment"
        if comment and not library.can_reply(db, row["paper_id"], row["id"], account, row["document_id"]):
            continue
        if row["paper_id"] is not None:
            url = f"/papers?paper={row['paper_id']}"
        else:
            page = "discussions" if row["document_kind"] == "discussion" else "news" if row["source_url"] else "documents"
            url = f"/{page}?document={row['document_id']}"
        if comment:
            url += f"&comment={row['id']}#comment-{row['id']}"
        version = hashlib.sha256((str(row["updated"]) + "\n" + row["title"] + "\n" + row["body"]).encode()).hexdigest()
        result.append({"search_body": row["body"], "type": "mention", "kind": row["item_kind"], "id": row["id"], "title": row["title"],
                       "author": row["author"], "updated": row["updated"], "url": url, "version": version,
                       "excerpt": " ".join(row["body"].split())[:240]})
    return result


def document_link(db, document_id):
    row = db.execute("SELECT kind,source_url FROM documents WHERE id=?", (document_id,)).fetchone()
    page = "documents"
    if row:
        if row["kind"] == "discussion":
            page = "discussions"
        elif row["source_url"]:
            page = "news"
    return f"/{page}?document={document_id}"


def notice_items(db, account):
    from . import agent_goals, reviews

    viewer = account["id"]
    for row in db.execute(
        "SELECT t.*, a.username AS author FROM tasks t JOIN accounts a ON a.id=t.owner_id "
        "WHERE t.assignee_id=? AND t.owner_id<>? AND t.deleted_at IS NULL", (viewer, viewer),
    ):
        yield {"kind": "task", "id": row["id"], "version": str(row["revision"]),
               "title": row["title"], "search_body": row["description"],
               "excerpt": row["description"][:240], "author": row["author"],
               "updated": None, "url": f"/tasks?task={row['id']}"}
    agent = account["role"] in reviews.AI_ROLES
    scope = "agent_id" if agent else "requester_id"
    for row in db.execute(
        f"SELECT r.*, a.username AS author FROM review_requests r "
        f"JOIN accounts a ON a.id=r.{'requester_id' if agent else 'agent_id'} "
        f"WHERE r.{scope}=?", (viewer,),
    ):
        try:
            reviews.check_read_access(db, account, row, is_agent=agent)
        except (sharing.AccessDenied, ValueError):
            continue
        target_id = row["target_id"]
        if row["kind"] == "paper":
            url = f"/papers?paper={target_id}"
        elif row["kind"] == "document":
            url = document_link(db, target_id)
        else:
            comment = db.execute("SELECT paper_id,document_id FROM comments WHERE id=?", (target_id,)).fetchone()
            if comment is None:
                continue
            url = (f"/papers?paper={comment['paper_id']}" if comment["paper_id"] is not None
                   else document_link(db, comment["document_id"]))
            url += f"&comment={target_id}#comment-{target_id}"
        yield {"kind": "review", "id": row["id"], "version": row["status"],
               "title": f"{row['kind'].capitalize()} review {row['status']}", "excerpt": row["response"][:240],
               "search_body": row["response"], "author": row["author"], "updated": None, "url": url}
    for row in agent_goals.scoped_rows(db, account):
        try:
            goal = agent_goals.summary(db, account, row)
        except LookupError:
            continue
        if goal["source_unavailable"]:
            continue
        direction = db.execute(
            agent_goals.EVENT_SELECT + " AND e.revision=? AND e.action='direct'",
            (goal["id"], goal["revision"]),
        ).fetchone()
        excerpt = goal["objective"]
        if direction:
            event = agent_goals.visible_event(db, agent_goals.participants_for(row, account), direction)
            excerpt = event["note"]
        title = "Agent goal direction added" if direction else f"Agent goal {goal['status']}"
        yield {"kind": "goal", "id": goal["id"], "version": str(goal["revision"]),
               "title": title, "excerpt": excerpt[:240],
               "search_body": excerpt,
               "author": goal["requester"], "updated": goal["updated"], "url": f"/agent-goals?id={goal['id']}"}


def items(db, account, category):
    yield from (item for item in direction_requests.inbox_items(db, account)
                if category in ("all", item["type"]))
    if category != "notice":
        yield from mention_items(db, account)
    if category != "mention":
        yield from (dict(item, type="notice") for item in notice_items(db, account))


def time_order(value):
    if isinstance(value, str):
        try:
            timestamp = datetime.fromisoformat(value)
            return (timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)).timestamp()
        except ValueError:
            return 0
    return value or 0


def inbox(db, account, *, state="unseen", category="all", query="", offset=0, direction_only=False):
    if state not in ("all", "seen", "unseen") or category not in ("all", "mention", "notice"):
        raise ValueError("Choose a valid inbox status and type.")
    if len(query) > 200:
        raise ValueError("Use a search query of up to 200 characters.")
    seen = {(row["item_kind"], row["item_id"]): row["item_version"] for row in db.execute(
        "SELECT item_kind,item_id,item_version FROM inbox_seen WHERE account_id=?", (account["id"],)
    )}
    result = []
    query = query.strip().casefold()
    candidates = direction_requests.inbox_items(db, account) if direction_only else items(db, account, category)
    for item in candidates:
        item["seen"] = seen.get((item["kind"], item["id"])) == item["version"]
        if state != "all" and item["seen"] != (state == "seen"):
            continue
        search_body = item.pop("search_body")
        if query and query not in " ".join([item["title"], search_body, item["author"] or ""]).casefold():
            continue
        result.append(item)
    result.sort(key=lambda item: item["id"], reverse=True)
    result.sort(key=lambda item: time_order(item["updated"]), reverse=True)
    return {"items": result[offset:offset + 50],
            "next_offset": offset + 50 if len(result) > offset + 50 else None}


def set_seen(db, account, data):
    kind, item_id = data.get("kind"), data.get("id")
    version, seen = data.get("version"), data.get("seen")
    if kind not in ("comment", "document", "task", "review", "goal", "direction") or type(item_id) is not int or type(seen) is not bool:
        raise ValueError("Choose an inbox item and seen status.")
    category = "mention" if kind in ("comment", "document") else "all" if kind == "direction" else "notice"
    match = next((item for item in items(db, account, category) if item["kind"] == kind and item["id"] == item_id), None)
    if match is None:
        raise sharing.AccessDenied
    if version != match["version"]:
        raise sharing.EditConflict("This inbox item changed. Refresh and try again.")
    key = (account["id"], kind, item_id)
    if seen:
        db.execute("INSERT INTO inbox_seen(account_id,item_kind,item_id,item_version) VALUES (?,?,?,?) "
                   "ON CONFLICT (account_id,item_kind,item_id) DO UPDATE SET item_version=excluded.item_version",
                   (*key, version))
    else:
        db.execute("DELETE FROM inbox_seen WHERE account_id=? AND item_kind=? AND item_id=? AND item_version=?",
                   (*key, version))
    return {"seen": seen}

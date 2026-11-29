"""Access-aware links between documents, discussions, and goals."""

from . import agent_goals, findings, goals, projects, sharing


SCHEMA = """
CREATE TABLE IF NOT EXISTS document_contexts (
    document_id INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    topic TEXT NOT NULL DEFAULT '',
    research_goal_id INTEGER REFERENCES research_goals(id),
    agent_goal_id INTEGER REFERENCES agent_goals(id),
    report_document_id INTEGER REFERENCES documents(id) ON DELETE SET NULL,
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    CHECK (research_goal_id IS NULL OR agent_goal_id IS NULL)
)
"""
JOIN = " LEFT JOIN document_contexts dc ON dc.document_id=d.id"
COLUMNS = "COALESCE(dc.topic,'') AS topic,dc.research_goal_id,dc.agent_goal_id,dc.report_document_id,dc.project_id"


def initialize(db):
    db.execute(SCHEMA)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(document_contexts)")}
    if "project_id" not in columns:
        db.execute("ALTER TABLE document_contexts ADD COLUMN project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL")
    if "report_document_id" not in columns:
        db.execute("ALTER TABLE document_contexts ADD COLUMN report_document_id INTEGER REFERENCES documents(id) ON DELETE SET NULL")


def options(db, account):
    result = []
    for row in db.execute("SELECT id,document_id,question FROM research_goals ORDER BY id DESC"):
        try:
            goals.require_goal(db, account, row["document_id"], row["id"])
        except sharing.AccessDenied:
            continue
        result.append(research_link(row))
    for row in agent_goals.scoped_rows(db, account):
        link = agent_link(db, account, row)
        if link:
            result.append(link)
    return result


def research_link(row):
    goal_id = row["id"]
    return {"id": goal_id, "kind": "research_goal", "label": row["question"],
            "url": f'/documents?document={row["document_id"]}&goal={goal_id}'}


def agent_link(db, account, row):
    try:
        goal = agent_goals.summary(db, account, row)
    except LookupError:
        return None
    if goal["source_unavailable"]:
        return None
    return {"id": goal["id"], "kind": "agent_goal", "label": goal["objective"],
            "url": f'/agent-goals?id={goal["id"]}'}


def link_for(db, account, kind, goal_id):
    if account is None or goal_id is None:
        return None
    if kind == "agent_goal":
        row = agent_goals.scoped_rows(db, account, goal_id=goal_id).fetchone()
        return agent_link(db, account, row) if row else None
    row = db.execute("SELECT document_id FROM research_goals WHERE id=?", (goal_id,)).fetchone()
    if row:
        try:
            return research_link(goals.require_goal(db, account, row["document_id"], goal_id))
        except sharing.AccessDenied:
            pass
    return None


def detail(db, account, document):
    context = db.execute(
        "SELECT topic,research_goal_id,agent_goal_id,report_document_id,project_id FROM document_contexts WHERE document_id=?", (document["id"],)
    ).fetchone()
    document.update(dict(context) if context else {"topic": ""})
    return redact(db, account, [document])[0]


def redact(db, account, items):
    links, reports, project_links = {}, {}, {}
    for item in items:
        project_id = item.pop("project_id", None)
        if project_id is not None:
            if project_id not in project_links:
                try:
                    project_links[project_id] = projects.scope(db, account, project_id)["title"]
                except sharing.AccessDenied:
                    project_links[project_id] = None
            if project_links[project_id] is not None:
                item["project_id"] = project_id
                item["project_link"] = {
                    "id": project_id, "title": project_links[project_id], "url": f"/projects?id={project_id}",
                }
        report_id = item.pop("report_document_id", None)
        if report_id is not None:
            if report_id not in reports:
                report = sharing.document_for(db, account, report_id)
                reports[report_id] = report["title"] if report and report["kind"] == "document" else None
            if reports[report_id] is not None:
                item["report_document_id"] = report_id
                item["report_link"] = {"id": report_id, "title": reports[report_id], "url": f"/documents?document={report_id}"}
        for kind in ("research_goal", "agent_goal"):
            field = kind + "_id"
            goal_id = item.pop(field, None)
            if goal_id is None:
                continue
            key = (kind, goal_id)
            if key not in links:
                links[key] = link_for(db, account, kind, goal_id)
            if links[key]:
                item[field] = goal_id
                item["goal_link"] = links[key]
    return items


def save(db, account, document_id, data, *, kind):
    if not {"topic", "research_goal_id", "agent_goal_id", "report_document_id", "project_id"}.intersection(data):
        return
    existing = db.execute("SELECT * FROM document_contexts WHERE document_id=?", (document_id,)).fetchone()

    def value(name, default):
        return data.get(name, existing[name] if existing is not None else default)

    topic = value("topic", "")
    if not isinstance(topic, str) or len(topic.strip()) > 120:
        raise ValueError("Enter a topic of up to 120 characters or leave it blank.")
    goal_ids = []
    for goal_kind in ("research_goal", "agent_goal"):
        field = goal_kind + "_id"
        goal_id = value(field, None)
        if field in data and goal_id is not None:
            findings.positive_id(goal_id)
            if (existing is None or goal_id != existing[field]) and not link_for(db, account, goal_kind, goal_id):
                raise sharing.AccessDenied
        goal_ids.append(goal_id)
    if all(goal_id is not None for goal_id in goal_ids):
        raise ValueError("Choose one linked goal.")
    report_id = value("report_document_id", None)
    if "report_document_id" in data and report_id is not None:
        if kind != "discussion":
            raise ValueError("Link a report from a discussion.")
        findings.positive_id(report_id)
        report = sharing.document_for(db, account, report_id)
        if not report or report["kind"] != "document":
            raise sharing.AccessDenied
    project_id = value("project_id", None)
    if "project_id" in data and project_id is not None:
        if kind != "document":
            raise ValueError("Link a project from a document.")
        findings.positive_id(project_id)
        projects.scope(db, account, project_id)
    if project_id is None and report_id is None and not topic.strip() and all(goal_id is None for goal_id in goal_ids):
        db.execute("DELETE FROM document_contexts WHERE document_id=?", (document_id,))
    else:
        db.execute("""
            INSERT INTO document_contexts(document_id,topic,research_goal_id,agent_goal_id,report_document_id,project_id)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(document_id) DO UPDATE SET topic=excluded.topic,
                research_goal_id=excluded.research_goal_id,agent_goal_id=excluded.agent_goal_id,
                report_document_id=excluded.report_document_id,project_id=excluded.project_id
        """, (document_id, topic.strip(), *goal_ids, report_id, project_id))

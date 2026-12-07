"""Database storage for papers, metrics, and library organization."""

import csv
import json
import math
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from . import database as storage
from . import accounts, document_context, experiments, findings, goals, google_signin, mentions, metrics, sharing, skill_code, skills, tags, tasks, tools_catalog

FIELDS = ("paper", "page", "metric", "value", "unit", "conditions", "evidence")
METADATA = ("doi", "title", "authors", "year", "venue", "publisher", "source")

COMMENT_COLUMNS = (
    "id", "paper_id", "body", "updated", "parent_id", "audience", "deleted",
    "doi_refs", "target_kind", "target_id", "target_position",
)
COMMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS {table} (
    id INTEGER PRIMARY KEY,
    paper_id INTEGER REFERENCES papers(id),
    document_id INTEGER REFERENCES documents(id),
    body TEXT NOT NULL,
    updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    parent_id INTEGER REFERENCES comments(id) ON DELETE SET NULL,
    audience TEXT CHECK (audience IN ('owner','users','local','all','ai')),
    deleted INTEGER NOT NULL DEFAULT 0,
    doi_refs TEXT NOT NULL DEFAULT '[]',
    target_kind TEXT,
    target_id INTEGER,
    target_position INTEGER,
    CHECK ((paper_id IS NULL) != (document_id IS NULL))
);
"""
METRIC_SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics (
    cursor_id INTEGER PRIMARY KEY,
    paper_id INTEGER NOT NULL REFERENCES papers(id), page INTEGER NOT NULL,
    metric TEXT NOT NULL, value TEXT NOT NULL, unit TEXT NOT NULL,
    conditions TEXT NOT NULL, evidence TEXT NOT NULL,
    UNIQUE (paper_id, page, metric, value, unit, conditions, evidence)
);
"""
SCHEMA = """
CREATE TABLE IF NOT EXISTS git_repository_state (
    kind TEXT NOT NULL CHECK(kind IN ('documents','experiments')),
    resource_id INTEGER NOT NULL, base_revision INTEGER NOT NULL,
    head TEXT NOT NULL, pack BLOB NOT NULL, PRIMARY KEY(kind,resource_id)
);
CREATE TABLE IF NOT EXISTS papers (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL, sha256 TEXT UNIQUE,
    doi TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
    authors TEXT NOT NULL DEFAULT '', year TEXT NOT NULL DEFAULT '',
    venue TEXT NOT NULL DEFAULT '', publisher TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS paper_metadata_checks (
    paper_id INTEGER PRIMARY KEY REFERENCES papers(id),
    allow_title INTEGER NOT NULL DEFAULT 0,
    next_check INTEGER NOT NULL DEFAULT 0,
    detected_doi TEXT
);
CREATE TABLE IF NOT EXISTS archived_papers (
    paper_id INTEGER PRIMARY KEY REFERENCES papers(id)
);
CREATE TABLE IF NOT EXISTS public_papers (
    paper_id INTEGER PRIMARY KEY REFERENCES papers(id),
    title TEXT NOT NULL, doi TEXT NOT NULL, source_url TEXT NOT NULL, summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_paths (
    path TEXT PRIMARY KEY, paper_id INTEGER NOT NULL REFERENCES papers(id)
);
""" + METRIC_SCHEMA + """
CREATE TABLE IF NOT EXISTS comment_id_sequence (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1), last_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS groups (
    id INTEGER PRIMARY KEY, name TEXT NOT NULL COLLATE NOCASE UNIQUE
);
CREATE TABLE IF NOT EXISTS memberships (
    paper_id INTEGER NOT NULL REFERENCES papers(id),
    group_id INTEGER NOT NULL REFERENCES groups(id),
    PRIMARY KEY (paper_id, group_id)
);
"""


@contextmanager
def connect(path):
    if isinstance(path, storage.PostgreSQL):
        with storage.connect_postgres(path) as db:
            yield db
        return
    if not Path(path).exists():
        descriptor = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(descriptor)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            yield db
    finally:
        db.close()


def initialize(path):
    from . import activity, agent_goals, agent_schedules, ai_accounts, compute_tasks, direction_requests, git_ssh, git_tokens, projects, human_keys, metadata_sync, passkeys, reviews, webhooks

    with connect(path) as db:
        if isinstance(path, storage.PostgreSQL):
            storage.initialize_postgres(db)
            return
        db.executescript(SCHEMA + COMMENT_SCHEMA.format(table="comments") + accounts.SCHEMA
                         + sharing.SCHEMA + google_signin.SCHEMA + experiments.SCHEMA + tools_catalog.SCHEMA
                         + skills.SCHEMA + skill_code.SCHEMA + tasks.SCHEMA + reviews.SCHEMA + ai_accounts.SCHEMA + human_keys.SCHEMA
                         + passkeys.SCHEMA + compute_tasks.SCHEMA + git_ssh.SCHEMA)
        # Existing comments have a mandatory paper_id. Rebuild with the same IDs
        # so authors, grants, reply links, and anchors survive the migration.
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("BEGIN IMMEDIATE")
        accounts.initialize(db)
        ai_accounts.initialize(db)
        human_keys.initialize(db)
        reviews.initialize(db)
        sharing.initialize(db)
        columns = {row["name"] for row in db.execute("PRAGMA table_info(comments)")}
        if "document_id" not in columns:
            db.execute(COMMENT_SCHEMA.format(table="comments_new"))
            existing = ", ".join(name for name in COMMENT_COLUMNS if name in columns)
            db.execute(f"INSERT INTO comments_new({existing}) SELECT {existing} FROM comments")
            db.execute("DROP TABLE comments")
            db.execute("ALTER TABLE comments_new RENAME TO comments")
        if "cursor_id" not in {row["name"] for row in db.execute("PRAGMA table_info(metrics)")}:
            # Preserve metric page cursors and give corrections a durable foreign key.
            db.execute("ALTER TABLE metrics RENAME TO old_metrics")
            db.execute(METRIC_SCHEMA)
            db.execute(
                "INSERT INTO metrics(cursor_id,paper_id,page,metric,value,unit,conditions,evidence) "
                "SELECT rowid,paper_id,page,metric,value,unit,conditions,evidence FROM old_metrics"
            )
            db.execute("DROP TABLE old_metrics")
        db.execute("CREATE INDEX IF NOT EXISTS metrics_paper_cursor ON metrics(paper_id,cursor_id)")
        for statement in (*findings.SCHEMA, *goals.SCHEMA, *metrics.SCHEMA):
            db.execute(statement)
        agent_goals.initialize(db)
        for statement in (*agent_schedules.SCHEMA, *mentions.SCHEMA, *tags.SCHEMA, git_tokens.SCHEMA):
            db.execute(statement)
        projects.initialize(db)
        for statement in (*activity.SCHEMA, *webhooks.SCHEMA, *direction_requests.SCHEMA):
            db.execute(statement)
        metadata_sync.initialize(db)
        document_context.initialize(db)
        for table, name, definition in (
            ("tasks", "deleted_at", "TEXT"),
            ("activity_logs", "deleted_at", "TEXT"),
            ("project_issues", "deleted_at", "TEXT"),
            ("metric_corrections", "removed", metrics.REMOVED_COLUMN),
            ("papers", "pdf_size", "INTEGER"),
            ("papers", "source_url", "TEXT NOT NULL DEFAULT ''"),
            ("experiments", "research_document_id", "INTEGER REFERENCES documents(id)"),
            ("experiment_runs", "methods", "TEXT NOT NULL DEFAULT ''"),
            ("experiment_runs", "settings", "TEXT NOT NULL DEFAULT ''"),
            ("experiment_runs", "reproduction", "TEXT NOT NULL DEFAULT '{}'"),
            ("comments", "finding_id", "INTEGER REFERENCES research_findings(id)"),
            ("comments", "goal_id", "INTEGER REFERENCES research_goals(id)"),
            ("comments", "scheduled_at", "INTEGER"),
            ("research_goals", "audience", goals.AUDIENCE_COLUMN),
            ("physical_proposals", "claimed_by_id", "INTEGER REFERENCES accounts(id)"),
            ("physical_proposals", "results", "TEXT"),
            ("physical_proposals", "deleted_at", "TEXT"),
        ):
            if name not in {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
        db.execute("CREATE INDEX IF NOT EXISTS comments_finding ON comments(finding_id) WHERE finding_id IS NOT NULL")
        db.execute("CREATE INDEX IF NOT EXISTS comments_goal ON comments(goal_id) WHERE goal_id IS NOT NULL")
        db.execute("CREATE INDEX IF NOT EXISTS experiments_document ON experiments(research_document_id)")
        db.execute("CREATE INDEX IF NOT EXISTS comments_parent ON comments(parent_id)")
        db.execute("CREATE INDEX IF NOT EXISTS comments_paper_root ON comments(paper_id, parent_id)")
        db.execute("CREATE INDEX IF NOT EXISTS comments_document_root ON comments(document_id, parent_id)")
        db.execute("CREATE INDEX IF NOT EXISTS documents_updated ON documents(updated DESC, id DESC)")
        db.execute("INSERT INTO comment_id_sequence SELECT 1, COALESCE(MAX(id), 0) FROM comments WHERE TRUE ON CONFLICT DO NOTHING")
        for table in ("comments", "comment_authors", "item_grants", "agent_goal_events", "agent_goal_readers",
                      "review_requests", "document_contexts", "projects", "project_members", "project_experiments",
                      "physical_proposals", "git_tokens", "comment_mentions", "document_mentions"):
            if db.execute(f"PRAGMA foreign_key_check({table})").fetchone():
                raise sqlite3.IntegrityError("Invalid library references during migration")


class UploadQuotaExceeded(ValueError):
    pass


def require_upload_space(db, limit, additional_bytes):
    """Check the workspace total inside the same write transaction as the upload."""
    if not limit or not additional_bytes:
        return
    used = db.execute(
        "SELECT COALESCE((SELECT SUM(pdf_size) FROM papers),0) "
        "+ COALESCE((SELECT SUM(length(content)) FROM research_versions),0) "
        "+ COALESCE((SELECT SUM(length(pack)) FROM git_repository_state),0) "
        "+ COALESCE((SELECT SUM(length(pack)) FROM projects),0)"
    ).fetchone()[0]
    # Libraries created before size tracking already have PDF files on disk.
    for (path,) in db.execute("SELECT path FROM papers WHERE sha256 IS NOT NULL AND pdf_size IS NULL"):
        used += Path(path).stat().st_size
    if used + additional_bytes > limit:
        raise UploadQuotaExceeded("This upload would exceed the workspace storage quota.")


def store(db, path, rows, digest=None, base=None):
    path = Path(path)
    if base is not None and not path.is_absolute():
        path = base / path
    key = os.path.abspath(path)
    alias = db.execute(
        "SELECT p.id, p.sha256 FROM paper_paths a JOIN papers p ON p.id=a.paper_id WHERE a.path=?",
        (key,),
    ).fetchone()
    match = db.execute("SELECT id FROM papers WHERE sha256=?", (digest,)).fetchone() if digest else None
    if alias and digest and alias["sha256"] not in (None, digest):
        raise ValueError(f"PDF contents changed at {key}; import under a new path")
    if alias and match and alias["id"] != match["id"]:
        raise ValueError(f"Path and PDF hash refer to different library records: {key}")
    if alias or match:
        paper_id = (alias or match)["id"]
        if digest and not match:
            db.execute("UPDATE papers SET sha256=? WHERE id=?", (digest, paper_id))
    else:
        paper_id = db.execute("INSERT INTO papers(path,sha256) VALUES (?,?) RETURNING id", (key, digest)).fetchone()[0]
    db.execute("INSERT INTO paper_paths VALUES (?,?) ON CONFLICT DO NOTHING", (key, paper_id))
    db.executemany("INSERT INTO metrics(paper_id,page,metric,value,unit,conditions,evidence) VALUES (?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                   ((paper_id, *row) for row in rows))
    return paper_id


def import_csv(db, stream, base):
    reader = csv.DictReader(stream, strict=True)
    if tuple(reader.fieldnames or ()) != FIELDS:
        raise ValueError("Expected the extractor's seven CSV columns")
    papers = {}
    for row in reader:
        if None in row or any(value is None for value in row.values()):
            raise ValueError(f"Wrong number of fields on CSV line {reader.line_num}")
        try:
            page = int(row["page"])
            value = float(row["value"])
        except ValueError as error:
            raise ValueError(f"Invalid page or value on CSV line {reader.line_num}") from error
        if page < 1 or not math.isfinite(value) or not row["paper"].strip() or not row["metric"].strip():
            raise ValueError(f"Invalid metric on CSV line {reader.line_num}")
        papers.setdefault(row["paper"], []).append((page, *(row[key] for key in FIELDS[2:])))
    for paper, rows in papers.items():
        store(db, paper, rows, base=base)
    return len(papers)


def metric_rows(db, account=None):
    rows = db.execute(
        sharing.PAPER_SCOPE +
        f"SELECT {metrics.COLUMNS},p.path AS paper FROM metrics m{metrics.LATEST}"
        "JOIN visible_papers p ON p.id=m.paper_id AND p.can_read_file=1 "
        f"WHERE {metrics.ACTIVE} AND p.id NOT IN (SELECT paper_id FROM archived_papers) "
        "ORDER BY m.paper_id, page, metric, value, unit, conditions, evidence",
        sharing.viewer_params(account),
    )
    for row in rows:
        if account and account["role"] != "user":
            yield dict(row, paper=Path(row["paper"]).name)
        else:
            yield row


def metric_page(db, account=None, *, after=0, limit=500):
    """Return a bounded, access-filtered page ordered by the metric cursor."""
    rows = db.execute(
        sharing.PAPER_SCOPE +
        f"SELECT m.cursor_id AS cursor,{metrics.COLUMNS},p.path AS paper FROM metrics m{metrics.LATEST}"
        "JOIN visible_papers p ON p.id=m.paper_id AND p.can_read_file=1 "
        f"WHERE m.cursor_id>:after AND {metrics.ACTIVE} AND p.id NOT IN (SELECT paper_id FROM archived_papers) "
        "ORDER BY m.cursor_id LIMIT :limit",
        sharing.viewer_params(account, after=after, limit=limit + 1),
    ).fetchall()
    more = len(rows) > limit
    page = [dict(row) for row in rows[:limit]]
    next_cursor = page[-1]["cursor"] if more else None
    for row in page:
        row.pop("cursor")
        if account and account["role"] != "user":
            row["paper"] = Path(row["paper"]).name
    return {"metrics": page, "next_after": next_cursor}


def paper_page(db, account=None, *, after=0, limit=100):
    rows = db.execute(
        sharing.PAPER_SCOPE +
        f"SELECT {PAPER_COLUMNS} FROM visible_papers "
        "WHERE id>:after AND id NOT IN (SELECT paper_id FROM archived_papers) "
        "ORDER BY id LIMIT :limit",
        sharing.viewer_params(account, after=after, limit=limit + 1),
    ).fetchall()
    more = len(rows) > limit
    page = [dict(row) for row in rows[:limit]]
    if not account or account["role"] != "user":
        for row in page:
            row["path"] = Path(row["path"]).name
    return {"papers": page, "next_after": page[-1]["id"] if more else None}


ACTIVE_PAPERS = "id NOT IN (SELECT paper_id FROM archived_papers)"
VISIBLE_PATH = "CASE WHEN can_read_file=1 THEN path ELSE '' END"
PDF_COLUMNS = ("CASE WHEN sha256 IS NOT NULL AND can_read_file=1 THEN 1 ELSE 0 END AS has_pdf,"
               "CASE WHEN sha256 IS NOT NULL AND can_read_file=0 THEN 1 ELSE 0 END AS pdf_restricted")
PAPER_COLUMNS = (
    f"id,{VISIBLE_PATH} AS path,doi,title,authors,year,venue,publisher,source,source_url,"
    f"owner_id,audience,metadata_audience,can_read_file,{PDF_COLUMNS}"
)
PAPER_DETAIL_COLUMNS = (
    PAPER_COLUMNS + ","
    "COALESCE((SELECT allow_title FROM paper_metadata_checks WHERE paper_id=id),0) AS allow_title"
)
CATALOG_PAGE_SIZE = 100


def _paper_filename(path):
    return re.split(r"[/\\]", path)[-1]


def _catalog_summaries(rows):
    return [dict(row, path=_paper_filename(row["path"])) for row in rows]


def _publication_year(value):
    value = value.strip()
    try:
        if re.fullmatch(r"0(?:[xX][0-9a-fA-F]+|[bB][01]+|[oO][0-7]+)", value):
            number = float(int(value, 0))
        elif re.fullmatch(r"[+-]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", value):
            number = float(value)
        else:
            return None
    except (ValueError, OverflowError):
        return None
    return number if number and math.isfinite(number) else None


def paper_catalog(db, account, *, query="", group=None, publisher="", from_year=None,
                  through_year=None, page=1, facets=False, tag=""):
    params = sharing.viewer_params(account, group=group, publisher=publisher,
                                   from_year=from_year, through_year=through_year)
    active = sharing.PAPER_SCOPE + " SELECT {} FROM visible_papers WHERE " + ACTIVE_PAPERS
    filters = []
    terms = query.lower().split()
    postgres = isinstance(db, storage.PostgreSQLConnection)
    if terms and postgres:
        params["terms"] = terms
        filters.append(f"paper_matches(title,authors,doi,venue,{VISIBLE_PATH},CAST(:terms AS text[]))")
    elif terms:
        def matches(title, authors, doi, venue, path):
            text = " ".join(filter(None, (title, authors, doi, venue, _paper_filename(path)))).lower()
            return all(term in text for term in terms)

        db.create_function("paper_matches", 5, matches, deterministic=True)
        filters.append(f"paper_matches(title,authors,doi,venue,{VISIBLE_PATH})")
    if group is not None:
        filters.append(":role='user' AND can_read_file=1 AND EXISTS (SELECT 1 FROM memberships m "
                       "WHERE m.paper_id=visible_papers.id AND m.group_id=:group)")
    if tag:
        params["tag"] = tags.key(tag)
        filters.append("EXISTS (SELECT 1 FROM paper_tags t WHERE t.paper_id=visible_papers.id AND t.tag=:tag)")
    if publisher:
        filters.append("publisher=:publisher")
    if not postgres and (from_year is not None or through_year is not None):
        db.create_function("publication_year", 1, _publication_year, deterministic=True)
    if from_year is not None:
        filters.append("publication_year(year)>=:from_year")
    if through_year is not None:
        filters.append("publication_year(year)<=:through_year")

    filtered = active + "".join(f" AND {condition}" for condition in filters)
    if facets:
        publishers = db.execute(
            active.format("publisher,COUNT(*)") + " GROUP BY publisher ORDER BY publisher", params,
        ).fetchall()
        total = sum(amount for _, amount in publishers)
    else:
        total, = db.execute(active.format("COUNT(*)"), params).fetchone()
    count = db.execute(filtered.format("COUNT(*)"), params).fetchone()[0] if filters else total
    page = min(page, max(1, (count + CATALOG_PAGE_SIZE - 1) // CATALOG_PAGE_SIZE))
    rows = db.execute(
        filtered.format(f"id,{VISIBLE_PATH} AS path,"
                        "COALESCE(NULLIF(title,''),NULLIF(doi,''),source_url) AS title")
        + " ORDER BY path,id LIMIT :size OFFSET :offset",
        dict(params, size=CATALOG_PAGE_SIZE, offset=(page - 1) * CATALOG_PAGE_SIZE),
    )
    data = {"papers": tags.attach(db, "paper", _catalog_summaries(rows)), "count": count, "total": total, "page": page}
    if facets:
        data["account"] = account
        data["groups"] = []
        if account and account["role"] == "user":
            data["groups"] = [dict(row) for row in db.execute("SELECT * FROM groups ORDER BY name")]
        data["tags"] = [row[0] for row in db.execute(
            sharing.PAPER_SCOPE + " SELECT MIN(t.label) FROM paper_tags t JOIN visible_papers p ON p.id=t.paper_id "
            "WHERE p.id NOT IN (SELECT paper_id FROM archived_papers) GROUP BY t.tag ORDER BY t.tag", params)]
        data["publishers"] = [name for name, _ in publishers if name]
    return data


def paper_detail(db, account, paper_id):
    params = sharing.viewer_params(account, paper_id=paper_id)
    row = db.execute(
        sharing.PAPER_SCOPE + f" SELECT {PAPER_DETAIL_COLUMNS} FROM visible_papers "
        f"WHERE id=:paper_id AND {ACTIVE_PAPERS}", params,
    ).fetchone()
    if row is None:
        raise sharing.AccessDenied
    paper = tags.attach(db, "paper", [dict(row)])[0]
    memberships = []
    if account and account["role"] == "user" and paper["can_read_file"]:
        memberships = [row[0] for row in db.execute(
            "SELECT group_id FROM memberships WHERE paper_id=? ORDER BY group_id", (paper_id,),
        )]
    else:
        paper["path"] = _paper_filename(paper["path"])
    sharing.attach_recipients(db, "paper", [paper], account)
    if paper.get("can_manage") or paper["owner_id"] is None:
        publication = db.execute("SELECT summary FROM public_papers WHERE paper_id=?", (paper_id,)).fetchone()
        paper["publication"] = dict(publication) if publication else None
    return {"paper": paper, "group_ids": memberships}


def paper_comment_targets(db, account):
    return {
        "papers": _catalog_summaries(db.execute(
            sharing.PAPER_SCOPE + " SELECT id,path,title FROM visible_papers "
            f"WHERE can_read_file=1 AND sha256 IS NOT NULL AND {ACTIVE_PAPERS} ORDER BY path,id",
            sharing.viewer_params(account),
        )),
        "documents": sharing.documents_for(db, account, targets_only=True),
    }


def _archived_rows(db, account):
    return db.execute(
        sharing.PAPER_SCOPE + " SELECT id,path,title,owner_id FROM visible_papers "
        f"JOIN archived_papers ON id=paper_id WHERE owner_id IS NULL OR {sharing.owner_sql('owner_id')} ORDER BY path",
        sharing.viewer_params(account),
    )


def paper_archive(db, account):
    return {"papers": _catalog_summaries(_archived_rows(db, account))}


def snapshot(db, view="library", account=None, *, include_comments=True, document_summaries=False, tag=""):
    if view == "discussions":
        return {"account": account, "documents": sharing.documents_for(db, account, summaries=True, discussion_only=True, tag=tag),
                "papers": [], "comments": []}
    def rows(query):
        return [dict(row) for row in db.execute(sharing.PAPER_SCOPE + query, sharing.viewer_params(account))]

    is_human = account is not None and account["role"] == "user"
    paper_columns = f"id,{VISIBLE_PATH} AS path,title,{PDF_COLUMNS}" if view == "compare" else PAPER_COLUMNS
    if view == "library":
        paper_columns += (",CASE WHEN can_read_file=1 THEN sha256 END AS sha256,"
                          "CASE WHEN can_read_file=1 THEN pdf_size END AS pdf_size")
    if view == "paper-details":
        paper_columns = PAPER_DETAIL_COLUMNS
    data = {
        "papers": rows(f"SELECT {paper_columns} FROM visible_papers "
                       "WHERE id NOT IN (SELECT paper_id FROM archived_papers) ORDER BY path,id"),
        "groups": [dict(row) for row in db.execute("SELECT * FROM groups ORDER BY name")] if is_human else [],
        "memberships": rows(
            "SELECT * FROM memberships WHERE paper_id IN (SELECT id FROM visible_papers WHERE can_read_file=1) "
            "AND paper_id NOT IN (SELECT paper_id FROM archived_papers)"
        ) if is_human else [],
    }
    if not is_human:
        for paper in data["papers"]:
            paper["path"] = Path(paper["path"]).name
    if view in ("documents", "news"):
        news = view == "news"
        return {"account": account, "documents": sharing.documents_for(db, account, summaries=document_summaries or news,
                                                                        news_only=news, tag=tag), "papers": data["papers"],
                "comments": comment_snapshot(db, account, documents=True) if include_comments and not news else []}
    if view in ("paper-details", "compare"):
        data["account"] = account
    if view == "paper-details":
        sharing.attach_recipients(db, "paper", data["papers"], account)
        data["document_targets"] = sharing.documents_for(db, account, targets_only=True)
        data["archived_papers"] = [dict(row) for row in _archived_rows(db, account)]
        if not is_human:
            for paper in data["archived_papers"]:
                paper["path"] = Path(paper["path"]).name
    else:
        data["metrics"] = [dict(row) for row in metric_rows(db, account)]
    if view != "compare":
        data["comments"] = comment_snapshot(db, account) if include_comments else []
    return data


def comment_snapshot(db, account, *, documents=False, paper_id=None, document_id=None, before=None, root_limit=None, root_id=None):
    finding_ids = []
    goal_ids = []
    if documents:
        finding_ids = [item["id"] for item in findings.visible(db, account, document_id, discussions_only=True)]
        goal_ids = goals.discussion_ids(db, account, document_id)
    if documents:
        document_scope = " WHERE kind='document'" if document_id is None else ""
        root_scope = f"c.document_id IN (SELECT id FROM visible_documents{document_scope})"
    else:
        root_scope = ("c.paper_id IN (SELECT id FROM visible_papers) "
                      "AND c.paper_id NOT IN (SELECT paper_id FROM archived_papers)")
    if paper_id is not None:
        root_scope += " AND c.paper_id=:paper_filter"
    if document_id is not None:
        root_scope += " AND c.document_id=:document_filter"
    if before is not None:
        root_scope += " AND c.id<:before"
    if root_id is not None:
        root_scope += " AND c.id=:root_id"
    root_order = " ORDER BY c.id DESC LIMIT :root_limit" if root_limit is not None else ""
    json_ids = (
        "SELECT CAST(value AS BIGINT) FROM jsonb_array_elements_text(CAST(:{param} AS jsonb)) AS ids(value)"
        if isinstance(db, storage.PostgreSQLConnection) else "SELECT value FROM json_each(:{param})"
    )
    items = [dict(row) for row in db.execute(
        sharing.PAPER_SCOPE + f""", root_comments AS (
            SELECT c.* FROM comments c WHERE {root_scope}
            AND c.parent_id IS NULL AND {comment_access_sql()}
            AND (c.finding_id IS NULL OR c.finding_id IN ({json_ids.format(param='finding_ids')}))
            AND (c.goal_id IS NULL OR c.goal_id IN ({json_ids.format(param='goal_ids')})){root_order}
        ), visible_comments AS (
            SELECT * FROM root_comments
            UNION ALL
            SELECT c.* FROM comments c JOIN visible_comments parent ON c.parent_id=parent.id
            WHERE {comment_access_sql()}
        )
        SELECT c.*, a.account_id AS author_id, a.kind AS author_kind,
               (c.target_kind='pdf' AND NOT EXISTS (
                   SELECT 1 FROM visible_papers p WHERE p.id=c.target_id AND p.can_read_file=1
               )) AS restricted_anchor,
               COALESCE(NULLIF(u.display_name,''),u.username) AS author_name,
               {accounts.ROLE_SQL.format(alias="u")} AS author_role, {sharing.vote_columns("comment", "c.id")}
        FROM visible_comments c LEFT JOIN comment_authors a ON a.comment_id=c.id
        LEFT JOIN accounts u ON a.account_id=u.id ORDER BY c.id
        """,
        sharing.viewer_params(account, paper_filter=paper_id, document_filter=document_id, before=before,
                              root_limit=root_limit, root_id=root_id, finding_ids=json.dumps(finding_ids), goal_ids=json.dumps(goal_ids)),
    )]
    sharing.attach_recipients(db, "comment", items, account, "author_id")
    for comment in items:
        comment["doi_refs"] = json.loads(comment["doi_refs"])
        if comment.pop("restricted_anchor"):
            comment.update(target_kind=None, target_id=None, target_position=None)
        if comment["deleted"]:
            comment.pop("recipients", None)
            comment.pop("can_manage", None)
            comment.update(author_id=None, author_kind=None, author_name=None, author_role=None,
                           target_kind=None, target_id=None, target_position=None, scheduled_at=None,
                           vote_score=0, my_vote=0)
    return items


def save_metadata(db, paper_id, data):
    if "tags" in data:
        tags.save(db, "paper", paper_id, data["tags"])
        if not any(field in data for field in (*METADATA, "source_url")):
            return
    values = [data.get(field, "") for field in METADATA]
    if any(not isinstance(value, str) or len(value) > 4000 for value in values):
        raise ValueError("Invalid metadata fields")
    source_url = data.get("source_url")
    if "source_url" in data:
        if not isinstance(source_url, str) or len(source_url) > 2048:
            raise ValueError("Enter a valid publication link.")
        if source_url:
            url = urlsplit(source_url)
            if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                    or any(char.isspace() or ord(char) < 32 or char == "\\" for char in source_url)):
                raise ValueError("Enter an HTTP or HTTPS publication link without credentials.")
    if db.execute(
        "UPDATE papers SET doi=?,title=?,authors=?,year=?,venue=?,publisher=?,source=?,"
        "source_url=COALESCE(?,source_url) WHERE id=?",
        (*values, source_url, paper_id),
    ).rowcount == 0:
        raise ValueError("Paper not found")


def create_paper_reference(db, account, data):
    doi = data.get("doi", "")
    if not data.get("title") and not doi and not data.get("source_url"):
        raise ValueError("Enter a title, DOI, or publication link.")
    if doi:
        doi, = json.loads(encode_doi_refs([doi]))
    paper_id = db.execute("INSERT INTO papers(path) VALUES ('') RETURNING id").fetchone()[0]
    save_metadata(db, paper_id, {**data, "doi": doi})
    db.execute("INSERT INTO paper_access VALUES (?,?,?)", (paper_id, account["id"], "owner"))
    sharing.set_paper_metadata_audience(db, paper_id, data.get("metadata_audience", "all"))
    return paper_id


def visible_doi_matches(db, account, doi):
    canonical, = json.loads(encode_doi_refs([doi]))
    return [dict(row) for row in db.execute(
        sharing.PAPER_SCOPE + " SELECT id,title,doi FROM visible_papers "
        "WHERE lower(trim(doi)) IN (:doi,:https,:http,:dx,:dx_https,:label,:label_space) "
        f"AND {ACTIVE_PAPERS} ORDER BY id LIMIT 20",
        sharing.viewer_params(account, doi=canonical.lower(),
                              https="https://doi.org/" + canonical.lower(),
                              http="http://doi.org/" + canonical.lower(),
                              dx="http://dx.doi.org/" + canonical.lower(),
                              dx_https="https://dx.doi.org/" + canonical.lower(),
                              label="doi:" + canonical.lower(), label_space="doi: " + canonical.lower()),
    )]


def encode_doi_refs(values):
    if not isinstance(values, list) or len(values) > 20:
        raise ValueError("Use up to 20 DOI references.")
    dois = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError("Enter a DOI or doi.org link.")
        doi = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value.strip(), flags=re.I)
        if not re.fullmatch(r"10\.\d{4,9}/[^\s<>\x00-\x1f\x7f]{1,400}", doi, re.ASCII):
            raise ValueError("Enter a DOI or doi.org link.")
        dois.append(doi)
    return json.dumps(list(dict.fromkeys(dois)))


def comment_access_sql():
    owner = "(SELECT account_id FROM comment_authors WHERE comment_id=c.id)"
    audience = sharing.access_sql(owner, "c.audience", "comment", "c.id")
    document_audience = sharing.document_access_sql()
    return f"""(c.audience IS NULL OR {audience} OR
        (c.audience='all' AND :role='member' AND c.paper_id IN (
            SELECT id FROM visible_papers WHERE metadata_audience='all'
        ))) AND
        (c.target_kind IS NULL
         OR (c.target_kind='pdf' AND c.target_id IN (
             SELECT id FROM visible_papers WHERE sha256 IS NOT NULL AND (can_read_file=1 OR id=c.paper_id)
         ))
         OR (c.target_kind='document' AND EXISTS (
             SELECT 1 FROM documents d WHERE d.id=c.target_id AND {document_audience})))"""


def comment_target(db, account, location):
    if location is None:
        return None, None, None
    if not isinstance(location, dict):
        raise ValueError("Choose a PDF page or document line.")
    kind, target_id, position = (location.get(field) for field in ("kind", "id", "position"))
    if (kind not in ("pdf", "document") or type(target_id) is not int or not 0 < target_id < 2**63
        or type(position) is not int or not 0 < position <= 1_000_000):
        raise ValueError("Choose a target and a positive page or line number.")
    if kind == "pdf":
        if not sharing.paper_for(db, target_id, account, file_access=True)["sha256"]:
            raise sharing.AccessDenied
    else:
        doc = sharing.document_for(db, account, target_id)
        if doc is None or doc["kind"] != "document":
            raise sharing.AccessDenied
        if position > doc["markdown"].count("\n") + 1:
            raise ValueError("This document has no such line.")
    return kind, target_id, position


def can_reply(db, paper_id, parent_id, account, document_id=None):
    rows = db.execute(
        sharing.PAPER_SCOPE + """, ancestors AS (
            SELECT * FROM comments WHERE id=:parent AND paper_id IS NOT DISTINCT FROM :paper AND document_id IS NOT DISTINCT FROM :document AND deleted=0
            UNION ALL SELECT c.* FROM comments c JOIN ancestors a ON c.id=a.parent_id
        )
        SELECT finding_id,goal_id, (""" + comment_access_sql() + """) AS visible FROM ancestors c""",
        sharing.viewer_params(account, paper=paper_id, document=document_id, parent=parent_id),
    ).fetchall()
    if not rows or not all(row["visible"] for row in rows):
        return False
    for row in rows:
        try:
            if row["finding_id"] is not None:
                findings.require_finding(db, account, document_id, row["finding_id"])
            if row["goal_id"] is not None:
                goals.require_goal(db, account, document_id, row["goal_id"])
        except sharing.AccessDenied:
            return False
    return True


def comment_root(db, comment_id, paper_id, document_id):
    return db.execute("""WITH RECURSIVE thread AS (
                            SELECT id,parent_id FROM comments WHERE id=? AND
                            paper_id IS NOT DISTINCT FROM ? AND document_id IS NOT DISTINCT FROM ?
                            UNION ALL SELECT c.id,c.parent_id FROM comments c JOIN thread t ON c.id=t.parent_id
                         ) SELECT id FROM thread WHERE parent_id IS NULL""",
                      (comment_id, paper_id, document_id)).fetchone()


def save_comment(db, paper_id, body, account, comment_id=None, kind="user",
                 parent_id=None, doi_refs=None, audience=None, location=None, recipients=None, document_id=None,
                 finding_id=None, goal_id=None, scheduled_at=sharing.UNSET):
    account_id = account["id"]
    if account["role"] in ("local", "cloud"):
        kind = "ai"
    if audience is not None:
        sharing.validate_audience(audience)
    references = encode_doi_refs(doi_refs) if doi_refs is not None else None
    if not isinstance(body, str) or not body.strip() or len(body) > 20000:
        raise ValueError("Enter a comment of up to 20,000 characters")
    if comment_id is not None and location is not None:
        raise ValueError("The location of a posted comment is fixed.")
    if scheduled_at is not sharing.UNSET:
        scheduled_at = sharing.schedule_value(scheduled_at)
        if parent_id is not None:
            raise ValueError("Schedule the thread rather than a reply.")
    if finding_id is not None or goal_id is not None:
        if document_id is None or comment_id is not None or parent_id is not None:
            raise ValueError("Start a new document thread to discuss a finding or goal.")
        if finding_id is not None and goal_id is not None:
            raise ValueError("Choose a finding or a goal for the discussion.")
        if goal_id is not None:
            goals.require_goal(db, account, document_id, goal_id)
        else:
            findings.require_finding(db, account, document_id, finding_id)
    if comment_id is None:
        target = comment_target(db, account, location)
        if kind not in ("user", "ai"):
            raise ValueError("Choose a comment author.")
        if parent_id is not None and (type(parent_id) is not int or not can_reply(db, paper_id, parent_id, account, document_id)):
            raise ValueError("Select an accessible comment on this item to reply to.")
        db.execute("UPDATE comment_id_sequence SET last_id=last_id+1 WHERE singleton=1")
        cursor = db.execute(
            "INSERT INTO comments(id,paper_id,document_id,body,parent_id,doi_refs,audience,"
            "target_kind,target_id,target_position,finding_id,goal_id) "
            "SELECT last_id,?,?,?,?,?,?,?,?,?,?,? FROM comment_id_sequence WHERE singleton=1 RETURNING id",
            (paper_id, document_id, body.strip(), parent_id, references or "[]", audience or "owner", *target, finding_id, goal_id),
        )
        comment_id = cursor.fetchone()[0]
        db.execute("INSERT INTO comment_authors VALUES (?,?,?)", (comment_id, account_id, kind))
    elif not can_reply(db, paper_id, comment_id, account, document_id) or db.execute(
        "UPDATE comments SET body=:body,doi_refs=COALESCE(:doi_refs,doi_refs),audience=COALESCE(:audience,audience), "
        "updated=CURRENT_TIMESTAMP WHERE paper_id IS NOT DISTINCT FROM :paper AND document_id IS NOT DISTINCT FROM :document "
        f"AND id=:comment AND deleted=0 AND id IN (SELECT comment_id FROM comment_authors WHERE {sharing.owner_sql('account_id')})",
        sharing.viewer_params(account, body=body.strip(), doi_refs=references, audience=audience,
                              paper=paper_id, document=document_id, comment=comment_id),
    ).rowcount == 0:
        raise accounts.CommentAccessDenied
    sharing.set_recipients(db, "comment", comment_id, recipients)
    if scheduled_at is not sharing.UNSET:
        if not db.execute("UPDATE comments SET scheduled_at=? WHERE id=? AND parent_id IS NULL",
                          (scheduled_at, comment_id)).rowcount:
            raise ValueError("Schedule the thread rather than a reply.")
    author_id = db.execute("SELECT account_id FROM comment_authors WHERE comment_id=?", (comment_id,)).fetchone()[0]
    mentions.sync(db, "comment", comment_id, author_id, body)
    return comment_id


def delete_comment(db, paper_id, comment_id, account, document_id=None):
    author = db.execute("SELECT account_id FROM comment_authors WHERE comment_id=?", (comment_id,)).fetchone()
    if not author or not sharing.is_owner(db, account, author["account_id"]):
        raise accounts.CommentAccessDenied
    if author["account_id"] != account["id"] and not can_reply(db, paper_id, comment_id, account, document_id):
        raise accounts.CommentAccessDenied
    if db.execute(
        "UPDATE comments SET deleted=1,body='',doi_refs='[]',updated=CURRENT_TIMESTAMP "
        "WHERE paper_id IS NOT DISTINCT FROM ? AND document_id IS NOT DISTINCT FROM ? AND id=? AND deleted=0",
        (paper_id, document_id, comment_id),
    ).rowcount == 0:
        raise accounts.CommentAccessDenied
    db.execute("DELETE FROM comment_mentions WHERE comment_id=?", (comment_id,))


def set_archived(db, paper_id, archived):
    if not db.execute("SELECT id FROM papers WHERE id=?", (paper_id,)).fetchone():
        raise ValueError("Paper not found")
    if archived:
        db.execute("INSERT INTO archived_papers VALUES (?) ON CONFLICT DO NOTHING", (paper_id,))
    else:
        db.execute("DELETE FROM archived_papers WHERE paper_id=?", (paper_id,))


def create_group(db, name):
    if not isinstance(name, str) or not name.strip() or len(name) > 120:
        raise ValueError("Enter a group name of up to 120 characters")
    db.execute("INSERT INTO groups(name) VALUES (?)", (name.strip(),))


def set_memberships(db, paper_id, groups):
    if not isinstance(groups, list) or any(type(group) is not int for group in groups):
        raise ValueError("Invalid groups")
    if not db.execute("SELECT id FROM papers WHERE id=?", (paper_id,)).fetchone():
        raise ValueError("Paper not found")
    db.execute("DELETE FROM memberships WHERE paper_id=?", (paper_id,))
    db.executemany("INSERT INTO memberships VALUES (?,?)",
                   ((paper_id, group) for group in set(groups)))

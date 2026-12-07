"""Owned Markdown skills with account-based sharing and search."""

import json
import re
from importlib.resources import files

from . import sharing

SCHEMA = """
CREATE TABLE IF NOT EXISTS default_skill_override (
    id INTEGER PRIMARY KEY CHECK (id=1),
    title TEXT NOT NULL, description TEXT NOT NULL, markdown TEXT NOT NULL, revision INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES accounts(id),
    audience TEXT NOT NULL CHECK (audience IN ('owner', 'users', 'local', 'all', 'ai')),
    title TEXT NOT NULL,
    description TEXT NOT NULL,
    markdown TEXT NOT NULL,
    tags TEXT NOT NULL,
    search_text TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0,1)),
    revision INTEGER NOT NULL DEFAULT 1,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS skill_tags (
    skill_id INTEGER NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
    tag TEXT NOT NULL,
    PRIMARY KEY (skill_id,tag)
);
CREATE INDEX IF NOT EXISTS skill_tags_search ON skill_tags(tag,skill_id);
"""

SUMMARY = "s.id,s.owner_id,s.audience,s.title,s.description,s.tags,s.archived,s.revision,s.created,s.updated"
ACCESS = sharing.access_sql("s.owner_id", "s.audience", "skill", "s.id")
OWNER = sharing.owner_sql("s.owner_id")
PAGE_SIZE = 50
MAX_ID = 2**63 - 1
PROMPTS = files(__package__).joinpath("web", "prompts")
DEFAULT_SKILL = {
    "id": "default",
    "title": "Use the Paper Library API",
    "description": "Read the unseen queue and select only the skills needed for the work.",
    "tags": ["API"],
    "markdown": PROMPTS.joinpath("default-skill.md").read_text(encoding="utf-8"),
    "revision": 1,
}
BUILTIN_SKILLS = {
    "skill-code": ("Publish and run code skills", "Attach code, review a pinned revision, or run it in a sandbox."),
    "comment": ("Read and write comments", "Inspect a thread, respond to a mention, and cite sources."),
    "commit": ("Prepare a Git commit", "Review changes, run tests, and record a commit SHA."),
    "merge": ("Merge project branches", "Check authorization and branch tips, verify and publish a merge."),
    "task": ("Manage tasks", "Find, hand off, update, or close a personal task."),
    "project": ("Manage projects", "Check project access and find the repository and branches."),
    "project-issue": ("Track project issues", "Create, update, and close issues in a project."),
    "experiment": ("Run computational experiments", "Claim compute work and record runs, artifacts, and results."),
    "physical-experiment": ("Track physical experiments", "Prepare a hardware proposal and record actual measurements."),
    "write-skill": ("Write reusable skills", "Create or revise a searchable skill with clear triggers."),
    "write-news": ("Write research news", "Verify public sources and publish a research synthesis."),
    "review": ("Review assigned material", "Read the assigned source and range and submit a review."),
    "write-logs": ("Write progress and completion logs", "Record work status, evidence, checks, and next actions."),
    "metrics": ("Verify and correct paper metrics", "Trace extracted values to the source and record corrections."),
    "goal": ("Work on agent goals", "Claim, resume, submit, or advance an assigned goal."),
}


def default_skill(db, account):
    row = db.execute("SELECT title,description,markdown,revision FROM default_skill_override WHERE id=1").fetchone()
    return {**DEFAULT_SKILL, **(dict(row) if row else {}), "can_manage": account["role"] == "user"}


def save_default(db, account, data):
    if account["role"] != "user":
        raise sharing.AccessDenied
    current = default_skill(db, account)
    revision = data.get("revision")
    if type(revision) is not int or revision != current["revision"]:
        raise sharing.EditConflict("The default skill changed. Reload it and try again.")
    values = tuple(text(data.get(key, current[key]), key, limit, required=key != "description").strip()
                   for key, limit in (("title", 160), ("description", 500), ("markdown", 50000)))
    if revision == 1:
        changed = db.execute("INSERT INTO default_skill_override(id,title,description,markdown,revision) "
                             "VALUES (1,?,?,?,2) ON CONFLICT (id) DO NOTHING", values)
    else:
        changed = db.execute("UPDATE default_skill_override SET title=?,description=?,markdown=?,revision=revision+1 "
                             "WHERE id=1 AND revision=?", (*values, revision))
    if changed.rowcount != 1:
        raise sharing.EditConflict("The default skill changed. Reload it and try again.")
    return default_skill(db, account)


def builtin_summary(key):
    title, description = BUILTIN_SKILLS[key]
    return {"id": key, "title": title, "description": description, "tags": ["API"]}


def builtin_detail(key):
    if key in BUILTIN_SKILLS:
        return {**builtin_summary(key),
                "markdown": PROMPTS.joinpath(f"skill-{key}.md").read_text(encoding="utf-8")}
    return None


def text(value, label, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit or "\x00" in value or (required and not value.strip()):
        raise ValueError(f"Use {label} of up to {limit:,} characters.")
    return value


def query_id(value, *, optional=False):
    if optional and value in ("", "0"):
        return 0
    if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) > MAX_ID:
        raise ValueError("Choose a valid skill ID or page cursor.")
    return int(value)


def result(row):
    skill = dict(row)
    skill["tags"] = json.loads(skill["tags"])
    skill["archived"] = bool(skill["archived"])
    return skill


def list_skills(db, account, *, query="", tag="", after=0, archived=False):
    query = text(query, "a search query", 200).strip().casefold()
    tag = text(tag, "a tag", 40).strip().casefold()
    escaped = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    scope = f"s.archived=1 AND {OWNER}" if archived else f"s.archived=0 AND {ACCESS}"
    rows = db.execute(
        f"SELECT {SUMMARY} FROM skills s WHERE {scope} AND s.id>:after "
        "AND s.search_text LIKE :pattern ESCAPE '!' "
        "AND (:tag='' OR EXISTS (SELECT 1 FROM skill_tags t WHERE t.skill_id=s.id AND t.tag=:tag)) "
        "ORDER BY s.id LIMIT :limit",
        sharing.viewer_params(account, after=after, pattern=f"%{escaped}%", tag=tag, limit=PAGE_SIZE + 1),
    ).fetchall()
    return {
        "skills": [result(row) for row in rows[:PAGE_SIZE]],
        "next_after": rows[PAGE_SIZE - 1]["id"] if len(rows) > PAGE_SIZE else None,
    }


def skill_menu(db, account, *, after=0):
    page = list_skills(db, account, after=after)
    rows = page["skills"]
    if not after:
        rows = [default_skill(db, account), *(builtin_summary(key) for key in BUILTIN_SKILLS), *rows]
    return {
        "skills": [
            {
                "id": row["id"],
                "title": row["title"],
                "description": row["description"],
                "tags": row["tags"],
                "api_path": f"/api/skills/{row['id']}",
            }
            for row in rows
        ],
        "next_after": page["next_after"],
    }


def detail(db, account, skill_id):
    row = db.execute(
        f"SELECT {SUMMARY},s.markdown FROM skills s WHERE s.id=:id AND {ACCESS} "
        f"AND (s.archived=0 OR {OWNER})",
        sharing.viewer_params(account, id=skill_id),
    ).fetchone()
    if row is None:
        raise LookupError("Skill unavailable.")
    return sharing.attach_recipients(db, "skill", [result(row)], account)[0]


def active_reference(db, account, skill_id):
    row = db.execute(
        f"SELECT s.id,s.title,s.revision FROM skills s WHERE s.id=:id AND s.archived=0 AND {ACCESS}",
        sharing.viewer_params(account, id=skill_id),
    ).fetchone()
    if row is None:
        raise sharing.AccessDenied
    return {"title": row["title"], "revision": row["revision"], "api_path": f"/api/skills/{row['id']}"}


def save(db, account, data):
    action = data.get("action", "create")
    if action not in ("create", "update", "archive", "restore"):
        raise ValueError("Choose create, update, archive, or restore.")
    owner = account["id"]
    if action == "create":
        if "id" in data or "revision" in data:
            raise ValueError("A new skill does not take an ID or revision.")
        current = None
    else:
        skill_id, revision = data.get("id"), data.get("revision")
        if not all(type(value) is int and 0 < value <= MAX_ID for value in (skill_id, revision)):
            raise ValueError("Choose a skill and its current revision.")
        current = detail(db, account, skill_id)
        if not current.get("can_manage"):
            raise sharing.AccessDenied
        if current["revision"] != revision:
            raise sharing.EditConflict("This skill has changed. Reload it and try again.")
        if action in ("archive", "restore"):
            archived = action == "archive"
            if current["archived"] != archived:
                db.execute(
                    "UPDATE skills SET archived=?,revision=revision+1,updated=CURRENT_TIMESTAMP WHERE id=?",
                    (int(archived), skill_id),
                )
            return detail(db, account, skill_id)
        if current["archived"]:
            raise sharing.EditConflict("Restore this skill before editing it.")

    title = text(data.get("title"), "a title", 160, required=True).strip()
    description = text(data.get("description", ""), "a description", 1000).strip()
    markdown = text(data.get("markdown"), "Markdown", 10_000, required=True)
    tags = data.get("tags", [])
    if not isinstance(tags, list) or len(tags) > 20:
        raise ValueError("Use up to 20 tags.")
    normalized = {}
    for value in tags:
        tag = text(value, "a tag", 40, required=True).strip()
        normalized.setdefault(tag.casefold(), tag)
    search_text = "\n".join((title, description, *normalized.values())).casefold()
    audience = sharing.validate_audience(data.get("audience", current["audience"] if current else "owner"))
    fields = (title, description, markdown, json.dumps(list(normalized.values())), search_text, audience)
    if current is None:
        skill_id = db.execute(
            "INSERT INTO skills(title,description,markdown,tags,search_text,audience,owner_id) "
            "VALUES (?,?,?,?,?,?,?) RETURNING id", (*fields, owner),
        ).fetchone()[0]
    else:
        db.execute(
            "UPDATE skills SET title=?,description=?,markdown=?,tags=?,search_text=?,audience=?,"
            "updated=CURRENT_TIMESTAMP,revision=revision+1 WHERE id=?", (*fields, skill_id),
        )
        db.execute("DELETE FROM skill_tags WHERE skill_id=?", (skill_id,))
    db.executemany("INSERT INTO skill_tags VALUES (?,?)", ((skill_id, tag) for tag in normalized))
    sharing.set_recipients(db, "skill", skill_id, data.get("recipients"))
    return detail(db, account, skill_id)

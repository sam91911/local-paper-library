"""Durable, account-scoped goals that connected agents can pursue."""

import hashlib
import json
import re
import time

from . import accounts, activity, ai_accounts, experiments, findings, goals, reviews, sharing, skills, tasks, webhooks

GOAL_TABLE = """CREATE TABLE IF NOT EXISTS {table} (
        id INTEGER PRIMARY KEY, requester_id INTEGER NOT NULL REFERENCES accounts(id),
        agent_id INTEGER REFERENCES accounts(id),
        agent_role TEXT CHECK (agent_role IN ('local','cloud')),
        objective TEXT NOT NULL, acceptance_criteria TEXT NOT NULL, sources TEXT NOT NULL,
        status TEXT NOT NULL CHECK (status IN ('assigned','in_progress','blocked','paused','submitted','completed','canceled')),
        revision INTEGER NOT NULL, created INTEGER NOT NULL, updated INTEGER NOT NULL,
        continuous BOOLEAN NOT NULL DEFAULT FALSE,
        require_approval BOOLEAN NOT NULL DEFAULT FALSE, attention TEXT NOT NULL DEFAULT '',
        CHECK ((agent_id IS NULL) = (agent_role IS NULL))
    )"""
SCHEMA = (
    GOAL_TABLE.format(table="agent_goals"),
    """CREATE TABLE IF NOT EXISTS agent_goal_readers (
        goal_id INTEGER NOT NULL REFERENCES agent_goals(id), agent_id INTEGER NOT NULL REFERENCES accounts(id),
        agent_role TEXT NOT NULL CHECK (agent_role IN ('local','cloud')), PRIMARY KEY (goal_id,agent_id)
    )""",
    """CREATE TABLE IF NOT EXISTS agent_goal_events (
        goal_id INTEGER NOT NULL REFERENCES agent_goals(id), revision INTEGER NOT NULL,
        actor_id INTEGER NOT NULL REFERENCES accounts(id), request_id TEXT NOT NULL, request_hash TEXT NOT NULL,
        action TEXT NOT NULL, status TEXT NOT NULL, note TEXT NOT NULL, evidence TEXT NOT NULL, created INTEGER NOT NULL, research TEXT, pause_reason TEXT,
        PRIMARY KEY (goal_id,revision), UNIQUE (actor_id,request_id)
    )""",
    "CREATE INDEX IF NOT EXISTS agent_goals_requester ON agent_goals(requester_id,id)",
    "CREATE INDEX IF NOT EXISTS agent_goals_agent ON agent_goals(agent_id,id)",
    "CREATE INDEX IF NOT EXISTS agent_goal_readers_agent ON agent_goal_readers(agent_id,goal_id)",
)

PAGE_SIZE = 50
MAX_REQUIRED_SKILLS = 10
HUMAN_ROLES = ("user", "member")
SOURCE_KINDS = ("paper", "document", "thread", "finding", "research_goal", "experiment", "task", "log")
STATES = ("assigned", "in_progress", "blocked", "paused", "submitted", "completed", "canceled")
OWNER_ACTIONS = {
    "direct": (STATES[:-2], None),
    "pause": (("assigned", "in_progress", "blocked"), "paused"),
    "resume": (("paused",), "assigned"),
    "request_changes": (("submitted",), "in_progress"),
    "accept": (("submitted",), "completed"),
    "approve": (("paused", "submitted"), "assigned"),
    "retry": (("paused",), "assigned"),
    "finish": (STATES[:-2], "completed"),
    "release": (("assigned", "in_progress", "blocked"), "assigned"),
    "cancel": (STATES[:-2], "canceled"),
}
AGENT_ACTIONS = {
    "start": (("assigned", "blocked"), "in_progress"),
    "progress": (("in_progress",), "in_progress"),
    "block": (("in_progress",), "blocked"),
    "submit": (("in_progress",), "submitted"),
}


def initialize(db):
    legacy = any(row["name"] == "agent_id" and row["notnull"] for row in db.execute("PRAGMA table_info(agent_goals)"))
    if legacy:
        db.execute(GOAL_TABLE.format(table="agent_goals_new"))
        db.execute("INSERT INTO agent_goals_new "
                   "(id,requester_id,agent_id,agent_role,objective,acceptance_criteria,sources,status,revision,created,updated) "
                   "SELECT id,requester_id,agent_id,agent_role,objective,acceptance_criteria,sources,status,revision,created,updated "
                   "FROM agent_goals")
        db.execute("DROP TABLE agent_goals")
        db.execute("ALTER TABLE agent_goals_new RENAME TO agent_goals")
    for statement in SCHEMA:
        db.execute(statement)
    columns = {row["name"] for row in db.execute("PRAGMA table_info(agent_goals)")}
    for name in ("continuous", "require_approval"):
        if name not in columns:
            db.execute(f"ALTER TABLE agent_goals ADD COLUMN {name} BOOLEAN NOT NULL DEFAULT FALSE")
    if "attention" not in columns:
        db.execute("ALTER TABLE agent_goals ADD COLUMN attention TEXT NOT NULL DEFAULT ''")
        db.execute("""UPDATE agent_goals SET attention='approval'
                      WHERE require_approval AND status='paused' AND EXISTS (
                        SELECT 1 FROM agent_goal_events e WHERE e.goal_id=agent_goals.id
                        AND e.revision=agent_goals.revision AND e.action IN ('create','release'))""")
    event_columns = {row["name"] for row in db.execute("PRAGMA table_info(agent_goal_events)")}
    for name in ("research", "pause_reason"):
        if name not in event_columns:
            db.execute(f"ALTER TABLE agent_goal_events ADD COLUMN {name} TEXT")
    if legacy:
        db.execute("INSERT INTO agent_goal_readers(goal_id,agent_id,agent_role) SELECT id,agent_id,agent_role FROM agent_goals")


def text(value, label, maximum, *, required=True):
    if not isinstance(value, str) or "\x00" in value or len(value) > maximum or (required and not value.strip()):
        raise ValueError(f"Enter {label} of up to {maximum:,} characters.")
    return value.strip()


def references(data):
    if not isinstance(data, list) or len(data) > 20:
        raise ValueError("Provide up to 20 workspace references.")
    result = {}
    for item in data:
        if not isinstance(item, dict) or item.get("kind") not in SOURCE_KINDS or not reviews.valid_id(item.get("id")):
            raise ValueError("Choose a workspace item type and positive ID.")
        kind, item_id = item["kind"], item["id"]
        result[kind, item_id] = {"kind": kind, "id": item_id}
    return list(result.values())


def check_reference(db, account, item):
    kind, item_id = item["kind"], item["id"]
    if kind == "paper":
        sharing.paper_for(db, item_id, account)
        if db.execute("SELECT 1 FROM archived_papers WHERE paper_id=?", (item_id,)).fetchone():
            raise sharing.AccessDenied
    elif kind in ("document", "thread"):
        target = reviews.target(db, account, kind, item_id, None)
        if kind == "thread":
            return {key: target[key] for key in ("paper_id", "document_id") if target[key] is not None}
    elif kind == "experiment":
        experiments.require_experiment(db, item_id, account)
    elif kind == "task":
        tasks.read(db, account, task_id=item_id)
    elif kind == "log":
        result = activity.read_logs(db, account, item_id=item_id)
        project_id = result["log"]["project_id"]
        if project_id is not None:
            return {"project_id": project_id}
    elif kind == "skill":
        return skills.active_reference(db, account, item_id)
    else:
        table, require = (("research_findings", findings.require_finding) if kind == "finding" else
                          ("research_goals", goals.require_goal))
        row = db.execute(f"SELECT document_id FROM {table} WHERE id=?", (item_id,)).fetchone()
        if row is None:
            raise sharing.AccessDenied
        require(db, account, row["document_id"], item_id)
        return {"document_id": row["document_id"]}
    return {}


def check_references(db, participants, items):
    resolved = []
    for item in items:
        details = {}
        for account in participants:
            details = check_reference(db, account, item)
        resolved.append({**item, **details})
    return resolved


def scoped_rows(db, account, *, goal_id=None, before=None, ready_only=False, attention_only=False, active_only=False):
    owner = account["role"] in HUMAN_ROLES
    condition = ("g.requester_id=?" if owner else
                 "EXISTS (SELECT 1 FROM agent_goal_readers w WHERE w.goal_id=g.id AND w.agent_id=? AND w.agent_role=?)")
    parameters = (account["id"],) if owner else (account["id"], account["role"])
    if goal_id is not None:
        condition += " AND g.id=?"
        parameters += (goal_id,)
    if before is not None:
        condition += " AND g.id<?"
        parameters += (before,)
    if ready_only:
        condition += (" AND ((g.status='assigned' AND g.agent_id IS NULL)"
                      " OR (g.status IN ('assigned','in_progress') AND g.agent_id=?))")
        parameters += (account["id"],)
    if attention_only:
        condition += " AND (g.attention<>'' OR g.status='submitted')"
    if active_only:
        condition += " AND g.status NOT IN ('completed','canceled')"
    return db.execute(
        f"""SELECT g.*, h.username AS requester, a.username AS agent,
            CASE WHEN g.attention='direction' THEN COALESCE((
                SELECT d.previous_attention FROM direction_requests d
                WHERE d.source_kind='goal' AND d.source_id=g.id AND d.status='open'
            ),'') ELSE g.attention END AS workflow_attention,
            {accounts.ROLE_SQL.format(alias='h')} AS requester_role,
            {accounts.ROLE_SQL.format(alias='a')} AS agent_current_role
            FROM agent_goals g JOIN accounts h ON h.id=g.requester_id LEFT JOIN accounts a ON a.id=g.agent_id
            WHERE {condition} AND h.role='user' ORDER BY g.id DESC""", parameters,
    )


def listed_agents(db, goal_id):
    return db.execute(
        f"SELECT a.id,a.username,{accounts.ROLE_SQL.format(alias='a')} AS role,w.agent_role "
        "FROM agent_goal_readers w JOIN accounts a ON a.id=w.agent_id "
        "WHERE w.goal_id=? ORDER BY a.username", (goal_id,),
    ).fetchall()


def participants_for(row, account):
    requester = {"id": row["requester_id"], "username": row["requester"], "role": row["requester_role"]}
    if account["role"] not in HUMAN_ROLES:
        return (requester, account)
    if row["agent_id"] is not None and row["agent_current_role"] == row["agent_role"]:
        return (requester, {"id": row["agent_id"], "username": row["agent"], "role": row["agent_role"]})
    return (requester,)


def available_actions(row, account, owner):
    claimant = row["agent_id"]
    if not owner and claimant is None:
        return ["start"] if row["status"] == "assigned" else []
    if not owner and claimant != account["id"]:
        return []
    transitions = OWNER_ACTIONS if owner else AGENT_ACTIONS
    if owner:
        transitions = OWNER_ACTIONS.copy()
        if row["require_approval"]:
            del transitions["request_changes"]
            if row["status"] == "paused" and row["workflow_attention"] != "approval":
                del transitions["approve"]
            else:
                del transitions["resume"]
        else:
            del transitions["approve"]
        if row["workflow_attention"]:
            transitions.pop("resume", None)
        if row["workflow_attention"] != "stalled":
            del transitions["retry"]
        if row["continuous"]:
            del transitions["accept"]
        else:
            del transitions["finish"]
    return [action for action, (allowed, _) in transitions.items()
            if row["status"] in allowed and (action != "release" or claimant is not None)]


def visible_sources(db, row, account, agents):
    items = json.loads(row["sources"])
    participants = participants_for(row, account)
    if account["role"] not in HUMAN_ROLES:
        return check_references(db, participants, items)
    requester = participants[0]
    for agent in agents:
        if agent["role"] != agent["agent_role"]:
            continue
        try:
            return check_references(db, (requester, agent), items)
        except (sharing.AccessDenied, LookupError, ValueError):
            continue
    raise sharing.AccessDenied


def summary(db, account, row):
    owner = account["role"] in HUMAN_ROLES
    result = {key: row[key] for key in ("id", "status", "revision", "agent", "agent_role", "requester", "created", "updated", "attention")}
    result.update(continuous=bool(row["continuous"]), require_approval=bool(row["require_approval"]))
    agents = listed_agents(db, row["id"])
    result["agents"] = [agent["username"] for agent in agents]
    actions = available_actions(row, account, owner)
    try:
        source_items = visible_sources(db, row, account, agents)
    except (sharing.AccessDenied, LookupError, ValueError):
        if not owner:
            raise LookupError("Agent goal unavailable.") from None
        return {**result, "source_unavailable": True,
                "actions": [action for action in actions if action in ("pause", "cancel", "release", "finish")]}
    if row["status"] == "paused":
        result.update(pause_context(db, participants_for(row, account), row))
    return {**result, "objective": row["objective"], "acceptance_criteria": row["acceptance_criteria"],
            "sources": [item for item in source_items if item["kind"] != "skill"],
            "required_skills": [{key: value for key, value in item.items() if key != "kind"}
                                for item in source_items if item["kind"] == "skill"],
            "source_unavailable": False, "actions": actions}


EVENT_SELECT = ("SELECT e.revision,e.action,e.status,e.note,e.evidence,e.research,e.pause_reason,e.created,a.username AS actor "
                "FROM agent_goal_events e JOIN accounts a ON a.id=e.actor_id WHERE e.goal_id=?")


def visible_event(db, participants, event):
    result = dict(event)
    if result["pause_reason"] is None:
        del result["pause_reason"]
    research = result.pop("research")
    if research is not None:
        result["research"] = json.loads(research)
    try:
        result["evidence"] = check_references(db, participants, json.loads(result["evidence"]))
    except (sharing.AccessDenied, LookupError, ValueError):
        result.pop("research", None)
        result.update(note="", evidence=[], redacted=True)
    return result


def pause_context(db, participants, goal):
    event = db.execute(
        EVENT_SELECT + " AND e.action<>'direct' ORDER BY e.revision DESC LIMIT 1", (goal["id"],),
    ).fetchone()
    if goal["attention"] == "approval":
        reason = "The requester must approve the next round."
    elif goal["attention"] == "stalled":
        reason = "The server marked repeated work as stalled. Add research direction before retrying."
    else:
        reason = "The requester paused this goal."
    context = {"pause_reason": (event["pause_reason"] if event else None) or reason}
    if not event or event["action"] not in ("submit", "block"):
        event = db.execute(EVENT_SELECT + " AND e.action IN ('submit','block','progress') ORDER BY e.revision DESC LIMIT 1",
                           (goal["id"],)).fetchone()
    if event:
        visible = visible_event(db, participants, event)
        direction = visible.get("research", {}).get("next_step") or visible["note"]
        if direction:
            context["pause_next_step"] = direction
    return context


def read(db, account, *, goal_id=None, before=None, ready_only=False, attention_only=False, active_only=False,
         events_limit=None):
    if goal_id is None:
        if ready_only and account["role"] in HUMAN_ROLES:
            raise ValueError("The ready queue is available to AI accounts.")
        if attention_only and account["role"] not in HUMAN_ROLES:
            raise ValueError("The review inbox is available to goal requesters.")
        visible = []
        for row in scoped_rows(db, account, before=before, ready_only=ready_only, attention_only=attention_only,
                               active_only=active_only):
            try:
                visible.append(summary(db, account, row))
            except LookupError:
                continue
            if len(visible) > PAGE_SIZE:
                break
        return {"goals": visible[:PAGE_SIZE], "next_before": visible[PAGE_SIZE - 1]["id"] if len(visible) > PAGE_SIZE else None,
                "assignable_agents": [agent["username"] for agent in ai_accounts.assignable_goal_agents(db, account)
                                      if agent["disabled_at"] is None]}
    row = scoped_rows(db, account, goal_id=goal_id).fetchone()
    if row is None:
        raise LookupError("Agent goal unavailable.")
    goal = summary(db, account, row)
    if goal["source_unavailable"]:
        return {"goal": goal, "events": [], "next_before": None}
    participants = participants_for(row, account)
    events_limit = PAGE_SIZE if events_limit is None else events_limit
    limit = before if before is not None else row["revision"] + 1
    events = [visible_event(db, participants, event) for event in db.execute(
        EVENT_SELECT + " AND e.revision<? ORDER BY e.revision DESC LIMIT ?",
        (goal_id, limit, events_limit + 1 if events_limit else 0),
    )]
    detail = {"goal": goal, "events": events[:events_limit],
              "next_before": events[events_limit - 1]["revision"] if events_limit and len(events) > events_limit else None}
    for enabled, key, action in ((True, "last_submission", "submit"),
                                 (goal["require_approval"], "last_approval", "approve")):
        if enabled:
            event = db.execute(EVENT_SELECT + " AND e.action=? ORDER BY e.revision DESC LIMIT 1",
                               (goal_id, action)).fetchone()
            detail[key] = visible_event(db, participants, event) if event is not None else None
    latest_direction = db.execute(
        EVENT_SELECT + " AND e.actor_id=? AND e.note<>'' ORDER BY e.revision DESC LIMIT 1",
        (goal_id, row["requester_id"]),
    ).fetchone()
    latest_response = db.execute(
        "SELECT MAX(revision) AS revision FROM agent_goal_events WHERE goal_id=? AND action IN ('submit','block')",
        (goal_id,),
    ).fetchone()["revision"]
    detail["handoff"] = {
        "direction_pending": bool(latest_direction and latest_direction["revision"] > (latest_response or 0)),
        "version": 1,
        "goal_id": goal_id,
        "revision": goal["revision"],
        "actions": goal["actions"],
        "latest_requester_direction": visible_event(db, participants, latest_direction) if latest_direction else None,
        "last_submission": detail.get("last_submission"),
    }
    for key in ("pause_reason", "pause_next_step"):
        if key in goal:
            detail[key] = detail["handoff"][key] = goal[key]
    return detail


def create(db, account, data, now):
    if account["role"] not in HUMAN_ROLES:
        raise sharing.AccessDenied
    continuous = data.get("continuous", False)
    require_approval = data.get("require_approval", False)
    if not isinstance(continuous, bool) or not isinstance(require_approval, bool):
        raise ValueError("Goal options must be true or false.")
    status = "paused" if require_approval else "assigned"
    legacy = "agents" not in data
    names = [data.get("agent")] if legacy else data["agents"]
    if not isinstance(names, list) or not 1 <= len(names) <= 50 or (not legacy and "agent" in data):
        raise ValueError("Enter between 1 and 50 AI usernames for the goal's allowlist.")
    assignable = {agent["username"].lower(): agent for agent in ai_accounts.assignable_goal_agents(db, account)}
    agents = {}
    for name in names:
        agent = assignable.get(accounts.identity(name).lower())
        if agent is None:
            raise sharing.AccessDenied
        if agent["disabled_at"] is not None:
            raise ValueError("Choose active Local AI or Cloud AI accounts.")
        agents[agent["id"]] = agent
    sources = references(data.get("sources", []))
    skill_ids = data.get("required_skill_ids", [])
    if (not isinstance(skill_ids, list) or len(skill_ids) > MAX_REQUIRED_SKILLS
            or any(not reviews.valid_id(item) for item in skill_ids)):
        raise ValueError(f"Choose up to {MAX_REQUIRED_SKILLS} required skill IDs.")
    sources.extend({"kind": "skill", "id": skill_id} for skill_id in dict.fromkeys(skill_ids))
    try:
        check_references(db, (account, *agents.values()), sources)
    except (sharing.AccessDenied, LookupError, ValueError):
        raise ValueError("Share every source, supporting evidence, and required skill with each allowlisted agent first.") from None
    claimant = next(iter(agents.values())) if legacy else None
    goal_id = db.execute(
        """INSERT INTO agent_goals(requester_id,agent_id,agent_role,objective,acceptance_criteria,sources,
                                  status,revision,created,updated,continuous,require_approval,attention)
           VALUES (?,?,?,?,?,?,?,1,?,?,?,?,?) RETURNING id""",
        (account["id"], claimant["id"] if claimant else None, claimant["role"] if claimant else None,
         text(data.get("objective"), "an objective", 8000),
         text(data.get("acceptance_criteria", "" if continuous else None), "acceptance criteria", 8000,
              required=not continuous), json.dumps(sources), status, now, now, continuous, require_approval, "approval" if require_approval else ""),
    ).fetchone()[0]
    db.executemany("INSERT INTO agent_goal_readers(goal_id,agent_id,agent_role) VALUES (?,?,?)",
                   ((goal_id, agent["id"], agent["role"]) for agent in agents.values()))
    return goal_id, status


EVIDENCE_REVISION_TABLES = {
    "document": "documents",
    "finding": "research_findings",
    "research_goal": "research_goals",
    "experiment": "experiments",
}


def evidence_keys(items):
    return {(item["kind"], item["id"], item.get(f'{item["kind"]}_revision')) for item in items}


def normalized_note(note):
    return " ".join(note.casefold().split())


def stall_reason(db, goal_id, action, note, evidence):
    rows = db.execute("""SELECT action,note,evidence,revision FROM agent_goal_events WHERE goal_id=?
                         AND action IN ('submit','block','retry') ORDER BY revision DESC LIMIT 2""",
                      (goal_id,)).fetchall()
    if len(rows) != 2 or any(row["action"] != action for row in rows):
        return None
    if action == "block":
        if all(normalized_note(row["note"]) == normalized_note(note) for row in rows):
            return "Auto-paused after the same blocker was reported three times. Provide direction to resolve it."
        return None

    recent, older = (evidence_keys(json.loads(row["evidence"])) for row in rows)
    current = evidence_keys(evidence)
    if not (recent or current):
        if all(normalized_note(row["note"]) == normalized_note(note) for row in rows):
            return "Auto-paused after three submissions with the same note and no evidence in the last two. Provide a new research direction."
    elif recent <= older and current <= older:
        return (f"Auto-paused after two consecutive submissions added no evidence beyond goal revision "
                f'{rows[1]["revision"]}. Provide a new source or research direction.')
    return None


def research_record(data):
    if not isinstance(data, dict) or data.keys() != {"findings", "uncertainty", "next_step"}:
        raise ValueError("Provide findings, uncertainty, and a next step for the research round.")
    return {key: text(data[key], key.replace("_", " "), 4000, required=key != "uncertainty")
            for key in ("findings", "uncertainty", "next_step")}


def update(db, account, data):
    action = data.get("action")
    request_id = data.get("request_id")
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", request_id):
        raise ValueError("Provide a unique request_id of 16–64 letters, digits, hyphens, or underscores.")
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    previous = db.execute(
        "SELECT goal_id,request_hash FROM agent_goal_events WHERE actor_id=? AND request_id=?", (account["id"], request_id),
    ).fetchone()
    if previous:
        if previous["request_hash"] != digest:
            raise sharing.EditConflict("This request_id was already used with another update.")
        return read(db, account, goal_id=previous["goal_id"])

    now = int(time.time())
    evidence, note, research, pause_reason = [], "", None, None
    if "research" in data:
        if action != "submit":
            raise ValueError("A research record belongs to a submission.")
        research = research_record(data["research"])
    if action == "create":
        goal_id, status = create(db, account, data, now)
        revision = 1
    else:
        goal_id = data.get("id")
        if not reviews.valid_id(goal_id) or not reviews.valid_id(data.get("revision")) or not isinstance(action, str):
            raise ValueError("Choose an agent goal, revision, and action.")
        row = scoped_rows(db, account, goal_id=goal_id).fetchone()
        if row is None:
            raise LookupError("Agent goal unavailable.")
        current = summary(db, account, row)
        owner = account["role"] in HUMAN_ROLES
        if data["revision"] != row["revision"]:
            if not owner and action in ("progress", "submit") and row["status"] == "in_progress" and db.execute(
                "SELECT 1 FROM agent_goal_events WHERE goal_id=? AND revision>? AND action='direct' LIMIT 1",
                (goal_id, data["revision"]),
            ).fetchone():
                raise sharing.EditConflict("The requester added direction. Reload the goal before continuing.")
            raise sharing.EditConflict("This goal changed. Reload it before retrying.")
        if action not in current["actions"]:
            raise sharing.EditConflict("This action is unavailable for the current goal status.")
        _, status = (OWNER_ACTIONS if owner else AGENT_ACTIONS)[action]
        if action == "direct":
            status = row["status"]
        elif action == "submit" and row["continuous"] and not row["require_approval"]:
            status = "assigned"
        elif action == "release" and row["require_approval"]:
            status = "paused"
        note = text(data.get("note", research["findings"] if research else ""), "a progress note or result", 16000,
                    required=action in ("progress", "block", "submit", "request_changes", "retry", "direct"))
        evidence = references(data.get("evidence", []))
        try:
            check_references(db, participants_for(row, account), evidence)
        except (sharing.AccessDenied, LookupError, ValueError):
            raise ValueError("Both participants must be able to read the evidence.") from None
        if action == "submit":
            for item in evidence:
                kind = item["kind"]
                table = EVIDENCE_REVISION_TABLES.get(kind)
                if table == "documents":
                    version = db.execute("""SELECT v.revision FROM document_versions v
                        JOIN documents d ON d.id=v.document_id AND d.revision=v.revision
                        WHERE v.document_id=?""", (item["id"],)).fetchone()
                elif table:
                    version = db.execute(f"SELECT revision FROM {table} WHERE id=?", (item["id"],)).fetchone()
                else:
                    continue
                if version is not None:
                    item[f"{kind}_revision"] = version["revision"]
        attention = "approval" if action == "release" and row["require_approval"] else ""
        if action == "direct":
            attention = row["attention"]
        elif row["continuous"] and action in ("submit", "block"):
            pause_reason = stall_reason(db, goal_id, action, note, evidence)
            if pause_reason:
                status, attention = "paused", "stalled"
        revision = row["revision"] + 1
        claimant_id, claimant_role = row["agent_id"], row["agent_role"]
        if action == "start" and claimant_id is None:
            claimant_id, claimant_role = account["id"], account["role"]
        elif action == "release":
            claimant_id, claimant_role = None, None
        if row["attention"] == "direction" and action != "direct":
            if claimant_id is None or status in ("completed", "canceled"):
                db.execute("""UPDATE direction_requests SET status='withdrawn',revision=revision+1,updated=?
                              WHERE source_kind='goal' AND source_id=? AND status='open'""", (now, goal_id))
            else:
                db.execute("""UPDATE direction_requests SET previous_attention=?
                              WHERE source_kind='goal' AND source_id=? AND status='open'""", (attention, goal_id))
                attention = "direction"
        db.execute("UPDATE agent_goals SET status=?,revision=?,updated=?,agent_id=?,agent_role=?,attention=? WHERE id=?",
                   (status, revision, now, claimant_id, claimant_role, attention, goal_id))
    db.execute(
        """INSERT INTO agent_goal_events(goal_id,revision,actor_id,request_id,request_hash,action,status,note,evidence,created,research,pause_reason)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (goal_id, revision, account["id"], request_id, digest, action, status, note, json.dumps(evidence), now, json.dumps(research) if research is not None else None, pause_reason),
    )
    if action == "submit":
        webhooks.enqueue(db, row["requester_id"], "goal_submitted", "goal", goal_id)
    if action == "direct":
        for agent in listed_agents(db, goal_id):
            if claimant_id is None or agent["id"] == claimant_id:
                webhooks.enqueue(db, agent["id"], "goal_directed", "goal", goal_id)
    return read(db, account, goal_id=goal_id)

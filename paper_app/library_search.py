"""Search visible library records for the workspace command palette."""

from . import agent_goals, library, sharing

RESULTS_PER_KIND = 8
PROJECT_SCOPE = """SELECT p.id FROM projects p WHERE p.deleted=0 AND (p.owner_id=:viewer OR EXISTS (
    SELECT 1 FROM project_members m WHERE m.project_id=p.id AND m.account_id=:viewer AND m.access IN ('read','write')))"""


def result(kind, title, text, url, query):
    words = " ".join((text or "").split())
    match = words.lower().find(query.lower())
    start = max(0, match - 40)
    end = start + 160
    snippet = ("…" if start else "") + words[start:end] + ("…" if len(words) > end else "")
    return {"kind": kind, "title": title, "snippet": snippet, "url": url}


def read(db, account, query):
    query = query.strip()
    if len(query) > 160 or "\x00" in query:
        raise ValueError("Search using up to 160 characters.")
    if not query:
        return {"results": []}
    needle = query.lower().replace("!", "!!").replace("%", "!%").replace("_", "!_")
    params = sharing.viewer_params(account, search=f"%{needle}%", limit=RESULTS_PER_KIND)
    results = []

    def collect(kind, statement, url):
        for row in db.execute(statement, params):
            results.append(result(kind, row["title"], row["body"], url(row), query))

    collect("paper", sharing.PAPER_SCOPE + f"""
        SELECT id, COALESCE(NULLIF(title,''), NULLIF(doi,''), NULLIF(source_url,''), 'Paper') AS title,
               TRIM(authors || ' ' || venue || ' ' || doi) AS body FROM visible_papers
        WHERE {library.ACTIVE_PAPERS} AND
              LOWER(title || ' ' || authors || ' ' || venue || ' ' || doi) LIKE :search ESCAPE '!'
        ORDER BY id DESC LIMIT :limit""", lambda row: f"/papers?paper={row['id']}")
    collect("document", sharing.PAPER_SCOPE + """
        SELECT id,title,markdown AS body FROM visible_documents WHERE kind='document'
          AND (LOWER(title) LIKE :search ESCAPE '!' OR LOWER(markdown) LIKE :search ESCAPE '!')
        ORDER BY updated DESC,id DESC LIMIT :limit""", lambda row: f"/documents?document={row['id']}")

    if account is None:
        return {"results": results}

    owner = sharing.owner_sql("t.owner_id")
    collect("task", f"""SELECT t.id,t.title,t.description AS body FROM tasks t
        WHERE t.deleted_at IS NULL AND ({owner} OR t.assignee_id=:viewer)
          AND (LOWER(t.title) LIKE :search ESCAPE '!' OR LOWER(t.description) LIKE :search ESCAPE '!')
        ORDER BY t.id DESC LIMIT :limit""", lambda row: f"/tasks?task={row['id']}")
    collect("log", f"""SELECT id,title,body,project_id FROM activity_logs
        WHERE deleted_at IS NULL AND ((project_id IS NULL AND author_id=:viewer) OR project_id IN ({PROJECT_SCOPE}))
          AND (LOWER(title) LIKE :search ESCAPE '!' OR LOWER(body) LIKE :search ESCAPE '!')
        ORDER BY id DESC LIMIT :limit""", lambda row: (f"/logs?id={row['id']}&project_id={row['project_id']}"
                                                        if row["project_id"] else f"/logs?id={row['id']}"))

    goals_found = 0
    for row in agent_goals.scoped_rows(db, account):
        if not any(query.lower() in row[field].lower() for field in ("objective", "acceptance_criteria")):
            continue
        try:
            goal = agent_goals.summary(db, account, row)
        except LookupError:
            continue
        if goal["source_unavailable"]:
            continue
        results.append(result("goal", goal["objective"], goal["acceptance_criteria"],
                              f"/agent-goals?id={goal['id']}", query))
        goals_found += 1
        if goals_found == RESULTS_PER_KIND:
            break

    collect("issue", f"""SELECT id,title,body,project_id FROM project_issues
        WHERE deleted_at IS NULL AND project_id IN ({PROJECT_SCOPE})
          AND (LOWER(title) LIKE :search ESCAPE '!' OR LOWER(body) LIKE :search ESCAPE '!')
        ORDER BY id DESC LIMIT :limit""",
        lambda row: f"/project-issues?project_id={row['project_id']}&id={row['id']}")
    return {"results": results}

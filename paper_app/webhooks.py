"""Account-owned destinations and transactional outbound notification delivery."""

import http.client
import ipaddress
import json
import logging
import re
import socket
import ssl
import time
from urllib.parse import urlsplit

from . import accounts, database as storage, findings, sharing

LOG = logging.getLogger(__name__)
EVENTS = {
    "mention": "You were mentioned",
    "task_assigned": "A task was assigned to you",
    "goal_submitted": "An agent submitted your goal",
    "goal_directed": "Your goal received direction",
    "review_requested": "A review was requested",
    "issue_assigned": "A project issue was assigned to you",
    "direction_requested": "An agent asked you for direction",
    "direction_answered": "Your direction request was answered",
}
MAX_FAILURES = 5
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS notification_webhooks (
        id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES accounts(id),
        url_secret TEXT NOT NULL, events TEXT NOT NULL, failures INTEGER NOT NULL DEFAULT 0,
        disabled INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 1,
        last_test INTEGER, last_delivery INTEGER, retry_after INTEGER NOT NULL DEFAULT 0
    )""",
    """CREATE TABLE IF NOT EXISTS webhook_deliveries (
        id INTEGER PRIMARY KEY AUTOINCREMENT, webhook_id INTEGER NOT NULL REFERENCES notification_webhooks(id) ON DELETE CASCADE,
        event TEXT NOT NULL, target_kind TEXT NOT NULL, target_id INTEGER NOT NULL,
        due INTEGER NOT NULL, lease_until INTEGER NOT NULL DEFAULT 0
    )""",
    "CREATE INDEX IF NOT EXISTS notification_webhooks_owner ON notification_webhooks(account_id,id)",
    "CREATE INDEX IF NOT EXISTS webhook_delivery_due ON webhook_deliveries(due,id)",
    "CREATE INDEX IF NOT EXISTS webhook_delivery_endpoint ON webhook_deliveries(webhook_id,id)",
)


def public_address(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return public_address(str(ip.ipv4_mapped))
        if not ip in ipaddress.ip_network("2000::/3") or ip.sixtofour or ip.teredo:
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def destination(value):
    error = "Enter a public HTTPS webhook URL without credentials or a fragment."
    if not isinstance(value, str) or not value.isascii() or len(value) > 2048 or re.search(r"[\x00-\x20\x7f\\]", value):
        raise ValueError(error)
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
    except ValueError:
        raise ValueError(error) from None
    if parts.scheme != "https" or not host or parts.username is not None or "#" in value or port == 0:
        raise ValueError(error)
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or not re.fullmatch(r"[a-z0-9.-]+", host) or host.rstrip(".").endswith((".local", ".localhost")):
            raise ValueError(error) from None
    else:
        if not public_address(host):
            raise ValueError(error)
    return parts


def provider(parts):
    if parts.hostname == "discord.com" and parts.path.startswith("/api/webhooks/"):
        return "discord"
    if parts.hostname in ("hooks.slack.com", "hooks.slack-gov.com"):
        return "slack"
    return "https"


def payload(kind, event, url):
    heading = EVENTS.get(event, "Paper Library webhook test")
    if kind == "discord":
        return {"content": heading, "embeds": [{"title": "Open Paper Library", "url": url}],
                "allowed_mentions": {"parse": []}}
    if kind == "slack":
        return {"text": f"{heading}\n<{url}|Open Paper Library>", "unfurl_links": False, "unfurl_media": False}
    return {"event": event, "title": heading, "url": url}


def send(secret, event, url):
    parts = destination(secret)
    port = parts.port or 443
    # Use the vetted address for the socket and the original hostname for TLS.
    addresses = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
    if not addresses or any(not public_address(item[4][0]) for item in addresses):
        return False
    context = ssl.create_default_context()
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    message = json.dumps(payload(provider(parts), event, url)).encode()
    for family, kind, protocol, _, sockaddr in addresses[:4]:
        connection = http.client.HTTPSConnection(parts.hostname, port, timeout=4, context=context)
        with socket.socket(family, kind, protocol) as raw:
            raw.settimeout(4)
            try:
                raw.connect(sockaddr)
                connection.sock = context.wrap_socket(raw, server_hostname=parts.hostname)
            except OSError:
                continue
        try:
            connection.request("POST", path, body=message, headers={"Content-Type": "application/json"})
            with connection.getresponse() as response:
                return 200 <= response.status < 300
        except (OSError, http.client.HTTPException):
            return False
        finally:
            connection.close()
    return False


def safe_view(row):
    return {"id": row["id"], "revision": row["revision"], "destination": "https://••••••••",
            "provider": provider(destination(row["url_secret"])), "events": json.loads(row["events"]),
            "failures": row["failures"], "enabled": not row["disabled"],
            "last_delivery": row["last_delivery"]}


def read(db, account):
    return {"webhooks": [safe_view(row) for row in db.execute(
        "SELECT * FROM notification_webhooks WHERE account_id=? ORDER BY id", (account["id"],))]}


def chosen_events(data):
    events = data.get("events")
    if not isinstance(events, list) or not events or len(events) > len(EVENTS) or any(
        not isinstance(event, str) or event not in EVENTS for event in events
    ):
        raise ValueError("Choose one or more notification events.")
    return json.dumps(list(dict.fromkeys(events)))


def update(db, account, data):
    action = data.get("action")
    if action == "create":
        secret = data.get("url")
        destination(secret)
        count = db.execute("SELECT COUNT(*) FROM notification_webhooks WHERE account_id=?",
                           (account["id"],)).fetchone()[0]
        if count >= 3:
            raise sharing.EditConflict("Remove a webhook before adding another.")
        db.execute("INSERT INTO notification_webhooks(account_id,url_secret,events) VALUES (?,?,?)",
                   (account["id"], secret, chosen_events(data)))
    elif action in ("edit", "remove", "test"):
        webhook_id = findings.positive_id(data.get("id"))
        revision = findings.positive_id(data.get("revision"))
        row = db.execute("SELECT * FROM notification_webhooks WHERE id=? AND account_id=?",
                         (webhook_id, account["id"])).fetchone()
        if row is None:
            raise sharing.AccessDenied
        if row["revision"] != revision:
            raise sharing.EditConflict("This webhook changed. Refresh and try again.")
        if action == "remove":
            db.execute("DELETE FROM notification_webhooks WHERE id=?", (webhook_id,))
        elif action == "test":
            now = int(time.time())
            if row["disabled"]:
                raise sharing.EditConflict("Enable the webhook before sending a test.")
            if row["last_test"] is not None and now - row["last_test"] < 30:
                raise sharing.EditConflict("Wait 30 seconds before sending another test.")
            db.execute("UPDATE notification_webhooks SET last_test=? WHERE id=?", (now, webhook_id))
            db.execute("""INSERT INTO webhook_deliveries(webhook_id,event,target_kind,target_id,due)
                          VALUES (?,'test','',0,?)""", (webhook_id, now))
        else:
            enabled = data.get("enabled", not row["disabled"])
            if type(enabled) is not bool:
                raise ValueError("Choose whether the webhook is enabled.")
            events = chosen_events(data) if "events" in data else row["events"]
            failures = 0 if enabled and row["disabled"] else row["failures"]
            db.execute("""UPDATE notification_webhooks SET events=?,disabled=?,failures=?,retry_after=CASE WHEN disabled=1 THEN 0 ELSE retry_after END,revision=revision+1
                          WHERE id=?""", (events, int(not enabled), failures, webhook_id))
            if not enabled:
                db.execute("DELETE FROM webhook_deliveries WHERE webhook_id=?", (webhook_id,))
    else:
        raise ValueError("Choose create, edit, remove, or test.")
    return read(db, account)


def enqueue(db, account_id, event, kind, target_id, *, due=None):
    if account_id is None:
        return
    for row in db.execute("SELECT id,events FROM notification_webhooks WHERE account_id=? AND disabled=0",
                          (account_id,)).fetchall():
        if event in json.loads(row["events"]):
            db.execute("""INSERT INTO webhook_deliveries(webhook_id,event,target_kind,target_id,due)
                          VALUES (?,?,?,?,?)""",
                       (row["id"], event, kind, target_id, due if due is not None else int(time.time())))


def visible_path(db, viewer, event, target_kind, item_id):
    from . import agent_goals, direction_requests, mentions, projects, reviews

    if event == "test":
        return "/"
    if event == "mention":
        return next((item["url"] for item in mentions.mention_items(db, viewer, target=(target_kind, item_id))), None)
    if event == "task_assigned":
        if db.execute("SELECT 1 FROM tasks WHERE id=? AND assignee_id=? AND deleted_at IS NULL AND status<>'closed'",
                      (item_id, viewer["id"])).fetchone():
            return f"/tasks?task={item_id}"
    elif event in ("goal_submitted", "goal_directed"):
        goal = agent_goals.scoped_rows(db, viewer, goal_id=item_id).fetchone()
        if goal and not agent_goals.summary(db, viewer, goal)["source_unavailable"]:
            return f"/agent-goals?id={item_id}"
    elif event in ("direction_requested", "direction_answered"):
        request = next(iter(direction_requests.read(db, viewer, request_id=item_id)), None)
        wanted = ("open", True) if event == "direction_requested" else ("answered", False)
        if request and (request["status"], request["for_you"]) == wanted:
            return f"/?direction={item_id}#direction-{item_id}"
    elif event == "issue_assigned":
        row = db.execute("""SELECT project_id FROM project_issues
                            WHERE id=? AND assignee_id=? AND deleted_at IS NULL AND status='open'""",
                         (item_id, viewer["id"])).fetchone()
        if row:
            projects.scope(db, viewer, row["project_id"])
            return f"/project-issues?project_id={row['project_id']}&id={item_id}"
    elif event == "review_requested":
        row = reviews.query_rows(db, "r.id=? AND r.agent_id=? AND r.status='pending'",
                                 (item_id, viewer["id"])).fetchone()
        if row:
            reviews.check_read_access(db, viewer, row, is_agent=True)
            if row["kind"] == "paper":
                return f"/papers?paper={row['target_id']}"
            if row["kind"] == "document":
                return mentions.document_link(db, row["target_id"])
            comment = db.execute("SELECT paper_id,document_id FROM comments WHERE id=?", (row["target_id"],)).fetchone()
            if comment:
                page = (f"/papers?paper={comment['paper_id']}" if comment["paper_id"] is not None
                        else mentions.document_link(db, comment["document_id"]))
                return f"{page}&comment={row['target_id']}#comment-{row['target_id']}"
    return None


def deliver_one(database, origin, *, transport=send, now=None):
    from . import library

    now = int(time.time()) if now is None else now
    lease = now + 300
    with library.connect(database) as db:
        storage.begin(db, write=True)
        row = db.execute(f"""SELECT d.*,w.url_secret,w.events,w.account_id,a.username,
                             {accounts.ROLE_SQL.format(alias='a')} AS role
                             FROM webhook_deliveries d JOIN notification_webhooks w ON w.id=d.webhook_id
                             JOIN accounts a ON a.id=w.account_id
                             WHERE d.due<=? AND d.lease_until<=? AND w.retry_after<=? AND w.disabled=0 AND a.disabled_at IS NULL
                               AND NOT EXISTS (SELECT 1 FROM webhook_deliveries active
                                   WHERE active.webhook_id=d.webhook_id AND active.lease_until>?)
                             ORDER BY d.due,d.id LIMIT 1""", (now, now, now, now)).fetchone()
        if not row:
            return False
        viewer = {"id": row["account_id"], "username": row["username"], "role": row["role"]}
        try:
            path = (visible_path(db, viewer, row["event"], row["target_kind"], row["target_id"])
                    if row["event"] == "test" or row["event"] in json.loads(row["events"]) else None)
        except (sharing.AccessDenied, LookupError, ValueError):
            path = None
        if path is None:
            db.execute("DELETE FROM webhook_deliveries WHERE id=?", (row["id"],))
            return True
        db.execute("UPDATE webhook_deliveries SET lease_until=? WHERE id=?", (lease, row["id"]))
    try:
        ok = transport(row["url_secret"], row["event"], origin + path)
    except (OSError, ValueError, http.client.HTTPException):
        ok = False
    with library.connect(database) as db:
        storage.begin(db, write=True)
        pending = db.execute("""SELECT w.failures FROM webhook_deliveries d
                                JOIN notification_webhooks w ON w.id=d.webhook_id
                                WHERE d.id=? AND d.lease_until=?""", (row["id"], lease)).fetchone()
        if pending:
            if ok:
                db.execute("DELETE FROM webhook_deliveries WHERE id=?", (row["id"],))
                db.execute("UPDATE notification_webhooks SET failures=0,retry_after=0,last_delivery=? WHERE id=?",
                           (now, row["webhook_id"]))
            else:
                failures = pending["failures"] + 1
                disabled = failures >= MAX_FAILURES
                retry_at = now + 30 * 2 ** (failures - 1)
                db.execute("""UPDATE notification_webhooks SET failures=?,disabled=?,retry_after=?,revision=revision+?
                              WHERE id=?""", (failures, int(disabled), retry_at, int(disabled), row["webhook_id"]))
                if disabled:
                    db.execute("DELETE FROM webhook_deliveries WHERE webhook_id=?", (row["webhook_id"],))
                else:
                    db.execute("UPDATE webhook_deliveries SET due=?,lease_until=0 WHERE id=?",
                               (retry_at, row["id"]))
    return True


def run(database, origin, stop):
    while not stop.is_set():
        try:
            if deliver_one(database, origin):
                continue
        except storage.ERRORS as error:
            LOG.warning("Webhook queue database operation failed (%s)", type(error).__name__)
        stop.wait(5)

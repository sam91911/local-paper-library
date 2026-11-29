"""Local accounts and expiring browser sessions."""

import base64
import hashlib
import hmac
import re
import secrets
import time
from http.cookies import CookieError, SimpleCookie

from . import database as storage

COOKIE = "paper_session"
ROLES = ("user", "member", "local", "cloud")
ROLE_SQL = """CASE WHEN {alias}.role = 'user' THEN
    CASE WHEN {alias}.trusted=1 THEN 'user' ELSE 'member' END ELSE {alias}.ai_location END"""
SESSION_SECONDS = 7 * 24 * 60 * 60
HUMAN_INVITE_SECONDS = 24 * 60 * 60
MAX_AVATAR_BYTES = 350_000
AI_SESSION_PREFIX = "pl_ai_"
TOKEN_PATTERN = r"[A-Za-z0-9_-]{43}"

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash BLOB NOT NULL,
    salt BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash BLOB PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS human_invites (
    token_hash BLOB PRIMARY KEY, email TEXT NOT NULL COLLATE NOCASE, expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS application_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER NOT NULL REFERENCES accounts(id),
    label TEXT NOT NULL, token_hash BLOB NOT NULL UNIQUE,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS comment_authors (
    comment_id INTEGER PRIMARY KEY REFERENCES comments(id) ON DELETE CASCADE,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    kind TEXT NOT NULL CHECK (kind IN ('user', 'ai'))
);
"""


class SignInRequired(Exception):
    pass


class CommentAccessDenied(Exception):
    pass


def password_hash(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=32768, r=8, p=3,
                          maxmem=64 * 1024 * 1024)


def token_hash(token):
    return hashlib.sha256(token.encode("ascii")).digest()


def valid_token(value):
    return isinstance(value, str) and re.fullmatch(TOKEN_PATTERN, value) is not None


def read_token(header):
    cookie = SimpleCookie()
    try:
        cookie.load(header or "")
    except CookieError:
        return None
    token = cookie.get(COOKIE)
    if token and valid_token(token.value):
        return token.value
    return None


def initialize(db):
    columns = {row["name"] for row in db.execute("PRAGMA table_info(accounts)")}
    for name, declaration in (
        ("role", "TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'ai'))"),
        ("ai_location", "TEXT NOT NULL DEFAULT 'cloud' CHECK (ai_location IN ('local', 'cloud'))"),
        ("display_name", "TEXT NOT NULL DEFAULT ''"),
        ("email", "TEXT COLLATE NOCASE"),
        ("avatar", "BLOB"),
        ("trusted", "INTEGER NOT NULL DEFAULT 1 CHECK (trusted IN (0,1))"),
        ("disabled_at", "INTEGER"),
        ("last_heartbeat", "INTEGER"),
    ):
        if name not in columns:
            db.execute(f"ALTER TABLE accounts ADD COLUMN {name} {declaration}")
    db.execute("DROP INDEX IF EXISTS accounts_email")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS trusted_account_email ON accounts(email) WHERE trusted=1")
    invite_columns = {row["name"] for row in db.execute("PRAGMA table_info(human_invites)")}
    if "invite_id" not in invite_columns:
        db.execute("ALTER TABLE human_invites ADD COLUMN invite_id TEXT")
        db.execute("ALTER TABLE human_invites ADD COLUMN issuer_id INTEGER REFERENCES accounts(id)")
    if "role" not in invite_columns:
        db.execute("ALTER TABLE human_invites ADD COLUMN role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('member','user'))")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS human_invites_identity ON human_invites(invite_id)")
    db.execute("CREATE INDEX IF NOT EXISTS human_invites_issuer ON human_invites(issuer_id,expires)")


def current_account(db, token, *, application_key=False, ai_session=False):
    if token is None:
        return None
    join = ("JOIN application_keys s ON a.id=s.account_id WHERE s.token_hash=?"
            if application_key else "JOIN sessions s ON a.id=s.account_id WHERE s.token_hash=? AND s.expires>?")
    if ai_session:
        join += " AND a.role='ai'"
    params = (token_hash(token),) if application_key else (token_hash(token), int(time.time()))
    row = db.execute(
        f"SELECT a.id, a.username, a.display_name, a.email, {ROLE_SQL.format(alias='a')} AS role, "
        f"EXISTS(SELECT 1 FROM google_identities i WHERE i.account_id=a.id) AS google_only, "
        f"EXISTS(SELECT 1 FROM human_public_keys k WHERE k.account_id=a.id) AS has_private_key, "
        f"length(a.password_hash)=0 AS key_only "
        f"FROM accounts a {join} AND a.disabled_at IS NULL", params,
    ).fetchone()
    if row is None:
        return None
    return {**dict(row), "has_private_key": bool(row["has_private_key"]), "key_only": bool(row["key_only"])}


def email_address(email):
    email = email.strip().lower() if isinstance(email, str) else ""
    if (len(email) > 254 or any(ord(char) < 32 for char in email)
            or not re.fullmatch(r"[^\s@]+@[^\s@.]+(?:\.[^\s@.]+)+", email)):
        raise ValueError("Enter a valid email address.")
    return email


def person_name(name):
    name = name.strip() if isinstance(name, str) else ""
    if not 1 <= len(name) <= 120 or any(ord(char) < 32 for char in name):
        raise ValueError("Enter a name of up to 120 characters.")
    return name


def update_profile(db, account, data):
    if not data or data.keys() - {"display_name", "email", "avatar"}:
        raise ValueError("Choose the profile fields to update.")
    name = data.get("display_name", account["display_name"])
    name = "" if isinstance(name, str) and not name.strip() else person_name(name)
    email = data.get("email", account["email"])
    email = None if email is None or (isinstance(email, str) and not email.strip()) else email_address(email)
    if "avatar" in data:
        avatar = data["avatar"]
        if avatar is not None:
            if not isinstance(avatar, str) or len(avatar) > 4 * ((MAX_AVATAR_BYTES + 2) // 3):
                raise ValueError("Choose a PNG avatar of up to 350 KB.")
            try:
                avatar = base64.b64decode(avatar, validate=True)
            except ValueError:
                raise ValueError("Choose a valid PNG avatar.") from None
            if (not 45 <= len(avatar) <= MAX_AVATAR_BYTES
                    or not avatar.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
                    or not avatar.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
                    or any(not 1 <= int.from_bytes(avatar[offset:offset + 4], "big") <= 256 for offset in (16, 20))):
                raise ValueError("Choose a PNG avatar up to 256 × 256 pixels and 350 KB.")
        db.execute("UPDATE accounts SET avatar=? WHERE id=?", (avatar, account["id"]))
    db.execute("UPDATE accounts SET display_name=?,email=? WHERE id=?", (name, email, account["id"]))


def create_invite(db, email, *, issuer_id=None, role="user"):
    email = email_address(email)
    if role not in ("member", "user"):
        raise ValueError("Choose Member or Trusted human access.")
    now = int(time.time())
    if issuer_id is not None and db.execute(
        "SELECT 1 FROM human_invites WHERE email=? AND expires>? AND issuer_id IS DISTINCT FROM ?",
        (email, now, issuer_id),
    ).fetchone():
        raise ValueError("An invitation for this email address is already pending.")
    token, invite_id = secrets.token_urlsafe(32), secrets.token_hex(16)
    db.execute("DELETE FROM human_invites WHERE expires<=? OR email=?", (now, email))
    db.execute(
        "INSERT INTO human_invites(token_hash,email,expires,invite_id,issuer_id,role) VALUES (?,?,?,?,?,?)",
        (token_hash(token), email, now + HUMAN_INVITE_SECONDS, invite_id, issuer_id, role),
    )
    return token, invite_id


def invite_url(origin, token):
    return f"{origin}/account#invite={token}"


def pending_invites(db, issuer_id):
    return [dict(row) for row in db.execute(
        "SELECT invite_id,email,expires,role FROM human_invites WHERE issuer_id=? AND expires>? "
        "ORDER BY expires DESC, email", (issuer_id, int(time.time())),
    )]


def revoke_invite(db, issuer_id, invite_id):
    if not isinstance(invite_id, str) or not re.fullmatch(r"[a-f0-9]{32}", invite_id):
        raise ValueError("Choose a pending invitation.")
    if not db.execute("DELETE FROM human_invites WHERE issuer_id=? AND invite_id=? AND expires>?",
                      (issuer_id, invite_id, int(time.time()))).rowcount:
        raise LookupError("Human invitation unavailable.")


def register_human(db, data, *, key_only=False, invite_only=False):
    email = email_address(data.get("email"))
    token = data.get("invite") or ""
    role = "member"
    if invite_only and not token:
        raise ValueError("An invitation is required to join this workspace.")
    if token:
        message = "Enter a valid invitation for this email address."
        if not valid_token(token):
            raise ValueError(message)
        used = db.execute(
            "DELETE FROM human_invites WHERE token_hash=? AND email=? AND expires>? RETURNING role",
            (token_hash(token), email, int(time.time())),
        ).fetchone()
        if not used:
            raise ValueError(message)
        role = used["role"]
    try:
        return create_account(db, data.get("username"), data.get("password"), role,
                              display_name=person_name(data.get("display_name")), email=email,
                              key_only=key_only)
    except storage.INTEGRITY_ERRORS as error:
        raise ValueError("That username or email address is already in use.") from error


def create_key(db, account_id, label):
    if not isinstance(label, str) or not 1 <= len(label.strip()) <= 100:
        raise ValueError("Enter a label of up to 100 characters.")
    token = "pl_" + secrets.token_urlsafe(32)
    db.execute("INSERT INTO application_keys(account_id,label,token_hash) VALUES (?,?,?)",
               (account_id, label.strip(), token_hash(token)))
    return token


def list_keys(db, account_id):
    return [dict(row) for row in db.execute(
        "SELECT id,label,created FROM application_keys WHERE account_id=? ORDER BY id", (account_id,),
    )]


def revoke_key(db, account_id, key_id):
    if type(key_id) is not int or not db.execute(
        "DELETE FROM application_keys WHERE id=? AND account_id=?", (key_id, account_id),
    ).rowcount:
        raise ValueError("Application key not found.")


def sign_out(db, token):
    if token:
        db.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))


def validate_password(password):
    if not isinstance(password, str) or not 12 <= len(password) <= 256:
        raise ValueError("Use a password of 12–256 characters.")


def identity(username):
    username = username.strip() if isinstance(username, str) else ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,31}", username):
        raise ValueError("Use a username of 2–32 letters, numbers, dots, underscores, or hyphens.")
    return username


def suggest_usernames(db, query, *, ai_only=False):
    query = query.strip()
    if not 2 <= len(query) <= 32 or any(ord(char) < 32 for char in query):
        return []
    pattern = query.replace("!", "!!").replace("%", "!%").replace("_", "!_") + "%"
    return [dict(row) for row in db.execute(
        "SELECT username,display_name FROM accounts "
        "WHERE disabled_at IS NULL AND (?=0 OR role='ai') "
        "AND (LOWER(username) LIKE LOWER(?) ESCAPE '!' OR LOWER(display_name) LIKE LOWER(?) ESCAPE '!') "
        "ORDER BY (LOWER(username) LIKE LOWER(?) ESCAPE '!') DESC,username LIMIT 8",
        (int(ai_only), pattern, pattern, pattern),
    )]


def role_fields(role):
    if role not in ROLES:
        raise ValueError("Choose user, member, local, or cloud.")
    return ("user" if role in ("user", "member") else "ai", "local" if role == "local" else "cloud")


def create_account(db, username, password, role, *, display_name="", email=None, trusted=True, key_only=False):
    username = identity(username)
    salt = secrets.token_bytes(16)
    digest = b""
    if not key_only:
        validate_password(password)
        digest = password_hash(password, salt)
    return db.execute(
        "INSERT INTO accounts(username,password_hash,salt,role,ai_location,display_name,email,trusted) "
        "VALUES (?,?,?,?,?,?,?,?) RETURNING id",
        (username, digest, salt, *role_fields(role), display_name, email, int(trusted and role != "member")),
    ).fetchone()[0]


def set_role(db, username, role):
    row = db.execute("UPDATE accounts SET role=?,ai_location=?,trusted=?,last_heartbeat=NULL "
                     "WHERE username=? AND disabled_at IS NULL RETURNING id",
                     (*role_fields(role), int(role != "member"), identity(username))).fetchone()
    if row is None:
        raise ValueError("Account not found.")
    other_keys = "ai_public_keys" if role in ("user", "member") else "human_public_keys"
    for table in ("sessions", "application_keys", other_keys):
        db.execute(f"DELETE FROM {table} WHERE account_id=?", (row["id"],))
    if role not in ("user", "member"):
        db.execute("DELETE FROM project_ssh_keys WHERE account_id=?", (row["id"],))
        db.execute("DELETE FROM passkeys WHERE account_id=?", (row["id"],))
    if role != "user":
        db.execute("DELETE FROM human_invites WHERE issuer_id=?", (row["id"],))


def revoke_human(db, username):
    now = int(time.time())
    row = db.execute(
        "UPDATE accounts SET disabled_at=COALESCE(disabled_at,?) WHERE username=? AND role='user' RETURNING id",
        (now, identity(username)),
    ).fetchone()
    if not row:
        raise ValueError("Human account not found.")
    account_id = row["id"]
    for table in ("sessions", "application_keys"):
        db.execute(f"DELETE FROM {table} WHERE account_id=?", (account_id,))
    db.execute("DELETE FROM human_invites WHERE issuer_id=?", (account_id,))
    db.execute("UPDATE ai_invites SET canceled_at=? WHERE issuer_id=? AND used_at IS NULL AND canceled_at IS NULL",
               (now, account_id))


def authenticate(db, username, password):
    validate_password(password)
    row = db.execute(
        f"SELECT a.*, {ROLE_SQL.format(alias='a')} AS effective_role FROM accounts a WHERE username=? AND disabled_at IS NULL",
        (identity(username),),
    ).fetchone()
    digest = password_hash(password, row["salt"] if row else bytes(16))
    if not row or not hmac.compare_digest(digest, row["password_hash"]):
        raise ValueError("Incorrect username or password.")
    return {"id": row["id"], "username": row["username"], "role": row["effective_role"],
            "display_name": row["display_name"], "email": row["email"]}


def change_password(db, account, current_password, new_password):
    authenticate(db, account["username"], current_password)
    validate_password(new_password)
    salt = secrets.token_bytes(16)
    db.execute("UPDATE accounts SET password_hash=?,salt=? WHERE id=?",
               (password_hash(new_password, salt), salt, account["id"]))
    for table in ("sessions", "application_keys"):
        db.execute(f"DELETE FROM {table} WHERE account_id=?", (account["id"],))


def sign_in(db, username, password, *, old_token):
    account = authenticate(db, username, password)
    return account, start_session(db, account["id"], old_token)


def start_session(db, account_id, old_token, *, prefix="", expires_in=SESSION_SECONDS):
    token = prefix + secrets.token_urlsafe(32)
    now = int(time.time())
    sign_out(db, old_token)
    db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
    db.execute("INSERT INTO sessions VALUES (?,?,?)",
               (token_hash(token), account_id, now + expires_in))
    return token

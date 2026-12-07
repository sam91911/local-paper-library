#!/usr/bin/env python3
"""Serve the paper library on localhost or import an existing metrics CSV."""

import argparse
import csv
import getpass
import hashlib
import io
import json
import logging
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv6Address
from pathlib import Path
from threading import Event, Thread
from time import perf_counter
from urllib.parse import parse_qs, quote, unquote, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import database as storage
from . import git_repos, git_tokens, library_search, mentions, project_browser, project_cache, projects, supervisor, tags
from . import passkeys
from . import agent_schedules, compute_tasks, direction_requests, webhooks
from . import account_routes, accounts, activity, admin_console, agent_goals, ai_accounts, client_distribution, comment_routes, crossref, document_context, document_routes, experiment_routes, experiments, findings, git_ssh, goals, google_signin, human_keys, library, metadata_sync, openapi, paper_routes, pdf, reviews, sharing, skill_code, skill_worker, skills, tasks, tools_catalog
from .pdf import import_pdf, spreadsheet_text

WEB_ROOT = Path(__file__).resolve().with_name("web")
PAGE = ("index.html", "text/html; charset=utf-8")
ASSETS = {
    "/": ("home.html", "text/html; charset=utf-8"),
    "/compare": PAGE,
    "/assets/home.js": ("home.js", "text/javascript; charset=utf-8"),
    "/papers": PAGE,
    "/public-library": ("public-library.html", "text/html; charset=utf-8"),
    "/assets/public-library.js": ("public-library.js", "text/javascript; charset=utf-8"),
    "/account": PAGE,
    "/documents": PAGE,
    "/news": PAGE,
    "/discussions": PAGE,
    "/logs": ("logs.html", "text/html; charset=utf-8"),
    "/assets/logs.js": ("logs.js", "text/javascript; charset=utf-8"),
    "/project-issues": ("project-issues.html", "text/html; charset=utf-8"),
    "/assets/project-issues.js": ("project-issues.js", "text/javascript; charset=utf-8"),
    "/tasks": ("tasks.html", "text/html; charset=utf-8"),
    "/assets/tasks.js": ("tasks.js", "text/javascript; charset=utf-8"),
    "/agent-goals": ("agent-goals.html", "text/html; charset=utf-8"),
    "/assets/agent-goals.js": ("agent-goals.js", "text/javascript; charset=utf-8"),
    "/skills": ("skills.html", "text/html; charset=utf-8"),
    "/assets/skills.js": ("skills.js", "text/javascript; charset=utf-8"),
    "/physical-experiments": ("physical-experiments.html", "text/html; charset=utf-8"),
    "/assets/physical-experiments.js": ("physical-experiments.js", "text/javascript; charset=utf-8"),
    "/projects": ("projects.html", "text/html; charset=utf-8"),
    "/assets/markdown.js": ("markdown.js", "text/javascript; charset=utf-8"),
    "/assets/projects.js": ("projects.js", "text/javascript; charset=utf-8"),
    "/experiments": ("experiments.html", "text/html; charset=utf-8"),
    "/assets/experiments.js": ("experiments.js", "text/javascript; charset=utf-8"),
    "/assets/findings.js": ("findings.js", "text/javascript; charset=utf-8"),
    "/assets/goals.js": ("goals.js", "text/javascript; charset=utf-8"),
    "/assets/mentions.js": ("mentions.js", "text/javascript; charset=utf-8"),
    "/assets/workspace-nav.js": ("workspace-nav.js", "text/javascript; charset=utf-8"),
    "/assets/workspace-search.js": ("workspace-search.js", "text/javascript; charset=utf-8"),
    "/assets/api.js": ("api.js", "text/javascript; charset=utf-8"),
    "/assets/human-keys.js": ("human-keys.js", "text/javascript; charset=utf-8"),
    "/assets/webhooks.js": ("webhooks.js", "text/javascript; charset=utf-8"),
    "/assets/passkeys.js": ("passkeys.js", "text/javascript; charset=utf-8"),
    "/assets/documents.js": ("documents.js", "text/javascript; charset=utf-8"),
    "/assets/boot.js": ("boot.js", "text/javascript; charset=utf-8"),
    "/assets/library.js": ("library.js", "text/javascript; charset=utf-8"),
    "/assets/metrics.js": ("metrics.js", "text/javascript; charset=utf-8"),
    "/assets/style.css": ("style.css", "text/css; charset=utf-8"),
    "/assets/prompts/registration.md": ("prompts/registration.md", "text/plain; charset=utf-8"),
    "/assets/prompts/agent-check.md": ("prompts/agent-check.md", "text/plain; charset=utf-8"),
    "/assets/prompts/options.json": ("prompts/options.json", "application/json; charset=utf-8"),
}
MAX_PDF_BYTES = 50 * 1024 * 1024
LOG = logging.getLogger(__name__)
MEASURED_ROUTES = frozenset({
    "/api/health", "/api/paper-catalog", "/api/paper-detail", "/api/papers",
    "/api/experiments", "/api/experiment-detail", "/api/research-upload", "/api/run-reproductions",
    "/api/agent-goals", "/api/ai/heartbeat", "/api/reviews", "/api/unseen",
})


def lookup_stored_paper(paper):
    title = paper["title"].strip() or Path(paper["path"]).stem.replace("_", " ").strip()
    if paper["doi"].strip():
        try:
            matches = crossref.lookup("doi", paper["doi"])
        except ValueError:
            matches = []
        if matches:
            return matches
    return crossref.lookup("title", title[:500])


def public_url(value):
    url = urlsplit(value)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.path not in ("", "/") or "?" in value or "#" in value
            or not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::[0-9]+)?", url.netloc)
            or url.port == 0):
        raise ValueError("Set the public URL to an HTTPS origin such as https://papers.example.org.")
    host = f"[{IPv6Address(url.hostname).compressed}]" if url.netloc.startswith("[") else url.hostname.lower()
    port = f":{url.port}" if url.port not in (None, 443) else ""
    return f"https://{host}{port}"


def git_ssh_origin(value):
    if not value:
        return None
    if not re.fullmatch(r"ssh://[A-Za-z_][A-Za-z0-9_.-]*@(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:]+\])(?::[0-9]+)?/?", value):
        raise ValueError("Set PAPER_GIT_SSH_ORIGIN to an origin such as ssh://paper-library@papers.example.org:2222.")
    if urlsplit(value).port == 0:
        raise ValueError("The Git SSH port must be between 1 and 65535.")
    return value.rstrip("/")


def configured_git_ssh_origin(external_url, database, storage_limit):
    origin = git_ssh_origin(os.getenv("PAPER_GIT_SSH_ORIGIN"))
    runtime_config = os.getenv("PAPER_GIT_SSH_RUNTIME_CONFIG")
    if runtime_config:
        git_ssh.write_runtime_settings(Path(runtime_config), database, storage_limit)
        if not origin:
            host = urlsplit(external_url).hostname if external_url else "localhost"
            if ":" in host:
                host = f"[{host}]"
            origin = f"ssh://paper-library@{host}:2222"
    return origin


class Handler(BaseHTTPRequestHandler):
    def project_response(self, result):
        project = result.get("project")
        origin = getattr(self.server, "git_ssh_origin", None)
        if project is not None and origin:
            project["git_ssh_url"] = origin + project["git_path"]
        return result

    def handle_one_request(self):
        if not getattr(self.server, "request_metrics", False):
            return super().handle_one_request()
        self.command = None
        self.path = ""
        self.response_status = None
        started = perf_counter()
        finished = False
        try:
            super().handle_one_request()
            finished = True
        finally:
            if self.command is not None or self.response_status is not None:
                path = getattr(self, "path", "").partition("?")[0]
                route = path if path in MEASURED_ROUTES else "other"
                if re.fullmatch(r"/papers/[0-9]+/source\.pdf", path):
                    route = "/papers/{id}/source.pdf"
                elif match := re.fullmatch(r"/research-versions/[0-9]+/(entries|entry|file)", path):
                    route = f"/research-versions/{{id}}/{match[1]}"
                self.log_message("request_metric %s", json.dumps({
                    "method": self.command if self.command in ("GET", "POST", "HEAD") else "other",
                    "route": route,
                    "status": self.response_status,
                    "duration_ms": round((perf_counter() - started) * 1000, 3),
                    "completed": finished and self.response_status is not None,
                }))

    def send_data(self, status, data, content_type="application/json; charset=utf-8", *, filename=None, pdf_download=None,
                  cookie=None, public_cors=False, remote_catalog=False, time_zone=None, stream_size=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        if pdf_download:
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(pdf_download, safe='')}")
        if cookie is not None:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(data) if stream_size is None else stream_size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if time_zone is not None:
            self.send_header("Time-Zone", time_zone)
        if public_cors:
            self.send_header("Access-Control-Allow-Origin", "*")
        if content_type == "application/pdf":
            policy = "frame-ancestors 'self'"
        else:
            connections = "'self' https:" if remote_catalog else "'self'"
            policy = ("default-src 'none'; script-src 'self'; style-src 'self'; "
                      f"connect-src {connections}; img-src 'self'; frame-src 'self'; frame-ancestors 'none'")
        self.send_header("Content-Security-Policy", policy)
        self.end_headers()
        if stream_size is None:
            self.wfile.write(data)
        else:
            shutil.copyfileobj(data, self.wfile, length=64 * 1024)

    def read_project_download(self, url, *, archive):
        try:
            params = parse_qs(url.query, keep_blank_values=True)
            project_id = skills.query_id(params.get("id", [""])[0])
            revision = {"branch": params.get("branch", [""])[0],
                        "commit": params.get("commit", [None])[0]}
            with ExitStack() as downloads:
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    account = self.require_account(db)
                    if archive:
                        stream, size, name = downloads.enter_context(
                            project_browser.source_archive(db, account, project_id, **revision))
                        response = (stream, "application/gzip")
                    else:
                        raw, media_type, name = project_browser.read_raw(
                            db, account, project_id, path=params.get("path", [""])[0], **revision)
                        response, size = (raw, media_type), None
                self.send_data(200, *response, filename=name, stream_size=size)
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to browse a project."})
        except (sharing.AccessDenied, LookupError):
            self.send_json(404, {"error": "Project, commit, or path unavailable."})
        except project_browser.DownloadLimit as error:
            self.send_json(413, {"error": str(error)})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except (BrokenPipeError, ConnectionResetError):
            return
        except storage.ERRORS + (OSError, RuntimeError, subprocess.SubprocessError):
            self.send_json(503, {"error": "Could not read the Git repository."})

    def send_json(self, status, data, *, cookie=None):
        requested = self.headers.get("Time-Zone", "")
        time_zone = None
        if re.fullmatch(r"[A-Za-z0-9_+/-]{1,100}", requested):
            try:
                time_zone = ZoneInfo(requested).key
            except (ValueError, ZoneInfoNotFoundError):
                pass
        separators = (",", ":") if self.path.startswith("/api/") else None
        self.send_data(status, json.dumps(data, separators=separators).encode("utf-8"),
                       cookie=cookie, time_zone=time_zone)

    def session_token(self):
        return accounts.read_token(self.headers.get("Cookie"))

    def current_account(self, db):
        authorization = self.headers.get("Authorization")
        if authorization is None:
            return accounts.current_account(db, self.session_token())
        match = re.fullmatch(r"(?i:Bearer) ((pl_ai_|pl_)[A-Za-z0-9_-]{43})", authorization)
        if not match:
            return None
        if match[2] == accounts.AI_SESSION_PREFIX:
            return accounts.current_account(db, match[1], ai_session=True)
        return accounts.current_account(db, match[1], application_key=True)

    def require_browser_account(self, db):
        if self.headers.get("Authorization") is not None:
            raise accounts.SignInRequired
        return self.require_account(db)

    def require_account(self, db):
        account = self.current_account(db)
        if account is None:
            raise accounts.SignInRequired
        return account

    def require_human(self, db):
        account = self.require_account(db)
        if account["role"] != "user":
            raise sharing.AccessDenied
        return account

    def human_invitation_issuer(self, db):
        account = self.require_browser_account(db)
        if account["role"] != "user":
            raise sharing.AccessDenied
        return account["id"]

    def request_origin(self):
        host = (self.headers.get("Host") or "").lower()
        public = getattr(self.server, "public_url", None)
        if public:
            configured = urlsplit(public)
            if host == configured.netloc or (configured.port is None and host == configured.netloc + ":443"):
                return public
            if getattr(self.server, "invite_only", False):
                return None
        if host in {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}:
            return f"http://{host.removesuffix(':80')}"
        if self.server.server_port == 80 and host in {"127.0.0.1", "localhost"}:
            return f"http://{host}"
        return None

    def origin_allowed(self):
        origin = self.request_origin()
        return origin is not None and self.headers.get("Origin") in (None, origin)

    def session_cookie(self, token):
        max_age = accounts.SESSION_SECONDS if token else 0
        secure = "; Secure" if self.request_origin().startswith("https://") else ""
        return f"{accounts.COOKIE}={token}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Strict{secure}"

    def log_request(self, code="-", size="-"):
        self.response_status = int(code) if str(code).isdigit() else None
        path = getattr(self, "path", "")
        if path.startswith(ai_accounts.REGISTRATION_PREFIX):
            self.log_message('"%s %s[redacted]" %s %s', self.command, ai_accounts.REGISTRATION_PREFIX, code, size)
        elif urlsplit(path).path == "/auth/google/callback":
            self.log_message('"%s /auth/google/callback" %s %s', self.command, str(code), str(size))
        else:
            super().log_request(code, size)

    def google_available(self):
        config = self.server.google_config
        return config is not None and config[2] == f"{self.request_origin()}/auth/google/callback"

    def redirect(self, target, cookie=None):
        self.send_response(303)
        self.send_header("Location", target)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def google_login(self, url):
        if not self.google_available():
            self.send_json(404, {"error": "Google sign-in is unavailable."})
            return
        config = self.server.google_config
        if url.path == "/auth/google":
            with library.connect(self.server.database) as db:
                redirect, state = google_signin.begin(db, config)
            secure = "; Secure" if self.request_origin().startswith("https://") else ""
            self.redirect(redirect, f"{google_signin.COOKIE}={state}; Path=/auth/google; "
                          f"HttpOnly; SameSite=Lax; Max-Age={google_signin.TTL}{secure}")
            return
        try:
            params = parse_qs(url.query)
            code, = params["code"]
            state, = params["state"]
            with library.connect(self.server.database) as db:
                flow = google_signin.consume(db, self.headers.get("Cookie"), state)
            claims = google_signin.verify(config, code, flow)
            with library.connect(self.server.database) as db:
                storage.begin(db, write=True)
                account_id = google_signin.account(db, claims, invite_only=getattr(self.server, "invite_only", False))
                token = accounts.start_session(db, account_id, self.session_token())
        except storage.ERRORS + (KeyError, ValueError, OSError):
            self.redirect("/account?google=failed")
        else:
            self.redirect("/account", self.session_cookie(token))

    @staticmethod
    def validate_required_query(route, params):
        for parameter in openapi.PATHS[route]["get"].get("parameters", ()):
            name = parameter["name"]
            if parameter["in"] == "query" and parameter.get("required") and not params.get(name, [""])[0]:
                raise ValueError(f"{name} is required.")

    def do_GET(self):
        if not self.origin_allowed():
            self.send_json(403, {"error": "Library origin required"})
            return
        url = urlsplit(self.path)
        route = url.path
        if match := git_repos.ROUTE.fullmatch(route):
            git_repos.serve(self, url, match)
        elif route in ("/auth/google", "/auth/google/callback"):
            self.google_login(url)
        elif route == "/api/health":
            self.read_health()
        elif route == "/api/search":
            self.read_search(url)
        elif route == "/api/openapi.json":
            params = parse_qs(url.query, keep_blank_values=True)
            index = params.get("index", ["0"])
            compact = params.get("compact", ["0"])
            if index not in (["0"], ["1"]) or (index == ["1"] and "path" in params):
                self.send_json(400, {"error": "Use index=1 or one or more path filters."})
            elif compact not in (["0"], ["1"]) or (compact == ["1"] and "path" not in params):
                self.send_json(400, {"error": "Use compact=1 with one or more path filters."})
            elif index == ["1"]:
                self.send_json(200, openapi.index())
            else:
                try:
                    spec = openapi.document(self.server.server_port, getattr(self.server, "public_url", None),
                                            paths=params.get("path", ()), compact=compact == ["1"])
                except LookupError:
                    self.send_json(404, {"error": "OpenAPI path unavailable. See /api/openapi.json?index=1."})
                else:
                    self.send_json(200, spec)
        elif route == client_distribution.DOWNLOAD_ROUTE:
            self.download_client()
        elif route == "/api/human-invitations":
            self.read_human_invitations()
        elif route == "/api/ai/invitations":
            self.read_ai_invitations(url)
        elif route == "/api/webhooks":
            try:
                with library.connect(self.server.database) as db:
                    data = webhooks.read(db, self.require_account(db))
                self.send_json(200, data)
            except accounts.SignInRequired:
                self.send_json(401, {"error": "Sign in to continue."})
            except storage.ERRORS:
                self.send_json(500, {"error": "Could not read notification webhooks."})
        elif route == "/api/direction-requests":
            self.read_direction_requests(url)
        elif route == "/api/unseen":
            self.read_unseen(url)
        elif route == "/api/agent-goals":
            self.read_agent_goals(url)
        elif route in ("/api/project-raw", "/api/project-archive"):
            self.read_project_download(url, archive=route == "/api/project-archive")
        elif route in ("/api/project-browser", "/api/project-branches", "/api/project-diff", "/api/project-image", "/api/project-search"):
            try:
                params = parse_qs(url.query, keep_blank_values=True)
                self.validate_required_query(route, params)
                project_id = skills.query_id(params["id"][0])
                offset = params.get("offset", ["0"])[0]
                if not re.fullmatch(r"[0-9]{1,9}", offset):
                    raise ValueError("Choose a valid history offset.")
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    account = self.require_account(db)
                    if route == "/api/project-branches":
                        result = project_browser.compare_branches(db, account, project_id,
                                                                 base=params.get("base", [""])[0])
                    elif route == "/api/project-diff":
                        result = project_browser.read_diff(
                            db, account, project_id, branch=params.get("branch", [""])[0],
                            commit=params.get("commit", [None])[0], base=params.get("base", [None])[0],
                        )
                    elif route == "/api/project-search":
                        case = params.get("ignore_case", ["false"])[0]
                        if case not in ("true", "false"):
                            raise ValueError("Choose true or false for ignore_case.")
                        result = project_browser.search(
                            db, account, project_id, branch=params.get("branch", [""])[0],
                            commit=params.get("commit", [None])[0], query=params.get("q", [""])[0],
                            path=params.get("path", [""])[0], ignore_case=case == "true",
                        )
                    elif route == "/api/project-image":
                        media_type, image = project_browser.read_image(
                            db, account, project_id, branch=params.get("branch", [""])[0],
                            commit=params.get("commit", [None])[0], path=params.get("path", [""])[0],
                        )
                    else:
                        line = params.get("line", [None])[0]
                        if line is not None and not re.fullmatch(r"[1-9][0-9]{0,8}", line):
                            raise ValueError("Choose a valid source line.")
                        blame = params.get("blame", ["false"])[0]
                        if blame not in ("true", "false"):
                            raise ValueError("Choose true or false for blame.")
                        if blame == "true" and (not params.get("commit", [""])[0] or not params.get("path", [""])[0]):
                            raise ValueError("Choose a pinned file for blame.")
                        history = params.get("history", ["1"])
                        if history not in (["0"], ["1"]):
                            raise ValueError("Choose 0 or 1 for history.")
                        bounds = {}
                        for name in ("start", "end"):
                            if name in params:
                                value, *duplicates = params[name]
                                if duplicates or not re.fullmatch(r"[1-9][0-9]{0,8}", value):
                                    raise ValueError("Choose valid source line bounds.")
                                bounds[name] = int(value)
                        if bounds and (line or blame == "true"):
                            raise ValueError("Use a line range without line or blame.")
                        if bounds.get("end", 1_000_000_000) < bounds.get("start", 1):
                            raise ValueError("The final line must be at or after the starting line.")
                        result = project_browser.read(
                            db, account, project_id, branch=params.get("branch", [""])[0],
                            path=params.get("path", [""])[0], commit=params.get("commit", [None])[0], offset=int(offset),
                            line=int(line) if line else None, blame=blame == "true", history=history == ["1"], **bounds,
                        )
                if route == "/api/project-image":
                    self.send_data(200, image, media_type)
                else:
                    self.send_json(200, result)
            except accounts.SignInRequired:
                self.send_json(401, {"error": "Sign in to browse a project."})
            except (sharing.AccessDenied, LookupError):
                self.send_json(404, {"error": "Project, commit, or path unavailable."})
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
            except storage.ERRORS + (OSError, RuntimeError, subprocess.SubprocessError):
                self.send_json(503, {"error": "Could not read the Git repository."})
        elif route in ("/api/projects", "/api/physical-proposals", "/api/git-tokens"):
            try:
                params = parse_qs(url.query, keep_blank_values=True)
                item_id = skills.query_id(params["id"][0]) if "id" in params else None
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    account = self.require_account(db)
                    if route == "/api/git-tokens":
                        result = git_tokens.list_tokens(db, account)
                    elif route == "/api/physical-proposals":
                        result = projects.proposals(db, account, proposal_id=item_id)
                    elif item_id is None:
                        result = projects.list_projects(db, account)
                    else:
                        result = self.project_response(projects.detail(db, account, item_id))
                self.send_json(200, result)
            except accounts.SignInRequired:
                self.send_json(401, {"error": "Sign in to continue."})
            except (sharing.AccessDenied, LookupError):
                self.send_json(404, {"error": "Project unavailable." if route == "/api/projects" else "Resource unavailable."})
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
            except storage.ERRORS:
                self.send_json(500, {"error": "Could not read this resource."})
        elif route == "/api/agent-schedules":
            try:
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    result = agent_schedules.dashboard(db, self.require_human(db))
                self.send_json(200, result)
            except accounts.SignInRequired:
                self.send_json(401, {"error": "Sign in to view agent schedules."})
            except sharing.AccessDenied:
                self.send_json(403, {"error": "Only agent operators can view schedules."})
            except storage.ERRORS:
                self.send_json(500, {"error": "Could not read agent schedules."})
        elif route == "/api/account/avatar":
            self.read_account_avatar()
        elif route in ("/api/reviews", "/api/review-agents"):
            self.read_reviews(url)
        elif route in (skill_code.BUNDLES, skill_code.RUNS):
            self.read_skill_code(url)
        elif route == "/api/skills" or route.startswith("/api/skills/"):
            self.read_skills(url)
        elif route in ASSETS:
            filename, content_type = ASSETS[route]
            payload = (WEB_ROOT / filename).read_bytes()
            if content_type.startswith("text/html"):
                shell = (WEB_ROOT / "workspace-shell.html").read_bytes()
                nav_path = f'href="{route}"'.encode()
                bar, nav = shell.split(b"<nav", 1)
                shell = bar + b"<nav" + nav.replace(nav_path, nav_path + b' aria-current="page"', 1)
                payload = payload.replace(b"<!-- workspace-shell -->", shell)
            self.send_data(200, payload, content_type, remote_catalog=route == "/public-library")
        elif route == "/api/public-papers":
            try:
                with library.connect(self.server.database) as db:
                    data = paper_routes.public_catalog(db, url.query)
                self.send_data(200, json.dumps(data).encode("utf-8"), public_cors=True)
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
            except storage.ERRORS:
                self.send_json(503, {"error": "Public catalog unavailable."})
        elif match := re.fullmatch(r"/papers/([1-9][0-9]{0,18})/source\.pdf", route):
            self.serve_pdf(int(match[1]), download=url.query == "download=1")
        elif route == "/exports/metrics.csv":
            self.export_metrics()
        elif route in ("/api/paper-catalog", "/api/paper-detail", "/api/paper-archive", "/api/paper-comment-targets",
                       "/api/paper-metrics", "/api/metric-history"):
            try:
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    data = paper_routes.read_papers(self, db, url, self.current_account(db))
                self.send_json(200, data)
            except accounts.SignInRequired:
                self.send_json(401, {"error": "Sign in to continue."})
            except sharing.AccessDenied:
                self.send_json(404, {"error": "Paper not found or unavailable."})
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
            except storage.ERRORS as error:
                LOG.error("Paper catalog read failed (%s)", type(error).__name__)
                self.send_json(500, {"error": "Could not read the paper library."})
        elif route in ("/api/metric-page", "/api/paper-page"):
            params = parse_qs(url.query)
            after = params.get("after", ["0"])[0]
            if not re.fullmatch(r"0|[1-9][0-9]{0,18}", after) or int(after) >= 2**63:
                self.send_json(400, {"error": "Invalid page cursor."})
                return
            try:
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    reader = library.metric_page if route == "/api/metric-page" else library.paper_page
                    data = reader(db, self.current_account(db), after=int(after))
                self.send_json(200, data)
            except storage.ERRORS as error:
                LOG.error("Page read failed (%s)", type(error).__name__)
                self.send_json(500, {"error": "Could not read library page."})
        elif route in ("/api/paper-comments", "/api/document-comments"):
            params = parse_qs(url.query)
            is_document = route == "/api/document-comments"
            value = params.get("document_id" if is_document else "paper_id", [""])[0]
            if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) >= 2**63:
                self.send_json(400, {"error": "Choose a document." if is_document else "Choose a paper."})
                return
            before = params.get("before", [None])[0]
            focus = params.get("focus", [None])[0]
            if any(cursor is not None and (not re.fullmatch(r"[1-9][0-9]{0,18}", cursor) or int(cursor) >= 2**63)
                   for cursor in (before, focus)):
                self.send_json(400, {"error": "Invalid comment cursor."})
                return
            scope = {"documents": is_document, "document_id": int(value) if is_document else None,
                     "paper_id": None if is_document else int(value)}
            try:
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    account = self.current_account(db)
                    comments = library.comment_snapshot(db, account, **scope, before=int(before) if before else None,
                                                        root_limit=50)
                    roots = [item["id"] for item in comments if item["parent_id"] is None]
                    if focus and not before and not any(item["id"] == int(focus) for item in comments):
                        focused_id = int(focus)
                        paper_id, document_id = scope["paper_id"], scope["document_id"]
                        root = (library.comment_root(db, focused_id, paper_id, document_id)
                                if library.can_reply(db, paper_id, focused_id, account, document_id) else None)
                        if root and root[0] not in roots:
                            comments += library.comment_snapshot(db, account, **scope, root_id=root[0])
                            comments.sort(key=lambda item: item["id"])
                self.send_json(200, {"comments": comments, "next_before": min(roots) if len(roots) == 50 else None})
            except storage.ERRORS as error:
                LOG.error("Comment read failed (%s)", type(error).__name__)
                self.send_json(500, {"error": "Could not read comments."})
        elif route in ("/api/experiments", "/api/experiment-detail", "/api/experiment-compute",
                       "/api/research-tools", "/api/research-findings", "/api/research-goals",
                       "/api/tasks", "/api/logs", "/api/project-issues", "/api/document-goals"):
            try:
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    account = self.require_account(db)
                    if route == "/api/tasks":
                        params = parse_qs(url.query, keep_blank_values=True)
                        if any(len(params.get(name, ())) > 1 for name in ("id", "fields")):
                            raise ValueError("Use a single id and fields value.")
                        task_id = skills.query_id(params["id"][0]) if "id" in params else None
                        data = tasks.read(db, account, query=params.get("q", [None])[0],
                                          tag=params.get("tag", [None])[0] or None, task_id=task_id,
                                          statuses=params.get("status", ()), fields=params.get("fields", [None])[0])
                    elif route in ("/api/logs", "/api/project-issues"):
                        params = parse_qs(url.query, keep_blank_values=True)
                        self.validate_required_query(route, params)
                        try:
                            ids = {name: skills.query_id(params[name][0]) for name in ("project_id", "id", "before")
                                   if name in params}
                        except ValueError:
                            raise ValueError("Choose a valid project, item, or page cursor.") from None
                        if route == "/api/logs":
                            data = activity.read_logs(db, account, project_id=ids.get("project_id"),
                                                      item_id=ids.get("id"), before=ids.get("before"))
                        else:
                            data = activity.read_issues(db, account, ids.get("project_id"), item_id=ids.get("id"),
                                                        before=ids.get("before"), status=params.get("status", [None])[0])
                    elif route == "/api/document-goals":
                        data = {"goals": document_context.options(db, account)}
                    elif route == "/api/research-tools":
                        data = {"tools": tools_catalog.list_tools(db, account), "host_tools": tools_catalog.host_tools()}
                    elif route == "/api/research-findings":
                        data = findings.read(db, account, parse_qs(url.query, keep_blank_values=True))
                    elif route == "/api/research-goals":
                        params = parse_qs(url.query, keep_blank_values=True)
                        data = goals.read(db, account, findings.query_id(params, "document_id"))
                    elif route == "/api/experiments":
                        data = {"experiments": experiments.visible_experiments(db, account)}
                    else:
                        compute_queue = route == "/api/experiment-compute"
                        param = "experiment_id" if compute_queue else "id"
                        value = parse_qs(url.query).get(param, [""])[0]
                        if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) >= 2**63:
                            raise ValueError("Choose an experiment.")
                        experiment_id = int(value)
                        if compute_queue:
                            data = compute_tasks.read(db, account, experiment_id)
                        else:
                            data = experiments.detail(db, account, experiment_id)
                            data["compute_tasks"] = compute_tasks.read(db, account, experiment_id)["tasks"]
                self.send_json(200, data)
            except accounts.SignInRequired:
                self.send_json(401, {"error": "Sign in to continue."})
            except sharing.AccessDenied:
                label = {"/api/tasks": "Task", "/api/logs": "Log",
                         "/api/project-issues": "Project issue"}.get(route, "Research item")
                self.send_json(404, {"error": f"{label} unavailable."})
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
            except storage.ERRORS as error:
                LOG.error("Research read failed (%s)", type(error).__name__)
                self.send_json(500, {"error": "Could not read research data."})
        elif match := re.fullmatch(r"/research-versions/([1-9][0-9]{0,18})/(file|entries|entry)", route):
            action = match[2]
            try:
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    account = self.require_account(db)
                    version = int(match[1])
                    if action == "entries":
                        result = experiments.archive_version(db, account, version)
                    elif action == "entry":
                        path = parse_qs(url.query).get("path", [""])[0]
                        filename, payload = experiments.archive_version(db, account, version, path)
                    else:
                        filename, payload = experiments.version_content(db, account, version)
                if action == "entries":
                    self.send_json(200, result)
                else:
                    self.send_data(200, payload, "application/octet-stream", pdf_download=filename)
            except accounts.SignInRequired:
                self.send_json(401, {"error": "Sign in to continue."})
            except (sharing.AccessDenied, LookupError, OverflowError):
                self.send_json(404, {"error": "File unavailable."})
            except ValueError as error:
                self.send_json(500 if action == "file" else 400, {"error": str(error)})
            except storage.ERRORS:
                self.send_json(500, {"error": "Could not read this file."})
        elif route in ("/api/usernames", "/api/agent-options", "/api/document", "/api/mentions", "/api/inbox"):
            try:
                with library.connect(self.server.database) as db:
                    if route in ("/api/document", "/api/mentions", "/api/inbox"):
                        storage.begin(db)
                    account = self.require_account(db)
                    if route == "/api/document":
                        value = parse_qs(url.query).get("id", [""])[0]
                        if not re.fullmatch(r"[1-9][0-9]{0,18}", value) or int(value) >= 2**63:
                            raise LookupError
                        document = sharing.document_for(db, account, int(value))
                        if document is None:
                            raise LookupError
                        items = sharing.attach_recipients(db, "document", [dict(document)], account)
                        data = {"document": tags.attach(db, "document", [document_context.detail(db, account, items[0])])[0]}
                    elif route == "/api/mentions":
                        data = {"mentions": mentions.inbox(db, account, state="all", category="mention")["items"]}
                    elif route == "/api/inbox":
                        params = parse_qs(url.query)
                        offset = skills.query_id(params.get("offset", ["0"])[0], optional=True)
                        data = mentions.inbox(db, account, state=params.get("state", ["unseen"])[0],
                                              category=params.get("type", ["all"])[0],
                                              query=params.get("q", [""])[0], offset=offset)
                    elif route == "/api/usernames":
                        params = parse_qs(url.query)
                        data = accounts.suggest_usernames(db, params.get("q", [""])[0],
                                                          ai_only=params.get("role") == ["ai"])
                    else:
                        data = {"server_os": platform.system(), "pdf_text": bool(shutil.which("pdftotext")),
                                "llama": bool(shutil.which("llama-completion"))}
                self.send_json(200, data)
            except accounts.SignInRequired:
                self.send_json(401, {"error": "Sign in to continue."})
            except LookupError:
                self.send_json(404, {"error": "This document is unavailable."})
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
            except storage.ERRORS as error:
                LOG.error("Database read failed (%s)", type(error).__name__)
                self.send_json(500, {"error": "Could not read the library database"})
        elif route in ("/api/library", "/api/compare", "/api/paper-details", "/api/account",
                       "/api/documents", "/api/news", "/api/discussions"):
            try:
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    account = self.current_account(db)
                    if route == "/api/account":
                        data = {"account": account, "google_available": self.google_available(),
                                "invitation_required": getattr(self.server, "invite_only", False)}
                        if account and self.headers.get("Authorization") is None:
                            data["keys"] = accounts.list_keys(db, account["id"])
                            if account["role"] in ("user", "member"):
                                account["has_avatar"] = bool(db.execute(
                                    "SELECT avatar IS NOT NULL FROM accounts WHERE id=?", (account["id"],)
                                ).fetchone()[0])
                                data["sign_in_keys"] = human_keys.list_keys(db, account["id"])
                                data["project_ssh_key"] = git_ssh.project_public_key(db, account["id"])
                                data["passkeys"] = passkeys.list_passkeys(db, account["id"])
                    elif route in ("/api/documents", "/api/news", "/api/discussions"):
                        data = library.snapshot(db, view=route.rsplit("/", 1)[-1], account=account,
                                                include_comments=parse_qs(url.query).get("comments") != ["none"],
                                                document_summaries=parse_qs(url.query).get("content") == ["summary"],
                                                tag=parse_qs(url.query).get("tag", [""])[0])
                    else:
                        include_comments = parse_qs(url.query).get("comments") != ["none"]
                        data = library.snapshot(db, view=route.rsplit("/", 1)[-1], account=account,
                                                include_comments=include_comments)
                self.send_json(200, data)
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
            except storage.ERRORS as error:
                LOG.error("Database snapshot failed (%s)", type(error).__name__)
                self.send_json(500, {"error": "Could not read the library database"})
        else:
            self.send_json(404, {"error": "Unknown route"})

    def export_metrics(self):
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(library.FIELDS)
        try:
            with library.connect(self.server.database) as db:
                storage.begin(db)
                account = self.current_account(db)
                for row in library.metric_rows(db, account):
                    writer.writerow(
                        row[field] if field in ("page", "value") else spreadsheet_text(row[field])
                        for field in library.FIELDS
                    )
        except storage.ERRORS as error:
            LOG.error("Metrics export failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not export the metrics database"})
            return
        self.send_data(200, output.getvalue().encode("utf-8-sig"),
                       "text/csv; charset=utf-8", filename="paper-metrics.csv")

    def serve_pdf(self, paper_id, *, download=False):
        try:
            with library.connect(self.server.database) as db:
                storage.begin(db)
                paper = sharing.paper_for(db, paper_id, self.current_account(db), file_access=True)
            if not paper["sha256"]:
                self.send_json(404, {"error": "No verified PDF for this paper. Import the PDF first."})
                return
            with Path(paper["path"]).open("rb") as source:
                payload = source.read(MAX_PDF_BYTES + 1)
        except (FileNotFoundError, IsADirectoryError, PermissionError):
            self.send_json(404, {"error": "The local PDF is unavailable. Re-import it to restore access."})
            return
        except (OverflowError, sharing.AccessDenied):
            self.send_json(404, {"error": "Paper not found or unavailable"})
            return
        except storage.ERRORS + (OSError,) as error:
            LOG.error("PDF read failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not read the local PDF"})
            return

        if len(payload) > MAX_PDF_BYTES:
            self.send_json(413, {"error": "The PDF is larger than the 50 MiB viewer limit"})
        elif (b"%PDF-" not in payload[:1024] or
              hashlib.sha256(payload).hexdigest() != paper["sha256"]):
            self.send_json(409, {"error": "The local file no longer matches this paper record."})
        else:
            self.send_data(200, payload, "application/pdf",
                           pdf_download=Path(paper["path"]).name if download else None)

    def download_client(self):
        try:
            payload = client_distribution.archive()
        except (OSError, ModuleNotFoundError) as error:
            LOG.error("Client package unavailable (%s)", type(error).__name__)
            self.send_json(503, {"error": "The Paper Library client package is missing from this server installation."})
            return
        self.send_data(200, payload, "application/zip", filename=client_distribution.FILENAME)

    def read_health(self):
        target = self.server.database
        connect = library.connect if isinstance(target, storage.PostgreSQL) else storage.read_sqlite
        try:
            with connect(target) as db:
                db.execute("SELECT id FROM accounts LIMIT 1").fetchone()
        except storage.ERRORS + (OSError,):
            self.send_json(503, {"status": "unavailable"})
            return
        self.send_json(200, {"status": "ok"})

    def read_search(self, url):
        try:
            query = parse_qs(url.query, keep_blank_values=True).get("q", [""])
            if len(query) != 1:
                raise ValueError("Use one search query.")
            with library.connect(self.server.database) as db:
                storage.begin(db)
                results = library_search.read(db, self.current_account(db), query[0])
            self.send_json(200, results)
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except storage.ERRORS as error:
            LOG.error("Library search failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not search the library."})
    def read_direction_requests(self, url):
        try:
            params = parse_qs(url.query, keep_blank_values=True)
            request_id = skills.query_id(params["id"][0]) if "id" in params else None
            status = params.get("status", [None])[0]
            with library.connect(self.server.database) as db:
                storage.begin(db)
                requests = direction_requests.read(db, self.require_account(db), status, request_id=request_id)
            if request_id is not None and not requests:
                self.send_json(404, {"error": "Direction request unavailable."})
            else:
                self.send_json(200, {"requests": requests})
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to continue."})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except storage.ERRORS as error:
            LOG.error("Direction request read failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not read direction requests."})

    def read_unseen(self, url):
        try:
            params = parse_qs(url.query, keep_blank_values=True)
            inbox_offset = skills.query_id(params.get("inbox_offset", ["0"])[0], optional=True)
            before = skills.query_id(params["before"][0]) if "before" in params else None
            with library.connect(self.server.database) as db:
                storage.begin(db)
                account = self.require_account(db)
                if account["role"] not in reviews.AI_ROLES:
                    inbox = mentions.inbox(db, account, offset=inbox_offset, direction_only=True)
                    self.send_json(200, {"goals": [], "next_before": None, "mentions": inbox["items"],
                                         "next_inbox_offset": inbox["next_offset"], "notices": [],
                                         "tasks": [], "reviews": []})
                    return
                ready = agent_goals.read(db, account, before=before, ready_only=True)
                data = {
                    "goals": [{key: goal[key] for key in ("id", "status", "updated", "actions")}
                              for goal in ready["goals"]],
                    "next_before": ready["next_before"],
                }
                if before is None:
                    data["tasks"] = [
                        {key: task[key] for key in ("id", "revision", "title", "description", "status",
                                                    "creator", "due_on", "issue_url")}
                        for task in tasks.read(db, account, actionable=True)["tasks"]
                    ]
                    inbox = mentions.inbox(db, account, offset=inbox_offset)
                    data["mentions"] = [item for item in inbox["items"] if item["type"] == "mention"]
                    task_ids = {task["id"] for task in data["tasks"]}
                    data["notices"] = [
                        {key: item[key] for key in ("kind", "id", "version", "title", "url")}
                        if item["kind"] == "task" and item["id"] in task_ids else item
                        for item in inbox["items"] if item["type"] == "notice"
                    ]
                    data["next_inbox_offset"] = inbox["next_offset"]
                    data["reviews"] = [
                        {key: review[key] for key in ("id", "kind", "target_id", "position",
                                                      "source_format", "end_page", "whole_pdf")
                         if key in review}
                        for review in reviews.read(db, account)["reviews"]
                    ]
            self.send_json(200, data)
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to continue."})
        except sharing.AccessDenied:
            self.send_json(403, {"error": "The unseen queue is available to AI accounts."})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except storage.ERRORS as error:
            LOG.error("Unseen queue read failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not read the unseen queue."})

    def read_agent_goals(self, url):
        try:
            params = parse_qs(url.query, keep_blank_values=True)
            goal_id = skills.query_id(params["id"][0]) if "id" in params else None
            before = skills.query_id(params["before"][0]) if "before" in params else None
            work = params.get("work")
            events_limit = agent_goals.PAGE_SIZE
            if "events_limit" in params:
                value, *duplicates = params["events_limit"]
                if (goal_id is None or duplicates or not re.fullmatch(r"[0-9]{1,3}", value)
                        or int(value) > agent_goals.PAGE_SIZE):
                    raise ValueError(f"Use events_limit=0 through {agent_goals.PAGE_SIZE} on a goal detail.")
                events_limit = int(value)
            if work is not None and (goal_id is not None or work not in (["ready"], ["attention"], ["active"])):
                raise ValueError("Use work=ready, work=attention or work=active on the goal list.")
            with library.connect(self.server.database) as db:
                storage.begin(db)
                result = agent_goals.read(db, self.require_account(db), goal_id=goal_id, before=before,
                                          ready_only=work == ["ready"], attention_only=work == ["attention"],
                                          active_only=work == ["active"], events_limit=events_limit)
            self.send_json(200, result)
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to continue."})
        except LookupError:
            self.send_json(404, {"error": "Agent goal unavailable."})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except storage.ERRORS as error:
            LOG.error("Agent goal read failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not read agent goals."})

    def read_human_invitations(self):
        try:
            with library.connect(self.server.database) as db:
                storage.begin(db)
                invitations = accounts.pending_invites(db, self.human_invitation_issuer(db))
            self.send_json(200, {"invitations": invitations})
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to continue."})
        except sharing.AccessDenied:
            self.send_json(403, {"error": "A trusted human account is required."})
        except storage.ERRORS as error:
            LOG.error("Human invitation read failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not read human invitations."})

    def read_ai_invitations(self, url):
        try:
            before = parse_qs(url.query, keep_blank_values=True).get("before", [None])[0]
            with library.connect(self.server.database) as db:
                storage.begin(db)
                result = ai_accounts.dashboard(db, self.require_human(db), before)
            self.send_json(200, result)
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to continue."})
        except sharing.AccessDenied:
            self.send_json(403, {"error": "A trusted human account is required."})
        except LookupError:
            self.send_json(404, {"error": "AI invitation unavailable."})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except storage.ERRORS as error:
            LOG.error("AI invitation read failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not read AI invitations."})

    def read_reviews(self, url):
        try:
            params = parse_qs(url.query, keep_blank_values=True)
            with library.connect(self.server.database) as db:
                storage.begin(db)
                account = self.require_account(db)
                kind = params.get("kind", [None])[0]
                target_id = skills.query_id(params["target_id"][0]) if "target_id" in params else None
                if url.path == "/api/review-agents":
                    data = reviews.eligible_agents(db, account, kind, target_id)
                else:
                    review_id = skills.query_id(params["id"][0]) if "id" in params else None
                    if "context" in params:
                        if params["context"] != ["text"] or review_id is None or kind is not None or target_id is not None:
                            raise ValueError("Choose one review ID and context=text.")
                        data = reviews.read_pdf_text(db, account, review_id)
                    else:
                        data = reviews.read(db, account, review_id=review_id, kind=kind, target_id=target_id)
            self.send_json(200, data)
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to continue."})
        except LookupError:
            self.send_json(404, {"error": "Review unavailable."})
        except sharing.AccessDenied:
            self.send_json(403, {"error": "This review target is unavailable."})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except storage.ERRORS as error:
            LOG.error("Review read failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not read reviews."})

    def read_skills(self, url):
        try:
            with library.connect(self.server.database) as db:
                storage.begin(db)
                account = self.require_account(db)
                if url.path == "/api/skills/default":
                    data = {"skill": skills.default_skill(db, account)}
                elif url.path == "/api/skills/menu":
                    params = parse_qs(url.query, keep_blank_values=True)
                    after = skills.query_id(params.get("after", [""])[0], optional=True)
                    data = skills.skill_menu(db, account, after=after)
                elif url.path == "/api/skills":
                    params = parse_qs(url.query, keep_blank_values=True)
                    archived = params.get("archived", ["0"])[0]
                    if archived not in ("0", "1"):
                        raise ValueError("Use archived=0 or archived=1.")
                    data = skills.list_skills(
                        db, account, query=params.get("q", [""])[0], tag=params.get("tag", [""])[0],
                        after=skills.query_id(params.get("after", [""])[0], optional=True), archived=archived == "1",
                    )
                else:
                    key = url.path.removeprefix("/api/skills/")
                    skill = skills.builtin_detail(key)
                    if skill is None:
                        skill = skills.detail(db, account, skills.query_id(key))
                    if type(skill["id"]) is int and not skill["archived"]:
                        latest = db.execute("SELECT revision FROM skill_code_revisions WHERE skill_id=? "
                                            "ORDER BY revision DESC LIMIT 1", (skill["id"],)).fetchone()
                        if latest:
                            skill["has_code"] = latest["revision"] == skill["revision"]
                            skill["latest_code_revision"] = latest["revision"]
                    data = {"skill": skill}
            self.send_json(200, data)
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to continue."})
        except LookupError:
            self.send_json(404, {"error": "Skill unavailable."})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except storage.ERRORS as error:
            LOG.error("Skill read failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not read skills."})

    def read_skill_code(self, url):
        params = {key: values[0] for key, values in parse_qs(url.query).items()}
        try:
            with library.connect(self.server.database) as db:
                storage.begin(db)
                account = self.require_account(db)
                if url.path == skill_code.BUNDLES:
                    data = skill_code.describe(db, account, params, include_bundle=params.get("download") == "1")
                elif "id" in params:
                    data = skill_code.get_run(db, account, skills.query_id(params["id"]))
                else:
                    data = skill_code.list_runs(db, account, skills.query_id(params.get("skill_id", "")),
                                                skills.query_id(params.get("before", str(skills.MAX_ID))))
            self.send_json(200, data)
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to continue."})
        except sharing.AccessDenied:
            self.send_json(403, {"error": "Only the owner or an eligible approver can download this bundle."})
        except LookupError as error:
            self.send_json(404, {"error": str(error)})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except storage.ERRORS:
            self.send_json(500, {"error": "Could not read the code skill."})

    def do_POST(self):
        if not self.origin_allowed():
            self.send_json(403, {"error": "Library origin required"})
            return
        if self.path.startswith("/git/"):
            url = urlsplit(self.path)
            if match := git_repos.ROUTE.fullmatch(url.path):
                git_repos.serve(self, url, match)
            else:
                self.send_json(404, {"error": "Repository unavailable."})
            return
        if self.path == "/api/papers":
            self.upload_pdf()
            return
        if self.path == "/api/research-upload":
            self.upload_research_file()
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json(415, {"error": "Use application/json"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            limit = skill_code.MAX_UPLOAD if self.path == skill_code.BUNDLES else 1_300_000
            if not 0 < size <= limit:
                raise ValueError("Invalid request size")
            if self.path == skill_code.BUNDLES:
                with library.connect(self.server.database) as db:
                    self.require_account(db)
                self.connection.settimeout(60)
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object")
            if self.path in account_routes.SESSION_ROUTES:
                account_routes.update_session(self, data)
                return
            if self.path == "/api/paper-reference-preview":
                doi = data.get("doi")
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    account = self.require_account(db)
                    existing = library.visible_doi_matches(db, account, doi)
                self.send_json(200, {"existing": existing, "metadata": crossref.lookup("doi", doi)})
                return
            if self.path == "/api/lookup":
                if "paper_id" in data:
                    paper_id = data["paper_id"]
                    if type(paper_id) is not int:
                        raise ValueError("Select a paper")
                    with library.connect(self.server.database) as db:
                        storage.begin(db)
                        account = self.current_account(db)
                        if account is None or account["role"] != "user":
                            raise sharing.AccessDenied
                        paper = sharing.paper_for(db, paper_id, account, owner_only=True)
                    matches = lookup_stored_paper(paper)
                else:
                    matches = crossref.lookup(data.get("kind"), data.get("query"))
                self.send_json(200, matches)
                return
            if self.path == "/api/search-papers":
                matches = crossref.search_papers(
                    data.get("topic"), data.get("keywords", []), data.get("publisher", ""),
                    data.get("year_from"), data.get("year_to"),
                )
                self.send_json(200, matches)
                return
            if self.path == "/api/detect-paper-metrics":
                paper_id = data.get("paper_id")
                if not reviews.valid_id(paper_id):
                    raise ValueError("Choose a paper.")
                keywords = pdf.detection_keywords(data.get("keywords", []))
                try:
                    result = pdf.detect_existing(self.server.database, paper_id, keywords,
                                                 get_account=self.require_account, size_limit=MAX_PDF_BYTES)
                except (subprocess.SubprocessError, OSError):
                    self.send_json(422, {"error": "Could not read or extract the verified PDF."})
                    return
                self.send_json(200, result)
                return
            if self.path == "/api/ai/heartbeat":
                with library.connect(self.server.database) as db:
                    storage.begin(db)
                    receipt = ai_accounts.recent_heartbeat(db, self.require_account(db), int(time.time()))
                if receipt is not None:
                    self.send_json(200, {"ok": True, **receipt})
                    return
            with library.connect(self.server.database) as db:
                storage.begin(db, write=True)
                result = self.update(db, data)
            if self.path == "/api/projects" and "deleted_project_id" in result:
                project_cache.invalidate(self.server.database, result["deleted_project_id"])
            self.send_json(200, {"ok": True, **(result or {})})
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to continue."})
        except sharing.EditConflict as error:
            self.send_json(409, {"error": str(error)})
        except sharing.AccessDenied:
            self.send_json(403, {"error": "This item is unavailable or requires owner access."})
        except accounts.CommentAccessDenied:
            self.send_json(403, {"error": "Only the account that posted this comment can change it."})
        except skill_code.Unavailable as error:
            self.send_json(503, {"error": str(error)})
        except (ValueError, KeyError, OverflowError, RecursionError, TimeoutError) as error:
            self.send_json(400, {"error": str(error)})
        except storage.INTEGRITY_ERRORS:
            message = ("That email address is already in use." if self.path == "/api/account/profile"
                       else "A group already exists or a selected record is missing")
            self.send_json(409, {"error": message})
        except storage.ERRORS as error:
            LOG.error("Database update failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not update the library database"})
        except RuntimeError as error:
            self.send_json(502, {"error": str(error)})
        except LookupError:
            errors = {skill_code.BUNDLES: "Skill or code revision unavailable.",
                      skill_code.RUNS: "Skill or run unavailable.", "/api/skills": "Skill unavailable.", "/api/reviews": "Review unavailable.",
                      "/api/agent-goals": "Agent goal unavailable.", "/api/agent-schedules": "Agent or run unavailable.", "/api/ai/invitations": "AI invitation or account unavailable.",
                      "/api/ai/deactivate": "AI account unavailable.", "/api/ai/goal-delegates": "AI account unavailable.",
                      "/api/human-invitations": "Human invitation unavailable.",
                      "/api/human-key/revoke": "Sign-in key unavailable."}
            self.send_json(404, {"error": errors.get(self.path, "Unknown route")})

    def upload_research_file(self):
        if self.headers.get_content_type() != "application/octet-stream":
            self.send_json(415, {"error": "Use application/octet-stream."})
            return
        try:
            size = int(self.headers.get("Content-Length", "-1"))
            if not 0 <= size <= experiments.MAX_FILE_BYTES:
                raise ValueError("Choose a file of up to 100 MiB.")
            metadata = json.loads(unquote(self.headers.get("X-Research-Metadata", ""), errors="strict"))
            if not isinstance(metadata, dict):
                raise ValueError("Invalid artifact metadata.")
            with library.connect(self.server.database) as db:
                self.require_account(db)
            self.connection.settimeout(60)
            payload = self.rfile.read(size)
            if len(payload) != size:
                raise ValueError("Incomplete upload.")
            with library.connect(self.server.database) as db:
                storage.begin(db, write=True)
                item_id = experiments.save_item(db, self.require_account(db), metadata, payload,
                                                storage_limit=getattr(self.server, "storage_limit", 0))
                version_id = db.execute("SELECT id FROM research_versions WHERE item_id=? ORDER BY number DESC LIMIT 1",
                                        (item_id,)).fetchone()[0]
            self.send_json(200, {"ok": True, "id": item_id, "version_id": version_id})
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to upload files."})
        except sharing.AccessDenied:
            self.send_json(403, {"error": "This item is unavailable."})
        except sharing.EditConflict as error:
            self.send_json(409, {"error": str(error)})
        except library.UploadQuotaExceeded as error:
            self.send_json(413, {"error": str(error)})
        except (ValueError, KeyError, OverflowError) as error:
            self.send_json(400, {"error": str(error)})
        except storage.ERRORS + (OSError,) as error:
            LOG.error("Research upload failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not save this file."})

    def upload_pdf(self):
        if self.headers.get_content_type() != "application/pdf":
            self.send_json(415, {"error": "Choose a PDF file"})
            return
        try:
            with library.connect(self.server.database) as db:
                account = self.require_account(db)
            audience = sharing.validate_audience(self.headers.get("X-Paper-Audience", "owner"))
            target_header = self.headers.get("X-Paper-ID")
            attach_to = paper_routes._positive_number(target_header, "paper") if target_header is not None else None
            recipients_header = self.headers.get("X-Paper-Recipients")
            recipients = json.loads(unquote(recipients_header)) if recipients_header is not None else None
            keyword_header = self.headers.get("X-Paper-Metric-Keywords")
            keywords = pdf.detection_keywords(json.loads(unquote(keyword_header, errors="strict"))) if keyword_header else ()
            size = int(self.headers.get("Content-Length", "0"))
            filename = unquote(self.headers.get("X-Paper-Filename", ""), errors="strict")
            filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
            if not filename.lower().endswith(".pdf") or any(ord(char) < 32 for char in filename):
                raise ValueError("Choose a file with a .pdf extension")
            if len(filename.encode("utf-8")) > 240:
                filename = filename.encode("utf-8")[:236].decode("utf-8", "ignore") + ".pdf"
            if not 0 < size <= MAX_PDF_BYTES:
                raise ValueError("Choose a PDF of up to 50 MiB")
            self.connection.settimeout(60)
            payload = self.rfile.read(size)
            if len(payload) != size or b"%PDF-" not in payload[:1024]:
                raise ValueError("The upload is incomplete or is not a PDF")
            result = import_pdf(self.server.database, filename, payload, account, audience, recipients,
                                keywords=keywords, storage_limit=getattr(self.server, "storage_limit", 0),
                                attach_to=attach_to)
            self.send_json(200, result)
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to upload PDFs."})
        except sharing.AccessDenied:
            self.send_json(403, {"error": "This PDF could not be imported by this account."})
        except sharing.EditConflict as error:
            self.send_json(409, {"error": str(error)})
        except library.UploadQuotaExceeded as error:
            self.send_json(413, {"error": str(error)})
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
        except subprocess.SubprocessError:
            self.send_json(422, {"error": "Could not extract this PDF. Check that it opens and is unlocked."})
        except FileNotFoundError:
            self.send_json(500, {"error": "The server could not open a local file or run pdftotext"})
        except storage.ERRORS + (OSError,) as error:
            LOG.error("PDF import failed (%s)", type(error).__name__)
            self.send_json(500, {"error": "Could not save the local PDF import"})

    def read_account_avatar(self):
        try:
            with library.connect(self.server.database) as db:
                account = self.require_browser_account(db)
                avatar = db.execute("SELECT avatar FROM accounts WHERE id=?", (account["id"],)).fetchone()[0]
            if avatar is None:
                self.send_json(404, {"error": "No profile avatar."})
            else:
                self.send_data(200, bytes(avatar), "image/png")
        except accounts.SignInRequired:
            self.send_json(401, {"error": "Sign in to view your avatar."})
        except storage.ERRORS:
            self.send_json(500, {"error": "Could not read the avatar."})

    def update(self, db, data):
        if self.path == "/api/projects":
            return self.project_response(projects.update(db, self.require_account(db), data))
        if self.path == "/api/physical-proposals":
            return projects.save_proposal(db, self.require_account(db), data)
        if self.path == "/api/git-tokens":
            return git_tokens.update(db, self.require_account(db), data)
        if self.path == "/api/account/profile":
            account = self.require_browser_account(db)
            if account["role"] not in ("user", "member"):
                raise sharing.AccessDenied
            accounts.update_profile(db, account, data)
            return
        if self.path == "/api/human-invitations":
            issuer_id = self.human_invitation_issuer(db)
            action = data.get("action", "create")
            if action == "revoke":
                accounts.revoke_invite(db, issuer_id, data.get("invite_id"))
                return
            if action != "create":
                raise ValueError("Choose create or revoke.")
            role = data.get("role", "member")
            token, invite_id = accounts.create_invite(db, data.get("email"), issuer_id=issuer_id, role=role)
            origin = getattr(self.server, "public_url", None) or self.request_origin()
            return {"invitation_url": accounts.invite_url(origin, token), "invite_id": invite_id, "role": role,
                    "expires_in": accounts.HUMAN_INVITE_SECONDS}
        if self.path == "/api/agent-schedules":
            return agent_schedules.update(db, self.require_account(db), data)
        if self.path == "/api/agent-goals":
            return agent_goals.update(db, self.require_account(db), data)
        if self.path == "/api/ai/invitations":
            invite = ai_accounts.manage_invite(db, self.require_human(db), data)
            if "registration_path" not in invite:
                return invite
            origin = getattr(self.server, "public_url", None) or self.request_origin()
            return {**invite, "registration_url": origin + invite["registration_path"],
                    "client_download_url": origin + client_distribution.DOWNLOAD_ROUTE}
        if self.path.startswith(ai_accounts.REGISTRATION_PREFIX):
            return ai_accounts.register(db, self.path.removeprefix(ai_accounts.REGISTRATION_PREFIX), data)
        if self.path == "/api/ai/challenge":
            return ai_accounts.challenge(db, data)
        if self.path == "/api/ai/login":
            return ai_accounts.login(db, data)
        if self.path == "/api/ai/goal-delegates":
            return ai_accounts.update_goal_delegate(db, self.require_human(db), data)
        if self.path == "/api/ai/deactivate":
            return ai_accounts.deactivate(db, self.require_human(db), data.get("username"))
        if self.path == "/api/ai/heartbeat":
            return ai_accounts.heartbeat(db, self.require_account(db))
        if self.path == "/api/reviews":
            account = self.require_account(db)
            if data.get("action") == "create":
                return reviews.create(db, account, data)
            if data.get("action") == "complete":
                return reviews.complete(db, account, data)
            if data.get("action") == "withdraw":
                return reviews.withdraw(db, account, data)
            raise ValueError("Choose create, complete, or withdraw.")
        if self.path in (skill_code.BUNDLES, skill_code.RUNS):
            account = self.require_account(db)
            config = getattr(self.server, "skill_code_config", skill_code.Config())
            action = data.get("action")
            if self.path == skill_code.BUNDLES:
                if action == "publish":
                    return skill_code.publish(db, account, data, config)
                if action in ("approve", "revoke"):
                    return skill_code.approve(db, account, data, revoke=action == "revoke")
                raise ValueError("Choose publish, approve or revoke.")
            if action == "cancel":
                return skill_code.cancel(db, account, skills.query_id(str(data.get("id", ""))))
            if action is not None:
                raise ValueError("Choose cancel or submit a new run.")
            return skill_code.enqueue(db, account, data, config,
                                     ready=getattr(self.server, "skill_code_ready", True))
        if self.path == "/api/skills/default":
            return {"skill": skills.save_default(db, self.require_account(db), data)}
        if self.path == "/api/skills":
            return {"skill": skills.save(db, self.require_account(db), data)}
        if self.path == "/api/logs":
            return activity.write_log(db, self.require_account(db), data)
        if self.path == "/api/project-issues":
            return activity.write_issue(db, self.require_account(db), data)
        if self.path == "/api/webhooks":
            return webhooks.update(db, self.require_account(db), data)
        if self.path == "/api/direction-requests":
            return direction_requests.update(db, self.require_account(db), data)
        if self.path == "/api/inbox":
            return mentions.set_seen(db, self.require_account(db), data)
        if self.path == "/api/tasks":
            return tasks.update(db, self.require_account(db), data)
        if self.path == "/api/research-goals":
            return goals.update(db, self.require_account(db), data)
        if self.path == "/api/research-findings":
            return findings.save(db, self.require_account(db), data)
        if self.path in ("/api/experiments", "/api/experiment-runs", "/api/run-reproductions", "/api/experiment-compute",
                         "/api/research-items", "/api/research-grants", "/api/tool-jobs", "/api/approve-tool-job"):
            return experiment_routes.update(self, db, data)
        if self.path == "/api/project-ssh-key":
            return git_ssh.update_project_key(db, self.require_browser_account(db), data)
        if self.path in ("/api/application-keys", "/api/revoke-key"):
            return account_routes.update_key(self, db, data)
        if self.path == "/api/groups":
            self.require_human(db)
            library.create_group(db, data.get("name"))
            return
        if self.path == "/api/delete-document":
            return sharing.delete_document(db, self.require_account(db), data)
        if self.path in ("/api/documents", "/api/discussions"):
            return document_routes.save(self, db, data)
        if self.path in ("/api/comments", "/api/delete-comment", "/api/thread-votes"):
            return comment_routes.update_comment(self, db, data)
        if self.path not in ("/api/paper-reference", "/api/zotero-import", "/api/paper-access", "/api/paper-publication", "/api/metadata", "/api/memberships", "/api/archive-paper",
                             "/api/paper-metrics", "/api/metric-editors", "/api/claim-paper"):
            raise LookupError
        return paper_routes.update_paper(self, db, data)



class InheritedHTTPServer(ThreadingHTTPServer):
    daemon_threads = False
    timeout = supervisor.POLL_INTERVAL

    def __init__(self, listener_fd):
        super().__init__(("127.0.0.1", 0), Handler, bind_and_activate=False)
        self.socket.close()
        self.socket = socket.socket(fileno=listener_fd)
        # handle_request uses the socket timeout as an upper bound for its
        # selector wait. A nonblocking socket reports zero and spins when idle.
        # A positive Python timeout still leaves the shared descriptor nonblocking.
        self.socket.settimeout(self.timeout)
        self.server_address = self.socket.getsockname()
        self.server_name, self.server_port = self.server_address

    def get_request(self):
        connection, address = super().get_request()
        connection.setblocking(True)
        return connection, address


def serve(database, port, external_url=None, *, interactive=False, invite_only=False, storage_limit=0,
          worker_fds=None):
    if not shutil.which("pdftotext"):
        LOG.warning("pdftotext is unavailable; PDF import and text extraction will fail")
    server = (InheritedHTTPServer(worker_fds[0]) if worker_fds
              else ThreadingHTTPServer(("127.0.0.1", port), Handler))
    with server:
        server.database = database
        server.public_url = external_url
        server.git_ssh_origin = configured_git_ssh_origin(external_url, database, storage_limit)
        server.invite_only = invite_only
        server.storage_limit = storage_limit
        server.request_metrics = os.getenv("PAPER_REQUEST_METRICS") == "1"
        server.google_config = google_signin.configuration(server.server_port, origin=external_url)
        draining = False

        def drain(signum, frame):
            nonlocal draining
            draining = True

        if worker_fds:
            signal.signal(signal.SIGTERM, drain)
            signal.signal(signal.SIGINT, drain)
        stop = Event()
        server.skill_code_config = skill_code.Config.from_environment()
        worker = Thread(target=metadata_sync.run, args=(database, stop), daemon=True)
        worker.start()
        webhook_worker = Thread(target=webhooks.run, args=(
            database, external_url or f"http://127.0.0.1:{server.server_port}", stop), daemon=True)
        webhook_worker.start()
        code_worker = None
        if server.skill_code_config.enabled:
            server.skill_code_ready = skill_worker.available()
            if server.skill_code_ready:
                code_worker = Thread(target=skill_worker.worker, args=(database, stop, server.skill_code_config),
                                     daemon=True)
                code_worker.start()
            else:
                LOG.warning("Code skills enabled but rootless Podman with resource controllers is unavailable")
        if external_url:
            print(f"Public Paper Library at {external_url}/ via reverse proxy.", flush=True)
        print(f"Paper library at http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            if worker_fds:
                with os.fdopen(worker_fds[1], "wb") as readiness:
                    readiness.write(b"1")
                while not draining:
                    server.handle_request()
            elif interactive:
                http = Thread(target=server.serve_forever)
                http.start()
                try:
                    admin_console.run(server, sys.stdin, sys.stdout)
                    http.join()
                finally:
                    server.shutdown()
                    http.join()
            else:
                server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            if code_worker:
                code_worker.join(timeout=8)
    if worker_fds:
        worker.join()
        webhook_worker.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--public-url", default=os.getenv("PAPER_PUBLIC_URL"),
                        help="Public HTTPS origin served through a local reverse proxy")
    parser.add_argument("--invite-only", action="store_true", help="Require an invitation for new workspace accounts")
    parser.add_argument("--storage-quota-mib", type=int, default=os.getenv("PAPER_STORAGE_QUOTA_MIB", "0"),
                        help="Combined workspace quota for PDFs, artifact versions, and Git packs (0 disables it)")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--interactive", action="store_true", help="Run the server with an admin console on stdin")
    modes.add_argument("--reloadable", action="store_true", help="Replace the HTTP worker on SIGHUP (POSIX)")
    modes.add_argument("--import-csv", type=Path, help="Import a metrics CSV and exit")
    modes.add_argument("--invite-human", metavar="EMAIL", help="Print a one-time browser signup URL")
    modes.add_argument("--create-account", nargs=2, metavar=("USERNAME", "ROLE"))
    modes.add_argument("--set-account-role", nargs=2, metavar=("USERNAME", "ROLE"))
    modes.add_argument("--revoke-human", metavar="USERNAME", help="Revoke a human's workspace access and credentials")
    modes.add_argument("--set-tool-approver", metavar="USERNAME", help="Authorize a trusted human to approve tool jobs")
    modes.add_argument("--set-ai-operator", nargs=2, metavar=("AGENT", "HUMAN"),
                       help="Authorize a trusted human to manage an existing AI agent's key")
    modes.add_argument("--register-tool", nargs=2, metavar=("USERNAME", "CONFIG_JSON"), help="Register a pinned tool owned by USERNAME")
    args = parser.parse_args()
    if args.storage_quota_mib < 0:
        parser.error("--storage-quota-mib must be nonnegative")
    try:
        worker_fds = None
        if args.reloadable:
            if os.name != "posix":
                parser.error("--reloadable requires POSIX process and socket support")
            inherited = os.environ.pop(supervisor.WORKER_FDS, None)
            if inherited is None:
                supervisor.supervise(args.port)
                return
            worker_fds = tuple(map(int, inherited.split(",")))
            for fd in worker_fds:
                os.set_inheritable(fd, False)
        database = storage.configuration(args.database)
        library.initialize(database)
        if args.revoke_human:
            with library.connect(database) as db:
                storage.begin(db, write=True)
                accounts.revoke_human(db, args.revoke_human)
            print(f"Revoked workspace access for {args.revoke_human}.")
            return
        if args.set_ai_operator:
            with library.connect(database) as db:
                storage.begin(db, write=True)
                ai_accounts.assign_operator(db, *args.set_ai_operator)
            print("AI operator saved.")
            return
        if args.set_tool_approver:
            with library.connect(database) as db:
                storage.begin(db, write=True)
                account = db.execute(f"SELECT a.id,{accounts.ROLE_SQL.format(alias='a')} AS role FROM accounts a WHERE username=?", (args.set_tool_approver,)).fetchone()
                if not account or account['role'] != 'user':
                    raise ValueError("Approvers must be trusted human accounts.")
                db.execute("INSERT INTO tool_approvers VALUES (?) ON CONFLICT DO NOTHING", (account['id'],))
            print("Tool approver saved.")
            return
        if args.register_tool:
            username, config_file = args.register_tool
            config = json.loads(Path(config_file).read_text(encoding="utf-8"))
            if not isinstance(config, dict):
                raise ValueError("Tool configuration must be an object.")
            with library.connect(database) as db:
                storage.begin(db, write=True)
                owner = db.execute("SELECT id FROM accounts WHERE username=?", (username,)).fetchone()
                if not owner:
                    raise ValueError("Tool owner not found.")
                tool_id = tools_catalog.register(db, owner, config)
            print(f"Registered tool {tool_id}.")
            return
        if args.invite_human:
            if not args.public_url and not 0 < args.port <= 65535:
                raise ValueError("Choose the library's port or set its public URL.")
            origin = public_url(args.public_url) if args.public_url else f"http://127.0.0.1:{args.port}"
            with library.connect(database) as db:
                storage.begin(db, write=True)
                token, _ = accounts.create_invite(db, args.invite_human)
            print(accounts.invite_url(origin, token))
            return
        if args.create_account or args.set_account_role:
            username, role = args.create_account or args.set_account_role
            if args.create_account:
                password = getpass.getpass("Password: ")
                if password != getpass.getpass("Confirm password: "):
                    raise ValueError("Passwords do not match.")
            with library.connect(database) as db:
                storage.begin(db, write=True)
                if args.create_account:
                    accounts.create_account(db, username, password, role)
                else:
                    accounts.set_role(db, username, role)
            print(f"Saved account {username} ({role}).")
            return
        if args.import_csv:
            with args.import_csv.open(encoding="utf-8-sig", newline="") as stream:
                with library.connect(database) as db:
                    storage.begin(db, write=True)
                    count = library.import_csv(db, stream, args.import_csv.absolute().parent)
            print(f"Imported metrics for {count} paper path(s).")
            return
        serve(database, args.port, public_url(args.public_url) if args.public_url else None,
              interactive=args.interactive, invite_only=args.invite_only, storage_limit=args.storage_quota_mib * 1024**2,
              worker_fds=worker_fds)
    except storage.ERRORS + (csv.Error, ValueError, OSError, EOFError) as error:
        parser.exit(1, f"Paper library: {error}\n")


if __name__ == "__main__":
    main()

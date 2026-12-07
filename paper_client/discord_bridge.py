"""Bridge a Discord channel to the library as an enrolled agent.

The bridge runs on the user's own machine. The Discord bot token stays in a
local configuration file and is never sent to the library server. Commands act
with the enrolled agent identity and record which Discord user asked.
"""

import asyncio
import json
import logging
import os
import re
import signal
import tempfile
import time
import tomllib
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from .review import LibraryError

LOG = logging.getLogger(__name__)
MESSAGE_LIMIT = 2000
TITLE_LIMIT = 160
COMMENT_LIMIT = 4000
SEARCH_LIMIT = 160
REPLY_TARGET_LIMIT = 500
POSTED_RETENTION_SECONDS = 7 * 24 * 3600
DISCORD_ID = re.compile(r"[0-9]{15,22}")
USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,31}")


class ConfigError(ValueError):
    pass


def _discord_id(value, name):
    text = str(value)
    if isinstance(value, bool) or not DISCORD_ID.fullmatch(text):
        raise ConfigError(f"Set {name} to a Discord ID (a number of 15 to 22 digits).")
    return int(text)


def load_config(path):
    """Read a 0600 TOML configuration file."""
    path = Path(path).expanduser()
    with path.open("rb") as stream:
        if os.name == "posix" and os.fstat(stream.fileno()).st_mode & 0o077:
            raise ConfigError("Set the Discord bridge configuration file permissions to 600.")
        try:
            data = tomllib.load(stream)
        except tomllib.TOMLDecodeError as error:
            raise ConfigError(f"The Discord bridge configuration is not valid TOML: {error}") from error
    token = data.get("token")
    if not isinstance(token, str) or len(token.strip()) < 20:
        raise ConfigError("Set token to the Discord bot token.")
    guild_id = _discord_id(data.get("guild_id"), "guild_id")
    channel_id = _discord_id(data.get("channel_id"), "channel_id")
    allowed = data.get("allowed_channel_ids", [channel_id])
    if not isinstance(allowed, list) or not allowed:
        raise ConfigError("Set allowed_channel_ids to a list of Discord channel IDs.")
    allowed = {_discord_id(value, "allowed_channel_ids") for value in allowed} | {channel_id}
    users = data.get("users")
    if not isinstance(users, dict) or not users:
        raise ConfigError("Add a [users] table that maps Discord user IDs to library usernames.")
    mapped = {}
    for discord_user, username in users.items():
        if not isinstance(username, str) or not USERNAME.fullmatch(username):
            raise ConfigError(f"Map Discord user {discord_user} to a valid library username.")
        mapped[_discord_id(discord_user, "a [users] key")] = username
    poll_minutes = data.get("poll_minutes", 5)
    if isinstance(poll_minutes, bool) or not isinstance(poll_minutes, (int, float)) or not 1 <= poll_minutes <= 1440:
        raise ConfigError("Set poll_minutes between 1 and 1440.")
    state = data.get("state_path", str(path.with_name("discord-bridge-state.json")))
    if not isinstance(state, str) or not state:
        raise ConfigError("Set state_path to a local file path.")
    return {"token": token.strip(), "guild_id": guild_id, "channel_id": channel_id,
            "allowed_channel_ids": frozenset(allowed), "users": mapped,
            "poll_seconds": int(poll_minutes * 60), "state_path": Path(state).expanduser()}


class BridgeState:
    """Remember posted item versions and which Discord message bridged which item.

    A posted key is forgotten only after it has been missing from every complete poll for
    POSTED_RETENTION_SECONDS, counted from the first complete poll that missed it. One
    offset-paged scan can skip an item that shifts between requests, and the bridge may
    have been stopped for longer than the window, so neither a single absence nor the time
    since the key was last seen proves the item left the queue.
    """

    def __init__(self, path, *, clock=time.time):
        self.path = Path(path)
        self.clock = clock
        self.posted = set()
        self.absent = {}
        self.targets = {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError) as error:
            raise ConfigError(f"Could not read the bridge state file {self.path}: {error}") from error
        posted = data.get("posted")
        # Earlier state files stored a key list or a map of keys to last-seen times. Both
        # load with every key treated as present, so absence is measured from now on.
        if isinstance(posted, (list, dict)):
            self.posted = {key for key in posted if isinstance(key, str)}
        absent = data.get("absent")
        if isinstance(absent, dict):
            self.absent = {key: float(stamp) for key, stamp in absent.items()
                           if key in self.posted and isinstance(stamp, (int, float))
                           and not isinstance(stamp, bool)}
        if isinstance(data.get("targets"), dict):
            self.targets = {str(key): value for key, value in data["targets"].items() if isinstance(value, dict)}

    def seen(self, key):
        return key in self.posted

    def record(self, key, message_id, target):
        self.posted.add(key)
        self.absent.pop(key, None)
        if target is not None and message_id is not None:
            self.targets[str(message_id)] = target
            while len(self.targets) > REPLY_TARGET_LIMIT:
                self.targets.pop(next(iter(self.targets)))
        self.save()

    def retain(self, keys, *, complete=True):
        """Update absences after a poll that returned keys.

        Keys the poll returned are present again. After a complete poll, a posted key it
        did not return is marked absent from now unless already absent, and keys absent
        for longer than the retention window are forgotten. An incomplete poll only
        clears absences.
        """
        now = self.clock()
        absent = {key: stamp for key, stamp in self.absent.items() if key not in keys}
        posted = set(self.posted)
        if complete:
            for key in posted - set(keys):
                absent.setdefault(key, now)
            expired = {key for key, stamp in absent.items() if now - stamp > POSTED_RETENTION_SECONDS}
            posted -= expired
            absent = {key: stamp for key, stamp in absent.items() if key not in expired}
        if posted != self.posted or absent != self.absent:
            self.posted, self.absent = posted, absent
            self.save()

    def target(self, message_id):
        return self.targets.get(str(message_id))

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"posted": sorted(self.posted), "absent": self.absent, "targets": self.targets}).encode("utf-8")
        handle, temporary = tempfile.mkstemp(prefix=".discord-bridge-", dir=self.path.parent)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(payload)
            os.chmod(temporary, 0o600)
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def clip(text, limit=MESSAGE_LIMIT):
    text = text.strip()
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def plain(text):
    """Keep library text from forming Discord mentions or markdown links."""
    return re.sub(r"@(everyone|here)", "@​\\1", str(text or "")).replace("](", "]​(")


def item_key(section, item):
    version = item.get("version") or item.get("revision") or item.get("updated") or ""
    return f"{section}:{item.get('kind', '')}:{item.get('id')}:{version}"


def canonical_key(section, item):
    """Key an inbox item so a task notice matches the actionable task with the same revision."""
    if item.get("kind") == "task":
        return item_key("task", {"id": item.get("id"), "version": item.get("version")})
    return item_key(section, item)


def reply_target(item):
    """Return where a Discord reply to this bridged item should go, or None."""
    kind, item_id, url = item.get("kind"), item.get("id"), item.get("url") or ""
    query = parse_qs(urlsplit(url).query)
    if kind == "comment":
        for field, name in (("paper", "paper_id"), ("document", "document_id")):
            value = query.get(field, [""])[0]
            if value.isdigit():
                return {"kind": "comment", name: int(value), "parent_id": item_id, "url": url}
    if kind == "document" and isinstance(item_id, int):
        return {"kind": "document", "document_id": item_id, "url": url}
    if url:
        return {"kind": kind or "item", "url": url}
    return None


class BridgeCore:
    """Discord-independent bridge logic. Calls here block; run them in a thread."""

    def __init__(self, client, config, state):
        self.client = client
        self.config = config
        self.state = state

    def link(self, url):
        return f"{self.client.base}{url}" if url and url.startswith("/") else url or ""

    def requester(self, guild_id, channel_id, user_id):
        if guild_id != self.config["guild_id"] or channel_id not in self.config["allowed_channel_ids"]:
            return None
        return self.config["users"].get(user_id)

    def call(self, route, data=None):
        return json.loads(self.client.request(route, data))

    def inbox_text(self):
        unseen = self.call("/api/unseen")
        lines = []
        for goal in unseen.get("goals", []):
            url = self.link("/agent-goals?id=%d" % goal["id"])
            lines.append(f"• Goal #{goal['id']} ({goal['status']}) {url}")
        for task in unseen.get("tasks", []):
            lines.append(f"• Task #{task['id']} [{task.get('status', '')}] {plain(task.get('title'))}")
        for review in unseen.get("reviews", []):
            lines.append(f"• Review #{review['id']} of {review.get('kind', 'item')} {review.get('target_id')}")
        for section in ("mentions", "notices"):
            for item in unseen.get(section, []):
                lines.append(f"• {item.get('type', section[:-1]).title()}: {plain(item.get('title'))} "
                             f"{self.link(item.get('url'))}")
        return clip("\n".join(lines) if lines else "The agent inbox is empty.")

    def tasks_text(self):
        tasks = self.call("/api/tasks?status=open&status=in_progress&fields=summary").get("tasks", [])
        if not tasks:
            return "No open tasks."
        return clip("\n".join(f"• #{task['id']} [{task['status']}] {plain(task['title'])}"
                              + (f" → {task['assignee']}" if task.get("assignee") else "") for task in tasks))

    def add_task(self, username, title):
        title = " ".join(str(title).split())
        if not title or len(title) > TITLE_LIMIT:
            return f"Enter a task title of 1 to {TITLE_LIMIT} characters."
        result = self.call("/api/tasks", {
            "title": title, "status": "open",
            "description": f"Requested by {username} from Discord through the {self.client.username} bridge.",
        })
        url = self.link("/tasks?task=%d" % result["id"])
        return f"Created task #{result['id']}: {plain(title)} {url}"

    def search_text(self, query):
        query = " ".join(str(query).split())
        if not query or len(query) > SEARCH_LIMIT:
            return f"Enter a search of 1 to {SEARCH_LIMIT} characters."
        try:
            results = self.call(f"/api/search?q={quote(query, safe='')}").get("results", [])
        except LibraryError as error:
            if error.status == 404:
                return "This library does not offer search yet."
            raise
        if not results:
            return "No results."
        return clip("\n".join(f"• {item['kind']}: {plain(item['title'])} {self.link(item['url'])}"
                              for item in results[:10]))

    def reply(self, username, target, text):
        text = str(text).strip()
        if not text:
            return "Write a reply to post."
        if len(text) > COMMENT_LIMIT:
            return f"Keep replies to {COMMENT_LIMIT} characters."
        body = f"{text}\n\n— {username} via Discord"
        if target.get("kind") == "comment":
            data = {key: target[key] for key in ("paper_id", "document_id", "parent_id") if key in target}
        elif target.get("kind") == "document":
            data = {"document_id": target["document_id"]}
        else:
            return f"Replies to this item are not supported here. Answer it in the library: {self.link(target.get('url'))}"
        result = self.call("/api/comments", {**data, "body": body})
        return f"Posted comment #{result['comment_id']} {self.link(target.get('url'))}"

    def collect_unseen(self):
        """Read every page of /api/unseen without marking anything seen.

        Goals follow next_before; inbox mentions and notices follow next_inbox_offset.
        Tasks and reviews come from the first page only, as the server returns them there.
        Each poll drains both cursors, so items past any page count are reached. A cursor
        that does not move forward (next_before must fall, next_inbox_offset must rise)
        ends that walk, which keeps a misbehaving server from looping the bridge, and marks
        the scan incomplete so it starts no absence windows.
        """
        first = self.call("/api/unseen")
        collected = {section: list(first.get(section) or []) for section in
                     ("goals", "tasks", "reviews", "mentions", "notices")}
        collected["complete"] = True
        before, last = first.get("next_before"), None
        while before is not None:
            before = int(before)
            if last is not None and before >= last:
                LOG.warning("Stopped reading goals: next_before %s did not move past %s.", before, last)
                collected["complete"] = False
                break
            page = self.call(f"/api/unseen?before={before}")
            collected["goals"].extend(page.get("goals") or [])
            before, last = page.get("next_before"), before
        offset, last = first.get("next_inbox_offset"), None
        while offset is not None:
            offset = int(offset)
            if offset <= 0 or (last is not None and offset <= last):
                LOG.warning("Stopped reading the inbox: next_inbox_offset %s did not move past %s.", offset, last)
                collected["complete"] = False
                break
            page = self.call(f"/api/unseen?inbox_offset={offset}")
            for section in ("mentions", "notices"):
                collected[section].extend(page.get(section) or [])
            offset, last = page.get("next_inbox_offset"), offset
        return collected

    def pending_posts(self):
        """Return (key, text, reply target) for unseen items not posted yet. Does not mark items seen.

        A task notice and the matching actionable task share one key, so each version is posted once.
        """
        unseen = self.collect_unseen()
        posts = []
        for goal in unseen["goals"]:
            url = f"/agent-goals?id={goal['id']}"
            posts.append((item_key("goal", {**goal, "version": goal.get("updated")}),
                          f"Goal #{goal['id']} is {goal['status']}. {self.link(url)}", {"kind": "goal", "url": url}))
        for task in unseen["tasks"]:
            url = f"/tasks?task={task['id']}"
            posts.append((item_key("task", task), f"Task #{task['id']} [{task.get('status', '')}] "
                          f"{plain(task.get('title'))} {self.link(url)}", {"kind": "task", "url": url}))
        for review in unseen["reviews"]:
            posts.append((item_key("review", review),
                          f"Review #{review['id']} is waiting on {review.get('kind')} {review.get('target_id')}.", None))
        for section in ("mentions", "notices"):
            for item in unseen[section]:
                author = f" from {plain(item['author'])}" if item.get("author") else ""
                excerpt = f"\n> {plain(clip(item['excerpt'], 300))}" if item.get("excerpt") else ""
                posts.append((canonical_key(section, item),
                              f"{item.get('type', section[:-1]).title()}{author}: {plain(item.get('title'))} "
                              f"{self.link(item.get('url'))}{excerpt}", reply_target(item)))
        self.state.retain({key for key, _, _ in posts}, complete=unseen["complete"])
        pending, keys = [], set()
        for key, text, target in posts:
            if key in keys or self.state.seen(key):
                continue
            keys.add(key)
            pending.append((key, clip(text), target))
        return pending


def check_channel(channel, guild_id):
    """Refuse an outbound channel outside the configured guild, so excerpts never leave it."""
    guild = getattr(channel, "guild", None)
    if guild is None or getattr(guild, "id", None) != guild_id:
        raise ValueError("The configured channel_id is not a channel of the configured guild_id.")
    return channel


class BridgeHandlers:
    """Discord event handlers. They only use attributes that discord.py objects provide."""

    def __init__(self, core, *, run=asyncio.to_thread):
        self.core = core
        self.run = run

    async def _refuse(self, interaction):
        await interaction.response.send_message(
            "You are not allowed to use this library bridge here.", ephemeral=True)

    async def _command(self, interaction, action, *arguments, ephemeral=False, with_user=False):
        username = self.core.requester(interaction.guild_id, interaction.channel_id, interaction.user.id)
        if username is None:
            await self._refuse(interaction)
            return
        await interaction.response.defer(ephemeral=ephemeral, thinking=True)
        try:
            text = await self.run(action, *((username,) if with_user else ()), *arguments)
        except (OSError, LibraryError, ValueError, KeyError) as error:
            LOG.warning("Bridge command failed: %s", error)
            text = "The library request failed. Try again later."
        await interaction.followup.send(text, ephemeral=ephemeral)

    async def inbox(self, interaction):
        await self._command(interaction, self.core.inbox_text, ephemeral=True)

    async def tasks(self, interaction):
        await self._command(interaction, self.core.tasks_text)

    async def task_add(self, interaction, title: str):
        await self._command(interaction, self.core.add_task, title, with_user=True)

    async def search(self, interaction, query: str):
        await self._command(interaction, self.core.search_text, query, ephemeral=True)

    async def on_message(self, message, bot_user_id):
        reference = getattr(message, "reference", None)
        if message.author.id == bot_user_id or getattr(message.author, "bot", False) or reference is None:
            return
        target = self.core.state.target(reference.message_id)
        if target is None:
            return
        guild_id = message.guild.id if message.guild else None
        username = self.core.requester(guild_id, message.channel.id, message.author.id)
        if username is None:
            await message.reply("You are not allowed to use this library bridge here.", mention_author=False)
            return
        try:
            text = await self.run(self.core.reply, username, target, message.content)
        except (OSError, LibraryError, ValueError, KeyError) as error:
            LOG.warning("Bridge reply failed: %s", error)
            text = "The library could not post that reply. Try again later."
        await message.reply(text, mention_author=False)

    async def post_pending(self, channel):
        posted = 0
        for key, text, target in await self.run(self.core.pending_posts):
            message = await channel.send(text)
            await self.run(self.core.state.record, key, getattr(message, "id", None), target)
            posted += 1
        return posted


async def _every(seconds, action, label, stop):
    while not stop.is_set():
        try:
            await action()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # Keep the bridge running through transient failures.
            LOG.warning("%s failed: %s", label, error)
        try:
            await asyncio.wait_for(stop.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass


def build_bot(core, discord, app_commands):
    """Create the discord.py client with the /paper command group."""
    handlers = BridgeHandlers(core)
    intents = discord.Intents.none()
    intents.guilds = True
    intents.guild_messages = True
    intents.message_content = True

    class PaperBridge(discord.Client):
        def __init__(self):
            super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
            self.stop_event = asyncio.Event()
            self.loops = []
            self.config_error = None
            self.tree = app_commands.CommandTree(self)
            group = app_commands.Group(name="paper", description="Use the paper library")
            group.command(name="inbox", description="Show the bridge agent's unseen work")(handlers.inbox)
            group.command(name="tasks", description="List open library tasks")(handlers.tasks)
            group.command(name="search", description="Search the library")(handlers.search)
            task = app_commands.Group(name="task", description="Manage library tasks", parent=group)
            task.command(name="add", description="Create a library task")(handlers.task_add)
            self.tree.add_command(group, guild=discord.Object(id=core.config["guild_id"]))

        async def setup_hook(self):
            await self.tree.sync(guild=discord.Object(id=core.config["guild_id"]))

        async def on_ready(self):
            if self.loops:
                return
            channel = self.get_channel(core.config["channel_id"]) or await self.fetch_channel(core.config["channel_id"])
            try:
                check_channel(channel, core.config["guild_id"])
            except ValueError as error:
                LOG.error("Configuration error: %s Stopping the bridge.", error)
                self.config_error = error
                await self.close()
                return
            self.loops = [
                asyncio.create_task(_every(60, self.heartbeat, "Heartbeat", self.stop_event)),
                asyncio.create_task(_every(core.config["poll_seconds"], lambda: handlers.post_pending(channel),
                                           "Inbox poll", self.stop_event)),
            ]
            LOG.info("Bridge ready as %s for library agent %s", self.user, core.client.username)

        async def heartbeat(self):
            await asyncio.to_thread(core.call, "/api/ai/heartbeat", {})

        async def on_message(self, message):
            await handlers.on_message(message, self.user.id if self.user else None)

        async def close(self):
            self.stop_event.set()
            for task in self.loops:
                task.cancel()
            await asyncio.gather(*self.loops, return_exceptions=True)
            await super().close()

    return PaperBridge()


def run(client, config_path):
    try:
        import discord
        from discord import app_commands
    except ImportError as error:
        raise ValueError("Install the Discord extra first: pip install 'local-paper-library-client[discord]'") from error
    config = load_config(config_path)
    core = BridgeCore(client, config, BridgeState(config["state_path"]))
    core.call("/api/ai/heartbeat", {})

    async def main():
        bot = build_bot(core, discord, app_commands)
        loop = asyncio.get_running_loop()
        for signum in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(signum, lambda: asyncio.ensure_future(bot.close()))
            except (NotImplementedError, RuntimeError):
                pass
        async with bot:
            await bot.start(config["token"])
        if bot.config_error is not None:
            raise bot.config_error

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    started = time.monotonic()
    asyncio.run(main())
    LOG.info("Bridge stopped after %.0f seconds", time.monotonic() - started)

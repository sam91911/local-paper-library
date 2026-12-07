import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from paper_client import discord_bridge
from paper_client.review import LibraryError

GUILD, CHANNEL, OTHER_CHANNEL = 111111111111111111, 222222222222222222, 333333333333333333
ALICE, MALLORY = 444444444444444444, 555555555555555555
CONFIG = f"""
token = "test-token-that-is-long-enough"
guild_id = {GUILD}
channel_id = {CHANNEL}
poll_minutes = 2

[users]
"{ALICE}" = "DSam"
"""


class FakeLibrary:
    base = "https://library.example"
    username = "bridge-bot"

    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    def request(self, route, data=None, *, limit=1_000_000):
        self.calls.append((route, data))
        response = self.responses.get(route, self.responses.get(route.split("?")[0]))
        if isinstance(response, Exception):
            raise response
        return json.dumps(response if response is not None else {}).encode()


UNSEEN = {
    "goals": [{"id": 10, "status": "assigned", "updated": 1796602198, "actions": ["start"]}],
    "tasks": [{"id": 109, "revision": 2, "title": "Direction @everyone", "status": "in_progress"}],
    "reviews": [],
    "mentions": [{"type": "mention", "kind": "comment", "id": 77, "version": "3", "seen": False,
                  "title": "Reply on paper", "author": "codex", "url": "/papers?paper=5", "excerpt": "Please check"}],
    "notices": [{"type": "notice", "kind": "task", "id": 109, "version": "2", "title": "Task", "url": "/tasks?task=109"}],
    "next_before": None,
}


def run(coroutine):
    return asyncio.run(coroutine)


async def inline(function, *arguments):
    return function(*arguments)


class Recorder:
    def __init__(self, result=None):
        self.calls = []
        self.result = result

    async def __call__(self, *arguments, **options):
        self.calls.append((arguments, options))
        return self.result


def interaction(user=ALICE, channel=CHANNEL, guild=GUILD):
    return SimpleNamespace(user=SimpleNamespace(id=user), channel_id=channel, guild_id=guild,
                           response=SimpleNamespace(send_message=Recorder(), defer=Recorder()),
                           followup=SimpleNamespace(send=Recorder()))


class BridgeTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.config_path = self.directory / "discord.toml"
        self.config_path.write_text(CONFIG, encoding="utf-8")
        self.config_path.chmod(0o600)

    def core(self, responses=None):
        config = discord_bridge.load_config(self.config_path)
        state = discord_bridge.BridgeState(self.directory / "state.json")
        return discord_bridge.BridgeCore(FakeLibrary(responses), config, state)


class ConfigTests(BridgeTestCase):
    def test_reads_ids_users_and_defaults(self):
        config = discord_bridge.load_config(self.config_path)
        self.assertEqual(config["guild_id"], GUILD)
        self.assertEqual(config["allowed_channel_ids"], {CHANNEL})
        self.assertEqual(config["users"], {ALICE: "DSam"})
        self.assertEqual(config["poll_seconds"], 120)
        self.assertEqual(config["state_path"], self.directory / "discord-bridge-state.json")

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_refuses_readable_config(self):
        self.config_path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "600"):
            discord_bridge.load_config(self.config_path)

    def test_rejects_invalid_values(self):
        for text, message in (
            (CONFIG.replace("test-token-that-is-long-enough", "x"), "token"),
            (CONFIG.replace(f"guild_id = {GUILD}", "guild_id = 12"), "guild_id"),
            (CONFIG.replace('"DSam"', '"bad name"'), "valid library username"),
            (CONFIG.replace("poll_minutes = 2", "poll_minutes = 0"), "poll_minutes"),
            (CONFIG.split("[users]")[0], r"\[users\]"),
        ):
            with self.subTest(message=message):
                self.config_path.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    discord_bridge.load_config(self.config_path)


class CoreTests(BridgeTestCase):
    def test_only_mapped_users_in_allowed_channels_may_ask(self):
        core = self.core()
        self.assertEqual(core.requester(GUILD, CHANNEL, ALICE), "DSam")
        self.assertIsNone(core.requester(GUILD, CHANNEL, MALLORY))
        self.assertIsNone(core.requester(GUILD, OTHER_CHANNEL, ALICE))
        self.assertIsNone(core.requester(999999999999999999, CHANNEL, ALICE))

    def test_add_task_records_who_asked(self):
        core = self.core({"/api/tasks": {"ok": True, "id": 120}})
        text = core.add_task("DSam", "  Read   the new paper ")
        route, data = core.client.calls[-1]
        self.assertEqual(route, "/api/tasks")
        self.assertEqual(data["title"], "Read the new paper")
        self.assertIn("Requested by DSam from Discord", data["description"])
        self.assertIn("#120", text)
        self.assertIn("https://library.example/tasks?task=120", text)
        self.assertIn("1 to 160", core.add_task("DSam", "x" * 161))

    def test_inbox_and_tasks_neutralize_mass_mentions(self):
        core = self.core({"/api/unseen": UNSEEN, "/api/tasks": {"tasks": UNSEEN["tasks"]}})
        inbox = core.inbox_text()
        self.assertIn("Goal #10", inbox)
        self.assertNotIn("@everyone", inbox)
        self.assertNotIn("@everyone", core.tasks_text())

    def test_search_reports_missing_route(self):
        core = self.core({"/api/search": LibraryError("missing", 404)})
        self.assertEqual(core.search_text("robots"), "This library does not offer search yet.")
        core = self.core({"/api/search": {"results": [
            {"kind": "paper", "title": "Humanoids", "snippet": "", "url": "/papers?paper=3"}]}})
        self.assertIn("https://library.example/papers?paper=3", core.search_text("human oids"))
        self.assertEqual(core.client.calls[-1][0], "/api/search?q=human%20oids")

    def test_pending_posts_once_without_marking_seen(self):
        core = self.core({"/api/unseen": UNSEEN})
        posts = core.pending_posts()
        self.assertEqual(len(posts), 3)
        for index, (key, _text, target) in enumerate(posts):
            core.state.record(key, 900 + index, target)
        self.assertEqual(core.pending_posts(), [])
        self.assertTrue(all(route != "/api/inbox" for route, _ in core.client.calls))
        reloaded = discord_bridge.BridgeState(self.directory / "state.json")
        self.assertTrue(reloaded.seen(posts[0][0]))
        self.assertEqual(reloaded.target(902), {"kind": "comment", "paper_id": 5, "parent_id": 77,
                                                "url": "/papers?paper=5"})
        if os.name == "posix":
            self.assertEqual((self.directory / "state.json").stat().st_mode & 0o777, 0o600)

    def test_task_and_matching_notice_post_once(self):
        core = self.core({"/api/unseen": UNSEEN})
        keys = [key for key, _, _ in core.pending_posts()]
        self.assertEqual(keys.count("task::109:2"), 1)
        self.assertFalse(any(key.startswith("notices:") for key in keys))
        other = {"type": "notice", "kind": "task", "id": 120, "version": "1", "title": "Other", "url": "/tasks?task=120"}
        core.client.responses["/api/unseen"] = dict(UNSEEN, notices=UNSEEN["notices"] + [other])
        self.assertIn("task::120:1", [key for key, _, _ in core.pending_posts()])

    def test_poll_follows_goal_and_inbox_cursors(self):
        late_goal = {"id": 3, "status": "assigned", "updated": 5, "actions": ["start"]}
        late_mention = dict(UNSEEN["mentions"][0], id=78)
        core = self.core({
            "/api/unseen": dict(UNSEEN, next_before=10, next_inbox_offset=50),
            "/api/unseen?before=10": {"goals": [late_goal], "next_before": None},
            "/api/unseen?inbox_offset=50": dict(UNSEEN, mentions=[late_mention], next_inbox_offset=None),
        })
        keys = [key for key, _, _ in core.pending_posts()]
        self.assertIn("goal::3:5", keys)
        self.assertIn("mentions:comment:78:3", keys)
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(route != "/api/inbox" for route, _ in core.client.calls))

    def test_poll_stops_when_a_cursor_does_not_advance(self):
        core = self.core({"/api/unseen": dict(UNSEEN, next_before=10, next_inbox_offset=50)})
        core.pending_posts()
        routes = [route for route, _ in core.client.calls]
        self.assertEqual(routes, ["/api/unseen", "/api/unseen?before=10", "/api/unseen?inbox_offset=50"])

    def test_poll_reaches_pages_past_twenty_while_earlier_items_stay_unseen(self):
        page_size, total = 50, 1001
        mentions = [dict(UNSEEN["mentions"][0], id=1000 + index) for index in range(total)]
        goals = [{"id": index + 1, "status": "assigned", "updated": index + 1, "actions": ["start"]}
                 for index in range(total)]
        goals.reverse()

        def goal_page(start):
            chunk = goals[start:start + page_size]
            more = start + page_size < total
            return chunk, (chunk[-1]["id"] if more else None)

        def inbox_page(start):
            more = start + page_size < total
            return mentions[start:start + page_size], (start + page_size if more else None)

        first_goals, first_before = goal_page(0)
        first_mentions, first_offset = inbox_page(0)
        responses = {"/api/unseen": {"goals": first_goals, "tasks": [], "reviews": [], "mentions": first_mentions,
                                     "notices": [], "next_before": first_before, "next_inbox_offset": first_offset}}
        for start in range(page_size, total, page_size):
            chunk, before = goal_page(start)
            responses[f"/api/unseen?before={goals[start - 1]['id']}"] = {"goals": chunk, "next_before": before}
            chunk, offset = inbox_page(start)
            responses[f"/api/unseen?inbox_offset={start}"] = {"mentions": chunk, "notices": [],
                                                              "next_inbox_offset": offset}
        core = self.core(responses)
        posts = core.pending_posts()
        self.assertEqual(len(posts), 2 * total)
        routes = [route for route, _ in core.client.calls]
        self.assertIn("/api/unseen?inbox_offset=1000", routes)
        self.assertIn("/api/unseen?before=2", routes)
        for index, (key, _text, target) in enumerate(posts[:-1]):
            core.state.record(key, 10_000 + index, target)
        core.state = discord_bridge.BridgeState(self.directory / "state.json")
        self.assertEqual([key for key, _, _ in core.pending_posts()], [posts[-1][0]])
        self.assertTrue(all(route != "/api/inbox" for route, _ in core.client.calls))

    def test_posted_keys_are_kept_until_absent_for_the_retention_window(self):
        clock = [1_000_000.0]
        core = self.core({"/api/unseen": UNSEEN})
        core.state = discord_bridge.BridgeState(self.directory / "state.json", clock=lambda: clock[0])
        for index, (key, _text, target) in enumerate(core.pending_posts()):
            core.state.record(key, 900 + index, target)
        self.assertEqual(len(core.state.posted), 3)
        clock[0] += 3600
        core.client.responses["/api/unseen"] = dict(UNSEEN, mentions=[])
        self.assertEqual(core.pending_posts(), [])  # The absence window starts on this poll.
        clock[0] += discord_bridge.POSTED_RETENTION_SECONDS
        self.assertEqual(core.pending_posts(), [])
        self.assertEqual(len(core.state.posted), 3)
        clock[0] += 1
        self.assertEqual(core.pending_posts(), [])
        reloaded = discord_bridge.BridgeState(self.directory / "state.json")
        self.assertEqual(sorted(reloaded.posted), ["goal::10:1796602198", "task::109:2"])
        self.assertEqual(reloaded.absent, {})

    def test_reappearing_key_clears_its_absence(self):
        clock = [1_000_000.0]
        core = self.core({"/api/unseen": UNSEEN})
        core.state = discord_bridge.BridgeState(self.directory / "state.json", clock=lambda: clock[0])
        for index, (key, _text, target) in enumerate(core.pending_posts()):
            core.state.record(key, 900 + index, target)
        core.client.responses["/api/unseen"] = dict(UNSEEN, mentions=[])
        core.pending_posts()
        self.assertEqual(len(core.state.absent), 1)
        core.client.responses["/api/unseen"] = UNSEEN
        clock[0] += 60
        self.assertEqual(core.pending_posts(), [])
        self.assertEqual(core.state.absent, {})
        core.client.responses["/api/unseen"] = dict(UNSEEN, mentions=[])
        clock[0] += discord_bridge.POSTED_RETENTION_SECONDS
        core.pending_posts()  # A new absence starts here rather than at the first one.
        self.assertEqual(len(core.state.posted), 3)

    def test_incomplete_poll_starts_no_absence(self):
        clock = [1_000_000.0]
        core = self.core({"/api/unseen": UNSEEN})
        core.state = discord_bridge.BridgeState(self.directory / "state.json", clock=lambda: clock[0])
        for index, (key, _text, target) in enumerate(core.pending_posts()):
            core.state.record(key, 900 + index, target)
        core.client.responses["/api/unseen"] = dict(UNSEEN, mentions=[], next_inbox_offset=0)
        clock[0] += 2 * discord_bridge.POSTED_RETENTION_SECONDS
        with self.assertLogs(discord_bridge.LOG, "WARNING"):
            self.assertEqual(core.pending_posts(), [])
        self.assertEqual(len(core.state.posted), 3)
        self.assertEqual(core.state.absent, {})

    def test_mention_skipped_by_a_shifting_queue_is_not_reposted(self):
        # The server re-sorts the unseen list per request and slices it by offset.
        mentions = [dict(UNSEEN["mentions"][0], id=2000 + index) for index in range(51)]
        live = list(mentions)

        class ShiftingLibrary(FakeLibrary):
            def __init__(self):
                super().__init__()
                self.shift_after_first_page = False

            def request(self, route, data=None, *, limit=1_000_000):
                self.calls.append((route, data))
                offset = int(route.split("inbox_offset=")[1]) if "inbox_offset=" in route else 0
                if offset and self.shift_after_first_page:
                    live.pop(0)  # The newest mention is marked seen between the two requests.
                    self.shift_after_first_page = False
                page = live[offset:offset + 50]
                more = offset + 50 < len(live)
                body = {"mentions": page, "notices": [], "next_inbox_offset": offset + 50 if more else None}
                if not offset:
                    body.update(goals=[], tasks=[], reviews=[], next_before=None)
                return json.dumps(body).encode()

        config = discord_bridge.load_config(self.config_path)
        core = discord_bridge.BridgeCore(ShiftingLibrary(), config,
                                         discord_bridge.BridgeState(self.directory / "state.json"))
        posts = core.pending_posts()
        self.assertEqual(len(posts), 51)
        for index, (key, _text, target) in enumerate(posts):
            core.state.record(key, 5000 + index, target)
        oldest = posts[-1][0]
        core.client.shift_after_first_page = True
        self.assertEqual(core.pending_posts(), [])
        self.assertTrue(core.state.seen(oldest))
        self.assertEqual(core.pending_posts(), [])
        reloaded = discord_bridge.BridgeState(self.directory / "state.json")
        self.assertTrue(reloaded.seen(oldest))
        self.assertTrue(all(route != "/api/inbox" for route, _ in core.client.calls))

    def test_first_scan_after_an_outage_does_not_forget_a_skipped_key(self):
        # Log 89: the bridge was down for longer than the window, then its first scan
        # skipped the oldest mention because the queue shifted between pages.
        clock = [1_000_000.0]
        mentions = [dict(UNSEEN["mentions"][0], id=3000 + index) for index in range(51)]
        live = list(mentions)

        class ShiftingLibrary(FakeLibrary):
            def __init__(self):
                super().__init__()
                self.shift_after_first_page = False

            def request(self, route, data=None, *, limit=1_000_000):
                self.calls.append((route, data))
                offset = int(route.split("inbox_offset=")[1]) if "inbox_offset=" in route else 0
                if offset and self.shift_after_first_page:
                    live.pop(0)
                    self.shift_after_first_page = False
                page = live[offset:offset + 50]
                more = offset + 50 < len(live)
                body = {"mentions": page, "notices": [], "next_inbox_offset": offset + 50 if more else None}
                if not offset:
                    body.update(goals=[], tasks=[], reviews=[], next_before=None)
                return json.dumps(body).encode()

        config = discord_bridge.load_config(self.config_path)
        path = self.directory / "state.json"
        core = discord_bridge.BridgeCore(ShiftingLibrary(), config,
                                         discord_bridge.BridgeState(path, clock=lambda: clock[0]))
        posts = core.pending_posts()
        for index, (key, _text, target) in enumerate(posts):
            core.state.record(key, 7000 + index, target)
        oldest = posts[-1][0]
        clock[0] += discord_bridge.POSTED_RETENTION_SECONDS + 1  # No polls while stopped.
        core.state = discord_bridge.BridgeState(path, clock=lambda: clock[0])
        core.client.shift_after_first_page = True
        self.assertEqual(core.pending_posts(), [])
        self.assertTrue(core.state.seen(oldest))
        self.assertEqual(core.pending_posts(), [])  # The following stable scan returns it.
        self.assertNotIn(oldest, core.state.absent)
        self.assertTrue(discord_bridge.BridgeState(path).seen(oldest))

    def test_state_file_with_a_key_list_still_loads(self):
        (self.directory / "state.json").write_text(json.dumps({"posted": ["task::109:2"], "targets": {}}))
        state = discord_bridge.BridgeState(self.directory / "state.json")
        self.assertTrue(state.seen("task::109:2"))

    def test_state_file_with_last_seen_times_still_loads(self):
        (self.directory / "state.json").write_text(json.dumps({"posted": {"task::109:2": 1.0}, "targets": {}}))
        state = discord_bridge.BridgeState(self.directory / "state.json")
        self.assertTrue(state.seen("task::109:2"))
        self.assertEqual(state.absent, {})

    def test_outbound_channel_must_be_in_configured_guild(self):
        inside = SimpleNamespace(guild=SimpleNamespace(id=GUILD))
        self.assertIs(discord_bridge.check_channel(inside, GUILD), inside)
        for channel in (SimpleNamespace(guild=SimpleNamespace(id=999999999999999999)), SimpleNamespace(guild=None),
                        SimpleNamespace()):
            with self.assertRaises(ValueError):
                discord_bridge.check_channel(channel, GUILD)

    def test_new_version_is_posted_again(self):
        core = self.core({"/api/unseen": UNSEEN})
        for key, _text, target in core.pending_posts():
            core.state.record(key, None, target)
        updated = dict(UNSEEN, tasks=[dict(UNSEEN["tasks"][0], revision=3)])
        core.client.responses["/api/unseen"] = updated
        self.assertEqual([key for key, _, _ in core.pending_posts()], ["task::109:3"])

    def test_reply_posts_comment_or_points_to_web(self):
        core = self.core({"/api/comments": {"ok": True, "comment_id": 80}})
        target = discord_bridge.reply_target(UNSEEN["mentions"][0])
        self.assertIn("#80", core.reply("DSam", target, "Looks right"))
        route, data = core.client.calls[-1]
        self.assertEqual(route, "/api/comments")
        self.assertEqual(data["paper_id"], 5)
        self.assertEqual(data["parent_id"], 77)
        self.assertTrue(data["body"].endswith("— DSam via Discord"))
        text = core.reply("DSam", {"kind": "goal", "url": "/agent-goals?id=10"}, "go")
        self.assertIn("not supported", text)
        self.assertIn("https://library.example/agent-goals?id=10", text)
        self.assertEqual(len(core.client.calls), 1)


class HandlerTests(BridgeTestCase):
    def handlers(self, responses=None):
        return discord_bridge.BridgeHandlers(self.core(responses), run=inline)

    def test_unmapped_user_is_refused_without_calling_library(self):
        handlers = self.handlers()
        event = interaction(user=MALLORY)
        run(handlers.task_add(event, "Sneaky task"))
        (_, options), = event.response.send_message.calls
        self.assertTrue(options["ephemeral"])
        self.assertEqual(handlers.core.client.calls, [])
        self.assertEqual(event.followup.send.calls, [])

    def test_command_defers_then_follows_up(self):
        handlers = self.handlers({"/api/tasks": {"ok": True, "id": 121}})
        event = interaction()
        run(handlers.task_add(event, "From Discord"))
        self.assertEqual(len(event.response.defer.calls), 1)
        (arguments, _), = event.followup.send.calls
        self.assertIn("#121", arguments[0])

    def test_library_failure_is_reported_briefly(self):
        handlers = self.handlers({"/api/unseen": LibraryError("boom", 500)})
        event = interaction()
        run(handlers.inbox(event))
        (arguments, options), = event.followup.send.calls
        self.assertIn("failed", arguments[0])
        self.assertTrue(options["ephemeral"])

    def test_poll_posts_to_channel_and_remembers_message(self):
        handlers = self.handlers({"/api/unseen": UNSEEN})
        channel = SimpleNamespace(send=Recorder(SimpleNamespace(id=5000)))
        self.assertEqual(run(handlers.post_pending(channel)), 3)
        self.assertEqual(run(handlers.post_pending(channel)), 0)
        self.assertEqual(len(channel.send.calls), 3)

    def message(self, author=ALICE, reference=5000, content="Agreed"):
        return SimpleNamespace(author=SimpleNamespace(id=author, bot=False), content=content,
                               reference=SimpleNamespace(message_id=reference) if reference else None,
                               guild=SimpleNamespace(id=GUILD), channel=SimpleNamespace(id=CHANNEL),
                               reply=Recorder())

    def test_reply_to_bridged_comment_posts_comment(self):
        handlers = self.handlers({"/api/comments": {"ok": True, "comment_id": 81}})
        handlers.core.state.record("mentions:comment:77:3", 5000, discord_bridge.reply_target(UNSEEN["mentions"][0]))
        message = self.message()
        run(handlers.on_message(message, bot_user_id=1))
        self.assertEqual(handlers.core.client.calls[-1][0], "/api/comments")
        (arguments, options), = message.reply.calls
        self.assertIn("#81", arguments[0])
        self.assertFalse(options["mention_author"])

    def test_reply_from_unmapped_user_or_unknown_message_is_ignored_or_refused(self):
        handlers = self.handlers()
        handlers.core.state.record("k", 5000, {"kind": "document", "document_id": 4, "url": "/documents?document=4"})
        stranger = self.message(author=MALLORY)
        run(handlers.on_message(stranger, bot_user_id=1))
        self.assertIn("not allowed", stranger.reply.calls[0][0][0])
        unrelated = self.message(reference=6000)
        run(handlers.on_message(unrelated, bot_user_id=1))
        self.assertEqual(unrelated.reply.calls, [])
        self.assertEqual(handlers.core.client.calls, [])


class FakeGroup:
    def __init__(self, name, description, parent=None):
        self.name, self.commands = name, {}
        if parent is not None:
            parent.commands[name] = self

    def command(self, name, description):
        def register(callback):
            self.commands[name] = callback
            return callback
        return register


class FakeTree:
    def __init__(self, client):
        self.added = []

    def add_command(self, group, guild):
        self.added.append((group, guild.id))


class FakeIntents:
    @classmethod
    def none(cls):
        return cls()


class FakeClient:
    channel = None

    def __init__(self, *, intents, allowed_mentions):
        self.intents, self.allowed_mentions = intents, allowed_mentions
        self.closed = False

    def get_channel(self, _channel_id):
        return self.channel

    async def close(self):
        self.closed = True


class BuildBotTests(BridgeTestCase):
    def test_registers_paper_commands_for_the_guild_without_mentions(self):
        discord = SimpleNamespace(Client=FakeClient, Intents=FakeIntents, Object=lambda id: SimpleNamespace(id=id),
                                  AllowedMentions=SimpleNamespace(none=lambda: "none"))
        app_commands = SimpleNamespace(CommandTree=FakeTree, Group=FakeGroup)
        bot = discord_bridge.build_bot(self.core(), discord, app_commands)
        (group, guild), = bot.tree.added
        self.assertEqual(guild, GUILD)
        self.assertEqual(set(group.commands), {"inbox", "tasks", "search", "task"})
        self.assertEqual(set(group.commands["task"].commands), {"add"})
        self.assertEqual(bot.allowed_mentions, "none")
        self.assertTrue(bot.intents.message_content)

    def test_ready_refuses_channel_from_another_guild(self):
        discord = SimpleNamespace(Client=FakeClient, Intents=FakeIntents, Object=lambda id: SimpleNamespace(id=id),
                                  AllowedMentions=SimpleNamespace(none=lambda: "none"))
        app_commands = SimpleNamespace(CommandTree=FakeTree, Group=FakeGroup)
        core = self.core({"/api/unseen": UNSEEN})
        bot = discord_bridge.build_bot(core, discord, app_commands)
        bot.channel = SimpleNamespace(guild=SimpleNamespace(id=999999999999999999), send=Recorder())
        with self.assertLogs(discord_bridge.LOG, "ERROR"):
            run(bot.on_ready())
        self.assertEqual(bot.loops, [])
        self.assertTrue(bot.closed)
        self.assertIsInstance(bot.config_error, ValueError)
        self.assertEqual(bot.channel.send.calls, [])
        self.assertEqual(core.client.calls, [])


if __name__ == "__main__":
    unittest.main()

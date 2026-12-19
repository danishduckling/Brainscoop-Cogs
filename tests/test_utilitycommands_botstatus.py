import importlib.util
from enum import Enum
from pathlib import Path
import logging
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


def _load_botstatus_module():
    def decorator(*args, **kwargs):
        def decorate(func):
            return func

        return decorate

    def group(*args, **kwargs):
        def decorate(func):
            func.command = decorator
            return func

        return decorate

    class Cog:
        listener = staticmethod(decorator)

    class ActivityType(Enum):
        playing = 0
        listening = 1
        watching = 2
        competing = 3

    class Status(Enum):
        online = "online"
        idle = "idle"
        dnd = "dnd"
        offline = "offline"

    class Activity:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    class Streaming:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

    allowed_mentions = object()

    class AllowedMentions:
        @staticmethod
        def none():
            return allowed_mentions

    discord = types.ModuleType("discord")
    discord.ActivityType = ActivityType
    discord.Status = Status
    discord.Activity = Activity
    discord.Streaming = Streaming
    discord.AllowedMentions = AllowedMentions
    discord.app_commands = types.SimpleNamespace(describe=decorator)

    commands = types.ModuleType("redbot.core.commands")
    commands.Cog = Cog
    commands.hybrid_group = group
    commands.is_owner = decorator
    core = types.ModuleType("redbot.core")
    core.commands = commands
    redbot = types.ModuleType("redbot")
    redbot.core = core
    commons = types.ModuleType("red_commons")
    log = types.ModuleType("red_commons.logging")
    log.getLogger = logging.getLogger

    with patch.dict(
        sys.modules,
        {
            "discord": discord,
            "redbot": redbot,
            "redbot.core": core,
            "redbot.core.commands": commands,
            "red_commons": commons,
            "red_commons.logging": log,
        },
    ):
        spec = importlib.util.spec_from_file_location(
            "utilitycommands_botstatus_test",
            Path(__file__).resolve().parent.parent
            / "utilitycommands"
            / "commands"
            / "botstatus.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.allowed_mentions = allowed_mentions
        return module


class BotStatusCommandTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = _load_botstatus_module()

    def setUp(self):
        self.cog = self.module.BotStatusCommands()
        self.cog.bot = types.SimpleNamespace(
            wait_until_ready=AsyncMock(),
            change_presence=AsyncMock(),
        )
        self.cog.config = types.SimpleNamespace(
            bot_status=AsyncMock(),
        )
        self.cog.config.bot_status.set = AsyncMock()
        self.cog.config.bot_status.clear = AsyncMock()
        self.ctx = types.SimpleNamespace(interaction=None, send=AsyncMock())

    async def test_set_saves_and_applies_activity_status(self):
        await self.module.BotStatusCommands.set_watching_status(
            self.cog, self.ctx, "dnd", text="the community"
        )

        expected = {
            "activity": "watching",
            "status": "dnd",
            "text": "the community",
        }
        self.cog.config.bot_status.set.assert_awaited_once_with(expected)
        presence = self.cog.bot.change_presence.await_args.kwargs
        self.assertEqual(presence["status"], self.module.discord.Status.dnd)
        self.assertEqual(
            presence["activity"].kwargs,
            {
                "name": "the community",
                "type": self.module.discord.ActivityType.watching,
            },
        )

    async def test_streaming_saves_url_and_uses_online_presence(self):
        await self.module.BotStatusCommands.set_streaming_status(
            self.cog,
            self.ctx,
            "https://www.youtube.com/live/example",
            text="a live show",
        )

        expected = {
            "activity": "streaming",
            "status": "online",
            "text": "a live show",
            "url": "https://www.youtube.com/live/example",
        }
        self.cog.config.bot_status.set.assert_awaited_once_with(expected)
        presence = self.cog.bot.change_presence.await_args.kwargs
        self.assertEqual(presence["status"], self.module.discord.Status.online)
        self.assertEqual(
            presence["activity"].kwargs,
            {
                "name": "a live show",
                "url": "https://www.youtube.com/live/example",
            },
        )

    async def test_restore_waits_for_ready_and_reapplies_saved_status(self):
        saved = {"activity": "playing", "status": "idle", "text": "a game"}
        self.cog.config.bot_status.return_value = saved

        await self.cog.restore_bot_status()

        self.cog.bot.wait_until_ready.assert_awaited_once_with()
        self.cog.bot.change_presence.assert_awaited_once()

    async def test_rejects_an_invalid_stream_url_without_saving(self):
        await self.module.BotStatusCommands.set_streaming_status(
            self.cog, self.ctx, "youtube.example/live", text="a live show"
        )

        self.cog.config.bot_status.set.assert_not_awaited()
        self.cog.bot.change_presence.assert_not_awaited()
        self.ctx.send.assert_awaited_once_with(
            "❌ Provide a complete http or https stream URL.",
            ephemeral=False,
            allowed_mentions=self.module.allowed_mentions,
        )

    async def test_rejects_status_text_over_128_characters(self):
        await self.module.BotStatusCommands.set_playing_status(
            self.cog, self.ctx, "online", text="x" * 129
        )

        self.cog.config.bot_status.set.assert_not_awaited()
        self.cog.bot.change_presence.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()

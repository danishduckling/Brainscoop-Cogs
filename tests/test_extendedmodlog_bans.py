from collections import deque
import datetime
import importlib.util
import logging
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

try:
    import discord
except ImportError:
    discord = None


def _load_event_mixin():
    class Cog:
        @staticmethod
        def listener(*args, **kwargs):
            return lambda func: func

    commands = types.ModuleType("redbot.core.commands")
    commands.Cog = Cog
    commands.Context = object
    i18n = types.ModuleType("redbot.core.i18n")
    i18n.Translator = lambda *args: lambda text: text
    i18n.set_contextual_locales_from_guild = AsyncMock()
    core = types.ModuleType("redbot.core")
    core.Config = object
    core.commands = commands
    core.i18n = i18n
    core.modlog = types.ModuleType("redbot.core.modlog")
    bot = types.ModuleType("redbot.core.bot")
    bot.Red = object
    formatting = types.ModuleType("redbot.core.utils.chat_formatting")
    formatting.box = lambda text: f"```\n{text}\n```"
    formatting.humanize_list = lambda values: ", ".join(values)
    for name in ("format_perms_list", "humanize_timedelta", "inline", "pagify"):
        setattr(formatting, name, lambda value, *args, **kwargs: value)
    logger = types.ModuleType("red_commons.logging")
    logger.getLogger = logging.getLogger
    modules = {
        "redbot": types.ModuleType("redbot"),
        "redbot.core": core,
        "redbot.core.commands": commands,
        "redbot.core.i18n": i18n,
        "redbot.core.bot": bot,
        "redbot.core.utils": types.ModuleType("redbot.core.utils"),
        "redbot.core.utils.chat_formatting": formatting,
        "red_commons": types.ModuleType("red_commons"),
        "red_commons.logging": logger,
    }
    with patch.dict(sys.modules, modules):
        path = Path(__file__).resolve().parent.parent / "extendedmodlog" / "eventmixin.py"
        spec = importlib.util.spec_from_file_location("_extendedmodlog_test_eventmixin", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


@unittest.skipIf(discord is None, "discord.py is not installed")
class BanLoggingTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = _load_event_mixin()

    def setUp(self):
        self.guild = MagicMock()
        self.guild.id = 1
        self.guild.me.is_timed_out.return_value = False
        self.guild.text_channels = []
        self.user = types.SimpleNamespace(
            id=42, mention="<@42>", display_avatar="https://example.com/avatar.png"
        )
        self.channel = MagicMock()
        self.channel.permissions_for.return_value.embed_links = True
        self.channel.send = AsyncMock()
        self.cog = self.module.EventMixin()
        self.cog._ban_cache = {}
        self.cog.settings = {
            1: {
                "user_ban": {
                    "enabled": True,
                    "channel": None,
                    "colour": None,
                    "emoji": "hammer",
                    "embed": True,
                },
                "user_join": {"enabled": False},
                "user_left": {"enabled": True, "embed": True, "colour": None},
            }
        }
        self.cog.allowed_mentions = discord.AllowedMentions.none()
        self.cog.bot = MagicMock()
        self.cog.bot.cog_disabled_in_guild = AsyncMock(return_value=False)
        self.cog.is_ignored_user = AsyncMock(return_value=False)
        self.cog.is_ignored_mod = AsyncMock(return_value=False)
        self.cog.modlog_channel = AsyncMock(return_value=self.channel)
        self.cog.get_audit_log_entry = AsyncMock(return_value=None)

    async def test_embed_includes_matching_ban_details_and_black_colour(self):
        moderator = types.SimpleNamespace(mention="<@99>")
        self.cog.get_audit_log_entry.return_value = types.SimpleNamespace(
            user=moderator, reason="Spam"
        )

        await self.cog.on_member_ban(self.guild, self.user)

        self.cog.modlog_channel.assert_awaited_once_with(self.guild, "user_ban")
        audit_call = self.cog.get_audit_log_entry.await_args
        self.assertEqual(audit_call.args, (self.guild, self.user, discord.AuditLogAction.ban))
        self.assertIsInstance(audit_call.kwargs["after"], datetime.datetime)
        kwargs = self.channel.send.await_args.kwargs
        embed = kwargs["embed"]
        fields = {field.name: field.value for field in embed.fields}
        self.assertEqual(embed.colour, discord.Colour(0x000000))
        self.assertEqual(fields["Member"], "<@42>")
        self.assertIn("42", fields["Member ID"])
        self.assertEqual(fields["Banned by"], "<@99>")
        self.assertEqual(fields["Reason"], "Spam")
        self.assertIn("has been banned", embed.author.name)
        self.assertIs(kwargs["allowed_mentions"], self.cog.allowed_mentions)

    async def test_audit_failure_still_logs_user_without_attribution(self):
        response = types.SimpleNamespace(status=403, reason="Forbidden")
        self.cog.get_audit_log_entry.side_effect = discord.Forbidden(response, "no permission")

        with self.assertLogs("red.trusty-cogs.ExtendedModLog", level="WARNING"):
            await self.cog.on_member_ban(self.guild, self.user)

        fields = {field.name for field in self.channel.send.await_args.kwargs["embed"].fields}
        self.assertIn("Member", fields)
        self.assertNotIn("Banned by", fields)
        self.assertNotIn("Reason", fields)

    async def test_ban_audit_lookup_uses_newest_recent_matching_entry(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        old = types.SimpleNamespace(
            action=discord.AuditLogAction.ban,
            created_at=now - datetime.timedelta(seconds=30),
            target=self.user,
            reason="Old ban",
        )
        previous = types.SimpleNamespace(
            action=discord.AuditLogAction.ban,
            created_at=now - datetime.timedelta(seconds=8),
            target=self.user,
            reason="Previous ban",
        )
        recent = types.SimpleNamespace(
            action=discord.AuditLogAction.ban,
            created_at=now - datetime.timedelta(seconds=1),
            target=self.user,
            reason="Current ban",
        )
        self.guild.me.guild_permissions.view_audit_log = True
        self.cog.audit_log = {1: deque([old, previous, recent])}
        with patch.object(self.module.asyncio, "sleep", new_callable=AsyncMock):
            with patch.object(self.module.logger, "trace", create=True):
                result = await self.module.EventMixin.get_audit_log_entry(
                    self.cog,
                    self.guild,
                    self.user,
                    discord.AuditLogAction.ban,
                    after=now - datetime.timedelta(seconds=10),
                )
        self.assertIs(result, recent)

    async def test_stale_ban_audit_entries_are_not_attributed(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        old = types.SimpleNamespace(
            action=discord.AuditLogAction.ban,
            created_at=now - datetime.timedelta(seconds=30),
            target=self.user,
            reason="Old ban",
        )

        async def old_entries(*args, **kwargs):
            yield old

        self.guild.me.guild_permissions.view_audit_log = True
        self.guild.audit_logs = old_entries
        self.cog.audit_log = {1: deque([old])}
        with patch.object(self.module.asyncio, "sleep", new_callable=AsyncMock):
            result = await self.module.EventMixin.get_audit_log_entry(
                self.cog,
                self.guild,
                self.user,
                discord.AuditLogAction.ban,
                after=now - datetime.timedelta(seconds=10),
            )
        self.assertIsNone(result)

    async def test_text_fallback_includes_available_details(self):
        self.cog.get_audit_log_entry.return_value = types.SimpleNamespace(
            user="Moderator", reason="Spam"
        )

        for embed_allowed, embed_enabled in ((False, True), (True, False)):
            self.channel.permissions_for.return_value.embed_links = embed_allowed
            self.cog.settings[1]["user_ban"]["embed"] = embed_enabled
            await self.cog.on_member_ban(self.guild, self.user)
            args = self.channel.send.await_args
            self.assertIn("was banned", args.args[0])
            self.assertIn("Moderator", args.args[0])
            self.assertIn("Spam", args.args[0])
            self.assertIs(args.kwargs["allowed_mentions"], self.cog.allowed_mentions)

    async def test_custom_ban_colour_is_used(self):
        self.cog.settings[1]["user_ban"]["colour"] = 0x123456
        await self.cog.on_member_ban(self.guild, self.user)
        embed = self.channel.send.await_args.kwargs["embed"]
        self.assertEqual(embed.colour.value, 0x123456)

    async def test_cached_member_join_date_is_shown_when_available(self):
        self.user.joined_at = datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)
        await self.cog.on_member_ban(self.guild, self.user)
        fields = {field.name for field in self.channel.send.await_args.kwargs["embed"].fields}
        self.assertIn("Member since:", fields)

    async def test_ignored_moderator_does_not_send(self):
        self.cog.get_audit_log_entry.return_value = types.SimpleNamespace(
            user=types.SimpleNamespace(id=99), reason="Spam"
        )
        self.cog.is_ignored_mod.return_value = True
        await self.cog.on_member_ban(self.guild, self.user)
        self.channel.send.assert_not_awaited()

    async def test_disabled_and_ignored_events_do_not_send(self):
        self.cog.settings[1]["user_ban"]["enabled"] = False
        await self.cog.on_member_ban(self.guild, self.user)
        self.cog.settings[1]["user_ban"]["enabled"] = True
        self.cog.is_ignored_user.return_value = True
        await self.cog.on_member_ban(self.guild, self.user)
        self.channel.send.assert_not_awaited()
        self.cog.get_audit_log_entry.assert_not_awaited()

    async def test_ban_suppresses_duplicate_leave_and_clears_cache(self):
        member = types.SimpleNamespace(id=42, guild=self.guild)
        await self.cog.on_member_ban(self.guild, self.user)
        with patch.object(self.module.asyncio, "sleep", new_callable=AsyncMock):
            await self.cog.on_member_remove(member)
        self.assertEqual(self.channel.send.await_count, 1)
        self.assertNotIn(42, self.cog._ban_cache[1])

    async def test_rejoin_clears_old_ban_even_when_join_logging_disabled(self):
        self.cog._ban_cache[1] = [42]
        member = types.SimpleNamespace(
            id=42,
            guild=self.guild,
            joined_at=None,
            mention="<@42>",
            display_avatar="https://example.com/avatar.png",
        )
        await self.cog.on_member_join(member)
        with patch.object(self.module.asyncio, "sleep", new_callable=AsyncMock):
            await self.cog.on_member_remove(member)
        self.cog.modlog_channel.assert_awaited_once_with(self.guild, "user_left")
        self.channel.send.assert_awaited_once()

    async def test_event_converter_accepts_member_ban(self):
        result = await self.module.EventChooser().convert(None, "member_ban")
        self.assertEqual(result, "user_ban")

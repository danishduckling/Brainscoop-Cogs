import asyncio
import importlib.util
import logging
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

try:
    import discord
    from discord.ext import commands as discord_commands
except ImportError:
    discord = None


if discord is not None:
    class RedLikeCommand(discord_commands.Command):
        async def can_run(self, ctx, *, check_all_parents=False):
            if not check_all_parents:
                raise AssertionError("Parent permission checks are required")
            return await super().can_run(ctx)

        def is_enabled(self, guild):
            return self.enabled


def _load_cog():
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
        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__()

    commands = types.ModuleType("redbot.core.commands")
    commands.Cog = Cog
    commands.hybrid_group = group
    commands.guild_only = decorator
    commands.admin_or_permissions = decorator
    commands.Context = discord_commands.Context
    commands.CheckFailure = discord_commands.CheckFailure
    commands.DisabledCommand = discord_commands.DisabledCommand
    core = types.ModuleType("redbot.core")
    core.commands = commands
    core.Config = object
    redbot = types.ModuleType("redbot")
    redbot.core = core
    commons = types.ModuleType("red_commons")
    log = types.ModuleType("red_commons.logging")
    log.getLogger = logging.getLogger
    with patch.dict(
        sys.modules,
        {
            "redbot": redbot,
            "redbot.core": core,
            "redbot.core.commands": commands,
            "red_commons": commons,
            "red_commons.logging": log,
        },
    ):
        spec = importlib.util.spec_from_file_location(
            "restrictedaccess._review_test_cog",
            Path(__file__).resolve().parent.parent / "restrictedaccess" / "restrictedaccess.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class Requests:
    def __init__(self, value):
        self.value = value

    def __call__(self):
        return self

    def __await__(self):
        async def get():
            return self.value
        return get().__await__()

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *args):
        return False


class ConfigValue(Requests):
    async def set(self, value):
        self.value = value


@unittest.skipIf(discord is None, "discord.py is not installed")
class DenialWorkflowTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = _load_cog()

    def setUp(self):
        self.request_id = "1234567890abcdef"
        self.request = {
            "user_id": 11,
            "reason": "Hello there",
            "created_at": 1,
            "status": "pending",
        }
        self.requests = {self.request_id: self.request}
        self.guild_config = MagicMock()
        self.guild_config.requests = Requests(self.requests)
        self.guild_config.restricted_channel_id = AsyncMock(return_value=20)
        self.cog = self.module.RestrictedAccess.__new__(self.module.RestrictedAccess)
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = self.guild_config
        self.cog._review_locks = {}
        self.cog._submission_locks = {}
        self.cog._can_moderate = AsyncMock(return_value=True)
        self.cog._update_thread_decision = AsyncMock(return_value=True)

        self.member = MagicMock()
        self.member.id = 11
        self.member.mention = "<@11>"
        self.member.top_role = 5
        self.member.remove_roles = AsyncMock()
        self.moderator = MagicMock()
        self.moderator.id = 12
        self.moderator.top_role = 10
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = 20
        self.channel.permissions_for.return_value = types.SimpleNamespace(
            view_channel=True,
            read_message_history=True,
            send_messages_in_threads=True,
            create_private_threads=True,
            manage_threads=True,
        )
        self.thread = MagicMock(spec=discord.Thread)
        self.thread.id = 30
        self.thread.parent_id = 20
        self.thread.type = discord.ChannelType.private_thread
        self.thread.archived = False
        self.thread.locked = False
        self.thread.mention = "<#30>"
        self.thread.add_user = AsyncMock()
        self.thread.send = AsyncMock(return_value=types.SimpleNamespace(id=40))
        self.thread.edit = AsyncMock()
        self.channel.create_thread = AsyncMock(return_value=self.thread)
        self.guild = MagicMock()
        self.guild.id = 1
        self.guild.owner_id = 99
        self.guild.get_channel.return_value = self.channel
        self.guild.get_thread.return_value = self.thread
        self.guild.get_member.return_value = self.member
        self.guild.fetch_member = AsyncMock(return_value=self.member)
        self.review_message = MagicMock()
        self.review_message.edit = AsyncMock()
        self.interaction = MagicMock()
        self.interaction.guild = self.guild
        self.interaction.channel = self.thread
        self.interaction.channel_id = self.thread.id
        self.interaction.user = self.moderator
        self.interaction.message = self.review_message
        self.interaction.response.send_message = AsyncMock()
        self.interaction.response.send_modal = AsyncMock()
        self.interaction.response.defer = AsyncMock()
        self.interaction.followup.send = AsyncMock()

    def setup_request_submission(self):
        self.interaction.user = self.member
        self.member.roles = [types.SimpleNamespace(id=70)]
        self.guild_config.restricted_role_id = AsyncMock(return_value=70)
        self.guild_config.review_channel_id = AsyncMock(return_value=self.channel.id)
        self.request["review_channel_id"] = self.channel.id
        self.request["review_message_id"] = 50
        self.channel.fetch_message = AsyncMock(return_value=self.review_message)
        self.channel.send = AsyncMock(return_value=types.SimpleNamespace(id=51))

    async def test_missing_channel_errors_offer_configuration(self):
        self.guild_config.restricted_channel_id.return_value = None
        with self.assertLogs("red.brainscoop-cogs.restrictedaccess", level="WARNING"):
            await self.cog._finish_review(
                self.interaction,
                self.request_id,
                approve=False,
                denial_reason="Not approved",
                review_message=self.review_message,
            )
        response = self.interaction.followup.send.await_args
        self.assertTrue(response.kwargs["ephemeral"])
        button = response.kwargs["view"].children[0]
        self.assertIsInstance(button, self.module.ConfigureRestrictedChannelButton)
        self.assertEqual(self.request["status"], "pending")
        await button.callback(self.interaction)
        selector = self.interaction.response.send_message.await_args.kwargs["view"].children[0]
        self.assertIsInstance(selector, self.module.RestrictedChannelSelect)

        with self.assertLogs("red.brainscoop-cogs.restrictedaccess", level="WARNING"):
            await self.cog._submit_followup(
                self.interaction, self.request_id, "A question", self.review_message
            )
        self.assertIsInstance(
            self.interaction.followup.send.await_args.kwargs["view"].children[0],
            self.module.ConfigureRestrictedChannelButton,
        )

    async def test_channel_selector_checks_permission_and_does_not_replace_configuration(self):
        self.guild_config.restricted_channel_id.return_value = None
        self.cog.bot = MagicMock(can_run=AsyncMock(return_value=True))
        self.moderator.authorized = False
        calls = []

        async def set_channel(ctx, channel):
            calls.append((ctx.author, ctx.interaction, channel))

        command = RedLikeCommand(set_channel, name="channel")
        command.add_check(lambda ctx: ctx.author.authorized)
        self.cog.set_restricted_channel = command
        selector = self.module.RestrictedChannelSelect(self.cog, self.guild.id, self.moderator.id)
        selector._values = [types.SimpleNamespace(id=self.channel.id)]

        await selector.callback(self.interaction)
        self.assertEqual(calls, [])
        self.assertIn("permission", self.interaction.response.send_message.await_args.args[0])

        self.moderator.authorized = True
        self.interaction.user = MagicMock(id=99, authorized=True)
        await selector.callback(self.interaction)
        self.assertEqual(calls, [])
        self.interaction.user = self.moderator
        self.guild_config.restricted_channel_id.return_value = 55
        await selector.callback(self.interaction)
        self.assertEqual(calls, [])
        self.assertIn("already configured", self.interaction.response.send_message.await_args.args[0])

        self.guild_config.restricted_channel_id.return_value = None
        await selector.callback(self.interaction)
        self.assertEqual(calls, [(self.moderator, self.interaction, self.channel)])
        await selector.callback(self.interaction)
        self.assertEqual(len(calls), 1)

    async def test_existing_review_card_prevents_duplicate_request(self):
        self.setup_request_submission()
        await self.cog._submit_request(self.interaction, "I would like to join.")
        self.channel.send.assert_not_awaited()
        self.assertIn("already have a request", self.interaction.followup.send.await_args.args[0])

    def clear_requests_context(self):
        ctx = MagicMock()
        ctx.guild = self.guild
        ctx.author = self.moderator
        ctx.interaction = None
        ctx.send = AsyncMock()
        return ctx

    async def test_clear_pending_request_allows_new_request_and_preserves_history(self):
        self.setup_request_submission()
        ctx = self.clear_requests_context()
        self.requests["old"] = dict(self.request, status="approved")
        self.requests["other"] = dict(self.request, user_id=99)
        response = MagicMock(status=404, reason="Not Found")
        self.channel.fetch_message.side_effect = discord.NotFound(response, "deleted")
        await self.cog.clear_requests(ctx, self.member)
        self.assertEqual(self.request["status"], "cleared")
        self.assertEqual(self.requests["old"]["status"], "approved")
        self.assertEqual(self.requests["other"]["status"], "pending")
        self.assertIn("1", ctx.send.await_args.args[0])
        await self.cog._submit_request(self.interaction, "I would still like to join.")
        self.channel.send.assert_awaited_once()
        self.assertEqual(sum(r["status"] == "pending" for r in self.requests.values()), 2)

    async def test_only_authorized_moderators_can_clear_requests(self):
        self.cog._can_moderate.return_value = False
        ctx = self.clear_requests_context()
        await self.cog.clear_requests(ctx, self.member)
        self.assertEqual(self.request["status"], "pending")
        self.assertIn("aren't authorized", ctx.send.await_args.args[0])

    async def test_clearing_disables_existing_review_card(self):
        self.setup_request_submission()
        ctx = self.clear_requests_context()
        await self.cog.clear_requests(ctx, self.member)
        view = self.review_message.edit.await_args.kwargs["view"]
        self.assertTrue(all(item.disabled for item in view.children))
        self.assertIn("Cleared", self.review_message.edit.await_args.kwargs["embed"].description)

    async def test_clear_warns_if_review_card_cannot_be_updated(self):
        self.setup_request_submission()
        ctx = self.clear_requests_context()
        response = MagicMock(status=403, reason="Forbidden")
        self.channel.fetch_message.side_effect = discord.Forbidden(response, "missing access")
        await self.cog.clear_requests(ctx, self.member)
        self.assertEqual(self.request["status"], "cleared")
        self.assertIn("couldn't update", ctx.send.await_args.args[0])

    async def test_cleared_request_thread_can_be_resolved_but_not_restore_access(self):
        self.request["status"] = "cleared"
        self.request["review_thread_id"] = self.thread.id
        await self.module.ModeratorActionsButton(self.cog).callback(self.interaction)
        view = self.interaction.response.send_message.await_args.kwargs["view"]
        self.assertEqual([item.action for item in view.children], ["resolve"])
        await self.cog._resolve_thread(self.interaction, action="restore")
        self.member.remove_roles.assert_not_awaited()
        await self.cog._resolve_thread(self.interaction, action="resolve")
        self.thread.edit.assert_awaited_once_with(
            archived=True, locked=True, reason="Access review resolved"
        )

    async def test_clear_does_not_override_concurrent_review_decision(self):
        ctx = self.clear_requests_context()
        lock = asyncio.Lock()
        self.cog._review_locks[(self.guild.id, self.request_id)] = lock
        await lock.acquire()
        task = asyncio.create_task(self.cog.clear_requests(ctx, self.member))
        await asyncio.sleep(0)
        self.request["status"] = "approved"
        lock.release()
        await task
        self.assertEqual(self.request["status"], "approved")
        self.assertIn("no pending requests", ctx.send.await_args.args[0])

    async def test_cleared_review_card_cannot_apply_a_stale_decision(self):
        ctx = self.clear_requests_context()
        await self.cog.clear_requests(ctx, self.member)
        await self.cog._review_request(self.interaction, self.request_id, approve=True)
        self.member.remove_roles.assert_not_awaited()
        self.assertEqual(self.request["status"], "cleared")
        self.assertIn("already been reviewed", self.interaction.followup.send.await_args.args[0])

    async def test_deny_button_asks_for_reason_before_changing_request(self):
        await self.cog._review_request(self.interaction, self.request_id, approve=False)

        self.assertIsInstance(
            self.interaction.response.send_modal.await_args.args[0],
            self.module.DenialReasonModal,
        )
        self.assertEqual(self.request["status"], "pending")
        self.channel.create_thread.assert_not_awaited()

    async def test_denial_creates_private_thread_with_reason_and_persists_result(self):
        await self.cog._review_request(
            self.interaction,
            self.request_id,
            approve=False,
            denial_reason="Please update your nickname, @everyone.\n\nThen reply here.",
        )

        kwargs = self.channel.create_thread.await_args.kwargs
        self.assertEqual(kwargs["type"], discord.ChannelType.private_thread)
        self.assertFalse(kwargs["invitable"])
        self.thread.add_user.assert_any_await(self.member)
        self.thread.add_user.assert_any_await(self.moderator)
        content = self.thread.send.await_args.args[0]
        self.assertIn(
            "> Please update your nickname, @\u200beveryone.\n> \n> Then reply here.", content
        )
        self.assertIn("\n\n**What happens next?**", content)
        self.assertIn(
            "Your request does not pause or cancel any ban deadline already announced "
            "in the restricted channel.",
            content,
        )
        self.assertNotIn("@everyone", content)
        self.assertIsInstance(
            self.thread.send.await_args.kwargs["view"], self.module.ResolveThreadView
        )
        self.assertEqual(self.request["status"], "denied")
        self.assertEqual(self.request["denial_message_id"], 40)
        self.member.remove_roles.assert_not_called()
        self.review_message.edit.assert_awaited_once()

    async def test_configured_channel_is_fetched_when_absent_from_cache(self):
        self.guild.get_channel.return_value = None
        self.guild.fetch_channel = AsyncMock(return_value=self.channel)
        await self.cog._review_request(
            self.interaction, self.request_id, approve=False, denial_reason="Not yet"
        )
        self.guild.fetch_channel.assert_awaited_once_with(self.channel.id)
        self.assertEqual(self.request["status"], "denied")

    async def test_followup_fetches_configured_channel_when_absent_from_cache(self):
        self.guild.get_channel.return_value = None
        self.guild.fetch_channel = AsyncMock(return_value=self.channel)
        await self.cog._submit_followup(
            self.interaction, self.request_id, "A question", self.review_message
        )
        self.guild.fetch_channel.assert_awaited_once_with(self.channel.id)
        self.assertEqual(self.request["status"], "pending")
        self.assertEqual(self.request["followups"][0]["question"], "A question")

    async def test_missing_channel_and_inaccessible_channel_report_distinct_problems(self):
        self.guild_config.restricted_channel_id.return_value = None
        await self.cog._review_request(
            self.interaction, self.request_id, approve=False, denial_reason="Not yet"
        )
        self.assertIn("not configured", self.interaction.followup.send.await_args.args[0])

        self.guild_config.restricted_channel_id.return_value = self.channel.id
        self.guild.get_channel.return_value = None
        response = MagicMock(status=403, reason="Forbidden")
        self.guild.fetch_channel = AsyncMock(
            side_effect=discord.Forbidden(response, "missing access")
        )
        await self.cog._review_request(
            self.interaction, self.request_id, approve=False, denial_reason="Not yet"
        )
        self.assertIn("20", self.interaction.followup.send.await_args.args[0])
        self.assertIn("View Channel", self.interaction.followup.send.await_args.args[0])
        self.assertEqual(self.request["status"], "pending")

    async def test_deleted_configured_channel_is_not_reported_as_unconfigured(self):
        self.guild.get_channel.return_value = None
        response = MagicMock(status=404, reason="Not Found")
        self.guild.fetch_channel = AsyncMock(side_effect=discord.NotFound(response, "deleted"))
        await self.cog._review_request(
            self.interaction, self.request_id, approve=False, denial_reason="Not yet"
        )
        message = self.interaction.followup.send.await_args.args[0]
        self.assertIn("ID 20", message)
        self.assertIn("no longer exists", message)
        self.assertEqual(self.request["status"], "pending")

    async def test_status_distinguishes_uncached_channel_from_missing_configuration(self):
        self.guild.get_channel.return_value = None
        self.guild_config.restricted_role_id = AsyncMock(return_value=None)
        self.guild_config.review_channel_id = AsyncMock(return_value=None)
        self.guild_config.staff_role_id = AsyncMock(return_value=None)
        self.guild_config.next_notice_at = AsyncMock(return_value=None)
        self.guild_config.ban_at = AsyncMock(return_value=None)
        ctx = MagicMock()
        ctx.guild = self.guild
        ctx.interaction = None
        ctx.send = AsyncMock()
        await self.cog.restricted(ctx)
        message = ctx.send.await_args.args[0]
        self.assertIn("Channel: ID 20 (not in cache)", message)
        self.assertIn("Restricted role: Not configured", message)

    def setup_channel_command(self):
        self.guild_config.restricted_channel_id = AsyncMock(return_value=None)
        self.guild_config.restricted_channel_id.set = AsyncMock()
        self.guild_config.restricted_message_id = AsyncMock(return_value=None)
        self.guild_config.restricted_message_id.set = AsyncMock()
        self.channel.permissions_for.return_value = types.SimpleNamespace(
            view_channel=True, send_messages=True, embed_links=True,
            manage_messages=False, pin_messages=True
        )
        self.channel.mention = "<#20>"
        message = MagicMock()
        message.id = 42
        message.pin = AsyncMock()
        message.delete = AsyncMock()
        self.channel.send = AsyncMock(return_value=message)
        self.cog._initialize_schedule = AsyncMock()
        ctx = MagicMock()
        ctx.guild = self.guild
        ctx.interaction = None
        ctx.send = AsyncMock()
        return ctx, message

    async def test_channel_setup_saves_after_posting_and_pinning(self):
        ctx, message = self.setup_channel_command()
        await self.cog.set_restricted_channel(ctx, self.channel)
        message.pin.assert_awaited_once()
        self.guild_config.restricted_channel_id.set.assert_awaited_once_with(20)
        self.guild_config.restricted_message_id.set.assert_awaited_once_with(42)
        self.assertIn("set to", ctx.send.await_args.args[0])

    async def test_channel_setup_reports_missing_pin_permission_before_posting(self):
        ctx, message = self.setup_channel_command()
        permissions = self.channel.permissions_for.return_value
        permissions.manage_messages = True
        permissions.pin_messages = False
        await self.cog.set_restricted_channel(ctx, self.channel)
        self.channel.send.assert_not_awaited()
        self.guild_config.restricted_channel_id.set.assert_not_awaited()
        self.assertIn("Pin Messages", ctx.send.await_args.args[0])

    async def test_channel_setup_allows_older_discord_py_without_pin_flag(self):
        ctx, message = self.setup_channel_command()
        del self.channel.permissions_for.return_value.pin_messages
        await self.cog.set_restricted_channel(ctx, self.channel)
        message.pin.assert_awaited_once()
        self.guild_config.restricted_channel_id.set.assert_awaited_once_with(20)

    async def test_failed_pin_removes_post_and_explains_channel_was_not_saved(self):
        ctx, message = self.setup_channel_command()
        response = MagicMock(status=403, reason="Forbidden")
        message.pin.side_effect = discord.Forbidden(response, "missing permission")
        await self.cog.set_restricted_channel(ctx, self.channel)
        self.channel.send.assert_awaited_once()
        message.delete.assert_awaited_once()
        self.guild_config.restricted_channel_id.set.assert_not_awaited()
        self.assertIn("couldn't pin", ctx.send.await_args.args[0])
        self.assertIn("not changed", ctx.send.await_args.args[0])
        self.assertIn("Pin Messages", ctx.send.await_args.args[0])

    async def test_failed_pin_cleanup_reports_stray_message(self):
        ctx, message = self.setup_channel_command()
        response = MagicMock(status=403, reason="Forbidden")
        message.pin.side_effect = discord.Forbidden(response, "missing permission")
        message.delete.side_effect = discord.Forbidden(response, "missing permission")
        await self.cog.set_restricted_channel(ctx, self.channel)
        self.guild_config.restricted_channel_id.set.assert_not_awaited()
        self.assertIn("delete the unpinned instructions manually", ctx.send.await_args.args[0])

    async def test_failed_delivery_stays_pending_and_reuses_thread_on_retry(self):
        response = MagicMock(status=403, reason="Forbidden")
        self.thread.send.side_effect = discord.Forbidden(response, "missing permission")
        await self.cog._review_request(
            self.interaction, self.request_id, approve=False, denial_reason="Not yet"
        )
        self.assertEqual(self.request["status"], "pending")
        self.assertEqual(self.request["review_thread_id"], self.thread.id)
        self.thread.send.side_effect = None
        await self.cog._review_request(
            self.interaction, self.request_id, approve=False, denial_reason="Not yet"
        )
        self.channel.create_thread.assert_awaited_once()
        self.assertEqual(self.request["status"], "denied")

    async def test_only_moderators_can_lock_and_archive_a_review_thread(self):
        self.request["denial_thread_id"] = self.thread.id
        self.request["status"] = "denied"
        self.cog._can_moderate.return_value = False
        await self.cog._resolve_thread(self.interaction)
        self.thread.edit.assert_not_awaited()

        self.cog._can_moderate.return_value = True
        await self.cog._resolve_thread(self.interaction)
        self.thread.edit.assert_awaited_once_with(
            archived=True, locked=True, reason="Access review resolved"
        )

    async def test_moderator_actions_are_only_offered_privately_to_staff(self):
        self.request.update(status="denied", denial_thread_id=self.thread.id)
        button = self.module.ModeratorActionsButton(self.cog)
        self.cog._can_moderate.return_value = False
        await button.callback(self.interaction)
        self.interaction.response.send_message.assert_awaited_once()
        self.assertNotIn("view", self.interaction.response.send_message.await_args.kwargs)

        self.cog._can_moderate.return_value = True
        await button.callback(self.interaction)
        kwargs = self.interaction.response.send_message.await_args.kwargs
        self.assertTrue(kwargs["ephemeral"])
        self.assertIsInstance(kwargs["view"], self.module.ThreadActionsView)

    async def test_followup_button_opens_form_without_changing_request(self):
        button = self.module.FollowupButton(self.cog, self.request_id)
        await button.callback(self.interaction)
        self.assertIsInstance(
            self.interaction.response.send_modal.await_args.args[0], self.module.FollowupModal
        )
        self.assertEqual(self.request["status"], "pending")
        self.channel.create_thread.assert_not_awaited()

    async def test_followup_opens_private_thread_without_denying(self):
        await self.cog._submit_followup(
            self.interaction,
            self.request_id,
            "A question for @everyone\nPlease tell us more.",
            self.review_message,
        )
        self.assertEqual(self.request["status"], "pending")
        self.assertEqual(self.request["review_thread_id"], self.thread.id)
        self.assertEqual(
            self.request["followups"][0]["question"],
            "A question for @everyone\nPlease tell us more.",
        )
        content = self.thread.send.await_args.args[0]
        self.assertIn("> A question for @\u200beveryone\n> Please tell us more.", content)
        self.assertIn("\n\n**What happens next?**", content)
        self.assertIn(
            "Your request does not pause or cancel any ban deadline already announced "
            "in the restricted channel.",
            content,
        )
        self.assertNotIn("@everyone", content)
        self.member.remove_roles.assert_not_called()
        view = self.review_message.edit.await_args.kwargs["view"]
        self.assertFalse(any(child.disabled for child in view.children))

    async def test_denial_after_followup_reuses_thread(self):
        await self.cog._submit_followup(
            self.interaction, self.request_id, "Can you tell us more?", self.review_message
        )
        await self.cog._review_request(
            self.interaction, self.request_id, approve=False, denial_reason="Not yet"
        )
        self.channel.create_thread.assert_awaited_once()
        self.assertEqual(self.thread.send.await_count, 2)
        self.assertEqual(self.request["status"], "denied")

    async def test_followup_failure_keeps_pending_and_reuses_thread(self):
        response = MagicMock(status=403, reason="Forbidden")
        self.thread.send.side_effect = discord.Forbidden(response, "missing permission")
        await self.cog._submit_followup(
            self.interaction, self.request_id, "Can you tell us more?", self.review_message
        )
        self.assertEqual(self.request["status"], "pending")
        self.thread.send.side_effect = None
        await self.cog._submit_followup(
            self.interaction, self.request_id, "Can you tell us more?", self.review_message
        )
        self.channel.create_thread.assert_awaited_once()
        self.assertEqual(len(self.request["followups"]), 1)

    async def test_pending_thread_can_restore_but_cannot_kick(self):
        self.request["review_thread_id"] = self.thread.id
        button = self.module.ModeratorActionsButton(self.cog)
        await button.callback(self.interaction)
        menu = self.interaction.response.send_message.await_args.kwargs["view"]
        self.assertNotIn("Kick and close", [child.label for child in menu.children])
        await self.cog._resolve_thread(self.interaction, action="kick_confirmed")
        self.assertIn("must be denied", self.interaction.response.send_message.await_args.args[0])

        role = MagicMock()
        self.member.roles = [role]
        self.member.remove_roles = AsyncMock()
        self.guild_config.restricted_role_id = AsyncMock(return_value=22)
        self.guild.get_role.return_value = role
        await self.cog._resolve_thread(self.interaction, action="restore")
        self.member.remove_roles.assert_awaited_once()
        self.assertEqual(self.request["status"], "approved")

    async def test_failed_pending_approval_close_can_be_retried_without_repeating_action(self):
        self.request["review_thread_id"] = self.thread.id
        role = MagicMock()
        self.member.roles = [role]
        self.member.remove_roles = AsyncMock()
        self.guild_config.restricted_role_id = AsyncMock(return_value=22)
        self.guild.get_role.return_value = role
        response = MagicMock(status=403, reason="Forbidden")
        self.thread.edit.side_effect = discord.Forbidden(response, "missing permission")
        await self.cog._resolve_thread(self.interaction, action="restore")
        self.assertEqual(self.request["status"], "approved")

        self.thread.edit.side_effect = None
        await self.cog._resolve_thread(self.interaction, action="resolve")
        self.member.remove_roles.assert_awaited_once()
        self.assertIn("thread_closed_at", self.request)

    async def test_pending_thread_resolve_keeps_request_pending(self):
        self.request["review_thread_id"] = self.thread.id
        await self.cog._resolve_thread(self.interaction)
        self.assertEqual(self.request["status"], "pending")
        self.assertIn("thread_closed_at", self.request)

    async def test_followup_reopens_previously_resolved_thread(self):
        self.request.update(review_thread_id=self.thread.id, thread_closed_at=123)
        self.thread.archived = True
        self.thread.locked = True
        await self.cog._submit_followup(
            self.interaction, self.request_id, "A new question", self.review_message
        )
        self.channel.create_thread.assert_not_awaited()
        self.thread.edit.assert_awaited_once_with(archived=False, locked=False)
        self.assertNotIn("thread_closed_at", self.request)

    async def test_followup_replaces_a_deleted_thread(self):
        self.request.update(review_thread_id=29, thread_closed_at=123)
        self.guild.get_thread.return_value = None
        response = MagicMock(status=404, reason="Not Found")
        self.guild.fetch_channel = AsyncMock(side_effect=discord.NotFound(response, "deleted"))
        await self.cog._submit_followup(
            self.interaction, self.request_id, "A new question", self.review_message
        )
        self.channel.create_thread.assert_awaited_once()
        self.assertEqual(self.request["review_thread_id"], self.thread.id)
        self.assertNotIn("thread_closed_at", self.request)

    async def test_card_approval_closes_existing_followup_thread(self):
        self.request["review_thread_id"] = self.thread.id
        role = MagicMock()
        self.member.roles = [role]
        self.member.remove_roles = AsyncMock()
        self.guild_config.restricted_role_id = AsyncMock(return_value=22)
        self.guild.get_role.return_value = role
        await self.cog._review_request(self.interaction, self.request_id, approve=True)
        self.assertEqual(self.request["status"], "approved")
        self.thread.edit.assert_awaited_once_with(
            archived=True, locked=True, reason="Access review approved"
        )

    async def test_followup_redaction_removes_only_selected_moderator_messages(self):
        self.request.update(
            review_thread_id=self.thread.id,
            followups=[
                {"message_id": 41, "moderator_id": 12, "question": "first"},
                {"message_id": 42, "moderator_id": 13, "question": "second"},
            ],
        )
        message = MagicMock()
        message.edit = AsyncMock()
        self.thread.fetch_message = AsyncMock(return_value=message)
        await self.cog._redact_followups(self.guild, self.request, moderator_id=12)
        self.thread.fetch_message.assert_awaited_once_with(41)
        self.assertIn("removed", message.edit.await_args.kwargs["content"])

    async def test_existing_pending_cards_receive_new_button(self):
        self.request["review_message_id"] = 50
        self.request["review_channel_id"] = self.channel.id
        self.review_message.components = []
        self.channel.fetch_message = AsyncMock(return_value=self.review_message)
        self.cog.bot = MagicMock()
        self.cog.bot.wait_until_ready = AsyncMock()
        self.cog.bot.get_guild.return_value = self.guild
        self.cog.config.all_guilds = AsyncMock(return_value={
            self.guild.id: {"requests": self.requests}
        })

        await self.cog._refresh_pending_review_cards()

        view = self.review_message.edit.await_args.kwargs["view"]
        self.assertIn("Ask a follow-up", [child.label for child in view.children])

    async def test_restoring_access_removes_role_and_closes_thread(self):
        self.request.update(status="denied", denial_thread_id=self.thread.id)
        role = MagicMock()
        self.member.roles = [role]
        self.member.remove_roles = AsyncMock()
        self.guild_config.restricted_role_id = AsyncMock(return_value=22)
        self.guild.get_role.return_value = role

        await self.cog._resolve_thread(self.interaction, action="restore")

        self.member.remove_roles.assert_awaited_once()
        self.thread.edit.assert_awaited_once_with(
            archived=True, locked=True, reason="Access review resolved"
        )
        self.assertEqual(self.request["thread_action"], "restore")
        self.cog._update_thread_decision.assert_awaited_once()

    async def test_kick_requires_permission_and_confirmation(self):
        self.request.update(status="denied", denial_thread_id=self.thread.id)
        self.moderator.guild_permissions.kick_members = False
        self.member.kick = AsyncMock()
        await self.cog._resolve_thread(self.interaction, action="kick")
        self.member.kick.assert_not_awaited()

        self.moderator.guild_permissions.kick_members = True
        await self.cog._resolve_thread(self.interaction, action="kick")
        kwargs = self.interaction.response.send_message.await_args.kwargs
        self.assertIsInstance(kwargs["view"], self.module.ConfirmKickView)
        self.assertTrue(kwargs["ephemeral"])
        self.member.kick.assert_not_awaited()

    async def test_confirmed_kick_checks_hierarchy_and_closes(self):
        self.request.update(status="denied", denial_thread_id=self.thread.id)
        self.moderator.guild_permissions.kick_members = True
        self.moderator.top_role = 10
        self.guild.me.guild_permissions.kick_members = True
        self.guild.me.top_role = 20
        self.guild.owner_id = 99
        self.member.top_role = 5
        self.member.kick = AsyncMock()

        await self.cog._resolve_thread(self.interaction, action="kick_confirmed")

        self.member.kick.assert_awaited_once()
        self.thread.edit.assert_awaited_once_with(
            archived=True, locked=True, reason="Access review resolved"
        )
        self.assertEqual(self.request["thread_action"], "kick_confirmed")

    async def test_stale_menu_cannot_act_after_thread_is_closed(self):
        self.request.update(
            status="denied", denial_thread_id=self.thread.id, thread_closed_at=123
        )
        self.member.remove_roles = AsyncMock()
        await self.cog._resolve_thread(self.interaction, action="restore")
        self.member.remove_roles.assert_not_awaited()
        self.thread.edit.assert_not_awaited()

    async def test_confirmed_kick_still_requires_permission(self):
        self.request.update(status="denied", denial_thread_id=self.thread.id)
        self.moderator.guild_permissions.kick_members = False
        self.member.kick = AsyncMock()
        await self.cog._resolve_thread(self.interaction, action="kick_confirmed")
        self.member.kick.assert_not_awaited()
        self.thread.edit.assert_not_awaited()

    async def test_data_deletion_redacts_reason_and_closes_thread(self):
        self.request.update(denial_thread_id=self.thread.id, denial_message_id=40)
        self.thread.archived = True
        message = MagicMock()
        message.edit = AsyncMock()
        self.thread.fetch_message = AsyncMock(return_value=message)
        await self.cog._redact_denial_message(self.guild, self.request, close=True)
        self.assertIn("removed", message.edit.await_args.kwargs["content"])
        self.assertIsNone(message.edit.await_args.kwargs["view"])
        self.thread.edit.assert_any_await(archived=False)
        self.thread.edit.assert_any_await(
            archived=True, locked=True, reason="Access request data deleted"
        )

    async def test_failed_close_does_not_repeat_completed_role_removal(self):
        self.request.update(status="denied", denial_thread_id=self.thread.id)
        role = MagicMock()
        self.member.roles = [role]
        self.member.remove_roles = AsyncMock()
        self.guild_config.restricted_role_id = AsyncMock(return_value=22)
        self.guild.get_role.return_value = role
        response = MagicMock(status=403, reason="Forbidden")
        self.thread.edit.side_effect = discord.Forbidden(response, "missing permission")

        await self.cog._resolve_thread(self.interaction, action="restore")
        self.assertIn("couldn't close", self.interaction.followup.send.await_args.args[0])
        await self.cog._resolve_thread(self.interaction, action="restore")
        self.member.remove_roles.assert_awaited_once()


@unittest.skipIf(discord is None, "discord.py is not installed")
class ScheduledBanTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = _load_cog()

    def setUp(self):
        self.cog = self.module.RestrictedAccess.__new__(self.module.RestrictedAccess)
        self.cog.config = MagicMock()
        self.config = MagicMock()
        self.cog.config.guild.return_value = self.config
        self.config.restricted_role_id = ConfigValue(10)
        self.config.restricted_channel_id = ConfigValue(20)
        self.config.next_notice_at = ConfigValue(0)
        self.config.ban_at = ConfigValue(None)
        self.config.ban_notice = ConfigValue(None)
        self.config.ban_cleanup_pending = ConfigValue(False)
        self.config.ban_exempt_role_ids = ConfigValue([])
        self.role = MagicMock()
        self.role.id = 10
        self.role.mention = "<@&10>"
        self.exempt_role = MagicMock()
        self.exempt_role.id = 11
        self.exempt_role.mention = "<@&11>"
        self.guild = MagicMock()
        self.guild.id = 1
        self.guild.me.guild_permissions.ban_members = True
        self.guild.get_role.side_effect = lambda role_id: {
            10: self.role, 11: self.exempt_role
        }.get(role_id)
        self.channel = MagicMock(spec=discord.TextChannel)
        self.channel.id = 20
        self.guild.get_channel.return_value = self.channel
        self.warning = MagicMock()
        self.warning.id = 30
        self.warning.delete = AsyncMock()
        self.channel.send = AsyncMock(return_value=self.warning)
        self.channel.get_partial_message.return_value = self.warning

    def set_members(self, members):
        for index, member in enumerate(members):
            member.id = index + 100

        async def fetch_members(*, limit):
            for member in members:
                yield member

        self.guild.fetch_members = fetch_members
        self.guild.fetch_member = AsyncMock(
            side_effect=lambda member_id: next(
                member for member in members if member.id == member_id
            )
        )

    def member(self, *roles):
        member = MagicMock()
        member.roles = list(roles)
        member.ban = AsyncMock()
        return member

    async def test_exempt_role_command_toggles_and_displays_all_roles(self):
        ctx = MagicMock()
        ctx.guild = self.guild
        ctx.interaction = None
        ctx.send = AsyncMock()
        await self.cog.toggle_exempt_role(ctx, self.exempt_role)
        self.assertEqual(self.config.ban_exempt_role_ids.value, [11])
        self.assertIn("<@&11>", ctx.send.await_args.args[0])
        await self.cog.toggle_exempt_role(ctx)
        self.assertIn("<@&11>", ctx.send.await_args.args[0])
        await self.cog.toggle_exempt_role(ctx, self.exempt_role)
        self.assertEqual(self.config.ban_exempt_role_ids.value, [])
        self.assertIn("Exempt roles: None", ctx.send.await_args.args[0])

    async def test_notice_then_ban_excludes_exempt_members_and_removes_warning(self):
        normal = self.member(self.role)
        exempt = self.member(self.role, self.exempt_role)
        other = self.member(self.exempt_role)
        self.config.ban_exempt_role_ids.value = [11]
        self.set_members([normal, exempt, other])

        before = self.module.datetime.now(self.module.timezone.utc)
        await self.cog._process_guild_schedule(self.guild)
        self.channel.send.assert_awaited_once()
        self.assertIn("Request a review", self.channel.send.await_args.args[0])
        self.assertIn("pending request does not pause", self.channel.send.await_args.args[0])
        self.assertEqual(self.config.ban_notice.value, {"channel_id": 20, "message_id": 30})
        self.assertGreaterEqual(
            self.config.ban_at.value, (before + self.module.NOTICE_PERIOD).timestamp()
        )
        self.config.ban_at.value = 0

        await self.cog._process_guild_schedule(self.guild)
        normal.ban.assert_awaited_once_with(reason="One-week restricted access notice expired")
        exempt.ban.assert_not_awaited()
        other.ban.assert_not_awaited()
        self.warning.delete.assert_awaited_once()
        self.assertIsNone(self.config.ban_notice.value)
        self.assertIsNone(self.config.ban_at.value)
        self.assertGreater(
            self.config.next_notice_at.value,
            self.module.add_calendar_months(before, 3).timestamp() - 1,
        )

    async def test_roles_are_rechecked_before_banning(self):
        selected = self.member(self.role)
        refreshed = self.member(self.role, self.exempt_role)
        self.set_members([selected])
        self.guild.fetch_member.return_value = refreshed
        self.guild.fetch_member.side_effect = None
        self.config.ban_exempt_role_ids.value = [11]
        self.config.ban_at.value = 0

        await self.cog._process_guild_schedule(self.guild)

        selected.ban.assert_not_awaited()
        refreshed.ban.assert_not_awaited()
        self.assertIsNone(self.config.ban_at.value)

    async def test_warning_cleanup_failure_retries_without_repeating_bans(self):
        member = self.member(self.role)
        self.set_members([member])
        self.config.ban_at.value = 0
        self.config.ban_notice.value = {"channel_id": 20, "message_id": 30}
        response = MagicMock(status=403, reason="Forbidden")
        self.warning.delete.side_effect = discord.Forbidden(response, "missing access")

        await self.cog._process_guild_schedule(self.guild)
        self.assertTrue(self.config.ban_cleanup_pending.value)
        self.assertEqual(self.config.next_notice_at.value, 0)
        self.assertIsNotNone(self.config.ban_notice.value)
        member.ban.assert_awaited_once()

        self.warning.delete.side_effect = None
        self.config.ban_at.value = 0
        await self.cog._process_guild_schedule(self.guild)
        member.ban.assert_awaited_once()
        self.assertEqual(self.warning.delete.await_count, 2)
        self.assertIsNone(self.config.ban_at.value)
        self.assertFalse(self.config.ban_cleanup_pending.value)

    async def test_deleted_warning_or_original_channel_is_already_clean(self):
        self.config.ban_notice.value = {"channel_id": 99, "message_id": 30}
        self.guild.get_channel.return_value = None
        response = MagicMock(status=404, reason="Not Found")
        self.guild.fetch_channel = AsyncMock(side_effect=discord.NotFound(response, "deleted"))
        self.assertTrue(await self.cog._delete_ban_notice(self.guild, self.config))
        self.assertIsNone(self.config.ban_notice.value)

    async def test_warning_is_removed_from_original_channel_after_channel_change(self):
        self.config.ban_notice.value = {"channel_id": 99, "message_id": 30}
        self.guild.get_channel.side_effect = lambda channel_id: (
            self.channel if channel_id == 99 else None
        )
        self.assertTrue(await self.cog._delete_ban_notice(self.guild, self.config))
        self.channel.get_partial_message.assert_called_once_with(30)
        self.warning.delete.assert_awaited_once()

    async def test_failed_ban_keeps_warning_and_schedule(self):
        member = self.member(self.role)
        response = MagicMock(status=403, reason="Forbidden")
        member.ban.side_effect = discord.Forbidden(response, "cannot ban")
        self.set_members([member])
        self.config.ban_at.value = 0
        self.config.ban_notice.value = {"channel_id": 20, "message_id": 30}

        await self.cog._process_guild_schedule(self.guild)

        self.warning.delete.assert_not_awaited()
        self.assertFalse(self.config.ban_cleanup_pending.value)
        self.assertIsNotNone(self.config.ban_notice.value)
        self.assertGreater(self.config.ban_at.value, 0)

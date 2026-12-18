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
        self.cog._can_moderate = AsyncMock(return_value=True)
        self.cog._update_thread_decision = AsyncMock(return_value=True)

        self.member = MagicMock()
        self.member.id = 11
        self.member.mention = "<@11>"
        self.member.top_role = 5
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
        self.interaction.user = self.moderator
        self.interaction.message = self.review_message
        self.interaction.response.send_message = AsyncMock()
        self.interaction.response.send_modal = AsyncMock()
        self.interaction.response.defer = AsyncMock()
        self.interaction.followup.send = AsyncMock()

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
            denial_reason="Please update your nickname, @everyone.",
        )

        kwargs = self.channel.create_thread.await_args.kwargs
        self.assertEqual(kwargs["type"], discord.ChannelType.private_thread)
        self.assertFalse(kwargs["invitable"])
        self.thread.add_user.assert_any_await(self.member)
        self.thread.add_user.assert_any_await(self.moderator)
        content = self.thread.send.await_args.args[0]
        self.assertIn("Please update your nickname", content)
        self.assertNotIn("@everyone", content)
        self.assertIsInstance(
            self.thread.send.await_args.kwargs["view"], self.module.ResolveThreadView
        )
        self.assertEqual(self.request["status"], "denied")
        self.assertEqual(self.request["denial_message_id"], 40)
        self.member.remove_roles.assert_not_called()
        self.review_message.edit.assert_awaited_once()

    async def test_failed_delivery_stays_pending_and_reuses_thread_on_retry(self):
        response = MagicMock(status=403, reason="Forbidden")
        self.thread.send.side_effect = discord.Forbidden(response, "missing permission")
        await self.cog._review_request(
            self.interaction, self.request_id, approve=False, denial_reason="Not yet"
        )
        self.assertEqual(self.request["status"], "pending")
        self.assertEqual(self.request["denial_thread_id"], self.thread.id)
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

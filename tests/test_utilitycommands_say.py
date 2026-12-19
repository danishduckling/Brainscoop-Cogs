import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch


def _load_say_module():
    def decorator(*args, **kwargs):
        def decorate(func):
            return func

        return decorate

    allowed_mentions = object()

    class AllowedMentions:
        @staticmethod
        def none():
            return allowed_mentions

    class TextChannel:
        pass

    class Attachment:
        pass

    class Forbidden(Exception):
        pass

    class HTTPException(Exception):
        pass

    discord = types.ModuleType("discord")
    discord.TextChannel = TextChannel
    discord.Attachment = Attachment
    discord.AllowedMentions = AllowedMentions
    discord.Forbidden = Forbidden
    discord.HTTPException = HTTPException
    discord.app_commands = types.SimpleNamespace(describe=decorator)

    commands = types.ModuleType("redbot.core.commands")
    commands.hybrid_command = decorator
    commands.guild_only = decorator
    commands.mod_or_permissions = decorator
    core = types.ModuleType("redbot.core")
    core.commands = commands
    redbot = types.ModuleType("redbot")
    redbot.core = core

    with patch.dict(
        sys.modules,
        {
            "discord": discord,
            "redbot": redbot,
            "redbot.core": core,
            "redbot.core.commands": commands,
        },
    ):
        spec = importlib.util.spec_from_file_location(
            "brainscoop_say_test",
            Path(__file__).resolve().parent.parent
            / "utilitycommands"
            / "commands"
            / "say.py",
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.allowed_mentions = allowed_mentions
        return module


class SayCommandTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = _load_say_module()
        cls.command = cls.module.SayCommands.say

    @staticmethod
    def _context(target, *, message=None, interaction=None):
        return types.SimpleNamespace(
            channel=target,
            guild=types.SimpleNamespace(me=object()),
            message=message,
            interaction=interaction,
            send=AsyncMock(),
        )

    @staticmethod
    def _target():
        target = MagicMock()
        target.mention = "#target"
        target.permissions_for.return_value = types.SimpleNamespace(
            view_channel=True, send_messages=True, attach_files=True
        )
        target.send = AsyncMock()
        return target

    async def test_sends_message_to_selected_channel_without_mentions(self):
        target = self._target()
        ctx = self._context(MagicMock(), interaction=object())
        cog = self.module.SayCommands()

        await self.command(cog, ctx, target, message="Hello @everyone")

        target.send.assert_awaited_once_with(
            content="Hello @everyone",
            files=None,
            allowed_mentions=self.module.allowed_mentions,
        )
        ctx.send.assert_awaited_once_with(
            "✅ Message sent in #target.",
            ephemeral=True,
            allowed_mentions=self.module.allowed_mentions,
        )

    async def test_forwards_all_prefix_attachments_and_closes_files(self):
        target = self._target()
        files = [MagicMock(), MagicMock()]
        attachments = []
        for file in files:
            attachment = MagicMock()
            attachment.to_file = AsyncMock(return_value=file)
            attachments.append(attachment)
        source_message = types.SimpleNamespace(attachments=attachments)
        ctx = self._context(target, message=source_message)
        cog = self.module.SayCommands()

        await self.command(cog, ctx)

        target.send.assert_awaited_once_with(
            content=None,
            files=files,
            allowed_mentions=self.module.allowed_mentions,
        )
        for file in files:
            file.close.assert_called_once_with()

    async def test_rejects_an_empty_payload(self):
        target = self._target()
        source_message = types.SimpleNamespace(attachments=[])
        ctx = self._context(target, message=source_message)
        cog = self.module.SayCommands()

        await self.command(cog, ctx)

        target.send.assert_not_awaited()
        ctx.send.assert_awaited_once_with(
            "❌ Provide a message or attach a file for me to send.",
            ephemeral=False,
            allowed_mentions=self.module.allowed_mentions,
        )


if __name__ == "__main__":
    unittest.main()

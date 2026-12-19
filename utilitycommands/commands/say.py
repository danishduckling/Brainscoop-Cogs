from typing import Optional

import discord
from redbot.core import commands


class SayCommands:
    """Commands for sending bot-authored messages."""

    @commands.hybrid_command(name="say")
    @commands.guild_only()
    @commands.mod_or_permissions(manage_messages=True)
    @discord.app_commands.describe(
        channel="The channel to send to; defaults to this channel.",
        message="The message the bot should send.",
        attachment="An optional file to upload with the message.",
    )
    async def say(
        self,
        ctx,
        channel: Optional[discord.TextChannel] = None,
        *,
        message: Optional[str] = None,
        attachment: Optional[discord.Attachment] = None,
    ):
        """Send a message as the bot, optionally including a file."""
        target = channel or ctx.channel
        source_message = ctx.message
        prefix_attachments = list(source_message.attachments) if source_message else []
        attachments = prefix_attachments or ([attachment] if attachment is not None else [])
        text = (message or "").strip()

        if not text and not attachments:
            await self._reply(
                ctx, "Provide a message or attach a file for me to send.", error=True
            )
            return

        if len(text) > 2000:
            await self._reply(
                ctx,
                "That message is too long. Discord messages can contain at most 2,000 characters.",
                error=True,
            )
            return

        bot_permissions = target.permissions_for(ctx.guild.me)
        if not bot_permissions.view_channel or not bot_permissions.send_messages:
            await self._reply(
                ctx, f"I do not have permission to send messages in {target.mention}.", error=True
            )
            return
        if attachments and not bot_permissions.attach_files:
            await self._reply(
                ctx, f"I do not have permission to attach files in {target.mention}.", error=True
            )
            return

        files = []
        try:
            files = [await item.to_file() for item in attachments]
            await target.send(
                content=text or None,
                files=files or None,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            await self._reply(
                ctx, f"Discord refused the message in {target.mention}.", error=True
            )
            return
        except discord.HTTPException as error:
            await self._reply(
                ctx,
                f"Discord could not send the message in {target.mention}: {error}",
                error=True,
            )
            return
        finally:
            for file in files:
                file.close()

        await self._reply(ctx, f"Message sent in {target.mention}.")

    @staticmethod
    async def _reply(ctx, message, *, error=False):
        prefix = "❌ " if error else "✅ "
        await ctx.send(
            f"{prefix}{message}",
            ephemeral=ctx.interaction is not None,
            allowed_mentions=discord.AllowedMentions.none(),
        )

from typing import Literal
from urllib.parse import urlsplit

import discord
from red_commons.logging import getLogger
from redbot.core import commands

LOGGER = getLogger("red.brainscoop-cogs.utilitycommands")

PRESENCE_TYPES = Literal["online", "idle", "dnd", "offline"]
COMPETING_TYPES = Literal["online", "away", "dnd", "offline"]


class BotStatusCommands:
    """Owner commands for the bot's persistent presence."""

    @commands.Cog.listener()
    async def on_ready(self):
        await self.restore_bot_status()

    async def restore_bot_status(self):
        await self.bot.wait_until_ready()
        saved = await self.config.bot_status()
        if saved is None:
            return
        try:
            await self.apply_bot_status(saved)
        except (KeyError, TypeError, ValueError):
            LOGGER.exception("Ignoring invalid saved bot status: %r", saved)

    async def apply_bot_status(self, saved):
        activity_type = saved["activity"]
        text = saved["text"]
        if not isinstance(text, str) or not 1 <= len(text) <= 128:
            raise ValueError("status text must contain between 1 and 128 characters")

        if activity_type == "streaming":
            stream_url = saved["url"]
            if not isinstance(stream_url, str):
                raise TypeError("streaming URL must be text")
            activity = discord.Streaming(name=text, url=stream_url)
            await self.bot.change_presence(status=discord.Status.online, activity=activity)
            return

        activity_enum = discord.ActivityType[activity_type]
        status_enum = discord.Status[saved["status"]]
        activity = discord.Activity(name=text, type=activity_enum)
        await self.bot.change_presence(status=status_enum, activity=activity)

    @commands.hybrid_group(invoke_without_command=True)
    @commands.is_owner()
    async def botstatus(self, ctx):
        """Manage the bot's saved status and activity."""
        saved = await self.config.bot_status()
        if saved is None:
            await self._status_reply(ctx, "No bot status is currently saved.")
            return
        description = self.describe_bot_status(saved)
        await self._status_reply(ctx, f"Current bot status: `{description}`")

    @botstatus.command(name="playing", aliases=["game"])
    @discord.app_commands.describe(
        status="The bot's online presence.",
        text="The activity text, up to 128 characters.",
    )
    async def set_playing_status(self, ctx, status: PRESENCE_TYPES, *, text: str):
        """Set a saved playing status."""
        await self.set_bot_status(ctx, "playing", status, text)

    @botstatus.command(name="listening")
    @discord.app_commands.describe(
        status="The bot's online presence.",
        text="The activity text, up to 128 characters.",
    )
    async def set_listening_status(self, ctx, status: PRESENCE_TYPES, *, text: str):
        """Set a saved listening status."""
        await self.set_bot_status(ctx, "listening", status, text)

    @botstatus.command(name="watching")
    @discord.app_commands.describe(
        status="The bot's online presence.",
        text="The activity text, up to 128 characters.",
    )
    async def set_watching_status(self, ctx, status: PRESENCE_TYPES, *, text: str):
        """Set a saved watching status."""
        await self.set_bot_status(ctx, "watching", status, text)

    @botstatus.command(name="competing")
    @discord.app_commands.describe(
        status="The bot's online presence.",
        text="The activity text, up to 128 characters.",
    )
    async def set_competing_status(self, ctx, status: COMPETING_TYPES, *, text: str):
        """Set a saved competing status."""
        await self.set_bot_status(
            ctx, "competing", "idle" if status == "away" else status, text
        )

    async def set_bot_status(self, ctx, activity, status, text):
        if not await self._validate_status_text(ctx, text):
            return
        saved = {"activity": activity, "status": status, "text": text.strip()}
        await self.apply_bot_status(saved)
        await self.config.bot_status.set(saved)
        await self._status_reply(
            ctx, f"Status set to `{self.describe_bot_status(saved)}`."
        )

    @botstatus.command(name="streaming")
    @discord.app_commands.describe(
        url="The Twitch or YouTube stream URL.",
        text="The activity text, up to 128 characters.",
    )
    async def set_streaming_status(self, ctx, url: str, *, text: str):
        """Set a saved streaming status."""
        if not await self._validate_status_text(ctx, text):
            return
        if len(url) > 511:
            await self._status_reply(
                ctx, "The stream URL cannot exceed 511 characters.", error=True
            )
            return
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            await self._status_reply(
                ctx, "Provide a complete http or https stream URL.", error=True
            )
            return
        saved = {
            "activity": "streaming",
            "status": "online",
            "text": text.strip(),
            "url": url,
        }
        await self.apply_bot_status(saved)
        await self.config.bot_status.set(saved)
        await self._status_reply(
            ctx, f"Status set to `{self.describe_bot_status(saved)}`."
        )

    @botstatus.command(name="clear")
    async def clear_bot_status(self, ctx):
        """Clear the saved status and set the bot back to online."""
        await self.config.bot_status.clear()
        await self.bot.change_presence(status=discord.Status.online, activity=None)
        await self._status_reply(ctx, "Saved bot status cleared.")

    @staticmethod
    def describe_bot_status(saved):
        label = {
            "playing": "Playing",
            "listening": "Listening to",
            "watching": "Watching",
            "competing": "Competing in",
            "streaming": "Streaming",
        }[saved["activity"]]
        description = f"{saved['status'].upper()} | {label} {saved['text']}"
        if saved["activity"] == "streaming":
            description += f" at {saved['url']}"
        return description

    @classmethod
    async def _validate_status_text(cls, ctx, text):
        if not text.strip():
            await cls._status_reply(ctx, "Provide status text.", error=True)
            return False
        if len(text.strip()) > 128:
            await cls._status_reply(
                ctx, "Status text cannot exceed 128 characters.", error=True
            )
            return False
        return True

    @staticmethod
    async def _status_reply(ctx, message, *, error=False):
        prefix = "❌ " if error else "✅ "
        await ctx.send(
            f"{prefix}{message}",
            ephemeral=ctx.interaction is not None,
            allowed_mentions=discord.AllowedMentions.none(),
        )

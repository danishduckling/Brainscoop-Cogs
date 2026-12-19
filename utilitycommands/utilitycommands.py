import asyncio

from redbot.core import Config, commands

from .commands.botstatus import BotStatusCommands
from .commands.say import SayCommands


class UtilityCommands(BotStatusCommands, SayCommands, commands.Cog):
    """General-purpose commands for The Brain Scoop community."""

    def __init__(self, bot):
        self.bot = bot
        self.config = Config.get_conf(
            self, identifier=817362451005, force_registration=True
        )
        self.config.register_global(bot_status=None)
        self._status_restore_task = None

    async def cog_load(self):
        self._status_restore_task = asyncio.create_task(self.restore_bot_status())

    async def cog_unload(self):
        if self._status_restore_task is not None:
            self._status_restore_task.cancel()

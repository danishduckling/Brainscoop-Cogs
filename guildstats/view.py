import asyncio
import typing
import uuid

import discord

from redbot.core import commands
from redbot.core.i18n import Translator

if typing.TYPE_CHECKING:
    from .guildstats import GuildStats

_: Translator = Translator("GuildStats", __file__)


class GuildStatsView(discord.ui.View):
    def __init__(
        self,
        cog: "GuildStats",
        _object: discord.Member
        | tuple[discord.Member, typing.Literal["activities"]]
        | discord.Role
        | discord.Guild
        | tuple[
            discord.Guild,
            typing.Literal["messages", "voice", "activities"]
            | tuple[
                typing.Literal["top"],
                typing.Literal["messages", "voice"],
                typing.Literal["members", "channels"],
            ]
            | tuple[typing.Literal["activity"], str],
        ]
        | discord.CategoryChannel
        | discord.TextChannel
        | discord.VoiceChannel,
        members_type: typing.Literal["humans", "bots", "both"] = "humans",
        show_graphic_in_main: bool = False,
        graphic_mode: bool = False,
    ) -> None:
        super().__init__(timeout=60 * 60)
        self.cog = cog
        self.ctx: commands.Context = None

        self._object: (
            discord.Member
            | tuple[discord.Member, typing.Literal["activities"]]
            | discord.Role
            | discord.Guild
            | tuple[
                discord.Guild,
                typing.Literal["messages", "voice", "activities"]
                | tuple[
                    typing.Literal["top"],
                    typing.Literal["messages", "voice"],
                    typing.Literal["members", "channels"],
                ]
                | tuple[typing.Literal["activity"], str],
            ]
            | discord.CategoryChannel
            | discord.TextChannel
            | discord.VoiceChannel
        ) = _object
        self.members_type: typing.Literal["humans", "bots", "both"] = members_type
        self.show_graphic_in_main: bool = show_graphic_in_main
        self.graphic_mode: bool = graphic_mode

        self.change_mode.label = "Stats" if graphic_mode else "Chart"
        component_id = uuid.uuid4().hex
        self.change_mode.custom_id = f"guildstats:mode:{component_id}"
        self.reload_page.custom_id = f"guildstats:refresh:{component_id}"
        self.close_page.custom_id = f"guildstats:close:{component_id}"
        self._message: discord.Message = None
        self._ready: asyncio.Event = asyncio.Event()
        self._closed = False

    async def start(self, ctx: commands.Context) -> discord.Message:
        self.ctx: commands.Context = ctx
        if self.graphic_mode:
            file: discord.File = await self.cog.generate_graphic(
                self._object,
                members_type=self.members_type,
                to_file=True,
            )
        else:
            file: discord.File = await self.cog.generate_image(
                self._object,
                members_type=self.members_type,
                show_graphic=self.show_graphic_in_main,
                to_file=True,
            )
        self._message: discord.Message = await self.ctx.send(file=file, view=self)
        self.cog.views[self._message] = self
        await self._ready.wait()
        return self._message

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in [self.ctx.author.id] + list(self.ctx.bot.owner_ids):
            await interaction.response.send_message(
                _("You are not allowed to use this interaction."),
                ephemeral=True,
            )
            return False
        return True

    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item,
    ) -> None:
        if isinstance(error, commands.UserFeedbackCheckFailure):
            message = str(error)
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)
            return
        await super().on_error(interaction, error, item)

    async def on_timeout(self) -> None:
        for child in self.children:
            child: discord.ui.Item
            if hasattr(child, "disabled") and not (
                isinstance(child, discord.ui.Button) and child.style == discord.ButtonStyle.url
            ):
                child.disabled = True
        try:
            await self._message.edit(view=self)
        except discord.HTTPException:
            pass
        self.cog.views.pop(self._message, None)
        self._ready.set()

    def stop(self) -> None:
        super().stop()
        self._ready.set()

    @discord.ui.button(
        label="Chart",
        emoji="📈",
        custom_id="change_mode",
        style=discord.ButtonStyle.primary,
    )
    async def change_mode(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self._closed:
            await interaction.response.send_message(_("This view is closed."), ephemeral=True)
            return
        await interaction.response.defer(thinking=False)  # thinking=True
        graphic_mode = not self.graphic_mode
        if graphic_mode:
            file: discord.File = await self.cog.generate_graphic(
                self._object,
                members_type=self.members_type,
                to_file=True,
            )
        else:
            file: discord.File = await self.cog.generate_image(
                self._object,
                members_type=self.members_type,
                show_graphic=self.show_graphic_in_main,
                to_file=True,
            )
        self.graphic_mode = graphic_mode
        self.change_mode.label = "Stats" if self.graphic_mode else "Chart"
        # try:
        #     await interaction.delete_original_response()
        # except discord.HTTPException:
        #     pass
        await self._message.edit(attachments=[file], view=self)

    @discord.ui.button(
        label="Refresh",
        emoji="🔄",
        custom_id="reload_page",
        style=discord.ButtonStyle.secondary,
    )
    async def reload_page(
        self,
        interaction: discord.Interaction,
        button: discord.ui.Button,
    ) -> None:
        if self._closed:
            await interaction.response.send_message(_("This view is closed."), ephemeral=True)
            return
        await interaction.response.defer(thinking=False)  # thinking=True
        if self.graphic_mode:
            file: discord.File = await self.cog.generate_graphic(
                self._object,
                members_type=self.members_type,
                to_file=True,
            )
        else:
            file: discord.File = await self.cog.generate_image(
                self._object,
                members_type=self.members_type,
                show_graphic=self.show_graphic_in_main,
                to_file=True,
            )
        # try:
        #     await interaction.delete_original_response()
        # except discord.HTTPException:
        #     pass
        await self._message.edit(attachments=[file])

    @discord.ui.button(
        label="Close",
        style=discord.ButtonStyle.danger,
        emoji="✖️",
        custom_id="close_page",
    )
    async def close_page(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        if self._closed:
            await interaction.response.send_message(_("This view is closed."), ephemeral=True)
            return
        self._closed = True
        await interaction.response.defer()
        self.stop()
        self.cog.views.pop(self._message, None)
        message = interaction.message or self._message
        try:
            await message.delete()
        except discord.HTTPException:
            try:
                await message.edit(content=_("Closed."), attachments=[], view=None)
            except discord.HTTPException:
                pass
        if getattr(self.ctx, "interaction", None) is None:
            try:
                await self.ctx.message.delete()
            except discord.HTTPException:
                pass
        self._ready.set()

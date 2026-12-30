import asyncio
import copy
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from typing import Optional
import uuid

import discord
from discord.ext import tasks
from discord.ext.commands.view import StringView
from red_commons.logging import getLogger
from redbot.core import Config, commands

from .logic import add_calendar_months

LOGGER = getLogger("red.brainscoop-cogs.restrictedaccess")
THREE_MONTHS = 3
NOTICE_PERIOD = timedelta(days=7)
BAN_RETRY_PERIOD = timedelta(hours=1)


class RestrictedChannelNotConfigured(ValueError):
    pass


class RestrictedChannelSelect(discord.ui.ChannelSelect):
    def __init__(self, cog, guild_id, user_id):
        super().__init__(
            placeholder="Choose a restricted channel", channel_types=[discord.ChannelType.text]
        )
        self.cog = cog
        self.guild_id = guild_id
        self.user_id = user_id
        self.lock = asyncio.Lock()
        self.used = False

    async def callback(self, interaction):
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or interaction.user.id != self.user_id
        ):
            await interaction.response.send_message(
                "Only the moderator who opened this control can use it.", ephemeral=True
            )
            return
        async with self.lock:
            if self.used:
                await interaction.response.send_message(
                    "This channel selector has already been used.", ephemeral=True
                )
                return
            command = self.cog.set_restricted_channel
            message = copy.copy(interaction.message)
            message.author = interaction.user
            ctx = commands.Context(
                message=message,
                bot=self.cog.bot,
                view=StringView(""),
                prefix="/",
                command=command,
                invoked_with=command.name,
                interaction=interaction,
            )
            try:
                allowed = all(
                    item.is_enabled(ctx.guild) if hasattr(item, "is_enabled") else item.enabled
                    for item in (command, *command.parents)
                ) and await command.can_run(ctx, check_all_parents=True)
            except (commands.CheckFailure, commands.DisabledCommand):
                allowed = False
            if not allowed:
                await interaction.response.send_message(
                    "You need permission to configure the restricted channel.", ephemeral=True
                )
                return
            if await self.cog.config.guild(interaction.guild).restricted_channel_id():
                await interaction.response.send_message(
                    "A restricted channel is already configured. No changes were made.",
                    ephemeral=True,
                )
                return
            channel = interaction.guild.get_channel(self.values[0].id)
            if not isinstance(channel, discord.TextChannel):
                await interaction.response.send_message(
                    "That text channel is no longer available.", ephemeral=True
                )
                return
            self.used = True
        await interaction.response.defer(ephemeral=True, thinking=True)
        await ctx.invoke(command, channel=channel)


class ConfigureRestrictedChannelButton(discord.ui.Button):
    def __init__(self, cog, guild_id, user_id):
        super().__init__(label="Configure restricted channel", style=discord.ButtonStyle.primary)
        self.cog = cog
        self.guild_id = guild_id
        self.user_id = user_id

    async def callback(self, interaction):
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or interaction.user.id != self.user_id
        ):
            await interaction.response.send_message(
                "Only the moderator who opened this control can use it.", ephemeral=True
            )
            return
        view = discord.ui.View(timeout=600)
        view.add_item(RestrictedChannelSelect(self.cog, self.guild_id, self.user_id))
        await interaction.response.send_message(
            "Choose a text channel for restricted access. This posts and pins instructions there.",
            view=view,
            ephemeral=True,
        )


def _restricted_channel_error_view(cog, interaction, error):
    if not isinstance(error, RestrictedChannelNotConfigured):
        return None
    view = discord.ui.View(timeout=600)
    view.add_item(ConfigureRestrictedChannelButton(cog, interaction.guild.id, interaction.user.id))
    return view


def _welcome_embed():
    embed = discord.Embed(
        title="A quick account check",
        colour=discord.Colour.orange(),
        description=(
            "## Why can I only see this channel?\n"
            "We've temporarily limited your access while we review activity "
            "that needs a closer look. This is a precaution, not a final "
            "decision about you.\n\n"
            "## Request access to the server\n"
            "If you're a real person who'd like to participate, select "
            "**Request a review** below and briefly tell our moderators "
            "about yourself and why you'd like to join in. The mod team will "
            "review your request.\n\n"
            "## What to expect\n"
            "A moderator may ask you to complete a reasonable verification "
            "step or update your nickname before restoring access. Please "
            "don't share passwords, login codes, or other sensitive "
            "personal information."
        ),
    )
    embed.set_footer(text="Your request will only be visible to the moderation team.")
    return embed


def _review_embed(request, status=None):
    description = (
        f"**Member:** <@{request['user_id']}>\n"
        f"**Account ID:** `{request['user_id']}`\n\n"
        f"**Their message:**\n{request['reason']}"
    )
    if request.get("resubmission_reason"):
        description += f"\n\n**Their new message:**\n{request['resubmission_reason']}"
    if status:
        description += f"\n\n**Review outcome:** {status}"
    return discord.Embed(
        title="Restricted access review",
        description=description,
        colour=discord.Colour.orange(),
        timestamp=datetime.fromtimestamp(request["created_at"], timezone.utc),
    )


def _quote_moderator_message(message):
    return "\n".join(f"> {line}" for line in discord.utils.escape_mentions(message).splitlines())


class RequestButton(discord.ui.Button):
    def __init__(self, cog):
        super().__init__(
            label="Request a review",
            style=discord.ButtonStyle.primary,
            custom_id="restrictedaccess:request",
        )
        self.cog = cog

    async def callback(self, interaction):
        await self.cog._open_request_form(interaction)


class RequestPanelView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.add_item(RequestButton(cog))


class ReviewActionButton(discord.ui.Button):
    def __init__(self, cog, request_id, approve, disabled=False):
        self.cog = cog
        self.request_id = request_id
        self.approve = approve
        label = "Approve and restore access" if approve else "Deny request"
        style = discord.ButtonStyle.success if approve else discord.ButtonStyle.danger
        action = "approve" if approve else "deny"
        super().__init__(
            label=label,
            style=style,
            custom_id=f"restrictedaccess:{action}:{request_id}",
            disabled=disabled,
        )

    async def callback(self, interaction):
        await self.cog._review_request(
            interaction,
            self.request_id,
            approve=self.approve,
        )


class FollowupButton(discord.ui.Button):
    def __init__(self, cog, request_id, disabled=False):
        super().__init__(
            label="Ask a follow-up",
            style=discord.ButtonStyle.secondary,
            custom_id=f"restrictedaccess:followup:{request_id}",
            disabled=disabled,
        )
        self.cog = cog
        self.request_id = request_id

    async def callback(self, interaction):
        guild = interaction.guild
        if guild is None or not await self.cog._can_moderate(guild, interaction.user):
            await interaction.response.send_message(
                "Only authorized moderators can ask a follow-up.", ephemeral=True
            )
            return
        requests = await self.cog.config.guild(guild).requests()
        request = requests.get(self.request_id)
        if request is None or request.get("status") != "pending":
            await interaction.response.send_message(
                "This request is no longer awaiting review.", ephemeral=True
            )
            return
        await interaction.response.send_modal(
            FollowupModal(self.cog, self.request_id, interaction.message)
        )


class ReviewView(discord.ui.View):
    def __init__(self, cog, request_id, disabled=False):
        super().__init__(timeout=None)
        self.add_item(ReviewActionButton(cog, request_id, True, disabled))
        self.add_item(ReviewActionButton(cog, request_id, False, disabled))
        self.add_item(FollowupButton(cog, request_id, disabled))


class ResolveThreadButton(discord.ui.Button):
    def __init__(self, cog, action, label, style):
        super().__init__(
            label=label,
            style=style,
            custom_id=f"restrictedaccess:thread:{action}",
        )
        self.cog = cog
        self.action = action

    async def callback(self, interaction):
        await self.cog._resolve_thread(interaction, action=self.action)


class ThreadActionsView(discord.ui.View):
    def __init__(self, cog, moderator_id, *, allow_restore=True, allow_kick=True):
        super().__init__(timeout=180)
        self.moderator_id = moderator_id
        self.add_item(
            ResolveThreadButton(cog, "resolve", "Resolve and close", discord.ButtonStyle.secondary)
        )
        if allow_restore:
            self.add_item(
                ResolveThreadButton(
                    cog, "restore", "Restore access and close", discord.ButtonStyle.success
                )
            )
        if allow_kick:
            self.add_item(
                ResolveThreadButton(cog, "kick", "Kick and close", discord.ButtonStyle.danger)
            )

    async def interaction_check(self, interaction):
        if interaction.user.id != self.moderator_id:
            await interaction.response.send_message(
                "Only the moderator who opened this menu can use it.", ephemeral=True
            )
            return False
        return True


class ModeratorActionsButton(discord.ui.Button):
    def __init__(self, cog):
        super().__init__(
            label="Moderator actions",
            style=discord.ButtonStyle.secondary,
            custom_id="restrictedaccess:moderator_actions",
        )
        self.cog = cog

    async def callback(self, interaction):
        guild = interaction.guild
        if guild is None or not await self.cog._can_moderate(guild, interaction.user):
            await interaction.response.send_message(
                "Only authorized moderators can open these controls.", ephemeral=True
            )
            return
        requests = await self.cog.config.guild(guild).requests()
        request = next(
            (value for value in requests.values()
             if self.cog._request_thread_id(value) == interaction.channel_id),
            None,
        )
        if request is None or request.get("status") not in (
            "pending", "denied", "approved", "cleared"
        ):
            await interaction.response.send_message(
                "This conversation is no longer associated with an active review.",
                ephemeral=True,
            )
            return
        await interaction.response.send_message(
            "Choose how to handle this conversation:",
            view=ThreadActionsView(
                self.cog,
                interaction.user.id,
                allow_restore=request.get("status") not in ("approved", "cleared"),
                allow_kick=request.get("status") == "denied",
            ),
            ephemeral=True,
        )


class ResolveThreadView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.add_item(ModeratorActionsButton(cog))


class ConfirmKickView(discord.ui.View):
    def __init__(self, cog, moderator_id):
        super().__init__(timeout=180)
        self.cog = cog
        self.moderator_id = moderator_id

    @discord.ui.button(label="Confirm kick", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if interaction.user.id != self.moderator_id:
            await interaction.response.send_message(
                "Only the moderator who requested this can confirm it.", ephemeral=True
            )
            return
        await self.cog._resolve_thread(interaction, action="kick_confirmed")


class AccessRequestModal(discord.ui.Modal):
    def __init__(self, cog, guild_id):
        super().__init__(title="Request a review", timeout=300)
        self.cog = cog
        self.guild_id = guild_id
        self.reason = discord.ui.TextInput(
            label="Why would you like access?",
            placeholder="Briefly tell the moderators about yourself and your intentions.",
            style=discord.TextStyle.paragraph,
            required=True,
            min_length=10,
            max_length=500,
        )
        self.add_item(self.reason)

    async def on_submit(self, interaction):
        if interaction.guild is None or interaction.guild.id != self.guild_id:
            await interaction.response.send_message(
                "This request form is no longer valid for this server.",
                ephemeral=True,
            )
            return

        reason = self.reason.value.strip()
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            await self.cog._submit_request(interaction, reason)
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception(
                "Could not deliver a restricted access request in guild %s",
                self.guild_id,
            )
            await interaction.followup.send(
                "I couldn't send your request to the moderators. Please try "
                "again later or contact a moderator another way.",
                ephemeral=True,
            )


class DenialReasonModal(discord.ui.Modal):
    def __init__(self, cog, request_id, review_message):
        super().__init__(title="Deny access request", timeout=300)
        self.cog = cog
        self.request_id = request_id
        self.review_message = review_message
        self.reason = discord.ui.TextInput(
            label="Reason shared with the member",
            placeholder="Explain the decision and any next steps.",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=500,
        )
        self.add_item(self.reason)

    async def on_submit(self, interaction):
        reason = self.reason.value.strip()
        if not reason:
            await interaction.response.send_message(
                "Please provide a reason for the member.", ephemeral=True
            )
            return
        await self.cog._review_request(
            interaction,
            self.request_id,
            approve=False,
            denial_reason=reason,
            review_message=self.review_message,
        )


class FollowupModal(discord.ui.Modal):
    def __init__(self, cog, request_id, review_message):
        super().__init__(title="Ask a follow-up", timeout=300)
        self.cog = cog
        self.request_id = request_id
        self.review_message = review_message
        self.question = discord.ui.TextInput(
            label="Question for the member",
            placeholder="Write a brief question for the member.",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=500,
        )
        self.add_item(self.question)

    async def on_submit(self, interaction):
        question = self.question.value.strip()
        if not question:
            await interaction.response.send_message("Please enter a question.", ephemeral=True)
            return
        await self.cog._submit_followup(
            interaction, self.request_id, question, self.review_message
        )


class RestrictedAccess(commands.Cog, name="restricted"):
    """Manage restricted member access and review requests."""

    def __init__(self, bot):
        self.bot = bot
        self._review_locks = {}
        self._submission_locks = {}
        self.config = Config.get_conf(
            self,
            identifier=773641092855,
            force_registration=True,
        )
        self.config.register_guild(
            restricted_channel_id=None,
            restricted_message_id=None,
            restricted_role_id=None,
            review_channel_id=None,
            staff_role_id=None,
            requests={},
            next_notice_at=None,
            ban_at=None,
            ban_exempt_role_ids=[],
            ban_notice=None,
            ban_cleanup_pending=False,
        )

    async def cog_load(self):
        self.bot.add_view(RequestPanelView(self))
        self.bot.add_view(ResolveThreadView(self))
        for guild_id, data in (await self.config.all_guilds()).items():
            requests = data.get("requests", {})
            for request_id, request in requests.items():
                if request.get("status") != "pending":
                    continue
                message_id = request.get("review_message_id")
                if message_id:
                    self.bot.add_view(
                        ReviewView(self, request_id),
                        message_id=message_id,
                    )
        self.restriction_schedule.start()
        self._refresh_task = asyncio.create_task(self._refresh_pending_review_cards())

    async def cog_unload(self):
        self.restriction_schedule.cancel()
        self._refresh_task.cancel()

    async def _refresh_pending_review_cards(self):
        await self.bot.wait_until_ready()
        for guild_id, data in (await self.config.all_guilds()).items():
            guild = self.bot.get_guild(int(guild_id))
            if guild is None:
                continue
            for request_id, request in data.get("requests", {}).items():
                if request.get("status") != "pending" or not request.get("review_message_id"):
                    continue
                channel_id = request.get("review_channel_id") or data.get("review_channel_id")
                channel = guild.get_channel(channel_id) if channel_id else None
                if not isinstance(channel, discord.TextChannel):
                    LOGGER.warning("Cannot refresh review card %s: channel missing", request_id)
                    continue
                try:
                    message = await channel.fetch_message(request["review_message_id"])
                    if any(
                        getattr(component, "custom_id", None)
                        == f"restrictedaccess:followup:{request_id}"
                        for row in message.components
                        for component in row.children
                    ):
                        continue
                    lock = self._review_locks.setdefault((guild.id, request_id), asyncio.Lock())
                    async with lock:
                        requests = await self.config.guild(guild).requests()
                        if requests.get(request_id, {}).get("status") == "pending":
                            await message.edit(view=ReviewView(self, request_id))
                except (discord.Forbidden, discord.HTTPException):
                    LOGGER.exception("Could not refresh review card %s", request_id)

    async def _can_moderate(self, guild, user):
        if await self.bot.is_owner(user):
            return True
        permissions = getattr(user, "guild_permissions", None)
        if permissions is not None and permissions.administrator:
            return True
        staff_role_id = await self.config.guild(guild).staff_role_id()
        return bool(
            staff_role_id
            and any(role.id == staff_role_id for role in getattr(user, "roles", ()))
        )

    @staticmethod
    async def _send_context(ctx, message, *, ephemeral=True):
        await ctx.send(
            message,
            ephemeral=ephemeral and ctx.interaction is not None,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def _open_request_form(self, interaction):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "Access requests are only available in a server.",
                ephemeral=True,
            )
            return

        guild_config = self.config.guild(guild)
        role_id = await guild_config.restricted_role_id()
        if role_id is None or not any(
            role.id == role_id for role in getattr(interaction.user, "roles", ())
        ):
            await interaction.response.send_message(
                "This request button is only for members currently under "
                "restricted access.",
                ephemeral=True,
            )
            return

        await interaction.response.send_modal(AccessRequestModal(self, guild.id))

    async def _submit_request(self, interaction, reason):
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send(
                "Access requests are only available in a server.",
                ephemeral=True,
            )
            return

        if len(reason) < 10:
            await interaction.followup.send(
                "Please provide at least 10 non-space characters so moderators "
                "can understand your request.",
                ephemeral=True,
            )
            return

        guild_config = self.config.guild(guild)
        role_id = await guild_config.restricted_role_id()
        if role_id is None or not any(
            role.id == role_id for role in getattr(interaction.user, "roles", ())
        ):
            await interaction.followup.send(
                "Your restricted access has already changed, so this request "
                "could not be submitted.",
                ephemeral=True,
            )
            return

        lock = self._submission_locks.setdefault((guild.id, interaction.user.id), asyncio.Lock())
        async with lock:
            await self._submit_request_locked(interaction, reason, guild_config)

    async def _submit_request_locked(self, interaction, reason, guild_config):
        guild = interaction.guild
        requests = await guild_config.requests()
        if any(
            request.get("user_id") == interaction.user.id
            and request.get("status") == "pending"
            for request in requests.values()
        ):
            await interaction.followup.send(
                "You already have a request awaiting moderator review.",
                ephemeral=True,
            )
            return

        review_channel_id = await guild_config.review_channel_id()
        review_channel = guild.get_channel(review_channel_id) if review_channel_id else None
        if not isinstance(review_channel, discord.TextChannel):
            await interaction.followup.send(
                "The moderator review channel isn't configured correctly. "
                "Please contact a moderator.",
                ephemeral=True,
            )
            return

        request_id = uuid.uuid4().hex
        request = {
            "user_id": interaction.user.id,
            "reason": reason,
            "created_at": datetime.now(timezone.utc).timestamp(),
            "status": "pending",
            "review_message_id": None,
            "review_channel_id": review_channel.id,
        }
        async with guild_config.requests() as stored_requests:
            stored_requests[request_id] = request

        try:
            message = await review_channel.send(
                embed=_review_embed(request),
                view=ReviewView(self, request_id),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException):
            async with guild_config.requests() as stored_requests:
                stored_requests.pop(request_id, None)
            raise

        async with guild_config.requests() as stored_requests:
            stored_requests[request_id]["review_message_id"] = message.id
        await interaction.followup.send(
            "Your request has been sent to the moderation team. "
            "They'll review it as soon as they can.",
            ephemeral=True,
        )

    async def _review_request(
        self, interaction, request_id, *, approve, denial_reason=None, review_message=None
    ):
        guild = interaction.guild
        if guild is None:
            await interaction.response.send_message(
                "This review control can only be used in a server.",
                ephemeral=True,
            )
            return
        if not await self._can_moderate(guild, interaction.user):
            await interaction.response.send_message(
                "You don't have permission to review restricted access requests.",
                ephemeral=True,
            )
            return

        if not approve and denial_reason is None:
            requests = await self.config.guild(guild).requests()
            request = requests.get(request_id)
            if request is None or request.get("status") != "pending":
                await interaction.response.send_message(
                    "This request has already been reviewed or is no longer available.",
                    ephemeral=True,
                )
                return
            await interaction.response.send_modal(
                DenialReasonModal(self, request_id, interaction.message)
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        lock = self._review_locks.setdefault((guild.id, request_id), asyncio.Lock())
        async with lock:
            await self._finish_review(
                interaction,
                request_id,
                approve=approve,
                denial_reason=denial_reason,
                review_message=review_message or interaction.message,
            )

    async def _finish_review(
        self, interaction, request_id, *, approve, denial_reason, review_message
    ):
        guild = interaction.guild
        guild_config = self.config.guild(guild)
        requests = await guild_config.requests()
        request = requests.get(request_id)
        if request is None or request.get("status") != "pending":
            await interaction.followup.send(
                "This request has already been reviewed or is no longer available.",
                ephemeral=True,
            )
            return

        member = guild.get_member(request["user_id"])
        if approve and member is None:
            try:
                member = await guild.fetch_member(request["user_id"])
            except discord.NotFound:
                member = None
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception(
                    "Could not fetch requested member %s in guild %s",
                    request["user_id"],
                    guild.id,
                )
                await interaction.followup.send(
                    "I couldn't look up the member. Please try again.",
                    ephemeral=True,
                )
                return

        if approve and member is not None:
            role_id = await guild_config.restricted_role_id()
            role = guild.get_role(role_id) if role_id else None
            if role is None:
                await interaction.followup.send(
                    "The configured restricted role is missing. No role changes "
                    "were made.",
                    ephemeral=True,
                )
                return
            if role in member.roles:
                try:
                    await member.remove_roles(
                        role,
                        reason=f"Restricted access request approved by {interaction.user}",
                    )
                except (discord.Forbidden, discord.HTTPException):
                    LOGGER.exception(
                        "Could not remove restricted role from member %s in guild %s",
                        member.id,
                        guild.id,
                    )
                    await interaction.followup.send(
                        "I couldn't remove the restricted role. Check my role "
                        "permissions and try again.",
                        ephemeral=True,
                    )
                    return

        if not approve:
            try:
                thread = await self._post_denial(
                    guild, guild_config, request_id, request, interaction.user, denial_reason
                )
            except (discord.Forbidden, discord.HTTPException, ValueError) as error:
                LOGGER.warning(
                    "Could not deliver denial for request %s in guild %s",
                    request_id,
                    guild.id,
                    exc_info=True,
                )
                await interaction.followup.send(
                    f"Couldn't deliver the denial: {error}. The request remains "
                    "pending; correct the issue and try again.",
                    ephemeral=True,
                    view=_restricted_channel_error_view(self, interaction, error),
                )
                return

        outcome = (
            f"Approved by <@{interaction.user.id}>"
            if approve
            else f"Denied by <@{interaction.user.id}> | {thread.mention}"
        )
        async with guild_config.requests() as stored_requests:
            stored_requests[request_id]["status"] = "approved" if approve else "denied"
            stored_requests[request_id]["reviewed_by"] = interaction.user.id
            stored_requests[request_id]["reviewed_at"] = datetime.now(
                timezone.utc
            ).timestamp()
            if not approve:
                stored_requests[request_id]["denial_reason"] = denial_reason

        thread_close_failed = False
        if approve and self._request_thread_id(request) and not request.get("thread_closed_at"):
            try:
                await self._close_followup_after_approval(guild, guild_config, request_id, request)
            except (discord.Forbidden, discord.HTTPException, ValueError):
                thread_close_failed = True
                LOGGER.exception("Could not close approved review thread for %s", request_id)
        try:
            await review_message.edit(
                embed=_review_embed(request, outcome),
                view=ReviewView(self, request_id, disabled=True),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception(
                "Could not update reviewed request %s in guild %s",
                request_id,
                guild.id,
            )
            await interaction.followup.send(
                "Your decision was recorded, but I couldn't update the review "
                "message. Please check my channel permissions."
                + (" The follow-up thread also remains open." if thread_close_failed else ""),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            (
                "Access restored."
                + (" I couldn't close the follow-up thread; please close it manually."
                   if thread_close_failed else "")
                if approve
                else f"Request denied. Conversation: {thread.mention}"
            ),
            ephemeral=True,
        )

    async def _close_followup_after_approval(self, guild, guild_config, request_id, request):
        thread_id = self._request_thread_id(request)
        thread = guild.get_thread(thread_id) or await guild.fetch_channel(thread_id)
        if not isinstance(thread, discord.Thread):
            raise ValueError("the review thread is unavailable")
        if thread.archived:
            await thread.edit(archived=False)
        await thread.send(
            "Your access request was approved. This conversation is now closed.",
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await thread.edit(archived=True, locked=True, reason="Access review approved")
        async with guild_config.requests() as requests:
            requests[request_id]["thread_closed_at"] = datetime.now(timezone.utc).timestamp()

    @staticmethod
    def _request_thread_id(request):
        return request.get("review_thread_id") or request.get("denial_thread_id")

    async def _get_restricted_channel(self, guild, guild_config):
        channel_id = await guild_config.restricted_channel_id()
        if not channel_id:
            raise RestrictedChannelNotConfigured(
                "the restricted channel is not configured in this server; "
                "set it with /restricted channel"
            )
        channel = guild.get_channel(channel_id)
        if channel is None:
            try:
                channel = await guild.fetch_channel(channel_id)
            except discord.NotFound:
                raise ValueError(
                    f"the configured restricted channel (ID {channel_id}) no longer exists"
                )
            except discord.Forbidden:
                raise ValueError(
                    f"I can't access the configured restricted channel (ID {channel_id}); "
                    "check the bot's View Channel permission"
                )
            except discord.InvalidData:
                raise ValueError(
                    f"the configured channel (ID {channel_id}) is not a valid "
                    "channel in this server"
                )
        if not isinstance(channel, discord.TextChannel):
            raise ValueError(
                f"the configured restricted channel (ID {channel_id}) is not a text channel"
            )
        return channel

    async def _prepare_review_thread(self, guild, guild_config, request_id, request, reviewer):
        channel = await self._get_restricted_channel(guild, guild_config)

        bot_permissions = channel.permissions_for(guild.me)
        if not (
            bot_permissions.view_channel
            and bot_permissions.create_private_threads
            and bot_permissions.send_messages_in_threads
            and bot_permissions.manage_threads
        ):
            raise ValueError(
                "the bot needs View Channel, Create Private Threads, "
                "Send Messages in Threads and Manage Threads"
            )
        try:
            member = await guild.fetch_member(request["user_id"])
        except discord.NotFound:
            raise ValueError("the requester is no longer in the server")
        for person, label in ((member, "requester"), (reviewer, "reviewing moderator")):
            permissions = channel.permissions_for(person)
            if not (
                permissions.view_channel
                and permissions.read_message_history
                and permissions.send_messages_in_threads
            ):
                raise ValueError(
                    f"the {label} needs View Channel, "
                    "Read Message History and Send Messages in Threads in the "
                    "restricted channel"
                )

        thread_id = self._request_thread_id(request)
        if thread_id:
            thread = guild.get_thread(thread_id)
            if thread is None:
                try:
                    thread = await guild.fetch_channel(thread_id)
                except discord.NotFound:
                    thread_id = None
                    async with guild_config.requests() as requests:
                        requests[request_id].pop("review_thread_id", None)
                        requests[request_id].pop("denial_thread_id", None)
                        requests[request_id].pop("thread_closed_at", None)
            if thread_id is None:
                thread = None
        if thread_id:
            if (
                not isinstance(thread, discord.Thread)
                or thread.parent_id != channel.id
                or thread.type != discord.ChannelType.private_thread
            ):
                raise ValueError("the saved denial thread is no longer available")
        else:
            thread = await channel.create_thread(
                name=f"Access review {request_id[:8]}",
                type=discord.ChannelType.private_thread,
                invitable=False,
                reason="Restricted access review",
            )
            async with guild_config.requests() as requests:
                requests[request_id]["review_thread_id"] = thread.id

        if thread.archived or thread.locked:
            await thread.edit(archived=False, locked=False)
        if request.get("thread_closed_at"):
            async with guild_config.requests() as requests:
                requests[request_id].pop("thread_closed_at", None)
        await thread.add_user(member)
        await thread.add_user(reviewer)
        return thread, member

    async def _post_denial(self, guild, guild_config, request_id, request, reviewer, reason):
        thread, member = await self._prepare_review_thread(
            guild, guild_config, request_id, request, reviewer
        )
        message = await thread.send(
            f"{member.mention}\n"
            "## Your access request\n"
            "Your request wasn't approved at this time. Your restricted role "
            "has not been removed.\n\n"
            f"**Message from the moderation team:**\n{_quote_moderator_message(reason)}\n\n"
            "**What happens next?**\n"
            "You can reply here if you have questions. Your request does not pause or "
            "cancel any ban deadline already announced in the restricted channel.",
            view=ResolveThreadView(self),
            allowed_mentions=discord.AllowedMentions(
                everyone=False, roles=False, users=[member], replied_user=False
            ),
        )
        async with guild_config.requests() as requests:
            requests[request_id]["denial_message_id"] = message.id
        return thread

    async def _submit_followup(self, interaction, request_id, question, review_message):
        guild = interaction.guild
        if guild is None or not await self._can_moderate(guild, interaction.user):
            await interaction.response.send_message(
                "Only authorized moderators can ask a follow-up.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        lock = self._review_locks.setdefault((guild.id, request_id), asyncio.Lock())
        async with lock:
            guild_config = self.config.guild(guild)
            request = (await guild_config.requests()).get(request_id)
            if request is None or request.get("status") != "pending":
                await interaction.followup.send(
                    "This request is no longer awaiting review.", ephemeral=True
                )
                return
            try:
                thread, member = await self._prepare_review_thread(
                    guild, guild_config, request_id, request, interaction.user
                )
                message = await thread.send(
                    f"{member.mention}\n"
                    "## A question from the moderation team\n"
                    f"{_quote_moderator_message(question)}\n\n"
                    "**What happens next?**\n"
                    "Your access request is still under review. You can reply here. "
                    "Your request does not pause or cancel any ban deadline already "
                    "announced in the restricted channel.",
                    view=ResolveThreadView(self),
                    allowed_mentions=discord.AllowedMentions(
                        everyone=False, roles=False, users=[member], replied_user=False
                    ),
                )
            except (discord.Forbidden, discord.HTTPException, ValueError) as error:
                LOGGER.warning(
                    "Could not deliver follow-up for request %s", request_id, exc_info=True
                )
                await interaction.followup.send(
                    f"Couldn't deliver the follow-up: {error}. The request remains pending.",
                    ephemeral=True,
                    view=_restricted_channel_error_view(self, interaction, error),
                )
                return
            async with guild_config.requests() as requests:
                requests[request_id].setdefault("followups", []).append(
                    {
                        "message_id": message.id,
                        "moderator_id": interaction.user.id,
                        "question": question,
                    }
                )
            try:
                await review_message.edit(
                    embed=_review_embed(request, f"Follow-up requested | {thread.mention}"),
                    view=ReviewView(self, request_id),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception("Could not update review card for request %s", request_id)
                await interaction.followup.send(
                    f"Follow-up sent in {thread.mention}, but I couldn't update the review card.",
                    ephemeral=True,
                )
                return
            await interaction.followup.send(f"Follow-up sent in {thread.mention}.", ephemeral=True)

    async def _resolve_thread(self, interaction, *, action="resolve"):
        guild = interaction.guild
        thread = interaction.channel
        if guild is None or not isinstance(thread, discord.Thread):
            await interaction.response.send_message(
                "This control is only available in a review thread.", ephemeral=True
            )
            return
        if not await self._can_moderate(guild, interaction.user):
            await interaction.response.send_message(
                "Only authorized moderators can close this conversation.", ephemeral=True
            )
            return
        guild_config = self.config.guild(guild)
        requests = await guild_config.requests()
        request_id = next(
            (
                key for key, value in requests.items()
                if self._request_thread_id(value) == thread.id
            ),
            None,
        )
        if request_id is None or requests[request_id].get("status") not in (
            "pending", "denied", "approved", "cleared"
        ):
            await interaction.response.send_message(
                "This conversation is not associated with an active access review.",
                ephemeral=True,
            )
            return

        if requests[request_id]["status"] in ("approved", "cleared") and action != "resolve":
            await interaction.response.send_message(
                "This request is no longer pending; only thread closure remains.",
                ephemeral=True,
            )
            return
        if action in ("kick", "kick_confirmed") and requests[request_id]["status"] != "denied":
            await interaction.response.send_message(
                "A pending request must be denied before a kick can be considered.",
                ephemeral=True,
            )
            return
        if (
            action in ("kick", "kick_confirmed")
            and not interaction.user.guild_permissions.kick_members
        ):
            await interaction.response.send_message(
                "You need Kick Members permission to kick this member.", ephemeral=True
            )
            return
        if action == "kick":
            await interaction.response.send_message(
                "This will kick the requester from the server and close this thread. "
                "Confirm only if that is your intention.",
                view=ConfirmKickView(self, interaction.user.id),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        lock = self._review_locks.setdefault((guild.id, request_id), asyncio.Lock())
        async with lock:
            await self._finish_thread_action(interaction, request_id, action)

    async def _finish_thread_action(self, interaction, request_id, action):
        guild = interaction.guild
        thread = interaction.channel
        guild_config = self.config.guild(guild)
        requests = await guild_config.requests()
        request = requests.get(request_id)
        if request is None or self._request_thread_id(request) != thread.id:
            await interaction.followup.send("This request is no longer available.", ephemeral=True)
            return
        request = dict(request)
        if request.get("thread_closed_at") or thread.locked:
            await interaction.followup.send(
                "This conversation is already closed and cannot be changed here.",
                ephemeral=True,
            )
            return
        if action != "resolve":
            if request.get("status") not in ("pending", "denied") or request.get("thread_action"):
                await interaction.followup.send(
                    "This request already has a final thread decision.", ephemeral=True
                )
                return
            try:
                member = await guild.fetch_member(request["user_id"])
                if action == "restore":
                    if (
                        member.id == guild.owner_id
                        or (
                            interaction.user.id != guild.owner_id
                            and member.top_role >= interaction.user.top_role
                        )
                    ):
                        raise ValueError("the member's role hierarchy prevents this")
                    role_id = await guild_config.restricted_role_id()
                    role = guild.get_role(role_id) if role_id else None
                    if role is None or role not in member.roles:
                        raise ValueError("the member no longer has the configured restricted role")
                    await member.remove_roles(
                        role, reason=f"Access restored by {interaction.user} after review"
                    )
                else:
                    bot_member = guild.me
                    if (
                        bot_member is None
                        or not bot_member.guild_permissions.kick_members
                        or member.id == guild.owner_id
                        or member.top_role >= bot_member.top_role
                        or (
                            interaction.user.id != guild.owner_id
                            and member.top_role >= interaction.user.top_role
                        )
                    ):
                        raise ValueError("Kick Members permission or role hierarchy prevents this")
                    await member.kick(reason=f"Access request rejected by {interaction.user}")
            except discord.NotFound:
                await interaction.followup.send(
                    "The requester is no longer in the server; no action was taken.",
                    ephemeral=True,
                )
                return
            except (discord.Forbidden, discord.HTTPException, ValueError) as error:
                LOGGER.warning("Could not %s member in review thread %s", action, thread.id)
                await interaction.followup.send(
                    f"Couldn't complete the action: {error}. The thread remains open.",
                    ephemeral=True,
                )
                return
            async with guild_config.requests() as stored:
                stored[request_id]["thread_action"] = action
                stored[request_id]["thread_action_by"] = interaction.user.id
                stored[request_id]["thread_action_at"] = datetime.now(timezone.utc).timestamp()
                if request.get("status") == "pending" and action == "restore":
                    stored[request_id]["status"] = "approved"
                    stored[request_id]["reviewed_by"] = interaction.user.id
                    stored[request_id]["reviewed_at"] = datetime.now(timezone.utc).timestamp()

        review_updated = True
        if action != "resolve":
            review_updated = await self._update_thread_decision(
                guild, guild_config, request_id, request, thread, action
            )
        description = {
            "resolve": "A moderator is marking this conversation resolved and closing the thread.",
            "restore": "A moderator has restored access and is closing this thread.",
            "kick_confirmed": "A moderator has kicked the requester and is closing this thread.",
        }[action]
        try:
            await thread.send(
                description,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            await thread.edit(archived=True, locked=True, reason="Access review resolved")
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Could not close review thread %s in guild %s", thread.id, guild.id)
            completed = {
                "resolve": "No member action was taken.",
                "restore": "The member's access was restored.",
                "kick_confirmed": "The member was kicked.",
            }[action]
            await interaction.followup.send(
                f"{completed} I couldn't close and lock this thread. "
                "Check my Manage Threads permission."
                + (
                    " I also couldn't update the original moderator review message."
                    if not review_updated
                    else ""
                ),
                ephemeral=True,
            )
            return
        async with guild_config.requests() as stored:
            stored[request_id]["thread_closed_at"] = datetime.now(timezone.utc).timestamp()
        await interaction.followup.send(
            "The conversation is closed and locked."
            + (" The member's access was restored." if action == "restore" else "")
            + (" The member was kicked." if action == "kick_confirmed" else "")
            + (
                " I couldn't update the original moderator review message."
                if not review_updated
                else ""
            ),
            ephemeral=True,
        )

    async def _update_thread_decision(
        self, guild, guild_config, request_id, request, thread, action
    ):
        channel_id = request.get("review_channel_id") or await guild_config.review_channel_id()
        channel = guild.get_channel(channel_id) if channel_id else None
        message_id = request.get("review_message_id")
        if not isinstance(channel, discord.TextChannel) or not message_id:
            LOGGER.warning("Review message unavailable for request %s", request_id)
            return False
        outcome = "Access restored" if action == "restore" else "Member kicked"
        context = "after follow-up" if request.get("status") == "pending" else "after denial"
        try:
            message = await channel.fetch_message(message_id)
            await message.edit(
                embed=_review_embed(
                    request, f"{outcome} {context} | {thread.mention}"
                ),
                view=ReviewView(self, request_id, disabled=True),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Could not update review message for request %s", request_id)
            return False
        return True

    async def _redact_denial_message(self, guild, request, *, close):
        thread_id = self._request_thread_id(request)
        message_id = request.get("denial_message_id")
        if not thread_id or not message_id:
            return
        if guild is None:
            raise ValueError("the server is unavailable")
        try:
            thread = guild.get_thread(thread_id) or await guild.fetch_channel(thread_id)
            if not isinstance(thread, discord.Thread):
                raise ValueError("the denial thread is unavailable")
            was_archived = thread.archived
            if was_archived:
                await thread.edit(archived=False)
            message = await thread.fetch_message(message_id)
            await message.edit(
                content="This access review message was removed under a data deletion request.",
                view=None if close else ResolveThreadView(self),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            if close:
                await thread.edit(archived=True, locked=True, reason="Access request data deleted")
            elif was_archived:
                await thread.edit(archived=True)
        except discord.NotFound:
            return

    async def _redact_followups(self, guild, request, *, moderator_id=None, close=False):
        thread_id = self._request_thread_id(request)
        followups = [
            item for item in request.get("followups", [])
            if moderator_id is None or item.get("moderator_id") == moderator_id
        ]
        if not thread_id or not followups:
            return
        if guild is None:
            raise ValueError("the server is unavailable")
        try:
            thread = guild.get_thread(thread_id) or await guild.fetch_channel(thread_id)
        except discord.NotFound:
            return
        if not isinstance(thread, discord.Thread):
            raise ValueError("the review thread is unavailable")
        was_archived = thread.archived
        if was_archived:
            await thread.edit(archived=False)
        for item in followups:
            try:
                message = await thread.fetch_message(item["message_id"])
                await message.edit(
                    content="This follow-up was removed under a data deletion request.",
                    view=None if close else ResolveThreadView(self),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.NotFound:
                continue
        if close:
            await thread.edit(archived=True, locked=True, reason="Access request data deleted")
        elif was_archived:
            await thread.edit(archived=True)

    async def _initialize_schedule(self, guild_config):
        channel_id = await guild_config.restricted_channel_id()
        role_id = await guild_config.restricted_role_id()
        if not channel_id or not role_id:
            return
        next_notice_at = await guild_config.next_notice_at()
        ban_at = await guild_config.ban_at()
        if next_notice_at is None and ban_at is None:
            due = add_calendar_months(datetime.now(timezone.utc), THREE_MONTHS)
            await guild_config.next_notice_at.set(due.timestamp())

    async def _process_guild_schedule(self, guild):
        guild_config = self.config.guild(guild)
        await self._initialize_schedule(guild_config)
        role_id = await guild_config.restricted_role_id()
        channel_id = await guild_config.restricted_channel_id()
        if not role_id or not channel_id:
            return

        role = guild.get_role(role_id)
        channel = guild.get_channel(channel_id)
        if role is None or not isinstance(channel, discord.TextChannel):
            LOGGER.error(
                "Restricted access schedule is paused because the configured "
                "role or channel is missing in guild %s",
                guild.id,
            )
            return

        now = datetime.now(timezone.utc).timestamp()
        ban_at = await guild_config.ban_at()
        if ban_at is not None:
            if now < ban_at:
                return
            await self._ban_remaining_members(guild, role, guild_config)
            return

        next_notice_at = await guild_config.next_notice_at()
        if next_notice_at is None or now < next_notice_at:
            return

        ban_deadline = datetime.now(timezone.utc) + NOTICE_PERIOD
        message = await channel.send(
            f"{role.mention} **A friendly reminder:** In one week, on "
            f"<t:{int(ban_deadline.timestamp())}:F>, accounts that still have "
            "the restricted role may be banned from the server, unless they "
            "have an exempt role. If you'd like to stay or think this is a "
            "mistake, please contact our moderators by using the **Request a "
            "review** button in the pinned instructions above. A pending "
            "request does not pause the deadline.",
            allowed_mentions=discord.AllowedMentions(
                users=False,
                roles=[role],
                everyone=False,
            ),
        )
        await guild_config.ban_notice.set({"channel_id": channel.id, "message_id": message.id})
        await guild_config.ban_cleanup_pending.set(False)
        await guild_config.ban_at.set(ban_deadline.timestamp())
        await guild_config.next_notice_at.set(None)

    async def _ban_remaining_members(self, guild, role, guild_config):
        if not await guild_config.ban_cleanup_pending():
            bot_member = guild.me
            if bot_member is None or not bot_member.guild_permissions.ban_members:
                LOGGER.error(
                    "Cannot run restricted-role cleanup in guild %s: missing "
                    "Ban Members permission",
                    guild.id,
                )
                await guild_config.ban_at.set(
                    (datetime.now(timezone.utc) + BAN_RETRY_PERIOD).timestamp()
                )
                return

            try:
                members = [
                    member
                    async for member in guild.fetch_members(limit=None)
                    if role in member.roles
                ]
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception(
                    "Could not fetch members for restricted-role cleanup in guild %s",
                    guild.id,
                )
                await guild_config.ban_at.set(
                    (datetime.now(timezone.utc) + BAN_RETRY_PERIOD).timestamp()
                )
                return

            failures = []
            for member in members:
                try:
                    member = await guild.fetch_member(member.id)
                except discord.NotFound:
                    continue
                except (discord.Forbidden, discord.HTTPException):
                    failures.append(member.id)
                    LOGGER.exception(
                        "Could not check restricted member %s in guild %s",
                        member.id,
                        guild.id,
                    )
                    continue
                exempt_role_ids = set(await guild_config.ban_exempt_role_ids())
                if role not in member.roles or any(
                    member_role.id in exempt_role_ids for member_role in member.roles
                ):
                    continue
                try:
                    await member.ban(reason="One-week restricted access notice expired")
                except (discord.Forbidden, discord.HTTPException):
                    failures.append(member.id)
                    LOGGER.exception(
                        "Could not ban restricted member %s in guild %s",
                        member.id,
                        guild.id,
                    )

            if failures:
                await guild_config.ban_at.set(
                    (datetime.now(timezone.utc) + BAN_RETRY_PERIOD).timestamp()
                )
                return

            await guild_config.ban_cleanup_pending.set(True)

        if not await self._delete_ban_notice(guild, guild_config):
            await guild_config.ban_at.set(
                (datetime.now(timezone.utc) + BAN_RETRY_PERIOD).timestamp()
            )
            return

        next_notice = add_calendar_months(datetime.now(timezone.utc), THREE_MONTHS)
        await guild_config.next_notice_at.set(next_notice.timestamp())
        await guild_config.ban_at.set(None)
        await guild_config.ban_cleanup_pending.set(False)

    async def _delete_ban_notice(self, guild, guild_config):
        notice = await guild_config.ban_notice()
        if notice is None:
            return True
        try:
            channel = guild.get_channel(notice["channel_id"])
            if channel is None:
                channel = await guild.fetch_channel(notice["channel_id"])
            if not isinstance(channel, discord.TextChannel):
                LOGGER.error(
                    "Cannot remove restricted ban notice in guild %s: channel missing", guild.id
                )
                return False
            await channel.get_partial_message(notice["message_id"]).delete()
        except discord.NotFound:
            pass
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception("Could not remove restricted ban notice in guild %s", guild.id)
            return False
        await guild_config.ban_notice.set(None)
        return True

    @commands.hybrid_group(invoke_without_command=True)
    @commands.guild_only()
    async def restricted(self, ctx):
        """Configure restricted access and review requests."""
        guild_config = self.config.guild(ctx.guild)
        channel_id = await guild_config.restricted_channel_id()
        role_id = await guild_config.restricted_role_id()
        review_channel_id = await guild_config.review_channel_id()
        staff_role_id = await guild_config.staff_role_id()
        next_notice_at = await guild_config.next_notice_at()
        ban_at = await guild_config.ban_at()

        def mention(role_or_channel, value):
            if role_or_channel == "role":
                item = ctx.guild.get_role(value) if value else None
            else:
                item = ctx.guild.get_channel(value) if value else None
            if item:
                return item.mention
            return f"ID {value} (not in cache)" if value else "Not configured"

        notice = (
            f"<t:{int(next_notice_at)}:F>"
            if next_notice_at is not None
            else f"Ban deadline <t:{int(ban_at)}:F>" if ban_at is not None else "Not scheduled"
        )
        await self._send_context(
            ctx,
            "**Restricted access settings**\n"
            f"Channel: {mention('channel', channel_id)}\n"
            f"Restricted role: {mention('role', role_id)}\n"
            f"Review channel: {mention('channel', review_channel_id)}\n"
            f"Authorized staff role: {mention('role', staff_role_id)}\n"
            f"Next notice: {notice}",
        )

    @restricted.command(name="channel")
    @commands.admin_or_permissions(manage_guild=True)
    async def set_restricted_channel(self, ctx, channel: discord.TextChannel):
        """Set the restricted channel and post its pinned instructions."""
        bot_member = ctx.guild.me
        permissions = channel.permissions_for(bot_member)
        # Older discord.py versions cannot preflight the Pin Messages permission.
        can_pin = getattr(permissions, "pin_messages", None)
        if not (
            permissions.view_channel
            and permissions.send_messages
            and permissions.embed_links
            and can_pin is not False
        ):
            await self._send_context(
                ctx,
                "I need View Channel, Send Messages, Embed Links, and Pin "
                "Messages permissions there to post and pin the instructions.",
            )
            return

        guild_config = self.config.guild(ctx.guild)
        previous_channel_id = await guild_config.restricted_channel_id()
        previous_message_id = await guild_config.restricted_message_id()
        view = RequestPanelView(self)
        previous_channel = (
            ctx.guild.get_channel(previous_channel_id) if previous_channel_id else None
        )
        message = None
        if isinstance(previous_channel, discord.TextChannel) and previous_message_id:
            try:
                message = await previous_channel.fetch_message(previous_message_id)
            except discord.NotFound:
                message = None

        if message is not None and previous_channel.id == channel.id:
            try:
                await message.edit(embed=_welcome_embed(), view=view)
                await message.pin(reason="Restricted access instructions")
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception(
                    "Could not update restricted instructions in guild %s",
                    ctx.guild.id,
                )
                await self._send_context(
                    ctx,
                    "I couldn't update or pin the instructions; the restricted "
                    "channel setting was not changed. Check my Pin Messages "
                    "permission and the channel's pinned-message limit.",
                )
                return
        else:
            try:
                message = await channel.send(
                    embed=_welcome_embed(),
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception(
                    "Could not post restricted instructions in guild %s",
                    ctx.guild.id,
                )
                await self._send_context(
                    ctx,
                    "I couldn't post the instructions, so the restricted channel "
                    "was not changed. Check my channel permissions.",
                )
                return
            try:
                await message.pin(reason="Restricted access instructions")
            except (discord.Forbidden, discord.HTTPException) as error:
                LOGGER.exception(
                    "Could not pin restricted instructions in guild %s",
                    ctx.guild.id,
                )
                cleanup_warning = ""
                try:
                    await message.delete()
                except (discord.Forbidden, discord.HTTPException):
                    LOGGER.exception(
                        "Could not remove unpinned restricted instructions in guild %s",
                        ctx.guild.id,
                    )
                    cleanup_warning = " Please delete the unpinned instructions manually."
                await self._send_context(
                    ctx,
                    "I posted the instructions but couldn't pin them, so the "
                    "restricted channel was not changed. Check my Pin Messages "
                    "permission and the channel's pinned-message limit. "
                    f"Discord returned HTTP {error.status} (code {error.code})."
                    + cleanup_warning,
                )
                return

        await guild_config.restricted_channel_id.set(channel.id)
        await guild_config.restricted_message_id.set(message.id)
        await self._initialize_schedule(guild_config)
        old_panel_warning = False
        if (
            previous_message_id
            and isinstance(previous_channel, discord.TextChannel)
            and previous_channel.id != channel.id
        ):
            try:
                previous_message = await previous_channel.fetch_message(
                    previous_message_id
                )
                await previous_message.unpin(reason="Restricted access channel changed")
            except discord.NotFound:
                pass
            except (discord.Forbidden, discord.HTTPException):
                old_panel_warning = True
                LOGGER.exception(
                    "Could not unpin the previous restricted panel in guild %s",
                    ctx.guild.id,
                )
        await self._send_context(
            ctx,
            f"Restricted channel set to {channel.mention}; the access "
            "instructions are posted and pinned."
            + (
                " I couldn't unpin the previous panel; please remove it manually."
                if old_panel_warning
                else ""
            ),
        )

    @restricted.command(name="role")
    @commands.admin_or_permissions(manage_guild=True)
    async def set_restricted_role(self, ctx, role: discord.Role):
        """Choose the role used to limit member access."""
        bot_member = ctx.guild.me
        if (
            bot_member is None
            or not bot_member.guild_permissions.manage_roles
            or role.is_default()
            or role.managed
            or role >= bot_member.top_role
        ):
            await self._send_context(
                ctx,
                "I need Manage Roles, and the restricted role must be a "
                "regular role below my highest role.",
            )
            return
        await self.config.guild(ctx.guild).restricted_role_id.set(role.id)
        await self._initialize_schedule(self.config.guild(ctx.guild))
        await self._send_context(
            ctx,
            f"Restricted access will use {role.mention}.",
        )

    @restricted.command(name="exemptrole")
    @commands.admin_or_permissions(manage_guild=True)
    async def toggle_exempt_role(self, ctx, role: Optional[discord.Role] = None):
        """Toggle a role's exemption from scheduled bans, or list exemptions."""
        guild_config = self.config.guild(ctx.guild)
        action = ""
        async with guild_config.ban_exempt_role_ids() as role_ids:
            if role is not None:
                if role.id in role_ids:
                    role_ids.remove(role.id)
                    action = f"Removed {role.mention} from scheduled-ban exemptions.\n"
                else:
                    role_ids.append(role.id)
                    action = f"Added {role.mention} to scheduled-ban exemptions.\n"
            exemptions = []
            for role_id in role_ids:
                exempt_role = ctx.guild.get_role(role_id)
                exemptions.append(
                    exempt_role.mention if exempt_role else f"ID {role_id} (not in cache)"
                )
        await self._send_context(
            ctx,
            f"{action}Exempt roles: {', '.join(exemptions) if exemptions else 'None'}",
        )

    @restricted.command(name="reviewchannel")
    @commands.admin_or_permissions(manage_guild=True)
    async def set_review_channel(self, ctx, channel: discord.TextChannel):
        """Choose where access requests are sent for moderator review."""
        permissions = channel.permissions_for(ctx.guild.me)
        if not (
            permissions.view_channel
            and permissions.send_messages
            and permissions.embed_links
        ):
            await self._send_context(
                ctx,
                "I need View Channel, Send Messages, and Embed Links "
                "permissions in the review channel.",
            )
            return
        await self.config.guild(ctx.guild).review_channel_id.set(channel.id)
        await self._send_context(ctx, f"Review requests will be sent to {channel.mention}.")

    @restricted.command(name="staffrole")
    @commands.admin_or_permissions(manage_guild=True)
    async def set_staff_role(self, ctx, role: discord.Role):
        """Authorize members with this role to restrict or review users."""
        if role.is_default() or role.managed:
            await self._send_context(
                ctx,
                "Choose a regular server role, not @everyone or a managed role.",
            )
            return
        await self.config.guild(ctx.guild).staff_role_id.set(role.id)
        await self._send_context(
            ctx,
            f"Members with {role.mention} can now restrict members, "
            "restore access, and review requests.",
        )

    @restricted.command(name="clearstaffrole")
    @commands.admin_or_permissions(manage_guild=True)
    async def clear_staff_role(self, ctx):
        """Remove the configured moderator role."""
        await self.config.guild(ctx.guild).staff_role_id.set(None)
        await self._send_context(ctx, "The authorized staff role was removed.")

    @restricted.command(name="clearrequests")
    @commands.guild_only()
    async def clear_requests(self, ctx, member: discord.Member):
        """Clear a member's pending requests so they can request another review."""
        if not await self._can_moderate(ctx.guild, ctx.author):
            await self._send_context(ctx, "You aren't authorized to clear requests.")
            return
        if ctx.interaction is not None:
            await ctx.defer(ephemeral=True)

        guild_config = self.config.guild(ctx.guild)
        submission_lock = self._submission_locks.setdefault(
            (ctx.guild.id, member.id), asyncio.Lock()
        )
        cleared = 0
        update_failures = 0
        async with submission_lock:
            requests = await guild_config.requests()
            request_ids = [
                request_id
                for request_id, request in requests.items()
                if request.get("user_id") == member.id and request.get("status") == "pending"
            ]
            for request_id in request_ids:
                lock = self._review_locks.setdefault((ctx.guild.id, request_id), asyncio.Lock())
                async with lock:
                    async with guild_config.requests() as requests:
                        request = requests.get(request_id)
                        if request is None or request.get("status") != "pending":
                            continue
                        request["status"] = "cleared"
                        request["reviewed_by"] = ctx.author.id
                        request["reviewed_at"] = datetime.now(timezone.utc).timestamp()
                        request = dict(request)
                    cleared += 1
                    if not await self._disable_cleared_review(
                        ctx.guild, guild_config, request_id, request, ctx.author.id
                    ):
                        update_failures += 1

        if not cleared:
            await self._send_context(ctx, f"{member.mention} has no pending requests.")
            return
        message = (
            f"Cleared {cleared} pending request(s) for {member.mention}. "
            "They can now request another review."
        )
        if update_failures:
            message += (
                f" I couldn't update {update_failures} review message(s); "
                "their controls will no longer work."
            )
        await self._send_context(ctx, message)

    async def _disable_cleared_review(self, guild, guild_config, request_id, request, moderator_id):
        message_id = request.get("review_message_id")
        if not message_id:
            return True
        channel_id = request.get("review_channel_id") or await guild_config.review_channel_id()
        try:
            if not channel_id:
                raise ValueError("the review channel is not configured")
            channel = guild.get_channel(channel_id) or await guild.fetch_channel(channel_id)
            if not isinstance(channel, discord.TextChannel):
                raise ValueError("the review channel is not a text channel")
            message = await channel.fetch_message(message_id)
            await message.edit(
                embed=_review_embed(request, f"Cleared by <@{moderator_id}>"),
                view=ReviewView(self, request_id, disabled=True),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.NotFound:
            return True
        except (discord.Forbidden, discord.HTTPException, ValueError):
            LOGGER.warning(
                "Could not update cleared review request %s in guild %s",
                request_id, guild.id, exc_info=True,
            )
            return False
        return True

    @restricted.command(name="restrict")
    @commands.guild_only()
    async def restrict_member(self, ctx, member: discord.Member):
        """Apply the restricted role to a member."""
        if not await self._can_moderate(ctx.guild, ctx.author):
            await self._send_context(ctx, "You aren't authorized to restrict members.")
            return
        role_id = await self.config.guild(ctx.guild).restricted_role_id()
        role = ctx.guild.get_role(role_id) if role_id else None
        if role is None:
            await self._send_context(ctx, "Configure the restricted role first.")
            return
        if member == ctx.guild.me or member.top_role >= ctx.author.top_role:
            await self._send_context(
                ctx,
                "You can't restrict a member with a role equal to or higher "
                "than your highest role.",
            )
            return
        if role in member.roles:
            await self._send_context(ctx, f"{member.mention} already has {role.mention}.")
            return
        try:
            await member.add_roles(role, reason=f"Restricted by {ctx.author}")
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception(
                "Could not add restricted role to member %s in guild %s",
                member.id,
                ctx.guild.id,
            )
            await self._send_context(
                ctx,
                "I couldn't apply the restricted role. Check my role "
                "permissions and hierarchy.",
            )
            return
        await self._send_context(ctx, f"Applied {role.mention} to {member.mention}.")

    @restricted.command(name="unrestrict")
    @commands.guild_only()
    async def unrestrict_member(self, ctx, member: discord.Member):
        """Remove the restricted role from a member."""
        if not await self._can_moderate(ctx.guild, ctx.author):
            await self._send_context(ctx, "You aren't authorized to restore access.")
            return
        role_id = await self.config.guild(ctx.guild).restricted_role_id()
        role = ctx.guild.get_role(role_id) if role_id else None
        if role is None:
            await self._send_context(ctx, "Configure the restricted role first.")
            return
        if member == ctx.guild.me or member.top_role >= ctx.author.top_role:
            await self._send_context(
                ctx,
                "You can't restore access for a member with a role equal to or "
                "higher than your highest role.",
            )
            return
        if role not in member.roles:
            await self._send_context(ctx, f"{member.mention} doesn't have {role.mention}.")
            return
        try:
            await member.remove_roles(role, reason=f"Access restored by {ctx.author}")
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.exception(
                "Could not remove restricted role from member %s in guild %s",
                member.id,
                ctx.guild.id,
            )
            await self._send_context(
                ctx,
                "I couldn't remove the restricted role. Check my role "
                "permissions and hierarchy.",
            )
            return
        await self._send_context(ctx, f"Restored access for {member.mention}.")

    @tasks.loop(minutes=10)
    async def restriction_schedule(self):
        for guild in self.bot.guilds:
            try:
                await self._process_guild_schedule(guild)
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception(
                    "Restricted access schedule failed in guild %s",
                    guild.id,
                )

    @restriction_schedule.before_loop
    async def before_restriction_schedule(self):
        await self.bot.wait_until_ready()

    async def red_get_data_for_user(self, *, user_id):
        data = []
        for guild_id in await self.config.all_guilds():
            requests = await self.config.guild_from_id(guild_id).requests()
            data.extend(
                {"guild_id": guild_id, "request_id": request_id, **request}
                for request_id, request in requests.items()
                if user_id
                in (
                    request.get("user_id"),
                    request.get("reviewed_by"),
                    request.get("thread_action_by"),
                )
                or any(
                    item.get("moderator_id") == user_id for item in request.get("followups", [])
                )
            )
        if not data:
            return {}
        return {
            "restricted_access_requests.json": BytesIO(
                json.dumps(data, indent=2).encode("utf-8")
            )
        }

    async def red_delete_data_for_user(self, *, requester, user_id):
        for guild_id in await self.config.all_guilds():
            guild_config = self.config.guild_from_id(guild_id)
            requests = await guild_config.requests()
            requester_ids = [
                request_id
                for request_id, request in requests.items()
                if request.get("user_id") == user_id
            ]
            reviewer_ids = [
                request_id
                for request_id, request in requests.items()
                if request.get("reviewed_by") == user_id
                and request_id not in requester_ids
            ]
            for request_id, request in requests.items():
                if request_id in requester_ids:
                    continue
                if any(
                    item.get("moderator_id") == user_id for item in request.get("followups", [])
                ):
                    guild = self.bot.get_guild(int(guild_id))
                    await self._redact_followups(guild, request, moderator_id=user_id)
                    async with guild_config.requests() as stored_requests:
                        stored_requests[request_id]["followups"] = [
                            item for item in stored_requests[request_id].get("followups", [])
                            if item.get("moderator_id") != user_id
                        ]
            async with guild_config.requests() as stored_requests:
                for request in stored_requests.values():
                    if request.get("thread_action_by") == user_id:
                        request.pop("thread_action_by", None)
            for request_id in requester_ids:
                request = requests[request_id]
                message_id = request.get("review_message_id")
                guild = self.bot.get_guild(int(guild_id))
                await self._redact_followups(guild, request, close=True)
                await self._redact_denial_message(guild, request, close=True)
                channel_id = (
                    request.get("review_channel_id") or await guild_config.review_channel_id()
                )
                channel = guild.get_channel(channel_id) if guild and channel_id else None
                if message_id and isinstance(channel, discord.TextChannel):
                    try:
                        message = await channel.fetch_message(message_id)
                        await message.edit(
                            content=(
                                "This access request was removed under a data "
                                "deletion request."
                            ),
                            embed=None,
                            view=None,
                        )
                    except discord.NotFound:
                        pass
                    except (discord.Forbidden, discord.HTTPException):
                        LOGGER.exception(
                            "Could not redact deleted access request %s in guild %s",
                            request_id,
                            guild_id,
                        )
                async with guild_config.requests() as stored_requests:
                    stored_requests.pop(request_id, None)
            for request_id in reviewer_ids:
                request = requests[request_id]
                message_id = request.get("review_message_id")
                guild = self.bot.get_guild(int(guild_id))
                await self._redact_denial_message(guild, request, close=False)
                channel_id = (
                    request.get("review_channel_id") or await guild_config.review_channel_id()
                )
                channel = guild.get_channel(channel_id) if guild and channel_id else None
                request.pop("reviewed_by", None)
                async with guild_config.requests() as stored_requests:
                    stored_requests[request_id].pop("reviewed_by", None)
                    stored_requests[request_id].pop("denial_reason", None)
                if message_id and isinstance(channel, discord.TextChannel):
                    try:
                        message = await channel.fetch_message(message_id)
                        outcome = {
                            "restore": "Access restored after denial",
                            "kick_confirmed": "Member kicked after denial",
                        }.get(request.get("thread_action"), request["status"].title())
                        await message.edit(
                            embed=_review_embed(request, outcome),
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                    except discord.NotFound:
                        pass
                    except (discord.Forbidden, discord.HTTPException):
                        LOGGER.exception(
                            "Could not redact reviewer from request %s in guild %s",
                            request_id,
                            guild_id,
                        )

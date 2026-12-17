from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import uuid

import discord
from discord.ext import tasks
from red_commons.logging import getLogger
from redbot.core import Config, commands

from .logic import add_calendar_months

LOGGER = getLogger("red.brainscoop-cogs.restrictedaccess")
THREE_MONTHS = 3
NOTICE_PERIOD = timedelta(days=7)
BAN_RETRY_PERIOD = timedelta(hours=1)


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
    if status:
        description += f"\n\n**Review outcome:** {status}"
    return discord.Embed(
        title="Restricted access review",
        description=description,
        colour=discord.Colour.orange(),
        timestamp=datetime.fromtimestamp(request["created_at"], timezone.utc),
    )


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


class ReviewView(discord.ui.View):
    def __init__(self, cog, request_id, disabled=False):
        super().__init__(timeout=None)
        self.add_item(ReviewActionButton(cog, request_id, True, disabled))
        self.add_item(ReviewActionButton(cog, request_id, False, disabled))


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


class RestrictedAccess(commands.Cog, name="restricted"):
    """Manage restricted member access and review requests."""

    def __init__(self, bot):
        self.bot = bot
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
        )

    async def cog_load(self):
        self.bot.add_view(RequestPanelView(self))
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

    async def cog_unload(self):
        self.restriction_schedule.cancel()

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

    async def _review_request(self, interaction, request_id, *, approve):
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

        guild_config = self.config.guild(guild)
        requests = await guild_config.requests()
        request = requests.get(request_id)
        if request is None or request.get("status") != "pending":
            await interaction.response.send_message(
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
                await interaction.response.send_message(
                    "I couldn't look up the member. Please try again.",
                    ephemeral=True,
                )
                return

        if approve and member is not None:
            role_id = await guild_config.restricted_role_id()
            role = guild.get_role(role_id) if role_id else None
            if role is None:
                await interaction.response.send_message(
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
                    await interaction.response.send_message(
                        "I couldn't remove the restricted role. Check my role "
                        "permissions and try again.",
                        ephemeral=True,
                    )
                    return

        outcome = (
            f"Approved by <@{interaction.user.id}>"
            if approve
            else f"Denied by <@{interaction.user.id}>"
        )
        async with guild_config.requests() as stored_requests:
            stored_requests[request_id]["status"] = "approved" if approve else "denied"
            stored_requests[request_id]["reviewed_by"] = interaction.user.id
            stored_requests[request_id]["reviewed_at"] = datetime.now(
                timezone.utc
            ).timestamp()

        await interaction.response.defer(ephemeral=True)
        try:
            await interaction.message.edit(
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
                "message. Please check my channel permissions.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            "Access restored." if approve else "Request denied.",
            ephemeral=True,
        )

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
        await channel.send(
            f"{role.mention} **One-week notice:** If you still have the "
            f"restricted role after <t:{int(ban_deadline.timestamp())}:F>, "
            "your account will be banned from the server. If you believe "
            "this is a mistake, submit an access review request using the "
            "button pinned above.",
            allowed_mentions=discord.AllowedMentions(
                users=False,
                roles=[role],
                everyone=False,
            ),
        )
        await guild_config.ban_at.set(ban_deadline.timestamp())
        await guild_config.next_notice_at.set(None)

    async def _ban_remaining_members(self, guild, role, guild_config):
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

        next_notice = add_calendar_months(datetime.now(timezone.utc), THREE_MONTHS)
        await guild_config.ban_at.set(None)
        await guild_config.next_notice_at.set(next_notice.timestamp())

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
            return item.mention if item else "Not configured"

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
        if not (
            permissions.view_channel
            and permissions.send_messages
            and permissions.embed_links
            and permissions.manage_messages
        ):
            await self._send_context(
                ctx,
                "I need View Channel, Send Messages, Embed Links, and Manage "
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
                    "I couldn't update the pinned instructions. Check my "
                    "permissions in that channel.",
                )
                return
        else:
            try:
                message = await channel.send(
                    embed=_welcome_embed(),
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                await message.pin(reason="Restricted access instructions")
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception(
                    "Could not post and pin restricted instructions in guild %s",
                    ctx.guild.id,
                )
                await self._send_context(
                    ctx,
                    "I couldn't post and pin the instructions. Check my "
                    "permissions in that channel.",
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
                in (request.get("user_id"), request.get("reviewed_by"))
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
            for request_id in requester_ids:
                request = requests[request_id]
                message_id = request.get("review_message_id")
                guild = self.bot.get_guild(int(guild_id))
                channel_id = await guild_config.review_channel_id()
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
                channel_id = await guild_config.review_channel_id()
                channel = guild.get_channel(channel_id) if guild and channel_id else None
                request.pop("reviewed_by", None)
                async with guild_config.requests() as stored_requests:
                    stored_requests[request_id].pop("reviewed_by", None)
                if message_id and isinstance(channel, discord.TextChannel):
                    try:
                        message = await channel.fetch_message(message_id)
                        await message.edit(
                            embed=_review_embed(request, request["status"].title()),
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

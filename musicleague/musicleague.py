import asyncio
import copy
import json
import os
import platform
import uuid
from datetime import date, datetime, timedelta
from importlib import metadata as importlib_metadata
from io import BytesIO
from typing import Optional
from urllib.parse import urlsplit

import discord
import pytz
from discord.ext import tasks
from red_commons.logging import getLogger
from redbot.core import Config, commands

from .logic import (
    MATCH_MIN_SCORE,
    cast_vote,
    classify_duplicate_submission,
    get_prompt_target_week,
    get_playlist_links,
    get_round_scores,
    get_round_winners,
    get_week_start_and_phase,
    parse_music_link,
    remove_vote,
    score_track_match,
)
from .resolver import TrackResolver, identity_indexes

LOGGER = getLogger("red.brainscoop-cogs.musicleague")

EMBED_ACCENT = discord.Colour.from_rgb(255, 184, 0)
EMBED_SUCCESS = discord.Colour.from_rgb(66, 186, 120)
EMBED_WARNING = discord.Colour.from_rgb(242, 170, 61)
EMBED_ERROR = discord.Colour.from_rgb(222, 82, 82)
MUSIC_LEAGUE_BANNER = os.path.join(os.path.dirname(__file__), "assets", "music-league-banner.png")
MUSIC_LEAGUE_BANNER_MEDIA = "attachment://music-league-banner.png"


async def _is_game_master_or_admin(ctx):
    if (
        await ctx.bot.is_owner(ctx.author)
        or await ctx.bot.is_admin(ctx.author)
        or ctx.author.guild_permissions.manage_guild
    ):
        return True
    cog = ctx.cog
    if cog is None or ctx.guild is None:
        return False
    role_id = await cog.config.guild(ctx.guild).game_master_role_id()
    return role_id is not None and any(
        role.id == role_id for role in ctx.author.roles
    )


def _game_master_or_admin():
    return commands.check(_is_game_master_or_admin)


def _banner_file():
    return discord.File(MUSIC_LEAGUE_BANNER, filename="music-league-banner.png")


def _with_public_banner(ephemeral, banner_media, files, show_banner=None):
    if show_banner is False or (show_banner is None and ephemeral):
        return banner_media, files
    banner_media = banner_media or MUSIC_LEAGUE_BANNER_MEDIA
    output_files = list(files or [])
    if not any(
        getattr(file, "filename", None) == "music-league-banner.png"
        for file in output_files
    ):
        output_files.insert(0, _banner_file())
    return banner_media, output_files


def _music_league_embed(title, description, colour=EMBED_ACCENT):
    embed = discord.Embed(title=title, description=description, colour=colour)
    embed.set_footer(text="A weekly music challenge")
    return embed


def _music_league_layout_view(
    embed,
    controls=None,
    leading_text=None,
    banner_media=None,
):
    required_components = (
        "LayoutView",
        "Container",
        "TextDisplay",
        "Separator",
        "ActionRow",
        "MediaGallery",
    )
    if not all(hasattr(discord.ui, name) for name in required_components):
        return None

    view = discord.ui.LayoutView(timeout=getattr(controls, "timeout", None))
    container = discord.ui.Container(accent_colour=embed.colour or EMBED_ACCENT)
    if banner_media:
        container.add_item(
            discord.ui.MediaGallery().add_item(
                media=banner_media,
                description="Music League · weekly song challenge",
            )
        )

    if leading_text:
        container.add_item(discord.ui.TextDisplay(leading_text))
    if embed.title:
        container.add_item(discord.ui.TextDisplay(f"## {embed.title}"))
    if embed.description:
        container.add_item(discord.ui.TextDisplay(embed.description))

    fields = embed.fields
    if fields and (embed.title or embed.description or leading_text):
        container.add_item(discord.ui.Separator())
    for index, field in enumerate(fields):
        if index:
            container.add_item(discord.ui.Separator())
        text = discord.ui.TextDisplay(f"### {field.name}\n{field.value}")
        thumbnail_url = getattr(embed.thumbnail, "url", None)
        if (
            thumbnail_url
            and len(fields) == 1
            and hasattr(discord.ui, "Section")
            and hasattr(discord.ui, "Thumbnail")
        ):
            container.add_item(
                discord.ui.Section(
                    text,
                    accessory=discord.ui.Thumbnail(
                        media=thumbnail_url,
                        description="Track artwork",
                    ),
                )
            )
        else:
            container.add_item(text)

    if embed.footer.text:
        container.add_item(discord.ui.Separator())
        container.add_item(discord.ui.TextDisplay(f"-# {embed.footer.text}"))

    if controls is not None and controls.children:
        items = list(controls.children)
        for item in items:
            controls.remove_item(item)
        container.add_item(discord.ui.ActionRow(*items))

    view.add_item(container)
    return view


async def _respond_with_music_league_embed(
    interaction,
    embed,
    *,
    content=None,
    view=None,
    banner_media=None,
    files=None,
    show_banner=None,
    **kwargs,
):
    banner_media, files = _with_public_banner(
        kwargs.get("ephemeral"), banner_media, files, show_banner
    )
    layout_view = _music_league_layout_view(
        embed,
        controls=view,
        leading_text=content,
        banner_media=banner_media,
    )
    if layout_view is not None:
        send_kwargs = dict(kwargs)
        if files:
            send_kwargs["files"] = files
        return await interaction.response.send_message(view=layout_view, **send_kwargs)
    return await interaction.response.send_message(
        content=content,
        embed=embed,
        view=view,
        **kwargs,
    )


def _submission_open_embed(
    week_start,
    timezone_name,
    prompt,
    submit_button_available=True,
    now=None,
    closes_at=None,
    force_deadline_after_now=False,
):
    timezone = pytz.timezone(timezone_name)
    closes_on = date.fromisoformat(week_start) + timedelta(days=3)
    if closes_at is None and force_deadline_after_now:
        local_now = now or datetime.now(timezone)
        if local_now.tzinfo is None:
            local_now = timezone.localize(local_now)
        else:
            local_now = local_now.astimezone(timezone)
        while closes_on <= local_now.date():
            closes_on += timedelta(days=7)
    if closes_at is None:
        closes_at = timezone.localize(
            datetime.combine(closes_on, datetime.min.time())
        )
    elif isinstance(closes_at, (int, float)):
        closes_at = datetime.fromtimestamp(closes_at, timezone)
    theme = " ".join(str(prompt or "").splitlines()).strip()[:500]
    has_theme = bool(theme)
    theme = (
        discord.utils.escape_mentions(discord.utils.escape_markdown(theme))
        if has_theme
        else "Wildcard week"
    )
    invitation = (
        "Every great playlist starts with one song. Find the track that fits "
        "this week's theme and bring it to the party."
        if has_theme
        else "No set theme this week—bring a track you love and surprise us!"
    )
    embed = _music_league_embed(
        "🎵 Submissions are open",
        (
            "## This week's theme\n"
            f"# **{theme}**\n\n"
            f"{invitation}"
        ),
    )
    embed.add_field(
        name="Your mission",
        value="Choose **one song** that makes you think, feel, dance, or sing.",
        inline=False,
    )
    embed.add_field(
        name="Make your pick",
        value=(
            (
                "Tap **Submit a song** below"
                if submit_button_available
                else "Use `/musicleague submit`"
            )
            + " and share a Spotify or YouTube Music/YouTube track link. "
            "You can swap your pick before voting begins."
        ),
        inline=False,
    )
    embed.add_field(
        name="The week at a glance",
        value=(
            f"Entries close <t:{int(closes_at.timestamp())}:F>. "
            "Voting opens right after—then the whole community gets to choose."
        ),
        inline=False,
    )
    embed.set_footer(text=f"Music League · Week of {week_start} · Let the playlist begin!")
    return embed


def _ranked_score_lines(round_data, limit=None):
    scores = get_round_scores(round_data)
    ranked = sorted(
        round_data.get("submissions", []),
        key=lambda song: scores[str(song["user_id"])],
        reverse=True,
    )
    medals = ("🥇", "🥈", "🥉")
    lines = []
    for song in ranked[:limit] if limit is not None else ranked:
        score = scores[str(song["user_id"])]
        rank = 1 + sum(value > score for value in scores.values())
        medal = medals[rank - 1] if rank <= len(medals) else f"`{rank:02d}`"
        title = discord.utils.escape_mentions(
            discord.utils.escape_markdown(str(song.get("title") or "Unknown track")[:80])
        )
        lines.append(f"{medal} **{title}** — {score} point{'s' if score != 1 else ''}")
    return lines, len(ranked)


def _results_embed(week_start, round_data, button_available=True, theme_chosen=False):
    winner_ids = get_round_winners(round_data)
    winners = ", ".join(f"<@{user_id}>" for user_id in winner_ids)
    target_week_start = get_prompt_target_week(get_prompt_target_week(week_start))
    if theme_chosen:
        prize = f"The theme for the week of **{target_week_start}** is locked in."
    else:
        how = (
            "Press **Choose the theme** below"
            if button_available
            else "Use `/musicleague prompt`"
        )
        prize = (
            f"**{winners or 'The winner'} picks the theme** for the week of "
            f"**{target_week_start}**.\n{how}. Only the winner(s) can do this; "
            "when there is a tie, the first winner to choose sets the theme."
        )
    lines, ranked_count = _ranked_score_lines(round_data, limit=3)
    if ranked_count > 3:
        lines.append(f"…and {ranked_count - 3} more in `/musicleague scoreboard`.")
    winner_notice = (
        (
            f"## THE RESULTS ARE IN\n"
            f"**Week of {week_start}** · Congratulations, {winners}!"
        )
        if winner_ids
        else f"## THE RESULTS ARE IN\n**Week of {week_start}**"
    )
    embed = _music_league_embed(
        f"🏆 Music League results · {week_start}",
        f"{winner_notice}\n\n{prize}\n\n### Top 3\n" + "\n".join(lines),
        EMBED_SUCCESS,
    )
    return embed


def _preview_embed(
    title,
    description,
    *,
    when,
    visibility,
    colour=EMBED_ACCENT,
):
    description = (
        f"{description}\n\n"
        f"**When you'll see it:** {when}\n"
        f"**Visibility:** {visibility}"
    )
    embed = _music_league_embed(title, description, colour)
    embed.set_footer(text="PREVIEW ONLY · Sample content; no songs or votes are saved.")
    return embed


class VoteAllocationButton(discord.ui.Button):
    def __init__(self, cog, week_start, song_number, points, disabled=False, generation=None):
        label = (
            "Remove vote"
            if points is None
            else f"{points} point{'s' if points != 1 else ''}"
        )
        style = (
            discord.ButtonStyle.secondary
            if points is None
            else discord.ButtonStyle.primary
        )
        super().__init__(label=label, style=style, disabled=disabled)
        self.cog = cog
        self.week_start = week_start
        self.song_number = song_number
        self.points = points
        self.generation = generation

    async def callback(self, interaction):
        await self.cog._save_button_vote(
            interaction,
            self.week_start,
            self.song_number,
            self.points,
            generation=self.generation,
        )


class VoteAllocationView(discord.ui.View):
    def __init__(self, cog, week_start, song_number, disabled=False, generation=None):
        super().__init__(timeout=300)
        for points in (1, 2, 3, None):
            self.add_item(
                VoteAllocationButton(
                    cog,
                    week_start,
                    song_number,
                    points,
                    disabled=disabled,
                    generation=generation,
                )
            )


if hasattr(discord.ui, "DynamicItem"):
    class PlaylistVoteButton(
        discord.ui.DynamicItem[discord.ui.Button],
        template=r"^mlv:(?P<week_start>\d{4}-\d{2}-\d{2}):(?P<song_number>\d+)(?::(?P<generation>[0-9a-f]{12}))?$",
    ):
        def __init__(self, week_start, song_number, generation=None):
            self.week_start = week_start
            self.song_number = song_number
            self.generation = generation
            button = discord.ui.Button(
                label="Vote",
                style=discord.ButtonStyle.primary,
                custom_id=f"mlv:{week_start}:{song_number}" + (f":{generation}" if generation else ""),
            )
            super().__init__(button)

        @classmethod
        async def from_custom_id(cls, _interaction, _item, match):
            return cls(match["week_start"], int(match["song_number"]), match["generation"])

        async def callback(self, interaction):
            cog = interaction.client.get_cog("musicleague")
            embed = _music_league_embed(
                "Music League unavailable",
                "The voting controls are temporarily unavailable.",
                EMBED_ERROR,
            )
            if cog is None:
                await _respond_with_music_league_embed(
                    interaction,
                    embed,
                    ephemeral=True,
                )
                return
            await cog._show_vote_options(
                interaction,
                self.week_start,
                self.song_number,
                generation=self.generation,
            )

    class RetiredPlaylistListenButton(
        discord.ui.DynamicItem[discord.ui.Button],
        template=(
            r"^mll:(?P<week_start>\d{4}-\d{2}-\d{2}):(?P<song_number>\d+)"
            r"(?::(?P<generation>[0-9a-f]{12}))?$"
        ),
    ):
        @classmethod
        async def from_custom_id(cls, _interaction, _item, _match):
            return cls()

        def __init__(self):
            super().__init__(
                discord.ui.Button(
                    label="Removed control",
                    style=discord.ButtonStyle.secondary,
                    custom_id="mll:2000-01-01:0",
                )
            )

        async def callback(self, interaction):
            await _respond_with_music_league_embed(
                interaction,
                _music_league_embed(
                    "Listening control removed",
                    "This older playlist control is no longer available. "
                    "Use the Spotify or YouTube Music links shown on the song.",
                    EMBED_WARNING,
                ),
                ephemeral=True,
            )

    class SubmitSongButton(
        discord.ui.DynamicItem[discord.ui.Button],
        template=r"^mlsubmit:open$",
    ):
        def __init__(self):
            button = discord.ui.Button(
                label="Submit a song",
                emoji="🎵",
                style=discord.ButtonStyle.success,
                custom_id="mlsubmit:open",
            )
            super().__init__(button)

        @classmethod
        async def from_custom_id(cls, _interaction, _item, _match):
            return cls()

        async def callback(self, interaction):
            cog = interaction.client.get_cog("musicleague")
            if cog is None:
                await _respond_with_music_league_embed(
                    interaction,
                    _music_league_embed(
                        "Music League unavailable",
                        "The submission controls are temporarily unavailable.",
                        EMBED_ERROR,
                    ),
                    ephemeral=True,
                )
                return
            if interaction.guild is None:
                await cog._respond_with_embed(
                    interaction,
                    _music_league_embed(
                        "⚠️ Server only",
                        "Song submissions are only available in a server.",
                        EMBED_WARNING,
                    ),
                    ephemeral=True,
                )
                return
            week_start, phase, _ = await cog._get_weekly_state(interaction.guild)
            if phase != "submissions":
                await cog._respond_with_embed(
                    interaction,
                    _music_league_embed(
                        "Submissions are closed",
                        "Submissions will reopen next round.",
                        EMBED_WARNING,
                    ),
                    ephemeral=True,
                )
                return
            rounds = await cog.config.guild(interaction.guild).rounds()
            submissions = rounds.get(week_start, {}).get("submissions", [])
            if any(song.get("user_id") == interaction.user.id for song in submissions):
                embed, view = cog._submission_preview(
                    interaction.guild,
                    interaction.user.id,
                    _music_league_embed(
                        "Already submitted",
                        "You've already submitted a song this round.",
                        EMBED_WARNING,
                    ),
                    submissions,
                )
                await cog._respond_with_embed(
                    interaction,
                    embed,
                    view=view,
                    ephemeral=True,
                )
                return
            await interaction.response.send_modal(
                SubmitSongModal(cog, interaction.guild.id)
            )

    class ChooseThemeButton(
        discord.ui.DynamicItem[discord.ui.Button],
        template=r"^mlprompt:(?P<week_start>\d{4}-\d{2}-\d{2})$",
    ):
        def __init__(self, week_start, theme_chosen=False):
            self.week_start = week_start
            button = discord.ui.Button(
                label="Theme chosen" if theme_chosen else "Choose the theme",
                emoji="👑",
                style=discord.ButtonStyle.primary,
                custom_id=f"mlprompt:{week_start}",
                disabled=theme_chosen,
            )
            super().__init__(button)

        @classmethod
        async def from_custom_id(cls, _interaction, _item, match):
            return cls(match["week_start"])

        async def callback(self, interaction):
            cog = interaction.client.get_cog("musicleague")
            if cog is None or interaction.guild is None:
                await _respond_with_music_league_embed(
                    interaction,
                    _music_league_embed(
                        "Music League unavailable",
                        "The theme controls are temporarily unavailable.",
                        EMBED_ERROR,
                    ),
                    ephemeral=True,
                )
                return
            error = await cog._theme_choice_error(
                interaction.guild, interaction.user.id, self.week_start
            )
            if error is not None:
                await cog._respond_with_embed(
                    interaction,
                    _music_league_embed("⚠️ Theme not set", error, EMBED_WARNING),
                    ephemeral=True,
                )
                return
            await interaction.response.send_modal(
                ChooseThemeModal(cog, interaction.guild.id, self.week_start)
            )


class ChangeSubmissionButton(discord.ui.Button):
    def __init__(self, cog, guild_id, user_id):
        super().__init__(
            label="Change submission",
            emoji="✏️",
            style=discord.ButtonStyle.secondary,
        )
        self.cog = cog
        self.guild_id = guild_id
        self.user_id = user_id

    async def callback(self, interaction):
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or interaction.user.id != self.user_id
        ):
            await self.cog._respond_with_embed(
                interaction,
                _music_league_embed(
                    "🔒 Not your submission",
                    "Only the player who submitted this song can change it here.",
                    EMBED_WARNING,
                ),
                ephemeral=True,
            )
            return
        week_start, phase, _ = await self.cog._get_weekly_state(interaction.guild)
        if phase != "submissions":
            await self.cog._respond_with_embed(
                interaction,
                _music_league_embed(
                    "Submissions are closed",
                    "This round's lineup is locked in. You can change your song "
                    "when the next submission round opens.",
                    EMBED_WARNING,
                ),
                ephemeral=True,
            )
            return
        rounds = await self.cog.config.guild(interaction.guild).rounds()
        song = next(
            (
                song
                for song in rounds.get(week_start, {}).get("submissions", [])
                if song.get("user_id") == interaction.user.id
            ),
            None,
        )
        if song is None:
            await self.cog._respond_with_embed(
                interaction,
                _music_league_embed(
                    "Submission not found",
                    "Submit a song for the current round before changing it.",
                    EMBED_WARNING,
                ),
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(
            SubmitSongModal(
                self.cog,
                interaction.guild.id,
                replacing=True,
                default_url=song.get("original_url") or song.get("url"),
            )
        )


class AdminActionButton(discord.ui.Button):
    def __init__(self, cog, ctx, *, action):
        labels = {"restart": "Confirm restart", "voting": "Open voting"}
        super().__init__(
            label=labels[action],
            style=(
                discord.ButtonStyle.danger
                if action == "restart"
                else discord.ButtonStyle.primary
            ),
        )
        self.cog = cog
        self.ctx = ctx
        self.guild_id = ctx.guild.id
        self.user_id = ctx.author.id
        self.action = action
        self.used = False
        self.lock = asyncio.Lock()

    async def callback(self, interaction):
        if (
            interaction.guild is None
            or interaction.guild.id != self.guild_id
            or interaction.user.id != self.user_id
        ):
            await self.cog._respond_with_embed(
                interaction,
                _music_league_embed(
                    "🔒 Not your control",
                    "Only the person who requested this action can use this button.",
                    EMBED_WARNING,
                ),
                ephemeral=True,
            )
            return
        async with self.lock:
            if self.used:
                await self.cog._respond_with_embed(
                    interaction,
                    _music_league_embed(
                        "Action already used", "This button has already been used.", EMBED_WARNING
                    ),
                    ephemeral=True,
                )
                return
            command = self.cog.restart if self.action == "restart" else self.cog.trigger_phase
            # Component interactions cannot be passed to Context.from_interaction.
            message = copy.copy(self.ctx.message)
            message.author = interaction.user
            ctx = type(self.ctx)(
                message=message,
                bot=self.ctx.bot,
                view=self.ctx.view,
                prefix=self.ctx.prefix,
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
                await self.cog._respond_with_embed(
                    interaction,
                    _music_league_embed(
                        "Permission required",
                        "You no longer have permission to perform this action.",
                        EMBED_WARNING,
                    ),
                    ephemeral=True,
                )
                return
            self.used = True
        if self.action == "restart":
            await ctx.invoke(command, confirm=True)
        else:
            await ctx.defer(ephemeral=True)
            await ctx.invoke(command, phase="voting")


class ChooseThemeModal(discord.ui.Modal):
    def __init__(self, cog, guild_id, week_start):
        super().__init__(title="Choose the theme", timeout=600)
        self.cog = cog
        self.guild_id = guild_id
        self.week_start = week_start
        self.theme_input = discord.ui.TextInput(
            label="Playlist theme",
            placeholder="Songs for a midnight drive",
            required=True,
            max_length=500,
        )
        self.add_item(self.theme_input)

    async def on_submit(self, interaction):
        guild = interaction.guild
        if guild is None or guild.id != self.guild_id:
            await self.cog._respond_with_embed(
                interaction,
                _music_league_embed(
                    "🔒 Form expired",
                    "This form is no longer valid for this server.",
                    EMBED_WARNING,
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        title, description, colour = await self.cog._set_winner_prompt(
            guild,
            interaction.user.id,
            self.theme_input.value,
            results_week_start=self.week_start,
        )
        await self.cog._edit_original_with_embed(
            interaction,
            _music_league_embed(title, description, colour),
        )


class SubmitSongModal(discord.ui.Modal):
    def __init__(self, cog, guild_id, replacing=False, default_url=None):
        super().__init__(
            title="Change your submission" if replacing else "Submit a song",
            timeout=None,
        )
        self.cog = cog
        self.guild_id = guild_id
        self.url_input = discord.ui.TextInput(
            label="Song link",
            placeholder="Paste a Spotify or YouTube Music/YouTube track link",
            default=str(default_url or ""),
            required=True,
            max_length=2048,
        )
        self.add_item(self.url_input)

    async def on_submit(self, interaction):
        guild = interaction.guild
        if guild is None or guild.id != self.guild_id:
            await self.cog._respond_with_embed(
                interaction,
                _music_league_embed(
                    "🔒 Submission form expired",
                    "This form is no longer valid for this server.",
                    EMBED_WARNING,
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        title, description, colour = await self.cog._process_submission(
            guild,
            interaction.user.id,
            self.url_input.value,
        )
        embed, view = await self.cog._submission_confirmation(
            guild, interaction.user.id, title, description, colour
        )
        await self.cog._edit_original_with_embed(
            interaction,
            embed,
            view=view,
        )

    async def on_error(self, interaction, error):
        LOGGER.exception(
            "Music League submission form failed for guild %s and user %s",
            self.guild_id,
            getattr(interaction.user, "id", "unknown"),
            exc_info=(type(error), error, error.__traceback__),
        )
        embed = _music_league_embed(
            "⚠️ Submission failed",
            "Your song could not be submitted. Please try again and report this "
            "error to a server admin if it continues.",
            EMBED_ERROR,
        )
        try:
            if interaction.response.is_done():
                await interaction.followup.send(
                    embed=embed,
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            else:
                await interaction.response.send_message(
                    embed=embed,
                    ephemeral=True,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except discord.HTTPException:
            LOGGER.warning(
                "Could not report Music League submission failure to the user",
                exc_info=True,
            )


class MusicLeague(commands.Cog, name="musicleague"):
    """Server-specific Music League commands."""

    def __init__(self, bot):
        self.bot = bot
        self._dynamic_items_registered = False
        self._announcement_locks = {}
        self.track_resolver = TrackResolver()
        self.config = Config.get_conf(self, identifier=817362450991, force_registration=True)
        self.config.register_guild(
            announcement_channel_id=None,
            notification_role_id=None,
            game_master_role_id=None,
            rounds={},
            submissions=[],
            timezone="UTC",
            track_identity_cache={},
            duplicate_scope="league",
            same_work_policy="block",
        )

    async def _send_embed(
        self,
        destination,
        title,
        description,
        *,
        colour=EMBED_ACCENT,
        content=None,
        view=None,
        **kwargs,
    ):
        return await self._send_embed_object(
            destination,
            _music_league_embed(title, description, colour),
            content=content,
            view=view,
            **kwargs,
        )

    async def _send_embed_object(
        self,
        destination,
        embed,
        *,
        content=None,
        view=None,
        banner_media=None,
        files=None,
        show_banner=None,
        **kwargs,
    ):
        banner_media, files = _with_public_banner(
            kwargs.get("ephemeral"), banner_media, files, show_banner
        )
        layout_view = _music_league_layout_view(
            embed,
            controls=view,
            leading_text=content,
            banner_media=banner_media,
        )
        if layout_view is not None:
            if files:
                kwargs["files"] = files
            return await destination.send(view=layout_view, **kwargs)
        if banner_media:
            embed.set_image(url=banner_media)
        if files:
            kwargs["files"] = files
        return await destination.send(
            content=content,
            embed=embed,
            view=view,
            **kwargs,
        )

    async def _respond_with_embed(
        self,
        interaction,
        embed,
        *,
        content=None,
        view=None,
        banner_media=None,
        files=None,
        show_banner=None,
        **kwargs,
    ):
        return await _respond_with_music_league_embed(
            interaction,
            embed,
            content=content,
            view=view,
            banner_media=banner_media,
            files=files,
            show_banner=show_banner,
            **kwargs,
        )

    async def _edit_original_with_embed(
        self,
        interaction,
        embed,
        view=None,
        banner_media=None,
        files=None,
    ):
        layout_view = _music_league_layout_view(
            embed,
            controls=view,
            banner_media=banner_media,
        )
        if layout_view is not None:
            kwargs = {"content": None, "view": layout_view}
            if files:
                kwargs["attachments"] = files
            return await interaction.edit_original_response(
                **kwargs,
            )
        return await interaction.edit_original_response(
            content=None,
            embed=embed,
            view=view,
        )

    def _results_view(self, week_start, theme_chosen):
        if not self._dynamic_items_registered:
            return None
        view = discord.ui.View(timeout=None)
        view.add_item(ChooseThemeButton(week_start, theme_chosen))
        return view

    @staticmethod
    def _theme_is_chosen(rounds, results_week_start):
        target = get_prompt_target_week(get_prompt_target_week(results_week_start))
        return bool(rounds.get(target, {}).get("prompt"))

    async def _post_results(self, guild, channel, week_start):
        rounds = await self.config.guild(guild).rounds()
        round_data = rounds[week_start]
        chosen = self._theme_is_chosen(rounds, week_start)
        try:
            message = await self._send_embed_object(
                channel,
                _results_embed(week_start, round_data, self._dynamic_items_registered, chosen),
                view=self._results_view(week_start, chosen),
                allowed_mentions=discord.AllowedMentions(
                    users=[discord.Object(id=i) for i in get_round_winners(round_data)],
                    everyone=False,
                    roles=False,
                ),
            )
        except discord.HTTPException:
            LOGGER.exception(
                "Failed to post results for round %s in guild %s", week_start, guild.id
            )
            return False
        async with self.config.guild(guild).rounds() as rounds:
            rounds[week_start]["results_message_id"] = message.id
            rounds[week_start]["results_channel_id"] = channel.id
        return True

    async def _refresh_results(self, guild, week_start):
        """Disable the theme button on posted results once a theme is set."""
        rounds = await self.config.guild(guild).rounds()
        round_data = rounds.get(week_start, {})
        message_id = round_data.get("results_message_id")
        if message_id is None or not self._theme_is_chosen(rounds, week_start):
            return
        channel = guild.get_channel(round_data.get("results_channel_id"))
        if channel is None:
            return
        embed = _results_embed(week_start, round_data, theme_chosen=True)
        controls = self._results_view(week_start, True)
        layout_view = _music_league_layout_view(
            embed,
            controls=controls,
            banner_media=MUSIC_LEAGUE_BANNER_MEDIA,
        )
        try:
            message = await channel.fetch_message(message_id)
            if layout_view is not None:
                await message.edit(
                    view=layout_view,
                    attachments=[_banner_file()],
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            else:
                embed.set_image(url=MUSIC_LEAGUE_BANNER_MEDIA)
                await message.edit(
                    embed=embed,
                    view=controls,
                    attachments=[_banner_file()],
                )
        except discord.HTTPException:
            LOGGER.warning(
                "Could not update results message for round %s in guild %s",
                week_start,
                guild.id,
                exc_info=True,
            )

    async def _find_submission_announcement(self, guild, channel, week_start):
        rounds = await self.config.guild(guild).rounds()
        round_data = rounds.get(week_start, {})
        message_id = round_data.get("submission_announcement_message_id")
        if message_id is not None:
            try:
                return await channel.fetch_message(message_id)
            except discord.NotFound:
                pass
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.warning(
                    "Could not fetch submission announcement for round %s in guild %s",
                    week_start,
                    guild.id,
                    exc_info=True,
                )
                return None

        bot_user_id = getattr(getattr(guild, "me", None), "id", None)
        async for candidate in channel.history(limit=50):
            if bot_user_id is not None and candidate.author.id != bot_user_id:
                continue
            fragments = [str(candidate.content or "")]
            fragments.extend(
                " ".join(
                    str(part or "")
                    for part in (
                        embed.title,
                        embed.description,
                        embed.footer.text if embed.footer else None,
                    )
                )
                for embed in candidate.embeds
            )
            for component in candidate.components:
                try:
                    fragments.append(json.dumps(component.to_dict()))
                except (AttributeError, TypeError, ValueError):
                    fragments.append(str(component))
            text = "\n".join(fragments)
            if week_start in text and (
                "Submissions are open" in text
                or "The playlist starts with you" in text
            ):
                return candidate
        return None

    async def _refresh_submission_announcement(self, guild, week_start):
        guild_config = self.config.guild(guild)
        rounds = await guild_config.rounds()
        round_data = rounds.get(week_start, {})
        channel_id = round_data.get("submission_announcement_channel_id")
        if channel_id is None:
            channel_id = await guild_config.announcement_channel_id()
        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            return False
        try:
            message = await self._find_submission_announcement(
                guild, channel, week_start
            )
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.warning(
                "Could not locate submission announcement for round %s in guild %s",
                week_start,
                guild.id,
                exc_info=True,
            )
            return False
        if message is None:
            return False

        role_id = await guild_config.notification_role_id()
        role = guild.get_role(role_id) if role_id is not None else None
        role_mention = role.mention if role is not None else None
        embed = _submission_open_embed(
            week_start,
            await guild_config.timezone(),
            round_data.get("prompt"),
            self._dynamic_items_registered,
        )
        controls = self._submission_button_view()
        layout_view = _music_league_layout_view(
            embed,
            controls=controls,
            leading_text=role_mention,
            banner_media=MUSIC_LEAGUE_BANNER_MEDIA,
        )
        try:
            if layout_view is not None:
                await message.edit(
                    content=None,
                    view=layout_view,
                    attachments=[_banner_file()],
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            else:
                embed.set_image(url=MUSIC_LEAGUE_BANNER_MEDIA)
                await message.edit(
                    content=role_mention,
                    embed=embed,
                    view=controls,
                    attachments=[_banner_file()],
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except (discord.Forbidden, discord.HTTPException):
            LOGGER.warning(
                "Could not refresh submission announcement for round %s in guild %s",
                week_start,
                guild.id,
                exc_info=True,
            )
            return False
        async with guild_config.rounds() as mutable_rounds:
            mutable_rounds[week_start]["submission_announcement_message_id"] = message.id
            mutable_rounds[week_start]["submission_announcement_channel_id"] = channel.id
        return True

    async def _theme_choice_error(self, guild, user_id, results_week_start=None):
        week_start, _, _ = await self._get_weekly_state(guild)
        current_week = datetime.strptime(week_start, "%Y-%m-%d").date()
        previous_week_start = (current_week - timedelta(days=7)).isoformat()
        if results_week_start not in (None, previous_week_start):
            return "The time to choose that theme has passed."
        rounds = await self.config.guild(guild).rounds()
        previous_round = rounds.get(previous_week_start)
        winners = get_round_winners(previous_round) if previous_round else []
        if not winners:
            return "The previous round has no scored winner yet."
        if user_id not in winners:
            return "Only a winner of the previous round can choose this prompt."
        target = rounds.get(get_prompt_target_week(week_start), {})
        if target.get("prompt_author_id") not in (None, user_id):
            return "Another tied winner has already set this prompt."
        return None

    async def _set_winner_prompt(self, guild, user_id, prompt, results_week_start=None):
        prompt = prompt.strip()
        if not prompt:
            return "Choose a theme", "Enter a prompt for the next playlist.", EMBED_WARNING
        if len(prompt) > 500:
            return (
                "⚠️ Theme is too long",
                "Prompts must be 500 characters or fewer.",
                EMBED_WARNING,
            )
        week_start, _, _ = await self._get_weekly_state(guild)
        current_week = datetime.strptime(week_start, "%Y-%m-%d").date()
        previous_week_start = (current_week - timedelta(days=7)).isoformat()
        target_week_start = get_prompt_target_week(week_start)
        # The lock makes "first tied winner wins" hold for simultaneous submissions.
        async with self._announcement_locks.setdefault(guild.id, asyncio.Lock()):
            error = await self._theme_choice_error(guild, user_id, results_week_start)
            if error is not None:
                return "⚠️ Theme not set", error, EMBED_WARNING
            async with self.config.guild(guild).rounds() as rounds:
                target_round = rounds.setdefault(
                    target_week_start,
                    {
                        "announced_phase": None,
                        "prompt": None,
                        "submissions": [],
                        "votes": {},
                    },
                )
                target_round["prompt"] = prompt
                target_round["prompt_author_id"] = user_id
        await self._refresh_results(guild, previous_week_start)
        return (
            "✅ Playlist theme set",
            f"### Your theme is locked in!\n\n**Week of {target_week_start}**\n\n"
            "Start thinking about the song that will set the mood!",
            EMBED_SUCCESS,
        )

    def _submission_button_view(self, preview=False):
        if not preview and not self._dynamic_items_registered:
            return None
        view = discord.ui.View(timeout=None)
        if preview:
            view.add_item(
                discord.ui.Button(
                    label="Submit a song",
                    emoji="🎵",
                    style=discord.ButtonStyle.success,
                    disabled=True,
                )
            )
        else:
            view.add_item(SubmitSongButton())
        return view

    async def _submission_confirmation(
        self, guild, user_id, title, description, colour
    ):
        embed = _music_league_embed(title, description, colour)
        if colour != EMBED_SUCCESS:
            return embed, None
        week_start, phase, _ = await self._get_weekly_state(guild)
        if phase != "submissions":
            return embed, None
        rounds = await self.config.guild(guild).rounds()
        submissions = rounds.get(week_start, {}).get("submissions", [])
        return self._submission_preview(guild, user_id, embed, submissions)

    def _submission_preview(self, guild, user_id, embed, submissions):
        for number, song in enumerate(submissions, start=1):
            if song.get("user_id") != user_id:
                continue
            embed.add_field(
                name="Here's your playlist entry",
                value=self._submission_component_text(number, song, guild),
                inline=False,
            )
            artwork = song.get("artwork_url")
            if self._is_https_url(artwork):
                embed.set_thumbnail(url=artwork)
            view = discord.ui.View(timeout=600)
            view.add_item(ChangeSubmissionButton(self, guild.id, user_id))
            return embed, view
        return embed, None

    async def cog_load(self):
        if self._components_v2_available():
            LOGGER.info(
                "Music League playlist and submission buttons are enabled "
                "with discord.py %s",
                getattr(discord, "__version__", "unknown"),
            )
            self.bot.add_dynamic_items(
                PlaylistVoteButton,
                RetiredPlaylistListenButton,
                SubmitSongButton,
                ChooseThemeButton,
            )
            self._dynamic_items_registered = True
        else:
            LOGGER.error(
                "Interactive Music League playlist voting and the submission "
                "button require discord.py 2.6.0+ Components V2 and dynamic item "
                "APIs; found discord.py %s. Use slash commands for submissions "
                "on this bot version.",
                getattr(discord, "__version__", "unknown"),
            )
        self.weekly_schedule.start()

    async def cog_unload(self):
        self.weekly_schedule.cancel()
        await self.track_resolver.close()
        if self._dynamic_items_registered:
            self.bot.remove_dynamic_items(
                PlaylistVoteButton,
                RetiredPlaylistListenButton,
                SubmitSongButton,
                ChooseThemeButton,
            )

    async def _lookup_track(
        self, guild, url, identity=None, force=False, cache=None, diagnostics=None
    ):
        guild_config = self.config.guild(guild)
        persist_cache = cache is None
        if cache is None:
            cache = dict(await guild_config.track_identity_cache())
        resolve_kwargs = {"force": force}
        if diagnostics is not None:
            resolve_kwargs["diagnostics"] = diagnostics
        resolved, error = await self.track_resolver.resolve(url, cache, **resolve_kwargs)
        if persist_cache:
            await guild_config.track_identity_cache.set(cache)
        return resolved, error

    async def _persist_resolved_identity(
        self, guild, identity, previous_identity=None
    ):
        guild_config = self.config.guild(guild)
        cache = dict(await guild_config.track_identity_cache())
        if previous_identity is not None:
            old_indexes = set(identity_indexes(previous_identity))
            for key in old_indexes - set(identity_indexes(identity)):
                cache.pop(key, None)
        manual = identity.get("resolved_via") == "manual"
        for key in identity_indexes(identity):
            existing = cache.get(key)
            if isinstance(existing, dict):
                existing["identity"] = identity
                if manual:
                    existing["expires_at"] = None
            else:
                cache[key] = {
                    "identity": identity,
                    "expires_at": (
                        None
                        if manual
                        else datetime.now().timestamp() + 24 * 60 * 60
                    ),
                }
        await guild_config.track_identity_cache.set(cache)

    @staticmethod
    def _is_https_url(url):
        if not isinstance(url, str):
            return False
        try:
            parsed = urlsplit(url)
            hostname = parsed.hostname
        except ValueError:
            return False
        return (
            parsed.scheme.lower() == "https"
            and bool(hostname)
            and len(url) <= 2048
            and "\r" not in url
            and "\n" not in url
        )

    async def _enrich_submissions(self, guild, submissions):
        for song in submissions:
            identity = song.get("track_identity")
            if identity:
                self._apply_identity_to_song(song, identity)
                continue
            original_url = song.get("original_url") or song.get("url")
            if not original_url:
                continue
            resolved, _ = await self._lookup_track(guild, original_url)
            if resolved:
                song["track_identity"] = resolved
                self._apply_identity_to_song(song, resolved)

    @staticmethod
    def _apply_identity_to_song(song, identity):
        song["title"] = identity.get("title") or song.get("title") or "Unknown track"
        artists = identity.get("artists") or []
        song["artist"] = artists[0] if artists else None
        song["album"] = identity.get("album")
        song["artwork_url"] = identity.get("artwork_url")
        song["spotify_url"] = identity.get("spotify_url")
        song["youtube_music_url"] = identity.get("ytm_url")
        song["spotify_link_kind"] = identity.get("spotify_link_kind")
        song["ytm_link_kind"] = identity.get("ytm_link_kind")
        song["normalized_url"] = identity.get("spotify_url") if identity.get(
            "spotify_id"
        ) else identity.get("ytm_url")
        song["platform"] = (
            "spotify" if identity.get("spotify_id") and not identity.get("ytm_video_ids")
            else "youtube"
        )

    @staticmethod
    def _stored_song_identity(song):
        identity = song.get("track_identity")
        if identity:
            return identity
        legacy = {
            "spotify_id": None,
            "ytm_video_ids": [],
            "isrc": song.get("isrc"),
            "title": song.get("title"),
            "artists": [song.get("artist")] if song.get("artist") else [],
            "album": song.get("album"),
        }
        parsed = parse_music_link(
            song.get("original_url") or song.get("url") or ""
        )
        if parsed.get("platform") == "spotify":
            legacy["spotify_id"] = parsed.get("source_id")
        elif parsed.get("platform") == "youtube":
            legacy["ytm_video_ids"] = [parsed.get("source_id")]
        return legacy

    def _components_v2_available(self):
        return all(
            hasattr(discord.ui, name)
            for name in (
                "LayoutView",
                "Container",
                "Section",
                "TextDisplay",
                "Separator",
                "DynamicItem",
                "Button",
                "ActionRow",
                "MediaGallery",
            )
        ) and all(
            hasattr(self.bot, name)
            for name in ("add_dynamic_items", "remove_dynamic_items")
        )

    @staticmethod
    def _component_tree_count(component):
        count = 1
        for child in getattr(component, "children", ()):
            count += MusicLeague._component_tree_count(child)
        accessory = getattr(component, "accessory", None)
        if accessory is not None:
            count += MusicLeague._component_tree_count(accessory)
        return count

    @staticmethod
    def _get_voting_deadline(week_start, timezone_name):
        timezone = pytz.timezone(timezone_name)
        deadline_date = date.fromisoformat(week_start) + timedelta(days=7)
        return timezone.localize(datetime.combine(deadline_date, datetime.min.time()))

    def _empty_round_embed(self, week_start, timezone_name):
        # The next round opens at the moment this round's voting would have closed.
        next_round = int(self._get_voting_deadline(week_start, timezone_name).timestamp())
        return _music_league_embed(
            "🔇 No songs this week",
            (
                "### No songs were submitted, so there's no voting this round\n\n"
                f"Submissions for the next round open <t:{next_round}:F> "
                f"(<t:{next_round}:R>)."
            ),
            EMBED_WARNING,
        )

    def _playlist_link_labels(self, song):
        return get_playlist_links(song)

    @staticmethod
    def _service_emoji(guild, name):
        if guild is None:
            return ""
        emoji = next(
            (
                emoji
                for emoji in guild.emojis
                if emoji.name.casefold() == name.casefold()
            ),
            None,
        )
        return f"{emoji} " if emoji is not None else ""

    def _submission_component_text(self, number, song, guild=None):
        raw_title = str(song.get("title") or "Unknown title")
        raw_title = raw_title.replace("\r", " ").replace("\n", " ")[:200]
        title = discord.utils.escape_markdown(raw_title)
        lines = [f"### {number:02d} · {title}"]
        artist = song.get("artist")
        if artist:
            artist = str(artist).replace("\r", " ").replace("\n", " ")[:200]
            lines.append(discord.utils.escape_markdown(artist))
        album = song.get("album")
        if album:
            album = str(album).replace("\r", " ").replace("\n", " ")[:150]
            lines.append(f"*{discord.utils.escape_markdown(album)}*")
        links = self._playlist_link_labels(song)
        if links:
            formatted_links = []
            for label, url in links:
                emoji_name = {
                    "Listen on Spotify": "Spotify",
                    "Listen on YouTube Music": "Youtube",
                }.get(label)
                emoji = self._service_emoji(guild, emoji_name) if emoji_name else ""
                formatted_links.append(
                    f"{emoji}[{label}]"
                    f"({url.replace('(', '%28').replace(')', '%29')})"
                )
            lines.append(" · ".join(formatted_links))
        return "\n".join(lines)

    def _playlist_layout_views(
        self,
        week_start,
        submissions,
        prompt,
        deadline,
        notification_role=None,
        preview=False,
        guild=None,
        banner_media=None,
        generation=None,
    ):
        if not self._components_v2_available():
            raise RuntimeError(
                "Playlist voting requires discord.py 2.6.0 or newer with "
                "Components V2 and dynamic item support."
            )

        accent = EMBED_ACCENT
        theme = (
            discord.utils.escape_mentions(
                discord.utils.escape_markdown(
                    " ".join(str(prompt).splitlines())[:250]
                )
            )
            if prompt
            else "Wildcard week"
        )
        deadline_long = discord.utils.format_dt(deadline, style="f")
        deadline_relative = discord.utils.format_dt(deadline, style="R")
        header_lines = [
            "## The listening party is open!",
            "### This week's theme",
            f"# **{theme}**",
            (
                f"**{len(submissions)} songs** · Voting closes {deadline_long}"
            ),
            f"### Week of {week_start}",
        ]
        if preview:
            header_lines.insert(0, "### PREVIEW ONLY · Sample playlist")
            header_lines.insert(
                1,
                (
                    "**When you'll see it:** Automatically posted when voting "
                    "opens, or returned by `/musicleague playlist`.\n"
                    "**Visibility:** Public announcement; the `/playlist` "
                    "command copy is ephemeral to its caller."
                ),
            )
        if notification_role:
            header_lines.append(notification_role)
        header_text = "\n".join(header_lines)
        if preview:
            footer_text = (
                "Preview only · Vote buttons are disabled; nothing will be saved."
            )
        else:
            footer_text = (
                f"Voting closes **{deadline_relative}** · "
                "Give every song a listen, then spend your 7 points across "
                "your favorites."
            )
        max_page_text = 4000 - len(header_text) - len(footer_text) - 16
        pages = []
        current_page = []
        current_page_length = 0
        for number, song in enumerate(submissions, start=1):
            entry_text = self._submission_component_text(number, song, guild)
            if current_page and (
                len(current_page) >= 5
                or current_page_length + len(entry_text) > max_page_text
            ):
                pages.append(current_page)
                current_page = []
                current_page_length = 0
            if len(entry_text) > max_page_text:
                raise RuntimeError(
                    f"Submission {number} is too long to fit in a playlist message."
                )
            current_page.append((number, song, entry_text))
            current_page_length += len(entry_text)
        if current_page:
            pages.append(current_page)
        if not pages:
            pages = [[]]
        views = []

        for page_index, page_submissions in enumerate(pages):
            view = discord.ui.LayoutView(timeout=None)
            playlist_container = discord.ui.Container(accent_colour=accent)
            if banner_media:
                playlist_container.add_item(
                    discord.ui.MediaGallery().add_item(
                        media=banner_media,
                        description="Music League · weekly song challenge",
                    )
                )
            if page_index == 0:
                playlist_container.add_item(discord.ui.TextDisplay(header_text))
                playlist_container.add_item(discord.ui.Separator())
            else:
                playlist_container.add_item(
                    discord.ui.TextDisplay(
                        (
                            "## The listening party continues\n"
                            f"### This week's theme: **{theme}**\n"
                            f"Playlist page {page_index + 1} of {len(pages)}"
                            + (
                                "\n\n**PREVIEW ONLY** · Sample content; no songs "
                                "or votes are saved.\n"
                                "**When you'll see it:** Automatically "
                                "posted when voting opens, or returned by "
                                "`/musicleague playlist`.\n"
                                "**Visibility:** Public announcement; the "
                                "`/playlist` command copy is ephemeral to "
                                "its caller."
                                if preview
                                else ""
                            )
                        )
                    )
                )
                playlist_container.add_item(discord.ui.Separator())

            if not page_submissions:
                playlist_container.add_item(
                    discord.ui.TextDisplay("No songs were submitted for this round.")
                )

            for entry_index, (number, song, entry_text) in enumerate(page_submissions):
                if entry_index:
                    playlist_container.add_item(discord.ui.Separator())
                text = discord.ui.TextDisplay(entry_text)
                if preview:
                    vote_button = discord.ui.Button(
                        label="Vote",
                        style=discord.ButtonStyle.primary,
                        disabled=True,
                    )
                else:
                    vote_button = PlaylistVoteButton(week_start, number, generation)
                artwork = song.get("artwork_url")
                if self._is_https_url(artwork):
                    playlist_container.add_item(
                        discord.ui.Section(
                            text,
                            accessory=discord.ui.Thumbnail(
                                media=artwork,
                                description=(
                                    f"Artwork for {str(song.get('title', 'track'))[:240]}"
                                ),
                            ),
                        )
                    )
                    playlist_container.add_item(discord.ui.ActionRow(vote_button))
                else:
                    playlist_container.add_item(
                        discord.ui.Section(
                            text,
                            accessory=vote_button,
                        )
                    )

            if page_index == len(pages) - 1:
                playlist_container.add_item(discord.ui.Separator())
                playlist_container.add_item(discord.ui.TextDisplay(footer_text))

            view.add_item(playlist_container)

            component_count = sum(
                self._component_tree_count(component)
                for component in view.children
            )
            if component_count > 40:
                raise RuntimeError(
                    f"Generated playlist page has {component_count} components "
                    "(Discord limit: 40)."
                )
            if view.content_length() > 4000:
                raise RuntimeError(
                    f"Generated playlist page has {view.content_length()} text "
                    "characters (Discord limit: 4000)."
                )
            views.append(view)
        return views

    async def _send_playlist(
        self,
        ctx,
        week_start,
        submissions,
        prompt=None,
        timezone_name="UTC",
        generation=None,
    ):
        if not self._components_v2_available():
            await self._send_embed(
                ctx,
                "⚠️ Playlist unavailable",
                "Playlist voting requires discord.py 2.6.0 or newer with "
                "Components V2 and dynamic item support. Check the bot's "
                "Music League logs.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        deadline = self._get_voting_deadline(week_start, timezone_name)
        ephemeral = ctx.interaction is not None
        try:
            views = self._playlist_layout_views(
                week_start,
                submissions,
                prompt,
                deadline,
                guild=ctx.guild,
                banner_media=None if ephemeral else MUSIC_LEAGUE_BANNER_MEDIA,
                generation=generation,
            )
        except RuntimeError:
            LOGGER.exception(
                "Could not build Components V2 playlist for round %s",
                week_start,
            )
            await self._send_embed(
                ctx,
                "⚠️ Playlist formatting issue",
                "The playlist could not be formatted within Discord's component limits.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        for view in views:
            send_kwargs = {
                "view": view,
                "ephemeral": ephemeral,
                "allowed_mentions": discord.AllowedMentions.none(),
            }
            if not ephemeral:
                send_kwargs["file"] = _banner_file()
            await ctx.send(**send_kwargs)

    async def _show_vote_options(self, interaction, week_start, song_number, generation=None):
        guild = interaction.guild
        if guild is None:
            await self._respond_with_embed(
                interaction,
                _music_league_embed(
                    "⚠️ Server only",
                    "Music League voting is only available in a server.",
                    EMBED_WARNING,
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        current_week_start, phase, _ = await self._get_weekly_state(guild)
        view = None
        if phase != "voting" or current_week_start != week_start:
            response = (
                "## Voting is closed for now\n\n"
                "This ballot is only live during the current voting round."
            )
            title = "⏳ Voting is closed"
            colour = EMBED_WARNING
        else:
            rounds = await self.config.guild(guild).rounds()
            round_data = rounds.get(week_start)
            submissions = round_data.get("submissions", []) if round_data else []
            if round_data and round_data.get("generation") != generation:
                response = "This playlist is from before the game was restarted."
                title = "⚠️ Playlist expired"
                colour = EMBED_WARNING
            elif song_number < 1 or song_number > len(submissions):
                response = "That song is no longer in the current playlist."
                title = "⚠️ Song unavailable"
                colour = EMBED_WARNING
            else:
                song = submissions[song_number - 1]
                if str(song["user_id"]) == str(interaction.user.id):
                    response = "Give those points to another entry you love!"
                    title = "Your song is off limits"
                    colour = EMBED_WARNING
                else:
                    ballot = round_data.get("votes", {}).get(
                        str(interaction.user.id),
                        {},
                    )
                    current_points = ballot.get(str(song["user_id"]), 0)
                    total_points = sum(ballot.values())
                    title = discord.utils.escape_markdown(
                        str(song.get("title") or "Unknown title")[:150]
                    )
                    response = (
                        f"### {title}\n\n"
                        "How much did this one move you? Choose **1, 2, or 3 "
                        "points** below.\n\n"
                        f"**Your ballot:** {total_points} / 7 points used\n"
                        f"**On this song:** {current_points} point(s)\n\n"
                        "Your choices stay private until the round wraps."
                    )
                    view = VoteAllocationView(self, week_start, song_number, generation=generation)
                    title = "🗳️ Cast your vote"
                    colour = EMBED_ACCENT

        await self._edit_original_with_embed(
            interaction,
            _music_league_embed(title, response, colour),
            view=view,
        )

    async def _save_button_vote(
        self,
        interaction,
        week_start,
        song_number,
        points,
        generation=None,
    ):
        guild = interaction.guild
        if guild is None:
            await self._respond_with_embed(
                interaction,
                _music_league_embed(
                    "⚠️ Server only",
                    "Music League voting is only available in a server.",
                    EMBED_WARNING,
                ),
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        current_week_start, phase, _ = await self._get_weekly_state(guild)
        if phase != "voting" or current_week_start != week_start:
            response = (
                "## Voting is closed for now\n\n"
                "This ballot is only live during the current voting round."
            )
            title = "⏳ Voting is closed"
            colour = EMBED_WARNING
        else:
            error = None
            response = None
            async with self.config.guild(guild).rounds() as rounds:
                current_round = rounds.get(week_start)
                if current_round is None:
                    error = "That playlist is no longer available."
                elif current_round.get("generation") != generation:
                    error = "This playlist is from before the game was restarted."
                elif points is None:
                    error, response = remove_vote(
                        current_round,
                        interaction.user.id,
                        song_number,
                    )
                else:
                    error, response = cast_vote(
                        current_round,
                        interaction.user.id,
                        song_number,
                        points,
                    )
            if error is not None:
                response = error
                title = "⚠️ Vote not changed"
                colour = EMBED_WARNING
            else:
                title = "✅ Vote removed" if points is None else "✅ Vote saved"
                response = (
                    f"### Your ballot is updated\n\n{response}\n\n"
                    "Your ballot stays private until results day."
                )
                colour = EMBED_SUCCESS

        await self._edit_original_with_embed(
            interaction,
            _music_league_embed(title, response, colour),
        )

    async def _publish_playlist(
        self,
        guild,
        channel,
        week_start,
        round_data,
        force_new=False,
        deadline=None,
    ):
        submissions = round_data.get("submissions", [])
        replaced_message_ids = []
        if force_new:
            replaced_message_ids = list(
                round_data.get("playlist_message_ids")
                or ([round_data["voting_announcement_message_id"]]
                    if round_data.get("voting_announcement_message_id") is not None
                    else [])
            )
            round_data["generation"] = uuid.uuid4().hex[:12]
        if not submissions:
            timezone_name = await self.config.guild(guild).timezone()
            try:
                await self._send_embed_object(
                    channel,
                    self._empty_round_embed(week_start, timezone_name),
                    banner_media=MUSIC_LEAGUE_BANNER_MEDIA,
                    files=[_banner_file()],
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                LOGGER.exception(
                    "Failed to post empty round notice for round %s in guild %s",
                    week_start,
                    guild.id,
                )
                return False
            for old_message_id in set(replaced_message_ids):
                try:
                    old_message = await channel.fetch_message(old_message_id)
                    await old_message.delete()
                except discord.NotFound:
                    continue
                except (discord.Forbidden, discord.HTTPException):
                    LOGGER.warning(
                        "Could not delete superseded playlist message %s in guild %s; "
                        "its controls have expired",
                        old_message_id,
                        guild.id,
                    )
            round_data["playlist_message_ids"] = []
            round_data["voting_announcement_message_id"] = None
            round_data["playlist_published"] = True
            return True
        if not self._components_v2_available():
            LOGGER.error(
                "Cannot publish Music League playlist: discord.py %s lacks "
                "Components V2 support (requires discord.py 2.6.0 or newer)",
                getattr(discord, "__version__", "unknown"),
            )
            return False

        await self._enrich_submissions(guild, submissions)
        guild_config = self.config.guild(guild)
        timezone_name = await guild_config.timezone()
        deadline = deadline or self._get_voting_deadline(week_start, timezone_name)
        role_id = await self.config.guild(guild).notification_role_id()
        role = guild.get_role(role_id) if role_id is not None else None
        role_mention = None
        if role is not None and not round_data.get("voting_announcement_message_id"):
            role_mention = role.mention
        allowed_mentions = (
            discord.AllowedMentions(roles=[role], everyone=False, users=False)
            if role_mention is not None and role is not None
            else discord.AllowedMentions.none()
        )
        try:
            views = self._playlist_layout_views(
                week_start,
                submissions,
                round_data.get("prompt"),
                deadline,
                notification_role=role_mention,
                guild=guild,
                banner_media=MUSIC_LEAGUE_BANNER_MEDIA,
                generation=round_data.get("generation"),
            )
        except RuntimeError:
            LOGGER.exception(
                "Could not build Components V2 playlist for round %s in guild %s",
                week_start,
                guild.id,
            )
            return False
        message_ids = [] if force_new else list(
            round_data.get("playlist_message_ids", [])
        )
        announcement_id = round_data.get("voting_announcement_message_id")
        if (
            not force_new
            and announcement_id is not None
            and announcement_id not in message_ids
        ):
            message_ids.insert(0, announcement_id)
        round_data["playlist_message_ids"] = message_ids

        for index, view in enumerate(views):
            message_id = message_ids[index] if index < len(message_ids) else None
            if message_id and not force_new:
                try:
                    message = await channel.fetch_message(message_id)
                except discord.NotFound:
                    message = None
                except (discord.Forbidden, discord.HTTPException):
                    LOGGER.exception(
                        "Failed to fetch playlist message %s for round %s in guild %s",
                        message_id,
                        week_start,
                        guild.id,
                    )
                    return False

                if message is not None:
                    try:
                        await message.edit(
                            content=None,
                            embeds=[],
                            attachments=[_banner_file()],
                            view=view,
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                        continue
                    except discord.NotFound:
                        message = None
                    except (discord.Forbidden, discord.HTTPException):
                        LOGGER.exception(
                            "Failed to update playlist message %s for round %s in guild %s",
                            message_id,
                            week_start,
                            guild.id,
                        )
                        return False

            try:
                message = await channel.send(
                    view=view,
                    files=[_banner_file()],
                    allowed_mentions=(
                        allowed_mentions
                        if index == 0
                        else discord.AllowedMentions.none()
                    ),
                )
            except discord.HTTPException:
                LOGGER.exception(
                    "Failed to publish playlist page %s for round %s in guild %s",
                    index + 1,
                    week_start,
                    guild.id,
                )
                return False
            if index < len(message_ids):
                message_ids[index] = message.id
            else:
                message_ids.append(message.id)

        if not force_new and len(message_ids) > len(views):
            stale_ids = message_ids[len(views):]
            for message_id in stale_ids:
                try:
                    old_message = await channel.fetch_message(message_id)
                    await old_message.delete()
                except discord.NotFound:
                    continue
                except (discord.Forbidden, discord.HTTPException):
                    LOGGER.exception(
                        "Failed to remove stale playlist message %s in guild %s",
                        message_id,
                        guild.id,
                    )
                    return False
            del message_ids[len(views):]

        if message_ids:
            round_data["voting_announcement_message_id"] = message_ids[0]
        for old_message_id in set(replaced_message_ids) - set(message_ids):
            try:
                old_message = await channel.fetch_message(old_message_id)
                await old_message.delete()
            except discord.NotFound:
                continue
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.warning(
                    "Could not delete superseded playlist message %s in guild %s; "
                    "its controls have expired",
                    old_message_id,
                    guild.id,
                )
        round_data["playlist_published"] = True
        return True

    async def _get_weekly_state(self, guild):
        guild_config = self.config.guild(guild)
        timezone_name = await guild_config.timezone()
        timezone = pytz.timezone(timezone_name)
        local_now = datetime.now(timezone)
        week_start, phase = get_week_start_and_phase(local_now.date())
        async with guild_config.rounds() as rounds:
            legacy_submissions = await guild_config.submissions()
            active_manual_rounds = []
            for candidate_week_start, candidate_round in rounds.items():
                schedule = candidate_round.get("manual_phase_schedule") or {}
                submissions_until = schedule.get("submissions_until")
                voting_until = schedule.get("voting_until")
                if (
                    isinstance(submissions_until, (int, float))
                    and local_now.timestamp() < submissions_until
                ):
                    active_manual_rounds.append(
                        (submissions_until, candidate_week_start, "submissions")
                    )
                elif (
                    isinstance(voting_until, (int, float))
                    and local_now.timestamp() < voting_until
                ):
                    active_manual_rounds.append(
                        (voting_until, candidate_week_start, "voting")
                    )
            if active_manual_rounds:
                _, week_start, phase = min(active_manual_rounds)
            current_round = rounds.setdefault(
                week_start,
                {
                    "announced_phase": None,
                    "prompt": None,
                    "submissions": [],
                    "votes": {},
                },
            )
            current_round.setdefault("prompt", None)
            current_round.setdefault("votes", {})
            round_override = current_round.setdefault("phase_override", None)
            if legacy_submissions:
                existing_user_ids = {
                    song["user_id"] for song in current_round["submissions"]
                }
                current_round["submissions"].extend(
                    song
                    for song in legacy_submissions
                    if song["user_id"] not in existing_user_ids
                )
                await guild_config.submissions.set([])

        if not active_manual_rounds and round_override in {"submissions", "voting"}:
            phase = round_override
        return week_start, phase, timezone_name

    async def _announce_phase(self, guild, force_phase=None, force_week_start=None):
        async with self._announcement_locks.setdefault(guild.id, asyncio.Lock()):
            return await self._announce_phase_unlocked(guild, force_phase, force_week_start)

    async def _announce_phase_unlocked(
        self, guild, force_phase=None, force_week_start=None, notify=True
    ):
        week_start, phase, timezone_name = await self._get_weekly_state(guild)
        if force_week_start is not None:
            week_start = force_week_start
        if force_phase is not None:
            phase = force_phase
        guild_config = self.config.guild(guild)
        async with guild_config.rounds() as rounds:
            rounds.setdefault(
                week_start,
                {
                    "announced_phase": None,
                    "prompt": None,
                    "submissions": [],
                    "votes": {},
                },
            )
            round_override = rounds[week_start].get("phase_override")
            manual_schedule = rounds[week_start].get("manual_phase_schedule")
            if (
                force_phase is None
                and not manual_schedule
                and round_override in {"submissions", "voting"}
            ):
                phase = round_override
        channel_id = await guild_config.announcement_channel_id()
        if channel_id is None:
            return False

        channel = guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            LOGGER.warning(
                "Music League announcement channel %s is missing in guild %s",
                channel_id,
                guild.id,
            )
            return False

        rounds = await guild_config.rounds()
        current_round = rounds[week_start]
        if force_phase is None and current_round.get("announced_phase") == phase:
            if phase == "voting" and not current_round.get("playlist_published"):
                async with guild_config.rounds() as mutable_rounds:
                    return await self._publish_playlist(
                        guild,
                        channel,
                        week_start,
                        mutable_rounds[week_start],
                    )
            return True

        role_id = await guild_config.notification_role_id()
        role = guild.get_role(role_id) if notify and role_id is not None else None
        allowed_mentions = (
            discord.AllowedMentions(roles=[role], everyone=False, users=False)
            if role is not None
            else discord.AllowedMentions.none()
        )
        if phase == "submissions":
            current_week = datetime.strptime(week_start, "%Y-%m-%d").date()
            previous_week_start = (current_week - timedelta(days=7)).isoformat()
            previous_round = rounds.get(previous_week_start)
            # Results and the winner's ping get their own message, ahead of the new round.
            if (
                previous_round
                and get_round_winners(previous_round)
                and not previous_round.get("results_message_id")
                and not await self._post_results(guild, channel, previous_week_start)
            ):
                return False
            announcement_embed = _submission_open_embed(
                week_start,
                timezone_name,
                current_round.get("prompt"),
                self._dynamic_items_registered,
                closes_at=(
                    current_round.get("manual_phase_schedule") or {}
                ).get("submissions_until"),
            )
            existing_message_id = (
                current_round.get("submission_announcement_message_id")
                if force_phase is not None
                else None
            )
            try:
                message = (
                    await channel.fetch_message(existing_message_id)
                    if existing_message_id
                    else None
                )
                if message is not None:
                    layout_view = _music_league_layout_view(
                        announcement_embed,
                        controls=self._submission_button_view(),
                        leading_text=None,
                        banner_media=MUSIC_LEAGUE_BANNER_MEDIA,
                    )
                    if layout_view is not None:
                        await message.edit(
                            content=None,
                            embeds=[],
                            attachments=[_banner_file()],
                            view=layout_view,
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                    else:
                        announcement_embed.set_image(url=MUSIC_LEAGUE_BANNER_MEDIA)
                        await message.edit(
                            content=None,
                            embeds=[announcement_embed],
                            attachments=[_banner_file()],
                            view=self._submission_button_view(),
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                else:
                    message = await self._send_embed_object(
                        channel,
                        announcement_embed,
                        content=role.mention if role is not None else None,
                        view=self._submission_button_view(),
                        allowed_mentions=allowed_mentions,
                        banner_media=MUSIC_LEAGUE_BANNER_MEDIA,
                        files=[_banner_file()],
                    )
            except discord.NotFound:
                message = await self._send_embed_object(
                    channel,
                    announcement_embed,
                    content=role.mention if role is not None else None,
                    view=self._submission_button_view(),
                    allowed_mentions=allowed_mentions,
                    banner_media=MUSIC_LEAGUE_BANNER_MEDIA,
                    files=[_banner_file()],
                )
            except discord.Forbidden:
                LOGGER.error(
                    "Cannot post Music League announcements in channel %s for guild %s",
                    channel_id,
                    guild.id,
                )
                return False
            except discord.HTTPException:
                LOGGER.exception(
                    "Failed to post Music League announcement in channel %s for guild %s",
                    channel_id,
                    guild.id,
                )
                return False
            async with guild_config.rounds() as rounds:
                rounds[week_start]["submission_announcement_message_id"] = message.id
                rounds[week_start]["submission_announcement_channel_id"] = channel.id
        else:
            voting_until = (
                current_round.get("manual_phase_schedule") or {}
            ).get("voting_until")
            deadline = (
                datetime.fromtimestamp(
                    voting_until, pytz.timezone(timezone_name)
                )
                if voting_until is not None
                else None
            )
            async with guild_config.rounds() as rounds:
                published = await self._publish_playlist(
                    guild,
                    channel,
                    week_start,
                    rounds[week_start],
                    force_new=force_phase is not None,
                    deadline=deadline,
                )
            if not published:
                return False
            async with guild_config.rounds() as rounds:
                rounds[week_start]["announced_phase"] = phase
            return True

        async with guild_config.rounds() as rounds:
            rounds[week_start]["announced_phase"] = phase
        return True

    @commands.hybrid_group(invoke_without_command=True)
    @commands.guild_only()
    async def musicleague(self, ctx):
        """Everyone: View the current Music League week and phase."""
        week_start, phase, timezone_name = await self._get_weekly_state(ctx.guild)
        phase_description = "submissions are open"
        if phase == "voting":
            rounds = await self.config.guild(ctx.guild).rounds()
            phase_description = (
                "voting is open"
                if rounds.get(week_start, {}).get("submissions")
                else "no voting this round, since no songs were submitted"
            )
        await self._send_embed(
            ctx,
            "This week in Music League",
            (
                f"## Week of {week_start}\n\n"
                f"### Where we're at\n**{phase_description}**\n\n"
                f"### When rounds change\n`{timezone_name}`"
            ),
            ephemeral=ctx.interaction is not None,
        )

    @musicleague.command(name="preview")
    @commands.admin_or_permissions(manage_guild=True)
    async def preview_messages(self, ctx):
        """Admin: Preview every Music League message in this channel."""
        week_start, current_phase, timezone_name = await self._get_weekly_state(
            ctx.guild
        )
        allowed_mentions = discord.AllowedMentions.none()

        async def post(embed, view=None, banner=False):
            embed.set_footer(
                text="PREVIEW ONLY · Sample content; no songs or votes are saved."
            )
            await self._send_embed_object(
                ctx,
                embed,
                view=view,
                allowed_mentions=allowed_mentions,
                banner_media=MUSIC_LEAGUE_BANNER_MEDIA if banner else None,
                files=[_banner_file()] if banner else None,
                show_banner=banner,
            )

        await post(
            _preview_embed(
                "A peek inside Music League",
                (
                    "Take a tour from the weekly theme all the way to the final "
                    "leaderboard.\n\n"
                    "**Every button in this gallery is disabled.** Nothing here "
                    "will submit a song or change a ballot."
                ),
                when="An administrator runs `/musicleague preview`.",
                visibility="Public in the channel where the preview is run.",
            ),
            banner=True,
        )

        phase = (
            "submissions are open"
            if current_phase == "submissions"
            else "voting is open"
        )
        await post(
            _preview_embed(
                "This week in Music League",
                (
                    f"**Week of {week_start}**\n"
                    f"Current phase: **{phase}**\n"
                    f"Schedule time zone: `{timezone_name}`"
                ),
                when="A user runs `/musicleague` to check the current week and phase.",
                visibility=(
                    "Ephemeral for the slash command; public for the prefix command."
                ),
            )
        )
        sample_week_start = (
            date.fromisoformat(week_start) - timedelta(days=7)
        ).isoformat()
        results_embed = _results_embed(
            sample_week_start,
            {
                "submissions": [{"user_id": ctx.author.id, "title": "Never Gonna Give You Up"}],
                "votes": {"0": {str(ctx.author.id): 3}},
            },
        )
        results_embed.description += (
            "\n\n**When you'll see it:** Posted just before the new round opens, if "
            "last week had a winner.\n"
            "**Visibility:** Public; only the winners are pinged."
        )
        theme_button = discord.ui.View(timeout=None)
        theme_button.add_item(
            discord.ui.Button(
                label="Choose the theme",
                emoji="👑",
                style=discord.ButtonStyle.primary,
                disabled=True,
            )
        )
        await post(results_embed, theme_button, banner=True)
        opening_embed = _submission_open_embed(
            week_start,
            timezone_name,
            "A song that feels like the first sunny day after a long winter",
        )
        opening_embed.description += (
            "\n\n**When you'll see it:** Automatically posted in the configured "
            "announcement channel when submissions open.\n"
            "**Visibility:** Public."
        )
        await post(
            opening_embed,
            self._submission_button_view(preview=True),
            banner=True,
        )
        confirmation_song = {
            "user_id": 990001,
            "title": "Never Gonna Give You Up",
            "artist": "Rick Astley",
            "album": "Whenever You Need Somebody",
            "spotify_url": "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC",
            "youtube_music_url": "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
            "spotify_link_kind": "direct",
            "ytm_link_kind": "direct",
            "artwork_url": "https://example.com/music-league-album.png",
        }

        def submission_confirmation(title, description, when):
            embed = _music_league_embed(
                title,
                description,
                colour=EMBED_SUCCESS,
            )
            embed, view = self._submission_preview(
                ctx.guild,
                confirmation_song["user_id"],
                embed,
                [confirmation_song],
            )
            embed.description += (
                f"\n\n**When you'll see it:** {when}\n"
                "**Visibility:** Ephemeral to the submitting user."
            )
            view.children[0].disabled = True
            return embed, view

        added_embed, added_view = submission_confirmation(
            "✅ Song added",
            "### You're in!\n\nYour song is on this week's lineup. We can't "
            "wait to hear what everyone brings.",
            "After a song is submitted successfully with `/submit` or the submit button.",
        )
        await post(
            added_embed,
            added_view,
        )
        updated_embed, updated_view = submission_confirmation(
            "🔄 Submission updated",
            "### New pick, new vibes!\n\nYour previous song has been replaced.",
            "After an existing song is replaced successfully.",
        )
        await post(
            updated_embed,
            updated_view,
        )
        await post(
            _preview_embed(
                "Track already played",
                "### Great minds think alike!\n\nThat track is already in this "
                "week's lineup. Pick another song so we can keep the mix full of "
                "surprises.",
                when="When a submitted track matches another user's entry.",
                visibility="Ephemeral to the submitting user.",
                colour=EMBED_WARNING,
            )
        )
        await post(
            _preview_embed(
                "⏳ Submissions are closed",
                "### This round's lineup is locked in\n\n"
                "The fun isn't over. "
                "Listen in and cast your votes, then bring us a fresh pick next round.",
                when="When you try to submit after the submission phase has closed.",
                visibility="Ephemeral to the submitting user.",
                colour=EMBED_WARNING,
            )
        )

        await post(
            _preview_embed(
                "Playlist coming soon",
                (
                    "### The playlist arrives Wednesday\n\n"
                    "Get your headphones ready—the full lineup appears when "
                    "voting opens."
                ),
                when="When `/playlist` is used before the voting phase opens.",
                visibility=(
                    "Ephemeral for the slash command; public for the prefix command."
                ),
                colour=EMBED_WARNING,
            )
        )
        sample_submissions = [
            {
                "user_id": 990001,
                "title": "Never Gonna Give You Up",
                "artist": "Rick Astley",
                "album": "Whenever You Need Somebody",
                "spotify_url": "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC",
                "youtube_music_url": "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
                "spotify_link_kind": "direct",
                "ytm_link_kind": "direct",
                "artwork_url": "https://example.com/music-league-album.png",
            },
            {
                "user_id": 990002,
                "title": "A Little More Daylight",
                "artist": "The Sunroom",
                "album": "Open Curtains",
            },
            {
                "user_id": 990003,
                "title": "Dancing Through the Rain",
                "artist": "Marlow & the Weather",
                "album": "Cloudbreak",
            },
        ]
        if self._components_v2_available():
            playlist_views = self._playlist_layout_views(
                week_start,
                sample_submissions,
                "A song that feels like the first sunny day after a long winter",
                self._get_voting_deadline(week_start, timezone_name),
                preview=True,
                guild=ctx.guild,
                banner_media=MUSIC_LEAGUE_BANNER_MEDIA,
            )
            for view in playlist_views:
                await ctx.send(
                    view=view,
                    allowed_mentions=allowed_mentions,
                    files=[_banner_file()],
                )
        else:
            playlist_embed = _preview_embed(
                "The listening party is open!",
                (
                    "This server's Discord version doesn't support the interactive "
                    "playlist layout. Here's a sample of the playlist instead."
                ),
                when="The playlist is posted when voting opens, or shown with `/playlist`.",
                visibility=(
                    "Public announcement; the `/playlist` command copy is ephemeral "
                    "to its caller."
                ),
            )
            for number, song in enumerate(sample_submissions, start=1):
                playlist_embed.add_field(
                    name=song["title"],
                    value=self._submission_component_text(number, song, ctx.guild),
                    inline=False,
                )
            await post(playlist_embed)

        picker_embed = _preview_embed(
            "🗳️ Cast your vote",
            (
                "### Never Gonna Give You Up\n\n"
                "How much did this one move you? Choose **1, 2, or 3 points** "
                "below.\n\n"
                "**Your ballot:** 4 / 7 points used\n"
                "**On this song:** 1 point\n\n"
                "Your choices stay private until the round wraps."
            ),
            when="When you click Vote on someone else's song in the playlist.",
            visibility="Ephemeral to the voter.",
        )
        await post(
            picker_embed,
            VoteAllocationView(self, week_start, 1, disabled=True),
        )
        await post(
            _preview_embed(
                "Your song is off limits",
                "Give those points to another entry you love!",
                when="When you click Vote on your own song.",
                visibility="Ephemeral to the voter.",
                colour=EMBED_WARNING,
            )
        )
        await post(
            _preview_embed(
                "✅ Vote saved",
                "### Your ballot is updated\n\n"
                "Vote saved. You have 6/7 points allocated.\n\n"
                "Your ballot stays private until results day.",
                when="After you choose a point value for a song.",
                visibility="Ephemeral to the voter.",
                colour=EMBED_SUCCESS,
            )
        )
        await post(
            _preview_embed(
                "↩️ Vote removed",
                "### Your ballot is updated\n\n"
                "Vote removed. You have 6/7 points allocated.\n\n"
                "Your ballot stays private until results day.",
                when="After you remove your points from a song.",
                visibility="Ephemeral to the voter.",
                colour=EMBED_SUCCESS,
            )
        )
        await post(
            _preview_embed(
                "🗳️ Your weekly ballot",
                (
                    "## 6 / 7 points used\n\n"
                    "### Songs on your ballot\n"
                    "• **Never Gonna Give You Up** — 3 points\n"
                    "• **A Little More Daylight** — 2 points\n"
                    "• **Dancing Through the Rain** — 1 point"
                ),
                when="When `/myvotes` is used and your ballot contains votes.",
                visibility="Ephemeral to the requesting user.",
            ),
        )
        await post(
            _preview_embed(
                "🗳️ Your ballot is empty",
                (
                    "### Ready to spend your points?\n"
                    "You haven't allocated any yet.\n\n"
                    "## 0 / 7 points used"
                ),
                when="When `/myvotes` is used before you have cast any votes.",
                visibility="Ephemeral to the requesting user.",
                colour=EMBED_WARNING,
            ),
        )
        await post(
            _preview_embed(
                "No results yet",
                "### The first round is still underway\n\n"
                "The leaderboard will land here as soon as the first round wraps.",
                when="When `/scoreboard` is used before a completed round has results.",
                visibility=(
                    "Ephemeral for the slash command; public for the prefix command."
                ),
                colour=EMBED_WARNING,
            ),
        )
        completed_week_start = (
            date.fromisoformat(week_start) - timedelta(days=7)
        ).isoformat()
        await post(
            _preview_embed(
                f"🏆 Music League results · {completed_week_start}",
                (
                    "## This week's crowd favorite\n"
                    "🥇 **Never Gonna Give You Up** — 18 points\n"
                    "🥈 **A Little More Daylight** — 14 points\n"
                    "🥉 **Dancing Through the Rain** — 9 points\n\n"
                    "The winner gets to choose a future playlist theme. "
                    "Congratulations!"
                ),
                when="When `/scoreboard` is used after the previous round is complete.",
                visibility=(
                    "Ephemeral for the slash command; public for the prefix command."
                ),
                colour=EMBED_SUCCESS,
            ),
        )
        await post(
            _preview_embed(
                "✅ Playlist theme set",
                "### Your theme is locked in!\n\n"
                f"**Week of {get_prompt_target_week(week_start)}**\n\n"
                "Start thinking about the song that will set the mood!",
                when=(
                    "After a previous-round winner successfully sets the next "
                    "theme with `/prompt`."
                ),
                visibility=(
                    "Ephemeral for the slash command; public for the prefix command."
                ),
                colour=EMBED_SUCCESS,
            )
        )

    @musicleague.command()
    @commands.admin_or_permissions(manage_guild=True)
    async def timezone(self, ctx, timezone_name: str):
        """Admin: Set the time zone used for weekly round changes."""
        timezone_name = timezone_name.strip()
        try:
            timezone = pytz.timezone(timezone_name)
        except pytz.UnknownTimeZoneError:
            await self._send_embed(
                ctx,
                "🌐 Invalid time zone",
                "Enter a valid IANA time zone, such as `UTC` or `America/New_York`.",
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return

        await self.config.guild(ctx.guild).timezone.set(timezone.zone)
        await self._announce_phase(ctx.guild)
        await self._send_embed(
            ctx,
            "🕒 Schedule updated",
            f"Weekly rounds will follow the `{timezone.zone}` time zone.",
            colour=EMBED_SUCCESS,
            ephemeral=ctx.interaction is not None,
        )

    @musicleague.command(name="duplicatescope")
    @commands.admin_or_permissions(manage_guild=True)
    async def duplicate_scope(self, ctx, scope: str):
        """Admin: Set duplicate checks to round or league scope."""
        scope = scope.strip().lower()
        if scope not in {"round", "league"}:
            await self._send_embed(
                ctx,
                "⚠️ Invalid duplicate scope",
                "Choose `round` or `league`.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        await self.config.guild(ctx.guild).duplicate_scope.set(scope)
        await self._send_embed(
            ctx,
            "🔎 Duplicate scope updated",
            "Duplicate checks will use **{}** history.".format(scope),
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="sameworkpolicy")
    @commands.admin_or_permissions(manage_guild=True)
    async def same_work_policy(self, ctx, policy: str):
        """Admin: Set handling for different versions of a submitted song."""
        policy = policy.strip().lower()
        if policy not in {"block", "warn", "off"}:
            await self._send_embed(
                ctx,
                "⚠️ Invalid version policy",
                "Choose `block`, `warn`, or `off`.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        await self.config.guild(ctx.guild).same_work_policy.set(policy)
        await self._send_embed(
            ctx,
            "🔧 Version policy updated",
            "Different-version submissions will be set to **{}**.".format(policy),
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="identity")
    @commands.admin_or_permissions(manage_guild=True)
    async def show_identity(self, ctx, member: discord.Member):
        """Admin: Show a submission's resolved track identity."""
        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        rounds = await self.config.guild(ctx.guild).rounds()
        song = next(
            (
                item
                for item in rounds.get(week_start, {}).get("submissions", [])
                if item.get("user_id") == member.id
            ),
            None,
        )
        identity = song.get("track_identity") if song else None
        if identity is None:
            await self._send_embed(
                ctx,
                "ℹ️ No resolved submission",
                "{} has no submission in the current round.".format(member.display_name),
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        summary = (
            "```json\n{}\n```".format(
                json.dumps(identity, indent=2, ensure_ascii=False)[:3500]
            )
        )
        await self._send_embed(
            ctx,
            "🔬 Resolved track identity",
            summary,
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="forceresolve")
    @_game_master_or_admin()
    async def force_resolve(self, ctx, member: discord.Member):
        """Admin/Game Master: Re-resolve a current-round submission."""
        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        guild_config = self.config.guild(ctx.guild)
        async with guild_config.rounds() as rounds:
            song = next(
                (
                    item
                    for item in rounds.get(week_start, {}).get("submissions", [])
                    if item.get("user_id") == member.id
                ),
                None,
            )
            if song is None:
                await self._send_embed(
                    ctx,
                    "ℹ️ No submission",
                    "{} has no submission in the current round.".format(
                        member.display_name
                    ),
                    colour=EMBED_WARNING,
                    ephemeral=True,
                )
                return
            source_url = song.get("original_url") or song.get("url")
            previous_identity = dict(song.get("track_identity") or {})
            previous_identity["ytm_video_ids"] = list(
                previous_identity.get("ytm_video_ids") or []
            )
        resolved, error = await self._lookup_track(
            ctx.guild, source_url, force=True
        )
        if error or resolved is None:
            await self._send_embed(
                ctx,
                "⚠️ Re-resolution failed",
                error or "The provider returned no track identity.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        await self.track_resolver.enrich_isrc(resolved)
        await self._persist_resolved_identity(
            ctx.guild, resolved, previous_identity=previous_identity
        )
        async with guild_config.rounds() as rounds:
            song = next(
                item
                for item in rounds[week_start]["submissions"]
                if item.get("user_id") == member.id
            )
            song["track_identity"] = resolved
            self._apply_identity_to_song(song, resolved)
        await self._send_embed(
            ctx,
            "🔄 Track re-resolved",
            "The identity for **{}** was refreshed.".format(
                discord.utils.escape_markdown(resolved.get("title") or "track")
            ),
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="manuallinks")
    @_game_master_or_admin()
    async def set_manual_links(
        self,
        ctx,
        member: discord.Member,
        spotify_url: Optional[str] = None,
        youtube_music_url: Optional[str] = None,
    ):
        """Admin/Game Master: Manually set direct Spotify and/or YouTube links."""
        updates = {}
        if spotify_url:
            parsed = parse_music_link(spotify_url)
            if parsed.get("platform") != "spotify" or parsed.get("error"):
                await self._send_embed(
                    ctx,
                    "⚠️ Invalid Spotify link",
                    "Provide a single Spotify track URL.",
                    colour=EMBED_WARNING,
                    ephemeral=True,
                )
                return
            updates.update(
                spotify_id=parsed["source_id"],
                spotify_url=parsed["normalized_url"],
                spotify_link_kind="direct",
            )
        if youtube_music_url:
            parsed = parse_music_link(youtube_music_url)
            if parsed.get("platform") != "youtube" or parsed.get("error"):
                await self._send_embed(
                    ctx,
                    "⚠️ Invalid YouTube Music link",
                    "Provide a single YouTube Music track URL.",
                    colour=EMBED_WARNING,
                    ephemeral=True,
                )
                return
            video_id = parsed["source_id"]
            updates.update(
                ytm_video_ids=[video_id],
                ytm_url=parsed["normalized_url"],
                ytm_link_kind="direct",
            )
        if not updates:
            await self._send_embed(
                ctx,
                "⚠️ No links supplied",
                "Supply a Spotify URL, a YouTube Music URL, or both.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        guild_config = self.config.guild(ctx.guild)
        async with guild_config.rounds() as rounds:
            song = next(
                (
                    item
                    for item in rounds.get(week_start, {}).get("submissions", [])
                    if item.get("user_id") == member.id
                ),
                None,
            )
            if song is None or not song.get("track_identity"):
                await self._send_embed(
                    ctx,
                    "ℹ️ No resolved submission",
                    "{} has no resolved submission in the current round.".format(
                        member.display_name
                    ),
                    colour=EMBED_WARNING,
                    ephemeral=True,
                )
                return
            identity = song["track_identity"]
            previous_identity = dict(identity)
            previous_identity["ytm_video_ids"] = list(
                identity.get("ytm_video_ids") or []
            )
            if "ytm_video_ids" in updates:
                updates["ytm_video_ids"] = list(
                    dict.fromkeys(
                        updates["ytm_video_ids"] + identity.get("ytm_video_ids", [])
                    )
                )
            identity.update(updates)
            identity.update(
                confidence=1.0,
                source_confidence=1.0,
                cross_platform_confidence=(
                    1.0
                    if identity.get("spotify_id")
                    and identity.get("ytm_video_ids")
                    else None
                ),
                resolved_via="manual",
                resolved_at=datetime.now().timestamp(),
            )
            self._apply_identity_to_song(song, identity)
        await self._persist_resolved_identity(
            ctx.guild, identity, previous_identity=previous_identity
        )
        await self._send_embed(
            ctx,
            "✅ Direct links saved",
            "The manual links for **{}** are now marked as direct matches.".format(
                discord.utils.escape_markdown(identity.get("title") or "track")
            ),
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="forceaccept")
    @_game_master_or_admin()
    async def force_accept(self, ctx, member: discord.Member, url: str):
        """Admin/Game Master: Accept a submission despite duplicate detection."""
        title, description, colour = await self._process_submission(
            ctx.guild, member.id, url, force=True
        )
        await self._send_embed(
            ctx, title, description, colour=colour, ephemeral=True
        )

    @musicleague.command(name="channel")
    @commands.admin_or_permissions(manage_guild=True)
    async def set_announcement_channel(self, ctx, channel: discord.TextChannel):
        """Admin: Choose the channel for weekly announcements."""
        guild_config = self.config.guild(ctx.guild)
        await guild_config.announcement_channel_id.set(channel.id)
        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        async with guild_config.rounds() as rounds:
            rounds[week_start]["announced_phase"] = None
        announced = await self._announce_phase(ctx.guild)
        if not announced:
            await self._send_embed(
                ctx,
                "⚠️ Announcement channel saved",
                "I couldn't post the current phase there. Check that I can view "
                "and send messages in the channel.",
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return
        await self._send_embed(
            ctx,
            "📣 Announcement channel updated",
            f"Weekly Music League announcements will be posted in {channel.mention}.",
            colour=EMBED_SUCCESS,
            ephemeral=ctx.interaction is not None,
        )

    @musicleague.group(name="notifyrole")
    @commands.admin_or_permissions(manage_guild=True)
    async def notify_role(self, ctx):
        """Admin: Configure the role mentioned by announcements."""

    @notify_role.command(name="role")
    async def set_notify_role(self, ctx, role: discord.Role):
        """Admin: Set the Discord role used for announcements."""
        if role.is_default():
            await self._send_embed(
                ctx,
                "⚠️ Role unavailable",
                "The @everyone role cannot be used for Music League notifications.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        if role.managed:
            await self._send_embed(
                ctx,
                "⚠️ Role unavailable",
                "Managed integration roles cannot be used for Music League notifications.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        await self.config.guild(ctx.guild).notification_role_id.set(role.id)
        await self._send_embed(
            ctx,
            "🔔 Notifications enabled",
            f"Music League notifications will mention {role.mention}.",
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @notify_role.command(name="remove")
    async def remove_notify_role(self, ctx):
        """Admin: Remove the configured notification role."""
        role_id = await self.config.guild(ctx.guild).notification_role_id()
        if role_id is None:
            await self._send_embed(
                ctx,
                "🔔 No role configured",
                "There isn't a Music League notification role to remove.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        await self.config.guild(ctx.guild).notification_role_id.set(None)
        await self._send_embed(
            ctx,
            "🔕 Notifications disabled",
            "The Music League notification role has been removed.",
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="gamemaster")
    @commands.admin_or_permissions(manage_guild=True)
    async def set_game_master_role(
        self, ctx, role: Optional[discord.Role] = None
    ):
        """Admin: Set or clear the role allowed to operate Music League."""
        if role is None:
            await self.config.guild(ctx.guild).game_master_role_id.set(None)
            await self._send_embed(
                ctx,
                "🎮 Game Master role removed",
                "Only administrators can now use the Game Master-enabled commands.",
                colour=EMBED_SUCCESS,
                ephemeral=True,
            )
            return
        if role.is_default():
            await self._send_embed(
                ctx,
                "⚠️ Role unavailable",
                "The @everyone role cannot be used as the Game Master role.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        if role.managed:
            await self._send_embed(
                ctx,
                "⚠️ Role unavailable",
                "Managed integration roles cannot be used as the Game Master role.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        await self.config.guild(ctx.guild).game_master_role_id.set(role.id)
        await self._send_embed(
            ctx,
            "🎮 Game Master role updated",
            (
                f"Members with {role.mention} can use `/musicleague forceresolve`, "
                "`/musicleague forceprompt`, `/musicleague triggerphase`, and "
                "`/musicleague testlink`, `/musicleague manuallinks`, and "
                "`/musicleague forceaccept`."
            ),
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="forceprompt")
    @_game_master_or_admin()
    async def force_prompt(self, ctx, *, prompt: str):
        """Admin/Game Master: Set the prompt for the current round."""
        prompt = prompt.strip()
        if not prompt or len(prompt) > 500:
            await self._send_embed(
                ctx,
                "⚠️ Prompt not set",
                "Enter an administrative prompt between 1 and 500 characters.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        guild_config = self.config.guild(ctx.guild)
        async with guild_config.rounds() as rounds:
            target_round = rounds.setdefault(
                week_start,
                {
                    "announced_phase": None,
                    "prompt": None,
                    "submissions": [],
                    "votes": {},
                },
            )
            target_round["prompt"] = prompt
            target_round["prompt_author_id"] = ctx.author.id
            active_announcement = target_round.get("announced_phase") == "submissions"
        refreshed = (
            await self._refresh_submission_announcement(ctx.guild, week_start)
            if active_announcement
            else True
        )
        LOGGER.info(
            "Music League operator %s force-set prompt for round %s in guild %s",
            ctx.author.id,
            week_start,
            ctx.guild.id,
        )
        if not refreshed:
            await self._send_embed(
                ctx,
                "⚠️ Prompt saved, announcement not refreshed",
                (
                    f"The administrative prompt for **{week_start}** was saved, but "
                    "I couldn't update the active submissions announcement."
                ),
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        await self._send_embed(
            ctx,
            "✅ Round theme updated",
            f"Administrative prompt set for the current week, **{week_start}**.",
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="restart")
    @commands.admin_or_permissions(administrator=True)
    async def restart(self, ctx, confirm: bool = False):
        """Admin: Clear game history and reopen submissions."""
        if not confirm:
            view = None
            if ctx.interaction is not None:
                view = discord.ui.View(timeout=600)
                view.add_item(AdminActionButton(self, ctx, action="restart"))
            await self._send_embed(
                ctx,
                "⚠️ Confirm restart",
                "This permanently clears all Music League rounds, submissions, votes, "
                "themes and cached track identities for this server. Settings are kept. "
                + (
                    "Use the button below to continue."
                    if view
                    else "Run `/musicleague restart confirm:True` to continue."
                ),
                colour=EMBED_WARNING,
                ephemeral=True,
                view=view,
            )
            return

        if ctx.interaction is not None:
            await ctx.defer(ephemeral=True)
        guild_config = self.config.guild(ctx.guild)
        timezone_name = await guild_config.timezone()
        local_now = datetime.now(pytz.timezone(timezone_name))
        week_start, scheduled_phase = get_week_start_and_phase(local_now.date())
        async with self._announcement_locks.setdefault(ctx.guild.id, asyncio.Lock()):
            async with guild_config.rounds() as rounds:
                await guild_config.submissions.set([])
                await guild_config.track_identity_cache.set({})
                rounds.clear()
                rounds[week_start] = {
                    "announced_phase": None,
                    "prompt": None,
                    "submissions": [],
                    "votes": {},
                    "phase_override": "submissions" if scheduled_phase == "voting" else None,
                    "generation": uuid.uuid4().hex[:12],
                }
            announced = await self._announce_phase_unlocked(ctx.guild, notify=False)
        LOGGER.info(
            "Admin %s restarted Music League for guild %s",
            ctx.author.id,
            ctx.guild.id,
        )
        response = (
            "Game history has been cleared and submissions are open. Server settings "
            "were kept. Old playlist vote buttons have expired."
        )
        view = None
        if scheduled_phase == "voting":
            response += (
                " Submissions will remain open this week until an admin or Game Master "
                "opens voting."
            )
            if ctx.interaction is not None:
                view = discord.ui.View(timeout=600)
                view.add_item(AdminActionButton(self, ctx, action="voting"))
            else:
                response += " Use `/musicleague triggerphase voting` to open it."
        if not announced:
            response += (
                " The new phase could not be announced; check the configured "
                "announcement channel and permissions."
            )
        await self._send_embed(
            ctx,
            "✅ Music League restarted" if announced else "⚠️ Music League restarted",
            response,
            colour=EMBED_SUCCESS if announced else EMBED_WARNING,
            ephemeral=True,
            view=view,
        )

    @musicleague.command(name="triggerphase")
    @_game_master_or_admin()
    async def trigger_phase(self, ctx, phase: str):
        """Admin/Game Master: Trigger submissions or voting."""
        phase = phase.strip().lower()
        if phase not in {"submissions", "voting"}:
            await self._send_embed(
                ctx,
                "⚠️ Unknown phase",
                "Choose `submissions` or `voting`.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        guild_config = self.config.guild(ctx.guild)
        async with guild_config.rounds() as rounds:
            round_data = rounds.setdefault(
                week_start,
                {
                    "announced_phase": None,
                    "prompt": None,
                    "submissions": [],
                    "votes": {},
                },
            )
            local_now = datetime.now(pytz.timezone(await guild_config.timezone()))
            days_until_wednesday = (2 - local_now.weekday()) % 7
            if days_until_wednesday == 0:
                days_until_wednesday = 7
            submissions_deadline = local_now.replace(
                hour=0, minute=0, second=0, microsecond=0
            ) + timedelta(days=days_until_wednesday)
            voting_deadline = submissions_deadline + timedelta(days=4)
            if phase == "submissions":
                round_data["manual_phase_schedule"] = {
                    "submissions_until": submissions_deadline.timestamp(),
                    "voting_until": voting_deadline.timestamp(),
                }
            else:
                days_until_sunday = (6 - local_now.weekday()) % 7
                if days_until_sunday == 0:
                    days_until_sunday = 7
                round_data["manual_phase_schedule"] = {
                    "submissions_until": local_now.timestamp(),
                    "voting_until": (
                        local_now.replace(
                            hour=0, minute=0, second=0, microsecond=0
                        )
                        + timedelta(days=days_until_sunday)
                    ).timestamp(),
                }
            round_data["phase_override"] = phase
            round_data["announced_phase"] = None
            if phase == "voting":
                round_data["playlist_published"] = False
        announced = await self._announce_phase(
            ctx.guild,
            force_phase=phase,
            force_week_start=week_start,
        )
        if not announced:
            await self._send_embed(
                ctx,
                "⚠️ Phase not announced",
                "The phase trigger failed. Check the configured announcement channel.",
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return
        LOGGER.info(
            "Music League operator %s manually triggered %s for round %s in guild %s",
            ctx.author.id,
            phase,
            week_start,
            ctx.guild.id,
        )
        channel_id = await guild_config.announcement_channel_id()
        channel = ctx.guild.get_channel(channel_id) if channel_id is not None else None
        if isinstance(channel, discord.TextChannel):
            response = (
                f"Manually triggered the `{phase}` phase for the week of "
                f"{week_start}. The announcement was posted in {channel.mention}."
            )
        else:
            response = (
                f"Manually triggered the `{phase}` phase for the week of "
                f"{week_start}."
            )
        await self._send_embed(
            ctx,
            "🚦 Phase triggered",
            response,
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="testlink")
    @_game_master_or_admin()
    async def test_link(self, ctx, url: str):
        """Admin/Game Master: Diagnose a link without saving it or changing cache."""
        if ctx.interaction is not None:
            await ctx.defer(ephemeral=True)
        parsed = parse_music_link(url.strip())
        diagnostics = {}
        resolved, resolution_error = await self._lookup_track(
            ctx.guild,
            url,
            cache={},
            force=True,
            diagnostics=diagnostics,
        )
        dependency_versions = {}
        for package in ("aiohttp", "ytmusicapi", "spotapi", "discord.py"):
            try:
                dependency_versions[package] = importlib_metadata.version(package)
            except importlib_metadata.PackageNotFoundError:
                dependency_versions[package] = None
        diagnostics["runtime"] = {
            "python": platform.python_version(),
            "dependencies": dependency_versions,
        }
        if resolved is not None:
            existing_isrc = resolved.get("isrc")
            isrc = await self.track_resolver.enrich_isrc(resolved)
            diagnostics["isrc_lookup"] = {
                "status": (
                    "already present"
                    if existing_isrc
                    else ("matched" if isrc else "no accepted match")
                ),
                "isrc": isrc,
                "provider": "deezer",
            }
        identity = dict(resolved) if resolved else None
        spotify_url = identity.get("spotify_url") if identity else None
        youtube_url = identity.get("ytm_url") if identity else None
        cross_platform = bool(spotify_url and youtube_url)
        source_confidence = identity.get("source_confidence") if identity else None
        cross_platform_confidence = (
            identity.get("cross_platform_confidence") if identity else None
        )
        dump = {
            "input": url,
            "parsed": parsed,
            "resolution_error": resolution_error,
            "cross_platform_match": cross_platform,
            "identity": identity,
            "resolver_diagnostics": diagnostics,
        }
        if resolution_error:
            status_title = "⚠️ Link could not be resolved"
            colour = EMBED_WARNING
        elif cross_platform:
            status_title = "✅ Cross-platform match found"
            colour = EMBED_SUCCESS
        else:
            status_title = "🔎 Resolved on one platform"
            colour = EMBED_WARNING
        identity_title = (
            str(identity.get("title") or "Song link diagnostic")[:250]
            if identity
            else "Song link diagnostic"
        )
        identity_artist = (
            ", ".join(str(artist) for artist in identity.get("artists") or [])
            if identity
            else ""
        )
        identity_album = (
            str(identity.get("album") or "")
            if identity
            else ""
        )
        source_confidence_text = (
            f"{float(source_confidence):.1%}"
            if isinstance(source_confidence, (int, float))
            else "Unavailable"
        )
        match_confidence_text = (
            f"{float(cross_platform_confidence):.1%}"
            if isinstance(cross_platform_confidence, (int, float))
            else "No match"
        )
        resolved_via = identity.get("resolved_via", "Unknown") if identity else "None"
        error_text = (
            f"\n\n### Error\n{discord.utils.escape_markdown(resolution_error)}"
            if resolution_error
            else ""
        )
        candidate_rows = []
        youtube_scores = diagnostics.get("youtube_music_match_scores") or []
        youtube_lookup = diagnostics.get("youtube_music_lookup") or {}
        spotify_lookup = diagnostics.get("spotify_lookup") or {}
        audio_lookup = diagnostics.get("audio_version_lookup") or {}
        provider_scores = spotify_lookup.get("candidates") or []
        for item in youtube_scores:
            candidate_rows.append(
                {
                    "provider": "YouTube Music",
                    "candidate": item.get("candidate") or {},
                    "score": item.get("score"),
                    "selected": item.get("selected"),
                }
            )
        candidate_rows.extend(provider_scores)
        candidate_text = ""
        if candidate_rows:
            rendered = []
            for item in candidate_rows[:8]:
                candidate = item.get("candidate") or {}
                candidate_title = discord.utils.escape_markdown(
                    str(candidate.get("title") or "Unavailable")[:80]
                )
                score = item.get("score")
                score_text = (
                    f"{float(score):.1%}" if isinstance(score, (int, float)) else "not scored"
                )
                decision = (
                    "selected"
                    if item.get("selected")
                    else item.get("rejection") or "rejected"
                )
                rendered.append(
                    f"• **{candidate_title}** — `{item.get('provider', 'unknown')}` — "
                    f"{score_text}, {decision}"
                )
            if len(candidate_rows) > len(rendered):
                rendered.append(
                    f"• …and {len(candidate_rows) - len(rendered)} more in the JSON dump"
                )
            candidate_text = "\n\n### Candidates checked\n" + "\n".join(rendered)
        elif youtube_lookup or spotify_lookup:
            candidate_text = (
                "\n\n### Candidates checked\n"
                "The lookup completed without returning any scored candidates."
            )

        provider_rows = []
        if youtube_lookup:
            provider_rows.append(
                {
                    "provider": "ytmusicapi",
                    "status": youtube_lookup.get("status", "unknown"),
                    "query": youtube_lookup.get("query"),
                }
            )
            provider_rows.extend(
                {
                    "provider": name,
                    "status": f"not used: {reason}",
                }
                for name, reason in (
                    youtube_lookup.get("providers_not_applicable") or {}
                ).items()
            )
        provider_details = spotify_lookup.get("provider_details") or {}
        for provider in spotify_lookup.get("providers") or []:
            row = dict(provider)
            details = provider_details.get(row.get("provider"), {})
            if details.get("query"):
                row["query"] = details["query"]
            provider_rows.append(row)
        provider_text = ""
        if provider_rows:
            attempted = [
                f"• `{item.get('provider', 'unknown')}`: "
                f"{item.get('status', 'unknown')}"
                + (
                    f" (`{item['query']}`)"
                    if item.get("query")
                    else ""
                )
                for item in provider_rows
            ]
            provider_text = "\n\n### Provider attempts\n" + "\n".join(attempted)
        if audio_lookup:
            provider_text += (
                "\n\n### Audio-version lookup\n"
                f"`ytmusicapi`: {audio_lookup.get('status', 'unknown')} "
                f"({len(audio_lookup.get('attempts') or [])} search attempt(s))"
            )
        metadata_fills = diagnostics.get("selected_candidate_metadata_fills") or {}
        if metadata_fills:
            provider_text += (
                "\n\n### Metadata completed from verified counterpart\n"
                + ", ".join(sorted(metadata_fills))
            )
        result = (
            f"## {status_title}\n\n"
            f"**Artist:** {identity_artist or 'Unknown'}\n"
            f"**Album:** {identity_album or 'Unknown'}\n\n"
            "### Parse result\n"
            f"Platform: `{parsed.get('platform') or 'unknown'}`\n"
            f"Source ID: `{parsed.get('source_id') or 'none'}`\n\n"
            "### Match result\n"
            f"Cross-platform match: **{'Yes' if cross_platform else 'No'}**\n"
            f"Source confidence: **{source_confidence_text}**\n"
            "Cross-platform match confidence: "
            f"**{match_confidence_text}**\n"
            f"Resolver path: `{resolved_via}`\n"
            f"Spotify: {spotify_url or 'Not found'}\n"
            f"YouTube Music: {youtube_url or 'Not found'}"
            + provider_text
            + candidate_text
            + error_text
        )
        payload = BytesIO(
            json.dumps(dump, indent=2, sort_keys=True, default=str).encode("utf-8")
        )
        close_payload = payload.close
        attachment = discord.File(
            payload,
            filename="musicleague-link-diagnostics.json",
        )
        try:
            diagnostic_embed = _music_league_embed(
                identity_title,
                result
                + "\n\nNothing was saved. The JSON attachment contains the full data dump.",
                colour,
            )
            artwork_url = identity.get("artwork_url") if identity else None
            if self._is_https_url(artwork_url):
                diagnostic_embed.set_thumbnail(url=artwork_url)
            await ctx.send(
                embed=diagnostic_embed,
                file=attachment,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        finally:
            close_payload()

    async def _process_submission(self, guild, user_id, url, force=False):
        url = url.strip()
        week_start, phase, _ = await self._get_weekly_state(guild)
        if phase != "submissions":
            return (
                "⏳ Submissions are closed",
                "### This round's lineup is locked in\n\n"
                "The fun isn't over. "
                "Listen in and cast your votes, then bring us a fresh pick next round!",
                EMBED_WARNING,
            )

        parsed = parse_music_link(url)
        if parsed.get("error"):
            return "⚠️ Invalid song link", parsed["error"], EMBED_WARNING

        guild_config = self.config.guild(guild)
        async with guild_config.rounds() as rounds:
            generation = rounds[week_start].get("generation")
        cache = dict(await guild_config.track_identity_cache())
        original_cache = dict(cache)
        resolved, resolution_error = await self._lookup_track(guild, url, cache=cache)
        if resolution_error or resolved is None:
            return (
                "⚠️ Invalid song link",
                resolution_error or "Enter a Spotify or YouTube track link.",
                EMBED_WARNING,
            )
        await self.track_resolver.enrich_isrc(resolved)
        scope = await guild_config.duplicate_scope()
        same_work_policy = await guild_config.same_work_policy()
        current_week_start, scheduled_phase, _ = await self._get_weekly_state(guild)

        async with guild_config.rounds() as rounds:
            current_round = rounds.get(week_start)
            phase_override = current_round.get("phase_override") if current_round else None
            manual_schedule = (
                current_round.get("manual_phase_schedule") if current_round else None
            ) or {}
            now_timestamp = datetime.now().timestamp()
            if now_timestamp < manual_schedule.get("submissions_until", 0):
                current_phase = "submissions"
            elif now_timestamp < manual_schedule.get("voting_until", 0):
                current_phase = "voting"
            else:
                current_phase = (
                    phase_override
                    if phase_override in {"submissions", "voting"}
                    else scheduled_phase
                )
            if (
                current_week_start != week_start
                or current_phase != "submissions"
                or current_round is None
                or current_round.get("generation") != generation
            ):
                return (
                    "⚠️ Submission not saved",
                    "The round changed while your song was being processed. "
                    "Please try again when submissions are open.",
                    EMBED_WARNING,
                )
            updated_cache = dict(await guild_config.track_identity_cache())
            updated_cache.update(
                (key, value) for key, value in cache.items() if original_cache.get(key) != value
            )
            await guild_config.track_identity_cache.set(updated_cache)
            await self._persist_resolved_identity(guild, resolved)
            submissions = rounds[week_start]["submissions"]
            duplicate_candidates = submissions
            if scope == "league":
                duplicate_candidates = [
                    song
                    for round_data in rounds.values()
                    for song in round_data.get("submissions", [])
                ]
            duplicate = None
            duplicate_kind = None
            current_submission_ids = {id(song) for song in submissions}
            for song in duplicate_candidates:
                if (
                    song.get("user_id") == user_id
                    and id(song) in current_submission_ids
                ):
                    continue
                duplicate_kind = classify_duplicate_submission(
                    resolved, self._stored_song_identity(song)
                )
                if duplicate_kind:
                    duplicate = song
                    break
            if duplicate is not None and not force and (
                duplicate_kind[0] == "exact" or same_work_policy == "block"
            ):
                conflicting_member = guild.get_member(duplicate["user_id"])
                conflicting_name = (
                    conflicting_member.display_name
                    if conflicting_member is not None
                    else "member {}".format(duplicate["user_id"])
                )
                return (
                    "Track already played",
                    "### Pick another song\n\n"
                    "**{}** submitted **{}**, which matches this submission as "
                    "**{}**. Please choose another track.".format(
                        discord.utils.escape_markdown(str(conflicting_name)),
                        discord.utils.escape_markdown(str(duplicate.get("title") or "Unknown track")),
                        duplicate_kind[1],
                    ),
                    EMBED_WARNING,
                )
            existing = next(
                (song for song in submissions if song["user_id"] == user_id),
                None,
            )
            song_data = {
                "user_id": user_id,
                "title": resolved.get("title"),
                "url": url,
                "original_url": url,
                "track_identity": resolved,
            }
            self._apply_identity_to_song(song_data, resolved)
            if existing is None:
                submissions.append(song_data)
                response = (
                    "### You're in!\n\n"
                    "Your song is on this week's lineup. We can't wait to hear "
                    "what everyone brings."
                )
                title = "✅ Song added"
            else:
                existing.update(song_data)
                response = (
                    "### New pick, new vibes!\n\n"
                    "Your previous song has been replaced."
                )
                title = "🔄 Submission updated"

        if (
            duplicate is not None
            and duplicate_kind
            and duplicate_kind[0] == "same_work"
            and same_work_policy == "warn"
            and not force
        ):
            response += (
                "\n\n**Different-version warning:** this appears to be a different "
                "version of a song already submitted."
            )
        return title, response, EMBED_SUCCESS

    @musicleague.command()
    async def submit(self, ctx, url: str):
        """Everyone: Submit or replace your song."""
        if ctx.interaction is None:
            await self._send_embed(
                ctx,
                "🔒 Submit privately",
                "Use the `/musicleague submit` slash command or the Submit a song "
                "button to submit your song privately.",
                colour=EMBED_WARNING,
            )
            return

        title, description, colour = await self._process_submission(
            ctx.guild,
            ctx.author.id,
            url,
        )
        embed, view = await self._submission_confirmation(
            ctx.guild, ctx.author.id, title, description, colour
        )
        await self._send_embed_object(
            ctx,
            embed,
            view=view,
            ephemeral=True,
        )

    @musicleague.command(name="upgradelink")
    async def upgrade_link(self, ctx, spotify_url: str):
        """Submitter: Add a verified Spotify link to your submission."""
        parsed = parse_music_link(spotify_url)
        if parsed.get("platform") not in {"spotify", "spotify_short"}:
            await self._send_embed(
                ctx,
                "⚠️ Spotify track link required",
                "Provide a single Spotify track URL or `spotify:track:` URI.",
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return
        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        guild_config = self.config.guild(ctx.guild)
        async with guild_config.rounds() as rounds:
            song = next(
                (
                    item
                    for item in rounds.get(week_start, {}).get("submissions", [])
                    if item.get("user_id") == ctx.author.id
                ),
                None,
            )
            if song is None or not song.get("track_identity"):
                await self._send_embed(
                    ctx,
                    "ℹ️ No resolved submission",
                    "Submit a song first, then you can upgrade its Spotify link.",
                    colour=EMBED_WARNING,
                    ephemeral=ctx.interaction is not None,
                )
                return
            identity = dict(song["track_identity"])
            if identity.get("spotify_link_kind") == "direct":
                await self._send_embed(
                    ctx,
                    "ℹ️ Direct link already saved",
                    "Your submission already has a direct Spotify track link.",
                    colour=EMBED_SUCCESS,
                    ephemeral=ctx.interaction is not None,
                )
                return
        candidate, error = await self._lookup_track(ctx.guild, spotify_url)
        score = score_track_match(identity, candidate) if candidate else None
        if error or candidate is None or candidate.get("duration_s") is None or (
            score is None or score < MATCH_MIN_SCORE
        ):
            await self._send_embed(
                ctx,
                "⚠️ Link not upgraded",
                "That Spotify track does not confidently match your submission.",
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return
        upgraded_identity = dict(identity)
        upgraded_identity.update(
            spotify_id=candidate["spotify_id"],
            spotify_url=candidate["spotify_url"],
            spotify_link_kind="direct",
        )
        rounds = await guild_config.rounds()
        duplicate_scope = await guild_config.duplicate_scope()
        same_work_policy = await guild_config.same_work_policy()
        candidate_rounds = (
            [(week_start, rounds[week_start])]
            if duplicate_scope == "round"
            else rounds.items()
        )
        upgrade_warning = False
        for round_key, other_round in candidate_rounds:
            for other in other_round.get("submissions", []):
                if (
                    round_key == week_start
                    and other.get("user_id") == ctx.author.id
                ):
                    continue
                duplicate_kind = classify_duplicate_submission(
                    upgraded_identity, self._stored_song_identity(other)
                )
                if duplicate_kind and (
                    duplicate_kind[0] == "exact"
                    or same_work_policy == "block"
                ):
                    await self._send_embed(
                        ctx,
                        "⚠️ Link not upgraded",
                        "That Spotify track already belongs to another submission.",
                        colour=EMBED_WARNING,
                        ephemeral=ctx.interaction is not None,
                    )
                    return
                if (
                    duplicate_kind
                    and duplicate_kind[0] == "same_work"
                    and same_work_policy == "warn"
                ):
                    upgrade_warning = True
        async with guild_config.rounds() as rounds:
            song = next(
                item
                for item in rounds[week_start]["submissions"]
                if item.get("user_id") == ctx.author.id
            )
            identity = song["track_identity"]
            previous_identity = dict(identity)
            previous_identity["ytm_video_ids"] = list(
                identity.get("ytm_video_ids") or []
            )
            identity.update(
                spotify_id=candidate["spotify_id"],
                spotify_url=candidate["spotify_url"],
                spotify_link_kind="direct",
                confidence=1.0,
                resolved_via="manual",
                resolved_at=datetime.now().timestamp(),
            )
            self._apply_identity_to_song(song, identity)
        await self._persist_resolved_identity(
            ctx.guild, identity, previous_identity=previous_identity
        )
        upgrade_description = (
            "Your submission now has a verified direct Spotify link."
        )
        if upgrade_warning:
            upgrade_description += (
                "\n\n**Different-version warning:** this appears to be a different "
                "version of a song already submitted."
            )
        await self._send_embed(
            ctx,
            "✅ Spotify link upgraded",
            upgrade_description,
            colour=EMBED_SUCCESS,
            ephemeral=ctx.interaction is not None,
        )

    @musicleague.command()
    async def playlist(self, ctx):
        """Everyone: Show the current voting playlist."""
        week_start, phase, timezone_name = await self._get_weekly_state(ctx.guild)
        if phase != "voting":
            await self._send_embed(
                ctx,
                "Playlist coming soon",
                (
                    "### The playlist arrives Wednesday\n\n"
                    "Get your headphones ready—the full lineup appears when "
                    "voting opens."
                ),
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return

        guild_config = self.config.guild(ctx.guild)
        async with guild_config.rounds() as rounds:
            current_round = rounds[week_start]
            submissions = current_round["submissions"]
            await self._enrich_submissions(ctx.guild, submissions)
            prompt = current_round.get("prompt")
            generation = current_round.get("generation")
        if not submissions:
            await self._send_embed_object(
                ctx,
                self._empty_round_embed(week_start, timezone_name),
                ephemeral=ctx.interaction is not None,
            )
            return
        await self._send_playlist(
            ctx,
            week_start,
            submissions,
            prompt,
            timezone_name,
            generation,
        )

    @musicleague.command()
    async def scoreboard(self, ctx):
        """Everyone: Show scores for the previous completed round."""
        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        current_week = datetime.strptime(week_start, "%Y-%m-%d").date()
        completed_week_start = (current_week - timedelta(days=7)).isoformat()
        rounds = await self.config.guild(ctx.guild).rounds()
        completed_round = rounds.get(completed_week_start)
        if not completed_round or not completed_round["submissions"]:
            await self._send_embed(
                ctx,
                "No results yet",
                (
                    "### No songs were submitted last round\n\n"
                    "The leaderboard will return after a round with entries."
                    if completed_round
                    else "### The first round is still underway\n\n"
                    "The leaderboard will land here as soon as the first round "
                    "wraps."
                ),
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return

        entries, _ = _ranked_score_lines(completed_round)
        winners = get_round_winners(completed_round)
        if winners:
            winner_list = ", ".join(f"<@{winner_id}>" for winner_id in winners)
            header = (
                f"## THE RESULTS ARE IN\n"
                f"**Week of {completed_week_start}** · "
                f"Congratulations, {winner_list}!\n\n"
            )
        else:
            header = (
                f"## THE RESULTS ARE IN\n"
                f"**Week of {completed_week_start}**\n"
                "No votes were cast this round. The next playlist is yours to shape!\n\n"
            )

        for start in range(0, len(entries), 8):
            page_header = header if start == 0 else "## Leaderboard continued\n\n"
            await self._send_embed(
                ctx,
                f"🏆 Music League results · {completed_week_start}",
                page_header + "\n".join(entries[start:start + 8]),
                colour=EMBED_SUCCESS,
                ephemeral=ctx.interaction is not None,
                allowed_mentions=discord.AllowedMentions.none(),
            )

    @musicleague.command()
    async def prompt(self, ctx, *, prompt: str):
        """Winner: Set the prompt for the round after next."""
        if ctx.interaction is not None:
            await ctx.defer(ephemeral=True)
        title, description, colour = await self._set_winner_prompt(
            ctx.guild, ctx.author.id, prompt
        )
        await self._send_embed(
            ctx,
            title,
            description,
            colour=colour,
            ephemeral=ctx.interaction is not None,
        )

    @musicleague.command()
    async def vote(self, ctx, song_number: int, points: int):
        """Player: Allocate 1 to 3 points to a song."""
        if ctx.interaction is None:
            await self._send_embed(
                ctx,
                "🔒 Vote privately",
                "Use the `/musicleague vote` slash command to keep your ballot private.",
                colour=EMBED_WARNING,
            )
            return

        week_start, phase, _ = await self._get_weekly_state(ctx.guild)
        if phase != "voting":
            await self._send_embed(
                ctx,
                "⏳ Voting is closed",
                (
                    "## The ballot is taking a breather\n\n"
                    "Voting runs Wednesday through Saturday. Come back when the "
                    "next round opens!"
                ),
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return

        async with self.config.guild(ctx.guild).rounds() as rounds:
            current_round = rounds[week_start]
            error, response = cast_vote(
                current_round,
                ctx.author.id,
                song_number,
                points,
            )

        if error is not None:
            await self._send_embed(
                ctx,
                "⚠️ Vote not saved",
                error,
                colour=EMBED_WARNING,
                ephemeral=True,
            )
        elif response is not None:
            response = (
                f"### Your ballot is updated\n\n{response}\n\n"
                "Your ballot stays private until results day."
            )
            await self._send_embed(
                ctx,
                "✅ Vote recorded",
                response,
                colour=EMBED_SUCCESS,
                ephemeral=True,
            )
        else:
            raise RuntimeError("Vote command did not produce a response.")

    @musicleague.command()
    async def unvote(self, ctx, song_number: int):
        """Player: Remove your points from a song."""
        if ctx.interaction is None:
            await self._send_embed(
                ctx,
                "🔒 Update your ballot privately",
                "Use the `/musicleague unvote` slash command to keep your ballot private.",
                colour=EMBED_WARNING,
            )
            return

        week_start, phase, _ = await self._get_weekly_state(ctx.guild)
        if phase != "voting":
            await self._send_embed(
                ctx,
                "⏳ Voting is closed",
                (
                    "## The ballot is taking a breather\n\n"
                    "Voting runs Wednesday through Saturday. Come back when the "
                    "next round opens!"
                ),
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return

        async with self.config.guild(ctx.guild).rounds() as rounds:
            current_round = rounds[week_start]
            error, response = remove_vote(
                current_round,
                ctx.author.id,
                song_number,
            )

        if error is not None:
            await self._send_embed(
                ctx,
                "⚠️ Vote not removed",
                error,
                colour=EMBED_WARNING,
                ephemeral=True,
            )
        elif response is not None:
            response = (
                f"### Your ballot is updated\n\n{response}\n\n"
                "Your ballot stays private until results day."
            )
            await self._send_embed(
                ctx,
                "↩️ Vote removed",
                response,
                colour=EMBED_SUCCESS,
                ephemeral=True,
            )
        else:
            raise RuntimeError("Unvote command did not produce a response.")

    @musicleague.command()
    async def myvotes(self, ctx):
        """Player: Privately show your current ballot."""
        if ctx.interaction is None:
            await self._send_embed(
                ctx,
                "🔒 View your ballot privately",
                "Use the `/musicleague myvotes` slash command to keep your ballot private.",
                colour=EMBED_WARNING,
            )
            return

        week_start, phase, _ = await self._get_weekly_state(ctx.guild)
        if phase != "voting":
            await self._send_embed(
                ctx,
                "⏳ Voting is closed",
                (
                    "## The ballot is taking a breather\n\n"
                    "Voting runs Wednesday through Saturday. Come back when the "
                    "next round opens!"
                ),
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return

        rounds = await self.config.guild(ctx.guild).rounds()
        current_round = rounds[week_start]
        submissions = {
            str(song["user_id"]): song for song in current_round["submissions"]
        }
        ballot = current_round.get("votes", {}).get(str(ctx.author.id), {})
        if not ballot:
            await self._send_embed(
                ctx,
                "🗳️ Your ballot is empty",
                (
                    "### Ready to spend your points?\n"
                    "You haven't allocated any yet.\n\n"
                    "## 0 / 7 points used"
                ),
                colour=EMBED_WARNING,
                ephemeral=True,
            )
            return

        lines = [
            f"• **{discord.utils.escape_markdown(submissions[song_user_id]['title'])}** — "
            f"{points} point{'s' if points != 1 else ''}"
            for song_user_id, points in ballot.items()
            if song_user_id in submissions
        ]
        total_points = sum(ballot.values())
        await self._send_embed(
            ctx,
            "🗳️ Your weekly ballot",
            (
                f"## {total_points} / 7 points used\n\n"
                "### Songs on your ballot\n"
                + "\n".join(lines)
            ),
            colour=EMBED_ACCENT,
            ephemeral=True,
        )

    @tasks.loop(minutes=15)
    async def weekly_schedule(self):
        for guild in self.bot.guilds:
            await self._announce_phase(guild)

    @weekly_schedule.before_loop
    async def before_weekly_schedule(self):
        await self.bot.wait_until_ready()

    async def red_get_data_for_user(self, *, user_id: int):
        user_data = []
        for guild_id in await self.config.all_guilds():
            guild_config = self.config.guild_from_id(guild_id)
            rounds = await guild_config.rounds()
            for week_start, round_data in rounds.items():
                user_data.extend(
                    {"guild_id": guild_id, "week_start": week_start, **song}
                    for song in round_data["submissions"]
                    if song["user_id"] == user_id
                )
                ballot = round_data.get("votes", {}).get(str(user_id))
                if ballot:
                    user_data.append(
                        {
                            "guild_id": guild_id,
                            "week_start": week_start,
                            "votes": ballot,
                        }
                    )
                if round_data.get("prompt_author_id") == user_id:
                    user_data.append(
                        {
                            "guild_id": guild_id,
                            "week_start": week_start,
                            "prompt": round_data["prompt"],
                        }
                    )
            legacy_submissions = await guild_config.submissions()
            user_data.extend(
                {"guild_id": guild_id, "week_start": None, **song}
                for song in legacy_submissions
                if song["user_id"] == user_id
            )

        if not user_data:
            return {}
        data = json.dumps(user_data, indent=2).encode("utf-8")
        return {"music_league_data.json": BytesIO(data)}

    async def red_delete_data_for_user(self, *, requester: str, user_id: int) -> None:
        for guild_id in await self.config.all_guilds():
            guild_config = self.config.guild_from_id(guild_id)
            async with guild_config.rounds() as rounds:
                for round_data in rounds.values():
                    round_data["submissions"] = [
                        song
                        for song in round_data["submissions"]
                        if song["user_id"] != user_id
                    ]
                    votes = round_data.setdefault("votes", {})
                    votes.pop(str(user_id), None)
                    for ballot in votes.values():
                        ballot.pop(str(user_id), None)
                    if round_data.get("prompt_author_id") == user_id:
                        round_data.pop("prompt", None)
                        round_data.pop("prompt_author_id", None)
            async with guild_config.submissions() as submissions:
                submissions[:] = [
                    song for song in submissions if song["user_id"] != user_id
                ]

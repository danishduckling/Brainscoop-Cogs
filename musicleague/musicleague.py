import asyncio
import json
import math
import os
from datetime import date, datetime, timedelta
from io import BytesIO
from typing import Optional
from urllib.parse import urlsplit

import aiohttp
import discord
import pytz
from discord.ext import tasks
from red_commons.logging import getLogger
from redbot.core import Config, commands

from .image_renderer import MusicLeagueRenderer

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

EMBED_ACCENT = discord.Colour.from_rgb(139, 92, 246)
EMBED_SUCCESS = discord.Colour.from_rgb(66, 186, 120)
EMBED_WARNING = discord.Colour.from_rgb(242, 170, 61)
EMBED_ERROR = discord.Colour.from_rgb(222, 82, 82)
MUSIC_LEAGUE_RENDERER = MusicLeagueRenderer(
    os.path.join(os.path.dirname(__file__), "assets")
)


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
        container.add_item(
            discord.ui.TextDisplay(f"### {field.name}\n{field.value}")
        )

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
    **kwargs,
):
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
    winner_user_ids=None,
    submit_button_available=True,
):
    timezone = pytz.timezone(timezone_name)
    closes_on = date.fromisoformat(week_start) + timedelta(days=3)
    closes_at = timezone.localize(
        datetime.combine(closes_on, datetime.min.time())
    )
    theme = " ".join(str(prompt or "").splitlines()).strip()[:500]
    has_theme = bool(theme)
    theme = (
        discord.utils.escape_mentions(discord.utils.escape_markdown(theme))
        if has_theme
        else "🎲 Wildcard week"
    )
    invitation = (
        "Every great playlist starts with one song. Find the track that fits "
        "this week's theme and bring it to the party."
        if has_theme
        else "No set theme this week—bring a track you love and surprise us!"
    )
    embed = _music_league_embed(
        "🎙️ The playlist starts with you!",
        (
            "## ✨ This week's theme\n"
            f"# **{theme}**\n\n"
            f"{invitation}"
        ),
    )
    embed.add_field(
        name="🎯 Your mission",
        value="Choose **one song** that makes you think, feel, dance, or sing.",
        inline=False,
    )
    embed.add_field(
        name="🎵 Make your pick",
        value=(
            (
                "Tap **Submit a song** below"
                if submit_button_available
                else "Use `/musicleague submit`"
            )
            + " and share a Spotify, YouTube, or other music link. "
            "You can swap your pick before voting begins."
        ),
        inline=False,
    )
    embed.add_field(
        name="⏳ The week at a glance",
        value=(
            f"Entries close <t:{int(closes_at.timestamp())}:F>. "
            "Voting opens right after—then the whole community gets to choose."
        ),
        inline=False,
    )
    if winner_user_ids:
        target_week_start = get_prompt_target_week(week_start)
        embed.add_field(
            name="👑 Last round's champions",
            value=(
                f"Your next challenge is to choose the theme for the week of "
                f"**{target_week_start}** with `/musicleague prompt`."
            ),
            inline=False,
        )
    embed.set_footer(text=f"Music League · Week of {week_start} · Let the playlist begin!")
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
    def __init__(self, cog, week_start, song_number, points, disabled=False):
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

    async def callback(self, interaction):
        await self.cog._save_button_vote(
            interaction,
            self.week_start,
            self.song_number,
            self.points,
        )


class VoteAllocationView(discord.ui.View):
    def __init__(self, cog, week_start, song_number, disabled=False):
        super().__init__(timeout=300)
        for points in (1, 2, 3, None):
            self.add_item(
                VoteAllocationButton(
                    cog,
                    week_start,
                    song_number,
                    points,
                    disabled=disabled,
                )
            )


if hasattr(discord.ui, "DynamicItem"):
    class PlaylistVoteButton(
        discord.ui.DynamicItem[discord.ui.Button],
        template=r"^mlv:(?P<week_start>\d{4}-\d{2}-\d{2}):(?P<song_number>\d+)$",
    ):
        def __init__(self, week_start, song_number):
            self.week_start = week_start
            self.song_number = song_number
            button = discord.ui.Button(
                label="Vote",
                style=discord.ButtonStyle.primary,
                custom_id=f"mlv:{week_start}:{song_number}",
            )
            super().__init__(button)

        @classmethod
        async def from_custom_id(cls, _interaction, _item, match):
            return cls(match["week_start"], int(match["song_number"]))

        async def callback(self, interaction):
            cog = interaction.client.get_cog("musicleague")
            embed = _music_league_embed(
                "🎵 Music League unavailable",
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
                        "🎵 Music League unavailable",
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
            await interaction.response.send_modal(
                SubmitSongModal(cog, interaction.guild.id)
            )


class SubmitSongModal(discord.ui.Modal):
    def __init__(self, cog, guild_id):
        super().__init__(title="Submit a song", timeout=300)
        self.cog = cog
        self.guild_id = guild_id
        self.url_input = discord.ui.TextInput(
            label="Song link",
            placeholder="Paste a YouTube, Spotify, or other music link",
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
        status = "warning" if colour == EMBED_WARNING else "success"
        confirmation_buffer = await self.cog._render_graphic(
            "render_confirmation",
            status,
            title,
            description.replace("\n", " ")[:160],
        )
        confirmation_file = (
            discord.File(
                confirmation_buffer,
                filename="music-league-submission-confirmation.png",
            )
            if confirmation_buffer is not None
            else None
        )
        await self.cog._edit_original_with_embed(
            interaction,
            _music_league_embed(title, description, colour),
            banner_media=(
                "attachment://music-league-submission-confirmation.png"
                if confirmation_file is not None
                else None
            ),
            files=[confirmation_file] if confirmation_file is not None else None,
        )


class MusicLeague(commands.Cog, name="musicleague"):
    """Server-specific Music League commands."""

    def __init__(self, bot):
        self.bot = bot
        self._dynamic_items_registered = False
        self.track_resolver = TrackResolver()
        self.config = Config.get_conf(self, identifier=817362450991, force_registration=True)
        self.config.register_guild(
            announcement_channel_id=None,
            notification_role_id=None,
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

    async def _render_graphic(self, method_name, *args, **kwargs):
        if not MUSIC_LEAGUE_RENDERER.available():
            return None
        try:
            return await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: getattr(MUSIC_LEAGUE_RENDERER, method_name)(
                    *args,
                    **kwargs,
                ),
            )
        except Exception:
            LOGGER.exception("Could not render Music League graphic %s", method_name)
            return None

    async def _download_artwork(self, url):
        if not url or not self._is_https_url(url):
            return None
        try:
            timeout = aiohttp.ClientTimeout(total=6)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url) as response:
                    if response.status != 200:
                        return None
                    data = await response.read()
            if len(data) > 8 * 1024 * 1024:
                return None
            return await asyncio.get_running_loop().run_in_executor(
                None,
                MUSIC_LEAGUE_RENDERER.open_image,
                data,
            )
        except (aiohttp.ClientError, TimeoutError):
            LOGGER.warning("Could not download Music League album artwork")
            return None

    async def _send_embed_object(
        self,
        destination,
        embed,
        *,
        content=None,
        view=None,
        banner_media=None,
        files=None,
        **kwargs,
    ):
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
        **kwargs,
    ):
        return await _respond_with_music_league_embed(
            interaction,
            embed,
            content=content,
            view=view,
            banner_media=banner_media,
            files=files,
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

    async def cog_load(self):
        if self._components_v2_available():
            LOGGER.info(
                "Music League playlist and submission buttons are enabled "
                "with discord.py %s",
                getattr(discord, "__version__", "unknown"),
            )
            self.bot.add_dynamic_items(PlaylistVoteButton, SubmitSongButton)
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
            self.bot.remove_dynamic_items(PlaylistVoteButton, SubmitSongButton)

    async def _lookup_track(self, guild, url, identity=None, force=False):
        guild_config = self.config.guild(guild)
        cache = dict(await guild_config.track_identity_cache())
        resolved, error = await self.track_resolver.resolve(url, cache, force=force)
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
        song_artwork_media=None,
    ):
        if not self._components_v2_available():
            raise RuntimeError(
                "Playlist voting requires discord.py 2.6.0 or newer with "
                "Components V2 and dynamic item support."
            )

        accent = discord.Colour.from_rgb(139, 92, 246)
        theme = (
            discord.utils.escape_mentions(
                discord.utils.escape_markdown(
                    " ".join(str(prompt).splitlines())[:250]
                )
            )
            if prompt
            else "🎲 Wildcard week"
        )
        deadline_long = discord.utils.format_dt(deadline, style="f")
        deadline_relative = discord.utils.format_dt(deadline, style="R")
        header_lines = [
            "## 🎧 The listening party is open!",
            "### ✨ This week's theme",
            f"# **{theme}**",
            (
                f"**{len(submissions)} songs** · Voting closes {deadline_long}"
            ),
            f"### Week of {week_start}",
        ]
        if preview:
            header_lines.insert(0, "### 🧪 PREVIEW ONLY · Sample playlist")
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
                "🔒 Preview only · Vote buttons are disabled; nothing will be saved."
            )
        else:
            footer_text = (
                f"⌛ Voting closes **{deadline_relative}** · "
                "Give every song a listen, then spend your 7 points across "
                "your favorites.\n♫ **Music League**"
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
                            "## 🎧 The listening party continues\n"
                            f"### ✨ This week's theme: **{theme}**\n"
                            f"Playlist page {page_index + 1} of {len(pages)}"
                            + (
                                "\n\n**When you'll see it:** Automatically "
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
                if song_artwork_media and not self._is_https_url(song.get("artwork_url")):
                    media = song_artwork_media.get(number)
                    if media:
                        playlist_container.add_item(
                            discord.ui.MediaGallery().add_item(
                                media=media,
                                description=(
                                    f"Song artwork for "
                                    f"{str(song.get('title', 'track'))[:240]}"
                                ),
                            )
                        )
                text = discord.ui.TextDisplay(entry_text)
                vote_button = (
                    discord.ui.Button(
                        label="Vote",
                        style=discord.ButtonStyle.primary,
                        disabled=True,
                    )
                    if preview
                    else PlaylistVoteButton(week_start, number)
                )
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
        header_buffer = await self._render_graphic("render_brand_header", playlist=True)
        header_file = (
            discord.File(header_buffer, filename="music-league-header.png")
            if header_buffer is not None
            else None
        )
        song_artwork_media = {}
        attachment_buffers = {}
        if header_buffer is not None:
            attachment_buffers["music-league-header.png"] = header_buffer
        for number, song in enumerate(submissions, start=1):
            if self._is_https_url(song.get("artwork_url")):
                continue
            song_buffer = await self._render_graphic(
                "render_song_artwork",
                {
                    "number": number,
                    "title": song.get("title"),
                    "artist": song.get("artist"),
                    "album": song.get("album"),
                },
                None,
            )
            if song_buffer is not None:
                filename = f"music-league-song-{number}.png"
                attachment_buffers[filename] = song_buffer
                song_artwork_media[number] = f"attachment://{filename}"
        try:
            views = self._playlist_layout_views(
                week_start,
                submissions,
                prompt,
                deadline,
                guild=ctx.guild,
                banner_media=(
                    "attachment://music-league-header.png"
                    if header_file is not None
                    else None
                ),
                song_artwork_media=song_artwork_media,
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
                "ephemeral": True,
                "allowed_mentions": discord.AllowedMentions.none(),
            }
            referenced = {
                item.media.url.replace("attachment://", "", 1)
                for child in view.walk_children()
                if isinstance(child, discord.ui.MediaGallery)
                for item in child.items
                if str(item.media.url).startswith("attachment://")
            }
            page_files = [
                discord.File(BytesIO(buffer.getvalue()), filename=filename)
                for filename, buffer in attachment_buffers.items()
                if filename in referenced
            ]
            if page_files:
                send_kwargs["files"] = page_files
            await ctx.send(**send_kwargs)

    async def _show_vote_options(self, interaction, week_start, song_number):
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
        graphic_files = []
        graphic_banner = None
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
            if song_number < 1 or song_number > len(submissions):
                response = "That song is no longer in the current playlist."
                title = "⚠️ Song unavailable"
                colour = EMBED_WARNING
            else:
                song = submissions[song_number - 1]
                if str(song["user_id"]) == str(interaction.user.id):
                    response = (
                        "## Your song is off limits\n\n"
                        "Give those points to another entry you love!"
                    )
                    title = "🙅 Your song is off limits"
                    colour = EMBED_WARNING
                else:
                    ballot = round_data.get("votes", {}).get(
                        str(interaction.user.id),
                        {},
                    )
                    current_points = ballot.get(str(song["user_id"]), 0)
                    total_points = sum(ballot.values())
                    artwork = await self._download_artwork(song.get("artwork_url"))
                    song_buffer = await self._render_graphic(
                        "render_song_artwork",
                        {
                            "number": song_number,
                            "title": song.get("title"),
                            "artist": song.get("artist"),
                            "album": song.get("album"),
                        },
                        artwork,
                    )
                    graphic_files = []
                    if song_buffer is not None:
                        graphic_files.append(
                            discord.File(song_buffer, filename="music-league-song.png")
                        )
                        graphic_banner = "attachment://music-league-song.png"
                    title = discord.utils.escape_markdown(
                        str(song.get("title") or "Unknown title")[:150]
                    )
                    response = (
                        f"### 🎵 {title}\n\n"
                        "How much did this one move you? Choose **1, 2, or 3 "
                        "points** below.\n\n"
                        f"**Your ballot:** {total_points} / 7 points used\n"
                        f"**On this song:** {current_points} point(s)\n\n"
                        "Your choices stay private until the round wraps."
                    )
                    view = VoteAllocationView(self, week_start, song_number)
                    title = "🗳️ Cast your vote"
                    colour = EMBED_ACCENT

        await self._edit_original_with_embed(
            interaction,
            _music_league_embed(title, response, colour),
            view=view,
            banner_media=graphic_banner,
            files=graphic_files,
        )

    async def _save_button_vote(
        self,
        interaction,
        week_start,
        song_number,
        points,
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
                    "Your ballot stays private until results day. 🎶"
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
    ):
        submissions = round_data.get("submissions", [])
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
        deadline = self._get_voting_deadline(week_start, timezone_name)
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
                            attachments=[],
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
        round_data["playlist_published"] = True
        return True

    async def _get_weekly_state(self, guild):
        guild_config = self.config.guild(guild)
        timezone_name = await guild_config.timezone()
        local_now = datetime.now(pytz.timezone(timezone_name))
        week_start, phase = get_week_start_and_phase(local_now.date())
        legacy_submissions = await guild_config.submissions()

        async with guild_config.rounds() as rounds:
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

        if legacy_submissions:
            await guild_config.submissions.set([])

        if round_override in {"submissions", "voting"}:
            phase = round_override
        return week_start, phase, timezone_name

    async def _announce_phase(self, guild, force_phase=None, force_week_start=None):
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
            if force_phase is None and round_override in {"submissions", "voting"}:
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
        role = guild.get_role(role_id) if role_id is not None else None
        allowed_mentions = (
            discord.AllowedMentions(roles=[role], everyone=False, users=False)
            if role is not None
            else discord.AllowedMentions.none()
        )
        if phase == "submissions":
            current_week = datetime.strptime(week_start, "%Y-%m-%d").date()
            previous_week_start = (current_week - timedelta(days=7)).isoformat()
            previous_round = rounds.get(previous_week_start)
            winner_user_ids = (
                get_round_winners(previous_round) if previous_round else []
            )
            winner_mentions = None
            if winner_user_ids:
                winner_mentions = ", ".join(
                    f"<@{winner_user_id}>" for winner_user_id in winner_user_ids
                )
                allowed_mentions = discord.AllowedMentions(
                    users=[
                        discord.Object(id=winner_user_id)
                        for winner_user_id in winner_user_ids
                    ],
                    everyone=False,
                    roles=[role] if role is not None else False,
                )
            announcement_content = "\n".join(
                value
                for value in (
                    role.mention if role is not None else None,
                    winner_mentions,
                )
                if value
            ) or None
            announcement_embed = _submission_open_embed(
                week_start,
                timezone_name,
                current_round.get("prompt"),
                winner_user_ids,
                self._dynamic_items_registered,
            )
            try:
                theme_buffer = await self._render_graphic(
                    "render_theme_artwork",
                    current_round.get("prompt") or "Wildcard week",
                    week_start,
                )
                theme_file = (
                    discord.File(theme_buffer, filename="music-league-theme.png")
                    if theme_buffer is not None
                    else None
                )
                await self._send_embed_object(
                    channel,
                    announcement_embed,
                    content=announcement_content,
                    view=self._submission_button_view(),
                    allowed_mentions=allowed_mentions,
                    banner_media=(
                        "attachment://music-league-theme.png"
                        if theme_file is not None
                        else None
                    ),
                    files=[theme_file] if theme_file is not None else None,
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
        else:
            async with guild_config.rounds() as rounds:
                published = await self._publish_playlist(
                    guild,
                    channel,
                    week_start,
                    rounds[week_start],
                    force_new=force_phase is not None,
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
        """Manage the server's Music League."""
        week_start, phase, timezone_name = await self._get_weekly_state(ctx.guild)
        phase_description = (
            "submissions are open"
            if phase == "submissions"
            else "voting is open"
        )
        await self._send_embed(
            ctx,
            "🎵 This week in Music League",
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
        """Post a gallery of Music League message examples in this channel."""
        week_start, current_phase, timezone_name = await self._get_weekly_state(
            ctx.guild
        )
        allowed_mentions = discord.AllowedMentions.none()

        async def post(embed, view=None, graphic=None):
            embed.set_footer(
                text="PREVIEW ONLY · Sample content; no songs or votes are saved."
            )
            files = None
            banner_media = None
            if graphic is not None:
                filename, method_name, *graphic_args = graphic
                buffer = await self._render_graphic(method_name, *graphic_args)
                if buffer is not None:
                    files = [discord.File(buffer, filename=filename)]
                    banner_media = f"attachment://{filename}"
            await self._send_embed_object(
                ctx,
                embed,
                view=view,
                allowed_mentions=allowed_mentions,
                banner_media=banner_media,
                files=files,
            )

        sample_winner = {
            "title": "Postcards from the Moon",
            "artist": "The Paper Moons",
            "score": 18,
        }
        sample_results = [
            sample_winner,
            {"title": "A Little More Daylight", "artist": "The Sunroom", "score": 14},
            {"title": "Dancing Through the Rain", "artist": "Marlow & the Weather", "score": 9},
        ]
        sample_ballot = [
            {"title": "Postcards from the Moon", "points": 3},
            {"title": "A Little More Daylight", "points": 2},
            {"title": "Dancing Through the Rain", "points": 1},
        ]
        sample_theme = "A song that feels like the first sunny day after a long winter"

        await post(
            _preview_embed(
                "🧪 A peek inside Music League",
                (
                    "Take a tour from the weekly theme all the way to the final "
                    "leaderboard.\n\n"
                    "**Every button in this gallery is disabled.** Nothing here "
                    "will submit a song or change a ballot."
                ),
                when="An administrator runs `/musicleague preview`.",
                visibility="Public in the channel where the preview is run.",
            ),
            graphic=("music-league-header.png", "render_brand_header"),
        )

        phase = (
            "submissions are open"
            if current_phase == "submissions"
            else "voting is open"
        )
        await post(
            _preview_embed(
                "🎵 This week in Music League",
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
            graphic=("music-league-theme.png", "render_theme_artwork", sample_theme, week_start),
        )
        await post(
            _preview_embed(
                "🎉 Song added",
                "### You're in!\n\nYour song is on this week's lineup. We can't "
                "wait to hear what everyone brings. 🎧",
                when=(
                    "After your song is submitted successfully with `/submit` "
                    "or the submit button."
                ),
                visibility="Ephemeral to the submitting user.",
                colour=EMBED_SUCCESS,
            )
        )
        await post(
            _preview_embed(
                "🔄 Submission updated",
                "### New pick, new vibes!\n\n"
                "Your previous song has been replaced.",
                when="After you replace your existing song with a successful submission.",
                visibility="Ephemeral to the submitting user.",
                colour=EMBED_SUCCESS,
            )
        )
        await post(
            _preview_embed(
                "🎶 Track already played",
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
                "📅 Playlist coming soon",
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
                "title": "Postcards from the Moon",
                "artist": "The Paper Moons",
                "album": "Night Windows",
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
            )
            for view in playlist_views:
                await ctx.send(view=view, allowed_mentions=allowed_mentions)
        else:
            playlist_embed = _preview_embed(
                "🎧 The listening party is open!",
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
            for song in sample_submissions:
                playlist_embed.add_field(
                    name=song["title"],
                    value=f"{song['artist']} · *{song['album']}*",
                    inline=False,
                )
            await post(playlist_embed)

        picker_embed = _preview_embed(
            "🗳️ Cast your vote",
            (
                "### 🎵 Postcards from the Moon\n\n"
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
            graphic=(
                "music-league-song.png",
                "render_song_artwork",
                {
                    "number": 1,
                    "title": "Postcards from the Moon",
                    "artist": "The Paper Moons",
                    "album": "Night Windows",
                },
                None,
            ),
        )
        await post(
            _preview_embed(
                "🙅 Your song is off limits",
                "## Your song is off limits\n\n"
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
                "Your ballot stays private until results day. 🎶",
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
                "Your ballot stays private until results day. 🎶",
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
                    "• **Postcards from the Moon** — 3 points\n"
                    "• **A Little More Daylight** — 2 points\n"
                    "• **Dancing Through the Rain** — 1 point"
                ),
                when="When `/myvotes` is used and your ballot contains votes.",
                visibility="Ephemeral to the requesting user.",
            ),
            graphic=("music-league-ballot.png", "render_ballot", sample_ballot, 7),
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
            graphic=(
                "music-league-empty-ballot.png",
                "render_empty_state",
                "EMPTY BALLOT",
                "Ready to spend your points?",
            ),
        )
        await post(
            _preview_embed(
                "🏆 No results yet",
                "### The first round is still underway\n\n"
                "The leaderboard will land here as soon as the first round wraps.",
                when="When `/scoreboard` is used before a completed round has results.",
                visibility=(
                    "Ephemeral for the slash command; public for the prefix command."
                ),
                colour=EMBED_WARNING,
            ),
            graphic=(
                "music-league-no-results.png",
                "render_empty_state",
                "NO RESULTS YET",
                "The first round is still underway.",
            ),
        )
        completed_week_start = (
            date.fromisoformat(week_start) - timedelta(days=7)
        ).isoformat()
        await post(
            _preview_embed(
                f"🏆 Music League results · {completed_week_start}",
                (
                    "## 🎉 This week's crowd favorite\n"
                    "🥇 **Postcards from the Moon** — 18 points\n"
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
            graphic=(
                "music-league-winner.png",
                "render_winner",
                sample_winner,
                None,
                completed_week_start,
            ),
        )
        await post(
            _preview_embed(
                f"📊 Full leaderboard · {completed_week_start}",
                "### Every song, ranked\n\nLong results are split across pages.",
                when="When `/scoreboard` lists the full results.",
                visibility="Same visibility as the scoreboard.",
                colour=EMBED_SUCCESS,
            ),
            graphic=(
                "music-league-leaderboard.png",
                "render_leaderboard",
                sample_results,
                completed_week_start,
                1,
                1,
            ),
        )
        await post(
            _preview_embed(
                "✨ Playlist theme set",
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
        """Set the time zone used for weekly round changes."""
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
        """Set duplicate checks to the current round or the whole league."""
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
        """Set handling for different versions of an already-submitted song."""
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
        """Show the resolved identity for a current-round submission."""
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
    @commands.admin_or_permissions(manage_guild=True)
    async def force_resolve(self, ctx, member: discord.Member):
        """Force a fresh resolution for a current-round submission."""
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
    @commands.admin_or_permissions(manage_guild=True)
    async def set_manual_links(
        self,
        ctx,
        member: discord.Member,
        spotify_url: Optional[str] = None,
        youtube_music_url: Optional[str] = None,
    ):
        """Manually set direct Spotify and/or YouTube Music links."""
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
    @commands.admin_or_permissions(manage_guild=True)
    async def force_accept(self, ctx, member: discord.Member, url: str):
        """Force-accept a member's submission despite a duplicate."""
        title, description, colour = await self._process_submission(
            ctx.guild, member.id, url, force=True
        )
        await self._send_embed(
            ctx, title, description, colour=colour, ephemeral=True
        )

    @musicleague.command(name="channel")
    @commands.admin_or_permissions(manage_guild=True)
    async def set_announcement_channel(self, ctx, channel: discord.TextChannel):
        """Choose where weekly phase announcements are posted."""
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
        """Configure the role mentioned by Music League announcements."""

    @notify_role.command(name="role")
    async def set_notify_role(self, ctx, role: discord.Role):
        """Set the existing Discord role used for announcements."""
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
        """Remove the configured notification role."""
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

    @musicleague.command(name="forceprompt")
    @commands.admin_or_permissions(manage_guild=True)
    async def force_prompt(self, ctx, *, prompt: str):
        """Administratively set the prompt for the target round."""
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
        target_week_start = get_prompt_target_week(week_start)
        guild_config = self.config.guild(ctx.guild)
        async with guild_config.rounds() as rounds:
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
            target_round["prompt_author_id"] = ctx.author.id
        LOGGER.info(
            "Admin %s force-set prompt for round %s in guild %s",
            ctx.author.id,
            target_week_start,
            ctx.guild.id,
        )
        await self._send_embed(
            ctx,
            "✨ Round theme updated",
            f"Administrative prompt set for the week of **{target_week_start}**.",
            colour=EMBED_SUCCESS,
            ephemeral=True,
        )

    @musicleague.command(name="triggerphase")
    @commands.admin_or_permissions(manage_guild=True)
    async def trigger_phase(self, ctx, phase: str):
        """Administratively trigger submissions or voting for the current round."""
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
            "Admin %s manually triggered %s for round %s in guild %s",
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

        resolved, resolution_error = await self._lookup_track(guild, url)
        if resolution_error or resolved is None:
            return (
                "⚠️ Invalid song link",
                resolution_error or "Enter a Spotify or YouTube track link.",
                EMBED_WARNING,
            )
        await self.track_resolver.enrich_isrc(resolved)
        await self._persist_resolved_identity(guild, resolved)
        guild_config = self.config.guild(guild)
        scope = await guild_config.duplicate_scope()
        same_work_policy = await guild_config.same_work_policy()

        async with guild_config.rounds() as rounds:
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
                    "🎶 Track already played",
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
                    "what everyone brings. 🎧"
                )
                title = "🎉 Song added"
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
        if (
            resolved.get("spotify_link_kind") == "search"
            or resolved.get("ytm_link_kind") == "search"
        ):
            response += (
                "\n\n**Search fallback:** at least one direct match could not be "
                "verified. The playlist will label that provider as a search."
            )
        return title, response, EMBED_SUCCESS

    @musicleague.command()
    async def submit(self, ctx, url: str):
        """Submit or replace your song during the submission phase."""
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
        status = "warning" if colour == EMBED_WARNING else "success"
        confirmation_buffer = await self._render_graphic(
            "render_confirmation",
            status,
            title,
            description.replace("\n", " ")[:160],
        )
        confirmation_file = (
            discord.File(
                confirmation_buffer,
                filename="music-league-submission-confirmation.png",
            )
            if confirmation_buffer is not None
            else None
        )
        await self._send_embed(
            ctx,
            title,
            description,
            colour=colour,
            ephemeral=True,
            banner_media=(
                "attachment://music-league-submission-confirmation.png"
                if confirmation_file is not None
                else None
            ),
            files=[confirmation_file] if confirmation_file is not None else None,
        )

    @musicleague.command(name="upgradelink")
    async def upgrade_link(self, ctx, spotify_url: str):
        """Replace a search-kind Spotify link with a verified direct track link."""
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
        """Show the current playlist during the voting phase."""
        week_start, phase, timezone_name = await self._get_weekly_state(ctx.guild)
        if phase != "voting":
            await self._send_embed(
                ctx,
                "📅 Playlist coming soon",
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
        await self._send_playlist(
            ctx,
            week_start,
            submissions,
            prompt,
            timezone_name,
        )

    @musicleague.command()
    async def scoreboard(self, ctx):
        """Show the scores for the previous completed round."""
        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        current_week = datetime.strptime(week_start, "%Y-%m-%d").date()
        completed_week_start = (current_week - timedelta(days=7)).isoformat()
        rounds = await self.config.guild(ctx.guild).rounds()
        completed_round = rounds.get(completed_week_start)
        if not completed_round or not completed_round["submissions"]:
            empty_buffer = await self._render_graphic(
                "render_empty_state",
                "NO RESULTS YET",
                "The first round is still underway.",
            )
            empty_file = (
                discord.File(empty_buffer, filename="music-league-no-results.png")
                if empty_buffer is not None
                else None
            )
            await self._send_embed(
                ctx,
                "🏆 No results yet",
                (
                    "### The first round is still underway\n\n"
                    "The leaderboard will land here as soon as the first round "
                    "wraps."
                ),
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
                banner_media=(
                    "attachment://music-league-no-results.png"
                    if empty_file is not None
                    else None
                ),
                files=[empty_file] if empty_file is not None else None,
            )
            return

        scores = get_round_scores(completed_round)
        ranked_songs = sorted(
            completed_round["submissions"],
            key=lambda song: scores[str(song["user_id"])],
            reverse=True,
        )
        entries = []
        medals = ("🥇", "🥈", "🥉")
        for rank, song in enumerate(ranked_songs, start=1):
            medal = medals[rank - 1] if rank <= len(medals) else f"`{rank:02d}`"
            score = scores[str(song["user_id"])]
            entries.append(
                f"{medal} **{discord.utils.escape_markdown(song['title'])}** "
                f"— {score} point{'s' if score != 1 else ''}"
            )
        winners = get_round_winners(completed_round)
        if winners:
            winner_list = ", ".join(f"<@{winner_id}>" for winner_id in winners)
            header = (
                f"## 🎉 THE RESULTS ARE IN\n"
                f"**Week of {completed_week_start}** · "
                f"Congratulations, {winner_list}!\n\n"
            )
        else:
            header = (
                f"## 🎉 THE RESULTS ARE IN\n"
                f"**Week of {completed_week_start}**\n"
                "No votes were cast this round. The next playlist is yours to shape!\n\n"
            )

        winner = ranked_songs[0] if ranked_songs else None
        winner_data = None
        winner_file = None
        if winner:
            artwork = await self._download_artwork(winner.get("artwork_url"))
            winner_data = {
                "title": winner.get("title"),
                "artist": winner.get("artist"),
                "album": winner.get("album"),
                "score": scores[str(winner["user_id"])],
            }
            winner_buffer = await self._render_graphic(
                "render_winner",
                winner_data,
                artwork,
                completed_week_start,
            )
            if winner_buffer is not None:
                winner_file = discord.File(
                    winner_buffer,
                    filename="music-league-winner.png",
                )

        await self._send_embed(
            ctx,
            f"🏆 Music League results · {completed_week_start}",
            header + "\n".join(entries),
            colour=EMBED_SUCCESS,
            ephemeral=ctx.interaction is not None,
            allowed_mentions=discord.AllowedMentions.none(),
            banner_media=(
                "attachment://music-league-winner.png"
                if winner_file is not None
                else None
            ),
            files=[winner_file] if winner_file is not None else None,
        )

        leaderboard_results = [
            {
                "title": song.get("title"),
                "artist": song.get("artist"),
                "score": scores[str(song["user_id"])],
            }
            for song in ranked_songs
        ]
        page_size = 8
        page_count = max(1, math.ceil(len(leaderboard_results) / page_size))
        for page_index in range(page_count):
            start = page_index * page_size
            leaderboard_buffer = await self._render_graphic(
                "render_leaderboard",
                leaderboard_results[start:start + page_size],
                completed_week_start,
                page_index + 1,
                page_count,
                start_rank=start + 1,
            )
            leaderboard_file = (
                discord.File(
                    leaderboard_buffer,
                    filename=f"music-league-leaderboard-{page_index + 1}.png",
                )
                if leaderboard_buffer is not None
                else None
            )
            await self._send_embed(
                ctx,
                "Music League leaderboard",
                "The full ranking is shown in the graphic above.",
                colour=EMBED_ACCENT,
                ephemeral=ctx.interaction is not None,
                allowed_mentions=discord.AllowedMentions.none(),
                banner_media=(
                    f"attachment://music-league-leaderboard-{page_index + 1}.png"
                    if leaderboard_file is not None
                    else None
                ),
                files=[leaderboard_file] if leaderboard_file is not None else None,
            )

    @musicleague.command()
    async def prompt(self, ctx, *, prompt: str):
        """Set the prompt for the round after next if you won the previous round."""
        prompt = prompt.strip()
        if not prompt:
            await self._send_embed(
                ctx,
                "✨ Choose a theme",
                "Enter a prompt for the next playlist.",
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return
        if len(prompt) > 500:
            await self._send_embed(
                ctx,
                "⚠️ Theme is too long",
                "Prompts must be 500 characters or fewer.",
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
            return

        week_start, _, _ = await self._get_weekly_state(ctx.guild)
        current_week = datetime.strptime(week_start, "%Y-%m-%d").date()
        previous_week_start = (current_week - timedelta(days=7)).isoformat()
        target_week_start = get_prompt_target_week(week_start)
        guild_config = self.config.guild(ctx.guild)
        error = None
        response = None

        async with guild_config.rounds() as rounds:
            previous_round = rounds.get(previous_week_start)
            winner_user_ids = (
                get_round_winners(previous_round) if previous_round else []
            )
            if not winner_user_ids:
                error = "The previous round has no scored winner yet."
            elif ctx.author.id not in winner_user_ids:
                error = "Only a winner of the previous round can choose this prompt."
            else:
                target_round = rounds.setdefault(
                    target_week_start,
                    {
                        "announced_phase": None,
                        "prompt": None,
                        "submissions": [],
                        "votes": {},
                    },
                )
                prompt_author_id = target_round.get("prompt_author_id")
                if (
                    prompt_author_id is not None
                    and prompt_author_id != ctx.author.id
                ):
                    error = "Another tied winner has already set this prompt."
                else:
                    target_round["prompt"] = prompt
                    target_round["prompt_author_id"] = ctx.author.id
                    response = (
                        f"### Your theme is locked in!\n\n"
                        f"**Week of {target_week_start}**\n\n"
                        "Start thinking about the song that will set the mood!"
                    )

        if error is not None:
            await self._send_embed(
                ctx,
                "⚠️ Theme not set",
                error,
                colour=EMBED_WARNING,
                ephemeral=ctx.interaction is not None,
            )
        elif response is not None:
            await self._send_embed(
                ctx,
                "✨ Playlist theme set",
                response,
                colour=EMBED_SUCCESS,
                ephemeral=ctx.interaction is not None,
            )
        else:
            raise RuntimeError("Prompt command did not produce a response.")

    @musicleague.command()
    async def vote(self, ctx, song_number: int, points: int):
        """Allocate 1 to 3 points to a song in the current playlist."""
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
                "Your ballot stays private until results day. 🎶"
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
        """Remove your points from a song in the current ballot."""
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
                "Your ballot stays private until results day. 🎶"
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
        """Privately show your current ballot and point total."""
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
            empty_buffer = await self._render_graphic(
                "render_empty_state",
                "EMPTY BALLOT",
                "Ready to spend your points?",
            )
            empty_file = (
                discord.File(empty_buffer, filename="music-league-empty-ballot.png")
                if empty_buffer is not None
                else None
            )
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
                banner_media=(
                    "attachment://music-league-empty-ballot.png"
                    if empty_file is not None
                    else None
                ),
                files=[empty_file] if empty_file is not None else None,
            )
            return

        lines = [
            f"• **{discord.utils.escape_markdown(submissions[song_user_id]['title'])}** — "
            f"{points} point{'s' if points != 1 else ''}"
            for song_user_id, points in ballot.items()
            if song_user_id in submissions
        ]
        total_points = sum(ballot.values())
        ballot_entries = [
            {
                "title": submissions[song_user_id]["title"],
                "artist": submissions[song_user_id].get("artist"),
                "points": points,
            }
            for song_user_id, points in ballot.items()
            if song_user_id in submissions
        ]
        ballot_buffer = await self._render_graphic(
            "render_ballot",
            ballot_entries,
            7,
        )
        ballot_file = (
            discord.File(ballot_buffer, filename="music-league-ballot.png")
            if ballot_buffer is not None
            else None
        )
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
            banner_media=(
                "attachment://music-league-ballot.png"
                if ballot_file is not None
                else None
            ),
            files=[ballot_file] if ballot_file is not None else None,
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

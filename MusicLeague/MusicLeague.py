import json
import time
from datetime import datetime, timedelta
from io import BytesIO
from urllib.parse import urlsplit

import discord
import aiohttp
import pytz
from discord.ext import tasks
from red_commons.logging import getLogger
from redbot.core import Config, commands
from redbot.core.utils.chat_formatting import pagify

from .logic import (
    cast_vote,
    get_prompt_target_week,
    get_round_scores,
    get_round_winners,
    get_week_start_and_phase,
    is_duplicate_submission,
    normalize_music_url,
    remove_vote,
)

LOGGER = getLogger("red.brainscoop-cogs.MusicLeague")


class MusicLeague(commands.Cog):
    """Server-specific Music League commands."""

    def __init__(self, bot):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=817362450991, force_registration=True)
        self.config.register_guild(
            announcement_channel_id=None,
            notification_role_id=None,
            rounds={},
            submissions=[],
            timezone="UTC",
            lookup_cache={},
        )

    async def cog_load(self):
        self.weekly_schedule.start()

    async def cog_unload(self):
        self.weekly_schedule.cancel()

    async def _lookup_track(self, guild, original_url, normalized_url, identity):
        cache_key = identity or normalized_url
        guild_config = self.config.guild(guild)
        cache = await guild_config.lookup_cache()
        cached = cache.get(cache_key)
        now = time.time()
        if cached:
            expires_at = cached.get("expires_at", 0)
            if expires_at > now:
                return cached.get("value")

        value = None
        timeout = aiohttp.ClientTimeout(total=6)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    "https://api.song.link/v1-alpha.1/links",
                    params={"url": normalized_url},
                ) as response:
                    if response.status == 200:
                        data = await response.json()
                        entities = data.get("entitiesByUniqueId", {})
                        entity = None
                        entity_identity = None
                        for entity_key, candidate in entities.items():
                            if candidate.get("type") == "song":
                                entity = candidate
                                entity_identity = entity_key
                                break
                        links = data.get("linksByPlatform", {})
                        spotify = links.get("spotify", {}).get("url")
                        youtube_music = links.get("youtubeMusic", {}).get("url")
                        if not youtube_music:
                            youtube_music = links.get("youtube", {}).get("url")
                        value = {
                            "title": entity.get("title") if entity else None,
                            "artist": entity.get("artistName") if entity else None,
                            "album": entity.get("albumName") if entity else None,
                            "spotify_url": spotify,
                            "youtube_music_url": youtube_music,
                            "verified": bool(entity),
                            "identity": entity_identity,
                        }
        except (aiohttp.ClientError, TimeoutError, json.JSONDecodeError):
            LOGGER.warning(
                "Unauthenticated track lookup failed for guild %s URL %s",
                guild.id,
                original_url,
            )

        expires_at = now + (24 * 60 * 60 if value else 60 * 10)
        async with guild_config.lookup_cache() as cache:
            cache[cache_key] = {"expires_at": expires_at, "value": value}
        return value

    def _playlist_embeds(self, week_start, submissions, prompt=None):
        embeds = []
        page_entries = []
        page_length = 0
        prompt_header = (
            f"**Prompt:** {discord.utils.escape_markdown(str(prompt))}\n\n"
            if prompt
            else ""
        )
        for index, song in enumerate(submissions, start=1):
            title = discord.utils.escape_markdown(str(song.get("title") or "Unknown title"))
            artist = song.get("artist")
            album = song.get("album")
            original_url = song.get("original_url") or song.get("url")
            normalized_url = song.get("normalized_url") or original_url
            lines = [f"**{index:02d}. {title}**"]
            if artist:
                lines.append(f"- Artist: {discord.utils.escape_markdown(str(artist))}")
            if album:
                lines.append(f"- Album: {discord.utils.escape_markdown(str(album))}")

            if song.get("platform") == "spotify" and song.get("spotify_url"):
                lines.append(f"- Spotify: <{song['spotify_url']}>")
            elif song.get("platform") == "spotify" and original_url:
                lines.append(f"- Spotify: <{original_url}>")
            else:
                if original_url:
                    lines.append(f"- Original submission: <{original_url}>")
                if song.get("spotify_url"):
                    lines.append(f"- Spotify: <{song['spotify_url']}>")
            if song.get("youtube_music_url"):
                lines.append(f"- YouTube Music: <{song['youtube_music_url']}>")

            entry = "\n".join(lines)
            if page_length + len(entry) + 2 > 3800:
                embeds.append(
                    discord.Embed(
                        title=f"Music League Playlist - Week of {week_start}",
                        description=prompt_header + "\n\n".join(page_entries),
                        color=discord.Color.blurple(),
                    )
                )
                page_entries = []
                page_length = 0
            page_entries.append(entry)
            page_length += len(entry) + 2

        if page_entries:
            embeds.append(
                discord.Embed(
                    title=f"Music League Playlist - Week of {week_start}",
                    description=prompt_header + "\n\n".join(page_entries),
                    color=discord.Color.blurple(),
                )
            )
        for page_number, embed in enumerate(embeds, start=1):
            embed.set_footer(
                text=f"{len(submissions)} songs • Page {page_number}/{len(embeds)}"
            )
        return embeds

    async def _send_playlist(self, ctx, week_start, submissions, prompt=None):
        embeds = self._playlist_embeds(week_start, submissions, prompt)
        if not embeds:
            await ctx.send(
                "The Music League playlist for this round is empty.",
                ephemeral=True,
            )
            return
        for index, embed in enumerate(embeds):
            await ctx.send(embed=embed, ephemeral=True)

    async def _publish_playlist(self, guild, channel, week_start, round_data):
        submissions = round_data.get("submissions", [])
        embeds = self._playlist_embeds(
            week_start,
            submissions,
            round_data.get("prompt"),
        )
        if not embeds:
            empty_embed = discord.Embed(
                title=f"Music League Playlist - Week of {week_start}",
                description="No songs were submitted for this round.",
                color=discord.Color.blurple(),
            )
            empty_embed.set_footer(text="0 songs")
            embeds = [empty_embed]

        role_id = await self.config.guild(guild).notification_role_id()
        role = guild.get_role(role_id) if role_id is not None else None
        allowed_mentions = (
            discord.AllowedMentions(roles=[role], everyone=False, users=False)
            if role is not None
            else discord.AllowedMentions.none()
        )
        announcement = (
            f"Voting is open for the Music League playlist for the week of "
            f"{week_start}. The playlist is below. Use `/musicleague playlist` "
            "to view it privately."
        )
        if role is not None:
            announcement = f"{announcement}\n{role.mention}"

        announcement_id = round_data.get("voting_announcement_message_id")
        if announcement_id:
            try:
                announcement_message = await channel.fetch_message(announcement_id)
            except discord.NotFound:
                announcement_message = None
            except (discord.Forbidden, discord.HTTPException):
                LOGGER.exception(
                    "Failed to fetch voting announcement for round %s in guild %s",
                    week_start,
                    guild.id,
                )
                return False
        else:
            announcement_message = None

        try:
            if announcement_message is None:
                announcement_message = await channel.send(
                    announcement,
                    allowed_mentions=allowed_mentions,
                )
                round_data["voting_announcement_message_id"] = announcement_message.id
            else:
                await announcement_message.edit(
                    content=announcement,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except discord.HTTPException:
            LOGGER.exception(
                "Failed to post voting announcement for round %s in guild %s",
                week_start,
                guild.id,
            )
            return False

        message_ids = round_data.setdefault("playlist_message_ids", [])

        for index, embed in enumerate(embeds):
            message_id = message_ids[index] if index < len(message_ids) else None
            if message_id:
                try:
                    message = await channel.fetch_message(message_id)
                    await message.edit(
                        content=None,
                        embed=embed,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    continue
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    pass
            try:
                message = await channel.send(
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                if index < len(message_ids):
                    message_ids[index] = message.id
                else:
                    message_ids.append(message.id)
            except discord.HTTPException:
                LOGGER.exception(
                    "Failed to publish playlist for round %s in guild %s",
                    week_start,
                    guild.id,
                )
                return False

        if len(message_ids) > len(embeds):
            del message_ids[len(embeds):]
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
            message = (
                f"The Music League playlist for the week of {week_start} is open "
                f"for submissions ({timezone_name}). Use `/musicleague submit`."
            )
            if role is not None:
                message += f"\n{role.mention}"
            prompt = current_round.get("prompt")
            if prompt:
                message += f"\nThis week's prompt: {discord.utils.escape_markdown(prompt)}"

            current_week = datetime.strptime(week_start, "%Y-%m-%d").date()
            previous_week_start = (current_week - timedelta(days=7)).isoformat()
            previous_round = rounds.get(previous_week_start)
            winner_user_ids = (
                get_round_winners(previous_round) if previous_round else []
            )
            if winner_user_ids:
                next_week_start = get_prompt_target_week(week_start)
                winner_mentions = ", ".join(
                    f"<@{winner_user_id}>" for winner_user_id in winner_user_ids
                )
                message += (
                    f"\nLast week's winner(s): {winner_mentions}. Choose the prompt "
                    f"for the week of {next_week_start} with `/musicleague prompt`."
                )
                allowed_mentions = discord.AllowedMentions(
                    users=[
                        discord.Object(id=winner_user_id)
                        for winner_user_id in winner_user_ids
                    ],
                    everyone=False,
                    roles=[role] if role is not None else False,
                )
        else:
            async with guild_config.rounds() as rounds:
                published = await self._publish_playlist(
                    guild,
                    channel,
                    week_start,
                    rounds[week_start],
                )
            if not published:
                return False
            async with guild_config.rounds() as rounds:
                rounds[week_start]["announced_phase"] = phase
            return True

        try:
            for page in pagify(message, page_length=1900):
                await channel.send(page, allowed_mentions=allowed_mentions)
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
        await ctx.send(
            f"For the week of {week_start}, {phase_description}. "
            f"The schedule uses {timezone_name}.",
            ephemeral=ctx.interaction is not None,
        )

    @musicleague.command()
    @commands.admin_or_permissions(manage_guild=True)
    async def timezone(self, ctx, timezone_name: str):
        """Set the time zone used for weekly round changes."""
        timezone_name = timezone_name.strip()
        try:
            timezone = pytz.timezone(timezone_name)
        except pytz.UnknownTimeZoneError:
            await ctx.send(
                "Enter a valid IANA time zone, such as `UTC` or `America/New_York`.",
                ephemeral=ctx.interaction is not None,
            )
            return

        await self.config.guild(ctx.guild).timezone.set(timezone.zone)
        await self._announce_phase(ctx.guild)
        await ctx.send(
            f"Music League schedule time zone set to `{timezone.zone}`.",
            ephemeral=ctx.interaction is not None,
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
            await ctx.send(
                "The channel was saved, but I couldn't post the current phase. "
                "Check that I can view and send messages there.",
                ephemeral=ctx.interaction is not None,
            )
            return
        await ctx.send(
            f"Weekly Music League announcements will be posted in {channel.mention}.",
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
            await ctx.send("The @everyone role cannot be used as a notification role.", ephemeral=True)
            return
        if role.managed:
            await ctx.send("Managed integration roles cannot be used as notification roles.", ephemeral=True)
            return
        await self.config.guild(ctx.guild).notification_role_id.set(role.id)
        await ctx.send(
            f"Music League notifications will mention {role.mention}.",
            ephemeral=True,
        )

    @notify_role.command(name="remove")
    async def remove_notify_role(self, ctx):
        """Remove the configured notification role."""
        role_id = await self.config.guild(ctx.guild).notification_role_id()
        if role_id is None:
            await ctx.send("No Music League notification role is configured.", ephemeral=True)
            return
        await self.config.guild(ctx.guild).notification_role_id.set(None)
        await ctx.send("The Music League notification role has been removed.", ephemeral=True)

    @musicleague.command(name="forceprompt")
    @commands.admin_or_permissions(manage_guild=True)
    async def force_prompt(self, ctx, *, prompt: str):
        """Administratively set the prompt for the target round."""
        prompt = prompt.strip()
        if not prompt or len(prompt) > 500:
            await ctx.send(
                "Enter an administrative prompt between 1 and 500 characters.",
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
        await ctx.send(
            f"Administrative prompt set for the week of {target_week_start}.",
            ephemeral=True,
        )

    @musicleague.command(name="triggerphase")
    @commands.admin_or_permissions(manage_guild=True)
    async def trigger_phase(self, ctx, phase: str):
        """Administratively trigger submissions or voting for the current round."""
        phase = phase.strip().lower()
        if phase not in {"submissions", "voting"}:
            await ctx.send(
                "Choose `submissions` or `voting`.",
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
            await ctx.send(
                "The phase trigger failed. Check the configured announcement channel.",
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
        await ctx.send(
            response,
            ephemeral=True,
        )

    @musicleague.command()
    async def submit(self, ctx, url: str):
        """Submit or replace your song during the submission phase."""
        if ctx.interaction is None:
            await ctx.send("Use the slash command to submit your song privately.")
            return

        url = url.strip()
        try:
            parsed_url = urlsplit(url)
            valid_url = parsed_url.scheme.lower() in {"http", "https"} and bool(parsed_url.hostname)
        except ValueError:
            valid_url = False

        if not valid_url:
            await ctx.send(
                "Enter a full HTTP or HTTPS link to the song.",
                ephemeral=ctx.interaction is not None,
            )
            return

        week_start, phase, _ = await self._get_weekly_state(ctx.guild)
        if phase != "submissions":
            await ctx.send(
                "Submissions are closed for this playlist. Voting runs Wednesday through Saturday.",
                ephemeral=ctx.interaction is not None,
            )
            return

        normalized_url, identity = normalize_music_url(url)
        platform = "other"
        if identity and identity.startswith("spotify:"):
            platform = "spotify"
        elif identity and identity.startswith("youtube:"):
            platform = "youtube"
        elif "soundcloud.com" in normalized_url:
            platform = "soundcloud"
        elif "bandcamp.com" in normalized_url:
            platform = "bandcamp"

        metadata = await self._lookup_track(
            ctx.guild,
            url,
            normalized_url,
            identity,
        )
        if metadata:
            identified_title = metadata.get("title")
            identified_artist = metadata.get("artist")
            identified_album = metadata.get("album")
            spotify_url = metadata.get("spotify_url")
            youtube_music_url = metadata.get("youtube_music_url")
            if metadata.get("identity"):
                identity = f"track:{metadata['identity']}"
        else:
            identified_title = None
            identified_artist = None
            identified_album = None
            spotify_url = None
            youtube_music_url = None

        fallback_title = "Unknown track"
        if parsed_url.hostname:
            host_name = parsed_url.hostname.lower()
            if host_name.startswith("www."):
                host_name = host_name[4:]
            fallback_title = f"Track from {host_name}"
        if identified_title:
            submitted_title = identified_title
        else:
            submitted_title = fallback_title

        async with self.config.guild(ctx.guild).rounds() as rounds:
            submissions = rounds[week_start]["submissions"]
            duplicate = next(
                (
                    song
                    for song in submissions
                    if is_duplicate_submission(
                        [song],
                        identity=identity,
                        normalized_url=normalized_url,
                    )
                ),
                None,
            )
            if duplicate is not None and duplicate["user_id"] != ctx.author.id:
                await ctx.send(
                    "That song has already been submitted. Please find another song.",
                    ephemeral=True,
                )
                return
            existing = next(
                (song for song in submissions if song["user_id"] == ctx.author.id),
                None,
            )
            song_data = {
                "user_id": ctx.author.id,
                "title": submitted_title,
                "url": normalized_url,
                "original_url": url,
                "normalized_url": normalized_url,
                "identity": identity,
                "platform": platform,
                "artist": identified_artist,
                "album": identified_album,
                "spotify_url": spotify_url,
                "youtube_music_url": youtube_music_url,
            }
            if existing is None:
                submissions.append(song_data)
                response = "Your song was added to the playlist."
            else:
                existing.update(song_data)
                response = "Your playlist submission was updated."

        await ctx.send(response, ephemeral=ctx.interaction is not None)

    @musicleague.command()
    async def playlist(self, ctx):
        """Show the current playlist during the voting phase."""
        week_start, phase, _ = await self._get_weekly_state(ctx.guild)
        if phase != "voting":
            await ctx.send(
                "This playlist will be available when voting opens on Wednesday.",
                ephemeral=ctx.interaction is not None,
            )
            return

        rounds = await self.config.guild(ctx.guild).rounds()
        submissions = rounds[week_start]["submissions"]
        if not submissions:
            await ctx.send(
                "The Music League playlist for this week is empty.",
                ephemeral=ctx.interaction is not None,
            )
            return
        await self._send_playlist(
            ctx,
            week_start,
            submissions,
            rounds[week_start].get("prompt"),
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
            await ctx.send(
                "There are no completed Music League results yet.",
                ephemeral=ctx.interaction is not None,
            )
            return

        scores = get_round_scores(completed_round)
        ranked_songs = sorted(
            completed_round["submissions"],
            key=lambda song: scores[str(song["user_id"])],
            reverse=True,
        )
        entries = [
            f"**{scores[str(song['user_id'])]} "
            f"point{'s' if scores[str(song['user_id'])] != 1 else ''}** - "
            f"{discord.utils.escape_markdown(song['title'])}"
            for song in ranked_songs
        ]
        winners = get_round_winners(completed_round)
        if winners:
            winner_list = ", ".join(f"<@{winner_id}>" for winner_id in winners)
            header = (
                f"Results for the week of {completed_week_start}. "
                f"Winner(s): {winner_list}\n"
            )
        else:
            header = (
                f"Results for the week of {completed_week_start}. "
                "No votes were cast.\n"
            )

        for page in pagify(header + "\n".join(entries), page_length=1900):
            await ctx.send(
                page,
                ephemeral=ctx.interaction is not None,
                allowed_mentions=discord.AllowedMentions.none(),
            )

    @musicleague.command()
    async def prompt(self, ctx, *, prompt: str):
        """Set the prompt for the round after next if you won the previous round."""
        prompt = prompt.strip()
        if not prompt:
            await ctx.send("Enter a prompt.", ephemeral=ctx.interaction is not None)
            return
        if len(prompt) > 500:
            await ctx.send(
                "Prompts must be 500 characters or fewer.",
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
                    response = f"Prompt set for the week of {target_week_start}."

        if error is not None:
            await ctx.send(error, ephemeral=ctx.interaction is not None)
        elif response is not None:
            await ctx.send(response, ephemeral=ctx.interaction is not None)
        else:
            raise RuntimeError("Prompt command did not produce a response.")

    @musicleague.command()
    async def vote(self, ctx, song_number: int, points: int):
        """Allocate 1 to 3 points to a song in the current playlist."""
        if ctx.interaction is None:
            await ctx.send("Use the slash command to keep your ballot private.")
            return

        week_start, phase, _ = await self._get_weekly_state(ctx.guild)
        if phase != "voting":
            await ctx.send(
                "Voting is only open Wednesday through Saturday.",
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
            await ctx.send(error, ephemeral=True)
        elif response is not None:
            await ctx.send(response, ephemeral=True)
        else:
            raise RuntimeError("Vote command did not produce a response.")

    @musicleague.command()
    async def unvote(self, ctx, song_number: int):
        """Remove your points from a song in the current ballot."""
        if ctx.interaction is None:
            await ctx.send("Use the slash command to keep your ballot private.")
            return

        week_start, phase, _ = await self._get_weekly_state(ctx.guild)
        if phase != "voting":
            await ctx.send(
                "Voting is only open Wednesday through Saturday.",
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
            await ctx.send(error, ephemeral=True)
        elif response is not None:
            await ctx.send(response, ephemeral=True)
        else:
            raise RuntimeError("Unvote command did not produce a response.")

    @musicleague.command()
    async def myvotes(self, ctx):
        """Privately show your current ballot and point total."""
        if ctx.interaction is None:
            await ctx.send("Use the slash command to view your ballot privately.")
            return

        week_start, phase, _ = await self._get_weekly_state(ctx.guild)
        if phase != "voting":
            await ctx.send(
                "Voting is only open Wednesday through Saturday.",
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
            await ctx.send(
                "You haven't allocated any points yet (0/7).",
                ephemeral=True,
            )
            return

        lines = [
            f"{discord.utils.escape_markdown(submissions[song_user_id]['title'])}: "
            f"{points} point{'s' if points != 1 else ''}"
            for song_user_id, points in ballot.items()
            if song_user_id in submissions
        ]
        total_points = sum(ballot.values())
        await ctx.send(
            f"Your ballot ({total_points}/7):\n" + "\n".join(lines),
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

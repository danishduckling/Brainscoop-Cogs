import importlib.util
import logging
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

try:
    import discord
    import pytz
    import aiohttp
except ImportError:
    discord = None


def _load_cog():
    def decorator(*args, **kwargs):
        def decorate(func):
            return func
        return decorate

    def group(*args, **kwargs):
        def decorate(func):
            func.command = decorator
            func.group = group
            return func
        return decorate

    class Cog:
        def __init_subclass__(cls, **kwargs):
            super().__init_subclass__()

    commands = types.ModuleType("redbot.core.commands")
    commands.Cog = Cog
    commands.hybrid_group = group
    commands.guild_only = decorator
    commands.admin_or_permissions = decorator
    core = types.ModuleType("redbot.core")
    core.commands = commands
    core.Config = object
    redbot = types.ModuleType("redbot")
    redbot.core = core
    commons = types.ModuleType("red_commons")
    log = types.ModuleType("red_commons.logging")
    log.getLogger = logging.getLogger
    with patch.dict(sys.modules, {
        "redbot": redbot,
        "redbot.core": core,
        "redbot.core.commands": commands,
        "red_commons": commons,
        "red_commons.logging": log,
    }):
        path = Path(__file__).resolve().parent.parent / "musicleague" / "musicleague.py"
        spec = importlib.util.spec_from_file_location("musicleague._visual_test_cog", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


@unittest.skipIf(discord is None, "discord.py or its dependencies are not installed")
class MusicLeagueVisualTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = _load_cog()

    def setUp(self):
        self.cog = self.module.MusicLeague.__new__(self.module.MusicLeague)
        self.cog.bot = MagicMock()
        self.songs = [
            {"user_id": number, "title": f"Song {number}", "artist": "Artist"}
            for number in range(1, 13)
        ]
        self.songs[0]["artwork_url"] = "https://example.com/album.png"

    async def test_playlist_attaches_banner_only_to_first_page(self):
        ctx = MagicMock()
        ctx.send = AsyncMock()
        await self.cog._send_playlist(ctx, "2026-12-20", self.songs)
        calls = ctx.send.await_args_list
        self.assertEqual(len(calls), 3)
        for index, call in enumerate(calls):
            kwargs = call.kwargs
            galleries = [
                item for item in kwargs["view"].walk_children()
                if isinstance(item, discord.ui.MediaGallery)
            ]
            self.assertEqual(len(galleries), int(index == 0))
            if index == 0:
                self.assertEqual(galleries[0].items[0].media.url, self.module.MUSIC_LEAGUE_BANNER_MEDIA)
                self.assertEqual(kwargs["file"].filename, "music-league-banner.png")
                kwargs["file"].close()
            else:
                self.assertNotIn("file", kwargs)
            self.assertEqual(kwargs["view"].children[0].accent_colour, self.module.EMBED_ACCENT)
        thumbnails = [
            item for item in calls[0].kwargs["view"].walk_children()
            if isinstance(item, discord.ui.Thumbnail)
        ]
        self.assertEqual(len(thumbnails), 1)

    async def test_scoreboard_keeps_all_results_as_native_text(self):
        self.cog._get_weekly_state = AsyncMock(return_value=("2026-12-27", "submissions", "UTC"))
        rounds = {"2026-12-20": {"submissions": self.songs, "votes": {}}}
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value.rounds = AsyncMock(return_value=rounds)
        self.cog._send_embed = AsyncMock()
        ctx = MagicMock()
        ctx.interaction = None
        await self.cog.scoreboard(ctx)
        calls = self.cog._send_embed.await_args_list
        self.assertEqual(len(calls), 2)
        text = "\n".join(call.args[2] for call in calls)
        for song in self.songs:
            self.assertIn(f"**{song['title']}**", text)
        self.assertTrue(all("files" not in call.kwargs for call in calls))

    async def test_published_playlist_attaches_banner_when_sending_and_editing(self):
        guild = MagicMock()
        guild.get_role.return_value = None
        config = MagicMock()
        config.timezone = AsyncMock(return_value="UTC")
        config.notification_role_id = AsyncMock(return_value=None)
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._enrich_submissions = AsyncMock()
        channel = MagicMock()
        channel.send = AsyncMock(side_effect=[MagicMock(id=1), MagicMock(id=2), MagicMock(id=3)])
        round_data = {"submissions": self.songs}
        self.assertTrue(await self.cog._publish_playlist(guild, channel, "2026-12-20", round_data))
        for index, call in enumerate(channel.send.await_args_list):
            files = call.kwargs["files"]
            self.assertEqual(len(files), int(index == 0))
            if files:
                self.assertEqual(files[0].filename, "music-league-banner.png")
                files[0].close()

        messages = [MagicMock(edit=AsyncMock()) for _ in range(3)]
        channel.fetch_message = AsyncMock(side_effect=messages)
        self.assertTrue(await self.cog._publish_playlist(guild, channel, "2026-12-20", round_data))
        for index, message in enumerate(messages):
            attachments = message.edit.await_args.kwargs["attachments"]
            self.assertEqual(len(attachments), int(index == 0))
            if attachments:
                self.assertEqual(attachments[0].filename, "music-league-banner.png")
                attachments[0].close()

    async def test_legacy_embed_fallback_attaches_banner(self):
        destination = MagicMock(send=AsyncMock())
        banner = self.module._banner_file()
        embed = self.module._music_league_embed("Title", "Description")
        with patch.object(self.module, "_music_league_layout_view", return_value=None):
            await self.cog._send_embed_object(
                destination, embed,
                banner_media=self.module.MUSIC_LEAGUE_BANNER_MEDIA,
                files=[banner],
            )
        kwargs = destination.send.await_args.kwargs
        self.assertEqual(kwargs["embed"].image.url, self.module.MUSIC_LEAGUE_BANNER_MEDIA)
        self.assertEqual(kwargs["files"], [banner])
        banner.close()

    async def test_preview_uses_static_banner_and_disabled_controls(self):
        self.cog._get_weekly_state = AsyncMock(return_value=("2026-12-20", "voting", "UTC"))
        ctx = MagicMock()
        ctx.send = AsyncMock()
        spotify = MagicMock()
        spotify.name = "Spotify"
        spotify.__str__.return_value = "<:Spotify:123>"
        youtube = MagicMock()
        youtube.name = "Youtube"
        youtube.__str__.return_value = "<:Youtube:456>"
        ctx.guild.emojis = [spotify, youtube]
        await self.cog.preview_messages(ctx)
        banner_count = 0
        texts = []
        for call in ctx.send.await_args_list:
            kwargs = call.kwargs
            view = kwargs["view"]
            for item in view.walk_children():
                if isinstance(item, discord.ui.Button):
                    self.assertTrue(item.disabled)
                if isinstance(item, discord.ui.TextDisplay):
                    texts.append(item.content)
            for file in kwargs.get("files", []):
                self.assertEqual(file.filename, "music-league-banner.png")
                banner_count += 1
                file.close()
        self.assertEqual(banner_count, 3)
        playlist = "\n".join(texts)
        for label in ("Listen on Spotify", "Search on Spotify"):
            self.assertIn(f"<:Spotify:123> [{label}]", playlist)
        for label in ("Listen on YouTube Music", "Search on YouTube Music"):
            self.assertIn(f"<:Youtube:456> [{label}]", playlist)

    def test_service_links_remain_readable_without_custom_emoji(self):
        song = {
            "title": "Song",
            "spotify_url": "https://open.spotify.com/track/abc",
            "youtube_music_url": "https://music.youtube.com/watch?v=video123",
        }
        guild = MagicMock(emojis=[])
        text = self.cog._submission_component_text(1, song, guild)
        self.assertIn("[Listen on Spotify]", text)
        self.assertIn("[Listen on YouTube Music]", text)

    async def test_submission_rejects_other_providers_even_when_forced(self):
        self.cog._get_weekly_state = AsyncMock(return_value=("2026-12-20", "submissions", "UTC"))
        self.cog._lookup_track = AsyncMock()
        for force in (False, True):
            for url in (
                "https://soundcloud.com/artist/song",
                "https://artist.bandcamp.com/track/song",
                "https://open.spotify.com.example.com/track/abc",
                "https://open.spotify.com/album/abc",
            ):
                with self.subTest(force=force, url=url):
                    title, message, colour = await self.cog._process_submission(
                        MagicMock(), 1, url, force=force
                    )
                    self.assertIn("Invalid song link", title)
                    self.assertTrue(message)
                    self.assertEqual(colour, self.module.EMBED_WARNING)
        self.cog._lookup_track.assert_not_awaited()

    async def test_submission_accepts_spotify_and_youtube_tracks(self):
        self.cog._get_weekly_state = AsyncMock(return_value=("2026-12-20", "submissions", "UTC"))
        self.cog._lookup_track = AsyncMock(return_value=({"title": "Song"}, None))
        self.cog._persist_resolved_identity = AsyncMock()
        self.cog.track_resolver = MagicMock(enrich_isrc=AsyncMock())
        guild_config = MagicMock()
        guild_config.duplicate_scope = AsyncMock(return_value="round")
        guild_config.same_work_policy = AsyncMock(return_value="block")
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = guild_config
        urls = (
            "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC",
            "spotify:track:4uLU6hMCjMI75M1A2tKUQC",
            "https://spotify.link/example",
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
            "https://youtu.be/dQw4w9WgXcQ",
        )
        for url in urls:
            with self.subTest(url=url):
                rounds = {"2026-12-20": {"submissions": []}}
                context = MagicMock()
                context.__aenter__ = AsyncMock(return_value=rounds)
                context.__aexit__ = AsyncMock(return_value=False)
                guild_config.rounds.return_value = context
                title, _, colour = await self.cog._process_submission(MagicMock(), 1, url)
                self.assertIn("Song added", title)
                self.assertEqual(colour, self.module.EMBED_SUCCESS)
                self.assertEqual(rounds["2026-12-20"]["submissions"][0]["url"], url)

    async def test_spotify_short_link_requires_a_verified_track_redirect(self):
        resolver = self.module.TrackResolver()
        resolver.http = MagicMock()
        short_url = "https://spotify.link/example"
        for status, destination, accepted in (
            (200, "https://open.spotify.com/track/abc123", True),
            (200, "https://open.spotify.com/album/abc123", False),
            (200, "https://soundcloud.com/artist/song", False),
            (404, short_url, False),
        ):
            with self.subTest(destination=destination, status=status):
                resolver.http.request = AsyncMock(return_value=(status, "", destination))
                parsed = await resolver._parse_and_follow_short_url(short_url)
                if accepted:
                    self.assertEqual(parsed["platform"], "spotify")
                    self.assertIsNone(parsed["error"])
                else:
                    self.assertIn("direct Spotify track link", parsed["error"])
        resolver.http.request = AsyncMock(side_effect=TimeoutError())
        self.assertIn(
            "Could not verify",
            (await resolver._parse_and_follow_short_url(short_url))["error"],
        )


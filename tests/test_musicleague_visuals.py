import importlib.util
import json
import logging
import sys
import types
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

try:
    import discord
    import pytz
    import aiohttp
    from discord.ext import commands as discord_commands
except ImportError:
    discord = None


if discord is not None:
    class RedLikeCommand(discord_commands.Command):
        async def can_run(self, ctx, *, check_all_parents=False):
            if not check_all_parents:
                raise AssertionError("Parent permission checks are required")
            return await super().can_run(ctx)

        def is_enabled(self, guild):
            return self.enabled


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
    commands.check = decorator
    commands.CheckFailure = discord_commands.CheckFailure
    commands.DisabledCommand = discord_commands.DisabledCommand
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
        self.cog._announcement_locks = {}
        self.songs = [
            {"user_id": number, "title": f"Song {number}", "artist": "Artist"}
            for number in range(1, 13)
        ]
        self.songs[0]["artwork_url"] = "https://example.com/album.png"

    def test_results_embed_shows_only_top_three(self):
        round_data = {
            "submissions": [
                {"user_id": 1, "title": "First"},
                {"user_id": 2, "title": "Second"},
                {"user_id": 3, "title": "Third"},
                {"user_id": 4, "title": "Fourth"},
            ],
            "votes": {"99": {"1": 4, "2": 4, "3": 2, "4": 1}},
        }

        embed = self.module._results_embed("2026-12-20", round_data)
        ranking = embed.description

        self.assertIn("THE RESULTS ARE IN", ranking)
        self.assertIn("### Top 3", ranking)
        self.assertIn("Congratulations, <@1>, <@2>!", ranking)
        self.assertIn("first winner to choose sets the theme", ranking)
        self.assertIn("First", ranking)
        self.assertIn("Second", ranking)
        self.assertIn("Third", ranking)
        self.assertNotIn("Fourth", ranking)
        self.assertIn("…and 1 more", ranking)

    def test_forced_submission_deadline_advances_past_missed_wednesday(self):
        timezone = pytz.timezone("UTC")
        now = timezone.localize(datetime(2026, 12, 31, 9, 0))
        normal = self.module._submission_open_embed(
            "2026-12-27", "UTC", None, now=now
        )
        forced = self.module._submission_open_embed(
            "2026-12-27",
            "UTC",
            None,
            now=now,
            force_deadline_after_now=True,
        )
        self.assertIn(
            "<t:1799193600:F>",
            forced.fields[-1].value,
        )
        self.assertIn(
            "<t:1798588800:F>",
            normal.fields[-1].value,
        )

    async def test_manual_round_survives_sunday_without_new_announcement(self):
        timezone = pytz.timezone("UTC")
        schedule = {
            "submissions_until": timezone.localize(
                datetime(2027, 1, 6)
            ).timestamp(),
            "voting_until": timezone.localize(
                datetime(2027, 1, 10)
            ).timestamp(),
        }
        rounds = {
            "2026-12-27": {
                "announced_phase": "submissions",
                "submissions": [],
                "votes": {},
                "phase_override": "submissions",
                "manual_phase_schedule": schedule,
            }
        }
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=rounds)
        context.__aexit__ = AsyncMock(return_value=False)
        config = MagicMock()
        config.timezone = AsyncMock(return_value="UTC")
        config.submissions = AsyncMock(return_value=[])
        config.rounds.return_value = context
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config

        with patch.object(self.module, "datetime") as mocked_datetime:
            mocked_datetime.now.return_value = timezone.localize(
                datetime(2027, 1, 4, 9, 0)
            )
            week_start, phase, _ = await self.cog._get_weekly_state(MagicMock())
        self.assertEqual(week_start, "2026-12-27")
        self.assertEqual(phase, "submissions")
        self.assertNotIn("2027-01-03", rounds)

        rounds["2026-12-27"]["announced_phase"] = "voting"
        rounds["2026-12-27"]["playlist_published"] = True
        with patch.object(self.module, "datetime") as mocked_datetime:
            mocked_datetime.now.return_value = timezone.localize(
                datetime(2027, 1, 7, 9, 0)
            )
            week_start, phase, _ = await self.cog._get_weekly_state(MagicMock())
        self.assertEqual(week_start, "2026-12-27")
        self.assertEqual(phase, "voting")

    async def test_submit_button_checks_current_round_before_opening_modal(self):
        interaction = MagicMock()
        interaction.guild.id = 42
        interaction.guild.emojis = []
        interaction.user.id = 1
        interaction.client.get_cog.return_value = self.cog
        interaction.response.send_modal = AsyncMock()
        self.cog._respond_with_embed = AsyncMock()
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value.rounds = AsyncMock(
            return_value={"2026-12-20": {"submissions": [
                {"user_id": 2, "title": "Another song"},
                {
                    "user_id": 1,
                    "title": "My song",
                    "artist": "Artist",
                    "url": "https://open.spotify.com/track/abc",
                    "artwork_url": "https://example.com/album.png",
                },
            ]}}
        )
        self.cog._get_weekly_state = AsyncMock(
            return_value=("2026-12-20", "submissions", "UTC")
        )
        button = self.module.SubmitSongButton()
        await button.callback(interaction)
        interaction.response.send_modal.assert_not_awaited()
        response = self.cog._respond_with_embed.await_args
        self.assertIn("Already submitted", response.args[1].title)
        entry = response.args[1].fields[0].value
        self.assertIn("My song", entry)
        self.assertNotIn("Another song", entry)
        self.assertIn("Listen on Spotify", entry)
        self.assertEqual(response.args[1].thumbnail.url, "https://example.com/album.png")
        self.assertTrue(response.kwargs["ephemeral"])
        change_button = response.kwargs["view"].children[0]
        self.assertIsInstance(change_button, self.module.ChangeSubmissionButton)
        await change_button.callback(interaction)
        self.assertEqual(interaction.response.send_modal.await_args.args[0].url_input.default,
                         "https://open.spotify.com/track/abc")
        interaction.response.send_modal.reset_mock()

        interaction.user.id = 3
        await button.callback(interaction)
        interaction.response.send_modal.assert_awaited_once()

        interaction.response.send_modal.reset_mock()
        self.cog._get_weekly_state.return_value = ("2026-12-20", "voting", "UTC")
        await button.callback(interaction)
        interaction.response.send_modal.assert_not_awaited()
        self.assertIn("closed", self.cog._respond_with_embed.await_args.args[1].title)

    async def test_public_playlist_attaches_banner_to_every_page(self):
        ctx = MagicMock()
        ctx.interaction = None
        ctx.send = AsyncMock()
        await self.cog._send_playlist(ctx, "2026-12-20", self.songs)
        calls = ctx.send.await_args_list
        self.assertEqual(len(calls), 3)
        for call in calls:
            kwargs = call.kwargs
            galleries = [
                item for item in kwargs["view"].walk_children()
                if isinstance(item, discord.ui.MediaGallery)
            ]
            self.assertEqual(len(galleries), 1)
            self.assertEqual(
                galleries[0].items[0].media.url,
                self.module.MUSIC_LEAGUE_BANNER_MEDIA,
            )
            self.assertEqual(kwargs["file"].filename, "music-league-banner.png")
            kwargs["file"].close()
            self.assertEqual(kwargs["view"].children[0].accent_colour, self.module.EMBED_ACCENT)
        thumbnails = [
            item for item in calls[0].kwargs["view"].walk_children()
            if isinstance(item, discord.ui.Thumbnail)
        ]
        self.assertEqual(len(thumbnails), 1)

        private_ctx = MagicMock()
        private_ctx.interaction = MagicMock()
        private_ctx.send = AsyncMock()
        await self.cog._send_playlist(private_ctx, "2026-12-20", self.songs)
        for call in private_ctx.send.await_args_list:
            self.assertTrue(call.kwargs["ephemeral"])
            self.assertNotIn("file", call.kwargs)
            self.assertFalse(
                any(
                    isinstance(item, discord.ui.MediaGallery)
                    for item in call.kwargs["view"].walk_children()
                )
            )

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
        for call in channel.send.await_args_list:
            files = call.kwargs["files"]
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].filename, "music-league-banner.png")
            files[0].close()

        messages = [MagicMock(edit=AsyncMock()) for _ in range(3)]
        channel.fetch_message = AsyncMock(side_effect=messages)
        self.assertTrue(await self.cog._publish_playlist(guild, channel, "2026-12-20", round_data))
        for message in messages:
            attachments = message.edit.await_args.kwargs["attachments"]
            self.assertEqual(len(attachments), 1)
            self.assertEqual(attachments[0].filename, "music-league-banner.png")
            attachments[0].close()

    async def test_forced_playlist_republish_rotates_generation_and_removes_old_messages(self):
        guild = MagicMock()
        guild.get_role.return_value = None
        config = MagicMock()
        config.timezone = AsyncMock(return_value="UTC")
        config.notification_role_id = AsyncMock(return_value=None)
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._enrich_submissions = AsyncMock()
        channel = MagicMock()
        old_message = MagicMock(delete=AsyncMock())
        channel.fetch_message = AsyncMock(return_value=old_message)
        channel.send = AsyncMock(
            side_effect=[MagicMock(id=10), MagicMock(id=11), MagicMock(id=12)]
        )
        round_data = {
            "submissions": self.songs,
            "generation": "123456abcdef",
            "playlist_message_ids": [1, 2, 3],
        }

        self.assertTrue(
            await self.cog._publish_playlist(
                guild, channel, "2026-12-20", round_data, force_new=True
            )
        )
        self.assertNotEqual(round_data["generation"], "123456abcdef")
        self.assertEqual(round_data["playlist_message_ids"], [10, 11, 12])
        self.assertEqual(channel.fetch_message.await_count, 3)
        self.assertEqual(old_message.delete.await_count, 3)
        for call in channel.send.await_args_list:
            call.kwargs["files"][0].close()

    async def test_empty_round_posts_notice_instead_of_playlist(self):
        guild = MagicMock()
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value.timezone = AsyncMock(return_value="UTC")
        self.cog._send_embed_object = AsyncMock()
        channel = MagicMock()
        old_message = MagicMock(delete=AsyncMock())
        channel.fetch_message = AsyncMock(return_value=old_message)
        round_data = {
            "submissions": [],
            "generation": "123456abcdef",
            "playlist_message_ids": [9],
            "voting_announcement_message_id": 9,
        }
        self.assertTrue(
            await self.cog._publish_playlist(
                guild, channel, "2026-12-27", round_data, force_new=True
            )
        )
        call = self.cog._send_embed_object.await_args
        next_round = int(
            self.cog._get_voting_deadline("2026-12-27", "UTC").timestamp()
        )
        self.assertIn(f"<t:{next_round}:F>", call.args[1].description)
        self.assertTrue(round_data["playlist_published"])
        self.assertNotEqual(round_data["generation"], "123456abcdef")
        self.assertEqual(round_data["playlist_message_ids"], [])
        self.assertIsNone(round_data["voting_announcement_message_id"])
        old_message.delete.assert_awaited_once()
        call.kwargs["files"][0].close()

    async def test_new_round_posts_results_with_theme_button_first(self):
        previous = {
            "submissions": [{"user_id": 1, "title": "Winner"}, {"user_id": 2, "title": "Other"}],
            "votes": {"2": {"1": 3}},
        }
        rounds = {"2026-12-20": previous, "2026-12-27": {"announced_phase": None}}
        config = MagicMock()
        config.announcement_channel_id = AsyncMock(return_value=5)
        config.notification_role_id = AsyncMock(return_value=None)
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=rounds)
        context.__aexit__ = AsyncMock(return_value=False)

        class Rounds:
            def __call__(self):
                return self

            def __await__(self):
                async def get():
                    return rounds
                return get().__await__()

            async def __aenter__(self):
                return rounds

            async def __aexit__(self, *args):
                return False

        config.rounds = Rounds()
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._dynamic_items_registered = True
        self.cog._get_weekly_state = AsyncMock(
            return_value=("2026-12-27", "submissions", "UTC")
        )
        channel = MagicMock(spec=discord.TextChannel)
        channel.id = 5
        channel.send = AsyncMock(return_value=MagicMock(id=99))
        guild = MagicMock()
        guild.get_channel.return_value = channel

        self.assertTrue(await self.cog._announce_phase(guild))
        results, opening = channel.send.await_args_list
        self.assertEqual([u.id for u in results.kwargs["allowed_mentions"].users], [1])
        button_ids = [
            getattr(item, "custom_id", None) for item in results.kwargs["view"].walk_children()
        ]
        self.assertIn("mlprompt:2026-12-20", button_ids)
        self.assertEqual(previous["results_message_id"], 99)
        self.assertEqual(rounds["2026-12-27"]["submission_announcement_message_id"], 99)
        self.assertEqual(rounds["2026-12-27"]["submission_announcement_channel_id"], 5)
        results.kwargs["files"][0].close()
        opening.kwargs["files"][0].close()

        self.cog._get_weekly_state.return_value = ("2026-12-27", "voting", "UTC")
        self.assertIsNone(await self.cog._theme_choice_error(guild, 1, "2026-12-20"))
        self.assertIn("winner", await self.cog._theme_choice_error(guild, 2, "2026-12-20"))
        self.cog._refresh_results = AsyncMock()
        title, _, _ = await self.cog._set_winner_prompt(guild, 1, "Rain", "2026-12-20")
        self.assertIn("set", title)
        self.assertEqual(rounds["2027-01-03"]["prompt"], "Rain")
        self.cog._refresh_results.assert_awaited_once_with(guild, "2026-12-20")
        self.assertTrue(self.cog._theme_is_chosen(rounds, "2026-12-20"))

    async def test_forced_submissions_edits_existing_announcement_without_clearing_entries(self):
        submission = {"user_id": 1, "title": "Kept song"}
        rounds = {
            "2026-12-27": {
                "announced_phase": "submissions",
                "submissions": [submission],
                "votes": {},
                "generation": "123456abcdef",
                "submission_announcement_message_id": 99,
            }
        }
        config = MagicMock()
        config.announcement_channel_id = AsyncMock(return_value=5)
        config.notification_role_id = AsyncMock(return_value=None)
        config.rounds = AsyncMock(return_value=rounds)

        class Rounds:
            def __call__(self):
                return self

            def __await__(self):
                async def get():
                    return rounds
                return get().__await__()

            async def __aenter__(self):
                return rounds

            async def __aexit__(self, *args):
                return False

        config.rounds = Rounds()
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._dynamic_items_registered = True
        self.cog._get_weekly_state = AsyncMock(
            return_value=("2026-12-27", "submissions", "UTC")
        )
        message = MagicMock(id=99, edit=AsyncMock())
        channel = MagicMock(spec=discord.TextChannel)
        channel.fetch_message = AsyncMock(return_value=message)
        channel.send = AsyncMock()
        guild = MagicMock()
        guild.get_channel.return_value = channel

        self.assertTrue(
            await self.cog._announce_phase(
                guild,
                force_phase="submissions",
                force_week_start="2026-12-27",
            )
        )
        channel.send.assert_not_awaited()
        channel.fetch_message.assert_awaited_once_with(99)
        message.edit.assert_awaited_once()
        self.assertIs(rounds["2026-12-27"]["submissions"][0], submission)
        for attachment in message.edit.await_args.kwargs["attachments"]:
            attachment.close()

    async def test_force_prompt_updates_current_round_and_active_announcement(self):
        rounds = {
            "2026-12-27": {
                "announced_phase": "submissions",
                "prompt": "Old theme",
                "submissions": [],
                "votes": {},
            }
        }
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=rounds)
        context.__aexit__ = AsyncMock(return_value=False)
        config = MagicMock()
        config.rounds.return_value = context
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._get_weekly_state = AsyncMock(
            return_value=("2026-12-27", "submissions", "UTC")
        )
        self.cog._refresh_submission_announcement = AsyncMock(return_value=True)
        self.cog._send_embed = AsyncMock()
        ctx = MagicMock()
        ctx.author.id = 10

        await self.cog.force_prompt(ctx, prompt="Admin theme")

        self.assertEqual(rounds["2026-12-27"]["prompt"], "Admin theme")
        self.assertNotIn("2027-01-03", rounds)
        self.cog._refresh_submission_announcement.assert_awaited_once_with(
            ctx.guild, "2026-12-27"
        )
        self.assertIn("current week", self.cog._send_embed.await_args.args[2])

    async def test_game_master_role_allows_only_privileged_operator_commands(self):
        config = MagicMock()
        config.game_master_role_id = AsyncMock(return_value=42)
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        ctx = MagicMock()
        ctx.cog = self.cog
        ctx.bot.is_owner = AsyncMock(return_value=False)
        ctx.bot.is_admin = AsyncMock(return_value=False)
        ctx.author.guild_permissions.manage_guild = False
        game_master = MagicMock(id=42)
        ctx.author.roles = [game_master]

        self.assertTrue(await self.module._is_game_master_or_admin(ctx))
        config.game_master_role_id.return_value = 99
        self.assertFalse(await self.module._is_game_master_or_admin(ctx))
        ctx.bot.is_admin.return_value = True
        self.assertTrue(await self.module._is_game_master_or_admin(ctx))

    async def test_admin_can_set_and_clear_game_master_role(self):
        config = MagicMock()
        config.game_master_role_id.set = AsyncMock()
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._send_embed = AsyncMock()
        ctx = MagicMock()
        role = MagicMock(id=42, mention="<@&42>", is_default=lambda: False, managed=False)

        await self.cog.set_game_master_role(ctx, role)
        config.game_master_role_id.set.assert_awaited_once_with(42)
        self.assertIn("forceresolve", self.cog._send_embed.await_args.args[2])
        self.assertIn("manuallinks", self.cog._send_embed.await_args.args[2])
        self.assertIn("forceaccept", self.cog._send_embed.await_args.args[2])

        config.game_master_role_id.set.reset_mock()
        await self.cog.set_game_master_role(ctx, None)
        config.game_master_role_id.set.assert_awaited_once_with(None)

    async def test_refresh_submission_announcement_replaces_theme_in_place(self):
        rounds = {
            "2026-12-27": {
                "announced_phase": "submissions",
                "prompt": "New admin theme",
                "submissions": [],
                "votes": {},
                "submission_announcement_message_id": 99,
                "submission_announcement_channel_id": 5,
            }
        }

        class Rounds:
            def __call__(self):
                return self

            def __await__(self):
                async def get():
                    return rounds
                return get().__await__()

            async def __aenter__(self):
                return rounds

            async def __aexit__(self, *args):
                return False

        config = MagicMock()
        config.rounds = Rounds()
        config.timezone = AsyncMock(return_value="UTC")
        config.notification_role_id = AsyncMock(return_value=None)
        config.announcement_channel_id = AsyncMock(return_value=5)
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._dynamic_items_registered = True
        channel = MagicMock(spec=discord.TextChannel)
        channel.id = 5
        message = MagicMock(id=99, edit=AsyncMock())
        channel.fetch_message = AsyncMock(return_value=message)
        guild = MagicMock()
        guild.get_channel.return_value = channel

        self.assertTrue(
            await self.cog._refresh_submission_announcement(guild, "2026-12-27")
        )
        edit = message.edit.await_args.kwargs
        text = "\n".join(
            item.content
            for item in edit["view"].walk_children()
            if isinstance(item, discord.ui.TextDisplay)
        )
        self.assertIn("New admin theme", text)
        self.assertTrue(
            any(
                isinstance(item, discord.ui.MediaGallery)
                for item in edit["view"].walk_children()
            )
        )
        edit["attachments"][0].close()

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
        ctx.author.id = 1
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
        button_labels = []
        for call in ctx.send.await_args_list:
            kwargs = call.kwargs
            view = kwargs["view"]
            for item in view.walk_children():
                if isinstance(item, discord.ui.Button):
                    self.assertTrue(item.disabled)
                    button_labels.append(item.label)
                if isinstance(item, discord.ui.TextDisplay):
                    texts.append(item.content)
            for file in kwargs.get("files", []):
                self.assertEqual(file.filename, "music-league-banner.png")
                banner_count += 1
                file.close()
        self.assertEqual(banner_count, 4)
        private_preview_calls = [
            call for call in ctx.send.await_args_list if not call.kwargs.get("files")
        ]
        self.assertEqual(len(private_preview_calls), len(ctx.send.await_args_list) - 4)
        for call in private_preview_calls:
            self.assertFalse(
                any(
                    isinstance(item, discord.ui.MediaGallery)
                    for item in call.kwargs["view"].walk_children()
                )
            )
        playlist = "\n".join(texts)
        self.assertIn("<:Spotify:123> [Listen on Spotify]", playlist)
        self.assertIn("<:Youtube:456> [Listen on YouTube Music]", playlist)
        self.assertIn("Here's your playlist entry", playlist)
        self.assertIn("Change submission", button_labels)
        self.assertNotIn("Search on ", playlist)

    def test_service_links_remain_readable_without_custom_emoji(self):
        song = {
            "title": "Song",
            "spotify_url": "https://open.spotify.com/track/abc",
            "youtube_music_url": "https://music.youtube.com/watch?v=video123",
            "spotify_link_kind": "direct",
            "ytm_link_kind": "direct",
        }
        guild = MagicMock(emojis=[])
        text = self.cog._submission_component_text(1, song, guild)
        self.assertIn("[Listen on Spotify]", text)
        self.assertIn("[Listen on YouTube Music]", text)

    async def test_retired_listen_control_explains_removal(self):
        source = self.module.RetiredPlaylistListenButton()
        match = source.template.fullmatch(
            "mll:2026-12-20:1:123456abcdef"
        )
        button = await self.module.RetiredPlaylistListenButton.from_custom_id(
            None, None, match
        )
        interaction = MagicMock()
        with patch.object(
            self.module, "_respond_with_music_league_embed", new=AsyncMock()
        ) as respond:
            await button.callback(interaction)
        self.assertTrue(respond.await_args.kwargs["ephemeral"])
        self.assertIn("removed", respond.await_args.args[1].title)

    async def test_testlink_diagnoses_without_persisting_cache(self):
        identity = {
            "title": "Song",
            "spotify_url": "https://open.spotify.com/track/abc",
            "ytm_url": "https://music.youtube.com/watch?v=video123",
            "confidence": 0.87,
            "source_confidence": 0.95,
            "cross_platform_confidence": 0.87,
            "resolved_via": "ytmusic+listenbrainz",
        }
        async def lookup(*args, **kwargs):
            kwargs["diagnostics"].update(
                {
                    "selected_candidate_metadata_fills": {"album": "Album"},
                    "youtube_music_match_scores": [
                        {
                            "candidate": {
                                "title": "Wrong version",
                                "ytm_video_id": "wrong",
                            },
                            "score": 0.72,
                            "selected": False,
                        },
                        {
                            "candidate": {
                                "title": "Song",
                                "ytm_video_id": "video123",
                            },
                            "score": 0.87,
                            "selected": True,
                        },
                    ]
                }
            )
            return identity, None

        self.cog._lookup_track = AsyncMock(side_effect=lookup)
        self.cog.track_resolver = MagicMock(
            enrich_isrc=AsyncMock(return_value="US-ABC-26-00001")
        )
        payloads = []

        async def capture_send(**kwargs):
            file = kwargs["file"]
            position = file.fp.tell()
            payloads.append(json.loads(file.fp.read().decode("utf-8")))
            file.fp.seek(position)
            return MagicMock()

        ctx = MagicMock()
        ctx.guild = MagicMock()
        ctx.interaction = MagicMock()
        ctx.defer = AsyncMock()
        ctx.send = AsyncMock(side_effect=capture_send)
        await self.cog.test_link(ctx, "https://youtu.be/video123")
        lookup = self.cog._lookup_track.await_args
        self.assertEqual(lookup.kwargs["cache"], {})
        self.assertTrue(lookup.kwargs["force"])
        self.assertIn("diagnostics", lookup.kwargs)
        call = ctx.send.await_args
        self.assertEqual(call.kwargs["embed"].title, "Song")
        self.assertNotEqual(call.kwargs["embed"].title, "Wrong version")
        self.assertIn("Cross-platform match found", call.kwargs["embed"].description)
        self.assertIn("**Artist:** Unknown", call.kwargs["embed"].description)
        self.assertIn("87.0%", call.kwargs["embed"].description)
        self.assertIn("Cross-platform match: **Yes**", call.kwargs["embed"].description)
        self.assertIn("Wrong version", call.kwargs["embed"].description)
        self.assertIn("72.0%, rejected", call.kwargs["embed"].description)
        self.assertIn(
            "Metadata completed from verified counterpart",
            call.kwargs["embed"].description,
        )
        self.assertTrue(call.kwargs["ephemeral"])
        self.assertEqual(
            call.kwargs["file"].filename,
            "musicleague-link-diagnostics.json",
        )
        self.assertTrue(call.kwargs["file"].fp.closed)
        self.assertIn("runtime", payloads[0]["resolver_diagnostics"])
        self.assertIn(
            "spotapi",
            payloads[0]["resolver_diagnostics"]["runtime"]["dependencies"],
        )
        self.assertEqual(
            payloads[0]["resolver_diagnostics"]["isrc_lookup"]["status"],
            "matched",
        )

    async def test_testlink_reports_unavailable_provider_explicitly(self):
        identity = {
            "title": "Song",
            "spotify_url": None,
            "ytm_url": "https://music.youtube.com/watch?v=video123",
            "source_confidence": 0.95,
            "cross_platform_confidence": None,
            "resolved_via": "ytmusic",
        }

        async def lookup(*args, **kwargs):
            kwargs["diagnostics"].update(
                {
                    "spotify_lookup": {
                        "providers": [
                            {
                                "provider": "spotapi",
                                "status": "unavailable",
                            }
                        ],
                        "candidates": [],
                    }
                }
            )
            return identity, None

        self.cog._lookup_track = AsyncMock(side_effect=lookup)
        self.cog.track_resolver = MagicMock(
            enrich_isrc=AsyncMock(return_value=None)
        )
        ctx = MagicMock()
        ctx.interaction = MagicMock()
        ctx.defer = AsyncMock()
        ctx.send = AsyncMock()
        await self.cog.test_link(ctx, "https://youtu.be/video123")
        description = ctx.send.await_args.kwargs["embed"].description
        self.assertIn("`spotapi`: unavailable", description)
        self.assertNotIn("no accepted match", description)

    async def test_own_song_warning_has_one_heading_in_live_and_preview(self):
        self.cog._get_weekly_state = AsyncMock(return_value=("2026-12-20", "voting", "UTC"))
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value.rounds = AsyncMock(
            return_value={"2026-12-20": {"submissions": [{"user_id": 1}]}}
        )
        interaction = MagicMock()
        interaction.user.id = 1
        interaction.response.defer = AsyncMock()
        interaction.edit_original_response = AsyncMock()
        await self.cog._show_vote_options(interaction, "2026-12-20", 1)
        live_view = interaction.edit_original_response.await_args.kwargs["view"]

        ctx = MagicMock()
        ctx.author.id = 1
        ctx.guild.emojis = []
        ctx.send = AsyncMock()
        await self.cog.preview_messages(ctx)
        views = [call.kwargs["view"] for call in ctx.send.await_args_list]
        preview_views = [
            view for view in views
            if any(
                isinstance(item, discord.ui.TextDisplay)
                and "Your song is off limits" in item.content
                for item in view.walk_children()
            )
        ]
        self.assertEqual(len(preview_views), 1)
        for view in [live_view, *preview_views]:
            text = "\n".join(
                item.content for item in view.walk_children()
                if isinstance(item, discord.ui.TextDisplay)
            )
            self.assertEqual(text.count("Your song is off limits"), 1)
            self.assertIn("Give those points to another entry you love!", text)
        for call in ctx.send.await_args_list:
            for file in call.kwargs.get("files", []):
                file.close()

    async def test_submission_rejects_other_providers_even_when_forced(self):
        self.cog._get_weekly_state = AsyncMock(return_value=("2026-12-20", "submissions", "UTC"))
        self.cog._lookup_track = AsyncMock()
        for force in (False, True):
            for url in (
                "https://unsupported.example/track/song",
                "https://example.com/track/song",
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
        guild_config.track_identity_cache = AsyncMock(return_value={})
        guild_config.track_identity_cache.set = AsyncMock()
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

    async def test_submission_modal_reports_callback_errors_and_does_not_expire(self):
        modal = self.module.SubmitSongModal(self.cog, 42)
        interaction = MagicMock()
        interaction.user.id = 7
        interaction.response.is_done.return_value = False
        interaction.response.send_message = AsyncMock()
        error = RuntimeError("save failed")

        self.assertIsNone(modal.timeout)
        with patch.object(self.module.LOGGER, "exception") as log_exception:
            await modal.on_error(interaction, error)

        log_exception.assert_called_once()
        self.assertIn("42", str(log_exception.call_args))
        self.assertIn("7", str(log_exception.call_args))
        interaction.response.send_message.assert_awaited_once()
        self.assertIn(
            "could not be submitted",
            interaction.response.send_message.await_args.kwargs["embed"].description,
        )

    async def test_submission_confirmation_previews_playlist_entry_and_allows_changes(self):
        song = {
            "user_id": 7,
            "title": "Song",
            "artist": "Artist",
            "album": "Album",
            "url": "https://open.spotify.com/track/abc",
            "spotify_url": "https://open.spotify.com/track/abc",
            "youtube_music_url": "https://music.youtube.com/watch?v=dQw4w9WgXcQ",
            "spotify_link_kind": "direct",
            "ytm_link_kind": "direct",
            "artwork_url": "https://example.com/album.png",
        }
        self.cog._get_weekly_state = AsyncMock(
            return_value=("2026-12-20", "submissions", "UTC")
        )
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value.rounds = AsyncMock(
            return_value={"2026-12-20": {"submissions": [song]}}
        )
        guild = MagicMock(id=42, emojis=[])

        embed, view = await self.cog._submission_confirmation(
            guild, 7, "✅ Song added", "Saved.", self.module.EMBED_SUCCESS
        )

        self.assertEqual(embed.fields[0].name, "Here's your playlist entry")
        self.assertIn("[Listen on Spotify]", embed.fields[0].value)
        self.assertIn("[Listen on YouTube Music]", embed.fields[0].value)
        self.assertEqual(embed.thumbnail.url, song["artwork_url"])
        change_button = view.children[0]
        self.assertEqual(change_button.label, "Change submission")
        destination = MagicMock(send=AsyncMock())
        await self.cog._send_embed_object(
            destination,
            embed,
            view=view,
            ephemeral=True,
        )
        self.assertNotIn("files", destination.send.await_args.kwargs)
        self.assertFalse(
            any(
                isinstance(item, discord.ui.MediaGallery)
                for item in destination.send.await_args.kwargs["view"].walk_children()
            )
        )
        thumbnails = [
            item
            for item in destination.send.await_args.kwargs["view"].walk_children()
            if isinstance(item, discord.ui.Thumbnail)
        ]
        self.assertEqual(len(thumbnails), 1)
        self.assertEqual(thumbnails[0].media.url, song["artwork_url"])
        sections = [
            item
            for item in destination.send.await_args.kwargs["view"].walk_children()
            if isinstance(item, discord.ui.Section)
        ]
        self.assertTrue(
            any(
                section.accessory is not None
                and "Here's your playlist entry"
                in "\n".join(
                    child.content
                    for child in section.children
                    if isinstance(child, discord.ui.TextDisplay)
                )
                for section in sections
            )
        )

        interaction = MagicMock()
        interaction.guild = guild
        interaction.user.id = 7
        interaction.response.send_modal = AsyncMock()
        await change_button.callback(interaction)
        modal = interaction.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, self.module.SubmitSongModal)
        self.assertEqual(modal.url_input.default, song["url"])

    async def test_spotify_short_link_requires_a_verified_track_redirect(self):
        resolver = self.module.TrackResolver()
        resolver.http = MagicMock()
        short_url = "https://spotify.link/example"
        for status, destination, accepted in (
            (200, "https://open.spotify.com/track/abc123", True),
            (200, "https://open.spotify.com/album/abc123", False),
            (200, "https://unsupported.example/track/song", False),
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

    async def test_unmatched_counterpart_keeps_only_the_source_track(self):
        resolver = self.module.TrackResolver()
        metadata = {"title": "Song", "artists": ["Artist"], "source": "test"}
        resolver.spotify = MagicMock(get=AsyncMock(return_value=dict(metadata)))
        resolver.youtube_music = MagicMock(
            get=AsyncMock(return_value=dict(metadata)),
            search=AsyncMock(return_value=[]),
        )
        resolver.musicbrainz = MagicMock(get=AsyncMock(return_value=None))
        resolver.listenbrainz = MagicMock(get=AsyncMock(return_value=None))
        for parsed, expected_field, missing_field in (
            ({"platform": "spotify", "source_id": "abc123"}, "spotify_url", "ytm_url"),
            ({"platform": "youtube", "source_id": "video123"}, "ytm_url", "spotify_url"),
        ):
            with self.subTest(platform=parsed["platform"]):
                result = await resolver._resolve_parsed(parsed)
                self.assertIsNotNone(result.identity[expected_field])
                self.assertIsNone(result.identity[missing_field])
                self.assertNotEqual(result.identity["spotify_link_kind"], "search")
                self.assertNotEqual(result.identity["ytm_link_kind"], "search")

        resolver.spotify.get.return_value = None
        fallback = await resolver._resolve_parsed({"platform": "spotify", "source_id": "abc123"})
        self.assertEqual(fallback.identity["spotify_url"], "https://open.spotify.com/track/abc123")
        self.assertIsNone(fallback.identity["ytm_url"])

    async def test_selected_counterpart_fills_only_missing_source_metadata(self):
        resolver = self.module.TrackResolver()
        source = {
            "spotify_id": "abc123",
            "title": "Source title",
            "artists": ["Source artist"],
            "album": None,
            "duration_s": 181,
            "artwork_url": "https://example.com/source.png",
        }
        counterpart = {
            "ytm_video_id": "video123",
            "title": "Source title",
            "artists": ["Source artist"],
            "album": "Candidate album",
            "duration_s": 181,
            "artwork_url": "https://example.com/candidate.png",
        }
        resolver.spotify = MagicMock(get=AsyncMock(return_value=dict(source)))
        resolver.youtube_music = MagicMock(
            search=AsyncMock(return_value=[counterpart])
        )
        diagnostics = {}
        result = await resolver._resolve_parsed(
            {"platform": "spotify", "source_id": "abc123"},
            diagnostics=diagnostics,
        )
        self.assertEqual(result.identity["title"], "Source title")
        self.assertEqual(result.identity["artists"], ["Source artist"])
        self.assertEqual(result.identity["album"], "Candidate album")
        self.assertEqual(
            result.identity["artwork_url"],
            "https://example.com/source.png",
        )

        self.assertEqual(
            diagnostics["selected_candidate_metadata_fills"],
            {"album": "Candidate album"},
        )

    @staticmethod
    def _spotapi_track(track_id, title="Midnight Song", duration=200, artist="Artist"):
        return types.SimpleNamespace(
            id=track_id,
            name=title,
            artists=types.SimpleNamespace(
                items=[types.SimpleNamespace(profile=types.SimpleNamespace(name=artist))]
            ),
            album_of_track=None,
            duration=types.SimpleNamespace(total_milliseconds=duration * 1000),
        )

    def _spotapi_fixture(self, tracks, verified=None, error=None):
        spotify = MagicMock(get=AsyncMock(return_value=verified))
        provider_class = self.module.TrackResolver._ensure_clients.__globals__[
            "SpotAPISpotifyProvider"
        ]
        provider = provider_class(spotify)
        catalogue = MagicMock()
        catalogue.__aenter__ = AsyncMock(return_value=catalogue)
        catalogue.close = AsyncMock()
        catalogue.search = AsyncMock(
            return_value=types.SimpleNamespace(tracks=tracks), side_effect=error
        )
        spotapi = types.ModuleType("spotapi")
        spotapi.Catalogue = MagicMock(return_value=catalogue)
        spotapi.SpotAPIError = type("SpotAPIError", (Exception,), {})
        return provider, spotify, catalogue, spotapi

    async def test_spotapi_fallback_verifies_and_reuses_catalogue(self):
        source = {"title": "Midnight Song", "artists": ["Artist"], "duration_s": 200}
        verified = dict(source, spotify_id="good123")
        provider, spotify, catalogue, spotapi = self._spotapi_fixture(
            [self._spotapi_track("wrong123", "Unrelated"), self._spotapi_track("good123")],
            verified,
        )
        with patch.dict(sys.modules, {"spotapi": spotapi}):
            first = await provider.get(source)
            second = await provider.get(source)
            await provider.close()
        self.assertEqual(first["spotify_id"], "good123")
        self.assertEqual(second["confidence"], 1.0)
        spotify.get.assert_awaited_with("good123")
        catalogue.search.assert_awaited_with("artist midnight song", types="track", limit=5)
        spotapi.Catalogue.assert_called_once()
        catalogue.close.assert_awaited_once()

    async def test_spotapi_exact_match_wins_over_nearby_candidate(self):
        source = {"title": "Midnight Song", "artists": ["Artist"], "duration_s": 200}
        verified = dict(source, spotify_id="one")
        provider, spotify, _, spotapi = self._spotapi_fixture(
            [
                self._spotapi_track("one", "Midnight Song"),
                self._spotapi_track("two", "Midnight Songs"),
            ],
            verified,
        )
        with patch.dict(sys.modules, {"spotapi": spotapi}):
            match = await provider.get(source)
            await provider.close()
        self.assertEqual(match["spotify_id"], "one")
        spotify.get.assert_awaited_once_with("one")

    async def test_spotapi_rejects_incompatible_candidates(self):
        source = {"title": "Midnight Song", "artists": ["Artist"], "duration_s": 200}
        for tracks in (
            [self._spotapi_track("live", "Midnight Song (Live)")],
            [self._spotapi_track("long", duration=210)],
        ):
            with self.subTest(tracks=tracks):
                provider, spotify, _, spotapi = self._spotapi_fixture(tracks)
                with patch.dict(sys.modules, {"spotapi": spotapi}):
                    self.assertIsNone(await provider.get(source))
                    await provider.close()
                spotify.get.assert_not_awaited()

    async def test_spotapi_requires_independent_embed_verification(self):
        source = {"title": "Midnight Song", "artists": ["Artist"], "duration_s": 200}
        for verified in (None, dict(source, title="Different Song", spotify_id="good123")):
            with self.subTest(verified=verified):
                provider, spotify, _, spotapi = self._spotapi_fixture(
                    [self._spotapi_track("good123")], verified
                )
                with patch.dict(sys.modules, {"spotapi": spotapi}):
                    self.assertIsNone(await provider.get(source))
                    await provider.close()
                spotify.get.assert_awaited_once_with("good123")

    async def test_spotapi_reports_missing_dependency_in_diagnostics(self):
        source = {"title": "Song", "artists": ["Artist"], "duration_s": 200}
        provider, _, _, _ = self._spotapi_fixture([])
        diagnostics = {"provider_statuses": {}}
        with patch.dict(sys.modules, {"spotapi": None}):
            with self.assertLogs("red.brainscoop-cogs.musicleague.resolver", level="ERROR"):
                self.assertIsNone(await provider.get(source, diagnostics=diagnostics))
        self.assertEqual(
            diagnostics["provider_statuses"]["spotapi"],
            "unavailable",
        )

    async def test_spotapi_match_is_used_after_existing_providers(self):
        source = {
            "title": "Midnight Song",
            "artists": ["Artist"],
            "duration_s": 200,
            "video_type": "MUSIC_VIDEO_TYPE_ATV",
            "source": "ytmusicapi",
        }
        verified = dict(source, spotify_id="good123")
        provider, _, _, spotapi = self._spotapi_fixture(
            [self._spotapi_track("good123")], verified
        )
        resolver = self.module.TrackResolver()
        resolver.youtube_music = MagicMock(get=AsyncMock(return_value=dict(source)))
        resolver.listenbrainz = MagicMock(get=AsyncMock(return_value=None))
        resolver.musicbrainz = MagicMock(get=AsyncMock(return_value=None))
        resolver.spotapi = provider
        with patch.dict(sys.modules, {"spotapi": spotapi}):
            result = await resolver._resolve_parsed(
                {"platform": "youtube", "source_id": "video123"}
            )
            await provider.close()
        resolver.listenbrainz.get.assert_awaited_once()
        resolver.musicbrainz.get.assert_awaited_once()
        self.assertEqual(result.identity["spotify_url"], "https://open.spotify.com/track/good123")
        self.assertEqual(result.identity["resolved_via"], "ytmusic+spotapi")
        self.assertTrue(result.cache_is_direct)

    async def test_spotapi_missing_or_failing_preserves_source_only(self):
        source = {
            "title": "Midnight Song",
            "artists": ["Artist"],
            "duration_s": 200,
            "video_type": "MUSIC_VIDEO_TYPE_ATV",
            "source": "ytmusicapi",
        }
        provider, _, catalogue, spotapi = self._spotapi_fixture([])
        resolver = self.module.TrackResolver()
        resolver.youtube_music = MagicMock(get=AsyncMock(return_value=dict(source)))
        resolver.listenbrainz = MagicMock(get=AsyncMock(return_value=None))
        resolver.musicbrainz = MagicMock(get=AsyncMock(return_value=None))
        resolver.spotapi = provider
        with patch.dict(sys.modules, {"spotapi": None}):
            result = await resolver._resolve_parsed(
                {"platform": "youtube", "source_id": "video123"}
            )
        self.assertIsNone(result.identity["spotify_url"])
        self.assertIsNotNone(result.identity["ytm_url"])
        catalogue.search.side_effect = spotapi.SpotAPIError("unavailable")
        with patch.dict(sys.modules, {"spotapi": spotapi}):
            with self.assertLogs("red.brainscoop-cogs.musicleague.resolver", level="WARNING"):
                result = await resolver._resolve_parsed(
                    {"platform": "youtube", "source_id": "video123"}
                )
            await provider.close()
        self.assertIsNone(result.identity["spotify_url"])
        self.assertIsNotNone(result.identity["ytm_url"])

    def test_permanent_cache_entries_still_respect_version(self):
        cache_version = self.module.TrackResolver._get_cache.__globals__[
            "CACHE_VERSION"
        ]
        cache = {
            "spotify:abc": {
                "identity": {"title": "Song"},
                "expires_at": None,
                "version": cache_version - 1,
            }
        }
        self.assertIsNone(self.module.TrackResolver._get_cache(cache, "spotify:abc"))
        cache["spotify:abc"]["version"] = cache_version
        self.assertEqual(
            self.module.TrackResolver._get_cache(cache, "spotify:abc"),
            {"title": "Song"},
        )

    async def test_restart_requires_confirmation(self):
        self.cog.config = MagicMock()
        self.cog._send_embed = AsyncMock()
        ctx = MagicMock()
        await self.cog.restart(ctx, confirm=False)
        self.cog.config.guild.assert_not_called()
        self.assertIn("permanently clears", self.cog._send_embed.await_args.args[2])
        self.assertIsInstance(
            self.cog._send_embed.await_args.kwargs["view"].children[0],
            self.module.AdminActionButton,
        )

    async def test_admin_action_rechecks_permissions_and_is_single_use(self):
        guild = MagicMock(id=42)
        original_user = MagicMock(id=7)
        current_user = MagicMock(id=7, authorized=False)
        message = MagicMock()
        message.guild = guild
        message.author = original_user
        bot = MagicMock()
        bot.can_run = AsyncMock(return_value=True)
        calls = []

        async def restart(ctx, confirm=False):
            calls.append((ctx.author, ctx.interaction, confirm))

        command = RedLikeCommand(restart, name="restart")
        command.add_check(lambda ctx: ctx.author.authorized)
        ctx = discord_commands.Context(
            message=message,
            bot=bot,
            view=discord_commands.view.StringView(""),
            command=command,
        )
        self.cog.restart = command
        self.cog._respond_with_embed = AsyncMock()
        button = self.module.AdminActionButton(self.cog, ctx, action="restart")
        interaction = MagicMock(guild=guild, user=current_user)

        await button.callback(interaction)
        self.assertEqual(calls, [])
        self.assertIn("Permission required", self.cog._respond_with_embed.await_args.args[1].title)

        current_user.authorized = True
        interaction.user = MagicMock(id=8, authorized=True)
        await button.callback(interaction)
        self.assertEqual(calls, [])
        interaction.user = current_user
        command.enabled = False
        await button.callback(interaction)
        self.assertEqual(calls, [])
        command.enabled = True
        await button.callback(interaction)
        self.assertEqual(calls, [(current_user, interaction, True)])
        await button.callback(interaction)
        self.assertEqual(len(calls), 1)

    async def test_voting_action_rechecks_command_and_defers(self):
        guild = MagicMock(id=42)
        user = MagicMock(id=7)
        message = MagicMock(guild=guild, author=user)
        bot = MagicMock(can_run=AsyncMock(return_value=True))
        calls = []

        async def trigger(ctx, phase):
            calls.append((ctx.interaction, phase))

        command = RedLikeCommand(trigger, name="triggerphase")
        ctx = discord_commands.Context(
            message=message,
            bot=bot,
            view=discord_commands.view.StringView(""),
            command=command,
        )
        self.cog.trigger_phase = command
        interaction = MagicMock(guild=guild, user=user)
        interaction.response.is_done.return_value = False
        interaction.response.defer = AsyncMock()
        button = self.module.AdminActionButton(self.cog, ctx, action="voting")
        await button.callback(interaction)
        interaction.response.defer.assert_awaited_once()
        self.assertEqual(calls, [(interaction, "voting")])

    async def test_submission_in_flight_does_not_restore_restarted_round(self):
        week_start = "2026-12-20"
        rounds = {week_start: {"submissions": [], "votes": {}}}
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=rounds)
        context.__aexit__ = AsyncMock(return_value=False)
        config = MagicMock()
        config.rounds.return_value = context
        config.duplicate_scope = AsyncMock(return_value="round")
        config.same_work_policy = AsyncMock(return_value="block")
        config.track_identity_cache = AsyncMock(return_value={})
        config.track_identity_cache.set = AsyncMock()
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._get_weekly_state = AsyncMock(return_value=(week_start, "submissions", "UTC"))
        self.cog._persist_resolved_identity = AsyncMock()
        self.cog.track_resolver = MagicMock(enrich_isrc=AsyncMock())

        async def restart_during_lookup(url, cache, force=False):
            cache["spotify:abc123"] = {"identity": {"title": "Song"}}
            rounds[week_start] = {
                "generation": "123456abcdef",
                "submissions": [],
                "votes": {},
            }
            return {"title": "Song"}, None

        self.cog.track_resolver.resolve = AsyncMock(side_effect=restart_during_lookup)
        title, message, _ = await self.cog._process_submission(
            MagicMock(), 1, "https://open.spotify.com/track/abc123"
        )
        self.assertIn("Submission not saved", title)
        self.assertIn("round changed", message)
        self.assertEqual(rounds[week_start]["submissions"], [])
        config.track_identity_cache.set.assert_not_awaited()
        self.cog._persist_resolved_identity.assert_not_awaited()

    async def test_submission_in_flight_does_not_cross_into_voting(self):
        week_start = "2026-12-20"
        rounds = {
            week_start: {
                "generation": "123456abcdef",
                "submissions": [],
                "votes": {},
            }
        }
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=rounds)
        context.__aexit__ = AsyncMock(return_value=False)
        config = MagicMock()
        config.rounds.return_value = context
        config.duplicate_scope = AsyncMock(return_value="round")
        config.same_work_policy = AsyncMock(return_value="block")
        config.track_identity_cache = AsyncMock(return_value={})
        config.track_identity_cache.set = AsyncMock()
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._get_weekly_state = AsyncMock(
            side_effect=[
                (week_start, "submissions", "UTC"),
                (week_start, "submissions", "UTC"),
            ]
        )
        self.cog._persist_resolved_identity = AsyncMock()

        async def start_voting_during_lookup(*args, **kwargs):
            rounds[week_start]["phase_override"] = "voting"
            return {"title": "Song"}, None

        self.cog.track_resolver = MagicMock(
            resolve=AsyncMock(side_effect=start_voting_during_lookup),
            enrich_isrc=AsyncMock(),
        )

        title, message, _ = await self.cog._process_submission(
            MagicMock(), 1, "https://open.spotify.com/track/abc123"
        )
        self.assertIn("Submission not saved", title)
        self.assertIn("round changed", message)
        self.assertEqual(rounds[week_start]["submissions"], [])
        config.track_identity_cache.set.assert_not_awaited()
        self.cog._persist_resolved_identity.assert_not_awaited()

    async def test_restart_clears_game_data_and_reopens_submissions(self):
        old_rounds = {
            "2026-12-13": {"submissions": [{"user_id": 1}], "votes": {"2": {"1": 3}}},
            "2026-12-20": {"prompt": "Old theme", "submissions": [], "votes": {}},
        }
        config = MagicMock()
        config.timezone = AsyncMock(return_value="UTC")
        config.submissions.set = AsyncMock()
        config.track_identity_cache.set = AsyncMock()
        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=old_rounds)
        context.__aexit__ = AsyncMock(return_value=False)
        config.rounds.return_value = context
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        self.cog._announce_phase_unlocked = AsyncMock(return_value=False)
        self.cog._send_embed = AsyncMock()
        ctx = MagicMock()
        ctx.interaction = None
        with patch.object(
            self.module, "get_week_start_and_phase", return_value=("2026-12-20", "voting")
        ):
            await self.cog.restart(ctx, confirm=True)
        config.submissions.set.assert_awaited_once_with([])
        config.track_identity_cache.set.assert_awaited_once_with({})
        self.assertEqual(list(old_rounds), ["2026-12-20"])
        current = old_rounds["2026-12-20"]
        self.assertEqual(current["submissions"], [])
        self.assertEqual(current["votes"], {})
        self.assertIsNone(current["prompt"])
        self.assertEqual(current["phase_override"], "submissions")
        self.assertRegex(current["generation"], r"^[0-9a-f]{12}$")
        self.cog._announce_phase_unlocked.assert_awaited_once_with(ctx.guild, notify=False)
        self.assertIn("could not be announced", self.cog._send_embed.await_args.args[2])
        config.timezone.set.assert_not_called()
        config.announcement_channel_id.set.assert_not_called()
        config.notification_role_id.set.assert_not_called()
        config.duplicate_scope.set.assert_not_called()
        config.same_work_policy.set.assert_not_called()

        self.cog._announce_phase_unlocked.return_value = True
        with patch.object(
            self.module, "get_week_start_and_phase", return_value=("2026-12-20", "submissions")
        ):
            await self.cog.restart(ctx, confirm=True)
        self.assertIsNone(old_rounds["2026-12-20"]["phase_override"])
        self.assertNotIn("could not be announced", self.cog._send_embed.await_args.args[2])

    async def test_restarted_game_rejects_old_playlist_and_ballot_buttons(self):
        week_start = "2026-12-20"
        generation = "123456abcdef"
        rounds = {
            week_start: {
                "generation": generation,
                "submissions": [{"user_id": 1, "title": "New song"}],
                "votes": {},
            }
        }
        self.cog._get_weekly_state = AsyncMock(return_value=(week_start, "voting", "UTC"))
        config = MagicMock()
        config.rounds = AsyncMock(return_value=rounds)
        self.cog.config = MagicMock()
        self.cog.config.guild.return_value = config
        interaction = MagicMock()
        interaction.user.id = 2
        interaction.response.defer = AsyncMock()
        self.cog._edit_original_with_embed = AsyncMock()
        await self.cog._show_vote_options(interaction, week_start, 1)
        embed = self.cog._edit_original_with_embed.await_args.args[1]
        self.assertIn("before the game was restarted", embed.description)

        context = MagicMock()
        context.__aenter__ = AsyncMock(return_value=rounds)
        context.__aexit__ = AsyncMock(return_value=False)
        config.rounds = MagicMock(return_value=context)
        await self.cog._save_button_vote(interaction, week_start, 1, 3)
        embed = self.cog._edit_original_with_embed.await_args.args[1]
        self.assertIn("before the game was restarted", embed.description)
        self.assertEqual(rounds[week_start]["votes"], {})

        config.rounds = AsyncMock(return_value=rounds)
        await self.cog._show_vote_options(interaction, week_start, 1, generation=generation)
        view = self.cog._edit_original_with_embed.await_args.kwargs["view"]
        self.assertTrue(all(button.generation == generation for button in view.children))
        config.rounds = MagicMock(return_value=context)
        await self.cog._save_button_vote(interaction, week_start, 1, 3, generation=generation)
        self.assertEqual(rounds[week_start]["votes"], {"2": {"1": 3}})

        for expected in (None, generation):
            button = self.module.PlaylistVoteButton(week_start, 1, expected)
            match = button.template.fullmatch(button.item.custom_id)
            restored = await self.module.PlaylistVoteButton.from_custom_id(None, None, match)
            self.assertEqual(restored.generation, expected)


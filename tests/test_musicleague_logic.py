import unittest
from datetime import date

from musicleague.logic import (
    MATCH_MIN_SCORE,
    cast_vote,
    classify_duplicate_submission,
    extract_version_flags,
    get_playlist_links,
    get_prompt_target_week,
    get_round_scores,
    get_round_winners,
    get_week_start_and_phase,
    is_duplicate_submission,
    normalize_music_url,
    normalize_track_parts,
    normalize_track_identity,
    parse_music_link,
    remove_vote,
    score_track_match,
    select_audio_version,
    select_best_track_match,
)


class WeeklyScheduleTests(unittest.TestCase):
    def test_submission_and_voting_days_share_sunday_week_start(self):
        expected = {
            date(2026, 1, 4): "submissions",
            date(2026, 1, 5): "submissions",
            date(2026, 1, 6): "submissions",
            date(2026, 1, 7): "voting",
            date(2026, 1, 8): "voting",
            date(2026, 1, 9): "voting",
            date(2026, 1, 10): "voting",
        }

        for local_date, phase in expected.items():
            with self.subTest(local_date=local_date):
                self.assertEqual(
                    get_week_start_and_phase(local_date),
                    ("2026-01-04", phase),
                )

    def test_sunday_starts_a_new_round(self):
        self.assertEqual(
            get_week_start_and_phase(date(2026, 1, 11)),
            ("2026-01-11", "submissions"),
        )


class URLNormalizationTests(unittest.TestCase):
    def test_youtube_urls_use_one_video_identity(self):
        urls = (
            "https://youtu.be/dQw4w9WgXcQ?si=tracking",
            "https://music.youtube.com/watch?v=dQw4w9WgXcQ&list=PL1",
            "https://www.youtube.com/shorts/dQw4w9WgXcQ",
        )
        normalized = [normalize_music_url(url) for url in urls]
        self.assertTrue(all(identity == "youtube:dQw4w9WgXcQ" for _, identity in normalized))
        self.assertEqual(normalized[0][0], "https://music.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_spotify_track_tracking_parameters_are_removed(self):
        normalized, identity = normalize_music_url(
            "https://open.spotify.com/intl-de/track/4uLU6hMCjMI75M1A2tKUQC?si=abc&utm_source=copy-link"
        )
        self.assertEqual(normalized, "https://open.spotify.com/track/4uLU6hMCjMI75M1A2tKUQC")
        self.assertEqual(identity, "spotify:4uLU6hMCjMI75M1A2tKUQC")

    def test_parse_music_link_supports_uris_and_rejects_non_tracks(self):
        parsed = parse_music_link("spotify:track:4uLU6hMCjMI75M1A2tKUQC")
        self.assertEqual(parsed["source_id"], "4uLU6hMCjMI75M1A2tKUQC")
        self.assertIn("Please submit a single track", parse_music_link(
            "https://open.spotify.com/album/abc"
        )["error"])
        self.assertIn("playlist or channel", parse_music_link(
            "https://www.youtube.com/playlist?list=abc"
        )["error"])

    def test_track_identity_preserves_artist_and_album_context(self):
        identity = normalize_track_identity(
            "Song",
            artist="Artist",
            album="Album",
            duration=180,
        )
        self.assertEqual(identity, "song artist album 180")

    def test_duplicate_submission_matches_normalized_url_or_track_identity(self):
        submissions = [
            {
                "identity": "spotify:track123",
                "normalized_url": "https://open.spotify.com/track/track123",
            }
        ]
        self.assertTrue(
            is_duplicate_submission(
                submissions,
                identity="spotify:track123",
                normalized_url="https://open.spotify.com/track/track123",
            )
        )
        self.assertTrue(
            is_duplicate_submission(
                submissions,
                identity="track:other",
                normalized_url="https://open.spotify.com/track/track123",
            )
        )

    def test_playlist_links_omit_original_when_it_duplicates_a_platform_link(self):
        spotify_song = {
            "platform": "spotify",
            "original_url": "https://open.spotify.com/track/abc123?si=tracking",
            "normalized_url": "https://open.spotify.com/track/abc123",
            "spotify_url": "https://open.spotify.com/track/abc123",
        }
        youtube_song = {
            "platform": "youtube",
            "original_url": "https://youtu.be/video123",
            "normalized_url": "https://music.youtube.com/watch?v=video123",
            "youtube_music_url": "https://music.youtube.com/watch?v=video123",
        }

        self.assertEqual(
            get_playlist_links(spotify_song),
            [("Listen on Spotify", "https://open.spotify.com/track/abc123")],
        )
        self.assertEqual(
            get_playlist_links(youtube_song),
            [("Listen on YouTube Music", "https://music.youtube.com/watch?v=video123")],
        )

    def test_native_platform_links_only_include_positive_cross_platform_matches(self):
        spotify_song = {
            "platform": "spotify",
            "original_url": "https://open.spotify.com/track/abc123",
            "normalized_url": "https://open.spotify.com/track/abc123",
            "spotify_url": "https://open.spotify.com/track/abc123",
            "youtube_music_url": "https://music.youtube.com/watch?v=video123",
            "spotify_link_kind": "direct",
            "ytm_link_kind": "direct",
        }
        youtube_song = {
            "platform": "youtube",
            "original_url": "https://youtu.be/video123",
            "normalized_url": "https://music.youtube.com/watch?v=video123",
            "spotify_url": "https://open.spotify.com/track/abc123",
            "youtube_music_url": "https://music.youtube.com/watch?v=video123",
            "spotify_link_kind": "direct",
            "ytm_link_kind": "direct",
        }

        self.assertEqual(
            get_playlist_links(spotify_song),
            [
                ("Listen on Spotify", "https://open.spotify.com/track/abc123"),
                ("Listen on YouTube Music", "https://music.youtube.com/watch?v=video123"),
            ],
        )
        self.assertEqual(
            get_playlist_links(youtube_song),
            [
                ("Listen on Spotify", "https://open.spotify.com/track/abc123"),
                ("Listen on YouTube Music", "https://music.youtube.com/watch?v=video123"),
            ],
        )

    def test_native_platform_links_omit_search_fallbacks(self):
        song = {
            "title": "Never Gonna Give You Up",
            "artist": "Rick Astley",
            "platform": "youtube",
            "original_url": "https://youtu.be/video123",
            "normalized_url": "https://music.youtube.com/watch?v=video123",
            "spotify_url": "https://open.spotify.com/search/Never+Gonna+Give+You+Up+Rick+Astley",
            "spotify_link_kind": "search",
            "youtube_music_url": "https://music.youtube.com/watch?v=video123",
        }

        self.assertEqual(
            get_playlist_links(song),
            [("Listen on YouTube Music", "https://music.youtube.com/watch?v=video123")],
        )

    def test_non_native_original_is_kept_and_invalid_provider_links_are_omitted(self):
        song = {
            "original_url": "https://soundcloud.com/artist/song",
            "spotify_url": "https://open.spotify.com/track/abc123",
            "youtube_music_url": "https://example.com/song",
            "spotify_link_kind": "direct",
        }
        self.assertEqual(
            get_playlist_links(song),
            [
                ("Listen on Spotify", "https://open.spotify.com/track/abc123"),
            ],
        )

    def test_playlist_links_skip_non_https_provider_links(self):
        song = {
            "original_url": "https://soundcloud.com/artist/song",
            "spotify_url": "https://open.spotify.com/track/abc123",
            "youtube_music_url": "http://music.youtube.com/watch?v=video123",
            "spotify_link_kind": "direct",
        }
        self.assertEqual(
            get_playlist_links(song),
            [
                ("Listen on Spotify", "https://open.spotify.com/track/abc123"),
            ],
        )

    def test_same_title_by_other_primary_performer_is_not_duplicate(self):
        submissions = [
            {
                "title": "Midnight Song (Live at Wembley)",
                "artist": "The Original Artist",
            }
        ]
        self.assertFalse(
            is_duplicate_submission(
                submissions,
                title="Midnight Song - Remastered 2011",
                artist="Different Performer",
            )
        )

    def test_distinct_titles_are_not_duplicates_by_title_similarity(self):
        submissions = [{"title": "Midnight Song", "artist": "Artist"}]
        self.assertFalse(
            is_duplicate_submission(
                submissions,
                title="A Completely Different Song",
                artist="Artist",
            )
        )

    def test_legacy_search_links_are_hidden(self):
        song = {
            "track_identity": {
                "spotify_url": "https://open.spotify.com/search/Rick+Astley",
                "spotify_link_kind": "search",
                "ytm_url": "https://music.youtube.com/watch?v=abc123",
                "ytm_link_kind": "direct",
            }
        }
        self.assertEqual(
            get_playlist_links(song),
            [("Listen on YouTube Music", "https://music.youtube.com/watch?v=abc123")],
        )

    def test_playlist_keeps_submitted_video_and_omits_unverified_counterpart(self):
        song = {
            "url": "https://youtu.be/submitted",
            "track_identity": {
                "ytm_url": "https://music.youtube.com/watch?v=other",
                "ytm_link_kind": "direct",
                "spotify_url": "https://open.spotify.com/track/abc123",
            },
        }
        self.assertEqual(
            get_playlist_links(song),
            [("Listen on YouTube Music", "https://music.youtube.com/watch?v=submitted")],
        )

    def test_original_track_is_kept_when_provider_link_is_missing_or_invalid(self):
        songs = (
            (
                {
                    "original_url": "https://youtu.be/dQw4w9WgXcQ",
                    "track_identity": {
                        "spotify_url": "https://open.spotify.com/search/song",
                        "spotify_link_kind": "direct",
                    },
                },
                [("Listen on YouTube Music", "https://music.youtube.com/watch?v=dQw4w9WgXcQ")],
            ),
            (
                {
                    "original_url": "https://open.spotify.com/track/abc123",
                    "track_identity": {
                        "ytm_url": "https://music.youtube.com/search?q=song",
                        "ytm_link_kind": "direct",
                    },
                },
                [("Listen on Spotify", "https://open.spotify.com/track/abc123")],
            ),
        )
        for song, expected in songs:
            with self.subTest(song=song):
                self.assertEqual(get_playlist_links(song), expected)


class TrackResolverLogicTests(unittest.TestCase):
    def test_normalization_extracts_versions_and_moves_featured_artists(self):
        parts = normalize_track_parts(
            "Désolé (feat. Fatoumata Diawara) - Live at Glastonbury",
            ["Gorillaz"],
            "Song Machine, Season One (Live)",
        )
        self.assertEqual(parts["base_title"], "desole")
        self.assertEqual(parts["primary_artist"], "gorillaz")
        self.assertIn("fatoumata diawara", parts["normalized_artists"])
        self.assertEqual(parts["version_flags"], {"live"})
        self.assertEqual(
            extract_version_flags("Song (Unplugged)"),
            {"unplugged"},
        )

    def test_non_latin_titles_and_accents_are_preserved_in_keys_consistently(self):
        accented = normalize_track_parts("Café Déjà Vu", ["Beyoncé"])
        plain = normalize_track_parts("Cafe Deja Vu", ["Beyonce"])
        self.assertEqual(accented["base_key"], plain["base_key"])
        self.assertEqual(
            normalize_track_parts("星のかがやき", ["Aimer"])["base_title"],
            "星のかがやき",
        )
        self.assertNotEqual(
            normalize_track_parts("कला", ["Artist"])["base_title"],
            normalize_track_parts("किला", ["Artist"])["base_title"],
        )

    def test_remaster_is_same_recording_family_not_a_version_flag(self):
        original = normalize_track_parts("Dreams", ["Fleetwood Mac"])
        remaster = normalize_track_parts(
            "Dreams - 2004 Remastered (Deluxe Edition)", ["Fleetwood Mac"]
        )
        self.assertEqual(original["base_key"], remaster["base_key"])
        self.assertEqual(extract_version_flags("Dreams - 2004 Remaster"), set())

    def test_live_and_studio_tracks_fail_the_match_hard_gate(self):
        studio = {
            "title": "Midnight Song",
            "artists": ["Artist"],
            "album": "Album",
            "duration_s": 200,
        }
        live = dict(studio, title="Midnight Song (Live)", duration_s=205)
        self.assertIsNone(score_track_match(studio, live))

    def test_catalog_duration_and_video_duration_tolerances_are_distinct(self):
        source = {
            "title": "Song",
            "artists": ["Artist"],
            "duration_s": 180,
        }
        close = dict(source, duration_s=182)
        farther = dict(source, duration_s=184)
        self.assertGreaterEqual(score_track_match(source, close), 0.85)
        self.assertIsNone(score_track_match(source, farther))
        self.assertGreaterEqual(
            score_track_match(
                source,
                farther,
                source_video_type="MUSIC_VIDEO_TYPE_UGC",
            ),
            0.85,
        )

    def test_hyphenated_and_parenthesized_title_qualifiers_match(self):
        source = {
            "title": 'I2I - From "A Whole New Sound"',
            "artists": ["Magnolia Park", "Disney"],
            "duration_s": 181,
        }
        candidate = {
            "title": 'I2I (From "A Whole New Sound")',
            "artists": ["Magnolia Park", "Disney"],
            "duration_s": 181,
        }
        self.assertEqual(score_track_match(source, candidate), 1.0)
        self.assertEqual(
            select_best_track_match(source, [candidate]),
            (candidate, 1.0),
        )

    def test_match_requires_threshold_and_runner_up_margin(self):
        source = {
            "title": "Midnight Song",
            "artists": ["Artist"],
            "album": "Album",
            "duration_s": 200,
        }
        exact = dict(source, video_id="exact")
        close = dict(source, title="Midnight", video_id="close")
        self.assertEqual(
            select_best_track_match(source, [close, exact]),
            (exact, 1.0),
        )
        duplicates = [dict(exact), dict(exact, video_id="other")]
        self.assertEqual(select_best_track_match(source, duplicates)[0]["video_id"], "exact")
        ambiguous = [dict(exact), dict(exact, title="Midnight Songs", video_id="other")]
        self.assertEqual(select_best_track_match(source, ambiguous), (exact, 1.0))

    def test_fuzzy_match_still_requires_runner_up_margin(self):
        source = {
            "title": "Midnight Song",
            "artists": ["Artist"],
            "album": "Album",
            "duration_s": 200,
        }
        fuzzy = dict(source, title="Midnight Songs", video_id="close")
        nearby = dict(source, title="Midnight Son", video_id="nearby")
        self.assertLess(score_track_match(source, fuzzy), 1.0)
        self.assertIsNone(select_best_track_match(source, [fuzzy, nearby]))

    def test_duplicate_catalog_entries_do_not_hide_exact_soundtrack_match(self):
        source = {
            "title": 'I2I (From "A Whole New Sound")',
            "artists": ["Magnolia Park", "Disney"],
            "album": "I2I (From \"A Whole New Sound\")",
            "duration_s": 181,
        }
        alternate_listing = {
            "spotify_id": "alternate",
            "title": "I2I",
            "artists": ["Magnolia Park", "Disney"],
            "album": "A Whole New Sound",
            "duration_s": 181,
        }
        exact_listing = {
            "spotify_id": "3hU1uChF4R0VygUNjcYOJb",
            "title": 'I2I - From "A Whole New Sound"',
            "artists": ["Magnolia Park", "Disney"],
            "album": 'I2I (From "A Whole New Sound")',
            "duration_s": 181,
        }
        self.assertGreaterEqual(
            score_track_match(source, alternate_listing),
            MATCH_MIN_SCORE,
        )
        self.assertEqual(
            select_best_track_match(source, [alternate_listing, exact_listing]),
            (exact_listing, 1.0),
        )

    def test_album_names_containing_at_are_not_live(self):
        def flags(title, album=None):
            return normalize_track_parts(title, ["Artist"], album)["version_flags"]

        self.assertNotIn("live", flags("Bohemian Rhapsody", "A Night At The Opera"))
        self.assertIn("live", flags("Song (at Wembley)"))
        self.assertIn("live", flags("Song", "Live at Leeds"))

    def test_audio_version_allows_longer_official_video(self):
        video = {
            "title": "Song",
            "artists": ["Artist"],
            "duration_s": 260,
            "video_type": "MUSIC_VIDEO_TYPE_OMV",
        }
        audio = {"title": "Song", "artists": ["Artist"], "duration_s": 200}
        self.assertEqual(select_audio_version(video, [audio]), audio)
        video["video_type"] = "MUSIC_VIDEO_TYPE_UGC"
        self.assertIsNone(select_audio_version(video, [audio]))

    def test_featured_artist_variants_match_as_normalized_metadata(self):
        source = {
            "title": "Désolé (feat. Fatoumata Diawara)",
            "artists": ["Gorillaz"],
            "duration_s": 236,
        }
        candidate = {
            "title": "Désolé",
            "artists": ["Gorillaz", "Fatoumata Diawara"],
            "duration_s": 236,
        }
        self.assertGreaterEqual(score_track_match(source, candidate), 0.85)

    def test_duplicate_classification_separates_exact_and_same_work(self):
        existing = {
            "spotify_id": "spotify-1",
            "ytm_video_ids": ["youtube-1"],
            "isrc": "ISRC1",
            "title": "Midnight Song",
            "artists": ["Artist"],
        }
        exact = dict(existing)
        exact["title"] = "Different display title"
        self.assertEqual(
            classify_duplicate_submission(exact, existing),
            ("exact", "same track"),
        )
        same_work = dict(existing)
        same_work.update(
            spotify_id="spotify-2",
            ytm_video_ids=["youtube-2"],
            isrc="ISRC2",
            title="Midnight Song (Acoustic)",
        )
        self.assertEqual(
            classify_duplicate_submission(same_work, existing),
            ("same_work", "different version of the same song"),
        )

    def test_cover_by_different_primary_artist_is_not_same_work(self):
        identity = {
            "title": "Midnight Song",
            "artists": ["Cover Artist"],
        }
        existing = {
            "title": "Midnight Song",
            "artists": ["Original Artist"],
        }
        self.assertIsNone(classify_duplicate_submission(identity, existing))

    def test_unresolved_fallback_identities_are_not_duplicates(self):
        first = {
            "spotify_id": None,
            "ytm_video_ids": [],
            "title": "Spotify track",
            "artists": [],
            "confidence": 0.25,
        }
        second = dict(first)
        self.assertIsNone(classify_duplicate_submission(first, second))


class VotingTests(unittest.TestCase):
    def setUp(self):
        self.round_data = {
            "submissions": [
                {"user_id": 1},
                {"user_id": 2},
                {"user_id": 3},
                {"user_id": 4},
            ],
            "votes": {},
        }

    def test_rejects_self_vote_and_invalid_points(self):
        error, response = cast_vote(self.round_data, 1, 1, 2)
        self.assertEqual(error, "You can't vote for your own submission.")
        self.assertIsNone(response)

        error, response = cast_vote(self.round_data, 9, 1, 4)
        self.assertEqual(error, "Each song can receive 1, 2, or 3 points.")
        self.assertIsNone(response)
        self.assertEqual(self.round_data["votes"], {})

    def test_ballot_is_limited_to_seven_and_replacements_recalculate_total(self):
        for song_number, points in ((1, 3), (2, 3), (3, 1)):
            error, _ = cast_vote(self.round_data, 9, song_number, points)
            self.assertIsNone(error)

        error, response = cast_vote(self.round_data, 9, 3, 2)
        self.assertEqual(error, "Your ballot cannot exceed 7 total points.")
        self.assertIsNone(response)
        self.assertEqual(self.round_data["votes"]["9"]["3"], 1)

        error, response = cast_vote(self.round_data, 9, 1, 1)
        self.assertIsNone(error)
        self.assertEqual(response, "Vote saved. You have 5/7 points allocated.")

    def test_removing_last_vote_clears_the_ballot(self):
        cast_vote(self.round_data, 9, 2, 3)

        error, response = remove_vote(self.round_data, 9, 2)

        self.assertIsNone(error)
        self.assertEqual(response, "Vote removed. You have 0/7 points allocated.")
        self.assertNotIn("9", self.round_data["votes"])

    def test_rejects_votes_outside_the_playlist(self):
        error, response = cast_vote(self.round_data, 9, 0, 1)

        self.assertEqual(error, "Choose a song number from the current playlist.")
        self.assertIsNone(response)
        self.assertEqual(self.round_data["votes"], {})


class ScoringAndPromptTests(unittest.TestCase):
    def test_scores_ignore_self_votes_and_include_tied_winners(self):
        round_data = {
            "submissions": [{"user_id": 1}, {"user_id": 2}, {"user_id": 3}],
            "votes": {
                "1": {"1": 3, "2": 1},
                "8": {"1": 2, "2": 3, "unknown": 10},
                "9": {"3": 3},
                "10": {"1": 2},
            },
        }

        self.assertEqual(
            get_round_scores(round_data),
            {"1": 4, "2": 4, "3": 3},
        )
        self.assertEqual(get_round_winners(round_data), [1, 2])

    def test_unscored_round_has_no_winners(self):
        self.assertEqual(
            get_round_winners({"submissions": [{"user_id": 1}], "votes": {}}),
            [],
        )

    def test_previous_round_winner_prompt_targets_the_round_after_next(self):
        self.assertEqual(get_prompt_target_week("2026-01-11"), "2026-01-18")


if __name__ == "__main__":
    unittest.main()
